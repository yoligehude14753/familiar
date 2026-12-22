# 碰凭证文件的拒绝（T-007，原则 27、DEC-148）：读文件、跑命令、摄取共用 credpaths 一份名单；Mac 上的命令进 sandbox-exec，凭证路径读写都拒。
# 运行：cd core && uv run pytest tests/test_credpaths.py -q
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pam.guard import credpaths
from pam.runtime import procs
from pam.store.db import new_id
from pam.ingest.parsers import files as ingest_files
from pam.base.tool_api import ToolContext

SWIFT = Path(__file__).resolve().parents[2] / "macos/Sources/PamMac/IngestDeny.swift"


def _swift_list(name: str) -> list[str]:
    src = SWIFT.read_text()
    m = re.search(rf"static let {name}(?:: [^=]+)? = \[(.*?)\]\n", src, re.S)
    assert m, name
    return re.findall(r'"([^"]*)"', m.group(1))


def test_same_list_as_mac():
    """Core 和 Mac 端（IngestDeny.swift）是同一份名单：改一边要改另一边。"""
    assert list(credpaths.HOME_DIRS) == _swift_list("credentialDirs")
    assert list(credpaths.PM_MARKS) == _swift_list("passwordManagerMarks")
    assert set(credpaths.CRED_FILES) == set(_swift_list("credentialFiles"))
    src = SWIFT.read_text()
    for n in credpaths.SECRET_NAMES | set(credpaths.SECRET_PREFIXES) | credpaths.SECRET_EXTS:
        assert f'"{n}"' in src, n


def test_denied_paths(tmp_path):
    h = tmp_path / "home"
    for p in [".ssh/id_rsa", ".aws/credentials", ".gnupg", ".config/gh/hosts.yml", "Library/Keychains/login.keychain-db",
              "Library/Application Support/Google/Chrome/Default/Cookies", "proj/.env", "proj/.env.local", "proj/server.pem",
              "Library/Group Containers/2BUA8C4S2C.com.1password/x.sqlite", ".netrc"]:
        assert credpaths.denied(h / p, h), p
    for p in ["proj/readme.md", "Documents/报告.docx", "proj/environment.py"]:
        assert not credpaths.denied(h / p, h), p
    assert credpaths.denied("/Users/someone/.ssh/config", h)  # Mac 节点上的绝对路径：按路径里的家目录算
    small, deck = tmp_path / "a.key", tmp_path / "talk.key"
    small.write_text("-----BEGIN PRIVATE KEY-----")
    deck.mkdir()
    assert credpaths.denied(small, h) and not credpaths.denied(deck, h)  # Keynote 文稿也是 .key
    tok = tmp_path / "provider"
    assert credpaths.denied(tok, h, extra=[tok]) and credpaths.denied(tmp_path / "blk" / "x.txt", h, extra=[tmp_path / "blk"])


def test_command_hit(tmp_path):
    h = tmp_path / "home"
    (h / ".ssh").mkdir(parents=True)
    (h / ".ssh" / "id_ed25519").write_text("k")
    hit = lambda c, cwd=None: credpaths.command_hit(c, cwd, home=h)  # noqa: E731
    for c in ["cat ~/.ssh/id_ed25519", "tar czf /tmp/x.tgz $HOME/.aws", "cp ${HOME}/.netrc .", "cat .env", "grep -r token ~/.config/gh",
              "cat ~/.ss*/id_*", "security find-generic-password -s github -w", "python x.py --cfg=~/.aws/config",
              'cat "$HOME/Library/Application Support/Google/Chrome/Default/Login Data"']:
        assert hit(c, h / "proj"), c
    for c in ["ls -la", "cat readme.md && python build.py", "echo $HOME", "git status", "curl https://example.com/install.sh"]:
        assert hit(c, h / "proj") is None, c
    assert credpaths.command_hit("cat ~/.ssh/id_rsa", "/w", home=h, homes=["/w"])  # Core 上命令的 HOME 是工作区，真家目录也算


async def test_exec_refuses_credentials(app):
    """Core 跑命令：碰凭证的整条拒绝，不进 shell；这台 Core 的 provider token 文件也算。"""
    tok = app.cfg.data_dir / "provider.token"
    tok.write_text("sk-test-123456")
    for c in ["cat ~/.ssh/id_rsa", "cat .env", f"cat {tok}", "security dump-keychain"]:
        r = await app.procs.run("t", c)
        assert "凭证或密码文件" in r["error"] and r["exit_code"] is None, c
    r = await app.procs.run("t", "printf ok")
    assert r.get("output") == "ok", r


async def test_file_tool_refuses_credentials(app):
    ctx = ToolContext(session_id="main", origin="chat", turn_id="t1", allow=ALLOW_ALL)
    app.ws.write("proj/.env", "API_KEY=abc\n")
    app.ws.write("proj/notes.md", "hi\n")
    for path in ["proj/.env", "proj/id_rsa"]:
        out = await app.tool_executor.exec_tool(new_id("call"), "file", {"action": "read", "path": path}, ctx, "m")
        assert "凭证或密码文件" in json.loads(out["content"])["error"], path
    out = await app.tool_executor.exec_tool(new_id("call"), "file", {"action": "write", "path": "proj/.env", "content": "X=1"}, ctx, "m")
    assert "凭证或密码文件" in json.loads(out["content"])["error"]
    out = await app.tool_executor.exec_tool(new_id("call"), "file", {"action": "read", "path": "proj/notes.md"}, ctx, "m")
    assert "hi" in json.loads(out["content"])["content"]


def test_ingest_uses_same_list(tmp_path):
    for p in [".aws/credentials", "x/.env.prod", "Chrome/Cookies", "x/server.pem"]:
        assert ingest_files.denied(Path.home() / p), p
    assert not ingest_files.denied(tmp_path / "a.md")


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("sandbox-exec"), reason="只有 macOS 有 sandbox-exec")
def test_darwin_sandbox_blocks_credentials_and_blocked_folders(tmp_path):
    """Mac 上跑命令的沙箱：变量拼出来的凭证路径（命令原文认不出）也读不到；被屏蔽的文件夹读写都拒；只写工作区和临时目录。"""
    home = Path(subprocess.run(["realpath", str(tmp_path)], capture_output=True, text=True).stdout.strip())
    ws, blk = home / "ws", home / "Private"
    for d in (home / ".ssh", ws, blk, home / "other"):
        d.mkdir()
    (home / ".ssh" / "id_rsa").write_text("KEY")
    (blk / "a.txt").write_text("BLK")
    (ws / ".env").write_text("ENV")
    (ws / "ok.txt").write_text("OPEN")
    prof = procs.darwin_profile(ws, [str(blk)], home=home)

    def run(cmd: str) -> str:
        return subprocess.run(["sandbox-exec", "-p", prof, "/bin/sh", "-c", cmd], capture_output=True, text=True).stdout

    s = f"{home}/.s"
    assert "KEY" not in run(f'cat {s}"sh"/id_rsa')
    assert "BLK" not in run(f'cat {home}/Pri"vate"/a.txt')
    assert "ENV" not in run(f"cat {ws}/.e'nv'")
    assert "OPEN" in run(f"cat {ws}/ok.txt")
    assert "W" in run(f"echo W > {ws}/w.txt && cat {ws}/w.txt")
    out = Path.home() / f".pam-sbx-test-{new_id('x')}"  # 工作区和临时目录外不能写（tmp_path 本身在临时目录里，换家目录下试）
    try:
        run(f"echo X > {out}")
        assert not out.exists()
    finally:
        out.unlink(missing_ok=True)


def test_blocked_folders_file(app):
    """Mac App 把屏蔽清单写进 Core 数据目录 blocked_folders.json，跑命令前的检查和沙箱都用它。"""
    assert credpaths.blocked_folders(app) == []
    (app.cfg.data_dir / "blocked_folders.json").write_text(json.dumps(["/Users/me/Private", "relative/ignored"]))
    assert credpaths.blocked_folders(app) == ["/Users/me/Private"]
    assert credpaths.command_hit("ls /Users/me/Private/x", None, extra=credpaths.blocked_folders(app))


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("sandbox-exec"), reason="只有 macOS 有 sandbox-exec")
def test_nested_sandbox_skips_inner_apply_only_when_outer_confines(tmp_path):
    """macOS 26 真机复现过的根因：进程已经在任意外层沙箱里时，内层 sandbox-exec 直接报
    `sandbox-exec: sandbox_apply: Operation not permitted`（rc=71），命令一行都没跑。
    修法两条都不许降级：外层已经堵住凭证读和工作区外写 → 跳过第二次 apply（强度不变）；
    外层没堵住 → darwin_argv 抛错拒绝执行，绝不裸跑。"""
    home = Path(tmp_path).resolve()
    ws = home / "ws"
    ws.mkdir()
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_rsa").write_text("KEY")
    # 1) 外层 = 等价强度的沙箱（同一份 profile）→ 承认外层，跳过内层
    prof = procs.darwin_profile(ws, [], home=home)
    def nested_in(outer: str, code: str) -> subprocess.CompletedProcess:
        return subprocess.run([shutil.which("sandbox-exec"), "-p", outer, sys.executable, "-c", code],
                              capture_output=True, text=True)

    code = ("from pam.guard import credpaths; import pathlib;"
            f"print(credpaths.outer_confines({str(ws)!r}, [], home={str(home)!r}))")
    ok, why = nested_in(prof, code).stdout.strip().splitlines()[-1], ""
    assert ok.startswith("(True"), f"等价外层应被认作已隔离：{ok}"
    # 2) 外层是弱沙箱（allow default）→ 认作没有隔离
    weak = nested_in("(version 1)(allow default)", code).stdout.strip().splitlines()[-1]
    assert weak.startswith("(False"), f"弱外层不该被当成隔离：{weak}"
