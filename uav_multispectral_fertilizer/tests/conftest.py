import os
import sys

# 保证测试运行时可以直接 import 项目根目录下的模块（如 prescription_service）
ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

def pytest_configure(config):
    os.environ.setdefault("OMP_NUM_THREADS", "1")


# FastAPI 测试客户端
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="session")
def client():
    # 延迟导入，避免在收集阶段就触发 heavy import
    from web_app import app

    return TestClient(app)
