from __future__ import annotations

r"""检查结果 JSON 的稳定契约路径，并打印关键农学/报告字段。

用途：
- 避免临时 `python - <<'PY'` 脚本直接索引旧中文键导致 KeyError
- 统一查看当前真实 `2_result.json` 的关键路径

运行（PowerShell）：
    python scripts\inspect_result_contract.py
    python scripts\inspect_result_contract.py --json E:\path\to\2_result.json
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from artifact_paths import find_latest_task_artifact


def _is_empty(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str) and v.strip() in {"", "—", "-", "N/A", "NA", "null", "none", "None"}:
        return True
    if isinstance(v, (list, dict)) and not v:
        return True
    return False


def deep_get(obj: Any, path: list[str], default: Any = None) -> Any:
    cur = obj
    for part in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(part)
    return default if _is_empty(cur) else cur


def _first_present(obj: Any, path_groups: list[list[str]]) -> list[tuple[str, Any]]:
    found: list[tuple[str, Any]] = []
    for group in path_groups:
        hit_path = None
        hit_value = None
        for path in group:
            value = deep_get(obj, path.split('.'), default=None)
            if value is not None:
                hit_path = path
                hit_value = value
                break
        if hit_path is not None:
            found.append((hit_path, hit_value))
    return found


def _fmt(v: Any) -> str:
    try:
        return json.dumps(v, ensure_ascii=False)
    except Exception:
        return repr(v)


def _default_result_path() -> Path:
    resources_out = ROOT / 'resources' / 'output'
    sidecar = resources_out / 'last_generated_path.txt'
    if sidecar.exists():
        p = Path(sidecar.read_text(encoding='utf-8').strip())
        if not p.is_absolute():
            p = (ROOT / p).resolve()
        if p.exists():
            return p
    latest = find_latest_task_artifact(resources_out, 'json')
    if latest is None:
        raise FileNotFoundError('未找到历史结果 JSON，请先运行一次任务生成')
    return latest


def _related_artifacts(result_path: Path) -> dict[str, Path | None]:
    task_dir = result_path.parent
    input_path = task_dir / '1_input.json'
    pdf_path = task_dir / '3_report.pdf'
    return {
        'task_dir': task_dir,
        'json': result_path,
        'input': input_path if input_path.exists() else None,
        'pdf': pdf_path if pdf_path.exists() else None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--json', dest='json_path', default=None, help='指定要检查的 2_result.json 路径')
    args = parser.parse_args(argv)

    result_path = Path(args.json_path).resolve() if args.json_path else _default_result_path()
    if not result_path.exists():
        raise SystemExit(f'结果文件不存在: {result_path}')

    result = json.loads(result_path.read_text(encoding='utf-8'))
    artifacts = _related_artifacts(result_path)

    path_groups = [
        ['summary.预测产量_kg每亩', 'computed.frontend_report_v2.yield.predicted_kg_mu'],
        ['summary.产能校准预测产量_kg每亩', 'recommendations.predicted_yield.realistic_kg_per_mu'],
        ['summary.yield_derivation_detail.组成法预测产量_kg每亩', 'summary.产量推导详情.组成法预测产量_kg每亩'],
        ['summary.yield_derivation_detail.每穗粒数_粒每穗', 'summary.产量推导详情.每穗粒数_粒每穗'],
        ['summary.yield_derivation_detail.环境应激因子', 'summary.产量推导详情.环境应激因子'],
        ['diagnostics.stress_breakdown.stress_loss_percent', 'computed.frontend_report_v2.yield.stress_loss_percent'],
        ['tables.群体指标.目标有效穗数(穗/㎡)', 'tables.群体指标.目标有效穗数_穗每平方米'],
        ['tables.群体指标.LAI最大值', 'tables.群体指标.估算LAI最大值'],
        ['tables.播种信息.播田播种量_公斤每亩'],
        ['tables.肥料施用.totals_kg_mu'],
        ['tables.肥料施用.phase_split_kg_mu'],
        ['tables.气象数据.digest.rain_total_mm', 'summary.weather_digest.rain_total_mm'],
    ]

    found = _first_present(result, path_groups)

    print('=== result contract inspector ===')
    print(f"task_dir: {artifacts['task_dir']}")
    print(f"json: {artifacts['json']}")
    print(f"input: {artifacts['input']}")
    print(f"pdf: {artifacts['pdf']}")

    print('\n=== resolved contract paths ===')
    for path, value in found:
        print(f'{path}: {_fmt(value)}')

    summary = result.get('summary') or {}
    tables = result.get('tables') or {}
    print('\n=== key hints ===')
    print('summary keys:', list(summary.keys())[:40])
    print('summary.yield_derivation_detail keys:', list((summary.get('yield_derivation_detail') or {}).keys()))
    print('tables keys:', list(tables.keys()))
    print('tables.群体指标 keys:', list((tables.get('群体指标') or {}).keys()))
    print('tables.产量与构成 keys:', list((tables.get('产量与构成') or {}).keys()))

    required = {
        'tables.群体指标.目标有效穗数(穗/㎡)': deep_get(result, ['tables', '群体指标', '目标有效穗数(穗/㎡)']),
        'summary.yield_derivation_detail.组成法预测产量_kg每亩': deep_get(result, ['summary', 'yield_derivation_detail', '组成法预测产量_kg每亩']),
        'diagnostics.stress_breakdown.stress_loss_percent': deep_get(result, ['diagnostics', 'stress_breakdown', 'stress_loss_percent']),
        'tables.播种信息.播田播种量_公斤每亩': deep_get(result, ['tables', '播种信息', '播田播种量_公斤每亩']),
    }
    missing = [path for path, value in required.items() if _is_empty(value)]
    if missing:
        print('\n!!! 缺失关键路径:')
        for path in missing:
            print(' -', path)
        return 2

    print('\nOK：关键结果契约路径可用。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
