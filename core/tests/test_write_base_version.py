# T-028：写入时检查是不是基于最新版。Familiar 写工作区文件、改产物、目标记账时不是基于最新版就重读后再改，多个子任务改同一文件同样；
# 用户的操作（恢复、删除、改动）总是成功、不被冲掉。假模型，不连推理服务。跑：uv run pytest tests/test_write_base_version.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import json

from pam.works import builders
from pam.tools.file import local as builtin_tools
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext


def _ctx(sid):
    return ToolContext(session_id=sid, origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL)


# ---------- 工作区文件 ----------
async def test_overwrite_after_someone_else_changed_returns_latest_instead_of_clobbering(app):
    app.ws.write("notes/plan.md", "第一版\n")
    a, b = _ctx("main"), _ctx("sub-b")
    await builtin_tools.read_local(app, a, {"path": "notes/plan.md"}, app.tool_executor)
    await builtin_tools.read_local(app, b, {"path": "notes/plan.md"}, app.tool_executor)
    assert "error" not in await builtin_tools.write_local(app, b, {"path": "notes/plan.md", "content": "B 改的\n"}, app.tool_executor)
    r = await builtin_tools.write_local(app, a, {"path": "notes/plan.md", "content": "A 的整份\n"}, app.tool_executor)
    assert "被别处改过" in r["error"] and r["conflict"] is True and "content" not in r
    assert app.ws.read("notes/plan.md") == "B 改的\n"  # 没盖掉
    # 冲突回执不带正文也不更新已读指纹：必须重新 read 才算读过最新版；之后照它改再写成功，自己接着写不用再读
    await builtin_tools.read_local(app, a, {"path": "notes/plan.md"}, app.tool_executor)
    assert "error" not in await builtin_tools.write_local(app, a, {"path": "notes/plan.md", "content": "B 改的\nA 加的\n"}, app.tool_executor)
    assert "error" not in await builtin_tools.write_local(app, a, {"path": "notes/plan.md", "content": "B 改的\nA 又加的\n"}, app.tool_executor)


async def test_two_subtasks_editing_same_file_keep_both_changes(app):
    app.ws.write("report.md", "标题\n甲：待写\n乙：待写\n")
    x, y = _ctx("sub-x"), _ctx("sub-y")
    await asyncio.gather(builtin_tools.edit_local(app, x, {"path": "report.md", "old_string": "甲：待写", "new_string": "甲：写完"}, app.tool_executor),
                         builtin_tools.edit_local(app, y, {"path": "report.md", "old_string": "乙：待写", "new_string": "乙：写完"}, app.tool_executor))
    assert app.ws.read("report.md") == "标题\n甲：写完\n乙：写完\n"


async def test_user_change_on_disk_is_not_clobbered(app):
    app.ws.write("todo.md", "买菜\n")
    a = _ctx("main")
    await builtin_tools.read_local(app, a, {"path": "todo.md"}, app.tool_executor)
    app.ws.path("todo.md").write_text("买菜\n用户自己加的一行\n")  # 用户在别处直接改了文件
    r = await builtin_tools.write_local(app, a, {"path": "todo.md", "content": "买菜\n洗衣服\n"}, app.tool_executor)
    assert "error" in r and r["conflict"] is True and r["total_lines"] == 2  # 回执只报行数，不回带正文
    assert "用户自己加的一行" in app.ws.read("todo.md")


# ---------- 产物 ----------
async def art(app, sid="main", **a):
    out = await app.tool_executor.exec_tool("c", "artifact", a, ToolContext(session_id=sid, origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return json.loads(out["content"])


def slow_build(monkeypatch):
    """artifact 生成卡在中途，等 go 才写出来：在这期间做用户操作。"""
    go, started = asyncio.Event(), asyncio.Event()
    real = builders.build

    async def build(app, fmt, spec, out):
        started.set()
        await go.wait()
        return await real(app, fmt, spec, out)

    monkeypatch.setattr(builders, "build", build)
    return go, started


async def test_user_revert_during_edit_wins(app, monkeypatch):
    made = await art(app, action="create_file", format="docx", title="清单", content="# 清单\n- 牛奶\n")
    aid = made["artifact_id"]
    await art(app, action="edit", artifact_id=aid, old_string="牛奶", new_string="鸡蛋")
    go, started = slow_build(monkeypatch)
    edit = asyncio.ensure_future(art(app, action="edit", artifact_id=aid, old_string="鸡蛋", new_string="面包"))
    await asyncio.wait_for(started.wait(), 10)
    await Rpc(app, background=lambda c: None).call("artifacts.revert", {"artifact_id": aid, "version": 1})  # 用户点恢复：不等 Familiar
    go.set()
    r = await edit
    assert "按最新的为准" in r["error"]
    text = builders.outline(app, app.artifacts._live(aid))
    assert "牛奶" in json.dumps(text, ensure_ascii=False) and "面包" not in json.dumps(text, ensure_ascii=False)


async def test_user_delete_during_edit_does_not_resurrect(app, monkeypatch):
    made = await art(app, action="create_file", format="docx", title="草稿", content="# 草稿\n一\n")
    aid = made["artifact_id"]
    go, started = slow_build(monkeypatch)
    edit = asyncio.ensure_future(art(app, action="edit", artifact_id=aid, old_string="一", new_string="二"))
    await asyncio.wait_for(started.wait(), 10)
    await Rpc(app, background=lambda c: None).call("artifacts.trash", {"artifact_id": aid})
    go.set()
    r = await edit
    assert "删了" in r["error"]
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts WHERE deleted=0")["n"] == 0  # 没有以新 id 冒出来
    assert not list(app.ws.path("outputs").glob(".*.part"))


async def test_two_sessions_editing_same_artifact_queue_and_keep_both(app):
    made = await art(app, action="create_file", format="docx", title="周报", content="# 周报\n甲：待写\n乙：待写\n")
    aid = made["artifact_id"]
    side = app.session_store.new_session("side", title="旁聊")
    r1, r2 = await asyncio.gather(art(app, "main", action="edit", artifact_id=aid, old_string="甲：待写", new_string="甲：写完"),
                                  art(app, side, action="edit", artifact_id=aid, old_string="乙：待写", new_string="乙：写完"))
    assert "error" not in r1 and "error" not in r2
    text = json.dumps(builders.outline(app, app.artifacts._live(aid)), ensure_ascii=False)
    assert "甲：写完" in text and "乙：写完" in text


# ---------- 目标记账 ----------
async def test_bookkeeping_keeps_fields_changed_after_it_started(app):
    g = app.goals.create("学吉他", "每周练三次", "")
    bk = app.goals_bookkeeping
    bk._base = {r["goal_id"]: r for r in app.db.all("SELECT goal_id, status, summary, momentum, momentum_status FROM goals")}
    app.goals.update(g["goal_id"], summary="用户改成：每天练十分钟")  # 记账跑模型期间用户改了
    done = bk._apply([{"action": "update", "goal_id": g["goal_id"], "summary": "后台想写的", "momentum": "这周练了两次"}], [], [])
    row = app.db.one("SELECT summary, momentum FROM goals WHERE goal_id=?", (g["goal_id"],))
    assert row["summary"] == "用户改成：每天练十分钟" and row["momentum"] == "这周练了两次"
    assert done["kept_newer"] == [g["goal_id"]]
