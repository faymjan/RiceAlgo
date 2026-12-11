import sys, pathlib
# Ensure project root is on sys.path for module imports in tests
PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 自动加载测试 fixtures
pytest_plugins = ["tests.fixtures"]
