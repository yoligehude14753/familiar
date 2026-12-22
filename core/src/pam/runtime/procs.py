# exec 工具的执行与后台进程管理（逆向 H1：muse.exec 的 yield_ms——前台等到 yield_ms，没跑完就转后台，结果自动回到会话，不要重跑）。
# 前台结果 {exit_code, cwd, output, truncated, limit_note?（撞了 [exec] 限额时的说明，rlimits.note）}；转后台 {status: running_in_background, proc_id, pid}；后台跑完以隐藏 handoff 回流（同子 agent）。
# 输出直接追加写进 <数据目录>/work/out/<进程编号>.log（OutFile，单文件上限 OUT_FILE_MAX，超了截头），进程内存里不留缓冲；poll / log / 结果读文件尾，结果里带 output_path；keep_stdin=True 时保留 stdin 管道供 write_stdin。exec.list/poll/log/write_stdin/kill 用 list/poll/log/write_stdin/kill。
# 用法：await app.procs.run(sid, command, cwd, yield_ms)；app.procs.poll(sid, proc_id)；app.procs.pending(sid)；await app.procs.wait(sid)
# 环境（A3）：起命令只走 launch_env —— 前台按 child_env（白名单 + allow_vars + B5c 的密文租约），后台（yield_ms<=0 / nohup / setsid / 结尾 &）
# 不给 PAM_SECRET_*、也不继承 SAFE_ENV 之外的父环境：后台活得比这次工具调用久，真值不能跟着它走。
# Windows 本机核（win-solo）：用 PowerShell 跑、taskkill 结束整棵进程树、不进沙箱，其余规则同 Mac（DEC-148，照 Cursor 在 Windows 上的做法）。
from __future__ import annotations

import asyncio
import logging
import base64
import glob
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import respath, diskspace, handoff, oscompat, toolfail, toolresult
from ..guard import credpaths, rlimits, subproc
from ..mesh.connector_proxy import ConnectorProxy
from ..store.db import new_id, now
from ..store.events import SUBAGENTS_UPDATED
from . import vars as vars_
from ..store.workspace import version_note
from ..jobs import bg, vocab

if TYPE_CHECKING:
    from ..app import App


def _cur_tier() -> int | None:
    """派这条后台命令的那一轮在模型门里的档（model_gate.priority）。只存在内存里：重启后从库里恢复的没有，交回按交办（不降档）。"""
    from ..model import model_gate

    return model_gate.priority()


BG_MAX_S = 1800  # 后台最长跑多久
OUT_TAIL = 12000
MAX_YIELD_MS = 300_000
FG_MARGIN_S = 15  # 前台最多等到工具时限前这么多秒就转后台（T-027：yield_ms 比 [agent] tool_timeout_s 长时不被整体超时杀掉）
OUT_FILE_MAX = 16 * 1024 * 1024  # 单个输出文件最多这么大，超了截头保留尾部
TAIL_BYTES = OUT_TAIL * 4  # 读文件尾的窗口：UTF-8 一个字最多 4 字节，够凑满 OUT_TAIL 个字
FINISHED_KEEP = 200  # 内存里最多留这么多条「已结束且已交回」的后台命令（库里的行照旧留 7 天）；更早的从 items 里去掉，长期运行不无限涨
POLL_MAX = 12000  # poll 一次最多回多少字符
POLL_BYTES = POLL_MAX * 4
PW_PROFILE_GLOB: str | None = None  # None = 取 reconcile.tmp_root()（认 TMPDIR，不写死 /tmp）下的 playwright_chromiumdev_profile-*；测试可覆盖
PW_PROFILE_FRESH_S = 120.0  # 刚建不到这么久的 profile 不删：Playwright 先建目录、过一会儿才起进程
PW_PROFILE_KEEP = 10  # exec 结束后只留最新这么多个 Playwright 临时 profile
CLIENT_DIR = str(respath.pkg_file("connector_bin"))
WINDOWS = oscompat.WINDOWS
# Windows 子进程环境里要留的系统变量：少了 SYSTEMROOT 等，PowerShell、Python、git 都起不来
WIN_ENV_KEEP = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
                "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "PSMODULEPATH", "PROCESSOR_ARCHITECTURE",
                "NUMBER_OF_PROCESSORS", "OS", "USERNAME", "USERDOMAIN", "COMPUTERNAME")
# 输出按 UTF-8 回（Windows 默认是系统代码页，中文会乱码）；命令失败时退出码照原样带回，cmdlet 报错算 1
# 写文件也要 UTF-8：Windows PowerShell 5.1 的 `>` / Out-File 默认写 UTF-16LE，Set-Content / Add-Content 默认写本地代码页（GBK），Export-Csv 写 ASCII，
# 命令写出来的中文文件再被 Python / file.read 按 UTF-8 读就是乱码；pwsh 7 本来就是无 BOM 的 UTF-8，这几项设了也一样。
PS_HEAD = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;$OutputEncoding=[Text.Encoding]::UTF8;$ProgressPreference='SilentlyContinue';"
           "foreach($__c in 'Out-File','Set-Content','Add-Content','Export-Csv'){$PSDefaultParameterValues[$__c+':Encoding']='utf8'}\n")
PS_TAIL = "\n$__pam_ok=$?;if(-not $__pam_ok){if($LASTEXITCODE){exit $LASTEXITCODE};exit 1}"
# 用环境变量设 0 就关掉的保护：命令沙箱、命令和浏览器的资源限额、浏览器外层 bwrap、Chromium 自己的沙箱
SANDBOX_SWITCHES = ("PAM_EXEC_BWRAP", "PAM_RESOURCE_LIMITS", "PAM_BROWSER_BWRAP", "PAM_BROWSER_SANDBOX")
# 也是关保护的开关，原先没人上报；和上面四个一起统计（设计文档 N4）
SANDBOX_SWITCHES_EXTRA = ("PAM_BROWSER_LAN_GUARD",)


def end_key(item: dict) -> str:
    """一条后台命令的结局（统一词 + reason_code）→ 交回文案用的键：finished / killed / cancelled / interrupted。"""
    code = item.get("reason_code")
    if item.get("status") == "succeeded":
        return "finished"
    return code if code in ("killed", "interrupted") else str(item.get("status") or "")


def sandbox_off() -> list[str]:
    """被环境变量关掉的沙箱 / 限额开关（如 ["PAM_EXEC_BWRAP=0"]）；全开着返回 []。启动日志和 core.status 都用它，不让保护被静默关掉。"""
    keys = (*SANDBOX_SWITCHES, *SANDBOX_SWITCHES_EXTRA)
    return [f"{k}=0" for k in keys if os.environ.get(k, "1") == "0"]


def powershell() -> str:
    """先 PowerShell 7（pwsh），再 Windows PowerShell，最后系统目录里自带的那份（同 Cursor 的找法）。"""
    for name in ("pwsh", "powershell"):
        if p := shutil.which(name):
            return p
    return os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


def shell_argv(command: str) -> list[str]:
    """跑一条命令的 shell：Windows 用 PowerShell，命令以 base64 交给 -Command（不用处理引号转义），其余 /bin/sh -c。
    不用 -EncodedCommand：它把 stderr 序列化成 CLIXML（#< CLIXML <Objs …>），报错信息到模型手里是一团 XML。"""
    if not WINDOWS:
        return ["/bin/sh", "-c", command]
    enc = base64.b64encode((PS_HEAD + command + PS_TAIL).encode("utf-8")).decode()
    run = f"& ([scriptblock]::Create([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{enc}'))))"
    return [powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", run]


def disk_low(min_gb: float, path: str = "/", *more: str) -> str:
    """几块盘（根分区，再加上数据目录所在的）里有一块剩余低于 min_gb 时返回错误说明，否则空串（磁盘护栏：新开浏览器窗口、新起 exec 前查）。"""
    for p in (path, *more):
        try:
            free = shutil.disk_usage(p).free / 1024**3
        except OSError:
            continue
        if free < min_gb:
            return f"磁盘空间不足：{p} 只剩 {free:.1f}G，低于下限 {min_gb:g}G，先清理再试"
    return ""


def _mine(d: str) -> bool:
    """共用临时目录里只动自己用户建的真目录：符号链接、别的用户的目录不碰。"""
    try:
        st = os.lstat(d)
    except OSError:
        return False
    import stat

    return stat.S_ISDIR(st.st_mode) and (WINDOWS or st.st_uid == oscompat.current_uid())


def prune_pw_profiles(keep: int = PW_PROFILE_KEEP) -> None:
    """删掉超出 keep 个的旧 Playwright 临时 profile（按修改时间，留最新的）。

    /tmp 是整台机器共用的：同一台机器上别的 Core / 别的测试进程正在用的 profile 也匹配这个通配。只按「最新 keep 个」删，会把别人正在起、正在跑的 Chromium 的
    档案目录删掉（Chromium 报 Failed to create SingletonLock: 没有那个文件或目录而起不来；daheng 上同时起 48 个 Chromium 并有别的进程在清理时 4/48 起不来，
    清理停掉后 0/48）。所以排除两类：有进程命令行里还带着 --user-data-dir=<它> 的（在用），和刚建不久的（Playwright 先建目录、稍后才起进程，这段空窗里 ps 看不到）。
    """
    from . import procinfo
    from .reconcile import PW_PROFILE_NAME, tmp_root

    pattern = PW_PROFILE_GLOB or str(tmp_root() / PW_PROFILE_NAME)
    dirs = sorted((d for d in glob.glob(pattern) if _mine(d)), key=lambda d: os.path.getmtime(d) if os.path.exists(d) else 0, reverse=True)
    stale = dirs[keep:]
    if not stale:
        return
    in_use = {r.profile_dir for r in procinfo.snapshot() if r.profile_dir}
    now_ = time.time()
    for d in stale:
        if d in in_use:
            continue
        try:
            if now_ - os.path.getmtime(d) < PW_PROFILE_FRESH_S:
                continue
        except OSError:
            continue
        oscompat.rmtree(d, ignore_errors=True)


def _spawn_opts() -> dict:
    """独立进程组（_halt 整组结束）；Windows 上还不弹控制台窗口（Core 自己在后台没有控制台）。"""
    return oscompat.detach_kwargs()


# ---------------- 起命令的环境：前台给租约，后台一个字都不给（A3） ----------------
# B5c 把密文真值收在「领到租约的那个 task」上（oscompat.SecretLease）：作用域里 await 期间起的别的 task 拿不到。
# 漏掉的是 procs.run 自己起的那条命令——它就是当前 task 的子进程，租约照给；可命令一旦是后台的（yield_ms 到了还没跑完、
# 调用方压根不要前台等待、或者命令自己 nohup 出去了），它活得比这次工具调用久，env 在 spawn 那一刻就抄走了，事后撤不掉。
# 所以起命令时按前台 / 后台分两种环境：前台照旧走 child_env（白名单 + allow_vars + 租约），
# 后台不给 PAM_SECRET_*、也不认 allow_vars（SAFE_ENV 之外的父环境一律不继承），只留调用方显式给的 env
# （工作区 PATH / HOME / PAM_WORKSPACE / 连接器代调 token —— 这些是 procs.env() 给的，两种模式都要）。
BG_MARKS = (
    r"(?:^|[;&|(]\s*)nohup\b",  # nohup 自己就把命令放到后台
    r"(?:^|[;&|(]\s*)setsid\b",
    r"(?:^|[;&|(]\s*)disown\b",
    r"\bsystemd-run\b",
    r"\blaunchctl\s+(?:load|submit|bootstrap|kickstart)\b",
    r"\bsupervisord\b",
    r"\btmux\s+(?:new-session|new|start)\b",
    r"\bscreen\s+-[dDmR]",
    r"(?<![&])&(?![&>])\s*(?:#.*)?$",  # 结尾单个 &（后台作业）：&& / &> 不算
)
_BG_RE = tuple(re.compile(p, re.M) for p in BG_MARKS)


def backgrounded(command: str) -> bool:
    """命令自己就把自己放后台（nohup / setsid / disown / tmux / screen / launchctl / 结尾的 &）：按后台算环境。"""
    return any(r.search(str(command or "")) for r in _BG_RE)


def wants_background(command: str, yield_ms: int | None = None, background: bool | None = None) -> bool:
    """这条命令按不按后台算：显式 background= 最优先；yield_ms<=0 = 调用方不要前台等待（一起来就是后台）；否则看命令形状。"""
    if background is not None:
        return bool(background)
    if yield_ms is not None and int(yield_ms) <= 0:
        return True
    return backgrounded(command)


def launch_env(env: "dict | None" = None, *, background: bool = False,
               allow_vars: "tuple[str, ...] | list[str]" = ()) -> dict:  # allow_vars 默认 () = 白名单之外一个变量都不透传（比非空更严，A3 新参数，category=stricter-default，登记在 ops/ci/sensitive_default_baseline.json）
    """**起命令的唯一环境出口**（A3）：procs.py 里每条启动路径都过这里，别处不许直接调 oscompat.child_env。

    前台（background=False）：child_env(env, allow_vars=...)——安全基础变量白名单 + 调用方要的变量 + 这次执行链的密文租约（B5c）。
    后台（background=True）：child_env(env, allow_secrets=False)，再显式剔一遍 PAM_SECRET_*——后台进程活得比这次调用久，
    真值不能跟着它走；allow_vars 一个都不带（SAFE_ENV 之外的父环境不继承），调用方显式给的 env 照旧生效。"""
    if not background:
        return oscompat.child_env(env, allow_vars=allow_vars)
    out = oscompat.child_env(env, allow_secrets=False)  # 里面已经剔过一次，这里再按名字显式扫一遍
    return {k: v for k, v in out.items() if not str(k).startswith(oscompat.SECRET_ENV_PREFIX)}


def _lit(value) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


darwin_nested = credpaths.darwin_nested  # 探针在 credpaths 里：procs 里每个 spawn 都必须过 launch_env，检测不该自己起进程


def darwin_profile(ws: Path | None, deny: list[str], home: Path | None = None) -> str:
    """sandbox-exec 配置。ws=None：不限写（Mac 节点上的命令，Swift 端同式）；否则只写 ws 和临时目录。凭证与 deny 里的路径读写都拒。"""
    paths, rx = credpaths.sandbox_deny(home, deny)
    tmp = [os.path.realpath(x) for x in ("/tmp", os.environ.get("TMPDIR") or "/tmp")]
    write = ("(allow file-write*)" if ws is None else
             "(allow file-write* " + " ".join(f"(subpath {_lit(x)})" for x in dict.fromkeys([str(ws), *tmp, "/private/tmp", "/private/var/folders"]))
             + ' (literal "/dev/null") (regex #"^/dev/tty"))')
    rules = " ".join([f"(subpath {_lit(p)})" for p in paths] + [f'(regex #"{r}")' for r in rx])
    return ("(version 1) (deny default) (allow process*) (allow sysctl-read) (allow file-read*) " + write +
            " (allow network*) (allow mach-lookup) (allow ipc-posix-shm) (allow signal (target self)) "
            f"(deny file-read* file-write* {rules})")


class OutFile(subproc.FileSink):
    """一个后台命令的输出文件：只追加，不留内存缓冲。total = 累计写入字节数，head = 文件起点对应的累计偏移（头部被截掉了多少）。
    超过 max_bytes 就截头：把尾部的 3/4 写进新文件、原子换上（读的人要么看到旧的要么看到新的）。文件已存在就接着用（重启后读旧输出）。"""

    def __init__(self, path: Path, max_bytes: int | None = None):
        self.path, self.max = Path(path), max_bytes or OUT_FILE_MAX
        self.head = 0
        self._f = None
        try:
            self.total = self.path.stat().st_size
        except OSError:
            self.total = 0

    def _open(self):
        if self._f is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._f = self.path.open("ab", buffering=0)
        return self._f

    def touch(self) -> "OutFile":
        self._open()
        return self

    def write(self, data: bytes) -> None:
        if not data:
            return
        self._open().write(data)
        self.total += len(data)
        if self.total - self.head > self.max:
            self._trim()

    def _trim(self) -> None:
        keep = self.max * 3 // 4
        tail = self.read_tail(keep)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_bytes(tail)
        if self._f is not None:
            self._f.close()
            self._f = None
        oscompat.replace(tmp, self.path)
        self.head = self.total - len(tail)

    def read_tail(self, n: int) -> bytes:
        """文件最后 n 字节（文件不在返回空）。"""
        try:
            with self.path.open("rb") as f:
                size = f.seek(0, 2)
                f.seek(max(0, size - n))
                return f.read()
        except OSError:
            return b""

    def tail_text(self, n_bytes: int = TAIL_BYTES) -> str:
        b = self.read_tail(n_bytes)
        if len(b) >= n_bytes:  # 窗口起点可能落在一个字的中间：丢掉开头的续字节
            i = 0
            while i < len(b) and (b[i] & 0xC0) == 0x80:
                i += 1
            b = b[i:]
        return b.decode("utf-8", "replace")

    def read_since(self, offset: int, limit: int = POLL_BYTES) -> tuple[str, bool]:
        """从累计偏移 offset 起的新输出（最多取最后 limit 字节）和「有没有被挤掉没看到」。"""
        want = max(offset - self.head, 0)
        try:
            with self.path.open("rb") as f:
                size = f.seek(0, 2)
                start = max(want, size - limit)
                f.seek(start)
                data = f.read()
        except OSError:
            return "", False
        if start > want or offset < self.head:
            i = 0
            while i < len(data) and (data[i] & 0xC0) == 0x80:
                i += 1
            data = data[i:]
        return data.decode("utf-8", "replace"), self.head + start > offset

    def discard(self) -> None:
        self.close()
        oscompat.remove(self.path)


class Procs:
    def __init__(self, app: "App", db, cfg, ws, bus):
        self.app, self.db, self.cfg, self.ws, self.bus = app, db, cfg, ws, bus
        handoff.register(app, HandoffSource(app))  # 交回来源登记表（X34）里的后台命令这一家
        self.items: dict[str, dict] = {}
        self.proxy = ConnectorProxy(app)

    def out_path(self, proc_id: str) -> Path:
        """后台命令的输出文件：<数据目录>/work/out/<进程编号>.log。"""
        return self.cfg.data_dir / "work" / "out" / f"{proc_id}.log"

    def env(self) -> dict:
        ws = self.ws.root
        path = os.pathsep.join([CLIENT_DIR, os.environ.get("PATH", "/usr/bin:/bin")])  # pam-connector：自建连接器的代调客户端
        e = {"PATH": path, "HOME": str(ws), "LANG": "C.UTF-8", "PAM_WORKSPACE": str(ws)}
        if WINDOWS:
            e.update({k: v for k in WIN_ENV_KEEP if (v := os.environ.get(k))})
            e["USERPROFILE"] = str(ws)
        e.update(self.app.connectors.env())
        return e

    def sandbox_argv(self, command: str, cwd) -> list[str]:
        """命令进沙箱：Linux bwrap，macOS sandbox-exec（本机核、HA 本地核、混合模式都一样），只写工作区和临时目录，凭证路径和被屏蔽的文件夹读写都拒。
        其他平台（Windows 本机核）没有系统沙箱，只靠 run() 前面的凭证路径检查。PAM_EXEC_BWRAP=0 跳过沙箱。"""
        if os.environ.get("PAM_EXEC_BWRAP", "1") == "0" or WINDOWS:
            return shell_argv(command)
        if sys.platform.startswith("linux"):
            return self.bwrap_argv(command, cwd)
        if sys.platform == "darwin":
            return self.darwin_argv(command)
        return shell_argv(command)

    def bwrap_argv(self, command: str, cwd) -> list[str]:
        """Linux：/bin/sh -c 进 bwrap。根只读，工作区和 /tmp 可写；~/.pam（工作区除外）、凭证目录（credpaths.HOME_DIRS）、~/.docker、~/.cloudflared 用 tmpfs 盖住，
        凭证文件和这台 Core 的 token / 密码文件换成 /dev/null；遮住 docker.sock；--unshare-pid。"""
        argv = shell_argv(command)
        bw = shutil.which("bwrap")
        if not bw:
            raise RuntimeError("本机缺少 bwrap，已拒绝在未沙箱环境中运行命令（设 PAM_EXEC_BWRAP=0 可跳过）")
        ws = str(self.ws.root.resolve())
        home = Path.home()
        out = [bw, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--bind", "/tmp", "/tmp", "--unshare-pid", "--die-with-parent"]
        dirs = {self.cfg.data_dir.resolve(), (home / ".pam").resolve(), home / ".docker", home / ".cloudflared", *(home / d for d in credpaths.HOME_DIRS)}
        files = [Path(x) for x in credpaths.app_extra(self.app)]
        for d in sorted(dirs, key=lambda p: len(p.parts)):
            if d.is_dir():
                out += ["--tmpfs", str(d)]
            elif d.is_file():
                files.append(d)
        for sock in {os.path.realpath(s) for s in ("/run/docker.sock", "/var/run/docker.sock")}:
            if os.path.exists(sock):
                out += ["--ro-bind", "/dev/null", sock]
        out += ["--bind", ws, ws]
        for f in dict.fromkeys(os.path.realpath(x) for x in files):
            if os.path.isfile(f) and not any(f.startswith(str(d) + "/") for d in dirs if d.is_dir()):
                out += ["--ro-bind", "/dev/null", f]
        out += ["--chdir", str(cwd)]
        return out + argv

    def darwin_argv(self, command: str) -> list[str]:
        """macOS：sandbox-exec。读放开，但凭证目录、凭证文件名、这台 Core 的 token / 密码文件、用户屏蔽的文件夹读写都拒（规则在后面，后写的优先）；
        写只放工作区和临时目录。

        已经被外层沙箱套住时（App Sandbox 或上游 harness 先套了一层）不再套第二层：macOS 拒第二次 sandbox_apply，
        命令会直接死在 `sandbox_apply: Operation not permitted` 上、一行都没跑。这种情况只在**外层已经把凭证读和工作区外写
        都堵住**时才放行——隔离由外层履行，强度不变；外层不够严就拒绝执行（绝不因为套不上沙箱就裸跑）。"""
        if not shutil.which("sandbox-exec"):
            raise RuntimeError("本机缺少 sandbox-exec，已拒绝在未沙箱环境中运行命令")
        ws = self.ws.root.resolve()
        deny = credpaths.app_extra(self.app) + credpaths.blocked_folders(self.app)
        if darwin_nested():
            ok, why = credpaths.outer_confines(ws, deny)
            if ok:
                logging.getLogger("pam.procs").info("外层已有沙箱（%s），不再套第二层 sandbox-exec：macOS 会拒第二次 sandbox_apply", why)
                return shell_argv(command)
            raise RuntimeError(f"命令所在进程已经在某层沙箱里（macOS 不肯再套一层 sandbox-exec），而这层沙箱没做到该做的隔离（{why}）；"
                               "已拒绝在未隔离环境里执行命令。修法：让 Familiar 由 launchd 拉起，不要从被沙箱包住的进程里启动它")
        return ["sandbox-exec", "-p", darwin_profile(ws, deny), "/bin/sh", "-c", command]

    @staticmethod
    def _text(item: dict, n_bytes: int = TAIL_BYTES) -> str:
        """输出文件的最后一段（n_bytes 字节内）。"""
        out = item.get("out")
        return out.tail_text(n_bytes) if out is not None else ""

    def _shape(self, item: dict, code: int | None) -> dict:
        """结果：退出码、输出末尾 OUT_TAIL 字；输出被截了（或已转后台）就带 output_path——完整输出在那个文件里。
        运输层只交「进程层看到了什么」（退出码、输出、截没截），业务层（这一步做没做成）由底座层的唯一判据一并算出来：
        退出码 0 但正文里有明确报错（connection failed / 引擎报错 / 异常栈）→ 不算成功；退出码非 0 而正文干净 → partial。
        只在「有话要说」时带上 business_status / business_note：成功且干净的结果照旧是原来那几个键，老调用点不受影响。"""
        out_f = item["out"]
        text, why = rlimits.note(self._text(item), vars_.limits(self.app, "exec"))  # 撞了 [exec] 限额：说明撞的是哪项、怎么换做法
        cut = len(text) > OUT_TAIL or out_f.total - out_f.head > TAIL_BYTES or out_f.head > 0
        # output_path 放在 output 前面：交回给模型的整段 JSON 会从后面截断，路径不能被截掉
        out = {"exit_code": code, "cwd": item["cwd"], **({"output_path": str(out_f.path)} if cut or item.get("proc_id") else {}),
               "output": text[-OUT_TAIL:], "truncated": cut}
        out = {**out, "limit_note": why} if why else out
        status, note = toolresult.exec_status(code, text)  # 扫整段尾部（含被截掉的那部分）：报错可能不在模型看到的那 12000 字里
        if status == toolresult.SUCCEEDED:
            return out
        return {**out, "business_status": status, **({"business_note": note} if note else {})}

    @staticmethod
    async def _pump(item: dict, stream) -> None:
        """输出持续追加写进文件（item["out"]），不在内存里留。"""
        while chunk := await stream.read(65536):
            item["out"].write(chunk)

    @staticmethod
    async def _done(proc, pump) -> int:
        await pump
        try:
            return await proc.wait()
        finally:
            oscompat.task_job_close(proc.pid)

    async def run(self, session_id: str, command: str, cwd_rel: str = ".", yield_ms: int | None = None, guard=None,
                  stdin: str | None = None, keep_stdin: bool = False, ctx=None, background: bool | None = None,
                  allow_vars: "tuple[str, ...] | list[str]" = ()) -> dict:  # allow_vars 默认 () = 白名单之外一个变量都不透传（比非空更严，A3 新参数，category=stricter-default，登记在 ops/ci/sensitive_default_baseline.json）
        """stdin：先写进去的内容；keep_stdin：写完不关 stdin（之后用 write_stdin 继续写），否则写完就关（命令读 stdin 立刻读到结尾，同旧行为）。
        ctx：发起这次 exec 的 ToolContext，连接器写类子命令代调时按它弹审批卡；没有就只能代调只读子命令。
        background：这条命令按后台算（A3）——None 由调用点判断（yield_ms<=0 或命令自己 nohup / setsid / 结尾 & 都算后台）；
        allow_vars：前台要透传的变量（后台不认，见 launch_env）。后台环境里没有 PAM_SECRET_*、也没有 SAFE_ENV 之外的父环境。"""
        app = self.app
        cwd = app.ws.path(cwd_rel or ".")
        rel = str(cwd.relative_to(app.ws.root.resolve())) or "."
        off = app.connectors.blocked(command, rel)
        if off:  # 用户在 设置 > 服务 里断开了它（settings-connectors），或它所属的功能模块关着（T-107）
            # 被拦的原因也要是结构（R4）：代跑被拦和工具自己的失败用同一套 kind / user_action，模型不必从散文里猜能不能绕
            cn = app.connectors
            c = cn.get(off)
            if c and (mod := cn.module_off(c)):
                mid = str(c.get("module") or "")
                spec = app.modules.specs.get(mid)
                f = toolfail.make(toolfail.Kind.MODULE_HIDDEN if getattr(spec, "hidden", False) else toolfail.Kind.MODULE_OFF,
                                  tool="exec.run", subject=mod, module=mid,
                                  detail=f"「{mod}」功能已关闭，用不了「{c['name']}」；需要的话请用户在 设置 › 关于 › 开发者选项 里打开")
                return toolfail.result(f)
            name = cn.display_name(off)
            return toolfail.result(toolfail.make(toolfail.Kind.NOT_CONFIGURED, tool="exec.run", subject=name,
                                                 detail=f"用户在设置里断开了「{name}」服务，不要使用。需要的话请用户在「{cn.entry()}」里重新连接。"))
        low = disk_low(diskspace.env_floor_gb(app, app.cfg.min_disk_gb), "/", str(app.cfg.data_dir))
        if low:
            return {"error": low, "exit_code": None}
        hit = credpaths.command_hit(command, cwd, extra=credpaths.app_extra(app) + credpaths.blocked_folders(app), homes=[app.ws.root])
        if hit:  # 碰凭证文件的拒绝（DEC-148）：所有平台都先按命令原文认一遍，Windows 本机核没有系统沙箱，只靠这一层
            return {"error": credpaths.refusal(hit, "en" if app.cfg.language == "en" else "zh"), "exit_code": None}
        try:
            argv = self.sandbox_argv(command, cwd)
        except RuntimeError as e:
            return {"error": str(e), "exit_code": None}
        from . import nesting

        try:
            exec_limits = nesting.spawn_limits(app, "cmd")  # 夹到外层以内 / 拒绝 / 限额壳探不通时显式降级
        except nesting.NestingRefused as e:
            return {"error": str(e), "exit_code": None}
        argv = rlimits.wrap(exec_limits, argv)  # systemd-run scope 限额（[exec]，PAM_RESOURCE_LIMITS=0 关）；撞限额时输出末尾带标记行
        # 连接器凭据不进沙箱：连接器命令经回环交给 Core 代调（connector_proxy），token 与这次 exec 同寿命
        env = {**self.env(), "PAM_CONNECTOR_PROXY": await self.proxy.ensure()}
        ctok = env["PAM_CONNECTOR_TOKEN"] = self.proxy.mint(ctx)
        bg = wants_background(command, yield_ms, background)  # A3：先定前台/后台，再按它决定给不给密文真值
        proc_id = new_id("proc")
        try:
            out_f = OutFile(self.out_path(proc_id)).touch()
            proc = await asyncio.create_subprocess_exec(*argv, cwd=str(cwd), env=launch_env(rlimits.env(env), background=bg, allow_vars=allow_vars),
                                                        stdin=asyncio.subprocess.PIPE,
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **_spawn_opts())
            item = {"session_id": session_id, "command": command, "cwd": rel, "pid": proc.pid, "started_at": now(), "finished_at": None,
                    "status": "running", "result": None, "delivered": False, "out": out_f, "polled": 0, "exit_code": None,
                    "stdin_open": bool(keep_stdin), "tier": _cur_tier(),
                    "env_mode": "background" if bg else "foreground"}  # 起它时用的是哪种环境（A3，排查时不用猜）
            self._rt_register(item, proc, ctx)  # 起的那一刻就登记（同一个事件循环拍内，中间没有 await）
            oscompat.task_job(proc.pid)  # Windows：放进自己的子作业，_halt 时整棵树一次杀；别处是空操作
        except BaseException:
            self.proxy.revoke(ctok)
            raise
        if stdin:
            proc.stdin.write(stdin.encode())
        if not keep_stdin:
            proc.stdin.close()  # 关之前会把缓冲里的内容写完
        done_f = asyncio.ensure_future(self._done(proc, asyncio.ensure_future(self._pump(item, proc.stdout))))
        done_f.add_done_callback(lambda _f: self.proxy.revoke(ctok))
        self._rt_release_on(item, done_f)
        wait_s = self.fg_wait(yield_ms)
        if self.bg_full():  # 后台满了只拦「转后台」：前台照起，不按 yield_ms 早早转后台，前台等足（仍在工具时限前停）
            wait_s = max(wait_s, self.fg_wait(None))
        try:
            done, _ = await asyncio.wait({done_f}, timeout=wait_s)
        except asyncio.CancelledError:
            await subproc.stop(proc)
            await done_f
            if guard:
                guard.restore()
            raise
        full = None if done else self.bg_full()
        if full:  # 前台等足了还没完、后台又没空位：转不了后台，停下并交回已有的输出
            await subproc.stop(proc)
            done = {await done_f}
        if done:
            await asyncio.to_thread(prune_pw_profiles)  # 里面起 ps，不占事件循环
            out = self._shape(item, done_f.result())
            if "output_path" not in out:  # 输出不长，全在结果里：文件不用留
                out_f.discard()
            out = {**out, **await version_note(app.ws.commit(f"exec: {command[:60]}", since=item["started_at"]))}
            return {**out, "exit_code": None, "error": f"命令前台跑了 {wait_s:.0f}s 还没完，已停下：{full}"} if full else out
        pid = item["proc_id"] = proc_id
        if not bg:  # 前台起、跑着跑着转后台的：env 在 spawn 那一刻就抄好了（撤不掉），这里只记下这件事，排查时不用猜
            item["promoted_to_background"] = True
        self.items[pid] = item
        item["guard"] = guard  # tools.exec.local.ExecGuard：后台跑完时还原受保护文件
        item["_proc"] = proc
        self._save(item)
        env = getattr(app, "runtime_env", None)
        if env is not None:
            env.cmd_backgrounded(item)  # 转后台：长驻的，登记从这刻起落盘
        item["task"] = asyncio.ensure_future(self._finish(item, proc, done_f))
        app.bus.emit(SUBAGENTS_UPDATED, {"kind": "proc", "proc_id": pid, "parent_session_id": session_id, "change": "spawned"})  # 供 agent.status.background 计数
        return {"status": "running_in_background", "proc_id": pid, "pid": proc.pid, "output_path": str(out_f.path),
                "note": f"命令超过 {wait_s:.0f}s 还在跑，已转到后台。它没有失败，不要重跑；跑完结果会自动交回给你（也可以 exec.poll 看进度）；输出一直写在 output_path 那个文件里。"}

    def _rt_register(self, item: dict, proc, ctx) -> None:
        """运行环境登记：命令一起来就登记（一次性命令只进内存，转后台才落盘）。"""
        env = getattr(self.app, "runtime_env", None)
        if env is not None:
            env.cmd_spawned(item, proc, ctx)

    def _rt_release_on(self, item: dict, done_f) -> None:
        """进程真的退出（done_f 完成）时释放登记。"""
        env = getattr(self.app, "runtime_env", None)
        rt_id = item.get("rt_id")
        if env is not None and rt_id:
            def released(f):
                if not f.cancelled() and f.exception() is None and not item.get("_stop_outcome"):
                    env.release(rt_id, "exited")
            done_f.add_done_callback(released)

    def bg_full(self) -> str | None:
        """转到后台还在跑的命令（整个 Core 合计）到了 runs.toml runs.bg_commands 个：新命令照样在前台跑，只是跑不完时转不了后台（0 = 不限）。"""
        from ..jobs import run_center

        cap = int(run_center.limit("runs.bg_commands", 8))
        n = sum(1 for i in self.items.values() if i["status"] == "running")
        if cap > 0 and n >= cap:
            return f"已经有 {n} 个命令在后台跑（最多 {cap} 个），转不了后台：等它们跑完、或 exec.kill 停掉用不着的再跑"
        return None

    def fg_wait(self, yield_ms: int | None) -> float:
        """前台等多久（秒）：yield_ms（最多 MAX_YIELD_MS）或 exec_timeout_s，且一定在工具整体时限到之前转后台。"""
        want = max(0, min(int(yield_ms), MAX_YIELD_MS)) / 1000 if yield_ms is not None else float(self.cfg.exec_timeout_s)
        return min(want, max(1.0, float(self.cfg.tool_timeout_s) - FG_MARGIN_S))

    def adopt_remote(self, session_id: str, inv, command: str, shape, cwd: str = "") -> dict:
        """落到 Mac 的命令（system.run / system.applescript）前台没等完：接着当后台进程管——exec.poll / log 看 Mac 流式报回的输出，
        exec.kill、停止连带、超过 BG_MAX_S（执行时间，不含等确认）都给 Mac 发 invoke.cancel 真停；跑完结果照常交回。shape(r) 把 Mac 的结果整理成工具结果。"""
        pid = new_id("proc")
        out_f = OutFile(self.out_path(pid)).touch()
        out_f.write(bytes(inv.buf))  # 前台等的那段已经报回来的输出，先落进文件
        add = inv.add_output  # 之后设备流式报回的输出：nodes 照旧记它自己的那份，同时追加进这个文件（poll / log 只读文件）

        def tee(text: str, _add=add, _out=out_f) -> None:
            _add(text)
            _out.write(text.encode())

        inv.add_output = tee
        item = {"session_id": session_id, "command": command, "cwd": cwd, "pid": None, "device_id": inv.node_id, "started_at": now(), "finished_at": None,
                "status": "running", "result": None, "delivered": False, "out": out_f, "polled": 0, "exit_code": None,
                "stdin_open": False, "proc_id": pid, "_inv": inv, "tier": _cur_tier()}
        self.items[pid] = item
        self._book(item)  # 落到 Mac 的命令不落库（不走 _save），转后台的这一刻直接登记
        item["task"] = asyncio.ensure_future(self._finish_remote(item, shape))
        self.bus.emit(SUBAGENTS_UPDATED, {"kind": "proc", "proc_id": pid, "parent_session_id": session_id, "change": "spawned"})
        return item

    async def _finish_remote(self, item: dict, shape) -> None:
        try:
            await self._finish_remote_core(item, shape)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001  收尾自己出错：不能让这条命令永远停在「在跑」
            self._crashed(item, e)

    async def _finish_remote_core(self, item: dict, shape) -> None:
        from ..mesh.nodes import NodeError

        nodes, inv = self.app.nodes, item["_inv"]
        try:
            done = await nodes.wait(inv, BG_MAX_S)
            if not done:
                self._stop(item, "killed", f"Mac 上的命令执行超过 {BG_MAX_S}s，等待节点确认停止")
            response = await asyncio.shield(inv.fut)
        except NodeError as e:
            self._stop(item, "interrupted", str(e))
            return  # 传输失败不能证明远端进程结束
        except asyncio.CancelledError:
            self._stop(item, "cancelled", "等待节点确认停止")
            raise
        if item["status"] != "running" or item.get("_stop_outcome"):
            self._complete_stop(item)
            nodes.finish(inv)
            return
        item["result"] = shape(response)
        item["exit_code"] = item["result"].get("exit_code")
        item["finished_at"] = now()
        item["status"] = "succeeded"
        nodes.finish(inv)
        self._book(item)
        sid = item["session_id"]
        self.bus.emit(SUBAGENTS_UPDATED, {"kind": "proc", "proc_id": item["proc_id"], "parent_session_id": sid, "change": "finished", "status": item["status"], **({"reason_code": item["reason_code"]} if item.get("reason_code") else {})})
        self._handoff(item, sid)

    def _handoff(self, item: dict, sid: str) -> None:
        """后台命令收尾后交回：会话这时不在跑就交给 handoff（可见会话起一轮隐藏回合）；poll 已看到结果的不再交回。三个收尾出口共用这一处。"""
        ag = self.app.agent
        if not item["delivered"] and not ag.busy(sid):
            ag.recovery.handoff_ready(sid)

    async def _finish(self, item: dict, proc, done_f) -> None:
        try:
            await self._finish_core(item, proc, done_f)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001  收尾自己出错（读输出、提交工作区、落库…）：不能让这条命令永远停在「在跑」
            self._crashed(item, e, proc)

    def _crashed(self, item: dict, err: BaseException, proc=None) -> None:
        """后台命令的收尾任务抛了异常：任务一死没人再改它的状态，它会永远是 running——占着后台名额（bg_full）、不交回、进程可能还活着。
        统一在这里按失败收口：进程还在就停掉、记失败、交回发起的对话。"""
        log = logging.getLogger("pam.procs")
        log.error("后台命令 %s 收尾出错，按失败处理", item.get("proc_id"), exc_info=err)
        was_running = item.get("status") == "running"  # 不是 running：跑完的状态已经记了，只是后面的落库 / 通知 / 交回没走完，补上
        if was_running and ("_inv" in item or (proc is not None and proc.returncode is None)):
            try:
                self._stop(item, "interrupted", "后台命令收尾出错，尚未确认退出")  # 只请求停止；确认退出后 _complete_stop 写终态、还名额
                return
            except Exception:
                log.warning("后台命令 %s 收尾出错后停进程也失败", item.get("proc_id"), exc_info=True)
        if was_running:
            item["status"], item["reason_code"], item["finished_at"], item["stdin_open"] = "failed", "interrupted", now(), False
            item["result"] = {"error": "后台命令没能正常收尾，已按失败处理（它可能已经跑完，输出文件里有完整输出）", "exit_code": None, "cwd": item.get("cwd"),
                              "output": self._text(item, OUT_TAIL)[-OUT_TAIL:]}
        item["stdin_open"] = False
        if item.get("result") is None:
            item["result"] = {"error": "后台命令没能正常收尾", "exit_code": item.get("exit_code")}
        try:
            self._book(item) if "_inv" in item else self._save(item)  # 落到 Mac 的命令不落库，只在登记表里收工
        except Exception:  # 库写不进去也要把内存状态收住
            log.warning("后台命令 %s 收尾出错后落库也失败", item.get("proc_id"), exc_info=True)
        sid = item["session_id"]
        self.bus.emit(SUBAGENTS_UPDATED, {"kind": "proc", "proc_id": item["proc_id"], "parent_session_id": sid, "change": "finished", "status": item["status"],
                                          **({"reason_code": item["reason_code"]} if item.get("reason_code") else {})})
        try:
            self._handoff(item, sid)
        except Exception:
            log.warning("后台命令 %s 收尾出错后交回失败", item.get("proc_id"), exc_info=True)

    async def _finish_core(self, item: dict, proc, done_f) -> None:
        try:
            done, _ = await asyncio.wait({done_f}, timeout=BG_MAX_S)
        except asyncio.CancelledError:
            self._stop(item, "cancelled", "后台命令被取消，等待进程退出")
            await asyncio.shield(done_f)
            self._complete_stop(item)
            raise
        if item.get("_stop_outcome"):
            await asyncio.shield(done_f)
            self._complete_stop(item)
            return
        if item["status"] != "running":
            return
        if done:
            item["finished_at"] = now()
            item["exit_code"] = done_f.result()
            item["result"] = self._shape(item, item["exit_code"])
            item["status"] = "succeeded"
        else:
            self._stop(item, "killed", f"后台命令超过 {BG_MAX_S}s，已请求停止")
            await asyncio.shield(done_f)
            self._complete_stop(item)
            return
        item["stdin_open"] = False
        await asyncio.to_thread(prune_pw_profiles)
        g = item.get("guard")
        fixed = g.restore() if g else []
        if fixed:
            from ..base.locale import effective

            item["result"]["protected_restored"] = g.note(fixed, effective(self.app))
        item["result"].update(await version_note(self.ws.commit(f"exec(bg): {item['command'][:60]}", since=item["started_at"])))
        self._save(item)
        sid = item["session_id"]
        self.bus.emit(SUBAGENTS_UPDATED, {"kind": "proc", "proc_id": item["proc_id"], "parent_session_id": sid, "change": "finished", "status": item["status"], **({"reason_code": item["reason_code"]} if item.get("reason_code") else {})})
        self._handoff(item, sid)

    def _stop(self, item: dict, status: str, reason: str) -> None:
        """只请求停止；执行体退出后由 _complete_stop 写终态和归还名额。"""
        if item["status"] != "running" or item.get("_stop_outcome"):
            return
        word, code = vocab.convert("bg_procs", status)
        item["_stop_outcome"] = (word, code or "cancelled")
        item["reason_code"], item["stdin_open"] = "stopping", False
        item["result"] = {"error": reason, "exit_code": None}
        if "_inv" in item:
            inv = item["_inv"]
            self.app.nodes.cancel(inv)
            def confirmed(f):
                if not f.cancelled() and f.exception() is None:
                    self._complete_stop(item)
                    self.app.nodes.finish(inv)
            inv.fut.add_done_callback(confirmed)
        else:
            async def halt():
                if await subproc.stop(item["_proc"]):
                    item["_exit_confirmed"] = True
                    self._complete_stop(item)
            item["_halting"] = bg.spawn(halt(), name="procs.halt", quiet=True)
        self._book(item) if "_inv" in item else self._save(item)
        self.bus.emit(SUBAGENTS_UPDATED, {"kind": "proc", "proc_id": item["proc_id"], "parent_session_id": item["session_id"], "change": "stopping", "status": "stopping"})

    def _complete_stop(self, item: dict) -> None:
        """调用方已确认本机退出或节点返回终态。"""
        if not item.get("_stop_outcome"):
            return
        if "_inv" not in item and not item.get("_exit_confirmed"):
            return  # 进程组还在确认退出，不能只凭输出流结束归还
        env = getattr(self.app, "runtime_env", None)
        if env is not None and "_inv" not in item:
            env.release(item.get("rt_id"), "stopped")
        item["status"], item["reason_code"] = item.pop("_stop_outcome")
        item["finished_at"], item["delivered"] = now(), True
        if item.get("guard"):
            item["guard"].restore()
        self._book(item) if "_inv" in item else self._save(item)
        self.bus.emit(SUBAGENTS_UPDATED, {"kind": "proc", "proc_id": item["proc_id"], "parent_session_id": item["session_id"], "change": "finished", "status": item["status"], "reason_code": item["reason_code"]})

    # ---------- exec.list / poll / log / write_stdin / kill（只看本会话的） ----------
    def _mine(self, sid: str, proc_id: str) -> dict | None:
        item = self.items.get((proc_id or "").strip())
        return item if item and item["session_id"] == sid else None

    def stop(self, proc_id: str) -> dict:
        """runs.stop（运行中心那一行的停止）：不分会话，停掉一条还在跑的后台命令。"""
        item = self.items.get((proc_id or "").strip())
        if not item:
            return {"error": "not_found"}
        if item["status"] == "running":
            self._stop(item, "cancelled", "用户停止")
        return self._brief(item)

    def running(self) -> list[dict]:
        """运行中心列的后台命令：还在跑的，带 Mac 那边的阶段（在等确认 / 在跑）和最后一行输出。"""
        out = []
        for i in list(self.items.values()):
            if i["status"] != "running":
                continue
            inv = i.get("_inv")
            tail = self._text(i, 2048).rstrip().rsplit("\n", 1)[-1][-200:]
            # offline_s：落到 Mac 的命令，Mac 连接断了已经多少秒（等它连回来补交结果；没断 / 本机命令为 0）
            gone = (self.app.nodes.offline_for(inv.node_id) or 0.0) if inv is not None and inv.offline else 0.0
            out.append({"proc_id": i["proc_id"], "session_id": i["session_id"], "command": i["command"], "started_at": i["started_at"],
                        "device_id": i.get("device_id"), "status": "stopping" if i.get("_stop_outcome") else i["status"], "confirming": bool(inv and inv.phase == "confirming"), "last_line": tail, "offline_s": round(gone, 1)})
        return out

    def _brief(self, item: dict) -> dict:
        end = item["finished_at"] or now()
        return {"proc_id": item["proc_id"], "command": item["command"][:200], "status": "stopping" if item.get("_stop_outcome") else item["status"], "running_s": round(end - item["started_at"], 1),
                **({"reason_code": item["reason_code"]} if item.get("reason_code") else {}),
                **({"exit_code": item["exit_code"]} if item["status"] == "succeeded" else {}), "stdin_open": item["stdin_open"],
                **({"device_id": item["device_id"]} if item.get("device_id") else {})}

    def list(self, sid: str) -> list[dict]:
        return [self._brief(i) for i in self.items.values() if i["session_id"] == sid]

    def poll(self, sid: str, proc_id: str) -> dict:
        """状态 + 从上次 poll 起的新输出。已结束的看到这里就算交回过了，不再起 handoff。"""
        item = self._mine(sid, proc_id)
        if not item:
            return {"error": f"本会话没有后台进程 {proc_id}（exec.list 看）"}
        out_f = item["out"]
        new, lost = out_f.read_since(item["polled"])
        item["polled"] = out_f.total
        why = ""
        if item["status"] != "running":
            new, why = rlimits.note(new, vars_.limits(self.app, "exec"))
        out = {**self._brief(item), "output": new[-POLL_MAX:], "output_path": str(out_f.path),
               "dropped": lost or len(new) > POLL_MAX}  # 有输出没看到（文件头被截掉或超过单次上限）：完整输出看 output_path
        if why:
            out["limit_note"] = why
        if item["status"] != "running":
            if not item["delivered"]:
                item["delivered"] = True
                self._save(item)
            if item.get("result", {}).get("protected_restored"):
                out["protected_restored"] = item["result"]["protected_restored"]
        return out

    def log(self, sid: str, proc_id: str, lines: int = 50) -> dict:
        item = self._mine(sid, proc_id)
        if not item:
            return {"error": f"本会话没有后台进程 {proc_id}（exec.list 看）"}
        n = max(1, min(int(lines or 50), 500))
        tail = self._text(item).splitlines()[-n:]
        return {**self._brief(item), "lines": len(tail), "output": "\n".join(tail)[-OUT_TAIL:], "output_path": str(item["out"].path)}

    async def write_stdin(self, sid: str, proc_id: str, text: str, close: bool = False) -> dict:
        item = self._mine(sid, proc_id)
        if not item:
            return {"error": f"本会话没有后台进程 {proc_id}（exec.list 看）"}
        if item.get("device_id"):
            return {"error": "Mac 上的命令不能写 stdin"}
        if item["status"] != "running" or not item["stdin_open"]:
            return {"error": "这个进程的 stdin 没开着：要交互的命令在 exec.run 时给 keep_stdin=true" if item["status"] == "running" else "进程已经结束"}
        w = item["_proc"].stdin
        try:
            if text:
                w.write(text.encode())
                await w.drain()
            if close:
                w.close()
                item["stdin_open"] = False
        except (BrokenPipeError, ConnectionResetError):
            item["stdin_open"] = False
            return {"error": "stdin 已断开（进程不再读输入）"}
        return {"proc_id": item["proc_id"], "written": len(text or ""), "stdin_open": item["stdin_open"]}

    def kill(self, sid: str, proc_id: str) -> dict:
        item = self._mine(sid, proc_id)
        if not item:
            return {"error": f"本会话没有后台进程 {proc_id}（exec.list 看）"}
        if item["status"] != "running":
            return {**self._brief(item), "note": "进程已经结束"}
        self._stop(item, "killed", "按 exec.kill 结束")
        return {**self._brief(item), "output": self._text(item, 8192)[-2000:], "output_path": str(item["out"].path)}

    def cancel_for(self, sid: str, why: str = "用户停止") -> int:
        """停止连带（A:chat-status S07-5）：杀掉这个会话还在跑的后台命令，记 cancelled、不再交回。"""
        n = 0
        for item in list(self.items.values()):
            if item["session_id"] == sid and item["status"] == "running":
                self._stop(item, "cancelled", why)
                n += 1
        return n

    def handoff_text(self, item: dict) -> str:
        """后台 exec 交回：先遮已知密钥值，再按命令判断是不是外部内容（连接器输出），是就包标记（S-PV-10、S-IJ-8）。"""
        import json

        from ..base import locale as i18n
        from ..guard import safety

        lang = i18n.effective(self.app)
        # 先按原值遮、再序列化、再按转义形式遮，最后才截断：密钥跨在截断边界上也不会留下残片
        red = self.app.redactor
        body = red.redact(json.dumps(red.redact_obj(item["result"], lang), ensure_ascii=False), lang)[:OUT_TAIL]
        label = safety.exec_label(str(item.get("command") or ""))
        if label:
            body = safety.wrap_external(body, label, lang)
        cmd = red.redact(str(item.get("command") or "")[:80], lang)  # 命令里也可能带着密钥
        # 不带 proc_id、状态写成人话（同子 agent 交回）：内部 id 和英文状态值不进模型上下文，免得被复述给用户
        if lang == "en":
            st = {"finished": "finished", "killed": "was stopped for running too long", "cancelled": "was cancelled",
                  "interrupted": "was ended when Familiar restarted, before it finished (not re-run automatically: run it again if it's still needed)"}.get(end_key(item), "ended")
            return f"[Background update] Background command ({cmd}) {st}:\n" + body
        st = {"finished": "跑完了", "killed": "跑太久被停掉了", "cancelled": "已取消",
              "interrupted": "没跑完，Familiar 重启时被结束了（没有自动重跑：还要结果就重新运行）"}.get(end_key(item), "结束了")
        return f"[后台更新] 后台命令（{cmd}）{st}：\n" + body

    def undelivered(self, sid: str) -> list[dict]:
        return [i for i in self.items.values() if i["session_id"] == sid and i["status"] != "running" and not i["delivered"]]

    def mark_delivered(self, proc_id: str, delivered: bool = True) -> None:
        if proc_id in self.items:
            self.items[proc_id]["delivered"] = delivered
            self._save(self.items[proc_id])
        else:  # 重启时退回上个进程的交回（agent.recovery.recover_bg_turns 在 recover 之前）：只有库里那一行
            with self.db.write() as c:
                c.execute("UPDATE bg_procs SET delivered=? WHERE proc_id=?", (int(delivered), proc_id))

    # ---------- 落库、关停、重启（T-083：交出去的事记着谁发起、做到哪；关停不留孤儿进程） ----------
    def _save(self, item: dict) -> None:
        import json

        res = item.get("result")
        if res is not None:
            res = {**res, "output": str(res.get("output") or "")[-OUT_TAIL:]} if "output" in res else res
        with self.db.write() as c:
            c.execute("INSERT INTO bg_procs(proc_id,session_id,command,cwd,pid,status,reason_code,exit_code,result,delivered,started_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                      "ON CONFLICT(proc_id) DO UPDATE SET status=excluded.status, reason_code=excluded.reason_code, exit_code=excluded.exit_code, result=excluded.result, "
                      "delivered=excluded.delivered, finished_at=excluded.finished_at",
                      (item["proc_id"], item["session_id"], item["command"], item["cwd"], item["pid"], item["status"], item.get("reason_code"), item["exit_code"],
                       json.dumps(res, ensure_ascii=False) if res is not None else None, int(bool(item["delivered"])), item["started_at"], item["finished_at"]))
        self._book(item)
        if item["status"] != "running":
            self._evict()

    def _evict(self) -> int:
        """items 只增不减：每条转后台的命令都留着结果、输出文件句柄、进程对象，直到进程重启。已结束且已交回的只留最近 FINISHED_KEEP 条；
        还在跑的、还没交回的（交回要读它）一律不动。返回去掉几条。"""
        done = [i for i in self.items.values() if i["status"] != "running" and i["delivered"]]
        extra = len(done) - FINISHED_KEEP
        if extra <= 0:
            return 0
        done.sort(key=lambda i: i.get("finished_at") or i["started_at"])
        for i in done[:extra]:
            self.items.pop(i["proc_id"], None)
        return extra

    def _book(self, item: dict) -> None:
        """这条后台命令在登记表里的那一件（jobs/native）：转后台（落库）、收尾、停、重启收口都经过 _save，在这里登记 / 收工。「在等 Mac 确认」是运行中心读行时问进程的，不在这里记。"""
        from ..jobs.delegated import command_title
        from ..jobs import native

        try:
            pid = item["proc_id"]
            if item["status"] != "running":
                native.settle(self.app, "command", pid)
                return
            res = [{"kind": "conversation", "name": item["session_id"]}] + ([{"kind": "device", "name": item["device_id"]}] if item.get("device_id") else [])
            job = native.put_delegated(self.app, "command", pid, title=self.app.redactor.redact(command_title(item["command"])), state=item["status"],
                                 session_id=item["session_id"], started_at=item["started_at"], resources=res)
            if job is not None and item.get("_stop_outcome"):
                job.reason_code, job.reason = "stopping", "正在停止，等待执行体退出"
        except Exception:  # 登记表出错不挡后台命令
            logging.getLogger("pam.procs").warning("后台命令 %s 登记出错", item.get("proc_id"), exc_info=True)

    def _interrupted(self, item: dict, tail: str) -> None:
        item["status"], item["reason_code"], item["finished_at"], item["stdin_open"], item["delivered"] = "failed", "interrupted", now(), False, False
        item["result"] = {"error": "Familiar 重启时被结束了，没跑完", "exit_code": None, "cwd": item["cwd"], "output": tail[-OUT_TAIL:]}

    def shutdown(self) -> int:
        """Familiar 关停（gateway.serve 收尾）：还在跑的后台命令连同它派出的子进程一起结束（独立进程组 / systemd scope 不随服务退出，不收就成孤儿），
        记 interrupted、没交回，下次启动交回发起的对话（recover）。返回收掉几个。"""
        mine = [i for i in self.items.values() if i["status"] == "running" and "_proc" in i]
        stopped = not mine or oscompat.stop_trees([i["_proc"].pid for i in mine])
        if not stopped:
            for item in mine:
                item["_stop_outcome"] = ("failed", "interrupted")
                item["reason_code"], item["stdin_open"] = "stopping", False
                item["result"] = {"error": "关停时未确认进程退出", "exit_code": None}
                self._save(item)
            return 0
        n = 0
        for item in mine:
            env = getattr(self.app, "runtime_env", None)
            if env is not None:
                env.release(item.get("rt_id"), "shutdown")  # 关停时 done_f 的回调赶不上跑，这里显式释放，下次启动对账不报它
            item["task"].cancel()
            if item.get("guard"):
                item["guard"].restore()
            self._interrupted(item, self._text(item, OUT_TAIL * 4))
            self._save(item)
            n += 1
        env = getattr(self.app, "runtime_env", None)
        if env is not None and hasattr(env, "close"):
            env.close()  # 关停路径只有这一处会走到：登记表、新旧对照累计里还没写的补写一次（gateway.py 不改）
        return n

    def recover(self) -> list[str]:
        """Core 启动：上个进程留下的后台命令。被硬杀时还标着 running 的：记 interrupted（留下的孤儿进程组由启动对账 runtime.reconcile 按登记收）；
        没交回的（interrupted / 跑完了还没来得及交回）放回 items，网关起来后交回发起的对话（agent.recovery.resume_after_restart）。返回要交回的会话。"""
        import json

        out: list[str] = []
        for r in self.db.all("SELECT * FROM bg_procs WHERE status='running' OR delivered=0 ORDER BY started_at"):
            try:
                res = json.loads(r["result"]) if r["result"] else None
            except ValueError:
                res = None
            item = {"session_id": r["session_id"], "command": r["command"], "cwd": r["cwd"], "pid": r["pid"], "started_at": r["started_at"],
                    "finished_at": r["finished_at"], "status": r["status"], "reason_code": r["reason_code"], "result": res, "delivered": bool(r["delivered"]),
                    "out": OutFile(self.out_path(r["proc_id"])), "polled": 0, "exit_code": r["exit_code"], "stdin_open": False, "proc_id": r["proc_id"]}
            if item["status"] == "running":
                self._interrupted(item, self._text(item))  # 旧输出文件还在就带上末尾
                self._save(item)
            self.items[item["proc_id"]] = item
            if not self.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (item["session_id"],)):
                item["delivered"] = True
                self._save(item)
            elif item["session_id"] not in out:
                out.append(item["session_id"])
        with self.db.write() as c:
            c.execute("DELETE FROM bg_procs WHERE delivered=1 AND status!='running' AND COALESCE(finished_at, started_at)<?", (now() - 7 * 86400,))
        return out

    def pending(self, sid: str) -> bool:
        return any(i["session_id"] == sid and (i["status"] == "running" or not i["delivered"]) for i in self.items.values())

    async def wait(self, sid: str) -> None:
        ts = [i["task"] for i in self.items.values() if i["session_id"] == sid and i["status"] == "running"]
        if ts:
            await asyncio.wait(ts)


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（bg_procs：转到后台的命令和输出，属于发起它的会话）：「忘掉 X」命中的行命令和输出清空；删会话时这些会话还在跑的命令先停掉，再把行删了。"""
    d = scope.conn(app, cx)
    if not d.has("bg_procs"):
        return {}
    n = 0
    if scope.sessions and not scope.archive:
        procs = getattr(app, "procs", None)
        for item in list(getattr(procs, "items", {}).values()):
            if item.get("session_id") in scope.sessions:
                if item.get("status") == "running":
                    procs.stop(item["proc_id"])
                procs.items.pop(item["proc_id"], None)
    for part in scope.chunks(scope.sessions):
        with d.write() as c:
            n += c.execute(f"DELETE FROM bg_procs WHERE session_id IN ({','.join('?' * len(part))})", part).rowcount or 0
    if scope.matching:
        rows = scope.hit_rows(d, "bg_procs", ("command", "result"))
        sets = scope.blank_sets(d, "bg_procs", ("command", "result"))
        sql, args = scope.sql_sets(sets)
        for part in scope.chunks([r["_rid"] for r in rows]):
            with d.write() as c:
                c.execute(f"UPDATE bg_procs SET {sql} WHERE rowid IN ({','.join('?' * len(part))})", (*args, *part))
        n += len(rows)
    return {"background": n} if n else {}


class HandoffSource(handoff.Source):
    """交回来源：转后台的命令。三个方法原样包 Procs 的。"""

    kind = "proc"

    def __init__(self, app: "App") -> None:
        self.app = app

    def undelivered(self, sid: str) -> list[dict]:
        return self.app.procs.undelivered(sid)

    def text(self, item: dict) -> str:
        return self.app.procs.handoff_text(item)

    def item_id(self, item: dict) -> str:
        return item["proc_id"]

    def finished_at(self, item: dict) -> float | None:
        return item.get("finished_at")

    def mark(self, item_id: str, delivered: bool = True) -> None:
        self.app.procs.mark_delivered(item_id, delivered)

    def tier(self, item: dict) -> int | None:
        return item.get("tier")


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("procs.stop", "U08-runtime-exec", "resume", stop="procs.shutdown", needs_gateway=True),
            Service("procs.proxy", "U08-runtime-exec", "recover", stop="procs.proxy.close", after=("db.close",))]
