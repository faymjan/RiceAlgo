import logging
import os
import sys as _sys
from typing import Any

_sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from progress_manager import progress_manager
from prescription_service import generate_prescription, generate_analysis_report_from_stats
from file_utils import build_zip_from_files, force_group_sidecars
from algorithm_runtime.bounded_raster import (
    HeavyJobTerminated,
    MemoryBudgetExceeded,
    MemoryExecutionContract,
    TempStorageContract,
    TemporaryRasterWorkspace,
    require_production_resource_configuration,
    run_callable_with_memory_watchdog,
)
from algorithm_runtime.task_cancellation import (
    TaskCancelled,
    atomic_promote_task_directory,
    cancellation_scope,
    raise_if_cancelled,
    safe_remove_task_path,
)

logger = logging.getLogger('smart_rice_tasks')

try:
    from algorithm_runtime.alg_bypass import (
        bypass_create_job, bypass_start_job, bypass_progress,
        bypass_complete_job, bypass_fail_job, bypass_cancel_job, make_summary_json,
    )
except Exception:
    def bypass_create_job(**_): return None  # type: ignore
    def bypass_start_job(*_, **__): pass  # type: ignore
    def bypass_progress(*_, **__): pass  # type: ignore
    def bypass_complete_job(*_, **__): pass  # type: ignore
    def bypass_fail_job(*_, **__): pass  # type: ignore
    def bypass_cancel_job(*_, **__): pass  # type: ignore
    def make_summary_json(**_): return {}  # type: ignore


def _output_abs(path: str | None) -> str:
    if not path:
        return ''
    return os.path.realpath(os.path.abspath(path))


def _collect_rels_for_project_zip(out_dir_abs: str) -> list[str]:
    rels: list[str] = []
    for root, _, files in os.walk(out_dir_abs):
        for fn in files:
            if fn.lower().endswith('.zip'):
                continue
            abs_p = os.path.join(root, fn)
            if os.path.isfile(abs_p):
                rels.append(os.path.relpath(abs_p, str(out_dir_abs)).replace('\\', '/'))
    return sorted(set(rels))


def _collect_rels_for_rasters_zip(out_dir_abs: str) -> list[str]:
    # High-definition rasters bundle: only TIF/TIFF + common sidecars, plus preview PNGs.
    keep_ext = {'.tif', '.tiff', '.tfw', '.prj', '.cpg', '.dbf', '.shp', '.shx', '.png', '.json', '.csv', '.txt'}
    rels: list[str] = []
    for root, _, files in os.walk(out_dir_abs):
        for fn in files:
            low = fn.lower()
            if low.endswith('.zip'):
                continue
            ext = os.path.splitext(low)[1]
            if ext not in keep_ext:
                continue
            abs_p = os.path.join(root, fn)
            if os.path.isfile(abs_p):
                rels.append(os.path.relpath(abs_p, str(out_dir_abs)).replace('\\', '/'))
    return sorted(set(rels))


def _ensure_zip(out_dir_abs: str, zip_name: str, rels: list[str]) -> str | None:
    if not out_dir_abs or not os.path.isdir(out_dir_abs):
        return None
    if not rels:
        return None
    zip_abs = os.path.join(out_dir_abs, zip_name)
    try:
        if not os.path.isfile(zip_abs):
            build_zip_from_files(out_dir_abs, rels, zip_abs)
        return zip_abs if os.path.isfile(zip_abs) else None
    except Exception as e:
        logger.warning('[pregenerate] %s failed: %s', zip_name, e)
        return None


def _register_runtime_output(result_payload: dict[str, Any], path: str | None, name: str) -> None:
    """Register orchestration artifacts (PDF/ZIP) into the same outputs manifest contract."""
    if not path:
        return
    abs_path = _output_abs(path)
    if not abs_path:
        return

    outputs = result_payload.setdefault('outputs', [])
    if not isinstance(outputs, list):
        outputs = []
        result_payload['outputs'] = outputs

    out_dir = result_payload.get('output_dir') or (result_payload.get('stats') or {}).get('output_dir') or ''
    out_dir_abs = _output_abs(out_dir) if out_dir else ''
    url_prefix = str(result_payload.get('output_url_prefix') or (result_payload.get('stats') or {}).get('output_url_prefix') or '')

    try:
        rel_path = os.path.relpath(abs_path, out_dir_abs).replace('\\', '/') if out_dir_abs else os.path.basename(abs_path)
    except Exception:
        rel_path = os.path.basename(abs_path)

    entry = {
        'name': name,
        'path': abs_path,
        'rel_path': rel_path,
        'url': f'{url_prefix}{rel_path}' if url_prefix else '',
    }

    replaced = False
    for idx, item in enumerate(outputs):
        if isinstance(item, dict) and item.get('name') == name:
            outputs[idx] = entry
            replaced = True
            break
    if not replaced:
        outputs.append(entry)


def _run_task_generate_prescription_impl(
    task_id: str,
    params: dict[str, Any],
    image_path: str,
    keep_input_file: bool = False,
    path_mode_meta: dict[str, str] | None = None,
    alg_job_id: Any = None,
):
    """RQ worker entrypoint: run the long prescription generation task.

    Responsibilities:
      - Domain (0-90%): generate_prescription
      - Orchestration (90-100%): PDF report + ZIP bundles + optional cleanup

    Web/API layer communicates only through Redis progress_manager.
    """

    output_base = _output_abs(str(params.get('output_root') or 'resources/output'))
    staging_root = os.path.join(output_base, '.staging', task_id)
    task_params = dict(params)
    task_params['output_root'] = staging_root
    out_dir_abs = ''
    final_out_dir = ''
    scope = cancellation_scope(lambda: progress_manager.is_cancel_requested(task_id))
    scope_entered = False

    def cb(pct: int | None, msg: str, stage_idx: int | None = None):
        raise_if_cancelled(msg)
        progress_manager.update(task_id, progress=pct, message=msg, stage_idx=stage_idx)

    if alg_job_id is None:
        alg_job_id = bypass_create_job(
            algorithm_key="uav_multispectral_fertilizer_prescription",
            caller_task_id=task_id,
            input_summary={"image_path": os.path.basename(image_path or '')},
        )
    bypass_start_job(alg_job_id, external_task_id=task_id)

    try:
        scope.__enter__()
        scope_entered = True
        res = generate_prescription(progress_callback=cb, multi_band_path=image_path, **task_params)
        raise_if_cancelled('处方内核完成')

        # Ensure sidecar files exist for download pack endpoints.
        try:
            force_group_sidecars(res.get('output_dir') or res.get('stats', {}).get('output_dir'))
        except Exception as e:
            logger.warning('force_group_sidecars failed: %s', e)

        out_dir = res.get('output_dir') or (res.get('stats') or {}).get('output_dir') or ''
        out_dir_abs = _output_abs(out_dir) if out_dir else ''

        # ---------------- Orchestration layer (90%-100%) ----------------
        pregenerate = os.environ.get('PREGENERATE_ALL_ARTIFACTS', '1') == '1'
        zip_bundles: dict[str, str] = {}

        if pregenerate and out_dir_abs and os.path.isdir(out_dir_abs):
            # 92%: PDF report
            cb(92, '渲染高级农田长势分析报告 (PDF)...', 5)
            try:
                rep_info = generate_analysis_report_from_stats(
                    result=res,
                    stats=(res.get('stats') or {}),
                    output_dir=out_dir_abs,
                )
                if isinstance(rep_info, dict) and rep_info.get('report_path') and os.path.isfile(rep_info['report_path']):
                    zip_bundles['analysis_report_pdf'] = _output_abs(rep_info['report_path'])
            except Exception as e:
                logger.warning('[pregenerate] report failed: %s', e)

            # 96%: project_all.zip (everything except nested zips)
            cb(96, '压缩全部产物及处方图 (生成 ZIP 包)...', 6)
            project_rels = _collect_rels_for_project_zip(out_dir_abs)
            project_zip = _ensure_zip(out_dir_abs, 'project_all.zip', project_rels)
            if project_zip:
                zip_bundles['project_all'] = project_zip

            # 99%: rasters_all.zip (HD rasters bundle)
            cb(99, '生成高清栅格打包 (rasters_all.zip)...', 6)
            rasters_rels = _collect_rels_for_rasters_zip(out_dir_abs)
            rasters_zip = _ensure_zip(out_dir_abs, 'rasters_all.zip', rasters_rels)
            if rasters_zip:
                zip_bundles['rasters_all'] = rasters_zip

        # Keep payload compatible with /api/progress consumers: include stats + outputs
        result_payload: dict[str, Any] = {
            **res,
            'output_dir_abs': out_dir_abs,
            'stats': res.get('stats') or {},
            'outputs': res.get('outputs') or (res.get('stats') or {}).get('outputs') or [],
        }

        # Keep orchestration artifacts in manifest so downstream payload assembly is manifest-driven.
        _register_runtime_output(result_payload, zip_bundles.get('analysis_report_pdf'), 'analysis_report_pdf')
        _register_runtime_output(result_payload, zip_bundles.get('project_all'), 'project_all_zip')
        _register_runtime_output(result_payload, zip_bundles.get('rasters_all'), 'rasters_all_zip')

        # Attach created bundles to payload for UI/manifest consumption (if enabled)
        if zip_bundles:
            result_payload.setdefault('zip_bundles', {})
            # store as abs paths; API can transform to URLs if needed
            result_payload['zip_bundles'].update(zip_bundles)

        if path_mode_meta:
            out_subdir = str(path_mode_meta.get('output_subdir') or '').strip()
            if not out_subdir:
                out_subdir = os.path.basename(os.path.normpath(out_dir_abs)) if out_dir_abs else ''
            result_payload.update({
                'input_file_path_abs': _output_abs(path_mode_meta.get('input_file_path_abs')),
                'requested_output_folder_abs': _output_abs(path_mode_meta.get('requested_output_folder_abs')),
                'output_folder_abs': _output_abs(path_mode_meta.get('requested_output_folder_abs')),
                'output_subdir': out_subdir,
            })

        raise_if_cancelled('验证输出')
        if not out_dir_abs or not os.path.isdir(out_dir_abs):
            raise RuntimeError('[OUTPUT_DIR_MISSING] M3M staging output directory is unavailable')
        final_out_dir = os.path.join(output_base, os.path.basename(out_dir_abs))
        result_payload = atomic_promote_task_directory(
            out_dir_abs,
            final_out_dir,
            result_payload,
            extra_replacements=((f'.staging/{task_id}/', ''), (f'.staging\\{task_id}\\', '')),
        )
        out_dir_abs = final_out_dir
        safe_remove_task_path(staging_root, allowed_root=output_base)
        raise_if_cancelled('发布结果')

        progress_manager.finish(task_id, result_payload)
        if progress_manager.is_cancel_requested(task_id):
            safe_remove_task_path(final_out_dir, allowed_root=output_base)
            progress_manager.mark_cancelled(task_id)
            return None

        # Bypass write: alg schema
        _artifacts = []
        for _btype, _bpath in (result_payload.get('zip_bundles') or {}).items():
            if _bpath and os.path.isfile(_bpath):
                _artifacts.append({
                    "type": _btype,
                    "file_name": os.path.basename(_bpath),
                    "storage_uri": _bpath,
                    "mime_type": "application/zip",
                    "is_primary": _btype in ("project_all", "project_all_zip"),
                })
        _rep_path = (result_payload.get('zip_bundles') or {}).get('analysis_report_pdf')
        if _rep_path and os.path.isfile(_rep_path):
            _artifacts.append({
                "type": "analysis_report_pdf",
                "file_name": os.path.basename(_rep_path),
                "storage_uri": _rep_path,
                "mime_type": "application/pdf",
                "is_primary": True,
            })
        bypass_complete_job(
            alg_job_id,
            algorithm_key="uav_multispectral_fertilizer_prescription",
            task_id=task_id,
            artifacts=_artifacts,
            result_summary={
                "output_dir": out_dir_abs,
                "index_type": result_payload.get("index_type"),
            },
        )
        try:
            if out_dir_abs and os.path.isdir(out_dir_abs):
                _summary = make_summary_json(
                    algorithm_key="uav_multispectral_fertilizer_prescription",
                    alg_job_id=alg_job_id,
                    external_task_id=task_id,
                    result_type="prescription_map",
                    artifacts=_artifacts,
                )
                import json as _json
                with open(os.path.join(out_dir_abs, "summary.json"), "w", encoding="utf-8") as _sf:
                    _json.dump(_summary, _sf, ensure_ascii=False)
        except Exception:
            pass

    except TaskCancelled as e:
        logger.info('Task %s cancelled: %s', task_id, e)
        for candidate in (final_out_dir, staging_root):
            try:
                safe_remove_task_path(candidate, allowed_root=output_base)
            except (OSError, ValueError):
                pass
        progress_manager.mark_cancelled(task_id, str(e))
        bypass_cancel_job(alg_job_id, message=str(e))
        return None
    except Exception as e:
        logger.exception('Task %s crashed', task_id)
        progress_manager.fail(task_id, str(e))
        bypass_fail_job(alg_job_id, error_message=str(e), error_code="TASK_CRASHED")
        app_env = str(os.environ.get("SMART_ENV", os.environ.get("APP_ENV", "development"))).strip().lower()
        if app_env in {"production", "prod"}:
            raise
    finally:
        if scope_entered:
            scope.__exit__(None, None, None)
        if not keep_input_file:
            state = progress_manager.get(task_id) or {}
            if str(state.get('status') or '').lower() in {'cancelled', 'canceled'}:
                input_parent = os.path.dirname(image_path or '')
                try:
                    if os.path.basename(input_parent).startswith(('task_', 'path_merge_', 'pending_')):
                        safe_remove_task_path(input_parent, allowed_root=os.path.dirname(input_parent))
                except (OSError, ValueError):
                    pass


def run_task_generate_prescription(
    task_id: str,
    params: dict[str, Any],
    image_path: str,
    keep_input_file: bool = False,
    path_mode_meta: dict[str, str] | None = None,
    alg_job_id: Any = None,
):
    """RQ entrypoint with production RSS supervision and legacy dev behavior."""

    if alg_job_id is None:
        alg_job_id = bypass_create_job(
            algorithm_key="uav_multispectral_fertilizer_prescription",
            caller_task_id=task_id,
            input_summary={"image_path": os.path.basename(image_path or '')},
        )
    call_args = (task_id, params, image_path)
    call_kwargs = {
        "keep_input_file": keep_input_file,
        "path_mode_meta": path_mode_meta,
        "alg_job_id": alg_job_id,
    }
    app_env = str(os.environ.get("SMART_ENV", os.environ.get("APP_ENV", "development"))).strip().lower()
    if app_env not in {"production", "prod"}:
        return _run_task_generate_prescription_impl(*call_args, **call_kwargs)

    require_production_resource_configuration()
    contract = MemoryExecutionContract.from_environment()
    timeout_seconds = float(os.environ.get("RQ_JOB_TIMEOUT", os.environ.get("RQ_DEFAULT_TIMEOUT", "3600")))
    with TemporaryRasterWorkspace(
        root=os.environ["SMART_RASTER_TEMP_ROOT"],
        prefix="m3m_watchdog_",
        required_bytes=4096,
        temp_contract=TempStorageContract.from_environment(),
    ) as workspace:
        result = run_callable_with_memory_watchdog(
            _run_task_generate_prescription_impl,
            args=call_args,
            kwargs=call_kwargs,
            memory_limit_bytes=contract.budget_bytes,
            workspace=workspace.path,
            timeout_seconds=timeout_seconds,
            cancel_check=lambda: progress_manager.is_cancel_requested(task_id),
        )
    if result.cancelled:
        progress_manager.mark_cancelled(task_id)
        bypass_cancel_job(alg_job_id)
        return None
    if result.over_budget:
        message = (
            f"[MEMORY_BUDGET_EXCEEDED] M3M heavy child terminated; "
            f"peak_rss={result.peak_rss_bytes} budget={contract.budget_bytes}"
        )
        progress_manager.fail(task_id, message)
        raise MemoryBudgetExceeded(message)
    if result.timed_out:
        message = "[HEAVY_JOB_TERMINATED] M3M heavy child exceeded its task timeout"
        progress_manager.fail(task_id, message)
        raise HeavyJobTerminated(message)
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else f"exit={result.returncode}"
        message = f"[HEAVY_JOB_TERMINATED] M3M heavy child failed: {detail}"
        progress_manager.fail(task_id, message)
        raise HeavyJobTerminated(message)
