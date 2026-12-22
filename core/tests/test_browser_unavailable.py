# 窗口没有执行能力时给用户看的原因和建议（record.unavailable，MVP E01/E07：状态说在运行实际起不来 = 失败）：
# 云电脑没起来 → browser_unavailable + 原因 + 怎么办；磁盘满 / 手机浏览器各给对应建议；Core 重启丢窗口 → restarted；
# 电脑页「新浏览器」起不来时不留停在「排队中」的空窗口，RPC 错误码 browser_unavailable、message 带原因和建议。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from conftest import mk
from pam.browser import get_manager
from pam.browser.lease import LeaseError
from pam.browser.manager import BrowserManager
from pam.base.tool_api import ToolContext
from test_browser import FakeRuntime


@pytest.fixture
async def mgr(app):
    m = get_manager(app)
    m.runtime_factory = FakeRuntime.start
    yield m
    await m.shutdown()


def _boom(msg, code=None):
    async def start(task_id, root, state):
        if code:
            raise LeaseError(code, msg)
        raise RuntimeError(msg)
    return start


async def test_card_shows_reason_and_hint_when_cloud_pc_cannot_start(app, fake_llm, mgr, caplog):
    mgr.runtime_factory = _boom("缺少 websockify")
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "打开淘宝", "title": "打开淘宝"})
    e = mgr.entries[out["task_id"]]
    await asyncio.wait_for(e.run, 10)
    rec = mgr.record(e)
    u = rec["unavailable"]
    assert u["reason"] == "browser_unavailable" and u["message"] == "云电脑没能启动" and u["cause"] == "缺少 websockify"
    # 给用户的话只说用不了、谁能修；脚本路径和组件名在日志和排障文档里
    assert "重试不会好" in u["hint"] and "管这台服务器的人" in u["hint"] and not any(w in u["hint"] for w in ("install_browser_linux", "Xvfb", "websockify", "Core"))
    assert any("install_browser_linux.sh" in r.getMessage() for r in caplog.records)
    assert rec["takeover_allowed"] is False and rec["preview_available"] is False
    card = json.loads(app.db.one("SELECT data FROM presentations WHERE presentation_id=?", (out["presentation_id"],))["data"])["browserTask"]
    assert card["unavailable"]["reason"] == "browser_unavailable"  # 聊天里的卡片也带上
    assert [t["unavailable"]["reason"] for t in mgr.context()["tasks"]] == ["browser_unavailable"]


async def test_disk_low_and_phone_get_their_own_hint(app, fake_llm, mgr):
    mgr.runtime_factory = _boom("磁盘只剩 1 GB", code="disk_low")
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "看看", "title": "看看"})
    e = mgr.entries[out["task_id"]]
    await asyncio.wait_for(e.run, 10)
    assert "磁盘" in mgr.record(e)["unavailable"]["hint"]
    e.target = "phone"
    assert mgr.record(e)["unavailable"]["message"] == "手机浏览器没能打开"


async def test_english_text(app, fake_llm, mgr):
    app.cfg.language = "en"
    mgr.runtime_factory = _boom("missing Xvfb")
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "open", "title": "open"})
    e = mgr.entries[out["task_id"]]
    await asyncio.wait_for(e.run, 10)
    u = mgr.record(e)["unavailable"]
    assert u["message"] == "The cloud computer couldn't start" and "retrying won't help" in u["hint"]


async def test_working_window_has_no_unavailable(app, fake_llm, mgr):
    r = await mgr.lease_new()
    assert r["unavailable"] is None


async def test_restarted_window_says_so(app, mgr):
    r = await mgr.lease_new()
    fresh = mk(app, BrowserManager)
    assert fresh.restore_after_restart() == 1
    u = fresh.record(fresh.entries[r["browser_task_id"]])["unavailable"]
    assert u["reason"] == "restarted" and "再说一声" in u["hint"]


async def test_manual_window_start_failure_is_not_left_queued(app, mgr):
    mgr.runtime_factory = _boom("缺少 Xvfb")
    with pytest.raises(LeaseError) as ei:
        await mgr.lease_new()
    assert ei.value.code == "browser_unavailable"
    msg = str(ei.value)
    assert "云电脑没能启动" in msg and "缺少 Xvfb" in msg and "管这台服务器的人" in msg and "install_browser_linux.sh" not in msg
    assert mgr.sessions() == [] and mgr.context()["tasks"] == []  # 不留一个停在「排队中」、实际起不来的窗口
    row = app.db.one("SELECT status, closed_at FROM browser_windows")
    assert row["status"] == "closed" and row["closed_at"] is not None
    assert mk(app, BrowserManager).restore_after_restart() == 0  # 重启后也不会被列回来
