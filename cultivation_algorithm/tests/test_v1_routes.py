from fastapi.testclient import TestClient

import main as api_main


client = TestClient(api_main.app)


def test_v1_full_plan_route_works_and_matches_legacy_shape():
    payload = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "seedPurity": 98.0,
        "germinationRate": 90.0,
        "emergenceRate": 85.0,
        "cultivar": {"gw": 24.0},
    }

    r1 = client.post("/api/v1/full-plan", json=payload)
    assert r1.status_code == 200, r1.text
    assert r1.headers.get("X-Request-Id")
    data = r1.json()
    assert "summary" in data and "tables" in data and "recommendations" in data

    # legacy route still works (hidden from schema)
    r2 = client.post("/full-plan", json=payload)
    assert r2.status_code == 200, r2.text
    assert r2.headers.get("X-Request-Id")


def test_v1_strict_mode_invalid_ratio_returns_400():
    payload = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "options": {
            "fertilizer_ratios": {
                "strict": True,
                "npk_ratio": {"N": 1, "P2O5": -1, "K2O": 1},
                "phase_ratio": {"基施": 0.4, "分蘖肥": 0.35, "穗肥": 0.25},
            }
        },
    }

    r = client.post("/api/v1/full-plan", json=payload)
    assert r.status_code == 400
    assert r.headers.get("X-Request-Id")


def test_openapi_includes_frontend_report_schema():
    # 主文档应展示 /api/v1/frontend-report，并绑定 FrontendReport schema
    r = client.get('/openapi.json')
    assert r.status_code == 200
    doc = r.json()
    assert '/api/v1/frontend-report' in doc.get('paths', {})
    assert '/v1/frontend-report' in doc.get('paths', {})
    schema = doc['paths']['/api/v1/frontend-report']['post']['responses']['200']['content']['application/json']['schema']
    assert schema.get('$ref') == '#/components/schemas/FrontendReport'
    assert 'FrontendReport' in doc.get('components', {}).get('schemas', {})
