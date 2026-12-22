# exec 工具：在工作区或 Mac 节点上执行命令、后台进程管理。（X35 拆分，纯搬家）
# W02 / P16：这里落地下层「Agent 执行模式」——read_only 只放行只读命令；workspace 只对危险命令与越出工作区的路径出卡；
# full 放开常规确认并落审计。上层总闸（credpaths 凭证、对外发送 / 付款审批、外泄闸）不受这一层影响。
from __future__ import annotations

import asyncio
import os
import re
import shlex
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from ...datalife import autostart
from ...guard import credpaths
from ...works import workplace
from ...base import locale as i18n
from ...conf import config as perms
from ...mesh.nodes import UNKNOWN, NodeError, away, row_of
from ...base.tool_api import Action, action_tool
from .. import ToolRegistry
from .._shell_gate import finish, guard
from .._common import DEV, device_names, mac_node, node_call
from .._schema import INT, STR
from .local import exec_local

if TYPE_CHECKING:
    pass


EXEC_AUD = frozenset({"chat", "side", "subagent", "worker"})
PROC = {"type": "string", "description": "后台进程 id（exec.run 转后台时返回）"}

# ---------- 只读命令白名单（read_only 档 / P16）----------
# 只读档只放行「看一眼」的命令；认不出一律按写命令拒（宁可多拒，不放行看不见的副作用）。
# 命令里出现重定向、命令替换、$() 、换行、` 一律不算只读：那是任意写。
_RO_FIRST = frozenset({
    "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg", "find", "pwd", "stat", "file", "du", "df", "tree",
    "sed", "awk", "cut", "sort", "uniq", "tr", "nl", "column", "jq", "yq", "xxd", "od", "strings", "md5", "md5sum", "shasum",
    "sha1sum", "sha256sum", "cksum", "diff", "cmp", "basename", "dirname", "realpath", "readlink", "echo", "printf", "date", "git",
    "whoami", "id", "groups", "uname", "uptime", "hostname", "which", "type", "command", "env", "printenv", "sw_vers",
    "system_profiler", "ps", "lsof", "netstat", "ss", "ifconfig", "ipconfig", "route", "dig", "nslookup", "ping", "traceroute",
    "curl", "wget", "less", "more", "true", "test", "expr", "bc", "seq", "sleep", "man", "help",
})
# 这些命令只要出现第一个词当动词就算写（cp / mv / rm / mkdir … 不在白名单里，天然被拒）；下面是「看起来只读、其实能写」的例外：
_RO_NEVER = frozenset({"tee", "dd", "install", "truncate", "shred", "chmod", "chown", "chgrp", "ln", "mkfifo", "mknod",
                       "touch", "mkdir", "rmdir", "rm", "mv", "cp", "rsync", "scp", "sftp", "ssh", "svn", "hg",
                       "npm", "yarn", "pnpm", "pip", "pip3", "uv", "poetry", "cargo", "go", "make", "cmake", "docker",
                       "kubectl", "systemctl", "launchctl", "defaults", "kill", "killall", "pkill", "shutdown", "reboot",
                       "osascript", "open", "say", "screencapture", "python", "python3", "node", "ruby", "perl", "php",
                       "bash", "sh", "zsh", "fish", "eval", "exec", "source", "nohup", "sudo", "su", "doas"})
_RO_GIT = frozenset({"status", "diff", "log", "show", "branch", "remote", "rev-parse", "describe", "ls-files", "blame",
                     "shortlog", "whatchanged", "cat-file", "grep", "tag"})
_SHELL_DANGER = re.compile(r"[<>`\n\r]|\$\(|\$\{|\|\s*(?:tee|dd|sh|bash|zsh|python3?|node|perl)\b")


def looks_read_only(command: str) -> bool:
    """这条命令算不算「只读」（read_only 档唯一放行的一类）。保守判定：认不出、有一丝写/替换可能就 False。"""
    cmd = str(command or "").strip()
    if not cmd or _SHELL_DANGER.search(cmd):
        return False
    for seg in re.split(r"\|\||&&|;|\|", cmd):
        try:
            words = shlex.split(seg.strip())
        except ValueError:  # 引号不配对：不猜
            return False
        if not words:
            continue
        head = os.path.basename(words[0])
        if head in _RO_NEVER or head not in _RO_FIRST:
            return False
        if head == "git":  # git 只留只读子命令（status / diff / log …），commit / checkout / reset 一律不算只读
            if len(words) < 2 or words[1] not in _RO_GIT:
                return False
        if head in ("curl", "wget") and any(w in ("-o", "-O", "--output", "--remote-name", "-O-") for w in words[1:]):
            return False  # 下载即写盘
        if head == "sed" and any(w.startswith("-i") for w in words[1:]):
            return False  # 原地改文件
        if head == "find" and any(w in ("-delete", "-exec", "-execdir", "-ok", "-fprint", "-fprintf") for w in words[1:]):
            return False
    return True


def _inside(path: Path, root: Path) -> bool:
    try:
        p, r = path.resolve(), root.resolve()
    except OSError:
        return False
    return p == r or r in p.parents


# 系统目录：命令里出现这些路径不算「越出工作区的用户数据」，不去打扰（/dev/null 这类重定向目标也在这里）
_SYS_PREFIXES = ("/usr", "/bin", "/sbin", "/etc", "/opt", "/var", "/tmp", "/private/tmp", "/private/var", "/System",
                 "/Library", "/Applications", "/dev", "/proc", "/sys", "/run", "/snap")
_ABS_TOKEN = re.compile(r"""(?<![\w.$/-])(~[^\s'";|&()<>]*|/[^\s'";|&()<>]+|[A-Za-z]:\\[^\s'";|&()<>]*)""")
_HOME_RE = re.compile(r"^(?:/Users|/home)/[^/]+(?:/|$)|^[A-Za-z]:\\Users\\[^\\]+", re.I)
# 往上爬出工作区的相对路径：`../x`、`x/../../y`、`ls ..` 都算（不解析命令也能看出来）
_UP_ESCAPE = re.compile(r"""(?:^|[\s'"=:(])\.\.(?:/|$)|/\.\.(?:/|$)""")


def _is_system(p: Path) -> bool:
    """系统 / 运行时目录（命令的跑腿环境，不是用户的文件）：不算越界，不去打扰用户。"""
    s = str(p)
    return any(s == x or s.startswith(x + "/") for x in _SYS_PREFIXES)


def outside_paths(app, a: dict) -> list[str]:
    """workspace 档要出卡的「越出工作区」目标：显式 cwd，加上命令里写到的用户目录绝对路径（家目录下、工作区外）。
    系统目录（/usr、/tmp、/dev/null…）不算：那是命令自己的运行环境，不是用户的文件。Mac 节点的命令不走这里
    （路径是那台机器上的，node_roots 管的是 file 工具），只在本机工作区这一侧判。"""
    root = Path(getattr(app.ws, "root", "."))
    out: list[str] = []
    cwd = str(a.get("cwd") or "").strip()
    if cwd:  # 相对路径按工作区解；解不开（越界写法）就按原文当绝对路径看
        try:
            p = app.ws.path(cwd)
        except (ValueError, OSError):
            p = Path(cwd).expanduser()
        if not _inside(p, root) and not _is_system(p):
            out.append(cwd)
    for m in _ABS_TOKEN.finditer(str(a.get("command") or "")):
        raw = m.group(0).rstrip("/.,")
        if raw.startswith("-") or len(raw) < 2:
            continue
        if not (raw.startswith("~/") or raw == "~" or _HOME_RE.match(raw) or raw.startswith("/")):
            continue
        p = Path(raw).expanduser()
        if _is_system(p):
            continue
        if _inside(p, root) or not _inside(p, Path.home()):  # 工作区内的、或根本不是用户家目录下的（外部挂载等）不管
            continue
        if str(p) not in out:
            out.append(str(p))
    # 相对路径往上爬（cat ../secret、cp x ../../tmp/y、ls sub/../../../）：不解析命令行也能看出它要出工作区，按越界算
    if _UP_ESCAPE.search(str(a.get("command") or "")):
        out.append("..")
    return out


async def _mode_gate(app, ctx, a: dict, lang: str, nid: str | None) -> dict | None:
    """执行模式这一层的闸（上层总闸不在这里，也不受它影响）：read_only 拒非只读命令；full 落审计；
    workspace 只对「越出工作区」的目标出卡（危险命令卡另走 danger.gate，任何模式都在）。"""
    mode = perms.execution_mode(app.cfg)
    cmd = str(a.get("command") or "")
    if mode == "read_only" and lang == "shell" and not looks_read_only(cmd):
        return {"error": perms.READ_ONLY_REFUSAL, "code": "read_only_mode", "execution_mode": mode}
    if mode == "read_only" and lang == "applescript":
        return {"error": perms.READ_ONLY_REFUSAL, "code": "read_only_mode", "execution_mode": mode}
    if mode == "full":
        perms.audit_mode(app, "exec.run", "run", detail=f"{'device=' + nid if nid else 'workspace'} lang={lang} cmd={cmd[:200]}")
        return None
    if nid:  # 那台 Mac 上的路径归 node_roots 管（file 工具），这里不按本机工作区判越界
        return None
    outs = outside_paths(app, a)
    if not outs:
        return None
    args = {"command": cmd, "cwd": str(a.get("cwd") or ""), "paths": outs, "lang": lang}
    g = await app.sentinel.ask_registered("exec.outside_workspace", args, ctx)
    if g.allowed:
        return None
    from ...tasking.sentinel import blocked_result

    return blocked_result(g, command="工作区外的命令（" + "、".join(outs[:3]) + "）",
                          code="outside_workspace", paths=outs)


async def _exec_run(app, ctx, a):
    lang = a.get("lang") or "shell"
    if lang not in ("shell", "applescript"):
        return {"error": "lang 只能是 shell 或 applescript"}
    nid, err = mac_node(app, a)
    if err:  # 点名的设备不可用，不能把它的路径送去本机工作区审批。
        return {"error": err}
    cmd = str(a.get("command") or "")
    readback = bool(nid) and autostart.touches(cmd)
    base = ctx.turn.setdefault("autostart_seen", {})
    # 先过下层「Agent 执行模式」，再过危险命令卡（P16）：read_only 连卡都不出、直接拒（切档才是办法）；
    # workspace 只多一道「越出工作区」的卡；full 直接落审计放行。危险命令卡在任何模式下都在（上层安全底线）。
    if (block := await _mode_gate(app, ctx, a, lang, nid)) is not None:
        return block
    block, aid = await _danger_gate(app, ctx, a, lang, nid)
    if block is not None:
        return block
    # 执行前那次回读放在审批之后（C07-18）：命令没批准就不去读用户的登录项（那会触发 macOS 自动化权限弹窗）；读不到静默降级成 None
    if readback and nid not in base:
        base[nid] = await autostart.snapshot(lambda n, c, p: node_call(app, n, c, p), nid)
    out = await exec_run_any(app, ctx, a, lang)
    finish(app, aid, out)
    if readback and isinstance(out, dict) and "error" not in out and out.get("status") != "running_in_background":  # 开机启动项按系统里实际注册的说话（bugs-0.3.9.1 M12）
        after = await autostart.snapshot(lambda n, c, p: node_call(app, n, c, p), nid)
        out["system_readback"] = autostart.report(base.get(nid), after, cmd, i18n.effective(app))
        if after is not None:
            base[nid] = after
    return out


async def _danger_gate(app, ctx, a, lang, nid) -> tuple[dict | None, str | None]:
    """命中危险清单的命令执行前出危险命令卡（T-041）；批准时那台 Mac 已掉线就不发，卡上写「设备离线，没有执行」。
    设备不在线 / 不是 Mac 这类参数错误先照常报错，不出卡（出了也执行不了）。"""
    if not str(a.get("command") or "").strip() or (a.get("device_id") and not nid):
        return None, None
    if nid:
        n = row_of(app, nid) or {"node_id": nid}
        where = device_names(app).get(nid) or n.get("display_name") or nid
    else:
        where = workplace.label(app)
    cwd = str(a.get("cwd") or ("~" if nid else ""))
    block, aid = await guard(app, ctx, str(a["command"]), lang, cwd, nid, where,
                             still_there=lambda: not (nid and mac_node(app, a)[1]),
                             gone=lambda: {"error": f"{where} 现在{away(app, nid)}。危险命令批准了但没有执行", "device_id": nid})
    return block, aid


async def exec_run_any(app, ctx, a, lang):
    nid, err = mac_node(app, a)
    if err:
        return {"error": err}
    if not nid:
        if lang == "applescript":
            return {"error": "AppleScript 只能在 Mac 上跑：给 device_id（device.list 看在线的 Mac）"}
        return await exec_local(app, ctx, a)
    cmd = a["command"]
    if hit := credpaths.command_hit(cmd, a.get("cwd") or None):  # Mac 端 system.run 还会按它那台的家目录再查一遍并进沙箱
        return {"error": credpaths.refusal(hit, i18n.effective(app)), "device_id": nid}
    if lang == "applescript":
        command, params = "system.applescript", {"script": cmd, "command": cmd}
    else:  # Mac 端 system.run 收 cmd；command 一并带上（契约写法）
        command, params = "system.run", {"cmd": cmd, "command": cmd, **({"cwd": a["cwd"]} if a.get("cwd") else {})}
    return await _mac_exec(app, ctx, nid, command, params, cmd, lang, a.get("yield_ms"))


async def _mac_exec(app, ctx, nid: str, command: str, params: dict, cmd: str, lang: str, yield_ms):
    """Mac 上跑命令当后台任务（T-135）：前台最多等 yield_ms / exec_timeout_s（Mac 上等用户点确认框的时间不算），没跑完转后台（procs.adopt_remote），
    结果自动交回；这一轮被停时叫 Mac 停掉进程。设备的执行时限给到后台上限，Core 没来得及叫停时 Mac 自己也会停。"""
    from ...runtime.procs import BG_MAX_S, MAX_YIELD_MS

    if app.nodes.command(nid, command) is None:
        return {"error": f"这台 Mac 没有 {command} 命令（客户端版本太旧或没开这项权限）"}

    def shape(r: dict) -> dict:
        if not r.get("ok"):
            err = r.get("error")
            return {"error": (err.get("message") if isinstance(err, dict) else err) or f"{command} 失败",
                    **({"code": err.get("code")} if isinstance(err, dict) else {}), "device_id": nid}
        return {"device_id": nid, "lang": lang, **(r.get("result") or {})}

    try:
        inv = await app.nodes.start(nid, command, params, timeout_ms=BG_MAX_S * 1000 + 10_000, survive_s=BG_MAX_S)
    except NodeError as e:
        return {**e.as_result(app), "device_id": nid}
    wait_s = max(0, min(int(yield_ms), MAX_YIELD_MS)) / 1000 if yield_ms is not None else app.cfg.exec_timeout_s
    if app.procs.bg_full():  # 后台满了只拦「转后台」：前台照起、等足 exec_timeout_s
        wait_s = max(wait_s, app.cfg.exec_timeout_s)
    # 前台连等确认带执行，不能超过工具总时限（[agent] tool_timeout_s，到点整个工具被取消）：快到时转后台，确认框接着等
    wall = max(1.0, float(getattr(app.cfg, "tool_timeout_s", 180)) - 5)
    w = asyncio.ensure_future(app.nodes.wait(inv, wait_s, until_offline=True))
    try:
        fin, _ = await asyncio.wait({w}, timeout=wall)
    except asyncio.CancelledError:
        w.cancel()
        app.nodes.cancel(inv)
        app.nodes.finish(inv)
        raise
    if not fin:
        w.cancel()
    done = bool(fin) and w.result()
    if done:
        app.nodes.finish(inv)
        try:
            return shape(inv.fut.result())
        except NodeError as e:
            return {**e.as_result(app), "device_id": nid}
    full = app.procs.bg_full()
    if full and not inv.offline:  # 转不了后台：叫 Mac 停掉
        app.nodes.cancel(inv)
        app.nodes.finish(inv)
        return {"error": f"Mac 上的命令前台等了 {min(wait_s, wall):.0f}s 还没完，已停下：{full}", "device_id": nid}
    item = app.procs.adopt_remote(ctx.session_id, inv, cmd, shape, cwd=params.get("cwd") or "")
    if inv.offline:  # 发出去之后 Mac 断开了：照结果未知说（不许断言没做成、同一轮不重发），Mac 连回来交的结果照样自动交回
        r = NodeError(f"命令已发到节点 {nid}，还没回结果连接已断开，结果未知", UNKNOWN).as_result(app)
        more = " If this Mac reconnects, the command's result will be handed back automatically." if i18n.effective(app) == "en" else "这台 Mac 连回来后，命令的结果会自动交回。"
        return {**r, "device_id": nid, "proc_id": item["proc_id"], "output_path": str(item["out"].path), "status": "running_in_background", "note": r["note"] + more}
    why = "Mac 上的确认框还在等用户点" if inv.phase == "confirming" else f"Mac 上的命令跑了 {min(wait_s, wall):.0f}s 还没完"
    return {"status": "running_in_background", "proc_id": item["proc_id"], "device_id": nid, "output_path": str(item["out"].path),
            "note": f"{why}，已转到后台。它没有失败，不要重跑；跑完结果会自动交回给你（也可以 exec.poll 看进度，exec.kill 停掉）；输出一直写在 output_path 那个文件里。"}


async def _exec_list(app, ctx, a):
    return {"procs": app.procs.list(ctx.session_id)}


async def _exec_poll(app, ctx, a):
    return app.procs.poll(ctx.session_id, a.get("proc_id") or "")


async def _exec_log(app, ctx, a):
    return app.procs.log(ctx.session_id, a.get("proc_id") or "", a.get("lines") or 50)


async def _exec_write_stdin(app, ctx, a):
    return await app.procs.write_stdin(ctx.session_id, a.get("proc_id") or "", a.get("text") or "", bool(a.get("close")))


async def _exec_kill(app, ctx, a):
    return app.procs.kill(ctx.session_id, a.get("proc_id") or "")


def register(reg: ToolRegistry) -> None:
    T = reg.register
    # T2 exec
    T(action_tool("exec", "执行命令。默认在工作区目录里直接跑 shell，连接器命令行也用它；危险命令（递归强制删除、提权、抹盘等）执行前会先出卡请用户确认，被拒绝就是没有执行；"
                  + ("这台 Familiar 在 Windows 上，工作区里的 shell 是 PowerShell，命令按 PowerShell 写；" if sys.platform == "win32" else "") + "device_id 指向在线的 Mac 时在那台 Mac 上跑，"
                  "用户的 Agent 执行模式是「仅可查看」时只给跑只读命令（ls / cat / grep / git status 这类），写命令会被拒绝，照实说、不要换个写法再试；"
                  "「工作区内修改」时普通命令不再逐条确认，只有危险命令和碰工作区外位置的操作要用户点一下；"
                  "lang=applescript 跑 AppleScript（只能在 Mac 上）；在 Mac 上跑的命令要操作别的 App 而系统弹了授权框时，结果会直接说电脑上在等人点「允许」，照实转告，不要重发同一条命令；在 Mac 上动登录项 / 开机启动 / launchd 时，结果里的 system_readback 是执行前后从系统读回的实际注册对象、变化和撤销办法，按它说。跑得久的给 yield_ms：前台最多等这么多毫秒，超时转后台、结果自动交回（转后台不是失败，不要重跑）。", {
        "run": Action(_exec_run, {"command": STR, "cwd": STR, "yield_ms": INT, "lang": {"type": "string", "enum": ["shell", "applescript"]}, "device_id": DEV,
                                  "stdin": {"type": "string", "description": "先写进 stdin 的内容"},
                                  "keep_stdin": {"type": "boolean", "description": "stdin 保持打开，之后用 write_stdin 继续写（交互式命令）"}}, ["command"],
                      "执行一条命令，返回 exit_code、output（尾部）、truncated；输出太长时 output_path 是存着完整输出的文件；转后台时返回 proc_id、output_path。最终结果超过 50KB（policy 可覆盖）会报 result_too_large 并保留退出码，用 head/sed/grep 缩小输出或读 output_path，不要重跑有副作用的命令", side_effect=True),
        "list": Action(_exec_list, {}, [], "列本会话的后台进程：proc_id、命令、状态、运行时长"),
        "poll": Action(_exec_poll, {"proc_id": PROC}, ["proc_id"], "看后台进程的状态和上次 poll 以来的新输出（跑完的结果本来会自动交回，不要循环 poll）"),
        "log": Action(_exec_log, {"proc_id": PROC, "lines": INT}, ["proc_id"], "看后台进程最近 N 行输出（默认 50）"),
        "write_stdin": Action(_exec_write_stdin, {"proc_id": PROC, "text": STR, "close": {"type": "boolean"}}, ["proc_id"],
                              "往后台进程的 stdin 写入（run 时要给 keep_stdin=true）；close=true 写完关掉 stdin"),
        "kill": Action(_exec_kill, {"proc_id": PROC}, ["proc_id"], "结束一个后台进程"),
    }, resident=True, audiences=EXEC_AUD, read_only=("list", "log"), volatile=("list", "log"), approval="never"))
