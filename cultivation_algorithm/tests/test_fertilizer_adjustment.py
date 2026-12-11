from fastapi.testclient import TestClient
import main as api_main
import re

client = TestClient(api_main.app)

def test_fertilizer_micro_adjust_high_stress():
    # High stress environment (temperature + humidity deviation) to trigger reduction
    external_weather = {
        "avg_temp_C": 35.0,  # +10
        "avg_rh_percent": 95.0,  # +20
        "solar_MJ_m2": 18.0,
        "daily": [
            {"doy": i+1, "temp_C": 35.0, "rh_percent": 95.0, "solar_MJ_m2": 18.0} for i in range(10)
        ]
    }
    resp = client.post('/full-plan', json={
        "targetYield": 900,
        "plantingVariety": "高温试验品种",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "cultivar": {"gw": 24.0},
        # Provide fertilizer in old-scale units so after FERT_SCALE=1/15 it remains >0 for assertions
        "externalFertilizer": {"N_kg_ha": 1800, "P2O5_kg_ha": 810, "K2O_kg_ha": 1440},
        "externalWeather": external_weather,
        "options": {"allow_non_weather_defaults": True}
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    strat = data['recommendations']['fertilizer_strategy']
    loss = strat['stress_loss_percent']
    assert loss >= 10, f"Expected >=10% loss, got {loss}"
    assert strat['stress_adjusted_recommended_N'] < strat['adjusted_recommended_N'], 'Stress adjusted N should be reduced'
    assert '减少氮肥施用量' in strat['fertilizer_adjustment_recommendation']

    # Regression: we should not emit the old buggy soil-N reduction message (previously could show 56.0->0.0)
    logs = data.get('logs') or []
    assert not any('调减氮肥建议(基于土壤供氮估算)' in l for l in logs)

    # Consistency: the log arrow (base -> new) should match the values in the payload
    applied_N = data['recommendations']['fertilizer_plan']['总量']['N']
    # Find the last '氮肥微调' log and parse the arrow
    micro_logs = [l for l in logs if '氮肥微调' in l]
    assert micro_logs, 'Expected a nitrogen micro-adjust log entry'
    m = re.search(r'（([0-9.]+)\s*->\s*([0-9.]+)\s*kg/ha）', micro_logs[-1])
    assert m, f"Could not parse micro-adjust arrow from log: {micro_logs[-1]}"
    assert abs(float(m.group(2)) - float(strat['stress_adjusted_recommended_N'])) < 0.2
    # Regional safety caps may reduce the applied amount after the stress-only
    # recommendation is calculated.  Both values remain explicit in the
    # response; the final fertilizer plan is the authoritative applied amount.
    final_applied = strat['N_applied_final_kg_ha']
    assert abs(float(final_applied) - float(applied_N)) < 0.2

def test_fertilizer_micro_adjust_low_stress():
    # Mild environment -> no reduction
    external_weather = {
        "avg_temp_C": 25.5,
        "avg_rh_percent": 76.0,
        "solar_MJ_m2": 18.0,
        "daily": [
            {"doy": i+1, "temp_C": 25.5, "rh_percent": 76.0, "solar_MJ_m2": 18.0} for i in range(10)
        ]
    }
    resp = client.post('/full-plan', json={
        "targetYield": 900,
        "plantingVariety": "稳定品种",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "cultivar": {"gw": 24.0},
        "externalFertilizer": {"N_kg_ha": 1800, "P2O5_kg_ha": 810, "K2O_kg_ha": 1440},
        "externalWeather": external_weather,
        "options": {"allow_non_weather_defaults": True}
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    strat = data['recommendations']['fertilizer_strategy']
    loss = strat['stress_loss_percent']
    assert loss < 5, f"Expected <5% loss, got {loss}"
    assert strat['stress_adjusted_recommended_N'] == strat['adjusted_recommended_N'], 'N should remain unchanged under mild stress'
    assert '保持' in strat['fertilizer_adjustment_recommendation'] or '无显著减产' in strat['fertilizer_adjustment_recommendation']

    logs = data.get('logs') or []
    assert not any('调减氮肥建议(基于土壤供氮估算)' in l for l in logs)

    # Under low stress, we still expect a single '氮肥微调' INFO log, but it shouldn't contain a reduction arrow
    micro_logs = [l for l in logs if '氮肥微调' in l]
    assert micro_logs
    assert '->' not in micro_logs[-1]
