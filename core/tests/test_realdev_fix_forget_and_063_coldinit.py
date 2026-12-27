from __future__ import annotations

import importlib
import json
import sqlite3
import time

from conftest import FakeLLM, close_app

from pam.app import App
from pam.mem.forget import PLAN_KV
from pam.store import tables as tb
from pam.store.db import dumps, new_id, now
from pam.tasking import forget_card


def test_cold_init_single_content_backup_completes_without_hang(tmp_path):
    data_dir = tmp_path / "pam"
    first = App.open(data_dir, llm=FakeLLM())
    legacy_meta = {
        "input": {"via": "click"},
        "card_do": "template",
        "card_data": "卡片正文",
        "_run": {"queued": True, "origin": "idea", "idea_id": "idea1", "extra_system": "选中的灵感"},
    }
    existing_run = {"steer": True, "steer_turn": "turn_A", "llm_kind": "chat.main"}
    try:
        first.session_store.add_message("main", "user", "好", meta=legacy_meta, message_id="m_cold_legacy")
        with first.db.write() as c:
            c.execute(
                "INSERT INTO hybrid_inputs(message_id,session_id,text,meta,status,created_at,run,sort_order,was_queued)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                ("m_cold_legacy", "main", "好", dumps(legacy_meta), "queued", 10.0, dumps(existing_run), 10.0, 1),
            )
        first.db.kv_del("migration.single_content.v1")
    finally:
        close_app(first)

    started = time.monotonic()
    second = App.open(data_dir, llm=FakeLLM())
    elapsed = time.monotonic() - started
    try:
        assert elapsed < 5.0, f"cold init took {elapsed:.1f}s"
        assert second.db.kv_get("migration.single_content.v1") == "done"
        row = second.db.one("SELECT text, meta, run, status FROM hybrid_inputs WHERE message_id='m_cold_legacy'")
        assert row["status"] == "queued"
        assert "好" in row["text"] and "卡片正文" in row["text"] and "选中的灵感" in row["text"]
        assert not {"card_do", "card_data", "_run"} & set(json.loads(row["meta"]))
        merged_run = json.loads(row["run"])
        assert all(merged_run.get(k) == v for k, v in existing_run.items())
        assert merged_run["queued"] is True and merged_run["origin"] == "idea" and merged_run["idea_id"] == "idea1"
        message = second.db.one("SELECT content, meta FROM messages WHERE message_id='m_cold_legacy'")
        assert message["content"] == row["text"]
        assert not {"card_do", "card_data", "_run"} & set(json.loads(message["meta"]))
        backups = sorted((second.db.path.parent / "backups").glob("pre-upgrade-*.db"))
        assert backups
        with sqlite3.connect(backups[-1]) as backup:
            assert backup.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            saved = backup.execute("SELECT text, meta, run FROM hybrid_inputs WHERE message_id='m_cold_legacy'").fetchone()
            assert saved[0] == "好" and json.loads(saved[2]) == existing_run
            assert "卡片正文" in json.loads(saved[1])["card_data"]
    finally:
        close_app(second)


def test_forget_scrubs_messages_meta_reasoning_and_keeps_other_keys(app):
    term = "蓝莓馅饼"
    meta = {
        "model": "fake-model",
        "step": 2,
        "origin": "chat",
        "cmid": "cm_meta_reasoning",
        "hidden": False,
        "compaction": False,
        "runtime": "chat",
        "reasoning": [
            {"id": "r1", "text": f"想到{term}的细节", "summary": "保留摘要", "started_at": 1, "ended_at": 2},
        ],
        "nested": {"lines": [f"第一行\n第二行提到{term}\n第三行"], "keep": ["保留"]},
    }
    app.session_store.add_message("main", "assistant", "普通回答", meta=meta, message_id="m_meta_reasoning")
    app.session_store.add_message("main", "assistant", "另一条回答", meta={"hidden": True}, message_id="m_raw_meta")
    with app.db.write() as c:
        c.execute("UPDATE messages SET meta=? WHERE message_id=?", (f"raw text mentioning {term}", "m_raw_meta"))

    out = app.forget.execute([term])

    assert out["verified_clean"] is True
    assert out["residue"] == []
    assert out["errors"] == []
    parsed = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id='m_meta_reasoning'")["meta"])
    assert term not in json.dumps(parsed, ensure_ascii=False)
    assert parsed["model"] == "fake-model" and parsed["step"] == 2 and parsed["origin"] == "chat"
    assert parsed["cmid"] == "cm_meta_reasoning" and parsed["hidden"] is False and parsed["compaction"] is False
    assert parsed["runtime"] == "chat"
    assert parsed["reasoning"][0]["id"] == "r1" and parsed["reasoning"][0]["summary"] == "保留摘要"
    assert parsed["reasoning"][0]["text"] == ""
    assert parsed["nested"]["keep"] == ["保留"]
    assert parsed["nested"]["lines"] == ["第一行\n第三行"]
    raw_meta = app.db.one("SELECT meta FROM messages WHERE message_id='m_raw_meta'")["meta"]
    assert term not in (raw_meta or "")


def test_hook_tables_contract_keeps_messages_meta_explicitly_covered():
    hook_tables = {name: table for name, table in tb.all_tables().items() if table.on_hit == "hook"}
    assert {"messages", "compactions", "todos", "sessions", "hybrid_inputs"} <= set(hook_tables)
    for name, table in hook_tables.items():
        assert table.hook, f"{name}: on_hit=hook needs a hook"
        mod, _, fn = table.hook.partition(":")
        assert callable(getattr(importlib.import_module(mod), fn)), f"{name}: {table.hook}"
    messages = tb.TABLES["messages"]
    assert messages.hook == "pam.chat.sessions:forget"
    assert "meta" in messages.text_cols


async def test_forget_card_events_payload_has_no_literal_topic(app):
    term = "蓝莓馅饼"
    app.ws.write("MEMORY.md", f"# MEMORY\n\n- 喜欢{term}\n- 养了一只猫\n")
    app.session_store.add_message("main", "user", f"我想聊聊{term}")
    plan_id = new_id("pl")
    app.db.kv_set(PLAN_KV + plan_id, dumps({"terms": [term], "sid": "main", "created_at": now() - 10}))
    made = app.presentations.create(forget_card.KIND, {
        "plan_id": plan_id,
        "topic": term,
        "status": "pending",
        "categories": [{"key": "chat", "count": 1, "items": [{"text": term, "sensitive": False}]}],
        "followups": False,
        "block": True,
        "expires_at": int((now() + 3600) * 1000),
    }, "main")
    pid = made["presentation_id"]
    seen: list[dict] = []
    app.bus.observe(lambda ev: seen.append(ev) if ev.get("event") == "delta.presentation"
                    and (ev.get("payload") or {}).get("presentation_id") == pid else None)

    state = forget_card.decide(app, pid, "forget")

    assert state["status"] == "forgotten" and state["verified_clean"] is True and state["residue"] == []
    leaked = app.db.all("SELECT payload FROM events WHERE CAST(payload AS TEXT) LIKE ?", (f"%{term}%",))
    assert leaked == []
    durable = app.db.all("SELECT payload FROM events WHERE type='delta.presentation'"
                         " AND json_extract(payload,'$.presentation_id')=?", (pid,))
    assert durable
    for row in durable:
        payload = json.loads(row["payload"])
        assert "data" not in payload
        assert payload["presentation_id"] == pid and payload["kind"] == "forget"
        assert term not in row["payload"]
    live = [ev["payload"] for ev in seen if (ev["payload"].get("state") or {}).get("status") == "forgotten"]
    assert live and live[-1]["state"]["verified_clean"] is True
    assert live[-1]["data"]["topic"] == term
