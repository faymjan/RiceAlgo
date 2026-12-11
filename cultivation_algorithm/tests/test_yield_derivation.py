from fastapi.testclient import TestClient
import main as api_main

def test_yield_derivation_fields_present():
    client = TestClient(api_main.app)
    resp = client.post('/full-plan', json={
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "seedPurity": 98.0,
        "germinationRate": 90.0,
        "emergenceRate": 85.0,
        "cultivar": {"gw": 24.0},
    })
    assert resp.status_code == 200
    data = resp.json()
    yd = data['summary'].get('产量推导详情') or data['summary'].get('yield_derivation_detail')
    assert yd, '产量推导详情 缺失'
    for k in ['有效穗数_株每平方米','估算结实率_组成法','环境应激因子','应激调整后预测产量_kg每亩']:
        assert k in yd and yd[k] is not None, f'yield derivation field missing: {k}'
    assert 'predicted_yield_adjusted_kg_per_mu' in data['summary']
    # 新增：检查 recommendations 中的调整后预测产量字段一致存在
    assert 'predicted_yield' in data['recommendations'], 'predicted_yield section missing in recommendations'
    py = data['recommendations']['predicted_yield']
    assert 'adjusted_kg_per_mu' in py and py['adjusted_kg_per_mu'] is not None, 'adjusted_kg_per_mu missing in recommendations.predicted_yield'
    strat = data['recommendations']['fertilizer_strategy']
    assert 'fertilizer_adjustment_recommendation' in strat and strat['fertilizer_adjustment_recommendation']
    logs = data.get('logs')
    assert logs and any('[INFO]' in l for l in logs), 'INFO log missing'
    # Some stress may be mild; accept either WARN or INFO message for micro adjustment
    assert any('氮肥微调' in l for l in logs), 'Micro adjustment log missing'
