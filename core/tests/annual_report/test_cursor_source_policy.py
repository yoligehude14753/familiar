# 根因 A（Cursor 数据源开关与漏计）：逻辑 Agent 读取策略回归。
# 覆盖：新装；只旧/只新开或关；一致；内部状态不一致时保守排除（不要求用户确认）；KV 存在/缺失；显式设置后开/关；重启与重复迁移；
# 两 parser 联合开关；同会话跨 parser 去重；关闭后实际扫描 / 远端 / 模型输入 / 年报不读；
# 排除时年报如实标记 incomplete/blocked；历史、观察、原始文件、扫描游标不被删。
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path

import pytest

from conftest import mk

from pam.agent_ingest import SETTINGS_KEY, AgentIngest
from pam.annual_report import census, familiar_context
from pam.annual_report.familiar_context import PrivacyPolicyUnavailable
from pam.entry.rpc import Rpc
from pam.ingest import agent_recent
from pam.mem import history_loop

POLICY_KEY = "agent_ingest.read_policy"
TS = "2026-03-02T10:00:05Z"
YEAR = 2026
TZ = "Asia/Shanghai"


def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    for key in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_DATA_HOME", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.delenv(key, raising=False)
    kept = tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES", kept)
    return home


def _write_cursor_transcript(home: Path, session: str, text: str) -> Path:
    path = home / ".cursor/projects" / session / "agent-transcripts" / session / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"role": "user", "timestamp": TS, "message": {"content": [{"type": "text", "text": text}]}},
        {"role": "assistant", "timestamp": TS, "message": {"content": [{"type": "text", "text": "好的"}]}},
        {"role": "user", "timestamp": TS, "message": {"content": [{"type": "text", "text": "继续补充一下"}]}},
        {"role": "assistant", "timestamp": TS, "message": {"content": [{"type": "text", "text": "完成"}]}},
    ]
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


def _write_cursor_db(home: Path, session: str, text: str) -> Path:
    path = home / "Library/Application Support/Cursor/User/globalStorage/state.vscdb"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS cursorDiskKV(key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        conn.execute("INSERT INTO cursorDiskKV VALUES(?,?)", (f"composerData:{session}", json.dumps({"createdAt": TS, "name": "聊天"})))
        conn.execute("INSERT INTO cursorDiskKV VALUES(?,?)",
                     (f"bubbleId:{session}:b1", json.dumps({"type": 1, "text": text,
                                                          "timingInfo": {"clientStartTime": TS}})))
        conn.execute("INSERT INTO cursorDiskKV VALUES(?,?)",
                     (f"bubbleId:{session}:b2", json.dumps({"type": 2, "text": "好的",
                                                          "timingInfo": {"clientStartTime": TS}})))
        conn.execute("INSERT INTO cursorDiskKV VALUES(?,?)",
                     (f"bubbleId:{session}:b3", json.dumps({"type": 1, "text": "继续补充一下",
                                                          "timingInfo": {"clientStartTime": TS}})))
        conn.execute("INSERT INTO cursorDiskKV VALUES(?,?)",
                     (f"bubbleId:{session}:b4", json.dumps({"type": 2, "text": "完成",
                                                          "timingInfo": {"clientStartTime": TS}})))
        conn.commit()
    finally:
        conn.close()
    return path


def _write_cursor_pair(home: Path, session: str = "cur-policy", text: str = "CURSOR_SECRET_POLICY_TOKEN") -> None:
    _write_cursor_transcript(home, session, text)
    _write_cursor_db(home, session, text)


def _new_ai(app, home: Path) -> AgentIngest:
    ai = mk(app, AgentIngest, h=home, plat="mac")
    app.agent_ingest = ai
    return ai


def _set_legacy_row(app, source: str, read: bool, *, cursor: dict | None = None, updated_at: float = 1.0) -> None:
    """直接写旧 ingest_sources 行，模拟升级前的历史状态（不经过新设置入口）。"""
    is_agent = source.startswith("agent.")
    db = app.agent_db if is_agent else app.db
    table = "agent_ingest_sources" if is_agent else "ingest_sources"
    with db.write() as c:
        c.execute(
            f"INSERT INTO {table}(source, platform, origin, state, permission, read_enabled, sync_enabled, "
            "cursor, last_synced_at, items_count, error, created_at, updated_at, deleted_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(source) DO UPDATE SET read_enabled=excluded.read_enabled, sync_enabled=excluded.sync_enabled, "
            f"cursor=COALESCE(excluded.cursor, {table}.cursor), updated_at=excluded.updated_at",
            (source, "core", f"agent_runtime:{source}", "idle", "not_required", int(read), int(read),
             json.dumps(cursor, ensure_ascii=False) if cursor is not None else None,
             None, 0, None, updated_at, updated_at, None),
        )


def _set_agents_kv(app, agents: dict[str, bool], **extra) -> None:
    app.db.kv_set(SETTINGS_KEY, json.dumps({"hooks": False, "agents": agents, **extra}, ensure_ascii=False))


def _cursor_obs(app) -> int:
    adb = getattr(app, "agent_db", None) or app.db
    table = "agent_observations" if adb is not app.db else "observations"
    return int(adb.one(f"SELECT COUNT(*) AS n FROM {table} WHERE source='agent.cursor'")["n"])


def _scan_cursor(app, home: Path) -> int:
    s = _new_ai(app, home)
    stats = s.scanner.scan(["cursor", "cursor_db"])
    return stats["observations"]


def _status_agent(ai: AgentIngest, agent: str = "cursor") -> dict:
    return next(row for row in ai.status()["agents"] if row["agent"] == agent)


async def _rpc(app, method: str, params: dict | None = None):
    return await Rpc(app, background=lambda c: None).call(method, params or {}, None)


def _ctx_scope(app) -> familiar_context.FamiliarContext:
    return familiar_context.host_context(app)


def _assert_policy_incomplete(ctx: familiar_context.FamiliarContext) -> None:
    assert "cursor" in ctx.source_policy_blocked
    assert bool(ctx.source_policy_unresolved or ctx.source_policy_blocked) is True


# ---------------------------------------------------------------- 新旧开关矩阵


def test_new_install_reads_both_cursor_parsers_by_default(app, tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    ai = _new_ai(app, home)
    assert ai.agent_on("cursor") is True
    status = _status_agent(ai)
    assert status["enabled"] is True and status["source_policy"]["status"] == "default"
    assert (app.db.kv_get(POLICY_KEY) or "") == ""  # 新装没有旧值可迁移，不凭空写冲突
    assert _scan_cursor(app, home) > 0
    assert _cursor_obs(app) > 0


@pytest.mark.parametrize("old,new,expected", [
    (False, None, False), (True, None, True),
    (None, False, False), (None, True, True),
    (False, False, False), (True, True, True),
])
def test_single_sided_and_consistent_legacy_inputs_read_both_parsers(app, tmp_path, monkeypatch, old, new, expected):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    if old is not None:
        _set_legacy_row(app, "agent.cursor", old)
    if new is not None:
        _set_agents_kv(app, {"cursor": new})
    ai = _new_ai(app, home)
    assert ai.agent_on("cursor") is expected
    got = _scan_cursor(app, home)
    assert (got > 0) is expected
    assert (_cursor_obs(app) > 0) is expected
    ctx = _ctx_scope(app)
    assert "cursor" not in ctx.source_policy_unresolved and "cursor" not in ctx.source_policy_blocked
    assert ("cursor" in ctx.sources_disabled and "cursor_db" in ctx.sources_disabled) is (not expected)
    if old is not None or new is not None:
        raw = app.db.kv_get(POLICY_KEY)
        assert raw, "无冲突旧配置应迁移到唯一逻辑策略"
    # 重启（重新装配）后决定不变，重复迁移不改变内容。
    raw_before = app.db.kv_get(POLICY_KEY)
    ai2 = _new_ai(app, home)
    assert ai2.agent_on("cursor") is expected
    assert app.db.kv_get(POLICY_KEY) == raw_before


def test_kv_exists_without_cursor_key_does_not_disable_cursor(app, tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    app.db.kv_set(SETTINGS_KEY, json.dumps({"local": True, "hooks": False, "agents": {"claude": False}}))
    ai = _new_ai(app, home)
    assert ai.agent_on("cursor") is True
    assert ai.agent_on("claude") is False
    assert _scan_cursor(app, home) > 0 and _cursor_obs(app) > 0


# ---------------------------------------------------------------- 内部状态不一致：保守排除、无确认流程


@pytest.mark.parametrize("old,new", [(False, True), (True, False)])
def test_bidirectional_conflict_fails_closed_and_is_persisted(app, tmp_path, monkeypatch, old, new):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    _set_legacy_row(app, "agent.cursor", old, cursor={"keep": 7})
    _set_agents_kv(app, {"cursor": new})
    ai = _new_ai(app, home)

    assert ai.agent_on("cursor") is False
    assert ai.remote.on_for("cursor", "dev-1") is False
    assert _scan_cursor(app, home) == 0 and _cursor_obs(app) == 0
    raw = app.db.kv_get(POLICY_KEY)
    assert not raw, "内部不一致直接保守排除，不落待确认冲突，也不要求用户额外确认"
    status = _status_agent(ai)
    assert status["enabled"] is False
    assert status["source_policy"]["status"] == "blocked"
    assert status["source_policy"].get("needs_confirmation") is not True
    from pam.agent_ingest import policy as agent_policy
    public = agent_policy.public_decision(app.db, "cursor", sources_db=app.agent_db)
    assert public["read"] is False and public["status"] == "blocked"
    assert "needs_confirmation" not in public
    assert app.agent_db.one("SELECT cursor FROM agent_ingest_sources WHERE source='agent.cursor'")["cursor"] == '{"keep": 7}'

    ctx = _ctx_scope(app)
    _assert_policy_incomplete(ctx)
    assert {"cursor", "cursor_db"} <= set(ctx.sources_disabled)
    # 重启后保持保守排除，不因默认 true / updated_at / 行顺序自行消解。
    ai2 = _new_ai(app, home)
    assert ai2.agent_on("cursor") is False
    assert app.db.kv_get(POLICY_KEY) == raw


def test_disagreeing_legacy_parser_rows_are_conflict_until_explicit_resolution(app, tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    _set_legacy_row(app, "agent.cursor", True)
    _set_legacy_row(app, "agent.cursor_db", False)
    ai = _new_ai(app, home)
    assert ai.agent_on("cursor") is False
    assert _scan_cursor(app, home) == 0 and _cursor_obs(app) == 0
    assert _status_agent(ai)["source_policy"]["status"] == "blocked"
    _assert_policy_incomplete(_ctx_scope(app))
    listed = asyncio.run(_rpc(app, "sources.list", {}))
    row = next(s for s in listed["sources"] if s["source"] == "agent.cursor")
    assert row["read_enabled"] is False
    assert "needs_confirmation" not in row["source_policy"]
    assert not any("确认" in note for note in row.get("notes") or [])
    assert any("保守排除" in note for note in row.get("notes") or [])

    out = asyncio.run(_rpc(app, "sources.set", {"source": "agent.cursor", "read_enabled": True}))
    assert out["source"]["read_enabled"] is True
    assert ai.agent_on("cursor") is True
    for source in ("agent.cursor", "agent.cursor_db"):
        assert app.ingest.get_source(source)["read_enabled"] is True
    assert _scan_cursor(app, home) > 0 and _cursor_obs(app) > 0
    assert _status_agent(ai)["source_policy"]["status"] == "resolved"
    assert "cursor" not in _ctx_scope(app).source_policy_unresolved


@pytest.mark.parametrize("old,new,resolve", [(True, False, True), (False, True, False)])
def test_existing_sources_set_entry_resolves_conflict_and_persists(app, tmp_path, monkeypatch, old, new, resolve):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    _set_legacy_row(app, "agent.cursor", old)
    _set_legacy_row(app, "agent.cursor_db", old)
    _set_agents_kv(app, {"cursor": new})
    ai = _new_ai(app, home)
    assert ai.agent_on("cursor") is False
    out = asyncio.run(_rpc(app, "sources.set", {"source": "agent.cursor", "read_enabled": resolve}))
    assert out["source"]["read_enabled"] is resolve
    assert out["source"]["source_policy"]["status"] == "resolved"

    # 两个物理 parser 的旧行、旧 settings 与新唯一策略一起更新；不删历史、不碰游标。
    for source in ("agent.cursor", "agent.cursor_db"):
        assert app.ingest.get_source(source)["read_enabled"] is resolve
    assert json.loads(app.db.kv_get(SETTINGS_KEY))["agents"]["cursor"] is resolve
    assert json.loads(app.db.kv_get(POLICY_KEY))["agents"]["cursor"]["read"] is resolve
    raw = app.db.kv_get(POLICY_KEY)
    ai2 = _new_ai(app, home)
    assert ai2.agent_on("cursor") is resolve
    assert ai.remote.on_for("cursor", "dev-1") is resolve
    assert app.db.kv_get(POLICY_KEY) == raw
    assert _status_agent(ai2)["source_policy"]["status"] == "resolved"
    assert "cursor" not in _ctx_scope(app).source_policy_unresolved
    got = _scan_cursor(app, home)
    assert (got > 0) is resolve
    assert (_cursor_obs(app) > 0) is resolve


@pytest.mark.parametrize("old,new,resolve", [(True, False, True), (False, True, False)])
def test_agents_ingest_set_also_explicitly_resolves_and_mirrors_both_parsers(app, tmp_path, monkeypatch, old, new, resolve):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    _set_legacy_row(app, "agent.cursor", old)
    _set_legacy_row(app, "agent.cursor_db", old)
    _set_agents_kv(app, {"cursor": new})
    ai = _new_ai(app, home)
    out = asyncio.run(_rpc(app, "agents.ingest.set", {"agents": {"cursor": resolve}}))
    row = next(a for a in out["agents"] if a["agent"] == "cursor")
    assert row["enabled"] is resolve and row["source_policy"]["status"] == "resolved"
    assert ai.agent_on("cursor") is resolve
    for source in ("agent.cursor", "agent.cursor_db"):
        assert app.ingest.get_source(source)["read_enabled"] is resolve
    assert (_scan_cursor(app, home) > 0) is resolve


# ---------------------------------------------------------------- 两 parser、远端、去重、模型输入、年报


def test_both_parsers_share_one_switch_and_same_session_is_deduped(app, tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home, session="same-session", text="同一次 Cursor 会话只说一次")
    ai = _new_ai(app, home)
    stats = ai.scanner.scan(["cursor", "cursor_db"])
    assert stats["errors"] == 0 and stats["observations"] > 0
    # 同会话先从 transcript 读过，cursor_db 不应再产一份（常规采集去重）。
    assert _cursor_obs(app) > 0
    sids = app.agent_db.all("SELECT source_id, json_extract(state, '$.sid') AS sid FROM agent_ingest_files")
    assert {r["source_id"] for r in sids if r["sid"] == "same-session"} == {"cursor"}
    # 年报层也按 transcript 覆盖 cursor_db（同会话只算一次）。
    ctx = _ctx_scope(app)
    data = census.scan(home=home, year=YEAR, tz=TZ, workers=1, ctx=ctx, cache=False)
    assert data["scan"]["agents"] == ["cursor"]
    assert data["sessions"]["total"] == 1
    assert data["scan"]["source_policy"]["complete"] is True
    # 只有 IDE 聊天库的一条新会话由 cursor_db 自己读出，证明第二个物理 parser 不是摆设。
    _write_cursor_db(home, "db-only", "只有 IDE 聊天库里的一条会话")
    assert ai.scanner.scan(["cursor", "cursor_db"])["observations"] > 0
    sids = app.agent_db.all("SELECT source_id, json_extract(state, '$.sid') AS sid FROM agent_ingest_files")
    assert {r["source_id"] for r in sids if r["sid"] == "db-only"} == {"cursor_db"}
    data2 = census.scan(home=home, year=YEAR, tz=TZ, workers=1, ctx=ctx, cache=False)
    assert data2["sessions"]["total"] == 2  # 同会话仍只一份 + db-only 一份

    # 关掉唯一逻辑开关后，两个 parser 新出现的会话都不扫描；再打开后两者都恢复。
    boot = asyncio.run(_rpc(app, "sources.set", {"source": "agent.cursor", "read_enabled": False}))
    assert boot["source"]["source_policy"]["status"] == "resolved"
    _write_cursor_transcript(home, "after-off-tx", "OFF_TX_SHOULD_NOT_READ")
    _write_cursor_db(home, "after-off-db", "OFF_DB_SHOULD_NOT_READ")
    obs_count, file_count = _cursor_obs(app), int(app.agent_db.one("SELECT COUNT(*) AS n FROM agent_ingest_files")["n"])
    assert _scan_cursor(app, home) == 0 and _cursor_obs(app) == obs_count
    assert int(app.agent_db.one("SELECT COUNT(*) AS n FROM agent_ingest_files")["n"]) == file_count
    asyncio.run(_rpc(app, "sources.set", {"source": "agent.cursor", "read_enabled": True}))
    assert _scan_cursor(app, home) > 0
    new_sids = app.agent_db.all("SELECT source_id, json_extract(state, '$.sid') AS sid FROM agent_ingest_files")
    assert {r["source_id"] for r in new_sids if r["sid"] == "after-off-tx"} == {"cursor"}
    assert {r["source_id"] for r in new_sids if r["sid"] == "after-off-db"} == {"cursor_db"}


def test_resolution_via_cursor_db_source_entry_controls_both_parsers(app, tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    _set_legacy_row(app, "agent.cursor", False)
    _set_legacy_row(app, "agent.cursor_db", False)
    _set_agents_kv(app, {"cursor": True})
    ai = _new_ai(app, home)
    assert ai.agent_on("cursor") is False
    out = asyncio.run(_rpc(app, "sources.set", {"source": "agent.cursor_db", "read_enabled": True}))
    assert out["source"]["read_enabled"] is True and out["source"]["source_policy"]["status"] == "resolved"
    assert ai.agent_on("cursor") is True and ai.remote.on_for("cursor", "dev-1") is True
    for source in ("agent.cursor", "agent.cursor_db"):
        assert app.ingest.get_source(source)["read_enabled"] is True
    assert _scan_cursor(app, home) > 0 and _cursor_obs(app) > 0


def test_remote_and_local_and_model_inputs_follow_one_off_decision(app, tmp_path, monkeypatch, fake_llm):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home, session="cur-model", text="关闭后不许进入模型的 Cursor 原话")
    ai = _new_ai(app, home)
    ai._save({**ai.settings(), "local": True})
    assert _scan_cursor(app, home) > 0
    ai.scanner.now = lambda: time.time() + 7200
    assert ai.scanner.close_idle() > 0
    assert history_loop.sessions(app)
    before_recent = agent_recent._collect(app, {"since_hours": 24 * 400, "limit": 10})
    assert any(s["tool"] == "Cursor" for s in before_recent["sessions"])

    # 旧行开着、新设置关着 = 内部状态不一致：保守排除，实际扫描、远端、两个模型入口与年报都不读。
    _set_legacy_row(app, "agent.cursor", True)
    _set_agents_kv(app, {"cursor": False})
    ai = _new_ai(app, home)
    assert ai.agent_on("cursor") is False
    assert ai.remote.on_for("cursor", "dev-1") is False
    ai._save({**ai.settings(), "local": False})
    plan = ai.remote.plan({"platform": "macos", "home": str(home)}, "dev-1")
    plan_ids = {s["id"] for s in plan["sources"]}
    assert "cursor" not in plan_ids and "cursor_db" not in plan_ids
    assert _scan_cursor(app, home) == 0
    assert history_loop.sessions(app) == []
    recent = agent_recent._collect(app, {"since_hours": 24 * 400, "limit": 10})
    assert not recent["sessions"] and "Cursor" in recent.get("read_off", [])
    calls_before = len(fake_llm.calls)
    summarized = asyncio.run(app.ingest.observations_to_items())
    assert summarized["observations"] == 0 and summarized["skipped_sources"] == ["agent.cursor"]
    assert len(fake_llm.calls) == calls_before, "关掉的来源即使有历史待摘要观察也不能进入模型"
    data = census.scan(home=home, year=YEAR, tz=TZ, workers=1, ctx=_ctx_scope(app), cache=False)
    assert data["scan"]["agents"] == []
    assert data["sessions"]["total"] == 0
    assert "CURSOR_SECRET_POLICY_TOKEN" not in json.dumps(data, ensure_ascii=False)
    assert data["prompt_pool"] == []
    assert data["scan"]["source_policy"]["complete"] is False
    assert "cursor" in data["scan"]["source_policy"]["blocked"]


def test_excluded_policy_marks_annual_incomplete_without_confirmation_prompt(app, tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    _set_legacy_row(app, "agent.cursor", False)
    _set_agents_kv(app, {"cursor": True})
    _new_ai(app, home)
    ctx = _ctx_scope(app)
    _assert_policy_incomplete(ctx)
    data = census.scan(home=home, year=YEAR, tz=TZ, workers=1, ctx=ctx, cache=False)
    policy = data["scan"]["source_policy"]
    assert policy["complete"] is False
    assert "cursor" in policy["blocked"]
    assert data["scan"]["agents"] == [] and data["sessions"]["total"] == 0
    assert "CURSOR_SECRET_POLICY_TOKEN" not in json.dumps(data, ensure_ascii=False)

    from pam.annual_report import rpc as annual_rpc
    usage = annual_rpc.usage(app)
    assert usage["ok"] is True
    assert usage["source_policy"]["complete"] is False
    assert "cursor" in usage["source_policy"]["blocked"]
    report = annual_rpc.generate(app, force=True)
    assert report["ok"] is True and report["source_policy"]["complete"] is False
    assert "cursor" in report["source_policy"]["blocked"]
    assert "CURSOR_SECRET_POLICY_TOKEN" not in json.dumps(report, ensure_ascii=False)

    # 显式排除后，内部状态不一致消失，年报能明确给出完整口径（空盘是完整统计）。
    asyncio.run(_rpc(app, "sources.set", {"source": "agent.cursor", "read_enabled": False}))
    ctx2 = _ctx_scope(app)
    assert "cursor" not in ctx2.source_policy_unresolved and "cursor" not in ctx2.source_policy_blocked
    data2 = census.scan(home=home, year=YEAR, tz=TZ, workers=1, ctx=ctx2, cache=False)
    assert data2["scan"]["source_policy"]["complete"] is True
    assert data2["sessions"]["total"] == 0


def test_annual_cache_is_invalidated_when_cursor_policy_toggles(app, tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    app.ingest.register_source("agent.cursor", platform="core", origin_kind="agent_runtime")
    from pam.annual_report import rpc as annual_rpc
    # 本用例只验源开关切换导致年报缓存失效：显式走离线单测路径（_caller_for -> None），不碰模型链路；
    # 真宿主 _KindCaller 没回包会被 fail-closed 门禁拦下（不回退离线模板），与本用例关注点无关。
    monkeypatch.setattr(annual_rpc, "_caller_for", lambda *a, **k: None)
    first = annual_rpc.generate(app, force=True)
    assert first["ok"] is True and first["source_policy"]["complete"] is True
    state = annual_rpc.load_state(app)
    assert "cursor" in state["census"]["scan"]["agents"]
    assert state["census"]["sessions"]["total"] == 1

    asyncio.run(_rpc(app, "sources.set", {"source": "agent.cursor", "read_enabled": False}))
    assert app.agent_ingest.agent_on("cursor") is False
    ctx_off = _ctx_scope(app)
    assert {"cursor", "cursor_db"} <= set(ctx_off.sources_disabled)
    # 不带 force 也必须重扫：旧缓存里还留着刚被关掉的 Cursor，不得复用为完整统计 / 模型输入。
    second = annual_rpc.generate(app)
    assert second["ok"] is True and second["source_policy"]["complete"] is True
    state2 = annual_rpc.load_state(app)
    assert second["sessions"] == 0, (state2["census"]["scan"], state2["meta"].get("census"))
    assert state2["census"]["scan"]["agents"] == []
    assert "CURSOR_SECRET_POLICY_TOKEN" not in json.dumps(state2, ensure_ascii=False)

    asyncio.run(_rpc(app, "sources.set", {"source": "agent.cursor", "read_enabled": True}))
    third = annual_rpc.generate(app)
    assert third["ok"] is True and third["sessions"] == 1
    assert "cursor" in annual_rpc.load_state(app)["census"]["scan"]["agents"]


def test_resolution_never_deletes_history_observations_raw_files_or_scan_cursors(app, tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    ai = _new_ai(app, home)
    assert ai.scanner.scan(["cursor", "cursor_db"])["observations"] > 0
    app.ingest.set_cursor("agent.cursor", {"offset": 42, "history": {"cur-policy": 9}})
    raw_file = app.raw_dir / "agent.cursor" / "kept.txt" if hasattr(app, "raw_dir") else app.cfg.data_dir / "raw" / "agent.cursor" / "kept.txt"
    raw_file.parent.mkdir(parents=True, exist_ok=True)
    raw_file.write_text("raw-kept", encoding="utf-8")
    obs_before = _cursor_obs(app)
    files_before = app.agent_db.all("SELECT path, offset, state FROM agent_ingest_files ORDER BY path")
    # 通过显式排除从开切到关：观察、原始文件、parser 水位、ingest 游标全部保留。
    asyncio.run(_rpc(app, "sources.set", {"source": "agent.cursor", "read_enabled": False}))
    assert ai.agent_on("cursor") is False
    assert _cursor_obs(app) == obs_before
    assert app.agent_db.all("SELECT path, offset, state FROM agent_ingest_files ORDER BY path") == files_before
    assert app.ingest.get_source("agent.cursor")["cursor"] == {"offset": 42, "history": {"cur-policy": 9}}
    assert raw_file.read_text(encoding="utf-8") == "raw-kept"
    # 再开回来也不从头抹掉游标。
    asyncio.run(_rpc(app, "sources.set", {"source": "agent.cursor", "read_enabled": True}))
    assert ai.agent_on("cursor") is True
    assert app.ingest.get_source("agent.cursor")["cursor"] == {"offset": 42, "history": {"cur-policy": 9}}
    assert _cursor_obs(app) == obs_before


def test_global_off_blocked_dir_and_forget_guards_remain_intact(app, tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    text = "被屏蔽目录里的话与被遗忘词。"
    _write_cursor_pair(home, text=text)
    ai = _new_ai(app, home)
    assert ai.agent_on("cursor") is True

    app.modules.set("agent_ingest", False)
    assert ai.on() is False
    app.ingest.register_source("agent.cursor", platform="core", origin_kind="agent_runtime")
    app.modules.set("ingest", False)
    accepted = ai.accept([{"source": "agent:cursor", "kind": "agent.transcript", "text": "全局关闭不读",
                           "observed_at": time.time(), "content_hash": "global-off"}])
    assert accepted.deferred and accepted.reason == "module_off"
    assert _cursor_obs(app) == 0

    # 恢复模块：屏蔽目录与遗忘词由年报上下文继续生效。
    app.modules.set("agent_ingest", True)
    app.modules.set("ingest", True)
    (app.cfg.data_dir / "blocked_folders.json").write_text(json.dumps(["/Users/secret/project"]), encoding="utf-8")
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO forget_block(term, label, exclude, created_at) VALUES(?,?,?,?)",
                  ("被遗忘词", "", "[]", time.time()))
    ctx = _ctx_scope(app)
    assert "/Users/secret/project" in ctx.blocked_dirs
    assert ctx.allows_path("/Users/secret/project/file") is False
    assert "被遗忘词" in ctx.forgotten
    assert "被遗忘词" not in ctx.scrub(text)


def test_host_policy_unreadable_fails_closed(app, tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    original_sources = app.ingest.sources

    def broken_sources():
        raise OSError("ingest_sources unreadable")

    monkeypatch.setattr(app.ingest, "sources", broken_sources)
    with pytest.raises(PrivacyPolicyUnavailable):
        _ctx_scope(app)
    monkeypatch.setattr(app.ingest, "sources", original_sources)

    # 策略 KV 损坏同样不得放行：两个 Cursor parser 均被挡，并明确 blocked。
    app.db.kv_set(POLICY_KEY, "{not-json")
    ai = _new_ai(app, home)
    assert ai.agent_on("cursor") is False
    assert _scan_cursor(app, home) == 0 and _cursor_obs(app) == 0
    ctx = _ctx_scope(app)
    assert "cursor" in ctx.source_policy_blocked
    assert {"cursor", "cursor_db"} <= set(ctx.sources_disabled)
    data = census.scan(home=home, year=YEAR, tz=TZ, workers=1, ctx=ctx, cache=False)
    assert data["scan"]["source_policy"]["complete"] is False
    assert "cursor" in data["scan"]["source_policy"]["blocked"]
    assert data["sessions"]["total"] == 0


@pytest.mark.parametrize("read", [True, False])
def test_explicit_canonical_decision_wins_over_stale_mirrors_and_is_idempotent(app, tmp_path, monkeypatch, read):
    """新设置入口留下的明确决定（授权/关闭）是唯一真源；异常旧行、旧镜像不一致不再要求确认，也不改走默认值。"""
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    app.db.kv_set(POLICY_KEY, json.dumps({
        "version": 1,
        "agents": {"cursor": {"read": read, "status": "resolved", "reason": "user_selected",
                              "inputs": {"ingest_sources": {}, "agent_settings": read}}},
    }))
    _set_legacy_row(app, "agent.cursor", not read)
    _set_legacy_row(app, "agent.cursor_db", not read)
    _set_agents_kv(app, {"cursor": not read})
    ai = _new_ai(app, home)
    raw_before = app.db.kv_get(POLICY_KEY)
    assert ai.agent_on("cursor") is read
    assert ai.remote.on_for("cursor", "dev-1") is read
    status = _status_agent(ai)
    assert status["enabled"] is read and status["source_policy"]["read"] is read
    assert status["source_policy"]["status"] == "resolved"
    assert status["source_policy"].get("needs_confirmation") is not True
    assert json.loads(app.db.kv_get(SETTINGS_KEY))["agents"]["cursor"] is read
    assert app.ingest.get_source("agent.cursor")["read_enabled"] is read
    assert app.ingest.get_source("agent.cursor_db")["read_enabled"] is read
    from pam.agent_ingest import policy as agent_policy
    public = agent_policy.public_decision(app.db, "cursor", sources_db=app.agent_db)
    assert public["read"] is read and public["status"] == "resolved"
    assert "needs_confirmation" not in public

    ai2 = _new_ai(app, home)
    assert ai2.agent_on("cursor") is read
    assert app.db.kv_get(POLICY_KEY) == raw_before
    assert (_scan_cursor(app, home) > 0) is read
    assert (_cursor_obs(app) > 0) is read


@pytest.mark.parametrize("kind", ["bare_row", "numeric_setting", "invalid_row"])
def test_bare_and_abnormal_legacy_inputs_stay_consistent_across_restart(app, tmp_path, monkeypatch, kind):
    home = _home(tmp_path, monkeypatch)
    _write_cursor_pair(home)
    if kind == "bare_row":
        _set_legacy_row(app, "cursor", False)  # 旧评测/旧库里的裸 parser 行
    elif kind == "numeric_setting":
        _set_agents_kv(app, {"cursor": 0})
    else:
        _set_legacy_row(app, "agent.cursor", 2)
    ai = _new_ai(app, home)
    assert ai.agent_on("cursor") is False
    raw = app.db.kv_get(POLICY_KEY)
    status = _status_agent(ai)["source_policy"]
    assert status["read"] is False and status.get("needs_confirmation") is not True
    if kind == "invalid_row":
        assert status["status"] == "blocked" and not raw
        _assert_policy_incomplete(_ctx_scope(app))
        listed = asyncio.run(_rpc(app, "sources.list", {}))
        row = next(s for s in listed["sources"] if s["source"] == "agent.cursor")
        assert not any("确认" in note for note in row.get("notes") or [])
    else:
        assert status["status"] == "migrated" and raw
        assert json.loads(raw)["agents"]["cursor"]["read"] is False
        assert json.loads(app.db.kv_get(SETTINGS_KEY))["agents"]["cursor"] is False
    assert _scan_cursor(app, home) == 0 and _cursor_obs(app) == 0

    ai2 = _new_ai(app, home)
    assert ai2.agent_on("cursor") is False
    assert app.db.kv_get(POLICY_KEY) == raw
    assert _status_agent(ai2)["source_policy"]["read"] is False
    if kind == "invalid_row":
        out = asyncio.run(_rpc(app, "sources.set", {"source": "agent.cursor", "read_enabled": True}))
        assert out["source"]["read_enabled"] is True
        assert out["source"]["source_policy"]["status"] == "resolved"
        assert ai2.agent_on("cursor") is True
        assert _scan_cursor(app, home) > 0 and _cursor_obs(app) > 0
