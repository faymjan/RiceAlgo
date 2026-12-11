"""Audit-only independent reference checks for the three prescription chains.

These tests independently verify the written formula chain and the three P0
correctness fixes.  Historical defect values remain recorded in the audit
fixtures; current production assertions must match the corrected references.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]


def _service_python(service: str, source: str) -> dict:
    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
    completed = subprocess.run(
        [sys.executable, "-c", source],
        cwd=REPO_ROOT / service,
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return json.loads(completed.stdout)


def _rgb_reference(red: float, green: float, blue: float) -> dict[str, float]:
    # Preserve the production contract's float32 arithmetic while deriving every
    # value independently from the published/project formulas.
    source = np.asarray([red, green, blue], dtype=np.float32).reshape(3, 1, 1)
    total = np.sum(source, axis=0) + 1e-6
    r, g, b = (band / total for band in source)
    x = r - b
    exg = 2.0 * g - r - b
    agb_g_m2 = np.clip((705.61 * x**2 - 3450.2 * x + 1364.8).astype(np.float32), 0.0, 15000.0)
    pnc_model = np.clip((0.447 * exg**2 - 0.0954 * exg + 0.1401).astype(np.float32), 0.0, 5.0)
    biomass_t_ha = agb_g_m2 * 0.01
    nc_percent = np.empty_like(biomass_t_ha, dtype=np.float32)
    np.power(biomass_t_ha, -0.31, out=nc_percent)
    nc_percent *= 3.57
    nni = np.clip(((pnc_model * 10.0) / nc_percent).astype(np.float32), 0.0, 2.0)
    nr_kg_n_ha = np.clip(
        (100.0 + (9.82 * 30.0 - 82.39) * (1.0 - nni)).astype(np.float32),
        0.0,
        None,
    )
    product_kg_ha = nr_kg_n_ha / 0.46
    return {
        "agb": float(agb_g_m2[0, 0]),
        "pnc": float(pnc_model[0, 0]),
        "nc": float(nc_percent[0, 0]),
        "nni": float(nni[0, 0]),
        "nr": float(nr_kg_n_ha[0, 0]),
        "product_kg_ha": float(product_kg_ha[0, 0]),
        "product_kg_mu": float(product_kg_ha[0, 0] / 15.0),
    }


def test_rgb_formula_chain_matches_independent_reference() -> None:
    actual = _service_python(
        "rgb_fertilizer",
        """
import json
import numpy as np
from processing import compute_rgb_full_chain
r = np.array([[0.2]], dtype=np.float32)
g = np.array([[0.5]], dtype=np.float32)
b = np.array([[0.3]], dtype=np.float32)
out = compute_rgb_full_chain(r, g, b, Ns=100.0, DAT=30, x_mode='rb', pnc_scale=10.0, veg_index_mode='exg')
print(json.dumps({k: float(v[0, 0]) for k, v in out.items()}))
""",
    )
    expected = _rgb_reference(0.2, 0.5, 0.3)
    for key in ("agb", "pnc", "nc", "nni", "nr"):
        assert actual[key] == pytest.approx(expected[key], rel=2e-6, abs=2e-6)
    assert actual["nr"] / 0.46 == pytest.approx(expected["product_kg_ha"], rel=2e-6)


def test_m3m_indices_and_product_policy_match_independent_reference() -> None:
    actual = _service_python(
        "uav_multispectral_fertilizer",
        """
import json
import numpy as np
from processing import calculate_ndre, calculate_rvi, calculate_cire, calculate_osavi
from execution_policy import apply_stage_execution_policy
nir=np.array([[0.6]],dtype=np.float32); re=np.array([[0.3]],dtype=np.float32); red=np.array([[0.2]],dtype=np.float32)
adj=np.array([[-0.2,0.0,0.2]],dtype=np.float32); mask=np.ones_like(adj,dtype=bool)
rates, trace=apply_stage_execution_policy(adj,mask,ns_kg_ha=69.0,nitrogen_fraction=0.46,dat=30)
print(json.dumps({'ndre':float(calculate_ndre(nir,re)[0,0]),'rvi':float(calculate_rvi(nir,red)[0,0]),'cire':float(calculate_cire(nir,re)[0,0]),'osavi':float(calculate_osavi(nir,red)[0,0]),'rates':rates.tolist(),'base':trace['baseline_product_kg_ha']}))
""",
    )
    expected = {
        "ndre": (0.6 - 0.3) / (0.6 + 0.3 + 1e-8),
        "rvi": 0.6 / (0.2 + 1e-8),
        "cire": 0.6 / (0.3 + 1e-8) - 1.0,
        "osavi": 1.16 * (0.6 - 0.2) / (0.6 + 0.2 + 0.16 + 1e-8),
        "base": 69.0 / 0.46,
        "rates": [120.0, 150.0, 180.0],
    }
    for key in ("ndre", "rvi", "cire", "osavi", "base"):
        assert actual[key] == pytest.approx(expected[key], rel=2e-6, abs=2e-6)
    assert actual["rates"][0] == pytest.approx(expected["rates"], rel=2e-6, abs=2e-6)


def test_m3m_si_mean_uses_only_finite_crop_pixels() -> None:
    si = np.array([[0.8, 1.2, 0.0, 0.0]], dtype=np.float32)
    crop = np.array([[True, True, False, False]])
    crop_mean = float(np.mean(si[crop]))
    intended_diff = crop_mean - si[crop]
    intended_adjustment = np.clip(np.where(intended_diff < 0, 1.5, 2.0) * intended_diff, -0.4, 0.4)
    actual = _service_python(
        "uav_multispectral_fertilizer",
        """
import json
import numpy as np
from prescription_service import _m3m_crop_si_mean
si=np.array([[0.8,1.2,0.0,0.0]],dtype=np.float32)
crop=np.array([[True,True,False,False]],dtype=bool)
mean=_m3m_crop_si_mean(si,crop)
diff=mean-si[crop]
adjustment=np.clip(np.where(diff<0,1.5,2.0)*diff,-0.4,0.4)
print(json.dumps({'mean':mean,'adjustment':adjustment.tolist()}))
""",
    )

    assert crop_mean == pytest.approx(1.0)
    assert actual["mean"] == pytest.approx(crop_mean)
    assert actual["adjustment"] == pytest.approx(intended_adjustment.tolist())
    assert intended_adjustment.tolist() == pytest.approx([0.4, -0.3])


def test_satellite_stac_scale_offset_matches_independent_reference() -> None:
    actual = _service_python(
        "satellite_fertilizer",
        """
import json
import numpy as np
from processing import _normalize_sentinel_dn_to_reflectance, calculate_index
red=np.array([[2000]],dtype=np.float32); nir=np.array([[5000]],dtype=np.float32); re=np.array([[3000]],dtype=np.float32)
metadata={name:{'scale':0.0001,'offset':-0.1} for name in ('red','nir','rededge')}
r,n,e=_normalize_sentinel_dn_to_reflectance(red,nir,re,band_radiometry=metadata)
print(json.dumps({'red':float(r[0,0]),'nir':float(n[0,0]),'re':float(e[0,0]),'ndvi':float(calculate_index(r,n)[0,0]),'ndre':float(calculate_index(e,n)[0,0])}))
""",
    )
    correct_red = 2000 * 0.0001 - 0.1
    correct_nir = 5000 * 0.0001 - 0.1
    correct_re = 3000 * 0.0001 - 0.1
    correct_ndvi = (correct_nir - correct_red) / (correct_nir + correct_red)
    correct_ndre = (correct_nir - correct_re) / (correct_nir + correct_re)

    assert actual["red"] == pytest.approx(correct_red, rel=2e-6)
    assert actual["nir"] == pytest.approx(correct_nir, rel=2e-6)
    assert actual["re"] == pytest.approx(correct_re, rel=2e-6)
    assert actual["ndvi"] == pytest.approx(correct_ndvi, rel=2e-6)
    assert actual["ndre"] == pytest.approx(correct_ndre, rel=2e-6)
    assert correct_ndvi == pytest.approx(0.6)
    assert correct_ndre == pytest.approx(1.0 / 3.0)
