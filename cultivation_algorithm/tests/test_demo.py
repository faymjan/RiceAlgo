import os
import sys
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, PROJECT_ROOT)

from generate_full_plan import execute_prescription_task
from tests.fixtures import get_demo_payload_path, load_demo_payload, require_demo_payload


def test_demo_execute_prescription_task_end_to_end():
    payload = require_demo_payload()
    meta = execute_prescription_task(payload)

    assert meta["status"] == "success"
    assert meta["task_id"].startswith("prescription_")
    assert Path(meta["task_dir"]).exists()
    assert Path(meta["input_file"]).exists()
    assert Path(meta["result_file"]).exists()
    assert Path(meta["pdf_file"]).exists()
    assert meta["artifacts"]["input"]["name"] == "1_input.json"
    assert meta["artifacts"]["json"]["name"] == "2_result.json"
    assert meta["artifacts"]["pdf"]["name"] == "3_report.pdf"


def run_pure_test():
    demo_file = get_demo_payload_path()

    try:
        payload = load_demo_payload()
    except FileNotFoundError:
        print(f"❌ 找不到输入数据: {demo_file}")
        return

    print("🚀 将数据推入系统核心引擎...")

    try:
        meta = execute_prescription_task(payload)
        print("🎉 系统引擎处理成功！输出结果如下：")
        print(f"  ├─ 任务 ID: {meta['task_id']}")
        print(f"  ├─ 产出目录: {meta['task_dir']}")
        print(f"  ├─ 1. 原始输入: {meta['input_file']}")
        print(f"  ├─ 2. 计算结果: {meta['result_file']}")
        print(f"  └─ 3. PDF 报告: {meta['pdf_file']}")
    except Exception as e:
        print(f"❌ 系统引擎执行崩溃: {e}")


if __name__ == "__main__":
    run_pure_test()
