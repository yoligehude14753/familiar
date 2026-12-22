# 桌面混合执行验证的「本机控制脚本」：在每台被测机器（Mac / daheng / sunny）上各跑一份，只用标准库。
# 干什么：建独立测试数据目录（测试 Familiar 助手 core/tests/support/temp_core.py：假地址 familiar.env、只清自己登记的）、写 config.toml、
#   放配对密钥、起 / 停 node.py（真实 pam serve + 回放模型桩）、把一个会话在这台机器库里的相关表导出成 JSON。
# 用法（都打印一行 JSON）：
#   python ctl.py new  --role local|cloud --node-id N --key HEX --python <core 的 python> --core <core 目录> [--cloud-url U] [--tag T]
#   python ctl.py stop --home H                  # 优雅停（SIGINT / Windows 用 taskkill 不带 /f），不删目录
#   python ctl.py start --home H --python P --core C --port N   # 用同一个目录同一个口再起（模拟 Core 重启）
#   python ctl.py export --home H --out F [--sessions a,b]       # 导出表
#   python ctl.py logs --home H                  # exec.jsonl / llm-calls.jsonl 行数与内容
#   python ctl.py down --home H                  # 记 host_id、停登记过的进程、删目录
# 依赖：Python ≥3.8（sunny 的 py -3 是 3.11），不 import pam。
from __future__ import annotations

import argparse
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "core" / "tests" / "support"))
import temp_core as tc  # noqa: E402

TABLES = ["sessions", "messages", "presentations", "approvals", "grants", "session_log", "session_conflicts", "hybrid_inputs", "hybrid_turns",
          "session_owner", "session_push_receipts", "session_log_ack", "session_local_owner", "pending_remote_calls", "remote_calls", "remote_approvals",
          "remote_approval_links", "todos", "usage", "events"]


def out(obj) -> int:
    print(json.dumps(obj, ensure_ascii=False))
    return 0


def health(port: int, timeout: float = 3) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/health", timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:  # noqa: BLE001
        return None


def spawn(home: Path, python: str, core: str, port: int) -> int:
    env = tc.env_for(home, PAM_AGENT_HOME=str(home))  # 不读这台机器上真实的 agent 会话历史
    env.pop("PYTHONUTF8", None)  # 本脚本自己用 UTF-8 输出；被测 Core 要靠自己（oscompat.utf8_runtime）而不是继承它
    env.pop("PYTHONIOENCODING", None)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONPATH"] = os.pathsep.join([str(Path(core) / "src"), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)  # 跑的一定是这份工作区的代码（共用别的 worktree 的虚拟环境时它的 .pth 指向别处）
    cmd = [python, str(HERE / "node.py"), "--data-dir", str(home), "serve", "--port", str(port)]
    log = open(home / "serve.log", "ab")
    kw: dict = {"cwd": core, "env": env, "stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x01000000  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB（sshd 会话的作业对象会随会话结束杀掉所有子进程）
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(cmd, **kw)
    return p.pid


def wait_ready(port: int, pid: int, secs: float = 90) -> dict:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        h = health(port)
        if h and h.get("ok"):
            return h
        time.sleep(0.5)
    raise SystemExit(f"Core 没起来：端口 {port} pid {pid}（看 serve.log）")


def write_config(home: Path, role: str, node_id: str, port: int, cloud_url: str) -> None:
    lines = ["[modules]", "desk_hybrid = true", "", "[gateway]", 'hosts = ["127.0.0.1"]', f"port = {port}", "relay_auto = false"]
    if role == "local":
        lines += ['role = "hybrid"']
    lines += ["", "[desktop]", f'runtime = "{role}"', f'node_id = "{node_id}"', 'mode = "auto"', f"idle_seconds = {os.environ.get('N07_IDLE_SECONDS', 600)}"]
    if role == "local":
        lines += [f'cloud_urls = ["{cloud_url}"]']
    (home / "config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def cmd_new(a) -> int:
    th = tc.make_home(f"n07-{a.tag or a.role}-", owner_pid=os.getpid(), port=a.port or True)
    home, port = th.path, th.port
    write_config(home, a.role, a.node_id, port, a.cloud_url or "")
    if a.role == "cloud":
        (home / "hybrid-keys").mkdir(exist_ok=True)
        (home / "hybrid-keys" / f"{a.node_id}.key").write_text(a.key, encoding="utf-8")
    else:
        (home / "hybrid.node-key").write_text(a.key, encoding="utf-8")
    env = tc.env_for(home)
    env["PYTHONPATH"] = os.pathsep.join([str(Path(a.core) / "src"), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    r = subprocess.run([a.python, str(HERE / "node.py"), "--data-dir", str(home), "init"], cwd=a.core, env=env, capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise SystemExit(f"pam init 失败：{r.stderr[-400:]}")
    tc.check(home)  # 带真地址的不许起
    pid = spawn(home, a.python, a.core, port)
    tc.register_proc(home, pid, owner=True)
    h = wait_ready(port, pid)
    return out({"home": str(home), "port": port, "pid": pid, "core_id": h.get("core_id"), "role": h.get("role"), "version": h.get("core_version")})


def cmd_stop(a) -> int:
    meta = tc._marker(Path(a.home)) or {}
    rec = tc._reg_read(meta.get("run", "")) or {}
    if os.name == "nt":
        for pr in rec.get("procs", []):
            subprocess.run(["taskkill", "/PID", str(pr["pid"]), "/T"], capture_output=True)  # 不带 /F：先请它自己退
        time.sleep(3)
        for pr in rec.get("procs", []):
            subprocess.run(["taskkill", "/PID", str(pr["pid"]), "/T", "/F"], capture_output=True)
        return out({"stopped": [p["pid"] for p in rec.get("procs", [])]})
    killed = []
    for pr in rec.get("procs", []):
        pid = pr["pid"]
        if not pr.get("start") or tc.start_id(pid) != pr["start"]:
            continue
        os.kill(pid, signal.SIGINT)
        end = time.monotonic() + 40
        while time.monotonic() < end and tc.start_id(pid) == pr["start"]:
            time.sleep(0.3)
        if tc.start_id(pid) == pr["start"]:
            os.kill(pid, signal.SIGKILL)
        killed.append(pid)
    return out({"stopped": killed})


def cmd_start(a) -> int:
    home = Path(a.home)
    pid = spawn(home, a.python, a.core, a.port)
    tc.register_proc(home, pid, owner=True)
    wait_ready(a.port, pid)
    return out({"pid": pid})


def cmd_export(a) -> int:
    home = Path(a.home)
    sids = [s for s in (a.sessions or "").split(",") if s]
    db = sqlite3.connect(f"file:{home / 'pam.db'}?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    res: dict = {}
    for t in TABLES:
        cols = [r[1] for r in db.execute(f'PRAGMA table_info("{t}")')]
        if not cols:
            continue
        col = next((c for c in ("session_id", "parent_session_id") if c in cols), None)
        sql, args = f'SELECT * FROM "{t}"', []
        if t == "events":
            sql = 'SELECT * FROM "events" ORDER BY rowid DESC LIMIT 400'
        elif sids and col:
            sql += f' WHERE "{col}" IN ({",".join("?" * len(sids))})'
            args = sids
        res[t] = [{k: (v if not isinstance(v, bytes) else v.hex()) for k, v in dict(r).items()} for r in db.execute(sql, args)]
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    return out({"out": a.out, "rows": {k: len(v) for k, v in res.items() if v}})


def _ro(home: Path):
    db = sqlite3.connect(f"file:{home / 'pam.db'}?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def cmd_sql(a) -> int:
    db = _ro(Path(a.home))
    return out([{k: (v if not isinstance(v, bytes) else v.hex()) for k, v in dict(r).items()} for r in db.execute(a.sql)])


def cmd_search(a) -> int:
    """在整个数据目录里找一个词：每张表每个文本列的命中行数 + 各数据文件里的原始字节命中次数（含 WAL / 空闲页里的残留）。"""
    home = Path(a.home)
    db = _ro(home)
    hits: dict = {}
    for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        for col in [r[1] for r in db.execute(f'PRAGMA table_info("{t}")')]:
            try:
                n = db.execute(f'SELECT COUNT(*) FROM "{t}" WHERE CAST("{col}" AS TEXT) LIKE ?', (f"%{a.term}%",)).fetchone()[0]
            except sqlite3.Error:
                continue
            if n:
                hits[f"{t}.{col}"] = n
    raw: dict = {}
    needle = a.term.encode()
    for f in home.glob("pam.db*"):
        raw[f.name] = f.read_bytes().count(needle)
    return out({"tables": hits, "raw": raw})


def _dedupe(lines):
    out, last = [], None
    for x in lines:
        k = x[24:] if x[:2] == "20" else x
        if k != last:
            out.append(x)
        last = k
    return out


def cmd_logs(a) -> int:
    home = Path(a.home)
    res = {}
    for name in ("exec.jsonl", "llm-calls.jsonl"):
        f = home / name
        res[name] = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] if f.exists() else []
    f = home / "serve.log"  # 进程的标准输出 / 错误：Core 自己的日志（推送失败、异常栈）在这里
    res["serve.log"] = _dedupe(f.read_text(encoding="utf-8", errors="replace").splitlines())[-800:] if f.exists() else []
    return out(res)


def cmd_down(a) -> int:
    row = tc.cleanup(Path(a.home), python=a.python)
    return out({"removed": a.home, "host_id": (row or {}).get("host_id")})


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new")
    n.add_argument("--role", choices=("local", "cloud"), required=True)
    n.add_argument("--node-id", required=True)
    n.add_argument("--key", required=True)
    n.add_argument("--python", required=True)
    n.add_argument("--core", required=True)
    n.add_argument("--cloud-url", default="")
    n.add_argument("--tag", default="")
    n.add_argument("--port", type=int, default=0)
    s = sub.add_parser("stop")
    s.add_argument("--home", required=True)
    st = sub.add_parser("start")
    st.add_argument("--home", required=True)
    st.add_argument("--python", required=True)
    st.add_argument("--core", required=True)
    st.add_argument("--port", type=int, required=True)
    e = sub.add_parser("export")
    e.add_argument("--home", required=True)
    e.add_argument("--out", required=True)
    e.add_argument("--sessions", default="")
    q = sub.add_parser("sql")
    q.add_argument("--home", required=True)
    q.add_argument("--sql", required=True)
    se = sub.add_parser("search")
    se.add_argument("--home", required=True)
    se.add_argument("--term", required=True)
    lg = sub.add_parser("logs")
    lg.add_argument("--home", required=True)
    d = sub.add_parser("down")
    d.add_argument("--home", required=True)
    d.add_argument("--python", default=None)
    a = ap.parse_args()
    return {"new": cmd_new, "stop": cmd_stop, "start": cmd_start, "export": cmd_export, "logs": cmd_logs, "sql": cmd_sql, "search": cmd_search, "down": cmd_down}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
