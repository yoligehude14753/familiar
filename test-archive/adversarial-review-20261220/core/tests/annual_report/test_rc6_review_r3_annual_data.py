"""RC6 第三轮年报数据侧回归：R2-01～R2-06。

全部在 tmp_path 合成盘面，不读取真实用户源文件；覆盖统一路径身份、Claude 多目录来源、
遗忘时间窗/整句语义、发现阶段剪枝、旧解析缓存升级与跨年/登记边界。
"""
from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from pam.agent_ingest import sources
from pam.annual_report import census, familiar_context as fc, parsers, rpc, scan_cache
from pam.annual_report.parsers import claude, jsonl_generic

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


def _usage(inp: int = 100, out: int = 20) -> dict:
    return {"input_tokens": inp, "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0, "output_tokens": out}


def _claude_row(kind: str, local_iso: str, *, session: str, cwd: str, text: str = "",
                usage: dict | None = None, model: str = "claude-sonnet-4-6",
                message_id: str = "") -> dict:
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


def _write_project_json(root: Path, project_id: str, name: str) -> Path:
    path = root / ".familiar" / "project.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "project_id": project_id, "name": name}, ensure_ascii=False),
                    encoding="utf-8")
    return path


def _full_ctx(**changes) -> fc.FamiliarContext:
    base = fc.FamiliarContext(
        blocked_dirs=(), forgotten=(), sources_enabled=(), sources_disabled=(),
        ingest_all_off=False, source_policy_unresolved=(), source_policy_blocked=(),
    )
    return replace(base, **changes)


def _scan(home: Path, **kw) -> dict:
    return census.scan(home=home, year=YEAR, tz=TZ_NAME, workers=1, cache=kw.pop("cache", False), **kw)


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


# ---------------------------------------------------------------- R2-01 路径身份 / 权限 / 指纹

def test_r2_01_root_symlink_case_share_one_path_identity_and_invalidate_cache(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    work = home / "work"
    allowed = work / "allowed"
    real = work / "Secret Real"
    allowed.mkdir(parents=True)
    real.mkdir(parents=True)
    alias = work / "alias-secret"
    alias.symlink_to(real, target_is_directory=True)
    (real / "nested").mkdir()

    root_ctx = _full_ctx(blocked_dirs=("/",), sources_enabled=("agent.claude_code",))
    plain_ctx = _full_ctx(sources_enabled=("agent.claude_code",))
    assert root_ctx.allows_path(str(allowed / "a.txt")) is False
    assert census._tidy_cwd("/") == "/"
    assert census._under_blocked(str(allowed), ("/",)) is True
    assert fc._under_blocked(str(allowed), ("/",)) is True
    assert census.privacy_scope_fingerprint(root_ctx) != census.privacy_scope_fingerprint(plain_ctx)

    # 经软链别名/大小写访问真实目录，在所有入口都按同一真实目录身份屏蔽。
    real_ctx = _full_ctx(blocked_dirs=(str(real),), sources_enabled=("agent.claude_code",))
    alias_ctx = _full_ctx(blocked_dirs=(str(alias),), sources_enabled=("agent.claude_code",))
    upper_ctx = _full_ctx(blocked_dirs=(str(real).upper(),), sources_enabled=("agent.claude_code",))
    for path in (str(real / "nested" / "file.txt"), str(alias / "nested" / "file.txt"),
                 str(alias / "nested" / "file.txt").upper()):
        assert real_ctx.allows_path(path) is False
        assert census._under_blocked(path, (str(real),)) is True
        assert fc._under_blocked(path, (str(alias),)) is True
    fp_real = census.privacy_scope_fingerprint(real_ctx)
    # 传统一被路径屏蔽，但配置原文（real vs symlink alias）保留为不同指纹：新增 alias 限制必须使旧复用失效。
    assert census.privacy_scope_fingerprint(alias_ctx) != fp_real
    assert census.privacy_scope_fingerprint(upper_ctx) == fp_real
    assert fp_real != census.privacy_scope_fingerprint(plain_ctx)

    # 冷扫后切到别名屏蔽：热缓存与 usage 同时失效，受限原话不进入任何落盘缓存。
    session_path = _claude_file(home, "visible", "s1", [
        _claude_row("user", "2026-03-01T10:00:00", session="s1", cwd=str(real / "nested"),
                    text="SECRET_REAL_DIR_TEXT"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="s1", cwd=str(real / "nested"),
                    usage=_usage(60, 60), message_id="m1"),
    ])
    warm = _scan(home, cache=True)
    assert warm["sessions"]["total"] == 1 and warm["tokens"]["total"] == 120
    assert "SECRET_REAL_DIR_TEXT" in str(_cache_rows(tmp_path))

    # 用大小写不同的仓库路径访问同一个真实目录，cwd 与文件路径都按别名判定。
    blocked_alias = str(alias).swapcase() if str(alias).lower() != str(alias).upper() else str(alias)
    hot = _scan(home, ctx=_full_ctx(blocked_dirs=(blocked_alias,), sources_enabled=("agent.claude_code",)),
                cache=True)
    assert hot["sessions"]["total"] == 0 and hot["tokens"]["total"] == 0
    assert hot["scan"]["blocked_sessions"] >= 1
    assert "SECRET_REAL_DIR_TEXT" not in json.dumps(hot, ensure_ascii=False)
    rows = _cache_rows(tmp_path)
    assert rows == [] and str(session_path) not in str(rows)

    usage = census.scan_usage(alias_ctx)
    assert usage["sessions"] == 0 and usage["tokens_total"] is None
    assert usage["privacy_fingerprint"] == census.privacy_scope_fingerprint(alias_ctx)


# ---------------------------------------------------------------- R2-02 同一会话多目录

@pytest.mark.parametrize("order", ["allowed-first", "blocked-first"])
def test_r2_02_claude_activity_provenance_splits_scoped_directories(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: str) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    allowed = home / "work" / "allowed"
    secret = home / "work" / "secret"
    allowed.mkdir(parents=True)
    secret.mkdir(parents=True)
    allowed_rows = [
        _claude_row("user", "2026-03-01T10:00:00", session="mix1", cwd=str(allowed),
                    text="ALLOWED_PART_TEXT"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="mix1", cwd=str(allowed),
                    usage=_usage(40, 20), message_id="a1"),
    ]
    blocked_rows = [
        _claude_row("user", "2026-03-01T10:00:02", session="mix1", cwd=str(secret),
                    text="BLOCKED_PART_SECRET"),
        _claude_row("assistant", "2026-03-01T10:00:03", session="mix1", cwd=str(secret),
                    usage=_usage(40, 20), message_id="b1"),
    ]
    rows = allowed_rows + blocked_rows if order == "allowed-first" else blocked_rows + allowed_rows
    path = _claude_file(home, "visible-slug", "mix1", rows)

    parsed = claude.parse(sources.BY_ID["claude"], path, year=YEAR, tz=TZ)
    assert isinstance(parsed, list) and len(parsed) == 2
    assert {s.cwd for s in parsed} == {str(allowed), str(secret)}
    for session in parsed:
        assert set(session.activity_cwds) == {session.cwd}
        if session.cwd == str(allowed):
            assert session.user_texts == ["ALLOWED_PART_TEXT"]
            assert session.usage.total == 60
        else:
            assert session.user_texts == ["BLOCKED_PART_SECRET"]
            assert session.usage.total == 60

    ctx = _full_ctx(blocked_dirs=(str(secret),), sources_enabled=("agent.claude_code",))
    data = _scan(home, ctx=ctx, cache=True)
    blob = json.dumps(data, ensure_ascii=False)
    assert data["sessions"]["total"] == 1
    assert data["tokens"]["total"] == 60
    assert data["scan"]["blocked_sessions"] == 1
    assert "ALLOWED_PART_TEXT" in blob
    assert "BLOCKED_PART_SECRET" not in blob
    payloads = "".join(str(row[4]) for row in _cache_rows(tmp_path))
    assert "ALLOWED_PART_TEXT" in payloads and "BLOCKED_PART_SECRET" not in payloads

    # 已有缓存（无屏蔽时写入两个来源段）在新屏蔽下必须剔除受限段并清掉旧行。
    warm = _scan(home, cache=False)
    assert warm["sessions"]["total"] == 2 and warm["tokens"]["total"] == 120
    scan_cache.store(scan_cache.cache_path(Path(tmp_path / "pam-home")), source_id="claude", path=path,
                     year=YEAR, sessions=parsed)
    assert "BLOCKED_PART_SECRET" in "".join(str(row[4]) for row in _cache_rows(tmp_path))
    after = _scan(home, ctx=ctx, cache=True)
    assert after["tokens"]["total"] == 60 and after["sessions"]["total"] == 1
    assert "BLOCKED_PART_SECRET" not in str(_cache_rows(tmp_path))


def test_r2_02_missing_cwd_after_mixed_directories_is_conservatively_dropped(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    allowed = home / "work" / "allowed"
    secret = home / "work" / "secret"
    allowed.mkdir(parents=True)
    secret.mkdir(parents=True)
    rows = [
        _claude_row("user", "2026-03-01T10:00:00", session="amb1", cwd=str(allowed), text="VISIBLE_BEFORE_SWITCH"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="amb1", cwd=str(allowed),
                    usage=_usage(10, 10), message_id="m1"),
        _claude_row("user", "2026-03-01T10:00:02", session="amb1", cwd=str(secret), text="SECRET_KNOWN_CWD"),
        # 切换之后缺失 cwd：无法可靠判定来源，整场保守拒读，不能把任何一段送去下游。
        _claude_row("user", "2026-03-01T10:00:03", session="amb1", cwd="", text="AMBIGUOUS_UNKNOWN_CWD"),
        _claude_row("assistant", "2026-03-01T10:00:04", session="amb1", cwd="",
                    usage=_usage(80, 20), message_id="m2"),
    ]
    _claude_file(home, "amb", "amb1", rows)
    ctx = _full_ctx(blocked_dirs=(str(secret),), sources_enabled=("agent.claude_code",))
    data = _scan(home, ctx=ctx, cache=True)
    blob = json.dumps(data, ensure_ascii=False)
    for marker in ("VISIBLE_BEFORE_SWITCH", "SECRET_KNOWN_CWD", "AMBIGUOUS_UNKNOWN_CWD"):
        assert marker not in blob
        assert marker not in str(_cache_rows(tmp_path))
    assert data["sessions"]["total"] == 0 and data["tokens"]["total"] == 0
    assert data["scan"]["blocked_sessions"] >= 1


# ---------------------------------------------------------------- R2-03 遗忘时间窗 / 整句 / 坏配置

def _forget_app(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "pam.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
    CREATE TABLE forget_block(term TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
      exclude TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL DEFAULT 0);
    CREATE TABLE forget_tombstones(tombstone_id TEXT PRIMARY KEY, kind TEXT NOT NULL,
      term TEXT NOT NULL DEFAULT '', claim_id TEXT, created_at REAL, released_at REAL);
    """)
    return data_dir, conn


class _ReadOnlyDB:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def all(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(row) for row in self._conn.execute(sql, tuple(params or ())).fetchall()]


def _forget_ctx(data_dir: Path, conn: sqlite3.Connection) -> fc.FamiliarContext:
    app = SimpleNamespace(
        cfg=SimpleNamespace(data_dir=str(data_dir)),
        db=_ReadOnlyDB(conn),
        ingest=SimpleNamespace(on=lambda: True, sources=lambda: []),
    )
    return fc.host_context(app)


def test_r2_03_release_window_excludes_and_cross_punctuation_use_snapshot(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    data_dir, conn = _forget_app(tmp_path)
    conn.execute("INSERT INTO forget_block(term,label,exclude,created_at) VALUES(?,?,?,?)",
                 ("gamma", "topic", json.dumps(["gammalize"]), 1.0))
    conn.execute("INSERT INTO forget_block(term,label,exclude,created_at) VALUES(?,?,?,?)",
                 ("hello! project", "combo", "[]", 1.0))
    release_ts = datetime(2026, 7, 1, tzinfo=timezone.utc).timestamp()
    conn.execute("INSERT INTO forget_tombstones(tombstone_id,kind,term,claim_id,created_at,released_at) "
                 "VALUES('tb1','term','gamma',NULL,1.0,?)", (release_ts,))
    conn.commit()
    ctx = _forget_ctx(data_dir, conn)
    assert ctx.forgotten == ("gamma", "hello! project")
    assert "gammalize" in ctx.forgotten_excludes
    assert ("gamma", release_ts) in ctx.forgotten_released

    early = datetime(2026, 3, 1, tzinfo=timezone.utc).timestamp()
    late = datetime(2026, 8, 1, tzinfo=timezone.utc).timestamp()
    assert ctx.scrub("三月 gamma 旧句。留下这句。", at=early) == "留下这句。"
    assert ctx.scrub("八月 gamma 新句。", at=late) == "八月 gamma 新句。"
    assert ctx.scrub("八月 gammalize 不是同一个词。", at=early) == "八月 gammalize 不是同一个词。"
    # rpc 对派生材料只传一个参数，按当前材料；显式 at=None 则按未知历史时间保守挡。
    assert ctx.scrub("八月 gamma 新句。") == "八月 gamma 新句。"
    assert ctx.scrub("gamma", at=None) == ""

    combo = "我喜欢 Hello! Project 的新歌。今天天气很好。"
    cleaned = ctx.scrub(combo)
    assert "Hello" not in cleaned and "Project" not in cleaned and "新歌" not in cleaned
    assert cleaned == "今天天气很好。"
    material = rpc._current_material({"prompt_pool": [combo], "nested": {"text": "alpha Hello! Project beta。"}}, ctx)
    assert material == {"prompt_pool": ["今天天气很好。"], "nested": {"text": ""}}

    # 指纹绑定 exclude、released_at 和活跃词的每个变化。
    base_fp = census.privacy_scope_fingerprint(ctx)
    conn.execute("UPDATE forget_tombstones SET released_at=? WHERE tombstone_id='tb1'", (release_ts + 10,))
    conn.commit()
    fp_when = census.privacy_scope_fingerprint(_forget_ctx(data_dir, conn))
    assert fp_when != base_fp
    conn.execute("UPDATE forget_block SET exclude=? WHERE term='gamma'", (json.dumps(["gammalize", "other"]),))
    conn.commit()
    fp_exclude = census.privacy_scope_fingerprint(_forget_ctx(data_dir, conn))
    assert fp_exclude != fp_when
    conn.execute("UPDATE forget_tombstones SET released_at=NULL WHERE tombstone_id='tb1'")
    conn.commit()
    fp_live = census.privacy_scope_fingerprint(_forget_ctx(data_dir, conn))
    assert fp_live not in {base_fp, fp_when, fp_exclude}

    # 端到端：三月旧活动被挡，七月解禁后的八月新活动保留；三月与八月同处一个会话时按每条原话时间判。
    mixed = _claude_file(home, "p", "p1", [
        _claude_row("user", "2026-03-02T10:00:00", session="p1", cwd=str(home / "work/p"),
                    text="OLD_MARCH_MARKER gamma 旧事。"),
        _claude_row("assistant", "2026-03-02T10:00:01", session="p1", cwd=str(home / "work/p"),
                    usage=_usage(10, 5), message_id="m1"),
        _claude_row("user", "2026-08-02T10:00:00", session="p1", cwd=str(home / "work/p"),
                    text="NEW_AUGUST_MARKER gamma 新事。"),
        _claude_row("assistant", "2026-08-02T10:00:01", session="p1", cwd=str(home / "work/p"),
                    usage=_usage(10, 5), message_id="m2"),
    ])
    assert mixed.exists()
    data = _scan(home, ctx=ctx)
    blob = json.dumps(data, ensure_ascii=False)
    assert "OLD_MARCH_MARKER" not in blob
    assert "NEW_AUGUST_MARKER" in blob
    assert any("NEW_AUGUST_MARKER" in text for text in data["prompt_pool"])
    assert "Hello! Project" not in blob
    conn.close()


def test_r2_03_corrupt_blocked_folders_fail_closed_even_null_entry(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "blocked_folders.json").write_text("[null]", encoding="utf-8")
    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=str(data_dir), language="zh"),
                          db=SimpleNamespace(all=lambda *a, **k: []),
                          ingest=SimpleNamespace(on=lambda: True, sources=lambda: []))
    with pytest.raises(fc.PrivacyPolicyUnavailable) as exc:
        fc.collect(app)
    assert exc.value.reason == "blocked_dirs_unreadable"
    with pytest.raises(fc.PrivacyPolicyUnavailable) as exc2:
        fc.host_context(app)
    assert exc2.value.reason == "blocked_dirs_unreadable"
    with pytest.raises(fc.PrivacyPolicyUnavailable) as exc3:
        fc.host_scope(app)
    assert exc3.value.reason == "blocked_dirs_unreadable"

    monkeypatch.setattr(census, "scan", lambda **kw: pytest.fail("坏配置不得进入扫描"))
    out = rpc.generate(app)
    assert out["ok"] is False and out["reason"] == "privacy"
    assert fc.last_failure()["reason"] == "blocked_dirs_unreadable"


# ---------------------------------------------------------------- R2-04 发现阶段剪枝

def test_r2_04_discovery_never_walks_closed_cursor_or_blocked_subtrees(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    allowed_file = _claude_file(home, "ok", "ok1", [
        _claude_row("user", "2026-03-01T10:00:00", session="ok1", cwd=str(home / "work/ok"),
                    text="AUTHORIZED_DISCOVERY"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="ok1", cwd=str(home / "work/ok"),
                    usage=_usage(10, 5), message_id="m1"),
    ])
    cursor_transcript = home / ".cursor/projects/cur/agent-transcripts/cur/cur.jsonl"
    cursor_transcript.parent.mkdir(parents=True, exist_ok=True)
    cursor_transcript.write_text("{}\n", encoding="utf-8")
    cursor_db = home / "Library/Application Support/Cursor/User/globalStorage/state.vscdb"
    cursor_db.parent.mkdir(parents=True, exist_ok=True)
    cursor_db.write_bytes(b"closed-cursor-db")
    cursor_roots = (home / ".cursor", cursor_db)

    blocked_dir = home / ".claude/projects/blocked-subtree"
    blocked_dir.mkdir(parents=True)
    (blocked_dir / "secret.jsonl").write_text("{}\n", encoding="utf-8")
    external_secret = home / "real-secret-outside-source"
    external_secret.mkdir()
    alias_dir = home / ".claude/projects/alias-subtree"
    alias_dir.symlink_to(external_secret, target_is_directory=True)

    events: list[tuple[str, Path]] = []
    real_rglob, real_stat, real_isfile = Path.rglob, Path.stat, Path.is_file
    real_scandir, real_lstat = os.scandir, os.lstat

    def is_under(path: Path, roots: tuple[Path, ...]) -> bool:
        p = os.path.realpath(str(path))
        for root in roots:
            r = os.path.realpath(str(root))
            if p == r or p.startswith(r.rstrip("/") + "/"):
                return True
        return False

    def rglob(self: Path, *a, **k):
        events.append(("rglob", Path(self)))
        return real_rglob(self, *a, **k)

    def stat(self: Path, *a, **k):
        events.append(("stat", Path(self)))
        return real_stat(self, *a, **k)

    def is_file(self: Path, *a, **k):
        events.append(("is_file", Path(self)))
        return real_isfile(self, *a, **k)

    def scandir(path="."):
        events.append(("scandir", Path(path)))
        return real_scandir(path)

    lstat_paths: list[Path] = []

    def lstat(path, *a, **k):
        lstat_paths.append(Path(path))
        return real_lstat(path, *a, **k)

    monkeypatch.setattr(Path, "rglob", rglob)
    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "is_file", is_file)
    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(os, "lstat", lstat)

    ctx = _full_ctx(blocked_dirs=(str(blocked_dir), str(external_secret)),
                    sources_disabled=("cursor", "cursor_db"), sources_enabled=("agent.claude_code",))
    data = _scan(home, ctx=ctx, cache=True)
    assert data["sessions"]["total"] == 1
    assert "AUTHORIZED_DISCOVERY" in json.dumps(data, ensure_ascii=False)
    assert "AUTHORIZED_DISCOVERY" in str(_cache_rows(tmp_path))
    # 先检查 lstat（用快照）：下面的 is_under 自身会 realpath 来源根并触发测试桩记录。
    lstat_snapshot = list(lstat_paths)
    assert not [p for p in lstat_snapshot if is_under(p, cursor_roots)], lstat_paths[:30]
    assert not [e for e in events if is_under(e[1], cursor_roots)], events
    assert not [e for e in events if e[0] == "rglob"], events
    assert not [e for e in events if e[0] == "scandir" and is_under(e[1], (blocked_dir, alias_dir, external_secret))], events
    assert not [e for e in events if e[0] in ("stat", "is_file") and
                is_under(e[1], (blocked_dir, alias_dir, external_secret))], events

    # 屏蔽根目录 /：来源根/自家库也不得被进入或 stat。
    events.clear()
    assert list(parsers.iter_files(home, since=0.0, until=9e18, blocked=("/",))) == []
    assert events == [], events

    # 发现阶段仍保留解析后 cwd 二次检查：文件本身可见、cwd 才受限。
    visible = _claude_file(home, "visible-cwd", "vc1", [
        _claude_row("user", "2026-03-02T10:00:00", session="vc1", cwd=str(home / "work/secret-cwd"),
                    text="POST_PARSE_BLOCKED_CWD"),
        _claude_row("assistant", "2026-03-02T10:00:01", session="vc1", cwd=str(home / "work/secret-cwd"),
                    usage=_usage(50, 10), message_id="vc-m1"),
    ])
    assert allowed_file.exists() and visible.exists()
    ctx_cwd = _full_ctx(blocked_dirs=(str(home / "work/secret-cwd"),), sources_enabled=("agent.claude_code",))
    blocked = _scan(home, ctx=ctx_cwd, cache=True)
    assert blocked["sessions"]["total"] == 1 and blocked["tokens"]["total"] == 15
    assert blocked["scan"]["blocked_sessions"] == 1
    assert "POST_PARSE_BLOCKED_CWD" not in json.dumps(blocked, ensure_ascii=False)


# ---------------------------------------------------------------- R2-05 旧解析缓存升级

def _write_pi_file(home: Path, session: str, cwd: Path, text: str, inp: int) -> Path:
    path = home / ".pi/agent/sessions" / f"--{session}--" / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"type": "session", "id": session, "cwd": str(cwd), "timestamp": "2026-04-01T10:00:00+08:00"},
        {"type": "message", "timestamp": "2026-04-01T10:00:01+08:00",
         "message": {"role": "user", "content": text}},
        {"type": "message", "timestamp": "2026-04-01T10:00:02+08:00",
         "message": {"role": "assistant", "model": "gpt-5.4",
                     "usage": {"input_tokens": inp, "output_tokens": 20}, "content": "完成"}},
    ]
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


def _seed_round1_cache(db: Path, rows: list[tuple[str, Path, list[dict]]]) -> None:
    """模拟第一轮基线 CACHE_SCHEMA=4：正文/usage 在，cwd/project 身份/新来源字段缺失。"""
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TABLE scan_cache (source_id TEXT NOT NULL, path TEXT NOT NULL, year INTEGER NOT NULL,"
                    " schema_ver INTEGER NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,"
                    " payload TEXT NOT NULL, stored_at REAL NOT NULL, PRIMARY KEY(source_id,path,year))")
        con.execute("CREATE TABLE scan_cache_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("INSERT OR REPLACE INTO scan_cache_meta(key,value) VALUES('schema_ver','4')")
        for source_id, path, sessions in rows:
            st = path.stat()
            con.execute("INSERT INTO scan_cache VALUES(?,?,?,?,?,?,?,?)",
                        (source_id, str(path), YEAR, 4, st.st_size, st.st_mtime_ns,
                         json.dumps(sessions, ensure_ascii=False), 1.0))
        con.commit()
    finally:
        con.close()


def _fake_rpc_app(tmp_path: Path) -> SimpleNamespace:
    app = SimpleNamespace(
        cfg=SimpleNamespace(data_dir=str(tmp_path / "data"), language="zh"),
        db=SimpleNamespace(one=lambda sql, params=(): {"x": 1}),
    )
    app.published = []
    return app


@pytest.mark.parametrize("force", [False, True], ids=["generate", "force-generate"])
def test_r2_05_schema4_pi_cache_invalidated_for_generate_and_force_generate(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, force: bool) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    project = home / "work" / "atlas"
    hidden = home / "work" / "hidden"
    project.mkdir(parents=True)
    hidden.mkdir(parents=True)
    _write_project_json(project, "prj_atlas", "Atlas Rebuilt")
    allowed_file = _write_pi_file(home, "pi-public", project, "NEW_REPARSED_PUBLIC", 100)
    hidden_file = _write_pi_file(home, "pi-hidden", hidden, "OLD_BLOCKED_SECRET_TEXT", 200)
    old_payload_public = [{
        "source": "pi", "agent": "pi", "session_id": "pi-public", "path": str(allowed_file),
        "started_at": 1775008800.0, "ended_at": 1775008802.0,
        "usage": {"input": 100, "cached_input": 0, "cache_write": 0, "output": 20, "reasoning": 0, "total": 120},
        "cwd": "", "project": "", "model": "gpt-5.4", "human": True, "estimated": False, "turns": 1,
        "user_texts": ["STALE_ROUND1_CACHE_TEXT"], "service_tier": "", "long_context": False, "slices": [],
    }]
    old_payload_hidden = [{
        "source": "pi", "agent": "pi", "session_id": "pi-hidden", "path": str(hidden_file),
        "started_at": 1775008800.0, "ended_at": 1775008802.0,
        "usage": {"input": 200, "cached_input": 0, "cache_write": 0, "output": 20, "reasoning": 0, "total": 220},
        "cwd": "", "project": "", "model": "gpt-5.4", "human": True, "estimated": False, "turns": 1,
        "user_texts": ["OLD_BLOCKED_SECRET_TEXT"], "service_tier": "", "long_context": False, "slices": [],
    }]
    db = scan_cache.cache_path(Path(tmp_path / "pam-home"))
    _seed_round1_cache(db, [("pi", allowed_file, old_payload_public), ("pi", hidden_file, old_payload_hidden)])
    assert scan_cache.CACHE_SCHEMA >= 5

    ctx = _full_ctx(blocked_dirs=(str(hidden),), sources_enabled=("agent.pi",))
    app = _fake_rpc_app(tmp_path)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda _app: ctx)
    monkeypatch.setattr(rpc, "_publish", lambda app, html, **kw: (
        app.published.append(html) or
        {"artifact_id": "art1", "presentation_id": "wgt1", "embed_token": "emb1", "preview": {}}
    ))
    out = rpc.generate(app, force=force)
    assert out["ok"] is True
    state = rpc.load_state(app)
    doc = state["census"]
    assert doc["projects"]["count"] == 1
    assert [row["name"] for row in doc["projects"]["top"]] == ["Atlas Rebuilt"]
    assert doc["sessions"]["total"] == 1 and doc["tokens"]["total"] == 120
    assert doc["scan"]["blocked_sessions"] >= 1
    exposed = json.dumps({"state": state, "published": app.published, "out": out}, ensure_ascii=False)
    for marker in ("STALE_ROUND1_CACHE_TEXT", "OLD_BLOCKED_SECRET_TEXT"):
        assert marker not in exposed
    assert "NEW_REPARSED_PUBLIC" in json.dumps(state, ensure_ascii=False)
    rows = _cache_rows(tmp_path)
    assert rows and all(row[3] == scan_cache.CACHE_SCHEMA for row in rows)
    assert len(rows) == 1 and "OLD_BLOCKED_SECRET_TEXT" not in str(rows)
    assert doc["scan"]["cache_hit"] == 0


# ---------------------------------------------------------------- R2-06 跨年、Windows 登记、确认项目

def test_r2_06_only_explicit_session_headers_inherit_cross_year_metadata(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    public = home / "work/public"
    hidden = home / "work/hidden"
    public.mkdir(parents=True)
    hidden.mkdir(parents=True)
    path = home / ".pi/agent/sessions/--pi-cross--/pi-cross.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        # 2025 普通消息不是会话头：不能把公开目录/旧项目身份带进 2026。
        {"type": "message", "timestamp": "2025-12-31T23:59:00+08:00", "cwd": str(public),
         "project": {"id": "old-public", "name": "Old Public Project"},
         "message": {"role": "user", "content": "去年普通消息"}},
        # 2026 明确会话头 + 今年活动在屏蔽目录；旧普通消息不得先占 first-wins。
        {"type": "session", "id": "pi-cross-2026", "timestamp": "2026-01-02T09:00:00+08:00",
         "cwd": str(hidden), "project": {"id": "new-hidden", "name": "New Hidden Project"}},
        {"type": "message", "timestamp": "2026-01-02T09:00:01+08:00",
         "message": {"role": "user", "content": "NEW_YEAR_BLOCKED_SECRET"}},
        {"type": "message", "timestamp": "2026-01-02T09:00:02+08:00",
         "message": {"role": "assistant", "model": "gpt-5.4",
                     "usage": {"input_tokens": 120, "output_tokens": 20}, "content": "完成"}},
    ]
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    parsed = jsonl_generic.parse_pi(sources.BY_ID["pi"], path, year=YEAR, tz=TZ)
    assert len(parsed) == 1
    sess = parsed[0]
    assert sess.cwd == str(hidden)
    assert sess.project_identity is not None and sess.project_identity.name == "New Hidden Project"
    assert sess.session_id == "pi-cross-2026"
    assert sess.activity_cwds == (str(hidden),)
    assert sess.user_texts == ["NEW_YEAR_BLOCKED_SECRET"]

    ctx = _full_ctx(blocked_dirs=(str(hidden),), sources_enabled=("agent.pi",))
    data = _scan(home, ctx=ctx)
    blob = json.dumps(data, ensure_ascii=False)
    assert data["sessions"]["total"] == 0 and data["tokens"]["total"] == 0
    assert "NEW_YEAR_BLOCKED_SECRET" not in blob and "Old Public Project" not in blob
    assert data["scan"]["blocked_sessions"] == 1

    # 独立于年份的普通 2026 消息带 cwd 时也必须成为活动来源，不能被更早的旧消息抢占。
    path2 = home / ".pi/agent/sessions/--pi-cross2--/pi-cross2.jsonl"
    path2.parent.mkdir(parents=True, exist_ok=True)
    rows2 = [
        {"type": "message", "timestamp": "2025-12-31T23:59:00+08:00", "cwd": str(public),
         "message": {"role": "user", "content": "去年普通消息"}},
        {"type": "message", "timestamp": "2026-01-03T09:00:01+08:00", "cwd": str(hidden),
         "message": {"role": "user", "content": "SECOND_BLOCKED_SECRET"}},
        {"type": "message", "timestamp": "2026-01-03T09:00:02+08:00",
         "message": {"role": "assistant", "model": "gpt-5.4",
                     "usage": {"input_tokens": 90, "output_tokens": 10}, "content": "完成"}},
    ]
    path2.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows2) + "\n", encoding="utf-8")
    second = jsonl_generic.parse_pi(sources.BY_ID["pi"], path2, year=YEAR, tz=TZ)[0]
    assert second.cwd == str(hidden) and second.user_texts == ["SECOND_BLOCKED_SECRET"]


def test_r2_06_registry_fingerprint_reviews_windows_drive_project_json(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    root = Path("C:/work/atlas")
    root.mkdir(parents=True)
    cwd_win = r"C:\work\atlas"
    assert census._norm_project_root(cwd_win) == "C:/work/atlas"
    fp_empty = census.registry_fingerprint(cwds=[cwd_win])
    _write_project_json(root, "prj_atlas", "Atlas Win")
    fp_added = census.registry_fingerprint(cwds=[cwd_win])
    assert fp_added != fp_empty, "Windows 盘符路径新增 project.json 必须改变指纹"
    _write_project_json(root, "prj_atlas", "Atlas Renamed")
    fp_renamed = census.registry_fingerprint(cwds=[cwd_win])
    assert fp_renamed != fp_added, "Windows 盘符路径改名必须改变指纹"
    (root / ".familiar" / "project.json").unlink()
    fp_deleted = census.registry_fingerprint(cwds=[cwd_win])
    assert fp_deleted != fp_renamed, "Windows 盘符路径删除 project.json 必须改变指纹"
    assert fp_deleted == fp_empty
    # 反向斜杠/大小写别名仍是同一规范路径，并可通过 cached 的复核候选继续复核。
    assert census._norm_project_root(r"c:\WORK\ATLAS") == "C:/work/atlas"
    _write_project_json(root, "prj_atlas", "Atlas Win")
    cached = {"scan": {"source_policy": {}}}
    # 构造带 private review 的缓存，验证 cached 候选而不是显式 cwds 也能复核 Windows 路径。
    reg = census._IdentityRegistry(None, _full_ctx())
    reg._file_project("C:/work/atlas")
    cached["scan"]["source_policy"]["_registry_review"] = reg.review()
    fp_cached = census.registry_fingerprint(ctx=_full_ctx(), cached=cached)
    assert fp_cached == census.registry_fingerprint(cwds=[cwd_win])


def test_r2_06_confirmed_projects_exclude_secondary_only_on_blocked_directory(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _sandbox(tmp_path, monkeypatch)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "blocked_folders.json").write_text(json.dumps(["/secret/shared"]), encoding="utf-8")
    db_path = data_dir / "pam.db"
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        con.executescript("""
        CREATE TABLE work_nodes(node_id TEXT PRIMARY KEY, name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]',
          what TEXT NOT NULL DEFAULT '', name_from TEXT NOT NULL DEFAULT '', made_by TEXT NOT NULL DEFAULT 'model',
          status TEXT NOT NULL DEFAULT 'active', merged_into TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE work_links(child_kind TEXT NOT NULL, child_id TEXT NOT NULL, parent_id TEXT NOT NULL DEFAULT '',
          basis TEXT NOT NULL DEFAULT 'model', evidence TEXT NOT NULL DEFAULT '{}', main INTEGER NOT NULL DEFAULT 0,
          created_at REAL NOT NULL, ended_at REAL, PRIMARY KEY(child_kind, child_id, parent_id));
        """)
        for nid, name, created in (("n_main", "Main Blocked", 2.0), ("n_second", "Secondary Blocked", 1.0),
                                    ("n_ok", "Visible Secondary", 0.5)):
            con.execute("INSERT INTO work_nodes(node_id,name,made_by,status,created_at,updated_at) "
                        "VALUES(?,?,'user','active',?,?)", (nid, name, created, created))
        for child, parent, main in (("/secret/shared", "n_main", 1), ("/secret/shared", "n_second", 0),
                                    ("/work/visible", "n_ok", 0)):
            con.execute("INSERT INTO work_links(child_kind,child_id,parent_id,basis,main,created_at) "
                        "VALUES('dir',?,?,'user',?,1.0)", (child, parent, main))
        con.commit()
        app = SimpleNamespace(cfg=SimpleNamespace(data_dir=str(data_dir)),
                              db=_ReadOnlyDB(con), ingest=SimpleNamespace(on=lambda: True, sources=lambda: []))
        ctx = fc.collect(app)
    finally:
        con.close()
    confirmed_ids = {item["project_id"] for item in ctx.confirmed_projects}
    assert "work_graph:n_main" not in confirmed_ids
    assert "work_graph:n_second" not in confirmed_ids
    assert "work_graph:n_ok" in confirmed_ids
    assert "Secondary Blocked" not in ctx.confirmed_project_names()
    assert all("Secondary Blocked" != item["name"] for item in ctx.projects)


def test_r2_02_prior_year_cwd_cannot_override_only_current_year_directory(tmp_path, monkeypatch):
    """跨年文件：2025 普通行在 A，2026 唯一目录 B（屏蔽）——不得用去年 A 把今年 B 的话计进来。"""
    home = _sandbox(tmp_path, monkeypatch)
    allowed = home / "work" / "allowed-prev"
    secret = home / "work" / "secret-current"
    allowed.mkdir(parents=True)
    secret.mkdir(parents=True)
    rows = [
        _claude_row("user", "2025-12-15T10:00:00", session="cross", cwd=str(allowed), text="PREV_YEAR_ALLOWED"),
        _claude_row("assistant", "2025-12-15T10:00:01", session="cross", cwd=str(allowed),
                    usage=_usage(10, 10), message_id="prev"),
        _claude_row("user", "2026-03-02T10:00:00", session="cross", cwd=str(secret), text="CURRENT_YEAR_BLOCKED"),
        _claude_row("assistant", "2026-03-02T10:00:01", session="cross", cwd=str(secret),
                    usage=_usage(40, 20), message_id="cur"),
    ]
    _claude_file(home, "cross", "cross", rows)
    parsed = claude.parse(sources.BY_ID["claude"], home / ".claude/projects/cross/cross.jsonl", year=YEAR, tz=TZ)
    assert len(parsed) == 1 and parsed[0].cwd == str(secret)
    ctx = _full_ctx(blocked_dirs=(str(secret),), sources_enabled=("agent.claude_code",))
    data = _scan(home, ctx=ctx, cache=True)
    blob = json.dumps(data, ensure_ascii=False) + str(_cache_rows(tmp_path))
    assert "CURRENT_YEAR_BLOCKED" not in blob and "PREV_YEAR_ALLOWED" not in blob
    assert data["sessions"]["total"] == 0 and data["tokens"]["total"] == 0
    assert data["scan"]["blocked_sessions"] >= 1


def test_r2_01_blocked_scope_purges_cache_and_unblocking_reparses_full_file(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    a = home / "work" / "a"
    b = home / "work" / "b"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    path = _claude_file(home, "ab", "ab1", [
        _claude_row("user", "2026-03-01T10:00:00", session="ab1", cwd=str(a), text="ALLOWED_A"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="ab1", cwd=str(a), usage=_usage(40, 20), message_id="a1"),
        _claude_row("user", "2026-03-01T10:00:02", session="ab1", cwd=str(b), text="BLOCKED_B"),
        _claude_row("assistant", "2026-03-01T10:00:03", session="ab1", cwd=str(b), usage=_usage(40, 20), message_id="b1"),
    ])
    assert path.is_file()
    blocked_ctx = _full_ctx(blocked_dirs=(str(b),), sources_enabled=("agent.claude_code",))
    cold = _scan(home, ctx=blocked_ctx, cache=True)
    assert cold["sessions"]["total"] == 1 and cold["tokens"]["total"] == 60
    cached = str(_cache_rows(tmp_path))
    assert "ALLOWED_A" in cached and "BLOCKED_B" not in cached
    # 解除屏蔽后不得只命中过滤后的 A 子集：缓存清过，必须重解析完整文件得到 A+B。
    open_ctx = _full_ctx(sources_enabled=("agent.claude_code",))
    warm = _scan(home, ctx=open_ctx, cache=True)
    assert warm["sessions"]["total"] == 2 and warm["tokens"]["total"] == 120
    assert warm["scan"]["cache_hit"] == 0


def test_r2_01_symlink_retarget_to_blocked_dir_invalidates_rpc_reuse(tmp_path, monkeypatch):
    """无项目登记时，已缓存会话的软链 cwd 改指屏蔽目录也必须使 census 复用失效；不能拿旧资料继续出报告。"""
    home = _sandbox(tmp_path, monkeypatch)
    work = home / "work"
    allowed = work / "allowed-a"
    blocked = work / "blocked-b"
    allowed.mkdir(parents=True)
    blocked.mkdir(parents=True)
    link = work / "current"
    link.symlink_to(allowed, target_is_directory=True)
    _claude_file(home, "retarget", "rt1", [
        _claude_row("user", "2026-03-01T10:00:00", session="rt1", cwd=str(link), text="SYMLINK_SECRET_SHOULD_GO"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="rt1", cwd=str(link), usage=_usage(40, 20), message_id="rt-m1"),
    ])
    ctx = _full_ctx(blocked_dirs=(str(blocked),), sources_enabled=("agent.claude_code",))
    app = _fake_rpc_app(tmp_path)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda _app: ctx)
    monkeypatch.setattr(rpc, "_publish", lambda app, html, **kw: (
        app.published.append(html) or {"artifact_id": "art-rt", "presentation_id": "wgt-rt", "embed_token": "emb-rt", "preview": {}}
    ))
    first = rpc.generate(app)
    assert first["sessions"] == 1 and first["tokens_total"] == 60
    cached = rpc.load_state(app)["census"]
    before_fp = cached["scan"]["source_policy"]["_registry_review"]["targets_fingerprint"]
    # 同一路径字符串，真实目标改到已屏蔽目录；无 project.json 登记。
    link.unlink()
    link.symlink_to(blocked, target_is_directory=True)
    after_fp = census.cwd_targets_fingerprint(ctx=ctx, cached=cached)
    assert after_fp != before_fp
    app.published.clear()
    second = rpc.generate(app, language="en")
    assert second["sessions"] == 0 and not second.get("tokens_total")
    assert all("SYMLINK_SECRET_SHOULD_GO" not in html for html in app.published)


def test_r2_01_blocked_directory_containing_symlink_to_external_is_rejected(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    ext = home / "work" / "external-ok"
    blocked = home / "work" / "blocked-root"
    ext.mkdir(parents=True)
    blocked.mkdir(parents=True)
    child = blocked / "project"
    child.symlink_to(ext, target_is_directory=True)
    _claude_file(home, "alias", "al1", [
        _claude_row("user", "2026-03-01T10:00:00", session="al1", cwd=str(child), text="BLOCKED_ALIAS_SECRET"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="al1", cwd=str(child), usage=_usage(40, 20), message_id="al-m1"),
    ])
    ctx = _full_ctx(blocked_dirs=(str(blocked),), sources_enabled=("agent.claude_code",))
    data = _scan(home, ctx=ctx, cache=True)
    blob = json.dumps(data, ensure_ascii=False) + str(_cache_rows(tmp_path))
    assert "BLOCKED_ALIAS_SECRET" not in blob
    assert data["sessions"]["total"] == 0 and data["tokens"]["total"] == 0
    assert data["scan"]["blocked_sessions"] >= 1


def test_r2_04_all_off_and_alias_to_disabled_cursor_never_enter_closed_tree(tmp_path, monkeypatch):
    import os as _os
    home = _sandbox(tmp_path, monkeypatch)
    cur = home / ".cursor/projects/cur/agent-transcripts/cur/cur.jsonl"
    cur.parent.mkdir(parents=True, exist_ok=True)
    cur.write_text("{}\n", encoding="utf-8")
    cursor_root = home / ".cursor"
    claude_proj = home / ".claude" / "projects"
    claude_proj.mkdir(parents=True, exist_ok=True)
    # 允许来源目录里的软链指向关闭的 Cursor 目录：不得跟随或扫描其内容。
    (claude_proj / "alias-to-cursor").symlink_to(home / ".cursor" / "projects", target_is_directory=True)
    seen: list[tuple[str, Path]] = []
    real_scandir, real_lstat = _os.scandir, _os.lstat
    def scandir(path="."):
        seen.append(("scandir", Path(path))); return real_scandir(path)
    def lstat(path, *a, **k):
        seen.append(("lstat", Path(path))); return real_lstat(path, *a, **k)
    monkeypatch.setattr(_os, "scandir", scandir)
    monkeypatch.setattr(_os, "lstat", lstat)

    def under_cursor(p: Path) -> bool:
        s = str(p)
        return s.endswith(".cursor") or "/.cursor/" in s
    # 1) ingest 总开关关、来源表为空：无旧策略也是 all_off，不进入任何 Cursor 根/其子目录。
    all_off_ctx = _full_ctx(sources_enabled=(), sources_disabled=(), ingest_all_off=True)
    data = _scan(home, ctx=all_off_ctx, cache=False)
    assert data["sessions"]["total"] == 0
    assert not [e for e in seen if under_cursor(e[1])], seen
    # 2) 单关 Cursor、Claude 开着：Claude 下的 alias→Cursor 软链不能进入关闭树，也不 lstat 它。
    seen.clear()
    ctx = _full_ctx(sources_disabled=("cursor", "cursor_db"), sources_enabled=("agent.claude_code",))
    data2 = _scan(home, ctx=ctx, cache=False)
    assert data2["sessions"]["total"] == 0
    assert not [e for e in seen if under_cursor(e[1])], seen


# ================================================================ 第四轮 Review 前加固（R3-01～03 反例）

def test_r3_01_moved_directory_same_inode_into_blocked_scope_invalidates_reuse(tmp_path, monkeypatch):
    import shutil
    home = _sandbox(tmp_path, monkeypatch)
    work = home / "work"
    allowed = work / "a-moving"
    blocked = work / "b-blocked"
    allowed.mkdir(parents=True)
    blocked.mkdir(parents=True)
    link = work / "current"
    link.symlink_to(allowed, target_is_directory=True)
    _claude_file(home, "move", "mv1", [
        _claude_row("user", "2026-03-01T10:00:00", session="mv1", cwd=str(link), text="MOVED_SECRET_MARKER"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="mv1", cwd=str(link), usage=_usage(40, 20), message_id="mv-m1"),
    ])
    ctx = _full_ctx(blocked_dirs=(str(blocked),), sources_enabled=("agent.claude_code",))
    app = _fake_rpc_app(tmp_path)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda _app: ctx)
    monkeypatch.setattr(rpc, "_publish", lambda app, html, **kw: (
        app.published.append(html) or {"artifact_id": "art-mv", "presentation_id": "wgt-mv", "embed_token": "emb-mv", "preview": {}}
    ))
    first = rpc.generate(app)
    assert first["sessions"] == 1 and first["tokens_total"] == 60
    cached = rpc.load_state(app)["census"]
    before = cached["scan"]["source_policy"]["_registry_review"]["targets_fingerprint"]
    # 整个目录移入屏蔽根：inode 不变，只有真实路径变化。
    shutil.move(str(allowed), str(blocked / "moved"))
    link.unlink()
    link.symlink_to(blocked / "moved", target_is_directory=True)
    after = census.cwd_targets_fingerprint(ctx=ctx, cached=cached)
    assert after != before
    app.published.clear()
    second = rpc.generate(app, language="en")
    assert second["sessions"] == 0 and not second.get("tokens_total")
    assert all("MOVED_SECRET_MARKER" not in h for h in app.published)


def test_r3_01_new_blocked_alias_with_same_inode_changes_scope_fingerprint(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    work = home / "work"
    blocked = work / "b-root"
    ext = work / "external-ok"
    blocked.mkdir(parents=True)
    ext.mkdir(parents=True)
    (blocked / "out").symlink_to(ext, target_is_directory=True)
    alias = work / "alias-b"
    alias.symlink_to(blocked, target_is_directory=True)
    _claude_file(home, "aliasb", "ab1", [
        _claude_row("user", "2026-03-01T10:00:00", session="ab1", cwd=str(alias / "out"), text="ALIAS_SECRET_MARKER"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="ab1", cwd=str(alias / "out"), usage=_usage(40, 20), message_id="ab-m1"),
    ])
    ctx_b = _full_ctx(blocked_dirs=(str(blocked),), sources_enabled=("agent.claude_code",))
    ctx_ab = _full_ctx(blocked_dirs=(str(blocked), str(alias)), sources_enabled=("agent.claude_code",))
    assert census.privacy_scope_fingerprint(ctx_b) != census.privacy_scope_fingerprint(ctx_ab)
    app = _fake_rpc_app(tmp_path)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)
    holder = {"ctx": ctx_b}
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda _app: holder["ctx"])
    monkeypatch.setattr(rpc, "_publish", lambda app, html, **kw: (
        app.published.append(html) or {"artifact_id": "art-ab", "presentation_id": "wgt-ab", "embed_token": "emb-ab", "preview": {}}
    ))
    first = rpc.generate(app)
    assert first["sessions"] == 1 and first["tokens_total"] == 60
    holder["ctx"] = ctx_ab
    app.published.clear()
    second = rpc.generate(app, language="en")
    assert second["sessions"] == 0 and not second.get("tokens_total")
    assert all("ALIAS_SECRET_MARKER" not in h for h in app.published)


def test_r3_01_blocked_then_restored_symlink_retains_invalidation_evidence(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    work = home / "work"
    allowed = work / "allowed-a"
    blocked = work / "blocked-b"
    allowed.mkdir(parents=True)
    blocked.mkdir(parents=True)
    link = work / "current"
    link.symlink_to(allowed, target_is_directory=True)
    _claude_file(home, "recover", "rc1", [
        _claude_row("user", "2026-03-01T10:00:00", session="rc1", cwd=str(link), text="RECOVERABLE_ALLOWED_MARKER"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="rc1", cwd=str(link), usage=_usage(40, 20), message_id="rc-m1"),
    ])
    ctx = _full_ctx(blocked_dirs=(str(blocked),), sources_enabled=("agent.claude_code",))
    app = _fake_rpc_app(tmp_path)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda _app: ctx)
    monkeypatch.setattr(rpc, "_publish", lambda app, html, **kw: (
        app.published.append(html) or {"artifact_id": "art-rc", "presentation_id": "wgt-rc", "embed_token": "emb-rc", "preview": {}}
    ))
    assert rpc.generate(app)["tokens_total"] == 60
    link.unlink(); link.symlink_to(blocked, target_is_directory=True)
    assert rpc.generate(app, language="en")["sessions"] == 0
    link.unlink(); link.symlink_to(allowed, target_is_directory=True)
    recovered = rpc.generate(app, language="zh")
    assert recovered["sessions"] == 1 and recovered["tokens_total"] == 60


def test_r3_03_source_root_symlink_to_closed_cursor_never_parsed(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    cur = home / ".cursor" / "projects" / "flag" / "agent-transcripts" / "flag" / "flag.jsonl"
    cur.parent.mkdir(parents=True, exist_ok=True)
    cur.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in [
        _claude_row("user", "2026-03-01T10:00:00", session="flag", cwd=str(home / "work" / "flag"), text="CURSOR_ROOT_SECRET"),
        _claude_row("assistant", "2026-03-01T10:00:01", session="flag", cwd=str(home / "work" / "flag"), usage=_usage(40, 20), message_id="flag-m1"),
    ]) + "\n", encoding="utf-8")
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / "projects").symlink_to(home / ".cursor" / "projects", target_is_directory=True)
    ctx = _full_ctx(sources_disabled=("cursor", "cursor_db"), sources_enabled=("agent.claude_code",))
    data = _scan(home, ctx=ctx, cache=True)
    blob = json.dumps(data, ensure_ascii=False) + str(_cache_rows(tmp_path))
    assert "CURSOR_ROOT_SECRET" not in blob
    assert data["sessions"]["total"] == 0 and data["tokens"]["total"] == 0
