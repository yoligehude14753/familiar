# 助理在聊天里替你开关功能（T-325）：只认用户本人的话；打开实验项、关数据来源 / 主动消息先出确认卡（每次都问、不留授权），
# 其余直接改；改完挂 module_switch 卡，modules.undo 撤销；应用锁不替别的设备关。
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio

import pytest

from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext
from conftest import grants_of


class Conn:
    def __init__(self, platform="android", node_id="phone1"):
        self.who = {"platform": platform, "node_id": node_id}


def ctx(app, text="帮我改一下功能开关", **kw):
    mid = app.session_store.add_message("main", "user", text)
    return ToolContext("main", origin="chat", audience="chat", turn={"input_id": mid, **kw.pop("turn", {})}, turn_id="t-" + mid, **{'allow': ALLOW_ALL, **kw})


async def module(app, c, mid, on):
    t = app.tools.get("setup.module", {"id": mid, "enabled": on})
    return await t.handler(app, c, {"action": "module", "id": mid, "enabled": on})


async def pending(app):
    for _ in range(100):
        rows = app.db.all("SELECT * FROM approvals WHERE status='pending'")
        if rows:
            return rows
        await asyncio.sleep(0.02)
    raise AssertionError("没出卡")


def no_card(app):
    return not app.db.all("SELECT 1 FROM approvals")


async def test_direct_change_posts_undo_card(app):
    assert app.modules.enabled("feed")
    r = await module(app, ctx(app, "把动态关了"), "feed", False)  # 动态默认开：直接关，不出确认（今天第 12 条）
    assert r["enabled"] is False and no_card(app) and "feed" in r["changed"]
    pid = r["embed_token"].removeprefix("[[widget:").removesuffix("]]")
    p = app.presentations.get(pid)
    assert p["kind"] == "module_switch" and p["data"]["id"] == "feed" and p["data"]["on"] is False
    out = await Rpc(app, background=lambda c: None).call("modules.undo", {"presentation_id": pid}, Conn())
    assert out["state"]["undone"] is True and app.modules.enabled("feed") and out["modules"]["feed"]["enabled"]
    again = await Rpc(app, background=lambda c: None).call("modules.undo", {"presentation_id": pid}, Conn())  # 撤销过再点：原样返回
    assert again["state"]["undone"] is True and app.modules.enabled("feed")


async def test_experiment_needs_card_every_time(app):
    assert not app.modules.enabled("workflows")
    c = ctx(app, "打开工作流")
    task = asyncio.create_task(module(app, c, "workflows", True))
    row = (await pending(app))[0]
    view = app.sentinel.view(row)
    assert view["kind"] == "module" and view["card"]["id"] == "workflows" and view["card"]["on"] is True
    assert view["card"]["experimental"] is True and grants_of(app, view) == []
    app.sentinel.decide(row["approval_id"], "deny")
    r = await task
    assert r["changed"] == [] and not app.modules.enabled("workflows")
    # 点了允许才改，且不留授权：下一次照样出卡
    task = asyncio.create_task(module(app, ctx(app, "还是打开工作流吧"), "workflows", True))
    row = (await pending(app))[0]
    app.sentinel.decide(row["approval_id"], "allow_always", scope_kind="tool")
    r = await task
    assert app.modules.enabled("workflows") and r["embed_token"]
    assert not app.db.all("SELECT * FROM grants WHERE tool LIKE 'setup%' OR tool='*'")


async def test_dependency_listed_and_undone_together(app):
    deps = [d for d in app.modules.requirements("groups") if not app.modules.enabled(d)]
    assert deps, "群聊要依赖关着的实验项"
    task = asyncio.create_task(module(app, ctx(app, "打开群聊"), "groups", True))
    row = (await pending(app))[0]
    assert {x["id"] for x in app.sentinel.view(row)["card"]["also"]} == set(deps)
    app.sentinel.decide(row["approval_id"], "allow_once")
    r = await task
    assert all(app.modules.enabled(d) for d in deps + ["groups"])
    pid = r["embed_token"][9:-2]
    assert {x["id"] for x in app.presentations.get(pid)["data"]["also"]} == set(deps)
    await Rpc(app, background=lambda c: None).call("modules.undo", {"presentation_id": pid}, Conn())
    assert not any(app.modules.enabled(d) for d in deps + ["groups"])


@pytest.mark.parametrize("mid", ["ingest", "proactive"])
async def test_turning_off_data_or_proactive_asks(app, mid):
    assert app.modules.enabled(mid)
    task = asyncio.create_task(module(app, ctx(app), mid, False))
    row = (await pending(app))[0]
    card = app.sentinel.view(row)["card"]
    assert card["kind"] == "module" and card["on"] is False and card["id"] == mid
    app.sentinel.decide(row["approval_id"], "allow_once")
    r = await task
    assert not app.modules.enabled(mid) and r["embed_token"]


async def test_only_user_turns_and_app_lock(app):
    hidden = ctx(app, turn={"hidden_input": True})
    assert "用户的对话里" in (await module(app, hidden, "feed", False))["error"]
    bg = ToolContext("main", origin="schedule", audience="worker", turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "用户的对话里" in (await module(app, bg, "feed", False))["error"]
    assert app.modules.enabled("feed") and no_card(app)
    app.modules.set("app_lock", True)
    r = await module(app, ctx(app, "把应用锁关了"), "app_lock", False)
    assert "上了锁的那台设备" in r["error"] and app.modules.enabled("app_lock") and no_card(app)
    same = await module(app, ctx(app), "feed", True)  # 本来就开着：不改、不挂卡
    assert same["changed"] == [] and "embed_token" not in same


async def test_undo_guards(app):
    r = Rpc(app, background=lambda c: None)
    p = app.presentations.create("generic_list", {"items": []}, "main")
    with pytest.raises(RpcError) as e:
        await r.call("modules.undo", {"presentation_id": p["presentation_id"]}, Conn())
    assert e.value.code == "bad_request"
    with pytest.raises(RpcError) as e:
        await r.call("modules.undo", {"presentation_id": "wgt_000000000000"}, Conn())
    assert e.value.code == "not_found"
    with pytest.raises(RpcError) as e:
        await r.call("modules.undo", {"presentation_id": p["presentation_id"]}, Conn("macos", "vnc-viewer"))
    assert e.value.code == "forbidden"


async def test_clicking_the_card_wakes_the_waiting_switch_and_leaves_the_card_pending(app):
    task = asyncio.create_task(module(app, ctx(app, "打开工作流"), "workflows", True))
    row = (await pending(app))[0]
    app.sentinel.user_spoke("main")  # 点卡 = 一条用户消息（M65）：等卡的这一步马上返回
    r = await asyncio.wait_for(task, 3)
    assert r["changed"] == [] and r["decision"] == "user_spoke" and "没有同意" not in r["note"] and "不要再问" not in r["note"]
    assert not app.modules.enabled("workflows")
    assert app.db.one("SELECT status FROM approvals WHERE approval_id=?", (row["approval_id"],))["status"] == "pending"
    app.sentinel.decide(row["approval_id"], "deny")
    assert not app.modules.enabled("workflows")
