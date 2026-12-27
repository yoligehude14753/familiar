# RC6 G1：产品内部读取 → 模型 → 最终渲染的隐私回归（只用 tmp 盘面 / 合成 utterance，不读真实 HOME / eval）。
#
# 覆盖三条内部模型通路：
#   1. context.agent_sessions（ingest/agent_recent.py）返回给模型的工具结果；
#   2. history_loop._one_project / session_text 送进 goal.history 的摘要 task；
#   3. Summarizer._plan / task / summarize 送进 memory_writer 的摘要 task；
# 以及 annual_report.census.scan → narrative/render 的最终 HTML。命中 blocked_folders 的会话 / 观察整条不进；
# 命中 forget_block 或活跃墓碑的句子按句剔除，未命中的干净句子和正常数据保留；原始存储不改；
# 策略文件畸形或规则读取抛错时停通道，绝不当空清单放行。
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import finish, mk
from pam.annual_report import angles, census, familiar_context, narrative, render, semantics, themes
from pam.base.tool_api import ALLOW_ALL, Origin, ToolContext
from pam.ingest.agent_recent import agent_sessions
from pam.ingest.summarize import Deferred, Summarizer, plan
from pam.mem import history_loop
from pam.store.db import now

BLOCKED_DIR_MARKER = "RC6BLOCKEDDIR7419"
BLOCKED_SESSION_MARKER = "RC6BLOCKEDSESSION7382"
BLOCKED_PATH_MARKER = "RC6BLOCKEDPATH8645"
BLOCKED_OBS_MARKER = "RC6BLOCKEDOBS9461"
FORGOTTEN_MARKER = "rc6forgotten4178"
TOMBSTONE_MARKER = "rc6tombstone5296"
CLEAN_SENTENCE = "今天完成发布清单收尾。"
WEEK = 1762700000.0
TZ = "Asia/Shanghai"
YEAR = 2026


def _write_blocked(app, folders: list[str]) -> None:
    app.cfg.data_dir.mkdir(parents=True, exist_ok=True)
    (app.cfg.data_dir / "blocked_folders.json").write_text(json.dumps(folders, ensure_ascii=False), encoding="utf-8")


def _forget_and_tombstone(app) -> None:
    app.forget.block([FORGOTTEN_MARKER])
    with app.db.write() as c:
        c.execute(
            "INSERT INTO forget_tombstones(tombstone_id, kind, term, claim_id, created_at, released_at) VALUES(?,?,?,?,?,?)",
            (f"tomb:test:{TOMBSTONE_MARKER}", "term", TOMBSTONE_MARKER, None, now(), None),
        )


def _break_policy(app, broken: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if broken == "blocked":
        app.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        (app.cfg.data_dir / "blocked_folders.json").write_text("{not a list", encoding="utf-8")
        return
    real_all = app.db.all

    def unavailable(sql, *args, **kwargs):
        if "forget_block" in sql or "forget_tombstones" in sql:
            raise sqlite3.OperationalError("database is locked")
        return real_all(sql, *args, **kwargs)

    monkeypatch.setattr(app.db, "all", unavailable)


def _privacy_error():
    from pam.mem.privacy_scope import PrivacyScopeUnavailable

    return PrivacyScopeUnavailable


# ---------------------------------------------------------------- agent_recent 夹具


def _agent_add(app, agent, path, sid, cwd, ts, title, *, pending=None, done="", turns=2, parent=None, files=None):
    st = {"sid": sid, "cwd": cwd, "title": title, "turns": turns, "last_ts": ts,
          "files": files or [f"{cwd}/a.py"], "pending": pending or []}
    if parent:
        st["parent"] = parent
    with app.agent_db.write() as c:
        c.execute(
            "INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (path, agent, agent, 10, ts, 10, json.dumps(st, ensure_ascii=False), 0 if pending else 1, ts, ts),
        )
    if done:
        ref = path.split(":", 2)[-1] if path.startswith("node:") else path
        app.agent_ingest.sink([{
            "source": f"agent:{agent}", "kind": "agent.transcript", "observed_at": ts,
            "raw_ref": f"file://{ref}#seg0.0",
            "text": f"{agent} · {cwd} · 会话 {sid}\n\n{done}", "content_hash": f"h-{sid}",
        }])


def _msgs(ask, *steps):
    out = [{"role": "user", "text": ask, "ts": 1.0}]
    for s in steps:
        out.append({"role": "tool", "tool": s[1], "files": list(s[2:]), "text": "很长的工具输出 " * 20}
                   if s[0] == "tool" else {"role": "assistant", "text": s[1]})
    return out


async def _ask_recent(app, **args):
    return await agent_sessions(app, ToolContext("main", turn_id="t-rc6", origin=Origin.CHAT, allow=ALLOW_ALL), args)


# ---------------------------------------------------------------- history_loop 夹具


def _history_add(app, path, sid, cwd, ts, title, tail):
    st = {"sid": sid, "cwd": cwd, "title": title, "turns": 2, "last_ts": ts, "files": [f"{cwd}/release.md"]}
    with app.agent_db.write() as c:
        c.execute(
            "INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (path, "claude", "claude", 10, ts, 10, json.dumps(st, ensure_ascii=False), 1, ts, ts),
        )
    ref = path.split(":", 2)[-1] if path.startswith("node:") else path
    app.agent_ingest.sink([{
        "source": "agent:claude", "kind": "agent.transcript", "observed_at": ts,
        "raw_ref": f"file://{ref}#seg0.0",
        "text": f"Claude Code · {cwd} · 会话 {sid}\n\n[user] {title}\n\n[assistant] {tail}",
        "content_hash": f"h-{sid}",
    }])


class _Rnd:
    def __init__(self):
        self.stop = asyncio.Event()


# ---------------------------------------------------------------- annual_report 夹具


def _local_utc(local_iso: str) -> str:
    stamp = datetime.fromisoformat(local_iso).replace(tzinfo=timezone(timedelta(hours=8)))
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _usage(inp: int = 0, cached: int = 0, write: int = 0, out: int = 0) -> dict:
    return {"input_tokens": inp, "cache_read_input_tokens": cached,
            "cache_creation_input_tokens": write, "output_tokens": out}


def _claude_row(kind: str, local_iso: str, *, session: str, cwd: str, text: str = "",
                usage: dict | None = None, model: str = "claude-sonnet-4-6") -> dict:
    row = {"type": kind, "timestamp": _local_utc(local_iso), "cwd": cwd, "sessionId": session,
           "entrypoint": "cli", "isSidechain": False}
    message: dict = {"role": kind}
    if kind == "assistant":
        message["model"] = model
        message["content"] = [{"type": "text", "text": "好"}]
        if usage is not None:
            message["usage"] = usage
    else:
        message["content"] = text or "继续做这个"
    row["message"] = message
    return row


def _write_claude(home: Path, slug: str, session: str, rows: list[dict]) -> Path:
    path = home / ".claude" / "projects" / slug / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _repo(root: Path, rel: str, subdirs: tuple[str, ...] = ()) -> Path:
    base = root.joinpath(*rel.split("/"))
    (base / ".git").mkdir(parents=True, exist_ok=True)
    for sub in subdirs:
        (base / sub).mkdir(parents=True, exist_ok=True)
    return base


# ================================================================ 1. 内部工具返回 → 模型上下文


async def test_agent_sessions_filters_blocked_paths_and_forgotten_text(app, tmp_path):
    """第一阶段 + 第二阶段（agent_recent）：blocked cwd / 文件路径的会话整条不进工具返回；
    forget_block 与活跃墓碑命中的句子不进 asked/recent；干净会话及其数据照常保留；原始存储不改。"""
    blocked = tmp_path / BLOCKED_DIR_MARKER
    blocked.mkdir()
    _write_blocked(app, [str(blocked)])
    _forget_and_tombstone(app)
    t = now()

    _agent_add(
        app, "cursor", "node:mac:/h/.cursor/active.jsonl", "a1", "/p/active", t - 60, "整理发布清单",
        pending=_msgs(
            f"整理发布清单。旧记录 {FORGOTTEN_MARKER}。旧记录 {TOMBSTONE_MARKER}。",
            ("tool", "Edit", "/p/active/release.md"),
            ("say", f"发布清单已整理完。旧备注 {FORGOTTEN_MARKER}。另一备注 {TOMBSTONE_MARKER}。"),
        ),
        files=["/p/active/release.md"],
    )
    _agent_add(
        app, "codex", f"node:mac:{blocked}/.codex/blocked.jsonl", "b1", str(blocked / "secret-app"), t - 30,
        f"秘密发布 {BLOCKED_SESSION_MARKER}",
        pending=_msgs(f"把 {BLOCKED_SESSION_MARKER} 原话交给模型。", ("say", f"进度 {BLOCKED_SESSION_MARKER}")),
    )
    _agent_add(
        app, "claude", f"node:mac:{blocked}/.claude/path-blocked.jsonl", "p1", "/p/visible", t - 40,
        f"路径被屏蔽 {BLOCKED_PATH_MARKER}",
        pending=_msgs(f"路径里的原话 {BLOCKED_PATH_MARKER}。", ("say", "仍在处理。")),
    )

    result = await _ask_recent(app)
    blob = json.dumps(result, ensure_ascii=False)

    assert [s["tool"] for s in result["sessions"]] == ["Cursor"]
    assert [r["tool"] for r in result["tools"]] == ["Cursor"]
    only = result["sessions"][0]
    assert only["project"] == "/p/active"
    assert only["asked"] == "整理发布清单。"
    assert "发布清单已整理完。" in only["recent"]
    assert only["files"] == ["release.md"]
    for marker in (BLOCKED_DIR_MARKER, BLOCKED_SESSION_MARKER, BLOCKED_PATH_MARKER, FORGOTTEN_MARKER, TOMBSTONE_MARKER):
        assert marker not in blob
    assert "Codex" not in blob and "Claude Code" not in blob
    assert not result.get("read_off")

    # 原始存储没有被过滤动作改写：原文 / 屏蔽会话仍在库里，下一次策略变化后仍可恢复读取。
    stored_states = "\n".join(str(r["state"]) for r in app.agent_db.all("SELECT state FROM agent_ingest_files"))
    assert FORGOTTEN_MARKER in stored_states and TOMBSTONE_MARKER in stored_states
    assert BLOCKED_SESSION_MARKER in stored_states and BLOCKED_PATH_MARKER in stored_states


# ================================================================ 2. history_loop → 模型 task


async def test_history_summary_task_filters_blocked_and_forgotten_before_model(app, tmp_path, monkeypatch, fake_llm):
    """第二阶段（history_loop）：blocked 目录会话不进 goal.history 的 task/messages（整条、连模型都不调）；
    活跃会话里遗忘词 / 墓碑句被剔除，正常句保留；session_text 本身也不回传命中内容，原库不改。"""
    blocked = tmp_path / BLOCKED_DIR_MARKER
    blocked.mkdir()
    _write_blocked(app, [str(blocked)])
    _forget_and_tombstone(app)
    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    history_loop.install(app)
    t = now()

    _history_add(app, "/h/.claude/projects/active/s1.jsonl", "a1", "/p/active", t - 86400, "整理发布清单",
                 f"旧记录 {FORGOTTEN_MARKER}。旧记录 {TOMBSTONE_MARKER}。{CLEAN_SENTENCE}")
    _history_add(app, f"node:mac:{blocked}/.claude/projects/secret/s2.jsonl", "b1", str(blocked / "secret-app"),
                 t - 3600 * 36, f"秘密发布 {BLOCKED_SESSION_MARKER}", f"原话 {BLOCKED_SESSION_MARKER}。")

    all_sessions = history_loop.sessions(app, limit=10)
    active = next(s for s in all_sessions if s["project"] == "/p/active")
    closed = next(s for s in all_sessions if s["project"].startswith(str(blocked)))

    assert FORGOTTEN_MARKER not in history_loop.session_text(app, active)
    assert TOMBSTONE_MARKER not in history_loop.session_text(app, active)
    assert CLEAN_SENTENCE in history_loop.session_text(app, active)
    assert history_loop.session_text(app, closed) == ""

    fake_llm.responder = lambda messages, role, tools: json.dumps(
        {"project": {"name": "active", "goal": "完成发布清单"}, "todos": []}, ensure_ascii=False)
    tally = history_loop.Pull()
    await history_loop._one_project(app, _Rnd(), ("", "/p/active"), [active, closed], tally)

    assert len(fake_llm.calls) == 1 and tally.projects == 1
    sent = json.dumps(fake_llm.calls[0]["messages"], ensure_ascii=False)
    assert CLEAN_SENTENCE in sent and "整理发布清单" in sent
    for marker in (BLOCKED_DIR_MARKER, BLOCKED_SESSION_MARKER, FORGOTTEN_MARKER, TOMBSTONE_MARKER):
        assert marker not in sent

    # 被屏蔽项目单独成组也不能触发模型调用，不能把「没有可发内容」当成正常摘要。
    before = len(fake_llm.calls)
    await history_loop._one_project(app, _Rnd(), ("", str(blocked / "secret-app")), [closed], history_loop.Pull())
    assert len(fake_llm.calls) == before

    stored = "\n".join(str(r["text"]) for r in app.agent_db.all(
        "SELECT b.text FROM agent_observations o JOIN agent_observation_bodies b ON b.obs_id=o.id WHERE o.kind='agent.transcript'"))
    assert FORGOTTEN_MARKER in stored and TOMBSTONE_MARKER in stored and BLOCKED_SESSION_MARKER in stored


# ================================================================ 3. ingest Summarizer → 模型 task


def _obs(oid: str, kind: str, text: str, at: float, *, source: str = "import.files",
         raw_ref: str = "", entities: list[dict] | None = None) -> dict:
    return {"id": oid, "source": source, "kind": kind, "observed_at": at, "text": text,
            "entities": entities or [], "raw_ref": raw_ref}


async def test_summarizer_filters_blocked_observations_and_forgotten_sentences(app, tmp_path, fake_llm):
    """第二阶段（ingest/summarize）：blocked 目录的观察在 _plan 被整条排除；task / summarize 的模型 messages
    不含遗忘词 / 活跃墓碑命中句，干净句保留；units 归并文本也过滤；原观察不被修改。"""
    blocked = tmp_path / BLOCKED_DIR_MARKER
    blocked.mkdir()
    blocked_file = blocked / "secret.txt"
    blocked_file.write_text(BLOCKED_OBS_MARKER, encoding="utf-8")
    _write_blocked(app, [str(blocked)])
    _forget_and_tombstone(app)
    s = mk(app, Summarizer)

    blocked_obs = _obs(
        "obs_blocked", "file", f"文件 secret.txt\n{BLOCKED_OBS_MARKER} 不应进摘要。", WEEK,
        raw_ref=blocked_file.as_uri(), entities=[{"type": "file", "value": str(blocked_file)}],
    )
    active_obs = _obs(
        "obs_active", "file",
        f"用户整理发布清单。旧记录 {FORGOTTEN_MARKER}。旧记录 {TOMBSTONE_MARKER}。{CLEAN_SENTENCE}",
        WEEK + 1, source="import.mail", raw_ref="mail://release-note",
    )
    active_before = json.loads(json.dumps(active_obs, ensure_ascii=False))

    groups = s._plan([blocked_obs, active_obs], timezone.utc)
    grouped_ids = [o["id"] for g in groups for o in g["obs"]]
    assert grouped_ids == ["obs_active"]

    # 直接构造混有屏蔽观察的组，task 本身也必须过滤，不能依赖上游恰好分好组。
    mixed_task = s.task({"mode": "one", "kind": "file", "obs": [blocked_obs, active_obs]}, timezone.utc)
    assert CLEAN_SENTENCE in mixed_task and "用户整理发布清单" in mixed_task
    for marker in (BLOCKED_DIR_MARKER, BLOCKED_OBS_MARKER, FORGOTTEN_MARKER, TOMBSTONE_MARKER):
        assert marker not in mixed_task

    # rollup 生成的 digest unit 文本同样要按句剔除，不能绕过非 unit 路径。
    active_visit = _obs(
        "obs_visit", "browser.visit",
        f"发布清单。旧记录 {FORGOTTEN_MARKER}。{CLEAN_SENTENCE}\n[meta] domain=docs.example.test; visits=2",
        WEEK + 2, source="browser.mac", raw_ref="browser://history",
    )
    unit = {"text": f"2025-11-09（2025-W45）docs.example.test 访问 2 次：发布清单。旧记录 {FORGOTTEN_MARKER}。{CLEAN_SENTENCE}",
            "obs": [active_visit], "at": WEEK + 2}
    digest_task = s.task({"mode": "digest", "kind": "browsing", "units": [unit], "obs": [active_visit]}, timezone.utc)
    assert CLEAN_SENTENCE in digest_task and "docs.example.test" in digest_task
    for marker in (FORGOTTEN_MARKER, TOMBSTONE_MARKER):
        assert marker not in digest_task
    # 直接拿 plan() 生成的 unit 组（绕过 _plan）调用 task：带屏蔽 raw_ref 的 unit 也不得进提示词。
    blocked_visit = _obs(
        "obs_blocked_visit", "browser.visit", f"屏蔽访问标题 {BLOCKED_OBS_MARKER}\n[meta] domain=secret.example.test; visits=2",
        WEEK + 3, source="browser.mac", raw_ref=(blocked / "history.db").as_uri(),
    )
    direct_group = next(g for g in plan([blocked_visit, active_visit], timezone.utc) if g["mode"] == "digest")
    direct_task = s.task(direct_group, timezone.utc)
    assert CLEAN_SENTENCE in direct_task and "docs.example.test" in direct_task
    for marker in (BLOCKED_DIR_MARKER, BLOCKED_OBS_MARKER):
        assert marker not in direct_task

    seen: list[str] = []

    def reply(messages, role, tools):
        seen.append(json.dumps(messages, ensure_ascii=False))
        return finish(rows=[{"text": "用户完成发布清单收尾。", "refs": ["o1"]}])

    fake_llm.responder = reply
    specs = await s.summarize(app, [blocked_obs, active_obs])

    assert len(fake_llm.calls) == 1 and len(seen) == 1
    assert CLEAN_SENTENCE in seen[0]
    for marker in (BLOCKED_DIR_MARKER, BLOCKED_OBS_MARKER, FORGOTTEN_MARKER, TOMBSTONE_MARKER):
        assert marker not in seen[0]
    assert specs and specs[0]["refs"] == ["obs_active"]
    assert active_obs == active_before

    # 只有屏蔽观察的批次不调用模型、不产出条目。
    before_calls = len(fake_llm.calls)
    assert await s.summarize(app, [blocked_obs]) == []
    assert len(fake_llm.calls) == before_calls


# ================================================================ 4. 策略不可读：三条通路都停


@pytest.mark.parametrize("broken", ["blocked", "forgotten"])
async def test_agent_recent_policy_failure_fails_closed(app, tmp_path, monkeypatch, broken):
    t = now()
    _agent_add(app, "cursor", "node:mac:/h/.cursor/active.jsonl", "a1", "/p/active", t - 60, "整理发布清单",
               pending=_msgs("整理发布清单。", ("say", CLEAN_SENTENCE)))
    _break_policy(app, broken, monkeypatch)
    with pytest.raises(_privacy_error()):
        await _ask_recent(app)


@pytest.mark.parametrize("broken", ["blocked", "forgotten"])
async def test_history_policy_failure_fails_closed(app, tmp_path, monkeypatch, fake_llm, broken):
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    history_loop.install(app)
    _history_add(app, "/h/.claude/projects/active/s1.jsonl", "a1", "/p/active", now() - 86400, "整理发布清单", CLEAN_SENTENCE)
    active = history_loop.sessions(app, project=("", "/p/active"))
    assert len(active) == 1
    _break_policy(app, broken, monkeypatch)
    with pytest.raises(_privacy_error()):
        await history_loop._one_project(app, _Rnd(), ("", "/p/active"), active, history_loop.Pull())
    assert fake_llm.calls == []


@pytest.mark.parametrize("broken", ["blocked", "forgotten"])
async def test_summarizer_policy_failure_fails_closed(app, tmp_path, monkeypatch, fake_llm, broken):
    s = mk(app, Summarizer)
    active_obs = _obs("obs_active", "file", f"用户整理发布清单。{CLEAN_SENTENCE}", WEEK,
                      source="import.mail", raw_ref="mail://release-note")
    group = {"mode": "one", "kind": "file", "obs": [active_obs]}
    _break_policy(app, broken, monkeypatch)
    with pytest.raises(_privacy_error()):
        s.task(group, timezone.utc)
    with pytest.raises(Deferred) as deferred:
        await s.summarize(app, [active_obs])
    assert isinstance(deferred.value.__cause__, _privacy_error())
    assert fake_llm.calls == []


# ================================================================ 5. 最终渲染阶段：census.scan → HTML


def test_annual_scan_and_rendered_html_drop_blocked_and_forgotten_markers(app, tmp_path, monkeypatch):
    """第三阶段：real census.scan 吃真实 host_context（屏蔽目录 JSON + forget_block + 活跃墓碑）后，
    census 数据、语义/主题/视角/叙事与最终 HTML 都不含任一 marker；被屏蔽会话的大额 token 不计数，
    活跃会话的计数与同一段里的干净句照常保留。"""
    root = tmp_path / "annual-home"
    root.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    kept_prefixes = tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES", kept_prefixes)

    blocked_repo = _repo(root, f"work/{BLOCKED_DIR_MARKER}", ("cli",))
    active_repo = _repo(root, "work/final-delivery", ("cli",))
    _write_blocked(app, [str(blocked_repo)])
    _forget_and_tombstone(app)

    _write_claude(root, "proj-active", "a1", [
        _claude_row("assistant", "2026-09-02T10:00:00", session="a1", cwd=str(active_repo / "cli"),
                    usage=_usage(inp=10_000, out=1_000)),
        _claude_row("user", "2026-09-02T10:00:10", session="a1", cwd=str(active_repo / "cli"),
                    text=f"旧记录 {FORGOTTEN_MARKER}。旧记录 {TOMBSTONE_MARKER}。{CLEAN_SENTENCE}"),
    ])
    _write_claude(root, "proj-blocked", "b1", [
        _claude_row("assistant", "2026-09-05T04:50:00", session="b1", cwd=str(blocked_repo / "cli"),
                    usage=_usage(inp=500_000, out=50_000)),
        _claude_row("user", "2026-09-05T04:50:10", session="b1", cwd=str(blocked_repo / "cli"),
                    text=f"屏蔽目录原话 {BLOCKED_SESSION_MARKER}。"),
    ])

    ctx = familiar_context.host_context(app)
    assert str(blocked_repo) in ctx.blocked_dirs
    assert FORGOTTEN_MARKER in ctx.forgotten and TOMBSTONE_MARKER in ctx.forgotten

    data = census.scan(home=root, year=YEAR, tz=TZ, workers=1, ctx=ctx, cache=False)
    assert data["scan"]["blocked_sessions"] == 1
    assert data["sessions"]["total"] == 1
    assert data["tokens"]["total"] == 11_000
    # 新项目身份口径：未登记的普通目录只算零散活动，不能靠目录名变成项目；活动与干净原话仍保留。
    assert data["projects"]["count"] == 0
    assert data["projects"]["excluded"] == 1
    assert data["projects"]["unnamed"] == 1
    assert any(CLEAN_SENTENCE in item for item in data["prompt_pool"])

    semantic = semantics.build(data, call=None, context=ctx)
    themed = themes.build(data, call=None, semantic=semantic)
    angled = angles.build(data, call=None, semantic=semantic, context=ctx)
    story = narrative.build(data, angle=angled, call=None, semantic=semantic, themes=themed, context=ctx)
    html = render.render_html(data, story, semantic=semantic, themes=themed, angles=angled, lang="zh")

    markers = (BLOCKED_DIR_MARKER, BLOCKED_SESSION_MARKER, FORGOTTEN_MARKER, TOMBSTONE_MARKER)
    for stage in (data, semantic, themed, angled, story):
        blob = json.dumps(stage, ensure_ascii=False)
        for marker in markers:
            assert marker not in blob
    for marker in markers:
        assert marker not in html
