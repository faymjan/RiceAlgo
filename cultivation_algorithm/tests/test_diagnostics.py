from fastapi.testclient import TestClient
import main as api_main

client = TestClient(api_main.app)


def test_diagnostics_high_stress_enabled():
    external_weather = {
        "avg_temp_C": 35.0,
        "avg_rh_percent": 95.0,
        "solar_MJ_m2": 18.0,
        "rain_total_mm": 60.0,  # low rain to amplify stress
        "daily": [
            {
                "date": f"2025-05-{15+i:02d}",
                "tmax_c": 36.0,
                "tmin_c": 34.0,
                "tmean_c": 35.0,
                "rh_mean": 95.0,
                "wind_m_s": 2.0,
                "rain_mm": 1.0,
                "solar_MJ_m2": 18.0,
                "source": "obs",
                # legacy
                "doy": i+1,
                "temp_C": 35.0,
                "rh_percent": 95.0,
            }
            for i in range(30)
        ]
    }
    resp = client.post('/full-plan', json={
        "targetYield": 900,
        "plantingVariety": "高温试验品种",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "cultivar": {"gw": 24.0},
        "externalWeather": external_weather,
        "options": {"enable_diagnostics": True, "enable_npk_optimization": True, "allow_non_weather_defaults": True}
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert 'diagnostics' in data, 'diagnostics missing when enable_diagnostics=True'
    diag = data['diagnostics']
    assert 'stress_breakdown' in diag and 'yield_risk' in diag, 'stress_breakdown or yield_risk missing'
    sb = diag['stress_breakdown']
    for k in ['temperature_humidity_component_pct','wind_component_pct','water_component_pct','total_stress_factor','stress_loss_percent']:
        assert k in sb, f'stress_breakdown field missing: {k}'
    # High stress should classify as high/very high risk
    assert diag['yield_risk'] in ['高风险','极高风险'], f"Unexpected yield_risk {diag['yield_risk']} under high stress"
    # Consistency: fertilizer_strategy.stress_factor == stress_breakdown.total_stress_factor
    strat = data['recommendations']['fertilizer_strategy']
    assert abs(strat['stress_factor'] - sb['total_stress_factor']) < 1e-6
    # Optimization block present and enabled
    opt = data['recommendations'].get('optimization') or data.get('optimization')
    assert opt and opt.get('enabled'), 'optimization block missing or not enabled'


def test_diagnostics_low_stress_enabled():
    external_weather = {
        "avg_temp_C": 25.0,
        "avg_rh_percent": 75.0,
        "solar_MJ_m2": 18.0,
        "rain_total_mm": 160.0,
        "daily": [
            {
                "date": f"2025-05-{10+i:02d}",
                "tmax_c": 26.0,
                "tmin_c": 24.0,
                "tmean_c": 25.0,
                "rh_mean": 75.0,
                "wind_m_s": 1.5,
                "rain_mm": 6.0,
                "solar_MJ_m2": 18.0,
                "source": "obs",
                # legacy
                "doy": i+1,
                "temp_C": 25.0,
                "rh_percent": 75.0,
            }
            for i in range(30)
        ]
    }
    resp = client.post('/full-plan', json={
        "targetYield": 800,
        "plantingVariety": "稳定品种",
        "actualSowingDate": "2025-05-10",
        "actualTransplantDate": "2025-06-10",
        "cultivar": {"gw": 24.0},
        "externalWeather": external_weather,
        "options": {"enable_diagnostics": True, "allow_non_weather_defaults": True}
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    diag = data.get('diagnostics')
    assert diag, 'diagnostics missing for low stress case'
    assert diag['yield_risk'] == '低风险', f"Expected 低风险, got {diag['yield_risk']}"
    sb = diag['stress_breakdown']
    # Low stress should have very small stress_loss_percent
    assert sb['stress_loss_percent'] < 5, f"Expected stress_loss_percent <5, got {sb['stress_loss_percent']}"

