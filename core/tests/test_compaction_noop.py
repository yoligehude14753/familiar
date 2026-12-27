# 回归：线上 main 会话几乎都是主动消息、用户消息很少，压缩只能切在用户消息处 → 旧区间只剩上一次的摘要（replaced=1）。
# 旧行为：每轮都 flush + 压缩一遍摘要（线上 pam chat 因此多花 ~60 秒）；现在没有新内容可压就直接跳过。


from compaction_fakes import set_budget


async def test_no_compaction_when_only_previous_summary_is_old(app, fake_llm, monkeypatch):
    from pam.store import tables

    set_budget(monkeypatch, trigger=500, keep_recent=100)
    st = app.session_store
    t = 1000.0
    st.add_message("main", "user", "[早前对话摘要]\n旧摘要", meta={"hidden": True, "compaction": True}, created_at=t)
    st.add_message("main", "user", "第一个问题", created_at=t + 1)
    for i in range(8):
        st.add_message("main", "assistant", "主动消息" * 40, created_at=t + 2 + i)
    if "settled_turn_seq" in tables.columns_of(app.db, "sessions") and "session_seq" in tables.columns_of(app.db, "messages"):
        with app.db.write() as c:
            c.execute("UPDATE sessions SET settled_turn_seq=(SELECT COALESCE(MAX(session_seq),0) FROM messages WHERE session_id='main') WHERE session_id='main'")
    compactor = app.agent.compaction
    assert compactor.measure("main", compactor._compact_rows("main")) > 500
    n = len(fake_llm.calls)
    assert await app.agent.maybe_compact("main") is None
    assert len(fake_llm.calls) == n  # 没有 flush，也没有 compaction 模型调用
    assert app.db.one("SELECT COUNT(*) AS n FROM compactions")["n"] == 0
