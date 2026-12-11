import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("ENABLE_AUTH", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEYS", raising=False)
    from main import app

    return TestClient(app)


def test_pdf_endpoint_requires_latlon(client, monkeypatch):
    # patch PDF renderer to avoid heavy work
    import report_pdf

    def fake_render_pdf(context, pdf_path):
        with open(pdf_path, "wb") as f:
            f.write(b"%PDF-1.4\n%fake\n")

    monkeypatch.setattr(report_pdf, "render_pdf", fake_render_pdf)

    # build_full_plan is allowed to run, but payload must include lat/lon for strict PDF contract
    r = client.post(
        "/v1/full-plan/pdf",
        json={"targetYield": 600, "actualSowingDate": "2025-05-01", "growthDays": 10},
    )
    assert r.status_code == 400
    assert "缺少播种量计算必需参数" in r.json().get("detail", "")


def test_pdf2_endpoint_requires_latlon_even_with_client_plan(client, monkeypatch):
    import report_pdf

    def fake_render_pdf(context, pdf_path):
        with open(pdf_path, "wb") as f:
            f.write(b"%PDF-1.4\n%fake\n")

    monkeypatch.setattr(report_pdf, "render_pdf", fake_render_pdf)

    plan = {
        "summary": {"预测产量_kg每亩": 600, "recommended_N_final_kg_ha": 150},
        "tables": {"水分管理": {"growth_stage_water": {"total_irrigation_mm": 5}}},
        "weather": {"daily": [{"rain_mm": 1.0}, {"rain_mm": 2.0}]},
        "recommendations": {},
    }

    r = client.post(
        "/v1/full-plan/pdf2",
        json={
            "plan": plan,
            "payload": {"targetYield": 600, "actualSowingDate": "2025-05-01", "growthDays": 10},
        },
    )
    assert r.status_code == 422
    assert "latitude/longitude" in r.json().get("detail", "")


def test_normalize_for_pdf_strict_does_not_require_latlon_for_unit_tests():
    from plan_normalization import normalize_for_pdf_strict

    plan = {
        "summary": {"预测产量_kg每亩": 800, "recommended_N_final_kg_ha": 150},
        "tables": {"水分管理": {"growth_stage_water": {"total_irrigation_mm": 5}}},
        "weather": {"daily": [{"date": "2026-01-01", "rain_mm": 1.0}]},
        "recommendations": {},
    }

    normalize_for_pdf_strict(plan, payload={})
    assert plan["summary"]["weather_digest"]["rain_total_mm"] == pytest.approx(1.0)
