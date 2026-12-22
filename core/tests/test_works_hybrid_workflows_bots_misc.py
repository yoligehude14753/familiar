# 缺口补扫 G4b（works / hybrid / browser 管理 / workflows / bots）：文本产物原地改不丢编码和换行、改站点半路出错整站还原、
# 缩略图临时文件各用各的、睡前交还时会话已被云端接管不抛 KeyError、浏览器授权文件不对不留空窗口、浏览器出错不记成做完、
# 必填参数缺了说清缺哪个、读不了的已存工作流不拖垮整份列表、Bot 描述带反斜杠不弄坏人设文件。
# 跑：PYTHONPATH=src:../diary/src uv run pytest tests/test_works_hybrid_workflows_bots_misc.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import time

import pytest

from conftest import tool_call  # noqa: F401
from pam.base.tool_api import ToolContext
from pam.browser import agent as bagent
from pam.browser.agent import BrowserWorker, bad_args
from test_artifact_builders import run, site_dir, tool_results
from test_browser_own_fields import _entry, mgr  # noqa: F401  mgr 是 fixture
from test_desktop_hybrid import pair  # noqa: F401  pair 是 fixture


# ---------- 文本产物原地改：编码、换行 ----------
async def _md(app, fake_llm):
    res = await run(app, fake_llm, ("artifact.create_file", {"format": "markdown", "title": "笔记", "content": "# 笔记\n\n价格：100"}))
    card = res["presentations"][0]["data"]
    return card["artifact_id"], app.ws.path(card["path"])


async def test_text_edit_refuses_non_utf8_instead_of_replacing_characters(app, fake_llm):
    aid, p = await _md(app, fake_llm)
    raw = "价格：100元\n备注：含税".encode("gbk")
    p.write_bytes(raw)
    await run(app, fake_llm, ("artifact.edit", {"artifact_id": aid, "old_string": "100", "new_string": "200"}))
    (out,) = tool_results(fake_llm)
    assert "UTF-8" in out["error"]
    assert p.read_bytes() == raw  # 原来的 errors="replace" 会把整份换成 � 再写回去


async def test_text_edit_keeps_crlf_and_bom(app, fake_llm):
    aid, p = await _md(app, fake_llm)
    p.write_bytes("\ufeffa\r\nb\r\nc\r\n".encode("utf-8"))
    await run(app, fake_llm, ("artifact.edit", {"artifact_id": aid, "old_string": "b", "new_string": "B"}))
    (out,) = tool_results(fake_llm)
    assert out.get("updated"), out
    assert p.read_bytes() == "\ufeffa\r\nB\r\nc\r\n".encode("utf-8")


async def test_text_edit_full_content_still_overwrites_non_utf8(app, fake_llm):
    aid, p = await _md(app, fake_llm)
    p.write_bytes("乱码".encode("gbk"))
    await run(app, fake_llm, ("artifact.edit", {"artifact_id": aid, "content": "# 新\n\n内容"}))
    (out,) = tool_results(fake_llm)
    assert out.get("updated"), out
    assert p.read_bytes() == "# 新\n\n内容".encode("utf-8")


# ---------- 站点编辑：任何一步出错整站还原 ----------
async def _site(app, fake_llm):
    files = [{"path": "index.html", "content": "<!doctype html><title>x</title>"}, {"path": "a.txt", "content": "hello"}]
    res = await run(app, fake_llm, ("artifact.create_web", {"title": "站", "files": files}))
    card = res["presentations"][0]["data"]
    return card, app.ws.path(site_dir(card))


async def test_site_edit_rolls_back_when_a_file_is_not_utf8(app, fake_llm):
    card, root = await _site(app, fake_llm)
    (root / "b.txt").write_bytes(b"\xff\xfe\x00bad")
    await run(app, fake_llm, ("artifact.edit", {"artifact_id": card["artifact_id"], "files": [{"path": "new.js", "content": "1"}],
                                                "file": "b.txt", "old_string": "bad", "new_string": "ok"}))
    (out,) = tool_results(fake_llm)
    assert "UTF-8" in out["error"]
    assert not (root / "new.js").exists() and (root / "b.txt").read_bytes() == b"\xff\xfe\x00bad"
    assert not list(root.parent.glob(f"{root.name}.edit*"))  # 快照也不留


async def test_site_edit_rolls_back_on_unexpected_error_and_reraises(app, fake_llm, monkeypatch):
    from pam.works import builders

    card, root = await _site(app, fake_llm)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(builders, "_write_exact", boom)
    with pytest.raises(OSError):
        await builders._edit_site(app, app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (card["artifact_id"],)), {"files": [{"path": "new.js", "content": "1"}], "file": "a.txt"}, "hello", "hi")
    assert not (root / "new.js").exists() and (root / "a.txt").read_text() == "hello"


# ---------- 缩略图临时文件 ----------
async def test_concurrent_thumbnails_do_not_share_a_temp_file(tmp_path, monkeypatch):
    from pam.works import office_preview as op

    src, out = tmp_path / "a.pdf", tmp_path / "t.png"
    src.write_bytes(b"%PDF")
    calls = []

    def fake(_src, tmp):
        n = len(calls)
        calls.append(tmp)
        tmp.write_bytes(b"png")
        time.sleep(0.05 if n == 0 else 0.3)  # 第二个还在渲染时第一个已经 replace 走了共用的临时名

    monkeypatch.setattr(op, "pdf_png", fake)
    res = await asyncio.gather(op.thumbnail(src, out), op.thumbnail(src, out), return_exceptions=True)
    assert all(r == out for r in res), res
    assert out.read_bytes() == b"png" and not list(tmp_path.glob(".*.part"))


async def test_failed_thumbnail_leaves_no_part_file(tmp_path, monkeypatch):
    from pam.works import office_preview as op

    src, out = tmp_path / "a.pdf", tmp_path / "t.png"
    src.write_bytes(b"%PDF")

    def fake(_src, tmp):
        tmp.write_bytes(b"half")
        raise RuntimeError("render failed")

    monkeypatch.setattr(op, "pdf_png", fake)
    with pytest.raises(RuntimeError):
        await op.thumbnail(src, out)
    assert not out.exists() and not list(tmp_path.glob(".*.part"))


# ---------- 混合执行：睡前交还时会话已被云端接管 ----------
@pytest.mark.parametrize("exc", ["owner", "timeout"])
async def test_sleep_release_failure_after_owner_dropped_does_not_stop_other_sessions(pair, monkeypatch, exc):  # noqa: F811
    from pam.hybrid.remote import RemoteError

    local, cloud = pair
    side = local.session_store.new_session()
    await local.hybrid.claim("main")
    await local.hybrid.claim(side)
    real = local.hybrid.release

    async def release(sid, resume=False):
        if sid == "main":
            local.hybrid.owned.pop(sid, None)  # 交还中途这个会话已经从 owned 摘掉（flush 里发现租约丢了）
            raise RemoteError("owner_changed", "会话所有权已改变") if exc == "owner" else asyncio.TimeoutError()
        return await real(sid, resume=resume)

    monkeypatch.setattr(local.hybrid, "release", release)
    report = await local.hybrid.sleep()
    by = {r["session_id"]: r for r in report["sessions"]}
    assert by["main"]["released"] is False and by[side]["released"] is True


# ---------- 浏览器：授权文件不对不留空窗口、出错不记成做完 ----------
@pytest.mark.parametrize("files", [[{"file": "没有这个文件.txt"}], [{"file": "../../etc/hosts"}]])
async def test_browse_with_bad_granted_file_creates_no_window(app, mgr, files):  # noqa: F811
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "传文件", "files": files})
    assert "error" in out and not mgr.entries
    assert not app.db.all("SELECT 1 FROM browser_windows")


async def test_browser_exception_is_recorded_as_failed_not_succeeded(app, mgr):  # noqa: F811
    async def boom(task_id, root, state):
        raise RuntimeError("缺少 websockify")

    mgr.runtime_factory = boom
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "打开淘宝"})
    e = mgr.entries[out["task_id"]]
    await asyncio.wait_for(e.run, 10)
    row = app.db.one("SELECT status, error FROM subagents WHERE agent_id=?", (e.agent_id,))
    assert row["status"] == "failed" and "browser_unavailable" in row["error"]


async def test_browser_blocked_by_site_still_recorded_as_succeeded(app, mgr):  # noqa: F811
    """网站那边的受阻（要登录、要用户回话）不是系统出错：仍按原来的口径交回，不在这一组里改。"""
    e = _entry(mgr)
    e.agent_id = "sub_x"
    app.subagents.put({"agent_id": "sub_x", "parent_session_id": "main", "session_id": "main", "depth": 1, "title": "t", "task": "t", "status": "running", "model": "m"})
    mgr._finish(e, "sub_x", {"status": "needs_input", "summary": "要选哪个"}, "succeeded")
    assert app.db.one("SELECT status FROM subagents WHERE agent_id='sub_x'")["status"] == "succeeded"


# ---------- 浏览器工具：必填参数 ----------
def test_bad_args_names_the_missing_required_param():
    assert bad_args(bagent.LOGIN, {"tab": "t1"}) == "缺少必填参数 instruction"
    assert bad_args(bagent.LOGIN, {"tab": "t1", "instruction": "   "}) == "缺少必填参数 instruction"
    assert bad_args(bagent.LOGIN, {"instruction": "登录"}) is None  # tab 由 exec 补
    assert bad_args(bagent.REPORT, {"status": "completed"}) == "缺少必填参数 summary"


async def test_exec_missing_required_is_bad_arguments_not_browser_failure(mgr):  # noqa: F811
    w = BrowserWorker(mgr, _entry(mgr))
    out = await w.exec("browser.report", {"status": "completed"})
    assert out["error"] == "bad_arguments" and "summary" in out["detail"]


# ---------- workflows：读不了的已存工作流 ----------
@pytest.mark.cfg(modules={"workflows": True})
async def test_list_saved_survives_an_unreadable_file(app):
    good = 'meta = {"name": "好", "description": "d", "phases": [{"title": "p"}]}\nreturn 1\n'
    app.workflows.save("good", good)
    d = app.ws.path("workflows")
    (d / "gbk.py").write_bytes("# 中文".encode("gbk"))
    rows = {r["name"]: r for r in app.workflows.list_saved()}
    assert rows["good"]["error"] is None and rows["gbk"]["error"]


@pytest.mark.cfg(modules={"workflows": True})
async def test_workflow_list_tool_survives_an_unreadable_file(app):
    app.ws.path("workflows").mkdir(exist_ok=True)
    (app.ws.path("workflows") / "gbk.py").write_bytes("# 中文".encode("gbk"))
    from pam.workflows import tools as wt

    out = await wt._list(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {})
    assert [x["name"] for x in out["saved"]] == ["gbk"] and out["saved"][0]["error"]


# ---------- bots：描述带反斜杠 ----------
@pytest.mark.cfg(modules={"bots": True})
@pytest.mark.parametrize("purpose", ["看 C:\\users\\me 里的东西", "替换 \\1 和 \\g<0>"])
async def test_bot_purpose_with_backslashes_is_written_literally(app, purpose):
    b = app.bots.create("小助", purpose="先写一版")
    out = app.bots.update(b["bot_id"], purpose=purpose)
    assert out["purpose"] == purpose
    assert purpose in app.ws.read(f"bots/{b['bot_id']}/IDENTITY.md")
