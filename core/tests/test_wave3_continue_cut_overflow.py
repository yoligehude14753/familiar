# Wave 3 T2：续写（_continue_cut）不能吞掉上下文溢出；慢本地推理首字超时不再被硬判网络故障冷却。
from __future__ import annotations

import httpx
import pytest

from pam.conf.config import Provider, load_config
from pam.model.llm import LLMClient, LLMError, LLMResult


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path)
    tok = tmp_path / "tok"
    tok.write_text("secret")
    c.providers = [Provider("relay", "http://relay/v1", tok, ["*"])]
    c.max_retries = 0
    c.fallback = []
    c.probe_ttl_s = 0
    return c


async def _cut_continue(llm, monkeypatch, *, res, err, emit=None, kind="too_long"):
    accounts = []

    async def fake_once(base, token, mdl, more, tools, jcb, *a, **k):
        if emit:
            await jcb(emit)
        raise err if isinstance(err, BaseException) else LLMError("input too long", None, kind)

    async def fake_account(*args, **kwargs):
        accounts.append((args, kwargs))
        return 1

    monkeypatch.setattr(llm, "_once", fake_once)
    monkeypatch.setattr(llm, "_account_off_loop", fake_account)
    monkeypatch.setattr("pam.base.cutoff.looks_cut", lambda t: "mid_line")
    return accounts


async def test_continue_cut_reraises_context_and_too_long(cfg, monkeypatch):
    llm = LLMClient(cfg)
    prov = cfg.providers[0]
    async def cb(t):
        return None

    for kind in ("context", "too_long"):
        res = LLMResult(text="第一行\n第二行半截而没有", finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 5})
        accounts = await _cut_continue(llm, monkeypatch, res=res, err=LLMError("超长了", None, kind))
        with pytest.raises(LLMError) as ei:
            await llm._continue_cut("chat", prov, False, "m", [{"role": "user", "content": "x"}], None, cb,
                                    None, None, None, None, None, res)
        assert ei.value.kind == kind
        # 没吐字就不记这条失败账（与普通失败一致）
        assert accounts == []


async def test_continue_cut_reraises_overflow_after_accounting_partial_output(cfg, monkeypatch):
    llm = LLMClient(cfg)
    prov = cfg.providers[0]
    async def cb(t):
        return None

    res = LLMResult(text="第一行\n第二行半截而没有", finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 5})
    accounts = await _cut_continue(llm, monkeypatch, res=res, err=LLMError("context overflow", None, "too_long"), emit="续写补全完成")
    with pytest.raises(LLMError) as ei:
        await llm._continue_cut("chat", prov, False, "m", [{"role": "user", "content": "x"}], None, cb,
                                None, None, None, None, None, res)
    assert ei.value.kind == "too_long"
    assert accounts, "已发出的续写片段必须记账后才抛错"
    kwargs = accounts[0][1]
    assert kwargs["status"] == "failed" and kwargs["out"] == "续写补全完成"


async def test_continue_cut_other_failure_still_returns_original_reply(cfg, monkeypatch):
    llm = LLMClient(cfg)
    prov = cfg.providers[0]
    async def cb(t):
        return None

    res = LLMResult(text="第一行\n第二行半截而没有", finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 5})
    accounts = await _cut_continue(llm, monkeypatch, res=res, err=LLMError("network blip", None, "network"), emit="续写补全完成")
    out = await llm._continue_cut("chat", prov, False, "m", [{"role": "user", "content": "x"}], None, cb,
                                  None, None, None, None, None, res)
    assert out is res and out.text == res.text
    assert accounts and accounts[0][1]["status"] == "failed" and accounts[0][1]["out"] == "续写补全完成"


def test_timeout_routes_through_classify_failure_without_network_cooldown(cfg):
    from pam.model.runtime_health import classify_failure

    llm = LLMClient(cfg)
    prov = cfg.providers[0]
    err = LLMError("首字超时", None, "timeout")
    assert classify_failure(err, provider=prov, model="m", has_alt=True) is None
    assert llm._apply_failure(prov, "m", err, has_alt=True) is None
    assert llm.health.until(prov.name) == 0.0
    assert not llm.health.why.get(prov.name)
    assert not llm.health.meta.get(prov.name, {}).get("consecutive_failures")


async def test_slow_local_timeout_with_alt_does_not_cool_provider(tmp_path, monkeypatch):
    """首字总时限（asyncio.timeout / 内建 TimeoutError）且还有备用模型时，不能再被强判成 network 冷却。"""
    cfg = load_config(tmp_path)
    cfg.providers = [Provider("local", "http://local.test/v1", None, ["*"])]
    cfg.fallback = ["m-fallback"]
    cfg.max_retries = 0
    cfg.probe_ttl_s = 0
    cfg.first_token_timeout_s = 5.0
    llm = LLMClient(cfg, transport=httpx.MockTransport(lambda req: httpx.Response(500)))
    prov = cfg.providers[0]
    model = cfg.model_for("chat")
    tried = []

    async def fake_once(self, base, token, model_name, *a, **k):
        tried.append(model_name)
        if model_name == model:
            raise TimeoutError("slow local prefill")
        return LLMResult(text="ok", model=model_name or model, finish_reason="stop", usage={"prompt_tokens": 3, "completion_tokens": 1})

    monkeypatch.setattr(LLMClient, "_once", fake_once)
    try:
        result = await llm.chat([{"role": "user", "content": "hi"}], role="chat", model=model, fallback=True)
        assert result.text == "ok"
        assert tried[0] == model and len(tried) >= 2  # 进入「有备用路」分支（旧代码在这里强判 network 冷却）
        assert llm.health.until(prov.name) == 0.0
        assert llm.health.why.get(prov.name) != "network"
        assert not llm.health.meta.get(prov.name, {}).get("consecutive_failures")
    finally:
        await llm.aclose()


@pytest.mark.parametrize("name,nxt", [
    ("silent_length_empty", LLMResult(text="", finish_reason="length", usage={"prompt_tokens": 260000, "completion_tokens": 0})),
    ("length_partial_text", LLMResult(text="续写了一半", finish_reason="length", usage={"prompt_tokens": 100, "completion_tokens": 7})),
])
async def test_continue_cut_length_or_silent_overflow_accounts_and_only_silent_is_context(cfg, monkeypatch, name, nxt):
    llm = LLMClient(cfg)
    prov = cfg.providers[0]
    accounts = []

    async def cb(t):
        return None

    async def fake_once(base, token, mdl, more, tools, jcb, *a, **k):
        return nxt

    async def fake_account(*args, **kwargs):
        accounts.append((args, kwargs))
        return 1

    monkeypatch.setattr(llm, "_once", fake_once)
    monkeypatch.setattr(llm, "_account_off_loop", fake_account)
    monkeypatch.setattr("pam.base.cutoff.looks_cut", lambda t: "mid_line")
    res = LLMResult(text="第一行\n第二行半截而没有", finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 5})
    if name == "silent_length_empty":
        with pytest.raises(LLMError) as ei:
            await llm._continue_cut("chat", prov, False, "m", [{"role": "user", "content": "x"}], None, cb,
                                    None, None, None, None, None, res)
        assert ei.value.kind == "context"
        assert accounts, "静默超限也必须把花掉的用量记一笔"
        kwargs = accounts[-1][1]
        assert kwargs["status"] == "failed" and kwargs["usage"] == nxt.usage
    else:
        # 普通 finish_reason=length（max_tokens 截断）不是上下文超长：不能抛 context、也不能把学到的窗口压小。
        out = await llm._continue_cut("chat", prov, False, "m", [{"role": "user", "content": "x"}], None, cb,
                                      None, None, None, None, None, res)
        assert out is res
        assert accounts and accounts[-1][1]["status"] == "ok" and accounts[-1][1]["usage"] == nxt.usage
        assert llm.learned_ctx("m") is None
