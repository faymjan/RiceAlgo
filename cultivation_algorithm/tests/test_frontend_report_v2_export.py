import json
from pathlib import Path

import pytest

from generate_full_plan import build_full_plan
from tests.fixtures import require_demo_payload


def _load_demo_payload() -> dict:
    service_root = Path(__file__).resolve().parent.parent
    candidates = [
        service_root / 'resources' / 'data' / 'request_demo.json',
        service_root / 'data' / 'request_demo.json',
    ]
    for path in candidates:
        if path.exists():
            return json.loads(path.read_text(encoding='utf-8'))
    raise FileNotFoundError('request_demo.json not found in resources/data or data')


def test_frontend_report_v2_exists_and_contains_location_and_fertilizer_fields():
    payload = require_demo_payload()
    # 给 demo payload 补一个经纬度，避免外部天气链路在某些环境下缺省失败
    payload.setdefault('latitude', 31.2304)
    payload.setdefault('longitude', 121.4737)

    plan = build_full_plan(payload)

    comp = plan.get('computed') or {}
    v2 = comp.get('frontend_report_v2')
    assert isinstance(v2, dict)

    # ---- v2 契约字段（固定口径）----
    assert 'location' in v2
    assert 'latitude' in v2
    assert 'longitude' in v2

    assert isinstance(v2.get('basic'), dict)
    assert 'target_yield_kg_mu' in v2['basic']
    assert 'variety' in v2['basic']

    assert isinstance(v2.get('dates'), dict)
    assert 'sowing' in v2['dates']
    assert 'transplant' in v2['dates']

    assert isinstance(v2.get('weather'), dict)
    assert 'rain_total_mm' in v2['weather']
    assert 'avg_temp_C' in v2['weather']
    assert 'daily_count' in v2['weather']

    assert isinstance(v2.get('water'), dict)
    assert 'total_irrigation_mm' in v2['water']

    assert isinstance(v2.get('fertilizer'), dict)
    assert isinstance(v2['fertilizer'].get('totals_kg_ha'), dict)
    assert 'phase_split_kg_ha' in v2['fertilizer']

    assert isinstance(v2.get('warnings'), list)

    # --------- 扩展字段（非契约，但当前 UI/调试仍在用）---------
    fert = v2.get('fertilizer_extras') or {}

    # 双单位输出（kg/ha + kg/亩），避免前端二次换算
    totals_ha = (v2.get('fertilizer') or {}).get('totals_kg_ha') or {}
    totals_mu = fert.get('totals_kg_mu') or {}
    assert set(totals_mu.keys()) >= {'N', 'P2O5', 'K2O'}

    for k in ('N', 'P2O5', 'K2O'):
        if totals_ha.get(k) is None:
            continue
        assert totals_mu.get(k) is not None
        assert float(totals_mu.get(k)) == pytest.approx(float(totals_ha.get(k)) / 15.0, abs=0.001)

    # 拆分也必须提供 kg/亩并严格换算
    split_ha = (v2.get('fertilizer') or {}).get('phase_split_kg_ha') or {}
    split_mu = fert.get('phase_split_kg_mu') or {}
    assert isinstance(split_mu, dict)
    for nutr in ('N', 'P2O5', 'K2O'):
        ha_obj = split_ha.get(nutr) if isinstance(split_ha.get(nutr), dict) else None
        mu_obj = split_mu.get(nutr) if isinstance(split_mu.get(nutr), dict) else None
        if not ha_obj:
            continue
        assert isinstance(mu_obj, dict)
        for st, v in ha_obj.items():
            if v is None:
                continue
            assert mu_obj.get(st) is not None
            assert float(mu_obj.get(st)) == pytest.approx(float(v) / 15.0, abs=0.001)

    # 天气摘要扩展字段
    wx_ex = v2.get('weather_extras') or {}
    cover = wx_ex.get('cover_range') or {}
    assert cover.get('start')
    assert cover.get('end')
    assert 'source' in wx_ex
    assert 'station' in wx_ex

    # 基础信息（v2.basic）
    basic = v2.get('basic') or {}
    assert 'variety' in basic
    assert 'target_yield_kg_mu' in basic
    assert basic.get('target_yield_kg_mu') is not None

    # 产量与应激（v2.yield）
    y = v2.get('yield') or {}
    assert 'predicted_kg_mu' in y
    assert 'adjusted_kg_mu' in y
    assert 'stress_loss_percent' in y
    assert y.get('predicted_kg_mu') is not None
    assert y.get('adjusted_kg_mu') is not None


def test_frontend_report_v2_uses_single_authoritative_N(offline_weather_http):
    payload = {
        'targetYield': 600,
        'actualSowingDate': '2025-05-01',
        'growthDays': 10,
        'latitude': 31.2304,
        'longitude': 121.4737,
        'seedPurity': 0.95,
        'germinationRate': 0.9,
        'emergenceRate': 0.85,
        'cultivar': {'gw': 25.0, 'panicle_grain_number': 120},
    }
    plan = build_full_plan(payload)

    v2 = (plan.get('computed') or {}).get('frontend_report_v2') or {}
    n1 = ((plan.get('recommendations') or {}).get('fertilizer_strategy') or {}).get('N_applied_final_kg_ha')
    n2 = (((plan.get('recommendations') or {}).get('fertilizer_plan') or {}).get('总量') or {}).get('N')

    assert n1 is not None and n2 is not None
    assert float(n1) == float(n2)
    assert float(v2.get('fertilizer_extras', {}).get('N_applied_final_kg_ha')) == float(n1)
