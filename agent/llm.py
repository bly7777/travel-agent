"""OpenAI 兼容 LLM 客户端：主/备切换、用量与费用估算、单任务费用熔断。"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from agent.config import Settings, get_settings

try:  # openai>=1.0（含 3.x）
    from openai import OpenAI
except Exception:  # pragma: no cover
    OpenAI = None  # type: ignore

# DeepSeek 错峰价（美元 / 百万 tokens）：缓存命中输入 / 未命中输入 / 输出
_PRICING_FLASH = {"cache_hit": 0.003, "cache_miss": 0.15, "output": 0.6}
_MODEL_FACTOR = {"pro": 3.5, "reasoner": 3.0}
_USD_CNY = 7.1
_CN_TZ = timezone(timedelta(hours=8))


class LLMError(RuntimeError):
    pass


class BudgetExceeded(LLMError):
    pass


def is_peak_time(now: datetime | None = None) -> bool:
    """北京时间工作日 09:00–12:00、14:00–18:00 为高峰。"""
    now = now or datetime.now(_CN_TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_CN_TZ)
    else:
        now = now.astimezone(_CN_TZ)
    if now.weekday() >= 5:
        return False
    hm = now.hour * 60 + now.minute
    return (9 * 60 <= hm < 12 * 60) or (14 * 60 <= hm < 18 * 60)


def estimate_cost_cny(usage: dict[str, Any], model: str, now: datetime | None = None) -> float:
    """按 DeepSeek 公开单价估算单次调用费用（元）。仅用于成本监控，以账单为准。"""
    if not usage:
        return 0.0
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    hit = int(usage.get("prompt_cache_hit_tokens") or 0)
    miss = int(usage.get("prompt_cache_miss_tokens") or 0)
    if hit == 0 and miss == 0:
        miss = prompt
    factor = 1.0
    low = (model or "").lower()
    for k, f in _MODEL_FACTOR.items():
        if k in low:
            factor = f
    peak_mult = 2.0 if is_peak_time(now) else 1.0
    usd = (hit * _PRICING_FLASH["cache_hit"] + miss * _PRICING_FLASH["cache_miss"] + completion * _PRICING_FLASH["output"]) / 1_000_000.0
    return round(usd * factor * peak_mult * _USD_CNY, 6)


class LLMClient:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.usage_log: list[dict[str, Any]] = []
        self.cost_cny: float = 0.0
        self.calls: int = 0
        self._clients: dict[str, Any] = {}

    # ------------------------------------------------------------------
    def _providers(self) -> list[dict[str, str]]:
        s = self.settings
        out: list[dict[str, str]] = []
        if s.llm_ready():
            out.append({"name": "primary", "base_url": s.llm_base_url, "api_key": s.llm_api_key, "model": s.llm_model})
        fb_ok = bool(s.llm_fallback_api_key) and not s.llm_fallback_api_key.lower().startswith(("your-", "sk-your"))
        if fb_ok and s.llm_fallback_model:
            out.append({"name": "fallback", "base_url": s.llm_fallback_base_url or s.llm_base_url, "api_key": s.llm_fallback_api_key, "model": s.llm_fallback_model})
        if not out:
            raise LLMError("未配置 LLM_API_KEY：请在 .env 中填写 LLM_API_KEY（DeepSeek 开放平台），或将 AMAP/演示切换为离线模式。")
        return out

    def _get_client(self, prov: dict[str, str]):
        if OpenAI is None:  # pragma: no cover
            raise LLMError("openai 包未安装，请先 pip install -r requirements.txt")
        key = prov["name"]
        if key not in self._clients:
            self._clients[key] = OpenAI(
                base_url=prov["base_url"],
                api_key=prov["api_key"],
                timeout=self.settings.llm_timeout,
                max_retries=0,
            )
        return self._clients[key]

    def _check_budget(self) -> None:
        if self.cost_cny > self.settings.run_budget_cny:
            raise BudgetExceeded(
                f"本次任务模型费用估算已达 {self.cost_cny:.3f} 元，超过单次上限 {self.settings.run_budget_cny:.2f} 元，已熔断停止（可在 .env 调整 RUN_BUDGET_CNY）"
            )

    # ------------------------------------------------------------------
    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        response_format: dict[str, Any] | None = None,
        temperature: float | None = 0.2,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """一次对话补全，返回统一结构（含 tool_calls / usage / 费用估算）。"""
        self._check_budget()
        last_err: Exception | None = None
        for prov in self._providers():
            client = self._get_client(prov)
            kwargs: dict[str, Any] = {
                "model": prov["model"],
                "messages": messages,
                "max_tokens": int(max_tokens or self.settings.llm_max_tokens),
            }
            if tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = tool_choice or "auto"
            if response_format:
                kwargs["response_format"] = response_format
            if temperature is not None:
                kwargs["temperature"] = temperature
            t0 = time.perf_counter()
            transient_attempts = 3
            for attempt in range(transient_attempts):
                try:
                    try:
                        resp = client.chat.completions.create(**kwargs)
                    except Exception as e:  # noqa: BLE001
                        msg = str(e).lower()
                        # 某些模型不支持 temperature / response_format：去掉后重试一次
                        if "temperature" in msg or "response_format" in msg or "json_object" in msg:
                            retry_kw = {k: v for k, v in kwargs.items() if k not in ("temperature", "response_format")}
                            resp = client.chat.completions.create(**retry_kw)
                        else:
                            raise
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    if _is_transient_error(e) and attempt < transient_attempts - 1:
                        time.sleep(0.8 * (2 ** attempt))  # 瞬态网络/限流：退避后重试
                        continue
                    break
                latency_ms = round((time.perf_counter() - t0) * 1000)
                return self._normalize(resp, prov, latency_ms, retries=attempt)
        raise LLMError(f"LLM 调用失败：{last_err}")

    def _normalize(self, resp: Any, prov: dict[str, str], latency_ms: int, retries: int = 0) -> dict[str, Any]:
        choice = (resp.choices or [None])[0]
        msg = getattr(choice, "message", None)
        content = getattr(msg, "content", None) or ""
        tool_calls: list[dict[str, Any]] = []
        for tc in (getattr(msg, "tool_calls", None) or []):
            fn = getattr(tc, "function", None)
            tool_calls.append({
                "id": getattr(tc, "id", "") or f"call_{len(tool_calls)}",
                "name": getattr(fn, "name", "") or "",
                "arguments": getattr(fn, "arguments", None) or "{}",
            })
        usage_obj = getattr(resp, "usage", None)
        usage: dict[str, Any] = {}
        if usage_obj is not None:
            if hasattr(usage_obj, "model_dump"):
                usage = usage_obj.model_dump(exclude_none=True)
            elif isinstance(usage_obj, dict):
                usage = dict(usage_obj)
            else:
                uses = {}
                for k in ("prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens"):
                    uses[k] = getattr(usage_obj, k, None)
                usage = {k: v for k, v in uses.items() if v is not None}
        model_name = getattr(resp, "model", None) or prov["model"]
        cost = estimate_cost_cny(usage, model_name)
        self.cost_cny = round(self.cost_cny + cost, 6)
        self.calls += 1
        rec = {
            "calls": self.calls, "provider": prov["name"], "model": model_name,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "cache_hit_tokens": usage.get("prompt_cache_hit_tokens"),
            "cache_miss_tokens": usage.get("prompt_cache_miss_tokens"),
            "cost_cny": cost, "latency_ms": latency_ms, "retries": retries,
        }
        self.usage_log.append(rec)
        return {
            "content": content,
            "tool_calls": tool_calls,
            "usage": usage,
            "model": model_name,
            "provider": prov["name"],
            "latency_ms": latency_ms,
            "cost_cny": cost,
            "retries": retries,
            "finish_reason": getattr(choice, "finish_reason", None),
        }

    # ------------------------------------------------------------------
    def chat_json(self, messages: list[dict[str, Any]], max_tokens: int | None = 1200) -> dict[str, Any]:
        """要求模型输出纯 JSON（用于槽位抽取）。解析失败会尝试兜底提取。"""
        resp = self.chat(messages, response_format={"type": "json_object"}, temperature=0.0, max_tokens=max_tokens)
        text = (resp.get("content") or "").strip()
        obj = parse_json_loose(text)
        if obj is None:
            # 再给一次机会：要求只输出 JSON
            fix_msgs = list(messages) + [
                {"role": "assistant", "content": text or "(空)"},
                {"role": "user", "content": "你上一次输出不是合法 JSON。请只输出一个 JSON 对象，不要任何解释或 Markdown。"},
            ]
            resp2 = self.chat(fix_msgs, response_format={"type": "json_object"}, temperature=0.0, max_tokens=max_tokens)
            obj = parse_json_loose(resp2.get("content") or "")
            resp = resp2
        if obj is None:
            raise LLMError(f"模型未返回合法 JSON：{(resp.get('content') or '')[:200]}")
        resp["json"] = obj
        return resp


_JSON_BLOCK = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def _is_transient_error(exc: BaseException) -> bool:
    """判断是否为可重试的瞬态错误（网络连接/超时/限流/服务端 5xx）。"""
    name = type(exc).__name__
    if name in (
        "APIConnectionError", "APITimeoutError", "RateLimitError", "InternalServerError",
        "ServiceUnavailableError", "ConnectError", "ReadTimeout", "ConnectTimeout",
        "RemoteProtocolError", "TimeoutException", "NetworkError",
    ):
        return True
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and (status == 429 or status >= 500):
        return True
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    return False


def parse_json_loose(text: str) -> dict[str, Any] | None:
    """容忍 ```json 代码块与前后说明文字的 JSON 提取。"""
    if not text:
        return None
    t = text.strip()
    for cand in (t,):
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    m = _JSON_BLOCK.search(t)
    if m:
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    start = t.find("{")
    end = t.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(t[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    return None
