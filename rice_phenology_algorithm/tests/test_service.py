"""
rice-phenology-algorithm 接口测试
使用宜兴 2000 年真实数据验证所有接口。
运行方式：
  cd rice_phenology_algorithm
  pytest tests/test_service.py -v
前置条件：服务已在 18005 端口启动，或使用 TestClient 直接测试。
"""
import datetime
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from fastapi.testclient import TestClient
import main as service
from algorithm_runtime.task_cancellation import TaskCancelled
from main import app

# 用 with 语句触发 lifespan（编译 Java）
@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c

# ── 测试数据：宜兴 2000 年气象（从 CSV 读取）──────────────────

WEATHER_CSV = Path(__file__).parent.parent.parent / \
    "RiceDeve/RiceDeve/datatemplate/weather/江苏-宜兴.csv"

# 如果 CSV 不存在，用内嵌的最小数据（仅用于 CI 环境）
_MINIMAL_WEATHER = {
    "dates": [
        f"2000-{m:02d}-{d:02d}"
        for m, days in [(1,31),(2,29),(3,31),(4,30),(5,31),(6,30),
                        (7,31),(8,31),(9,30),(10,31),(11,30),(12,31)]
        for d in range(1, days+1)
    ],
    "tmax": [10.0] * 366,
    "tmin": [5.0]  * 366,
}


def _load_yixing_weather():
    """加载宜兴气象数据，返回 {dates, tmax, tmin}"""
    if not WEATHER_CSV.exists():
        return _MINIMAL_WEATHER
    dates, tmax, tmin = [], [], []
    with open(WEATHER_CSV, encoding="gb2312", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("$") or line.startswith("#"):
                continue
            parts = line.split(",")
            dp = parts[1].strip().split("/")
            d = datetime.date(int(dp[0]), int(dp[1]), int(dp[2]))
            dates.append(d.isoformat())
            tmax.append(float(parts[2]))
            tmin.append(float(parts[3]))
    return {"dates": dates, "tmax": tmax, "tmin": tmin}


WEATHER = _load_yixing_weather()

# 宜兴品种参数（来自 RiceParams.csv）
VARIETY_PARAMS = [2.5, 31.35, 30.6, 2.36, 8.09330709, 0.751, 0.905, 5.0, 0.42, 0.0, 0.0]

# 2000 年预期结果（来自 simulate.csv）
EXPECTED_2000 = {
    "sowing":        "2000-06-06",
    "emergence":     "2000-06-10",
    "transplanting": None,
    "tillering":     "2000-07-16",
    "jointing":      "2000-08-13",
    "booting":       "2000-08-29",
    "heading":       "2000-09-02",
    "flowering":     "2000-09-05",
    "filling":       "2000-09-15",
    "maturity":      "2000-10-20",
}


# ── 测试：health ──────────────────────────────────────────

def test_health_returns_200(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 200
    assert body["data"]["service"] == "rice-phenology-algorithm"


def test_health_java_ready(client):
    r = client.get("/api/health")
    body = r.json()
    assert body["data"]["ok"] is True, "Java 未就绪，检查 JDK 是否安装"


# ── 测试：version ─────────────────────────────────────────

def test_version_returns_200(client):
    r = client.get("/api/version")
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 200
    assert "service_version" in body["data"]
    assert "algorithm_id" in body["data"]
    assert body["data"]["validation_status"] == "ready_for_service_wrapper"


# ── 测试：manifest ────────────────────────────────────────

def test_manifest_returns_200(client):
    r = client.get("/api/manifest")
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 200
    d = body["data"]
    assert d["algorithm_id"] == "rice-phenology"
    assert "input_schema" in d
    assert "output_schema" in d
    assert "limitations" in d
    assert len(d["limitations"]) > 0


def test_manifest_has_warning(client):
    r = client.get("/api/manifest")
    body = r.json()
    assert "warning" in body["data"]
    assert "needs_parameter_confirmation" in body["data"]["warning"]


def test_product_ui_exposes_common_tool_sections(client):
    response = client.get("/")
    assert response.status_code == 200
    html = response.text
    for label in ("数据输入", "算法参数", "执行", "进度", "结果", "Artifacts", "限制与说明"):
        assert label in html
    assert "confidence" not in html.lower()


def test_manifest_declares_real_async_lifecycle(client):
    data = client.get("/api/manifest").json()["data"]
    routes = data["execution"]["canonical_routes"]
    assert routes["submit"] == "POST /api/tasks"
    assert routes["cancel"] == "POST /api/tasks/{task_id}/cancel"
    assert data["execution"]["cancel_supported"] is True


# ── 测试：predict 基本可用性 ──────────────────────────────

def test_predict_returns_200(client):
    payload = {
        "weather": WEATHER,
        "dates": {"sowing_date": "2000-06-06", "transplanting_date": None},
        "variety_params": {"params": VARIETY_PARAMS},
        "metadata": {
            "region": "江苏宜兴",
            "year": 2000,
            "rice_type": "direct_seeded",
            "parameter_status": "needs_parameter_confirmation",
        },
    }
    r = client.post("/api/predict", json=payload)
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 200
    assert body["msg"] == "预测成功"


def test_predict_has_10_stage_fields(client):
    payload = {
        "weather": WEATHER,
        "dates": {"sowing_date": "2000-06-06", "transplanting_date": None},
        "variety_params": {"params": VARIETY_PARAMS},
    }
    r = client.post("/api/predict", json=payload)
    body = r.json()
    dates = body["data"]["phenology_dates"]
    expected_keys = {"sowing", "emergence", "transplanting", "tillering",
                     "jointing", "booting", "heading", "flowering", "filling", "maturity"}
    assert set(dates.keys()) == expected_keys


def test_predict_direct_seeded_transplanting_is_null(client):
    """直播稻 transplanting 应为 null，且有 warning 说明"""
    payload = {
        "weather": WEATHER,
        "dates": {"sowing_date": "2000-06-06", "transplanting_date": None},
        "variety_params": {"params": VARIETY_PARAMS},
        "metadata": {"parameter_status": "needs_parameter_confirmation"},
    }
    r = client.post("/api/predict", json=payload)
    body = r.json()
    assert body["data"]["phenology_dates"]["transplanting"] is None
    warnings = body["data"]["warnings"]
    assert any("直播稻" in w for w in warnings)


def test_predict_has_parameter_status_warning(client):
    """needs_parameter_confirmation 时应有 warning"""
    payload = {
        "weather": WEATHER,
        "dates": {"sowing_date": "2000-06-06"},
        "variety_params": {"params": VARIETY_PARAMS},
        "metadata": {"parameter_status": "needs_parameter_confirmation"},
    }
    r = client.post("/api/predict", json=payload)
    body = r.json()
    warnings = body["data"]["warnings"]
    assert any("品种参数" in w for w in warnings)
    assert body["data"]["parameter_status"] == "needs_parameter_confirmation"


def test_predict_has_raw_stage_values(client):
    """raw_stage_values 应为长度 10 的整数列表"""
    payload = {
        "weather": WEATHER,
        "dates": {"sowing_date": "2000-06-06"},
        "variety_params": {"params": VARIETY_PARAMS},
    }
    r = client.post("/api/predict", json=payload)
    body = r.json()
    raw = body["data"]["raw_stage_values"]
    assert isinstance(raw, list)
    assert len(raw) == 10
    assert all(isinstance(v, int) for v in raw)


def test_async_task_reaches_success_and_result_is_readable(client):
    payload = {
        "weather": WEATHER,
        "dates": {"sowing_date": "2000-06-06"},
        "variety_params": {"params": VARIETY_PARAMS},
    }
    submitted = client.post("/api/tasks", json=payload).json()["data"]
    task_id = submitted["task_id"]
    for _ in range(100):
        task = client.get(f"/api/tasks/{task_id}").json()["data"]
        if task["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            break
        time.sleep(0.05)
    assert task["status"] == "SUCCEEDED"
    result = client.get(f"/api/tasks/{task_id}/result")
    assert result.status_code == 200
    assert "phenology_dates" in result.json()["data"]


def test_real_java_process_is_terminated_by_cancel(monkeypatch, tmp_path):
    source = tmp_path / "SlowRunner.java"
    source.write_text(
        "public class SlowRunner { public static void main(String[] a) throws Exception { "
        "System.in.readAllBytes(); Thread.sleep(30000); } }",
        encoding="utf-8",
    )
    compiled = service.subprocess.run(["javac", str(source)], capture_output=True, text=True)
    if compiled.returncode != 0:
        pytest.skip("javac unavailable")
    monkeypatch.setattr(service, "JAVA_DIR", tmp_path)
    monkeypatch.setattr(service, "RUNNER_CLASS", "SlowRunner")
    cancelled = threading.Event()
    threading.Timer(0.25, cancelled.set).start()
    started = time.monotonic()
    with pytest.raises(TaskCancelled):
        service._call_java({}, cancel_check=cancelled.is_set, timeout_seconds=10)
    assert time.monotonic() - started < 5


# ── 测试：predict 农艺正确性（宜兴 2000 年）────────────────

@pytest.mark.skipif(not WEATHER_CSV.exists(), reason="宜兴气象 CSV 不存在")
def test_predict_yixing_2000_exact_match(client):
    """宜兴 2000 年结果应与 simulate.csv 参考值完全一致（已验证）"""
    payload = {
        "weather": WEATHER,
        "dates": {"sowing_date": "2000-06-06", "transplanting_date": None},
        "variety_params": {"params": VARIETY_PARAMS},
        "metadata": {"region": "江苏宜兴", "year": 2000},
    }
    r = client.post("/api/predict", json=payload)
    body = r.json()
    dates = body["data"]["phenology_dates"]
    for stage, expected in EXPECTED_2000.items():
        assert dates[stage] == expected, \
            f"Stage {stage}: got {dates[stage]}, expected {expected}"


# ── 测试：输入校验 ────────────────────────────────────────

def test_predict_wrong_params_length(client):
    """params 长度不是 11 应返回 422"""
    payload = {
        "weather": WEATHER,
        "dates": {"sowing_date": "2000-06-06"},
        "variety_params": {"params": [1.0, 2.0]},  # 只有 2 个
    }
    r = client.post("/api/predict", json=payload)
    assert r.status_code == 422


def test_predict_mismatched_weather_arrays(client):
    """weather 数组长度不一致应返回 400"""
    payload = {
        "weather": {
            "dates": ["2000-01-01", "2000-01-02"],
            "tmax":  [10.0],          # 长度不一致
            "tmin":  [5.0, 4.0],
        },
        "dates": {"sowing_date": "2000-06-06"},
        "variety_params": {"params": VARIETY_PARAMS},
    }
    r = client.post("/api/predict", json=payload)
    assert r.status_code == 400
