# 付费来源闸门（MVP A1「顺序链在付费来源前停下并提示，不自动切」，decisions-0392 第 4 条）：主力（平台 / 共享 / 本机局域网模型）不可用时，
# 排在后面的用户付费 key 不自动顶上；问用户一次（说明主力出了什么问题、要不要换），答了记住；后台调用没选过时在主聊天里提示一次、不静默失败。
from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web

from pam.conf.config import PLATFORM, SRC_PREFIX
from pam.store.events import DELTA_TURN_DONE
from pam.model.llm import LLMClient, LLMError, is_foreground
from pam.entry.rpc import Rpc


class FakeOpenAI:
    """/<path>/v1/chat/completions：mode[path] = down 回 503，其余回「来自 <path>」。"""

    def __init__(self):
        self.mode: dict[str, str] = {}
        self.calls: list[str] = []

    async def models(self, req: web.Request) -> web.Response:
        return web.json_response({"data": []})

    async def handle(self, req: web.Request) -> web.Response:
        path = req.match_info["path"]
        body = await req.json()
        self.calls.append(path)
        if self.mode.get(path) == "down":
            return web.json_response({"error": "engine restarting"}, status=503)
        return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": f"来自 {path}"},
                                                                       "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}})


@pytest.fixture
async def server():
    fake = FakeOpenAI()
    wa = web.Application()
    wa.router.add_post("/{path}/v1/chat/completions", fake.handle)
    wa.router.add_get("/{path}/v1/models", fake.models)
    runner = web.AppRunner(wa)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    fake.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    yield fake
    await runner.cleanup()


def use_real_llm(app, usage=None) -> LLMClient:
    """app 夹具的假模型换成真 LLMClient（构造时带上 model_sources 的同步和付费闸门，同 App 装配；usage 不给就不记账）。"""
    app.cfg.probe_ttl_s, app.cfg.max_retries = 0, 0
    llm = LLMClient(app.cfg, sources=app.model_sources, usage=usage)
    app.llm = llm
    return llm


def set_sources(app, server, order: list[str], paid: set[str], monkeypatch) -> None:
    """来源 = 假服务上的几个路径（不带 key）；paid 里的路径按付费 key 算（地址都是本机，按路径认）；平台组关掉。"""
    items = [{"id": p, "name": f"来源{p.upper()}", "preset": "custom", "base_url": f"{server.url}/{p}/v1", "model": f"m-{p}", "key": None} for p in order]
    app.db.kv_set("models.sources", json.dumps({"items": items, "order": order + [PLATFORM], "disabled": [PLATFORM]}))
    monkeypatch.setattr("pam.model.model_sources.is_paid", lambda u: any(f"/{p}/v1" in u for p in paid))
    app.model_sources.sync(force=True)


MSGS = [{"role": "user", "content": "hi"}]


async def test_stops_before_paid_explains_primary_and_asks(app, server, monkeypatch):
    llm = use_real_llm(app)
    set_sources(app, server, ["a", "b"], {"b"}, monkeypatch)
    assert (await llm.chat(MSGS)).text == "来自 a"
    server.mode["a"] = "down"
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS)
    e = ei.value
    assert e.kind == "paid_fallback_needs_ok" and e.paid_source == {"id": "b", "name": "来源B"} and e.primary == {"id": "a", "name": "来源A"}
    assert "b" not in server.calls  # 付费来源一次都没请求
    from pam.model.model_errors import explain

    info = explain(e, "zh")
    assert "来源A" in info["message"] and "来源B" in info["message"] and "模型来源那边出错了" in info["message"]  # 主力出了什么问题 + 要不要换
    assert info["source"]["id"] == "b" and info["reason_kind"] == "upstream"
    rpc = Rpc(app, background=lambda c: None)
    assert (await rpc.call("models.paid_fallback.get", {}))["policy"] == "ask"
    assert (await rpc.call("models.list", {}))["paid_fallback"] == {"policy": "ask"}
    await llm.aclose()


async def test_answer_once_is_remembered(app, server, monkeypatch):
    llm = use_real_llm(app)
    set_sources(app, server, ["a", "b"], {"b"}, monkeypatch)
    rpc = Rpc(app, background=lambda c: None)
    server.mode["a"] = "down"
    assert (await rpc.call("models.paid_fallback.set", {"policy": "allow"}))["policy"] == "allow"
    for k in list(llm._down):
        llm._down.pop(k)
    r = await llm.chat(MSGS)
    assert r.text == "来自 b" and r.provider.endswith("#b")  # 答了「换」：之后直接改用
    assert (await llm.chat(MSGS)).text == "来自 b"
    await rpc.call("models.paid_fallback.set", {"policy": "never"})
    for k in list(llm._down):
        llm._down.pop(k)
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS)
    assert ei.value.kind == "upstream"  # 答了「不换」：照原错误报，不再问
    with pytest.raises(Exception):
        await rpc.call("models.paid_fallback.set", {"policy": "sometimes"})
    await llm.aclose()


async def test_paid_first_or_free_behind_not_held(app, server, monkeypatch):
    llm = use_real_llm(app)
    set_sources(app, server, ["b", "a"], {"b"}, monkeypatch)  # 用户把付费来源排第一：那就是主力，不拦
    assert (await llm.chat(MSGS)).text == "来自 b"
    set_sources(app, server, ["a", "b", "c"], {"b"}, monkeypatch)  # 付费来源后面还有免费来源：跳过付费、先用免费的
    server.mode["a"] = "down"
    server.calls.clear()
    r = await llm.chat(MSGS)
    assert r.text == "来自 c" and "b" not in server.calls
    await llm.aclose()


async def test_background_blocked_posts_one_chat_notice(app, server, monkeypatch):
    llm = use_real_llm(app)
    set_sources(app, server, ["a", "b"], {"b"}, monkeypatch)
    server.mode["a"] = "down"
    for _ in range(2):  # 记忆整理之类的后台调用：两次都被拦，主聊天只提示一次
        with pytest.raises(LLMError):
            await llm.chat(MSGS, role="memory")
    rpc = Rpc(app, background=lambda c: None)
    msgs = (await rpc.call("chat.history", {"session_id": "main"}))["messages"]
    notes = [m for m in msgs if m.get("paid_ask")]
    assert len(notes) == 1 and "后台任务" in notes[0]["text"] and "来源B" in notes[0]["text"]
    assert notes[0]["paid_ask"]["source"]["id"] == "b" and notes[0]["paid_ask"]["primary"]["id"] == "a"
    # 用户答了以后后台按选择走：选「换」→ 后台调用直接用付费来源
    await rpc.call("models.paid_fallback.set", {"policy": "allow"})
    for k in list(llm._down):
        llm._down.pop(k)
    assert (await llm.chat(MSGS, role="memory")).text == "来自 b"
    # 改回每次问：再被拦时又能提示一次
    await rpc.call("models.paid_fallback.set", {"policy": "ask"})
    for k in list(llm._down):
        llm._down.pop(k)
    with pytest.raises(LLMError):
        await llm.chat(MSGS, role="memory")
    msgs = (await rpc.call("chat.history", {"session_id": "main"}))["messages"]
    assert len([m for m in msgs if m.get("paid_ask")]) == 2
    await llm.aclose()


async def test_foreground_turn_asks_in_failure_not_extra_notice(app, server, monkeypatch):
    llm = use_real_llm(app)
    set_sources(app, server, ["a", "b"], {"b"}, monkeypatch)
    server.mode["a"] = "down"
    q = app.bus.subscribe(lambda e: e["event"] == DELTA_TURN_DONE)
    await app.agent.run_turn("你好", session_id="main")
    done = None
    while not q.empty():
        ev = q.get_nowait()
        if ev["payload"].get("session_id") == "main" and ev["payload"].get("status") == "error":
            done = ev["payload"]
    assert done and done["error_kind"] == "paid_fallback_needs_ok" and "来源B" in done["error_message"]
    assert done["paid_ask"] == {"source": {"id": "b", "name": "来源B"}, "primary": {"id": "a", "name": "来源A"}}
    rpc = Rpc(app, background=lambda c: None)
    msgs = (await rpc.call("chat.history", {"session_id": "main"}))["messages"]
    assert not [m for m in msgs if m.get("paid_ask")]  # 前台在失败说明里问，不另发提示
    assert is_foreground() is False  # 回合结束不把前台标记漏到调用方
    await llm.aclose()


# ---------- M2 / P0-07：免费主力凭据不可读时，真实候选 / 列表 / 后台 / 错误解释仍按完整顺序认付费备用 ----------
def _set_raw_sources(app, server, entries: list[dict], paid: set[str], monkeypatch) -> None:
    app.db.kv_set("models.sources", json.dumps({"items": entries, "order": [e["id"] for e in entries] + [PLATFORM], "disabled": [PLATFORM]}))
    monkeypatch.setattr("pam.model.model_sources.is_paid", lambda u: any(f"/{p}/v1" in u for p in paid))
    app.model_sources.sync(force=True)


def _unreadable_entry(sid: str, server, model: str) -> dict:
    # 密文结构存在但本机解不开（例如本机密封密钥丢了）：sync 会把这条从 cfg.sources 过滤掉。
    return {"id": sid, "name": f"来源{sid.upper()}", "preset": "custom", "base_url": f"{server.url}/{sid}/v1", "model": model,
            "key": {"v": 1, "by": "local", "n": "not-base64!!", "c": "not-base64!!"}, "key_hint": "1111"}


async def test_paid_unreadable_primary_asks_and_never_calls_paid(app, server, monkeypatch):
    from pam.entry.rpc import Rpc
    from pam.model.model_errors import explain

    llm = use_real_llm(app)
    paid_entry = {"id": "b", "name": "来源B", "preset": "custom", "base_url": f"{server.url}/b/v1", "model": "m-b", "key": None}
    entries = [_unreadable_entry("a", server, "m-a"), paid_entry]
    _set_raw_sources(app, server, entries, {"b"}, monkeypatch)
    # 真实 sync 后 a 退出 cfg.sources，但完整顺序仍保留 a 在 b 前面
    assert [p.name for p in app.cfg.providers if p.user] == ["user:来源B#b"]
    order_rev = app.model_sources.view(refresh=False)["order_rev"]
    server.calls.clear()
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS)
    e = ei.value
    assert e.kind == "paid_fallback_needs_ok" and e.primary == {"id": "a", "name": "来源A"}
    assert e.paid_source == {"id": "b", "name": "来源B"}
    assert server.calls == []  # 付费上游请求 0
    lst = await Rpc(app, background=lambda c: None).call("models.list", {})
    assert lst["chat_state"] == "blocked" and lst["needs_paid_confirmation"] is True
    assert lst["order_rev"] == order_rev
    info = explain(e, "zh")
    assert "来源A" in info["message"] and "来源B" in info["message"]
    # 后台 pick 不把待确认的付费来源当备用
    assert app.background.pick("memory")[0] is None
    assert server.calls == []
    # 用户选 never：仍不请求付费
    app.db.kv_set("models.paid_fallback", "never")
    with pytest.raises(LLMError) as ei2:
        await llm.chat(MSGS)
    assert ei2.value.kind == "credential_unreadable"
    assert server.calls == []
    # 用户选 allow：合法回落
    app.db.kv_set("models.paid_fallback", "allow")
    assert (await llm.chat(MSGS)).text == "来自 b" and server.calls == ["b"]
    await llm.aclose()


async def test_paid_share_unreadable_keeps_share_reason(app, server, monkeypatch):
    llm = use_real_llm(app)
    paid_entry = {"id": "b", "name": "来源B", "preset": "custom", "base_url": f"{server.url}/b/v1", "model": "m-b", "key": None}
    share_entry = {"id": "s", "type": "share", "name": "老王", "relay": f"{server.url}/share", "share_id": "sh_x",
                   "model": "shared-model", "key": {"v": 1, "by": "local", "n": "bad!!", "c": "bad!!"}, "redeemed_at": 1}
    _set_raw_sources(app, server, [share_entry, paid_entry], {"b"}, monkeypatch)
    server.calls.clear()
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS)
    e = ei.value
    assert e.kind == "paid_fallback_needs_ok" and e.primary["id"] == "s" and e.paid_source["id"] == "b"
    assert server.calls == []
    app.db.kv_set("models.paid_fallback", "never")
    with pytest.raises(LLMError) as ei2:
        await llm.chat(MSGS)
    assert ei2.value.kind == "share_invalid" and server.calls == []
    await llm.aclose()


async def test_paid_cooled_source_second_generation_adds_zero_calls(app, server, monkeypatch):
    llm = use_real_llm(app)
    set_sources(app, server, ["a", "b"], {"b"}, monkeypatch)
    server.mode["a"] = "down"
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS)
    assert ei.value.kind == "paid_fallback_needs_ok" and "b" not in server.calls
    server.calls.clear()
    with pytest.raises(LLMError):
        await llm.chat(MSGS)
    assert server.calls == []  # 冷却中的主力第二次普通生成新增调用数为零（也不碰付费）
    await llm.aclose()


async def test_paid_background_pick_respects_bg_switch_and_budget(app, server, monkeypatch):
    llm = use_real_llm(app, usage=__import__("pam.tasking.bg_paid", fromlist=["AppUsage"]).AppUsage(app))
    set_sources(app, server, ["a", "b"], {"b"}, monkeypatch)
    app.bg_paid.set(on=True)
    server.mode["a"] = "down"
    with pytest.raises(LLMError):
        await llm.chat(MSGS, role="memory")  # 先让主力 a 冷却；付费 b 仍只是待确认备用
    server.calls.clear()
    assert app.background.pick("memory")[0] is None  # 付费备用需确认，后台 pick 不自动落过去
    assert "b" not in server.calls
    await llm.aclose()
