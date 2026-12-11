import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("ENABLE_AUTH", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEYS", raising=False)
    from main import app

    return TestClient(app)


def test_normalize_for_pdf_strict_weather_daily_fallback_computes_rain_water_wue_and_n2o():
    from plan_normalization import normalize_for_pdf_strict

    plan = {
        "summary": {
            "预测产量_kg每亩": 800,
            "recommended_N_final_kg_ha": 150,
        },
        "tables": {
            "水分管理": {"growth_stage_water": {"total_irrigation_mm": 5}},
        },
        "weather": {
            "daily": [
                {"date": "2026-01-01", "rain_mm": 1.0},
                {"date": "2026-01-02", "rain_mm": 2.0},
                {"date": "2026-01-03", "rain_mm": 7.0},
            ]
        },
        "recommendations": {},
    }

    normalize_for_pdf_strict(plan, payload={})

    assert plan["summary"]["weather_digest"]["rain_total_mm"] == pytest.approx(10.0)
    env = plan["recommendations"]["environment"]
    assert env["total_water_mm"] == pytest.approx(15.0)
    # (800 kg/mu * 15)/15 = 800
    assert env["water_use_efficiency_kg_grain_per_mm_ha"] == pytest.approx(800.0)

    # N2O Tier 1: 150 * 0.01 = 1.5 kg N2O-N/ha; N2O = 1.5*(44/28)
    assert env["N2O_emission_kg_N2O-N_per_ha"] == pytest.approx(1.5)
    assert env["N2O_emission_kg_N2O_per_ha"] == pytest.approx(1.5 * (44 / 28))
    assert env["assumptions"]["direct_emission_factor"] == pytest.approx(0.01)


def test_pdf2_strict_missing_rain_blocks_pdf(client, monkeypatch):
    """If rain can't be computed from either tables['气象数据'] list or weather.daily, /pdf2 must 422."""
    import report_pdf

    def fake_render_pdf(context, pdf_path):
        with open(pdf_path, "wb") as f:
            f.write(b"%PDF-1.4\n%fake\n")

    monkeypatch.setattr(report_pdf, "render_pdf", fake_render_pdf)

    plan = {
        "summary": {"预测产量_kg每亩": 800, "recommended_N_final_kg_ha": 150},
        "tables": {"水分管理": {"growth_stage_water": {"total_irrigation_mm": 5}}},
        "recommendations": {},
    }

    r = client.post("/v1/full-plan/pdf2", json={"plan": plan, "payload": {}})
    assert r.status_code == 422
    assert "rain_total_mm" in r.json().get("detail", "")
