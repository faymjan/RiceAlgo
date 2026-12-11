import json
from pathlib import Path
import subprocess
import re
from fastapi.testclient import TestClient
import main as api_main
import pytest
import math
from tests.fixtures import require_visualcrossing_credential

TS_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}")

REQUIRED_SUMMARY_KEYS = [
    "播种期", "移栽期", "育秧方式", "栽培品种", "目标产量_kg每亩", "目标产量_t每公顷",
    "适宜播种量_株每公顷", "适宜基本苗数_株每平方米", "总氮施用量_kg每公顷", "预测产量_kg每亩",
    "预测产量_t每公顷", "气候_平均气温_C", "气候_参考光照_MJm2", "土壤氮素矿化量_TTMN_kg每公顷",
    "气候_平均相对湿度_%", "阶段汇总",
    # Added: yield composition convenience fields for PDF/frontend consistency
    "亩穗数_万每亩",
]

STAGE_REQUIRED_FIELDS = ["start_date", "end_date", "duration_days", "平均温度_C", "阶段GDD", "累计GDD", "估算LAI", "管理要点"]

FERTILIZER_FIELDS = ["施用量_N_kg每公顷", "施用量_P2O5_kg每公顷", "施用量_K2O_kg每公顷", "阶段拆分", "施肥比例", "N_P_K_总量比"]
EXTRA_FERT_SYNONYM = ["施用量_P205_kg每公顷", "施用量_K20_kg每公顷"]


def run_generation(output_dir: Path):
    require_visualcrossing_credential()
    # run script and capture stdout
    script = Path(__file__).resolve().parent.parent / "generate_full_plan.py"
    proc = subprocess.run(["python", str(script), "--output", str(output_dir)], capture_output=True, text=True, cwd=script.parent)
    assert proc.returncode == 0, f"script failed: {proc.stderr}"

    # Primary: parse stdout
    lines = proc.stdout.strip().splitlines() if proc.stdout else []
    if lines:
        line = lines[-1]
        assert "已生成方案:" in line
        path_str = line.split("已生成方案:")[-1].strip()
        return Path(path_str)

    # Fallback: sidecar file (some environments swallow stdout)
    sidecar = output_dir / "last_generated_path.txt"
    assert sidecar.exists(), "no stdout and sidecar file missing"
    path_str = sidecar.read_text(encoding="utf-8").strip()
    assert path_str, "sidecar file empty"
    return Path(path_str)


def test_generate_full_plan_fields_complete(tmp_path):
    out_file = run_generation(tmp_path)
    assert out_file.exists(), "结果.json should exist"
    # parent folder name matches pattern
    folder_name = out_file.parent.name
    assert TS_PATTERN.fullmatch(folder_name), f"Folder name {folder_name} not matching timestamp pattern"

    raw_content = out_file.read_text(encoding='utf-8')
    assert '\\u' not in raw_content, 'Unicode escapes found; ensure_ascii=False might be missing'

    data = json.loads(raw_content)
    # summary keys
    for k in REQUIRED_SUMMARY_KEYS:
        assert k in data['summary'], f'summary key missing: {k}'
        assert data['summary'][k] is not None or k == '移栽期', f'summary key {k} has None value unexpectedly'

    # tables presence
    for table in ['基准信息', '播种信息', '生育进程', '群体特征', '肥料施用', '植物保护', '扩展计算', '气象数据', '水分管理', '产量与构成']:
        assert table in data['tables'], f'table missing: {table}'

    # New: yield composition table fields
    ytbl = data['tables'].get('产量与构成')
    assert isinstance(ytbl, dict) and ytbl, '产量与构成 table missing or empty'
    for k in ['预测产量_kg每亩', '组成法预测产量_kg每亩', '应激调整后预测产量_kg每亩', '基本苗数_株每平方米', '有效穗数_穗每平方米', '每穗粒数_粒每穗', '结实率', '千粒重_g每1000粒', '亩穗数_万每亩']:
        assert k in ytbl, f'产量与构成 missing key: {k}'

    # Require key fields are numeric and finite
    for k in ['有效穗数_穗每平方米', '每穗粒数_粒每穗', '结实率', '千粒重_g每1000粒', '亩穗数_万每亩', '组成法预测产量_kg每亩']:
        assert isinstance(ytbl[k], (int, float)), f'产量与构成 {k} not numeric'
        assert math.isfinite(float(ytbl[k])), f'产量与构成 {k} not finite'

    # Check documented conversions (tolerant rounding)
    P = float(ytbl['有效穗数_穗每平方米'])
    G = float(ytbl['每穗粒数_粒每穗'])
    F = float(ytbl['结实率'])
    W = float(ytbl['千粒重_g每1000粒'])

    assert 0.0 <= F <= 1.0, '结实率 out of [0,1]'

    mu_panicles_wan = P * 0.06666667
    assert pytest.approx(ytbl['亩穗数_万每亩'], rel=1e-3, abs=1e-3) == mu_panicles_wan

    y_components_kg_per_mu = P * G * F * W * 0.0006666667
    assert pytest.approx(ytbl['组成法预测产量_kg每亩'], rel=1e-2, abs=1e-1) == y_components_kg_per_mu

    # Summary should match 亩穗数 as well
    assert pytest.approx(float(data['summary']['亩穗数_万每亩']), rel=1e-3, abs=1e-3) == mu_panicles_wan

    # water_management
    wm = data['tables'].get('水分管理')
    assert (wm is None) or isinstance(wm, dict)
    assert 'water_management' in data['recommendations']
    assert (data['recommendations']['water_management'] is None) or isinstance(data['recommendations']['water_management'], dict)
    if wm is not None:
        assert 'daily' in wm and 'growth_stage_water' in wm

    # fertilizer specific fields
    fert = data['tables']['肥料施用']
    for k in FERTILIZER_FIELDS:
        assert k in fert, f'fertilizer field missing: {k}'
    assert isinstance(fert['阶段拆分'], dict) and 'N' in fert['阶段拆分']

    # fertilizer synonym fields
    for syn in EXTRA_FERT_SYNONYM:
        assert syn in fert, f'synonym fertilizer field missing: {syn}'
    # 单位修复后，N 总量以 kg/ha 真值输出。示例/占位输入下可能偏高；这里仅做非负与上限宽松校验。
    assert 0 <= fert['施用量_N_kg每公顷'] <= 1200, 'N total out of plausible bound'
    assert fert['施用量_P2O5_kg每公顷'] >= 0
    assert fert['施用量_K2O_kg每公顷'] >= 0
    assert fert['施用量_P205_kg每公顷'] == fert['施用量_P2O5_kg每公顷']
    assert fert['施用量_K20_kg每公顷'] == fert['施用量_K2O_kg每公顷']
    fp_totals = data['recommendations']['fertilizer_plan']['总量']
    assert fert['施用量_N_kg每公顷'] == fp_totals['N']
    assert fert['施用量_P2O5_kg每公顷'] == fp_totals['P2O5']
    assert fert['施用量_K2O_kg每公顷'] == fp_totals['K2O']
    for stage_name, amount in fert['阶段拆分']['N'].items():
        assert amount <= fert['施用量_N_kg每公顷'], f"阶段 {stage_name} N 超出总量"

    # stage details
    stages = data['tables']['生育进程']
    # require at least the predefined stages
    for stage_name in ['seedling', 'tillering', 'panicle_initiation', 'heading_flowering', 'grain_filling', 'maturity']:
        assert stage_name in stages, f'stage missing: {stage_name}'
        stage_info = stages[stage_name]
        for f in STAGE_REQUIRED_FIELDS:
            assert f in stage_info, f'stage {stage_name} missing field {f}'

    # LAI list present in 群体特征
    pop = data['tables']['群体特征']
    assert '阶段LAI列表' in pop and isinstance(pop['阶段LAI列表'], dict) and pop['阶段LAI列表'], '阶段LAI列表 missing or empty'

    # 扩展计算矿化量与速率
    ext = data['tables']['扩展计算']
    assert '土壤氮素矿化量_TTMN_kg每公顷' in ext and ext['土壤氮素矿化量_TTMN_kg每公顷'] is not None
    assert '土壤氮素矿化速率_占位' in ext

    # recommendations fertilizer_plan
    assert 'fertilizer_plan' in data['recommendations']
    fp = data['recommendations']['fertilizer_plan']
    assert '总量' in fp and '阶段拆分' in fp
    assert fp['总量']['N'] == fert['施用量_N_kg每公顷']

    # summary stage list
    stage_list = data['summary'].get('阶段汇总')
    assert isinstance(stage_list, list) and stage_list, '阶段汇总 missing or empty'
    # basic shape check
    for item in stage_list:
        for fld in ["阶段", "持续天数", "阶段GDD", "累计GDD"]:
            assert fld in item, f'阶段汇总条目缺失字段 {fld}'

    # New checks: soil N supply and adjusted recommendation
    assert '土壤供氮估算_kg每公顷' in data['summary'] and data['summary']['土壤供氮估算_kg每公顷'] is not None
    assert '调整后推荐N_kg每公顷' in data['summary'] and data['summary']['调整后推荐N_kg每公顷'] is not None

    # fertilizer_strategy structure
    strat = data['recommendations'].get('fertilizer_strategy')
    assert strat, 'fertilizer_strategy missing'
    for fld in ['original_recommended_N','soil_n_supply_estimate','adjusted_recommended_N','stage_n_schedule']:
        assert fld in strat and strat[fld] is not None, f'fertilizer_strategy field missing: {fld}'
    stage_sched = strat['stage_n_schedule']
    assert isinstance(stage_sched, dict) and stage_sched, 'stage_n_schedule invalid'
    # fractions sum ~1
    frac_sum = sum(v['fraction'] for v in stage_sched.values())
    assert 0.95 <= frac_sum <= 1.05, f'stage fractions sum out of bounds: {frac_sum}'

    # external data placeholders
    ext_place = data['recommendations'].get('external_data_placeholders')
    assert ext_place and 'weather' in ext_place and 'soil' in ext_place

    # logs presence
    assert 'logs' in data and isinstance(data['logs'], list) and data['logs'], 'logs missing or empty'


client = TestClient(api_main.app)

def test_api_full_plan_endpoint():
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
    assert resp.status_code == 200, f'/full-plan endpoint failed: {resp.text}'
    data = resp.json()
    assert 'summary' in data and 'tables' in data
    assert '阶段汇总' in data['summary'] and isinstance(data['summary']['阶段汇总'], list)
    fert = data['tables']['肥料施用']
    for syn in EXTRA_FERT_SYNONYM:
        assert syn in fert
    assert '施肥比例' in fert and '阶段拆分' in fert

    # Additional API checks for new strategy fields
    strat = data['recommendations'].get('fertilizer_strategy')
    assert strat and 'adjusted_recommended_N' in strat
    assert 'stage_n_schedule' in strat and strat['stage_n_schedule']
    assert 'logs' in data and data['logs']
