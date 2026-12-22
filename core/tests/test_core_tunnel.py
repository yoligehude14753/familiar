# ops/core_tunnel.py：脚本连 Core 只有「Core 本机回环」或「ssh 隧道走 Core 本机回环」两条路（T-364 起局域网来的 internal 免口令 401）。
# 另扫一遍仓库：以 internal 身份登录的脚本都要经 core_tunnel，不许再直接拿局域网地址登录。
import os
import subprocess
import importlib.util
import json
import re
import socket
import sys
from pathlib import Path

import pytest
import source_tree

from test_gateway import client  # noqa: F401  夹具

ROOT = Path(__file__).resolve().parents[2]
# ops/core_tunnel.py 是局域网联调脚本的公共件，不进开源仓；本文件逐条验它的回环判定与仓库扫查，缺席即整模块跳过。
if not (ROOT / "ops" / "core_tunnel.py").is_file():
    pytest.skip("ops 私有隧道脚本不在开源仓（私有覆盖层注入）", allow_module_level=True)
sys.path.insert(0, str(ROOT / "ops"))
import core_tunnel  # noqa: E402


def _load(rel: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("url,ok", [
    ("http://127.0.0.1:18810", True), ("http://localhost:18810/", True), ("http://[::1]:18810", True), ("http://127.8.0.2", True),
    ("http://192.168.199.118:18810", False), ("http://10.10.11.198:18810", False), ("http://100.87.251.9:18810", False),
    ("https://familiar.example.com", False), ("http://localhost.evil.com", False), ("", False),
])
def test_is_loopback(url, ok):
    assert core_tunnel.is_loopback(url) is ok


def test_without_ssh_only_loopback_is_accepted():
    with core_tunnel.core_url("http://127.0.0.1:18810/") as b:
        assert b == "http://127.0.0.1:18810"
    with pytest.raises(SystemExit) as e, core_tunnel.core_url("http://192.168.199.118:18810"):
        pass
    assert "401" in str(e.value) and "ssh" in str(e.value)


def test_tunnel_forwards_to_remote_loopback():
    cmd = core_tunnel.tunnel_cmd("srv-a", 40001, 18810)
    assert cmd[0] == "ssh" and cmd[-1] == "srv-a" and "127.0.0.1:40001:127.0.0.1:18810" in cmd and "BatchMode=yes" in cmd


def test_tunnel_opens_and_closes(monkeypatch):
    """ssh 换成一个在给定本机端口上监听的子进程：开好才交出地址，退出时子进程被收掉。"""
    procs = []
    real_popen = core_tunnel.subprocess.Popen

    def popen(cmd, **kw):
        procs.append(real_popen(cmd, **kw))
        return procs[-1]

    monkeypatch.setattr(core_tunnel, "tunnel_cmd", lambda ssh, lp, port: [
        sys.executable, "-c", f"import socket,time; s=socket.socket(); s.bind(('127.0.0.1',{lp})); s.listen(); time.sleep(60)"])
    monkeypatch.setattr(core_tunnel.subprocess, "Popen", popen)
    with core_tunnel.core_url("http://192.168.199.118:18810", ssh="srv-a", port=18810) as b:
        assert core_tunnel.is_loopback(b)
        socket.create_connection(("127.0.0.1", int(b.rsplit(":", 1)[1])), 1).close()
    assert procs and procs[0].poll() is not None


def test_tunnel_that_dies_says_so(monkeypatch):
    monkeypatch.setattr(core_tunnel, "tunnel_cmd", lambda ssh, lp, port: [sys.executable, "-c", "raise SystemExit(255)"])
    with pytest.raises(SystemExit) as e, core_tunnel.core_url(ssh="nope", port=18810):
        pass
    assert "nope" in str(e.value) and "255" in str(e.value)


async def test_entry_probe_bootstrap_only_via_ssh(client, monkeypatch, tmp_path):  # noqa: F811
    """只替换 SSH 传输，子进程执行实际客户端，向真实测试网关证明本机身份。"""
    from conftest import TEST_LOCAL_TOKEN

    emp = _load("ops/entry_probe.py", "entry_probe_t364")
    monkeypatch.setattr(emp, "STATE", tmp_path)
    monkeypatch.setattr(emp, "CRED", tmp_path / "public-cred.json")
    monkeypatch.setattr(emp, "LAN", str(client.make_url("")).rstrip("/"))  # 局域网地址就算能连也不用来登录
    monkeypatch.setattr(emp, "SSH", "")
    assert await emp.bootstrap() == 4 and not emp.CRED.exists()

    used = []
    run = subprocess.run

    def local_ssh(cmd, **kwargs):
        assert cmd[0] == "ssh" and cmd[-3:] == ["--", "srv-a", "python3 -I -"]
        used.append(cmd[-2])
        proc = run([sys.executable, "-I", "-"], env={**os.environ, "PAM_HOME": str(tmp_path)}, **kwargs)
        assert TEST_LOCAL_TOKEN not in proc.stdout and "device_secret" not in proc.stdout
        return proc

    monkeypatch.setattr(emp, "SSH", "srv-a")
    monkeypatch.setattr(emp, "PORT", client.port)
    monkeypatch.setattr(emp, "EXPECT", "")
    monkeypatch.setattr(emp.subprocess, "run", local_ssh)
    info = {"role": "serve", "ready": True, "port": client.port, "token": "wrong"}
    (tmp_path / "core.json").write_text(json.dumps(info))
    assert await emp.bootstrap() == 4 and not emp.CRED.exists()
    info["token"] = TEST_LOCAL_TOKEN
    (tmp_path / "core.json").write_text(json.dumps(info))
    assert await emp.bootstrap() == 0
    assert used == ["srv-a", "srv-a"] and emp.CRED.stat().st_mode & 0o777 == 0o600
    cred = json.loads(emp.CRED.read_text(encoding="utf-8"))
    assert cred["node_id"].startswith("entry-monitor-") and cred["access_token"] and cred["refresh_token"]
    assert all(not re.match(r"https?://(127\.|localhost)", u) for u in cred["entries"])


INTERNAL_LOGIN = re.compile(r"""["']internal["']\]?\s*[:=]\s*(True|true)\b""")
TOPS = ("e2e", "ops", "core/scripts", "macos/scripts", "windows", "android/scripts", "scripts", "relay")
SCRIPT_SUFFIX = (".py", ".sh", ".mjs", ".js", ".ts")


def _internal_login_violations(root: Path = ROOT) -> list[str]:
    """仓库里以 internal 身份登录却没经 core_tunnel 的脚本（相对路径）。

    「哪些路径算脚本」交给 core/tests/source_tree.py：入过库的树只扫入库的（工作区里的构建产物不算），
    没有 .git 的树（git archive / rsync 出来的 RC）扫除 .gitignore 命中之外的全部——于是 windows/resources/Core、
    windows/dist、windows/release 这些打包产物不会再把兜底分支刷红（D-ENV-5），而真脚本一个都不少扫。
    """
    bad = []
    for rel in source_tree.source_files(root, TOPS, tracked_only=True):
        p = root / rel
        if p.suffix not in SCRIPT_SUFFIX or not p.is_file():
            continue
        text = p.read_text(errors="ignore")
        if INTERNAL_LOGIN.search(text) and "auth/login" in text and "core_tunnel" not in text:
            bad.append(rel)
    return bad


def test_no_script_logs_in_as_internal_without_core_tunnel():
    """仓库里任何以 internal 身份登录的脚本都要经 core_tunnel（本机回环 / ssh 隧道），不再直接拿局域网地址免口令登录。"""
    bad = _internal_login_violations()
    assert not bad, f"这些脚本以 internal 身份登录却没经 ops/core_tunnel.py：{bad}"


# —— 对照（D-ENV-5）：打包产物不算脚本，真脚本照旧算 ——
INTERNAL_SNIPPET = 'PAM = {"internal": True}\nURL = "http://127.0.0.1:18810/auth/login"\n'  # 以 internal 身份登录、又没经 core_tunnel


def test_build_outputs_in_tree_are_not_scripts(tmp_path):
    """共享 RC 树里做过一次构建（B5：windows 里 npm ci + build_linux.mjs，落 windows/resources/Core 与 windows/dist、
    windows/release）→ 拷贝进去的 core 源码不是这个树的脚本，兜底分支不该红。"""
    source_tree.copy_gitignores(tmp_path, ROOT)
    for rel in ("windows/resources/Core/core/src/pam/cli_setup.py",  # 打包从 core 拷进去的
                "windows/resources/Core/core/scripts/ops_helper.sh",
                "windows/dist/main.js",                                  # 打包产物
                "windows/release/app.js"):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(INTERNAL_SNIPPET, encoding="utf-8")
    assert _internal_login_violations(tmp_path) == []


def test_real_script_logging_in_as_internal_is_still_caught(tmp_path):
    """没放松：同一棵树里真脚本（windows/src 下，不在 .gitignore 里）照旧算命中。"""
    source_tree.copy_gitignores(tmp_path, ROOT)
    for rel in ("windows/src/legacy-login.ts", "windows/resources/Core/core/src/pam/cli_setup.py"):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(INTERNAL_SNIPPET, encoding="utf-8")
    assert _internal_login_violations(tmp_path) == ["windows/src/legacy-login.ts"]
