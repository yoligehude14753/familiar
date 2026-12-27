# agent_ingest 远端读取（remote.py）：Core 不在 agent 那台机器上，客户端按 agents.ingest.plan / diff / push 读盘上传、Core 解析。
# 这里用一个 Python 写的「参考客户端」走一遍 Mac / Windows 客户端要做的事（找文件、按偏移读整行、裁剪、raw deflate、执行 Core 给的 SQL），
# 断言和 Core 自己读盘出的 observation 一致、增量 / 截短 / 遗忘 / 开关 / 越界路径都按约定处理。全部在临时目录下。
from __future__ import annotations

import base64
import json
import os
import shutil
import sqlite3
import subprocess
import zlib
from pathlib import Path

from conftest import mk
import pytest

from pam.agent_ingest import AgentIngest, parse
from pam.agent_ingest import remote
from pam.agent_ingest.remote import LIMITS, Remote
from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

from test_agent_ingest import NOW, _Conn, claude_rows, home, jl, obs_rows, svc, write_fixtures  # noqa: F401  (home 是 fixture)

DEV = "mac-remote-1"


def deflate(b: bytes) -> str:
    c = zlib.compressobj(6, zlib.DEFLATED, -15)
    return base64.b64encode(c.compress(b) + c.flush()).decode()


def walk(plan_src: dict) -> list[Path]:
    """客户端发现：根目录下按 match 收文件（跳过 skip_dirs），按 mtime 从新到旧"""
    m = plan_src["match"]
    out = []
    for r in plan_src["roots"]:
        root = Path(r)
        if not root.is_dir():
            continue
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d not in m["skip_dirs"]]
            for fn in fns:
                p = os.path.join(dp, fn)
                if not any(fn.endswith(e) for e in m["exts"]):
                    continue
                if m["seg"] and f"/{m['seg']}/" not in p:
                    continue
                if m["names"] and fn not in m["names"]:
                    continue
                if not fn.startswith(m["prefix"]):
                    continue
                out.append(Path(p))
    return sorted(out, key=lambda p: -p.stat().st_mtime)


def trim(rules: dict, raw: bytes) -> bytes:
    """客户端裁剪：照 parse.trim_line 的规则（Swift / TS 各写一份，这里拿 Python 参考实现）"""
    out = []
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        t = trim_by_rules(rules, obj)
        if t is not None:
            out.append(json.dumps(t, ensure_ascii=False).encode())
    return b"".join(x + b"\n" for x in out)


def trim_by_rules(rules: dict, obj):
    if not isinstance(obj, dict):
        return None
    keep = rules.get("keep") or []
    if keep and not any(all(_at(obj, k) in v for k, v in alt.items()) for alt in keep):
        return None
    obj = {k: v for k, v in obj.items() if k not in (rules.get("drop") or [])}
    return _cap(obj, rules["cap"], rules.get("cap_in") or [])


def _at(obj, dotted):
    for k in dotted.split("."):
        obj = obj.get(k) if isinstance(obj, dict) else None
    return obj


def _cap(v, cap, zones, inside=False):
    if isinstance(v, str):
        return v[:cap] if inside else v
    if isinstance(v, list):
        return [_cap(x, cap, zones, inside) for x in v]
    if isinstance(v, dict):
        inside = inside or v.get("type") in zones or v.get("role") in zones
        return {k: _cap(x, cap, zones, inside) for k, x in v.items()}
    return v


async def client_round(rpc: Rpc, home: Path, conn=None, platform: str = "macos", dev: str = DEV) -> dict:
    """一轮完整的客户端：plan → 发现 → diff → 读 / 裁剪 / 压缩 → push（直到这一轮没有要的）"""
    conn = conn or _Conn([dev])
    plan = await rpc.call("agents.ingest.plan", {"device_id": dev, "platform": platform, "home": str(home)}, conn)
    if not plan["on"]:
        return {"plan": plan, "added": 0}
    added = 0
    for s in plan["sources"]:
        if s["fmt"] == "sqlite":
            for root, q in s["sqlite"].items():
                if not Path(root).is_file():
                    continue
                st = Path(root).stat()
                while q is not None:
                    c = sqlite3.connect(f"file:{root}?mode=ro", uri=True)
                    try:
                        rows = [list(r) for r in c.execute(q["sql"], q["params"])]
                    finally:
                        c.close()
                    r = await rpc.call("agents.ingest.push", {"device_id": dev, "db": [
                        {"source": s["id"], "path": root, "size": st.st_size, "mtime": st.st_mtime, "rows": rows, "cursor": q["cursor"]}]}, conn)
                    added += r["added"]
                    d = r["db"][0]
                    q = d["query"] if d["more"] else None
            continue
        files = walk(s)
        stats = {str(p): p.stat() for p in files}
        await rpc.call("agents.ingest.diff", {"device_id": dev, "files": [], "totals": {
            s["id"]: {"files": len(files), "oldest": min((x.st_mtime for x in stats.values()), default=0)}}}, conn)
        want = (await rpc.call("agents.ingest.diff", {"device_id": dev, "files": [
            {"source": s["id"], "path": p, "size": st.st_size, "mtime": st.st_mtime} for p, st in stats.items()]}, conn))["want"]
        chunk = plan["limits"]["chunk_bytes"]
        for w in want:
            p, st = w["path"], stats[w["path"]]
            meta = {"source": s["id"], "path": p, "size": st.st_size, "mtime": st.st_mtime}
            if w.get("whole"):
                r = await rpc.call("agents.ingest.push", {"device_id": dev, "files": [{**meta, "z": deflate(Path(p).read_bytes())}]}, conn)
                added += r["added"]
                continue
            # 分段：每段最多 chunk 字节、切在最后一个换行；.zst 的偏移按解压后算，解压到底时带 eof。读完一段接着读下一段
            zst = remote.is_archive(p)  # .jsonl.zst / .jsonl.zstd 同一个判据（与 Core 本机读盘共用）
            data = unzstd(Path(p).read_bytes()) if zst else Path(p).read_bytes()
            off = w["offset"]
            while True:
                end = off + data[off:off + chunk].rfind(b"\n") + 1
                end = max(end, off)
                f = {**meta, "offset": off, "end": end, "z": deflate(trim(s["lines"], data[off:end]))}
                if zst:
                    f["eof"] = data.find(b"\n", end) < 0
                r = await rpc.call("agents.ingest.push", {"device_id": dev, "files": [f]}, conn)
                added += r["added"]
                PUSHES.append((p, off, end))
                res = r["files"][0]
                if res["done"] or res["offset"] == off:
                    break
                off = res["offset"]
    return {"plan": plan, "added": added}


PUSHES: list[tuple[str, int, int]] = []


def unzstd(raw: bytes) -> bytes:
    return subprocess.run(["zstd", "-dc"], input=raw, capture_output=True, check=True).stdout


def texts(app, where="1=1") -> list[tuple]:
    return sorted((r["source"], r["kind"], r["text"]) for r in obs_rows(app, where))


@pytest.fixture
def remote_app(app, tmp_path):
    """Core 不读本机盘（服务器上的 Core），agent 会话在「另一台机器」的 home 下"""
    app.agent_ingest = mk(app, AgentIngest, h=tmp_path / "core-home", plat="mac")
    app.agent_ingest._save({**app.agent_ingest.settings(), "local": False})
    return app


async def test_remote_client_matches_local_scan(app, remote_app, home, tmp_path):
    write_fixtures(home)
    # 同一批样本 Core 自己读盘的结果（另一个库）作对照
    svc(app, home).scanner.scan()
    want = texts(app)
    with app.db.write() as c:
        c.execute("DELETE FROM observations")
        # agent_ingest_files moved to agent_sessions.db (Wave 3)
        with app.agent_db.write() as _ac:
            _ac.execute("DELETE FROM agent_ingest_files")
            _ac.execute("DELETE FROM agent_observations")
            _ac.execute("DELETE FROM agent_observation_bodies")
    rpc = Rpc(app, background=lambda c: None)
    r = await client_round(rpc, home)
    assert r["plan"]["on"] and r["added"] > 0
    got = texts(app)
    assert {(s, k) for s, k, _ in got} == {(s, k) for s, k, _ in want}
    assert got == want  # 裁剪不改变解析结果
    # 第二轮：没变的一份不要
    assert (await client_round(rpc, home))["added"] == 0
    # 观察都记在这台设备上
    assert {r["device_id"] for r in obs_rows(app)} == {DEV}


async def test_remote_incremental_truncate_and_stale_offset(remote_app, home):
    app = remote_app
    p = jl(home / ".claude/projects/-Users-me-proj/c1.jsonl", claude_rows()[:2], mtime=NOW - 3600)
    rpc = Rpc(app, background=lambda c: None)
    await client_round(rpc, home)
    key = f"node:{DEV}:{p}"
    off = app.agent_ingest.remote.scanner(DEV)._get(key)["offset"]
    assert off == p.stat().st_size
    # 追加
    with p.open("a") as f:
        f.write(json.dumps(claude_rows()[4], ensure_ascii=False) + "\n")
    os.utime(p, (NOW - 3600, NOW - 3600))
    await client_round(rpc, home)
    assert app.agent_ingest.remote.scanner(DEV)._get(key)["offset"] == p.stat().st_size
    # 客户端按旧偏移推：Core 不收，告诉它自己读到哪
    st = p.stat()
    r = await rpc.call("agents.ingest.push", {"device_id": DEV, "files": [
        {"source": "claude", "path": str(p), "size": st.st_size, "mtime": st.st_mtime, "offset": 3, "end": st.st_size, "z": deflate(b"")}]}, _Conn([DEV]))
    assert r["files"][0] == {"path": str(p), "offset": st.st_size, "done": False}
    # 截短重写：diff 让它从 0 读
    jl(p, claude_rows()[:1], mtime=NOW - 3600)
    want = (await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": [
        {"source": "claude", "path": str(p), "size": p.stat().st_size, "mtime": p.stat().st_mtime}]}, _Conn([DEV])))["want"]
    assert want == [{"source": "claude", "path": str(p), "offset": 0}]


async def test_remote_rejects_foreign_device_and_paths(remote_app, home, tmp_path):
    rpc = Rpc(remote_app, background=lambda c: None)
    with pytest.raises(RpcError) as e:
        await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn(["other"]))
    assert e.value.code == "forbidden"
    with pytest.raises(RpcError) as e:
        await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": []}, _Conn([DEV]))
    assert e.value.code == "not_found"  # 没 plan 过
    with pytest.raises(RpcError) as e:
        # 平台名要认得才收：linux 现在认（D3 / C06 的 linux-solo），不认识的照旧 bad_request
        await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "freebsd", "home": str(home)}, _Conn([DEV]))
    assert e.value.code == "bad_request"
    await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    bad = [str(tmp_path / "secret/x.jsonl"), str(home / ".claude/projects/p/../../../../etc/x.jsonl"),
           str(home / ".claude/projects/p/a.txt")]
    r = await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": [
        {"source": "claude", "path": b, "size": 10, "mtime": NOW} for b in bad]}, _Conn([DEV]))
    assert r["want"] == []
    # Claude subagents/*.jsonl 现在由 Fix #2 纳入仅用量采集（仍校验位于授权 roots 内）
    sub_path = str(home / ".claude/projects/p/s/subagents/a.jsonl")
    r_sub = await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": [
        {"source": "claude", "path": sub_path, "size": 10, "mtime": NOW}]}, _Conn([DEV]))
    assert r_sub["want"] == [{"source": "claude", "path": sub_path, "offset": 0}]
    r = await rpc.call("agents.ingest.push", {"device_id": DEV, "files": [
        {"source": "claude", "path": bad[0], "size": 10, "mtime": NOW, "offset": 0, "end": 10, "z": deflate(b"{}\n")}]}, _Conn([DEV]))
    assert r["files"] == [] and r["added"] == 0
    assert not remote_app.agent_db.one("SELECT 1 AS x FROM agent_ingest_files")


async def test_remote_windows_roots_and_core_reads_local(app, home):
    app.agent_ingest = svc(app, home)
    app.agent_ingest._save({**app.agent_ingest.settings(), "local": True})
    rpc = Rpc(app, background=lambda c: None)
    r = await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    assert r["on"] is False and r["reason"] == "core_reads_local"
    w = await rpc.call("agents.ingest.plan", {"device_id": "win1", "platform": "windows", "home": "C:\\Users\\me",
                                              "env": {"APPDATA": "D:\\Roam", "SECRET_TOKEN": "x"}}, _Conn(["win1"]))
    assert w["on"] is True
    by = {s["id"]: s for s in w["sources"]}
    assert by["claude"]["roots"] == ["C:\\Users\\me\\.claude\\projects"]
    assert by["cursor_db"]["roots"] == ["D:\\Roam\\Cursor\\User\\globalStorage\\state.vscdb"]
    assert "SECRET_TOKEN" not in json.dumps(app.agent_ingest.remote.device("win1"))
    assert set(by["cursor_db"]["sqlite"]["D:\\Roam\\Cursor\\User\\globalStorage\\state.vscdb"]) == {"sql", "params", "cursor"}
    # Windows 路径大小写、分隔符不敏感
    assert app.agent_ingest.remote.owns(by_src("claude"), app.agent_ingest.remote.device("win1"), "c:/users/ME/.claude/projects/p/a.jsonl")


async def test_remote_dsh_home_union_and_macos_private_tmp_alias(remote_app, home, tmp_path):
    """S2-Mac 实测：DSH_HOME 指向临时目录时服务端仍要认默认 ~/.dsh/sessions，且 macOS 规范化后的
    /private/tmp/... 客户端路径要能对上 /tmp/... 根目录，否则全部被 owns() 拒收。"""
    app = remote_app
    rpc = Rpc(app, background=lambda c: None)
    r = await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": "/Users/u",
                                              "env": {"DSH_HOME": "/tmp/xxx"}}, _Conn([DEV]))
    by = {s["id"]: s for s in r["sources"]}
    assert by["dsh"]["roots"] == ["/Users/u/.dsh/sessions", "/tmp/xxx/sessions"]
    dev = app.agent_ingest.remote.device(DEV)
    src = by_src("dsh")
    assert app.agent_ingest.remote.owns(src, dev, "/Users/u/.dsh/sessions/p/session.a.jsonl.zstd")
    assert app.agent_ingest.remote.owns(src, dev, "/private/tmp/xxx/sessions/p/session.b.jsonl.zstd")
    assert app.agent_ingest.remote.owns(src, dev, "/tmp/xxx/sessions/p/session.c.jsonl.zstd")


async def test_remote_linux_client_uses_posix_roots(remote_app, home, tmp_path):
    """C06 / D3：Linux 客户端（platform=linux）与 Mac 同一套 POSIX 路径：plan 认它、下发 ~/.claude 与
    .config/Cursor/... 这些 Linux 上真实存在的根；不认识的平台名照旧拒绝（错误里列出 linux）。"""
    app = remote_app
    rpc = Rpc(app, background=lambda c: None)
    p = await rpc.call("agents.ingest.plan", {"device_id": "lin1", "platform": "linux", "home": str(home)}, _Conn(["lin1"]))
    assert p["on"] is True
    by = {s["id"]: s for s in p["sources"]}
    assert by["claude"]["roots"] == [f"{home}/.claude/projects"]
    assert f"{home}/.config/Cursor/User/globalStorage/state.vscdb" in by["cursor_db"]["roots"]
    assert app.agent_ingest.remote.device("lin1")["platform"] == "linux"
    assert app.agent_ingest.remote.owns(by_src("claude"), app.agent_ingest.remote.device("lin1"), f"{home}/.claude/projects/p/a.jsonl")
    with pytest.raises(RpcError, match="platform 取"):
        await rpc.call("agents.ingest.plan", {"device_id": "x", "platform": "freebsd", "home": str(tmp_path)}, _Conn(["x"]))
    # 老客户端仍按 macos / windows 报，不受影响
    assert (await rpc.call("agents.ingest.plan", {"device_id": "m1", "platform": "macos", "home": str(home)}, _Conn(["m1"])))["on"] is True


def by_src(sid):
    from pam.agent_ingest.sources import BY_ID

    return BY_ID[sid]


async def test_remote_switches_forget_and_progress_text(remote_app, home):
    app = remote_app
    for i in range(3):
        jl(home / f".claude/projects/-Users-me-proj/s{i}.jsonl", claude_rows(f"s{i}"), mtime=NOW - 3600 - i * 86400)
    jl(home / ".codex/sessions/rollout-a.jsonl", [
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "问"}]}}])
    rpc = Rpc(app, background=lambda c: None)
    ai = app.agent_ingest
    # 数据源页上关掉 Codex 这一行：plan 不再下发，push 也不收
    await client_round(rpc, home)
    assert app.ingest.get_source("agent.codex") is not None
    app.ingest.set_switches("agent.codex", read_enabled=False)
    plan = await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    assert "codex" not in {s["id"] for s in plan["sources"]}
    assert ai.agent_on("codex") is False
    # 进度文字：3 个会话、最早那天
    txt = ai.remote.text("claude")
    assert txt and txt.startswith("已读 3 个会话，最早到 ")
    lst = await rpc.call("sources.list", {}, None)
    row = next(s for s in lst["sources"] if s["source"] == "agent.claude_code")
    assert row["progress_text"] == txt
    # 还有没读的：「正在从新往旧读」
    await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": [], "totals": {"claude": {"files": 10, "oldest": NOW - 9 * 86400}}}, _Conn([DEV]))
    assert ai.remote.text("claude").startswith("正在从新往旧读：已读 3 个会话") and "还剩约 7 个" in ai.remote.text("claude")
    # 整源删除：水位不清，这台机器的读取进度留着（不从头重读），会话登记里的标题、回合抹掉；再推一遍也不入库
    out = await rpc.call("sources.forget", {"source": "agent.claude_code"}, None)
    assert out["observations"] > 0
    rows = app.agent_db.all("SELECT state FROM agent_ingest_files WHERE agent='claude'")
    assert rows and all(json.loads(r["state"])["turns"] == 0 and json.loads(r["state"])["title"] == "" for r in rows)
    await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    assert app.agent_db.one("SELECT 1 AS x FROM agent_ingest_files WHERE agent='claude'")
    await client_round(rpc, home)
    assert not app.agent_db.one("SELECT 1 AS x FROM agent_observations WHERE source='agent.claude_code'")
    # 水位为空（换了 Core、数据被重置）：这台机器的读取进度也清掉，下一轮从头读
    with app.agent_db.write() as c:
        c.execute("UPDATE agent_ingest_sources SET cursor=NULL WHERE source='agent.claude_code'")
    await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    assert not app.agent_db.one("SELECT 1 AS x FROM agent_ingest_files WHERE agent='claude'")


async def test_two_nodes_same_home_read_once_one_row_each(remote_app, home):
    """T-358：同一家目录的两个节点各自上报（不再按 session+size 抄别的设备的解析进度：那会把没受理的水位冒充成本设备已受理），
    但同一份内容解析出的 content_hash 一样，观察不重复；进度合计不翻倍；数据源页每台电脑一行、各自开关；行名不是 claude_code"""
    app, dev2 = remote_app, "mac-remote-2"
    for i in range(3):
        jl(home / f".claude/projects/-Users-me-proj/s{i}.jsonl", claude_rows(f"s{i}"), mtime=NOW - 3600 - i * 86400)
    jl(home / ".codex/sessions/rollout-a.jsonl", [
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "问"}]}}])
    rpc = Rpc(app, background=lambda c: None)
    ai = app.agent_ingest
    await client_round(rpc, home)
    before = len(obs_rows(app))
    PUSHES.clear()
    await client_round(rpc, home, dev=dev2)
    assert [p for p in PUSHES if "/.claude/" in p[0]]  # 第二台没有本设备的受理证明，不能跳过
    assert len(obs_rows(app)) == before  # 内容一样：content_hash 去重，不重复入库
    assert ai.remote.text("claude").startswith("已读 3 个会话") and ai.remote.text("claude", dev2).startswith("已读 3 个会话")
    lst = await rpc.call("sources.list", {}, None)
    row = next(s for s in lst["sources"] if s["source"] == "agent.claude_code")
    assert row["label"] == "Claude Code 会话"
    assert {d["device_id"] for d in row["devices"]} == {DEV, dev2} and all(d["read_enabled"] for d in row["devices"])
    assert all(d["progress_text"].startswith("已读 3 个会话") for d in row["devices"])
    # 只关第二台的 Codex：第二台 plan 不下发 Codex，第一台照旧
    r = await rpc.call("sources.set", {"source": "agent.codex", "device_id": dev2, "read_enabled": False}, None)
    assert {d["device_id"]: d["read_enabled"] for d in r["source"]["devices"]}[dev2] is False
    p2 = await rpc.call("agents.ingest.plan", {"device_id": dev2, "platform": "macos", "home": str(home)}, _Conn([dev2]))
    p1 = await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    assert "codex" not in {s["id"] for s in p2["sources"]} and "codex" in {s["id"] for s in p1["sources"]}
    # 第一台还剩 7 个、第二台报的是同一批：合计取最多的那台，不相加
    for d in (DEV, dev2):
        await rpc.call("agents.ingest.diff", {"device_id": d, "files": [], "totals": {"claude": {"files": 10, "oldest": NOW - 9 * 86400}}}, _Conn([d]))
    assert "还剩约 7 个" in ai.remote.text("claude")


async def test_remote_sqlite_stale_cursor_and_error(remote_app, home):
    from test_agent_ingest import opencode_db

    app = remote_app
    p = opencode_db(home / ".local/share/opencode/opencode.db")
    rpc = Rpc(app, background=lambda c: None)
    plan = await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    q = next(s for s in plan["sources"] if s["id"] == "opencode")["sqlite"][str(p)]
    st = p.stat()
    # 游标对不上（别的轮次已推进过）：不收，给新的 query
    r = await rpc.call("agents.ingest.push", {"device_id": DEV, "db": [
        {"source": "opencode", "path": str(p), "size": st.st_size, "mtime": st.st_mtime, "rows": [], "cursor": {"id": "zzz"}}]}, _Conn([DEV]))
    assert r["db"][0]["query"]["cursor"] == q["cursor"] and r["added"] == 0
    await client_round(rpc, home)
    tr = "\n".join(t for _, _, t in texts(app))
    assert "opencode 用户问题" in tr
    # 客户端打不开库：记错误
    r = await rpc.call("agents.ingest.push", {"device_id": DEV, "db": [
        {"source": "opencode", "path": str(p), "size": st.st_size, "mtime": st.st_mtime, "error": "database is locked"}]}, _Conn([DEV]))
    assert r["db"][0]["error"] == "database is locked"


async def test_remote_payload_limits(remote_app, home):
    p = jl(home / ".claude/projects/-Users-me-proj/c1.jsonl", claude_rows())
    rpc = Rpc(remote_app, background=lambda c: None)
    await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    st = p.stat()
    r = await rpc.call("agents.ingest.push", {"device_id": DEV, "files": [
        {"source": "claude", "path": str(p), "size": st.st_size, "mtime": st.st_mtime, "offset": 0, "end": st.st_size, "z": "@@notb64"}]}, _Conn([DEV]))
    assert r["files"][0]["error"] == "bad_payload"
    with pytest.raises(RpcError):
        await rpc.call("agents.ingest.push", {"device_id": DEV, "files": [{}] * (LIMITS["push_files"] + 1)}, _Conn([DEV]))


def test_trim_rules_shape_and_reference():
    r = parse.line_rules("claude")
    assert r["cap"] == parse.LINE_CAP and "toolUseResult" in r["drop"] and "tool_result" in r["cap_in"]
    big = "x" * (parse.LINE_CAP + 10)
    long = {"type": "user", "message": {"content": [{"type": "tool_result", "content": [{"type": "text", "text": big}]}, {"type": "text", "text": big}]},
            "toolUseResult": {"big": 1}}
    t = parse.trim_line("claude", long)
    blocks = t["message"]["content"]
    assert "toolUseResult" not in t and len(blocks[0]["content"][0]["text"]) == parse.LINE_CAP
    assert blocks[1]["text"] == big  # 用户说的话不截
    st: dict = {}
    assert parse.parse_line("claude", long, st) == parse.parse_line("claude", t, {})  # 截掉的部分解析器本来就不要
    assert parse.trim_line("claude", {"type": "file-history-snapshot"}) is None
    assert trim_by_rules(r, long) == t  # 客户端照规则做的与 Core 参考实现一致
    assert Remote  # 导出


def test_secret_rules_shared_with_mail_parsers():
    from pam.guard import credentials
    from pam.agent_ingest import obs
    from pam.ingest import parsers

    s = "key AIza" + "A" * 35 + " and sk-ant-" + "b" * 24 + " DB_PASSWORD=hunter22x\npostgres://u:pw@h/db"
    a, b = obs.redact(s), parsers.redact(s)
    assert "hunter22x" not in a and "AIza" not in a and "pw@h" not in a and "sk-ant" not in a
    assert a.replace("[redacted]", "#") == b.replace(parsers.REDACTED, "#")  # 同一份规则，只是占位文字不同
    assert credentials.redact_secrets(a, "[redacted]") == a  # 幂等


async def test_remote_whole_file_too_large_is_recorded_once(remote_app, home, monkeypatch):
    from pam.agent_ingest import remote

    monkeypatch.setitem(remote.LIMITS, "whole_bytes", 10)
    p = home / ".hermes/sessions/session_big.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"messages": [{"role": "user", "content": "x" * 50}]}))
    rpc = Rpc(remote_app, background=lambda c: None)
    await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    f = {"source": "hermes", "path": str(p), "size": p.stat().st_size, "mtime": p.stat().st_mtime}
    for _ in range(2):
        assert (await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": [f]}, _Conn([DEV])))["want"] == []
    row = remote_app.agent_ingest.remote.scanner(DEV)._get(f"node:{DEV}:{p}")
    assert row["error"] == "too_large" and row["closed"] == 1


def big_rows(n: int) -> list[dict]:
    """生成的假会话：n 问 n 答，每行几百字节"""
    out = []
    for i in range(n):
        out.append({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": f"第 {i} 个问题 " + "问" * 80}]}})
        out.append({"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": f"第 {i} 个回答 " + "答" * 80}]}})
    return out


@pytest.mark.skipif(not shutil.which("zstd"), reason="没有 zstd 命令，造不了 .zst 样本")
async def test_remote_big_files_read_in_segments(app, remote_app, home, monkeypatch):
    """超过一块的会话（.jsonl 和解压后很大的 .jsonl.zst 归档）按偏移分段读、分段传，每段切在行上，水位记偏移，读完与 Core 本机读盘一致"""
    from pam.agent_ingest import remote

    monkeypatch.setitem(remote.LIMITS, "chunk_bytes", 2000)
    jl(home / ".codex/sessions/rollout-big.jsonl", big_rows(40), mtime=NOW - 7200)
    raw = jl(home / "z.jsonl", big_rows(30))
    z = home / ".codex/archived_sessions/rollout-arch.jsonl.zst"
    z.parent.mkdir(parents=True)
    subprocess.run(["zstd", "-q", str(raw), "-o", str(z)], check=True)
    raw.unlink()
    os.utime(z, (NOW - 7200, NOW - 7200))
    svc(app, home).scanner.scan(["codex"])
    want = texts(app)
    with app.db.write() as c:
        c.execute("DELETE FROM observations")
        # agent_ingest_files moved to agent_sessions.db (Wave 3)
        with app.agent_db.write() as _ac:
            _ac.execute("DELETE FROM agent_ingest_files")
            _ac.execute("DELETE FROM agent_observations")
            _ac.execute("DELETE FROM agent_observation_bodies")
    rpc = Rpc(app, background=lambda c: None)
    PUSHES.clear()
    await client_round(rpc, home)
    by = {}
    for p, a, b in PUSHES:
        by.setdefault(p, []).append((a, b))
    assert all(len(v) > 5 for v in by.values()) and len(by) == 2  # 两份都分了好几段
    for v in by.values():
        assert all(v[i][1] == v[i + 1][0] for i in range(len(v) - 1))  # 下一段从上一段的水位接着
    assert texts(app) == want
    sc = remote_app.agent_ingest.remote.scanner(DEV)
    zrow = sc._get(f"node:{DEV}:{z}")
    assert zrow["state"]["eof"] is True and zrow["offset"] == len(unzstd(z.read_bytes())) and zrow["closed"] == 1
    PUSHES.clear()
    assert (await client_round(rpc, home))["added"] == 0 and PUSHES == []  # 读完了，下一轮不要


@pytest.mark.skipif(not shutil.which("zstd"), reason="没有 zstd 命令，造不了 .zst 样本")
async def test_remote_zst_half_read_resumes_from_watermark(remote_app, home):
    """.zst 只传了前一段（让路了）：Core 记解压后的偏移、不收尾；下一轮 diff 从那里接着要，旧的 too_large 记录也重新要"""
    raw = jl(home / "z.jsonl", big_rows(10))
    data = raw.read_bytes()
    z = home / ".codex/archived_sessions/rollout-half.jsonl.zst"
    z.parent.mkdir(parents=True)
    subprocess.run(["zstd", "-q", str(raw), "-o", str(z)], check=True)
    os.utime(z, (NOW - 7200, NOW - 7200))
    rpc = Rpc(remote_app, background=lambda c: None)
    await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    sc = remote_app.agent_ingest.remote.scanner(DEV)
    st = z.stat()
    f = {"source": "codex", "path": str(z), "size": st.st_size, "mtime": st.st_mtime}
    sc._put(sc.prefix + str(z), by_src("codex"), st.st_size, st.st_mtime, 0, {}, True, 0, "too_large")
    assert (await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": [f]}, _Conn([DEV])))["want"] == [{**{k: f[k] for k in ("source", "path")}, "offset": 0}]
    half = data.find(b"\n", len(data) // 2) + 1
    assert half > st.st_size  # 解压后的偏移可以比压缩文件本身还大
    r = await rpc.call("agents.ingest.push", {"device_id": DEV, "files": [{**f, "offset": 0, "end": half, "eof": False, "z": deflate(data[:half])}]}, _Conn([DEV]))
    assert r["files"][0] == {"path": str(z), "offset": half, "done": False}
    row = sc._get(sc.prefix + str(z))
    assert row["closed"] == 0 and row["error"] is None and sc.close_idle() == 0  # 没读到底：闲置再久也不收尾
    assert (await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": [f]}, _Conn([DEV])))["want"][0]["offset"] == half
    r = await rpc.call("agents.ingest.push", {"device_id": DEV, "files": [{**f, "offset": half, "end": len(data), "eof": True, "z": deflate(data[half:])}]}, _Conn([DEV]))
    assert r["files"][0]["done"] is True and sc._get(sc.prefix + str(z))["closed"] == 1
    assert (await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": [f]}, _Conn([DEV])))["want"] == []


@pytest.mark.skipif(not shutil.which("zstd"), reason="没有 zstd 命令，造不了 .zst 样本")
async def test_remote_zst_stops_at_inflate_cap(remote_app, home, monkeypatch):
    """解压后读到 [agent_ingest] zst_inflate_max_mb：后面的段不收、记 too_large，下一轮 diff 不再要"""
    from pam.agent_ingest import remote

    raw = jl(home / "z.jsonl", big_rows(10))
    data = raw.read_bytes()
    z = home / ".codex/archived_sessions/rollout-cap.jsonl.zst"
    z.parent.mkdir(parents=True)
    subprocess.run(["zstd", "-q", str(raw), "-o", str(z)], check=True)
    os.utime(z, (NOW - 7200, NOW - 7200))
    half = data.find(b"\n", len(data) // 2) + 1
    monkeypatch.setattr(remote, "scanner_limit", lambda key, d: half if key == "zst_inflate_max_mb" else int(d * 1024 * 1024))
    rpc = Rpc(remote_app, background=lambda c: None)
    await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    sc = remote_app.agent_ingest.remote.scanner(DEV)
    st = z.stat()
    f = {"source": "codex", "path": str(z), "size": st.st_size, "mtime": st.st_mtime}
    await rpc.call("agents.ingest.push", {"device_id": DEV, "files": [{**f, "offset": 0, "end": half, "eof": False, "z": deflate(data[:half])}]}, _Conn([DEV]))
    r = await rpc.call("agents.ingest.push", {"device_id": DEV, "files": [{**f, "offset": half, "end": len(data), "eof": True, "z": deflate(data[half:])}]}, _Conn([DEV]))
    assert r["files"][0] == {"path": str(z), "offset": half, "done": True}
    row = sc._get(sc.prefix + str(z))
    assert row["state"]["capped"] is True and row["offset"] == half
    assert (await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": [f]}, _Conn([DEV])))["want"] == []


@pytest.mark.skipif(not shutil.which("zstd"), reason="没有 zstd 命令，造不了 .zstd 样本")
async def test_remote_reads_jsonl_zstd_like_jsonl_zst(remote_app, home):
    """远端三处（plan 的 match / diff 的 want / push 的水位）对 `.jsonl.zstd` 与 `.jsonl.zst` 用**同一个判据**
    （`pam.agent_ingest.scanner.is_archive`，macOS 的 IngestAgents.swift 与 Windows 的 agent-ingest.ts 也照它写）：
    DSH 的会话是 session.v4.jsonl.zstd，只认 `.zst` 会把它当普通文本读——偏移按压缩字节算、永远读不到 eof 里那一段。"""
    raw = jl(home / "d.jsonl", [
        {"type": "session", "id": "s1", "cwd": "/Users/me/proj"},
        {"type": "user/message", "time": 1796747836337, "data": {"content": [{"type": "text", "text": "zstd 里的问题"}], "source": {"kind": "user"}}},
        {"type": "assistant/message", "time": 1796747836400, "data": {"message": {"role": "assistant", "content": [{"type": "text", "text": "zstd 里的回答"}]}}}])
    z = home / ".dsh/sessions/--Users-me-proj--/s1/session.v4.jsonl.zstd"
    z.parent.mkdir(parents=True)
    subprocess.run(["zstd", "-q", str(raw), "-o", str(z)], check=True)
    os.utime(z, (NOW - 7200, NOW - 7200))
    rpc = Rpc(remote_app, background=lambda c: None)
    plan = await rpc.call("agents.ingest.plan", {"device_id": DEV, "platform": "macos", "home": str(home)}, _Conn([DEV]))
    src = next(x for x in plan["sources"] if x["id"] == "dsh")
    st = z.stat()
    f = {"source": "dsh", "path": str(z), "size": st.st_size, "mtime": st.st_mtime}
    want = (await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": [f]}, _Conn([DEV])))["want"]
    assert want == [{**{k: f[k] for k in ("source", "path")}, "offset": 0}], "归档要按 offset 分段要，不能当整份文本"
    data = unzstd(z.read_bytes())
    r = await rpc.call("agents.ingest.push", {"device_id": DEV, "files": [{**f, "offset": 0, "end": len(data), "eof": True,
                                                                        "z": deflate(trim(src["lines"], data))}]}, _Conn([DEV]))
    assert r["files"][0] == {"path": str(z), "offset": len(data), "done": True}, r["files"][0]
    texts_seen = "\n".join(t[-1] for t in texts(remote_app, "source='agent.dsh'"))
    assert "zstd 里的问题" in texts_seen and "zstd 里的回答" in texts_seen
    assert (await rpc.call("agents.ingest.diff", {"device_id": DEV, "files": [f]}, _Conn([DEV])))["want"] == [], "读完不再要"


async def test_workbuddy_remote_usage_matches_disk(remote_app, home):
    from datetime import timezone
    from pam.agent_ingest.sources import BY_ID
    from pam.annual_report.parsers import familiar, parse_file

    stamp = 1793520000000
    rows = [dict(type="message", role="user", sessionId="wb", cwd="D:/demo",
                 content=[dict(type="input_text", text="请按城市整理销售记录")])]
    for i, kind in enumerate(("function_call", "function_call_result", "reasoning", "model-usage")):
        provider = dict(model="model-a" if i < 3 else "model-b", messageId="reused")
        if i % 2:
            provider["rawUsage"] = dict(prompt_tokens=30, prompt_cache_hit_tokens=12, completion_tokens=5)
        else:
            provider["usage"] = dict(inputTokens=50, outputTokens=10, outputTokensDetails=[dict(reasoning_tokens=4)])
        row = dict(type=kind, id=i, providerData=provider)
        assert trim_by_rules(parse.line_rules("workbuddy"), row) == row
        rows.append(row)
    rows.append(rows[-1])
    log = jl(home / '.workbuddy-ai/projects/demo/wb.jsonl', [dict(r, timestamp=stamp+i) for i, r in enumerate(rows)])
    local, = parse_file(BY_ID['workbuddy'], log, year=2026, tz=timezone.utc)
    rpc = Rpc(remote_app, background=lambda c: None)
    assert (await client_round(rpc, home))['added'] > 0
    assert (await client_round(rpc, home))['added'] == 0
    state = remote_app.agent_db.one("SELECT state FROM agent_ingest_files WHERE agent='workbuddy'")
    assert json.loads(state['state'])['usage_rounds']
    intent, = obs_rows(remote_app, "kind='agent.intent'")
    assert next(e for e in json.loads(intent['entities']) if e['type'] == 'agent_turn')['user_texts'] == local.user_texts
    pushed, = familiar.load_remote_sessions(remote_app.cfg.db_path, year=2026, tz=timezone.utc,
                                           disabled=frozenset(), device_off=frozenset(), local=set())
    assert (pushed.turns, pushed.user_texts, pushed.model) == (local.turns, local.user_texts, local.model)
    assert pushed.usage == local.usage and pushed.usage.total == 190
    assert pushed.as_dict()['slices'] == local.as_dict()['slices']


def _node_state(app, agent: str) -> dict:
    row = app.agent_db.one("SELECT state FROM agent_ingest_files WHERE agent=? AND path LIKE 'node:%' ORDER BY path DESC", (agent,))
    assert row is not None
    return json.loads(row["state"])


@pytest.mark.parametrize("agent,rel", [
    ("claude", ".claude/projects/-Users-me-proj/usage.jsonl"),
    ("qoder", ".qoder/projects/-Users-me-q/usage.jsonl"),
    ("codebuddy", ".codebuddy/projects/-Users-me-cb/usage.jsonl"),
    ("droid", ".factory/sessions/usage.jsonl"),
])
async def test_remote_claude_family_usage_rounds(remote_app, home, agent, rel):
    from datetime import timezone
    from pam.annual_report.parsers import familiar

    first = "2026-11-01T08:00:00Z"
    rows = [
        {"type": "user", "sessionId": "u1", "cwd": "/Users/me/proj", "timestamp": first,
         "message": {"role": "user", "content": "把按钮改成蓝色"}},
        {"type": "assistant", "sessionId": "u1", "cwd": "/Users/me/proj", "timestamp": first,
         "message": {"id": "msg-u1", "role": "assistant", "model": "claude-sonnet-4-5",
                     "content": [{"type": "text", "text": "改好了"}],
                     "usage": {"input_tokens": 12, "cache_read_input_tokens": 900,
                               "cache_creation_input_tokens": 3, "output_tokens": 80}}},
        {"type": "assistant", "sessionId": "u1", "cwd": "/Users/me/proj", "timestamp": first,
         "message": {"id": "msg-u1", "role": "assistant", "model": "claude-sonnet-4-5",
                     "content": [{"type": "text", "text": "改好了并补了测试"}],
                     "usage": {"input_tokens": 12, "cache_read_input_tokens": 900,
                               "cache_creation_input_tokens": 3, "output_tokens": 120}}},
    ]
    jl(home / rel, rows, mtime=NOW - 3600)
    rpc = Rpc(remote_app, background=lambda c: None)
    assert (await client_round(rpc, home))["added"] > 0
    rounds = _node_state(remote_app, agent)["usage_rounds"]
    assert len(rounds) == 1 and rounds[0][3][:4] == [12, 900, 3, 120]
    pushed, = familiar.load_remote_sessions(remote_app.cfg.db_path, year=2026, tz=timezone.utc,
                                           disabled=frozenset(), device_off=frozenset(), local=set())
    assert (pushed.agent, pushed.model, pushed.turns) == (agent, "claude-sonnet-4-5", 1)
    assert pushed.usage.total == 12 + 900 + 3 + 120 and len(pushed.slices) == 1


async def test_remote_codex_usage_rounds_trim_and_no_double(remote_app, home):
    from datetime import timezone
    from pam.annual_report.parsers import familiar

    ts = "2026-11-01T08:00:00.000Z"
    def counts(inp, cached, out):
        return {"input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": 0,
                "output_tokens": out, "reasoning_output_tokens": 0, "total_tokens": inp + out}
    first = {"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "info": {
        "total_token_usage": counts(1000, 200, 100), "last_token_usage": counts(1000, 200, 100)}}}
    second = {"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "info": {
        "total_token_usage": counts(3000, 600, 250), "last_token_usage": counts(2000, 400, 150)}}}
    record = {"timestamp": ts, "type": "token_usage_record", "payload": {
        "model": "gpt-5.6-codex", "usage": counts(0, 0, 0), "thread_token_usage": counts(3000, 600, 250)}}
    assert parse.trim_line("codex", first) == first
    assert parse.trim_line("codex", record) == record
    path = home / ".codex/sessions/2026/11/01/rollout-2026-11-01-usage.jsonl"
    jl(path, [
        {"timestamp": ts, "type": "session_meta", "payload": {"id": "cx-usage", "cwd": "/Users/me/proj"}},
        {"timestamp": ts, "type": "turn_context", "payload": {"cwd": "/Users/me/proj", "model": "gpt-5.6-codex"}},
        {"timestamp": ts, "type": "response_item", "payload": {"type": "message", "role": "user",
                                                              "content": [{"type": "input_text", "text": "修一下"}]}},
        first, second, dict(second),
    ], mtime=NOW - 3600)
    rpc = Rpc(remote_app, background=lambda c: None)
    assert (await client_round(rpc, home))["added"] > 0
    rounds = _node_state(remote_app, "codex")["usage_rounds"]
    assert len(rounds) == 2
    assert sum(r[3][0] for r in rounds) == 2400 and sum(r[3][1] for r in rounds) == 600
    assert sum(r[3][3] for r in rounds) == 250
    pushed, = familiar.load_remote_sessions(remote_app.cfg.db_path, year=2026, tz=timezone.utc,
                                           disabled=frozenset(), device_off=frozenset(), local=set())
    assert pushed.usage.total == 3250 and len(pushed.slices) == 2 and pushed.model == "gpt-5.6-codex"


async def test_remote_dsh_usage_rounds(remote_app, home):
    from datetime import timezone
    from pam.annual_report.parsers import familiar
    from test_agent_ingest import zst_jsonl

    if not (shutil.which("zstd") or shutil.which("zstd.exe")):
        pytest.skip("没有 zstd 命令，造不了 .zstd 样本")
    rows = [
        {"type": "session", "version": 4, "id": "dsh-usage", "createdAt": 1793520000000, "cwd": "/Users/me/proj"},
        {"type": "user/message", "time": 1793520000000, "data": {
            "content": [{"type": "text", "text": "对齐 usage"}], "source": {"kind": "user"}}},
        {"type": "assistant/message", "time": 1793520010000, "data": {
            "message": {"id": "dmsg-1", "role": "assistant", "source": {"kind": "model", "model": "deepseek-v4"},
                        "content": [{"type": "text", "text": "好了"}]},
            "usage": {"inputTokens": 12000, "outputTokens": 800, "totalTokens": 20800, "cacheReadTokens": 8000}}},
        {"type": "assistant/message", "time": 1793520010000, "data": {
            "message": {"id": "dmsg-1", "role": "assistant", "source": {"kind": "model", "model": "deepseek-v4"},
                        "content": [{"type": "text", "text": "好了"}]},
            "usage": {"inputTokens": 12000, "outputTokens": 800, "totalTokens": 20800, "cacheReadTokens": 8000}}},
    ]
    zst_jsonl(home / ".dsh/sessions/--Users-me-proj--/dsh-usage/session.v4.jsonl.zstd", rows, mtime=NOW - 3600)
    rpc = Rpc(remote_app, background=lambda c: None)
    assert (await client_round(rpc, home))["added"] > 0
    rounds = _node_state(remote_app, "dsh")["usage_rounds"]
    assert len(rounds) == 1 and rounds[0][3][:4] == [12000, 8000, 0, 800]
    pushed, = familiar.load_remote_sessions(remote_app.cfg.db_path, year=2026, tz=timezone.utc,
                                           disabled=frozenset(), device_off=frozenset(), local=set())
    assert (pushed.agent, pushed.model, pushed.turns) == ("dsh", "deepseek-v4", 1)
    assert pushed.usage.total == 12000 + 8000 + 800 and len(pushed.slices) == 1


async def test_remote_pi_usage_rounds(remote_app, home):
    from datetime import timezone
    from pam.annual_report.parsers import familiar

    rows = [
        {"type": "session", "id": "pi-usage", "cwd": "/Users/me/pi"},
        {"type": "message", "timestamp": "2026-11-01T08:00:00Z",
         "message": {"role": "user", "content": "问题"}},
        {"type": "message", "timestamp": "2026-11-01T08:00:10Z",
         "message": {"id": "pmsg-1", "role": "assistant", "model": "claude-sonnet-4-5",
                     "content": [{"type": "text", "text": "回答"}],
                     "usage": {"input": 38609, "cacheRead": 35893, "output": 2}}},
    ]
    jl(home / ".pi/agent/sessions/--Users-me-pi--/pi-usage.jsonl", rows, mtime=NOW - 3600)
    rpc = Rpc(remote_app, background=lambda c: None)
    assert (await client_round(rpc, home))["added"] > 0
    rounds = _node_state(remote_app, "pi")["usage_rounds"]
    assert len(rounds) == 1 and rounds[0][3][:4] == [38609, 35893, 0, 2]
    pushed, = familiar.load_remote_sessions(remote_app.cfg.db_path, year=2026, tz=timezone.utc,
                                           disabled=frozenset(), device_off=frozenset(), local=set())
    assert (pushed.agent, pushed.model, pushed.turns) == ("pi", "claude-sonnet-4-5", 1)
    assert pushed.usage.total == 38609 + 35893 + 2 and len(pushed.slices) == 1


async def test_remote_opencode_usage_rounds(remote_app, home):
    from datetime import timezone
    from pam.annual_report.parsers import familiar

    p = home / ".local/share/opencode/opencode.db"
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE session(id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT, title TEXT);"
                    "CREATE TABLE message(id TEXT PRIMARY KEY, session_id TEXT, data TEXT);"
                    "CREATE TABLE part(id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, time_updated INTEGER, data TEXT);")
    c.execute("INSERT INTO session VALUES('ses-u', NULL, '/Users/me/oc', 'OC 用量')")
    c.execute("INSERT INTO message VALUES('m1','ses-u',?)", (json.dumps({
        "role": "user", "time": {"created": 1793520000000}}),))
    c.execute("INSERT INTO message VALUES('m2','ses-u',?)", (json.dumps({
        "role": "assistant", "modelID": "deepseek-v4-pro", "time": {"created": 1793520010000},
        "tokens": {"total": 10854, "input": 8951, "output": 69, "reasoning": 42,
                   "cache": {"write": 0, "read": 1792}}}),))
    c.execute("INSERT INTO part VALUES('p1','m1','ses-u',?,?)", (1793520000000, json.dumps({"type": "text", "text": "问题"})))
    c.execute("INSERT INTO part VALUES('p2','m2','ses-u',?,?)", (1793520010000, json.dumps({"type": "text", "text": "回答"})))
    c.commit()
    c.close()
    rpc = Rpc(remote_app, background=lambda c: None)
    assert (await client_round(rpc, home))["added"] > 0
    state = remote_app.agent_db.one("SELECT state FROM agent_ingest_files WHERE agent='opencode' AND path LIKE '%#%'")
    rounds = json.loads(state["state"])["usage_rounds"]
    assert len(rounds) == 1 and rounds[0][3][:5] == [8951, 1792, 0, 111, 42]
    pushed, = familiar.load_remote_sessions(remote_app.cfg.db_path, year=2026, tz=timezone.utc,
                                           disabled=frozenset(), device_off=frozenset(), local=set())
    assert pushed.usage.total == 10854 and len(pushed.slices) == 1 and pushed.slices[0].model == "deepseek-v4-pro"
