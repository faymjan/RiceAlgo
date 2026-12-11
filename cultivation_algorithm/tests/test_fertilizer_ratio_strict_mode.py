from fastapi.testclient import TestClient

import main as api_main


client = TestClient(api_main.app)


def test_strict_mode_invalid_ratio_returns_400_full_plan():
    payload = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "options": {
            "fertilizer_ratios": {
                "strict": True,
                "npk_ratio": {"N": 1, "P2O5": -1, "K2O": 0.8},
                "phase_ratio": {"基施": 0.4, "分蘖肥": 0.35, "穗肥": 0.25},
            }
        },
    }

    resp = client.post("/full-plan", json=payload)
    assert resp.status_code == 400
    body = resp.json()
    assert "detail" in body
    assert "request_id" in body


def test_strict_mode_missing_keys_returns_400_pdf_endpoint():
    payload = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "options": {
            "fertilizer_ratios": {
                "strict": True,
                "npk_ratio": {"N": 1, "P2O5": 0.45},
                "phase_ratio": {"基施": 0.4, "分蘖肥": 0.35, "穗肥": 0.25},
            }
        },
    }

    resp = client.post("/full-plan/pdf", json=payload)
    # should fail before generating PDF
    assert resp.status_code == 400
    body = resp.json()
    assert "detail" in body
    assert "request_id" in body


def test_non_strict_mode_invalid_ratio_falls_back_and_still_200():
    payload = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "seedPurity": 98.0,
        "germinationRate": 90.0,
        "emergenceRate": 85.0,
        "cultivar": {"gw": 24.0},
        "options": {
            "fertilizer_ratios": {
                "npk_ratio": {"N": 1, "P2O5": -1, "K2O": 0},
                "phase_ratio": {"基施": 0.0, "分蘖肥": 0.0, "穗肥": 0.0},
            }
        },
    }

    resp = client.post("/full-plan", json=payload)
    assert resp.status_code == 200
