import json
import os
import sys
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import tasks
from tasks import _write_unified_metadata


def _write_tif(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        'w',
        driver='GTiff',
        width=4,
        height=4,
        count=1,
        dtype='float32',
        crs='EPSG:4326',
        transform=from_origin(120.0, 31.0, 0.001, 0.001),
    ) as dst:
        dst.write(np.ones((1, 4, 4), dtype=np.float32))


def test_write_unified_metadata_persists_quality_degrade_trace(tmp_path):
    out_dir = tmp_path / 'out'
    cfg = {
        'fertilizer_type': 'urea',
        'DAT': 30,
        'crop_type': 'rice',
        'Ns': 120.0,
    }
    rx_res = {
        'agronomy_config_version': 'v-test',
        'agronomy_threshold_snapshot': {'k': 1.0},
    }
    result_payload = {
        'mode': 'qualitative',
        'allow_quant': False,
        'statistics': {'total_area_mu': 10.0},
        'index_type': 'NDRE_BLEND_NDVI',
        'crop_strategy': 'wheat',
        'primary_index_policy': {
            'crop_type': 'wheat',
            'strategy': 'wheat',
            'primary_index': 'ndre_blend_ndvi',
        },
        'prescription_file': 'demo.tif',
        'prescription_zip_file': None,
        'mode_decision': {
            'execution_state': 'qualitative_reference',
            'confidence': 'low',
            'quantitative_score': 42.0,
            'quantitative_score_adjusted': 39.5,
            'degrade_to_qualitative': True,
            'degrade_trigger': 'cloud_cover_exceeded',
            'reasons': ['cloud_cover_exceeded'],
            'quality_metrics': {
                'cloud_ratio': 0.31,
                'shadow_ratio': 0.09,
                'cirrus_ratio': 0.03,
                'snow_ratio': 0.0,
                'masked_ratio': 0.43,
                'quality_valid_ratio': 0.57,
                'scene_cloud_cover': 34.8,
            },
        },
    }

    _write_unified_metadata(str(out_dir), 'input.tif', cfg, rx_res, result_payload)

    meta_path = out_dir / 'metadata.json'
    assert meta_path.exists()
    payload = json.loads(meta_path.read_text(encoding='utf-8'))
    result = payload.get('result') or {}
    q = payload.get('quality_trace') or {}
    assert result.get('index_type') == 'NDRE_BLEND_NDVI'
    assert result.get('crop_strategy') == 'wheat'
    assert (result.get('primary_index_policy') or {}).get('primary_index') == 'ndre_blend_ndvi'
    assert q.get('degrade_to_qualitative') is True
    assert q.get('degrade_trigger') == 'cloud_cover_exceeded'
    assert q.get('cloud_ratio') == 0.31
    assert q.get('shadow_ratio') == 0.09
    assert q.get('quality_valid_ratio') == 0.57


def test_task_finishes_only_after_metadata_summary_and_artifacts_are_ready(monkeypatch, tmp_path):
    output_root = tmp_path / 'outputs'
    image_path = tmp_path / 'input.tif'
    image_path.write_bytes(b'input')
    task_id = 'finish_order'
    observed = {'finish_called': False}

    def fake_generate(_image_path, output_tif, **_kwargs):
        _write_tif(Path(output_tif))
        return {
            'output_file': output_tif,
            'prescription_zip_path': '',
            'statistics': {'total_area_mu': 1.0},
            'mode': 'qualitative',
            'allow_quant': False,
            'mode_decision': {'final_mode': 'qualitative'},
        }

    class FakeProgress:
        def update(self, *_args, **_kwargs):
            return None

        def finish(self, _task_id, result):
            out_dir = output_root / f'task_{task_id}'
            assert (out_dir / 'metadata.json').is_file()
            assert (out_dir / 'result_metadata.json').is_file()
            assert (out_dir / 'summary.json').is_file()
            assert os.path.isfile(result['prescription_file'])
            assert result['artifacts'][0]['type'] == 'prescription_tif'
            observed['finish_called'] = True

        def fail(self, *_args, **_kwargs):
            raise AssertionError('task should not fail after successful finalization')

    monkeypatch.setattr(tasks, 'generate_prescription_service', fake_generate)
    monkeypatch.setattr(tasks, 'progress_manager', FakeProgress())
    monkeypatch.setattr(tasks, '_PERSISTENCE_BACKEND', 'none')
    monkeypatch.setattr(tasks, '_RUNTIME_BYPASS_AVAILABLE', False)

    tasks.run_task_generate_prescription(
        task_id,
        {
            'output_root': str(output_root),
            'fertilizer_type': 'urea',
            'Ns': 100,
            'DAT': 30,
            'crop_type': 'rice',
            'output_mode': 'qualitative',
        },
        str(image_path),
        keep_input_file=True,
    )

    assert observed['finish_called'] is True


def test_runtime_persistence_complete_failure_marks_task_failed_before_finish(monkeypatch, tmp_path):
    output_root = tmp_path / 'outputs'
    image_path = tmp_path / 'input.tif'
    image_path.write_bytes(b'input')
    task_id = 'runtime_complete_failure'
    observed = {'finish_called': False, 'fail_message': ''}

    def fake_generate(_image_path, output_tif, **_kwargs):
        _write_tif(Path(output_tif))
        return {
            'output_file': output_tif,
            'prescription_zip_path': '',
            'statistics': {'total_area_mu': 1.0},
            'mode': 'qualitative',
            'allow_quant': False,
            'mode_decision': {'final_mode': 'qualitative'},
        }

    class FakeProgress:
        def update(self, *_args, **_kwargs):
            return None

        def finish(self, *_args, **_kwargs):
            observed['finish_called'] = True

        def fail(self, _task_id, error_msg):
            observed['fail_message'] = str(error_msg)

    monkeypatch.setattr(tasks, 'generate_prescription_service', fake_generate)
    monkeypatch.setattr(tasks, 'progress_manager', FakeProgress())
    monkeypatch.setattr(tasks, '_PERSISTENCE_BACKEND', 'runtime_db')
    monkeypatch.setattr(tasks, '_RUNTIME_BYPASS_AVAILABLE', True)
    monkeypatch.setattr(tasks, 'bypass_create_job', lambda **_kwargs: 'runtime-job-1')
    monkeypatch.setattr(tasks, 'bypass_start_job', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(tasks, 'bypass_complete_job', lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('runtime complete failed')))
    monkeypatch.setattr(tasks, 'bypass_fail_job', lambda *_args, **_kwargs: None)

    tasks.run_task_generate_prescription(
        task_id,
        {
            'output_root': str(output_root),
            'fertilizer_type': 'urea',
            'Ns': 100,
            'DAT': 30,
            'crop_type': 'rice',
            'output_mode': 'qualitative',
        },
        str(image_path),
        keep_input_file=True,
    )

    assert observed['finish_called'] is False
    assert 'runtime complete failed' in observed['fail_message']

