# Wave 3 T2：会话序列（session_seq）与压缩三处竞态的回归测试。
#   1) waiting_ids / settled_turn_seq / history 在同一个 db.snapshot() 里读；
#   2) 压缩边界与摘要插入严格按 session_seq（同秒时间戳不再靠 created_at + 1e-4 猜位置）；
#   3) 摘要生成期间被 forget 删除/改写过的区间，最终写事务 CAS 核对不通过就放弃摘要；
#   4) measure() 纳入 system + tools 固定开销；空摘要按失败处理、绝不清空历史；
#   5) 队列输入/steer 重排 session_seq、TurnRegistry.finish 推进 settled_turn_seq。
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager

import pytest

from compaction_fakes import install_fake_summary, make_fake_summary_module, set_budget
from conftest import finish, step_of

from pam.store.db import now


@pytest.mark.parametrize("window,expected", [
    (32768, (4096, 28672, 26214, 26214, 4587, 2621, 19006)),
    (65536, (8192, 57344, 52428, 52428, 9175, 5242, 38011)),
    (131072, (16384, 114688, 104857, 104857, 18350, 10485, 76022)),
    (262144, (16384, 245760, 209715, 209715, 20000, 20971, 168744)),
    (1048576, (16384, 1032192, 838860, 838860, 20000, 65536, 753324)),
])
def test_context_budget_ratios_scale_from_32k_to_1m(monkeypatch, window, expected):
    """比例预算（DSH 0.16 retain / pi-ai 12.5% reserve + 65536 上限）：32K 到 1M 一套公式平滑缩放。"""
    from pam.model import context_budget, model_profile

    monkeypatch.setattr(model_profile, "context_window", lambda cfg, model, learned=None: window)
    b = context_budget.budget_for(None, "m")
    assert (b.reserve, b.hard, b.trigger, b.input_max, b.keep_recent, b.summary_reserve, b.fixed_cap) == expected
    assert b.hard == window - b.reserve and b.trigger < b.hard and b.fixed_cap > 0


@pytest.fixture
def seq_schema(app):
    """在隔离测试库里补上 T1 的序列列（T1 落地前也能跑；落地后是幂等的）。"""
    with app.db.write() as c:
        msg_cols = {r[1] for r in c.execute("PRAGMA table_info(messages)").fetchall()}
        if "session_seq" not in msg_cols:
            c.execute("ALTER TABLE messages ADD COLUMN session_seq INTEGER NOT NULL DEFAULT 0")
        ses_cols = {r[1] for r in c.execute("PRAGMA table_info(sessions)").fetchall()}
        if "next_message_seq" not in ses_cols:
            c.execute("ALTER TABLE sessions ADD COLUMN next_message_seq INTEGER NOT NULL DEFAULT 1")
        if "settled_turn_seq" not in ses_cols:
            c.execute("ALTER TABLE sessions ADD COLUMN settled_turn_seq INTEGER NOT NULL DEFAULT 0")
        comp_cols = {r[1] for r in c.execute("PRAGMA table_info(compactions)").fetchall()}
        if "first_seq" not in comp_cols:
            c.execute("ALTER TABLE compactions ADD COLUMN first_seq INTEGER")
        if "last_seq" not in comp_cols:
            c.execute("ALTER TABLE compactions ADD COLUMN last_seq INTEGER")
        for row in c.execute("SELECT session_id FROM sessions").fetchall():
            sid = row[0]
            mids = [r[0] for r in c.execute("SELECT message_id FROM messages WHERE session_id=? ORDER BY created_at, rowid", (sid,)).fetchall()]
            for seq, mid in enumerate(mids, 1):
                c.execute("UPDATE messages SET session_seq=? WHERE message_id=?", (seq, mid))
            c.execute("UPDATE sessions SET next_message_seq=MAX(COALESCE(next_message_seq,1),?), "
                      "settled_turn_seq=MAX(COALESCE(settled_turn_seq,0),?) WHERE session_id=?",
                      (len(mids) + 1, len(mids), sid))
    yield app


def _add_turn(st, sid="main", i=0, *, created_at=None, size=120, reply_to=True):
    u = st.add_message(sid, "user", f"问题{i} " + "q" * size, created_at=created_at)
    a = st.add_message(sid, "assistant", "答" * size, reply_to=u if reply_to else None, created_at=created_at)
    return u, a


def _fill_turns(app, n=4, *, sid="main", size=120, start=1000.0):
    out = []
    for i in range(n):
        out.extend(_add_turn(app.session_store, sid, i, created_at=start + 2 * i, size=size))
    return out


def _settle(app, sid="main", seq=None):
    with app.db.write() as c:
        if seq is None:
            seq = c.execute("SELECT COALESCE(MAX(session_seq),0) FROM messages WHERE session_id=?", (sid,)).fetchone()[0] or 0
        c.execute("UPDATE sessions SET settled_turn_seq=MAX(COALESCE(settled_turn_seq,0),?) WHERE session_id=?", (int(seq), sid))


def _responder(summary_payload=None):
    payload = summary_payload or {
        "goal": ["继续处理"], "constraints_preferences": [],
        "progress": {"done": [], "in_progress": [], "blocked": []},
        "key_decisions": [], "next_steps": [], "critical_context": [],
    }

    def respond(m, role, t):
        if step_of(m) == "memory_flush/flush":
            return finish(entries=[])
        if role == "compaction":
            return json.dumps(payload, ensure_ascii=False)
        return "好的"

    return respond


def _payloads(app, name):
    return [e["payload"] for e in app.bus.since(0, limit=10000) if e["event"] == name]


# ---------- 竞态 1：waiting_ids + settled + history 同一个快照 ----------

async def test_compact_rows_reads_waiting_settled_history_in_one_snapshot(app, seq_schema, monkeypatch):
    st, q = app.session_store, app.agent.queue
    mids = _fill_turns(app, 2)
    assert len(mids) == 4
    queued = q.queue_input("main", "排着的", {}, message_id="m_wait", queued=True, created_at=1003.0)
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=4 WHERE session_id='main'")

    active = 0
    events: list[tuple[str, int]] = []
    real_snapshot = app.db.snapshot

    @contextmanager
    def tracking():
        nonlocal active
        active += 1
        try:
            with real_snapshot():  # 保留真实 snapshot（_tl.snap），不能只记深度
                yield
        finally:
            active -= 1

    monkeypatch.setattr(app.db, "snapshot", tracking)
    real_wait = q.waiting_ids
    late = {"done": False}

    def wait_spy(sid):
        got = real_wait(sid)
        events.append(("waiting", active))
        if not late["done"]:
            late["done"] = True
            # 另开连接在 waiting_ids 查询之后提交一条新消息（session_seq=3 在已结算水位内，不受 settled 过滤保护）：
            # 外层 snapshot 里读不到它；没有真快照会看到并多出这一行。
            conn = sqlite3.connect(app.db.path)
            try:
                with conn:
                    conn.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at,updated_at,session_seq)"
                                 " VALUES(?,?,?,?,?,?,?,?)", ("m_late", "main", "user", "迟到的话", "{}", 1004.0, 1004.0, 3))
                    conn.execute("UPDATE sessions SET next_message_seq=MAX(COALESCE(next_message_seq,1),5) WHERE session_id='main'")
            finally:
                conn.close()
        return got

    monkeypatch.setattr(q, "waiting_ids", wait_spy)
    real_history = st.history

    def history_spy(*args, **kwargs):
        events.append(("history", active))
        return real_history(*args, **kwargs)

    monkeypatch.setattr(st, "history", history_spy)

    rows = app.agent.compaction._compact_rows("main")
    assert [r["message_id"] for r in rows] == mids
    assert all(depth >= 1 for _, depth in events), events
    assert {name for name, _ in events} >= {"waiting", "history"}
    assert queued not in [r["message_id"] for r in rows] and "m_late" not in [r["message_id"] for r in rows]
    # 快照外的 m_late 对后续普通读可见（证明它不是被 settled/seq 过滤掉的）
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='m_late'")


# ---------- 竞态 2：同秒时间戳按 session_seq 排序 / 摘要插入不靠 +1e-4 ----------

async def test_compaction_orders_by_session_seq_when_timestamps_tie(app, seq_schema, fake_llm):
    st = app.session_store
    mids = []
    for i in range(3):
        u = st.add_message("main", "user", f"问题{i}", created_at=1000.0)
        a = st.add_message("main", "assistant", f"回答{i}", reply_to=u, created_at=1000.0)
        mids.extend([u, a])
    _settle(app, seq=6)
    # 分页游标也按 (session_seq, rowid)，同时间戳跨页不重不漏
    assert [r["session_seq"] for r in st.history("main", limit=100)] == [1, 2, 3, 4, 5, 6]
    last_page = st.history("main", limit=2)
    assert [r["message_id"] for r in last_page] == mids[4:]
    prev_page = st.history("main", limit=2, before=last_page[0]["message_id"])
    assert [r["message_id"] for r in prev_page] == mids[2:4]
    first_page = st.history("main", limit=2, before=prev_page[0]["message_id"])
    assert [r["message_id"] for r in first_page] == mids[:2]

    fake_llm.responder = _responder()
    info = await app.agent.maybe_compact("main", force=True)
    assert info and info["compacted"] == 4 and not info.get("failed")
    comp = app.db.one("SELECT * FROM compactions WHERE session_id='main'")
    assert comp["first_seq"] == 1 and comp["last_seq"] == 4
    summary = app.db.one("SELECT * FROM messages WHERE message_id=?", (comp["summary_message_id"],))
    assert summary["session_seq"] == 1
    assert summary["created_at"] == 1000.0  # 不再写 created_at + 1e-4
    hist = st.history("main", limit=100)
    assert [r["message_id"] for r in hist] == [summary["message_id"], mids[4], mids[5]]
    assert [r["session_seq"] for r in hist] == [1, 5, 6]


# ---------- 竞态 3：摘要期间被 forget 改动 → CAS 放弃 ----------

@pytest.mark.parametrize("mutation", ["redact", "delete"])
async def test_forget_during_summary_aborts_compaction(app, seq_schema, fake_llm, monkeypatch, mutation):
    mids = _fill_turns(app, 3)
    _settle(app, seq=6)
    target = mids[0]
    module = make_fake_summary_module()

    async def summarize(app, items, previous_summary, *, lang):
        if mutation == "redact":
            app.session_store.message_patch(target, content="[已遗忘]")
        else:
            app.session_store.message_delete([target])
        return "摘要正文"

    module.summarize = summarize
    install_fake_summary(monkeypatch, module)
    fake_llm.responder = _responder()
    info = await app.agent.maybe_compact("main", force=True)
    assert info and info["failed"] and info["aborted"] and info["reason"] == "range_changed"
    assert app.db.one("SELECT COUNT(*) AS n FROM compactions")["n"] == 0
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE session_id='main' AND content LIKE '[早前对话摘要]%'")
    compacted = app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main' AND compacted=1")["n"]
    assert compacted == 0
    done = _payloads(app, "delta.compaction_done")[-1]
    assert done["failed"] and done["aborted"] and done["reason"] == "range_changed"
    if mutation == "redact":
        assert app.db.one("SELECT content FROM messages WHERE message_id=?", (target,))["content"] == "[已遗忘]"
    else:
        assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (target,)) is None


# ---------- 空摘要守卫 ----------

async def test_all_empty_structured_summary_fails_without_wiping_history(app, seq_schema, fake_llm):
    mids = _fill_turns(app, 3)
    _settle(app, seq=6)
    empty = {"goal": [], "constraints_preferences": [], "progress": {"done": [], "in_progress": [], "blocked": []},
             "key_decisions": [], "next_steps": [], "critical_context": []}
    fake_llm.responder = _responder(empty)
    info = await app.agent.maybe_compact("main", force=True)
    assert info and info["failed"] and info["compacted"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM compactions")["n"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main' AND compacted=1")["n"] == 0
    assert [r["message_id"] for r in app.session_store.history("main", limit=100)] == mids


async def test_blank_summary_module_result_is_failed_not_wiped(app, seq_schema, fake_llm, monkeypatch):
    mids = _fill_turns(app, 3)
    _settle(app, seq=6)
    module = make_fake_summary_module()

    async def summarize(app, items, previous_summary, *, lang):
        return "   "

    module.summarize = summarize
    install_fake_summary(monkeypatch, module)
    fake_llm.responder = _responder()
    info = await app.agent.maybe_compact("main", force=True)
    assert info and info["failed"] and info["compacted"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM compactions")["n"] == 0
    assert [r["message_id"] for r in app.session_store.history("main", limit=100)] == mids


# ---------- measure() 纳入 system + tools 固定开销 ----------

async def test_measure_includes_system_tools_fixed_budget(app, seq_schema, fake_llm, monkeypatch):
    from pam.model import context_budget

    _fill_turns(app, 4)
    _settle(app, seq=8)
    comp = app.agent.compaction
    rows = comp._compact_rows("main")
    base = comp.measure("main", rows, system="", tools=[])  # 显式空固定开销，便于比较
    system = "规则" * 3000
    tools = [{"type": "function", "function": {"name": "t", "description": "x" * 2000,
                                                "parameters": {"type": "object", "properties": {}}}}]
    with_fixed = comp.measure("main", rows, system=system, tools=tools)
    assert with_fixed > base + 1000
    assert context_budget.measure(rows, system=system, tools=tools).tokens == with_fixed
    comp.note_fixed("main", system, tools)
    assert comp.measure("main", rows) == with_fixed
    assert comp.measure("main", rows, system="", tools=[]) == base

    # 固定开销把上下文推过 trigger：只有 note_fixed 后才会触发压缩
    monkeypatch.setattr(app.agent, "preview_fixed_overhead", lambda sid: ("", None), raising=False)
    set_budget(monkeypatch, trigger=(base + with_fixed) // 2, hard=with_fixed * 10, keep_recent=300)
    comp._fixed.clear()
    assert await app.agent.maybe_compact("main", background=True) is None
    comp.note_fixed("main", system, tools)
    fake_llm.responder = _responder()
    info = await app.agent.maybe_compact("main", background=True)
    assert info and info["compacted"] > 0


def test_measure_uses_agent_preview_fixed_overhead(app, seq_schema, monkeypatch):
    _fill_turns(app, 2)
    _settle(app, seq=4)
    comp = app.agent.compaction
    rows = comp._compact_rows("main")
    base = comp.measure("main", rows, system="", tools=[])
    seen = []
    system, tools = "规则" * 500, [{"type": "function", "function": {"name": "t", "description": "y" * 500, "parameters": {}}}]

    def preview(sid):
        seen.append(sid)
        return system, tools

    monkeypatch.setattr(app.agent, "preview_fixed_overhead", preview, raising=False)
    comp._fixed.clear()
    assert comp.measure("main", rows) > base and seen == ["main"]


# ---------- settled_turn_seq 由 TurnRegistry.finish 推进 ----------

def test_turn_registry_finish_advances_settled_turn_seq(app, seq_schema):
    from pam.turn.turn_registry import Busy

    st = app.session_store
    sid = st.new_session("side", title="顺序")
    u = st.add_message(sid, "user", "本轮问题")
    a = st.add_message(sid, "assistant", "本轮回答", reply_to=u)
    future = st.add_message(sid, "user", "下一轮还没开始")
    row = app.db.one("SELECT next_message_seq, settled_turn_seq FROM sessions WHERE session_id=?", (sid,))
    assert row == {"next_message_seq": 4, "settled_turn_seq": 0}

    handle = app.agent.turns.claim(sid, "run_x", input_message_id=u)
    assert not isinstance(handle, Busy)
    app.agent.turns.bind(handle, None, u, {}, visible=None, run=None)
    assert app.agent.turns.finish(handle, "done") is True
    assert app.db.one("SELECT settled_turn_seq FROM sessions WHERE session_id=?", (sid,))["settled_turn_seq"] == 2
    comp = app.agent.compaction
    comp._fixed.pop(sid, None)
    assert [r["message_id"] for r in comp._compact_rows(sid)] == [u, a]  # future（seq 3）不在已完成回合里

    # claim/bind 绝不回落；没带 input 的 finish 也不改水位
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=5 WHERE session_id=?", (sid,))
    h2 = app.agent.turns.claim(sid, "run_y")
    app.agent.turns.finish(h2, "done")
    assert app.db.one("SELECT settled_turn_seq FROM sessions WHERE session_id=?", (sid,))["settled_turn_seq"] == 5
    assert future  # 只是保留引用


# ---------- session_seq 分配 / 重排 / mirror / compaction_add ----------

def test_session_store_allocates_reallocates_and_orders_by_seq(app, seq_schema):
    st = app.session_store
    sid = st.new_session("side", title="序列")
    m1 = st.add_message(sid, "user", "first", created_at=2000.0)
    m2 = st.add_message(sid, "assistant", "second", created_at=1000.0)
    rows = st.history(sid, limit=10)
    assert [r["message_id"] for r in rows] == [m1, m2]  # 按 session_seq，不按更早的 created_at
    assert [r["session_seq"] for r in rows] == [1, 2]

    m3 = st.add_message(sid, "user", "explicit", session_seq=10)
    assert app.db.one("SELECT next_message_seq FROM sessions WHERE session_id=?", (sid,))["next_message_seq"] == 11
    assert app.db.one("SELECT session_seq FROM messages WHERE message_id=?", (m3,))["session_seq"] == 10
    assert st.reallocate_seq(m2) == 11
    assert st.reallocate_seq(m2) == 11  # 已在队尾：不白涨序号

    m_q = st.add_message(sid, "user", "queued", created_at=500.0)
    steered = st.deliver_steered(sid, [m_q], {"turn_id": "t1", "step": 0}, "并入了")
    assert steered[0] == m_q and steered[1]
    seqs = {r["message_id"]: r["session_seq"] for r in st.history(sid, limit=100)}
    assert seqs[m_q] > seqs[m3] and seqs[steered[1]] > seqs[m_q]

    # 混合镜像：带 session_seq 原样保留并顶高 next；不带则分配队尾
    st.message_upsert_row({"message_id": "m_mirror", "session_id": sid, "role": "user", "content": "mirror", "meta": "{}",
                           "created_at": 1.0, "updated_at": 1.0, "session_seq": 50})
    assert app.db.one("SELECT session_seq FROM messages WHERE message_id='m_mirror'")["session_seq"] == 50
    st.message_upsert_row({"message_id": "m_mirror2", "session_id": sid, "role": "assistant", "content": "mirror2", "meta": "{}",
                           "created_at": 1.0, "updated_at": 1.0})
    mirror2 = app.db.one("SELECT session_seq FROM messages WHERE message_id='m_mirror2'")["session_seq"]
    assert mirror2 == 51 and app.db.one("SELECT next_message_seq FROM sessions WHERE session_id=?", (sid,))["next_message_seq"] == 52

    st.compaction_add(dict(compaction_id="cmp_x", session_id=sid, first_message_id=m1, last_message_id=m2,
                           replaced=2, summary_message_id=m3, summary_text="摘要", flushed=0, model="m",
                           first_seq=1, last_seq=2, created_at=now()))
    comp = app.db.one("SELECT * FROM compactions WHERE compaction_id='cmp_x'")
    assert comp["first_seq"] == 1 and comp["last_seq"] == 2


# ---------- 回归：turn_registry.bind_input / finish 结算水位 / 切点 / 固定开销 / 隐私检查 ----------

def test_turn_registry_bind_input_links_new_uid(app, seq_schema):
    from pam.turn.turn_registry import Busy

    st = app.session_store
    sid = st.new_session("side", title="bind_input")
    handle = app.agent.turns.claim(sid, "run_bind")
    assert not isinstance(handle, Busy)
    assert app.agent.turns.bind(handle, None, None, {}, visible=None, run=None)
    uid = st.add_message(sid, "user", "新建的输入消息")
    assert app.agent.turns.bind_input(sid, handle.turn_id, uid) is True
    assert app.agent.turns.running_input(sid) == uid
    assert app.db.one("SELECT input_message_id FROM turns WHERE turn_id=?", (handle.turn_id,))["input_message_id"] == uid
    assert app.agent.turns.bind_input(sid, "turn_stale", uid) is False
    assert app.agent.turns.bind_input(sid, handle.turn_id, uid) is True  # 幂等
    assert app.agent.turns.finish(handle, "done") is True


def test_finish_settles_direct_turn_and_trailing_unlinked_rows_excludes_waiting(app, seq_schema):
    from pam.turn.turn_registry import Busy

    st, q = app.session_store, app.agent.queue
    sid = st.new_session("side", title="水位")
    handle = app.agent.turns.claim(sid, "run_watermark")
    assert not isinstance(handle, Busy)
    assert app.agent.turns.bind(handle, None, None, {}, visible=None, run=None)
    uid = st.add_message(sid, "user", "本轮输入")  # 模拟 direct run_turn(input_message_id=None) 里 _save_input 新建的 uid
    a = st.add_message(sid, "assistant", "回答", reply_to=uid)
    tool = st.add_message(sid, "tool", "工具结果", tool_call_id="c1", name="f")
    hidden = st.add_message(sid, "user", "隐藏说明", meta={"hidden": True})
    steered = st.add_message(sid, "user", "并入的话", meta={"steer": {"turn_id": handle.turn_id, "step": 0, "state": "delivered"}})
    stopped = st.add_message(sid, "assistant", "停止汇报", meta={"stop_report": True})
    waiting_id = q.queue_input(sid, "下一轮排着的", {}, message_id="m_settle_wait", queued=True)
    rows = {r["message_id"]: r["session_seq"] for r in app.db.all("SELECT message_id, session_seq FROM messages WHERE session_id=?", (sid,))}
    assert app.agent.turns.finish(handle, "done") is True
    settled = app.db.one("SELECT settled_turn_seq FROM sessions WHERE session_id=?", (sid,))["settled_turn_seq"]
    assert settled == max(rows[uid], rows[a], rows[tool], rows[hidden], rows[steered], rows[stopped])
    assert settled < rows[waiting_id]  # 排着还没轮到的不算已完成
    comp = app.agent.compaction
    comp._fixed.pop(sid, None)
    visible_ids = [r["message_id"] for r in comp._compact_rows(sid)]
    assert visible_ids == [uid, a, tool, hidden, steered, stopped]
    assert waiting_id not in visible_ids


def test_finish_settles_precreated_unlinked_tool_hidden_after_input_but_not_next_user_turn(app, seq_schema):
    """输入/助手行在本轮 claim 之前就已入库的合成测试：工具/隐藏尾部行仍归本轮，下一轮可见用户发言不归本轮。"""
    from pam.turn.turn_registry import Busy

    st = app.session_store
    sid = st.new_session("side", title="预建尾部")
    u = st.add_message(sid, "user", "本轮问题")
    a = st.add_message(sid, "assistant", "本轮回答", reply_to=u)
    tool = st.add_message(sid, "tool", "工具结果", tool_call_id="c1", name="f")
    hidden = st.add_message(sid, "user", "隐藏说明", meta={"hidden": True})
    future = st.add_message(sid, "user", "下一轮还没开始")
    handle = app.agent.turns.claim(sid, "run_pre", input_message_id=u)
    assert not isinstance(handle, Busy)
    app.agent.turns.bind(handle, None, u, {}, visible=None, run=None)
    assert app.agent.turns.finish(handle, "done") is True
    rows = {r["message_id"]: r["session_seq"] for r in app.db.all("SELECT message_id, session_seq FROM messages WHERE session_id=?", (sid,))}
    assert app.db.one("SELECT settled_turn_seq FROM sessions WHERE session_id=?", (sid,))["settled_turn_seq"] == rows[hidden]
    assert rows[hidden] < rows[future] and rows[a] < rows[tool] < rows[hidden]


async def test_direct_run_turn_settles_compaction_watermark(app, seq_schema, fake_llm):
    fake_llm.responder = lambda messages, role, tools: "好的。" if role == "chat" else "{}"
    r = await app.agent.run_turn("直接开轮的问题", session_id="main")
    assert r["status"] == "done"
    settled = app.db.one("SELECT settled_turn_seq FROM sessions WHERE session_id='main'")["settled_turn_seq"]
    max_seq = app.db.one("SELECT MAX(session_seq) AS m FROM messages WHERE session_id='main'")["m"]
    assert settled == max_seq
    rows = app.agent.compaction._compact_rows("main")
    assert any(row["role"] == "user" and "直接开轮的问题" in row["content"] for row in rows)


async def test_choose_cut_force_with_current_turn_outside_settled_compacts_old_history(app, seq_schema, fake_llm, monkeypatch):
    """overflow_retry 传 force=True + turn_input_id（当前轮还没 settled，不在 rows 里）：按 find_cut_point / len(rows) 压已完成历史，
    不能退回 force 分支只切到最后一条旧用户发言（一条旧用户时 cut=0 → 什么都不压，重试还超长）。"""
    mids = _fill_turns(app, 1)
    _settle(app, seq=2)
    fake_llm.responder = _responder()
    set_budget(monkeypatch, trigger=1, hard=10**9, keep_recent=10**6)
    info = await app.agent.compaction.run("main", True, False, trigger="overflow", turn_input_id="m_current_not_settled")
    assert info and info["compacted"] == len(mids) and not info.get("failed")


async def test_fixed_over_budget_skips_history_compaction_and_clamps_keep_recent(app, seq_schema, fake_llm, monkeypatch):
    from pam.model import context_budget
    from pam.model.context_budget import ContextBudget

    _fill_turns(app, 3)
    _settle(app, seq=6)
    comp = app.agent.compaction
    real_budget = context_budget.budget_for(app.cfg, app.cfg.model_for("chat"))
    huge_system = "规则" * 30000
    comp.note_fixed("main", huge_system, [])
    fixed_tokens = context_budget.measure([], system=huge_system, tools=[]).tokens
    budget = ContextBudget(window=32768, reserve=4096, trigger=26214, hard=28672, input_max=26214,
                           keep_recent=4587, summary_reserve=2621, fixed_cap=19006)
    assert fixed_tokens >= budget.trigger - budget.summary_reserve
    monkeypatch.setattr(context_budget, "budget_for", lambda cfg, model, learned_tokens=None: budget)
    fake_llm.responder = _responder()
    before_calls = len(fake_llm.calls)
    info = await app.agent.maybe_compact("main", background=True)
    assert info and info["failed"] and info["reason"] == "fixed_over_budget"
    assert info["compacted"] == 0 and info["fixed_tokens"] == fixed_tokens
    assert info["tokens_after"] == info["tokens_before"]
    assert len(fake_llm.calls) == before_calls  # 连 flush / 摘要模型都不调用
    assert app.db.one("SELECT COUNT(*) AS n FROM compactions")["n"] == 0
    # 回合收尾也不起后台压缩任务，直接发同一条 fixed_over_budget 原因
    comp.after_turn("main")
    assert comp._compacting == {}
    assert _payloads(app, "delta.compaction_done")[-1]["reason"] == "fixed_over_budget"
    # _effective_keep_recent floor 不超过 room（不能再留 256 假 floor）
    room_budget = ContextBudget(window=1024, reserve=64, trigger=1000, hard=960, input_max=900,
                               keep_recent=500, summary_reserve=100, fixed_cap=400)
    assert comp._effective_keep_recent(room_budget, "", None, fixed_tokens=800) == 100  # room = 100
    assert comp._effective_keep_recent(room_budget, "", None, fixed_tokens=900) == 0  # room = 0
    assert comp._effective_keep_recent(room_budget, "", None, fixed_tokens=1200) == 0  # room < 0


def test_usage_anchor_accepts_upstream_wire_model_alias(app, seq_schema, monkeypatch):
    from pam.conf.config import Provider
    from pam.model import context_budget

    alias = "src:wiretest"
    prov = Provider("user:wiretest", "http://127.0.0.1:9/v1", None, [alias],
                    upstream={alias: "upstream-wire-model"}, user=True)
    monkeypatch.setattr(app.cfg, "providers", [*app.cfg.providers, prov])
    monkeypatch.setattr(app.cfg, "sources", [alias])
    st = app.session_store
    sid = st.new_session("side", title="alias")
    u = st.add_message(sid, "user", "你好")
    st.add_message(sid, "assistant", "回答", reply_to=u,
                    meta={"usage": {"prompt_tokens": 1234, "completion_tokens": 56, "model": "upstream-wire-model"}})
    rows = st.history(sid, limit=10)
    usage = context_budget.measure(rows, model=alias, cfg=app.cfg)
    assert usage.source == "usage" and usage.usage_tokens == 1290 and usage.trailing_tokens == 2
    assert usage.tokens == 1292
    comp = app.agent.compaction
    comp._fixed.pop(sid, None)
    assert comp.measure(sid, rows, system="", tools=[]) == 1292  # Compactor 把 cfg 传进 measure，别名/上游名同路线可用
    # 真换了另一个模型（另一条来源）时仍不沿用旧回报
    other = Provider("user:other", "http://127.0.0.1:9/v1", None, ["src:other"], upstream={"src:other": "other-wire"}, user=True)
    monkeypatch.setattr(app.cfg, "providers", [*app.cfg.providers, other])
    assert context_budget.measure(rows, model="src:other", cfg=app.cfg).source == "estimate"


def test_session_context_uses_cached_fixed_overhead_and_session_seq_order(app, seq_schema, monkeypatch):
    from pam.model import context_budget

    st = app.session_store
    sid = st.new_session("side", title="ctx")
    first = st.add_message(sid, "user", "第一条", created_at=2000.0)
    second = st.add_message(sid, "assistant", "第二条", created_at=1000.0)
    system = "规则" * 500
    tools = [{"type": "function", "function": {"name": "t", "description": "x" * 500, "parameters": {}}}]
    app.agent.compaction.note_fixed(sid, system, tools)
    expected_fixed = context_budget.measure([], system=system, tools=tools).tokens
    seen = []
    real_measure = context_budget.measure

    def spy(rows, **kwargs):
        seen.append([r["message_id"] for r in rows])
        return real_measure(rows, **kwargs)

    monkeypatch.setattr(context_budget, "measure", spy)
    status = context_budget.session_context(app.cfg, app.db, sid, app.llm)
    assert status["context_fixed_tokens"] == expected_fixed
    assert status["context_tokens"] >= expected_fixed
    assert seen and seen[0] == [first, second]  # 按 session_seq 排序，不是 created_at


async def test_compaction_rechecks_range_and_privacy_before_flush(app, seq_schema, fake_llm, monkeypatch):
    await _run_privacy_preflush_case(app, seq_schema, fake_llm, monkeypatch, mode="range")


async def test_compaction_rechecks_privacy_policy_before_flush(app, seq_schema, fake_llm, monkeypatch):
    await _run_privacy_preflush_case(app, seq_schema, fake_llm, monkeypatch, mode="privacy")


async def _run_privacy_preflush_case(app, seq_schema, fake_llm, monkeypatch, *, mode):
    mids = _fill_turns(app, 3)
    _settle(app, seq=6)
    module = make_fake_summary_module()
    flushed = []

    async def fake_flush(transcript, sid=None):
        flushed.append(transcript)
        return 0

    monkeypatch.setattr(app.hybrid, "flush_memory", fake_flush)
    if mode == "range":
        real_serialize = module.serialize_rows

        def serialize_and_redact(rows, lang, describe):
            app.session_store.message_patch(mids[0], content="[已遗忘]")
            return real_serialize(rows, lang, describe)

        module.serialize_rows = serialize_and_redact
    else:
        from pam.turn import turn_compaction
        real_read = turn_compaction.Compactor._read_range_current
        mutated = {"done": False}

        def read_and_forget(self, old_ids):
            rows = real_read(self, old_ids)
            if not mutated["done"]:
                mutated["done"] = True
                with app.db.write() as c:
                    c.execute("INSERT INTO forget_block(term,label,exclude,created_at) VALUES(?,?,?,?)",
                              ("被忘掉的事", "测试", "[]", 999.0))
            return rows

        monkeypatch.setattr(turn_compaction.Compactor, "_read_range_current", read_and_forget)
    install_fake_summary(monkeypatch, module)
    fake_llm.responder = _responder()
    info = await app.agent.maybe_compact("main", force=True)
    assert info and info["failed"] and info["aborted"] and info["reason"] == "range_changed"
    assert flushed == []  # flush_memory 没被调用
    assert app.db.one("SELECT COUNT(*) AS n FROM compactions")["n"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main' AND compacted=1")["n"] == 0


def test_summary_created_at_keeps_legacy_plus_epsilon_fallback_without_session_seq():
    from pam.turn.turn_compaction import _summary_created_at

    assert _summary_created_at(1000.0, 1000.0, 1) == 1000.0
    assert _summary_created_at(1000.0, 1002.0, 1) == 1001.0
    assert _summary_created_at(1000.0, 1000.0, None) == pytest.approx(1000.0 + 1e-4)
    assert _summary_created_at(1000.0, 999.0, None) == pytest.approx(1000.0 + 1e-4)


def test_range_digest_includes_tool_fields_and_cas_chunking():
    from pam.turn.turn_compaction import CAS_CHUNK, _range_digest

    assert CAS_CHUNK <= 500
    row = {"message_id": "m1", "session_seq": 1, "role": "assistant", "content": "c", "tool_calls": "[]",
           "tool_call_id": "tc1", "name": "f", "meta": "{}", "compacted": 0}
    assert _range_digest([row]) != _range_digest([{**row, "tool_call_id": "tc2"}])
    assert _range_digest([row]) != _range_digest([{**row, "name": "g"}])


async def test_compaction_cas_reads_old_rows_in_chunks(app, seq_schema, fake_llm, monkeypatch):
    from pam.turn import turn_compaction

    monkeypatch.setattr(turn_compaction, "CAS_CHUNK", 2)
    _fill_turns(app, 3)
    _settle(app, seq=6)
    fake_llm.responder = _responder()
    info = await app.agent.maybe_compact("main", force=True)
    assert info and info["compacted"] >= 4 and not info.get("failed")
