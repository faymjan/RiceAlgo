import logging
import os
import json
import time
import threading
import sys as _sys
from typing import Any

_sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from progress_manager import progress_manager
from prescription_service import generate_prescription_service
from config import TASK_LOGGER_NAMESPACE, TASK_QUEUE_NAME
from rx_request_normalizer import normalize_unified_rx_params as _normalize_unified_rx_params_shared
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
    cancellation_scope,
    raise_if_cancelled,
    safe_remove_task_path,
)

logger = logging.getLogger(TASK_LOGGER_NAMESPACE)

_PERSISTENCE_BACKEND = str(os.environ.get('PERSISTENCE_BACKEND', 'none')).strip().lower() or 'none'
if _PERSISTENCE_BACKEND not in {'none', 'runtime_db'}:
    raise RuntimeError(
        f"[PERSISTENCE_BACKEND_INVALID] PERSISTENCE_BACKEND={_PERSISTENCE_BACKEND!r}，仅支持 runtime_db 或 none。"
    )

_RUNTIME_BYPASS_AVAILABLE = False
if _PERSISTENCE_BACKEND == 'runtime_db':
    try:
        from algorithm_runtime.alg_bypass import (
            bypass_create_job, bypass_start_job, bypass_progress,
            bypass_complete_job, bypass_fail_job, bypass_cancel_job, make_summary_json,
        )
        _RUNTIME_BYPASS_AVAILABLE = True
    except Exception as _runtime_exc:
        raise RuntimeError(
            '[PERSISTENCE_RUNTIME_UNAVAILABLE] PERSISTENCE_BACKEND=runtime_db，'
            f'但 algorithm_runtime.alg_bypass 导入失败: {_runtime_exc}'
        ) from _runtime_exc
else:
    def bypass_create_job(**_): return None  # type: ignore
    def bypass_start_job(*_, **__): return None  # type: ignore
    def bypass_progress(*_, **__): return None  # type: ignore
    def bypass_complete_job(*_, **__): return None  # type: ignore
    def bypass_fail_job(*_, **__): return None  # type: ignore
    def bypass_cancel_job(*_, **__): return None  # type: ignore

    def make_summary_json(**kwargs):  # type: ignore
        return {
            'algorithm_key': kwargs.get('algorithm_key'),
            'alg_job_id': kwargs.get('alg_job_id'),
            'external_task_id': kwargs.get('external_task_id'),
            'result_type': kwargs.get('result_type'),
            'output_mode': kwargs.get('output_mode'),
            'artifacts': kwargs.get('artifacts') or [],
            'persistence_backend': 'none',
        }


def _runtime_persistence_required() -> bool:
    return _PERSISTENCE_BACKEND == 'runtime_db'


def _normalize_unified_rx_params(params: dict[str, Any]) -> dict[str, Any]:
    return _normalize_unified_rx_params_shared(params, default_output_root='resources/outputs')


def _get_redis_url() -> str | None:
    url = os.environ.get('REDIS_URL') or os.environ.get('SMART_RICE_REDIS_URL')
    url = (url or '').strip()
    return url or None


def _use_rq() -> bool:
    return _get_redis_url() is not None


def _require_redis_queue() -> bool:
    """Forbid the unsafe thread fallback in production unless explicitly overridden."""
    configured = os.environ.get('REQUIRE_REDIS_QUEUE')
    if configured is not None:
        return str(configured).strip().lower() in {'1', 'true', 'yes', 'on'}
    app_env = str(os.environ.get('SMART_ENV', os.environ.get('APP_ENV', 'development'))).strip().lower()
    return app_env in {'production', 'prod'}


def enqueue_generate_prescription(
    *,
    task_id: str,
    params: dict[str, Any],
    img_path: str,
    keep_input_file: bool = False,
    path_mode_meta: dict[str, Any] | None = None,
    runner,
) -> str:
    """Enqueue task with RQ when available; otherwise use in-process thread."""
    if _use_rq():
        from redis import Redis  # type: ignore
        from rq import Queue  # type: ignore

        redis_conn = Redis.from_url(_get_redis_url())
        q = Queue(name=TASK_QUEUE_NAME, connection=redis_conn)
        q.enqueue(
            runner,
            task_id,
            params,
            img_path,
            keep_input_file=keep_input_file,
            path_mode_meta=path_mode_meta,
            job_id=task_id,
        )
        return task_id

    if _require_redis_queue():
        raise RuntimeError('[REDIS_REQUIRED] 未配置 REDIS_URL；生产环境重型栅格任务禁止在 API 进程内线程回退执行。')

    logger.warning('REDIS_URL 未配置，任务 %s 使用进程内线程回退执行；高并发时可能影响 API 响应。', task_id)

    threading.Thread(
        target=runner,
        args=(task_id, params, img_path),
        kwargs={'keep_input_file': keep_input_file, 'path_mode_meta': path_mode_meta},
        daemon=True,
    ).start()
    return task_id


def cancel_queued_job(task_id: str) -> bool:
    """Cancel an RQ job only before execution; running jobs observe the token."""

    if not _use_rq():
        return False
    try:
        from redis import Redis  # type: ignore
        from rq.job import Job  # type: ignore

        job = Job.fetch(task_id, connection=Redis.from_url(_get_redis_url()))
        if str(job.get_status(refresh=True) or '').lower() in {'queued', 'deferred', 'scheduled'}:
            job.cancel()
            return True
    except Exception:
        return False
    return False


def _output_abs(path: str | None) -> str:
    if not path:
        return ''
    return os.path.realpath(os.path.abspath(path))


def _write_unified_metadata(out_dir: str, image_path: str, cfg: dict[str, Any], rx_res: dict[str, Any], result_payload: dict[str, Any]) -> None:
    os.makedirs(out_dir, exist_ok=True)
    mode_decision = dict(result_payload.get('mode_decision') or {})
    quality_metrics = dict(mode_decision.get('quality_metrics') or {}) if isinstance(mode_decision.get('quality_metrics'), dict) else {}
    meta = {
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime()),
        'pipeline': 'unified_prescription_kernel',
        'inputs': {
            'image_path': _output_abs(image_path),
            'fertilizer_type': cfg.get('fertilizer_type'),
            'DAT': cfg.get('DAT'),
            'crop_type': cfg.get('crop_type', 'rice'),
            'region_code': cfg.get('region_code'),
            'Ns': cfg.get('Ns'),
        },
        'result': {
            'mode': result_payload.get('mode'),
            'allow_quant': result_payload.get('allow_quant'),
            'index_type': result_payload.get('index_type'),
            'crop_strategy': result_payload.get('crop_strategy') or '',
            'primary_index_policy': result_payload.get('primary_index_policy') or {},
            'statistics': result_payload.get('statistics') or {},
            'prescription_file': result_payload.get('prescription_file'),
            'prescription_zip_file': result_payload.get('prescription_zip_file'),
            'cloud_outputs': result_payload.get('cloud_outputs') or {},
        },
        'quality_trace': {
            'execution_state': mode_decision.get('execution_state'),
            'confidence': mode_decision.get('confidence'),
            'quantitative_score': mode_decision.get('quantitative_score'),
            'quantitative_score_adjusted': mode_decision.get('quantitative_score_adjusted'),
            'degrade_to_qualitative': bool(mode_decision.get('degrade_to_qualitative', False)),
            'degrade_trigger': mode_decision.get('degrade_trigger'),
            'reasons': mode_decision.get('reasons') or [],
            'cloud_ratio': quality_metrics.get('cloud_ratio'),
            'shadow_ratio': quality_metrics.get('shadow_ratio'),
            'cirrus_ratio': quality_metrics.get('cirrus_ratio'),
            'snow_ratio': quality_metrics.get('snow_ratio'),
            'masked_ratio': quality_metrics.get('masked_ratio'),
            'quality_valid_ratio': quality_metrics.get('quality_valid_ratio'),
            'scene_cloud_cover': quality_metrics.get('scene_cloud_cover'),
        },
        'agronomy_config_version': rx_res.get('agronomy_config_version'),
        'crop_calibration': rx_res.get('crop_calibration') or {},
        'agronomy_threshold_snapshot': rx_res.get('agronomy_threshold_snapshot') or {},
    }
    with open(os.path.join(out_dir, 'metadata.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)


def _assert_required_file_readable(path: str, *, label: str, geotiff: bool = False) -> None:
    abs_path = _output_abs(path)
    if not abs_path or not os.path.isfile(abs_path):
        raise RuntimeError(f'[ARTIFACT_MISSING] {label} 文件不存在: {abs_path or path}')
    if geotiff:
        try:
            import rasterio  # type: ignore
            with rasterio.open(abs_path) as src:
                if int(src.count) <= 0 or int(src.width) <= 0 or int(src.height) <= 0:
                    raise RuntimeError(f'{label} GeoTIFF 尺寸或波段数非法')
        except Exception as exc:
            raise RuntimeError(f'[ARTIFACT_UNREADABLE] {label} GeoTIFF 无法读取: {abs_path}; {exc}') from exc
        return
    try:
        with open(abs_path, 'rb') as f:
            f.read(1)
    except Exception as exc:
        raise RuntimeError(f'[ARTIFACT_UNREADABLE] {label} 文件无法读取: {abs_path}; {exc}') from exc


def _build_artifacts_for_result(result_payload: dict[str, Any]) -> list[dict[str, Any]]:
    tif = _output_abs(str(result_payload.get('prescription_file') or ''))
    zip_path = _output_abs(str(result_payload.get('prescription_zip_file') or ''))
    mode = str(result_payload.get('mode') or '').strip().lower()
    _assert_required_file_readable(tif, label='prescription_tif', geotiff=True)
    if mode == 'quantitative' and zip_path:
        _assert_required_file_readable(zip_path, label='prescription_zip')

    artifacts: list[dict[str, Any]] = [{
        'type': 'prescription_tif',
        'file_name': os.path.basename(tif),
        'storage_uri': tif,
        'mime_type': 'image/tiff',
        'is_primary': True,
    }]
    if zip_path and os.path.isfile(zip_path):
        artifacts.append({
            'type': 'prescription_zip',
            'file_name': os.path.basename(zip_path),
            'storage_uri': zip_path,
            'mime_type': 'application/zip',
        })
    return artifacts


def _write_result_metadata(out_dir: str, task_id: str, image_path: str, result_payload: dict[str, Any], artifacts: list[dict[str, Any]]) -> str:
    if not out_dir or not os.path.isdir(out_dir):
        raise RuntimeError(f'[OUTPUT_DIR_MISSING] 输出目录不存在: {out_dir}')
    files = {
        str(a.get('type') or f'artifact_{i}'): {
            'file_name': a.get('file_name'),
            'storage_uri': a.get('storage_uri'),
            'mime_type': a.get('mime_type'),
            'is_primary': bool(a.get('is_primary', False)),
        }
        for i, a in enumerate(artifacts)
    }
    meta = {
        'algorithm_id': 'satellite_fertilizer',
        'algorithm_version': '0.1.0',
        'task_id': task_id,
        'status': 'success',
        'created_at': None,
        'finished_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
        'input_summary': {'image_path': os.path.basename(image_path or '')},
        'result_summary': {k: v for k, v in result_payload.items() if not k.endswith('_abs') and k not in ('stats',)},
        'metrics': result_payload.get('stats') or {},
        'quality': (result_payload.get('mode_decision') or {}) if isinstance(result_payload.get('mode_decision'), dict) else {},
        'files': files,
        'warnings': [],
        'persistence_backend': _PERSISTENCE_BACKEND,
    }
    path = os.path.join(out_dir, 'result_metadata.json')
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    _assert_required_file_readable(path, label='result_metadata_json')
    return path


def _complete_runtime_persistence(alg_job_id: Any, task_id: str, out_dir: str, result_payload: dict[str, Any], artifacts: list[dict[str, Any]]) -> Any:
    if not _runtime_persistence_required():
        return None
    if alg_job_id is None:
        raise RuntimeError('[PERSISTENCE_JOB_ID_MISSING] runtime_db 已启用，但任务 job_id 为空。')
    return bypass_complete_job(
        alg_job_id,
        algorithm_key='satellite_fertilizer_prescription',
        task_id=task_id,
        artifacts=artifacts,
        result_summary={
            'output_dir': out_dir,
            'index_type': result_payload.get('index_type'),
            'mode': result_payload.get('mode'),
        },
        output_mode=result_payload.get('mode'),
    )


def _write_summary_json(out_dir: str, alg_job_id: Any, task_id: str, result_payload: dict[str, Any], artifacts: list[dict[str, Any]]) -> str:
    summary = make_summary_json(
        algorithm_key='satellite_fertilizer_prescription',
        alg_job_id=alg_job_id,
        external_task_id=task_id,
        result_type='satellite_prescription',
        output_mode=result_payload.get('mode'),
        artifacts=artifacts,
    )
    if not isinstance(summary, dict):
        raise RuntimeError('[SUMMARY_INVALID] make_summary_json 必须返回 JSON 对象。')
    summary.setdefault('persistence_backend', _PERSISTENCE_BACKEND)
    path = os.path.join(out_dir, 'summary.json')
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    _assert_required_file_readable(path, label='summary_json')
    return path


def _run_task_generate_prescription_impl(
    task_id: str,
    params: dict[str, Any],
    image_path: str,
    keep_input_file: bool = False,
    path_mode_meta: dict[str, str] | None = None,
    alg_job_id: Any = None,
):
    """RQ worker entrypoint: run unified prescription kernel only."""

    output_root = _output_abs(str(params.get('output_root') or 'resources/outputs'))
    out_dir = ''
    scope = cancellation_scope(lambda: progress_manager.is_cancel_requested(task_id))
    scope_entered = False

    def cb(pct: int | None, msg: str, stage_idx: int | None = None):
        raise_if_cancelled(msg)
        progress_manager.update(task_id, progress=pct, message=msg, stage_idx=stage_idx)

    try:
        scope.__enter__()
        scope_entered = True
        if alg_job_id is None:
            alg_job_id = bypass_create_job(
            algorithm_key="satellite_fertilizer_prescription",
            caller_task_id=task_id,
            input_summary={"image_path": os.path.basename(image_path or '')},
            )
        if _runtime_persistence_required() and alg_job_id is None:
            raise RuntimeError('[PERSISTENCE_JOB_ID_MISSING] runtime_db 已启用，但 bypass_create_job 未返回 job_id。')
        bypass_start_job(alg_job_id, external_task_id=task_id)

        cfg = _normalize_unified_rx_params(params)
        cb(8, '统一处方内核初始化...', 1)

        output_root = _output_abs(str(cfg['output_root']))
        if path_mode_meta:
            out_dir = os.path.join(output_root, 'input', f'task_{task_id}')
        else:
            out_dir = os.path.join(output_root, f'task_{task_id}')
        os.makedirs(out_dir, exist_ok=True)
        output_tif = os.path.join(out_dir, f'RX_{task_id}.tif')

        cb(22, '统一内核进行 RE/NIR 波段识别与处方计算...', 2)
        rx_res = generate_prescription_service(
            image_path,
            output_tif,
            fertilizer_type=str(cfg['fertilizer_type']),
            nitrogen_percent=cfg.get('nitrogen_percent'),
            dat=int(cfg['DAT']),
            product_dose_kg_mu=cfg.get('R_product'),
            ns_kg_ha=float(cfg['Ns']),
            output_mode=str(cfg.get('output_mode') or 'quantitative'),
            crop_geojson=cfg.get('crop_geojson'),
            band_mapping=cfg.get('band_mapping'),
            crop_type=str(cfg.get('crop_type') or 'rice'),
            region_code=cfg.get('region_code'),
            dose_control_mode=cfg.get('dose_control_mode', 'AUTO'),
            min_rate_kg_per_mu=cfg.get('min_rate_kg_per_mu'),
            max_rate_kg_per_mu=cfg.get('max_rate_kg_per_mu'),
            min_rate_jin_per_mu=cfg.get('min_rate_jin_per_mu'),
            max_rate_jin_per_mu=cfg.get('max_rate_jin_per_mu'),
        )
        raise_if_cancelled('统一处方内核完成')

        output_file = _output_abs(str(rx_res.get('output_file') or output_tif))
        zip_file = _output_abs(str(rx_res.get('prescription_zip_path') or ''))
        result_payload: dict[str, Any] = {
            'message': '统一处方内核处理完成',
            'statistics': rx_res.get('statistics') or {},
            'index_type': rx_res.get('index_type', 'NDRE'),
            'crop_strategy': rx_res.get('crop_strategy') or '',
            'primary_index_policy': rx_res.get('primary_index_policy') or {},
            'mode': rx_res.get('mode', cfg.get('output_mode', 'quantitative')),
            'allow_quant': bool(rx_res.get('allow_quant', True)),
            'mode_decision': rx_res.get('mode_decision') or {},
            'crop_type': rx_res.get('crop_type', cfg.get('crop_type', 'rice')),
            'agronomy_config_version': rx_res.get('agronomy_config_version'),
            'agronomy_threshold_snapshot': rx_res.get('agronomy_threshold_snapshot') or {},
            'diagnosis_layer': rx_res.get('diagnosis_layer') or {},
            'execution_layer': rx_res.get('execution_layer') or {},
            'prescription_semantics': rx_res.get('prescription_semantics') or {},
            'output_dir': out_dir,
            'output_dir_abs': _output_abs(out_dir),
            'prescription_file': output_file,
            'prescription_zip_file': zip_file,
            'cloud_outputs': rx_res.get('cloud_outputs') or {},
            'outputs': [x for x in [output_file, zip_file] if x],
            'region_code': cfg.get('region_code'),
            'crop_calibration': rx_res.get('crop_calibration') or {},
            'stats': {
                'output_dir': out_dir,
                'statistics': rx_res.get('statistics') or {},
                'index_type': rx_res.get('index_type', 'NDRE'),
                'crop_strategy': rx_res.get('crop_strategy') or '',
                'primary_index_policy': rx_res.get('primary_index_policy') or {},
                'mode': rx_res.get('mode', cfg.get('output_mode', 'quantitative')),
                'allow_quant': bool(rx_res.get('allow_quant', True)),
                'mode_decision': rx_res.get('mode_decision') or {},
                'agronomy_config_version': rx_res.get('agronomy_config_version'),
                'agronomy_threshold_snapshot': rx_res.get('agronomy_threshold_snapshot') or {},
                'diagnosis_layer': rx_res.get('diagnosis_layer') or {},
                'execution_layer': rx_res.get('execution_layer') or {},
                'prescription_semantics': rx_res.get('prescription_semantics') or {},
            },
        }

        if path_mode_meta:
            output_subdir = os.path.relpath(out_dir, output_root).replace('\\', '/')
            result_payload.update({
                'input_file_path_abs': _output_abs(path_mode_meta.get('input_file_path_abs')),
                'requested_output_folder_abs': _output_abs(path_mode_meta.get('requested_output_folder_abs')),
                'output_folder_abs': _output_abs(out_dir),
                'output_subdir': output_subdir,
            })

        cb(92, '校验处方产物...', 5)
        artifacts = _build_artifacts_for_result(result_payload)
        cb(94, '写入任务元数据...', 5)
        _write_unified_metadata(out_dir, image_path, cfg, rx_res, result_payload)
        result_metadata_path = _write_result_metadata(out_dir, task_id, image_path, result_payload, artifacts)
        cb(96, '登记平台结果...', 5)
        raise_if_cancelled('登记平台结果')
        persistence_result = _complete_runtime_persistence(alg_job_id, task_id, out_dir, result_payload, artifacts)
        raise_if_cancelled('发布结果')
        summary_path = _write_summary_json(out_dir, alg_job_id, task_id, result_payload, artifacts)
        result_payload['result_metadata_file'] = _output_abs(result_metadata_path)
        result_payload['summary_file'] = _output_abs(summary_path)
        result_payload['artifacts'] = artifacts
        result_payload['persistence'] = {
            'backend': _PERSISTENCE_BACKEND,
            'runtime_available': bool(_RUNTIME_BYPASS_AVAILABLE),
            'complete_result': persistence_result if isinstance(persistence_result, (dict, list, str, int, float, bool, type(None))) else str(persistence_result),
        }
        cb(99, '结果登记完成，准备发布成功状态...', 6)
        progress_manager.finish(task_id, result_payload)

    except TaskCancelled as e:
        logger.info('Task %s cancelled: %s', task_id, e)
        try:
            safe_remove_task_path(out_dir, allowed_root=output_root)
        except (OSError, ValueError):
            pass
        progress_manager.mark_cancelled(task_id, str(e))
        bypass_cancel_job(alg_job_id, message=str(e))
        return None
    except Exception as e:
        logger.exception('Task %s crashed', task_id)
        progress_manager.fail(task_id, str(e))
        try:
            bypass_fail_job(alg_job_id, error_message=str(e), error_code="TASK_CRASHED")
        except Exception as persist_fail_err:
            logger.exception('Task %s runtime failure registration failed: %s', task_id, persist_fail_err)
        app_env = str(os.environ.get("SMART_ENV", os.environ.get("APP_ENV", "development"))).strip().lower()
        if app_env in {"production", "prod"}:
            raise
    finally:
        if scope_entered:
            scope.__exit__(None, None, None)
        if not keep_input_file:
            try:
                if image_path and os.path.isfile(image_path):
                    os.remove(image_path)
            except Exception as cleanup_err:
                logger.warning('Task %s cleanup failed for %s: %s', task_id, image_path, cleanup_err)
        parent_dir = os.path.dirname(image_path or '')
        if parent_dir:
            base_name = os.path.basename(parent_dir)
            if base_name.startswith(('path_merge_', 'pending_')):
                try:
                    os.rmdir(parent_dir)
                except OSError:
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
            algorithm_key="satellite_fertilizer_prescription",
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
        prefix="satellite_watchdog_",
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
            f"[MEMORY_BUDGET_EXCEEDED] Satellite heavy child terminated; "
            f"peak_rss={result.peak_rss_bytes} budget={contract.budget_bytes}"
        )
        progress_manager.fail(task_id, message)
        raise MemoryBudgetExceeded(message)
    if result.timed_out:
        message = "[HEAVY_JOB_TERMINATED] Satellite heavy child exceeded its task timeout"
        progress_manager.fail(task_id, message)
        raise HeavyJobTerminated(message)
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else f"exit={result.returncode}"
        message = f"[HEAVY_JOB_TERMINATED] Satellite heavy child failed: {detail}"
        progress_manager.fail(task_id, message)
        raise HeavyJobTerminated(message)
