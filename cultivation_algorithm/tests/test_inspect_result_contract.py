import json
import subprocess
import sys
from pathlib import Path

from generate_full_plan import execute_prescription_task
from tests.fixtures import require_demo_payload


def _load_demo_payload() -> dict:
    root = Path(__file__).resolve().parent.parent
    candidates = [
        root / 'resources' / 'data' / 'request_demo.json',
        root / 'resources' / 'input' / 'request_demo.json',
        root / 'data' / 'request_demo.json',
    ]
    demo_file = next((p for p in candidates if p.exists()), None)
    if demo_file is None:
        raise FileNotFoundError('request_demo.json not found')
    return json.loads(demo_file.read_text(encoding='utf-8'))


def test_inspect_result_contract_script_runs_and_prints_stable_paths():
    meta = execute_prescription_task(require_demo_payload())
    root = Path(__file__).resolve().parent.parent
    script = root / 'scripts' / 'inspect_result_contract.py'

    proc = subprocess.run(
        [sys.executable, str(script), '--json', meta['result_file']],
        cwd=str(root),
        capture_output=True,
    )

    stdout = proc.stdout.decode('utf-8', errors='replace')
    stderr = proc.stderr.decode('utf-8', errors='replace')

    assert proc.returncode == 0, stdout + '\n' + stderr
    assert '=== result contract inspector ===' in stdout
    assert 'summary.yield_derivation_detail.' in stdout
    assert 'tables.' in stdout and 'yield_derivation_detail' in stdout
    assert 'OK' in stdout
