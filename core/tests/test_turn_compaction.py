# 滚动压缩（docs/design/context-budget.md §7）：按 token 预算触发、pi findCutPoint 切点、步前同步压、无失败冷却、事件字段。
# 回合开头只在超过 hard 时同步压；超 trigger 的在回合收尾后后台压；压缩中进来的消息不丢。
import asyncio
import time

import pytest

from compaction_fakes import install_fake_summary, make_fake_summary_module, set_budget
from conftest import finish, step_of

from pam.base.turn_context import PRIORITY
from pam.jobs import origins
from pam.turn.turn_compaction import find_cut_point


def _fill(app, n=8, size=120, sid="main"):
    st = app.session_store
    t = 1000.0
    for i in range(n):
        st.add_message(sid, "user", f"问题{i} " + "q" * size, created_at=t + 2 * i)
        st.add_message(sid, "assistant", "答" * size, created_at=t + 2 * i + 1)
    _settle(app, sid)


def _settle(app, sid="main", seq=None):
    """手工造历史的测试：把已完成回合水位推到这些消息（T1 之后压缩只压 session_seq <= settled_turn_seq）。"""
    from pam.store import tables

    if "settled_turn_seq" not in tables.columns_of(app.db, "sessions") or "session_seq" not in tables.columns_of(app.db, "messages"):
        return
    with app.db.write() as c:
        if seq is None:
            seq = c.execute("SELECT COALESCE(MAX(session_seq),0) FROM messages WHERE session_id=?", (sid,)).fetchone()[0] or 0
        c.execute("UPDATE sessions SET settled_turn_seq=MAX(COALESCE(settled_turn_seq,0),?) WHERE session_id=?", (int(seq), sid))


def _tokens(app, sid="main"):
    compactor = app.agent.compaction
    return compactor.measure(sid, compactor._compact_rows(sid))


def _payloads(app, name):
    return [e["payload"] for e in app.bus.since(0, limit=10000) if e["event"] == name]


class Slow:
    """慢的假压缩模型：flush / 摘要各睡 delay 秒；记下每次调用的档位。"""

    def __init__(self, fake_llm, delay=0.5, fail=False):
        self.delay, self.fail, self.prio, self.roles = delay, fail, [], []
        fake_llm.hook = self.hook
        fake_llm.responder = self.respond
        self.fake = fake_llm

    async def hook(self, msgs):
        role = self.fake.calls[-1]["role"]
        if role in ("flush", "compaction"):
            self.roles.append(role)
            self.prio.append(PRIORITY.get())
            await asyncio.sleep(self.delay)
            if self.fail and role == "compaction":
                raise RuntimeError("压缩模型连不上")

    def respond(self, m, role, t):
        if step_of(m) == "memory_flush/flush":
            return finish(entries=[])
        if role == "compaction":
            import json

            summary_payload = {
                "goal": ["前面聊了问题"], "constraints_preferences": [],
                "progress": {"done": [], "in_progress": [], "blocked": []},
                "key_decisions": [], "next_steps": [], "critical_context": [],
            }
            return json.dumps(summary_payload, ensure_ascii=False)
        return "好的"

    def count(self):
        return sum(1 for r in self.roles if r == "compaction")


async def wait_bg(app, timeout=10.0):
    end = time.monotonic() + timeout
    while app.agent.compaction._compacting:
        assert time.monotonic() < end, "后台压缩没收尾"
        await asyncio.sleep(0.02)


# ---------- 切点（pi findCutPoint） ----------

def _row(message_id, role, content="", hidden=False, tool_calls=None):
    import json

    return {"message_id": message_id, "role": role, "content": content, "tool_calls": json.dumps(tool_calls) if tool_calls else None,
            "meta": json.dumps({"hidden": True}) if hidden else "{}", "name": None, "created_at": 0.0}


def test_cut_point_lands_on_visible_user_and_keeps_tool_exchange():
    rows = [
        _row("u0", "user", "早前" * 200), _row("a0", "assistant", "回答" * 200),
        _row("u1", "user", "查一下"), _row("a1", "assistant", "", tool_calls=[{"id": "c1", "type": "function", "function": {"name": "web.search", "arguments": "{}"}}]),
        _row("t1", "tool", "结果" * 300), _row("a1b", "assistant", "查到了" * 50),
        _row("h2", "user", "系统提醒", hidden=True), _row("u2", "user", "再问" * 20), _row("a2", "assistant", "好" * 20),
    ]
    # 从最新往前累加到 keep_recent 停在工具结果附近：往后找最近一条非隐藏用户发言（u2），不切在工具交互中间、不落在隐藏的 h2
    cut = find_cut_point(rows, keep_recent_tokens=500, last_allowed_index=7)
    assert cut == 7 and rows[cut]["message_id"] == "u2"
    # 累加停在 u1 之前：切在 u1，工具调用和结果整组留在保留区
    cut = find_cut_point(rows, keep_recent_tokens=900, last_allowed_index=7)
    assert rows[cut]["message_id"] == "u1"


def test_cut_point_none_when_history_fits_or_only_one_long_turn():
    short = [_row("u0", "user", "你好"), _row("a0", "assistant", "嗨")]
    assert find_cut_point(short, keep_recent_tokens=10000, last_allowed_index=0) is None  # 全部都在保留量以内
    one_turn = [_row("u0", "user", "开始"), _row("a0", "assistant", "", tool_calls=[{"id": "c", "type": "function", "function": {"name": "x", "arguments": "{}"}}]),
                _row("t0", "tool", "很长" * 2000), _row("a1", "assistant", "完成")]
    assert find_cut_point(one_turn, keep_recent_tokens=100, last_allowed_index=0) is None  # 只有一个超长回合：不切进本轮，不压


async def test_no_compaction_without_legal_cut(app, fake_llm, monkeypatch):
    """超过 trigger 但只有一个超长回合（没有合法切点）：不压，不调模型，交给请求前裁剪。"""
    st = app.session_store
    st.add_message("main", "user", "帮我整理", created_at=1000.0)
    for i in range(6):
        st.add_message("main", "assistant", "整理中" * 200, created_at=1001.0 + i)
    _settle(app, "main")
    set_budget(monkeypatch, trigger=_tokens(app) - 10, keep_recent=100)
    n = len(fake_llm.calls)
    assert await app.agent.maybe_compact("main") is None
    assert len(fake_llm.calls) == n and app.db.one("SELECT COUNT(*) AS n FROM compactions")["n"] == 0


# ---------- 触发 ----------

async def test_trigger_by_tokens(app, fake_llm, monkeypatch):
    """按 measure 的 token 数判：不超过 trigger 不压，超过就压，并且按 keep_recent 留下最近的原文。"""
    _fill(app, 8, 120)
    Slow(fake_llm, delay=0)
    tokens = _tokens(app)
    set_budget(monkeypatch, trigger=tokens, keep_recent=300)
    assert await app.agent.maybe_compact("main") is None  # 等于 trigger：不压
    set_budget(monkeypatch, trigger=tokens - 1, keep_recent=300)
    info = await app.agent.maybe_compact("main", background=True)
    assert info and info["compacted"] > 0
    kept = [r for r in app.session_store.history("main", limit=100) if r["role"] != "user" or "[早前对话摘要]" not in r["content"]]
    assert kept and kept[0]["role"] == "user" and kept[0]["content"].startswith("问题")  # 保留区从一条用户发言开始


async def test_turn_does_not_wait_for_compaction(app, fake_llm, monkeypatch):
    """超 trigger 但没到 hard：用户这一轮先入库、先调主模型，不等压缩；压缩在回合收尾后后台做。"""
    _fill(app, 8, 120)
    tokens = _tokens(app)
    set_budget(monkeypatch, trigger=tokens - 100, hard=tokens * 10)
    slow = Slow(fake_llm, delay=2.0)
    t0 = time.monotonic()
    first_chat = {}
    orig = slow.hook

    async def hook(msgs):
        if fake_llm.calls[-1]["role"] == "chat" and "t" not in first_chat:
            first_chat["t"] = time.monotonic() - t0
        await orig(msgs)

    fake_llm.hook = hook
    r = await app.agent.run_turn("新问题", session_id="main")
    assert r["status"] == "done"
    assert first_chat["t"] < 1.5, f"主模型等了 {first_chat['t']:.2f}s：回合开头在等压缩"
    await wait_bg(app, 15)
    assert slow.count() == 1 and app.db.one("SELECT COUNT(*) AS n FROM compactions")["n"] == 1
    done = [p for p in _payloads(app, "delta.compaction_done") if p.get("compacted")]
    assert done[-1]["trigger"] == "turn_end"


async def test_hard_limit_still_compacts_synchronously(app, fake_llm, monkeypatch):
    """上下文超过 hard：回合开头照旧先压。"""
    _fill(app, 10, 120)
    tokens = _tokens(app)
    set_budget(monkeypatch, trigger=tokens // 4, hard=tokens // 2)
    slow = Slow(fake_llm, delay=0.05)
    await app.agent.run_turn("新问题", session_id="main")
    chat_i = [i for i, c in enumerate(fake_llm.calls) if c["role"] == "chat"][0]
    assert any(c["role"] == "compaction" for c in fake_llm.calls[:chat_i])
    # 只压一次：要压的历史放不下摘要模型的 input_max 时按设计分段逐段增量摘要，摘要模型调用次数 = 段数，不等于压缩次数
    assert app.db.one("SELECT COUNT(*) AS n FROM compactions")["n"] == 1
    assert any(p.get("trigger") == "turn_start" for p in _payloads(app, "delta.compaction_started"))


async def test_failed_compaction_retries_next_time_without_cooldown(app, fake_llm, monkeypatch):
    """失败后退避/熔断：连续失败不再每轮死磕，退避窗口过后或手动强制成功后照常写库。"""
    from pam.turn import turn_compaction

    _fill(app, 8, 120)
    set_budget(monkeypatch, trigger=_tokens(app) - 100, keep_recent=300)
    slow = Slow(fake_llm, delay=0.01, fail=True)
    first = await app.agent.maybe_compact("main", background=True)
    assert first["failed"] and first["compacted"] == 0
    assert app.db.kv_get("compaction_failed_at:main") is None
    second = await app.agent.maybe_compact("main", background=True)
    assert second is None and slow.count() == 1  # 退避窗口内：不再每轮调摘要模型
    monkeypatch.setattr(turn_compaction, "FAILURE_BACKOFF_BASE_S", 0.0)
    monkeypatch.setattr(turn_compaction, "FAILURE_CIRCUIT_OPEN_S", 0.0)
    app.agent.compaction._failures.clear()
    slow.fail = False
    info = await app.agent.maybe_compact("main", background=True)
    assert info["compacted"] > 0 and app.db.one("SELECT COUNT(*) AS n FROM compactions")["n"] == 1


async def test_compaction_runs_at_idle_tier_for_both_steps(app, fake_llm):
    """flush 与摘要都按闲时档。"""
    from pam.model import llm

    _fill(app, 8, 120)
    slow = Slow(fake_llm, delay=0.01)
    await app.agent.maybe_compact("main", force=True)
    assert slow.roles == ["flush", "compaction"] and slow.prio == [origins.IDLE, origins.IDLE]
    assert "compaction" not in llm.SHARE_ROLES and "flush" not in llm.SHARE_ROLES


async def test_visible_turn_can_admit_its_own_compaction(app, fake_llm, monkeypatch):
    """前台还在等待时，真实模型门须放行其同步整理，来源仍按闲时规则过滤。"""
    from pam.conf.config import Provider
    from pam.model import llm, model_gate

    gate = model_gate.ModelGate()
    gate.user_active = app.agent.user_turn_active
    monkeypatch.setattr(fake_llm, "gate", gate, raising=False)
    app.job_manager.gate.attach()
    provider = Provider("local", "http://127.0.0.1:1/v1", None, ["*"])
    _fill(app, 8, 120)
    tokens = _tokens(app)
    set_budget(monkeypatch, trigger=tokens - 50, hard=tokens - 10)
    Slow(fake_llm, delay=0)
    admitted = []

    async def check_gate(messages):
        role = fake_llm.calls[-1]["role"]
        if role not in ("flush", "compaction"):
            return

        async def upstream():
            admitted.append((role, gate.user_on(), llm.idle_now(), model_gate.ENTRY.get().prio))

        await gate.run(provider, upstream, prio=model_gate.guess(role))

    fake_llm.hook = check_gate
    result = await asyncio.wait_for(app.agent.run_turn("请继续", session_id="main"), 5)
    assert result["status"] == "done"
    assert {r[0] for r in admitted} == {"flush", "compaction"}
    assert all(visible and idle and prio == origins.DELEGATED for _, visible, idle, prio in admitted)


async def test_summary_module_gets_serialized_rows_and_previous_summary(app, fake_llm, monkeypatch):
    """摘要交给 compaction_summary：上一次的摘要单独传入（不当普通消息再喂一遍），其余按 serialize_rows 一条一项。"""
    calls = []
    install_fake_summary(monkeypatch, make_fake_summary_module(calls))
    st = app.session_store
    st.add_message("main", "user", "[早前对话摘要]\n旧摘要正文", meta={"hidden": True, "compaction": True}, created_at=999.0)
    _fill(app, 4, 60)
    Slow(fake_llm, delay=0)
    info = await app.agent.maybe_compact("main", force=True)
    assert info["compacted"] > 0
    assert calls[-1]["previous_summary"] == "旧摘要正文"
    assert all("旧摘要正文" not in item for item in calls[-1]["items"])
    assert calls[-1]["items"][0].startswith("user: 问题0")


async def test_event_fields(app, fake_llm, monkeypatch):
    """STARTED / DONE 不再带 chars；带 tokens_before、tokens_after、trigger。"""
    _fill(app, 8, 120)
    Slow(fake_llm, delay=0)
    info = await app.agent.maybe_compact("main", force=True)
    started = _payloads(app, "delta.compaction_started")[-1]
    done = _payloads(app, "delta.compaction_done")[-1]
    assert "chars" not in started and started["trigger"] == "manual" and started["tokens_before"] > 0
    assert done == info and done["trigger"] == "manual"
    assert 0 < done["tokens_after"] < done["tokens_before"]
    overflow = await app.agent.compaction.run("main", True, False, trigger="overflow")
    assert overflow is None or overflow["trigger"] == "overflow"


# ---------- 步前同步压 ----------

def _turn_with_tools(app, sid="main"):
    st = app.session_store
    uid = st.add_message(sid, "user", "本轮：帮我查资料", created_at=2000.0)
    st.add_message(sid, "assistant", "", tool_calls=[{"id": "c1", "type": "function", "function": {"name": "web.search", "arguments": "{}"}}], created_at=2001.0)
    st.add_message(sid, "tool", "搜索结果" * 300, tool_call_id="c1", created_at=2002.0)
    st.add_message(sid, "assistant", "", tool_calls=[{"id": "c2", "type": "function", "function": {"name": "web.search", "arguments": "{}"}}], created_at=2003.0)
    st.add_message(sid, "tool", "更多结果" * 300, tool_call_id="c2", created_at=2004.0)
    return uid


async def test_before_step_compacts_only_history_before_turn_input(app, fake_llm, monkeypatch):
    """长回合中途超 trigger：只压本轮输入之前的历史；本轮输入和它的工具交互一条不动。"""
    _fill(app, 6, 120)
    uid = _turn_with_tools(app)
    set_budget(monkeypatch, trigger=_tokens(app) - 100, keep_recent=10 ** 6)  # keep_recent 很大：按它找不到切点时切在本轮输入处
    Slow(fake_llm, delay=0)
    info = await app.agent.compaction.before_step("main", uid)
    assert info and info["trigger"] == "step" and info["compacted"] == 12
    rows = app.db.all("SELECT message_id, role, content, compacted, created_at FROM messages WHERE session_id='main' ORDER BY created_at")
    turn_rows = [r for r in rows if r["created_at"] >= 2000.0]
    assert len(turn_rows) == 5 and all(not r["compacted"] for r in turn_rows)
    still_visible_before_turn = [r for r in rows if r["created_at"] < 2000.0 and not r["compacted"]]
    assert len(still_visible_before_turn) == 1 and still_visible_before_turn[0]["content"].startswith("[早前对话摘要]")


async def test_before_step_noop_below_trigger_or_nothing_before_input(app, fake_llm, monkeypatch):
    _fill(app, 4, 120)
    uid = _turn_with_tools(app)
    set_budget(monkeypatch, trigger=_tokens(app) + 1)
    n = len(fake_llm.calls)
    assert await app.agent.compaction.before_step("main", uid) is None  # 没超 trigger
    other = app.session_store.add_message("side", "user", "第一句" * 500, created_at=3000.0)
    set_budget(monkeypatch, trigger=1)
    assert await app.agent.compaction.before_step("side", other) is None  # 本轮输入之前没有东西
    assert len(fake_llm.calls) == n


# ---------- 并发 ----------

async def test_message_during_background_compaction_is_not_lost(app, fake_llm):
    """压缩进行中又来的消息：不在要压的区间里，不被标成已压缩；摘要和原文不同时出现在历史里。"""
    _fill(app, 8, 120)
    Slow(fake_llm, delay=0.4)
    t = asyncio.create_task(app.agent.maybe_compact("main", force=True, background=True))
    await asyncio.sleep(0.1)
    mid = app.session_store.add_message("main", "user", "压缩期间新来的话", created_at=time.time())
    info = await t
    assert info["compacted"] > 0
    assert app.db.one("SELECT compacted FROM messages WHERE message_id=?", (mid,))["compacted"] in (0, None)
    hist = [m["content"] for m in app.session_store.history("main", limit=1000)]
    assert "压缩期间新来的话" in hist and any("[早前对话摘要]" in c for c in hist)
    assert not any("问题0 " in c for c in hist)


async def test_background_compaction_is_single_flight(app, fake_llm, monkeypatch):
    """同一会话同时只有一次压缩；回合收尾发现还在压就不再起。"""
    _fill(app, 8, 120)
    set_budget(monkeypatch, trigger=_tokens(app) - 100, keep_recent=300)
    slow = Slow(fake_llm, delay=0.4)
    app.agent.compaction.after_turn("main")
    app.agent.compaction.after_turn("main")
    app.agent.compaction.after_turn("main")
    await wait_bg(app)
    assert slow.count() == 1


# ---------- 历史反向游标分页 ----------

def test_compact_rows_pages_past_history_cap_keeps_order_and_same_timestamp(app, monkeypatch):
    """_compact_rows 必须用有限页反向翻页，不能被 history 的 HISTORY_ALL 截断；同 timestamp 按入库顺序，首尾不丢不重。"""
    from pam.chat import session_store
    from pam.turn import turn_compaction

    monkeypatch.setattr(session_store, "HISTORY_ALL", 4)
    monkeypatch.setattr(turn_compaction, "COMPACT_PAGE_SIZE", 3, raising=False)
    st = app.session_store
    for i in range(9):
        mid = f"m{i:02d}"
        if i in (3, 6, 7, 8):  # 最新整页都在排队 + 前一页最早一条在排队
            app.agent.queue.queue_input("main", f"排队{i}", {}, message_id=mid, queued=True, created_at=1000.0)
        else:
            st.add_message("main", "assistant", f"内容{i}", message_id=mid, created_at=1000.0)
    _settle(app, "main", seq=100)
    rows = app.agent.compaction._compact_rows("main")
    assert [r["message_id"] for r in rows] == ["m00", "m01", "m02", "m04", "m05"]
    assert [r["created_at"] for r in rows] == [1000.0] * 5


def test_compact_rows_clear_cut_and_compacted_filter_across_pages(app, monkeypatch):
    """分页读取只保留清空分界点之后的未压缩消息，跨页时同 timestamp 与顺序都不变。"""
    import json

    from pam.chat import session_store
    from pam.turn import turn_compaction

    monkeypatch.setattr(session_store, "HISTORY_ALL", 3)
    monkeypatch.setattr(turn_compaction, "COMPACT_PAGE_SIZE", 2, raising=False)
    st = app.session_store
    for i in range(5):
        st.add_message("main", "user", f"清空前{i}", message_id=f"old{i}", created_at=100.0 + i)
    st.session_patch("main", context=json.dumps({"clear": {"id": "clr_test", "at": 150.0, "t": 150.0}}))
    for i in range(10):
        st.add_message("main", "assistant", f"清空后{i}", message_id=f"new{i:02d}", created_at=200.0 if i < 5 else 200.0 + i)
    st.message_patch_many(["new02", "new07"], compacted=1)
    _settle(app, "main", seq=100)
    rows = app.agent.compaction._compact_rows("main")
    assert [r["message_id"] for r in rows] == ["new00", "new01", "new03", "new04", "new05", "new06", "new08", "new09"]


def test_compact_rows_refuses_to_loop_when_cursor_does_not_advance(app, monkeypatch):
    """游标没前进时必须报错停下，不能无条件 while 死循环。"""
    from pam.turn import turn_compaction

    monkeypatch.setattr(turn_compaction, "COMPACT_PAGE_SIZE", 1, raising=False)
    st = app.session_store
    st.add_message("main", "user", "第一条", message_id="m0", created_at=1.0)
    st.add_message("main", "assistant", "第二条", message_id="m1", created_at=2.0)
    real_history = st.history
    calls = []

    def stuck(self, sid, *, limit=50, before=None, **kw):
        calls.append((limit, before))
        return real_history(sid, limit=1)  # 忽略 before，每次都返回同一页

    monkeypatch.setattr(type(st), "history", stuck)
    with pytest.raises(RuntimeError, match="游标"):
        app.agent.compaction._compact_rows("main")
    assert calls == [(1, None), (1, "m1")]


def test_compact_rows_keeps_snapshot_across_pages_against_concurrent_compaction(app, monkeypatch):
    """继发压缩在翻页间隙提交：同一轮多页读取仍看到同一份快照，下一轮才看到摘要与保留行。"""
    import json
    import sqlite3

    from pam.turn import turn_compaction

    monkeypatch.setattr(turn_compaction, "COMPACT_PAGE_SIZE", 2, raising=False)
    st = app.session_store
    for i in range(1, 5):
        st.add_message("main", "user", f"原文{i}", message_id=f"m{i}", created_at=float(i))
    _settle(app, "main", seq=4)
    real_history = st.history
    injected = False

    def history(*args, **kwargs):
        nonlocal injected
        page = real_history(*args, **kwargs)
        if not injected and len(page) == turn_compaction.COMPACT_PAGE_SIZE:
            injected = True
            conn = sqlite3.connect(app.db.path)
            try:
                with conn:
                    conn.execute("UPDATE messages SET compacted=1 WHERE session_id=? AND message_id IN (?,?,?)", ("main", "m1", "m2", "m3"))
                    conn.execute(
                        "INSERT INTO messages(message_id,session_id,role,content,meta,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                        ("summary35", "main", "user", "[早前对话摘要]\n替代摘要", json.dumps({"hidden": True, "compaction": True}), 3.5, 3.5),
                    )
            finally:
                conn.close()
        return page

    monkeypatch.setattr(st, "history", history)
    first = app.agent.compaction._compact_rows("main")
    assert injected
    assert [r["message_id"] for r in first] == ["m1", "m2", "m3", "m4"]
    second = app.agent.compaction._compact_rows("main")
    assert [r["message_id"] for r in second] == ["summary35", "m4"]


def test_compact_rows_reads_100001_rows_from_real_db(app):
    """实跑 100001 行合成库：只调 _compact_rows，跨过 HISTORY_ALL=100000，第一条 / 最后一条 / 条数都对。"""
    with app.db.write() as c:
        c.executemany(
            "INSERT INTO messages(message_id,session_id,role,content,meta,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            ((f"large{i:06d}", "main", "user" if i % 2 == 0 else "assistant", "", "{}", 1000.0 + i * 0.001, 1000.0 + i * 0.001)
             for i in range(100001)),
        )
    rows = app.agent.compaction._compact_rows("main")
    assert len(rows) == 100001
    assert rows[0]["message_id"] == "large000000"
    assert rows[-1]["message_id"] == "large100000"


# ---------- 旧配置项 ----------

def test_retired_compaction_config_keys_warn_and_are_ignored(tmp_path):
    """线上 config.toml 还写着 [agent] compaction_chars / compaction_keep_recent：告警一次并忽略，不报错、不拒启动。"""
    from pam.conf.config import load_config

    data_dir = tmp_path / "pam"
    load_config(data_dir)
    config_path = data_dir / "config.toml"
    config_path.write_text(config_path.read_text().replace("[agent]\n", "[agent]\ncompaction_chars = 60000\ncompaction_keep_recent = 10\n", 1))
    cfg = load_config(data_dir)
    joined = "\n".join(cfg.config_warnings)
    assert "compaction_chars" in joined and "compaction_keep_recent" in joined and "已移除" in joined
    assert not hasattr(cfg, "compaction_keep_recent")


async def test_local_request_over_budget_compacts_old_history(app, fake_llm, monkeypatch):
    """真实用量低估整包时，压缩旧历史，保留本轮全文并核对流终态。"""
    from pam.model.llm import LLMError
    from pam.model.tokens import estimate_budget, estimate_rows_budget

    sid = "main"
    fake_llm.push("好")
    await app.agent.run_turn("热身", session_id=sid)  # 量系统提示 + 工具定义的实际大小
    assert fake_llm.calls[-1]["role"] == "chat"
    base = estimate_budget(fake_llm.calls[-1]["messages"], fake_llm.calls[-1]["tools"] or None)

    _fill(app, 8, 120)  # 多轮旧历史；时间戳早于热身那一轮，最近助手仍是热身回复
    rows = app.agent.compaction._compact_rows(sid)
    last_assistant = [r for r in rows if r["role"] == "assistant"][-1]
    app.session_store.message_meta_merge(last_assistant["message_id"],
                                         {"usage": {"prompt_tokens": 2, "completion_tokens": 1, "model": app.cfg.model_for("chat")}})
    old_est = estimate_rows_budget(app.agent.compaction._compact_rows(sid))
    hard = base + old_est // 2  # 完整请求（系统提示 + 工具 + 旧历史 + 本轮输入）会超过它；压完只剩摘要 + 本轮输入
    budget = set_budget(monkeypatch, trigger=base, hard=hard, keep_recent=200)
    current = "这轮的新问题：继续说"
    assert app.agent.compaction.measure(sid, app.agent.compaction._compact_rows(sid)) < budget.hard
    proposed_rows = [*app.agent.compaction._compact_rows(sid), {"role": "user", "content": current, "meta": "{}", "created_at": 9e9}]
    assert app.agent.compaction.measure(sid, proposed_rows) < budget.hard  # 真实 usage 很小：加上本轮输入仍低于 hard

    Slow(fake_llm, delay=0)
    real_chat = fake_llm.chat
    rejected = []

    async def chat_over_hard_is_too_long(messages, *, role="chat", tools=None, **kw):
        tokens = estimate_budget(messages, tools or None)
        if tokens > budget.hard:
            rejected.append((role, tokens))
            raise LLMError(f"input about {tokens} tokens / hard {budget.hard}: too long", kind="too_long")
        return await real_chat(messages, role=role, tools=tools, **kw)

    monkeypatch.setattr(fake_llm, "chat", chat_over_hard_is_too_long)

    r = await app.agent.run_turn(current, session_id=sid)
    assert r["status"] == "done", r
    assert rejected and rejected[0][0] == "chat"  # 主轮请求确实被本地完整预算拒发过
    assert app.db.one("SELECT COUNT(*) AS n FROM compactions WHERE session_id=?", (sid,))["n"] == 1  # 只压一次
    rows = app.db.all("SELECT role, content, compacted FROM messages WHERE session_id=? ORDER BY created_at, rowid", (sid,))
    first_old = next(row for row in rows if row["content"].startswith("问题0 "))
    assert first_old["compacted"] == 1  # 首条旧消息被压
    assert any(row["role"] == "user" and row["content"].startswith("[早前对话摘要]") for row in rows)  # 有摘要
    current_rows = [row for row in rows if row["role"] == "user" and row["content"] == current]
    assert len(current_rows) == 1 and current_rows[0]["compacted"] in (0, None)  # 当前输入完整保留
    last_chat = [c for c in fake_llm.calls if c["role"] == "chat"][-1]
    assert any(current in str(m.get("content")) for m in last_chat["messages"])
    assert not [mid for mid, s in app.agent.streams.owners.items() if s.identity["session_id"] == sid]
    starts = [p["message_id"] for p in _payloads(app, "delta.message_start") if p["role"] == "assistant"]
    ends = [p["message_id"] for p in _payloads(app, "delta.message_done") if p["message_id"] in starts]
    assert starts and sorted(ends) == sorted(starts)


async def test_visible_turn_can_wait_for_existing_background_compaction(app, fake_llm, monkeypatch):
    """后台先拿到会话锁，下一条输入跨过硬限。前台等锁时，持锁的整理仍须能过模型门。"""
    from pam.conf.config import Provider
    from pam.model import llm, model_gate

    sid, cp = "main", app.agent.compaction
    gate = model_gate.ModelGate(capacity=lambda _: 4)
    gate.user_active = app.agent.user_turn_active
    monkeypatch.setattr(fake_llm, "gate", gate, raising=False)
    app.job_manager.gate.attach()
    provider = Provider("local", "http://127.0.0.1:1/v1", None, ["*"])
    _fill(app)
    n = _tokens(app)
    budget = set_budget(monkeypatch, trigger=n - 200, hard=n - 10, keep_recent=200)
    Slow(fake_llm, delay=0)
    holder, waiter = asyncio.Event(), asyncio.Event()
    admitted = []
    run = cp.run

    async def observe_run(sid, force, background, **kwargs):
        if not background:
            waiter.set()
        return await run(sid, force, background, **kwargs)

    async def check_gate(messages):
        role = fake_llm.calls[-1]["role"]
        if role not in ("flush", "compaction"):
            return
        holder.set()
        await waiter.wait()

        async def upstream():
            admitted.append((role, gate.user_on(), llm.idle_now()))

        await gate.run(provider, upstream, prio=model_gate.guess(role))

    monkeypatch.setattr(cp, "run", observe_run)
    fake_llm.hook = check_gate
    cp.after_turn(sid)
    tasks = [cp._compacting[sid]]
    try:
        await asyncio.wait_for(holder.wait(), 5)
        assert cp._locks[sid].locked()
        text = "下一条合成请求" * 6
        mid = app.session_store.add_message(sid, "user", text)
        assert budget.hard < n
        tasks.append(asyncio.create_task(app.agent.run_turn(text, session_id=sid, input_message_id=mid)))
        _, pending = await asyncio.wait(tasks, timeout=5)
        assert not pending, "前台等压缩锁，后台整理仍在等前台回合结束"
        assert tasks[1].result()["status"] == "done"
    finally:
        waiter.set()
        gate.user_active = lambda: False
        gate.wake_all()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert {role for role, _, _ in admitted} == {"flush", "compaction"}
    assert all(visible and idle for _, visible, idle in admitted)
    assert app.db.one("SELECT count(*) AS n FROM compactions WHERE session_id=?", (sid,))["n"] == 1
    assert app.db.one("SELECT content, compacted FROM messages WHERE message_id=?", (mid,)) == {"content": text, "compacted": 0}
    assert not any(s.identity["session_id"] == sid for s in app.agent.streams.owners.values())
