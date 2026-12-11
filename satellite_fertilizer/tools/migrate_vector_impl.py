from pathlib import Path
import textwrap

root = Path(__file__).resolve().parents[1]
ps_path = root / 'prescription_service.py'
ve_path = root / 'vector_extraction.py'

ps = ps_path.read_text(encoding='utf-8')
start = ps.find('def _process_sr_and_extract_vector_legacy_impl(')
if start < 0:
    raise RuntimeError('legacy impl start not found')
next_def = ps.find('\ndef process_sr_and_extract_vector(', start)
if next_def < 0:
    raise RuntimeError('process wrapper def not found')
legacy_block = ps[start:next_def]

impl_block = legacy_block.replace(
    'def _process_sr_and_extract_vector_legacy_impl(',
    'def _process_sr_and_extract_vector_impl(',
    1,
)
impl_block = impl_block.replace(
    "ok_msg = f'SAM运行成功，设备={_sam_runtime_device}' if sam_used else 'SAM运行完成，但实例过滤后无有效田块，已触发回退分割'",
    "ok_msg = f\"SAM运行成功，设备={_get_sam_runtime_device()}\" if sam_used else 'SAM运行完成，但实例过滤后无有效田块，已触发回退分割'",
)
impl_block = impl_block.replace('mask_generator = get_sam_generator()', 'mask_generator = _get_sam_generator()')

vector_content = textwrap.dedent('''\
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import shapes
from shapely.geometry import MultiPolygon, Polygon, box, mapping
from shapely.geometry import shape as shp_shape

from config import APP_LOGGER_NAMESPACE, PrescriptionError
from file_utils import detect_band_order
from processing import apply_display_super_resolution

try:
    import scipy.ndimage as ndi
    from skimage.filters import threshold_otsu, scharr
except Exception:  # pragma: no cover
    ndi = None
    threshold_otsu = None
    scharr = None

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None

APP_LOGGER = logging.getLogger(APP_LOGGER_NAMESPACE).getChild('vector_extraction')


def _get_sam_generator():
    from prescription_service import get_sam_generator

    return get_sam_generator()


def _get_sam_runtime_device() -> str:
    try:
        import prescription_service as _ps

        return str(getattr(_ps, '_sam_runtime_device', 'cpu'))
    except Exception:
        return 'cpu'


''') + impl_block + '\n\n' + textwrap.dedent('''\
def process_sr_and_extract_vector(
    input_tif: str,
    output_dir: str,
    scale_factor: int = 4,
    regularization_preset: str = 'standard',
    opening_iterations: int = 3,
    min_area_ratio: float = 0.01,
    max_area_ratio: float = 0.30,
    compactness_min: float = 0.12,
    elongation_max: float = 8.0,
    rectangularity_min: float = 0.30,
    edge_texture_factor: float = 0.65,
    veg_mask_percentile: float | None = None,
    sam_veg_keep_ratio: float | None = None,
    output_format: str = 'shp',
) -> dict[str, Any]:
    """Dedicated vector extraction entry delegating to the migrated in-module implementation."""
    return _process_sr_and_extract_vector_impl(
        input_tif=input_tif,
        output_dir=output_dir,
        scale_factor=scale_factor,
        regularization_preset=regularization_preset,
        opening_iterations=opening_iterations,
        min_area_ratio=min_area_ratio,
        max_area_ratio=max_area_ratio,
        compactness_min=compactness_min,
        elongation_max=elongation_max,
        rectangularity_min=rectangularity_min,
        edge_texture_factor=edge_texture_factor,
        veg_mask_percentile=veg_mask_percentile,
        sam_veg_keep_ratio=sam_veg_keep_ratio,
        output_format=output_format,
    )
''')

ve_path.write_text(vector_content, encoding='utf-8')

wrapper = textwrap.dedent('''\
def _process_sr_and_extract_vector_legacy_impl(
    input_tif: str,
    output_dir: str,
    scale_factor: int = 4,
    regularization_preset: str = 'standard',
    opening_iterations: int = 3,
    min_area_ratio: float = 0.01,
    max_area_ratio: float = 0.30,
    compactness_min: float = 0.12,
    elongation_max: float = 8.0,
    rectangularity_min: float = 0.30,
    edge_texture_factor: float = 0.65,
    veg_mask_percentile: float | None = None,
    sam_veg_keep_ratio: float | None = None,
    output_format: str = 'shp',
) -> dict[str, Any]:
    """Compatibility shim: delegate legacy vector extraction implementation to `vector_extraction`."""
    from vector_extraction import _process_sr_and_extract_vector_impl

    return _process_sr_and_extract_vector_impl(
        input_tif=input_tif,
        output_dir=output_dir,
        scale_factor=scale_factor,
        regularization_preset=regularization_preset,
        opening_iterations=opening_iterations,
        min_area_ratio=min_area_ratio,
        max_area_ratio=max_area_ratio,
        compactness_min=compactness_min,
        elongation_max=elongation_max,
        rectangularity_min=rectangularity_min,
        edge_texture_factor=edge_texture_factor,
        veg_mask_percentile=veg_mask_percentile,
        sam_veg_keep_ratio=sam_veg_keep_ratio,
        output_format=output_format,
    )


''')

ps_new = ps[:start] + wrapper + ps[next_def + 1:]
ps_path.write_text(ps_new, encoding='utf-8')
print('migrated')

