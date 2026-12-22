# 后台也用付费 key（T-066）、朋友共享失效不静默切付费（T-075）、给对话留额度（T-076）。
from __future__ import annotations

import json
import time

import pytest

from pam.store.events import DELTA_TURN_DONE
from pam.tasking.bg_paid import AppUsage
from pam.model.llm import LLMError
from pam.entry.rpc import Rpc
from test_paid_fallback import MSGS, server, set_sources, use_real_llm  # noqa: F401


def wire(app):
    """同 App 装配：后台过 background.filter_chain，用量记进 bg_paid，共享失效走 lost_share。"""
    llm = use_real_llm(app, usage=AppUsage(app))
    return llm


def add_dead_share(app, state="kicked", first=True):
    """在来源列表最前面加一条已失效的朋友共享（被踢 / 撤销 / 过期：不进候选）。"""
    d = json.loads(app.db.kv_get("models.sources"))
    d["items"].append({"id": "s", "type": "share", "name": "老王", "relay": "http://127.0.0.1:9", "state": state, "state_msg": "分享方已把你移出这个共享"})
    d["order"] = (["s"] + d["order"]) if first else (d["order"] + ["s"])
    app.db.kv_set("models.sources", json.dumps(d))
    app.model_sources.sync(force=True)


async def test_background_skips_paid_until_switch_on_then_counts_usage(app, server, monkeypatch):
    llm = wire(app)
    set_sources(app, server, ["b"], {"b"}, monkeypatch)  # 只有付费 key
    assert app.bg_paid.need_ask() and app.bg_paid.view()["on"] is False
    assert (await llm.chat(MSGS)).text == "来自 b"  # 当面说话照用
    server.calls.clear()
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS, role="memory")
    assert ei.value.kind == "bg_paid_off" and server.calls == []  # 没开：后台一次都不发
    assert "后台也用付费 key" in (app.background.check("memory") or "")
    app.bg_paid.set(on=True)
    assert not app.bg_paid.need_ask() and app.background.check("memory") is None
    assert (await llm.chat(MSGS, role="memory")).text == "来自 b"
    u = app.bg_paid.usage()
    assert u["b|bg"]["prompt"] == 3 and u["b|bg"]["completion"] == 2 and u["b|fg"]["calls"] == 1
    assert app.bg_paid.view()["today"] == 5  # 上限只算后台
    await llm.aclose()


async def test_daily_cap_stops_background_not_foreground(app, server, monkeypatch):
    llm = wire(app)
    set_sources(app, server, ["b"], {"b"}, monkeypatch)
    app.bg_paid.set(on=True, cap=4)
    await llm.chat(MSGS, role="memory")  # 5 token：到了上限
    v = app.bg_paid.view()
    assert v["held"] == "cap" and v["cap"] == 4 and app.loops.spend()["bg_paid"]["held"] == "cap"
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS, role="memory")
    assert ei.value.kind == "bg_paid_cap"
    assert (await llm.chat(MSGS)).text == "来自 b"  # 当面说话不受限
    tomorrow = time.time() + 86400
    assert app.bg_paid.held(tomorrow) is None  # 第二天从 0 算
    app.bg_paid.set(cap=None)
    assert app.bg_paid.view()["cap"] == app.loops.cloud_default()
    await llm.aclose()


async def test_explicit_paid_model_still_own_first_in_background(app, server, monkeypatch):
    llm = wire(app)
    set_sources(app, server, ["a", "b"], {"b"}, monkeypatch)
    app.bg_paid.set(on=True)
    assert (await llm.chat(MSGS, role="memory", model="src:b")).text == "来自 a"  # 后台点名付费的：仍 自己的 > 付费的
    assert (await llm.chat(MSGS, model="src:b")).text == "来自 b"  # 前台点名就用它
    app.bg_paid.set(on=False)
    server.mode["a"] = "down"
    for k in list(llm._down):
        llm._down.pop(k)
    server.calls.clear()
    with pytest.raises(LLMError):
        await llm.chat(MSGS, role="memory", model="src:b")
    assert "b" not in server.calls  # 开关管着点名的付费模型
    await llm.aclose()


async def test_preempted_call_is_counted(app, server, monkeypatch):
    llm = wire(app)
    set_sources(app, server, ["b"], {"b"}, monkeypatch)
    prov = next(p for p in app.cfg.providers if p.name.endswith("#b"))
    llm._account(prov, "src:b", None, True, status="preempted", sent=[{"role": "user", "content": "你好" * 200}], tools=None)
    r = app.bg_paid.usage()["b|bg"]
    assert r["preempted"] == 1 and r["prompt"] > 0 and r["completion"] == 0 and r["kind"] == "paid"
    await llm.aclose()


async def test_share_lost_foreground_asks_and_survives_refresh(app, server, monkeypatch):
    llm = wire(app)
    set_sources(app, server, ["b"], {"b"}, monkeypatch)
    add_dead_share(app)
    server.calls.clear()
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS)
    e = ei.value
    assert e.kind == "paid_fallback_needs_ok" and e.paid_source["id"] == "b" and e.primary == {"id": "s", "name": "老王"}
    assert server.calls == []  # 不静默改用付费 key
    q = app.bus.subscribe(lambda ev: ev["event"] == DELTA_TURN_DONE)
    await app.agent.run_turn("你好", session_id="main")
    done = []
    while not q.empty():
        done.append(q.get_nowait()["payload"])
    assert any(d.get("paid_ask") for d in done)
    rpc = Rpc(app, background=lambda c: None)
    msgs = (await rpc.call("chat.history", {"session_id": "main"}))["messages"]
    te = [m for m in msgs if m["role"] == "user"][-1]["turn_error"]
    assert te["kind"] == "paid_fallback_needs_ok" and "老王" in te["message"] and te["paid_ask"]["source"]["id"] == "b"
    await rpc.call("models.paid_fallback.set", {"policy": "never"})  # 选了「不换」：刷新后不再出按钮
    msgs = (await rpc.call("chat.history", {"session_id": "main"}))["messages"]
    te = [m for m in msgs if m["role"] == "user"][-1]["turn_error"]
    assert "paid_ask" not in te and te["message"]
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS)
    assert ei.value.kind == "share_kicked"  # 照共享失效的原因报
    await llm.aclose()


async def test_share_lost_background_stops_and_says_once(app, server, monkeypatch):
    llm = wire(app)
    set_sources(app, server, ["b"], {"b"}, monkeypatch)
    add_dead_share(app, state="revoked")
    for _ in range(2):
        with pytest.raises(LLMError) as ei:
            await llm.chat(MSGS, role="memory")
        assert ei.value.kind == "bg_paid_off"
    rpc = Rpc(app, background=lambda c: None)
    msgs = (await rpc.call("chat.history", {"session_id": "main"}))["messages"]
    notes = [m for m in msgs if "老王" in (m.get("text") or "")]
    assert len(notes) == 1 and "后台也用付费 key" in notes[0]["text"]
    assert server.calls == []
    await llm.aclose()


def test_share_left_is_min_of_daily_and_total_and_resets_at_midnight(app):
    ms = app.model_sources
    lim = {"daily_tokens": 1000, "total_tokens": 500}
    it = {"id": "s", "name": "老王", "quota": {"limits": lim, "usage": {"today": 100, "total": 450}, "at": int(time.time())}}
    r = ms._share_row(it)
    assert (r["today_left"], r["total_left"], r["left"]) == (900, 50, 50)
    it["quota"]["at"] = int(time.time()) - 2 * 86400  # 额度是前天查的：今天的从 0 算
    r = ms._share_row(it)
    assert r["today_left"] == 1000 and r["left"] == 50


def test_share_reserve_uses_left(app, monkeypatch):
    from pam.jobs import run_center

    monkeypatch.setattr(run_center, "limit", lambda k, d: 20000 if k == "runs.share_reserve_tokens" else d)
    gate = app.background
    assert gate.share_stop({"left": 10000, "today_left": 900000}) == "共享算力的余量留给对话"
    assert gate.share_stop({"left": 50000}) is None
    assert gate.share_stop({"state": "total_limit"}).endswith("total_limit")


def test_total_limit_cools_an_hour():
    from pam.model.share_receive import cool_seconds

    assert cool_seconds("total_limit") == 3600.0 and cool_seconds("kicked") > 86400


async def test_models_set_asks_once_for_paid_only(app, server, monkeypatch):
    set_sources(app, server, ["b"], {"b"}, monkeypatch)
    rpc = Rpc(app, background=lambda c: None)
    lst = await rpc.call("models.list", {})
    assert lst["bg_paid"]["asked"] is False and lst["bg_paid"]["on"] is False
    v = await rpc.call("models.bg_paid.set", {"on": False})
    assert v["asked"] is True and not app.bg_paid.need_ask()
    with pytest.raises(Exception):
        await rpc.call("models.bg_paid.set", {"on": "yes"})
    with pytest.raises(Exception):
        await rpc.call("models.bg_paid.set", {"cap": -1})
    set_sources(app, server, ["a", "b"], {"b"}, monkeypatch)
    app.db.kv_set("models.bg_paid", None)
    assert not app.bg_paid.need_ask()  # 有免费来源：不问


def test_price_estimate_known_and_unknown(app):
    from pam.tasking.bg_paid import price_of

    p = price_of("deepseek", "deepseek-chat")
    assert p and p["in"] > 0 and p["currency"]
    assert price_of("custom", "whatever") is None
    app.bg_paid.record("x", "paid", "m", {"prompt_tokens": 10}, bg=True)
    assert app.bg_paid.cost() is None  # 认不出价：只给 token 数
