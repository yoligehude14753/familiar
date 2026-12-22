# 浏览器运行时：每个浏览器任务一个 Chromium（Playwright 1.64.1）。Linux 有 Xvfb 时 headful 跑在独立虚拟显示上，
# 并起 x11vnc（只监听 127.0.0.1，默认 viewonly，带口令防同机其他进程直连）+ websockify 供 noVNC 观看 / 接管；Linux 无 Xvfb 时 headless（无画面流）。
# Mac / Windows 本机核（auto → cast）：Chromium 新 headless（不开窗口、不抢前台）+ CDP 画面流与输入（screencast.py），查看器走 /v1/browser/screencast。
# 实测有头 Chromium 在 macOS 一启动就抢前台，屏外坐标会被系统夹回屏内，所以默认不用有头；要本机能看到真窗口设 PAM_BROWSER_MODE=local（无画面流）。
# 动作照 Muse browser.act/observe/tabs/files 的参数结构；元素引用用 Playwright aria 快照的 ref（e13）与 aria-ref= 选择器。
# 用法：rt = await BrowserRuntime.start(task_id, root, profile_state); await rt.observe({...}); await rt.act({...}); await rt.close()
# 环境变量：PAM_BROWSER_MODE=auto|headless|xvfb|cast|local，PAM_BROWSER_DISPLAY_BASE（默认 90）、PAM_BROWSER_VNC_BASE（5990）、PAM_BROWSER_WS_BASE（6990）
# PAM_BROWSER_SANDBOX=1（默认）开 Chromium 自身沙箱（Playwright 默认会加 --no-sandbox）；设 0 跳过
# PAM_BROWSER_BWRAP=1（默认，仅 Linux）：Chromium 进 bwrap --unshare-net，slirp4netns 出公网，沙箱内 prohibit 路由拒私网段，
# 宿主 127.0.0.1 由 --disable-host-loopback 拒；Xvfb/x11vnc/websockify 留在宿主（noVNC 端口要宿主可达，X 走 /tmp/.X11-unix 文件 socket）。
# 缺 bwrap/slirp4netns 时直接报错不降级；设 0 跳过。
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("pam.browser")
MODE = os.environ.get("PAM_BROWSER_MODE", "auto")
BWRAP = os.environ.get("PAM_BROWSER_BWRAP", "1") != "0" and sys.platform.startswith("linux")
# 没有 bwrap 独立网络的平台（Mac、Windows）：Playwright 拦截每个请求，本机 / 内网 / 云元数据地址一律拒（T-045，判法同 egress_relay.target_allowed）
LAN_GUARD = os.environ.get("PAM_BROWSER_LAN_GUARD", "1") != "0"
PRIVATE_NETS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16")  # 127/8 在独立 netns 里本就只到自己
DISPLAY_BASE = int(os.environ.get("PAM_BROWSER_DISPLAY_BASE", "90"))
VNC_BASE = int(os.environ.get("PAM_BROWSER_VNC_BASE", "5990"))
WS_BASE = int(os.environ.get("PAM_BROWSER_WS_BASE", "6990"))
SANDBOX = os.environ.get("PAM_BROWSER_SANDBOX", "1") != "0"


def _base(var: str, const: int) -> int:
    """显示 / VNC / 网页端口的起点：配置表（familiar.env）里写的 > 旧环境变量（还没迁过）> 默认。"""
    from ..runtime import vars as v

    n = v.resolve(var, var)
    return int(n) if n is not None else const


def program_timeout_ms(requested: int, lease_left_s: float | None = None) -> int:
    """像素程序（act program）这一次的超时（毫秒）：上限取 policies/tools.toml 的 browser.program_timeout_max_ms，
    并且必须小于窗口租约剩余再减余量（N3）；租约剩得不够就拒绝，不去赌。"""
    from ..base import design

    pol = design.policy("tools")
    cap = int(pol.get("browser.program_timeout_max_ms", 60000))
    if lease_left_s is not None:
        room = int((float(lease_left_s) - float(pol.get("browser.program_lease_margin_s", 5.0))) * 1000)
        if room < 1:
            raise ActionRefused("lease_ending", "这个浏览器窗口快到使用时限了，没法再跑像素程序；先重新打开窗口再试")
        cap = min(cap, room)
    return min(max(1, int(requested)), cap)


def display_base() -> int:
    return _base("PAM_BROWSER_DISPLAY_BASE", DISPLAY_BASE)


def vnc_base() -> int:
    return _base("PAM_BROWSER_VNC_BASE", VNC_BASE)


def ws_base() -> int:
    return _base("PAM_BROWSER_WS_BASE", WS_BASE)
VIEWPORT = {"width": 1280, "height": 800}
# 画面跟随查看器（B2-2）：Xvfb 开到最大尺寸，x11vnc 用 -clip 只发左上角 W×H，查看器尺寸变了就改 clip（x11vnc 会给 noVNC 发 DesktopSize）
# 并把 Chromium 窗口调到同样大小；W×H 与查看器同比例，太小放大到 FIT_MIN、太大缩到 FIT_MAX 以内。
FIT_MIN = (500, 400)  # Chromium 窗口最窄 500（heyi 实测），手机竖屏查看器按比例放大到这个宽度
FIT_MAX = (2560, 1600)
VIEW_MAX_CHARS = 12000
REF = re.compile(r"^[A-Za-z][A-Za-z0-9:_-]*$")
BLOCKED_CHORDS = {"c", "v", "x"}  # Control/Meta + C/V/X 不可用（照 schema 描述）
KEYS = {"Enter", "Tab", "Escape", "Backspace", "Delete", "Space", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown"}
_slots: set[int] = set()
_live: set["BrowserRuntime"] = set()  # 还没关掉的窗口（含启动到一半的）：kill_live 用
VNC_PASSWORD = ""  # BrowserManager 按 config [browser] vnc_password 设；空 = 每个窗口随机生成
MIN_DISK_GB = 20.0  # BrowserManager 按 config min_disk_gb 设：窗口开着时截图、下载前也查一次磁盘
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024  # 单个下载上限（自定）：超了删掉，不登记
# BrowserManager 按 [browser] via_egress = true 设成 [llm] egress_proxy；只在 bwrap 沙箱里生效（egress_relay.py：宿主闸门查目标，内网照样挡）
EGRESS_PROXY = ""
EGRESS_DIRECT: tuple[str, ...] = ()  # 额外直连（不走代理）的域名后缀


def grep_view(body: str, q: str, rows: bool = False, max_rows: int = 8, span: int = 80) -> list[str]:
    """observe 的 query 过滤，「a|b」是任一个。rows（无障碍快照）：命中的行在表格的一行（- row）里，就把那一整行的子节点一起带回——
    12306 查「G7591」只回车次那一格，同一行的「预订」链接和它的 ref 不在里面，模型找不到该点哪（T3 连跑）。命中的行太多（> max_rows 个 row）就只回命中行。"""
    lines = body.splitlines()
    qs = [x.strip() for x in q.split("|") if x.strip()] or [q]  # 模型常写「登录|密码|乘车人」：按「任一个」算，不当成一整串去找
    hits = [i for i, ln in enumerate(lines) if any(x in ln.lower() for x in qs)]
    if not rows:
        return [lines[i] for i in hits]
    ind = [len(ln) - len(ln.lstrip()) for ln in lines]
    tops: dict[int, int | None] = {}
    for i in hits:
        top, d = None, ind[i]
        for j in range(i, max(-1, i - span), -1):
            if j == i or ind[j] < d:
                d = ind[j]
                if lines[j].lstrip().startswith("- row"):
                    top = j
                    break
        tops[i] = top
    found = {t for t in tops.values() if t is not None}
    if not found or len(found) > max_rows:
        return [lines[i] for i in hits]
    keep: set[int] = set()
    for i, top in tops.items():
        if top is None:
            keep.add(i)
            continue
        k = top + 1
        while k < len(lines) and ind[k] > ind[top] and k - top <= span:
            k += 1
        keep.update(range(top, k))
    return [lines[i] for i in sorted(keep)]


def web_url(url: str | None, base: str = "") -> str:
    """打开新标签页的地址：只认 http(s)（相对链接按 base 补全）。navigate 一直只认 http(s)，开标签页也一样：
    file:///…、chrome:// 能读本机文件，不能因为走的是另一个动作就放过；工具 schema 的 pattern 只是给模型看的，不是校验。"""
    from urllib.parse import urljoin

    u = urljoin(base, str(url or "").strip()) if base else str(url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        raise ActionRefused("bad_url", "只能打开 http(s) 地址")
    return u


class ActionRefused(Exception):
    def __init__(self, reason: str, detail: str = "", **extra):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason, self.detail, self.extra = reason, detail, extra


# 只由用户本人在页面上输的框：密码、短信 / 邮箱验证码、实名证件银行卡。不往里填、不往里打字，读值只回遮罩。
# 日常版图形验证码框不算（人机验证由 bot_challenge 自己过，看 own_code_ok）。回 password / code / identity，普通框回空串。
OWN_FIELD_JS = """e => {
  if (!e || !(e.tagName === 'INPUT' || e.tagName === 'TEXTAREA' || e.isContentEditable)) return '';
  const t = (e.type || '').toLowerCase(), ac = (e.getAttribute('autocomplete') || '').toLowerCase();
  if (t === 'password' || /current-password|new-password/.test(ac)) return 'password';
  if (/one-time-code/.test(ac)) return 'code';
  if (/cc-number|cc-csc/.test(ac)) return 'identity';
  const lab = [...(e.labels || [])].map(l => l.innerText || '').join(' ');
  const hint = [e.name, e.id, e.getAttribute('placeholder'), e.getAttribute('aria-label'), e.getAttribute('title'), lab].join(' ');
  if (/passw|pwd|密码|口令|\\bpin\\b|cvv|cvc|安全码/i.test(hint)) return 'password';
  if (/身份证|证件号|实名|真实姓名|银行卡|卡号|id.?card|id.?number|card.?number|national.?id|passport/i.test(hint)) return 'identity';
  if (/图形|图片|captcha|image|看不清|换一张/i.test(hint)) return '';
  if (/verif|otp|one.?time|一次性|验证码|校验码|动态码|短信码|sms.?code|auth.?code|email.?code|security.?code/i.test(hint)) return 'code';
  return '';
}"""
# 正式版（edition.human_verification_only）：图形验证码 / 人机验证框也只由用户本人输，回 captcha，交 browser.human_verification。
OWN_FIELD_JS_HUMAN_VERIFICATION = OWN_FIELD_JS.replace(
    "if (/图形|图片|captcha|image|看不清|换一张/i.test(hint)) return '';",
    "if (/captcha|人机验证|图形验证码|图片验证码|image.?verif|verification.?image/i.test(hint)) return 'captcha';")


def own_field_js() -> str:
    from . import edition

    return OWN_FIELD_JS_HUMAN_VERIFICATION if edition.human_verification_only() else OWN_FIELD_JS


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"^\+?[\d\s()-]{7,20}$")


def account_id(values: list[str]) -> str | None:
    """表单里填的值中第一个邮箱或手机号；手机号只留前 3 位和后 4 位。"""
    for v in values:
        m = _EMAIL.search(str(v))
        if m:
            return m.group(0)
    for v in values:
        s = str(v).strip()
        digits = re.sub(r"\D", "", s)
        if _PHONE.match(s) and 7 <= len(digits) <= 15:
            return ("+" if s.startswith("+") else "") + digits[:3] + "****" + digits[-4:]
    return None


OWN_FIELD_NAMES = {"password": "密码", "code": "验证码", "captcha": "人机验证", "identity": "实名、证件号或银行卡号"}
MASK = "••••"


def _disk_low(path: Path) -> str:
    from ..base import diskspace
    from ..runtime.procs import disk_low

    try:
        return disk_low(diskspace.env_floor_gb(None, MIN_DISK_GB), str(path))
    except OSError:
        return ""


def _size_ok(path: Path) -> bool:
    """下载完超过 MAX_DOWNLOAD_BYTES 的删掉（Playwright 不能边下边限）。"""
    try:
        if path.stat().st_size <= MAX_DOWNLOAD_BYTES:
            return True
    except OSError:
        return False
    path.unlink(missing_ok=True)
    return False


def resolve_mode() -> str:
    m = MODE
    if m == "auto":
        if sys.platform.startswith("linux"):
            m = "xvfb" if shutil.which("Xvfb") else "headless"
        else:
            m = "cast" if sys.platform in ("darwin", "win32") else "headless"
    return m


def live_capable() -> tuple[bool, str]:
    """本机能不能出实时画面并接管：xvfb（noVNC）或 cast（CDP 画面流）。"""
    if resolve_mode() == "cast":
        return True, ""
    return vnc_capable()


def cast_user_agent(version: str, platform: str | None = None) -> str:
    """新 headless 的 UA 带 HeadlessChrome，不少网站据此拦登录：换成同版本的普通 Chrome UA。"""
    platform = platform or sys.platform
    major = (version or "").split(".")[0] or "140"
    os_part = {"darwin": "Macintosh; Intel Mac OS X 10_15_7", "win32": "Windows NT 10.0; Win64; x64"}.get(platform, "X11; Linux x86_64")
    return f"Mozilla/5.0 ({os_part}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"


def vnc_capable() -> tuple[bool, str]:
    if resolve_mode() != "xvfb":
        return False, f"当前模式 {resolve_mode()}：没有虚拟显示，画面流只在 Linux + Xvfb 部署可用（core/scripts/install_browser_linux.sh）"
    miss = [b for b in ("Xvfb", "x11vnc", "websockify") if not shutil.which(b)]
    return (not miss, f"缺少 {', '.join(miss)}" if miss else "")


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


_slots_lock = threading.Lock()  # _alloc_slot 在工作线程里跑（最多 128 次本机端口探测 + 64 次 stat，不占事件循环），查空闲到占位要原子


def _alloc_slot() -> int:
    with _slots_lock:
        for i in range(64):
            if i not in _slots and _port_free(vnc_base() + i) and _port_free(ws_base() + i) and not Path(f"/tmp/.X11-unix/X{display_base() + i}").exists():
                _slots.add(i)
                return i
    raise RuntimeError("没有空闲的虚拟显示槽位（64 个已占满）")


async def _wait_port(port: int, timeout: float = 10) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if not _port_free(port):
            return
        await asyncio.sleep(0.1)
    raise RuntimeError(f"端口 {port} 没有起来")


# bwrap 内：等 slirp4netns 配好 tap0 默认路由 → 加 prohibit 私网路由 → 清掉 caps（Chromium 改不了路由）再 exec
_BWRAP_INNER = r"""
for i in $(seq 200); do ip -4 route show default 2>/dev/null | grep -q tap0 && break; sleep 0.05; done
ip -4 route show default | grep -q tap0 || { echo "pam-bwrap: slirp4netns 没配好网络" >&2; exit 97; }
for c in $PAM_PRIVATE_NETS; do ip route add prohibit "$c" || exit 98; done
if [ -n "$PAM_EGRESS_SOCK" ]; then
  setpriv --inh-caps=-all --ambient-caps=-all -- "$PAM_EGRESS_PY" -P "$PAM_EGRESS_RELAY" "$PAM_EGRESS_SOCK" "$PAM_EGRESS_PORT" &
fi
exec setpriv --inh-caps=-all --ambient-caps=-all -- "$@"
"""


def _bwrap_dir() -> Path:
    # 只在 Linux 用；本文件也会被 bwrap 当脚本跑（--bwrap-exec），导入不了 oscompat，按用户分目录用 getattr 取 uid。
    # 目录由启动方定一次、经 PAM_BWRAP_DIR 传给 chrome.sh 起的子进程：子进程的 TMPDIR 可能和启动方不同（Playwright 驱动 / 沙箱会改环境），
    # 各自再算一遍 tempfile.gettempdir() 会得到两个目录，resolv.conf 就找不到。
    if os.environ.get("PAM_BWRAP_DIR"):
        d = Path(os.environ["PAM_BWRAP_DIR"])
    else:
        d = Path(tempfile.gettempdir()) / f"pam-bwrap-{getattr(os, 'getuid', lambda: 0)()}"
    d.mkdir(mode=0o700, exist_ok=True)
    # /tmp 下名字可预测：别的用户抢先建好同名目录（或软链）时，chrome.sh 和出口 socket 就落在别人手里，Chromium 启动脚本能被换掉。
    # 必须是自己的、非软链的目录，权限不对就收回到 0700。
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != getattr(os, "getuid", lambda: st.st_uid)():
        raise RuntimeError(f"沙箱工作目录 {d} 不是当前用户自己的目录（可能被别的用户抢先建了），不使用；换一个 PAM_BWRAP_DIR 或清掉它")
    if st.st_mode & 0o077:
        os.chmod(d, 0o700)
    return d


def _bwrap_launcher(chrome: str) -> str:
    """给 Playwright 的 executable_path：一个 sh 壳，回调本文件 --bwrap-exec 把真 Chromium 包进沙箱。"""
    from ..base import respath

    miss = [b for b in ("bwrap", "slirp4netns", "setpriv", "ip") if not shutil.which(b)]
    if miss:
        raise RuntimeError(f"PAM_BROWSER_BWRAP=1 但缺少 {', '.join(miss)}（设 PAM_BROWSER_BWRAP=0 可跳过隔离）")
    d = _bwrap_dir()
    (d / "resolv.conf").write_text("nameserver 10.0.2.3\n", encoding="utf-8")  # slirp 内置 DNS；宿主 127.0.0.53 在沙箱里不可达
    sh, tmp = d / "chrome.sh", d / f".chrome.{os.getpid()}.sh"
    tmp.write_text(f'#!/bin/sh\nPAM_BWRAP_DIR={shlex.quote(str(d))}; export PAM_BWRAP_DIR\nexec {shlex.quote(sys.executable)} -m {__package__}.runtime --bwrap-exec {shlex.quote(chrome)} "$@"\n', encoding="utf-8")
    tmp.chmod(0o700)
    os.replace(tmp, sh)
    return str(sh)


# Chromium 子进程环境只带运行所需的：Core 环境里的模型 key、token、口令等不传给网页进程（网页里的漏洞或恶意页面能读到同进程环境）
_ENV_KEEP = {"PATH", "HOME", "USER", "LOGNAME", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TEMP", "TMP", "SHELL", "DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY",
             "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "NO_PROXY", "no_proxy",
             "PULSE_SERVER", "DBUS_SESSION_BUS_ADDRESS", "FONTCONFIG_PATH", "FONTCONFIG_FILE", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"}
_ENV_KEEP_PREFIX = ("LC_", "XDG_", "PLAYWRIGHT_", "PW_", "PAM_BROWSER_", "PAM_BWRAP_", "PAM_EGRESS_", "PAM_PRIVATE_", "PAM_PROFILE_")


def browser_env(environ: dict | None = None) -> dict:
    """Core 环境里能传给 Chromium 的那部分（白名单）。"""
    src = os.environ if environ is None else environ
    return {k: v for k, v in src.items() if k in _ENV_KEEP or k.startswith(_ENV_KEEP_PREFIX)}


def _bwrap_exec(argv: list[str]) -> int:
    """bwrap --unshare-net 跑 argv，外面挂 slirp4netns 出公网。Playwright 的 --remote-debugging-pipe 用 fd 3/4，要原样传进去。"""
    for fd in (3, 4):
        try:
            os.set_inheritable(fd, True)
        except OSError:
            pass
    r, w = os.pipe()
    os.set_inheritable(w, True)
    p = subprocess.Popen(["bwrap", "--dev-bind", "/", "/", "--ro-bind", str(_bwrap_dir() / "resolv.conf"), "/etc/resolv.conf",
                          "--unshare-user", "--unshare-net", "--cap-add", "CAP_NET_ADMIN", "--die-with-parent", "--info-fd", str(w),
                          "--", "sh", "-c", _BWRAP_INNER, "sh", *argv],
                         close_fds=False, env=dict(os.environ, PAM_PRIVATE_NETS=" ".join(PRIVATE_NETS)))
    os.close(w)
    with os.fdopen(r, encoding="utf-8") as f:
        raw = f.read()
    if not raw:
        return p.wait()
    pid = json.loads(raw)["child-pid"]
    er, ew = os.pipe()  # ew 随本进程关掉（含被 kill）→ slirp4netns 退出
    s = subprocess.Popen(["slirp4netns", "--configure", "--mtu=65520", "--disable-host-loopback", "--exit-fd", str(er),
                          "--userns-path", f"/proc/{pid}/ns/user", str(pid), "tap0"],
                         pass_fds=(er,), stdout=subprocess.DEVNULL)
    os.close(er)
    code = p.wait()
    os.close(ew)
    s.wait()
    return code

def fit_size(width: float, height: float) -> tuple[int, int]:
    """查看器 CSS 尺寸 → 云端画面尺寸：同比例，落在 FIT_MIN..FIT_MAX 内，取偶数。"""
    w, h = max(1.0, float(width)), max(1.0, float(height))
    s = max(1.0, FIT_MIN[0] / w, FIT_MIN[1] / h)
    s = min(s, FIT_MAX[0] / w, FIT_MAX[1] / h)
    return max(2, int(w * s) // 2 * 2), max(2, int(h * s) // 2 * 2)



class Display:
    """Xvfb :N + x11vnc(127.0.0.1:VNC) + websockify(127.0.0.1:WS → VNC)。"""

    def __init__(self, slot: int, password: str = ""):
        self.slot = slot
        self.password = (password or secrets.token_urlsafe(6))[:8]  # RFB VNC 认证只用前 8 位
        self.display = f":{display_base() + slot}"
        self.vnc_port, self.ws_port = vnc_base() + slot, ws_base() + slot
        self.procs: list[asyncio.subprocess.Process] = []
        self.started: dict[int, float] = {}  # pid → spawn 当刻的时间：运行环境登记用（对账时靠它认「同一个进程」）

    def _spawned(self, p: "asyncio.subprocess.Process") -> "asyncio.subprocess.Process":
        self.procs.append(p)
        self.started[p.pid] = time.time()
        return p

    async def start(self) -> None:
        w, h = VIEWPORT["width"], VIEWPORT["height"] + 80
        dn = asyncio.subprocess.DEVNULL
        self._spawned(await asyncio.create_subprocess_exec("Xvfb", self.display, "-screen", "0", f"{FIT_MAX[0]}x{FIT_MAX[1]}x24", "-nolisten", "tcp",
                                                           stdout=dn, stderr=dn))
        for _ in range(50):
            if Path(f"/tmp/.X11-unix/X{display_base() + self.slot}").exists():
                break
            await asyncio.sleep(0.1)
        # 口令走 rm: 临时文件（x11vnc 读完即删），不放命令行，免得 ps 能看到
        fd, pwf = tempfile.mkstemp(prefix="pam-vncpw-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(self.password + "\n")
        self._spawned(await asyncio.create_subprocess_exec("x11vnc", "-display", self.display, "-rfbport", str(self.vnc_port), "-localhost",
                                                           "-forever", "-shared", "-passwdfile", f"rm:{pwf}", "-viewonly", "-quiet", "-clip", f"{w}x{h}+0+0",
                                                           stdout=dn, stderr=dn))
        await _wait_port(self.vnc_port)
        self._spawned(await asyncio.create_subprocess_exec("websockify", f"127.0.0.1:{self.ws_port}", f"127.0.0.1:{self.vnc_port}",
                                                           stdout=dn, stderr=dn))
        await _wait_port(self.ws_port)

    async def set_viewonly(self, on: bool) -> None:
        """takeover / release：x11vnc 远程控制切换只读（用户只有接管时才能输入）。"""
        await self._remote("viewonly" if on else "noviewonly")

    async def set_clip(self, w: int, h: int) -> None:
        await self._remote(f"clip:{w}x{h}+0+0")

    async def _remote(self, cmd: str) -> None:
        # -sync：等 x11vnc 处理完再返回；不带时只写 X 属性就退出，紧接着的下一条命令会把它覆盖（heyi 实测 clip 不生效）
        from ..guard import subproc  # 这个文件也会被 bwrap 外壳当脚本直接跑（只有标准库），顶层不能写相对导入

        await subproc.run(["x11vnc", "-sync", "-display", self.display, "-rfbport", str(self.vnc_port), "-R", cmd], 10, stderr=asyncio.subprocess.DEVNULL)  # 超时整组结束（M-06）

    async def stop(self) -> None:
        from ..guard import subproc  # 同 _remote：这个文件也会被当脚本直接跑，只在函数里相对导入；按相反顺序一个个停（先礼貌停，宽限后强杀，见 subproc.stop）

        for p in reversed(self.procs):
            if not await subproc.stop(p):
                raise RuntimeError("浏览器显示进程尚未确认退出")
        self.procs.clear()
        _slots.discard(self.slot)


class BrowserRuntime:
    def __init__(self, task_id: str, root: Path):
        self.task_id = task_id
        self.root = root  # 任务目录：screens/、downloads/
        self.pw = self.browser = self.context = None
        self.display: Display | None = None
        self.cast = None  # screencast.Screencast：cast 模式的画面流与接管输入
        self.clipboard = None  # xclip.XClipboard：用户接管时和设备互通剪贴板（有虚拟显示才有）
        self.gate = None  # egress_relay.ProxyGate：走出口代理时宿主侧的 SOCKS5 闸门
        self.tabs: dict[str, Any] = {}
        self.active: str | None = None
        # tab 标题缓存：tab_list() 异步拿 title 后存这，tab_snapshot() 同步读，给 manager.record() 用
        self._tab_titles: dict[str, str] = {}
        self._n = 0
        self.downloads: list[dict] = []
        self.on_download_done: Callable[[dict], None] | None = None  # manager 挂上：每个下载存好后立刻登记出卡
        self.on_aux_spawn: Callable[[int, str, float], None] | None = None  # 运行环境登记挂上：用到才起的附属进程（剪贴板助手）起来时报 pid / 角色 / 时间
        # 同一个 Download 只存一次（download 事件和 expect_download 都会交过来）。按对象本身记，不按 id()：
        # 前一个 Download 被回收后新对象可能拿到同一个 id，会被当成重复、第二个下载被吞掉
        self._dl_jobs: dict[object, asyncio.Future] = {}
        self.viewport = dict(VIEWPORT)  # 当前页面视口；resize 跟随查看器后变

        # 监控任务：observe / listen 的异步Future
        self._monitor_task: asyncio.Future | None = None
        # 拦下的文件选择框（见 _on_file_chooser）；on_file_chooser 由 manager 挂上
        self._pending_file_chooser: Any | None = None
        self.on_file_chooser: Any | None = None
        self._host_ok: dict[str, bool] = {}  # _lan_guard 按主机名记判定，同一页的子资源不重复解析
        self.lease_left: Callable[[], float | None] | None = None  # manager 挂上：所在窗口的租约还剩多少秒（像素程序超时要小于它，N3）
        self.user_controls: Callable[[], bool] = lambda: False  # manager 挂上：用户接管中，act 剩下的动作不再执行
        self.profile_base: dict | None = None  # 开窗时读进来的档案，写回后换成写回时的窗口状态

    @staticmethod
    def _make_dirs(root: Path) -> None:
        (root / "screens").mkdir(parents=True, exist_ok=True)
        (root / "downloads").mkdir(parents=True, exist_ok=True)

    @classmethod
    async def start(cls, task_id: str, root: Path, storage_state: Path | None = None, limits: dict | None = None) -> "BrowserRuntime":
        from .pw import load_api

        async_playwright = (await load_api()).async_playwright  # 第一次 import playwright 很慢，放线程里做，不卡事件循环（browser/pw.py）
        rt = cls(task_id, root)
        _live.add(rt)  # 从这里起它可能带着进程（虚拟显示、Playwright driver、Chromium）：Core 关停到点时 kill_live 找得到，含还在启动中的
        from ..jobs import bg  # 用到时再导入：本文件也被当独立脚本起（--bwrap-exec），顶层不能有相对导入

        await bg.current().thread(cls._make_dirs, root, kind="browser_start")  # 盘忙时 mkdir 实测占循环 26～51 ms
        mode = resolve_mode()
        env = browser_env()
        if mode == "xvfb":
            ok, why = vnc_capable()
            if not ok:
                raise RuntimeError(why)
            rt.display = Display(await bg.current().thread(_alloc_slot, kind="browser_start"), VNC_PASSWORD)
        try:
            if rt.display is not None:  # 起虚拟显示也放进 try：x11vnc / websockify 起不来时 Xvfb 和端口位不留到 Core 关停（M-06）
                await rt.display.start()
                env["DISPLAY"] = rt.display.display
            rt.pw = await async_playwright().start()
            exe = _bwrap_launcher(rt.pw.chromium.executable_path) if BWRAP else None
            from ..guard import rlimits  # [browser] 限额：Chromium（含 bwrap 壳）整棵进程树进一个 systemd-run scope
            limited = rlimits.wrapper(exe or rt.pw.chromium.executable_path, limits, root)
            if limited:
                exe, env = limited, rlimits.env(env)
            proxy_args = await rt._start_gate(env) if BWRAP and EGRESS_PROXY else []
            # --disable-gpu：heyi（Xvfb + 宿主 NVIDIA 驱动）上有头 Chromium 不关 GPU 时 Page.captureScreenshot 稳定报 Unable to capture screenshot；
            # 关掉后走软件合成，WebGL 仍由 SwiftShader 提供
            cast = mode == "cast"
            # cast：channel=chromium 用完整 Chromium 的新 headless（和有头同一套渲染），不用 headless shell
            rt.browser = await rt.pw.chromium.launch(headless=mode in ("headless", "cast"), env=env, chromium_sandbox=SANDBOX, executable_path=exe,
                                                     channel="chromium" if cast and not exe else None,
                                                     args=["--window-position=0,0", f"--window-size={VIEWPORT['width']},{VIEWPORT['height'] + 80}",
                                                           "--disable-gpu", *proxy_args])
            from . import profile_state  # 用到时再导入：本文件也被当独立脚本起（--bwrap-exec），顶层不能有相对导入

            rt.profile_base = await bg.current().thread(profile_state.load, storage_state, kind="browser_start")  # 档案写回时的合并基准（save_state）
            extra = {"user_agent": cast_user_agent(rt.browser.version)} if cast else {}
            guard = LAN_GUARD and not BWRAP
            if guard:
                extra["service_workers"] = "block"  # service worker 发的请求不经 context.route
            rt.context = await rt.browser.new_context(viewport=VIEWPORT, storage_state=rt.profile_base, accept_downloads=True, locale="zh-CN", **extra)
            if guard:
                await rt.context.route("**/*", rt._lan_guard)
            if cast:
                from .screencast import Screencast

                rt.cast = Screencast(rt)
                try:  # 接管时设备 ↔ 网页剪贴板走 navigator.clipboard
                    await rt.context.grant_permissions(["clipboard-read", "clipboard-write"])
                except Exception as ex:  # noqa: BLE001
                    log.debug("grant clipboard: %r", ex)
            # 在 context 上挂：用户接管时点 target=_blank 开出的新页面里的下载、文件选择框也接得到
            rt.context.on("page", rt._attach_page)
            await rt._new_tab()
        except BaseException:
            await rt.close()
            raise
        return rt

    async def _lan_guard(self, route) -> None:
        from urllib.parse import urlsplit

        from .egress_relay import target_allowed

        url = route.request.url
        host = urlsplit(url).hostname if url.startswith(("http:", "https:", "ws:", "wss:")) else None
        if host is None:
            await route.continue_()
            return
        ok = self._host_ok.get(host)
        if ok is None:
            ok = self._host_ok[host] = (await target_allowed(host))[0]
        if ok:
            await route.continue_()
        else:
            log.info("云浏览器拦下本机 / 内网地址：%s", host)
            await route.abort("blockedbyclient")

    async def _start_gate(self, env: dict) -> list[str]:
        """起宿主侧闸门，env 里交代沙箱 sh 起转发；返回给 Chromium 的代理参数。闸门起不来就不走代理（照旧直连），不让浏览器起不来。"""
        from . import egress_relay

        sock = str(_bwrap_dir() / f"egress-{secrets.token_hex(6)}.sock")
        try:
            self.gate = await egress_relay.ProxyGate.start(sock, EGRESS_PROXY)
        except (OSError, ValueError) as e:
            log.warning("云浏览器出口代理没起来，照旧直连：%s: %s", type(e).__name__, e)
            return []
        from ..guard.egress import DOMESTIC

        env.update(PAM_EGRESS_SOCK=sock, PAM_EGRESS_PORT=str(egress_relay.NETNS_PORT), PAM_EGRESS_PY=sys.executable,
                   PAM_EGRESS_RELAY=os.path.abspath(egress_relay.__file__))
        return [f"--proxy-server=socks5://127.0.0.1:{egress_relay.NETNS_PORT}",
                f"--proxy-bypass-list={egress_relay.bypass_list((*DOMESTIC, *EGRESS_DIRECT))}"]

    @property
    def vnc_ws_port(self) -> int | None:
        return self.display.ws_port if self.display else None

    @property
    def vnc_password(self) -> str | None:
        return self.display.password if self.display else None

    @property
    def stream_protocol(self) -> str | None:
        """查看器该用哪种画面流：websockify/rfb（noVNC）、cdp-screencast（cast.js），没有画面流 None。"""
        return "websockify/rfb" if self.display else "cdp-screencast" if self.cast else None

    def _attach_page(self, pg) -> None:
        pg.on("download", lambda d: asyncio.ensure_future(self._on_download(d)))
        pg.on("filechooser", lambda fc: self._on_file_chooser(fc))

    # ---------- 用户接管时的输入（manager 只在用户控制中调） ----------
    @property
    def clipboard_capable(self) -> bool:
        from . import xclip

        return self.cast is not None or (self.display is not None and xclip.capable())

    # cast 模式没有 X 剪贴板：写 = 网页的 navigator.clipboard（尽力，失败不报错，粘贴靠随后的 insert_text）；
    # 读 = 用户刚复制的选区（输入框里的选中文字或页面选区），没有选区再读 navigator.clipboard
    _CAST_COPY_JS = """async () => {
      const a = document.activeElement;
      if (a && typeof a.selectionStart === 'number' && a.selectionEnd > a.selectionStart) return a.value.slice(a.selectionStart, a.selectionEnd);
      const s = String(getSelection() || '');
      if (s) return s;
      try { return await navigator.clipboard.readText(); } catch (_) { return ''; }
    }"""

    def _new_clipboard(self, cls):
        clip = cls(self.display.display)
        clip.on_spawn = lambda p: self.on_aux_spawn and self.on_aux_spawn(p.pid, "xclip", time.time())
        return clip

    def proc_handles(self) -> dict:
        """运行环境登记用：这个窗口自己起的进程句柄（虚拟显示三件套 + Playwright driver 的 pid）和显示 / 端口。不含页面、口令、地址。
        Chromium 在 driver 之下，由登记那一侧按 ps 快照补（它没有 spawn 时刻可记）。"""
        d = self.display
        procs = []
        if d:
            roles = ["xvfb", "x11vnc", "websockify"]
            for i, p in enumerate(d.procs):
                if p.returncode is None:
                    procs.append({"pid": p.pid, "role": roles[i] if i < len(roles) else "display", "start": d.started.get(p.pid)})
        drv = getattr(getattr(getattr(getattr(self.pw, "_impl_obj", None), "_connection", None), "_transport", None), "_proc", None)
        out: dict = {"procs": procs, "driver_pid": drv.pid if drv is not None and getattr(drv, "returncode", None) is None else None}
        if d:
            out.update({"display": d.display, "slot": d.slot, "vnc_port": d.vnc_port, "ws_port": d.ws_port})
        return out

    async def clipboard_write(self, text: str) -> None:
        from .xclip import XClipboard

        if self.cast is not None and self.display is None:
            try:
                await (await self.visible_page()).evaluate("t => navigator.clipboard.writeText(t)", text)
            except Exception as ex:  # noqa: BLE001  页面没焦点 / 不是安全上下文
                log.debug("cast clipboard write: %r", ex)
            return
        if not self.clipboard_capable:
            raise ActionRefused("unsupported", "没有虚拟显示，不能写云端剪贴板")
        self.clipboard = self.clipboard or self._new_clipboard(XClipboard)
        await self.clipboard.write(text)

    async def clipboard_read(self) -> str:
        from .xclip import XClipboard

        if self.cast is not None and self.display is None:
            page = self.cast.page or await self.visible_page()
            return str(await page.evaluate(self._CAST_COPY_JS) or "")[:200_000]
        if not self.clipboard_capable:
            raise ActionRefused("unsupported", "没有虚拟显示，不能读云端剪贴板")
        self.clipboard = self.clipboard or self._new_clipboard(XClipboard)
        return await self.clipboard.read()

    async def insert_text(self, text: str) -> None:
        """把一段文字插到用户眼前那个标签页的焦点处（CDP Input.insertText）：中文、生僻字、长段都不经 x11vnc keysym 映射。"""
        page = await self.visible_page()
        await page.keyboard.insert_text(text)

    async def visible_page(self):
        """用户可能在画面里自己切了或新开了标签页（不在 self.tabs 里）：取 visibilityState=visible 的那个，没有就用 active。
        cast 模式 headless 里每个标签页都算 visible：用画面流正显示的那个。"""
        if self.cast is not None and self.cast.page is not None and not self.cast.page.is_closed():
            return self.cast.page
        for p in list(self.context.pages if self.context else []):
            if p.is_closed():
                continue
            try:
                if await p.evaluate("document.visibilityState") == "visible":
                    return p
            except Exception:  # noqa: BLE001
                continue
        return self.page(None)

    async def resize(self, width: float, height: float) -> tuple[int, int] | None:
        """画面跟随查看器：窗口 + x11vnc clip 改成与查看器同比例。只有虚拟显示才做（headless 没有画面流）；
        cast 没有窗口边框，视口直接取同比例尺寸。"""
        if not self.display and not self.cast:
            return None
        w, h = fit_size(width, height)
        if not self.display:
            vp = {"width": w, "height": h}
            if vp != self.viewport:
                self.viewport = vp
                for p in list(self.tabs.values()):
                    if not p.is_closed():
                        await p.set_viewport_size(vp)
                await self.cast.restart()  # 按新尺寸重开画面流（maxWidth / maxHeight 跟着变）
            return w, h
        page = self.page(None)
        # 窗口边框和标签栏、地址栏的尺寸：用当前窗口外框减视口量出来
        ow, oh, iw, ih = await page.evaluate("[outerWidth, outerHeight, innerWidth, innerHeight]")
        vp = {"width": max(100, w - (ow - iw)), "height": max(100, h - (oh - ih))}
        if vp != self.viewport:
            self.viewport = vp
            for p in list(self.tabs.values()):
                if not p.is_closed():
                    await p.set_viewport_size(vp)
        await self.display.set_clip(w, h)
        return w, h


    # ---------- tabs ----------
    async def _new_tab(self, url: str | None = None) -> str:
        page = await self.context.new_page()
        if self.viewport != VIEWPORT:
            await page.set_viewport_size(self.viewport)
        tid = f"t{len(self.tabs) + 1}"
        while tid in self.tabs:
            tid = f"t{uuid.uuid4().hex[:4]}"
        self.tabs[tid] = page
        self.active = tid
        if url:
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        return tid

    def page(self, tab: str | None):
        tab = tab or self.active
        if tab not in self.tabs:
            raise ActionRefused("unknown_tab", f"没有 tab {tab}；可用 {list(self.tabs)}")
        if self.tabs[tab].is_closed():
            self.tabs.pop(tab)
            raise ActionRefused("unknown_tab", f"tab {tab} 已关闭")
        return self.tabs[tab]

    async def tab_list(self) -> list[dict]:
        out = []
        for tid, p in list(self.tabs.items()):
            if p.is_closed():
                self.tabs.pop(tid)
                self._tab_titles.pop(tid, None)
                continue
            title = await p.title()
            self._tab_titles[tid] = title  # 缓存：tab_snapshot() 同步读
            out.append({"tab": tid, "title": title, "url": p.url, "active": tid == self.active})
        return out

    def tab_snapshot(self) -> list[dict]:
        """同步快照：给 manager.record() 用（record 是同步、被 emit/computer.updated 频繁调）。
        标题取 _tab_titles 缓存（tab_list / tabs_op 每次异步刷新），没缓存就空串；url 是 Playwright 同步属性。"""
        out = []
        for tid, p in list(self.tabs.items()):
            if p.is_closed():
                self.tabs.pop(tid, None)
                self._tab_titles.pop(tid, None)
                continue
            out.append({"tab": tid, "title": self._tab_titles.get(tid, ""), "url": p.url, "active": tid == self.active})
        return out

    async def tabs_op(self, a: dict) -> dict:
        kind = a.get("kind")
        if kind == "open":
            if a.get("ref"):
                page = self.page(a.get("tab"))
                href = await self._loc(page, a["ref"]).get_attribute("href")
                if not href:
                    raise ActionRefused("not_a_link", f"{a['ref']} 不是链接")
                tid = await self._new_tab(web_url(href, page.url))  # 相对链接按当前页补全；javascript: / file: 之类不开
            else:
                tid = await self._new_tab(web_url(a.get("url")) if a.get("url") else None)
            return {"opened": tid, "tabs": await self.tab_list(), "view": await self.view(tid)}
        if kind in ("select", "close"):
            tid = a.get("tab") or self.active  # 不带 tab 就是当前这个（schema 里 tab 是可选的；page() 也是这样解析）
            p = self.page(tid)
            if kind == "select":
                self.active = tid
                await p.bring_to_front()
                return {"tabs": await self.tab_list(), "view": await self.view(tid)}
            await p.close()
            self.tabs.pop(tid, None)
            self._tab_titles.pop(tid, None)
            if self.active == tid:
                self.active = next(iter(self.tabs), None) or await self._new_tab()
            return {"closed": tid, "tabs": await self.tab_list()}
        return {"tabs": await self.tab_list()}

    # ---------- view ----------
    # 首帧就绪：新文档提交后合成器还没出过帧时 Page.captureScreenshot 直接回 Unable to capture screenshot（同时起一批 Chromium、机器忙时必现：
    # daheng 24 个进程 navigate 后立刻截图，23/24 失败；等两个 requestAnimationFrame 后 0/24，48 个也只剩 Chromium 自己起不来的情况，见 ops/dev_browser_first_frame_repro.py）。
    # 两个 rAF = 页面已经走过一次完整的「布局 → 绘制 → 提交」。页面不可见（后台标签页）不出 rAF，直接放行；等不到就照常截，让截图自己报真错。
    _FIRST_FRAME_JS = """() => new Promise(done => {
      if (document.visibilityState !== 'visible') return done('hidden');
      requestAnimationFrame(() => requestAnimationFrame(() => done('frame')));
    })"""
    FIRST_FRAME_WAIT_S = 5.0

    async def _first_frame(self, p) -> None:
        try:
            await asyncio.wait_for(p.evaluate(self._FIRST_FRAME_JS), self.FIRST_FRAME_WAIT_S)
        except asyncio.TimeoutError:
            log.warning("云浏览器等首帧超过 %.0f 秒，照常截图", self.FIRST_FRAME_WAIT_S)
        except Exception as e:  # noqa: BLE001  页面正在跳转 / 已关闭：等不到首帧不是这一步的错，截图自己会报真实原因
            log.debug("等首帧没等成：%r", e)

    async def screenshot(self, tab: str | None = None) -> dict:
        p = self.page(tab)
        self._n += 1
        aid = f"act_{self._n:04d}"
        path = self.root / "screens" / f"{aid}.jpg"
        if low := _disk_low(self.root):
            raise ActionRefused("disk_low", low)
        await self._first_frame(p)
        await p.screenshot(path=str(path), type="jpeg", quality=60, timeout=15000)
        return {"action_id": aid, "path": str(path), "width": self.viewport["width"], "height": self.viewport["height"]}

    async def live_jpeg(self, tab: str | None = None) -> bytes:
        """查看器的截图兜底（GET /v1/browser/screenshot?action=live）：当前标签页此刻的画面。不落盘、不占 act 编号、不进任务步骤。"""
        p = self.page(tab)
        await self._first_frame(p)
        return await p.screenshot(type="jpeg", quality=55, timeout=8000)

    # 正文 innerText 会把表格单元格里的块元素拆成多行（12306 结果页一趟车散成十几行），按行重排：一行一条、单元格用 | 隔开
    _TABLE_ROWS_JS = """() => {
      const out = [];
      for (const t of document.querySelectorAll('table')) {
        if (!t.offsetParent) continue;
        const rows = [...t.rows].filter(r => r.offsetParent !== null);
        if (rows.length < 3) continue;
        for (const r of rows) {
          const cells = [...r.cells].map(c => (c.innerText || '').replace(/\\s+/g, ' ').trim());
          if (cells.some(Boolean)) out.push(cells.join(' | '));
        }
        out.push('');
      }
      return out.join('\\n').trim();
    }"""

    async def view(self, tab: str | None = None, mode: str = "auto", query: str | None = None, ref: str | None = None,
                   fields: list[str] | None = None) -> dict:
        tab = tab or self.active
        p = self.page(tab)
        try:
            await p.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        out: dict[str, Any] = {"tab": tab, "url": p.url, "title": await p.title()}
        if mode == "element":
            if not ref:
                raise ActionRefused("needs_reference", "view=element 需要 ref")
            out["element"] = await self._fields(p, ref, fields or ["text", "role", "name", "state"])
        else:
            if mode == "auto":
                try:
                    body = await p.locator("body").aria_snapshot(mode="ai", timeout=15000)
                except Exception as exc:  # noqa: BLE001  页面无障碍快照不稳定时仍尽量返回可读正文
                    out["snapshot_error"] = f"{type(exc).__name__}: {str(exc)[:240]}"
                    try:
                        body = await p.locator("body").inner_text(timeout=5000)
                    except Exception as text_exc:  # noqa: BLE001
                        body = ""
                        out["content_error"] = f"{type(text_exc).__name__}: {str(text_exc)[:240]}"
            else:
                body = await p.locator("body").inner_text(timeout=15000)
                try:
                    rows = await p.evaluate(self._TABLE_ROWS_JS)
                except Exception:  # noqa: BLE001  拿不到表格照常只给正文
                    rows = ""
                if rows:
                    body = f"【表格，每行一条，单元格用 | 隔开】\n{rows}\n【正文】\n{body}"
            body = await self._mask_own_values(p, body)
            if query:
                q = query.lower()
                body = "\n".join(grep_view(body, q, rows=mode == "auto")) or f"（没有包含 \"{query}\" 的行）"
            if len(body) > VIEW_MAX_CHARS:
                body = body[:VIEW_MAX_CHARS] + f"\n…（截断，共 {len(body)} 字；用 query 过滤）"
            out["content" if mode == "auto" else "text"] = body
        out["screenshot"] = await self.screenshot(tab)
        return out

    @staticmethod
    async def _mask_own_values(p, body: str) -> str:
        """页面快照里不带密码 / 验证码 / 证件框里已经输的值（用户接管时自己输的也一样）：换成遮罩。"""
        try:
            vals = await p.evaluate("() => [...document.querySelectorAll('input,textarea')]"
                                    f".filter(e => ({own_field_js()})(e)).map(e => (e.value || '').trim()).filter(v => v.length >= 3)")
        except Exception:  # noqa: BLE001
            return body
        for v in sorted(set(vals or []), key=len, reverse=True):
            body = body.replace(v, MASK)
        return body

    async def observe_image(self, tab: str | None, image: dict) -> dict:
        """查看保留截图或当前截图；标注使用原图坐标，裁剪缩放后回报实际映射。手机运行时复用此方法。"""
        from PIL import Image, ImageDraw

        source = image.get("source") or {}
        if source.get("result") or source.get("images"):
            return {"error": "unsupported", "detail": "尚未保留多图结果，请用 image.source.screenshot 查看已保存截图"}
        shot_id = source.get("screenshot")
        if shot_id:
            if not re.fullmatch(r"act_\d{4,}(?:_i)?", str(shot_id)):
                raise ActionRefused("needs_reference", "screenshot 必须使用工具返回的截图编号")
            shot_path = self.root / "screens" / f"{shot_id}.jpg"
            if not shot_path.is_file():
                raise ActionRefused("not_visible", f"截图 {shot_id} 不存在")
        else:
            shot = await self.screenshot(tab)
            shot_path, shot_id = Path(shot["path"]), shot["action_id"]

        with Image.open(shot_path) as original:
            img = original.convert("RGB")
        original_w, original_h = img.size
        crop = image.get("crop") or {"x": 0, "y": 0, "width": original_w, "height": original_h}
        x, y, w, h = (int(crop[k]) for k in ("x", "y", "width", "height"))
        if w <= 0 or h <= 0:
            raise ActionRefused("unsupported", "裁剪宽高必须大于零")
        x, y = max(0, min(x, original_w - 1)), max(0, min(y, original_h - 1))
        w, h = min(w, original_w - x), min(h, original_h - y)
        img = img.crop((x, y, x + w, y + h))
        scale = max(0.25, min(4.0, float(image.get("scale", 1))))
        if scale != 1:
            img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
        sx, sy = img.width / w, img.height / h

        annotations = image.get("annotations") or []
        if annotations and not source.get("screenshot"):
            raise ActionRefused("needs_reference", "标注必须指定 image.source.screenshot，使用那张原图的坐标")
        draw = ImageDraw.Draw(img)
        tally, outside, seen = 0, 0, set()
        transform = lambda point: ((float(point[0]) - x) * sx, (float(point[1]) - y) * sy)
        for ann in annotations:
            outline = [transform(p) for p in ann.get("outline") or []]
            if len(outline) >= 2:
                draw.line(outline + [outline[0]], fill="red", width=2)
            for p in ann.get("points") or []:
                px, py = transform(p)
                if not (0 <= float(p[0]) < original_w and 0 <= float(p[1]) < original_h):
                    outside += 1
                seen.add((float(p[0]), float(p[1])))
                draw.ellipse((px - 4, py - 4, px + 4, py + 4), fill="red")
                tally += 1
            if ann.get("label") and outline:
                lx, ly = outline[0]
                draw.text((max(0, lx), max(0, ly - 12)), ann["label"], fill="red")

        self._n += 1
        out_id = f"act_{self._n:04d}_i"
        out_path = self.root / "screens" / f"{out_id}.jpg"
        img.save(out_path, "JPEG", quality=85)
        return {"action_id": out_id, "source": {"screenshot": shot_id}, "path": str(out_path),
                "crop": {"x": x, "y": y, "width": w, "height": h}, "width": img.width, "height": img.height,
                "scale": scale, "annotations_tally": tally, "duplicate_points": tally - len(seen), "outside_points": outside}

    async def act_program(self, tab: str | None, source: str, timeout_ms: int = 20000) -> dict:
        """过验证专家的像素程序：隔离、断网的 Worker 只收到截图，返回原生指针步骤。"""
        import base64
        from PIL import Image

        if not source.strip():
            raise ActionRefused("unsupported", "program.source 需要定义 step(frame)")
        p = self.page(tab)
        timeout_ms = program_timeout_ms(timeout_ms, self.lease_left() if self.lease_left else None)
        frames, steps, done, held = 0, 0, False, False
        runner = await self.browser.new_context(offline=True)
        try:
            async with asyncio.timeout(timeout_ms / 1000):
                page = await runner.new_page()
                # Worker 不接触网页的 DOM、cookie 或上下文；超时会终止，即便 step() 死循环也能收尾。
                await page.evaluate("""source => {
                    const code = `let step;
                        try { step = new Function('return (' + ${JSON.stringify(source)} + ')')(); }
                        catch (_) { step = new Function(${JSON.stringify(source)} + '; return step;')(); }
                        onmessage = async ({data: frame}) => {
                            try {
                                frame.pixels = Uint8ClampedArray.from(atob(frame.data), c => c.charCodeAt(0));
                                postMessage({result: await step(frame)});
                            } catch (e) { postMessage({error: String(e)}); }
                        };`;
                    const url = URL.createObjectURL(new Blob([code], {type: 'text/javascript'}));
                    window.worker = new Worker(url);
                    URL.revokeObjectURL(url);
                    window.runFrame = (frame, ms) => new Promise((resolve, reject) => {
                        const timer = setTimeout(() => { worker.terminate(); reject(new Error('program timeout')); }, ms);
                        worker.onmessage = ({data}) => {
                            clearTimeout(timer);
                            data.error ? reject(new Error(data.error)) : resolve(data.result);
                        };
                        worker.onerror = e => { clearTimeout(timer); reject(new Error(e.message)); };
                        worker.postMessage(frame);
                    });
                }""", source)
                end = asyncio.get_running_loop().time() + timeout_ms / 1000
                for i in range(30):
                    shot = await self.screenshot(tab)
                    with Image.open(shot["path"]) as image:
                        image = image.convert("RGBA")
                        frame = {"width": image.width, "height": image.height,
                                 "data": base64.b64encode(image.tobytes()).decode(), "index": i}
                    frames += 1
                    remaining = max(1, int((end - asyncio.get_running_loop().time()) * 1000))
                    result = await page.evaluate("([frame, ms]) => runFrame(frame, ms)", [frame, remaining])
                    if not isinstance(result, dict) or not isinstance(result.get("steps", []), list):
                        raise ActionRefused("unsupported", "step(frame) 必须返回 {steps: [...], done?: boolean}")
                    for st in result.get("steps", []):
                        kind = st.get("kind")
                        if kind == "move":
                            x, y = float(st["x"]), float(st["y"])
                            if not (0 <= x < frame["width"] and 0 <= y < frame["height"]):
                                raise ActionRefused("not_visible", "program 坐标在当前截图之外")
                            await p.mouse.move(x, y)
                        elif kind == "down":
                            await p.mouse.down()
                            held = True
                        elif kind == "up":
                            if not held:
                                raise ActionRefused("pointer_not_held", "先返回 down，再返回 up")
                            await p.mouse.up()
                            held = False
                        elif kind == "wait":
                            await asyncio.sleep(max(0, min(float(st.get("ms", 0)), 5000)) / 1000)
                        else:
                            raise ActionRefused("unsupported", "program 只支持 move / down / up / wait")
                        steps += 1
                    if result.get("done"):
                        done = True
                        break
        except TimeoutError as e:
            raise ActionRefused("page_unresponsive", "program 已到超时上限；先 observe 核对动作是否生效") from e
        finally:
            await runner.close()
            if held:
                await p.mouse.up()
        return {"frames": frames, "steps": steps, "done": done}

    async def listen(self, tab: str | None, timeout_sec: int) -> dict:
        """等待页面变化(DOM/网络/URL/可见文字)或超时，返回变化摘要。timeout_sec: 1-600。"""
        if not 1 <= timeout_sec <= 600:
            raise ActionRefused("invalid_timeout", "listen timeout 必须在 1-600 秒之间")

        tab = tab or self.active
        p = self.page(tab)

        # 记录初始状态
        initial_url = p.url
        try:
            initial_title = await p.title()
            initial_text = await p.locator("body").inner_text(timeout=5000)
        except Exception:  # noqa: BLE001
            initial_title = ""
            initial_text = ""

        changes: list[str] = []
        network_events: list[dict] = []
        console_messages: list[str] = []

        # 监听网络请求
        def on_response(response):
            if response.status >= 400:
                network_events.append({"type": "error", "url": response.url, "status": response.status})
            elif response.url != initial_url and response.request.resource_type in ("document", "xhr", "fetch"):
                network_events.append({"type": "request", "url": response.url, "status": response.status})

        # 监听console消息
        def on_console(msg):
            if msg.type in ("error", "warning"):
                console_messages.append(f"{msg.type}: {msg.text[:200]}")

        p.on("response", on_response)
        p.on("console", on_console)

        # 用 Future 包装使其可取消
        monitor_future = asyncio.get_running_loop().create_future()
        self._monitor_task = monitor_future

        try:
            # 等待变化或超时
            end_time = asyncio.get_running_loop().time() + timeout_sec
            check_interval = min(2.0, timeout_sec / 10)  # 检查间隔，最多2秒

            while asyncio.get_running_loop().time() < end_time:
                # 短睡眠并检查取消
                try:
                    await asyncio.wait_for(asyncio.shield(asyncio.sleep(check_interval)), 0.5)
                except asyncio.TimeoutError:
                    pass

                # 检查任务是否被取消
                if monitor_future.cancelled():
                    break

                # 检查URL变化
                current_url = p.url
                if current_url != initial_url:
                    changes.append(f"URL 变化: {initial_url} → {current_url}")
                    break

                # 检查标题变化
                try:
                    current_title = await p.title()
                    if current_title != initial_title and current_title:
                        changes.append(f"标题变化: {initial_title[:50]} → {current_title[:50]}")
                        break
                except Exception:  # noqa: BLE001
                    pass

                # 检查可见文字变化
                try:
                    current_text = await p.locator("body").inner_text(timeout=3000)
                    if len(current_text) != len(initial_text):
                        diff = abs(len(current_text) - len(initial_text))
                        if diff > 50:  # 文字变化超过50字符才算
                            changes.append(f"页面内容变化: {'增加' if len(current_text) > len(initial_text) else '减少'} {diff} 字符")
                            break
                except Exception:  # noqa: BLE001
                    pass

                # 检查是否有网络错误或重要请求
                if network_events:
                    break

            # 整理变化摘要
            if not changes:
                if network_events:
                    error_count = sum(1 for e in network_events if e["type"] == "error")
                    if error_count:
                        changes.append(f"检测到 {error_count} 个网络错误")
                    else:
                        changes.append(f"检测到 {len(network_events)} 个网络请求")
                elif console_messages:
                    changes.append(f"控制台有 {len(console_messages)} 条消息")
                else:
                    changes.append(f"等待 {timeout_sec} 秒，页面无明显变化")

            result = {
                "tab": tab,
                "url": p.url,
                "title": await p.title(),
                "changes": changes,
                "elapsed_sec": min(timeout_sec, int(asyncio.get_running_loop().time() - (end_time - timeout_sec)))
            }

            if network_events[:5]:  # 最多返回5个网络事件
                result["network_events"] = network_events[:5]
            if console_messages[:3]:  # 最多返回3条console消息
                result["console_messages"] = console_messages[:3]

            if not monitor_future.done():
                monitor_future.set_result(result)
            return result

        except asyncio.CancelledError:
            # 如果被取消，返回提前终止的结果
            return {
                "tab": tab,
                "url": p.url,
                "title": await p.title(),
                "changes": ["listen 任务被取消"],
                "elapsed_sec": 0
            }
        finally:
            # 清理监听器
            try:
                p.remove_listener("response", on_response)
                p.remove_listener("console", on_console)
            except Exception:  # noqa: BLE001
                pass
            self._monitor_task = None

    async def _fields(self, p, ref: str, fields: list[str]) -> dict:
        loc = self._loc(p, ref)
        if await loc.count() == 0:
            raise ActionRefused("not_visible", f"引用 {ref} 已不在页面上，重新 observe")
        got: dict[str, Any] = {}
        for f in fields:
            if f == "text":
                got[f] = (await loc.inner_text())[:2000]
            elif f == "value":
                got[f] = await loc.evaluate("e => ('value' in e) ? e.value : null")
                if got[f] and await loc.evaluate(own_field_js()):
                    got[f] = MASK
            elif f == "href":
                got[f] = await loc.get_attribute("href")
            elif f == "image_url":
                got[f] = await loc.evaluate("e => e.currentSrc || e.src || null")
            elif f == "role":
                got[f] = await loc.evaluate("e => e.getAttribute('role') || e.tagName.toLowerCase()")
            elif f == "name":
                got[f] = await loc.evaluate("e => e.getAttribute('aria-label') || e.getAttribute('name') || e.innerText.slice(0,200)")
            elif f == "state":
                got[f] = await loc.evaluate("e => ({disabled: !!e.disabled, checked: !!e.checked, visible: !!(e.offsetWidth||e.offsetHeight)})")
        return got

    # ---------- act ----------
    @staticmethod
    def _loc(p, ref: str):
        if not REF.match(ref or ""):
            raise ActionRefused("needs_reference", f"引用格式不对：{ref}")
        return p.locator(f"aria-ref={ref}")

    async def _target(self, p, a: dict, need: bool = True):
        if a.get("ref"):
            loc = self._loc(p, a["ref"])
            if await loc.count():
                return loc
            if not a.get("look"):
                raise ActionRefused("not_visible", f"引用 {a['ref']} 已不在页面上，重新 observe")
        if a.get("look"):
            return await self._look(p, a["look"], a.get("within"))
        if need:
            raise ActionRefused("needs_reference", "这一步需要 ref（或 look 描述）")
        return None

    async def _look(self, p, look: str, within: str | None = None):
        """定位元素：按可见文字匹配。

        Args:
            p: Playwright page
            look: 描述文本
            within: 限定在某个 ref 内

        Returns:
            Playwright Locator

        Raises:
            ActionRefused: 找不到或模糊匹配
        """
        scope = self._loc(p, within) if within else p

        # 快速路径：文本匹配
        quoted = re.findall(r"[\"“「『']([^\"”」』']{1,80})[\"”」』']", look)  # 中英文引号都认（8b953af0 误删了中文引号）
        cands = quoted or [look.strip()]
        for text in cands:
            loc = scope.get_by_text(text, exact=False)
            n = await loc.count()
            if n == 1:
                return loc
            if n > 1:
                raise ActionRefused("ambiguous", f"\"{text}\" 匹配到 {n} 处，描述得更具体或用 ref")

        raise ActionRefused("not_visible", f"找不到 \"{look}\"；本浏览器按可见文字定位，用 ref 更可靠")

    # 提交拦截用（browser/agent.py _submit_step）：一个元素是不是按钮、是不是输入框、在不在填了字的评论框 / 表单里、是不是搜索框
    _PROBE_JS = """e => {
      const lab = el => (el.getAttribute('aria-label') || el.getAttribute('title') || (el.tagName === 'INPUT' ? el.value : '') || el.innerText || '').trim().slice(0, 80);
      const editable = el => !!el && (el.isContentEditable || el.tagName === 'TEXTAREA' ||
        (el.tagName === 'INPUT' && !/^(button|submit|reset|image|checkbox|radio|file|hidden|range|color)$/i.test(el.type || 'text')));
      const searchy = el => !!el && ((el.type || '') === 'search' || el.getAttribute('role') === 'searchbox' || !!el.closest('[role=search]') ||
        /search|搜索|搜一搜|查找/i.test([el.getAttribute('placeholder'), el.getAttribute('aria-label'), el.name, el.id].join(' ')) || /^(q|query|wd|kw|keyword)$/i.test(el.name || ''));
      const picker = el => !!el && el.tagName === 'INPUT' && (el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-autocomplete') ||
        !!el.getAttribute('list') || /^(listbox|tree|grid|dialog)$/.test(el.getAttribute('aria-haspopup') || '') ||
        /回车确认|回车选择|请(输入或)?选择|选择(城市|车站|日期|地址)|(出发|到达|目的)(地|站|城市)|日期|\bselect\b|\bchoose\b|\bpick\b/i.test([el.getAttribute('placeholder'), el.getAttribute('aria-label'), el.getAttribute('title')].join(' ')));
      const filled = box => !!box && [...box.querySelectorAll('textarea,[contenteditable=""],[contenteditable=true],input')]
        .some(x => editable(x) && !searchy(x) && !picker(x) && ((x.isContentEditable ? x.innerText : x.value) || '').trim().length > 0);
      const btn = e.closest('button,[role=button],input[type=submit],input[type=image],a');
      const form = e.closest('form');
      let box = form, up = e;
      for (let i = 0; !box && up && i < 6; i++) { up = up.parentElement; if (up && up.querySelector('textarea,[contenteditable=""],[contenteditable=true]')) box = up; }
      return { label: lab(btn || e), button: !!btn && btn.tagName !== 'A', submit: !!btn && (btn.type === 'submit' || btn.type === 'image') && !!form,
               editable: editable(e), multiline: !!e && (e.tagName === 'TEXTAREA' || e.isContentEditable), search: searchy(e) || (!!form && form.getAttribute('role') === 'search'), picker: picker(e),
               in_form: !!form, composer: filled(box), composer_box: !!box,
               value: editable(e) && ((e.isContentEditable ? e.innerText : e.value) || '').trim().length > 0 };
    }"""

    async def submit_probe(self, tab: str | None, step: dict, pointer: dict | None = None) -> dict | None:
        """提交拦截要看的元素信息：有 ref / look 看那个元素；按键看当前焦点；mouse_up 看鼠标当前位置（pointer：{x,y}）。取不到返回 None。"""
        try:
            p = self.page(tab or self.active)
            k = step.get("kind")
            if k == "mouse_up" or (k == "mouse_down" and not step.get("look")):
                if not pointer:
                    return None
                h = await p.evaluate_handle("([x, y]) => document.elementFromPoint(x, y)", [pointer["x"], pointer["y"]])
                el = h.as_element()
                return await el.evaluate(self._PROBE_JS) if el else None
            loc = await self._target(p, step, need=False) if (step.get("ref") or step.get("look")) else None
            if loc is None:
                if k != "press":
                    return None
                h = await p.evaluate_handle("() => document.activeElement")
                el = h.as_element()
                return await el.evaluate(self._PROBE_JS) if el else None
            return await loc.first.evaluate(self._PROBE_JS)
        except Exception:  # noqa: BLE001
            return None

    async def account_of(self, tab: str | None, step: dict) -> str | None:
        """注册按钮所在表单里填的手机号或邮箱（手机号中间打码）；取不到回 None。"""
        try:
            loc = await self._target(self.page(tab or self.active), step, need=False)
            if loc is None:
                return None
            vals = await loc.first.evaluate("""e => {
              const btn = e.closest('button,[role=button],input[type=submit],a') || e;
              let box = btn.closest('form'), up = btn;
              for (let i = 0; !box && up && i < 6; i++) { up = up.parentElement; if (up && up.querySelectorAll('input').length > 1) box = up; }
              if (!box) return [];
              return [...box.querySelectorAll('input')].filter(x => (x.type || 'text').toLowerCase() !== 'password' && x.value)
                .map(x => x.value.trim()).slice(0, 20);
            }""")
        except Exception:  # noqa: BLE001
            return None
        return account_id(vals or [])

    async def pointer_of(self, tab: str | None, step: dict) -> dict | None:
        """hold / mouse_down / mouse_move 的 look 目标中心点（mouse_up 拦截用），取不到返回 None。"""
        try:
            box = await (await self._look(self.page(tab or self.active), step.get("look") or "", step.get("within"))).bounding_box()
            return {"x": box["x"] + box["width"] / 2, "y": box["y"] + box["height"] / 2} if box else None
        except Exception:  # noqa: BLE001
            return None

    async def act(self, a: dict) -> dict:
        tab = a.get("tab") or self.active
        p = self.page(tab)
        results: list[dict] = []
        before = len(self.context.pages)
        for i, step in enumerate(a.get("actions") or []):
            kind = step.get("kind")
            if self.user_controls():
                results.append({"index": i, "kind": kind, "status": "refused", "reason": "user_took_over",
                                "detail": "用户操作了浏览器，这一步和后面的动作都没执行"})
                break
            if kind == "program":
                try:
                    pr = await self.act_program(tab, step.get("source", ""), step.get("timeout_ms", 20000))
                    results.append({"index": i, "kind": kind, "status": "done", **pr})
                except ActionRefused as e:
                    results.append({"index": i, "kind": kind, "status": "refused", "reason": e.reason, "detail": e.detail, **e.extra})
                    break
                except Exception as e:  # noqa: BLE001  既有异常边界，吞错数量由 ratchet_swallow 限制
                    results.append({"index": i, "kind": kind, "status": "refused", **self._classify(e)})
                    break
                continue
            try:
                await self._step(p, {**step, "own_code_ok": bool(a.get("own_code_ok"))})
                results.append({"index": i, "kind": kind, "status": "done"})
            except ActionRefused as e:
                results.append({"index": i, "kind": kind, "status": "refused", "reason": e.reason, "detail": e.detail, **e.extra})
                break
            except Exception as e:  # noqa: BLE001
                results.append({"index": i, "kind": kind, "status": "refused", **self._classify(e)})
                break
            if kind in ("navigate", "back", "forward", "reload"):
                continue
            if len(self.context.pages) != before:
                break
        try:
            await p.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:  # noqa: BLE001
            pass
        out: dict[str, Any] = {"results": results}
        pages = self.context.pages
        new = [pg for pg in pages if pg not in self.tabs.values()]
        for pg in new:  # 动作打开了新 tab
            tid = f"t{len(self.tabs) + 1}"
            self.tabs[tid] = pg
            out["opened_tab"] = tid
            self.active = tid
        out["view"] = await self.view(out.get("opened_tab") or tab)
        return out

    @staticmethod
    def _classify(e: Exception) -> dict:
        s = str(e)
        if "intercepts pointer events" in s:
            m = re.findall(r"(<[^\n]{1,160}?>)(?:[^\n]*?) (?:from [^\n]*? subtree )?intercepts pointer events", s)
            who = f"被 {m[-1]} 挡住" if m else "被别的元素挡住"
            return {"reason": "covered", "detail": f"{who}（多半是没收起的下拉候选、日历或弹窗）。要选的就在弹层里就直接点那一项；"
                                                   "否则先 press Escape 或点页面空白处收起，再 observe 拿新 ref 重点。"}
        if "not enabled" in s or "disabled" in s:
            return {"reason": "disabled", "detail": s[:300]}
        if "not visible" in s or "outside of the viewport" in s:
            return {"reason": "not_visible", "detail": s[:300]}
        if "Timeout" in type(e).__name__ or "Timeout" in s:
            return {"reason": "page_unresponsive", "detail": "页面没有及时响应，动作可能已生效：先 observe 再决定是否重复"}
        if "page_busy" in s.lower() or "target busy" in s.lower():
            return {"reason": "page_busy", "detail": s[:300]}
        if "entry_unsupported" in s.lower():
            return {"reason": "entry_unsupported", "detail": s[:300]}
        if "picker" in s.lower() and ("unavailable" in s.lower() or "not available" in s.lower()):
            return {"reason": "picker_unavailable", "detail": s[:300]}
        if "pointer_not_held" in s.lower() or "no mouse button" in s.lower():
            return {"reason": "pointer_not_held", "detail": s[:300]}
        # site_in_use 不适用（Familiar 单实例，没有多个浏览器任务共用站点的场景）
        return {"reason": "error", "detail": f"{type(e).__name__}: {s[:300]}"}

    @staticmethod
    async def _refuse_own_field(loc, s: dict) -> None:
        """要填 / 打字的框是只由用户本人输的（OWN_FIELD_JS）：拒绝，reason=user_only_field，field 说是哪种。"""
        try:
            own = await (loc.first if hasattr(loc, "first") else loc).evaluate(own_field_js())
        except Exception:  # noqa: BLE001  判断不了按普通框处理，后面的填写自己会报元素问题
            return
        if not own or (own == "code" and s.get("own_code_ok")):
            return
        raise ActionRefused("user_only_field", f"这是{OWN_FIELD_NAMES[own]}框，由用户本人在页面上输，Familiar 不代输", field=own)

    async def _step(self, p, s: dict) -> None:
        k = s.get("kind")
        t = 15000
        if k == "navigate":
            url = s.get("url") or ""
            if not re.match(r"^https?://", url):
                raise ActionRefused("bad_url", "navigate 只接受 http(s) 地址")
            await p.goto(url, wait_until="domcontentloaded", timeout=45000)
        elif k == "back":
            await p.go_back(timeout=t)
        elif k == "forward":
            await p.go_forward(timeout=t)
        elif k == "reload":
            await p.reload(timeout=t)
        elif k == "click":
            loc = await self._target(p, s)
            await loc.click(button=s.get("button") or "left", click_count=int(s.get("count") or 1), timeout=t)
        elif k == "fill":
            loc = await self._target(p, s)
            await self._refuse_own_field(loc, s)
            text = str(s.get("text") or "")
            if s.get("mode") == "append":
                await loc.click(timeout=t)
                await p.keyboard.press("End")
                await (loc.press_sequentially(text, delay=30) if s.get("entry") == "typing" else p.keyboard.insert_text(text))
            elif s.get("entry") == "typing":
                await loc.fill("", timeout=t)
                await loc.press_sequentially(text, delay=30, timeout=t * 4)
            elif s.get("entry") == "paste":
                await loc.fill("", timeout=t)
                await loc.focus()
                await p.keyboard.insert_text(text)
            else:
                await loc.fill(text, timeout=t)
            if s.get("picker") and s.get("mode") != "append":
                await loc.press("End", timeout=t)
        elif k == "set_checked":
            await (await self._target(p, s)).set_checked(bool(s.get("checked", True)), timeout=t)
        elif k == "select":
            await (await self._target(p, s)).select_option(value=str(s.get("value") or ""), timeout=t)
        elif k == "press":
            key = str(s.get("key") or "")
            mods = list(s.get("modifiers") or [])
            if key not in KEYS and len(key) != 1:
                raise ActionRefused("bad_key", f"key 只能是单个字符或 {sorted(KEYS)}；组合键放 modifiers")
            if key.lower() in BLOCKED_CHORDS and ({"Control", "Meta"} & set(mods)):
                raise ActionRefused("unsupported", "Control/Meta + C/V/X 不可用")
            combo = "+".join([*mods, key])
            typing = len(key) == 1 and not ({"Control", "Meta", "Alt"} & set(mods))
            if s.get("ref"):
                loc = await self._target(p, s)
                if typing:
                    await self._refuse_own_field(loc, s)
                await loc.press(combo, timeout=t)
            else:
                if typing:
                    h = await p.evaluate_handle("() => document.activeElement")
                    el = h.as_element()
                    if el is not None:
                        await self._refuse_own_field(el, s)
                await p.keyboard.press(combo)
        elif k == "scroll":
            d = s.get("direction") or "down"
            pages = float(s.get("pages") or 1)
            dx = {"left": -1, "right": 1}.get(d, 0) * self.viewport["width"] * pages
            dy = {"up": -1, "down": 1}.get(d, 0) * self.viewport["height"] * 0.8 * pages
            loc = await self._target(p, s, need=False)
            if loc is not None:
                await loc.hover(timeout=t)
            await p.mouse.wheel(dx, dy)
            await asyncio.sleep(0.3)
        elif k == "hover":
            await (await self._target(p, s)).hover(timeout=t)
        elif k == "drag":
            src = await self._look(p, s.get("from_look") or "", s.get("from_within"))
            dst = await self._look(p, s.get("to_look") or "", s.get("to_within"))
            await src.drag_to(dst, timeout=t)
        elif k == "hold":
            loc = await self._look(p, s.get("look") or "", s.get("within"))
            box = await loc.bounding_box()
            if not box:
                raise ActionRefused("not_visible", "目标没有可见区域")
            await p.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            await p.mouse.down()
            await asyncio.sleep(min(int(s.get("duration_ms") or 1000), 15000) / 1000)
            await p.mouse.up()
        elif k in ("mouse_down", "mouse_move"):
            if s.get("look"):
                box = await (await self._look(p, s["look"], s.get("within"))).bounding_box()
                if not box:
                    raise ActionRefused("not_visible", "目标没有可见区域")
                await p.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            elif k == "mouse_move":
                raise ActionRefused("pointer_hold_unsupported", "本浏览器的 mouse_move 只接受 look；拖动用 drag")
            if k == "mouse_down":
                await p.mouse.down()
        elif k == "mouse_up":
            await p.mouse.up()
        elif k == "wait":
            cond = s.get("condition") or "visible"
            to = min(int(s.get("timeout_ms") or 10000), 60000)
            if s.get("ref"):
                await self._loc(p, s["ref"]).wait_for(state=cond, timeout=to)
            elif s.get("text"):
                await p.get_by_text(str(s["text"])).first.wait_for(state=cond, timeout=to)
            else:
                await asyncio.sleep(to / 1000)
        elif k == "program":
            # program 在 act_program 里处理，_step 里遇到直接跳过（由 act 方法单独处理）
            pass
        else:
            raise ActionRefused("unsupported", f"不支持的动作 {k}")

    # ---------- file chooser interception ----------
    # 页面上挂了 filechooser 监听，Playwright 就会拦下 Chromium 原生对话框（不会弹出 heyi 上的文件系统）。
    # 拦下的选择框暂存在这里：用户接管时由 manager 通知客户端从自己设备选文件，再 set_files 填进去；agent 控制时直接丢弃
    # （agent 传文件走 files(upload) 的 set_input_files，不经过选择框）。
    def _on_file_chooser(self, fc) -> None:
        self._pending_file_chooser = fc
        if self.on_file_chooser:
            self.on_file_chooser(fc)

    @property
    def file_chooser(self) -> Any | None:
        fc = self._pending_file_chooser
        if fc is not None and fc.page.is_closed():
            self._pending_file_chooser = fc = None
        return fc

    def drop_file_chooser(self) -> None:
        self._pending_file_chooser = None

    async def fill_file_chooser(self, paths: list[str]) -> dict:
        """用暂存的选择框把文件填进网页（一次性，填完就清掉）。paths 是本机绝对路径。"""
        fc = self.file_chooser
        if fc is None:
            raise ActionRefused("no_file_chooser", "当前没有等待文件的选择框")
        if len(paths) > 1 and not fc.is_multiple():
            raise ActionRefused("single_file", "这个上传框只收一个文件")
        self._pending_file_chooser = None
        await fc.set_files(paths, timeout=15000)
        return {"outcome": "uploaded", "count": len(paths)}

    # ---------- files ----------
    async def _on_download(self, d) -> None:
        job = self._dl_jobs.get(d)
        if job is None:
            job = self._dl_jobs[d] = asyncio.ensure_future(self._save_download(d))
        await asyncio.shield(job)

    async def _save_download(self, d) -> None:
        name = re.sub(r"[^\w.\-]+", "_", d.suggested_filename or "download")[:120]
        path = self.root / "downloads" / f"{uuid.uuid4().hex[:6]}_{name}"
        if low := _disk_low(self.root):
            log.warning("download %s skipped: %s", name, low)
            await d.cancel()
            return
        try:
            await d.save_as(str(path))
        except Exception as ex:  # noqa: BLE001  下载被取消 / 网络断：不登记，不影响别的下载
            log.warning("download %s failed: %r", name, ex)
            return
        if not _size_ok(path):
            log.warning("download %s over %d bytes, dropped", name, MAX_DOWNLOAD_BYTES)
            return
        self._add_download({"file": str(path), "name": name, "url": d.url})

    def _add_download(self, item: dict) -> None:
        self.downloads.append(item)
        if self.on_download_done:
            try:
                self.on_download_done(item)
            except Exception as ex:  # noqa: BLE001
                log.warning("on_download_done: %r", ex)

    async def files(self, a: dict, granted: dict[str, Path]) -> dict:
        p = self.page(a.get("tab"))
        kind = a.get("kind")
        if kind == "upload":
            ids = a.get("files") or []
            miss = [i for i in ids if i not in granted]
            if not ids or miss:
                raise ActionRefused("not_granted", f"这些文件没有授权给本任务：{miss or '（空）'}；可用 {list(granted)}")
            loc = await self._target(p, {"ref": a.get("target")})
            await loc.set_input_files([str(granted[i]) for i in ids], timeout=15000)
            return {"outcome": "uploaded", "files": ids}
        if kind == "download":
            n = len(self.downloads)
            if a.get("target"):
                async with p.expect_download(timeout=60000) as info:
                    await (await self._target(p, {"ref": a["target"]})).click(timeout=15000)
                await self._on_download(await info.value)
                if len(self.downloads) == n:
                    raise ActionRefused("download_failed", _disk_low(self.root) or "下载没有完成（被取消、网络中断或文件太大），可以再点一次")
            else:
                resp = await p.context.request.get(p.url)
                name = re.sub(r"[^\w.\-]+", "_", p.url.rsplit("/", 1)[-1] or "page")[:120]
                path = self.root / "downloads" / f"{uuid.uuid4().hex[:6]}_{name}"
                if low := _disk_low(self.root):
                    raise ActionRefused("disk_low", low)
                body = await resp.body()
                if len(body) > MAX_DOWNLOAD_BYTES:
                    raise ActionRefused("too_large", f"文件超过 {MAX_DOWNLOAD_BYTES // 1024 // 1024} MB，没有下载")
                path.write_bytes(body)
                self._add_download({"file": str(path), "name": name, "url": p.url})
            return {"outcome": "downloaded", "downloads": self.downloads[n:]}
        if kind == "pdf":
            path = self.root / "downloads" / f"{uuid.uuid4().hex[:6]}_page.pdf"
            try:
                await p.pdf(path=str(path), prefer_css_page_size=bool(a.get("prefer_css_page_size")))
            except Exception as e:  # headful Chromium 不支持 page.pdf
                raise ActionRefused("unsupported", f"这个浏览器模式不能存 PDF：{type(e).__name__}") from e
            self._add_download({"file": str(path), "name": path.name, "url": p.url})
            return {"outcome": "saved", "downloads": [self.downloads[-1]]}
        raise ActionRefused("unsupported", f"files.kind 只能是 upload/download/pdf：{kind}")

    async def save_state(self, path: Path) -> None:
        """把这个窗口的登录态合并写回档案（profile_state.save）：同一档案别的窗口登的号不被冲掉。"""
        if self.context:
            from . import profile_state

            cur = await self.context.storage_state()
            profile_state.save(path, self.profile_base, cur)
            self.profile_base = cur

    async def close(self) -> None:
        # 先取消任何监控任务再关闭浏览器，避免 close 过程触发 listen/observe 误报
        if self._monitor_task and not self._monitor_task.done():
            self._monitor_task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(self._monitor_task), 2)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        if self.cast:
            try:
                await asyncio.wait_for(self.cast.close(), 5)
            except Exception as e:  # noqa: BLE001
                log.debug("cast close: %r", e)
        errors: list[Exception] = []
        for step in (lambda: self.context and self.context.close(), lambda: self.browser and self.browser.close(), lambda: self.pw and self.pw.stop()):
            try:
                c = step()
                if c:
                    await asyncio.wait_for(c, 15)
            except Exception as e:  # noqa: BLE001
                errors.append(e)
                log.debug("close: %r", e)
        if errors:
            raise RuntimeError("浏览器关闭未确认") from errors[0]
        self.context = self.browser = self.pw = None
        if self.clipboard:
            await self.clipboard.close()
            self.clipboard = None
        if self.display:
            await self.display.stop()
            self.display = None
        if self.gate:
            await self.gate.close()
            self.gate = None
        _live.discard(self)

    def kill(self) -> list[int]:
        """close 关不掉（卡住、超时）时的最后一手：这个窗口起的进程——Playwright driver 连同它下面的 Chromium、虚拟显示那几个——
        整棵树直接 SIGKILL，不等、不存档案。同步的，Core 关停到点时从定时器线程里也能调。返回发过信号的 pid。"""
        from ..runtime.shutdown import kill_tree

        roots = [p.pid for p in (self.display.procs if self.display else []) if p.returncode is None]
        # Playwright 没有公开 driver 的 pid：从连接的管道传输上取（取不到就只杀显示那几个，driver 随 Core 退出时管道关闭自己退）
        drv = getattr(getattr(getattr(getattr(self.pw, "_impl_obj", None), "_connection", None), "_transport", None), "_proc", None)
        if drv is not None and getattr(drv, "returncode", None) is None and getattr(drv, "pid", None):
            roots.append(drv.pid)
        return kill_tree(roots)  # 只发停止信号；引用和显示槽位由实际 close/stop 归还


def kill_live() -> list[int]:
    """本进程里所有还没关掉的浏览器窗口（含启动到一半的）直接杀进程树。Core 关停超时用。"""
    killed: list[int] = []
    for rt in list(_live):
        try:
            killed += rt.kill()
        except Exception as e:  # noqa: BLE001
            log.warning("kill %s: %r", rt.task_id, e)
    return killed


class _PortBases:
    """运行环境残留扫描要的三个端口基数（runtime.reconcile.register_scanner 的 spec）。"""

    @staticmethod
    def display_base() -> int:
        return display_base()

    @staticmethod
    def vnc_base() -> int:
        return vnc_base()

    @staticmethod
    def ws_base() -> int:
        return ws_base()


def register_callbacks() -> None:
    """把浏览器登记进低层的登记口：显示槽位计数、残留扫描端口基数、强退前杀窗口进程（App 装配时由 layer_wiring 调一次，同名重复登记覆盖）。"""
    from ..runtime import shutdown
    from ..runtime import pools, reconcile

    pools.register_counter("browser_slots", lambda: len(_slots))
    reconcile.register_scanner("browser", _PortBases())
    shutdown.on_exit(kill_live)


if __name__ == "__main__" and sys.argv[1:2] == ["--bwrap-exec"]:
    sys.exit(_bwrap_exec(sys.argv[2:]))
