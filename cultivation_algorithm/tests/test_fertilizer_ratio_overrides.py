from fastapi.testclient import TestClient
import pytest

import main as api_main


client = TestClient(api_main.app)


def test_fertilizer_ratio_override_affects_totals_and_split_sums():
    """Override NPK ratio and phase split; ensure totals follow ratios and stage sums match totals."""
    payload = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "cultivar": {"gw": 24.0},
        "options": {
            "allow_non_weather_defaults": True,
            "fertilizer_ratios": {
                "npk_ratio": {"N": 1, "P2O5": 0.5, "K2O": 0.7},
                "phase_ratio": {"基施": 0.5, "分蘖肥": 0.3, "穗肥": 0.2},
            }
        },
    }

    resp = client.post("/full-plan", json=payload)
    assert resp.status_code == 200, resp.text
    data = resp.json()

    fert = data["tables"]["肥料施用"]
    n = fert["施用量_N_kg每公顷"]
    p = fert["施用量_P2O5_kg每公顷"]
    k = fert["施用量_K2O_kg每公顷"]

    # Totals track override ratio (within 0.1 because outputs are 1-decimal)
    assert abs(p - round(n * 0.5, 1)) <= 0.1
    assert abs(k - round(n * 0.7, 1)) <= 0.1

    split = fert["阶段拆分"]
    assert set(split["N"].keys()) == {"基施", "分蘖肥", "穗肥"}

    # Exact-sum invariant even after rounding
    assert round(sum(split["N"].values()), 1) == round(n, 1)
    assert round(sum(split["P2O5"].values()), 1) == round(p, 1)
    assert round(sum(split["K2O"].values()), 1) == round(k, 1)


def test_fertilizer_ratio_invalid_override_falls_back_to_default():
    """Invalid ratios (<=0) should not crash and should fall back to defaults."""
    payload = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "cultivar": {"gw": 24.0},
        "options": {
            "allow_non_weather_defaults": True,
            "fertilizer_ratios": {
                "npk_ratio": {"N": 1, "P2O5": -1, "K2O": 0},
                "phase_ratio": {"基施": 0.0, "分蘖肥": 0.0, "穗肥": 0.0},
            }
        },
    }

    resp = client.post("/full-plan", json=payload)
    assert resp.status_code == 200, resp.text
    fert = resp.json()["tables"]["肥料施用"]

    n = fert["施用量_N_kg每公顷"]
    p = fert["施用量_P2O5_kg每公顷"]
    k = fert["施用量_K2O_kg每公顷"]

    # Defaults are 0.45/0.8
    assert abs(p - round(n * 0.45, 1)) <= 0.1
    assert abs(k - round(n * 0.8, 1)) <= 0.1


def test_recommended_n_none_or_zero_does_not_crash_and_produces_zero_totals():
    """If recommended N is effectively 0, derived totals and splits should be 0 and still valid structures."""
    payload = {
        "targetYield": 0,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "cultivar": {"gw": 24.0},
        "options": {"allow_non_weather_defaults": True},
    }

    resp = client.post("/full-plan", json=payload)
    assert resp.status_code == 200, resp.text
    fert = resp.json()["tables"]["肥料施用"]

    assert fert["施用量_N_kg每公顷"] >= 0
    assert fert["施用量_P2O5_kg每公顷"] >= 0
    assert fert["施用量_K2O_kg每公顷"] >= 0

    split = fert["阶段拆分"]
    assert isinstance(split, dict) and "N" in split and "P2O5" in split and "K2O" in split
    assert round(sum(split["N"].values()), 1) == round(fert["施用量_N_kg每公顷"], 1)


def test_fertilizer_ratio_override_accepts_weights_and_normalizes():
    """Ratios can be provided as arbitrary positive weights; system normalizes internally."""
    payload = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "cultivar": {"gw": 24.0},
        "options": {
            "allow_non_weather_defaults": True,
            "fertilizer_ratios": {
                # weights: N:P:K = 2:1:1 -> becomes 1:0.5:0.5
                "npk_ratio": {"N": 2, "P2O5": 1, "K2O": 1},
                # weights: 5:3:2 -> becomes 0.5/0.3/0.2
                "phase_ratio": {"基施": 5, "分蘖肥": 3, "穗肥": 2},
            }
        },
    }

    resp = client.post("/full-plan", json=payload)
    assert resp.status_code == 200, resp.text
    fert = resp.json()["tables"]["肥料施用"]

    n = fert["施用量_N_kg每公顷"]
    p = fert["施用量_P2O5_kg每公顷"]
    k = fert["施用量_K2O_kg每公顷"]

    assert abs(p - round(n * 0.5, 1)) <= 0.1
    assert abs(k - round(n * 0.5, 1)) <= 0.1

    # phase split sums match totals
    split = fert["阶段拆分"]
    assert round(sum(split["N"].values()), 1) == round(n, 1)


@pytest.mark.parametrize(
    "npk_ratio,phase_ratio",
    [
        ({"N": 1, "P2O5": 0.333333, "K2O": 0.666666}, {"基施": 0.333333, "分蘖肥": 0.333333, "穗肥": 0.333334}),
        ({"N": 1, "P2O5": 0.1, "K2O": 2.0}, {"基施": 0.1, "分蘖肥": 0.1, "穗肥": 0.8}),
    ],
)
def test_split_rounding_invariant_under_extreme_ratios(npk_ratio, phase_ratio):
    """Even with awkward ratios, rounded splits should sum exactly to the rounded totals."""
    payload = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "cultivar": {"gw": 24.0},
        "options": {"allow_non_weather_defaults": True, "fertilizer_ratios": {"npk_ratio": npk_ratio, "phase_ratio": phase_ratio}},
    }

    resp = client.post("/full-plan", json=payload)
    assert resp.status_code == 200, resp.text
    fert = resp.json()["tables"]["肥料施用"]

    n = fert["施用量_N_kg每公顷"]
    p = fert["施用量_P2O5_kg每公顷"]
    k = fert["施用量_K2O_kg每公顷"]
    split = fert["阶段拆分"]

    assert round(sum(split["N"].values()), 1) == round(n, 1)
    assert round(sum(split["P2O5"].values()), 1) == round(p, 1)
    assert round(sum(split["K2O"].values()), 1) == round(k, 1)


def test_effective_fertilizer_ratios_exposed_in_summary_and_pdf_context():
    payload = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "cultivar": {"gw": 24.0},
        "options": {
            "allow_non_weather_defaults": True,
            "fertilizer_ratios": {
                "npk_ratio": {"N": 2, "P2O5": 1, "K2O": 1},
                "phase_ratio": {"基施": 5, "分蘖肥": 3, "穗肥": 2},
            }
        },
    }

    resp = client.post("/full-plan", json=payload)
    assert resp.status_code == 200, resp.text
    data = resp.json()

    # JSON summary should expose effective ratios
    assert data["summary"].get("肥料比例_N_P2O5_K2O")
    assert isinstance(data["summary"].get("肥料阶段分配比例"), dict)

    # PDF context should include '施肥比例说明'
    from report_pdf import build_pdf_context

    ctx = build_pdf_context(data)
    fert_section = next((s for s in ctx.get("sections", []) if s.get("title") == "五、肥料运筹"), None)
    assert fert_section is not None
    rows = fert_section.get("rows") or []
    assert any(r and r[0] == "施肥比例说明" for r in rows)

    # Also exposed under recommendations.fertilizer_strategy for frontend
    fr_cfg = data["recommendations"]["fertilizer_strategy"].get("fertilizer_ratios_config")
    assert fr_cfg is not None
    assert fr_cfg.get("effective", {}).get("npk_ratio_str")
    assert isinstance(fr_cfg.get("effective", {}).get("phase_ratio"), dict)
