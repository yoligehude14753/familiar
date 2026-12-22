# Familiar v2 复核修复 Worker A6：把「一行坏 JSON 把整轮打成 llm_error」的剩余站点收口到 jsonx（base/jsonx.py）。
# 覆盖的站点（改前全是对可能被截断的列做裸 json_extract / json.loads）：
#   chat/soul.py（events.payload、messages.meta）· chat/presentations.py（presentations.data/state，7 处）
#   store/events.py（events.payload：register_stream / since / drop / forget）· store/stream_v2.py（events.payload）
#   initiative/proactive_exits.py（e.payload）· initiative/proactive_triggers.py（data/_j）
#   turn/turn_recovery.py（payload、tool_calls、todos.items、messages.meta）· works/builders.py（presentations.data/state）
#   works/artifacts.py（artifacts.meta）· tasking/loops.py（artifacts.meta、kv.value）· mem/memory_source.py（messages.meta）
#   mem/last_step.py（goals.loop_state）· turn/turn_queue.py（排队行 meta、messages.meta）
# 每个站点两条断言：① 半截 JSON 的行不抛、按缺省语义（读不到 = 没有这个键）处理；② 同一入口在合法 JSON 上的输出与改前逐字一致。
# 跑：cd core && uv run pytest -q tests/test_json_sweep.py
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from pam.base import jsonx
from pam.chat import soul
from pam.initiative import proactive_triggers
from pam.mem import last_step, memory_source
from pam.store.db import now
from pam.store.events import DELTA_MESSAGE_START, DELTA_MESSAGE_DONE, DELTA_TURN_DONE
from pam.store.stream_v2 import StreamRegistry
from pam.works.builders import refresh_cards

# 真片段口径同 test_json_robustness：world 种子按字数 cap 砍出来的半个对象
TRUNC_META = '{"model": "qwen3.8-flash-next-gyro-gyro-s", "origin": "ch'
TRUNC_PAYLOAD = '{"session_id": "main", "message_id": "msg_x", "gener'
TRUNC_DATA = '{"goal_id": "goal_1", "artifact_id": "art_1", "title": "显卡'
TRUNC_STATE = '{"lastOpenedAt": 17'
TRUNC_ITEMS = '[{"text": "看显卡", "status": "pend'
TRUNC_LOOP_STATE = '{"last_step": {"held": true, "at": 17'
TRUNC_VALUE = '{"at": 17.5, "text": "上次说到'


# ---------- 夹具小工具 ----------

def put_msg(app, mid, role, content, meta="{}", tool_calls=None, created_at=None, session_id="main"):
    """照 messages 表插一行（同 test_json_robustness 的写法）。"""
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,tool_calls,tool_call_id,name,meta,created_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?)", (mid, session_id, role, content, tool_calls, None, None, meta,
                                                 created_at if created_at is not None else now()))
    return mid


def put_input(app, mid, text, meta="{}", status="queued", created_at=None, session_id="main"):
    with app.db.write() as c:
        c.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,status,created_at,run,was_queued,sort_order)"
                  " VALUES(?,?,?,?,?,?,'{}',1,?)", (mid, session_id, text, meta, status,
                                                    created_at if created_at is not None else now(), created_at))
    return mid


def put_goal(app, gid, *, loop, loop_state, loop_reason=None):
    with app.db.write() as c:
        c.execute("INSERT INTO goals(goal_id,title,summary,description,momentum,momentum_status,source,status,acceptance_rules,"
                  "position,created_at,updated_at,loop,loop_reason,loop_state) VALUES(?,?,'','','','','',  'active','',0,?,?,?,?,?)",
                  (gid, gid, now(), now(), loop, loop_reason, loop_state))
    return gid


def truncate(app, table, col, where, value, args=()):
    with app.db.write() as c:
        c.execute(f"UPDATE {table} SET {col}=? WHERE {where}", (value, *args))


# ---------- chat/soul.py ----------

def test_soul_stats_survives_truncated_meta(app):
    """soul stats（pam soul stats）逐条读 assistant 的 meta：半截 meta 的行按「没写 meta」跳过，不抛；合法的照原口径数。"""
    t = time.time()
    put_msg(app, "m1", "assistant", "好", json.dumps({"origin": "chat", "soul": "happy"}, ensure_ascii=False), created_at=t)
    put_msg(app, "m2", "assistant", "半截 meta", TRUNC_META, created_at=t + 1)
    put_msg(app, "m3", "assistant", "行", json.dumps({"origin": "chat", "soul": "idle"}, ensure_ascii=False), created_at=t + 2)
    put_msg(app, "m4", "assistant", "不是 chat 来源", json.dumps({"origin": "proactive"}, ensure_ascii=False), created_at=t + 3)
    assert soul.stats(app, days=7) == {"days": 7, "replies": 2, "tagged": 2, "tag_rate": 1.0,
                                       "by_mood": {"happy": 1, "idle": 1}, "shown": {"happy": 1}}


def test_soul_foreign_activity_survives_truncated_payload(app):
    """别的进程跑主聊天回合：按 seq 增量查 delta.* 的 payload.session_id。半截 payload 的行读成 NULL（不是这个会话），不抛。"""
    s = app.soul
    sid = app.session_store.main_session_id()
    s.last_activity = 0.0
    s._own = set()
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_f1", "role": "assistant"})
    truncate(app, "events", "payload", "type=?", TRUNC_PAYLOAD, (DELTA_MESSAGE_START,))
    s._own = set()  # 当成「别的进程写的」：本进程自己的 seq 在 _own 里不算
    s._foreign_activity()
    assert s.last_activity == 0.0  # 读坏 = 没有这个键：不算「主聊天有动静」
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_f2", "role": "assistant"})
    s._own = set()
    s._foreign_activity()
    assert s.last_activity > 0.0  # 合法的照旧算


# ---------- chat/presentations.py ----------

def _card(app, kind, data, sid="main", message_id=None):
    made = app.presentations.create(kind, data, sid, message_id=message_id)
    return made["presentation_id"]


def test_presentations_briefings_survives_truncated_data(app):
    """简报列表：SQL 用 data.goal_id 过滤、回来 json.loads(data/state)。半截的行按「这个目标没有简报」跳过，合法的照原样返回。"""
    good = _card(app, "letter", {"goal_id": "goal_1", "artifact_id": "art_ok", "title": "显卡简报"})
    bad = _card(app, "letter", {"goal_id": "goal_1", "artifact_id": "art_bad", "title": "坏简报"})
    other = _card(app, "letter", {"goal_id": "goal_2", "artifact_id": "art_other", "title": "别的目标"})
    made = app.db.one("SELECT created_at FROM presentations WHERE presentation_id=?", (good,))["created_at"]
    truncate(app, "presentations", "data", "presentation_id=?", TRUNC_DATA, (bad,))
    truncate(app, "presentations", "state", "presentation_id=?", TRUNC_STATE, (bad,))
    assert app.presentations.briefings("goal_1") == [
        {"presentation_id": good, "artifact_id": "art_ok", "title": "显卡简报", "created_at": int(made * 1000), "last_opened_at": None}]
    assert [x["presentation_id"] for x in app.presentations.briefings("goal_2")] == [other]


def test_presentations_read_paths_survive_truncated_data(app):
    """get / for_message / quote_target / _attach_event 都直接 json.loads(data, state)：半截的行给空对象，不抛。"""
    mid = put_msg(app, "msg_c1", "assistant", "卡来了")
    pid = _card(app, "file", {"artifact_id": "art_1", "title": "显卡对比"}, message_id=mid)
    good = app.presentations.get(pid)
    assert good["data"] == {"artifact_id": "art_1", "title": "显卡对比"} and good["state"] == {}
    assert [x["presentation_id"] for x in app.presentations.for_message(mid)] == [pid]
    assert app.presentations.quote_target(pid, "main")["data"] == {"artifact_id": "art_1", "title": "显卡对比"}
    truncate(app, "presentations", "data", "presentation_id=?", TRUNC_DATA, (pid,))
    truncate(app, "presentations", "state", "presentation_id=?", TRUNC_STATE, (pid,))
    broken = app.presentations.get(pid)
    assert broken["data"] == {} and broken["state"] == {}
    assert app.presentations.for_message(mid)[0]["data"] == {}
    assert app.presentations.quote_target(pid, "main")["data"] == {}
    row = app.db.one("SELECT * FROM presentations WHERE presentation_id=?", (pid,))
    ev = app.presentations._attach_event(row, "main", mid)
    assert ev["data"] == {} and ev["state"] == {}


def test_presentations_refresh_idea_survives_truncated_data(app):
    """点子卡刷新：SQL 按 data.idea_id 找行。半截 data 的行读不出 idea_id，就不算这张点子卡（不抛、不发 delta）。"""
    mid = put_msg(app, "msg_i1", "assistant", "点子卡")
    pid = _card(app, "idea", {"idea_id": "idea_9", "title": "做个显卡比价"}, message_id=mid)
    q = []

    def grab(ev):
        q.append(ev)

    app.bus.observe(lambda ev: grab(ev) if ev.get("event") == "delta.presentation" else None)
    app.presentations.refresh_idea("idea_9")  # 合法：照旧推一次（点子在 app.ideas 里没有 → expired）
    assert len(q) == 1 and q[0]["payload"]["data"]["status"] == "expired" and q[0]["payload"]["data"]["title"] == "做个显卡比价"
    truncate(app, "presentations", "data", "presentation_id=?", TRUNC_DATA, (pid,))
    app.presentations.refresh_idea("idea_9")  # 半截：找不到这张卡，安静跳过
    assert len(q) == 1


# ---------- store/events.py ----------

def test_events_since_survives_truncated_payload(app):
    """跨进程续推（events.since / bus.follow）：一条半截 payload 不该把整批续推打断。"""
    base = app.bus.last_seq()  # 起 App 时已经有一批事件，只看这次插的两条
    app.bus.emit("feed.updated", {"k": 1})
    truncate(app, "events", "payload", "type=?", TRUNC_PAYLOAD, ("feed.updated",))
    app.bus.emit("feed.updated", {"k": 2})
    out = app.bus.since(base)
    assert [e["payload"] for e in out] == [{}, {"k": 2}]
    assert [e["event"] for e in out] == ["feed.updated", "feed.updated"]
    assert all(e["ts_ms"] > 0 for e in out)


def test_events_drop_survives_truncated_payload(app):
    """events.drop 按 payload 里的 json 路径删（payload 路径是绑定参数）：半截的行不参与匹配，不抛；合法的照旧删掉。"""
    app.bus.emit("message.reaction", {"session_id": "main", "message_id": "msg_d1"})
    truncate(app, "events", "payload", "type=?", TRUNC_PAYLOAD, ("message.reaction",))
    app.bus.emit("message.reaction", {"session_id": "main", "message_id": "msg_d1"})
    assert app.bus.drop(types=("message.reaction",), json_paths=("$.message_id",), json_value="msg_d1") == 1
    left = app.db.all("SELECT payload FROM events WHERE type='message.reaction'")
    assert [r["payload"] for r in left] == [TRUNC_PAYLOAD]  # 读坏的那行还在（它不匹配任何 message_id）


def test_events_forget_survives_truncated_payload(app):
    """遗忘钩子删 / 改 events 里带某条消息的 delta：半截 payload 的行既不匹配也不抛，合法的照旧改成 missing。"""
    from pam.store.events import forget

    class _FakeDb:
        def __init__(self, db):
            self.db = db

        def has(self, t):
            return True

        def cols(self, t):
            return [r["name"] for r in self.db.all(f"PRAGMA table_info({t})")]

        def write(self):
            return self.db.write()

    class _FakeScope:
        content = False
        sessions = ()
        messages = ("msg_m1",)
        request_session = None

        def __init__(self, fdb):
            self.fdb = fdb

        def conn(self, app, cx):
            return self.fdb

    app.bus.emit(DELTA_MESSAGE_DONE, {"session_id": "main", "message_id": "msg_m1"})  # 被删的那条
    half = app.bus.emit(DELTA_MESSAGE_DONE, {"session_id": "main", "message_id": "msg_half"})  # 读坏的那条
    truncate(app, "events", "payload", "seq=?", TRUNC_PAYLOAD, (half["seq"],))
    app.bus.emit(DELTA_MESSAGE_DONE, {"session_id": "main", "message_id": "msg_other", "reply_to": {"message_id": "msg_m1"}})  # 引用它的那条
    out = forget(app, _FakeScope(_FakeDb(app.db)))
    assert out == {"events": 1}
    left = [r["payload"] for r in app.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (DELTA_MESSAGE_DONE,))]
    assert left[0] == TRUNC_PAYLOAD  # 读坏的行原样留着（不抛就够了：它本来就没有可对上的 message_id）
    assert json.loads(left[1])["reply_to"] == {"message_id": "msg_m1", "role": None, "excerpt": "", "missing": True, "deleted": True}


def test_register_stream_survives_truncated_start(app):
    """单 owner 传输接上自己的开始事件（events.register_stream）：半截 payload 当「开始事件已经不可用」，收流 + ValueError，
    而不是把 json.JSONDecodeError 抛给传输层。"""
    from pam.store.events import _StreamStart

    class _Stream:
        def __init__(self, identity):
            self.identity = identity
            self.closed: list[str] = []

        def close(self, why):
            self.closed.append(why)

    payload = {"session_id": "main", "message_id": "msg_r1", "role": "assistant", "turn_id": "turn_r1", "generation": "gen_r1"}
    start = app.bus.emit(DELTA_MESSAGE_START, dict(payload))
    assert isinstance(start, _StreamStart) and start["seq"]
    truncate(app, "events", "payload", "seq=?", TRUNC_PAYLOAD, (start["seq"],))
    bad = _Stream({"session_id": "main", "message_id": "msg_r1", "turn_id": "turn_r1", "generation": "gen_r1"})
    with pytest.raises(ValueError, match="no longer available"):
        app.bus.register_stream(start, bad)
    assert bad.closed == ["deleted"]

    payload2 = dict(payload, message_id="msg_r2", turn_id="turn_r2", generation="gen_r2")
    start2 = app.bus.emit(DELTA_MESSAGE_START, payload2)  # 合法的：照旧接上
    ok = _Stream({"session_id": "main", "message_id": "msg_r2", "turn_id": "turn_r2", "generation": "gen_r2"})
    app.bus.register_stream(start2, ok)
    assert ok.closed == [] and app.bus._streams["msg_r2"] is ok


# ---------- store/stream_v2.py ----------

def test_stream_snapshot_survives_truncated_payload(app):
    """重连取快照（chat.stream 的 snapshot）：按 payload.message_id 找开始 / 终态事件。半截的行当作没有这条流
    （RpcError not_found，不是 sqlite3.OperationalError: malformed JSON），合法的快照逐字不变。"""
    reg = StreamRegistry(app.bus, app.db, lambda: "ep_1", lambda nid: None)
    class _Conn:
        stream_reader, stream_v2 = True, True
        ws = SimpleNamespace(closed=False)
        who = {"node_id": "n1"}
        token_hash, platform = "", "ios"

    conn = _Conn()
    reg.connections.add(conn)
    p = {"session_id": "main", "message_id": "msg_s1", "request_id": "req_1"}
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": "main", "message_id": "msg_s1", "role": "assistant",
                                       "epoch": "ep_1", "turn_id": "turn_s1", "generation": "gen_s1"})
    app.bus.emit(DELTA_MESSAGE_DONE, {"session_id": "main", "message_id": "msg_s1", "status": "done"})
    snap = reg.snapshot(conn, dict(p))
    assert {k: snap[k] for k in ("epoch", "turn_id", "session_id", "message_id", "generation", "request_id", "state")} == {
        "epoch": "ep_1", "turn_id": "turn_s1", "session_id": "main", "message_id": "msg_s1", "generation": "gen_s1",
        "request_id": "req_1", "state": "done"}
    truncate(app, "events", "payload", "type=?", TRUNC_PAYLOAD, (DELTA_MESSAGE_START,))
    truncate(app, "events", "payload", "type=?", TRUNC_PAYLOAD, (DELTA_MESSAGE_DONE,))
    from pam.base.rpc_base import RpcError

    with pytest.raises(RpcError) as ei:
        reg.snapshot(conn, dict(p))
    assert ei.value.code == "not_found"  # 不是 sqlite3.OperationalError: malformed JSON


# ---------- initiative/proactive_exits.py ----------

def test_pending_cards_survives_truncated_payload(app):
    """主动卡列表（差一步 / 建议）：SQL 排除 payload.test 的行。半截 payload 的行按「没有 test 标记」处理（不抛），
    合法的照旧列出来。"""
    mid = put_msg(app, "msg_p1", "assistant", "出现了一张主动卡")
    pid = _card(app, "proactive_card", {"prompt": "", "options": [{"text": "看看"}]}, message_id=mid)

    def put_exit(iid, payload):
        with app.db.write() as c:
            c.execute("INSERT INTO proactive_exits(item_id,exit,seen,did,button_label,button_action,why,topic,kind,origin,timely,do,"
                      "payload,status,created_at,card_revision,presentation_id,message_id) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,0,'',?,?,?,0,?,?)",
                      (iid, "suggest", "看到", "做了", "看看", "go", "", "t", "material", "", payload, "new", now(), pid, mid))

    put_exit("it_good", json.dumps({"test": False}))
    put_exit("it_bad", TRUNC_PAYLOAD)
    got = [r["item_id"] for r in app.proactive_exits.pending_cards(10)]
    assert "it_good" in got and "it_bad" in got  # 半截的行按「没标 test」留着（这就是原来的缺省语义）


# ---------- initiative/proactive_triggers.py ----------

def test_triggers_j_tolerates_truncated(app):
    """这个文件里的 _j 原来自己写了一遍 json.loads：截断 → 默认值、类型不对 → 默认值（与 jsonx.loads_obj 同一套）。"""
    assert proactive_triggers._j(TRUNC_META, {}) == {}
    assert proactive_triggers._j(json.dumps({"a": 1}), {}) == {"a": 1}
    assert proactive_triggers._j(None, {}) == {}
    assert proactive_triggers._j(json.dumps("文本"), {}) == {}


def test_collect_artifacts_survives_truncated_card_data(app, monkeypatch):
    """新材料扫描：产物已经挂在一张信卡上就跳过（SQL 按 presentations.data.artifact_id 判）。半截 data 的行读不出 artifact_id，
    这张卡不算 → 产物照常算新材料；不抛。"""
    art = app.artifacts.create("显卡对比", "正文", "markdown", session_id="main")
    card = _card(app, "letter", {"artifact_id": art["artifact_id"], "title": "简报"})
    trig = app.proactive
    monkeypatch.setattr(trig, "_cursor", lambda: {"artifacts": 0.0})
    monkeypatch.setattr(trig, "_set_cursor", lambda **k: None)
    got = []
    monkeypatch.setattr(trig, "record", lambda *a, **kw: got.append((a, kw)) or True)
    assert trig._collect_artifacts() == 1
    assert got and got[0][1]["refs"] == [f"artifact:{art['artifact_id']}"]
    truncate(app, "presentations", "data", "presentation_id=?", TRUNC_DATA, (card,))
    monkeypatch.setattr(trig, "record", lambda *a, **kw: got.append((a, kw)) or True)
    assert trig._collect_artifacts() == 1  # 半截 data 的信卡挡不住这条产物（读不到 artifact_id）


# ---------- turn/turn_recovery.py ----------

def test_recover_turns_survives_truncated_payload(app):
    """重启恢复：按 JSON 里的 session_id 分组找没收尾的回合。半截 payload 的行 sid 为 NULL，跳过；合法的照旧补 turn_done。"""
    sid = app.session_store.main_session_id()
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_bad", "role": "assistant"})
    truncate(app, "events", "payload", "type=?", TRUNC_PAYLOAD, (DELTA_MESSAGE_START,))
    assert app.agent.recovery.recover_turns("restart") == []
    app.session_store.add_message(sid, "user", "没回的问题")
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_u", "role": "user", "text": "没回的问题"})
    assert app.agent.recovery.recover_turns("restart") == [sid]
    dones = [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (DELTA_TURN_DONE,))]
    assert any(d["status"] == "interrupted" and d["session_id"] == sid for d in dones)


def test_resume_plan_survives_truncated_tool_calls(app):
    """续跑判断读 messages.tool_calls（也被同一个 cap 砍过）：半截的按「没有待办的调用」算，不抛。"""
    from pam.base import tail as tailshape

    t = now()
    rows = [{"role": "user", "content": "看看这个", "meta": "{}", "created_at": t},
            {"role": "assistant", "content": "", "created_at": t, "meta": "{}",
             "tool_calls": '[{"id": "call_1", "type": "function", "function": {"name": "web.fetch", "arguments": "{\\"url'}]
    # 改前这里在 json.loads(last["tool_calls"]) 上抛 JSONDecodeError（recover_turns 就此挂掉）；现在按「没有待办的调用」往下走
    assert app.agent.recovery._resume_plan(rows, tailshape.ASSISTANT_TOOL_USE) == "late"
    good = [{"role": "user", "content": "看看这个", "meta": "{}", "created_at": t},
            {"role": "assistant", "content": "", "meta": "{}", "created_at": t,
             "tool_calls": json.dumps([{"id": "call_1", "type": "function", "function": {"name": "message.send", "arguments": "{}"}}])}]
    assert app.agent.recovery._resume_plan(good, tailshape.ASSISTANT_TOOL_USE) == "unsure"


def test_open_todo_and_auto_depth_survive_truncated(app):
    """todo 续跑读 todos.items（半截 → 没有未完成项）与最近 50 条输入的 meta（半截 → 不是隐藏输入，计数停在这里）。"""
    sid = "main"
    with app.db.write() as c:
        c.execute("INSERT INTO todos(session_id,items,updated_at) VALUES(?,?,?)", (sid, TRUNC_ITEMS, now()))
    assert app.agent.recovery.open_todo(sid) == []
    items = json.dumps([{"text": "看显卡", "status": "pending"}, {"text": "看完了", "status": "done"}], ensure_ascii=False)
    with app.db.write() as c:
        c.execute("UPDATE todos SET items=? WHERE session_id=?", (items, sid))
    assert app.agent.recovery.open_todo(sid) == [{"text": "看显卡", "status": "pending"}]
    t = time.time()
    put_msg(app, "a1", "user", "自动续跑", json.dumps({"hidden": True, "auto": True}), created_at=t)
    put_msg(app, "a2", "user", "他说的", TRUNC_META, created_at=t + 1)
    assert app.agent.recovery.auto_depth(sid) == 0  # 半截 meta → 不是隐藏输入：就是「他自己说的」，从 0 数


# ---------- works/builders.py ----------

def test_refresh_cards_survives_truncated_data(app):
    """edit 之后把聊天里的文件卡换成新数据：按 presentations.data.artifact_id 找卡。半截 data 的行找不到就不换（不抛），
    合法的照旧换（标题 / 大小进卡）。"""
    art = app.artifacts.create("显卡对比", "正文", "markdown", session_id="main")
    mid = put_msg(app, "msg_f1", "assistant", "文件卡")
    good = _card(app, "file", {"artifact_id": art["artifact_id"], "title": "旧标题", "keep": 1}, message_id=mid)
    bad = _card(app, "file", {"artifact_id": art["artifact_id"], "title": "坏卡"}, message_id=mid)
    triggers: list[dict] = []

    def watch(ev):
        if ev.get("event") == "delta.presentation":
            triggers.append(ev["payload"])

    truncate(app, "presentations", "data", "presentation_id=?", TRUNC_DATA, (bad,))
    app.bus.observe(watch)
    refresh_cards(app, art["artifact_id"])  # 半截的卡跳过，不抛；合法的那张照旧换数据
    assert {t["presentation_id"] for t in triggers} == {good}
    pushed = triggers[0]
    assert pushed["data"]["artifact_id"] == art["artifact_id"] and pushed["data"]["title"] == "显卡对比" and pushed["data"]["keep"] == 1
    assert pushed["state"] == {}


# ---------- 扫尾：六列（messages.meta / artifacts.meta / goals.loop_state / kv.value）上剩下的站点 ----------

def test_artifacts_for_goal_survives_truncated_meta(app):
    """目标页「做出的文件」：登记时记了 goal_id 的产物（artifacts.meta）。半截 meta 的行按「没有 goal_id」不列，合法的照列。"""
    good = app.artifacts.create("显卡对比", "正文", "markdown", session_id="main")
    bad = app.artifacts.create("坏的一件", "正文", "markdown", session_id="main")
    with app.db.write() as c:
        c.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (json.dumps({"goal_id": "goal_1"}), good["artifact_id"]))
        c.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (TRUNC_META, bad["artifact_id"]))
    assert [a["artifact_id"] for a in app.artifacts.for_goal("goal_1")] == [good["artifact_id"]]


def test_loops_made_since_survives_truncated_meta(app):
    """进展消息带这一段做出的文件：artifacts.meta.goal_id / edited_at + kv 里上次说的位置（kv.value）。半截的都按缺省。"""
    from pam.tasking import loops as loops_mod

    good = app.artifacts.create("显卡对比", "正文", "markdown", session_id="main")
    bad = app.artifacts.create("坏的一件", "正文", "markdown", session_id="main")
    with app.db.write() as c:
        c.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (json.dumps({"goal_id": "goal_1", "edited_at": now()}), good["artifact_id"]))
        c.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (TRUNC_META, bad["artifact_id"]))
    app.db.kv_set(f"{loops_mod.TOLD_KV}:goal_1", TRUNC_VALUE)  # 上次说到哪：kv.value 也截断
    assert [r["artifact_id"] for r in app.loops._made_since(["goal_1"])] == [good["artifact_id"]]


def test_memory_source_user_rows_survive_truncated_meta(app):
    """记忆证据取他本人说过的话：SQL 在库里排掉隐藏的（messages.meta.hidden）。半截 meta 的行按「没写 hidden」留着，不抛。"""
    t = time.time()
    put_msg(app, "u1", "user", "打开美团", json.dumps({"hidden": True}), created_at=t)
    put_msg(app, "u2", "user", "复购上次的桶装水", TRUNC_META, created_at=t + 1)
    put_msg(app, "u3", "user", "还有别的", json.dumps({"hidden": False}), created_at=t + 2)
    rows = memory_source._user_rows(app, "main")
    assert [r["message_id"] for r in rows] == ["u3", "u2"]  # 新的在前；隐藏的 u1 不进来


def test_last_step_release_survives_truncated_loop_state(app, monkeypatch):
    """先攒着的最后一步：SQL 读 goals.loop_state.last_step.held / ask_held.at。半截 loop_state 的目标不算「攒着」，
    不抛；合法的照旧放出来一条。"""
    from pam.tasking import loops as loops_mod

    put_goal(app, "g_bad", loop="finished", loop_reason=last_step.REASON, loop_state=TRUNC_LOOP_STATE)
    put_goal(app, "g_good", loop="finished", loop_reason=last_step.REASON, loop_state=json.dumps({"last_step": {"held": True, "at": now()}}))
    # restraint.hold 现在的签名是 hold(app, urgent=False, gate=None)：last_step.release 会带 gate=ps.outlet_category("goal_loop")
    # 过来问「这个出口的类别关没关」，桩必须收得下这个关键字（旧桩 lambda app 已经和实现脱节）
    monkeypatch.setattr("pam.initiative.restraint.hold", lambda app, urgent=False, gate=None: False)
    monkeypatch.setattr(last_step, "room", lambda app: 1)
    monkeypatch.setattr(last_step, "_remember", lambda *a, **k: {})
    sent: list[str] = []
    monkeypatch.setattr(last_step, "_send", lambda app, g, *a, **k: sent.append(g["goal_id"]))
    app.db.kv_set(f"{loops_mod.TOLD_KV}:g_good", TRUNC_VALUE)  # kv.value 也截断：不影响放行
    assert last_step.release(app) == 1
    assert sent == ["g_good"]


def test_queue_items_survives_truncated_meta(app):
    """排队列表：排队行自己的 meta（h.meta）+ 它挂的那条 messages.meta（m.meta）。半截的两边都按「没写 hidden」照常列出，不抛。"""
    t = time.time()
    put_msg(app, "q1", "user", "排队的话", TRUNC_META, created_at=t)
    put_input(app, "q1", "排队的话", meta="{}", created_at=t)
    put_msg(app, "q2", "user", "隐藏的一句", json.dumps({"hidden": True}), created_at=t + 1)
    put_input(app, "q2", "隐藏的一句", meta=json.dumps({"hidden": True}), created_at=t + 1)
    items = app.agent.queue.queue_items("main")
    assert [i["message_id"] for i in items] == ["q1"]
    assert items[0] == {"message_id": "q1", "text": "排队的话", "delivery": "queue"}


# ---------- ③ 端到端：一行半截 meta 的 tool 消息进库，启动期读口全程不抛 ----------

def test_end_to_end_truncated_tool_message_does_not_break_reads(app):
    """world 种子那样的库：一条 tool 消息的 meta 被砍在半路，还有一条半截的 delta.message_start。
    启动期的读口（历史、重启恢复、自动续跑计数、灵魂统计）照常跑完，返回空 / 缺省，不冒 malformed JSON。"""
    sid = app.session_store.main_session_id()
    put_msg(app, "msg_tool", "tool", "手机任务卡", TRUNC_META, created_at=time.time())
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_half", "role": "assistant"})
    truncate(app, "events", "payload", "type=?", TRUNC_PAYLOAD, (DELTA_MESSAGE_START,))
    rows = app.session_store.history(sid, limit=50)
    assert [r["message_id"] for r in rows] == ["msg_tool"]
    assert app.agent.recovery.recover_turns("restart") == []
    assert app.agent.recovery.auto_depth(sid) == 0
    assert app.agent.recovery.open_todo(sid) == []
    assert soul.stats(app, days=7)["replies"] == 0
    assert jsonx.loads_obj(TRUNC_META, {}) == {}
