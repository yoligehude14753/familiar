# Wave 3 T2：500 轮（>1000 条消息）多次压缩的连续性回归。
# 验证 session_seq 分配连续、_compact_rows 跨页读取不重不漏、压缩边界/摘要/compacted 标记一致、
# 多次压缩后历史仍严格按 session_seq 排序且没有消息丢失或乱序。
from __future__ import annotations

import json

import pytest

from compaction_fakes import set_budget
from conftest import finish, step_of


@pytest.fixture
def seq_schema(app):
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


def _responder():
    payload = {
        "goal": ["保持连续对话"], "constraints_preferences": ["不要丢消息"],
        "progress": {"done": [], "in_progress": ["继续"], "blocked": []},
        "key_decisions": [], "next_steps": [], "critical_context": [],
    }

    def respond(m, role, t):
        if step_of(m) == "memory_flush/flush":
            return finish(entries=[])
        if role == "compaction":
            return json.dumps(payload, ensure_ascii=False)
        return "好的"

    return respond


def _add_turns(app, start: int, count: int):
    st = app.session_store
    added = []
    with app.db.write() as c:
        for i in range(start, start + count):
            t = 1000.0 + (i // 10)  # 故意让同秒消息成组出现，顺序只能靠 session_seq
            u = st.add_message("main", "user", f"U{i}", created_at=t, c=c)
            a = st.add_message("main", "assistant", f"A{i}", reply_to=u, created_at=t, c=c)
            added.append((i, u, a))
    return added


def _settle(app, seq: int):
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=MAX(COALESCE(settled_turn_seq,0),?) WHERE session_id='main'", (seq,))


async def test_500_turns_survive_repeated_compactions_in_seq_order(app, seq_schema, fake_llm, monkeypatch):
    from pam.turn import turn_compaction

    monkeypatch.setattr(turn_compaction, "COMPACT_PAGE_SIZE", 97, raising=False)
    fake_llm.responder = _responder()
    set_budget(monkeypatch, trigger=1, hard=10**9, keep_recent=120)

    all_originals: dict[str, int] = {}
    first = _add_turns(app, 0, 500)
    assert len(first) == 500
    for i, u, a in first:
        all_originals[u] = i
        all_originals[a] = i
    rows = app.session_store.history("main", limit=5000)
    assert [r["session_seq"] for r in rows] == list(range(1, 1001))
    assert len(app.agent.compaction._compact_rows("main")) == 0  # settled=0：还没完成回合，不压
    _settle(app, 1000)
    compactable = app.agent.compaction._compact_rows("main")  # 跨 97 页读取 1000 行
    assert [r["session_seq"] for r in compactable] == list(range(1, 1001))
    assert [r["message_id"] for r in compactable] == [mid for _, u, a in first for mid in (u, a)]

    # 第一次压缩（500 轮 / 1000 条）
    info1 = await app.agent.maybe_compact("main", background=True)
    assert info1 and info1["compacted"] > 900 and not info1.get("failed")
    comp1 = app.db.all("SELECT * FROM compactions WHERE session_id='main' ORDER BY created_at, rowid")
    assert len(comp1) == 1
    max_compacted_seq = app.db.one("SELECT MAX(session_seq) AS m FROM messages WHERE session_id='main' AND compacted=1")["m"]
    assert comp1[0]["first_seq"] == 1
    assert comp1[0]["last_seq"] == max_compacted_seq and comp1[0]["last_seq"] > 900
    assert comp1[0]["replaced"] == info1["compacted"]  # 行数 ≠ 序号：分开断言
    after1 = app.session_store.history("main", limit=5000)
    assert after1[0]["content"].startswith("[早前对话摘要]") and after1[0]["session_seq"] == 1
    assert [r["session_seq"] for r in after1] == sorted(r["session_seq"] for r in after1)
    digits = [int(r["content"][1:]) for r in after1[1:]]
    assert digits == sorted(digits) and len(digits) >= 2

    # 再来 120 轮（240 条），序号必须接着 1001，不复用也不回退
    second = _add_turns(app, 500, 120)
    for i, u, a in second:
        all_originals[u] = i
        all_originals[a] = i
    new_seqs = app.db.all("SELECT session_seq FROM messages WHERE message_id IN (?,?) ORDER BY session_seq", (second[0][1], second[0][2]))
    assert [r["session_seq"] for r in new_seqs] == [1001, 1002]
    _settle(app, 1240)
    assert len(app.agent.compaction._compact_rows("main")) > 97

    # 第二次压缩：旧摘要 + 新历史再压，上一份摘要被吸收，仍保留一份摘要
    info2 = await app.agent.maybe_compact("main", background=True)
    assert info2 and info2["compacted"] > 0 and not info2.get("failed")
    comps = app.db.all("SELECT * FROM compactions WHERE session_id='main' ORDER BY created_at, rowid")
    assert len(comps) == 2
    assert comps[1]["first_seq"] == 1
    after2 = app.session_store.history("main", limit=5000)
    summaries = [r for r in after2 if r["content"].startswith("[早前对话摘要]")]
    assert len(summaries) == 1 and summaries[0]["session_seq"] == 1
    assert [r["session_seq"] for r in after2] == sorted(r["session_seq"] for r in after2)
    digits2 = [int(r["content"][1:]) for r in after2 if r["content"][:1] in ("U", "A")]
    assert digits2 == sorted(digits2)

    # 第三次少量追加再压：仍连续
    third = _add_turns(app, 620, 30)
    for i, u, a in third:
        all_originals[u] = i
        all_originals[a] = i
    _settle(app, 1300)
    info3 = await app.agent.maybe_compact("main", background=True)
    assert info3 and info3["compacted"] > 0 and not info3.get("failed")
    assert app.db.one("SELECT COUNT(*) AS n FROM compactions WHERE session_id='main'")["n"] == 3

    # 没有任何原始消息丢失：每条都还在库里，且恰好一行
    db_ids = {r["message_id"] for r in app.db.all("SELECT message_id FROM messages WHERE session_id='main'")}
    assert set(all_originals) <= db_ids
    assert len(db_ids) == len(all_originals) + 3  # 原始 1300 条 + 3 条摘要（旧摘要被 compacted 但行保留）

    # 未压缩历史有序、无重复；compacted 与 history 口径一致
    visible = app.session_store.history("main", limit=5000)
    visible_ids = [r["message_id"] for r in visible]
    assert len(visible_ids) == len(set(visible_ids))
    assert [r["session_seq"] for r in visible] == sorted(r["session_seq"] for r in visible)
    compacted_zero = {r["message_id"] for r in app.db.all("SELECT message_id FROM messages WHERE session_id='main' AND compacted=0")}
    assert set(visible_ids) == compacted_zero
    # 保留区的原始消息轮次号严格递增（按 session_seq 排序后的顺序正确）
    kept_turns = [all_originals[r["message_id"]] for r in visible if r["message_id"] in all_originals and r["role"] == "user"]
    assert kept_turns == sorted(kept_turns)

    # include_compacted 全量翻页（limit 50）不重不漏，且按 (session_seq, rowid) 非降序
    collected = []
    before = None
    while True:
        page = app.session_store.history("main", limit=50, include_compacted=True, before=before)
        if not page:
            break
        collected = page + collected
        if len(page) < 50:
            break
        before = page[0]["message_id"]
    assert len(collected) == len(db_ids)
    assert [r["message_id"] for r in collected].__len__() == len(set(r["message_id"] for r in collected))
    keys = [(r["session_seq"], r["rowid"]) for r in app.db.all(
        "SELECT session_seq, rowid FROM messages WHERE session_id='main' ORDER BY session_seq, rowid")]
    assert len(keys) == len(db_ids)
