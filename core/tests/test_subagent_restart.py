# Core 重启（发版）后上次进程留下的在途子 agent：库里 status='running' 的行没有任务在跑，父会话会一直等（0.3.9.8 线上：调研子 agent 失联）。
# pam serve 启动时 Subagents.recover()：能续的在原会话里接着跑一轮并照常交回；浏览器任务行、父会话已归档、续过一次的、太旧的记 failed「被重启打断」，
# 按未交回通路交给父会话；上次已结束没交回的也补一次交回。
# 跑：cd core && uv run pytest -q tests/test_subagent_restart.py
from __future__ import annotations

import asyncio
import socket

import pytest

from pam.app import App
from pam.store.db import new_id, now
from conftest import agent_tasks
from conftest import close_app


def seed(app, parent: str = "main", *, depth: int = 1, browser: bool = False, age: float = 60.0, status: str = "running", title: str = "查资料") -> dict:
    """上次进程留下的一行：子会话里已有做了一半的消息。"""
    aid = new_id("sub")
    # 派它的父上下文随子任务留存（Subagents.spawn 写 parent_record）；没有这份记录的旧行重启后不续
    parent_ctx = {"session_id": parent, "origin": "chat", "turn_id": None, "unattended": False, "allow": None}
    ctx = {"browser_task_id": "browser-task:x"} if browser else {"agent_id": aid, "agent_type": "researcher", "parent": parent_ctx}
    sid = app.session_store.new_session("subagent", title=title, parent_id=parent, depth=depth, context=ctx)
    app.session_store.add_message(sid, "user", f"[子任务]\n{title}")
    app.session_store.add_message(sid, "assistant", "已经查到第一条：甲。")
    done = status != "running"
    with app.db.write() as c:
        c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,result,model,created_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (aid, parent, sid, depth, title, title, status, "上次的结论：乙。" if done else None, "m", now() - age, now() - 1 if done else None))
    return {"agent_id": aid, "session_id": sid}


@pytest.fixture
def restart(app, fake_llm):
    """同一数据目录再开一个 App（= 重启后的新进程）。"""
    opened = []

    def go() -> App:
        a = App(app.cfg, llm=fake_llm)
        a.init()
        opened.append(a)
        return a

    yield go
    for a in opened:
        close_app(a)


async def settle(a: App) -> None:
    for _ in range(4):  # 子 agent 跑完 → 交回回合 → 可能再有一层
        ts = [t for t in a.subagents.tasks.values() if not t.done()] + list(agent_tasks())
        if not ts:
            return
        await asyncio.wait_for(asyncio.gather(*ts), 10)


def row(a: App, aid: str) -> dict:
    return a.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))


def hidden(a: App, sid: str) -> str:
    return "\n".join(r["content"] for r in a.session_store.history(sid, limit=50) if r["role"] == "user")


async def test_running_row_is_resumed_in_same_session_and_handed_back(app, fake_llm, restart):
    s = seed(app)
    seen = []
    seen_tools = []

    def respond(messages, role, tools):
        if role == "subagent":
            seen_tools.extend(t["function"] for t in tools)
            seen.append("\n".join(str(m["content"]) for m in messages))
            return "两条都查到了：甲、乙。"
        return "调研回来了：甲、乙。"

    fake_llm.responder = respond
    a2 = restart()
    assert a2.subagents.in_flight("main") == []  # 新进程里没有任务：不续的话父会话永远等不到
    out = a2.subagents.recover()
    assert out == {"resumed": [s["agent_id"]], "interrupted": []}
    assert [r["agent_id"] for r in a2.subagents.in_flight("main")] == [s["agent_id"]]
    await settle(a2)
    r = row(a2, s["agent_id"])
    assert r["status"] == "succeeded" and r["delivered"] == 1 and r["session_id"] == s["session_id"] and "甲、乙" in r["result"]
    # 原会话里接着跑：模型看得到重启前查到的，和一条「被重启打断」的说明
    assert seen_tools and not any(t["name"] in ("pam__exec", "exec", "file__write") for t in seen_tools)
    for tool in seen_tools:
        if tool["name"] in ("file", "pam__file"):
            assert "write" not in tool["parameters"]["properties"]["action"]["enum"]
    assert len(seen) == 1 and "已经查到第一条：甲" in seen[0] and "重启" in seen[0] and "不要自动重做" in seen[0]
    assert any("调研回来了" in m["content"] for m in a2.session_store.history("main"))  # 父会话收到交回并回复
    assert a2.subagents.recover() == {"resumed": [], "interrupted": []}  # 幂等


async def test_resumed_once_then_interrupted_again_is_handed_back_not_resumed(app, fake_llm, restart):
    s = seed(app)
    gate = asyncio.Event()

    async def hook(messages):
        if "[子任务]" in str(messages):
            await gate.wait()

    fake_llm.hook = hook
    a2 = restart()
    assert a2.subagents.recover()["resumed"] == [s["agent_id"]]
    await asyncio.sleep(0.05)
    a2.subagents.tasks[s["agent_id"]].cancel()  # 续跑途中又重启：进程没了，行还是 running
    await asyncio.sleep(0.05)
    with a2.db.write() as c:
        c.execute("UPDATE subagents SET status='running', error=NULL, finished_at=NULL, delivered=0 WHERE agent_id=?", (s["agent_id"],))
    fake_llm.hook = None
    fake_llm.responder = lambda messages, role, tools: "调研被重启打断了，要我接着查吗？"
    a3 = restart()
    assert a3.subagents.recover() == {"resumed": [], "interrupted": [s["agent_id"]]}
    await settle(a3)
    r = row(a3, s["agent_id"])
    assert r["status"] == "failed" and "重启时被打断" in r["error"] and "subagent.resume" in r["error"] and r["delivered"] == 1
    assert "重启时被打断" in hidden(a3, "main")  # 走未交回通路进了父会话
    assert any("要我接着查吗" in m["content"] for m in a3.session_store.history("main"))


async def test_archived_parent_is_not_resumed_and_gets_no_handoff_turn(app, fake_llm, restart):
    side = app.session_store.new_session("side", title="旁聊")
    s = seed(app, side)
    with app.db.write() as c:
        c.execute("UPDATE sessions SET archived=1 WHERE session_id=?", (side,))
    a2 = restart()
    assert a2.subagents.recover() == {"resumed": [], "interrupted": [s["agent_id"]]}
    await settle(a2)
    r = row(a2, s["agent_id"])
    assert r["status"] == "failed" and r["delivered"] == 0 and r["finished_at"]  # 不躺在 running；他回到这个会话时下一轮读到
    assert fake_llm.calls == []


async def test_browser_row_is_marked_interrupted_and_handed_back(app, fake_llm, restart):
    s = seed(app, browser=True, title="浏览器任务 · 查票")
    fake_llm.responder = lambda messages, role, tools: "查票被重启打断了。"
    a2 = restart()
    assert a2.subagents.recover() == {"resumed": [], "interrupted": [s["agent_id"]]}
    await settle(a2)
    r = row(a2, s["agent_id"])
    assert r["status"] == "failed" and "浏览器窗口已关闭" in r["error"] and "subagent.resume" not in r["error"] and r["delivered"] == 1
    assert "浏览器任务 · 查票" in hidden(a2, "main")
    assert all(c["role"] != "subagent" for c in fake_llm.calls)  # 没在浏览器 worker 会话里起子 agent 回合


async def test_too_old_row_is_closed_without_resume_or_handoff_turn(app, fake_llm, restart):
    s = seed(app, age=7 * 3600)
    a2 = restart()
    assert a2.subagents.recover() == {"resumed": [], "interrupted": [s["agent_id"]]}
    await settle(a2)
    assert row(a2, s["agent_id"])["status"] == "failed" and fake_llm.calls == []


async def test_deleted_parent_row_is_closed(app, fake_llm, restart):
    s = seed(app, "ses_gone")
    a2 = restart()
    assert a2.subagents.recover()["interrupted"] == [s["agent_id"]]
    r = row(a2, s["agent_id"])
    assert r["status"] == "failed" and r["delivered"] == 1 and fake_llm.calls == []


async def test_nested_rows_resume_outside_in(app, fake_llm, restart):
    outer = seed(app, title="协调")
    inner = seed(app, outer["session_id"], depth=2, title="执行")

    def respond(messages, role, tools):
        if role != "subagent":
            return "都回来了。"
        return "汇总：执行那边查到了丙。" if "[后台更新]" in str(messages[-1]["content"]) else "这一层接着做，查到了丙。"

    fake_llm.responder = respond
    a2 = restart()
    assert a2.subagents.recover()["resumed"] == [outer["agent_id"], inner["agent_id"]]
    await settle(a2)
    assert row(a2, outer["agent_id"])["status"] == "succeeded" and row(a2, inner["agent_id"])["status"] == "succeeded"
    assert row(a2, inner["agent_id"])["delivered"] == 1 and "执行" in hidden(a2, outer["session_id"])  # 里层交回给外层
    assert row(a2, outer["agent_id"])["delivered"] == 1


async def test_inner_row_not_resumed_when_outer_is_not(app, fake_llm, restart):
    outer = seed(app, title="协调")
    inner = seed(app, outer["session_id"], depth=2, title="执行")
    app.db.kv_set(f"subagent.restart_resume:{outer['agent_id']}", "1")  # 外层已经续过一次
    fake_llm.responder = lambda messages, role, tools: "被打断了。"
    a2 = restart()
    assert a2.subagents.recover() == {"resumed": [], "interrupted": [outer["agent_id"], inner["agent_id"]]}
    await settle(a2)
    assert row(a2, inner["agent_id"])["status"] == "failed" and row(a2, inner["agent_id"])["delivered"] == 1
    assert "重启时被打断" in hidden(a2, outer["session_id"]) and "重启时被打断" in hidden(a2, "main")
    assert all(c["role"] != "subagent" for c in fake_llm.calls)


async def test_row_under_dead_task_turn_is_not_resumed(app, fake_llm, restart):
    task = app.session_store.new_session("task", title="定时任务")  # 定时任务那一轮随进程没了：续了也没人收
    s = seed(app, task)
    a2 = restart()
    assert a2.subagents.recover() == {"resumed": [], "interrupted": [s["agent_id"]]}
    await settle(a2)
    r = row(a2, s["agent_id"])
    assert r["status"] == "failed" and r["delivered"] == 1 and "重启时被打断" in hidden(a2, task) and fake_llm.calls == []


async def test_finished_but_undelivered_row_is_handed_back_after_restart(app, fake_llm, restart):
    s = seed(app, status="succeeded")
    fake_llm.responder = lambda messages, role, tools: "上次查的结果：乙。"
    a2 = restart()
    assert a2.subagents.recover() == {"resumed": [], "interrupted": []}
    await settle(a2)
    assert row(a2, s["agent_id"])["delivered"] == 1 and "上次的结论：乙" in hidden(a2, "main")
    assert any("上次查的结果" in m["content"] for m in a2.session_store.history("main"))


async def test_serve_recovers_on_start(app, fake_llm, restart, tmp_path):
    from pam.entry.gateway import serve

    s = seed(app)
    fake_llm.responder = lambda messages, role, tools: "查完了。"
    a2 = restart()
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    stop = asyncio.Event()
    task = asyncio.ensure_future(serve(a2, ["127.0.0.1"], port, tmp_path, stop=stop, scheduler=False))
    try:
        for _ in range(100):
            if row(a2, s["agent_id"])["status"] == "succeeded":
                break
            await asyncio.sleep(0.05)
        assert row(a2, s["agent_id"])["status"] == "succeeded"
    finally:
        stop.set()
        await asyncio.wait_for(task, 20)


async def test_late_finish_does_not_overwrite_the_restart_interrupted_row(app):
    """重启把行记成 failed「被重启时打断…可以用 subagent.resume 接着做」之后，上一进程那个被取消的任务再收尾也不能把它改成 cancelled
    （改了 resume 提示就没了）。-n 6 全量里见过这条竞态：并行负载下旧任务的收尾晚于新进程的 recover。"""
    s = seed(app)
    error = "Familiar 重启时被打断，没做完；已做的都在它的会话里，可以用 subagent.resume 接着做"
    with app.db.write() as c:
        c.execute("UPDATE subagents SET status='failed', error=?, delivered=0, finished_at=? WHERE agent_id=?", (error, now(), s["agent_id"]))
    app.subagents._finish_row(s["agent_id"], "cancelled", "cancelled", "cancelled", workflow=False, book=False)
    r = app.db.one("SELECT status, error FROM subagents WHERE agent_id=?", (s["agent_id"],))
    assert r["status"] == "failed" and "subagent.resume" in r["error"]
