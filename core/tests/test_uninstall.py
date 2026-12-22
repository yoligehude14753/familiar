# 「从服务器上卸载 Familiar」（T-327，DEC-100，pam.uninstall）：要端上确认、只给 owner 设备；解除中继认领（假中继 scripts/fake_relay_register.py）、
# 按 Core 怎么跑的停服务、删数据目录；家目录、根目录、旧 ~/.pam 不删。清理进程用真脚本跑一遍「普通进程」那一路（结束一个替身进程、删临时数据目录）。
# launchd 那一路的 label 不写死：随包 BUILD_INFO.json 的 launchd_label + data/pre_rename_identity.json 的旧 label 都是接受集合，
# 命中旧 label 时清理计划要把旧服务一起 bootout（升级上来的机器旧服务还占着端口）。用例用临时 core_dir 造随包身份，不读仓库里的文件。
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.base import respath
from pam.datalife import self_identity, uninstall, uninstall_exec
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

spec = importlib.util.spec_from_file_location("fake_relay", Path(__file__).resolve().parents[1] / "scripts" / "fake_relay_register.py")
fake = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fake)

OWNER = SimpleNamespace(who={"platform": "web", "node_id": "web-1"}, platform="web")


def rpc(app):
    if not hasattr(app, "_test_rpc"):
        app._test_rpc = Rpc(app, background=lambda c: None)
    return app._test_rpc


async def test_needs_confirm_and_owner(app, monkeypatch):
    monkeypatch.setattr(uninstall, "spawn_cleanup", lambda plan: pytest.fail("没确认不能动"))
    with pytest.raises(RpcError) as e:
        await rpc(app).call("machine.uninstall", {}, OWNER)
    assert e.value.code == "bad_request"
    guest = SimpleNamespace(who={"platform": "web", "node_id": "drv-chat"}, platform="web")
    with pytest.raises(RpcError) as e:
        await rpc(app).call("machine.uninstall", {"confirm": "uninstall"}, guest)
    assert e.value.code == "forbidden"


async def test_needs_typed_server_name(app, monkeypatch):
    # 同重置：照着输入服务器名称（区分大小写）才算确认；名称由 machine.uninstall_info 给
    monkeypatch.setattr(uninstall, "machine_name", lambda: "my-box")
    called = []

    async def fake_uninstall(a, spawn=None):
        called.append(a)
        return {"ok": True, "relay": "none"}

    monkeypatch.setattr(uninstall, "uninstall", fake_uninstall)
    assert await rpc(app).call("machine.uninstall_info", {}, OWNER) == {"name": "my-box"}
    for wrong in ({}, {"confirm_name": ""}, {"confirm_name": "My-Box"}, {"confirm_name": "my-box "}):
        with pytest.raises(RpcError) as e:
            await rpc(app).call("machine.uninstall", {"confirm": "uninstall", **wrong}, OWNER)
        assert e.value.code == "confirm_mismatch"
    assert not called
    out = await rpc(app).call("machine.uninstall", {"confirm": "uninstall", "confirm_name": "my-box"}, OWNER)
    assert out["ok"] and called


def test_machine_name_is_short_hostname(monkeypatch):
    import socket
    monkeypatch.setattr(socket, "gethostname", lambda: "box-1.example.com")
    assert uninstall.machine_name() == "box-1"
    monkeypatch.setattr(socket, "gethostname", lambda: "")
    assert uninstall.machine_name() == "Familiar"


async def test_releases_relay_claim_and_spawns_cleanup(app, monkeypatch, tmp_path):
    c = TestClient(TestServer(fake.make_app("J-first001")))
    await c.start_server()
    try:
        hid = app.keys.host_id
        r = await c.post("/register", params={"code": "J-first001"}, json={"host_id": hid})
        tok = (await r.json())["relay_token"]
        tf = tmp_path / "relay.token"
        tf.write_text(tok)
        app.cfg.relay_url = str(c.make_url("")).rstrip("/")
        app.cfg.relay_token_file = str(tf)
        plans = []
        monkeypatch.setattr(uninstall, "spawn_cleanup", plans.append)
        out = await uninstall.uninstall(app, spawn=plans.append)
        assert out["ok"] and out["relay"] == "released"
        assert plans[0]["data_dir"] == str(Path(app.cfg.data_dir).resolve()) and plans[0]["pid"] == os.getpid()
        # 认领解除了：别人的新安装能用同一身份登记，不用原令牌
        code = (await (await c.post("/join", headers={"X-Platform-Token": "test-join-key"})).json())["code"]
        assert (await c.post("/register", params={"code": code}, json={"host_id": hid})).status == 200
        # 令牌不对的解除请求中继拒绝，Core 照实说
        tf.write_text("0" * 64)
        assert "拒绝" in await uninstall.release_relay(app)
    finally:
        await c.close()
    app.cfg.relay_url = ""
    assert await uninstall.release_relay(app) == "none"  # 没接中继


def test_refuses_dirs_that_are_not_familiar_data(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".pam-own").mkdir(parents=True)
    (home / ".pam-own" / "pam.db").write_text("x")  # 数据目录里一定有 pam.db 或 config.toml，没有就不删（test_guardrails_cooldown_mcp_uninstall 另验）
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert uninstall.safe_data_dir(home / ".pam-own") == (home / ".pam-own").resolve()
    for bad in (home, home / ".pam", Path("/"), home.parent):
        with pytest.raises(uninstall.UninstallError):
            uninstall.safe_data_dir(bad)


def test_knows_how_core_runs(tmp_path):
    unit = tmp_path / "systemd" / "user" / "pam-core-own.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Unit]\n")
    s = uninstall.how_running({"INVOCATION_ID": "x", "XDG_CONFIG_HOME": str(tmp_path)}, "0::/user.slice/user-1000.slice/user@1000.service/app.slice/pam-core-own.service\n")
    assert s == {"how": "systemd", "unit": "pam-core-own.service", "unit_file": str(unit)}
    assert uninstall.how_running({}, "")["how"] == "process"
    assert uninstall.how_running({"INVOCATION_ID": "x"}, "0::/user.slice/session-3.scope\n")["how"] == "process"  # 终端里手动起的


# ---------------------------------------------------------------- launchd 的 label 从随包身份认（不再写死）
PACKAGED_LABEL = "app.familiar.core"  # 正式档的 label（profiles/*.toml 的 identity.launchd_label，构建时写进 BUILD_INFO）


def packaged_identity(tmp_path: Path, monkeypatch, **fields) -> Path:
    """把随包身份换成临时目录里的 core/BUILD_INFO.json（和真包的 core/BUILD_INFO.json 同一处，走 respath 约定）；返回那个 core 目录。"""
    core = tmp_path / "core"
    core.mkdir(parents=True, exist_ok=True)
    (core / "BUILD_INFO.json").write_text(json.dumps({"version": "0.6.1", "sha": "test", **fields}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(respath, "core_dir", lambda: core)
    return core


def fake_home(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    (home / "Library" / "LaunchAgents").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def old_labels() -> list[str]:
    """改名前的 label：从数据表读，不在测试里写死（表里没有就没得测，直接断言）"""
    labels = self_identity.history_labels()
    assert labels, "data/pre_rename_identity.json 的 launchd_labels 空了，这个用例就失去意义"
    return labels


def test_launchd_label_comes_from_packaged_identity(tmp_path, monkeypatch):
    """BUILD_INFO 写了 label：被它拉起来就认 launchd，返回的是随包那个 label（原来写死常量的那一路改成读身份）"""
    core = packaged_identity(tmp_path, monkeypatch, launchd_label=PACKAGED_LABEL, app_name="Familiar", profile_id="official-cn")
    home = fake_home(tmp_path, monkeypatch)
    assert self_identity.self_identity() == {"launchd_label": PACKAGED_LABEL, "app_name": "Familiar", "profile_id": "official-cn", "identity_source": "packaged"}
    assert json.loads((core / "BUILD_INFO.json").read_text(encoding="utf-8"))["launchd_label"] == PACKAGED_LABEL
    out = uninstall.how_running({"XPC_SERVICE_NAME": PACKAGED_LABEL}, "")
    assert out == {"how": "launchd", "label": PACKAGED_LABEL, "plist": str(home / "Library" / "LaunchAgents" / f"{PACKAGED_LABEL}.plist"),
                   "labels": [{"label": PACKAGED_LABEL, "plist": str(home / "Library" / "LaunchAgents" / f"{PACKAGED_LABEL}.plist")}],
                   "label_source": "packaged", "identity_source": "packaged"}


def test_pre_rename_label_still_recognised(tmp_path, monkeypatch):
    """改名前的旧 label（老用户升级上来）：照样认 launchd，返回的就是那个旧 label，并标出来自旧表"""
    packaged_identity(tmp_path, monkeypatch, launchd_label=PACKAGED_LABEL)
    home = fake_home(tmp_path, monkeypatch)
    old = old_labels()[0]
    out = uninstall.how_running({"XPC_SERVICE_NAME": old}, "")
    assert out["how"] == "launchd" and out["label"] == old and out["label_source"] == "pre_rename"
    assert out["plist"] == str(home / "Library" / "LaunchAgents" / f"{old}.plist")
    assert out["identity_source"] == "packaged"  # 随包身份还在，只是这次命中的是旧 label
    assert [it["label"] for it in out["labels"]] == [old]


def test_custom_launchd_label_is_still_launchd(tmp_path, monkeypatch):
    """XPC_SERVICE_NAME 是 launchd 注入的：非空且不是 "0" 就是 launchd 托管，哪怕 label 不在我们的名单里。

    真机走查：自定义 label 起的 Core 原来被判成 process，清理走 SIGTERM，KeepAlive 又把它拉回来。
    名单只用来标注「这个 label 是谁」，不再决定「是不是 launchd」。
    """
    packaged_identity(tmp_path, monkeypatch, launchd_label=PACKAGED_LABEL)
    fake_home(tmp_path, monkeypatch)
    for name in ("com.example.someone-else", PACKAGED_LABEL + ".other"):
        out = uninstall.how_running({"XPC_SERVICE_NAME": name}, "")
        assert out["how"] == "launchd" and out["label"] == name and out["label_source"] == "custom"
    # launchd 没托管时 XPC_SERVICE_NAME 是 "0"（或没有）
    assert uninstall.how_running({"XPC_SERVICE_NAME": "0"}, "")["how"] == "process"
    assert uninstall.how_running({}, "")["how"] == "process"


def test_missing_build_info_still_recognises_pre_rename_label(tmp_path, monkeypatch):
    """BUILD_INFO 缺失 / 读坏（开发树、写身份之前的旧包）：只用旧 label 集合，identity_source 报 pre_rename，不抛异常"""
    core = tmp_path / "core"
    core.mkdir()
    monkeypatch.setattr(respath, "core_dir", lambda: core)
    fake_home(tmp_path, monkeypatch)
    old = old_labels()[0]
    assert self_identity.self_identity()["identity_source"] == "pre_rename"
    out = uninstall.how_running({"XPC_SERVICE_NAME": old}, "")
    assert out["how"] == "launchd" and out["label"] == old and out["identity_source"] == "pre_rename"
    # 没有随包身份时我们不知道这个 label 是不是我们的，但它确实由 launchd 托管：仍按 launchd 处理（label_source=custom）
    packaged = uninstall.how_running({"XPC_SERVICE_NAME": PACKAGED_LABEL}, "")
    assert packaged["how"] == "launchd" and packaged["label_source"] == "custom"
    (core / "BUILD_INFO.json").write_text("{ not json", encoding="utf-8")
    assert self_identity.packaged_info() == {}
    assert uninstall.how_running({"XPC_SERVICE_NAME": old}, "")["how"] == "launchd"


async def test_cleanup_plan_boots_out_pre_rename_service(app, tmp_path, monkeypatch):
    """升级上来的机器：随包身份是新的 label，系统上还留着旧 label 的 plist → 清理计划先 bootout 新的、再 bootout 旧的"""
    packaged_identity(tmp_path, monkeypatch, launchd_label=PACKAGED_LABEL)
    home = fake_home(tmp_path, monkeypatch)
    old = old_labels()[0]
    old_plist = home / "Library" / "LaunchAgents" / f"{old}.plist"
    old_plist.write_text("<plist/>", encoding="utf-8")
    monkeypatch.setenv("XPC_SERVICE_NAME", PACKAGED_LABEL)
    monkeypatch.setattr(app.cfg, "relay_url", "", raising=False)
    monkeypatch.setattr(app.cfg, "relay_token_file", "", raising=False)
    plans = []
    out = await uninstall.uninstall(app, spawn=plans.append)
    assert out["how"] == "launchd"
    plan = plans[0]
    assert [it["label"] for it in plan["labels"]] == [PACKAGED_LABEL, old]  # 先新后旧
    assert plan["labels"][1]["plist"] == str(old_plist)
    # 清理进程按 plan["labels"] 逐个 bootout 并删 plist：真跑 launchctl 的那段不在这里执行，只看它读的是这份计划
    assert 'for it in plan["labels"]' in uninstall._HELPER_MAIN and '"bootout"' in uninstall._HELPER_MAIN


@pytest.mark.skipif(os.name == "nt", reason="替身进程用 sleep")
def test_cleanup_helper_stops_process_and_deletes_data(tmp_path):
    data = tmp_path / "home" / ".pam-own"
    (data / "logs").mkdir(parents=True)
    (data / "pam.db").write_text("x")
    core = subprocess.Popen(["sleep", "60"], start_new_session=True)
    import threading

    threading.Thread(target=core.wait, daemon=True).start()  # 真的 Core 由 systemd / launchd 收尸；这里自己收，免得留僵尸一直算活着
    script = tmp_path / "helper.py"
    script.write_text(uninstall._HELPER)
    plan = {"how": "process", "pid": core.pid, "data_dir": str(data)}
    h = subprocess.Popen([sys.executable, str(script), json.dumps(plan)])
    assert h.wait(timeout=30) == 0
    assert core.poll() is not None
    assert not data.exists() and not script.exists()


def test_helper_removes_readonly_tree_contents(tmp_path):
    """Windows 上 git 对象是只读的：清理进程删数据目录时遇到删不掉的先放开写权限再删（POSIX 上只读文件本来就删得掉，这里直接验处理函数）。"""
    target = tmp_path / "data" / "objects"
    target.mkdir(parents=True)
    ro = target / "pack.idx"
    ro.write_text("x")
    os.chmod(ro, 0o444)
    uninstall_exec._writable_then_retry(os.remove, str(ro), None)
    assert not ro.exists()
    assert uninstall_exec._rm(str(tmp_path / "data"), str(tmp_path / "home"))["status"] == "removed"
    assert not (tmp_path / "data").exists()


def test_launchd_is_recognised_by_xpc_service_name_not_by_allowlist():
    """launchd 托管的判据是 XPC_SERVICE_NAME（launchd 自己注入），不是「label 在白名单里」。

    真机走查：用自定义 label 起的 Core 仍返回 process，清理会走 SIGTERM，KeepAlive 会把它拉回来。
    """
    from pam.datalife.uninstall import how_running

    assert how_running(env={"XPC_SERVICE_NAME": "zc-beta-core"})["how"] == "launchd"
    assert how_running(env={"XPC_SERVICE_NAME": "zc-beta-core"})["label"] == "zc-beta-core"
    assert how_running(env={"XPC_SERVICE_NAME": "0"})["how"] == "process"
    assert how_running(env={})["how"] == "process"
