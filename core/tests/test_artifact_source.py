# 产物记得出处（T-146）：登记时记下来自哪段对话或哪个目标（目标每一圈的内部会话之后会被清掉，出处还在）；
# artifacts.list / artifacts.get 带 session_id 和 source，来源删了 gone=true；goals.get 带「做出的文件」；
# 目标进展消息带上这一段新做出的文件卡。
# 跑：uv run pytest tests/test_artifact_source.py
import json

from pam.store.db import now
from pam.entry.rpc import Rpc


def rpc(app):
    return Rpc(app, background=lambda c: None)


def goal_round_session(app, gid):
    return app.session_store.new_session("task", title="一圈", parent_id=gid, context={"goal_id": gid, "loop_run": "r1"})


async def test_chat_artifact_points_back_to_its_conversation(app):
    sid = app.session_store.new_session("side", title="周末计划")
    sub = app.session_store.new_session("subagent", parent_id=sid)
    a = app.artifacts.create("清单", "- 牛奶", "markdown", session_id=sub)["artifact_id"]
    r = rpc(app)
    got = await r.call("artifacts.get", {"artifact_id": a}, None)
    assert got["session_id"] == sub
    assert got["source"] == {"kind": "session", "session_id": sid, "session_kind": "side", "title": "周末计划", "gone": False}
    row = next(x for x in (await r.call("artifacts.list", {}, None))["artifacts"] if x["artifact_id"] == a)
    assert row["source"]["session_id"] == sid and row["session_id"] == sub
    app.session_store.delete_session(sid)
    assert (await r.call("artifacts.get", {"artifact_id": a}, None))["source"] == {"kind": "session", "session_id": sid, "session_kind": None, "title": None, "gone": True}


async def test_goal_round_artifact_keeps_goal_after_session_pruned(app):
    g = app.goals.create("整理报税材料")
    sid = goal_round_session(app, g["goal_id"])
    a = app.artifacts.create("材料清单", "# 清单", "markdown", session_id=sid)["artifact_id"]
    other = app.artifacts.create("无关", "x", "markdown", session_id="main")["artifact_id"]
    app.session_store.delete_session(sid)  # 每圈的内部会话只留最近 20 个
    r = rpc(app)
    got = await r.call("artifacts.get", {"artifact_id": a}, None)
    assert got["source"] == {"kind": "goal", "goal_id": g["goal_id"], "title": "整理报税材料", "gone": False}
    made = (await r.call("goals.get", {"goal_id": g["goal_id"]}, None))["goals"][0]["artifacts"]
    assert [x["artifact_id"] for x in made] == [a] and made[0]["title"] == "材料清单" and "file" in made[0]
    assert other not in [x["artifact_id"] for x in made]
    app.goals.delete(g["goal_id"])
    assert (await r.call("artifacts.get", {"artifact_id": a}, None))["source"] == {"kind": "goal", "goal_id": g["goal_id"], "title": None, "gone": True}


async def test_old_rows_without_meta_find_source_now(app):
    g = app.goals.create("学西班牙语")
    sid = goal_round_session(app, g["goal_id"])
    a = app.artifacts.create("单词表", "hola", "markdown", session_id=sid)["artifact_id"]
    with app.db.write() as c:
        c.execute("UPDATE artifacts SET meta=NULL WHERE artifact_id=?", (a,))
    got = await rpc(app).call("artifacts.get", {"artifact_id": a}, None)
    assert got["source"]["kind"] == "goal" and got["source"]["goal_id"] == g["goal_id"]
    made = (await rpc(app).call("goals.get", {"goal_id": g["goal_id"]}, None))["goals"][0]["artifacts"]
    assert [x["artifact_id"] for x in made] == [a]


async def test_no_session_means_no_source(app):
    a = app.artifacts.create("随手记", "x", "markdown")["artifact_id"]
    assert (await rpc(app).call("artifacts.get", {"artifact_id": a}, None))["source"] is None


def test_loop_progress_message_carries_new_file_cards(app, monkeypatch):
    import pam.initiative.proactive_settings as ps

    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    g = app.goals.create("盯快递到签收")
    app.loops.start(g["goal_id"], every="interval@1h", done_when="签收")
    g = app.db.one("SELECT * FROM goals WHERE goal_id=?", (g["goal_id"],))
    sid = goal_round_session(app, g["goal_id"])
    a = app.artifacts.create("物流截图说明", "到上海了", "markdown", session_id=sid)["artifact_id"]
    t = now()

    def cards_of_last():
        m = app.db.one("SELECT message_id FROM messages WHERE meta LIKE '%goal_loop%' ORDER BY created_at DESC, rowid DESC LIMIT 1")
        rows = app.db.all("SELECT data FROM presentations WHERE message_id=? AND kind='file'", (m["message_id"],))
        return [json.loads(r["data"])["artifact_id"] for r in rows]

    assert app.loops._deliver(g, "到上海了，明天派送", t)
    assert cards_of_last() == [a]
    assert app.loops._deliver(g, "还在派送中", t + 1801)
    assert cards_of_last() == []  # 上一句之后没做新文件：不重复带
