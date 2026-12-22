# 助理移除设备（DEC-19、T-112）：一律出卡由用户确认，不认模型自填的 confirmed、不留授权；正在用的这台和唯一的一台不能移除；确认后断开那台。
from pam.base.tool_api import ALLOW_ALL

import asyncio

from pam.base.tool_api import ToolContext
from conftest import grants_of


def login(app, nid, platform="android"):
    app.auth.login(nid, platform, f"设备{nid}")


async def unpair(app, nid, sender="mac1", **kw):
    mid = app.session_store.add_message("main", "user", "把那台旧手机移除吧", meta={"from_node": sender})
    ctx = ToolContext("main", origin="chat", audience="chat", turn={"input_id": mid}, turn_id="t-" + mid, allow=ALLOW_ALL)
    t = app.tools.get("device.unpair", {"node_id": nid, **kw})
    return await t.handler(app, ctx, {"node_id": nid, **kw})


async def pending(app):
    for _ in range(100):
        rows = app.db.all("SELECT approval_id, tool, card FROM approvals WHERE status='pending'")
        if rows:
            return rows
        await asyncio.sleep(0.02)
    raise AssertionError("没出卡")


async def test_unpair_needs_card_and_never_remembers(app):
    app.cfg.auto_login = True
    login(app, "mac1", "macos")
    assert "唯一一台" in (await unpair(app, "mac1", sender="other"))["error"]
    login(app, "ph1")
    assert "正在用的这台" in (await unpair(app, "mac1"))["error"]
    # 模型自填 confirmed 也要出卡；拒绝了就不移除
    task = asyncio.create_task(unpair(app, "ph1", confirmed=True))
    row = (await pending(app))[0]
    assert row["tool"] == "device.unpair" and "设备ph1" in row["card"] and '"channel": "device"' in row["card"]
    app.sentinel.decide(row["approval_id"], "deny")
    r = await task
    assert r["removed"] is False and app.auth.device("ph1")["removed_at"] is None
    # 点「始终允许」也只算这一次：不生成授权，下次照样出卡
    task = asyncio.create_task(unpair(app, "ph1"))
    row = (await pending(app))[0]
    assert grants_of(app, row) == []
    app.sentinel.decide(row["approval_id"], "allow_always", scope_kind="tool")
    r = await task
    assert r["removed"] is True and app.auth.device("ph1")["removed_at"]
    assert not app.db.all("SELECT * FROM grants WHERE tool LIKE '%unpair%' OR tool='*'")
    assert not app.auth.has_live_tokens("ph1")


async def test_clicking_the_card_wakes_the_waiting_unpair_and_leaves_the_card_pending(app):
    app.cfg.auto_login = True
    login(app, "mac1", "macos")
    login(app, "ph1")
    task = asyncio.create_task(unpair(app, "ph1"))
    row = (await pending(app))[0]
    app.sentinel.user_spoke("main")  # 点卡 = 一条用户消息（M65）：等卡的这一步马上返回，不是等满审批时长
    r = await asyncio.wait_for(task, 3)
    assert r["removed"] is False and r["decision"] == "user_spoke" and "没有同意" not in r["note"]
    assert app.auth.device("ph1")["removed_at"] is None
    assert app.db.one("SELECT status FROM approvals WHERE approval_id=?", (row["approval_id"],))["status"] == "pending"
    app.sentinel.decide(row["approval_id"], "deny")  # 他点了拒绝（模型调 approval.decide）：设备保留
    assert app.auth.device("ph1")["removed_at"] is None
