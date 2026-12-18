"""全局配置：从 .env / 环境变量 / Streamlit secrets 读取。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=False)

_PLACEHOLDER_MARKS = ("your-", "sk-your", "changeme", "replace-me", "xxx")


def _secret(key: str) -> str | None:
    """兼容 Streamlit Cloud 的 st.secrets（本地无 secrets.toml 时静默忽略）。"""
    try:
        import streamlit as st  # noqa: WPS433

        if key in st.secrets:
            return str(st.secrets[key])
    except Exception:  # pragma: no cover - 非 Streamlit 运行时
        pass
    return None


def _env(key: str, default: str = "") -> str:
    v = os.getenv(key)
    if v not in (None, ""):
        return v
    s = _secret(key)
    if s not in (None, ""):
        return s
    return default


def _looks_placeholder(v: str) -> bool:
    v = (v or "").strip()
    if not v:
        return True
    low = v.lower()
    return any(low.startswith(m) or low == m for m in _PLACEHOLDER_MARKS)


@dataclass
class Settings:
    root: Path = ROOT
    data_dir: Path = ROOT / "data"
    cache_dir: Path = ROOT / "cache"
    runs_dir: Path = ROOT / "runs"
    attractions_csv: Path = ROOT / "data" / "attractions.csv"

    # LLM（OpenAI 兼容）
    llm_base_url: str = "https://api.deepseek.com"
    llm_api_key: str = ""
    llm_model: str = "deepseek-flash"
    llm_fallback_base_url: str = ""
    llm_fallback_api_key: str = ""
    llm_fallback_model: str = ""
    llm_timeout: float = 90.0
    llm_max_tokens: int = 32768

    # 高德
    amap_api_key: str = ""
    amap_mode: str = "live"  # live | mock
    amap_timeout: float = 20.0
    cache_ttl_weather_h: float = 24.0
    cache_ttl_other_h: float = 168.0

    # Agent 控制
    max_steps: int = 12
    max_replan: int = 3
    daily_max_activity_h: float = 9.0
    run_budget_cny: float = 0.5
    eval_base_date: str = ""  # YYYY-MM-DD，设置后所有相对日期以此为"今天"（评测复现用）

    def llm_ready(self) -> bool:
        return not _looks_placeholder(self.llm_api_key)

    def amap_ready(self) -> bool:
        return not _looks_placeholder(self.amap_api_key)

    def effective_amap_mode(self) -> str:
        """未配置 Key 时自动降级为 mock，避免现场报错。"""
        if self.amap_mode.lower() == "mock":
            return "mock"
        return "live" if self.amap_ready() else "mock"


def _f(v: str, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _i(v: str, default: int) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    s = Settings()
    s.llm_base_url = _env("LLM_BASE_URL", s.llm_base_url) or s.llm_base_url
    s.llm_api_key = _env("LLM_API_KEY", "")
    s.llm_model = _env("LLM_MODEL", s.llm_model) or s.llm_model
    s.llm_fallback_base_url = _env("LLM_FALLBACK_BASE_URL", "")
    s.llm_fallback_api_key = _env("LLM_FALLBACK_API_KEY", "")
    s.llm_fallback_model = _env("LLM_FALLBACK_MODEL", "")
    s.llm_max_tokens = _i(_env("LLM_MAX_TOKENS", "32768"), 32768)

    s.amap_api_key = _env("AMAP_API_KEY", "")
    s.amap_mode = (_env("AMAP_MODE", "live") or "live").lower()

    s.cache_ttl_weather_h = _f(_env("CACHE_TTL_WEATHER_H", "24"), 24.0)
    s.cache_ttl_other_h = _f(_env("CACHE_TTL_OTHER_H", "168"), 168.0)
    s.max_steps = _i(_env("MAX_STEPS", "12"), 12)
    s.max_replan = _i(_env("MAX_REPLAN", "3"), 3)
    s.daily_max_activity_h = _f(_env("DAILY_MAX_ACTIVITY_H", "9"), 9.0)
    s.run_budget_cny = _f(_env("RUN_BUDGET_CNY", "0.5"), 0.5)
    s.eval_base_date = _env("EVAL_BASE_DATE", "")
    cache_dir = _env("CACHE_DIR", "")
    runs_dir = _env("RUNS_DIR", "")
    if cache_dir:
        s.cache_dir = Path(cache_dir)
    if runs_dir:
        s.runs_dir = Path(runs_dir)
    return s


def reset_settings_cache() -> None:
    get_settings.cache_clear()
