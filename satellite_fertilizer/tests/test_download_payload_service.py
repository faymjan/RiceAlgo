import json
from pathlib import Path
import pytest

from download_payload_service import (
    build_manifest_index,
    collect_shapefile_sidecar_rels,
    collect_download_payload,
    list_prescription_pack_rels,
    load_manifest_index_from_metadata,
    normalize_pack_group,
    resolve_sr_result_links,
    resolve_group_pack_rels,
    resolve_machine_pack_rels,
    resolve_overlay_pack_rels,
    resolve_overlay_pack_rels_from_metadata,
)


def test_build_manifest_index_adds_crop_rice_aliases():
    idx, _stats = build_manifest_index(
        {
            'outputs': [
                {
                    'name': 'rice_fertilizer_prescription_tif',
                    'path': '/tmp/rice_prescription_ms.tif',
                }
            ]
        }
    )

    assert 'rice_fertilizer_prescription_tif' in idx
    assert 'crop_fertilizer_prescription_tif' in idx
    assert idx['crop_fertilizer_prescription_tif']['name'] == 'crop_fertilizer_prescription_tif'


def test_load_manifest_index_from_metadata(tmp_path: Path):
    out_dir = tmp_path / 'task_1'
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        'outputs': {
            'crop_n_requirement_tif': {
                'path': str(out_dir / 'rice_n_req_ms.tif'),
            }
        }
    }
    (out_dir / 'metadata.json').write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')

    idx = load_manifest_index_from_metadata(str(out_dir))
    assert idx.get('crop_n_requirement_tif', {}).get('path', '').endswith('rice_n_req_ms.tif')
    # alias backfill should exist too
    assert 'rice_n_requirement_tif' in idx


def test_collect_download_payload_builds_prescription_main_urls(tmp_path: Path):
    output_base = tmp_path / 'outputs'
    output_base.mkdir(parents=True, exist_ok=True)
    task_dir = output_base / 'task_demo'
    task_dir.mkdir(parents=True, exist_ok=True)

    tif_path = task_dir / 'crop_prescription_ms.tif'
    tif_path.write_bytes(b'FAKE')

    result = {
        'output_dir': str(task_dir),
        'outputs': {
            'crop_fertilizer_prescription_tif': {
                'path': str(tif_path),
            }
        },
    }

    extra, download_groups, zip_bundles = collect_download_payload(
        result,
        output_base_str=str(output_base),
        output_url_prefix='/_out',
    )

    assert extra.get('crop_fertilizer_prescription_tif_abs', '').endswith('crop_prescription_ms.tif')
    assert download_groups.get('prescription_main', {}).get('tif_rel') == 'task_demo/crop_prescription_ms.tif'
    assert download_groups.get('prescription_main', {}).get('tif_url') == '/_out/task_demo/crop_prescription_ms.tif'
    assert isinstance(zip_bundles, dict)


def test_list_prescription_pack_rels_prefers_prescription_tif(tmp_path: Path):
    out_dir = tmp_path / 'task_2'
    (out_dir / 'prescription_tif').mkdir(parents=True, exist_ok=True)
    (out_dir / 'prescription_tif' / 'crop_prescription_ms.tif').write_bytes(b'FAKE')
    (out_dir / 'preview.png').write_bytes(b'PNG')

    rels = list_prescription_pack_rels(str(out_dir))
    assert 'prescription_tif/crop_prescription_ms.tif' in rels
    assert 'preview.png' in rels


def test_resolve_overlay_pack_rels_adds_worldfile(tmp_path: Path):
    out_dir = tmp_path / 'task_3'
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'crop_prescription_ms.tif').write_bytes(b'FAKE')
    (out_dir / 'fertilizer_overlay.png').write_bytes(b'PNG')
    (out_dir / 'fertilizer_overlay.pgw').write_text('1\n0\n0\n-1\n0\n0\n', encoding='utf-8')

    rels = resolve_overlay_pack_rels(str(out_dir), overlay_rel='fertilizer_overlay.png')
    assert 'fertilizer_overlay.png' in rels
    assert 'fertilizer_overlay.pgw' in rels


def test_resolve_machine_pack_rels_uses_manifest_first(tmp_path: Path):
    out_dir = tmp_path / 'task_4'
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'custom' ).mkdir(parents=True, exist_ok=True)
    (out_dir / 'custom' / 'machine.tif').write_bytes(b'FAKE')
    (out_dir / 'custom' / 'machine.tfw').write_text('1\n0\n0\n-1\n0\n0\n', encoding='utf-8')

    rels = resolve_machine_pack_rels(str(out_dir), manifest_rel='custom/machine.tif')
    assert rels == ['custom/machine.tfw', 'custom/machine.tif']


def test_normalize_pack_group_alias_and_invalid():
    assert normalize_pack_group('pres') == 'prescription'
    assert normalize_pack_group('metadata') == 'meta'
    assert normalize_pack_group('machine') == 'prescription_machine'
    with pytest.raises(ValueError):
        normalize_pack_group('unknown_group')


def test_resolve_group_pack_rels_for_meta(tmp_path: Path):
    out_dir = tmp_path / 'task_5'
    (out_dir / 'report').mkdir(parents=True, exist_ok=True)
    (out_dir / 'metadata.json').write_text('{}', encoding='utf-8')
    (out_dir / 'report' / 'analysis_report_ms.pdf').write_bytes(b'%PDF')

    group, rels = resolve_group_pack_rels(str(out_dir), 'meta')
    assert group == 'meta'
    assert rels == ['metadata.json', 'report/analysis_report_ms.pdf']


def test_resolve_overlay_pack_rels_from_metadata_prefers_manifest_path(tmp_path: Path):
    out_dir = tmp_path / 'task_6'
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'custom_overlay.png').write_bytes(b'PNG')
    (out_dir / 'custom_overlay.pgw').write_text('1\n0\n0\n-1\n0\n0\n', encoding='utf-8')
    meta = {
        'outputs': {
            'fertilizer_overlay_png': {
                'path': str(out_dir / 'custom_overlay.png')
            }
        }
    }
    (out_dir / 'metadata.json').write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')

    rels = resolve_overlay_pack_rels_from_metadata(str(out_dir))
    assert 'custom_overlay.png' in rels
    assert 'custom_overlay.pgw' in rels


def test_resolve_sr_result_links_returns_rel_and_url(tmp_path: Path):
    output_base = tmp_path / 'outputs'
    task_dir = output_base / 'sr_task_1'
    task_dir.mkdir(parents=True, exist_ok=True)

    sr_tif = task_dir / 'sr.tif'
    shp = task_dir / 'boundary.shp'
    geojson = task_dir / 'boundary.geojson'
    diag = task_dir / 'diag.geojson'
    for p in (sr_tif, shp, geojson, diag):
        p.write_bytes(b'X')

    links = resolve_sr_result_links(
        {
            'sr_tif_path': str(sr_tif),
            'boundary_shp_path': str(shp),
            'boundary_geojson_path': str(geojson),
            'diagnostic_geojson_path': str(diag),
        },
        output_base_str=str(output_base),
        output_url_prefix='/_out',
    )

    assert links['sr_tif_rel'] == 'sr_task_1/sr.tif'
    assert links['sr_tif_url'] == '/_out/sr_task_1/sr.tif'
    assert links['geojson_rel'] == 'sr_task_1/boundary.geojson'
    assert links['diag_geojson_rel'] == 'sr_task_1/diag.geojson'


def test_collect_shapefile_sidecar_rels(tmp_path: Path):
    out_dir = tmp_path / 'sr_task_2'
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'field_boundary.shp').write_bytes(b'X')
    (out_dir / 'field_boundary.shx').write_bytes(b'X')
    (out_dir / 'field_boundary.dbf').write_bytes(b'X')
    (out_dir / 'field_boundary.prj').write_text('WKT', encoding='utf-8')
    (out_dir / 'field_boundary.geojson').write_text('{}', encoding='utf-8')

    rels = collect_shapefile_sidecar_rels(str(out_dir), str(out_dir / 'field_boundary.shp'))
    assert 'field_boundary.shp' in rels
    assert 'field_boundary.shx' in rels
    assert 'field_boundary.dbf' in rels
    assert 'field_boundary.prj' in rels
    assert 'field_boundary.geojson' not in rels


