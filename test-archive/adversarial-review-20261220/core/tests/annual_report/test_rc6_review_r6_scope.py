"""R5-01/02 第六轮补漏：关闭来源改指共享目标与缺失复核证据必须失效/恢复；git marker 对照不误伤。"""
from __future__ import annotations

from pathlib import Path

import pytest

from pam.annual_report import census as c, rpc as r


def _t():
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    import test_rc6_review_r3_annual_data as mod
    return mod


@pytest.mark.parametrize("mode,action,expected", [
    ("disabled_move", "reangle", "conflict"), ("disabled_move", "normal", 0), ("disabled_move", "language", 0), ("disabled_move", "force", 0),
    ("disabled_restore", "reangle", "conflict"), ("disabled_restore", "normal", 60), ("disabled_restore", "language", 60), ("disabled_restore", "force", 60),
    ("review_missing", "reangle", "conflict"), ("review_missing", "normal", 0), ("review_missing", "language", 0), ("review_missing", "force", 0),
    ("target_missing", "reangle", "conflict"), ("target_missing", "normal", 0), ("target_missing", "language", 0), ("target_missing", "force", 0),
    ("git_marker", "reangle", "conflict"), ("git_marker", "normal", 0), ("git_marker", "language", 0), ("git_marker", "force", 0),
])
def test_r6_scope_edge_paths_and_missing_evidence(tmp_path: Path, monkeypatch, mode: str, action: str, expected):
    t = _t()
    h = t._sandbox(tmp_path, monkeypatch)
    allowed = h / "work" / "allowed"; blocked = h / "work" / "blocked"; allowed.mkdir(parents=True); blocked.mkdir(parents=True)
    cwd = allowed; src = h / "material"; src.mkdir(); link = h / ".claude" / "projects"; link.parent.mkdir(); link.symlink_to(src)
    closed = h / ".cursor" / "projects"; closed.parent.mkdir(); other = h / "unrelated"; other.mkdir()
    closed.symlink_to(src if mode == "disabled_restore" else other)
    if mode == "git_marker":
        (blocked / "out").symlink_to(allowed); repo = h / "work" / "repo"; repo.symlink_to(blocked); cwd = repo / "out"
    t._claude_file(h, "fixture/agent-transcripts/sess", "sess", [
        t._claude_row("user", "2026-03-01T10:00:00", session="sess", cwd=str(cwd), text="R6_PERMISSION_PRIVATE_SENTENCE"),
        t._claude_row("assistant", "2026-03-01T10:00:01", session="sess", cwd=str(cwd), usage=t._usage(40, 20), message_id="a1"),
    ])
    ctx = t._full_ctx(blocked_dirs=() if mode.startswith("disabled") else (str(blocked),), sources_enabled=("agent.claude_code",), sources_disabled=("cursor", "cursor_db"))
    app = t._fake_rpc_app(tmp_path)
    monkeypatch.setattr(r, "_caller_for", lambda module, app=None: None)
    monkeypatch.setattr(r, "_familiar_ctx", lambda _app: ctx)
    monkeypatch.setattr(r, "_publish", lambda app, html, **kw: app.published.append(html) or {"artifact_id": "aid", "presentation_id": "wid", "embed_token": "emb", "preview": {}})
    initial = r.generate(app)
    previous = r.load_state(app); policy = previous["census"]["scan"]["source_policy"]
    if mode.startswith("disabled"):
        assert initial["tokens_total"] == (0 if mode == "disabled_restore" else 60)
        closed.unlink(); closed.symlink_to(other if mode == "disabled_restore" else src)
        expected_cold = 60 if mode == "disabled_restore" else 0
    elif mode == "git_marker":
        assert initial["tokens_total"] == 60
        (blocked / ".git").mkdir(); expected_cold = 0
    else:
        assert initial["tokens_total"] == 60
        if mode == "review_missing":
            del policy["_registry_review"]
        else:
            del policy["_registry_review"]["targets_fingerprint"]
        r.save_state(app, previous); src.rename(blocked / "moved"); link.unlink(); link.symlink_to(blocked / "moved")
        expected_cold = 0
    app.published.clear()
    assert t._scan(h, ctx=ctx, cache=False)["tokens"]["total"] == expected_cold
    assert r._registry_changed(previous["census"], ctx) is (expected_cold != initial["tokens_total"])
    try:
        result = r.reangle(app) if action == "reangle" else r.generate(app, language="en" if action == "language" else None, force=action == "force")
        actual = result["tokens_total"]
    except r.RpcError as exc:
        actual = "conflict" if exc.code != "internal" else exc.code
    assert actual == expected, (mode, action, actual, expected)
    if expected == 60:
        assert any("R6_PERMISSION_PRIVATE_SENTENCE" in html for html in app.published)
    else:
        assert all("R6_PERMISSION_PRIVATE_SENTENCE" not in html for html in app.published)


@pytest.mark.parametrize("mode,action,expected", [
    ("via_closed", "normal", 0), ("via_closed", "language", 0), ("via_closed", "force", 0), ("via_closed", "reangle", "conflict"),
    ("via_restore", "normal", 60), ("via_restore", "language", 60), ("via_restore", "force", 60), ("via_restore", "reangle", "conflict"),
    ("control", "normal", 60),
    ("reg_missing", "normal", 0), ("policy_missing", "normal", 0),
])
def test_r7_via_closed_directory_route_and_missing_metadata(tmp_path: Path, monkeypatch, mode: str, action: str, expected):
    t = _t(); h = t._sandbox(tmp_path, monkeypatch); allowed = h / "work" / "allowed"; allowed.mkdir(parents=True)
    src = h / "material"; src.mkdir(); link = h / ".claude" / "projects"; link.parent.mkdir(); link.symlink_to(src)
    closed = h / ".cursor" / "projects"; closed.parent.mkdir(); other = h / "unrelated"; other.mkdir(); (other / "out").symlink_to(src)
    closed.symlink_to(other)
    if mode == "via_restore": link.unlink(); link.symlink_to(closed / "out")
    t._claude_file(h, "fixture/agent-transcripts/sess", "sess", [
        t._claude_row("user", "2026-03-01T10:00:00", session="sess", cwd=str(allowed), text="R7_PERMISSION_PRIVATE_SENTENCE"),
        t._claude_row("assistant", "2026-03-01T10:00:01", session="sess", cwd=str(allowed), usage=t._usage(40, 20), message_id="a1"),
    ])
    ctx = t._full_ctx(sources_enabled=("agent.claude_code",), sources_disabled=("cursor", "cursor_db")); app = t._fake_rpc_app(tmp_path)
    monkeypatch.setattr(r, "_caller_for", lambda module, app=None: None); monkeypatch.setattr(r, "_familiar_ctx", lambda _app: ctx)
    monkeypatch.setattr(r, "_publish", lambda app, html, **kw: app.published.append(html) or {"artifact_id": "aid", "presentation_id": "wid", "embed_token": "emb", "preview": {}})
    initial = r.generate(app); prev = r.load_state(app)
    if mode == "via_closed": link.unlink(); link.symlink_to(closed / "out")
    elif mode == "via_restore": link.unlink(); link.symlink_to(src)
    elif mode == "reg_missing":
        del prev["census"]["projects"]["registry_fingerprint"]; r.save_state(app, prev); closed.unlink(); closed.symlink_to(src)
    elif mode == "policy_missing":
        del prev["census"]["scan"]["source_policy"]; r.save_state(app, prev); closed.unlink(); closed.symlink_to(src)
    if mode == "via_closed" and initial["tokens_total"] != 60: pytest.fail("initial report should be 60")
    if mode == "via_restore" and initial["tokens_total"] != 0: pytest.fail("via closed initial should be 0")
    if mode == "control" and initial["tokens_total"] != 60: pytest.fail("control initial should be 60")
    app.published.clear()
    try:
        out = r.reangle(app) if action == "reangle" else r.generate(app, language="en" if action == "language" else None, force=action == "force")
        actual = out["tokens_total"]
    except r.RpcError as exc:
        actual = "conflict"
    assert actual == expected, (mode, action, actual)
    if expected == 60:
        assert any("R7_PERMISSION_PRIVATE_SENTENCE" in html for html in app.published)
    else:
        assert all("R7_PERMISSION_PRIVATE_SENTENCE" not in html for html in app.published)
