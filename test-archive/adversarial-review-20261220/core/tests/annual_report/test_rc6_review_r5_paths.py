"""R4-01/02 第五轮补漏：来源根/启用来源迁移/恢复与关闭来源实际别名一致。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from pam.agent_ingest import sources
from pam.annual_report import parsers, rpc
def _t():
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    import test_rc6_review_r3_annual_data as mod
    return mod


@pytest.mark.parametrize("case,expected", [
    ("direct", (0, 0)), ("ancestor", (0, 0)), ("migrated", (1, 60)),
    ("dual_root", (0, 0)), ("dual_ancestor", (0, 0)),
    ("direct_db", (0, 0)), ("migrated_db", (1, 60)),
    ("dual_db", (0, 0)), ("dual_parent_db", (0, 0)),
])
def test_r5_source_aliases_to_closed_roots_are_not_read(tmp_path: Path, monkeypatch, case: str, expected):
    t = _t()
    home = t._sandbox(tmp_path, monkeypatch)
    ctx = t._full_ctx(sources_disabled=("cursor", "cursor_db"), sources_enabled=("agent.claude_code", "agent.opencode"))
    if not case.endswith("_db"):
        c = home / ".cursor" / "projects"
        a = home / ".claude" / "projects"
        shared = home / "storage" / "projects"
        dst = c if case in ("direct", "ancestor") else shared
        p = dst / "demo" / "agent-transcripts" / "tt" / "tt.jsonl"
        p.parent.mkdir(parents=True)
        p.write_text("\n".join(json.dumps(row) for row in [
            t._claude_row("user", "2026-03-01T10:00:00", session="tt", cwd=str(home / "work"), text="ALIAS_ORIGINAL_TURN"),
            t._claude_row("assistant", "2026-03-01T10:00:01", session="tt", cwd=str(home / "work"), usage=t._usage(40, 20), message_id="tt-m1"),
        ]) + "\n")
        if case == "dual_root":
            c.parent.mkdir(); c.symlink_to(shared)
        if case == "dual_ancestor":
            c.parent.symlink_to(shared.parent)
        if "ancestor" in case:
            a.parent.symlink_to(dst.parent)
        else:
            a.parent.mkdir(); a.symlink_to(dst)
    else:
        c = home / ".config" / "Cursor" / "User" / "globalStorage" / "state.vscdb"
        a = home / ".local" / "share" / "opencode" / "opencode.db"
        dst = c if case == "direct_db" else home / "storage" / "state.vscdb"
        dst.parent.mkdir(parents=True)
        db = sqlite3.connect(dst)
        db.execute("CREATE TABLE message(id TEXT,session_id TEXT,time_created INTEGER,data TEXT)")
        for i, row in enumerate([
            {"role": "user", "content": "ALIAS_ORIGINAL_TURN"},
            {"role": "assistant", "modelID": "claude-sonnet-4-6", "tokens": {"input": 40, "output": 20, "cache": {"read": 0, "write": 0}}},
        ]):
            db.execute("INSERT INTO message VALUES(?,?,?,?)", (f"m{i}", "tt", 1772362800 + i, json.dumps(row)))
        db.commit(); db.close()
        if case == "dual_db":
            c.parent.mkdir(parents=True); c.symlink_to(dst)
        if case == "dual_parent_db":
            c.parent.parent.mkdir(parents=True); c.parent.symlink_to(dst.parent)
        a.parent.mkdir(parents=True); a.symlink_to(dst)
    files = [s.id for s, _ in parsers.iter_files(home, since=0, until=9999999999, disabled=frozenset(ctx.sources_disabled))]
    data = t._scan(home, ctx=ctx, cache=True)
    cache = str(t._cache_rows(tmp_path))
    assert (data["sessions"]["total"], data["tokens"]["total"]) == expected
    if expected == (0, 0):
        assert files == [] or set(files) <= {"claude", "opencode"} and data["sessions"]["total"] == 0
        assert "ALIAS_ORIGINAL_TURN" not in cache
    else:
        assert data["sessions"]["total"] == 1 and "ALIAS_ORIGINAL_TURN" in cache


@pytest.mark.parametrize("mode", ["source", "git", "source_restore", "git_restore"])
def test_r5_source_and_git_root_migration_invalidates_or_recovers_report(tmp_path: Path, monkeypatch, mode: str):
    t = _t()
    home = t._sandbox(tmp_path, monkeypatch)
    allowed = home / "work" / "allowed"; blocked = home / "work" / "blocked"
    allowed.mkdir(parents=True); blocked.mkdir(parents=True)
    cwd = allowed
    link = home / ".claude" / "projects"; src = home / "material"; src.mkdir()
    if mode.startswith("git"):
        link = home / "work" / "repo"; (src / ".git").mkdir(); (src / "out").symlink_to(allowed); cwd = link / "out"
    link.parent.mkdir(exist_ok=True); link.symlink_to(src)
    path = t._claude_file(home, "fixture", "sess", [
        t._claude_row("user", "2026-03-01T10:00:00", session="sess", cwd=str(cwd), text="R5_PERMISSION_PRIVATE_SENTENCE"),
        t._claude_row("assistant", "2026-03-01T10:00:01", session="sess", cwd=str(cwd), usage=t._usage(40, 20), message_id="a1"),
    ])
    ctx = t._full_ctx(blocked_dirs=(str(blocked),), sources_enabled=("agent.claude_code",))
    app = t._fake_rpc_app(tmp_path)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda _app: ctx)
    monkeypatch.setattr(rpc, "_publish", lambda app, html, **kw: app.published.append(html) or {"artifact_id": "aid", "presentation_id": "wid", "embed_token": "emb", "preview": {}})

    def move(old: Path, new: Path):
        old.rename(new); link.unlink(); link.symlink_to(new)

    if mode.endswith("restore"):
        move(src, blocked / "moved")
    first = rpc.generate(app)
    if mode.endswith("restore"):
        assert first["sessions"] == 0
        move(blocked / "moved", src)
        restored = rpc.generate(app)
        assert restored["sessions"] == 1 and restored["tokens_total"] == 60
        assert any("R5_PERMISSION_PRIVATE_SENTENCE" in h for h in app.published)
        app.published.clear()
        switched = rpc.generate(app, language="en")
        assert switched["sessions"] == 1 and switched["tokens_total"] == 60
        assert any("R5_PERMISSION_PRIVATE_SENTENCE" in h for h in app.published)
    else:
        assert first["sessions"] == 1 and first["tokens_total"] == 60
        move(src, blocked / "moved")
        # 刚移入屏蔽时，尚未刷新的旧报告换视角必须拒绝 stale（不能复用旧素材）。
        with pytest.raises(rpc.RpcError):
            rpc.reangle(app)
        # 普通、换语言、强制都不得复用旧素材。
        for language in (None, "en"):
            app.published.clear()
            then = rpc.generate(app, language=language)
            assert then["sessions"] == 0 and not then.get("tokens_total")
            assert all("R5_PERMISSION_PRIVATE_SENTENCE" not in h for h in app.published)
        forced = rpc.generate(app, force=True)
        assert forced["sessions"] == 0 and not forced.get("tokens_total")
