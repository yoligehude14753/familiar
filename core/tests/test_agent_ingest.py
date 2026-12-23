# agent_ingest（C0-4）：每家一个样本会话（jsonl / json / sqlite）测解析、增量、去重、窗口、hook 注入幂等与撤销、hook 回调、节点推送、模块开关。
# 全部在临时 PAM_AGENT_HOME 下，不碰真实 ~/.claude 等。
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from conftest import internal_events, mk

from pam.agent_ingest import SESSION_ENDED, SETTINGS_KEY, TOKEN_KEY, AgentIngest, agent_of, inject, obs, parse, toolchain
from pam.ingest import Accept
from pam.agent_ingest import scanner
from pam.agent_ingest.scanner import Scanner
from pam.agent_ingest.sources import AGENTS, BY_ID, owner, roots
from pam.entry.gateway import Gateway
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

NOW = time.time()
OLD = NOW - 3600  # 闲置超过 IDLE_S（30 分钟）→ 读完即收尾
TS = "2026-11-01T08:00:00Z"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(h))
    for k in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_DATA_HOME", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.delenv(k, raising=False)
    return h


def jl(path: Path, rows: list[dict], mtime: float | None = OLD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    if mtime:
        os.utime(path, (mtime, mtime))
    return path


def js(path: Path, doc, mtime: float = OLD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False))
    os.utime(path, (mtime, mtime))
    return path


def claude_rows(sid="c1"):
    base = {"sessionId": sid, "cwd": "/Users/me/proj", "gitBranch": "main", "timestamp": TS}
    return [
        {**base, "type": "user", "message": {"role": "user", "content": "把登录页的按钮改成蓝色"}},
        {**base, "type": "assistant", "message": {"role": "assistant", "model": "claude-x", "content": [
            {"type": "text", "text": "好的，我来改 login.tsx。"},
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "/Users/me/proj/login.tsx", "old_string": "red", "new_string": "color: blue;"}}]}},
        {**base, "type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}},
        {**base, "type": "user", "isMeta": True, "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
        {**base, "type": "user", "message": {"role": "user", "content": "再加一个单元测试"}},
        {**base, "type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "已加 login.test.tsx。"}]}},
    ]


def write_fixtures(h: Path) -> dict[str, Path]:
    """每家一个样本；返回 agent -> 文件"""
    f: dict[str, Path] = {}
    f["claude"] = jl(h / ".claude/projects/-Users-me-proj/c1.jsonl", claude_rows())
    f["workbuddy"] = jl(h / ".workbuddy-ai/projects/demo/wb.jsonl", [
        {"type": "message", "role": "user", "timestamp": 1793520000000, "sessionId": "wb", "cwd": "/sample",
         "content": [{"type": "input_text", "text": "请整理示例文档"}]},
        {"type": "message", "role": "user", "timestamp": 1793520000001, "providerData": {"startsNewUserRequest": False},
         "content": [{"type": "input_text", "text": "不可采集"}]},
        {"type": "message", "role": "assistant", "timestamp": 1793520000002, "providerData": {"model": "hy4-flash-free"},
         "content": [{"type": "output_text", "text": "示例文档已整理"}]}])
    f["qoder"] = jl(h / ".qoder/projects/-Users-me-q/q1.jsonl", [
        {"type": "user", "sessionId": "q1", "humanInput": {"text": "qoder 用户问题"}, "message": {"content": "<ctx>…</ctx>"}, "timestamp": TS},
        {"type": "assistant", "sessionId": "q1", "message": {"content": [{"type": "text", "text": "qoder 回答"}]}, "timestamp": TS}])
    f["codebuddy"] = jl(h / ".codebuddy/projects/-Users-me-cb/b1.jsonl", [
        {"type": "user", "message": {"content": "codebuddy 用户问题"}, "timestamp": TS},
        {"type": "assistant", "message": {"content": "codebuddy 回答"}, "timestamp": TS}])
    f["droid"] = jl(h / ".factory/sessions/d1.jsonl", [
        {"type": "user", "message": {"content": "droid 用户问题"}, "timestamp": TS},
        {"type": "assistant", "message": {"content": "droid 回答"}, "timestamp": TS}])
    f["codex"] = jl(h / ".codex/sessions/2026/11/10/rollout-2026-11-10-x1.jsonl", [
        {"type": "session_meta", "timestamp": TS, "payload": {"id": "x1", "cwd": "/Users/me/cx", "git": {"branch": "dev"}}},
        {"type": "turn_context", "timestamp": TS, "payload": {"cwd": "/Users/me/cx", "model": "gpt-x"}},
        {"type": "response_item", "timestamp": TS, "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "codex 修 bug"}]}},
        {"type": "response_item", "timestamp": TS, "payload": {"type": "custom_tool_call", "name": "apply_patch",
                                                                "input": "*** Begin Patch\n*** Update File: src/a.py\n+print(1)\n*** End Patch"}},
        {"type": "response_item", "timestamp": TS, "payload": {"type": "custom_tool_call_output", "output": "Done"}},
        {"type": "response_item", "timestamp": TS, "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "修好了"}]}}])
    f["cursor"] = jl(h / ".cursor/projects/Users-me-cur/agent-transcripts/u1/u1.jsonl", [
        {"role": "user", "message": {"content": [{"type": "text", "text": "<user_query>\ncursor 用户问题\n</user_query>"}]}},
        {"role": "assistant", "message": {"content": [{"type": "text", "text": "cursor 回答"}]}}])
    f["gemini"] = js(h / ".gemini/tmp/abc/chats/session-1.json", {"sessionId": "g1", "messages": [
        {"type": "user", "content": "gemini 用户问题", "timestamp": TS}, {"type": "gemini", "content": "gemini 回答", "timestamp": TS}]})
    f["antigravity"] = jl(h / ".gemini/antigravity/brain/ab/.system_generated/logs/transcript.jsonl", [
        {"type": "USER_INPUT", "content": "antigravity 用户问题"}, {"type": "PLANNER_RESPONSE", "content": "antigravity 回答"}])
    f["copilot"] = jl(h / ".copilot/session-state/p1/events.jsonl", [
        {"type": "session.start", "data": {"sessionId": "p1"}}, {"type": "user.message", "data": {"content": "copilot 用户问题"}},
        {"type": "assistant.message", "data": {"content": "copilot 回答"}}])
    f["muse"] = jl(h / ".local/share/muse/sessions/m1/session.jsonl", [
        {"role": "user", "content": "muse 用户问题"}, {"role": "assistant", "content": "muse 回答"}])
    f["grok"] = jl(h / ".grok/sessions/%2FUsers%2Fme%2Fgk/k1/chat_history.jsonl", [
        {"type": "user", "content": "grok 用户问题"}, {"type": "assistant", "content": "grok 回答", "model_id": "grok-x"}])
    f["hermes"] = js(h / ".hermes/sessions/session_h1.json", {"messages": [{"role": "user", "content": "hermes 用户问题"}, {"role": "assistant", "content": "hermes 回答"}]})
    f["kimi"] = jl(h / ".kimi-code/sessions/w1/s1/wire.jsonl", [
        {"type": "context.append_message", "message": {"role": "user", "origin": {"kind": "user"}, "content": "kimi 用户问题"}},
        {"type": "content.part", "part": {"type": "text", "text": "kimi 回答"}}, {"type": "step.end"}])
    f["cline"] = js(h / ".cline/data/sessions/l1/l1.messages.json", [{"role": "user", "content": "cline 用户问题"}, {"role": "assistant", "content": "cline 回答"}])
    f["openclaw"] = jl(h / ".openclaw/agents/main/sessions/o1.jsonl", [
        {"type": "session", "id": "o1", "cwd": "/Users/me/oc"}, {"type": "message", "message": {"role": "user", "content": "openclaw 用户问题"}},
        {"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "openclaw 回答"}]}}])
    f["pi"] = jl(h / ".pi/agent/sessions/--Users-me-pi--/pi1.jsonl", [
        {"type": "session", "id": "pi1", "cwd": "/Users/me/pi"}, {"type": "message", "message": {"role": "user", "content": "pi 用户问题"}},
        {"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "pi 回答"},
                                                                          {"type": "toolCall", "name": "write", "arguments": {"path": "x.md", "content": "# hi"}}]}}])
    f["opencode"] = opencode_db(h / ".local/share/opencode/opencode.db")
    f["devin"] = devin_db(h / ".local/share/devin/cli/sessions.db")
    f["cursor_db"] = cursor_db(h / "Library/Application Support/Cursor/User/globalStorage/state.vscdb")
    return f


def opencode_db(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE session(id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT, title TEXT);"
                    "CREATE TABLE message(id TEXT PRIMARY KEY, session_id TEXT, data TEXT);"
                    "CREATE TABLE part(id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, time_updated INTEGER, data TEXT);")
    c.execute("INSERT INTO session VALUES('ses1', NULL, '/Users/me/oc', 'OC 会话')")
    c.execute("INSERT INTO message VALUES('m1','ses1',?)", (json.dumps({"role": "user"}),))
    c.execute("INSERT INTO message VALUES('m2','ses1',?)", (json.dumps({"role": "assistant"}),))
    t = int((NOW - 3600) * 1000)
    c.execute("INSERT INTO part VALUES('p1','m1','ses1',?,?)", (t, json.dumps({"type": "text", "text": "opencode 用户问题"})))
    c.execute("INSERT INTO part VALUES('p2','m2','ses1',?,?)", (t + 1, json.dumps({"type": "text", "text": "opencode 回答"})))
    c.execute("INSERT INTO part VALUES('p3','m2','ses1',?,?)", (t + 2, json.dumps({"type": "tool", "tool": "edit", "state": {
        "input": {"filePath": "/Users/me/oc/b.ts", "newString": "const b = 2;"}, "output": "ok"}})))
    c.commit()
    c.close()
    return p


def devin_db(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE sessions(id TEXT PRIMARY KEY, working_directory TEXT, title TEXT);"
                    "CREATE TABLE message_nodes(row_id INTEGER PRIMARY KEY, session_id TEXT, chat_message TEXT, created_at TEXT);")
    c.execute("INSERT INTO sessions VALUES('dv1','/Users/me/dv','Devin 会话')")
    c.execute("INSERT INTO message_nodes(session_id, chat_message, created_at) VALUES('dv1',?,?)", (json.dumps({"role": "user", "content": "devin 用户问题"}), TS))
    c.execute("INSERT INTO message_nodes(session_id, chat_message, created_at) VALUES('dv1',?,?)", (json.dumps({"role": "assistant", "content": "devin 回答"}), TS))
    c.commit()
    c.close()
    return p


def cursor_db(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE cursorDiskKV(key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
    c.execute("INSERT INTO cursorDiskKV VALUES('bubbleId:comp1:b1',?)", (json.dumps({"type": 1, "text": "cursor IDE 用户问题"}),))
    c.execute("INSERT INTO cursorDiskKV VALUES('bubbleId:comp1:b2',?)", (json.dumps({"type": 2, "text": "cursor IDE 回答"}),))
    c.execute("INSERT INTO cursorDiskKV VALUES('bubbleId:u1:b1',?)", (json.dumps({"type": 1, "text": "已从 agent-transcripts 读过"}),))
    c.execute("INSERT INTO cursorDiskKV VALUES('composerData:comp1','{}')")
    c.commit()
    c.close()
    return p


def obs_rows(app, where: str = "1=1", args: tuple = ()) -> list[dict]:
    return app.db.all(f"SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE {where} ORDER BY source, kind, raw_ref", args)


def svc(app, h: Path) -> AgentIngest:
    s = mk(app, AgentIngest, h=h, plat="mac")
    s.settings()  # 默认设置
    return s


# ---------- 发现表 ----------
def test_discovery_table_covers_agents_and_windows_paths(tmp_path):
    want = {"claude", "codex", "cursor", "gemini", "antigravity", "copilot", "opencode", "muse", "grok", "hermes", "kimi",
            "qoder", "workbuddy", "codebuddy", "devin", "droid", "cline", "openclaw", "pi", "dsh"}
    assert want <= set(AGENTS)
    h = tmp_path
    env = {"PAM_AGENT_HOME": str(h)}
    win = {s.id: roots(s, "win", h, env) for s in BY_ID.values()}
    assert win["cursor_db"] == [h / "AppData/Roaming/Cursor/User/globalStorage/state.vscdb"]
    assert h / "AppData/Local/opencode/opencode.db" in win["opencode"]
    assert roots(BY_ID["codex"], "mac", h, {"CODEX_HOME": "/x/codex"}) == [Path("/x/codex/sessions"), Path("/x/codex/archived_sessions")]
    assert roots(BY_ID["codex"], "mac", h, env)[0] == h / ".codex/sessions"  # 测试 home 下忽略环境变量覆盖
    # 谓词：子 agent、工具结果目录、非 rollout 文件不收
    assert not BY_ID["claude"].accepts(str(h / ".claude/projects/p/s/subagents/a.jsonl"))
    assert not BY_ID["codex"].accepts(str(h / ".codex/sessions/2026/x.jsonl"))
    assert BY_ID["codex"].accepts(str(h / ".codex/sessions/2026/rollout-a.jsonl.zst"))
    assert owner(str(h / ".claude/projects/p/../../../etc/passwd.jsonl"), "mac", h) is None


# ---------- 解析 + 全量 ----------
def test_every_agent_fixture_parses_into_observations(app, home):
    files = write_fixtures(home)
    s = svc(app, home)
    stats = s.scanner.scan()
    assert stats["errors"] == 0, stats
    s.scanner.now = lambda: time.time() + 7200  # Cursor IDE 气泡没有时间戳：按「最后读到」算闲置，两小时后收尾
    assert s.scanner.close_idle() > 0
    by_src: dict[str, set[str]] = {}
    for r in obs_rows(app):
        by_src.setdefault(agent_of(r["source"]), set()).add(r["kind"])
    for agent in {a if a != "cursor_db" else "cursor" for a in files}:
        assert {"agent.transcript", "agent.intent"} <= by_src.get(agent, set()), agent
    # 已闲置的文件读完即收尾：出项目与工具链候选
    assert "agent.project" in by_src["claude"] and "agent.project" in by_src["codex"]
    # 代码变更候选：Claude Edit、Codex apply_patch、OpenCode edit、Pi write
    for agent in ("claude", "codex", "opencode", "pi"):
        assert "agent.code_change" in by_src[agent], agent
    cc = obs_rows(app, "source='agent.claude_code' AND kind='agent.code_change'")[0]
    assert "login.tsx" in cc["text"] and "color: blue;" in cc["text"]
    proj = obs_rows(app, "source='agent.claude_code' AND kind='agent.project'")[0]
    assert "/Users/me/proj" in proj["text"] and "main" in proj["text"] and "Edit" in proj["text"]
    tr = "\n".join(r["text"] for r in obs_rows(app, "source='agent.claude_code' AND kind='agent.transcript'"))
    assert "把登录页的按钮改成蓝色" in tr and "再加一个单元测试" in tr and "/clear" not in tr  # isMeta 不进
    intent = "\n".join(r["text"] for r in obs_rows(app, "source='agent.claude_code' AND kind='agent.intent'"))
    assert "蓝色" in intent and "好的，我来改" not in intent  # 意图候选只要用户的话
    qoder = "\n".join(r["text"] for r in obs_rows(app, "source='agent.qoder'"))
    assert "qoder 用户问题" in qoder and "<ctx>" not in qoder
    buddy = "\n".join(row["text"] for row in obs_rows(app, "source='agent.workbuddy'"))
    assert "请整理示例文档" in buddy and "示例文档已整理" in buddy and "不可采集" not in buddy
    cur = "\n".join(r["text"] for r in obs_rows(app, "source='agent.cursor'"))
    assert "cursor IDE 用户问题" in cur and "cursor 用户问题" in cur and "已从 agent-transcripts 读过" not in cur
    grok = obs_rows(app, "source='agent.grok' AND kind='agent.project'")
    assert grok and "/Users/me/gk" in grok[0]["text"]
    assert all(r["raw_ref"] and r["content_hash"] and r["observed_at"] for r in obs_rows(app))


def test_rescan_is_noop_and_reset_dedups(app, home):
    write_fixtures(home)
    s = svc(app, home)
    s.scanner.scan()
    n = len(obs_rows(app))
    again = s.scanner.scan()
    assert again["changed"] == 3 and again["observations"] == 0  # 只有三个 SQLite 库每轮问一次（游标没新行）
    with app.db.write() as c:
        c.execute("DELETE FROM agent_ingest_files")  # 状态丢了从头读：content_hash 去重，不多出一条
    s.scanner.scan()
    assert len(obs_rows(app)) == n


# ---------- 增量 ----------
def test_jsonl_incremental_append_and_truncate(app, home):
    rows = claude_rows("live")
    p = jl(home / ".claude/projects/-Users-me-proj/live.jsonl", rows[:2], mtime=None)  # 正在写：不收尾
    s = svc(app, home)
    s.scanner.scan()
    assert obs_rows(app) == []  # 第一个回合还没结束（没有下一条用户消息）
    st = s.scanner._get(str(p))
    assert st["offset"] == p.stat().st_size and not st["closed"]
    with p.open("a") as f:
        f.write('{"type":"user","message":{"content":"半行')  # 写了一半的行不读
    s.scanner.scan()
    assert s.scanner._get(str(p))["offset"] == st["offset"]
    with p.open("a") as f:
        f.write('"}}\n' + "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows[2:]))
    s.scanner.scan()
    seg0 = obs_rows(app, "kind='agent.transcript'")
    assert len(seg0) == 2 and "蓝色" in seg0[0]["text"] and "半行" in seg0[1]["text"]  # 补齐的半行成了第二回合
    assert not any("再加一个单元测试" in r["text"] for r in seg0)
    # hook：会话结束 → 读到最新并收尾
    n = s.scanner.session_end("claude", str(p), "live")
    assert n >= 2
    texts = "\n".join(r["text"] for r in obs_rows(app, "kind='agent.transcript'"))
    assert "再加一个单元测试" in texts
    assert obs_rows(app, "kind='agent.project'")
    # 文件被重写变短：从头读，已有内容不重复
    total = len(obs_rows(app))
    jl(p, rows[:2], mtime=None)
    s.scanner.scan()
    assert s.scanner._get(str(p))["offset"] == p.stat().st_size
    assert len(obs_rows(app)) == total


def test_large_transcript_split_not_truncated(app, home):
    big = "长" * (obs.TRANSCRIPT_CAP + 5000)
    jl(home / ".claude/projects/-p/big.jsonl", [{"type": "user", "message": {"content": "问"}, "timestamp": TS},
                                                {"type": "assistant", "message": {"content": big}, "timestamp": TS}])
    svc(app, home).scanner.scan()
    parts = obs_rows(app, "kind='agent.transcript'")
    assert len(parts) >= 2 and sum(r["text"].count("长") for r in parts) == len(big)


def test_old_files_read_too_newest_first(app, home):
    """不设时间窗口：100 天前的会话也读，按修改时间从新到旧（预算用完时先读到的是新的）。"""
    jl(home / ".claude/projects/-p/new.jsonl", claude_rows("n"))
    jl(home / ".claude/projects/-p/old.jsonl", claude_rows("o"), mtime=NOW - 400 * 86400)
    s = svc(app, home)
    assert [p for _, p, _, _ in s.scanner.candidates(["claude"])][0].endswith("new.jsonl")
    s.scanner.scan(["claude"])
    assert obs_rows(app, "raw_ref LIKE ?", ("%old.jsonl%",)) and obs_rows(app, "raw_ref LIKE ?", ("%new.jsonl%",))


def test_json_doc_incremental_by_message_index(app, home):
    doc = {"sessionId": "g2", "messages": [{"type": "user", "content": "第一问"}, {"type": "gemini", "content": "第一答"}]}
    p = js(home / ".gemini/tmp/h/chats/session-2.json", doc, mtime=NOW)
    s = svc(app, home)
    s.scanner.scan(["gemini"])
    doc["messages"] += [{"type": "user", "content": "第二问"}, {"type": "gemini", "content": "第二答"}]
    js(p, doc, mtime=NOW + 1)
    s.scanner.scan(["gemini"])
    tr = obs_rows(app, "kind='agent.transcript'")
    assert len(tr) == 1 and "第一问" in tr[0]["text"] and "第二问" not in tr[0]["text"]
    assert s.scanner._get(str(p))["offset"] == 4


def test_sqlite_cursor_incremental(app, home):
    p = opencode_db(home / ".local/share/opencode/opencode.db")
    s = svc(app, home)
    s.scanner.scan(["opencode"])
    c = sqlite3.connect(p)
    t = int((NOW - 1800) * 1000)
    c.execute("INSERT INTO message VALUES('m3','ses1',?)", (json.dumps({"role": "user"}),))
    c.execute("INSERT INTO part VALUES('p4','m3','ses1',?,?)", (t, json.dumps({"type": "text", "text": "opencode 第二问"})))
    c.execute("INSERT INTO part VALUES('p5','m3','ses1',?,?)", (int(time.time() * 1000), json.dumps({"type": "text", "text": "还在流式写"})))
    c.commit()
    c.close()
    s.scanner.scan(["opencode"])
    tr = "\n".join(r["text"] for r in obs_rows(app, "kind='agent.transcript'"))
    assert "opencode 用户问题" in tr and "b.ts" in tr  # 第二问来了，第一回合结束
    head = s.scanner._get(str(p))
    assert head["state"]["cursor"]["id"] == "p4"  # 60 秒内还在变的 part 下一轮再拿
    # 库坏了：记错误，不抛
    p.write_bytes(b"not a db")
    s.scanner.scan(["opencode"])
    assert s.scanner._get(str(p))["error"]


@pytest.mark.skipif(not shutil.which("zstd"), reason="没有 zstd（也没装 zstandard）")
def test_codex_zst_rollout(app, home):
    raw = home / "r.jsonl"
    jl(raw, [{"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "压缩会话的问题"}]}},
             {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "答"}]}}])
    dst = home / ".codex/archived_sessions/rollout-z.jsonl.zst"
    dst.parent.mkdir(parents=True)
    subprocess.run(["zstd", "-q", str(raw), "-o", str(dst)], check=True)
    os.utime(dst, (OLD, OLD))
    svc(app, home).scanner.scan(["codex"])
    assert "压缩会话的问题" in "\n".join(r["text"] for r in obs_rows(app, "source='agent.codex'"))


def _codex_turns(n: int) -> list[dict]:
    rows = []
    for i in range(n):
        rows += [{"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": f"第{i:03d}问"}]}},
                 {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": f"答{i:03d}"}]}}]
    return rows


@pytest.mark.skipif(not shutil.which("zstd"), reason="没有 zstd（也没装 zstandard）")
def test_codex_zst_streams_in_chunks_and_stops_at_cap(app, home, monkeypatch):
    raw = home / "r.jsonl"
    jl(raw, _codex_turns(40))
    dst = home / ".codex/archived_sessions/rollout-big.jsonl.zst"
    dst.parent.mkdir(parents=True)
    subprocess.run(["zstd", "-q", str(raw), "-o", str(dst)], check=True)
    os.utime(dst, (OLD, OLD))
    monkeypatch.setattr(scanner, "CHUNK", 256)  # 一块只读 256 字节：整份要分很多块，拼起来一行不丢
    s = svc(app, home)
    s.scanner.scan(["codex"])
    text = "\n".join(r["text"] for r in obs_rows(app, "source='agent.codex'"))
    assert "第000问" in text and "第039问" in text
    row = s.scanner._get(str(dst))
    assert row["state"]["eof"] is True and row["offset"] == raw.stat().st_size and not row["error"]

    # 解压后的上限（policies/ingest.toml [agent_ingest] zst_inflate_max_mb）：读到上限就停，记 too_large，不整份解压
    dst2 = home / ".codex/archived_sessions/rollout-cap.jsonl.zst"
    subprocess.run(["zstd", "-q", str(raw), "-o", str(dst2)], check=True)
    os.utime(dst2, (OLD, OLD))
    cap = raw.stat().st_size // 3
    monkeypatch.setattr(scanner, "limit", lambda key, d: cap if key == "zst_inflate_max_mb" else int(d * scanner.MB))
    s.scanner.process(scanner.BY_ID["codex"], str(dst2), dst2.stat().st_size, OLD)
    row = s.scanner._get(str(dst2))
    assert row["error"] == "too_large" and row["state"]["capped"] is True and 0 < row["offset"] <= cap


def test_whole_json_over_cap_is_not_read(app, home, monkeypatch):
    f = js(home / ".gemini/tmp/big/chats/session-big.json", {"sessionId": "gbig", "messages": [
        {"type": "user", "content": "超大会话的问题" + "x" * 4000}]})
    os.utime(f, (OLD, OLD))
    monkeypatch.setattr(scanner, "limit", lambda key, d: 1024 if key == "json_max_mb" else int(d * scanner.MB))
    s = svc(app, home)
    s.scanner.scan(["gemini"])
    assert "超大会话的问题" not in "\n".join(r["text"] for r in obs_rows(app, "source='agent.gemini'"))
    assert s.scanner._get(str(f))["error"] == "too_large"


def test_agent_ingest_limits_are_in_policy():
    from pam.base import design

    pol = design.policy("ingest")
    assert pol.get("agent_ingest.json_max_mb") and pol.get("agent_ingest.zst_inflate_max_mb")
    assert scanner.limit("json_max_mb", 1) == int(pol.get("agent_ingest.json_max_mb") * scanner.MB)


# ---------- 工具链 + 脱敏 ----------
def test_toolchain_observation_names_only(app, home):
    (home / ".claude/skills/review").mkdir(parents=True)
    (home / ".claude/skills/review/SKILL.md").write_text("---\nname: review\ndescription: 审代码\n---\n")
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"linear": {"env": {"TOKEN": "sk-secretsecretsecret1234"}}},
                                                   "projects": {"/Users/me/p": {"mcpServers": {"pg": {}}}}}))
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text('model = "gpt-x"\n[mcp_servers.figma]\ncommand = "npx"\n')
    info = toolchain.collect(home, {"PAM_AGENT_HOME": str(home)})
    assert info["claude"]["mcp_servers"] == ["linear", "pg"] and info["codex"]["model"] == "gpt-x"
    s = svc(app, home)
    assert s.toolchain_rows() >= 2
    rows = obs_rows(app, "kind='agent.toolchain'")
    text = "\n".join(r["text"] for r in rows)
    assert "linear" in text and "figma" in text and "review" in text and "sk-secret" not in text
    assert s.toolchain_rows() == 0  # 没变就不再写


def test_shared_agents_skills_do_not_create_fake_agents_entry(app, home):
    """~/.agents/skills 是多家 agent 共用的技能目录，不是「agents 会话」这个 agent，不产 toolchain observation。"""
    (home / ".agents/skills/demo").mkdir(parents=True)
    (home / ".agents/skills/demo/SKILL.md").write_text("---\nname: demo\ndescription: 共用技能\n---\n")
    (home / ".claude/skills/review").mkdir(parents=True)
    (home / ".claude/skills/review/SKILL.md").write_text("---\nname: review\ndescription: 审代码\n---\n")
    info = toolchain.collect(home, {"PAM_AGENT_HOME": str(home)})
    assert "agents" not in info and "claude" in info
    rows = toolchain.rows(info)
    assert rows and all(r["source"] != "agent:agents" for r in rows)
    s = svc(app, home)
    assert s.toolchain_rows() >= 1
    assert not obs_rows(app, "source='agent:agents'")
    assert obs_rows(app, "source='agent.claude_code' AND kind='agent.toolchain'")


def test_redact_secrets():
    t = obs.redact("key sk-abcdefghijklmnopqrstuv and ghp_abcdefghijklmnopqrstuvwxyz0123 Bearer abc.def.ghi")
    assert "sk-abc" not in t and "ghp_" not in t


# ---------- hook 注入 ----------
def test_hook_install_idempotent_and_uninstall_restores(tmp_path, home):
    hook_dir = tmp_path / "hooks"
    inject.write_scripts(hook_dir, "http://127.0.0.1:1/v1/ingest/agent_hook", "tok")
    assert (hook_dir / "endpoint.env").stat().st_mode & 0o777 == 0o600
    (home / ".claude").mkdir()
    orig = {"theme": "dark", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}}
    (home / ".claude/settings.json").write_text(json.dumps(orig))
    (home / ".codex").mkdir()
    (home / ".cursor").mkdir()
    for t in inject.TARGETS:
        r1 = inject.install(t, hook_dir, home, "mac")
        assert r1["changed"] and "error" not in r1, r1
        snap = inject.config_path(t, home).read_text()
        r2 = inject.install(t, hook_dir, home, "mac")
        assert not r2["changed"] and inject.config_path(t, home).read_text() == snap  # 幂等
        assert inject.installed(t, home)
    cs = json.loads((home / ".claude/settings.json").read_text())
    assert cs["theme"] == "dark" and len(cs["hooks"]["Stop"]) == 2 and "SessionEnd" in cs["hooks"]
    assert json.loads((home / ".claude/settings.json.pre-familiar").read_text()) == orig  # 改前备份
    cur = json.loads((home / ".cursor/hooks.json").read_text())
    assert cur["version"] == 1 and "familiar-hook" in cur["hooks"]["stop"][0]["command"]
    # 装好之后用户自己又加了一条：卸载不动它
    cs["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "echo mine"}]})
    (home / ".claude/settings.json").write_text(json.dumps(cs))
    for t in inject.TARGETS:
        assert inject.uninstall(t, home)["changed"]
        assert not inject.uninstall(t, home)["changed"]
        assert not inject.installed(t, home)
    after = json.loads((home / ".claude/settings.json").read_text())
    assert after == {"theme": "dark", "hooks": {"Stop": [orig["hooks"]["Stop"][0], {"hooks": [{"type": "command", "command": "echo mine"}]}]}}
    assert not (home / ".codex/hooks.json").exists() and not (home / ".cursor/hooks.json").exists()  # 原来没有的文件删掉


def test_hook_install_refuses_bad_config_and_missing_agent(tmp_path, home):
    (home / ".claude").mkdir()
    (home / ".claude/settings.json").write_text("{ not json")
    assert inject.install("claude", tmp_path, home)["error"] == "unreadable_config"
    assert (home / ".claude/settings.json").read_text() == "{ not json"
    assert inject.install("codex", tmp_path, home)["error"] == "not_installed"
    assert not (home / ".codex").exists()
    assert "powershell" in inject.command(tmp_path, "claude", "Stop", "win")


def test_apply_hooks_follows_settings_and_module(app, home):
    """装 / 卸 hook 只看设置里的 hooks（D5 之后它恒默认 false，所以这里显式打开——它测的是装卸本身，不是默认值）。"""
    (home / ".claude").mkdir()
    s = svc(app, home)
    s.port = 18810
    s._save({**s.settings(), "local": True, "hooks": True})
    s.apply_hooks()
    assert inject.installed("claude", home) and not inject.present("codex", home)
    env = (app.cfg.data_dir / "agent-hooks/endpoint.env").read_text()
    assert "127.0.0.1:18810/v1/ingest/agent_hook" in env and app.db.kv_get(TOKEN_KEY) in env
    s._save({**s.settings(), "hooks": False})
    s.apply_hooks()
    assert not inject.installed("claude", home)
    s._save({**s.settings(), "hooks": True})
    app.modules.set("agent_ingest", False)
    s.apply_hooks()
    assert not inject.installed("claude", home)


def test_apply_hooks_upgrades_legacy_install_instead_of_tearing_it_down(app, home):
    """FIX-026 老用户升级：设置里没有 hooks 这个键（旧版默认会装），配置里只有旧的事件键（没有新版的 SessionEnd）。
    缺键不许当成「用户说关」：已有的条目（我们装的那条 + 用户自己挂的那条）一条不动，只补新版多出来的那个事件键，
    并把这件事记成明说开；再跑一遍幂等。"""
    (home / ".claude").mkdir()
    s = svc(app, home)
    s.port = 18810
    mine = inject._entry("claude", inject.command(s.hook_dir, "claude", "Stop", "mac"))
    user = {"hooks": [{"type": "command", "command": "say done"}]}
    cfg = home / ".claude/settings.json"
    cfg.write_text(json.dumps({"theme": "dark", "hooks": {"Stop": [user, mine]}}))  # 旧版装的样子：只有 Stop
    s._save({"local": True})  # 旧版设置：只有 local，没有 hooks 键
    assert s.hooks_choice() is None and s.settings()["hooks"] is False
    s.apply_hooks()
    after = json.loads(cfg.read_text())
    assert after["theme"] == "dark"
    assert after["hooks"]["Stop"] == [user, mine]  # 原有条目一条都没被拆
    assert "SessionEnd" in after["hooks"] and inject.installed("claude", home)  # 缺的那个键补上
    assert s.hooks_choice() is True and s.settings()["hooks"] is True  # 认成明说开，之后按明说处理
    assert all(not r["changed"] for r in s.apply_hooks()) and json.loads(cfg.read_text()) == after  # 幂等


def test_apply_hooks_keeps_installed_hooks_when_settings_unreadable(app, home):
    """设置那份 JSON 读不出来 = 不知道用户要什么，同样不许当成关：不拆已装的，也不覆盖那份原文等用户/别的路径修。

    前提：这台核本来就是「读本机盘」的那一种（core_id 在 deploy_config.SOLO_NODES，与 test_local_reads_on_linux_solo_core_only 同一手法）。
    设置读不出来时 local() 只掉回平台默认（darwin / win32，或 core_id 是本机核；服务器核不读），那是机器判定、不是用户表态，
    所以这里必须把「这台是什么核」钉死：默认 core_id=local 在 Linux 上被判成服务器核，apply_hooks 会按「不在本机」拆——
    测的就变成 local() 的默认判据，而不是这条用例要锁的「hook 表态未知时不拆」。"""
    (home / ".claude").mkdir()
    s = svc(app, home)
    app.cfg.core_id = "linux-solo"
    s._save({"local": True, "hooks": True})
    s.apply_hooks()
    assert s.local() is True and inject.installed("claude", home)
    app.db.kv_set(SETTINGS_KEY, "{ not json")
    assert s.hooks_choice() is None and s.settings()["hooks"] is False
    assert s.local() is True  # 读不出来只让 local 掉回默认；这台核的默认判定照旧是本机（同时是设置里那张表的真源）
    s.apply_hooks()
    assert inject.installed("claude", home) and app.db.kv_get(SETTINGS_KEY) == "{ not json"


# ---------- hook 回调 HTTP ----------
async def test_hook_endpoint_token_and_session_end(app, home):
    p = jl(home / ".claude/projects/-Users-me-proj/hk.jsonl", claude_rows("hk"), mtime=None)
    s = svc(app, home)
    s._save({**s.settings(), "local": True})
    app.agent_ingest = s
    tok = s.token()
    client = TestClient(TestServer(Gateway(app).make_app()))
    await client.start_server()
    try:
        bad = await client.post("/v1/ingest/agent_hook?agent=claude&event=Stop", json={})
        assert bad.status == 401
        fwd = await client.post("/v1/ingest/agent_hook?agent=claude&event=Stop", json={}, headers={"X-Familiar-Hook-Token": tok, "X-Forwarded-For": "1.2.3.4"})
        assert fwd.status == 403
        unknown = await client.post("/v1/ingest/agent_hook?agent=nope", json={}, headers={"X-Familiar-Hook-Token": tok})
        assert unknown.status == 400
        ok = await client.post("/v1/ingest/agent_hook?agent=claude&event=SessionEnd",
                               json={"session_id": "hk", "transcript_path": str(p)}, headers={"X-Familiar-Hook-Token": tok})
        assert ok.status == 200
        for _ in range(100):
            if obs_rows(app, "kind='agent.project'"):
                break
            await asyncio.sleep(0.05)
        await asyncio.gather(*list(s._bg))
    finally:
        await client.close()
    assert obs_rows(app, "kind='agent.project'")
    assert "再加一个单元测试" in "\n".join(r["text"] for r in obs_rows(app, "kind='agent.transcript'"))
    ev = internal_events(app, SESSION_ENDED)  # 只在进程内传（主动产出当新材料），不写 events 表
    assert ev and ev[0]["session_id"] == "hk" and not app.db.all("SELECT 1 FROM events WHERE type=?", (SESSION_ENDED,))


async def test_hook_rejects_paths_outside_discovery(app, home, tmp_path):
    outside = jl(tmp_path / "secret/claude-like.jsonl", claude_rows("x"))
    s = svc(app, home)
    s._save({**s.settings(), "local": True})
    assert (await s.on_hook("claude", "Stop", {"transcript_path": str(outside)}))["observations"] == 0
    assert not app.db.one("SELECT name FROM sqlite_master WHERE name='observations'") or obs_rows(app) == []


# ---------- RPC ----------
class _Conn:
    def __init__(self, nodes):
        self.node_ids = set(nodes)
        # 授权判断只认认证主体（trust.subject_nodes）：这条连接登录时带的设备 id
        self.who = {"node_id": next(iter(nodes), "")}


async def test_publish_and_settings_rpc(app, home):
    app.agent_ingest = svc(app, home)
    rpc = Rpc(app, background=lambda c: None)
    item = {"source": "agent:claude", "kind": "agent.transcript", "text": "节点推来的", "observed_at": NOW, "content_hash": "h1", "raw_ref": "x#seg0.0"}
    with pytest.raises(RpcError):
        await rpc.call("agents.ingest.publish", {"device_id": "mac1", "items": [item]}, _Conn(["other"]))
    with pytest.raises(RpcError):
        await rpc.call("agents.ingest.publish", {"device_id": "mac1", "items": [{**item, "kind": "chat"}]}, _Conn(["mac1"]))
    r = await rpc.call("agents.ingest.publish", {"device_id": "mac1", "items": [item, item]}, _Conn(["mac1"]))
    assert r == {"accepted": 2, "added": 1}
    assert obs_rows(app)[0]["device_id"] == "mac1"
    st = await rpc.call("agents.ingest.set", {"agents": {"cursor": False}, "hooks": False, "local": False}, None)
    assert not st["local"] and not st["hooks"]["enabled"]
    assert next(a for a in st["agents"] if a["agent"] == "cursor")["enabled"] is False
    with pytest.raises(RpcError):
        await rpc.call("agents.ingest.set", {"agents": {"nope": True}}, None)
    with pytest.raises(RpcError):
        await rpc.call("agents.ingest.scan", {}, None)  # 不是本机核
    app.modules.set("agent_ingest", False)
    with pytest.raises(RpcError) as e:
        await rpc.call("agents.ingest.status", {}, None)
    assert e.value.code == "module_disabled"


def test_disabled_agent_not_read(app, home):
    write_fixtures(home)
    s = svc(app, home)
    s._save({**s.settings(), "agents": {"claude": False}})
    s.scanner.scan()
    assert not obs_rows(app, "source='agent.claude_code'") and obs_rows(app, "source='agent.codex'")


def test_default_app_does_not_touch_real_home(app):
    assert app.agent_ingest.local() is False  # 测试进程里没设 PAM_AGENT_HOME：不读真实家目录
    assert app.modules.enabled("agent_ingest")


def test_local_reads_on_linux_solo_core_only(app, home, monkeypatch):
    """C06 / D3：Linux 桌面壳起的独立本机核（core_id=linux-solo）也读本机的盘；
    服务器（别的 core_id）上的 Linux 照旧不读——判据是「是不是本机核」，不是「是不是桌面系统」。"""
    import sys as _sys

    s = svc(app, home)
    monkeypatch.setattr(_sys, "platform", "linux")
    app.cfg.core_id = "linux-solo"
    assert s.local() is True
    app.cfg.core_id = "heyi"
    assert s.local() is False
    monkeypatch.setattr(_sys, "platform", "darwin")
    assert s.local() is True  # 桌面系统照旧读
    s._save({**s.settings(), "local": False})
    assert s.local() is False  # 设置里明说的优先


def test_parse_helpers():
    dirs = {"/Users", "/Users/me", "/Users/me/my-app"}
    assert parse.slug_to_path("-Users-me-my-app", "darwin", dirs.__contains__) == "/Users/me/my-app"
    assert parse.slug_to_path("C--Users-me", "win32", lambda p: True).startswith("C:\\")
    assert parse.grok_cwd("/h/.grok/sessions/%2FUsers%2Fme/k/chat_history.jsonl") == "/Users/me"


def test_sqlite_batches_do_not_close_before_end(app, home, monkeypatch):
    from pam.agent_ingest import scanner as sc

    devin_db(home / ".local/share/devin/cli/sessions.db")
    monkeypatch.setattr(sc, "SQLITE_LIMIT", 1)
    monkeypatch.setattr(sc, "SQLITE_BATCHES", 1)
    s = svc(app, home)
    s.scanner.scan(["devin"])  # 一次只取一行：还没到库尾，不收尾
    assert not obs_rows(app, "kind='agent.project'")
    for _ in range(3):
        s.scanner.scan(["devin"])
    proj = obs_rows(app, "kind='agent.project'")
    assert len(proj) == 1 and "/Users/me/dv" in proj[0]["text"]


async def test_run_loop_backfills_installs_hooks_and_uninstalls_when_off(app, home, monkeypatch):
    import pam.agent_ingest as ai

    monkeypatch.setattr(ai, "START_DELAY_S", 0)
    monkeypatch.setattr(ai, "HOT_EVERY_S", 0.05)
    jl(home / ".claude/projects/-Users-me-proj/r1.jsonl", claude_rows("r1"))
    (home / ".claude/settings.json").write_text("{}")
    s = svc(app, home)
    s._save({**s.settings(), "local": True, "hooks": True})  # 装 hook 要用户明说（D5）：这里显式打开，测的是整拍的回填 + 装卸
    stop = asyncio.Event()
    task = s.start(app.job_manager, stop, 18999)
    try:
        for _ in range(200):
            if inject.installed("claude", home) and obs_rows(app, "kind='agent.toolchain'") and obs_rows(app, "kind='agent.project'"):
                break
            await asyncio.sleep(0.05)
        assert inject.installed("claude", home)
        assert obs_rows(app, "source='agent.claude_code' AND kind='agent.project'")
        app.modules.set("agent_ingest", False)
        for _ in range(200):
            if not inject.installed("claude", home):
                break
            await asyncio.sleep(0.05)
        assert not inject.installed("claude", home)
    finally:
        stop.set()
        await asyncio.wait_for(task, 5)


def test_rows_follow_ingest_schema(app, home):
    import hashlib
    import re as _re

    jl(home / ".claude/projects/-Users-me-proj/s1.jsonl", claude_rows("s1"))
    svc(app, home).scanner.scan(["claude"])
    rows = obs_rows(app)
    assert rows and {r["source"] for r in rows} == {"agent.claude_code"}
    for r in rows:
        assert _re.match(r"^[a-z0-9_]+(\.[a-z0-9_]+){1,2}$", r["source"]) and len(r["kind"]) <= 32
        assert r["raw_ref"].startswith("file://") and r["ttl_until"] is None  # 还没摘要的不过期
        assert all(isinstance(e, dict) and e.get("type") and e.get("value") for e in json.loads(r["entities"]))


def test_sink_uses_app_ingest_when_present(app, home):
    calls = []

    class FakeIngest:
        def register_source(self, source, **kw):
            calls.append(("register", source, kw))

        def accept_observations(self, source, items, *, cursor=None, device_id=None, clock_skew=None, conn=None):
            calls.append(("put", source, items, device_id))
            return Accept("committed", len(items))

    app.ingest = FakeIngest()
    jl(home / ".codex/sessions/rollout-a.jsonl", [
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "问"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "答"}]}}])
    s = mk(app, AgentIngest, h=home, plat="mac")
    assert s.scanner.scan(["codex"])["observations"] > 0
    reg = [c for c in calls if c[0] == "register"]
    assert reg and reg[0][1] == "agent.codex" and reg[0][2] == {"platform": "core", "origin_kind": "agent_runtime"}
    put = [c for c in calls if c[0] == "put"]
    assert put and all(set(it) >= {"kind", "text", "observed_at", "dedup_key"} for c in put for it in c[2])


# ---------- 一行比一块还大 ----------
def test_oversize_line_is_skipped_not_stuck(app, home, monkeypatch):
    """会话里有一行比一次读的块还大（贴进整张图、超长工具输出）：水位越过它，后面的内容照常读到；不越过的话这份会话从此再也读不到新内容。"""
    monkeypatch.setattr(scanner, "CHUNK", 4096)
    rows = claude_rows("big")
    p = home / ".claude/projects/-Users-me-proj/big.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    huge = json.dumps({"type": "user", "message": {"content": "图" * 6000}, "timestamp": TS}, ensure_ascii=False)
    p.write_text(huge + "\n" + "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    os.utime(p, (OLD, OLD))
    s = svc(app, home)
    for _ in range(4):
        s.scanner.scan()
    assert s.scanner._get(str(p))["offset"] == p.stat().st_size  # 水位走到了文件尾
    texts = "\n".join(r["text"] for r in obs_rows(app, "kind='agent.transcript'"))
    assert "蓝色" in texts and "再加一个单元测试" in texts and "图图图" not in texts  # 后面的读到了，超大的那行没读


def test_oversize_line_still_being_written_waits(app, home, monkeypatch):
    """还没写完（到文件尾都没有换行）的超大行：水位不动，等写完再说。"""
    monkeypatch.setattr(scanner, "CHUNK", 4096)
    p = home / ".claude/projects/-Users-me-proj/live2.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"type":"user","message":{"content":"' + "x" * 6000)
    os.utime(p, (OLD, OLD))
    s = svc(app, home)
    s.scanner.scan()
    assert s.scanner._get(str(p))["offset"] == 0


# ---------- DSH 源（WP-1 1.4：补齐 4 大主力 Agent） ----------
def test_dsh_source_is_registered_and_matches_its_session_files(home):
    """DSH 的会话是 ~/.dsh/sessions/<项目 slug>/<会话 id>/session.v4.jsonl.zstd（与 session.lock 同级）。
    版本号会随格式升，所以只认前缀 session. 与 .jsonl.zstd 后缀；.lock 和不压缩的原始日志都不收。"""
    src = BY_ID["dsh"]
    assert src.agent == "dsh" and src.name == "DSH"
    assert roots(src, "mac", home, {"PAM_AGENT_HOME": str(home)}) == [home / ".dsh/sessions"]
    assert src.accepts(str(home / ".dsh/sessions/--Users-me--/abc/session.v4.jsonl.zstd"))
    assert src.accepts(str(home / ".dsh/sessions/--Users-me--/abc/session.v5.jsonl.zstd")), "格式升版照收，不写死 v4"
    assert not src.accepts(str(home / ".dsh/sessions/--Users-me--/abc/session.lock"))
    assert not src.accepts(str(home / ".dsh/sessions/--Users-me--/abc/session.v4.jsonl"))
    # 4 大主力 Agent 都在发现表里（Antigravity / Claude Code / Codex / DSH）
    assert {"antigravity", "claude", "codex", "dsh"} <= set(AGENTS)
    assert owner(str(home / ".dsh/sessions/p/x/session.v4.jsonl.zstd"), "mac", home).id == "dsh"


def test_dsh_parser_reads_the_event_stream():
    """一行一个事件 {type, seq, time(ms), data}：只取人打的字、模型回的话和工具调用 / 结果，
    system/message 与 request/* 这类记账行一概不看（会话级信息在首行 session）。"""
    st: dict = {}
    assert parse.parse_line("dsh", {"type": "session", "id": "s1", "cwd": "/Users/me/proj"}, st) == []
    assert st == {"sid": "s1", "cwd": "/Users/me/proj"}
    user = parse.parse_line("dsh", {"type": "user/message", "time": 1796747836337,
                                    "data": {"content": [{"type": "text", "text": "把按钮改成蓝色"}], "source": {"kind": "user"}}}, st)
    assert user == [{"role": "user", "text": "把按钮改成蓝色", "ts": 1796747836.337}]
    asst = parse.parse_line("dsh", {"type": "assistant/message", "time": 1796747836400,
                                    "data": {"message": {"role": "assistant", "source": {"model": "deepseek-v4"},
                                                         "content": [{"type": "text", "text": "好了"}]}}}, st)
    assert asst == [{"role": "assistant", "text": "好了", "ts": 1796747836.4}] and st["model"] == "deepseek-v4"
    call = parse.parse_line("dsh", {"type": "tool/call", "time": 1796747836410,
                                    "data": {"name": "bash", "arguments": "{\"command\":\"ls\"}"}}, st)
    assert call and call[0]["role"] == "tool" and call[0]["tool"] == "bash"
    res = parse.parse_line("dsh", {"type": "tool/result", "time": 1796747836420,
                                   "data": {"message": {"role": "tool", "content": [{"type": "text", "text": "ok"}]}}}, st)
    assert res and res[0]["role"] == "result"
    # 记账行 / 系统提示 / 子 agent 注入都不算人说的话
    for line in ({"type": "system/message", "data": {"message": {"content": [{"type": "text", "text": "You are…"}]}}},
                 {"type": "request/header", "data": {"header": {}}},
                 {"type": "user/message", "data": {"content": [{"type": "text", "text": "子 agent 的活"}], "source": {"kind": "subagent"}}},
                 {"type": "user/message", "data": {"content": [{"type": "text", "text": "<system-reminder>规则</system-reminder>"}]}}):
        assert parse.parse_line("dsh", line, st) == [], line


@pytest.fixture
def zst_ok():
    if shutil.which("zstd") is None:
        try:
            import zstandard  # noqa: F401
        except ImportError:
            pytest.skip("没有 zstd 解压器（命令行与 zstandard 都没有）")


def zst_jsonl(path: Path, rows: list[dict], mtime: float | None = OLD) -> Path:
    """写一份 .jsonl.zstd 会话（DSH 的归档格式）：先写明文，再用 zstd 压掉明文。"""
    raw = path.with_suffix(".jsonl")
    jl(raw, rows, mtime=None)
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["zstd", "-q", "-f", str(raw), "-o", str(path)], check=True)  # 固定参数 + 测试自己的临时文件
    raw.unlink()
    if mtime:
        os.utime(path, (mtime, mtime))
    return path


def dsh_rows(sid="d1"):
    return [
        {"type": "session", "version": 4, "id": sid, "createdAt": 1796747836000, "cwd": "/Users/me/proj"},
        {"type": "turn/start", "time": 1796747836100, "data": {"turn": 1}},
        {"type": "user/message", "time": 1796747836337, "data": {"content": [{"type": "text", "text": "把登录页按钮改成蓝色"}], "source": {"kind": "user"}}},
        {"type": "tool/call", "time": 1796747836410, "data": {"name": "apply_patch", "arguments": "{\"input\":\"*** Begin Patch\\n*** Update File: /Users/me/proj/login.tsx\\n+color: blue;\\n*** End Patch\"}"}},
        {"type": "tool/result", "time": 1796747836420, "data": {"message": {"role": "tool", "content": [{"type": "text", "text": "Done"}]}}},
        {"type": "assistant/message", "time": 1796747836500, "data": {"message": {"role": "assistant", "source": {"model": "deepseek-v4"},
                                                                                   "content": [{"type": "text", "text": "改好了，按钮现在是蓝色。"}]}}},
        {"type": "turn/end", "time": 1796747836600, "data": {"turn": 1}},
    ]


def test_dsh_sessions_are_read_like_the_other_agents(app, home, zst_ok):
    """DSH 走的是压缩归档（.jsonl.zstd），与 Codex 的 .jsonl.zst 同一个解压流：真读一遍能出观察，读第二遍不重复。"""
    zst_jsonl(home / ".dsh/sessions/--Users-me-proj--/abc-123/session.v4.jsonl.zstd", dsh_rows())
    s = svc(app, home)
    stats = s.scanner.scan(["dsh"])
    assert stats["errors"] == 0, stats
    rows = obs_rows(app, "source='agent.dsh'")
    kinds = {r["kind"] for r in rows}
    assert {"agent.transcript", "agent.intent"} <= kinds, kinds
    assert any("蓝色" in r["text"] for r in rows), "用户和模型说的话要读得出来"
    before = len(rows)
    assert s.scanner.scan(["dsh"])["observations"] == 0, "同一份归档第二次不重复入库（去重靠 content_hash / 水位）"
    assert len(obs_rows(app, "source='agent.dsh'")) == before


# ---------- 冷启动极速首拍（WP-1 1.4） ----------
async def test_hot_quick_scan_writes_observations_without_the_delay(app, home):
    """Core 启动立刻跑一次：只读最近 7 天、最多 15 个会话，写 observations 并发 home.updated，
    不等 START_DELAY_S（那个 20 秒留给全量回填）。"""
    import pam.agent_ingest as ai

    assert ai.START_DELAY_S >= 5 and ai.HOT_QUICK_DAYS == 7 and ai.HOT_QUICK_SESSIONS == 15
    jl(home / ".claude/projects/-Users-me-proj/r1.jsonl", claude_rows("r1"), mtime=None)  # 刚刚写过：在 7 天窗口内
    s = svc(app, home)
    s._save({**s.settings(), "local": True})
    out = await s.hot_quick_scan()
    assert out["paths"] >= 1 and out["observations"] > 0, out
    assert out["elapsed_s"] < ai.START_DELAY_S, out  # 远小于常规那一拍的 20 秒
    assert obs_rows(app, "source='agent.claude_code'"), "首拍就要有真数据，第 1 步才有真实计数"
    assert app.db.all("SELECT 1 FROM events WHERE type='home.updated'"), "写完要发 home.updated 让首屏重拉"


async def test_hot_quick_scan_only_reads_recent_sessions(app, home):
    """只读最近 7 天：更早的会话留给常规回填，首拍不为它多花时间。"""
    jl(home / ".claude/projects/-Users-me-proj/new.jsonl", claude_rows("new"), mtime=None)
    jl(home / ".claude/projects/-Users-me-old/old.jsonl", claude_rows("old"), mtime=time.time() - 30 * 86400)
    s = svc(app, home)
    s._save({**s.settings(), "local": True})
    paths = s.scanner.recent_paths(7, 15, 5)
    assert [p for p in paths if "new.jsonl" in p] and not [p for p in paths if "old.jsonl" in p], paths


async def test_hot_quick_scan_is_silent_when_nothing_to_do_or_it_fails(app, home, monkeypatch):
    """失败 / 没数据一律静默降级：不抛异常、不写垃圾、不阻塞启动（这条也是「不许把首拍做成硬依赖」的断言）。"""
    s = svc(app, home)
    s._save({**s.settings(), "local": False})
    assert (await s.hot_quick_scan())["skipped"] == "off"  # 没开本机读盘：什么都不做
    app.modules.set("agent_ingest", False)
    s._save({**s.settings(), "local": True})
    assert (await s.hot_quick_scan())["skipped"] == "off"  # 模块关着：同样什么都不做
    app.modules.set("agent_ingest", True)
    assert (await s.hot_quick_scan())["paths"] == 0  # 开着但一个会话都没有

    def boom(*a, **k):
        raise OSError("disk gone")

    monkeypatch.setattr(s.scanner, "recent_paths", boom)
    out = await s.hot_quick_scan()
    assert out["error"] is True, out  # 读盘出错：吞掉，留常规回填
    assert not obs_rows(app)


async def test_start_runs_the_quick_scan_before_the_delay(app, home):
    """start() 立刻 spawn 首拍：观察在 START_DELAY_S 之前就写进去了（首屏不用干等 20 秒）。"""
    import pam.agent_ingest as ai

    jl(home / ".claude/projects/-Users-me-proj/r1.jsonl", claude_rows("r1"), mtime=None)
    s = svc(app, home)
    s._save({**s.settings(), "local": True})
    stop = asyncio.Event()
    t0 = time.monotonic()
    task = s.start(app.job_manager, stop, 18997)
    try:
        for _ in range(200):
            if obs_rows(app, "source='agent.claude_code'"):
                break
            await asyncio.sleep(0.05)
        took = time.monotonic() - t0
        assert obs_rows(app, "source='agent.claude_code'"), "首拍没写出观察"
        assert took < ai.START_DELAY_S, f"首拍花了 {took:.1f}s，不该等那 {ai.START_DELAY_S} 秒"
    finally:
        stop.set()
        await asyncio.wait_for(task, 5)


# ---------- 首拍对外部 SQLite 也限量：最近 7 天 + 最多 15 个会话（2026-12-15 codex 复审） ----------
def many_opencode_sessions(p: Path, recent: int = 20, old: int = 10) -> tuple[Path, set[str], set[str]]:
    """一个大库：recent 个最近动过的会话 + old 个很久以前的。返回 (库路径, 最近会话 id, 老会话 id)。"""
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE session(id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT, title TEXT);"
                    "CREATE TABLE message(id TEXT PRIMARY KEY, session_id TEXT, data TEXT);"
                    "CREATE TABLE part(id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, time_updated INTEGER, data TEXT);")
    fresh: set[str] = set()
    stale: set[str] = set()

    def add(sid: str, when_ms: int) -> None:
        c.execute("INSERT INTO session VALUES(?, NULL, '/Users/me/oc', ?)", (sid, f"{sid} 会话"))
        c.execute("INSERT INTO message VALUES(?,?,?)", (f"{sid}-u", sid, json.dumps({"role": "user"})))
        c.execute("INSERT INTO message VALUES(?,?,?)", (f"{sid}-a", sid, json.dumps({"role": "assistant"})))
        c.execute("INSERT INTO part VALUES(?,?,?,?,?)", (f"{sid}-p1", f"{sid}-u", sid, when_ms,
                                                         json.dumps({"type": "text", "text": f"{sid} 是什么"})),
                  )
        c.execute("INSERT INTO part VALUES(?,?,?,?,?)", (f"{sid}-p2", f"{sid}-a", sid, when_ms + 1,
                                                         json.dumps({"type": "text", "text": f"{sid} 的答案"})))

    for i in range(recent):  # 最近一小时内动过：都在 7 天窗口里
        sid = f"ses-new-{i:02d}"
        fresh.add(sid)
        add(sid, int((NOW - 3600 + i) * 1000))
    for i in range(old):  # 30 天以前：窗口外
        sid = f"ses-old-{i:02d}"
        stale.add(sid)
        add(sid, int((NOW - 30 * 86400 + i) * 1000))
    c.commit()
    c.close()
    return p, fresh, stale


def touched_sessions(app, agent: str) -> set[str]:
    """这一轮真读到的会话 id（sqlite 的键是 <库路径>#<会话 id>）"""
    return {r["path"].rsplit("#", 1)[1] for r in app.db.all("SELECT path FROM agent_ingest_files WHERE agent=?", (agent,)) if "#" in r["path"]}


def test_quick_scan_caps_sqlite_to_the_window_and_session_limit(app, home):
    """极速首拍对外部 SQLite 也限量：只读最近 7 天、最多 15 个会话，而且窗口是**下推到 SQL 里**的
    （先挑会话 id，再让主查询只看它们），不是把整库读上来再过滤——一个今天更新过、含多年历史的大库
    不该在启动第一秒被整库读一遍。整库留给 START_DELAY_S 之后的常规回填。"""
    import pam.agent_ingest as ai
    from pam.agent_ingest import sqlite_child

    db, fresh, stale = many_opencode_sessions(home / ".local/share/opencode/opencode.db")
    s = svc(app, home)
    s._save({**s.settings(), "local": True})
    stats = s.scanner.scan(["opencode"], quick=True)
    assert stats["errors"] == 0, stats
    seen = touched_sessions(app, "opencode")
    assert seen and seen <= fresh, f"首拍读到了窗口外的老会话：{sorted(seen - fresh)}"
    assert len(seen) <= ai.HOT_QUICK_SESSIONS == 15, f"首拍读了 {len(seen)} 个会话"
    texts = "\n".join(r["text"] for r in obs_rows(app, "source='agent.opencode'"))
    assert "ses-old-00 是什么" not in texts, "30 天前的会话不该出现在首拍里"
    # 窗口确实下推到了 SQL：同一份请求给不给 window，出来的 SQL 不一样（不是读上来再过滤）
    plain = sqlite_child.query("opencode", {}, 2000)
    windowed = sqlite_child.query("opencode", {}, 2000, ["ses-new-00"])
    assert "p.session_id IN" not in plain["sql"], "不传窗口时 SQL 与以前一样（远端客户端那条路不受影响）"
    assert "p.session_id IN (?)" in windowed["sql"] and windowed["sql"] != plain["sql"], windowed["sql"][-160:]
    assert windowed["params"][-2:] == ["ses-new-00", 2000], "IN 的参数在 LIMIT 之前（顺序错了会查出 0 行）"
    # 控制组：把这一库的游标清掉再跑常规回填（quick=False）→ 整库照旧读，30 天前的老会话也进得来
    with app.db.write() as c:
        c.execute("DELETE FROM agent_ingest_files WHERE agent='opencode'")
    stats = s.scanner.scan(["opencode"])
    assert stats["errors"] == 0, stats
    assert touched_sessions(app, "opencode") == fresh | stale, "常规回填不受首拍窗口限制"


def test_quick_window_only_reads_the_newest_sessions(app, home):
    """窗口里超过 15 个会话时只留「最近写过」的那 15 个（新会话先进，老的不抢位子）。"""
    db, fresh, _ = many_opencode_sessions(home / ".local/share/opencode/opencode.db", recent=40, old=0)
    s = svc(app, home)
    s._save({**s.settings(), "local": True})
    s.scanner.scan(["opencode"], quick=True)
    seen = touched_sessions(app, "opencode")
    assert 0 < len(seen) <= 15, seen
    newest = {f"ses-new-{i:02d}" for i in range(39, 39 - len(seen), -1)}
    assert seen == newest, f"留下的应该是最近写过的那些：{sorted(seen)} != {sorted(newest)}"
