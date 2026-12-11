from __future__ import annotations

import os
from typing import Callable

import geopandas as gpd
import numpy as np

from config import Config as LegacyConfig
from file_utils import crop_multi_band_by_field_boundary, detect_band_order
from processing import calculate_ndre
from rx_service import PrescriptionEngine
from dji_prescription_contract import kg_per_ha_to_kg_per_mu, kg_per_mu_to_kg_per_ha


def resolve_baseline_product_kg_mu(
    *,
    n_fraction: float,
    Ns: float,
    base_product_kg_mu: float | None,
) -> float:
    if n_fraction <= 0:
        raise ValueError('nitrogen_fraction 必须大于 0')
    if base_product_kg_mu is not None:
        baseline = float(base_product_kg_mu)
        if baseline <= 0:
            raise ValueError('base_product_kg_mu 必须大于 0')
        return baseline
    return kg_per_ha_to_kg_per_mu(float(Ns) / float(n_fraction))


def compute_n_requirement(
    *,
    multi_band_path: str,
    fertilizer_type: str,
    nitrogen_percent: float | None,
    Ns: float,
    DAT: int,
    base_product_kg_mu: float | None = None,
    band_order: str = 'AUTO',
    fallback_boundary_builder: Callable[[str, str], str] | None = None,
):
    """Compute preview-layer N requirement; used by facade-level preview endpoints."""
    cfg = LegacyConfig(
        input_dir=os.path.dirname(multi_band_path),
        output_root='resources/outputs',
        Ns=Ns,
        DAT=DAT,
        multi_band_path=multi_band_path,
        band_order=band_order,
        fertilizer_type=fertilizer_type,
        nitrogen_percent=nitrogen_percent,
        levels=3,
        level_rates=None,
        classification_mode='kmeans',
    )

    if fertilizer_type == 'custom' and nitrogen_percent is None:
        raise ValueError('自定义肥料需提供 nitrogen_percent')

    if os.path.exists('resources/input/faycn.shp'):
        boundary_path = 'resources/input/faycn.shp'
    elif os.path.exists(cfg.field_boundary_path):
        boundary_path = cfg.field_boundary_path
    elif callable(fallback_boundary_builder):
        boundary_path = fallback_boundary_builder(multi_band_path, cfg.output_root)
    else:
        raise ValueError('未找到田块边界，且未提供 fallback boundary builder')

    order = detect_band_order(multi_band_path) if (band_order == 'AUTO' or not band_order) else band_order

    gdf_boundary = gpd.read_file(boundary_path)
    if gdf_boundary.crs is None or gdf_boundary.crs.to_string() != 'EPSG:4326':
        try:
            gdf_boundary = gdf_boundary.to_crs('EPSG:4326')
        except Exception:
            pass
    try:
        if gdf_boundary.crs and gdf_boundary.crs.to_string() == 'EPSG:4326':
            tolerance_deg = 0.5 / 111320.0
            gdf_boundary = gdf_boundary.copy()
            gdf_boundary.geometry = gdf_boundary.geometry.simplify(tolerance_deg, preserve_topology=True)
    except Exception:
        pass

    bands_cropped, ref_transform, ref_crs = crop_multi_band_by_field_boundary(
        multi_band_path, gdf_boundary, band_order=order
    )

    red = bands_cropped.get('red')
    nir = bands_cropped['nir']
    rededge = bands_cropped['rededge']
    ndre = calculate_ndre(nir, rededge).astype(np.float32)
    ndre = np.where(np.isfinite(ndre), ndre, np.nan)
    if not np.isfinite(ndre).any():
        raise ValueError('NDRE 在田块内均为无效值 (NaN/Inf)，无法进行 SI 诊断。')

    baseline_product_kg_mu = resolve_baseline_product_kg_mu(
        n_fraction=float(cfg.nitrogen_fraction),
        Ns=float(Ns),
        base_product_kg_mu=base_product_kg_mu,
    )
    core = PrescriptionEngine._compute_rx_core(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=int(DAT),
        month_hint=None,
        n_target_kg_ha=(
            kg_per_mu_to_kg_per_ha(baseline_product_kg_mu)
            * float(cfg.nitrogen_fraction)
        ),
        n_fraction=float(cfg.nitrogen_fraction),
        smooth_size=5,
    )

    rx_execution_quantized_mu = np.asarray(core['rx_execution_quantized_mu'], dtype=np.float32)
    rx_ha = np.asarray(core['rx_ha'], dtype=np.float32)
    nr_n_kg = np.asarray(core['n_ha'], dtype=np.float32)
    valid_mask = np.asarray(core['valid_mask'], dtype=bool)
    nr_n_kg[~valid_mask] = np.nan
    rx_ha[~valid_mask] = np.nan
    rx_execution_quantized_mu[~valid_mask] = np.nan

    finite = np.isfinite(nr_n_kg) & valid_mask
    if not finite.any():
        raise ValueError('nr_n_kg 在田块内无有效像元 (NaN/Inf)')

    stats = {
        'crop_pixels': int(np.count_nonzero(valid_mask)),
        'allow_quant': bool(core.get('allow_quant', True)),
        'baseline_product_kg_mu': float(baseline_product_kg_mu),
        'baseline_product_kg_ha': kg_per_mu_to_kg_per_ha(baseline_product_kg_mu),
        'nr_min': float(np.nanmin(nr_n_kg[finite])),
        'nr_max': float(np.nanmax(nr_n_kg[finite])),
        'nr_mean': float(np.nanmean(nr_n_kg[finite])),
        'fert_min': float(np.nanmin(rx_ha[finite])),
        'fert_max': float(np.nanmax(rx_ha[finite])),
        'fert_mean': float(np.nanmean(rx_ha[finite])),
        'fert_min_kg_mu': float(np.nanmin(rx_execution_quantized_mu[finite])),
        'fert_max_kg_mu': float(np.nanmax(rx_execution_quantized_mu[finite])),
        'fert_mean_kg_mu': float(np.nanmean(rx_execution_quantized_mu[finite])),
        'ndre_mean': float(np.nanmean(ndre[valid_mask])) if np.isfinite(ndre[valid_mask]).any() else None,
    }

    return nr_n_kg, ref_transform, ref_crs, float(cfg.nitrogen_fraction), stats

