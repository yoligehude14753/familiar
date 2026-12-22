# S1 产品功能工具（契约 T37–T39）：goal / tracking / feed / idea 的 action、受众、懒加载、旧名别名。
# 跑：cd core && uv run pytest tests/test_s1_product.py
# 依赖 conftest 的 app / fake_llm 夹具；feed.regenerate 不等生成结果（后台跑）。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.base import design
from pam.store.db import dumps, new_id, now
from pam.base.tool_api import ToolContext


def call(app, name, ctx=None, **a):
    t = app.tools.get(name, a)
    assert t is not None, name
    return t.handler(app, ctx or ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


@pytest.mark.cfg(modules={"feed": True})  # 测动态本身：feed 11-05 起默认关，这里显式打开
async def test_groups_lazy_with_summary(app):
    app.modules.set("ideas", True)  # 11-05 起点子默认关，这里测点子本身
    for g, acts in {"goal": {"create", "get", "list", "search", "update", "set_status", "add_update", "dismiss_lead", "loop_start", "loop_state", "loop_save", "loop_wake",
                             "loop_finish", "loop_tell", "loop_list", "loop_pause", "loop_resume", "loop_renew", "loop_stop"},
                    "tracking": {"create", "get", "list", "search", "update", "set_status", "add_entry"},
                    "feed": {"get_brief", "update_brief", "reset_brief", "regenerate", "status", "search", "list", "get", "create", "update", "delete", "reorder"},
                    "idea": {"list", "get", "search", "present", "finish", "share", "list_starters"}}.items():
        t = app.tools.resolve(g)[0]
        assert t is not None and set(t.actions) == acts and not t.resident and t.summary
    assert app.tools.get("idea.finish").silent and app.tools.get("idea.finish").ends_turn_with_text
    assert app.tools.resolve("idea")[0].actions["finish"].resident
    assert "worker" not in app.tools.get("goal.create").audiences and "subagent" not in app.tools.get("goal.update").audiences
    assert app.tools.get("feed.update_brief").audiences == frozenset({"chat", "side"})


async def test_goal_actions(app):
    g = await call(app, "goal.create", title="学日语", summary="每天一小时")
    gid = g["goal_id"]
    assert app.goals.get(gid)["source"] == "user_goal" and g["goal_file"]
    await call(app, "goal.add_update", goal_id=gid, title="背完五十音")
    hit = await call(app, "goal.search", query="五十音")
    assert [x["goal_id"] for x in hit["goals"]] == [gid]
    assert (await call(app, "goal.set_status", goal_id=gid, status="archived"))["error"]
    assert (await call(app, "goal.set_status", goal_id=gid, status="completed"))["status"] == "completed"
    assert (await call(app, "goal.list"))["goals"] == []
    assert (await call(app, "goal.list", status="completed"))["goals"][0]["goal_id"] == gid
    # 旧名照常执行
    old = await call(app, "goal.get", goal_id=gid)
    assert old["title"] == "学日语" and old["updates"][0]["title"] == "背完五十音"
    # worker 只动所属目标
    w = ToolContext(session_id="main", audience="worker", goal_id=gid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "error" in await call(app, "goal.update", w, title="改名")
    assert (await call(app, "goal.update", w, momentum="快了"))["momentum"] == "快了"


async def test_tracking_policy_and_scope(app):
    assert "error" in await call(app, "tracking.create", title="快递")
    pol = design.design_dir() / "policies"
    pol.mkdir(parents=True, exist_ok=True)
    (pol / "goals.toml").write_text("[tracking]\nenabled = true\n", encoding="utf-8")
    t = await call(app, "tracking.create", title="顺丰快递", summary="周五前到")
    tid = t["goal_id"]
    assert app.goals.get(tid)["source"] == "assistant_tracking"
    await call(app, "tracking.add_entry", goal_id=tid, title="已到转运中心")
    assert [x["goal_id"] for x in (await call(app, "tracking.search", query="转运"))["goals"]] == [tid]
    assert "error" in await call(app, "goal.get", goal_id=tid)  # 追踪项不走 goal
    assert (await call(app, "tracking.set_status", goal_id=tid, status="retired"))["status"] == "retired"
    assert (await call(app, "goal.list"))["goals"] == []


def _edition(app, n=3):
    p = app.feed.ensure_default_prompt()
    eid, t = new_id("ed"), now()
    day = __import__("datetime").datetime.now(app.tasks.tz).strftime("%Y-%m-%d")
    ids = [new_id("unit") for _ in range(n)]
    with app.db.write() as c:
        c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,title,trigger,generated_at) VALUES(?,?,?,?,?,?,?)", (eid, p["prompt_id"], "morning", day, "早", "test", t))
        for i, uid in enumerate(ids):
            c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,title,body_md,sources,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (uid, eid, p["prompt_id"], i, f"帖子{i} 半马报名" if i == 1 else f"帖子{i}", "正文", dumps([]), t))
    return eid, ids


@pytest.mark.cfg(modules={"feed": True})  # 测动态本身：feed 11-05 起默认关，这里显式打开
async def test_feed_actions(app):
    assert (await call(app, "feed.update_brief", prompt="只要 AI 新闻"))["prompt"] == "只要 AI 新闻"
    assert (await call(app, "feed.reset_brief"))["prompt"] != "只要 AI 新闻"
    eid, ids = _edition(app)
    st = await call(app, "feed.status")
    assert st["today_editions"] == 1 and st["generating"] is False
    assert [u["unit_id"] for u in (await call(app, "feed.search", query="半马"))["units"]] == [ids[1]]
    assert len((await call(app, "feed.list"))["units"]) == 3
    assert (await call(app, "feed.get", unit_id=ids[0]))["body_md"] == "正文"
    new = await call(app, "feed.create", title="手工加的", body_md="一条")
    assert new["edition_id"] == eid and new["origin"] == "manual"
    assert "error" in await call(app, "feed.create", title="坏链接", body_md="x", sources=[{"title": "x", "url": "https://nowhere.example/a"}])
    assert (await call(app, "feed.update", unit_id=new["unit_id"], title="改过的"))["title"] == "改过的"
    assert "error" in await call(app, "feed.update", unit_id=new["unit_id"], act_by="明天")
    order = (await call(app, "feed.reorder", unit_ids=[ids[2], new["unit_id"]]))["units"]
    assert [u["unit_id"] for u in order] == [ids[2], new["unit_id"], ids[0], ids[1]]
    assert [u["unit_id"] for u in app.feed.show(days=1)[0]["units"]] == [ids[2], new["unit_id"], ids[0], ids[1]]
    await call(app, "feed.delete", unit_id=ids[0])
    assert len((await call(app, "feed.list"))["units"]) == 3
    assert (await call(app, "feed.get_brief"))["prompts"]  # 旧名


def _idea(app, title, lane="exploit", feas=0.8):
    iid = new_id("idea")
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,summary,dedup_key,expires_at,lane,domain,feasibility,composite,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (iid, title, "依据", iid, now() + 3600, lane, "career", feas, 0.5, now()))
    return iid


async def test_idea_actions(app):
    app.modules.set("ideas", True)  # 11-05 起点子默认关，这里测点子本身
    s = await call(app, "idea.list_starters")
    assert s["source"] == "capabilities" and s["starters"]
    a = _idea(app, "整理简历", "stretch")
    b = _idea(app, "盯着半马报名截止", "exploit")
    assert (await call(app, "idea.list_starters"))["starters"][0]["idea_id"] == b
    assert [i["idea_id"] for i in (await call(app, "idea.search", query="半马"))["ideas"]] == [b]
    assert (await call(app, "idea.get", idea_id=a))["title"] == "整理简历"
    sh = await call(app, "idea.share", idea_id=b)
    assert "半马" in sh["text"] and sh["path"] == f"/#/ideas?i={b}"
    assert (await call(app, "idea.present", idea_id=a))["embed_token"].startswith("[[widget:")
    assert "error" in await call(app, "idea.get", idea_id="idea_nope")
    # finish：只在 idea 会话下发；组没加载也常驻
    sid = app.ideas.open_session(a)
    app.ideas._set(a, session_id=sid)
    ctx = ToolContext(session_id=sid, audience="side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    names = {s["function"]["name"] for s in app.tools.openai_schemas(audience="side", app=app, ctx=ctx, lazy=True)}
    assert "idea" in names
    main = ToolContext(session_id="main", audience="side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "idea" not in {s["function"]["name"] for s in app.tools.openai_schemas(audience="side", app=app, ctx=main, lazy=True)}
    assert (await call(app, "idea.finish", ctx, outcome="completed")) == {"ok": True}
    assert app.ideas.get(a)["build_status"] == "complete"
