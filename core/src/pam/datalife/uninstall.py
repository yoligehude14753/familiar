# 「不再使用这台机器」里的「从服务器上卸载 Familiar」（DEC-100，proto/CONTRACT.md「卸载」）：用户在端上确认后调 machine.uninstall，
# 这台 Core 解除中继认领、停掉自己的服务、删掉整个数据目录。「只在这台设备上断开」不经过这里，端上自己删入口。
# 停服务和删数据交给一个独立的小进程（同一个 Python 解释器跑 _HELPER）：它不在 Core 的进程组 / systemd cgroup 里，Core 被停掉后它接着把活干完。
# 怎么停按 Core 是怎么跑的认：systemd 用户单元（install_core.sh）→ disable --now 并删单元文件；
# launchd（Mac 本机核）→ bootout 并删 plist，label 不写死：从随包身份 self_identity 认（BUILD_INFO 的 label + 改名前的旧 label 都是接受集合），
# 改名前的旧服务一起 bootout，否则它带着旧端口被 KeepAlive 拉回来，新 Core 起不来；
# 其余（Windows 本机核、手动起的）→ 结束这个进程。
# 清理清单是一份共享数据 data/uninstall_manifest.json（和 `npx @yoliyoli/familiar uninstall` 同一份，见 uninstall_exec.py）：清理进程在停服务、删数据目录之外，
# 还按清单补上代码目录、uv（Familiar 装的才删）、linger、备份目录与定时器、/tmp/pam_install.sh；桌面 App 自己的东西（app_level 步骤）不动。
# 撤销自己建的分享口令放在拉起清理进程之前做（设备密钥还在，撤销才签得了名）。
# 用法：rpc.py 的 DOMAINS 调 routes(app) 登记。测试：core/tests/test_uninstall.py（假中继 + 不真的起清理进程）、test_uninstall_manifest.py（清单守卫）
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import respath, oscompat
from . import self_identity, uninstall_exec
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

CONFIRM = "uninstall"

MANIFEST = respath.pkg_file("data", "uninstall_manifest.json")


def manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def manifest_steps(platform: str | None = None) -> list[dict]:
    """清单里属于这个平台、要在清理进程里做的步骤（core 专属的几步由 Core 自己做；桌面 App 自己的 app_level 步骤不动）"""
    platform = platform or sys.platform
    return [s for s in manifest()["steps"] if platform in s["platforms"] and not s.get("core") and not s.get("app_level") and not s.get("legacy")]


# 清理进程：等 Core 退出（最多 30 秒）后按清单清理、删数据目录；systemd / launchd 由它先把服务停掉（停服务会顺带结束 Core）
# 脚本 = uninstall_exec.py 的源码（清单执行器）+ 下面这段；清理进程不 import pam 里的任何东西
_HELPER_MAIN = r'''
import json, os, shutil, signal, subprocess, sys, time
plan = json.loads(sys.argv[1])
time.sleep(1.5)  # 让 RPC 回包先送到端上
how, pid = plan["how"], plan["pid"]
if how == "systemd":
    subprocess.run(["systemctl", "--user", "disable", "--now", plan["unit"]], check=False)
    if plan.get("unit_file"):
        try: os.remove(plan["unit_file"])
        except OSError: pass
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
elif how == "launchd":
    for it in plan["labels"]:  # 先新后旧：第一个是拉起本进程的那个 label，后面是改名前留下的旧服务
        subprocess.run(["launchctl", "bootout", "gui/%d/%s" % (os.getuid(), it["label"])], check=False)
        try: os.remove(it["plist"])
        except OSError: pass
elif os.name == "nt":
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], check=False)
else:
    try: os.kill(pid, signal.SIGTERM)
    except OSError: pass
def alive(p):
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % p], capture_output=True, text=True).stdout
        return str(p) in out
    try:
        os.kill(p, 0); return True
    except OSError:
        return False
end = time.time() + 30
while alive(pid) and time.time() < end:
    time.sleep(0.5)
if alive(pid) and os.name != "nt":
    try: os.kill(pid, signal.SIGKILL)
    except OSError: pass
if plan.get("steps"):
    run_steps(plan["steps"], skip_app_level=True, data_dir=plan["data_dir"])  # 清单里的其余步骤（代码目录、uv、linger、备份、/tmp/pam_install.sh…）
# 目录在、却没有 pam.db / config.toml：不像 Familiar 的数据目录，不删（只在开始前看一次：删到一半标记文件没了，下一轮照样接着删）
for _ in range(0 if os.path.exists(plan["data_dir"]) and not has_data_marker(plan["data_dir"]) else 20):
    try: shutil.rmtree(plan["data_dir"], onexc=_writable_then_retry)
    except OSError: pass
    if not os.path.exists(plan["data_dir"]):
        break
    time.sleep(0.5)
try: os.remove(sys.argv[0])
except OSError: pass
'''
_HELPER = Path(uninstall_exec.__file__).read_text(encoding="utf-8") + "\n" + _HELPER_MAIN


class UninstallError(Exception):
    pass


def safe_data_dir(d: Path) -> Path:
    """只删 Familiar 自己的数据目录：家目录本身、根目录、旧的 ~/.pam（老数据约定不碰）一律拒"""
    d = d.expanduser().resolve()
    home = Path.home().resolve()
    if d in (home, Path(d.anchor)) or d == home / ".pam" or home.is_relative_to(d) or len(d.parts) < 3:
        raise UninstallError(f"数据目录 {d} 不像是 Familiar 自己的，不删")
    if d.exists() and not uninstall_exec.has_data_marker(d):  # 路径形状过关还不够：里面要有 pam.db 或 config.toml，指到别的目录（比如文档夹）不会整个删掉
        raise UninstallError(f"{d} 里没有 Familiar 的数据文件（{' / '.join(uninstall_exec.DATA_MARKERS)}），不像是 Familiar 的数据目录，没有删。确认路径无误后请手动处理")
    return d


def launchd_stop_plan(hit: str, ident: dict) -> list[dict]:
    """清理进程要 bootout 的 label，先新后旧：[拉起本 Core 的那个] + [系统上还留着 plist 的改名前的旧 label]。
    旧服务必须跟着停：它带着旧的 launchd 环境变量（旧端口 / 旧数据目录）被 KeepAlive 拉回来，新 Core 就起不来了。
    只列 plist 还在的旧 label（没装过的不必 bootout）；真去 bootout 时失败也不算错——清理进程里每一步都是 best-effort。"""
    items = [{"label": hit, "plist": str(self_identity.plist_path(hit))}]
    for lb in self_identity.history_labels():
        if lb == hit or any(it["label"] == lb for it in items) or not os.path.lexists(self_identity.plist_path(lb)):
            continue
        items.append({"label": lb, "plist": str(self_identity.plist_path(lb))})
    return items


def how_running(env: dict | None = None, cgroup: str | None = None) -> dict:
    """Core 是怎么跑起来的：systemd 用户单元 / launchd / 普通进程。
    launchd 的判定不认写死的 label：接受集合 = 随包身份（BUILD_INFO 的 launchd_label）+ 数据表里的改名前的旧 label，
    命中哪个就返回哪个——旧 label 也要原样返回，清理进程才 bootout 得掉它。"""
    env = os.environ if env is None else env
    if cgroup is None:
        try:
            cgroup = Path("/proc/self/cgroup").read_text(encoding="utf-8")
        except OSError:
            cgroup = ""
    m = re.search(r"/([\w@.\-]+\.service)\s*$", cgroup.strip().splitlines()[-1] if cgroup.strip() else "")
    if env.get("INVOCATION_ID") and m:
        unit = m.group(1)
        f = Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / unit
        return {"how": "systemd", "unit": unit, "unit_file": str(f) if f.is_file() else ""}
    ident = self_identity.self_identity()
    hit = env.get("XPC_SERVICE_NAME") or ""
    # XPC_SERVICE_NAME 是 launchd 自己注入的：非空且不是 "0" 就说明这个进程由 launchd 托管。
    # 判据不写成「label 在我们的白名单里」——那样用户名下自定义的 label（以及将来新增的 label）会被当成
    # 普通进程走 SIGTERM，KeepAlive 会把它拉回来（真机走查踩到）。白名单只用来补充「这个 label 是谁」。
    if hit and hit != "0":
        accepted = hit in self_identity.accepted_labels(ident)
        return {"how": "launchd", "label": hit, "plist": str(self_identity.plist_path(hit)), "labels": launchd_stop_plan(hit, ident),
                "label_source": self_identity.SOURCE_PACKAGED if hit == ident["launchd_label"]
                else (self_identity.SOURCE_PRE_RENAME if accepted else self_identity.SOURCE_UNKNOWN),
                "identity_source": ident["identity_source"]}
    return {"how": "process", "identity_source": ident["identity_source"]}


async def release_relay(app: "App") -> str:
    """解除中继认领：带这台 Core 的中继令牌请中继忘掉 host_id，之后别人的新安装能用这个身份重新登记。返回 released / none / 给人看的失败原因"""
    cfg = app.cfg
    tf = getattr(cfg, "relay_token_file", "") or ""
    url = (getattr(cfg, "relay_url", "") or "").rstrip("/")
    if not url or not tf:
        return "none"
    try:
        token = Path(tf).expanduser().read_text(encoding="utf-8").strip()
    except OSError:
        return "none"
    import aiohttp

    from ..mesh.relay_link import relay_connector, relay_routes

    status, why = 0, ""
    for route in relay_routes(cfg):  # 和连中继同一条出口（直连不通时走出口代理），同 self_relay 登记
        try:
            async with aiohttp.ClientSession(connector=relay_connector(route), timeout=aiohttp.ClientTimeout(total=10)) as s:
                async with s.post(f"{url}/unclaim", json={"host_id": app.keys.host_id, "token": token}) as r:
                    status = r.status
            break
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            why = type(e).__name__
    if status == 200:
        return "released"
    if status == 0:
        return f"连不上通道（{why}），通道上的登记没解除"
    if status == 404:
        return "通道还不支持解除登记，通道上的登记没解除"
    return f"通道拒绝解除登记（{status}）"


def spawn_cleanup(plan: dict) -> None:
    """起清理进程：不在 Core 的进程组里；systemd 下用 systemd-run 放到单独的 scope，免得 disable --now 时被一起杀掉"""
    fd, path = tempfile.mkstemp(prefix="pam-uninstall-", suffix=".py")
    with os.fdopen(fd, "w", encoding="utf-8") as w:
        w.write(_HELPER)
    cmd = [sys.executable, path, json.dumps(plan)]
    if plan["how"] == "systemd":
        try:
            subprocess.run(["systemd-run", "--user", "--collect", "--quiet", *cmd], check=True, timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except (OSError, subprocess.SubprocessError):
            pass
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    subprocess.Popen(cmd, **kw, **oscompat.detach_kwargs(outlive=True))


def machine_name() -> str:
    """确认卸载时要用户照着输入的服务器名称：这台机器的主机名（去掉域名部分），和用户 ssh 上去看到的提示符一致"""
    import socket

    return (socket.gethostname() or "").split(".")[0].strip() or "Familiar"


async def revoke_shares(app: "App") -> tuple[int, int]:
    """撤销自己建的、进行中的分享口令（共享算力）：返回 (撤销了几份, 失败几份)。设备密钥还在才签得了名，所以要先于删数据目录做；
    没连上分享通道时本地先停掉（对方下次连上看到「已停止」），通道恢复后补发。`pam shares revoke-all` 和 machine.uninstall 共用这一个。"""
    cs = getattr(app, "compute_share", None)
    if cs is None:
        return 0, 0
    n = failed = 0
    for sh in list(cs.store.all()):
        if sh.get("status") != "active":
            continue
        try:
            cs.revoke(sh["share_id"])
            n += 1
        except Exception:  # noqa: BLE001  撤销失败不挡卸载
            failed += 1
    if n:
        await asyncio.sleep(1.0)  # 让撤销帧先发出去
    return n, failed


async def uninstall(app: "App", spawn=spawn_cleanup) -> dict:
    data_dir = safe_data_dir(Path(app.cfg.data_dir))
    shares, shares_failed = await revoke_shares(app)
    relay = await release_relay(app)
    plan = {**how_running(), "pid": os.getpid(), "data_dir": str(data_dir), "steps": manifest_steps()}
    spawn(plan)
    return {"ok": True, "relay": relay, "how": plan["how"], "data_dir": str(data_dir), "shares_revoked": shares, "shares_failed": shares_failed}


def routes(app) -> "list[Route]":

    async def uninstall_(p, conn):
        from ..identity import trust
        from ..base.rpc_base import RpcError

        trust.require(trust.who_of(conn), "owner_device", msg="只有 owner 的设备能卸载这台机器上的 Familiar")
        if p.get("confirm") != CONFIRM:
            raise RpcError("bad_request", "卸载要用户在端上确认（confirm: \"uninstall\"）")
        if str(p.get("confirm_name") or "") != machine_name():  # 同 data.reset：照着输入名称才算确认
            raise RpcError("confirm_mismatch", "输入的名称和这台服务器的名称不一致")
        try:
            return await uninstall(app)
        except UninstallError as e:
            raise RpcError("refused", str(e)) from e

    async def uninstall_info(p, conn):
        return {"name": machine_name()}

    return [
        Route("machine.uninstall", uninstall_, owner="U12-data-lifecycle", kind="write"),
        Route("machine.uninstall_info", uninstall_info, owner="U12-data-lifecycle", kind="read")]
