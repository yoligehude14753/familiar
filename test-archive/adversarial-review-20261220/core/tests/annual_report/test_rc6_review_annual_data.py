"""RC6 第二轮年报数据侧回归：W18 / W20 / W23 / W24。

全部在 tmp_path 上造盘与假宿主，不读真实家目录、不联网；验证读取前权限过滤、
隐私范围指纹、逻辑来源 effective 决策、项目身份事实与逐轮用量证据。
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from pam.agent_ingest import sources
from pam.annual_report import census, familiar_context as fc, scan_cache, semantics
from pam.annual_report.parsers import jsonl_generic

TZ_NAME = "Asia/Shanghai"
TZ = ZoneInfo(TZ_NAME)
YEAR = 2026
NOW = "2026-12-16T12:00:00+08:00"


def _sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", NOW)
    kept = tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES", kept)
    return home


def _usage(inp: int = 100, out: int = 20, cached: int = 0) -> dict:
    return {"input_tokens": inp, "cache_read_input_tokens": cached,
            "cache_creation_input_tokens": 0, "output_tokens": out}


def _claude_row(kind: str, local_iso: str, *, session: str, cwd: str, text: str = "",
                usage: dict | None = None, model: str = "claude-sonnet-4-6", message_id: str = "") -> dict:
    row = {"type": kind, "timestamp": f"{local_iso}.000Z", "cwd": cwd, "sessionId": session,
           "entrypoint": "cli", "isSidechain": False}
    message: dict = {"role": kind}
    if message_id:
        message["id"] = message_id
    if kind == "assistant":
        message["model"] = model
        message["content"] = [{"type": "text", "text": "处理完了"}]
        if usage is not None:
            message["usage"] = usage
    else:
        message["content"] = text
    row["message"] = message
    return row


def _claude_file(home: Path, slug: str, session: str, rows: list[dict]) -> Path:
    path = home / ".claude" / "projects" / slug / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _write_cursor_transcript(home: Path, session: str, text: str) -> Path:
    path = home / ".cursor" / "projects" / session / "agent-transcripts" / session / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"role": "user", "timestamp": "2026-03-02T10:00:05Z", "model": "claude-sonnet-4-6",
         "message": {"content": [{"type": "text", "text": text}]}},
        {"role": "assistant", "timestamp": "2026-03-02T10:00:06Z", "model": "claude-sonnet-4-6",
         "message": {"content": [{"type": "text", "text": "好的"}]}},
    ]
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


def _write_cursor_db(home: Path, session: str, text: str) -> Path:
    path = home / "Library/Application Support/Cursor/User/globalStorage/state.vscdb"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS cursorDiskKV(key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        conn.execute("INSERT INTO cursorDiskKV VALUES(?,?)",
                     (f"composerData:{session}", json.dumps({"createdAt": "2026-03-02T10:00:05Z", "name": "聊天"})))
        conn.execute("INSERT INTO cursorDiskKV VALUES(?,?)",
                     (f"bubbleId:{session}:b1", json.dumps({"type": 1, "text": text,
                                                           "timingInfo": {"clientStartTime": "2026-03-02T10:00:05Z"}})))
        conn.execute("INSERT INTO cursorDiskKV VALUES(?,?)",
                     (f"bubbleId:{session}:b2", json.dumps({"type": 2, "text": "好的",
                                                           "timingInfo": {"clientStartTime": "2026-03-02T10:00:06Z"}})))
        conn.commit()
    finally:
        conn.close()
    return path


def _full_ctx(**changes) -> fc.FamiliarContext:
    base = fc.FamiliarContext(
        blocked_dirs=(), forgotten=(), sources_enabled=(), sources_disabled=(),
        ingest_all_off=False, source_policy_unresolved=(), source_policy_blocked=(),
    )
    return replace(base, **changes)


def _scan(home: Path, **kw) -> dict:
    return census.scan(home=home, year=YEAR, tz=TZ_NAME, workers=1, cache=kw.pop("cache", False), **kw)


# ---------------------------------------------------------------- W18：读取前权限过滤 / 缓存

@pytest.mark.parametrize("mode", ["disabled-source", "blocked-path", "all-off", "policy-blocked"])
def test_w18_known_forbidden_files_never_call_parser_or_cache(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    authorized = _claude_file(home, "ok", "ok1", [
        _claude_row("user", "2026-03-01T10:00:00", session="ok1", cwd=str(home / "work/ok"),
                    text="AUTHORIZED_DATA"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="ok1", cwd=str(home / "work/ok"),
                    usage=_usage()),
    ])
    forbidden: list[Path] = []
    if mode == "disabled-source":
        forbidden.append(_write_cursor_transcript(home, "cur1", "CURSOR_OFF_SECRET"))
        forbidden.append(_write_cursor_db(home, "cur1", "CURSOR_DB_OFF_SECRET"))
        ctx = _full_ctx(sources_disabled=("cursor", "cursor_db"), sources_enabled=("agent.claude_code",))
    elif mode == "blocked-path":
        blocked_dir = home / ".claude" / "projects" / "blocked"
        forbidden.append(_claude_file(home, "blocked", "secret1", [
            _claude_row("user", "2026-03-02T10:00:00", session="secret1", cwd=str(home / "work/visible"),
                        text="BLOCKED_PATH_SECRET"),
            _claude_row("assistant", "2026-03-02T10:00:01", session="secret1", cwd=str(blocked_dir),
                        usage=_usage()),
        ]))
        ctx = _full_ctx(blocked_dirs=(str(blocked_dir),), sources_enabled=("agent.claude_code",))
    else:
        if mode == "all-off":
            ctx = _full_ctx(ingest_all_off=True)
        else:
            ctx = _full_ctx(source_policy_blocked=("claude",))

    parser_calls: list[Path] = []
    real_parse = census.parse_file

    def parse_spy(source, path, **kw):
        parser_calls.append(Path(path))
        return real_parse(source, path, **kw)

    cache_calls: list[Path] = []
    store_calls: list[Path] = []
    real_get = scan_cache.get_or_parse
    real_store = scan_cache.store

    def get_spy(cache, *args, **kw):
        cache_calls.append(Path(kw["path"]))
        return real_get(cache, *args, **kw)

    def store_spy(cache, *args, **kw):
        store_calls.append(Path(kw["path"]))
        return real_store(cache, *args, **kw)

    monkeypatch.setattr(census, "parse_file", parse_spy)
    monkeypatch.setattr(scan_cache, "get_or_parse", get_spy)
    monkeypatch.setattr(scan_cache, "store", store_spy)

    data = census.scan(home=home, year=YEAR, tz=TZ_NAME, workers=1, ctx=ctx, cache=True)
    allowed_expected = mode not in ("all-off", "policy-blocked")
    expected_parser = {authorized} if allowed_expected else set()
    assert set(parser_calls) == expected_parser, (mode, parser_calls)
    assert set(cache_calls) == expected_parser, (mode, cache_calls)
    assert not (set(parser_calls) & set(forbidden))
    assert not (set(cache_calls) & set(forbidden))
    if not allowed_expected:
        assert store_calls == []
        assert data["scan"]["cache_hit"] == 0 and data["scan"]["cache_miss"] == 0
        assert not scan_cache.cache_path(Path(tmp_path / "pam-home")).exists()
    else:
        assert set(store_calls) == {authorized}
        payloads = "".join(con[4] for con in _cache_rows(tmp_path))
        assert "AUTHORIZED_DATA" in payloads
        for marker in ("CURSOR_OFF_SECRET", "CURSOR_DB_OFF_SECRET", "BLOCKED_PATH_SECRET"):
            assert marker not in payloads
    assert data["sessions"]["total"] == (1 if allowed_expected else 0)
    if mode == "disabled-source":
        assert data["scan"]["skipped_sources"] == 2
    if mode == "blocked-path":
        assert data["scan"]["blocked_sessions"] == 1


def _cache_rows(tmp_path: Path) -> list[tuple]:
    db = scan_cache.cache_path(Path(tmp_path / "pam-home"))
    if not db.exists():
        return []
    scan_cache._forget(db)
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT source_id, path, year, schema_ver, payload FROM scan_cache").fetchall()
    finally:
        con.close()


def test_w18_cwd_only_blocked_is_post_filtered_without_caching_its_content(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    blocked_root = home / "work" / "secret-project"
    authorized = _claude_file(home, "ok", "ok1", [
        _claude_row("user", "2026-03-01T10:00:00", session="ok1", cwd=str(home / "work/ok"),
                    text="AUTHORIZED_CACHE"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="ok1", cwd=str(home / "work/ok"),
                    usage=_usage()),
    ])
    hidden = _claude_file(home, "visible-slug", "hidden1", [
        _claude_row("user", "2026-03-02T10:00:00", session="hidden1", cwd=str(blocked_root),
                    text="BLOCKED_CWD_SECRET"),
        _claude_row("assistant", "2026-03-02T10:00:01", session="hidden1", cwd=str(blocked_root),
                    usage=_usage()),
    ])
    ctx = _full_ctx(blocked_dirs=(str(blocked_root),), sources_enabled=("agent.claude_code",))
    parser_calls: list[Path] = []
    real_parse = census.parse_file
    monkeypatch.setattr(census, "parse_file", lambda source, path, **kw: (
        parser_calls.append(Path(path)) or real_parse(source, path, **kw)))
    data = census.scan(home=home, year=YEAR, tz=TZ_NAME, workers=1, ctx=ctx, cache=True)
    assert set(parser_calls) == {authorized, hidden}, "cwd 只有解析后才知道，仍须解析后屏蔽"
    assert data["sessions"]["total"] == 1 and data["scan"]["blocked_sessions"] == 1
    payloads = "".join(row[4] for row in _cache_rows(tmp_path))
    assert "AUTHORIZED_CACHE" in payloads
    assert "BLOCKED_CWD_SECRET" not in payloads


def test_w18_existing_cache_row_for_newly_blocked_cwd_is_purged(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    blocked_root = home / "work" / "secret-project"
    hidden = _claude_file(home, "visible-slug", "hidden1", [
        _claude_row("user", "2026-03-02T10:00:00", session="hidden1", cwd=str(blocked_root),
                    text="OLD_CACHE_SECRET"),
        _claude_row("assistant", "2026-03-02T10:00:01", session="hidden1", cwd=str(blocked_root),
                    usage=_usage()),
    ])
    warm = census.scan(home=home, year=YEAR, tz=TZ_NAME, workers=1, ctx=None, cache=True)
    assert warm["sessions"]["total"] == 1
    assert "OLD_CACHE_SECRET" in "".join(row[4] for row in _cache_rows(tmp_path))

    ctx = _full_ctx(blocked_dirs=(str(blocked_root),), sources_enabled=("agent.claude_code",))
    blocked = census.scan(home=home, year=YEAR, tz=TZ_NAME, workers=1, ctx=ctx, cache=True)
    assert blocked["sessions"]["total"] == 0 and blocked["scan"]["blocked_sessions"] == 1
    rows = _cache_rows(tmp_path)
    assert rows == []
    assert str(hidden) not in "".join(str(row[1]) for row in rows)


# ---------------------------------------------------------------- W18：隐私范围指纹

def test_w18_privacy_scope_fingerprint_is_stable_sensitive_and_metadata(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    digest_none = census.privacy_scope_fingerprint(None)
    assert len(digest_none) == 64 and all(ch in "0123456789abcdef" for ch in digest_none)
    assert digest_none == census.privacy_scope_fingerprint(None)
    ctx_a = _full_ctx(
        blocked_dirs=("/secret/z", "/secret/a"), forgotten=("term-b", "term-a"),
        sources_enabled=("agent.claude_code",), sources_disabled=("cursor_db", "cursor"),
        source_policy_unresolved=("codex",), source_policy_blocked=("antigravity",),
    )
    ctx_b = _full_ctx(
        blocked_dirs=("/secret/a", "/secret/z"), forgotten=("term-a", "term-b"),
        sources_enabled=("agent.claude_code",), sources_disabled=("cursor", "cursor_db"),
        source_policy_unresolved=("codex",), source_policy_blocked=("antigravity",),
    )
    fa = census.privacy_scope_fingerprint(ctx_a)
    assert len(fa) == 64 and fa == census.privacy_scope_fingerprint(ctx_b)
    assert fa != digest_none
    assert "/secret" not in fa and "term-a" not in fa
    variants = [
        _full_ctx(**{**ctx_a.__dict__, "blocked_dirs": ("/secret/other",)}),
        _full_ctx(**{**ctx_a.__dict__, "forgotten": ("term-c",)}),
        _full_ctx(**{**ctx_a.__dict__, "sources_disabled": ("cursor",)}),
        _full_ctx(**{**ctx_a.__dict__, "ingest_all_off": True}),
        _full_ctx(**{**ctx_a.__dict__, "source_policy_unresolved": ("claude",)}),
        _full_ctx(**{**ctx_a.__dict__, "source_policy_blocked": ("gemini",)}),
    ]
    assert len({fa, *(census.privacy_scope_fingerprint(v) for v in variants)}) == len(variants) + 1

    home = _sandbox(tmp_path, monkeypatch)
    _claude_file(home, "ok", "ok1", [
        _claude_row("user", "2026-03-01T10:00:00", session="ok1", cwd=str(home / "work/ok"),
                    text="干净的年度记录"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="ok1", cwd=str(home / "work/ok"),
                    usage=_usage()),
    ])
    data = census.scan(home=home, year=YEAR, tz=TZ_NAME, workers=1, ctx=ctx_a, cache=False)
    assert data["scan"]["privacy_fingerprint"] == fa
    assert "/secret" not in json.dumps(data["scan"], ensure_ascii=False)
    usage = census.scan_usage(ctx_a)
    assert usage["privacy_fingerprint"] == fa


# ---------------------------------------------------------------- W20：effective 来源决策

def test_w20_ingest_state_follows_effective_policy_not_stale_parser_rows(
        monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {"source": "cursor", "read_enabled": False},
        {"source": "agent.cursor_db", "read_enabled": 0},
    ]
    app = SimpleNamespace(ingest=SimpleNamespace(on=lambda: True, sources=lambda: list(rows)), db=object())
    fake_policy = SimpleNamespace(agent_for_source=lambda s: "cursor" if s in (
        "cursor", "cursor_db", "agent.cursor", "agent.cursor_db") else None)

    monkeypatch.setattr(fc, "_source_policy", lambda _app, _rows: (
        fake_policy, {"cursor": {"read": True, "status": "resolved", "reason": "user_confirmed"}}))
    enabled, disabled, all_off, unresolved, blocked = fc._ingest_state(app)
    assert enabled == ("cursor", "agent.cursor_db")
    assert "cursor" not in disabled and "cursor_db" not in disabled
    assert all_off is False and unresolved == () and blocked == ()

    monkeypatch.setattr(fc, "_source_policy", lambda _app, _rows: (
        fake_policy, {"cursor": {"read": False, "status": "resolved", "reason": "user_confirmed"}}))
    enabled, disabled, all_off, unresolved, blocked = fc._ingest_state(app)
    assert enabled == ()
    assert {"cursor", "cursor_db"} <= set(disabled)
    assert all_off is True and unresolved == () and blocked == ()

    monkeypatch.setattr(fc, "_source_policy", lambda _app, _rows: (
        fake_policy, {"cursor": {"read": False, "status": "conflict", "reason": "sources_disagree"}}))
    enabled, disabled, all_off, unresolved, blocked = fc._ingest_state(app)
    assert enabled == () and {"cursor", "cursor_db"} <= set(disabled)
    assert "cursor" in unresolved and "cursor" not in blocked

    monkeypatch.setattr(fc, "_source_policy", lambda _app, _rows: (
        fake_policy, {"cursor": {"read": False, "status": "blocked", "reason": "policy_unreadable"}}))
    enabled, disabled, all_off, unresolved, blocked = fc._ingest_state(app)
    assert enabled == () and {"cursor", "cursor_db"} <= set(disabled)
    assert "cursor" in blocked and "cursor" not in unresolved


# ---------------------------------------------------------------- W23：项目身份

def _write_project_json(root: Path, project_id: str, name: str) -> Path:
    path = root / ".familiar" / "project.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "project_id": project_id, "name": name}, ensure_ascii=False),
                    encoding="utf-8")
    return path


def test_w23_file_registry_add_rename_delete_changes_fingerprint(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    root = home / "work" / "atlas"
    root.mkdir(parents=True)
    _claude_file(home, "atlas", "a1", [
        _claude_row("user", "2026-04-01T10:00:00", session="a1", cwd=str(root), text="修构建脚本"),
        _claude_row("assistant", "2026-04-01T10:00:01", session="a1", cwd=str(root), usage=_usage()),
    ])
    base_data = _scan(home)
    base_fp = base_data["projects"]["registry_fingerprint"]
    assert len(base_fp) == 64 and str(root) not in base_fp
    assert census.registry_fingerprint(home=home, cached=base_data) == base_fp
    assert str(root) in census._cached_review_cwds(base_data)
    assert str(root) not in json.dumps(base_data["scan"], ensure_ascii=False), "复核事实不直接暴露原始路径"
    assert str(root) not in json.dumps(base_data, ensure_ascii=False), "公开 census 字段不直接暴露原始路径"

    project_file = _write_project_json(root, "prj_atlas", "Atlas")
    added_fresh = census.registry_fingerprint(home=home, cached=base_data)
    assert added_fresh != base_fp, "新增 project.json 必须改变登记指纹"
    added = _scan(home)
    assert added["projects"]["top"][0]["name"] == "Atlas"
    assert added["projects"]["registry_fingerprint"] == added_fresh
    assert census.registry_fingerprint(home=home, cached=added) == added_fresh

    _write_project_json(root, "prj_atlas", "Atlas Renamed")
    renamed_fresh = census.registry_fingerprint(home=home, cached=added)
    assert renamed_fresh != added_fresh, "改名必须改变登记指纹"
    renamed = _scan(home)
    assert renamed["projects"]["top"][0]["name"] == "Atlas Renamed"
    assert census.registry_fingerprint(home=home, cached=renamed) == renamed["projects"]["registry_fingerprint"]

    project_file.unlink()
    deleted_fresh = census.registry_fingerprint(home=home, cached=renamed)
    assert deleted_fresh != renamed["projects"]["registry_fingerprint"], "删除必须改变登记指纹"
    deleted = _scan(home)
    assert deleted["projects"]["count"] == 0
    assert census.registry_fingerprint(home=home, cached=deleted) == deleted["projects"]["registry_fingerprint"]


class _ReadOnlyDB:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def all(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(r) for r in self._conn.execute(sql, tuple(params or ())).fetchall()]


def _write_work_graph(db_path: Path, nodes: list[tuple[str, str, float]],
                      links: list[tuple[str, str, int]]) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript("""
        CREATE TABLE work_nodes(node_id TEXT PRIMARY KEY, name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]',
          what TEXT NOT NULL DEFAULT '', name_from TEXT NOT NULL DEFAULT '', made_by TEXT NOT NULL DEFAULT 'model',
          status TEXT NOT NULL DEFAULT 'active', merged_into TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE work_links(child_kind TEXT NOT NULL, child_id TEXT NOT NULL, parent_id TEXT NOT NULL DEFAULT '',
          basis TEXT NOT NULL DEFAULT 'model', evidence TEXT NOT NULL DEFAULT '{}', main INTEGER NOT NULL DEFAULT 0,
          created_at REAL NOT NULL, ended_at REAL, PRIMARY KEY(child_kind, child_id, parent_id));
        """)
        for node_id, name, created in nodes:
            conn.execute("INSERT INTO work_nodes(node_id,name,made_by,status,created_at,updated_at) "
                         "VALUES(?,?,?,?,?,?)", (node_id, name, "user", "active", created, created))
        for child, parent, main in links:
            conn.execute("INSERT INTO work_links(child_kind,child_id,parent_id,basis,main,created_at) "
                         "VALUES('dir',?,?,?,?,?)", (child, parent, "user", main, 1.0))
        conn.commit()
    finally:
        conn.close()


def test_w23_work_graph_preserves_device_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    db_path = home / ".pam" / "pam.db"
    _write_work_graph(
        db_path,
        [("wn_remote", "Remote Repo", 2.0), ("wn_local", "Local Repo", 1.0)],
        [("node:remote:/code/repo", "wn_remote", 1), ("/code/repo", "wn_local", 1)],
    )
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        app = SimpleNamespace(cfg=SimpleNamespace(data_dir=str(tmp_path / "data")),
                              db=_ReadOnlyDB(conn),
                              ingest=SimpleNamespace(on=lambda: True, sources=lambda: []))
        ctx = fc.collect(app)
    finally:
        conn.close()
    confirmed = {item["project_id"]: item for item in ctx.confirmed_projects}
    assert confirmed["work_graph:wn_remote"]["roots"] == ["node:remote:/code/repo"]
    assert confirmed["work_graph:wn_local"]["roots"] == ["/code/repo"]

    _claude_file(home, "repo", "r1", [
        _claude_row("user", "2026-04-02T10:00:00", session="r1", cwd="/code/repo", text="修本地仓库"),
        _claude_row("assistant", "2026-04-02T10:00:01", session="r1", cwd="/code/repo", usage=_usage()),
    ])
    data = _scan(home, ctx=ctx)
    assert data["projects"]["count"] == 1
    assert data["projects"]["top"][0]["name"] == "Local Repo"


def test_w23_work_links_main_controls_identity_and_fingerprint(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    db_path = home / ".pam" / "pam.db"
    _write_work_graph(
        db_path,
        [("wn_a", "Project A", 1.0), ("wn_b", "Project B", 1.0)],
        [("/work/shared", "wn_a", 1), ("/work/shared", "wn_b", 0)],
    )
    _claude_file(home, "shared", "s1", [
        _claude_row("user", "2026-04-03T10:00:00", session="s1", cwd="/work/shared", text="继续共享目录"),
        _claude_row("assistant", "2026-04-03T10:00:01", session="s1", cwd="/work/shared", usage=_usage()),
    ])
    first = _scan(home)
    assert [row["name"] for row in first["projects"]["top"]] == ["Project A"]
    first_fp = first["projects"]["registry_fingerprint"]

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE work_links SET main=CASE WHEN parent_id='wn_b' THEN 1 ELSE 0 END "
                     "WHERE child_kind='dir' AND child_id='/work/shared'")
        conn.commit()
    finally:
        conn.close()
    fresh_fp = census.registry_fingerprint(home=home)
    assert fresh_fp != first_fp, "切换 work_links.main 必须改变登记指纹"
    second = _scan(home)
    assert [row["name"] for row in second["projects"]["top"]] == ["Project B"]
    assert second["projects"]["registry_fingerprint"] == fresh_fp


def test_w23_pi_cross_year_resume_keeps_header_identity_and_session_id(tmp_path: Path) -> None:
    path = tmp_path / "pi-resume.jsonl"
    rows = [
        {"type": "session", "id": "pi-resume-1", "timestamp": "2025-12-31T10:00:00+08:00",
         "cwd": "/work/pi-project", "project": {"id": "pi-proj-1", "name": "Pi Resume Project"}},
        {"type": "message", "timestamp": "2025-12-31T10:00:05+08:00",
         "message": {"role": "user", "content": "去年旧消息"}},
        {"type": "message", "timestamp": "2025-12-31T10:00:06+08:00",
         "message": {"role": "assistant", "modelId": "old-model", "usage": {"input_tokens": 999_999},
                     "content": "旧回答"}},
        {"type": "message", "timestamp": "2026-01-02T10:00:00+08:00",
         "message": {"role": "user", "content": "今年的续聊"}},
        {"type": "message", "timestamp": "2026-01-02T10:00:01+08:00",
         "message": {"role": "assistant", "model": "gpt-5.4",
                     "usage": {"input_tokens": 100, "output_tokens": 20}, "content": "继续处理"}},
    ]
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    parsed = jsonl_generic.parse_pi(sources.BY_ID["pi"], path, year=YEAR, tz=TZ)
    assert len(parsed) == 1
    sess = parsed[0]
    assert sess.session_id == "pi-resume-1"
    assert sess.cwd == "/work/pi-project"
    assert sess.project_identity is not None
    assert sess.project_identity.project_id == "native:pi:pi-proj-1"
    assert sess.project_identity.name == "Pi Resume Project"
    assert sess.project == "Pi Resume Project"
    assert sess.turns == 1 and sess.usage.total == 120
    assert sess.usage.input == 100 and sess.usage.output == 20
    assert sess.model == "gpt-5.4"


def _strict_six_project_census() -> dict:
    rows = []
    for index in range(5):
        rows.append({
            "project_id": f"pam.project:p{index}", "name": f"项目{index}",
            "sessions": 3, "tokens": 1000 - index, "provenance": {
                "kind": "product_registry", "source": "familiar.projects",
                "field": "projects.project_id+projects.name", "record_id": f"p{index}",
            }, "quotes": ["今天继续推进发布和测试。"],
        })
    return {
        "schema": "pam.annual_report.census/1", "year": YEAR, "language": "zh", "empty": False,
        "projects": {"count": 6, "identity_schema": census.PROJECT_IDENTITY_SCHEMA, "top": rows},
        "activity": {
            "busiest_day": {"date": "2026-12-01", "project": "项目0",
                            "text": "今天继续推进发布和测试。"},
            "latest_night": {"date": "2026-12-02", "local_time": "04:00",
                             "project": "项目0", "text": "凌晨还在补回归测试。"},
        },
        "prompt_pool": ["今天继续推进发布和测试。", "凌晨还在补回归测试。"],
    }


def test_w23_semantics_validates_claimed_project_total_against_projects_count() -> None:
    data = _strict_six_project_census()
    assert len(data["projects"]["top"]) == 5 and data["projects"]["count"] == 6

    right = semantics.build(data, call=lambda _p: {
        "busiest_day": {"name": "六个项目并行的发布日"},
        "latest_night": {"name": "六个项目陪我熬到凌晨"},
    })
    assert right["busiest_day"]["name"] == "六个项目并行的发布日"
    assert right["latest_night"]["name"] == "六个项目陪我熬到凌晨"

    wrong = semantics.build(data, call=lambda _p: {
        "busiest_day": {"name": "五个项目并行的发布日"},
        "latest_night": {"name": "五个项目陪我熬到凌晨"},
    })
    assert wrong["busiest_day"]["name"] != "五个项目并行的发布日"
    assert wrong["latest_night"]["name"] != "五个项目陪我熬到凌晨"


# ---------------------------------------------------------------- W24：scan_usage 逐轮证据

def _usage_scan(home: Path) -> dict:
    return census.scan_usage(_full_ctx(sources_enabled=("agent.claude_code",)))


def test_w24_partial_missing_turn_counts_unmetered_and_withholds_full_cost(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    _claude_file(home, "partial", "p1", [
        _claude_row("assistant", "2026-05-01T10:00:00", session="p1", cwd=str(home / "work/p1"),
                    usage=_usage(inp=110_000, out=0), message_id="m1"),
        _claude_row("assistant", "2026-05-01T10:00:05", session="p1", cwd=str(home / "work/p1"),
                    usage=None, message_id="m2"),
    ])
    usage = _usage_scan(home)
    assert usage["sessions"] == 1
    assert usage["unmetered_sessions"] == 1
    assert usage["cost_usd"] is None
    assert usage["tokens_total"] == 110_000
    assert usage["measured_tokens"] == 110_000
    assert usage["agents"][0]["unmetered_sessions"] == 1
    assert usage["agents"][0]["cost_usd"] is None


def test_w24_unknown_model_and_estimated_semantics_preserved(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    _claude_file(home, "unknown", "u1", [
        _claude_row("assistant", "2026-05-02T10:00:00", session="u1", cwd=str(home / "work/u1"),
                    usage=_usage(inp=6_000, out=0), model="totally-unpriced-xyz", message_id="u1"),
    ])
    _write_cursor_transcript(home, "est1", "估算里的真实对话文本")
    usage = _usage_scan(home)
    assert usage["sessions"] == 2
    assert usage["unmetered_sessions"] == 0
    assert usage["unpriced_tokens"] == 6_000
    assert usage["cost_usd"] is None
    assert usage["estimated_tokens"] is not None and usage["estimated_tokens"] > 0
    assert usage["measured_tokens"] == 6_000
    assert any(row["id"] == "cursor" and row["estimated_tokens"] for row in usage["agents"])
