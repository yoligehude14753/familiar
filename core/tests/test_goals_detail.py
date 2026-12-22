# 目标详情（pam-muse-ref/specs/goals-detail.md §4）：goals.get 字段、goals.update 改名同步线程/改挂校验、
# goals.delete 级联、goals.suggestions.decide、goal_prompt。
from __future__ import annotations

from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）


async def test_goals_detail_rpc(client, app, fake_llm):  # noqa: F811
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])

    async def call(m, p=None):
        r = await w.req(m, p, timeout=10)
        assert r["ok"], (m, r.get("error"))
        return r["result"]

    # goals.get：description、session_id、sub_goals、update_id、task_ids 不含心跳
    g = app.goals.create("学日语", "每天一小时", "先背五十音")
    job = app.tasks.create("背词", "提醒背词", "daily@09:00", goal_id=g["goal_id"])
    hb = app.tasks.create("心跳", "看看", "daily@10:00", is_heartbeat=True)
    with app.db.write() as c:
        c.execute("UPDATE tasks SET goal_id=? WHERE job_id=?", (g["goal_id"], hb["job_id"]))
    d = (await call("goals.get", {"goal_id": g["goal_id"]}))["goals"][0]
    assert d["description"] == "先背五十音" and d["session_id"] == app.goals.get(g["goal_id"])["thread_session_id"]
    assert d["task_ids"] == [job["job_id"]] and d["sub_goals"] == [] and d["parent_goal_id"] is None
    assert d["updates"][0]["update_id"].startswith("gu") and d["updates"][0]["title"] == "创建了目标"
    r = await w.req("goals.get", {"goal_id": "goal_nope"})
    assert r["error"]["code"] == "not_found" and "goal_" not in r["error"]["message"]

    # goal_prompt 建子目标（不受模型工具层数上限）；sub_goals 含已完成
    sub = (await call("goal_prompt", {"prompt": "  背五十音 ", "parent_goal_id": g["goal_id"]}))["goals"][0]
    assert sub["title"] == "背五十音" and sub["parent_goal_id"] == g["goal_id"] and sub["source"] == "user_goal"
    subsub = (await call("goal_prompt", {"prompt": "平假名", "parent_goal_id": sub["goal_id"]}))["goals"][0]
    await call("goals.update", {"goal_id": sub["goal_id"], "status": "completed"})
    d = (await call("goals.get", {"goal_id": g["goal_id"]}))["goals"][0]
    assert [(s["goal_id"], s["status"], s["sub_goal_count"]) for s in d["sub_goals"]] == [(sub["goal_id"], "completed", 1)]
    assert (await w.req("goal_prompt", {"prompt": " "}))["error"]["code"] == "bad_request"

    # 改名：线程标题同步
    await call("goals.update", {"goal_id": g["goal_id"], "title": "学好日语"})
    assert app.db.one("SELECT title FROM sessions WHERE session_id=?", (d["session_id"],))["title"] == "学好日语"

    # 改挂：成环被拒；移出父目标 = 变根
    for bad in (g["goal_id"], subsub["goal_id"]):
        r = await w.req("goals.update", {"goal_id": g["goal_id"], "parent_goal_id": bad})
        assert r["error"]["code"] == "bad_request"
    other = app.goals.create("跑步")
    await call("goals.update", {"goal_id": other["goal_id"], "parent_goal_id": subsub["goal_id"]})  # 用户改挂不限层数
    moved = (await call("goals.update", {"goal_id": other["goal_id"], "parent_goal_id": None}))["goals"][0]
    assert moved["parent_goal_id"] is None

    # status=all 含已完成（客户端据此排除已完成子目标下的子孙）；非法改挂时其他字段也不生效
    ids = {x["goal_id"] for x in (await call("goals.list", {"status": "all"}))["goals"]}
    assert {sub["goal_id"], subsub["goal_id"]} <= ids
    r = await w.req("goals.update", {"goal_id": g["goal_id"], "title": "不该生效", "parent_goal_id": subsub["goal_id"]})
    assert r["error"]["code"] == "bad_request" and app.goals.get(g["goal_id"])["title"] == "学好日语"

    # goals.list / goals.get 只读：线程缺失时不补建，session_id 为 null；启动时补建
    with app.db.write() as c:
        c.execute("UPDATE goals SET thread_session_id=NULL WHERE goal_id=?", (other["goal_id"],))
    row = next(x for x in (await call("goals.list", {}))["goals"] if x["goal_id"] == other["goal_id"])
    assert row["session_id"] is None and app.goals.get(other["goal_id"])["thread_session_id"] is None
    assert (await call("goals.get", {"goal_id": other["goal_id"]}))["goals"][0]["session_id"] is None
    app.goals.ensure_threads()
    assert (await call("goals.get", {"goal_id": other["goal_id"]}))["goals"][0]["session_id"]

    # 建议：dismiss 同步点子；accept 走点子执行并回会话；重复决定原样返回
    with app.db.write() as c:
        for k in ("idea_a", "idea_b"):
            c.execute("INSERT INTO ideas(idea_id,title,summary,rationale,action,composite,dedup_key,expires_at,status,created_at)"
                      " VALUES(?,?,'s','r','a',0.5,?,9e12,'active',1)", (k, "T" + k, k))
    sa = {"suggestion_id": app.goals.add_suggestion(g["goal_id"], "idea_a")}
    sb = {"suggestion_id": app.goals.add_suggestion(g["goal_id"], "idea_b")}
    d = (await call("goals.get", {"goal_id": g["goal_id"]}))["goals"][0]
    assert {s["idea"]["status"] for s in d["suggestions"]} == {"active"}
    out = await call("goals.suggestions.decide", {"suggestion_id": sb["suggestion_id"], "decision": "dismiss"})
    assert out["suggestion"]["state"] == "dismissed" and "chat" not in out
    assert app.db.one("SELECT status FROM ideas WHERE idea_id='idea_b'")["status"] == "dismissed"
    fake_llm.push("做好了")
    out = await call("goals.suggestions.decide", {"suggestion_id": sa["suggestion_id"], "decision": "accept"})
    sid = out["chat"]["session_id"]
    assert out["suggestion"]["state"] == "accepted" and sid
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == sid)
    again = await call("goals.suggestions.decide", {"suggestion_id": sa["suggestion_id"], "decision": "accept"})
    assert again["chat"]["session_id"] == sid
    assert (await w.req("goals.suggestions.decide", {"suggestion_id": sa["suggestion_id"], "decision": "x"}))["error"]["code"] == "bad_request"

    # 删除：子目标上移、任务解绑、线程删除、历史删除
    await call("goals.delete", {"goal_id": sub["goal_id"]})
    assert app.goals.get(subsub["goal_id"])["parent_id"] == g["goal_id"]
    thread = d["session_id"]
    await call("goals.delete", {"goal_id": g["goal_id"]})
    assert app.goals.get(subsub["goal_id"])["parent_id"] is None
    assert app.db.one("SELECT goal_id FROM tasks WHERE job_id=?", (job["job_id"],))["goal_id"] is None
    assert app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (thread,)) is None
    assert app.db.one("SELECT COUNT(*) AS n FROM goal_updates WHERE goal_id=?", (g["goal_id"],))["n"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM goal_suggestions WHERE goal_id=?", (g["goal_id"],))["n"] == 0
    assert (await w.req("goals.delete", {"goal_id": g["goal_id"]}))["error"]["code"] == "not_found"

    # status 收规格 §4 全部四个值，其他值 bad_request
    p = app.goals.create("暂停的事", "")
    assert (await call("goals.update", {"goal_id": p["goal_id"], "status": "paused"}))["goals"][0]["status"] == "paused"
    assert (await w.req("goals.update", {"goal_id": p["goal_id"], "status": "done"}))["error"]["code"] == "bad_request"
