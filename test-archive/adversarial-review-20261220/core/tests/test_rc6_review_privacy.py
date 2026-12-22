# RC6 第二轮 W19/W20 隐私回归：清洗副本贯穿模型/缓存、严格策略快照与故障恢复、
# 长会话在裁剪前检查完整文件集合、远端 OCR/描述/笔记分支不回写或泄漏原始命中内容。
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import timezone
from pathlib import Path

import pytest

from conftest import finish, hold_turn, mk
from pam.agent_ingest import parse
from pam.guard import credpaths
from pam.ingest import images
from pam.ingest import summarize as sm
from pam.ingest.agent_recent import _collect as recent_collect
from pam.ingest.summarize import Deferred, Summarizer
from pam.mem import forget_block, history_loop, privacy_scope, memory_guard
from pam.mem.privacy_scope import PrivacyScopeUnavailable
from pam.store.db import now

BLOCKED_DIR_MARKER = "RC6R2BLOCKEDDIR"
BLOCKED_OBS_MARKER = "RC6R2BLOCKEDOBS"
FORGOTTEN = "rc6r2forgotten"
TOMBSTONE = "rc6r2tombstone"
CLEAN = "今天完成发布清单收尾。"
WEEK = 1762700000.0
T0 = 1794300000.0
SHOT = "android.screenshots"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200


def _obs(oid: str, kind: str, text: str, at: float = WEEK, *, source: str = "import.files",
         raw_ref: str = "", entities: list[dict] | None = None) -> dict:
    return {"id": oid, "source": source, "kind": kind, "observed_at": at, "text": text,
            "entities": entities or [], "raw_ref": raw_ref}


def _write_blocked(app, folders: list[str]) -> None:
    app.cfg.data_dir.mkdir(parents=True, exist_ok=True)
    (app.cfg.data_dir / "blocked_folders.json").write_text(json.dumps(folders, ensure_ascii=False), encoding="utf-8")


def _forget_markers(app) -> None:
    app.forget.block([FORGOTTEN])
    with app.db.write() as c:
        c.execute(
            "INSERT INTO forget_tombstones(tombstone_id, kind, term, claim_id, created_at, released_at) VALUES(?,?,?,?,?,?)",
            (f"tomb:review:{TOMBSTONE}", "term", TOMBSTONE, None, now(), None),
        )


def _image_meta(name: str, typ: str = "screenshot", **kw) -> str:
    m = {"album": "Screenshots", "name": name, "size": "1080x2400", "type": typ, **kw}
    return "\n[meta] " + "; ".join(f"{k}={m[k]}" for k in sorted(m))


def _put_image(core, name: str, text: str, at: float = T0, **kw) -> tuple[str, str]:
    ing = core.ingest
    if not ing.get_source(SHOT):
        ing.register_source(SHOT, platform="android", origin_kind="image")
    ref = images.save(ing, SHOT, name, JPEG + name.encode())
    ing.put_observations(SHOT, [{"kind": "image", "text": text + _image_meta(name, **kw), "observed_at": at,
                                 "dedup_key": f"image:{name}", "raw_ref": ref}])
    oid = core.db.one("SELECT id FROM observations WHERE source=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (SHOT,))["id"]
    return oid, ref


def _put_recognition(app, ref: str, sha: str, text: str, caption: str, status: str = "done") -> None:
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO media_results(sha256, kind, status, urgent, text, caption, sensitive, created_at, done_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?)", (sha, "image", status, 0, text, caption, None, now(), now()))
        c.execute("INSERT OR REPLACE INTO media_refs(owner, ref_id, sha256, path, device_id, meta, delivered, created_at)"
                  " VALUES(?,?,?,?,?,?,?,?)", ("device", ref, sha, ref, None, "{}", 0, now()))


# ================================================================ W19 严格策略读取 / 故障恢复


def test_blocked_folders_missing_ok_but_corrupt_or_unreadable_raises(app, monkeypatch):
    target = app.cfg.data_dir / "blocked_folders.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    assert credpaths.blocked_folders(app) == []
    assert privacy_scope.load(app).blocked_dirs == ()

    target.write_text("{not-json", encoding="utf-8")
    with pytest.raises((ValueError, OSError)):
        credpaths.blocked_folders(app)
    with pytest.raises(PrivacyScopeUnavailable) as exc:
        privacy_scope.load(app)
    assert exc.value.reason == "blocked_dirs_unreadable"

    target.write_text(json.dumps(["/Users/me/Private"]), encoding="utf-8")
    real_read_text = Path.read_text

    def deny(self, *args, **kwargs):
        if self.name == "blocked_folders.json":
            raise PermissionError("blocked policy file unreadable")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)
    with pytest.raises(PermissionError):
        credpaths.blocked_folders(app)
    with pytest.raises(PrivacyScopeUnavailable) as exc2:
        privacy_scope.load(app)
    assert exc2.value.reason == "blocked_dirs_unreadable"


def test_forget_block_sqlite_failure_does_not_become_empty_and_missing_table_is_legal(app, monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE forget_block(term TEXT PRIMARY KEY, label TEXT, exclude TEXT, created_at REAL)")
    conn.execute("INSERT INTO forget_block VALUES('alpha', 'topic', '[\"alphabet\"]', 1)")
    conn.commit()
    assert forget_block._tombstones(conn) == ([], [])
    assert forget_block.rules(conn) == (["alpha"], ("alphabet",))
    conn.close()

    app.forget.block(["alpha"])
    real_all = app.db.all

    def broken(sql, *args, **kwargs):
        if "forget_tombstones" in sql:
            raise sqlite3.OperationalError("database is locked")
        return real_all(sql, *args, **kwargs)

    monkeypatch.setattr(app.db, "all", broken)
    with pytest.raises(sqlite3.OperationalError):
        forget_block._tombstones(app.db)
    with pytest.raises(sqlite3.OperationalError):
        forget_block.rules(app.db)
    with pytest.raises(PrivacyScopeUnavailable) as exc:
        privacy_scope.load(app)
    assert exc.value.reason == "forgotten_unreadable"


def test_policy_snapshot_keeps_release_window_and_does_not_requery(app, monkeypatch):
    app.forget.block(["alpha"], label="topic", exclude=["alphabet"])
    with app.db.write() as c:
        c.execute("INSERT INTO forget_tombstones(tombstone_id, kind, term, claim_id, created_at, released_at) VALUES(?,?,?,?,?,?)",
                  ("tomb:live", "term", TOMBSTONE, None, 1.0, None))
        c.execute("INSERT INTO forget_tombstones(tombstone_id, kind, term, claim_id, created_at, released_at) VALUES(?,?,?,?,?,?)",
                  ("tomb:released", "term", "gamma", None, 1.0, 1000.0))
    view = forget_block.view(app.db)
    assert view["terms"] == ["alpha"] and view["exclude"] == ["alphabet"]
    assert view["topics"][0]["label"] == "topic" and view["topics"][0]["terms"] == ["alpha"]
    assert isinstance(view["topics"][0]["at"], int) and view["topics"][0]["at"] > 10**12
    rules, exclude = forget_block.rules(app.db)
    assert rules == ["alpha", TOMBSTONE] and exclude == ("alphabet",)
    assert forget_block.fence_hit(app.db, "gamma", 1000.0) is True
    assert forget_block.fence_hit(app.db, "gamma", 1000.1) is False
    assert forget_block.fence_hit(app.db, "gamma", None) is True

    _write_blocked(app, ["/Users/me/Private"])
    scope = privacy_scope.load(app)
    _write_blocked(app, [])  # 后续文件变化不影响已加载快照
    real_all = app.db.all

    def no_query(sql, *args, **kwargs):
        raise AssertionError(f"scope.scrub 不应再查库：{sql}")

    monkeypatch.setattr(app.db, "all", no_query)
    assert scope.mentions_blocked("/Users/me/Private/secret.txt")
    assert scope.scrub(f"旧记录 alpha。{CLEAN}") == CLEAN
    assert scope.scrub("旧 gamma。正常。", at=990.0) == "正常。"
    assert scope.scrub("旧 gamma。正常。", at=1010.0) == "旧 gamma。正常。"
    assert scope.scrub("旧 gamma。", at=None) == ""
    monkeypatch.setattr(app.db, "all", real_all)


async def test_summarizer_policy_failure_keeps_pending_and_recovers(app, monkeypatch, fake_llm):
    app.ingest.register_source("import.rc6review", platform="core", origin_kind="import")
    app.ingest.put_observations("import.rc6review", [{
        "kind": "file", "text": f"正常笔记。旧记录 {FORGOTTEN}。", "observed_at": now(), "dedup_key": "review-recover",
    }])
    app.forget.block([FORGOTTEN])
    real_all = app.db.all

    def broken(sql, *args, **kwargs):
        if "forget_tombstones" in sql or "FROM forget_block" in sql:
            raise sqlite3.OperationalError("database is locked")
        return real_all(sql, *args, **kwargs)

    monkeypatch.setattr(app.db, "all", broken)
    app.ingest_summarizer.kicked = True
    out = await app.ingest.observations_to_items()
    assert out["observations"] == 0 and out["items"] == 0 and out["pending"] == 1
    assert fake_llm.calls == []
    row = app.db.one("SELECT summarized_at FROM observations WHERE source='import.rc6review'")
    assert row["summarized_at"] is None
    with pytest.raises(Deferred) as deferred:
        await mk(app, Summarizer).summarize(app, [{
            "id": "x", "source": "import.rc6review", "kind": "note", "observed_at": now(),
            "text": "正常笔记。", "entities": [],
        }])
    assert isinstance(deferred.value.__cause__, PrivacyScopeUnavailable)
    assert fake_llm.calls == []

    monkeypatch.setattr(app.db, "all", real_all)
    seen: list[str] = []
    fake_llm.responder = lambda messages, role, tools: (seen.append(json.dumps(messages, ensure_ascii=False)),
                                                         finish(rows=[{"text": "用户记录了发布清单。", "refs": ["o1"]}]))[1]
    app.ingest_summarizer.kicked = True
    out2 = await app.ingest.observations_to_items()
    assert out2["observations"] == 1 and out2["items"] == 1 and out2["pending"] == 0
    assert len(seen) == 1 and CLEAN not in seen[0] and FORGOTTEN not in seen[0] and "正常笔记" in seen[0]
    item = app.db.one("SELECT text FROM memory_items WHERE kind='file'")
    assert item["text"] == "用户记录了发布清单。"
    raw = app.db.one("SELECT b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.source='import.rc6review'")
    assert FORGOTTEN in raw["text"] and "正常笔记" in raw["text"]  # 原观察存储不被改写


# ================================================================ W19 清洗副本：文本 / units / 缓存


async def test_summarizer_sanitized_copies_feed_groups_prompt_cache_and_specs(app, tmp_path, fake_llm):
    blocked = tmp_path / BLOCKED_DIR_MARKER
    blocked.mkdir()
    blocked_file = blocked / "secret.txt"
    blocked_file.write_text(BLOCKED_OBS_MARKER, encoding="utf-8")
    _write_blocked(app, [str(blocked)])
    _forget_markers(app)
    s = mk(app, Summarizer)
    blocked_obs = _obs("obs_blocked", "file", f"屏蔽内容 {BLOCKED_OBS_MARKER}。", WEEK,
                       raw_ref=blocked_file.as_uri(), entities=[{"type": "file", "value": str(blocked_file)}])
    mixed = _obs("obs_mixed", "file", f"正常安排。旧记录 {FORGOTTEN}。旧记录 {TOMBSTONE}。{CLEAN}", WEEK + 1,
                 source="import.mail", raw_ref="mail://release-note")
    visit = _obs("obs_visit", "browser.visit",
                 f"发布清单。旧记录 {FORGOTTEN}。{CLEAN}\n[meta] domain=docs.example.test; visits=2",
                 WEEK + 2, source="browser.mac", raw_ref="browser://history")
    note = _obs("obs_note", "note", f"正常笔记。旧记录 {FORGOTTEN}。{CLEAN}", WEEK + 3, source="import.mail")
    before = [json.loads(json.dumps(x, ensure_ascii=False)) for x in (blocked_obs, mixed, visit, note)]

    groups = s._plan([blocked_obs, mixed, visit, note], timezone.utc)
    blob = json.dumps(groups, ensure_ascii=False)
    for marker in (BLOCKED_OBS_MARKER, FORGOTTEN, TOMBSTONE):
        assert marker not in blob
    assert all(o["id"] != "obs_blocked" for g in groups for o in g["obs"])
    assert "正常安排。" in blob and CLEAN in blob and "docs.example.test" in blob and "正常笔记。" in blob
    assert all(o["text"] == b["text"] for o, b in zip((mixed, visit, note), (before[1], before[2], before[3])))
    units = [u for g in groups for u in (g.get("units") or [])]
    assert units and all(FORGOTTEN not in u["text"] and TOMBSTONE not in u["text"] for u in units)

    # 直接塞入混有 blocked 观察的归并单元：整单元跳过，不把屏蔽原文混进“部分可用”的单元。
    mixed_unit_group = {"mode": "digest", "kind": "browsing", "obs": [visit],
                        "units": [{"text": f"{BLOCKED_OBS_MARKER}。{CLEAN}", "obs": [blocked_obs, visit], "at": WEEK + 2}]}
    mixed_task = s.task(mixed_unit_group, timezone.utc)
    assert BLOCKED_OBS_MARKER not in mixed_task and CLEAN not in mixed_task

    prompts: list[str] = []

    def reply(messages, role, tools):
        prompts.append(json.dumps(messages, ensure_ascii=False))
        return finish(rows=[{"text": f"用户完成发布清单。旧记录 {FORGOTTEN}。", "refs": ["o1"]}])

    fake_llm.responder = reply
    specs = await s.summarize(app, [blocked_obs, mixed, visit, note])
    assert len(prompts) == 2  # file + browsing digest；note 走 pass 不过模型
    assert all(FORGOTTEN not in p and TOMBSTONE not in p and BLOCKED_OBS_MARKER not in p for p in prompts)
    assert any("正常安排" in p for p in prompts) and any("docs.example.test" in p for p in prompts)
    texts = [x["text"] for x in specs]
    assert "正常笔记。今天完成发布清单收尾。" in texts
    assert all(FORGOTTEN not in t and TOMBSTONE not in t and BLOCKED_OBS_MARKER not in t for t in texts)
    assert all(x["refs"] for x in specs)
    after = [blocked_obs, mixed, visit, note]
    assert after == before  # 原 observation 对象不改，清洁只发生在副本


async def test_summarizer_cache_is_bound_to_policy_and_rechecks_after_policy_change(app, fake_llm, monkeypatch):
    real_pol, real_runs = sm.pol, sm.runs
    over = {"yield.poll_s": 0.01, "yield.max_wait_s": 0.03, "runs.summarize": 1}
    monkeypatch.setattr(sm, "pol", lambda k, d: over.get(k, real_pol(k, d)))
    monkeypatch.setattr(sm, "runs", lambda k, d: over.get(k, real_runs(k, d)))
    s = mk(app, Summarizer)
    agent = app.agent
    turn = asyncio.get_running_loop().create_future()
    talking: list = []

    async def user_starts(_msgs):
        if not talking:
            talking.append(hold_turn(agent, "main", turn, visible=True))

    marker = "cacheterm4178"
    fake_llm.hook = user_starts
    fake_llm.responder = lambda m, r, t: finish(rows=[{"text": f"用户完成发布。{marker}。", "refs": ["o1"]}])
    batch = [_obs("cache_a", "file", "整理发布清单", WEEK, source="import.chat_export"),
             _obs("cache_b", "file", "检查测试结果", WEEK + 1, source="import.chat_export")]
    with pytest.raises(Deferred):
        await s.summarize(app, batch)
    assert len(fake_llm.calls) == 1 and len(s.cache) == 1
    assert marker in json.dumps(list(s.cache.values()), ensure_ascii=False)
    agent.turns.finish(talking[0], "done")
    fake_llm.hook = None

    app.forget.block([marker])  # 新策略：旧政策快照下缓存的摘要不能复用
    fake_llm.responder = lambda m, r, t: finish(rows=[{"text": "用户完成发布清单整理。", "refs": ["o1"]}])
    specs = await s.summarize(app, batch)
    assert len(fake_llm.calls) == 3  # 两个组都重新调用，没有复用旧缓存
    assert marker not in json.dumps(specs, ensure_ascii=False)
    assert len({x["text"] for x in specs}) == 1 and s.cache == {}


# ================================================================ W19 图片 OCR / 描述 / 笔记


async def test_image_read_sanitizes_ocr_caption_rows_and_memory(app, monkeypatch, fake_llm):
    monkeypatch.setattr(memory_guard, "busy_ahead", lambda a: None)
    _forget_markers(app)
    oid1, ref1 = _put_image(app, "r2-seen.jpg", f"设备里的旧记录 {FORGOTTEN}。设备正常字。", app="com.tencent.mm")
    seen_text = f"正常 OCR 句子。旧记录 {FORGOTTEN}。另一条正常 OCR。"
    seen_caption = f"正常描述。旧描述 {TOMBSTONE}。"
    _put_recognition(app, ref1, "sha-r2-seen", seen_text, seen_caption)
    oid2, ref2 = _put_image(app, "r2-device.jpg", f"正常笔记文字，用户准备周六上午整理发布清单并检查测试结果。旧记录 {FORGOTTEN}。", at=T0 - 10)
    _put_recognition(app, ref2, "sha-r2-device", "", "")

    prompts: list[str] = []

    def reply(messages, role, tools):
        prompts.append(json.dumps(messages, ensure_ascii=False))
        return finish(type="note", sensitive="none", people=[f"人{FORGOTTEN}", "王姐"], when=f"时间{TOMBSTONE}", rows=[
            {"text": f"用户收到文件。旧记录 {FORGOTTEN}。", "about_user": True},
            {"text": "用户计划周六整理发布清单。", "about_user": True},
        ])

    fake_llm.responder = reply
    app.ingest_summarizer.kicked = True
    out = await app.ingest.observations_to_items()
    assert len(prompts) == 2 and out["items"] >= 2
    joined = "\n".join(prompts)
    for marker in (FORGOTTEN, TOMBSTONE):
        assert marker not in joined
    assert "正常 OCR 句子" in joined and "整图描述：正常描述。" in joined
    assert "正常笔记文字" in joined
    assert "设备正常字" not in joined  # 有识别结果时仍按原分支使用识别结果；命中旧句也已剔除

    items = app.db.all("SELECT text FROM memory_items ORDER BY rowid")
    item_blob = "\n".join(x["text"] for x in items)
    assert "用户收到文件。" in item_blob and "用户计划周六整理发布清单。" in item_blob
    assert FORGOTTEN not in item_blob and TOMBSTONE not in item_blob
    raw1 = app.db.one("SELECT b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.id=?", (oid1,))
    raw2 = app.db.one("SELECT b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.id=?", (oid2,))
    assert FORGOTTEN in raw1["text"] and FORGOTTEN in raw2["text"]
    raw_seen = app.db.one("SELECT text, caption FROM media_results WHERE sha256=?", ("sha-r2-seen",))
    assert FORGOTTEN in raw_seen["text"] and TOMBSTONE in raw_seen["caption"]
    ents1 = json.loads(app.db.one("SELECT entities FROM observations WHERE id=?", (oid1,))["entities"])
    assert not any(FORGOTTEN in str(e) or TOMBSTONE in str(e) for e in ents1)
    assert {"type": "person", "value": "王姐"} in ents1


async def test_image_recognize_sanitizes_prompt_and_result(app, monkeypatch, fake_llm):
    _forget_markers(app)
    import pam.ingest.uploads as uploads
    monkeypatch.setattr(uploads, "scaled_file", lambda path, **kw: ("image/jpeg", "AAAA"))
    seen: list[str] = []

    def reply(messages, role, tools):
        seen.append(json.dumps(messages, ensure_ascii=False))
        return finish(text=f"识别文字。旧记录 {FORGOTTEN}。", caption=f"正常描述。旧描述 {TOMBSTONE}。", sensitive="none")

    fake_llm.responder = reply
    result = await images.recognize(app, Path("/tmp/r2.jpg"), f"正常 OCR。旧记录 {FORGOTTEN}。", urgent=False)
    assert len(seen) == 1 and FORGOTTEN not in seen[0] and "正常 OCR。" in seen[0]
    assert result["text"] == "识别文字。" and result["caption"] == "正常描述。"
    assert FORGOTTEN not in json.dumps(result, ensure_ascii=False)


# ================================================================ W20 长会话完整文件集合先判隐私再裁剪


def _long_state(blocked_root: Path, blocked_pos: int | None, *, total: int = 250, adjacent: bool = False) -> dict:
    st: dict = {}
    ts = now() - 3 * 86400
    msgs: list[dict] = [{"role": "user", "text": "整理长会话", "ts": ts - 10}]
    for i in range(1, total + 1):
        if blocked_pos == i:
            path = str(blocked_root / f"src/hit_{i}.py")
        elif adjacent and i in (2, 3):
            path = str(blocked_root) + ("-backup" if i == 2 else "2") + f"/adjacent_{i}.py"
        else:
            path = f"/p/long/src/file_{i:03d}.py"
        msgs.append({"role": "tool", "tool": "Edit", "files": [path], "text": "done", "ts": ts + i})
    msgs.append({"role": "assistant", "text": "已完成。", "ts": ts + total + 1})
    parse.segment(st, msgs, seen_at=ts)
    parse.flush(st)
    st.update({"sid": "long-r2", "cwd": "/p/long", "title": "长会话", "closed": True})
    return st


def _insert_long_session(app, st: dict, sid: str = "long-r2", agent: str = "claude") -> None:
    st = {**st, "sid": sid}
    path = f"/h/.claude/projects/long/{sid}.jsonl"
    ts = float(st.get("last_ts") or now() - 3600)
    with app.db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?)", (path, agent, agent, 10, ts, 10, json.dumps(st, ensure_ascii=False), 1, ts, ts))
    app.agent_ingest.sink([{
        "source": f"agent:{agent}", "kind": "agent.transcript", "observed_at": ts,
        "raw_ref": f"file://{path}#seg0.0",
        "text": f"Claude Code · /p/long · 会话 {sid}\n\n[user] 整理长会话\n\n[assistant] 已完成。",
        "content_hash": f"h-{sid}",
    }])


@pytest.mark.parametrize("pos", [20, 21, 200, 250])
def test_long_session_blocks_when_any_file_position_hits_before_truncation(app, tmp_path, fake_llm, pos):
    blocked = tmp_path / BLOCKED_DIR_MARKER
    blocked.mkdir()
    _write_blocked(app, [str(blocked)])
    st = _long_state(blocked, pos, adjacent=True)
    assert len(st["files"]) == 200 and len(st["privacy_files"]) == 250
    hit = str(blocked / f"src/hit_{pos}.py")
    assert hit in st["privacy_files"]
    _insert_long_session(app, st, sid=f"long-hit-{pos}")
    scope = privacy_scope.load(app)
    sessions = history_loop.sessions(app, limit=10)
    assert len(sessions) == 1
    s = sessions[0]
    assert len(s["files"]) == 20 and len(s["privacy_files"]) == 250
    assert scope.session_blocked(s) is True
    assert history_loop.session_text(app, s) == ""
    tally = history_loop.Pull()
    asyncio.run(history_loop._one_project(app, type("Rnd", (), {"stop": None})(), ("", "/p/long"), [s], tally))
    assert fake_llm.calls == []
    recent = recent_collect(app, {"since_hours": 24 * 400, "limit": 10})
    assert recent["sessions"] == []


def test_long_session_without_blocked_file_is_kept_and_fields_are_bounded(app, tmp_path, monkeypatch):
    blocked = tmp_path / BLOCKED_DIR_MARKER
    blocked.mkdir()
    _write_blocked(app, [str(blocked)])
    st = _long_state(blocked, None, total=250, adjacent=True)
    assert len(st["files"]) == 200 and len(st["privacy_files"]) == 250
    assert any("-backup/adjacent_2.py" in f for f in st["privacy_files"])
    assert any("2/adjacent_3.py" in f for f in st["privacy_files"])
    _insert_long_session(app, st, sid="long-clean")
    scope = privacy_scope.load(app)
    sessions = history_loop.sessions(app, limit=10)
    assert len(sessions) == 1
    s = sessions[0]
    assert scope.session_blocked(s) is False
    assert len(s["files"]) == 20 and len(s["privacy_files"]) == 250
    assert "已完成。" in history_loop.session_text(app, s)
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    recent = recent_collect(app, {"since_hours": 24 * 400, "limit": 10})
    assert len(recent["sessions"]) == 1
    got = recent["sessions"][0]
    assert got["project"] == "/p/long" and "已完成" in got["recent"]
    assert 1 <= len(got.get("files") or []) <= 5  # 展示/摘要只给裁剪后的末尾预算，完整集合用于隐私判断


def test_legacy_state_with_only_long_files_is_checked_in_full_before_truncation(app, tmp_path):
    blocked = tmp_path / BLOCKED_DIR_MARKER
    blocked.mkdir()
    _write_blocked(app, [str(blocked)])
    st = _long_state(blocked, None, total=250)
    st["files"] = [*st["privacy_files"][:-1], str(blocked / "src/hit_last.py")]
    st.pop("privacy_files", None)
    _insert_long_session(app, st, sid="legacy-long")
    sessions = history_loop.sessions(app, limit=10)
    assert len(sessions) == 1
    s = sessions[0]
    assert len(s["files"]) == 20 and len(s["privacy_files"]) == 250
    assert privacy_scope.load(app).session_blocked(s) is True
    assert recent_collect(app, {"since_hours": 24 * 400, "limit": 10})["sessions"] == []


def test_parser_keeps_full_privacy_files_beyond_display_cap():
    st: dict = {}
    msgs = [{"role": "user", "text": "改文件", "ts": 1.0}]
    for i in range(250):
        msgs.append({"role": "tool", "tool": "Edit", "files": [f"/p/long/file_{i:03d}.py"], "text": "ok", "ts": 2.0 + i})
    parse.segment(st, msgs, seen_at=2.0)
    assert len(st["files"]) == 200
    assert len(st["privacy_files"]) == 250
    assert st["privacy_files"][-1] == "/p/long/file_249.py"
    patch = "\n".join(f"*** Update File: /p/long/patch_{i:02d}.py\n+x" for i in range(25))
    msg = parse.tool_msg("apply_patch", {"input": patch}, 1.0)
    assert len(msg["files"]) == 20 and len(msg["privacy_files"]) == 25
    assert msg["privacy_files"][-1] == "/p/long/patch_24.py"
