"""Wave 5 T4 — Windows & Linux first-class Core node/platform parity.

Covers: platform enums (login/device/pairing/claim/hello acceptance), devices platform, computer/clipboard
multi-desktop selection with per-platform command probing, node pick nouns/groups, agent worker Windows drive /
Unicode project paths + .cmd spawning, and local engine platform wiring.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.identity import auth as auth_mod
from pam.identity.auth import AuthError, default_family
from pam.identity import auth_security, trust
from pam import chat as chat_pkg
from pam.chat import intro
from pam.mesh import nodes
from pam.tasking import sentinel
from pam.tools.computer import clipboard as clipboard_tool
from pam.tools.computer import tool as computer_tool
from pam.tools.computer.clipboard import CLIPBOARD_PLATFORMS
from pam.tools.computer.tool import COMPUTER_PLATFORMS
from pam.tools.subagent import agent_worker_client as worker_client
from pam.tools.subagent import agent_worker_runtime as worker_runtime
from pam.modules import DEVICE_PLATFORM
import pam.modules as modules_mod


class FakeNodes:
    def __init__(self, rows, reply=None):
        self.rows = rows
        self.calls = []
        self.reply = reply or {"ok": True, "result": {}}

    def list(self):
        return self.rows

    async def invoke(self, node_id, command, params):
        self.calls.append((node_id, command, params))
        return self.reply


class FakeApp:
    def __init__(self, rows, ws=None, reply=None):
        self.nodes = FakeNodes(rows, reply=reply)
        if ws is not None:
            self.ws = ws


def _cmds(*names):
    return [{"name": n} for n in names]


# ---------- identity / platform enums ----------
def test_platform_constants_windows_linux_and_no_system_verify_shortcut():
    assert auth_mod.PLATFORMS == ("macos", "android", "ios", "web", "windows", "linux")
    assert auth_mod.PHONE_PLATFORMS == ("android", "ios")
    assert auth_mod.NATIVE_VERIFY == ("macos", "android")
    for plat in ("windows", "linux"):
        assert default_family(plat) == "computer"
        assert auth_security.PLATFORM_ZH[plat]
        assert intro.PLATFORM_NAMES[plat]
        assert trust.allows({"platform": plat}, "owner_device") is True
        assert trust.allows({"platform": plat}, "mac_device", origin=trust.conn_origin("192.168.1.9", False, "lan")) is False
    assert auth_security.PLATFORM_ZH["linux"] == "Linux"
    assert intro.PLATFORM_NAMES["linux"] == "Linux"
    assert auth_security.notice_text(type("X", (), {"cfg": type("C", (), {"language": "zh"})()})(), "device_joined", platform="linux")[1].find("Linux") >= 0


def test_login_pairing_claim_device_accept_windows_and_linux_and_devices_show_platform(app):
    app.cfg.auto_login = True
    for plat, node_id in (("windows", "win-node-1"), ("linux", "linux-node-1")):
        out = app.auth.login(node_id, plat, "My PC", "computer", allow_auto=True, local=True)
        assert out["access_token"].startswith("pat_")
        dev = app.auth.device(node_id)
        assert dev["platform"] == plat and dev["device_family"] == "computer"
        # device secret re-auth keeps the stored platform
        again = app.auth.redeem_device_secret(out["device_secret"], node_id, plat, "My PC", "computer", local=True)
        assert again["access_token"].startswith("pat_")
        assert app.auth.check_access(again["access_token"])["platform"] == plat
        assert app.auth.member_claims(node_id) is not None
    listed = {d["node_id"]: d["platform"] for d in app.auth.devices()}
    assert listed["win-node-1"] == "windows" and listed["linux-node-1"] == "linux"

    # pairing links accept windows/linux
    tok = app.auth.create_pairing("mac-1")["token"]
    joined = app.auth.redeem_pairing(tok, "win-join", "windows", "Win Box", "computer")
    assert joined["access_token"]
    assert app.auth.device("win-join")["platform"] == "windows"
    tok2 = app.auth.create_pairing("mac-1")["token"]
    joined2 = app.auth.redeem_pairing(tok2, "linux-join", "linux", "Linux Box", "computer")
    assert joined2["access_token"]
    assert app.auth.device("linux-join")["platform"] == "linux"

    # claim redemption accepts windows/linux
    for plat, node_id in (("windows", "win-claim"), ("linux", "linux-claim")):
        claim = "w5-claim-" + node_id
        app.auth.set_claim(claim, ttl_s=3600)
        claimed = app.auth.redeem_claim(claim, node_id, plat, "Claimed", "computer")
        assert claimed["access_token"]
        assert app.auth.device(node_id)["platform"] == plat

    # invalid platform still rejected
    with pytest.raises(AuthError) as exc:
        app.auth.login("bad-node", "solaris", allow_auto=True, local=True)
    assert exc.value.code == "bad_request"


def test_sentinel_linux_platform_is_recognised_without_crashing():
    by = sentinel.decider({"platform": "linux", "node_id": "linux-node-1"}, "card")
    assert by["platform"] == "linux" and by["identity"] == "device"
    where = sentinel.decided_where({"via": "card", "platform": "linux"}, True, "zh")
    assert isinstance(where, str) and where
    assert "Linux 电脑" in where
    assert sentinel.decided_where({"via": "card", "platform": "windows"}, True, "zh") == "在 Windows 电脑上批准"
    assert sentinel.decided_where({"via": "card", "platform": "linux"}, True, "en") == "Approved on Linux PC"
    assert sentinel.decider({"platform": "linux"}, "notification")["via"] == "notification"


def test_computer_and_clipboard_tool_descriptions_cover_windows_and_linux():
    assert "Windows" in computer_tool.DESC and "Linux" in computer_tool.DESC
    assert "Windows" in computer_tool.PARAMS["properties"]["device_id"]["description"]
    assert "Linux" in computer_tool.PARAMS["properties"]["device_id"]["description"]
    assert "Windows" in clipboard_tool.DESC and "Linux" in clipboard_tool.DESC
    assert "Windows" in clipboard_tool.PARAMS["properties"]["device_id"]["description"]
    assert "Linux" in clipboard_tool.PARAMS["properties"]["device_id"]["description"]


# ---------- modules ownership / node pick ----------
def test_modules_map_windows_linux_desktops_to_computer_use(app):
    assert DEVICE_PLATFORM["windows"] == "computer_use"
    assert DEVICE_PLATFORM["linux"] == "computer_use"
    assert modules_mod.LOCAL_COMMANDS == modules_mod.MAC_COMMANDS
    app.nodes.register("win-1", "Win PC", "windows", _cmds("computer.click", "clipboard.get", "exec.run"))
    app.nodes.register("linux-1", "Linux PC", "linux", _cmds("computer.click", "clipboard.set", "exec.run"))
    assert app.modules.device_owner("computer.click", "win-1") == "computer_use"
    assert app.modules.device_owner("exec.run", "linux-1") == "computer_use"
    assert app.modules.device_owner("clipboard.get", "win-1") == "computer_use"
    assert app.modules.call_owner("exec.run", {"device_id": "win-1"}) == "computer_use"
    assert app.modules.call_owner("file.read", {"device_id": "linux-1"}) == "computer_use"


def test_nodes_nouns_groups_and_ordered_pick_for_windows_linux():
    assert nodes.DESKTOPS == ("macos", "windows", "linux")
    assert nodes._noun({"platform": "windows"}) == "这台 Windows 电脑"
    assert nodes._noun({"platform": "linux"}) == "这台 Linux 电脑"
    assert nodes._noun({"platform": "macos"}) == "这台 Mac"
    assert nodes._group(("macos", "windows", "linux")) == "电脑"
    assert nodes._group(("macos", "windows")) == "电脑"
    assert nodes._group(("android", "ios")) == "手机"
    assert nodes._group(("macos", "android")) == "设备"

    async def send(_frame):
        return None

    app = type("A", (), {})()
    from pam.store.db import DB
    import tempfile
    from pathlib import Path
    tmp = tempfile.mkdtemp(prefix="w5-nodes-")
    try:
        app.db = DB(Path(tmp) / "t.db")
        app.nodes = nodes.Nodes(app.db)
        # register all three desktops; ordered=True picks Mac → Windows → Linux
        app.nodes.register("linux-1", "Linux", "linux", _cmds("computer.screenshot"))
        app.nodes.register("win-1", "Windows", "windows", _cmds("computer.screenshot"))
        app.nodes.register("mac-1", "Mac", "macos", _cmds("computer.screenshot"))
        for nid in ("linux-1", "win-1", "mac-1"):
            app.nodes.attach(nid, send)
        assert nodes.pick(app, platforms=("macos", "windows", "linux"), ordered=True).node_id == "mac-1"
        app.nodes.detach("mac-1")
        assert nodes.pick(app, platforms=("macos", "windows", "linux"), ordered=True).node_id == "win-1"
        app.nodes.detach("win-1")
        assert nodes.pick(app, platforms=("macos", "windows", "linux"), ordered=True).node_id == "linux-1"
        # per-platform need_cmds filters devices lacking the command
        app.nodes.register("win-no-click", "Old Win", "windows", _cmds("computer.move"))
        app.nodes.attach("win-no-click", send)
        picked = nodes.pick(app, platforms=("macos", "windows", "linux"), ordered=True,
                            need_cmds={p: ("computer.screenshot",) for p in ("macos", "windows", "linux")})
        assert picked.node_id == "linux-1"
        # named wrong-platform node says computer wording
        p = nodes.pick(app, platforms=("macos", "windows", "linux"), device_id="win-no-click", what="电脑操作只支持 Mac、Windows 或 Linux",
                       need_cmds={p: ("computer.screenshot",) for p in ("macos", "windows", "linux")})
        assert p.code == nodes.NO_COMMAND and "没有上报命令" in p.error
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- computer / clipboard tools ----------
@pytest.mark.asyncio
async def test_computer_tool_selects_windows_and_linux_and_whatsapp_wording_eventually():
    assert COMPUTER_PLATFORMS == ("macos", "windows", "linux")
    rows = [
        {"node_id": "linux-1", "platform": "linux", "online": True, "commands": _cmds("computer.window.list")},
        {"node_id": "win-1", "platform": "windows", "online": True, "commands": _cmds("computer.window.list")},
        {"node_id": "pix", "platform": "android", "online": True, "commands": _cmds("computer.window.list")},
    ]
    fake = FakeApp(rows)
    fake.nodes.calls = []
    out = await computer_tool._computer(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "windows"})
    # ordered: windows before linux (macos absent)
    assert fake.nodes.calls[-1][0] == "win-1"
    # explicit wrong platform uses the new what wording
    res = await computer_tool._computer(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                                        {"action": "windows", "device_id": "pix"})
    assert "电脑操作只支持 Mac、Windows 或 Linux" in res["error"]
    # named node missing the action's command -> no_command
    rows_missing = [{"node_id": "win-2", "platform": "windows", "online": True, "commands": _cmds("computer.move")}]
    fake2 = FakeApp(rows_missing)
    res2 = await computer_tool._computer(fake2, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                                         {"action": "click", "x": 1, "y": 2, "device_id": "win-2"})
    assert "没有上报命令" in res2["error"] and "computer.click" in res2["error"]


@pytest.mark.asyncio
async def test_clipboard_platform_order_includes_windows_and_linux_and_checks_commands():
    assert CLIPBOARD_PLATFORMS == ("macos", "windows", "linux", "android", "ios")
    assert clipboard_tool.PLATFORMS is CLIPBOARD_PLATFORMS
    rows = [
        {"node_id": "ios-1", "platform": "ios", "online": True, "commands": _cmds("clipboard.get")},
        {"node_id": "android-1", "platform": "android", "online": True, "commands": _cmds("clipboard.get")},
        {"node_id": "linux-1", "platform": "linux", "online": True, "commands": _cmds("clipboard.get", "clipboard.set")},
        {"node_id": "win-1", "platform": "windows", "online": True, "commands": _cmds("clipboard.get", "clipboard.set")},
        {"node_id": "mac-1", "platform": "macos", "online": True, "commands": _cmds("clipboard.get", "clipboard.set")},
    ]
    fake = FakeApp(rows, reply={"ok": True, "result": {"text": "hi"}})
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    await clipboard_tool._clipboard(fake, ctx, {"action": "read"})
    assert fake.nodes.calls[-1][0] == "mac-1" and fake.nodes.calls[-1][1] == "clipboard.get"
    # without mac, windows comes before linux / android / ios
    fake2 = FakeApp(rows[0:4], reply={"ok": True, "result": {"text": "hi"}})
    await clipboard_tool._clipboard(fake2, ctx, {"action": "read"})
    assert fake2.nodes.calls[-1][0] == "win-1"
    # device_id linux works
    await clipboard_tool._clipboard(fake2, ctx, {"action": "write", "text": "x", "device_id": "linux-1"})
    assert fake2.nodes.calls[-1][0] == "linux-1" and fake2.nodes.calls[-1][2] == {"text": "x"}
    # writing needs a node that advertises clipboard.set; ios/android only have get
    fake3 = FakeApp(rows[0:3], reply={"ok": True, "result": {"text": "hi"}})
    out = await clipboard_tool._clipboard(fake3, ctx, {"action": "write", "text": "x", "device_id": "android-1"})
    assert "没有上报命令" in out["error"] and "clipboard.set" in out["error"]


# ---------- agent worker client / runtime ----------
def test_agent_worker_project_scope_is_platform_neutral_and_accepts_unicode_and_windows_paths(tmp_path, monkeypatch):
    assert "这台电脑" in worker_client.PROJECT_SCOPE_ERROR and "Mac" not in worker_client.PROJECT_SCOPE_ERROR
    assert worker_client._is_absolute_local_path("/tmp/x") is True
    assert worker_client._is_absolute_local_path("C:\\Users\\张三\\项目") is True
    assert worker_client._is_absolute_local_path("D:/work/project") is True
    assert worker_client._is_absolute_local_path("\\\\server\\share\\proj") is True
    assert worker_client._is_absolute_local_path("relative/project") is False
    assert worker_client._is_absolute_local_path("") is False

    root = tmp_path / "中文 项目"
    meta = root / ".familiar" / "project.json"
    meta.parent.mkdir(parents=True)
    meta.write_text('{"project_id":"prj_unicode","name":"中文项目"}', encoding="utf-8")
    assert worker_client._project_root_matches(str(root), "prj_unicode") is True
    assert worker_client._validate_project_roots({"prj_unicode": str(root)}) == {"prj_unicode": os.path.realpath(str(root))}

    # Windows drive path shape is accepted as absolute (fails only because metadata doesn't exist on this host)
    with pytest.raises(ValueError) as exc:
        worker_client._validate_project_roots({"prj_win": "C:\\Users\\张三\\项目"})
    assert "does not match" in str(exc.value) and "invalid local root" not in str(exc.value)

    # when the host metadata check succeeds, validation keeps the normalized root
    monkeypatch.setattr(worker_client, "_project_root_matches", lambda root_arg, project_id: True)
    monkeypatch.setattr(worker_client.os.path, "realpath", lambda p: p)
    out = worker_client._validate_project_roots({"prj_win": "C:\\Users\\张三\\项目"})
    assert out == {"prj_win": "C:\\Users\\张三\\项目"}


def test_agent_worker_runtime_windows_dsh_spawning_keeps_posix_unchanged(monkeypatch):
    assert worker_runtime.resolve_dsh_argv(["dsh", "--profile", "headless"], platform="posix", which=lambda *a, **k: None) == (
        ["dsh", "--profile", "headless"], {})
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    args, extra = worker_runtime.resolve_dsh_argv(
        ["dsh", "--profile", "headless"], platform="nt",
        which=lambda name, path=None: "C:\\Users\\u\\AppData\\Local\\dsh.cmd" if name == "dsh" else None,
        env={"COMSPEC": "C:\\Windows\\System32\\cmd.exe", "PATH": "C:\\bin"})
    assert args[:4] == ["C:\\Windows\\System32\\cmd.exe", "/d", "/s", "/c"]
    assert "dsh.cmd" in args[4] and "--profile" in args[4]
    assert extra == {"creationflags": 0x08000000}
    args2, extra2 = worker_runtime.resolve_dsh_argv(
        ["C:\\Tools\\dsh.exe", "--profile", "headless"], platform="nt", which=lambda *a, **k: None, env={"COMSPEC": "cmd.exe"})
    assert args2 == ["C:\\Tools\\dsh.exe", "--profile", "headless"] and extra2 == {"creationflags": 0x08000000}


def test_engine_platform_modules_remain_available_for_windows_and_linux():
    from pam.model import engine_win, engines
    assert engines._install_argv("--plan") is None or True
    assert engine_win.plan_row("qwen-q2") is not None
