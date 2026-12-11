from models import InputModel
from calculations import calculate_all, compute_EPA_from_LASSh


def test_epa_leaf_area_method_direction_matches_doc():
    # 文档(1-3): EPA = LAI_max * 1e4 / LASSh
    epa = compute_EPA_from_LASSh(LASSh=200.0, LAI_max=3.0)
    assert abs(epa - (3.0 * 1e4 / 200.0)) < 1e-9


def test_opd_equals_epa_div_epi_and_units_are_consistent():
    payload = InputModel(
        target_yield_t_ha=6.0,
        seed_purity=0.95,
        germination_rate=0.9,
        emergence_rate=0.85,
        cultivar={
            "gw": 25.0,
            # 按文档：EPI(穗/株) 不应再与每穗粒数发生乘除
            "EPI": 3.0,
            # 叶面积法参数
            "LASSh": 200.0,
            "LAI_max": 3.0,
        },
    )
    out = calculate_all(payload)
    other = out.other or {}

    epa = float(other.get("EPA"))
    epi = float(other.get("EPI"))
    opd = float(other.get("OPD_plants_per_m2"))

    assert abs(epi - 3.0) < 1e-9
    assert abs(opd - (epa / epi)) < 1e-6

    # 单位一致性：EPA/OPD 用 10^4 ha^-1 数值口径（≈ per m²）
    assert 0 < opd < 1e6


def test_epi_segment_formula_sn_ge_5():
    # 文档(1-10): SN>=5
    payload = InputModel(
        target_yield_t_ha=6.0,
        seed_purity=0.95,
        germination_rate=0.9,
        emergence_rate=0.85,
        cultivar={
            "gw": 25.0,
            "N": 12.0,
            "n": 1.0,
            "SN": 5.0,
            "bn": 0.0,
            "N0": 4.0,
            # EPA 叶面积法参数（避免走 fallback）
            "LASSh": 200.0,
            "LAI_max": 3.0,
        },
    )
    out = calculate_all(payload)
    epi = float((out.other or {}).get("EPI"))

    # xr1=1 (N0>=4)
    expected = (1 + 3.64) * (1 + (12.0 - 1.0 - 5.0 - 0.0 - 2.2) * 1.0) + 1.28 * 0.0
    assert abs(epi - expected) < 1e-6


def test_epi_segment_formula_sn_lt_5_with_bn_rules():
    # 文档(1-11)+(1-12): SN<5
    payload = InputModel(
        target_yield_t_ha=6.0,
        seed_purity=0.95,
        germination_rate=0.9,
        emergence_rate=0.85,
        cultivar={
            "gw": 25.0,
            "N": 10.0,
            "n": 1.0,
            "SN": 3.0,
            "bn": 1.0,
            "N0": 3.0,  # xr1=0.83
            "LASSh": 200.0,
            "LAI_max": 3.0,
        },
    )
    out = calculate_all(payload)
    epi = float((out.other or {}).get("EPI"))

    # BN = SN+bn (0<SN<=5)
    BN = 3.0 + 1.0
    expected = 1 + (10.0 - 1.0 - BN) * 0.52 * 0.83
    assert abs(epi - expected) < 1e-6


def test_sr_uses_document_exponent_minus_2_and_is_derived_from_opd():
    payload = InputModel(
        target_yield_t_ha=6.0,
        seed_purity=0.95,
        germination_rate=0.9,
        emergence_rate=0.85,
        cultivar={
            "gw": 25.0,
            "EPI": 3.0,
            "LASSh": 200.0,
            "LAI_max": 3.0,
        },
    )
    out = calculate_all(payload)
    other = out.other or {}

    epa = float(other.get("EPA"))
    epi = float(other.get("EPI"))
    opd = float(other.get("OPD_plants_per_m2"))

    assert abs(opd - (epa / epi)) < 1e-6

    expected_sr = opd * 25.0 * 1e-2 / (0.95 * 0.9 * 0.85)
    # SR_by_formula 在 calculate_all() 里 round(..., 3) 之后输出
    assert abs(float(other.get("SR_by_formula")) - expected_sr) < 1e-3
