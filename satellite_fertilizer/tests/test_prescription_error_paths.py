import json
import os
import sys
import types
from datetime import datetime

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

import web_app
from prescription_service import generate_prescription, generate_prescription_service
import prescription_service
import rx_service
import sam_runtime
from config import PrescriptionError
from dji_prescription_contract import write_machine_geotiff
from processing import generate_nfoa_prescription
from rx_service import PrescriptionEngine, fetch_and_clip_sentinel2_stac, _extract_quality_metrics
from rx_service import check_sentinel2_availability, get_pure_geometry, _validate_dates


def _create_three_band_tif(path: str) -> None:
    profile = {
        'driver': 'GTiff',
        'height': 16,
        'width': 16,
        'count': 3,
        'dtype': 'uint16',
        'crs': 'EPSG:4326',
        'transform': from_origin(120.0, 31.0, 0.0001, 0.0001),
    }
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(np.ones((16, 16), dtype=np.uint16), 1)
        dst.write(np.ones((16, 16), dtype=np.uint16), 2)
        dst.write(np.ones((16, 16), dtype=np.uint16), 3)


def _create_one_band_tif(path: str, *, with_crs: bool) -> None:
    profile = {
        'driver': 'GTiff',
        'height': 16,
        'width': 16,
        'count': 1,
        'dtype': 'uint16',
        'transform': from_origin(120.0, 31.0, 0.0001, 0.0001),
    }
    if with_crs:
        profile['crs'] = 'EPSG:4326'
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(np.ones((16, 16), dtype=np.uint16), 1)


def _create_three_band_key_tif(path: str, *, with_crs: bool) -> None:
    profile = {
        'driver': 'GTiff',
        'height': 16,
        'width': 16,
        'count': 3,
        'dtype': 'float32',
        'transform': from_origin(120.0, 31.0, 0.0001, 0.0001),
    }
    if with_crs:
        profile['crs'] = 'EPSG:4326'
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(np.full((16, 16), 0.15, dtype=np.float32), 1)
        dst.write(np.full((16, 16), 0.2, dtype=np.float32), 2)
        dst.write(np.full((16, 16), 0.5, dtype=np.float32), 3)
        dst.set_band_description(1, 'red')
        dst.set_band_description(2, 'rededge')
        dst.set_band_description(3, 'nir')


def _aoi_polygon() -> dict:
    return {
        'type': 'Polygon',
        'coordinates': [[
            [120.0, 30.9984],
            [120.0016, 30.9984],
            [120.0016, 31.0],
            [120.0, 31.0],
            [120.0, 30.9984],
        ]],
    }


def test_parse_band_mapping_json_requires_object():
    raw = json.dumps([1, 2, 3])
    with pytest.raises(PrescriptionError) as ei:
        web_app._parse_band_mapping_json(raw)
    assert ei.value.code == 'BAND_MAPPING_INVALID'


def test_resolve_red_re_nir_mapping_manual_out_of_range(tmp_path):
    tif_path = tmp_path / 'three_band.tif'
    _create_three_band_tif(str(tif_path))
    with pytest.raises(PrescriptionError) as ei:
        web_app._resolve_red_re_nir_mapping(
            str(tif_path),
            manual_mapping={'red': 8, 'rededge': 9, 'nir': 10},
        )
    assert ei.value.code == 'BAND_MAPPING_INVALID'


def test_generate_prescription_service_band_mapping_invalid(tmp_path):
    tif_path = tmp_path / 'three_band_for_service.tif'
    _create_three_band_tif(str(tif_path))
    out_tif = tmp_path / 'rx_out.tif'

    with pytest.raises(PrescriptionError) as ei:
        generate_prescription_service(
            input_tif=str(tif_path),
            output_tif=str(out_tif),
            band_mapping={'rededge': 99, 'nir': 100},
        )
    assert ei.value.code == 'BAND_MAPPING_INVALID'


def test_high_cloud_qualitative_reference_allows_empty_valid_mask(monkeypatch, tmp_path):
    tif_path = tmp_path / 'three_band_high_cloud.tif'
    _create_three_band_tif(str(tif_path))
    engine = PrescriptionEngine(temp_dir=str(tmp_path))

    def _fake_generate_nfoa_prescription(red, nir, rededge, **kwargs):
        shape = np.asarray(red).shape
        rx_cont = np.zeros(shape, dtype=np.float32)
        rx_exec = np.zeros(shape, dtype=np.float32)
        zone_map = np.zeros(shape, dtype=np.uint8)
        valid_mask = np.zeros(shape, dtype=bool)
        diagnostics = {
            'index_policy': {'strategy': 'wheat', 'primary_index': 'ndre'},
            'execution_policy': {'zone_count': 3, 'zone_ratio_thresholds': [0.95, 1.05]},
        }
        return rx_cont, rx_exec, zone_map, valid_mask, True, diagnostics

    monkeypatch.setattr(rx_service, 'generate_nfoa_prescription', _fake_generate_nfoa_prescription)

    aoi = {
        'type': 'Polygon',
        'coordinates': [[
            [120.0, 30.998],
            [120.001, 30.998],
            [120.001, 31.0],
            [120.0, 31.0],
            [120.0, 30.998],
        ]],
    }
    result = engine.process_and_generate_prescription(
        raw_tif_path=str(tif_path),
        output_prefix='high_cloud_reference',
        crop_geojson=aoi,
        crop_type='wheat',
        output_mode='qualitative',
        quality_decision={
            'final_mode': 'qualitative',
            'reasons': ['field_cloud_mask_too_high', 'cloud_cover_exceeded'],
            'field_cloud_mask': {
                'enabled': True,
                'field_cloud_ratio': 0.9772,
                'valid_non_cloud_ratio': 0.0228,
                'masked_ratio': 0.9772,
                'quality_valid_ratio': 0.0228,
            },
        },
        task_id='unit_high_cloud',
        scene_id='S2C_51STR_20250427_0_L2A',
    )

    assert result['mode'] == 'qualitative'
    assert result['allow_quant'] is False
    assert result['prescription_zip_path'] is None
    assert os.path.isfile(result['prescription_tif_path'])
    assert result['mode_decision']['decision_trace']['final_allow_quant'] is False
    assert 'valid_mask_empty_reference' in result['mode_decision']['reasons']
    assert result['statistics']['total_area_mu'] > 0


def test_generate_prescription_legacy_kernel_guard_disabled_raises(monkeypatch):
    monkeypatch.delenv('ALLOW_LEGACY_PRESCRIPTION_KERNEL', raising=False)
    with pytest.raises(PrescriptionError) as ei:
        generate_prescription(multi_band_path='fake.tif')
    assert ei.value.code == 'DEPRECATED_LEGACY_KERNEL'


def test_generate_prescription_delegates_to_unified_service(monkeypatch, tmp_path):
    monkeypatch.setenv('ALLOW_LEGACY_PRESCRIPTION_KERNEL', '1')
    captured = {}

    def _fake_generate_prescription_service(*args, **kwargs):
        captured['kwargs'] = dict(kwargs)
        output_tif = str(kwargs.get('output_tif') or args[1])
        return {
            'status': 'success',
            'output_file': output_tif,
            'preview_file': output_tif,
            'statistics': {'total_area_mu': 12.3},
            'nitrogen_statistics': {'avg_n_kg_ha': 10.0},
            'recommendation_summary': {'recommended_product_kg_mu': 15.0},
            'recommendation_units': {'recommended_product_kg_mu': 'kg product/mu'},
            'mode_decision': {'final_mode': 'quantitative'},
            'prescription_zip_path': output_tif.replace('.tif', '.zip'),
            'cloud_outputs': {'urls': {'prescription_tif_url': '/mock/rx.tif'}},
        }

    monkeypatch.setattr(prescription_service, 'generate_prescription_service', _fake_generate_prescription_service)

    result = generate_prescription(
        multi_band_path='fake_input.tif',
        output_root=str(tmp_path),
        Ns=100.0,
        DAT=30,
        band_order='R,G,B,RE,NIR',
    )

    assert result.get('warning') == 'legacy_compat_delegated_to_engine'
    assert result.get('fertilizer_f_tif')
    assert result.get('output_dir')
    assert isinstance(result.get('stats'), dict)
    assert (result.get('stats') or {}).get('legacy_compat_mode') == 'engine_delegate'
    assert (result.get('stats') or {}).get('legacy_band_order_raw') == 'R,G,B,RE,NIR'
    assert (result.get('stats') or {}).get('legacy_band_mapping_resolved') == {'red': 1, 'rededge': 4, 'nir': 5}
    assert (captured.get('kwargs') or {}).get('band_mapping') == {'red': 1, 'rededge': 4, 'nir': 5}
    assert isinstance(result.get('outputs'), list)


def test_generate_prescription_delegate_reports_progress_messages(monkeypatch, tmp_path):
    monkeypatch.setenv('ALLOW_LEGACY_PRESCRIPTION_KERNEL', '1')
    progress_events = []

    def _fake_generate_prescription_service(*args, **kwargs):
        output_tif = str(kwargs.get('output_tif') or args[1])
        return {
            'status': 'success',
            'output_file': output_tif,
            'preview_file': output_tif,
            'statistics': {},
            'nitrogen_statistics': {},
            'recommendation_summary': {},
            'recommendation_units': {},
            'mode_decision': {'final_mode': 'quantitative'},
            'prescription_zip_path': output_tif.replace('.tif', '.zip'),
            'cloud_outputs': {'urls': {}},
        }

    monkeypatch.setattr(prescription_service, 'generate_prescription_service', _fake_generate_prescription_service)

    def _progress(pct, msg, stage):
        progress_events.append((pct, str(msg), stage))

    generate_prescription(
        multi_band_path='fake_input.tif',
        output_root=str(tmp_path),
        Ns=100.0,
        DAT=30,
        band_order='R,G,B,RE,NIR',
        progress_callback=_progress,
    )

    assert progress_events
    assert any('兼容入口已切换至统一内核' in m for _, m, _ in progress_events)
    assert any(p == 90 for p, _, _ in progress_events)


def test_legacy_parse_band_order_mapping_success_and_auto_cases():
    assert prescription_service._legacy_parse_band_order_to_mapping('AUTO') is None
    assert prescription_service._legacy_parse_band_order_to_mapping('') is None
    assert prescription_service._legacy_parse_band_order_to_mapping('nir,re,r') == {'red': 3, 'rededge': 2, 'nir': 1}


@pytest.mark.parametrize('band_order', ['R,G,B,NIR', 'R,G,B,RE', 'G,B,RE,NIR'])
def test_legacy_parse_band_order_mapping_missing_key_raises(band_order):
    with pytest.raises(PrescriptionError) as ei:
        prescription_service._legacy_parse_band_order_to_mapping(band_order)
    assert ei.value.code == 'BAND_IDENTIFY_FAILED'


def test_generate_prescription_delegate_band_order_missing_key_raises(monkeypatch):
    monkeypatch.setenv('ALLOW_LEGACY_PRESCRIPTION_KERNEL', '1')
    with pytest.raises(PrescriptionError) as ei:
        generate_prescription(multi_band_path='fake_input.tif', band_order='R,G,B,NIR')
    assert ei.value.code == 'BAND_IDENTIFY_FAILED'


def test_generate_prescription_legacy_delegate_off_still_blocks_old_kernel(monkeypatch):
    monkeypatch.setenv('ALLOW_LEGACY_PRESCRIPTION_KERNEL', '1')
    monkeypatch.setenv('LEGACY_COMPAT_DELEGATE', '0')
    monkeypatch.delenv('ALLOW_LEGACY_KERNEL_EXECUTION', raising=False)

    with pytest.raises(PrescriptionError) as ei:
        generate_prescription(multi_band_path='fake_input.tif')

    assert ei.value.code == 'DEPRECATED_LEGACY_KERNEL'


def test_generate_prescription_legacy_delegate_off_with_explicit_allow_enters_old_path(monkeypatch):
    monkeypatch.setenv('ALLOW_LEGACY_PRESCRIPTION_KERNEL', '1')
    monkeypatch.setenv('LEGACY_COMPAT_DELEGATE', '0')
    monkeypatch.setenv('ALLOW_LEGACY_KERNEL_EXECUTION', '1')

    # fake_input.tif 不存在，若进入旧路径应抛 FileNotFoundError，而不是 deprecated guard。
    with pytest.raises(FileNotFoundError):
        generate_prescription(multi_band_path='fake_input.tif')


def test_generate_prescription_service_crs_missing_raises_prescription_error(tmp_path):
    tif_path = tmp_path / 'one_band_no_crs.tif'
    _create_one_band_tif(str(tif_path), with_crs=False)
    out_tif = tmp_path / 'rx_out_no_crs.tif'

    with pytest.raises(PrescriptionError) as ei:
        generate_prescription_service(input_tif=str(tif_path), output_tif=str(out_tif))
    assert ei.value.code == 'INPUT_CRS_MISSING'


def test_generate_prescription_service_band_count_insufficient_raises_prescription_error(tmp_path):
    tif_path = tmp_path / 'one_band_with_crs.tif'
    _create_one_band_tif(str(tif_path), with_crs=True)
    out_tif = tmp_path / 'rx_out_one_band.tif'

    with pytest.raises(PrescriptionError) as ei:
        generate_prescription_service(input_tif=str(tif_path), output_tif=str(out_tif))
    assert ei.value.code == 'BAND_COUNT_INSUFFICIENT'


def test_generate_prescription_service_requires_red_key_in_mapping(tmp_path):
    tif_path = tmp_path / 'three_band_with_crs.tif'
    _create_three_band_tif(str(tif_path))
    out_tif = tmp_path / 'rx_out_mapping_missing_red.tif'

    with pytest.raises(PrescriptionError) as ei:
        generate_prescription_service(
            input_tif=str(tif_path),
            output_tif=str(out_tif),
            band_mapping={'rededge': 2, 'nir': 3},
        )
    assert ei.value.code == 'BAND_MAPPING_INVALID'


def test_generate_prescription_service_engine_delegate_with_manual_band_mapping(monkeypatch, tmp_path):
    tif_path = tmp_path / 'three_band_delegate_manual.tif'
    _create_three_band_tif(str(tif_path))
    out_tif = tmp_path / 'rx_delegate_manual.tif'

    calls: dict[str, object] = {'engine_called': 0, 'band_mapping': None}

    class _FakeEngine:
        def __init__(self, temp_dir):
            self.temp_dir = temp_dir

        @staticmethod
        def _resolve_nitrogen_percent(_fertilizer_type, _nitrogen_percent):
            return 46.0

        def process_and_generate_prescription(self, *_args, **kwargs):
            calls['engine_called'] += 1
            calls['band_mapping'] = dict(kwargs.get('band_mapping') or {})
            output_prefix = kwargs.get('output_prefix') or _args[1]
            out_path = os.path.join(self.temp_dir, os.path.basename(str(output_prefix)) + '.tif')
            write_machine_geotiff(
                out_path,
                np.full((2, 2), 10.0, dtype=np.float32),
                from_origin(120.0, 31.0, 0.0001, 0.0001),
                'EPSG:4326',
            )
            return {
                'prescription_tif_path': out_path,
                'statistics': {},
                'nitrogen_statistics': {},
                'recommendation_summary': {},
                'recommendation_units': {},
            }

    monkeypatch.setattr(prescription_service, 'PrescriptionEngine', _FakeEngine)

    result = generate_prescription_service(
        input_tif=str(tif_path),
        output_tif=str(out_tif),
        band_mapping={'red': 1, 'rededge': 2, 'nir': 3},
    )

    assert result['status'] == 'success'
    assert calls['engine_called'] == 1
    assert calls['band_mapping'] == {'red': 1, 'rededge': 2, 'nir': 3}


@pytest.mark.parametrize(
    ('detected_tags', 'expected_mapping'),
    [
        (['R', 'RE', 'NIR'], {'red': 1, 'rededge': 2, 'nir': 3}),
        (['', '', ''], {'red': 1, 'rededge': 2, 'nir': 3}),
    ],
)
def test_generate_prescription_service_band_mapping_paths_delegate_to_engine(
    monkeypatch,
    tmp_path,
    detected_tags,
    expected_mapping,
):
    tif_path = tmp_path / f"three_band_delegate_{'_'.join([str(x) for x in detected_tags]) or 'empty'}.tif"
    _create_three_band_tif(str(tif_path))
    out_tif = tmp_path / 'rx_delegate_paths.tif'

    calls: dict[str, object] = {'engine_called': 0, 'band_mapping': None}

    class _FakeEngine:
        def __init__(self, temp_dir):
            self.temp_dir = temp_dir

        @staticmethod
        def _resolve_nitrogen_percent(_fertilizer_type, _nitrogen_percent):
            return 46.0

        def process_and_generate_prescription(self, *_args, **kwargs):
            calls['engine_called'] += 1
            calls['band_mapping'] = dict(kwargs.get('band_mapping') or {})
            output_prefix = kwargs.get('output_prefix') or _args[1]
            out_path = os.path.join(self.temp_dir, os.path.basename(str(output_prefix)) + '.tif')
            write_machine_geotiff(
                out_path,
                np.full((2, 2), 10.0, dtype=np.float32),
                from_origin(120.0, 31.0, 0.0001, 0.0001),
                'EPSG:4326',
            )
            return {
                'prescription_tif_path': out_path,
                'statistics': {},
                'nitrogen_statistics': {},
                'recommendation_summary': {},
                'recommendation_units': {},
            }

    monkeypatch.setattr(prescription_service, 'detect_band_order', lambda _path: list(detected_tags))
    monkeypatch.setattr(prescription_service, 'PrescriptionEngine', _FakeEngine)

    result = generate_prescription_service(input_tif=str(tif_path), output_tif=str(out_tif))

    assert result['status'] == 'success'
    assert calls['engine_called'] == 1
    assert calls['band_mapping'] == expected_mapping


def test_parse_tagged_error_accepts_prescription_error_object():
    err = PrescriptionError('BAND_MAPPING_INVALID', 'band_mapping 非法')
    code, msg = web_app._parse_tagged_error(err)
    assert code == 'BAND_MAPPING_INVALID'
    assert '非法' in msg


def test_merge_mode_decisions_builds_unified_decision_trace():
    scene_decision = {
        'requested_mode': 'quantitative',
        'final_mode': 'qualitative',
        'reasons': ['cloud_cover_exceeded'],
        'degrade_to_qualitative': True,
        'degrade_trigger': 'cloud_cover_exceeded',
        'quality_metrics': {
            'cloud_ratio': 0.41,
            'shadow_ratio': 0.08,
        },
        'decision_trace': {
            'allow_quant_by_quality': False,
            'reasons': ['cloud_cover_exceeded'],
        },
    }
    engine_decision = {
        'final_mode': 'qualitative',
        'reasons': ['dat_stage_disallow_quantitative'],
        'decision_trace': {
            'allow_quant_by_stage': False,
            'reasons': ['dat_stage_disallow_quantitative'],
        },
    }

    merged = web_app._merge_mode_decisions(scene_decision, engine_decision)
    trace = merged.get('decision_trace') or {}
    assert trace.get('allow_quant_by_stage') is False
    assert trace.get('allow_quant_by_quality') is False
    assert trace.get('final_allow_quant') is False
    assert trace.get('degrade_to_qualitative') is True
    assert trace.get('degrade_trigger') == 'cloud_cover_exceeded'
    reasons = set(trace.get('reasons') or [])
    assert 'cloud_cover_exceeded' in reasons
    assert 'dat_stage_disallow_quantitative' in reasons
    assert merged.get('degrade_to_qualitative') is True
    assert merged.get('degrade_trigger') == 'cloud_cover_exceeded'
    assert (merged.get('quality_metrics') or {}).get('cloud_ratio') == 0.41


def test_extract_quality_metrics_from_scene_decision_payload():
    metrics = _extract_quality_metrics(
        {
            'scene_cloud_cover': 32.5,
            'field_cloud_mask': {
                'enabled': True,
                'total_pixels': 100,
                'masked_ratio': 0.33,
                'quality_valid_ratio': 0.67,
                'cloud_ratio': 0.20,
                'shadow_ratio': 0.08,
                'cirrus_ratio': 0.04,
                'snow_ratio': 0.01,
            },
        }
    )
    assert metrics.get('scl_enabled') is True
    assert metrics.get('total_pixels') == 100
    assert metrics.get('cloud_ratio') == 0.2
    assert metrics.get('shadow_ratio') == 0.08
    assert metrics.get('quality_valid_ratio') == 0.67
    assert metrics.get('scene_cloud_cover') == 32.5


def test_engine_crs_missing_raises_prescription_error(tmp_path):
    tif_path = tmp_path / 'three_band_no_crs.tif'
    _create_three_band_key_tif(str(tif_path), with_crs=False)
    engine = PrescriptionEngine(temp_dir=str(tmp_path))
    with pytest.raises(PrescriptionError) as ei:
        engine.process_and_generate_prescription(
            raw_tif_path=str(tif_path),
            output_prefix='rx_no_crs',
            crop_geojson=_aoi_polygon(),
        )
    assert ei.value.code == 'INPUT_CRS_MISSING'


def test_engine_aoi_empty_raises_prescription_error(tmp_path):
    tif_path = tmp_path / 'three_band_ok.tif'
    _create_three_band_key_tif(str(tif_path), with_crs=True)
    engine = PrescriptionEngine(temp_dir=str(tmp_path))
    with pytest.raises(PrescriptionError) as ei:
        engine.process_and_generate_prescription(
            raw_tif_path=str(tif_path),
            output_prefix='rx_aoi_empty',
            crop_geojson={'type': 'Polygon', 'coordinates': []},
        )
    assert ei.value.code in ('AOI_GEOMETRY_EMPTY', 'AOI_GEOMETRY_MISSING', 'AOI_GEOMETRY_UNSUPPORTED')


def test_engine_aoi_not_intersect_raises_prescription_error(tmp_path):
    tif_path = tmp_path / 'three_band_ok_2.tif'
    _create_three_band_key_tif(str(tif_path), with_crs=True)
    engine = PrescriptionEngine(temp_dir=str(tmp_path))
    outside_aoi = {
        'type': 'Polygon',
        'coordinates': [[
            [121.0, 32.0],
            [121.001, 32.0],
            [121.001, 32.001],
            [121.0, 32.001],
            [121.0, 32.0],
        ]],
    }
    with pytest.raises(PrescriptionError) as ei:
        engine.process_and_generate_prescription(
            raw_tif_path=str(tif_path),
            output_prefix='rx_no_intersect',
            crop_geojson=outside_aoi,
        )
    assert ei.value.code == 'AOI_NOT_INTERSECT'


def test_engine_product_dose_invalid_raises_prescription_error(tmp_path):
    tif_path = tmp_path / 'three_band_ok_3.tif'
    _create_three_band_key_tif(str(tif_path), with_crs=True)
    engine = PrescriptionEngine(temp_dir=str(tmp_path))
    with pytest.raises(PrescriptionError) as ei:
        engine.process_and_generate_prescription(
            raw_tif_path=str(tif_path),
            output_prefix='rx_bad_dose',
            crop_geojson=_aoi_polygon(),
            product_dose_kg_mu=0.0,
        )
    assert ei.value.code == 'PRODUCT_DOSE_INVALID'


@pytest.mark.parametrize(
    ('fertilizer_type', 'nitrogen_percent', 'expected_code'),
    [
        ('custom', None, 'NITROGEN_PERCENT_REQUIRED'),
        ('not_supported_type', None, 'FERTILIZER_TYPE_INVALID'),
        ('custom', 0.0, 'NITROGEN_PERCENT_INVALID'),
    ],
)
def test_resolve_nitrogen_percent_raises_prescription_error(
    fertilizer_type,
    nitrogen_percent,
    expected_code,
):
    with pytest.raises(PrescriptionError) as ei:
        PrescriptionEngine._resolve_nitrogen_percent(fertilizer_type, nitrogen_percent)
    assert ei.value.code == expected_code


def test_get_pure_geometry_invalid_input_raises_prescription_error():
    with pytest.raises(PrescriptionError) as ei:
        get_pure_geometry('not-geojson')  # type: ignore[arg-type]
    assert ei.value.code == 'AOI_GEOJSON_INVALID'


@pytest.mark.parametrize(
    ('date_start', 'date_end'),
    [
        ('2026/01/01', '2026-01-02'),
        ('2026-01-03', '2026-01-02'),
    ],
)
def test_validate_dates_invalid_raises_prescription_error(date_start, date_end):
    with pytest.raises(PrescriptionError) as ei:
        _validate_dates(date_start, date_end)
    assert ei.value.code == 'DATE_RANGE_INVALID'


def test_generate_nfoa_invalid_n_ratio_raises_prescription_error():
    arr = np.full((4, 4), 0.2, dtype=np.float32)
    with pytest.raises(PrescriptionError) as ei:
        generate_nfoa_prescription(
            red=arr,
            nir=arr,
            rededge=arr,
            dat=30,
            n_content_ratio=0.0,
            n_target_kg_ha=120.0,
        )
    assert ei.value.code == 'N_CONTENT_RATIO_INVALID'


def test_generate_nfoa_missing_target_raises_prescription_error():
    arr = np.full((4, 4), 0.2, dtype=np.float32)
    with pytest.raises(PrescriptionError) as ei:
        generate_nfoa_prescription(
            red=arr,
            nir=arr,
            rededge=arr,
            dat=30,
            n_content_ratio=0.46,
            n_target_kg_ha=None,
            base_product_kg_mu=None,
        )
    assert ei.value.code == 'N_TARGET_MISSING'


def test_fetch_and_clip_stac_no_scene_raises_prescription_error(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'rioxarray', types.ModuleType('rioxarray'))
    monkeypatch.setitem(sys.modules, 'xarray', types.ModuleType('xarray'))
    monkeypatch.setitem(sys.modules, 'geopandas', types.ModuleType('geopandas'))

    fake_pystac = types.ModuleType('pystac_client')

    class _FakeSearch:
        def items(self):
            return []

    class _FakeClient:
        @staticmethod
        def open(_url, **kwargs):
            class _Catalog:
                @staticmethod
                def search(**_kwargs):
                    return _FakeSearch()

            return _Catalog()

    fake_pystac.Client = _FakeClient
    monkeypatch.setitem(sys.modules, 'pystac_client', fake_pystac)

    aoi = {
        'type': 'Polygon',
        'coordinates': [[
            [120.0, 30.99],
            [120.01, 30.99],
            [120.01, 31.0],
            [120.0, 31.0],
            [120.0, 30.99],
        ]],
    }
    with pytest.raises(PrescriptionError) as ei:
        fetch_and_clip_sentinel2_stac(
            geojson_aoi=aoi,
            date_start='2026-03-01',
            date_end='2026-03-02',
            output_tif_path=str(tmp_path / 'stac_out.tif'),
        )
    assert ei.value.code == 'STAC_SCENE_NOT_FOUND'
    assert '当前筛选条件没有可用 Sentinel-2 影像' in ei.value.user_msg


def test_fetch_and_clip_stac_clip_failed_raises_prescription_error(monkeypatch, tmp_path):
    monkeypatch.setattr(sys.modules['rx_service'], '_materialize_scene_assets', lambda item, keys: {})
    fake_geo = types.ModuleType('geopandas')

    class _FakeGeoDataFrame:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

    fake_geo.GeoDataFrame = _FakeGeoDataFrame
    monkeypatch.setitem(sys.modules, 'geopandas', fake_geo)

    fake_riox = types.ModuleType('rioxarray')

    def _raise_open(*args, **kwargs):
        raise RuntimeError('mock clip fail')

    fake_riox.open_rasterio = _raise_open
    monkeypatch.setitem(sys.modules, 'rioxarray', fake_riox)
    monkeypatch.setitem(sys.modules, 'xarray', types.ModuleType('xarray'))

    fake_pystac = types.ModuleType('pystac_client')

    class _Asset:
        def __init__(self, href):
            self.href = href

    class _Item:
        def __init__(self):
            self.id = 'mock-item'
            self.datetime = None
            self.properties = {'eo:cloud_cover': 10.0}
            self.assets = {
                'red': _Asset('mock://red.tif'),
                'rededge1': _Asset('mock://re.tif'),
                'nir': _Asset('mock://nir.tif'),
            }

    class _FakeSearch:
        def items(self):
            return [_Item()]

    class _FakeClient:
        @staticmethod
        def open(_url, **kwargs):
            class _Catalog:
                @staticmethod
                def search(**_kwargs):
                    return _FakeSearch()

            return _Catalog()

    fake_pystac.Client = _FakeClient
    monkeypatch.setitem(sys.modules, 'pystac_client', fake_pystac)

    aoi = {
        'type': 'Polygon',
        'coordinates': [[
            [120.0, 30.99],
            [120.01, 30.99],
            [120.01, 31.0],
            [120.0, 31.0],
            [120.0, 30.99],
        ]],
    }
    with pytest.raises(PrescriptionError) as ei:
        fetch_and_clip_sentinel2_stac(
            geojson_aoi=aoi,
            date_start='2026-03-01',
            date_end='2026-03-02',
            output_tif_path=str(tmp_path / 'stac_out_clip_fail.tif'),
        )
    assert ei.value.code == 'STAC_CLIP_FAILED'
    assert '无法成功裁剪' in ei.value.user_msg


def test_fetch_and_clip_stac_exposes_scene_policy_segment_in_candidates(monkeypatch, tmp_path):
    monkeypatch.setattr(sys.modules['rx_service'], '_materialize_scene_assets', lambda item, keys: {})
    fake_geo = types.ModuleType('geopandas')

    class _FakeGeoDataFrame:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

    fake_geo.GeoDataFrame = _FakeGeoDataFrame
    monkeypatch.setitem(sys.modules, 'geopandas', fake_geo)

    class _FakeRasterRio:
        def __init__(self, parent):
            self._parent = parent

        def clip(self, *_args, **_kwargs):
            return self._parent

        def reproject_match(self, *_args, **_kwargs):
            return self._parent

        @property
        def crs(self):
            return 'EPSG:4326'

        def transform(self):
            return from_origin(120.0, 31.0, 0.0034, 0.0034)

        def to_raster(self, path, **_kwargs):
            with open(path, 'wb') as f:
                f.write(b'FAKE')

    class _FakeRaster:
        def __init__(self, values):
            self.values = np.asarray(values, dtype=np.float32)
            self.coords = {}

        @property
        def rio(self):
            return _FakeRasterRio(self)

        def copy(self, data=None):
            return _FakeRaster(self.values if data is None else data)

    fake_riox = types.ModuleType('rioxarray')

    def _fake_open_rasterio(*_args, **_kwargs):
        return _FakeRaster(np.full((1, 3, 3), 0.3, dtype=np.float32))

    fake_riox.open_rasterio = _fake_open_rasterio
    monkeypatch.setitem(sys.modules, 'rioxarray', fake_riox)

    fake_xr = types.ModuleType('xarray')

    def _fake_concat(arrays, dim='band'):
        _ = dim
        stacked = np.concatenate([np.asarray(arr.values, dtype=np.float32) for arr in arrays], axis=0)
        return _FakeRaster(stacked)

    fake_xr.concat = _fake_concat
    monkeypatch.setitem(sys.modules, 'xarray', fake_xr)

    fake_pystac = types.ModuleType('pystac_client')

    class _Asset:
        def __init__(self, href):
            self.href = href

    class _Item:
        def __init__(self):
            self.id = 'mock-item-policy'
            self.datetime = datetime(2026, 3, 20)
            self.properties = {'eo:cloud_cover': 12.0}
            self.assets = {
                'red': _Asset('mock://red.tif'),
                'rededge1': _Asset('mock://re.tif'),
                'nir': _Asset('mock://nir.tif'),
            }

        @staticmethod
        def get_self_href():
            return 'mock://item-policy'

    class _FakeSearch:
        def items(self):
            return [_Item()]

    class _FakeClient:
        @staticmethod
        def open(_url, **kwargs):
            class _Catalog:
                @staticmethod
                def search(**_kwargs):
                    return _FakeSearch()

            return _Catalog()

    fake_pystac.Client = _FakeClient
    monkeypatch.setitem(sys.modules, 'pystac_client', fake_pystac)

    import rx_service

    monkeypatch.setattr(
        rx_service,
        '_resolve_scene_policy',
        lambda *args, **kwargs: {
            'age_weight': 3.0,
            'segment': {'dat_min': 35, 'dat_max': 70},
            'notes': 'wheat_jointing_scene',
        },
    )
    monkeypatch.setattr(
        rx_service,
        'validate_geotiff_matches_aoi',
        lambda *_args, **_kwargs: {
            'aoi': {'expected_utm_zone': 51, 'expected_utm_epsg': 32651},
            'tif': {
                'crs': 'EPSG:32651',
                'bounds_wgs84': {'west': 120.0, 'south': 30.99, 'east': 120.01, 'north': 31.0},
                'center_wgs84': {'lon': 120.005, 'lat': 30.995},
            },
        },
    )

    aoi = {
        'type': 'Polygon',
        'coordinates': [[
            [120.0, 30.99],
            [120.01, 30.99],
            [120.01, 31.0],
            [120.0, 31.0],
            [120.0, 30.99],
        ]],
    }
    result = fetch_and_clip_sentinel2_stac(
        geojson_aoi=aoi,
        date_start='2026-03-01',
        date_end='2026-03-31',
        output_tif_path=str(tmp_path / 'stac_scene_policy.tif'),
        crop_type='wheat',
        dat=50,
    )

    assert isinstance(result.get('candidate_scenes'), list)
    assert result['candidate_scenes']
    assert result['candidate_scenes'][0].get('scene_policy_segment') == {'dat_min': 35, 'dat_max': 70}
    assert result['candidate_scenes'][0].get('scene_policy_notes') == 'wheat_jointing_scene'
    assert (result.get('scene_info') or {}).get('scene_policy_segment') == {'dat_min': 35, 'dat_max': 70}


def test_check_sentinel2_availability_dependency_missing_raises_prescription_error(monkeypatch):
    fake_pystac = types.ModuleType('pystac_client')
    # No Client attribute on purpose.
    monkeypatch.setitem(sys.modules, 'pystac_client', fake_pystac)

    aoi = {
        'type': 'Polygon',
        'coordinates': [[
            [120.0, 30.99],
            [120.01, 30.99],
            [120.01, 31.0],
            [120.0, 31.0],
            [120.0, 30.99],
        ]],
    }
    with pytest.raises(PrescriptionError) as ei:
        check_sentinel2_availability(
            geojson_aoi=aoi,
            date_start='2026-03-01',
            date_end='2026-03-02',
            max_cloud_cover=20,
        )
    assert ei.value.code == 'STAC_DEPENDENCY_MISSING'


def test_build_sam_generator_dependency_missing_raises_prescription_error(monkeypatch):
    monkeypatch.setattr(sam_runtime, 'torch', None)
    monkeypatch.setattr(sam_runtime, 'sam_model_registry', None)
    monkeypatch.setattr(sam_runtime, 'SamAutomaticMaskGenerator', None)
    with pytest.raises(PrescriptionError) as ei:
        prescription_service._build_sam_generator()
    assert ei.value.code == 'SAM_DEPENDENCY_MISSING'


def test_vector_extraction_module_calls_migrated_impl(monkeypatch):
    import vector_extraction

    def _fake_impl(*args, **kwargs):
        _ = args
        return {'status': 'ok', 'input_tif': kwargs.get('input_tif')}

    monkeypatch.setattr(vector_extraction, '_process_sr_and_extract_vector_impl', _fake_impl)
    out = vector_extraction.process_sr_and_extract_vector(input_tif='in.tif', output_dir='out')
    assert out.get('status') == 'ok'
    assert out.get('input_tif') == 'in.tif'


def test_vector_extraction_no_prescription_service_reverse_import():
    import vector_extraction

    with open(vector_extraction.__file__, 'r', encoding='utf-8') as f:
        src = f.read()
    assert 'from prescription_service import get_sam_generator' not in src


def test_prescription_service_legacy_impl_delegates_to_vector_module(monkeypatch):
    import vector_extraction

    def _fake_impl(*args, **kwargs):
        _ = args
        return {'status': 'ok', 'input_tif': kwargs.get('input_tif')}

    monkeypatch.setattr(vector_extraction, '_process_sr_and_extract_vector_impl', _fake_impl)
    out = prescription_service._process_sr_and_extract_vector_legacy_impl(input_tif='in.tif', output_dir='out')
    assert out.get('status') == 'ok'
    assert out.get('input_tif') == 'in.tif'


def test_reporting_module_delegate_from_prescription_service(monkeypatch):
    import reporting

    called = {'ok': False}

    def _fake_render(**kwargs):
        called['ok'] = True
        assert kwargs.get('title') == 'demo'
        return None

    monkeypatch.setattr(reporting, 'render_thematic_figure', _fake_render)
    prescription_service.render_thematic_figure(
        data=np.ones((2, 2), dtype=np.float32),
        mask=np.ones((2, 2), dtype=bool),
        pix_area_m2=1.0,
        title='demo',
        unit='kg/ha',
        cmap='viridis',
        output_path='demo.png',
    )
    assert called['ok'] is True


