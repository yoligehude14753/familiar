# 工作流模块（docs/design/collab.md §4、§5 第 2 条 workflows）：关着时 RPC / 工具 / 提示块都没有；meta 静态解析与预计 agent 数；
# 子进程跑脚本、agent() 落成 kind=workflow 的子 agent 会话（不能再派）；缓存续跑；max_agents；schema 重试；停止；审批作用域；完成通知。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_workflows.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL

import asyncio
import json

import pytest

from conftest import schema_names
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext
from pam.workflows import Conflict
from pam.workflows.script import ScriptError, analyze

ON = pytest.mark.cfg(modules={"workflows": True})

SCRIPT = '''
meta = {"name": "三方对比", "description": "分头调研再汇总", "phases": [{"title": "调研"}, {"title": "汇总"}]}

phase("调研")
notes = await parallel([lambda t=t: agent(f"调研 {t}", label=t) for t in ["A", "B", "C"]])
phase("汇总")
return await agent("汇总：" + " | ".join(notes), label="汇总")
'''


@pytest.fixture
def override(app):
    """写运行时覆盖 <data_dir>/design/<rel>（按 mtime 热加载）。"""
    def write(rel: str, text: str) -> None:
        p = app.cfg.data_dir / "design" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return write


def task_of(messages) -> str:
    """子 agent 这一轮的任务（[子任务] 消息正文）；不是子 agent 回合返回 ""。"""
    for m in messages:
        c = m.get("content") or ""
        if isinstance(c, str) and "[子任务]\n" in c:
            return c.split("[子任务]\n", 1)[1]
    return ""


def is_structured(messages) -> bool:
    return messages[0]["content"].startswith("你把一个子 agent")


def answer(fn):
    """responder：子 agent 回合按任务回答，其余（完成通知回合等）回「好的。」。"""
    def r(messages, role, tools):
        t = task_of(messages)
        if role == "subagent" and t and not is_structured(messages):
            return fn(t)
        return "好的。"
    return r


async def settle(app, rid: str, timeout: float = 10.0) -> dict:
    for _ in range(int(timeout / 0.05)):
        row = app.db.one("SELECT * FROM wf_runs WHERE run_id=?", (rid,))
        if row["status"] not in ("queued", "running"):
            await asyncio.sleep(0.1)  # 让完成通知跑完
            return row
        await asyncio.sleep(0.05)
    raise AssertionError(f"运行没结束：{row['status']}")


async def approve(app, rid: str, decision: str = "allow_once", **kw) -> None:
    for _ in range(100):
        row = app.db.one("SELECT approval_id FROM wf_runs WHERE run_id=?", (rid,))
        if row["approval_id"]:
            app.sentinel.decide(row["approval_id"], decision, **kw)
            return
        await asyncio.sleep(0.02)
    raise AssertionError("没出审批卡")


def ctx(app) -> ToolContext:
    return ToolContext(session_id="main", origin="chat", turn_id="turn_t", turn={"message_id": None}, allow=ALLOW_ALL)


# ---------- 关着 ----------
async def test_disabled_hides_everything(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    with pytest.raises(RpcError) as e:
        await rpc.call("workflows.list_saved", {})
    assert e.value.code == "module_disabled"
    names = schema_names(app.tools.openai_schemas(audience="chat", app=app, ctx=ctx(app)))
    assert not any(n.startswith("workflow.") for n in names)
    assert "# 工作流" not in app.agent.prompt.build_system("main", "", None)
    with pytest.raises(PermissionError):
        await app.workflows.start("main", script=SCRIPT)
    assert app.modules.enabled("workflows") is False  # 注册表默认关


@ON
async def test_enabled_exposes_tools_and_prompt(app):
    names = schema_names(app.tools.openai_schemas(audience="chat", app=app, ctx=ctx(app)))
    assert {"workflow.run", "workflow.save", "workflow.list", "workflow.runs", "workflow.stop"} <= names
    sub = schema_names(app.tools.openai_schemas(audience="subagent", depth=2, app=app, ctx=ctx(app)))
    assert not any(n.startswith("workflow.") for n in sub)  # 子 agent 不能发起工作流
    system = app.agent.prompt.build_system("main", "", None)
    assert "# 工作流" in system and "一般不超过 10 个，同时最多" in system  # 0.3.9.5 提示词瘦身后的写法


# ---------- 静态分析 ----------
def test_meta_literal_and_estimate():
    info = analyze(SCRIPT)
    assert info["meta"]["name"] == "三方对比" and [p["title"] for p in info["meta"]["phases"]] == ["调研", "汇总"]
    assert info["agents_estimate"] == 4
    pipe = 'meta = {"name": "p"}\nasync def s1(x):\n    return await agent(x)\nasync def s2(x):\n    return await agent(x)\nreturn await pipeline(["a", "b"], s1, s2)\n'
    assert analyze(pipe)["agents_estimate"] == 4
    dyn = 'meta = {"name": "d"}\nfor t in args["topics"]:\n    await agent(t)\n'
    assert analyze(dyn)["agents_estimate"] is None and analyze(dyn, {"topics": [1, 2, 3]})["agents_estimate"] == 3
    assert analyze(dyn)["args"] == [{"name": "topics", "required": True}]
    assert analyze('meta = {"name": "w"}\nwhile True:\n    await agent("x")\n')["agents_estimate"] is None
    with pytest.raises(ScriptError, match="纯字面量"):
        analyze('N = "x"\nmeta = {"name": N}\n')
    with pytest.raises(ScriptError, match="meta"):
        analyze('await agent("x")\n')


# ---------- 跑一次 ----------
@ON
async def test_run_spawns_workflow_sessions_and_notifies(app, fake_llm, monkeypatch):
    async def parent_slot(*args):
        pytest.fail("工作流已取得步骤名额，不应再申请父会话子任务名额")

    monkeypatch.setattr(app.subagents, "_slot", parent_slot)
    fake_llm.responder = answer(lambda t: f"结果<{t}>")
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    assert r["status"] == "queued" and r["approval_id"]
    card = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (r["approval_id"],)))["card"]
    assert card["kind"] == "workflow" and card["agents_estimate"] == 4 and card["can_always"] is False
    assert [p["title"] for p in card["phases"]] == ["调研", "汇总"]
    assert card["script_preview"] == SCRIPT[:6000] and len(card["script_sha"]) >= 8 and card["script_truncated"] is False  # C07-03：审批卡带脚本原文
    await approve(app, r["run_id"])
    row = await settle(app, r["run_id"])
    assert row["status"] == "succeeded", row["error"]
    assert json.loads(row["result"]) == "结果<汇总：结果<调研 A> | 结果<调研 B> | 结果<调研 C>>"
    assert row["agents_done"] == 4 and row["agents_total"] == 4
    steps = app.db.all("SELECT * FROM wf_steps WHERE run_id=? ORDER BY seq", (r["run_id"],))
    assert [s["phase"] for s in steps] == ["调研", "调研", "调研", "汇总"] and all(s["status"] == "succeeded" for s in steps)
    s = app.session_store.session(steps[0]["session_id"])
    assert s["kind"] == "workflow" and s["parent_id"] == "main" and s["depth"] == 2
    subs = app.db.all("SELECT * FROM subagents")
    assert len(subs) == 4 and all(r["status"] == "succeeded" and r["delivered"] == 1 for r in subs)  # 同一启动入口，结果只交给工作流
    sub_tools = [t for c in fake_llm.calls if c["role"] == "subagent" and task_of(c["messages"]) for t in (c["tools"] or [])]
    assert sub_tools and not any(t["function"]["name"] == "subagent__spawn" for t in sub_tools)  # 不能再派子 agent
    note = app.db.one("SELECT content, meta FROM messages WHERE session_id='main' AND content LIKE '%[工作流更新]%'")
    assert note and "跑完了" in note["content"] and json.loads(note["meta"])["origin"] == "workflow_done"
    d = app.workflows.detail(r["run_id"])
    assert [g["title"] for g in d["phases"]] == ["调研", "汇总"] and len(d["phases"][0]["steps"]) == 3


@ON
async def test_card_state_tracks_run(app, fake_llm):
    fake_llm.responder = answer(lambda t: "ok")
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    pid = app.db.one("SELECT presentation_id FROM wf_runs WHERE run_id=?", (r["run_id"],))["presentation_id"]
    assert app.presentations.get(pid)["kind"] == "workflow_run"
    await approve(app, r["run_id"])
    await settle(app, r["run_id"])
    st = app.presentations.get(pid)["state"]
    assert st["status"] == "succeeded" and st["agents_done"] == 4


@ON
async def test_deny_stops_without_running(app, fake_llm):
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"], "deny")
    row = await settle(app, r["run_id"])
    assert row["status"] == "cancelled" and row["started_at"] is None and "取消" in row["error"]
    assert app.workflows.view(r["run_id"])["stop_reason"] == "user_cancel"  # 端上按码取文案，不读 error 里的中文
    assert not any(c["role"] == "subagent" for c in fake_llm.calls)


# ---------- 缓存续跑 ----------
@ON
async def test_resume_reuses_cache(app, fake_llm):
    fake_llm.responder = answer(lambda t: f"结果<{t}>")
    r1 = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    await approve(app, r1["run_id"])
    await settle(app, r1["run_id"])
    n1 = sum(1 for c in fake_llm.calls if c["role"] == "subagent")
    edited = SCRIPT.replace('["A", "B", "C"]', '["A", "B", "D"]')
    r2 = await app.workflows.start("main", script=edited, resume_from=r1["run_id"], ctx=ctx(app))
    await approve(app, r2["run_id"])
    row = await settle(app, r2["run_id"])
    assert row["status"] == "succeeded" and row["resumed_from"] == r1["run_id"]
    tasks = [task_of(c["messages"]) for c in fake_llm.calls[n1:] if c["role"] == "subagent" and task_of(c["messages"])]
    assert sorted(tasks) == ["汇总：结果<调研 A> | 结果<调研 B> | 结果<调研 D>", "调研 D"]  # A、B 用缓存
    steps = app.db.all("SELECT label, cached FROM wf_steps WHERE run_id=? ORDER BY seq", (r2["run_id"],))
    assert {s["label"]: s["cached"] for s in steps} == {"A": 1, "B": 1, "D": 0, "汇总": 0}


@ON
async def test_resume_requires_stopped(app, fake_llm):
    gate = asyncio.Event()

    async def hook(messages):
        if task_of(messages):
            await gate.wait()

    fake_llm.hook = hook
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"])
    await asyncio.sleep(0.3)
    with pytest.raises(Conflict):
        await app.workflows.start("main", script=SCRIPT, resume_from=r["run_id"])
    app.workflows.stop(r["run_id"])
    gate.set()
    assert (await settle(app, r["run_id"]))["status"] == "cancelled"


# ---------- 规模上限 ----------
@ON
async def test_max_agents(app, fake_llm, override):
    override("policies/workflows.toml", "max_agents = 2\n")
    fake_llm.responder = answer(lambda t: "ok")
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"])
    row = await settle(app, r["run_id"])
    assert row["status"] == "failed" and "max_agents" in row["error"]
    steps = app.db.all("SELECT status, error FROM wf_steps WHERE run_id=? ORDER BY seq", (r["run_id"],))
    assert [s["status"] for s in steps].count("succeeded") == 2 and any(s["status"] == "failed" and "max_agents" in (s["error"] or "") for s in steps)
    assert sum(1 for c in fake_llm.calls if c["role"] == "subagent" and task_of(c["messages"])) == 2


@ON
async def test_max_parallel(app, fake_llm, override):
    override("policies/runs.toml", "[runs]\nworkflow_agents = 1\n")
    live, peak = [0], [0]

    async def hook(messages):
        if task_of(messages):
            live[0] += 1
            peak[0] = max(peak[0], live[0])
            await asyncio.sleep(0.05)
            live[0] -= 1

    fake_llm.hook = hook
    fake_llm.responder = answer(lambda t: "ok")
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"])
    assert (await settle(app, r["run_id"]))["status"] == "succeeded" and peak[0] == 1


# ---------- schema ----------
SCHEMA_SCRIPT = '''
meta = {"name": "打分"}
return await agent("给 A 打分", label="A", schema={"type": "object", "properties": {"score": {"type": "integer"}}, "required": ["score"]})
'''


def structured_answers(*outs):
    q = list(outs)

    def r(messages, role, tools):
        if role == "subagent" and is_structured(messages):
            return q.pop(0)
        if role == "subagent" and task_of(messages):
            return "A 大约 7 分"
        return "好的。"
    return r


@ON
async def test_schema_retry_once_then_ok(app, fake_llm):
    fake_llm.responder = structured_answers('{"score": "七"}', '{"score": 7}')
    r = await app.workflows.start("main", script=SCHEMA_SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"])
    row = await settle(app, r["run_id"])
    assert row["status"] == "succeeded" and json.loads(row["result"]) == {"score": 7}
    sc = [c for c in fake_llm.calls if c["role"] == "subagent" and is_structured(c["messages"])]
    assert len(sc) == 2 and sc[0]["response_format"]["type"] == "json_schema"  # Qwen 走 json_schema（同管线）


@ON
async def test_schema_fails_after_retry(app, fake_llm):
    fake_llm.responder = structured_answers("不是 JSON", '{"score": "七"}')
    r = await app.workflows.start("main", script=SCHEMA_SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"])
    row = await settle(app, r["run_id"])
    assert row["status"] == "failed" and "schema" in row["error"]
    step = app.db.one("SELECT status, error FROM wf_steps WHERE run_id=?", (r["run_id"],))
    assert step["status"] == "failed" and "schema" in step["error"]


async def until(cond, secs: float = 10.0) -> None:
    """按条件等：条件成立就返回，到点还不成立也返回（由后面的断言报错），不靠固定 sleep 猜耗时。"""
    end = asyncio.get_running_loop().time() + secs
    while not cond() and asyncio.get_running_loop().time() < end:
        await asyncio.sleep(0.02)


# ---------- 停止、超时、关模块 ----------
@ON
async def test_stop_cancels_running_agents(app, fake_llm):
    gate = asyncio.Event()

    async def hook(messages):
        if task_of(messages):
            await gate.wait()

    fake_llm.hook = hook
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"])
    for _ in range(100):
        if app.db.one("SELECT COUNT(*) AS n FROM wf_steps WHERE run_id=? AND status='running'", (r["run_id"],))["n"] == 3:
            break
        await asyncio.sleep(0.05)
    v = app.workflows.stop(r["run_id"])
    assert v["status"] == "cancelled" and v["stop_reason"] == "user_stop"
    assert app.workflows.view(r["run_id"])["stop_reason"] == "user_stop"
    # 停 = 礼貌停（SIGTERM）→ 等脚本进程退出 → 才从 procs 摘掉：这一串要多久看机器忙不忙（IO 紧时近 1 s），按条件等，不按固定 0.3 s
    await until(lambda: r["run_id"] not in app.workflows.procs)
    assert r["run_id"] not in app.workflows.procs
    steps = app.db.all("SELECT status FROM wf_steps WHERE run_id=?", (r["run_id"],))
    assert steps and all(s["status"] == "cancelled" for s in steps)
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE content LIKE '%[工作流更新]%'")  # 用户自己停的不发完成通知
    gate.set()


@ON
async def test_stop_takes_the_scripts_grandchildren_too(app, monkeypatch, tmp_path):
    """停止 = 整组停（M10）：脚本子进程起的孙进程不会留着。这里用一个起了后台 sleep 的 sh 顶替脚本子进程。"""
    import os
    import sys

    if sys.platform == "win32":
        pytest.skip("用 sh 起进程组")
    pidf = tmp_path / "gc.pid"
    monkeypatch.setattr(app.workflows, "_child_argv", lambda: ["sh", "-c", f"sleep 60 & echo $! > {pidf}; wait"])
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"])
    for _ in range(100):
        if pidf.exists() and pidf.read_text().strip():
            break
        await asyncio.sleep(0.05)
    gc = int(pidf.read_text())
    leader = app.workflows.procs[r["run_id"]].pid
    assert os.getpgid(gc) == leader  # 脚本子进程是自己那一组的组长，孙进程在这一组里
    app.workflows.stop(r["run_id"])

    def alive() -> bool:
        from pam.base import oscompat

        return bool(oscompat.running([gc]))

    await until(lambda: not alive(), secs=15.0)  # 礼貌停 1 s + 强杀后最多再等 5 s（oscompat.STOP_GRACE_S / KILL_WAIT_S），15 s 内必须没了
    assert not alive()


@ON
async def test_stop_while_waiting_for_approval(app):
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    app.workflows.stop(r["run_id"])
    a = app.db.one("SELECT status FROM approvals WHERE approval_id=?", (r["approval_id"],))
    assert a["status"] == "denied"
    assert (await settle(app, r["run_id"]))["status"] == "cancelled"


@ON
async def test_runtime_limit(app, fake_llm, override):
    override("policies/workflows.toml", "max_runtime_s = 0.5\n")
    gate = asyncio.Event()

    async def hook(messages):
        if task_of(messages):
            await gate.wait()

    fake_llm.hook = hook
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"])
    row = await settle(app, r["run_id"])
    assert row["status"] == "failed" and "0.5 秒" in row["error"]
    gate.set()


@ON
async def test_script_error_and_print(app, fake_llm):
    fake_llm.responder = answer(lambda t: "ok")
    src = 'meta = {"name": "坏"}\nprint("调试输出")\nx = await agent("a")\nraise ValueError("故意的")\n'
    r = await app.workflows.start("main", script=src, ctx=ctx(app))
    await approve(app, r["run_id"])
    row = await settle(app, r["run_id"])
    assert row["status"] == "failed" and "故意的" in row["error"]
    assert "调试输出" in app.workflows.detail(r["run_id"])["log"]  # print 进日志，不搅乱协议
    assert "[工作流更新]" in app.db.one("SELECT content FROM messages WHERE content LIKE '%[工作流更新]%'")["content"]


@ON
async def test_module_turned_off_stops_runs(app, fake_llm):
    gate = asyncio.Event()

    async def hook(messages):
        if task_of(messages):
            await gate.wait()

    fake_llm.hook = hook
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"])
    await asyncio.sleep(0.2)
    app.modules.set("workflows", False)
    row = await settle(app, r["run_id"], timeout=5)
    assert row["status"] == "cancelled" and "关闭" in row["error"]
    assert app.workflows.view(r["run_id"])["stop_reason"] == "module_off"
    gate.set()


@ON
def test_recover_marks_stopped(app):
    with app.db.write() as c:
        c.execute("INSERT INTO wf_runs(run_id,session_id,name,script_sha,script_path,status,created_at) VALUES('wfr_x','main','n','s','p','running',1)")
    assert app.workflows.recover() == 1
    assert app.db.one("SELECT status FROM wf_runs WHERE run_id='wfr_x'")["status"] == "cancelled"
    assert app.workflows.view("wfr_x")["stop_reason"] == "core_restart"


@ON
def test_stop_reason_code_not_text(app):
    """stop_reason 是稳定码：只有 stopped 才有；老记录（没存码）按 Core 自己写的整句原因归；换措辞 / 带「重启」字样的失败说明不会被当成重启。"""
    from pam.workflows import stop_code
    assert [stop_code(x) for x in ("用户停止", "用户取消了这次运行", "审批超时", "工作流模块已关闭", "Familiar 重启，运行中断")] == \
        ["user_stop", "user_cancel", "approval_timeout", "module_off", "core_restart"]
    assert stop_code("请重启浏览器后重试") == "other" and stop_code(None) == "other"
    with app.db.write() as c:
        c.execute("INSERT INTO wf_runs(run_id,session_id,name,script_sha,script_path,status,error,created_at) VALUES('wfr_y','main','n','s','p','failed','请重启浏览器后重试',1)")
        c.execute("INSERT INTO wf_runs(run_id,session_id,name,script_sha,script_path,status,error,created_at) VALUES('wfr_z','main','n','s','p','cancelled','审批超时',1)")
    assert app.workflows.view("wfr_y")["stop_reason"] is None and app.workflows.view("wfr_z")["stop_reason"] == "approval_timeout"


# ---------- 已存工作流与审批作用域 ----------
@ON
async def test_saved_workflow_always_allow_scope(app, fake_llm):
    fake_llm.responder = answer(lambda t: "ok")
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    app.workflows.save("对比", SCRIPT)
    saved = (await rpc.call("workflows.list_saved", {}))["workflows"]
    assert saved[0]["name"] == "对比" and saved[0]["agents_estimate"] == 4
    r1 = await rpc.call("workflows.start", {"name": "对比"})
    c1 = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (r1["approval_id"],)))["card"]
    assert c1["can_always"] is False  # 第一次：每次都确认
    await approve(app, r1["run_id"])
    await settle(app, r1["run_id"])
    r2 = await rpc.call("workflows.start", {"name": "对比"})
    c2 = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (r2["approval_id"],)))["card"]
    assert c2["can_always"] is True
    await approve(app, r2["run_id"], "allow_always", scope_kind="workflow")
    await settle(app, r2["run_id"])
    g = app.db.one("SELECT scope_kind, scope_value FROM grants")
    assert g["scope_kind"] == "workflow" and g["scope_value"].startswith("对比@")
    r3 = await rpc.call("workflows.start", {"name": "对比"})
    assert r3["status"] == "running" and "approval_id" not in r3  # 同名同 sha：不再出卡
    assert (await settle(app, r3["run_id"]))["status"] == "succeeded"
    app.workflows.save("对比", SCRIPT + "\n# 改了一行\n")
    r4 = await rpc.call("workflows.start", {"name": "对比"})
    assert r4["status"] == "queued"  # 脚本变了（sha 不同）：重新确认
    app.workflows.stop(r4["run_id"])
    r5 = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    assert r5["status"] == "queued"  # 没存的脚本永远每次确认
    app.workflows.stop(r5["run_id"])


@ON
async def test_args_and_rpc_errors(app, fake_llm):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    app.workflows.save("按主题", 'meta = {"name": "按主题"}\nreturn [await agent(t) for t in args["topics"]]\n')
    with pytest.raises(RpcError) as e:
        await rpc.call("workflows.start", {"name": "按主题"})
    assert e.value.code == "bad_request" and "topics" in str(e.value)
    with pytest.raises(RpcError) as e:
        await rpc.call("workflows.run_detail", {"run_id": "wfr_nope"})
    assert e.value.code == "not_found"
    fake_llm.responder = answer(lambda t: t.upper())
    r = await rpc.call("workflows.start", {"name": "按主题", "args": {"topics": ["a", "b"]}})
    c = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (r["approval_id"],)))["card"]
    assert c["agents_estimate"] == 2 and c["args"] == {"topics": ["a", "b"]}
    await approve(app, r["run_id"])
    assert json.loads((await settle(app, r["run_id"]))["result"]) == ["A", "B"]
    runs = (await rpc.call("workflows.runs", {"status": "succeeded"}))["runs"]
    assert runs[0]["run_id"] == r["run_id"] and runs[0]["duration_ms"] is not None
    r2 = await rpc.call("workflows.resume", {"run_id": r["run_id"], "fresh": True})
    await approve(app, r2["run_id"])
    row2 = await settle(app, r2["run_id"])
    assert row2["resumed_from"] is None and json.loads(row2["result"]) == ["A", "B"]
    assert app.db.one("SELECT SUM(cached) AS n FROM wf_steps WHERE run_id=?", (r2["run_id"],))["n"] == 0
    await rpc.call("workflows.delete_saved", {"name": "按主题"})
    assert (await rpc.call("workflows.list_saved", {}))["workflows"] == []


@ON
async def test_tool_run_via_chat(app, fake_llm):
    fake_llm.push({"text": "", "tool_calls": [("workflow__run", {"script": SCRIPT})]}, "已经开始准备，确认后在后台跑。")
    res = await app.agent.run_turn("用工作流并行调研 A B C", session_id="main")
    out = app.db.one("SELECT content FROM messages WHERE role='tool'")
    assert json.loads(out["content"])["status"] == "queued"
    assert any(p["kind"] == "workflow_run" for p in res["presentations"])
    rid = json.loads(out["content"])["run_id"]
    app.workflows.stop(rid)


@ON
async def test_off_then_on_keeps_data(app, fake_llm):
    """关了再开，数据还在（docs/design/modules.md 清单第 6 条）：已存工作流、运行记录、步骤、子 agent 会话都不删。"""
    fake_llm.responder = answer(lambda t: "ok")
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    app.workflows.save("对比", SCRIPT)
    r = await rpc.call("workflows.start", {"name": "对比"})
    await approve(app, r["run_id"])
    await settle(app, r["run_id"])
    before = await rpc.call("workflows.run_detail", {"run_id": r["run_id"]})
    app.modules.set("workflows", False)
    with pytest.raises(RpcError) as e:
        await rpc.call("workflows.runs", {})
    assert e.value.code == "module_disabled"
    app.modules.set("workflows", True)
    after = await rpc.call("workflows.run_detail", {"run_id": r["run_id"]})
    assert after["run"]["status"] == "succeeded" and [s["step_id"] for s in after["steps"]] == [s["step_id"] for s in before["steps"]]
    assert [w["name"] for w in (await rpc.call("workflows.list_saved", {}))["workflows"]] == ["对比"]
    assert app.session_store.session(after["steps"][0]["session_id"])["kind"] == "workflow"


@ON
async def test_agent_model_applies_to_that_step_only(app, fake_llm):
    """agent(model=) 只换这一步的模型（子 agent 回合和 schema 整理都用它），主对话和别的步骤照旧按角色。"""
    src = ('meta = {"name": "换模型"}\n'
           'a = await agent("用指定模型", label="a", model="other-model", schema={"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]})\n'
           'b = await agent("默认模型", label="b")\nreturn [a, b]\n')
    def r(messages, role, tools):
        if role == "subagent" and is_structured(messages):
            return '{"x": 1}'
        return "ok" if task_of(messages) else "好的。"
    fake_llm.responder = r
    real = fake_llm.chat

    async def chat(messages, *, model=None, **kw):  # FakeLLM 不记 model：这里记下来
        out = await real(messages, model=model, **kw)
        fake_llm.calls[-1]["model"] = model
        return out
    fake_llm.chat = chat
    run = await app.workflows.start("main", script=src, ctx=ctx(app))
    await approve(app, run["run_id"])
    assert (await settle(app, run["run_id"]))["status"] == "succeeded"
    by_task = {task_of(c["messages"]).split("\n")[0]: c.get("model") for c in fake_llm.calls if c["role"] == "subagent" and task_of(c["messages"]) and not is_structured(c["messages"])}
    assert by_task == {"用指定模型": "other-model", "默认模型": None}
    assert [c.get("model") for c in fake_llm.calls if is_structured(c["messages"])] == ["other-model"]
    await app.agent.run_turn("你好", session_id="main")
    assert fake_llm.calls[-1].get("model") is None


@ON
async def test_notice_goes_through_comm_deliver(app, fake_llm):
    """session_comm 开着时完成通知直接调 comm.deliver 投递：发送方是这次运行的通知会话，client_msg_id = run_id，origin=workflow_done、hidden。"""
    fake_llm.responder = answer(lambda t: "ok")
    got = []

    def deliver(from_session, to_session, text, meta):
        got.append({"from_session": from_session, "to_session": to_session, "text": text, "meta": meta})
        return {"status": "delivered", "message_id": "m", "delivery_id": "d"}
    app.comm.deliver = deliver
    app.modules.set("session_comm", True)  # comm.deliver 归 session_comm（默认关）；关着时按 §4.6 退回直接写，见下一条
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"])
    await settle(app, r["run_id"])
    await app.workflows.notify(r["run_id"])  # 重复调用：同一个 client_msg_id（comm 侧去重）、同一个发送方会话
    assert len(got) == 2 and got[0]["meta"] == {"client_msg_id": r["run_id"], "origin": "workflow_done", "hidden": True, "hop": 0}
    assert got[0]["to_session"] == "main" and got[0]["from_session"] == got[1]["from_session"] != "main"
    assert app.session_store.session(got[0]["from_session"])["kind"] == "workflow"
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE session_id='main' AND content LIKE '%[工作流更新]%'")  # 没有退回直接写


async def test_notice_falls_back_when_session_comm_off(app, fake_llm):
    """session_comm 关着时不走 comm.deliver，完成通知退回直接写隐藏消息（§4.6），不丢。"""
    fake_llm.responder = answer(lambda t: "ok")
    Rpc(app, background=lambda c: asyncio.ensure_future(c))
    app.modules.set("workflows", True)
    assert not app.modules.enabled("session_comm")
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    await approve(app, r["run_id"])
    await settle(app, r["run_id"])
    assert app.db.one("SELECT 1 AS x FROM messages WHERE session_id='main' AND content LIKE '%[工作流更新]%'")
