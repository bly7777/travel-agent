"""LLM 客户端瞬态错误重试的离线测试。"""
from types import SimpleNamespace

from agent.config import get_settings
from agent.llm import LLMClient, _is_transient_error


class APIConnectionError(Exception):
    """模拟 openai.APIConnectionError（按类名识别）。"""


def _resp(content="ok"):
    msg = SimpleNamespace(content=content, tool_calls=[])
    choice = SimpleNamespace(message=msg, finish_reason="stop")
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=2, prompt_cache_hit_tokens=4, prompt_cache_miss_tokens=6)
    return SimpleNamespace(choices=[choice], usage=usage, model="deepseek-flash")


class FlakyCompletions:
    def __init__(self, fail_times=1, exc=None):
        self.n = 0
        self.fail_times = fail_times
        self.exc = exc or APIConnectionError("Connection error.")

    def create(self, **kwargs):
        self.n += 1
        if self.n <= self.fail_times:
            raise self.exc
        return _resp()


def test_is_transient_error_classification():
    assert _is_transient_error(APIConnectionError("x")) is True
    assert _is_transient_error(ConnectionError("x")) is True
    assert _is_transient_error(TimeoutError("x")) is True

    class APIStatusError(Exception):
        status_code = 502

    assert _is_transient_error(APIStatusError("bad gateway")) is True

    class BadRequest(Exception):
        status_code = 400

    assert _is_transient_error(BadRequest("bad request")) is False
    assert _is_transient_error(ValueError("x")) is False


def test_chat_retries_transient_connection_error(monkeypatch):
    import agent.llm as llm_mod

    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    cli = LLMClient(get_settings())
    fc = FlakyCompletions(fail_times=1)
    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=fc))
    monkeypatch.setattr(cli, "_get_client", lambda prov: fake_client)

    r = cli.chat([{"role": "user", "content": "hi"}], max_tokens=100)
    assert r["content"] == "ok"
    assert r["retries"] == 1
    assert fc.n == 2
    assert cli.calls == 1  # 只按成功的一次计费/计数
    assert cli.usage_log[-1]["retries"] == 1


def test_chat_raises_after_retries_exhausted(monkeypatch):
    import agent.llm as llm_mod

    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    cli = LLMClient(get_settings())
    fc = FlakyCompletions(fail_times=99)
    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=fc))
    monkeypatch.setattr(cli, "_get_client", lambda prov: fake_client)
    try:
        cli.chat([{"role": "user", "content": "hi"}], max_tokens=100)
        raise AssertionError("应当抛出 LLMError")
    except Exception as e:  # noqa: BLE001
        assert type(e).__name__ == "LLMError" and "Connection error" in str(e)
    assert fc.n == 3  # 每个 provider 尝试 3 次
