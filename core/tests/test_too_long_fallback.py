# 上下文超长（too_long，_once_body 发请求前就判定放不下）只排除当前候选，接着试后面的模型（旧仓 e9c449d18）；
# 所有候选都放不下时，最后的报错 kind 仍是 too_long，给用户的说明是「内容太多」那句，而不是「模型来源出错」。
# 复核旧分支 claude/fix-0410-model-memory 的「汇总报 too_long」时补的回归测试。跑：uv run pytest tests/test_too_long_fallback.py
import json

import httpx
import pytest

from pam.conf.config import Provider, load_config
from pam.model import model_profile
from pam.model.llm import LLMClient, LLMError
from pam.model.model_errors import explain

LONG_MESSAGES = [{"role": "user", "content": "字" * 60000}]
SMALL_WINDOW = 4000
BIG_WINDOW = 1048576


def sse_reply(text: str) -> bytes:
    chunk = {"model": "m", "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}]}
    return ("data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n").encode()


@pytest.fixture
def cfg(tmp_path):
    config = load_config(tmp_path)
    config.providers = [Provider("p", "http://10.0.0.5:8000/v1", None, ["*"])]
    config.max_retries = 0
    config.probe_ttl_s = 0
    return config


def windows_by_model(monkeypatch, windows: dict[str, int]) -> None:
    monkeypatch.setattr(model_profile, "context_window", lambda config, model, learned=None: windows.get(model, SMALL_WINDOW))


async def test_every_candidate_too_long_reports_too_long_without_sending(cfg, monkeypatch):
    cfg.fallback = ["model-b", "model-c"]
    windows_by_model(monkeypatch, {})
    sent_models: list[str] = []

    def upstream(request):
        sent_models.append(json.loads(request.content)["model"])
        return httpx.Response(500)

    client = LLMClient(cfg, transport=httpx.MockTransport(upstream))
    try:
        with pytest.raises(LLMError) as raised:
            await client.chat(LONG_MESSAGES, role="chat")
    finally:
        await client.aclose()

    assert raised.value.kind == "too_long"
    assert sent_models == []  # 放不下的内容一个字都没发给上游
    explained = explain(raised.value)
    assert explained["kind"] == "too_long"
    assert "内容太多" in explained["message"]


async def test_too_long_on_first_candidate_falls_back_to_bigger_window(cfg, monkeypatch):
    cfg.fallback = ["model-big"]
    windows_by_model(monkeypatch, {"model-big": BIG_WINDOW})
    sent_models: list[str] = []

    def upstream(request):
        sent_models.append(json.loads(request.content)["model"])
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_reply("ok"))

    client = LLMClient(cfg, transport=httpx.MockTransport(upstream))
    try:
        result = await client.chat(LONG_MESSAGES, role="chat")
    finally:
        await client.aclose()

    assert sent_models == ["model-big"]
    assert result.text == "ok"
