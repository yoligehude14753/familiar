# chat.history 在超长会话上的回归（性能根因修复）：
# 2,000 条消息（工具调用 + 卡片 + 密钥）逐页取完，核对顺序 / 遮盖与封存 / 卡片 / has_more 完全一致，
# 且每页只取一次已知密钥快照、卡片查询不超过 5 次。
import asyncio
import json

from pam.base import steplabel
from pam.entry.rpc import Rpc
from pam.guard import safety


CYCLES = 500
SEED_SECRET = "tvly-regression-secret-0123456789"
STASH_SECRET = "sk-proj-AbCdEfGhIjKlMnOpQrStUv123456"
LIMIT = 50


async def test_massive_session_history_is_exact_and_batched(app, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", SEED_SECRET)
    sid = app.session_store.main_session_id()
    expected_ref = safety.SECRET_REF.search(app.redactor.redact(f"key {STASH_SECRET}")).group(0)
    assert app.redactor.reveal(expected_ref) == STASH_SECRET
    masked = app.redactor.mask_text(SEED_SECRET)

    rows = []
    pres = []
    expected_messages = []
    seq = 0
    for i in range(CYCLES):
        user_id, step_id, tool_id, answer_id = (f"u-{i:04d}", f"a-step-{i:04d}", f"t-{i:04d}", f"a-{i:04d}")
        base_t = 10_000.0 + i * 10
        query = f"{SEED_SECRET} {STASH_SECRET} {i}"
        calls = [{"id": f"call-{i:04d}", "type": "function",
                  "function": {"name": "web_search", "arguments": json.dumps({"query": query}, ensure_ascii=False)}}]
        rows.extend([
            (user_id, sid, "user", f"问题 {i}", None, None, None, "{}", base_t, base_t, seq + 1),
            (step_id, sid, "assistant", "", json.dumps(calls, ensure_ascii=False), None, user_id, "{}", base_t + 1, base_t + 1, seq + 2),
            (tool_id, sid, "tool", f'{{"ok": {i}}}', None, f"call-{i:04d}", None, '{"status":"ok"}', base_t + 2, base_t + 2, seq + 3),
            (answer_id, sid, "assistant", f"回答 {i}", None, None, user_id, "{}", base_t + 3, base_t + 3, seq + 4),
        ])
        seq += 4
        step_card = {"presentation_id": f"wgt_{i * 3 + 1:012x}", "kind": "file", "message_id": step_id,
                     "data": {"title": f"文件 {i}"}, "state": {}, "created_at": base_t + 1.2}
        answer_file = {"presentation_id": f"wgt_{i * 3 + 2:012x}", "kind": "file", "message_id": answer_id,
                       "data": {"title": f"结果 {i}"}, "state": {"opened": True}, "created_at": base_t + 3.5}
        answer_option = {"presentation_id": f"wgt_{i * 3 + 3:012x}", "kind": "option", "message_id": answer_id,
                         "data": {"prompt": f"选一个 {i}", "options": [{"text": "甲"}, {"text": "乙"}]},
                         "state": {}, "created_at": base_t + 3.1}
        for card in (step_card, answer_file, answer_option):
            pres.append((card["presentation_id"], card["kind"], json.dumps(card["data"], ensure_ascii=False), sid,
                         card["message_id"], json.dumps(card["state"], ensure_ascii=False), card["created_at"], card["created_at"], 0))
        expected_query = f"{masked} {expected_ref} {i}"
        expected_messages.extend([
            {"message_id": user_id, "role": "user", "text": f"问题 {i}", "tools": [], "presentations": []},
            {"message_id": answer_id, "role": "assistant", "text": f"回答 {i}",
             "tools": [{"tool_call_id": f"call-{i:04d}", "name": "web_search", "status": "ok", "summary": f'{{"ok": {i}}}',
                        "args": {"query": expected_query}, "web": {"kind": "search", "query": expected_query},
                        "label": steplabel.label("web_search", {"query": expected_query}, status="ok",
                                                 web={"kind": "search", "query": expected_query}, lang="zh")}],
             "presentations": [step_card, answer_file, answer_option]},
        ])
    with app.db.write() as c:
        c.executemany(
            "INSERT INTO messages(message_id,session_id,role,content,tool_calls,tool_call_id,reply_to,meta,created_at,updated_at,session_seq)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        c.executemany(
            "INSERT INTO presentations(presentation_id,kind,data,session_id,message_id,state,created_at,updated_at,state_seq)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            pres,
        )
        c.execute("UPDATE sessions SET next_message_seq=? WHERE session_id=?", (seq + 1, sid))

    real_values = app.redactor.values
    value_calls = []

    def counting_values():
        value_calls.append(1)
        return real_values()

    monkeypatch.setattr(app.redactor, "values", counting_values)
    real_all = app.db.all
    pres_queries = []

    def counting_all(sql, args=()):
        if "FROM presentations" in " ".join(sql.split()):
            pres_queries.append(sql)
        return real_all(sql, args)

    monkeypatch.setattr(app.db, "all", counting_all)

    rpc = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    pages = []
    before = None
    for _ in range(30):
        v0, p0 = len(value_calls), len(pres_queries)
        params = {"session_id": sid, "limit": LIMIT, **({"before": before} if before else {})}
        page = await rpc.call("chat.history", params)
        assert len(value_calls) - v0 <= 2, f"values() 每页调用 {len(value_calls) - v0} 次"
        assert len(pres_queries) - p0 <= 5, f"presentations 查询每页 {len(pres_queries) - p0} 次"
        pages.append(page)
        if not page["has_more"]:
            break
        before = page["messages"][0]["message_id"]
    else:
        raise AssertionError("分页没有结束")

    assert all(page["has_more"] for page in pages[:-1]) and pages[-1]["has_more"] is False
    flat = [m for page in reversed(pages) for m in page["messages"]]
    assert [m["message_id"] for m in flat] == [m["message_id"] for m in expected_messages]
    assert [m["text"] for m in flat] == [m["text"] for m in expected_messages]
    assert [m["role"] for m in flat] == [m["role"] for m in expected_messages]

    for got, want in zip(flat, expected_messages):
        assert len(got["presentations"]) == len(want["presentations"])
        for card, expected in zip(got["presentations"], want["presentations"]):
            assert {k: card[k] for k in ("presentation_id", "kind", "data", "state", "attached_to")} == {
                "presentation_id": expected["presentation_id"], "kind": expected["kind"], "data": expected["data"],
                "state": expected["state"], "attached_to": expected["message_id"]}
        if want["role"] == "assistant":
            assert got["tools"] == want["tools"]
            assert SEED_SECRET not in json.dumps(got, ensure_ascii=False)
            assert STASH_SECRET not in json.dumps(got, ensure_ascii=False)
            assert expected_ref in got["tools"][0]["label"] and masked in got["tools"][0]["label"]
        else:
            assert got["tools"] == [] and got["presentations"] == []


def test_describe_pathless_attachment_in_compaction_summary():
    from pam.ingest import uploads
    from pam.turn import compaction_summary

    att = {"file_id": "upl_no_path_01", "name": "notes.txt", "mime": "text/plain", "size": 512, "kind": "file"}
    zh = uploads.describe(att, "zh")
    en = uploads.describe(att, "en")
    assert "notes.txt" in zh and "路径" not in zh
    assert "notes.txt" in en and "path " not in en
    items = compaction_summary.serialize_rows(
        [{"role": "user", "content": "请整理附件", "meta": json.dumps({"attachments": [att]})}],
        "zh",
        uploads.describe,
    )
    assert len(items) == 1 and "notes.txt" in items[0]


def test_forget_vacuums_btree_split_slack_on_both_dbs(tmp_path):
    from pam.app import App

    home = tmp_path / "home"
    home.mkdir()
    app = App.open(home)
    canary = "SECRET_BTREE_SLACK_CANARY_7741"
    try:
        with app.db.write() as c:
            for i in range(60):
                payload = json.dumps({"text": f"ev {i} {canary}" if i < 20 else f"ev {i} normal " + ("x" * 160), "preview": f"p {canary}" if i < 20 else "ok"})
                c.execute("INSERT INTO events(type, payload, ts, session_id) VALUES(?,?,?,?)", ("delta.message_done", payload, 1790000000.0 + i, "main"))
        with app.agent_db.write() as ac:
            for i in range(250):
                ref = f"file:///synthetic/s_{i:04d}.jsonl#{canary}" if i % 10 == 0 else f"file:///synthetic/s_{i:04d}.jsonl#normal"
                oid = f"obs_slack_{i:04d}"
                ac.execute(
                    "INSERT INTO agent_observations(id, source, kind, raw_ref, entities, content_hash, observed_at, created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (oid, "agent.codex", "session_summary", ref, "[]", f"h_{i}", 1790000000.0 + i, 1790000000.0 + i),
                )
                ac.execute("INSERT INTO agent_observation_bodies(obs_id, text) VALUES(?,?)", (oid, f"body {i} {canary}" if i % 10 == 0 else f"body {i}"))
        res = app.forget.topic([canary], block=True)
        assert res["verified_clean"] is True
        app.db.close()
        app.agent_db.close()
        needle = canary.encode("utf-8")
        assert (home / "pam.db").read_bytes().count(needle) == 0
        assert (home / "agent_sessions.db").read_bytes().count(needle) == 0
    finally:
        for attr in ("db", "agent_db"):
            obj = getattr(app, attr, None)
            if obj is not None:
                try:
                    obj.close()
                except OSError:
                    pass
