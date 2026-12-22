# core-agent-1：停止 / 重启 / 接管后的历史尾巴（孤儿 tool_call 补结果、尾形分类、续跑说明）、发请求前的上下文兜底、
# 工具参数预览截断、工具参数 step → agent.status.step、停止时收掉这一轮的待批卡；附带朗读清洗与软截断。
# 跑：cd core && uv run pytest -q tests/test_agent_tail.py
from __future__ import annotations

import asyncio
import json

from conftest import tool_call, prompt_of

from pam.base import design
from pam.turn import reply
from pam.base import tail
from pam.app import App
from pam.model.context_fit import fit_context
from pam.entry.rpc import Rpc
from pam.base.tool_api import Tool


def _tc(cid: str, name: str = "cron") -> dict:
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": "{}"}}


# ---------- pair_tool_calls ----------
def test_pair_fills_missing_results_and_reorders():
    msgs = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "", "tool_calls": [_tc("a"), _tc("b")]},
        {"role": "user", "content": "插话"},  # 执行中插话落在调用和结果之间
        {"role": "tool", "tool_call_id": "a", "content": "ra"},
        {"role": "tool", "tool_call_id": "a", "content": "dup"},
        {"role": "assistant", "content": "答"},
        {"role": "tool", "tool_call_id": "zzz", "content": "孤立"},
    ]
    out = tail.pair_tool_calls(msgs, "zh")
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "tool", "user", "assistant"]
    assert out[2] == {"role": "tool", "tool_call_id": "a", "content": "ra"}
    assert out[3]["tool_call_id"] == "b" and json.loads(out[3]["content"])["error"] == "interrupted"


def test_pair_leaves_valid_history_untouched():
    msgs = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "", "tool_calls": [_tc("a")]},
            {"role": "tool", "tool_call_id": "a", "content": "r"}, {"role": "assistant", "content": "好"}]
    assert tail.pair_tool_calls(msgs) == msgs


# ---------- classify ----------
def _row(role, content="", tool_calls=None, tool_call_id=None, meta=None):
    return {"role": role, "content": content, "tool_calls": json.dumps(tool_calls) if tool_calls else None, "tool_call_id": tool_call_id,
            "meta": json.dumps(meta or {})}


def test_classify_shapes():
    u = _row("user", "帮我查")
    a_calls = _row("assistant", "", [_tc("a"), _tc("b")])
    assert tail.classify([]) == tail.NONE
    assert tail.classify([u, _row("assistant", "好的")]) == tail.NONE
    assert tail.classify([u]) == tail.UNANSWERED_USER
    assert tail.classify([u, a_calls]) == tail.ASSISTANT_TOOL_USE
    assert tail.classify([u, a_calls, _row("tool", "r", tool_call_id="a")]) == tail.ASSISTANT_TOOL_USE
    assert tail.classify([u, a_calls, _row("tool", "r", tool_call_id="a"), _row("tool", "r", tool_call_id="b")]) == tail.TOOL_RESULT_TAIL
    assert tail.classify([u, _row("assistant", "好"), _row("user", "", meta={})]) == tail.NONE  # 空消息没东西可答
    assert tail.classify([u, _row("assistant", "好"), _row("user", "[早前对话摘要]", meta={"compaction": True})]) == tail.NONE
    assert tail.directive(tail.ASSISTANT_TOOL_USE) == "interrupted_tools" and tail.directive(tail.UNANSWERED_USER) == "interrupted_reply"
    assert tail.directive(tail.NONE) is None


# ---------- 停止后下一轮：请求里补 interrupted，库里不存 ----------
async def test_stop_mid_tool_next_request_is_paired(app, fake_llm):
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    gate = asyncio.Event()

    async def slow(app_, ctx, a):
        gate.set()
        await asyncio.sleep(30)
        return {"ok": True}

    app.tools.register(Tool("demo.slow", "测试用慢工具", {"type": "object", "properties": {}}, slow, approval="never"))
    fake_llm.push(tool_call("demo.slow"))
    await r.call("chat.stream", {"text": "慢慢来"})
    turn = app.agent.turns.task("main")
    await asyncio.wait_for(gate.wait(), 5)
    await r.call("chat.cancel", {"session_id": "main"})
    await asyncio.wait({turn})
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE role='tool'")
    fake_llm.push("好的，换个办法")
    await app.agent.run_turn("算了", session_id="main")
    msgs = fake_llm.calls[-1]["messages"]
    i = next(k for k, m in enumerate(msgs) if m.get("tool_calls"))
    assert msgs[i + 1]["role"] == "tool" and msgs[i + 1]["tool_call_id"] == msgs[i]["tool_calls"][0]["id"]
    assert json.loads(msgs[i + 1]["content"])["error"] == "interrupted"
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE role='tool'")


async def test_stop_expires_pending_approval_of_that_turn(app, fake_llm):
    async def h(app_, ctx, a):
        return {"sent": True}

    app.tools.register(Tool("demo.send", "测试发送", {"type": "object", "properties": {"recipient": {"type": "string"}}}, h,
                            approval="ask", scope_fields=("recipient",)))
    fake_llm.push(tool_call("demo.send", recipient="x@example.com"), "不会到这里")
    turn = asyncio.create_task(app.agent.run_turn("发一下", session_id="main"))
    for _ in range(200):
        if app.sentinel.list():
            break
        await asyncio.sleep(0.02)
    aid = app.sentinel.list()[0]["approval_id"]
    assert app.agent.cancel("main")
    await turn
    row = app.db.one("SELECT status FROM approvals WHERE approval_id=?", (aid,))
    assert row["status"] == "timed_out"
    assert any(e["event"] == "approval.decided" and e["payload"]["approval_id"] == aid for e in app.bus.since(0, 10000))


# ---------- 重启恢复：记尾形，下一轮给一次续跑说明 ----------
async def test_restart_records_tail_and_injects_directive_once(app, fake_llm, monkeypatch):
    from pam import prompts

    load = prompts.load
    marker = "[test:interrupted_tools]"
    monkeypatch.setattr(prompts, "load", lambda name: marker if name == "blocks/turn_directives/interrupted_tools" else load(name))
    sid = app.session_store.main_session_id()
    fake_llm.push("完整的一轮")
    await app.agent.run_turn("第一轮", session_id=sid)
    app.session_store.add_message(sid, "user", "第二轮问题")
    app.session_store.add_message(sid, "assistant", "", tool_calls=[_tc("call_dead", "cron")])
    app.bus.emit("delta.message_start", {"session_id": sid, "message_id": "msg_a2", "role": "assistant", "origin": "chat"})
    a2 = App(app.cfg, llm=fake_llm)
    a2.init()
    try:
        assert a2.db.kv_get(f"resume:{sid}") == tail.ASSISTANT_TOOL_USE
        fake_llm.push("核对一下", "第二次")
        await a2.agent.run_turn("刚才怎么样了", session_id=sid)
        system = prompt_of(fake_llm.calls[-1]["messages"])
        assert marker in system
        assert a2.db.kv_get(f"resume:{sid}") is None
        await a2.agent.run_turn("再问一句", session_id=sid)
        assert marker not in prompt_of(fake_llm.calls[-1]["messages"])
        assert not a2.agent.busy(sid)  # 只记说明，不自动起回合
    finally:
        await a2.close()


async def test_failover_promote_recovers_turns(app, fake_llm):
    sid = app.session_store.main_session_id()
    app.session_store.add_message(sid, "user", "没回的问题")
    app.bus.emit("delta.message_start", {"session_id": sid, "message_id": "msg_u", "role": "user", "text": "没回的问题"})
    assert app.agent.recovery.recover_turns("failover") == [sid]
    assert app.db.kv_get(f"resume:{sid}") == tail.UNANSWERED_USER
    assert app.agent.recovery.recover_turns("failover") == []


# ---------- fit_context ----------
def _r(mid, role, content="", tool_calls=None, tool_call_id=None):
    return {"message_id": mid, "role": role, "content": content, "tool_calls": json.dumps(tool_calls) if tool_calls else None, "tool_call_id": tool_call_id}


def test_fit_keeps_last_tool_output_whole_even_when_over_budget():
    rows = [_r("u", "user", "问"), _r("a", "assistant", "", [_tc("c1")]), _r("t", "tool", "x" * 20000, tool_call_id="c1")]
    assert fit_context(rows, 3000, pinned={"u"}) == rows
    assert fit_context(rows, 10 ** 6) is rows


def test_fit_drops_oldest_groups_atomically_and_keeps_pinned():
    rows = [_r("s", "user", "摘要" * 50), _r("old", "user", "旧" * 3000), _r("a1", "assistant", "", [_tc("c1")]), _r("t1", "tool", "y" * 200, tool_call_id="c1"),
            _r("old2", "assistant", "旧答" * 1500), _r("u", "user", "本轮问题"), _r("a2", "assistant", "", [_tc("c2")]), _r("t2", "tool", "z" * 200, tool_call_id="c2")]
    out = fit_context(rows, 1200, fixed=100, pinned={"s", "u"})
    ids = [r["message_id"] for r in out]
    assert "s" in ids and "u" in ids and ids[-2:] == ["a2", "t2"]
    assert "old" not in ids and "old2" not in ids
    assert ("a1" in ids) == ("t1" in ids)  # 调用和结果一起留或一起删


async def test_loop_leaves_final_budget_check_to_llm(app, fake_llm, monkeypatch):
    sid = app.session_store.main_session_id()
    fake_llm.push("好")
    await app.agent.run_turn("热身", session_id=sid)  # 量一下系统提示 + 工具定义 + 一轮问答有多大
    import dataclasses

    from pam.model import context_budget
    from pam.model.tokens import estimate_budget

    base = estimate_budget(fake_llm.calls[-1]["messages"], fake_llm.calls[-1]["tools"] or None)  # 系统提示 + 工具定义 + 热身一轮（token，偏高）
    for i in range(6):
        app.session_store.add_message(sid, "user", f"旧问题{i} " + "长" * 4000)
        app.session_store.add_message(sid, "assistant", f"旧回答{i}")
    real_budget_for = context_budget.budget_for

    def budget_with_small_hard_limit(cfg, model, learned_tokens=None):
        # 只收紧请求前裁剪的硬上限；trigger 等其余线照真实预算，压缩不在这条测试里触发
        return dataclasses.replace(real_budget_for(cfg, model, learned_tokens), hard=base + 9000)

    monkeypatch.setattr(context_budget, "budget_for", budget_with_small_hard_limit)
    fake_llm.push("好")
    r = await app.agent.run_turn("现在的问题", session_id=sid)
    assert r["status"] == "done"
    msgs = fake_llm.calls[-1]["messages"]
    assert any("现在的问题" in json.dumps(m, ensure_ascii=False) for m in msgs)
    assert any("旧问题0" in json.dumps(m, ensure_ascii=False) for m in msgs)
    assert not any("没带上更早的" in json.dumps(m, ensure_ascii=False) for m in msgs)  # FakeLLM 不组装最终请求，不在回合层再裁
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE content LIKE '旧问题%'")["n"] == 6  # 库里不动


# ---------- 参数预览与 step ----------
async def test_tool_started_args_are_previewed(app, fake_llm):
    body = "正文" * 1000
    fake_llm.push(tool_call("file.write", path="notes/long.md", content=body), "写好了")
    await app.agent.run_turn("写个长文件", session_id="main")
    ev = next(e for e in app.bus.since(0, 10000) if e["event"] == "delta.tool_started")
    assert ev["payload"]["args"]["path"] == "notes/long.md"
    assert ev["payload"]["args"]["content"].endswith(f"… [+{len(body) - 400} chars]")
    hist = (await Rpc(app, background=lambda c: None).call("chat.history", {}))["messages"]
    stored = app.db.one("SELECT tool_calls FROM messages WHERE tool_calls IS NOT NULL")["tool_calls"]
    assert body in json.loads(json.loads(stored)[0]["function"]["arguments"])["content"]
    assert hist


async def test_step_arg_goes_to_agent_status_not_tool(app, fake_llm, monkeypatch):
    got = {}

    async def h(app_, ctx, a):
        got["args"] = dict(a)
        got["status"] = app_.agent.status_of(ctx.session_id)
        return {"ok": True}

    app.tools.register(Tool("demo", "测试工具", {"type": "object", "properties": {"q": {"type": "string"}}}, h, resident=True, approval="never"))
    orig = design.Policy.get
    monkeypatch.setattr(design.Policy, "get", lambda p, k, d=None: ["demo"] if p.domain == "tools" and k == "step_arg.groups" else orig(p, k, d))
    fake_llm.push(tool_call("demo", q="1", step="打开订单页找发票"), "好了")
    await app.agent.run_turn("找发票", session_id="main")
    schema = next(t for t in fake_llm.calls[0]["tools"] if t["function"]["name"] == "demo")
    assert "step" in schema["function"]["parameters"]["properties"]
    assert got["args"] == {"q": "1"}
    assert got["status"]["step"] == "打开订单页找发票"
    sts = [e["payload"] for e in app.bus.since(0, 10000) if e["event"] == "agent.status"]
    assert any(s.get("step") == "打开订单页找发票" for s in sts)
    assert "step" not in sts[-1] and sts[-1]["activity"] == "idle"
    assert "step" not in app.agent.status_of("main")


async def test_step_arg_not_added_outside_policy_groups(app, fake_llm):
    fake_llm.push("好")
    await app.agent.run_turn("你好", session_id="main")
    groups = set(design.policy("tools").get("step_arg.groups", []))
    outside = []
    for t in fake_llm.calls[0]["tools"] or []:
        tool = app.tools.resolve(t["function"]["name"])[0]
        if tool is not None and tool.group not in groups:
            outside.append(t)
    assert outside
    for t in outside:
        assert "step" not in (t["function"]["parameters"].get("properties") or {})


# ---------- 软截断、空环境变量 ----------
def test_soft_cut_extends_to_sentence_end():
    assert reply.soft_cut("短句。", 10, 20) == "短句。"
    assert reply.soft_cut("一二三四五。六七八九十。", 3, 10) == "一二三四五。…"
    assert reply.soft_cut("abcdefghijk", 3, 5) == "abc…"
    assert reply.soft_cut("pi is 3.14159 roughly. ok", 8, 30) == "pi is 3.14159 roughly.…"


def test_empty_min_disk_env_falls_back(tmp_path, monkeypatch):
    from pam.conf.config import load_config

    monkeypatch.setenv("PAM_MIN_DISK_GB", "")
    assert load_config(tmp_path / "pam").min_disk_gb == 20
