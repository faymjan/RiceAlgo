from __future__ import annotations

from fastapi.testclient import TestClient

import main as api_main


def test_water_management_total_irrigation_exposed_in_summary_and_tables(offline_weather_http):
    client = TestClient(api_main.app)

    payload = {
        "location": "31.2304,121.4737",
        "latitude": 31.2304,
        "longitude": 121.4737,
        "plantingVariety": "南粳46",
        "targetYield": 900,
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "growthDays": 160,
        "plantingMethod": "机插",
        "plantingSystem": "单季稻",
        "prevHarvestPeriod": "2025-04-15",
        "prevCrop": "小麦",
        "riceQuality": "优",
        "lodgingResistance": "高抗",
        "bphResistance": "高抗",
        "blastResistance": "高抗",
        "sheathBlightResistance": "中抗",
        "stemborerResistance": "高抗",
        "bacterialBlightResistance": "高抗",
        "chlorineUtilization": 0.9,
        "phosphorusUtilization": 0.8,
        "potassiumUtilization": 0.7,
        "seedPurity": 0.95,
        "germinationRate": 0.9,
        "emergenceRate": 0.9,
        "cultivar": {"gw": 24.0},
        "transplantLeafAge": 3,
        "transplantLeafAbove3": 2,
        "transplantLeafBelow2": 1,
        "sowingDepth": 3,
        "strawReturn": "2 / 3 还田",
        "organicFertilizerType": "商品有机肥",
        "avgYield3Years": 700,
        "localMaxYield": 900,
        "options": {"strict_weather": False},
    }

    r = client.post("/v1/full-plan", json=payload)
    assert r.status_code == 200
    plan = r.json()

    assert "水分管理" in plan["tables"]

    # Exposed total irrigation need
    assert "灌溉需水_mm" in plan["summary"]
    assert isinstance(plan["summary"]["灌溉需水_mm"], (int, float))
    assert "水分" in plan["tables"]
    assert "灌溉需水_mm" in plan["tables"]["水分"]
