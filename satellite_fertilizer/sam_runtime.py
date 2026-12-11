from __future__ import annotations

import os
import threading
from typing import Any, cast

from config import PrescriptionError

# Importing torch alone contributes a large fixed RSS cost on Windows.  SAM is
# an optional vector-extraction artifact and is not needed by the satellite
# NFOA prescription request, so defer both dependencies until SAM is invoked.
_UNLOADED = object()
torch: Any = _UNLOADED
SamAutomaticMaskGenerator: Any = _UNLOADED
sam_model_registry: Any = _UNLOADED

_sam_mask_generator = None
_sam_runtime_device = 'cpu'
_sam_lock = threading.Lock()


def _load_sam_dependencies() -> None:
    global torch, SamAutomaticMaskGenerator, sam_model_registry
    if torch is not _UNLOADED:
        return
    try:
        import torch as torch_module
    except Exception:  # pragma: no cover
        torch_module = None
    try:
        from segment_anything import (
            SamAutomaticMaskGenerator as generator_class,
            sam_model_registry as model_registry,
        )
    except Exception:  # pragma: no cover
        generator_class = None
        model_registry = None
    torch = torch_module
    SamAutomaticMaskGenerator = generator_class
    sam_model_registry = model_registry


def _detect_worker_count() -> int:
    for key in ('GUNICORN_WORKERS', 'WEB_CONCURRENCY', 'UVICORN_WORKERS'):
        raw = str(os.environ.get(key, '')).strip()
        if not raw:
            continue
        try:
            return max(1, int(raw))
        except Exception:
            continue
    return 1


def build_sam_generator():
    if torch is _UNLOADED:
        _load_sam_dependencies()
    if torch is None or sam_model_registry is None or SamAutomaticMaskGenerator is None:
        raise PrescriptionError('SAM_DEPENDENCY_MISSING', 'SAM 依赖未安装（torch / segment-anything）。')

    base_dir = os.path.dirname(os.path.abspath(__file__))
    checkpoint_path = os.environ.get('SAM_CHECKPOINT_PATH', '').strip()
    if not checkpoint_path:
        checkpoint_path = os.path.join(base_dir, 'models', 'sam_vit_b_01ec64.pth')
    if not os.path.exists(checkpoint_path):
        raise PrescriptionError('SAM_CHECKPOINT_NOT_FOUND', f'找不到 SAM 权重文件: {checkpoint_path}')

    device = 'cuda' if torch.cuda.is_available() else 'cpu'
    registry = cast(dict[str, Any], sam_model_registry)
    generator_cls = cast(Any, SamAutomaticMaskGenerator)
    sam = registry['vit_b'](checkpoint=checkpoint_path)
    sam.to(device=device)
    generator = generator_cls(
        model=sam,
        points_per_side=32,
        pred_iou_thresh=0.85,
        stability_score_thresh=0.90,
        crop_n_layers=1,
        crop_n_points_downscale_factor=2,
        min_mask_region_area=100,
    )
    return generator, device


def get_sam_generator():
    """Return SAM generator with explicit multi-worker policy and lazy, thread-safe init."""
    global _sam_mask_generator, _sam_runtime_device
    worker_count = _detect_worker_count()
    if worker_count > 1 and os.environ.get('SAM_ALLOW_MULTI_WORKER', '0') != '1':
        raise PrescriptionError(
            'SAM_MULTI_WORKER_FORBIDDEN',
            '检测到多 worker 部署。默认仅支持单 worker SAM（请设置 workers=1），或显式设置 SAM_ALLOW_MULTI_WORKER=1 以继续。',
        )

    load_mode = str(os.environ.get('SAM_LOAD_MODE', 'singleton')).strip().lower()
    if load_mode == 'per_request':
        generator, device = build_sam_generator()
        _sam_runtime_device = device
        return generator

    if _sam_mask_generator is None:
        with _sam_lock:
            if _sam_mask_generator is None:
                _sam_mask_generator, _sam_runtime_device = build_sam_generator()
    return _sam_mask_generator


def get_sam_runtime_device() -> str:
    return str(_sam_runtime_device or 'cpu')

