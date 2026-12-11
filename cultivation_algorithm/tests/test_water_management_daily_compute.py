from datetime import date, timedelta

from generate_full_plan import build_full_plan
from tests.fixtures import require_demo_payload


def test_build_full_plan_derives_water_management_from_daily_when_irrigation_missing():
    payload = require_demo_payload()
    payload.pop('total_irrigation_mm', None)

    start = date.fromisoformat(payload['actualSowingDate'])
    growth_days = int(payload.get('growthDays') or 160)
    # external_data requires sowing -> maturity + buffer coverage.
    days_needed = growth_days + 12 + 1

    daily = []
    for i in range(days_needed):
        d = start + timedelta(days=i)
        daily.append({
            'date': d.isoformat(),
            'tmax_c': 31.0,
            'tmin_c': 23.0,
            'tmean_c': 27.0,
            'rh_mean': 78.0,
            'wind_m_s': 1.8,
            'rain_mm': 1.0,
            'solar_MJ_m2': 16.0,
            'source': 'obs',
        })

    payload['externalWeather'] = {
        'daily': daily,
        'avg_temp_C': 27.0,
        'avg_rh_percent': 78.0,
        'total_rain_mm': float(days_needed),
    }

    plan = build_full_plan(payload)
    water_tbl = (plan.get('tables') or {}).get('水分管理') or {}
    gsw = water_tbl.get('growth_stage_water') or {}
    water_daily = water_tbl.get('daily') or []

    assert float(gsw.get('total_irrigation_mm') or 0.0) > 0.0
    assert isinstance(water_daily, list) and len(water_daily) > 0
    assert 'ETo_mm' in water_daily[0]
    assert 'ETc_mm' in water_daily[0]
    assert 'irr_need_mm' in water_daily[0]

