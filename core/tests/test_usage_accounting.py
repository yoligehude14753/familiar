# 用量统一记账（pam.ledger，docs/design/usage-accounting.md）：usage 表是唯一权威记录，按「实际已经消耗」记——
# 成功 / 取消 / 失败（流中断）/ 被撤下重做各自记账量、estimated 标记、redo_of 关联、来源与 origin 写入、后台付费上限含中断、
# 朋友代跑和分享通道对账（零差异 / 有差异）、新库带齐用量列。
# 真 LLMClient 打本机假 OpenAI 服务（SSE，可在半路断 / 挂住），不连网。
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time

import pytest
from aiohttp import web

from pam.store import db as dbm
from pam.store import ledger
from pam.model import model_gate
from pam.tasking.bg_paid import AppUsage
from pam.model.llm import LLMClient, LLMError
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from test_compute_share import on, req, run_req, tiny_reply  # noqa: F401
from test_paid_fallback import MSGS, set_sources

PARTIAL = "这是已经流出来的半截话，" * 4


class FakeUpstream:
    """/<path>/v1/chat/completions：mode[path]：ok 一次回完（有 usage）/ nousage 一次回完（没有 usage）/ cut 流出半截后上游报错 /
    hang 流出半截后挂住 / down 503 / hold_first 第一个请求挂住（等被撤下），之后的立即回。"""

    def __init__(self):
        self.mode: dict[str, str] = {}
        self.calls: list[str] = []
        self.sse_usage: dict | None = None
        self.first = asyncio.Event()  # 第一个请求到了
        self.release = asyncio.Event()  # 收尾时放开挂住的请求，别让 runner.cleanup 干等

    async def models(self, req: web.Request) -> web.Response:
        return web.json_response({"data": []})

    @staticmethod
    def chunk(text: str) -> bytes:
        return ("data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": text}}]}, ensure_ascii=False) + "\n\n").encode()

    async def handle(self, req: web.Request) -> web.StreamResponse:
        path = req.match_info["path"]
        body = await req.json()
        self.calls.append(path)
        mode = self.mode.get(path, "ok")
        if mode == "down":
            return web.json_response({"error": "engine restarting"}, status=503)
        if mode == "hold_first" and len(self.calls) == 1:
            self.first.set()
            await self.release.wait()
        if mode in ("ok", "nousage", "hold_first"):
            out = {"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": f"来自 {path}"}, "finish_reason": "stop"}]}
            if mode != "nousage":
                out["usage"] = {"prompt_tokens": 30, "completion_tokens": 7}
            return web.json_response(out)
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(req)
        if mode == "usage_sse":
            await resp.write(self.chunk("来自 usage SSE"))
            final = {"model": body["model"], "choices": [], "usage": self.sse_usage}
            await resp.write(("data: " + json.dumps(final, ensure_ascii=False) + "\n\n").encode())
            await resp.write(b"data: [DONE]\n\n")
            await resp.write_eof()
            return resp
        await resp.write(self.chunk(PARTIAL[:12]))
        await resp.write(self.chunk(PARTIAL[12:]))
        if mode == "cut":
            await resp.write(b'data: {"error": "upstream exploded"}\n\n')
            return resp
        self.first.set()
        await self.release.wait()  # hang
        return resp


@pytest.fixture
async def up():
    fake = FakeUpstream()
    wa = web.Application()
    wa.router.add_post("/{path}/v1/chat/completions", fake.handle)
    wa.router.add_get("/{path}/v1/models", fake.models)
    runner = web.AppRunner(wa)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    fake.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    yield fake
    fake.release.set()
    await runner.cleanup()


def wire(app, up, monkeypatch, order=("a",), paid=(), gate=None) -> LLMClient:
    """真 LLMClient 接上 App 的记账（同 App 装配：构造时传 usage = AppUsage(app)），来源是假上游上的几条路径。"""
    app.cfg.probe_ttl_s, app.cfg.max_retries = 0, 0
    llm = LLMClient(app.cfg, sources=app.model_sources, usage=AppUsage(app), gate=gate)
    app.llm = llm
    set_sources(app, up, list(order), set(paid), monkeypatch)
    return llm


def rows(app, where: str = "1=1", args: tuple = ()) -> list[dict]:
    return app.db.all(f"SELECT * FROM usage WHERE {where} ORDER BY id", args)


def est(text: str) -> int:
    from pam.model.tokens import estimate

    return estimate(text)


# ---------- 成功 ----------
@pytest.mark.parametrize("cancel", [False, True])
async def test_paid_account_waits_for_writer_without_blocking_loop(app, up, monkeypatch, cancel):
    llm = wire(app, up, monkeypatch, order=("b",), paid=("b",))
    app.bg_paid.set(on=True, cap=500)
    loop = asyncio.get_running_loop()
    locked, recording = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    record = app.bg_paid.record

    def hold():
        with app.db.write():
            loop.call_soon_threadsafe(locked.set)
            return release.wait(3)

    def observe(*args, **kwargs):
        loop.call_soon_threadsafe(recording.set)
        return record(*args, **kwargs)

    monkeypatch.setattr(app.bg_paid, "record", observe)
    holder = asyncio.create_task(asyncio.to_thread(hold))
    try:
        await asyncio.wait_for(locked.wait(), 1)
        with ledger.scope(origin="task", session_id="paid-job"):
            call = asyncio.create_task(llm.chat(MSGS, role="memory_writer"))
        await asyncio.wait_for(recording.wait(), 2)
        if cancel:
            call.cancel()
        start = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - start < 0.25 and not call.done()
    finally:
        release.set()
        assert await holder
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(call, 2)
    else:
        await asyncio.wait_for(call, 2)
    [row] = rows(app)
    assert (row["source"], row["bg"], row["session_id"], row["status"]) == ("paid", 1, "paid-job", "ok")
    assert app.bg_paid.bg_tokens() == 37
    await llm.aclose()


async def test_success_records_upstream_usage_with_source_origin_and_tier(app, up, monkeypatch):
    llm = wire(app, up, monkeypatch)
    with ledger.scope(origin="chat", session_id="main"):
        res = await llm.chat(MSGS)
    [r] = rows(app)
    assert (r["prompt_tokens"], r["completion_tokens"], r["status"], r["estimated"]) == (30, 7, "ok", 0)
    assert (r["source"], r["source_id"], r["origin"], r["session_id"], r["role"], r["bg"]) == ("own", "a", "chat", "main", "chat", 0)
    assert r["tier"] == model_gate.DELEGATED and r["redo_of"] is None
    assert {key: value for key, value in res.usage.items() if key != "model"} == {"prompt_tokens": 30, "completion_tokens": 7}
    assert res.usage["model"]  # 实际用的模型标识（回合层写进 meta.usage）
    await llm.aclose()


async def test_real_sse_final_usage_frame_persists_cache_read_evidence(app, up, monkeypatch):
    """真实 HTTP SSE：前序 chunk usage=null，最后一个 choices=[] 的尾帧给嵌套缓存读；落库仍保留含读 prompt 总量。"""
    up.mode["a"] = "usage_sse"
    up.sse_usage = {
        "prompt_tokens": 22551,
        "completion_tokens": 139,
        "total_tokens": 22690,
        "prompt_tokens_details": {"cached_tokens": 1},
        "completion_tokens_details": {"reasoning_tokens": 81},
    }
    llm = wire(app, up, monkeypatch)
    res = await llm.chat(MSGS)
    assert res.text == "来自 usage SSE"
    [r] = rows(app)
    assert (r["prompt_tokens"], r["completion_tokens"]) == (22551, 139)
    assert (r["cached_input_tokens"], r["cache_write_tokens"]) == (1, None)  # 写量未给 → NULL，不是 0
    details = json.loads(r["usage_details_json"])
    assert details == {
        "schema": "pam.usage-details/1",
        "cache_in_input": True,
        "reported": ["cached_input"],
        "derived": [],
        "conflicts": [],
        "source_fields": ["prompt_tokens_details.cached_tokens"],
    }
    assert "来自 usage SSE" not in r["usage_details_json"] and "choices" not in r["usage_details_json"]
    await llm.aclose()


@pytest.mark.parametrize(
    ("raw_usage", "want_cached", "want_fields"),
    [
        ({"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 0}},
         0, ["prompt_tokens_details.cached_tokens"]),
        ({"prompt_tokens": 100, "completion_tokens": 10, "prompt_cache_hit_tokens": 40},
         40, ["prompt_cache_hit_tokens"]),
        ({"prompt_tokens": 100, "completion_tokens": 10, "input_tokens_details": {"cached_tokens": 7}},
         7, ["input_tokens_details.cached_tokens"]),
        ({"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 8},
          "prompt_cache_hit_tokens": 8},
         8, ["prompt_tokens_details.cached_tokens", "prompt_cache_hit_tokens"]),
    ],
)
async def test_cache_read_aliases_keep_explicit_zero_and_agreeing_sources(app, up, monkeypatch, raw_usage, want_cached, want_fields):
    llm = wire(app, up, monkeypatch)
    llm._account(app.cfg.providers[0], "m", "chat", False, usage=dict(raw_usage), sent=MSGS)
    [r] = rows(app)
    assert r["cached_input_tokens"] == want_cached and r["cache_write_tokens"] is None
    details = json.loads(r["usage_details_json"])
    assert details["cache_in_input"] is True and details["reported"] == ["cached_input"]
    assert details["source_fields"] == want_fields and details["conflicts"] == []
    await llm.aclose()


@pytest.mark.parametrize(
    "raw_usage",
    [
        {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": -1}},
        {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": True}},
        {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 1.0}},
        {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": "1"}},
        {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 3},
         "prompt_cache_hit_tokens": 2},
        {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 101}},
        {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": -1},
         "prompt_cache_hit_tokens": 1},
        {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": "bad",
         "prompt_cache_hit_tokens": 1},
        {"completion_tokens": 10, "prompt_cache_hit_tokens": 1},
    ],
)
async def test_cache_read_conflicts_or_invalid_values_stay_unknown(app, up, monkeypatch, raw_usage):
    llm = wire(app, up, monkeypatch)
    llm._account(app.cfg.providers[0], "m", "chat", False, usage=dict(raw_usage), sent=MSGS)
    [r] = rows(app)
    assert r["cached_input_tokens"] is None and r["cache_write_tokens"] is None
    details = json.loads(r["usage_details_json"])
    assert details["cache_in_input"] is None and details["reported"] == []
    assert details["conflicts"] == ["cached_input"] and details["source_fields"]
    await llm.aclose()


async def test_no_cache_fields_leaves_all_cache_columns_null(app, up, monkeypatch):
    llm = wire(app, up, monkeypatch)
    llm._account(app.cfg.providers[0], "m", "chat", False, usage={"prompt_tokens": 100, "completion_tokens": 10}, sent=MSGS)
    [r] = rows(app)
    assert (r["cached_input_tokens"], r["cache_write_tokens"], r["usage_details_json"]) == (None, None, None)
    await llm.aclose()


async def test_success_without_upstream_usage_is_estimated_and_flagged(app, up, monkeypatch):
    up.mode["a"] = "nousage"
    llm = wire(app, up, monkeypatch)
    res = await llm.chat([{"role": "user", "content": "你好" * 200}])
    [r] = rows(app)
    assert r["estimated"] == 1 and r["status"] == "ok" and r["completion_tokens"] == est(res.text) > 0
    assert r["prompt_tokens"] > 50  # 按发出去的消息 + 工具估输入
    await llm.aclose()


async def test_scope_attributes_session_without_a_second_row(app, up, monkeypatch):
    llm = wire(app, up, monkeypatch)
    await llm.chat(MSGS, role="subagent")
    assert rows(app)[0]["session_id"] is None  # 没有 scope：llm.chat 不知道会话
    with ledger.scope(session_id="sess_x"):  # 调用点把归属放进上下文；写入只有 ledger.insert 一处
        await llm.chat(MSGS, role="subagent")
    got = rows(app)
    assert len(got) == 2 and got[1]["session_id"] == "sess_x" and got[1]["prompt_tokens"] == 30
    app.ledger.record(role="subagent", model="other", prompt=5, completion=1, session_id="sess_y")  # 不经 llm.chat 的（假模型等）自己调 ledger.record
    last = rows(app)[-1]
    assert (last["session_id"], last["prompt_tokens"], last["source"], last["status"], last["estimated"]) == ("sess_y", 5, None, "ok", 0)


# ---------- 流中断 / 失败 ----------
async def test_stream_cut_midway_records_failed_with_estimated_input_and_received_output(app, up, monkeypatch):
    up.mode["a"] = "cut"
    llm = wire(app, up, monkeypatch)
    got: list[str] = []
    msgs = [{"role": "user", "content": "请写一段话" * 50}]
    with pytest.raises(LLMError):
        await llm.chat(msgs, on_text=lambda t: got.append(t))
    assert "".join(got) == PARTIAL
    [r] = rows(app)
    assert r["status"] == "failed" and r["estimated"] == 1
    assert r["completion_tokens"] == est(PARTIAL) > 0 and r["prompt_tokens"] > 50  # 上游没给用量：已发出的输入 + 已收到的输出，各自估
    assert r["source"] == "own" and r["bg"] == 0
    await llm.aclose()


async def test_rejected_before_compute_records_nothing(app, up, monkeypatch):
    up.mode["a"] = "down"  # 503：上游明确没接这个请求，没有算力消耗
    llm = wire(app, up, monkeypatch)
    with pytest.raises(LLMError):
        await llm.chat(MSGS)
    assert rows(app) == []
    await llm.aclose()


# ---------- 取消 ----------
async def test_cancel_while_streaming_records_cancelled_with_received_output(app, up, monkeypatch):
    up.mode["a"] = "hang"
    llm = wire(app, up, monkeypatch)
    seen = asyncio.Event()
    got: list[str] = []

    def on_text(t: str) -> None:
        got.append(t)
        seen.set()

    with ledger.scope(origin="chat", session_id="main"):
        task = asyncio.create_task(llm.chat([{"role": "user", "content": "写点东西" * 40}], on_text=on_text))
        await asyncio.wait_for(seen.wait(), 10)
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    [r] = rows(app)
    assert r["status"] == "cancelled" and r["estimated"] == 1 and r["session_id"] == "main" and r["origin"] == "chat"
    assert r["completion_tokens"] == est("".join(got)) > 0 and r["prompt_tokens"] > 50  # 以前取消只记估算输入、输出记 0
    await llm.aclose()


# ---------- 被撤下重做 ----------
async def test_preempted_then_redone_records_both_linked_by_redo_of(app, up, monkeypatch):
    up.mode["a"] = "hold_first"
    llm = wire(app, up, monkeypatch, gate=model_gate.ModelGate(capacity=lambda p: 1))  # 后端只有 1 个名额：用户当面说话来了要撤掉在途的后台调用
    with model_gate.level(model_gate.IDLE):
        bg = asyncio.create_task(llm.chat([{"role": "user", "content": "整理记忆" * 100}], role="memory_writer"))
    await asyncio.wait_for(up.first.wait(), 10)
    with model_gate.level(model_gate.USER):
        user = await asyncio.wait_for(llm.chat(MSGS), 20)
    redone = await asyncio.wait_for(bg, 20)
    assert user.text == "来自 a" and redone.text == "来自 a" and len(up.calls) == 3
    pre, ok_user, ok_bg = [r for r in rows(app)]
    assert pre["status"] == "preempted" and pre["estimated"] == 1 and pre["completion_tokens"] == 0 and pre["prompt_tokens"] > 100 and pre["bg"] == 1
    assert pre["redo_of"] is None
    assert ok_bg["role"] == "memory_writer" and ok_bg["status"] == "ok" and ok_bg["redo_of"] == pre["id"] and ok_bg["estimated"] == 0
    assert ok_user["role"] == "chat" and ok_user["redo_of"] is None and ok_user["tier"] == model_gate.USER
    # 被撤下那段和重做那次各一笔、不互相覆盖：汇总 = 三笔，重做的可以按 redo_of 剔出来
    assert app.bg_paid.usage()["a|bg"]["preempted"] == 1
    await llm.aclose()


# ---------- 与上限联动 ----------
async def test_bg_paid_cap_counts_failed_and_cancelled_background_calls(app, up, monkeypatch):
    up.mode["b"] = "cut"
    llm = wire(app, up, monkeypatch, order=("b",), paid=("b",))
    app.bg_paid.set(on=True, cap=500)
    assert app.bg_paid.held() is None and app.bg_paid.bg_tokens() == 0
    with pytest.raises(LLMError):  # 后台调用流到一半断了：上游已经算了这么多，上限要看得到
        await llm.chat([{"role": "user", "content": "整理" * 500}], role="memory_writer", on_text=lambda t: None)
    [r] = rows(app)
    assert r["source"] == "paid" and r["bg"] == 1 and r["status"] == "failed"
    assert app.bg_paid.bg_tokens() == r["prompt_tokens"] + r["completion_tokens"] > 500
    assert app.bg_paid.held() == "cap"
    assert app.bg_paid.view()["today"] == app.bg_paid.bg_tokens()
    await llm.aclose()


async def test_bg_paid_ignores_foreground_and_unpaid_sources(app, up, monkeypatch):
    llm = wire(app, up, monkeypatch, order=("a", "b"), paid=("b",))
    await llm.chat(MSGS)  # 前台 own
    await llm.chat(MSGS, role="memory_writer")  # 后台 own
    assert app.bg_paid.bg_tokens() == 0
    app.bg_paid.record("b", "paid", "m", {"prompt_tokens": 10, "completion_tokens": 5}, bg=False)
    assert app.bg_paid.bg_tokens() == 0 and app.bg_paid.usage()["b|fg"]["calls"] == 1
    await llm.aclose()


def test_usage_sources_kv_is_ignored(app):
    day = app.bg_paid.day()
    app.db.kv_set("usage.sources:" + day, json.dumps({"p|bg": {"kind": "paid", "model": "m", "prompt": 700, "completion": 100, "calls": 4, "preempted": 1}}))
    assert app.bg_paid.bg_tokens() == 0  # 老版本的 kv 累计不再读
    app.bg_paid.record("p", "paid", "m", {"prompt_tokens": 150, "completion_tokens": 50}, bg=True)
    assert app.bg_paid.bg_tokens() == 200
    u = app.bg_paid.usage()["p|bg"]
    assert (u["prompt"], u["completion"], u["calls"], u["preempted"], u["kind"]) == (150, 50, 1, 0, "paid")


# ---------- 来源 / origin ----------
async def test_share_in_uses_channel_usage_and_share_source(app, up, monkeypatch):
    llm = wire(app, up, monkeypatch)
    from types import SimpleNamespace

    friend = SimpleNamespace(name="share:老王#s9", sign=lambda *a: {}, user=False, base_url="https://relay.example/x")
    row = llm._account(friend, "m", "chat", False, status="ok", usage={"prompt_tokens": 120, "completion_tokens": 30})  # 分享方结算的那份
    r = rows(app, "id=?", (row,))[0]
    assert (r["source"], r["source_id"], r["prompt_tokens"], r["completion_tokens"], r["estimated"]) == ("share_in", "s9", 120, 30, 0)
    assert app.bg_paid.usage()["s9|fg"]["kind"] == "share"
    await llm.aclose()


async def test_settled_elsewhere_calls_are_not_recorded_twice(app, up, monkeypatch):
    llm = wire(app, up, monkeypatch)
    with ledger.scope(origin="share_serve", settled_elsewhere=True):
        await llm.chat(MSGS, role="share")
    assert rows(app) == []  # 朋友代跑由分享方结算那一步记（share_out）
    await llm.aclose()


def test_pipeline_usage_has_no_fake_session(app):
    app.ledger.record(role="memory_writer", model="m", prompt=9, completion=1, session_id="wf:wf_abc")
    [r] = rows(app)
    assert r["session_id"] is None and r["run_ref"] == "wf:wf_abc" and r["origin"] == "pipeline"
    # 升级前写进来的老行（会话号是 wf:…）：不回填，统计时归 pipeline
    with app.db.write() as c:
        c.execute("INSERT INTO usage(session_id,role,model,prompt_tokens,completion_tokens,ts) VALUES('wf:old','memory_writer','m',100,0,?)", (time.time(),))
        c.execute("INSERT INTO usage(session_id,role,model,prompt_tokens,completion_tokens,ts) VALUES('main','chat','m',50,5,?)", (time.time(),))
    old = rows(app, "session_id='wf:old'")[0]
    assert old["origin"] is None and old["source"] is None and old["status"] is None and old["estimated"] is None
    by = {x["key"]: x for x in app.ledger.stats(by="origin")["rows"]}
    assert by["pipeline"]["calls"] == 2 and by["unknown:chat"]["calls"] == 1
    assert "wf:old" not in {x["key"] for x in app.ledger.stats(by="session")["rows"]}


def test_scope_supplies_origin_and_run_ref_when_the_caller_gives_none(app):
    with ledger.scope(origin="pipeline", run_ref="wf:run1"):
        row = ledger.insert(app.db, role="memory_writer", model="m", prompt=5, completion=2, source="own", source_id="platform")
    r = rows(app, "id=?", (row,))[0]
    assert r["session_id"] is None and r["origin"] == "pipeline" and r["run_ref"] == "wf:run1"
    row2 = ledger.insert(app.db, role="chat", model="m", prompt=1, completion=1)  # scope 出来了：不再带
    assert rows(app, "id=?", (row2,))[0]["origin"] is None


def test_pipeline_usage_row_carries_the_run_id(app):
    """管线一次运行里的用量行 run_id 就是运行号（run_ref 仍是 wf:<运行号>）；交办任务回合的 run_id 见 test_tool_unknown.test_task_run_stamps_every_call_with_the_task_run_id。"""
    with ledger.scope(origin="pipeline", run_ref="wf:wf_abc", run_id="wf_abc"):
        app.ledger.record(role="memory_writer", model="m", prompt=5, completion=1)
    app.ledger.record(role="memory_writer", model="m", prompt=9, completion=1, origin="pipeline", run_ref="wf:wf_abc", run_id="wf_abc")
    got = rows(app)
    assert len(got) == 2 and {(r["run_id"], r["run_ref"]) for r in got} == {("wf_abc", "wf:wf_abc")}


def test_insert_writes_kind_ttft_and_dur_and_kind_falls_back_to_the_scope(app):
    a = ledger.insert(app.db, role="chat", model="m", prompt=3, completion=2, kind="chat.main", ttft_ms=420, dur_ms=1800)
    r = rows(app, "id=?", (a,))[0]
    assert (r["kind"], r["ttft_ms"], r["dur_ms"]) == ("chat.main", 420, 1800)
    with ledger.scope(kind="memory.write"):
        b = ledger.insert(app.db, role="memory_writer", model="m", prompt=1, completion=1)  # 没显式传：取 scope 里的
        c = ledger.insert(app.db, role="memory_writer", model="m", prompt=1, completion=1, kind="task.schedule")  # 显式的优先
    assert rows(app, "id=?", (b,))[0]["kind"] == "memory.write" and rows(app, "id=?", (c,))[0]["kind"] == "task.schedule"
    d = ledger.insert(app.db, role="chat", model="m", prompt=1, completion=1)  # 都没有：三列都是 NULL
    r = rows(app, "id=?", (d,))[0]
    assert (r["kind"], r["ttft_ms"], r["dur_ms"]) == (None, None, None)
    assert app.db.one("SELECT 1 AS x FROM sqlite_master WHERE type='index' AND name='ix_usage_kind'")


def test_record_validates_status_and_source(app):
    with pytest.raises(ValueError):
        app.ledger.record(role="chat", model="m", status="weird")
    with pytest.raises(ValueError):
        app.ledger.record(role="chat", model="m", source="friend")


# ---------- 分享方：朋友代跑 + 对账 ----------
async def test_share_out_is_written_with_share_usage_and_reconciles_to_zero(on, fake_llm):  # noqa: F811
    svc = on.compute_share
    s = svc.create("", {"daily_tokens": 100_000, "total_tokens": 1_000_000})
    mid = svc.store.redeem(s["share_id"], "dev1")
    # 一条升级前的历史：share_usage 有、usage 表没有（不是漏记，对账不算差异），也标出「usage 表从哪天开始有 share_out」
    three = time.time() - 3 * 86400
    ledger.insert(on.db, role="share", model="m", prompt=1, completion=1, session_id="", source="share_out", source_id=s["share_id"], origin="share_serve", at=three)
    on.db.conn.execute("INSERT INTO share_usage(member_id,day,prompt_tokens,completion_tokens,requests,last_at) VALUES(?,?,?,?,1,?)",
                       (mid, on.ledger._cn_day(three), 1, 1, three))
    for i in range(3):
        out = await run_req(on, req(s["share_id"], mid, rid=f"r{i}"))
        assert out[-1]["t"] == "end"
    mine = rows(on, "source='share_out' AND ts>?", (time.time() - 60,))
    assert len(mine) == 3
    assert all((r["session_id"], r["role"], r["origin"], r["status"], r["peer"], r["source_id"]) == (None, "share", "share_serve", "ok", mid, s["share_id"]) for r in mine)
    assert all(r["prompt_tokens"] == 10 and r["completion_tokens"] == 5 for r in mine)  # 和给朋友结算的是同一份
    rec = on.ledger.reconcile()
    assert rec["ok"] is True and rec["diffs"] == []
    today = rec["share_out"]["days"][-1]
    assert today["ledger"] == {"calls": 3, "prompt": 30, "completion": 15} and today["channel"] == {"requests": 3, "prompt": 30, "completion": 15}
    assert today["diff"] == {"calls": 0, "prompt": 0, "completion": 0} and not today.get("legacy")
    assert rec["share_out"]["legacy_days"]  # 升级前的那天只列出来
    assert rec["by_source"]["share_out"]["calls"] == 4


async def test_share_out_cancelled_and_failed_are_charged_and_recorded_with_status(on, fake_llm, monkeypatch):  # noqa: F811
    svc = on.compute_share
    s = svc.create("", {"daily_tokens": 100_000})
    mid = svc.store.redeem(s["share_id"], "dev1")

    async def boom(*a, on_text=None, **k):
        await on_text("流出了一半")
        raise LLMError("上游断了")
    monkeypatch.setattr(fake_llm, "chat", boom)
    out = await run_req(on, req(s["share_id"], mid, rid="bad"))
    assert out[-1]["t"] == "err"
    [r] = rows(on, "source='share_out'")
    assert r["status"] == "failed" and r["estimated"] == 1 and r["completion_tokens"] == est("流出了一半") > 0
    on.compute_share.store.add_usage(mid, 40, 0, status="cancelled", estimated=True)
    assert [x["status"] for x in rows(on, "source='share_out'")] == ["failed", "cancelled"]


async def test_reconcile_reports_difference_between_ledger_and_channel(on, fake_llm):  # noqa: F811
    svc = on.compute_share
    s = svc.create("", {"daily_tokens": 100_000})
    mid = svc.store.redeem(s["share_id"], "dev1")
    ledger.insert(on.db, role="share", model="m", prompt=1, completion=1, session_id="", source="share_out", source_id=s["share_id"],
                  origin="share_serve", at=time.time() - 2 * 86400)  # 升级那天（之前的天不比）
    await run_req(on, req(s["share_id"], mid))
    assert on.ledger.reconcile()["ok"] is True
    # 分享通道多记了一次、usage 表没有（模拟有人绕过统一入口写 share_usage）
    on.db.conn.execute("UPDATE share_usage SET requests=requests+1, prompt_tokens=prompt_tokens+7 WHERE member_id=?", (mid,))
    rec = on.ledger.reconcile()
    assert rec["ok"] is False and len(rec["diffs"]) == 1
    d = rec["diffs"][0]
    assert d["kind"] == "share_out" and d["diff"] == {"calls": -1, "prompt": -7, "completion": 0}
    assert d["ledger"]["calls"] == 1 and d["channel"]["requests"] == 2


async def test_reconcile_lists_receiver_side(app, up, monkeypatch):
    llm = wire(app, up, monkeypatch)
    await llm.chat(MSGS)
    rec = app.ledger.reconcile()
    assert rec["by_source"]["own"]["calls"] == 1 and rec["total"]["calls"] == 1 and rec["no_source_rows"] == 0
    assert "usage_sources_kv" not in rec
    assert rec["share_in"]["ledger"]["calls"] == 0 and rec["share_in"]["relay_reported"] == []
    assert rec["ok"] is True
    await llm.aclose()


async def test_rpc_usage_reconcile_and_stats_are_read_only_and_validate_params(app, up, monkeypatch):
    llm = wire(app, up, monkeypatch)
    await llm.chat(MSGS)
    before = rows(app)
    rpc = Rpc(app, background=lambda c: None)
    rec = await rpc.call("usage.reconcile", {})
    assert rec["by_source"]["own"]["calls"] == 1 and rec["ok"] is True
    st = await rpc.call("usage.stats", {"by": "source"})
    assert st["rows"][0]["key"] == "own" and st["rows"][0]["total"] == 37 and st["rows"][0]["estimated_calls"] == 0
    for bad in ({"by": "color"}, {"since": "x"}, {"since": 10, "until": 5}):
        with pytest.raises(RpcError) as e:
            await rpc.call("usage.stats", bad)
        assert e.value.code == "bad_request"
    assert rows(app) == before  # 只读
    await llm.aclose()


# ---------- 迁移 ----------
NEW_COLS = {"source", "source_id", "origin", "status", "estimated", "redo_of", "tier", "bg", "run_ref", "peer", "run_id", "kind", "ttft_ms", "dur_ms"}


def test_fresh_db_has_all_usage_columns_and_indexes(tmp_path):
    d = dbm.DB(tmp_path / "pam.db")
    assert {r["name"] for r in d.all("PRAGMA table_info(usage)")} >= NEW_COLS
    for ix in ("ix_usage_ts", "ix_usage_run", "ix_usage_kind"):
        assert d.one("SELECT 1 AS x FROM sqlite_master WHERE type='index' AND name=?", (ix,))
    d.close()
    d = dbm.DB(tmp_path / "pam.db")  # 再开一次：幂等
    d.close()


def test_old_usage_table_gets_nullable_cache_columns_without_backfill(tmp_path):
    path = tmp_path / "pam.db"
    d = dbm.DB(path)
    ledger.insert(d, role="chat", model="old-model", prompt=7, completion=3, session_id="old")
    d.close()
    with sqlite3.connect(path) as c:
        for col in ("usage_details_json", "cache_write_tokens", "cached_input_tokens"):
            c.execute(f"ALTER TABLE usage DROP COLUMN {col}")
    with sqlite3.connect(path) as c:
        assert not {"cached_input_tokens", "cache_write_tokens", "usage_details_json"} & {
            r[1] for r in c.execute("PRAGMA table_info(usage)")
        }
    d = dbm.DB(path)  # 旧库打开：补 nullable 列；行里仍是 NULL，不伪造读数
    old = d.one("SELECT prompt_tokens, completion_tokens, cached_input_tokens, cache_write_tokens, usage_details_json FROM usage WHERE session_id='old'")
    assert old == {"prompt_tokens": 7, "completion_tokens": 3, "cached_input_tokens": None, "cache_write_tokens": None, "usage_details_json": None}
    ledger.insert(d, role="chat", model="m", prompt=9, completion=1, session_id="zero", cached_input_tokens=0, cache_write_tokens=None,
                  usage_details_json='{"schema":"pam.usage-details/1"}')
    d.close()
    d = dbm.DB(path)  # 再开一次仍幂等，显式 0 不平白变 NULL
    cols = {r["name"] for r in d.all("PRAGMA table_info(usage)")}
    assert {"cached_input_tokens", "cache_write_tokens", "usage_details_json"} <= cols
    zero = d.one("SELECT cached_input_tokens, cache_write_tokens, usage_details_json FROM usage WHERE session_id='zero'")
    assert zero["cached_input_tokens"] == 0 and zero["cache_write_tokens"] is None and json.loads(zero["usage_details_json"])["schema"] == "pam.usage-details/1"
    d.close()


def test_hybrid_snapshot_exports_only_whitelisted_usage_columns_and_imports_back(app):
    """混合模式：快照只导白名单里的 usage 列（新增的来源 / 状态列旧接收端不认，整份会被当非法列退回）；导出的快照能原样导回。"""
    from pam.store import tables
    from pam.hybrid.sessions import SessionLog, SessionOwners

    COLUMNS = tables.MIRROR_COLS

    assert COLUMNS["usage"] <= {r["name"] for r in app.db.all("PRAGMA table_info(usage)")}
    ledger.insert(app.db, role="chat", model="m", prompt=7, completion=3, session_id="main", source="paid", source_id="b", origin="chat", status="cancelled", estimated=True)
    snap = SessionOwners(app).snapshot("main")
    got = [r["row_json"]["row"] for r in snap["rows"] if r["tbl"] == "usage"]
    assert got and all(set(r) <= COLUMNS["usage"] for r in got)
    assert any(r["prompt_tokens"] == 7 and r["completion_tokens"] == 3 for r in got)
    SessionLog(app, origin="n1").import_snapshot("main", snap)  # 不抛「存在非法会话列」
    again = app.db.all("SELECT prompt_tokens, completion_tokens FROM usage WHERE session_id='main'")
    assert {(r["prompt_tokens"], r["completion_tokens"]) for r in again} >= {(7, 3)}


async def test_fake_llm_turn_still_writes_usage_row_with_session(app, fake_llm):
    """假 LLM（不经 llm.chat 记账）的回合：假模型自己调 ledger.record 写一行，会话是真会话。"""
    await app.agent.run_turn("你好", session_id="main")
    got = rows(app, "session_id='main'")
    assert got and got[0]["prompt_tokens"] == 10 and got[0]["completion_tokens"] == 5 and got[0]["status"] == "ok" and got[0]["role"] == "chat"


# ---------- 用户看到的用量：说「额度」，不说 token；中断的照实计入总量并标「已中断」 ----------
def _seed_mixed(app, sid="main"):
    """一段对话里：成功 40 + 取消（已出的半截）25 + 被撤下 30 + 流中断 12，另一段对话里再有一次成功。"""
    app.ledger.record(role="chat", model="m", prompt=30, completion=10, status="ok", source="own", session_id=sid, estimated=0)
    app.ledger.record(role="chat", model="m", prompt=20, completion=5, status="cancelled", source="own", session_id=sid, estimated=1)
    app.ledger.record(role="memory_writer", model="m", prompt=30, completion=0, status="preempted", source="own", session_id=sid, estimated=1)
    app.ledger.record(role="chat", model="m", prompt=10, completion=2, status="failed", source="own", session_id=sid, estimated=1)
    app.ledger.record(role="chat", model="m", prompt=7, completion=3, status="ok", source="own", session_id="other", estimated=0)


async def test_slash_usage_says_quota_counts_interrupted_in_total_and_marks_them(app):
    _seed_mixed(app)
    out = (await app.agent.run_turn("/usage", session_id="main"))["text"]
    # 这段对话 4 次、总量 40+25+30+12=107（输入 90、输出 17），其中 3 次中断；全部 5 次、117
    assert "共 107 额度（输入 90、输出 17）" in out and "用了 4 次" in out
    assert "其中 3 次已中断" in out
    assert "5 次，共 117 额度" in out
    assert "token" not in out.lower()


async def test_slash_usage_without_interruption_has_no_interrupted_note_and_en_says_credits(app):
    app.ledger.record(role="chat", model="m", prompt=30, completion=10, status="ok", source="own", session_id="main")
    out = (await app.agent.run_turn("/usage", session_id="main"))["text"]
    assert "额度" in out and "已中断" not in out and "token" not in out.lower()
    app.cfg.language = "en"
    app.ledger.record(role="chat", model="m", prompt=20, completion=5, status="cancelled", source="own", session_id="main", estimated=1)
    out = (await app.agent.run_turn("/usage", session_id="main"))["text"]
    assert "65 credits (50 input, 15 output)" in out and "1 interrupted" in out
    assert "token" not in out.lower()


def test_ledger_summary_counts_interrupted_inside_the_total(app):
    _seed_mixed(app)
    s = app.ledger.summary("main")
    assert s == {"calls": 4, "prompt": 90, "completion": 17, "total": 107, "interrupted_calls": 3, "interrupted_total": 67}
    a = app.ledger.summary()
    assert a["calls"] == 5 and a["total"] == 117 and a["interrupted_calls"] == 3
    assert app.ledger.summary("nobody") == {"calls": 0, "prompt": 0, "completion": 0, "total": 0, "interrupted_calls": 0, "interrupted_total": 0}


async def test_stats_and_reconcile_list_interrupted_separately_but_total_keeps_them(app):
    _seed_mixed(app)
    rpc = Rpc(app, background=lambda c: None)
    st = await rpc.call("usage.stats", {"by": "status"})
    by = {r["key"]: r for r in st["rows"]}
    assert set(by) == {"ok", "cancelled", "preempted", "failed"}
    assert by["cancelled"]["total"] == 25 and by["cancelled"]["interrupted_calls"] == 1 and by["cancelled"]["label"].startswith("已中断")
    assert by["preempted"]["label"].startswith("已中断") and by["failed"]["label"].startswith("已中断")
    assert by["ok"]["interrupted_calls"] == 0 and by["ok"]["label"] == "已完成"
    assert all("token" not in r["label"].lower() for r in st["rows"])
    own = (await rpc.call("usage.stats", {"by": "source"}))["rows"][0]
    assert own["key"] == "own" and own["total"] == 117 and own["interrupted_calls"] == 3 and own["interrupted_total"] == 67
    rec = await rpc.call("usage.reconcile", {})
    assert rec["by_source"]["own"]["calls"] == 5 and rec["by_source"]["own"]["interrupted_calls"] == 3
    assert rec["total"]["calls"] == 5 and rec["total"]["interrupted_calls"] == 3 and rec["total"]["prompt"] + rec["total"]["completion"] == 117


async def test_real_cancel_shows_up_as_interrupted_in_slash_usage(app, up, monkeypatch):
    """真取消（流到一半停止）：账里是 cancelled 且有已出的半截输出，/usage 总量含它、并说有 1 次已中断。"""
    up.mode["a"] = "hang"
    llm = wire(app, up, monkeypatch)
    seen = asyncio.Event()
    with ledger.scope(origin="chat", session_id="main"):
        task = asyncio.create_task(llm.chat([{"role": "user", "content": "写点东西" * 40}], on_text=lambda t: seen.set()))
        await asyncio.wait_for(seen.wait(), 10)
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    [r] = rows(app)
    out = (await app.agent.run_turn("/usage", session_id="main"))["text"]
    assert f"共 {r['prompt_tokens'] + r['completion_tokens']} 额度" in out and "其中 1 次已中断" in out and r["completion_tokens"] > 0
    await llm.aclose()


def test_share_relay_text_from_an_older_sharer_is_not_rewritten():
    """规矩《共享额度兑换》：不兼容旧版分享方——对端原话（含「token」）原样给，不再用正则改写成「额度」；新版分享方 Core 自己就写「额度」"""
    import pam.model.share_receive as sr

    assert not hasattr(sr, "user_text")
    assert sr.refine(429, "owner_limit", "剩余额度不够这次请求（还剩约 300 token）")[1] == "剩余额度不够这次请求（还剩约 300 token）"
