# RC6 R3 隐私根因回归：
#   R2-07 真实解析出的完整会话/相对路径/Read 文件集进入观察与摘要，受限会话不泄漏到摘要/历史/近况；
#   R2-08 会话正文按设备、来源、会话身份精确关联，关闭设备不串读；显式 cursor:null 损坏不默认授权且可恢复；
#   R2-09 命中隐私的图片撤下原图像素、旧识别缓存回放按当前策略复核、策略不可读不消耗识别重试；
#   R2-03 共享隐私基础：组合遗忘词跨标点、解禁时间边界、损坏 blocked_folders 配置。
# 只使用 tmp_path / 合成内容 / 假模型，不读真实用户资料。
from __future__ import annotations

import base64
import io
import json
from datetime import timezone

import pytest
from PIL import Image

from conftest import finish, mk
from pam.agent_ingest import obs, parse, policy
from pam.guard import credpaths
from pam.ingest import images, recognition
from pam.ingest.agent_recent import _collect as recent_collect
from pam.ingest.summarize import Summarizer, plan
from pam.mem import history_loop, privacy_scope
from pam.mem.privacy_scope import PrivacyScopeUnavailable
from pam.store.db import now
from pam.turn.turn_prompt import PromptBuilder

FORGOTTEN = "rc6r3forgotten"
TOMBSTONE = "rc6r3tombstone"
RELEASED = "rc6r3released"
RELEASED_AT = 1800000000.0
BLOCKED_DIR = "RC6R3BLOCKEDDIR"
SECRET_ASK = "RC6R3SECRETASK-末项命中屏蔽目录的原话"
SECRET_WORK = "RC6R3SECRETWORK-私有改动正文"
CLEAN_ASK = "整理公开发布清单"
CLEAN_WORK = "RC6R3CLEANWORK-正常改动"
ALLOWED_ASK = "RC6R3ALLOWEDDEVICE-授权设备问题"
ALLOWED_TAIL = "RC6R3ALLOWEDDEVICE-授权设备回复"
CLOSED_ASK = "RC6R3CLOSEDDEVICE-关闭设备问题"
CLOSED_TAIL = "RC6R3CLOSEDDEVICE-关闭设备回复"
T0 = 1794300000.0


def _write_blocked(app, folders: list[str]) -> None:
    app.cfg.data_dir.mkdir(parents=True, exist_ok=True)
    (app.cfg.data_dir / "blocked_folders.json").write_text(json.dumps(folders, ensure_ascii=False), encoding="utf-8")


def _forget_markers(app) -> None:
    app.forget.block([FORGOTTEN])
    with app.db.write() as c:
        c.execute(
            "INSERT INTO forget_tombstones(tombstone_id, kind, term, claim_id, created_at, released_at) VALUES(?,?,?,?,?,?)",
            (f"tomb:r3:{TOMBSTONE}", "term", TOMBSTONE, None, now(), None),
        )


def _claude(st: dict, sid: str, cwd, ts: float, msg: dict) -> list[dict]:
    return parse.parse_line("claude", {
        "type": msg.get("role") == "assistant" and "assistant" or "user", "sessionId": sid, "cwd": str(cwd),
        "timestamp": ts, "isSidechain": False, "message": msg,
    }, st)


def _tool(name: str, args: dict, ts: float) -> dict:
    return {"role": "assistant", "model": "claude-sonnet-4-6", "content": [{"type": "tool_use", "id": "t", "name": name, "input": args}]}


def _parsed_session(agent: str, sid: str, cwd, ask: str, tools: list[tuple[str, dict]], ts: float = T0) -> tuple[dict, list[dict], list[dict]]:
    """真实 parse 行 → 解析状态、原始段、全部观察候选（全文/intent/code_change/project）。"""
    st: dict = {}
    msgs = _claude(st, sid, cwd, ts, {"role": "user", "content": ask})
    for i, (name, args) in enumerate(tools):
        msgs += _claude(st, sid, cwd, ts + i + 1, _tool(name, args, ts + i + 1))
    parse.segment(st, msgs, seen_at=ts + len(tools) + 2)
    segs = parse.flush(st)
    path = f"/h/.claude/projects/{sid}.jsonl"
    rows = [r for seg in segs for r in obs.segment_rows(agent, st, seg, path, ts + len(tools) + 2)]
    project = obs.project_row(agent, st, path, ts + len(tools) + 2)
    if project:
        rows.append(project)
    return st, segs, rows


def _with_ids(sid: str, rows: list[dict]) -> list[dict]:
    return [{**r, "id": f"obs_{sid}_{i}"} for i, r in enumerate(rows, 1)]


# ================================================================ R2-07


async def test_r2_07_real_parse_250_edits_blocks_all_summary_derivatives_and_keeps_adjacent(app, tmp_path, fake_llm):
    blocked = (tmp_path / BLOCKED_DIR).resolve()
    blocked.mkdir()
    clean_cwd = (tmp_path / "clean-project").resolve()
    clean_cwd.mkdir()
    blocked_cwd = (tmp_path / "private-project").resolve()
    blocked_cwd.mkdir()
    _write_blocked(app, [str(blocked)])
    _forget_markers(app)

    # 249 个相对路径改动在允许目录，最后一项用相对 cwd 的方式落到屏蔽目录；Read 再显式带一个屏蔽文件。
    tools = [("Edit", {"file_path": f"src/file_{i:03d}.py", "old_string": "a", "new_string": f"x{i}"}) for i in range(249)]
    tools.append(("Edit", {"file_path": "../RC6R3BLOCKEDDIR/src/hit.py", "old_string": "a", "new_string": SECRET_WORK}))
    tools.append(("Read", {"file_path": "../RC6R3BLOCKEDDIR/README.md"}))
    st, _segs, secret_rows = _parsed_session("claude", "r3-secret", clean_cwd, SECRET_ASK, tools)
    assert len(st["privacy_files"]) == 251
    assert str(blocked / "src/hit.py") in st["privacy_files"]
    assert str(blocked / "README.md") in st["privacy_files"]
    assert all(not str(f).startswith("../") for f in st["privacy_files"])

    # 相邻正常会话必须继续被摘要，不能因为新增过滤整批丢弃。
    clean_tools = [("Edit", {"file_path": "src/main.py", "old_string": "a", "new_string": CLEAN_WORK}),
                   ("Read", {"file_path": "README.md"})]
    _cst, _csegs, clean_rows = _parsed_session("claude", "r3-clean", clean_cwd, CLEAN_ASK, clean_tools)

    secret_with_ids = _with_ids("secret", secret_rows)
    clean_with_ids = _with_ids("clean", clean_rows)
    s = mk(app, Summarizer)
    assert s._plan(secret_with_ids, timezone.utc) == []
    # 即使有人绕过 _plan 直接把原始组送进 task，写提示词之前仍按当前策略再清一次。
    raw_secret_groups = plan(secret_with_ids, timezone.utc)
    for g in raw_secret_groups:
        task = s.task(g, timezone.utc)
        assert SECRET_ASK not in task and SECRET_WORK not in task

    prompts: list[str] = []

    def reply(messages, role, tools_):
        prompts.append(json.dumps(messages, ensure_ascii=False))
        return finish(rows=[{"text": "用户整理了公开发布清单。", "refs": ["o1"]}])

    fake_llm.responder = reply
    specs = await s.summarize(app, [*secret_with_ids, *clean_with_ids])
    blob = "\n".join(prompts)
    assert prompts and CLEAN_ASK in blob and "src/main.py" in blob
    assert SECRET_ASK not in blob and SECRET_WORK not in blob and BLOCKED_DIR not in blob
    assert specs and all(SECRET_ASK not in json.dumps(x, ensure_ascii=False) for x in specs)


def test_r2_07_relative_read_path_reaches_observation_and_history_recent_metadata(app, tmp_path):
    blocked = (tmp_path / BLOCKED_DIR).resolve()
    blocked.mkdir()
    (blocked / "secret.txt").write_text("x", encoding="utf-8")
    clean_cwd = (tmp_path / "project").resolve()
    clean_cwd.mkdir()
    _write_blocked(app, [str(blocked)])
    _forget_markers(app)

    st, segs, rows = _parsed_session(
        "claude", "r3-read", clean_cwd, SECRET_ASK,
        [("Read", {"file_path": "../RC6R3BLOCKEDDIR/secret.txt"})],
    )
    assert str(blocked / "secret.txt") in st["privacy_files"]
    meta = [e for r in rows for e in r.get("entities", []) if isinstance(e, dict) and e.get("type") == privacy_scope.SESSION_ENTITY]
    assert meta and all(str(blocked / "secret.txt") in (m.get("files") or []) for m in meta)
    scope = privacy_scope.load(app)
    assert scope.session_blocked(st) is True
    assert all(scope.sanitize_observation(r) is None for r in rows)

    # 入库后历史/近况也不得包含该会话原文。
    sid = "r3-read"
    path = f"/h/.claude/projects/{sid}.jsonl"
    ts = T0
    with app.db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (path, "claude", "claude", 10, ts, 10, json.dumps(st, ensure_ascii=False), 1, ts, ts))
    assert app.agent_ingest.accept(rows).committed
    sessions = history_loop.sessions(app, project=("", str(clean_cwd)), limit=5)
    assert len(sessions) == 1
    assert history_loop.session_text(app, sessions[0]) == ""
    assert recent_collect(app, {"since_hours": 24 * 400, "limit": 10})["sessions"] == []


# ================================================================ R2-08


def _put_device_session(app, *, device: str, sid: str, cwd: str, ask: str, tail: str, ts: float,
                        files: list[str] | None = None) -> dict:
    path = f"node:{device}:/h/.claude/projects/shared/{sid}.jsonl"
    local = path.split(":", 2)[2]
    st = {"sid": sid, "cwd": cwd, "title": ask, "turns": 1, "tools": {"Read": 1},
          "files": files or [f"{cwd}/app.py"], "last_ts": ts}
    with app.db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (path, "claude", "claude", 10, ts, 10, json.dumps(st, ensure_ascii=False), 1, ts, ts))
    seg = {"index": 0, "part": 0, "msgs": [
        {"role": "user", "text": ask, "ts": ts - 10}, {"role": "assistant", "text": tail, "ts": ts - 5},
    ]}
    rows = obs.segment_rows("claude", st, seg, local, ts, device)
    assert app.agent_ingest.accept(rows, device_id=device).committed
    return next(s for s in history_loop.sessions(app, limit=20) if s["key"] == path)


async def test_r2_08_exact_device_source_session_and_closed_device_isolation(app, monkeypatch, fake_llm):
    app.ingest.register_source("agent.claude_code", platform="macos", origin_kind="agent_runtime")
    t = now() - 2 * 86400
    allowed = _put_device_session(app, device="mac", sid="same-sid", cwd="/p/shared", ask=ALLOWED_ASK, tail=ALLOWED_TAIL, ts=t)
    closed = _put_device_session(app, device="oldmac", sid="same-sid", cwd="/p/shared", ask=CLOSED_ASK, tail=CLOSED_TAIL, ts=t + 1)

    # 即使两台都还开着，读授权设备也只能读到自己的正文（不得按去掉 node 前缀的路径和 sid 混读）。
    own = history_loop.session_text(app, allowed)
    assert ALLOWED_ASK in own and ALLOWED_TAIL in own
    assert CLOSED_ASK not in own and CLOSED_TAIL not in own
    other = history_loop.session_text(app, closed)
    assert CLOSED_ASK in other and CLOSED_TAIL in other and ALLOWED_ASK not in other

    # 关闭旧设备：会话列表、直接回读、历史整理、近况工具全部排除它。
    app.ingest.set_device_switch("agent.claude_code", "oldmac", False)
    visible = history_loop.sessions(app, limit=20)
    assert [s["device"] for s in visible] == ["mac"]
    assert history_loop.session_text(app, closed) == ""
    assert history_loop.session_text(app, allowed) == own

    fake_llm.responder = lambda messages, role, tools: json.dumps({"project": {"name": "shared"}, "todos": []}, ensure_ascii=False)
    await history_loop._one_project(app, type("Rnd", (), {"stop": None})(), ("mac", "/p/shared"), [allowed, closed], history_loop.Pull())
    assert len(fake_llm.calls) == 1
    sent = json.dumps(fake_llm.calls[0]["messages"], ensure_ascii=False)
    assert ALLOWED_ASK in sent and ALLOWED_TAIL in sent
    assert CLOSED_ASK not in sent and CLOSED_TAIL not in sent and "oldmac" not in sent

    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    recent = recent_collect(app, {"since_hours": 24 * 400, "limit": 10})
    assert len(recent["sessions"]) == 1
    got = recent["sessions"][0]
    assert got["asked"] == ALLOWED_ASK and ALLOWED_TAIL in got["recent"]
    recent_blob = json.dumps(recent, ensure_ascii=False)
    assert CLOSED_ASK not in recent_blob and CLOSED_TAIL not in recent_blob and "oldmac" not in recent_blob


def test_r2_08_policy_explicit_null_is_corrupt_not_default_and_user_setting_recovers(app):
    app.ingest.register_source("agent.cursor", platform="macos", origin_kind="agent_runtime")
    app.db.kv_set(policy.POLICY_KEY, json.dumps({"version": policy.POLICY_VERSION, "agents": {"cursor": None}}))
    dec = policy.safe_evaluate_agent(app.db, "cursor")
    assert dec["read"] is False and dec["status"] == "blocked" and dec["reason"] == "policy_entry_unreadable"
    assert app.agent_ingest.agent_on("cursor") is False
    # 未显式出现的 agent 仍是合法缺省，不能把整个策略文档判坏。
    assert policy.effective_read(app.db, "codex") is True

    app.ingest.set_switches("agent.cursor", read_enabled=True)
    assert policy.effective_read(app.db, "cursor") is True
    assert app.agent_ingest.agent_on("cursor") is True
    assert app.db.kv_get(policy.POLICY_KEY) != json.dumps({"version": policy.POLICY_VERSION, "agents": {"cursor": None}})


# ================================================================ R2-09


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), (23, 107, 149)).save(buf, format="PNG")
    return buf.getvalue()


async def test_r2_09_recognize_hit_withdraws_raw_image_pixels_and_sends_clean_text(app, tmp_path, fake_llm):
    _forget_markers(app)
    p = tmp_path / "synthetic.png"
    data = _png()
    p.write_bytes(data)
    seen: list[dict] = []

    def reply(messages, role, tools):
        seen.append({"messages": messages})
        return finish(text=f"识别文字。旧记录 {FORGOTTEN}。", caption=f"正常描述。旧描述 {TOMBSTONE}。", sensitive="none")

    fake_llm.responder = reply
    result = await images.recognize(app, p, f"正常 OCR 文本。旧记录 {FORGOTTEN}。", urgent=False)
    assert result["text"] == "识别文字。" and result["caption"] == "正常描述。"
    assert result.get("sensitive") == "privacy" and result.get("_privacy_redacted") is True
    assert seen and len(seen) == 1
    blob = json.dumps(seen[0]["messages"], ensure_ascii=False)
    assert "正常 OCR 文本。" in blob and FORGOTTEN not in blob
    assert "image_url" not in blob and base64.b64encode(data).decode() not in blob


def _put_upload_with_result(app, *, fid: str, text: str, caption: str, created_at: float, name: str = "cache.png") -> tuple[str, bytes]:
    raw = _png()
    rel = f"uploads/2026-12-20/{fid}-{name}"
    dest = app.ws.path(rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    app.uploads.put({"file_id": fid, "session_id": "main", "name": name, "mime": "image/png", "size": len(raw),
                     "path": rel, "created_at": created_at, "scope": "session"})
    sha = f"sha-{fid}"
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO media_results(sha256, kind, status, urgent, text, caption, sensitive, created_at, done_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?)", (sha, "image", "done", 0, text, caption, None, created_at, created_at + 1))
        c.execute("INSERT OR REPLACE INTO media_refs(owner, ref_id, sha256, path, device_id, meta, delivered, created_at)"
                  " VALUES(?,?,?,?,?,?,?,?)", (recognition.UPLOAD, fid, sha, rel, None, "{}", 0, created_at))
    return fid, raw


def test_r2_09_cached_recognition_replay_is_rescrubbed_and_drops_pixels(app):
    _forget_markers(app)
    fid, raw = _put_upload_with_result(
        app, fid="upl_r3cache", text=f"正常缓存识别。旧记录 {FORGOTTEN}。", caption=f"正常描述。旧描述 {TOMBSTONE}。", created_at=now() - 100,
    )
    att = app.uploads.resolve([fid], "main")
    row = {"role": "user", "content": "看这张图", "meta": json.dumps({"attachments": att}, ensure_ascii=False)}
    messages = PromptBuilder.to_openai([row], uploads=app.uploads, lang="zh")
    blob = json.dumps(messages, ensure_ascii=False)
    assert "正常缓存识别。" in blob and "正常描述。" in blob
    assert FORGOTTEN not in blob and TOMBSTONE not in blob
    assert "image_url" not in blob and base64.b64encode(raw).decode() not in blob
    assert app.uploads.image_block(att[0]) is None
    # 复核不污染已存缓存，策略调整后仍可从原库重新清洗。
    stored = app.db.one("SELECT text, caption FROM media_results WHERE sha256=?", (f"sha-{fid}",))
    assert FORGOTTEN in stored["text"] and TOMBSTONE in stored["caption"]


async def test_r2_09_privacy_unavailable_does_not_consume_attempts_and_recovers(app, monkeypatch, fake_llm):
    _forget_markers(app)
    fid, _raw = _put_upload_with_result(app, fid="upl_r3retry", text="", caption="", created_at=now() - 1)
    att = app.uploads.get(fid)

    async def can_see(_app, _role):
        return True, "测试"

    monkeypatch.setattr(images, "can_see", can_see)
    monkeypatch.setattr(recognition, "kick", lambda _app: None)
    with app.db.write() as c:
        c.execute("UPDATE media_results SET status=?, urgent=0, text='', caption='', sensitive=NULL, attempts=0, error=NULL, done_at=NULL"
                  " WHERE sha256=?", (recognition.QUEUED, f"sha-{fid}"))
    assert recognition.submit(app, owner=recognition.UPLOAD, ref_id=fid, sha256=f"sha-{fid}", kind="image",
                              path=att["path"], urgent=False) == recognition.QUEUED
    seen: list[str] = []
    fake_llm.responder = lambda messages, role, tools: (seen.append(json.dumps(messages, ensure_ascii=False)),
                                                         finish(text="恢复后识别成功。", caption="正常图。", sensitive="none"))[1]

    real_load = privacy_scope.load

    def unavailable(_app):
        raise PrivacyScopeUnavailable("forgotten_unreadable")

    monkeypatch.setattr(privacy_scope, "load", unavailable)
    for _ in range(3):
        out = await recognition.run(app)
        assert out["done"] == 0 and out["left"] == 1
        row = app.db.one("SELECT status, attempts FROM media_results WHERE sha256=?", (f"sha-{fid}",))
        assert row == {"status": recognition.QUEUED, "attempts": 0}
    assert seen == [] and fake_llm.calls == []

    monkeypatch.setattr(privacy_scope, "load", real_load)
    out = await recognition.run(app)
    assert out["done"] == 1 and out["left"] == 0
    row = app.db.one("SELECT status, attempts, text FROM media_results WHERE sha256=?", (f"sha-{fid}",))
    assert row == {"status": recognition.DONE, "attempts": 0, "text": "恢复后识别成功。"}
    assert len(seen) == 1 and "image_url" in seen[0]


# ================================================================ R2-03 隐私基础


def test_r2_03_scrub_drops_sentence_spanning_forgotten_term_and_respects_release_time(app):
    scope = privacy_scope.PrivacyScope((), ("hello! project",), (), ((RELEASED, RELEASED_AT),))
    # 组合词自身含句末标点：先按完整原文匹配，再删命中覆盖到的句段，不能被拆开后重新拼回原文。
    assert scope.scrub("前文正常。他说 hello! project 很棒。后文保留。") == "前文正常。后文保留。"
    assert scope.scrub("他说 hello! project。正常。") == "正常。"
    # 已解禁墓碑只挡解禁前的内容；新活动保留。
    assert scope.scrub(f"旧记录 {RELEASED}。", at=RELEASED_AT - 1) == ""
    assert scope.scrub(f"新记录 {RELEASED}。", at=RELEASED_AT + 1) == f"新记录 {RELEASED}。"
    assert scope.scrub(f"时间不明 {RELEASED}。", at=None) == ""
    # 排除词仍是别人的名字，不能误伤新内容。
    excluded = privacy_scope.PrivacyScope((), ("alpha",), ("alphabet",))
    assert excluded.scrub("alphabet 是正常项目名。") == "alphabet 是正常项目名。"


def test_r2_03_blocked_folders_null_entry_is_corrupt_not_empty(app):
    path = app.cfg.data_dir / "blocked_folders.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[null]", encoding="utf-8")
    with pytest.raises((ValueError, TypeError)):
        credpaths.blocked_folders(app)
    with pytest.raises(PrivacyScopeUnavailable) as exc:
        privacy_scope.load(app)
    assert exc.value.reason == "blocked_dirs_unreadable"


# ================================================================ 第三轮复审新增（空设备 / 停设备待摘要 / 新图隐私标记）


async def test_r3_review_local_empty_device_and_named_device_same_path_do_not_mix(app):
    """本机设备 ID 为空不是通配符：与 node:mac 同路径同 sid 的新元数据会话必须严格按设备分离。"""
    app.ingest.register_source("agent.claude_code", platform="macos", origin_kind="agent_runtime")
    t = now() - 2 * 86400
    # 本机设备 ID 为空且路径无 node 前缀；与 node:mac 同本地路径、同 sid。
    local_path = "/h/.claude/projects/shared/same-empty.jsonl"
    st = {"sid": "same-empty", "cwd": "/p/shared", "title": "LOCALONLYBETA", "turns": 1, "tools": {}, "files": ["/p/shared/app.py"], "last_ts": t}
    seg = {"index": 0, "part": 0, "msgs": [{"role": "user", "text": "LOCALONLYBETA", "ts": t}, {"role": "assistant", "text": "LOCALTAIL", "ts": t + 1}]}
    with app.db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (local_path, "claude", "claude", 10, t, 10, json.dumps(st, ensure_ascii=False), 1, t, t))
    rows = obs.segment_rows("claude", st, seg, local_path, t + 2, None)
    assert app.agent_ingest.accept(rows, device_id=None).committed
    mac = _put_device_session(app, device="mac", sid="same-empty", cwd="/p/shared", ask="MACONLYGAMMA", tail="MACTAIL", ts=t + 1)
    local_s = next(s for s in history_loop.sessions(app, limit=20) if s["key"] == local_path)
    mac_s = next(s for s in history_loop.sessions(app, limit=20) if s["key"] == mac["key"])
    local_text = history_loop.session_text(app, local_s)
    mac_text = history_loop.session_text(app, mac_s)
    assert "LOCALONLYBETA" in local_text and "MACONLYGAMMA" not in local_text
    assert "MACONLYGAMMA" in mac_text and "LOCALONLYBETA" not in mac_text


async def test_r3_review_device_closed_before_summary_pending_observations_not_sent(app, fake_llm):
    app.ingest.register_source("agent.claude_code", platform="macos", origin_kind="agent_runtime")
    t = now() - 2 * 86400
    closed = _put_device_session(app, device="oldmac", sid="closed-pending", cwd="/p/closed", ask="CLOSEDONLYDELTA", tail="CLOSEDTAIL", ts=t)
    assert closed
    app.ingest.set_device_switch("agent.claude_code", "oldmac", False)
    before = len(fake_llm.calls)
    fake_llm.responder = lambda messages, role, tools: finish(rows=[{"text": "不应被发送。", "refs": []}])
    await app.ingest.observations_to_items(limit=50)
    sent = json.dumps(fake_llm.calls[before:], ensure_ascii=False)
    assert "CLOSEDONLYDELTA" not in sent and "CLOSEDTAIL" not in sent and "oldmac" not in sent
    pending = app.db.all("SELECT o.id, o.summarized_at FROM observations o WHERE o.source=? AND o.summarized_at IS NULL", ("agent.claude_code",))
    assert pending, "关闭设备的待摘要观察应保留原状，等重新开启后再摘"


async def test_r3_review_new_upload_scrubbed_ocr_and_sensitive_result_block_original_png(app, fake_llm, tmp_path):
    _forget_markers(app)
    raw = _png()
    rel = "uploads/2026-12-20/new-restricted.png"
    dest = app.ws.path(rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    for fid, sha, reply in (
        ("fid-scrubbed", "sha-scrubbed", finish(text=f"图上的字含旧记录 {FORGOTTEN}。", caption="正常描述。", sensitive="none")),
        ("fid-sensitive", "sha-sensitive", finish(text="", caption="", sensitive="id_doc")),
    ):
        app.uploads.put({"file_id": fid, "session_id": "main", "name": "new.png", "mime": "image/png", "size": len(raw),
                         "path": rel, "created_at": now(), "scope": "session"})
        recognition.submit(app, owner=recognition.UPLOAD, ref_id=fid, sha256=sha, kind="image", path=rel, urgent=True)
        fake_llm.responder = lambda messages, role, tools, _r=reply: _r
        found = await images.recognize(app, dest, "", urgent=True)
        recognition._save(app, sha, found)
        att = {"file_id": fid, "kind": "image", "mime": "image/png", "name": "new.png", "path": rel, "size": len(raw)}
        assert app.uploads.image_restricted(att) is True
        assert app.uploads.image_block(att) is None
        from pam.ingest.uploads import describe as describe_upload
        shown = describe_upload(att, "zh", uploads=app.uploads)
        assert FORGOTTEN not in shown and "没有读取" not in shown or fid == "fid-sensitive"
        if fid == "fid-sensitive":
            assert "敏感内容" in shown
    # 实际模型输入中两份附件都不能带原始 base64。
    built = PromptBuilder.to_openai([{"role": "user", "content": "看图", "created_at": now(),
        "meta": json.dumps({"attachments": [
            {"file_id": "fid-scrubbed", "kind": "image", "mime": "image/png", "name": "new.png", "path": rel, "size": len(raw)},
            {"file_id": "fid-sensitive", "kind": "image", "mime": "image/png", "name": "new.png", "path": rel, "size": len(raw)},
        ]})}], uploads=app.uploads, lang="zh")
    blob = json.dumps(built, ensure_ascii=False)
    assert "image_url" not in blob and base64.b64encode(raw).decode() not in blob
    assert FORGOTTEN not in blob


async def test_r3_review_scanner_late_read_file_retroactively_blocks_earlier_batch_observations(app, tmp_path, fake_llm):
    """Reviewer：首批 intent 的 privacy_session.files=[]；后批 Read 屏蔽文件后，旧观察必须回写完整文件集并被摘要过滤。"""
    from pam.agent_ingest.scanner import Scanner
    from pam.agent_ingest import sources as agent_sources
    blocked = (tmp_path / "offlimits").resolve()
    blocked.mkdir()
    (blocked / "private.txt").write_text("x", encoding="utf-8")
    cwd = (tmp_path / "p").resolve()
    cwd.mkdir()
    _write_blocked(app, [str(blocked)])
    app.ingest.register_source("agent.claude_code", platform="macos", origin_kind="agent_runtime")
    sid = "r3-split"
    path = f"/h/.claude/projects/{sid}.jsonl"
    src = agent_sources.BY_ID["claude"]
    now_t = T0
    sc = Scanner(app.db, app.agent_ingest.accept, now=lambda: now_t, enabled=lambda _a: True)
    def line(obj: dict) -> bytes:
        return (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    u = lambda text, sec: {"type": "user", "timestamp": now_t + sec, "sessionId": sid, "cwd": str(cwd),
                           "isSidechain": False, "message": {"role": "user", "content": text}}
    a_tool = {"type": "assistant", "timestamp": now_t + 10, "sessionId": sid, "cwd": str(cwd), "isSidechain": False,
              "message": {"role": "assistant", "model": "claude-sonnet-4-5", "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "../offlimits/private.txt"}}]}}
    first = line(u("SPLITSECRETALPHA 第一句", 1)) + line(u("SPLITSECRETALPHA 第二句", 2))
    cp = sc.checkpoint(path)
    r1 = sc.consume_lines(src, path, first, len(first), len(first), now_t - 500, cp, at_end=False)
    assert r1.status == "committed"
    old = app.db.all("SELECT o.id, o.entities FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE b.text LIKE ?", ("%SPLITSECRETALPHA%",))
    assert old
    second = line(a_tool)
    cp = sc.checkpoint(path)
    r2 = sc.consume_lines(src, path, second, len(first) + len(second), len(first) + len(second), now_t - 500, cp, at_end=False)
    assert r2.status == "committed"
    scope = privacy_scope.load(app)
    rows = app.db.all("SELECT o.*, b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.summarized_at IS NULL")
    assert rows
    bad = []
    for o in rows:
        o["entities"] = json.loads(o["entities"] or "[]")
        if scope.sanitize_observation(o) is not None:
            bad.append((o.get("kind"), o.get("source"), [e for e in o["entities"] if isinstance(e, dict) and e.get("type") == "privacy_session"]))
    assert not bad, bad
    fake_llm.responder = lambda messages, role, tools: finish(rows=[{"text": "不应被发送。", "refs": []}])
    before = len(fake_llm.calls)
    await app.ingest.observations_to_items(limit=50)
    sent = json.dumps(fake_llm.calls[before:], ensure_ascii=False)
    assert "SPLITSECRETALPHA" not in sent and "private.txt" not in sent
