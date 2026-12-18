"""pytest 全局设置：把运行环境切到离线 mock，避免测试消耗真实 API 额度。"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="travel_agent_test_"))

os.environ["AMAP_MODE"] = "mock"
os.environ["EVAL_BASE_DATE"] = "2026-12-18"
os.environ["LLM_API_KEY"] = "sk-test-fake-key"
os.environ["LLM_BASE_URL"] = "https://api.deepseek.com"
os.environ["LLM_MODEL"] = "deepseek-flash"
os.environ["AMAP_API_KEY"] = "test-amap-fake-key"
os.environ["CACHE_DIR"] = str(_TMP / "cache")
os.environ["RUNS_DIR"] = str(_TMP / "runs")
os.environ["RUN_BUDGET_CNY"] = "5"
os.environ["MAX_REPLAN"] = "3"
os.environ["MAX_STEPS"] = "12"

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def base_date():
    from datetime import date

    return date(2026, 12, 18)


@pytest.fixture(autouse=True)
def _reset_settings():
    from agent.config import reset_settings_cache
    from tools.attractions import _load

    reset_settings_cache()
    yield
    reset_settings_cache()
