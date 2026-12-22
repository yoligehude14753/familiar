"""T-121：会话归档器（`.familiar/sessions/sess_<id>.jsonl` + `index.json` + L3 脱敏 + 超限分片）。

验收口径对齐 §4.2 T-121：原文不摘要（长对话逐字保留）、工具参数里的 `sk-live-` 变成 `hsurr:` 替身、
超长会话按 `part n/m` 正确分片、索引五件套（id/it_id/visibility/summary/bytes）对得上磁盘。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from pam.iteration.archiver import (
    BULK_BYTES,
    archive_path,
    archive_session,
    file_stem,
    index_path,
    read_index,
    redact_tool_args,
)
from pam.project import service
from pam.store.db import DB
from pam.team import store as team_store

NOW = time.time()


# ---------------------------------------------------------------- 夹具


@pytest.fixture()
def db(tmp_path: Path) -> DB:
    d = DB(tmp_path / "pam.db")
    team_store.ensure_schema(d, at=NOW)
    yield d
    d.close()


@pytest.fixture()
def root(tmp_path: Path, db: DB) -> Path:
    base = tmp_path / "项目A"
    base.mkdir()
    service.create_project(db, base, name="某项目", kind="finance", owner_member="mem_zhangsan")
    return base


def add_session(db: DB, session_id: str, *, context: dict | None = None, summary: str = "", title: str = "") -> None:
    with db.write() as cx:
        cx.execute(
            "INSERT INTO sessions(session_id,kind,title,context,summary,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (session_id, "main", title, json.dumps(context or {}), summary, NOW, NOW),
        )


def add_message(db: DB, session_id: str, role: str, content: str = "", *, tool_calls=None,
                tool_call_id: str | None = None, name: str | None = None, at: float | None = None) -> str:
    mid = f"{session_id}_m{time.time_ns()}"
    with db.write() as cx:
        cx.execute(
            "INSERT INTO messages(message_id,session_id,role,content,tool_calls,tool_call_id,name,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (mid, session_id, role, content, json.dumps(tool_calls) if tool_calls is not None else None,
             tool_call_id, name, at if at is not None else NOW, at if at is not None else NOW),
        )
    return mid


def call(name: str, args: dict, call_id: str = "c1") -> list[dict]:
    return [{"id": call_id, "function": {"name": name, "arguments": json.dumps(args)}}]


def lines_of(path: Path) -> list[dict]:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


# ---------------------------------------------------------------- 1. 行结构


def test_meta_first_end_last_and_kinds(db: DB, root: Path) -> None:
    add_session(db, "sess_01", context={"project_id": "prj_x"}, summary="一次对话")
    add_message(db, "sess_01", "user", "把毛利率补上")
    add_message(db, "sess_01", "assistant", "好的")
    path = archive_session(db, "sess_01", root)

    rows = lines_of(path)
    assert rows[0]["kind"] == "meta", "首行必须是 meta"
    assert rows[0]["part"] == "1/1"
    assert rows[0]["schema"] == 1
    assert [r["kind"] for r in rows[1:-1]] == ["msg", "msg"]
    assert rows[-1]["kind"] == "end"
    assert rows[-1]["messages"] == 2
    assert rows[0]["session_id"] == "sess_01"
    assert rows[0]["summary"] == "一次对话"


def test_original_text_is_not_summarized(db: DB, root: Path) -> None:
    long_text = "毛利率同比变动的原因需要按产品拆分，" * 40
    add_session(db, "sess_02")
    add_message(db, "sess_02", "user", long_text)
    path = archive_session(db, "sess_02", root)
    rows = lines_of(path)
    assert rows[1]["text"] == long_text, "归档是原文，不许摘要/截断"


def test_tool_result_line_keeps_target_result(db: DB, root: Path) -> None:
    add_session(db, "sess_03")
    add_message(db, "sess_03", "assistant", "", tool_calls=call("file.read", {"path": "a.md"}),
                tool_call_id="c1", name="file.read")
    add_message(db, "sess_03", "tool", "文件内容", tool_call_id="c1", name="file.read")
    rows = lines_of(archive_session(db, "sess_03", root))
    kinds = [(r["kind"], r.get("target")) for r in rows[1:-1]]
    assert ("tool", "call") in kinds
    assert ("tool", "result") in kinds


# ---------------------------------------------------------------- 2. L3 脱敏


def test_tool_args_secret_becomes_surrogate(db: DB, root: Path) -> None:
    add_session(db, "sess_04")
    add_message(db, "sess_04", "assistant", "", tool_calls=call("file.write", {
        "path": "交付物/回复.md", "api_key": "sk-live-9f8e7d6c5b4a", "password": "p@ssw0rd",
    }))
    path = archive_session(db, "sess_04", root)
    text = path.read_text(encoding="utf-8")
    assert "sk-live-" not in text, "工具参数里的密钥必须已换成替身（Case 4 C4-E 的同一口径）"
    assert "p@ssw0rd" not in text
    tool = next(r for r in lines_of(path) if r["kind"] == "tool")
    assert str(tool["args"]["api_key"]).startswith("hsurr:")
    assert str(tool["args"]["password"]).startswith("hsurr:")
    assert tool["args"]["path"] == "交付物/回复.md", "非凭据参数原样保留"


def test_message_body_secret_is_kept_raw(db: DB, root: Path) -> None:
    add_session(db, "sess_05")
    add_message(db, "sess_05", "user", "我的密钥是 sk-live-abcdef123456")
    rows = lines_of(archive_session(db, "sess_05", root))
    body = next(r for r in rows if r["kind"] == "msg")
    assert "sk-live-abcdef123456" in body["text"], "L2 正文归敏感闸裁决，归档器不改写原文"


def test_minimal_redact_rules_without_shared_gate() -> None:
    out = redact_tool_args({"authorization": "Bearer abc", "note": "key=sk-live-0123456789"}, gate=object())
    assert out["authorization"].startswith("hsurr:")
    assert "sk-live-" not in out["note"]


# ---------------------------------------------------------------- 3. 索引


def test_index_has_five_fields_and_disk_bytes(db: DB, root: Path) -> None:
    add_session(db, "sess_06", context={"project_id": "prj_x", "visibility": "team"}, summary="补毛利率")
    add_message(db, "sess_06", "user", "去做")
    path = archive_session(db, "sess_06", root, it_id="it_0007")
    entry = read_index(root)["sessions"]["sess_06"]
    assert entry["id"] == "sess_06"
    assert entry["it_id"] == "it_0007"
    assert entry["visibility"] == "team"
    assert entry["summary"] == "补毛利率"
    assert entry["bytes"] == path.stat().st_size
    assert index_path(root).name == "index.json"


def test_index_survives_broken_json(db: DB, root: Path) -> None:
    index_path(root).write_text("{坏掉的", encoding="utf-8")
    add_session(db, "sess_07")
    add_message(db, "sess_07", "user", "hi")
    archive_session(db, "sess_07", root)
    assert "sess_07" in read_index(root)["sessions"]


# ---------------------------------------------------------------- 4. 分片


def test_long_session_is_split_by_part(db: DB, root: Path) -> None:
    add_session(db, "sess_08")
    for i in range(30):
        add_message(db, "sess_08", "user", f"第 {i} 段：毛利率说明" + "啊" * 60, at=NOW + i)
    first = archive_session(db, "sess_08", root, bulk_bytes=2048)
    parts = sorted((root / ".familiar" / "sessions").glob("sess_08.part*.jsonl"))
    assert len(parts) > 1, "超 BULK_BYTES 必须分片"
    total_msgs = 0
    for index, part in enumerate(parts, start=1):
        rows = lines_of(part)
        assert rows[0]["kind"] == "meta"
        assert rows[0]["part"] == f"{index}/{len(parts)}"
        assert rows[-1]["kind"] == "end"
        assert rows[-1]["part"] == f"{index}/{len(parts)}"
        total_msgs += sum(1 for r in rows if r["kind"] == "msg")
        assert part.stat().st_size <= 2048, "单片不得超过上限"
    assert total_msgs == 30, "分片后消息一条不丢"
    assert first == parts[0]


def test_short_session_has_single_file_without_part_suffix(db: DB, root: Path) -> None:
    add_session(db, "sess_09")
    add_message(db, "sess_09", "user", "短")
    path = archive_session(db, "sess_09", root)
    assert path.name == "sess_09.jsonl"
    assert path.stat().st_size < BULK_BYTES
    assert not list((root / ".familiar" / "sessions").glob("sess_09.part*.jsonl"))


def test_rearchive_shorter_removes_stale_parts(db: DB, root: Path) -> None:
    add_session(db, "sess_10")
    for i in range(10):
        add_message(db, "sess_10", "user", "内容" * 80, at=NOW + i)
    archive_session(db, "sess_10", root, bulk_bytes=1024)
    assert len(list((root / ".familiar" / "sessions").glob("sess_10.part*.jsonl"))) > 1
    archive_session(db, "sess_10", root, bulk_bytes=BULK_BYTES)
    assert not list((root / ".familiar" / "sessions").glob("sess_10.part*.jsonl")), "变短后旧分片要清掉"
    assert (root / ".familiar" / "sessions" / "sess_10.jsonl").exists()


# ---------------------------------------------------------------- 5. 路径与错误


def test_file_stem_does_not_double_prefix(root: Path) -> None:
    assert file_stem("sess_02") == "sess_02"
    assert file_stem("02") == "sess_02"
    assert archive_path(root, "sess_02").name == "sess_02.jsonl"
    assert archive_path(root, "abc/../x").name.startswith("sess_")


def test_missing_session_raises_value_error(db: DB, root: Path) -> None:
    with pytest.raises(ValueError):
        archive_session(db, "sess_nope", root)
