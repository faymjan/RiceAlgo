from __future__ import annotations

import os
from typing import Any

from fastapi import HTTPException
from fastapi.responses import FileResponse

from file_utils import build_zip_from_files, force_group_sidecars
from dji_prescription_contract import (
    PrescriptionContractError,
    build_dji_rx_package,
    validate_dji_rx_package,
)


def register_download_routes(app: Any, deps: dict[str, Any]) -> None:
    """Register download/pack endpoints extracted from web_app."""

    api_ok = deps['api_ok']
    ensure_task_output_dir = deps['ensure_task_output_dir']
    output_base_str = deps['output_base_str']
    download_url = deps['download_url']
    resolve_overlay_pack_rels_from_metadata = deps['resolve_overlay_pack_rels_from_metadata']
    resolve_manifest_rel_from_metadata = deps['resolve_manifest_rel_from_metadata']
    resolve_group_pack_rels = deps['resolve_group_pack_rels']
    internal_tag = deps['internal_tag']
    logger = deps['logger']

    @app.get(
        '/api/pack-info/{task_basename}',
        tags=[internal_tag],
        summary='查询任务打包下载信息',
        description='返回任务各类 ZIP 产物的可用下载链接。',
    )
    async def api_pack_info(task_basename: str):
        out_dir = str(ensure_task_output_dir(task_basename))

        bundles = {
            'project_all': {'zip_rel': f"{task_basename}/project_all.zip"},
            'rasters_all': {'zip_rel': f"{task_basename}/rasters_all.zip"},
            'meta_bundle': {'zip_rel': f"{task_basename}/meta_bundle.zip"},
            'prescription_bundle': {'zip_rel': f"{task_basename}/prescription_bundle.zip"},
            'prescription_machine': {'zip_rel': f"{task_basename}/prescription_machine.zip"},
        }

        for k, v in bundles.items():
            rel = v['zip_rel']
            if k == 'prescription_machine':
                v['zip_url'] = f"/api/download-pack/prescription_machine/{task_basename}"
                continue
            abs_p = os.path.realpath(os.path.join(output_base_str, rel))
            # Guard against path traversal: resolved path must stay within output_base_str
            if not abs_p.startswith(os.path.realpath(output_base_str) + os.sep):
                raise HTTPException(status_code=400, detail='非法路径')
            if os.path.isfile(abs_p):
                v['zip_url'] = download_url(rel)
                continue

            if k == 'project_all':
                v['zip_url'] = f"/api/download-zip/{task_basename}"
            elif k == 'rasters_all':
                v['zip_url'] = f"/api/download-hd-zip/{task_basename}"
            elif k == 'prescription_machine':
                v['zip_url'] = f"/api/download-pack/prescription_machine/{task_basename}"
            else:
                v['zip_url'] = ''

        return api_ok({'bundles': bundles}, msg='打包信息获取成功')

    @app.get(
        '/api/download-pack/prescription_with_overlay/{task_basename}',
        tags=[internal_tag],
        summary='下载处方与叠加图打包文件',
        description='下载包含处方 GeoTIFF 与叠加 PNG 的 ZIP 包。',
    )
    async def api_download_pack_prescription_with_overlay(task_basename: str):
        out_dir = str(ensure_task_output_dir(task_basename))
        force_group_sidecars(out_dir)

        rels = resolve_overlay_pack_rels_from_metadata(out_dir, logger=logger)
        if not rels:
            raise HTTPException(status_code=404, detail='没有可打包的文件')

        zip_name = 'prescription_with_overlay.zip'
        zip_abs = os.path.join(out_dir, zip_name)
        build_zip_from_files(out_dir, rels, zip_abs)
        return FileResponse(zip_abs, filename=zip_name)

    @app.get(
        '/api/download-pack/{group}/{task_basename}',
        tags=[internal_tag],
        summary='按分组下载任务打包文件',
        description='按 group 下载处方组、元数据组或农机专用组 ZIP。',
    )
    async def api_download_pack(group: str, task_basename: str):
        out_dir = str(ensure_task_output_dir(task_basename))
        force_group_sidecars(out_dir)

        manifest_rel = resolve_manifest_rel_from_metadata(
            out_dir,
            ['crop_fertilizer_prescription_tif', 'rice_fertilizer_prescription_tif'],
            logger=logger,
        )

        try:
            group, rels = resolve_group_pack_rels(out_dir, group, manifest_rel=manifest_rel)
        except ValueError:
            raise HTTPException(status_code=400, detail='未知的打包分组')

        if not rels:
            raise HTTPException(status_code=404, detail='没有可打包的文件')

        zip_name = f"{group}.zip"
        zip_abs = os.path.join(out_dir, zip_name)

        if group == 'prescription_machine':
            tif_rels = [rel for rel in rels if rel.lower().endswith(('.tif', '.tiff'))]
            if len(tif_rels) != 1:
                raise HTTPException(status_code=409, detail='DJI machine TIFF is missing or ambiguous')
            machine_tif = os.path.join(out_dir, tif_rels[0])
            try:
                build_dji_rx_package(
                    machine_tif,
                    zip_abs,
                    package_basename='satellite_prescription',
                )
                validate_dji_rx_package(zip_abs)
            except PrescriptionContractError as exc:
                raise HTTPException(
                    status_code=409,
                    detail=f'DJI machine package contract failed: {exc}',
                ) from exc
            return FileResponse(zip_abs, filename=zip_name)

        build_zip_from_files(out_dir, rels, zip_abs)
        return FileResponse(zip_abs, filename=zip_name)

    @app.get(
        '/api/download-zip/{task_basename}',
        tags=[internal_tag],
        summary='下载任务完整打包',
        description='下载任务输出目录下的完整产物 ZIP。',
    )
    async def api_download_all_zip(task_basename: str):
        out_dir = str(ensure_task_output_dir(task_basename))
        force_group_sidecars(out_dir)

        zip_name = 'project_all.zip'
        zip_abs = os.path.join(out_dir, zip_name)

        if not os.path.isfile(zip_abs):
            rels: list[str] = []
            for root, _, files in os.walk(out_dir):
                for fn in files:
                    if fn.lower().endswith('.zip'):
                        continue
                    abs_p = os.path.join(root, fn)
                    if not os.path.isfile(abs_p):
                        continue
                    rels.append(os.path.relpath(abs_p, out_dir).replace('\\', '/'))

            if not rels:
                raise HTTPException(status_code=404, detail='没有可打包的文件')
            build_zip_from_files(out_dir, rels, zip_abs)

        return FileResponse(zip_abs, filename=zip_name)

    @app.get(
        '/api/download-hd-zip/{task_basename}',
        tags=[internal_tag],
        summary='下载任务高清栅格打包',
        description='下载任务中的高清栅格与相关配套文件 ZIP。',
    )
    async def api_download_hd_zip(task_basename: str):
        out_dir = str(ensure_task_output_dir(task_basename))
        force_group_sidecars(out_dir)

        zip_name = 'rasters_all.zip'
        zip_abs = os.path.join(out_dir, zip_name)

        if not os.path.isfile(zip_abs):
            rels: list[str] = []
            exts = ('.tif', '.tiff', '.tfw', '.prj', '.ovr', '.aux.xml', '.png', '.pdf', '.json', '.xml')
            for root, _, files in os.walk(out_dir):
                for fn in files:
                    if not fn.lower().endswith(exts):
                        continue
                    abs_p = os.path.join(root, fn)
                    if not os.path.isfile(abs_p):
                        continue
                    rels.append(os.path.relpath(abs_p, out_dir).replace('\\', '/'))

            if not rels:
                raise HTTPException(status_code=404, detail='没有可打包的高清文件')
            build_zip_from_files(out_dir, rels, zip_abs)

        return FileResponse(zip_abs, filename=zip_name)

