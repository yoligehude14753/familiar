# 摄取受理与提交边界（修复 F21/F22）：added 与「受理结果」分开；观察写入、解析状态、offset/size/mtime/closed 同一个写事务；
# 本地 Scanner 与远端 push 消费同一个结果；停源 deferred 保持旧水位，去重/围栏过滤 committed 且可推进。
from __future__ import annotations

import json
import os
import sqlite3
import time

import pytest

from conftest import mk

from pam.agent_ingest import AgentIngest, obs
from pam.agent_ingest.sources import BY_ID
from pam.ingest import Accept

from test_agent_ingest import NOW, OLD, _Conn, claude_rows, home, jl, obs_rows, opencode_db, svc  # noqa: F401  (home 是 fixture)


# ---------- 受理结果 ≠ 新增数 ----------
def test_zero_added_is_not_the_same_as_deferred(app, home):
    """同样 added=0：开关全开时是 committed（这批已消费），来源关着时是 deferred（这批没受理）。
    修复前两者都只是「返回 0」，调用方只能靠猜。"""
    s = svc(app, home)
    ok = s.accept([], source="agent.claude_code")
    assert (ok.status, ok.added, ok.committed) == ("committed", 0, True)

    app.ingest.set_switches("agent.claude_code", read_enabled=False)
    off = s.accept([], source="agent.claude_code")
    assert (off.status, off.added, off.committed, off.deferred) == ("deferred", 0, False, True)
    assert off.reason == "read_disabled"

    # 模块关掉 / 总开关关掉也是 deferred，不是「零新增」
    app.ingest.set_switches("agent.claude_code", read_enabled=True)
    app.modules.set("ingest", False)
    assert s.accept([], source="agent.claude_code").reason == "module_off"
    app.modules.set("ingest", True)
    assert s.accept([], source="agent.claude_code").committed


def test_duplicate_batch_is_committed_with_added_zero(app, home):
    """合法重复：受理了（committed）但没有新增。put_observations 仍返回 int 给只看条数的调用方。"""
    s = svc(app, home)
    item = {"source": "agent:claude", "kind": "agent.transcript", "text": "重复的一段", "observed_at": NOW, "content_hash": "c1", "raw_ref": "x#seg0.0"}
    first = s.accept([item])
    again = s.accept([item])
    assert (first.status, first.added) == ("committed", 1)
    assert (again.status, again.added) == ("committed", 0)  # content_hash 去重，但确实收下了
    assert s.sink([item]) == 0  # 只要条数的入口语义不变
    assert len(obs_rows(app)) == 1


# ---------- 停源不推进水位 ----------
def test_stopped_source_keeps_checkpoint_even_for_empty_batch(app, home, monkeypatch):
    """候选扫描之后开关才关（sink 之前）：这一批 deferred，offset/state/closed 一个都不动；
    里面只有 pending 变了、一条观察都没产出的空批次同样要过受理判断，不能绕过。"""
    p = jl(home / ".claude/projects/-Users-me-proj/live.jsonl", claude_rows("sw")[:2], mtime=None)
    s = svc(app, home)
    s.scanner.scan()  # 登记来源、读第一回合（还没有下一条用户消息：rows 为空，水位照常前进）
    row = s.scanner._get(str(p))
    first_off, first_state = row["offset"], row["state"]
    assert first_off > 0 and not row["closed"] and obs_rows(app) == []

    # 追加内容，再把来源关掉；enabled 仍为真 → 候选扫描会选它，受理判断在提交时读当次开关值
    with p.open("a") as f:
        f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in claude_rows("sw")[2:]))
    monkeypatch.setattr(s.scanner, "enabled", lambda agent: True)
    app.ingest.set_switches("agent.claude_code", read_enabled=False)
    stats = s.scanner.scan()
    assert stats["observations"] == 0 and stats["errors"] == 0
    row = s.scanner._get(str(p))
    assert row["offset"] == first_off and row["state"] == first_state and not row["closed"]
    assert obs_rows(app) == []

    # 开回来：从同一个水位接着读，只消费一次
    app.ingest.set_switches("agent.claude_code", read_enabled=True)
    os.utime(p, (OLD, OLD))  # 这份会话已经闲置：读完即收尾
    s.scanner.scan()
    row = s.scanner._get(str(p))
    assert row["offset"] == p.stat().st_size
    texts = "\n".join(r["text"] for r in obs_rows(app, "kind='agent.transcript'"))
    assert "把登录页的按钮改成蓝色" in texts and "再加一个单元测试" in texts
    assert texts.count("把登录页的按钮改成蓝色") == 1
    s.scanner.scan()  # 再扫一轮：没有新内容，不重复
    assert "\n".join(r["text"] for r in obs_rows(app, "kind='agent.transcript'")) == texts


def test_close_idle_keeps_pending_and_closed_zero_when_stopped(app, home):
    """闲置收尾遇到停源：pending 和 closed=0 保持原样，不制造「已收尾」；开回来再 flush，只出一次。"""
    p = jl(home / ".claude/projects/-Users-me-proj/idle.jsonl", claude_rows("idle")[:2], mtime=None)
    s = svc(app, home)
    s.scanner.scan()
    row = s.scanner._get(str(p))
    pending = row["state"].get("pending") or []
    assert pending and not row["closed"]

    s.scanner.now = lambda: time.time() + 7200  # 闲置够久
    app.ingest.set_switches("agent.claude_code", read_enabled=False)
    assert s.scanner.close_idle() == 0
    row = s.scanner._get(str(p))
    assert not row["closed"] and (row["state"].get("pending") or []) == pending
    assert obs_rows(app) == []

    app.ingest.set_switches("agent.claude_code", read_enabled=True)
    assert s.scanner.close_idle() > 0
    assert s.scanner._get(str(p))["closed"] == 1
    once = len(obs_rows(app))
    assert once > 0
    assert s.scanner.close_idle() == 0 and len(obs_rows(app)) == once  # 只收一次


def test_deleted_before_batch_still_advances_checkpoint(app, home):
    """全被拒收的批次是「已消费的有意丢弃」：committed、added=0，水位照常推到底，不能无限重试。
    拒收的口径是整源删除的时间水位（agent_ingest_sources.deleted_at）：删除之前发生的再报上来不入库，水位照常推进。"""
    p = jl(home / ".claude/projects/-Users-me-proj/fenced.jsonl", claude_rows("fn"), mtime=OLD)
    s = svc(app, home)
    s.scanner.scan()
    assert obs_rows(app)  # 先正常收一遍
    with app.agent_db.write() as c:  # 保留来源登记，重置观察和文件水位。
        c.execute("DELETE FROM agent_observation_bodies")
        c.execute("DELETE FROM agent_observations")
        c.execute("DELETE FROM agent_ingest_files")
        c.execute("UPDATE agent_ingest_sources SET deleted_at=? WHERE source='agent.claude_code'", (time.time(),))
    stats = s.scanner.scan(["claude"])
    row = s.scanner._get(str(p))
    assert obs_rows(app) == []  # 一条都没入库（都在删除水位之前）
    assert row["offset"] == p.stat().st_size and row["closed"] == 1  # 但这一批已受理、已消费到尾
    assert stats["observations"] == 0 and s.scanner._done(BY_ID["claude"], str(p), row, p.stat().st_size, p.stat().st_mtime)


# ---------- 观察 + 解析状态 + 水位同一批提交 ----------
def test_observations_and_checkpoint_roll_back_together(app, home, monkeypatch):
    """观察写入失败：解析状态和 offset/size/mtime/closed 一起不写（修复前 emit 成功、_put 另开事务）。"""
    p = jl(home / ".claude/projects/-Users-me-proj/atomic.jsonl", claude_rows("at"), mtime=OLD)
    s = svc(app, home)
    src = BY_ID["claude"]
    before = s.scanner.checkpoint(str(p))

    def boom(rows, **kw):
        if rows:
            raise RuntimeError("insert failed")
        return Accept("committed", 0)

    real = s.scanner.sink
    monkeypatch.setattr(s.scanner, "sink", boom)
    with pytest.raises(RuntimeError):
        s.scanner.process(src, str(p), p.stat().st_size, p.stat().st_mtime)
    assert obs_rows(app) == []
    assert s.scanner.checkpoint(str(p)) == before  # 水位一格没动
    assert s.scanner._get(str(p)) is None

    # 诊断路径也不拿这次没处理成的 size/mtime 去写完成标记
    s.scanner._diagnose(str(p), src, "boom: failed", p.stat().st_size, p.stat().st_mtime)
    row = s.scanner._get(str(p))
    assert row["error"] == "boom: failed" and row["offset"] == 0 and not row["closed"] and row["state"] == {}

    monkeypatch.setattr(s.scanner, "sink", real)
    s.scanner.process(src, str(p), p.stat().st_size, p.stat().st_mtime)
    assert obs_rows(app) and s.scanner._get(str(p))["offset"] == p.stat().st_size


def test_sqlite_page_is_one_atomic_commit(app, home, monkeypatch):
    """SQLite 一页查询结果：第二个会话插入失败时，整页都不变——第一个会话的观察、它的解析状态、库的 cursor 都不写。
    修复前是先按会话逐个 emit + 写状态、最后才写库游标，重试旧 cursor 会把已推进的会话再加工一遍（分段编号会变）。"""
    p = _two_session_db(home / ".local/share/opencode/opencode.db")
    s = svc(app, home)
    src = BY_ID["opencode"]
    calls = []
    real = s.scanner.sink

    def fail_second_part(rows, **kw):
        calls.append(rows)
        if len(calls) == 3:  # 第 1 次是整页的受理判断，第 2 次第一个会话，第 3 次第二个会话
            raise RuntimeError("second session insert failed")
        return real(rows, **kw)

    monkeypatch.setattr(s.scanner, "sink", fail_second_part)
    with pytest.raises(RuntimeError):
        s.scanner.process(src, str(p), p.stat().st_size, p.stat().st_mtime)
    assert obs_rows(app) == []
    assert s.scanner._get(str(p)) is None  # 库游标没动
    assert app.agent_db.all("SELECT path FROM agent_ingest_files WHERE path LIKE '%#%'") == []  # 会话状态也没写

    monkeypatch.setattr(s.scanner, "sink", real)
    s.scanner.process(src, str(p), p.stat().st_size, p.stat().st_mtime)
    assert len(obs_rows(app)) > 0
    head = s.scanner._get(str(p))
    assert head["closed"] == 1 and head["state"].get("cursor")
    assert len(app.agent_db.all("SELECT path FROM agent_ingest_files WHERE path LIKE '%#%'")) == 2


def test_sqlite_page_retry_matches_uninterrupted(app, home, monkeypatch):
    """整页重试之后，观察和 seg/part/pending 与不中断摄取完全一样——不只是新增计数一样。
    修复前：半页里第一个会话的 pending/seg 已推进，重试旧 cursor 时它会被再加工一遍，分段编号就和原来不同了。"""
    p = _two_session_db(home / ".local/share/opencode/opencode.db")
    s = svc(app, home)
    src = BY_ID["opencode"]
    st = p.stat()

    s.scanner.process(src, str(p), st.st_size, st.st_mtime)  # 不中断的一遍
    want = sorted((r["source"], r["kind"], r["text"], r["raw_ref"] or "", r["content_hash"]) for r in obs_rows(app))
    want_state = {r["path"]: _seg_part(r) for r in app.agent_db.all("SELECT path, state FROM agent_ingest_files WHERE path LIKE '%#%'")}
    assert want and len(want_state) == 2

    with app.agent_db.write() as c:  # 回到没读过：这一遍让第二个会话插入失败，整页回滚，再重试
        c.execute("DELETE FROM agent_observation_bodies")
        c.execute("DELETE FROM agent_observations")
        c.execute("DELETE FROM agent_ingest_files")
    real = s.scanner.sink
    calls = []

    def fail_second(rows, **kw):
        calls.append(rows)
        if len(calls) == 3:
            raise RuntimeError("second session insert failed")
        return real(rows, **kw)

    monkeypatch.setattr(s.scanner, "sink", fail_second)
    with pytest.raises(RuntimeError):
        s.scanner.process(src, str(p), st.st_size, st.st_mtime)
    monkeypatch.setattr(s.scanner, "sink", real)
    s.scanner.process(src, str(p), st.st_size, st.st_mtime)

    got = sorted((r["source"], r["kind"], r["text"], r["raw_ref"] or "", r["content_hash"]) for r in obs_rows(app))
    got_state = {r["path"]: _seg_part(r) for r in app.agent_db.all("SELECT path, state FROM agent_ingest_files WHERE path LIKE '%#%'")}
    assert got == want
    assert got_state == want_state


def test_second_batch_with_stale_checkpoint_does_not_overwrite(app, home):
    """两个请求拿着同一个 expected checkpoint 提交：只有一个变更状态，另一个拿到当前水位（stale），不覆盖较新的 pending。"""
    p = jl(home / ".claude/projects/-Users-me-proj/race.jsonl", claude_rows("race")[:2], mtime=None)
    s = svc(app, home)
    src = BY_ID["claude"]
    cp = s.scanner.checkpoint(str(p))
    buf = p.read_bytes()

    first = s.scanner.consume_lines(src, str(p), buf, len(buf), p.stat().st_size, p.stat().st_mtime, cp)
    assert first.committed and first.added == 0 and first.checkpoint["offset"] == len(buf)

    stale = s.scanner.consume_lines(src, str(p), buf, len(buf), p.stat().st_size, p.stat().st_mtime, cp)
    assert stale.status == "stale" and not stale.committed
    assert stale.checkpoint["offset"] == first.checkpoint["offset"]
    assert stale.checkpoint["state"] == first.checkpoint["state"]
    # 给调用方的是库里的当前水位，按它重新解析即可
    assert s.scanner.checkpoint(str(p))["offset"] == len(buf)


# ---------- 远端 push / publish 只报告已提交的进度 ----------
def test_publish_accepted_comes_from_real_acceptance(app, home):
    """accepted 不再无条件等于 len(items)：停源返回 0 受理；合法重复返回已受理、added=0。"""
    s = mk(app, AgentIngest, h=home, plat="mac")
    item = {"source": "agent:claude", "kind": "agent.transcript", "text": "远端推来的", "observed_at": NOW,
            "content_hash": "pub1", "raw_ref": "x#seg0.0", "device_id": "mac1"}
    assert s.publish_rows([item]) == {"accepted": 1, "added": 1}
    assert s.publish_rows([item]) == {"accepted": 1, "added": 0}  # 已受理，只是没有新增
    app.ingest.set_switches("agent.claude_code", read_enabled=False)
    assert s.publish_rows([item]) == {"accepted": 0, "added": 0}
    assert len(obs_rows(app)) == 1

    # 混合来源：停掉的那一支不能被总数掩盖
    app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
    out = s.publish_rows([item, {**item, "source": "agent:codex", "content_hash": "pub2"}])
    assert out["accepted"] == 1 and out["added"] == 1
    assert out["sources"]["agent.claude_code"] == {"accepted": 0, "added": 0, "deferred": "read_disabled"}
    assert out["sources"]["agent.codex"] == {"accepted": 1, "added": 1}


def test_remote_push_ack_reports_committed_offset_only(app, home):
    """远端 push 的回执 offset 是 Core 已提交到的位置，不是请求里的 end；停源时 done=False 并带 deferred。
    修复前直接把客户端给的 end / eof 回成成功。"""
    s = svc(app, home)
    sc = s.remote.scanner("mac-r1")
    src = BY_ID["claude"]
    p = jl(home / ".claude/projects/-Users-me-Proj/r1.jsonl", claude_rows("r1")[:2], mtime=None)
    st = p.stat()

    class Dev:
        pass

    app.agent_ingest = s
    s.remote._dict  # 设备表由 plan 写；这里直接按 Scanner 的回执断言，不经过 RPC 身份校验
    reply = s.remote._push_file(sc, src, str(p), st.st_size, st.st_mtime,
                                {"path": str(p), "size": st.st_size, "mtime": st.st_mtime, "offset": 0, "end": st.st_size,
                                 "z": ""})
    n, res, ok = reply
    assert ok and res["offset"] == st.st_size and res["done"] is True

    app.ingest.set_switches("agent.claude_code", read_enabled=False)
    with p.open("a") as f:
        f.write(json.dumps(claude_rows("r1")[2], ensure_ascii=False) + "\n")
    st = p.stat()
    n2, res2, ok2 = s.remote._push_file(sc, src, str(p), st.st_size, st.st_mtime,
                                        {"path": str(p), "size": st.st_size, "mtime": st.st_mtime, "offset": res["offset"],
                                         "end": st.st_size, "z": ""})
    assert (n2, ok2) == (0, False)
    assert res2["done"] is False and res2["deferred"] == "read_disabled"
    assert res2["offset"] == res["offset"]  # 水位没动：回执报的是已提交的位置
    assert sc._get(sc.prefix + str(p))["offset"] == res["offset"]


def _seg_part(row: dict) -> tuple:
    """会话行的分段位置（seg / part / 还没结束的 pending）：重试后必须和一次读完时一样"""
    st = json.loads(row["state"] or "{}")
    return (st.get("seg"), st.get("part"), st.get("pending"))


# ---------- 夹具 ----------
def _two_session_db(p):
    """opencode 库，两个会话（同一页里两个 sid）：验证整页原子提交"""
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE session(id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT, title TEXT);"
                    "CREATE TABLE message(id TEXT PRIMARY KEY, session_id TEXT, data TEXT);"
                    "CREATE TABLE part(id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, time_updated INTEGER, data TEXT);")
    t = int((NOW - 3600) * 1000)
    for n, sid in enumerate(("ses1", "ses2")):
        c.execute("INSERT INTO session VALUES(?, NULL, '/Users/me/oc', ?)", (sid, f"OC {sid}"))
        c.execute("INSERT INTO message VALUES(?,?,?)", (f"m{n}a", sid, json.dumps({"role": "user"})))
        c.execute("INSERT INTO message VALUES(?,?,?)", (f"m{n}b", sid, json.dumps({"role": "assistant"})))
        c.execute("INSERT INTO part VALUES(?,?,?,?,?)", (f"p{n}a", f"m{n}a", sid, t, json.dumps({"type": "text", "text": f"{sid} 用户问题"})))
        c.execute("INSERT INTO part VALUES(?,?,?,?,?)", (f"p{n}b", f"m{n}b", sid, t + 1, json.dumps({"type": "text", "text": f"{sid} 回答"})))
    c.commit()
    c.close()
    return p
