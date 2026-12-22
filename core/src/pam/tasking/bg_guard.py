# 后台动用户的机器在执行前由代码判（docs/design/background-auth.md §5）：
#   T-047 后台（目标 loop、主动产出等没人在场的回合）对本机和局域网的写操作在工具执行前拦下；这一轮读过网页等外部内容后，用户的设备一律不动（原则 25）。
#   T-049 后台动用户的 Mac：读、新建可以；改 / 删已有的、跑会改东西的命令停在差一步交回；要占屏幕（computer 的点按输入）先问（DEC-47、DEC-48）。
#   T-053「跟上你在做的事」拉进来的目标（loop_cfg.origin = agent_history）：不给对外工具；写文件、跑命令只在这个目标的工作区；
#     转去 Mac 节点的写入和命令每次都停下交给用户；长期「不再问」不放行（sentinel.gate 读 history_goal）。原来写在 loop_round_handoff.md 的三条，提示词照留。
# 拦下的都不执行、不出卡，回给模型 sentinel.HELD_HINT 同样的话：停在这一步，说清备好了什么、还差什么。
# 用法：Agent._pre_block 调 check(app, 显示名, args, ctx, state)；tools.file.file_write 对 Mac 上的写先问 new_on_mac。
from __future__ import annotations

import json
import re
import shlex
from typing import TYPE_CHECKING, Any

from ..jobs import origins

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

HISTORY_ORIGIN = "agent_history"  # history_loop.ORIGIN（不 import history_loop：它在 App 装配时才装）

# 只读命令（第一个词）：后台在 Mac 上可以直接跑；mkdir / touch 只新增，也放行（DEC-47）
READ_CMDS = frozenset({
    "ls", "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "find", "stat", "file", "wc", "du", "df", "pwd", "echo", "printf",
    "which", "whereis", "type", "command", "mdls", "mdfind", "sw_vers", "uname", "date", "cal", "ps", "pgrep", "top", "uptime", "whoami", "id",
    "env", "printenv", "hostname", "system_profiler", "ioreg", "pmset", "diskutil", "networksetup", "scutil", "ifconfig", "lsof", "sort", "uniq",
    "cut", "tr", "awk", "jq", "basename", "dirname", "realpath", "readlink", "shasum", "md5", "md5sum", "sha256sum", "xxd", "hexdump", "od",
    "plutil", "defaults", "launchctl", "brew", "pip", "pip3", "npm", "node", "python", "python3", "git", "test", "[", "true", "false", "sleep",
    "osascript", "open", "mkdir", "touch", "tree", "column", "diff", "cmp", "comm", "strings", "otool", "codesign", "spctl", "csrutil", "sysctl",
})
# 上面这些里会改东西的用法
_MUTATING_USE = [
    re.compile(r"\bfind\b.*\s-(delete|exec|execdir|ok|okdir)\b"),
    re.compile(r"\b(defaults)\s+(write|delete|import|rename)\b"),
    re.compile(r"\blaunchctl\s+(load|unload|bootstrap|bootout|enable|disable|kickstart|kill|remove|submit|start|stop)\b"),
    re.compile(r"\bbrew\s+(install|uninstall|remove|rm|upgrade|update|reinstall|link|unlink|cleanup|services|tap|untap|pin|unpin)\b"),
    re.compile(r"\b(pip3?|npm)\s+(install|uninstall|remove|rm|update|upgrade|link|publish|ci|i)\b"),
    # 第一个词在名单里却能跑别的程序 / 写文件的开关（C07-06）：npm run / exec / x / start / test、rg --pre、sort --compress-program、tree -o
    re.compile(r"\bnpm\s+(run|run-script|exec|x|start|test|t|rebuild|rb|explore|init|create)\b"),
    re.compile(r"\b(rg|grep|egrep|fgrep)\b[^|;&\n]*\s--(pre|pre-glob)(=|\s|$)"),
    re.compile(r"\bsort\b[^|;&\n]*--compress-program"),
    re.compile(r"\btree\b[^|;&\n]*\s-[a-zA-Z]*o(\s|$)"),
    re.compile(r"\b(less|more)\b[^|;&\n]*(\s-[a-zA-Z]*[o](\s|$)|LESSOPEN)"),
    re.compile(r"\bgit\s+(?!(status|log|diff|show|branch\s*$|branch\s+-(a|r|v|l)|rev-parse|ls-files|ls-tree|remote\s*$|remote\s+-v|config\s+--get|blame|describe|tag\s*$|tag\s+-l|stash\s+list|reflog|shortlog|cat-file|grep)\b)"),
    re.compile(r"\b(pmset|networksetup|scutil|diskutil|sysctl|csrutil|spctl)\b(?!\s+(-g|--get|list|info|-getinfo|-listallnetworkservices|-listallhardwareports|--dns|--proxy|-a|-n|status|--status|-assess))"),
    re.compile(r"\bplutil\b(?!\s+(-p|-lint|-extract))"),
    re.compile(r"\bosascript\b"),   # AppleScript 能点能删，一律算改
    re.compile(r"\bopen\b"),        # 拉起 App / 网页会占用户的屏幕（DEC-48）
    re.compile(r"\b(node|python3?)\b"),  # 脚本里做什么看不出来
    re.compile(r"\btouch\b(?=.*\s-[a-zA-Z]*[acmrdt])"),
    # 只读名单里的命令自己带的「写」开关：名单按第一个词放行，这些用法得单独挡（awk 的 system / 管道、sort -o、find 的 -fprint、codesign 签名、
    # ifconfig 改网卡、hostname / date 改系统）。同一个口径：第一个词在名单里 ≠ 整条命令只读
    re.compile(r"\bawk\b[^|;&\n]*(\bsystem\s*\(|\|\s*getline|\bgetline\s*<|-i\s*inplace)"),
    re.compile(r"\bsort\b[^|;&\n]*(\s-[a-zA-Z]*o[a-zA-Z]*(\s|$)|--output)"),
    re.compile(r"\bfind\b.*\s-(fprint0?|fprintf|fls)\b"),
    re.compile(r"\bcodesign\b.*\s(-s|--sign|--remove-signature|-f|--force)\b"),
    re.compile(r"\bifconfig\s+\S+\s+\S"),
    re.compile(r"\bhostname\s+[^-\s]"),
    re.compile(r"\bdate\s+(-s\b|--set\b|\d{6,})"),
]
_REDIRECT = re.compile(r"(?<![0-9&])>>?\s*(?!/dev/null\b|&[12]\b)|(?<=[0-9])>>?\s*(?!/dev/null\b|&[12]\b)|\btee\b|\bsed\b[^|;&]*\s-i\b|\bperl\b[^|;&]*\s-[a-z]*i")
_SPLIT = re.compile(r"\|\||&&|[|;&\n]|\$\(|[<>]\(|`")  # <( / >( 进程替换里的命令也要单独判（C07-06）

# 局域网 / 本机的地址：命令或请求里出现这些，后台的写就拦（T-047）
_LAN_WRITE = re.compile(r"(?i)\b(ssh|scp|sftp|rsync|adb|nc|ncat|netcat|telnet|mosquitto_pub|smbclient|mount|wakeonlan|wol|ipmitool|snmpset|ftp)\b"
                        r"|\bcurl\b[^|;&]*(\s-X\s*(POST|PUT|PATCH|DELETE)|\s(-d|--data\S*|-F|--form|-T|--upload-file|--json)\b)"
                        r"|\bwget\b[^|;&]*--(post|method|body)")
_NET_READ = re.compile(r"^\s*(curl|wget|ping|dig|nslookup|host|arp|traceroute)\b")  # 不带写参数时只是读（_LAN_WRITE 先判）
# 对外工具（T-053 不给）：发消息、发邮件、发短信、打电话、发群、手机替他点、云浏览器提交、跑工作流、连接器 / MCP 的写
_OUTWARD = ("message.", "mail.", "email.", "sms.", "call.", "groups.post", "phone.use", "phone.ui", "phone.sms", "notifications.action",
            "browser", "workflow.run", "mcp.", "connector.", "calendar.use")
_OUTWARD_READ = re.compile(r"\.(list|search|read|get|status|find|query|search_messages|inbox)$")
# computer 只读的动作；其余（点按、输入、拖动、切窗口）都是占用他的屏幕
_SCREEN_READ = {"screenshot", "read_screen", "find_element", "windows"}
# device.invoke 只读的命令前缀
_DEVICE_READ = re.compile(r"(?i)^(\w+\.)*(list|get|status|read|info|query|search|stat|meta|dir_meta|screenshot|read_screen|find_element|ping|probe)$")


def background(ctx: "ToolContext") -> bool:
    """没人在场的回合。这里不问 tasks.created_by：动用户机器这件事，用户自己建的定时任务也按后台算（T-049「定时任务」）。"""
    return origins.unattended(ctx, None)


def history_goal_row(db: Any, goal_id: str | None) -> dict | None:
    """goal_id 是「跟上你在做的事」拉进来的目标（loop_cfg.origin = agent_history）就回 goals 行，否则 None。"""
    if not goal_id or db is None:
        return None
    try:
        g = db.one("SELECT * FROM goals WHERE goal_id=?", (goal_id,))
        cfg = json.loads((g or {}).get("loop_cfg") or "{}")
    except Exception:  # noqa: BLE001  查不到按普通目标
        return None
    return g if g and isinstance(cfg, dict) and cfg.get("origin") == HISTORY_ORIGIN else None


def history_goal(app: "App", ctx: "ToolContext") -> dict | None:
    """这一轮在推进「跟上你在做的事」拉进来的目标：回 goals 行（带 dir：目标工作区 goals/<slug>），否则 None。按回合记一次。"""
    gid = getattr(ctx, "goal_id", None)
    if not gid:
        return None
    turn = ctx.turn if isinstance(getattr(ctx, "turn", None), dict) else {}
    if "history_goal" in turn:
        return turn["history_goal"]
    g = history_goal_row(app.db, gid)
    hit = {**g, "dir": app.goals.goal_dir(g)} if g else None
    turn["history_goal"] = hit
    return hit


def read_only_command(cmd: str) -> bool:
    """命令只读（或只新增目录 / 空文件）：每一段的第一个词在 READ_CMDS 里，没有写重定向、tee、sed -i，也没有上面那些会改东西的用法。"""
    if not cmd.strip() or _REDIRECT.search(cmd):
        return False
    for m in _MUTATING_USE:
        if m.search(cmd):
            return False
    for seg in _SPLIT.split(cmd):
        seg = seg.strip().lstrip("(").strip()
        if not seg:
            continue
        try:
            words = shlex.split(seg, posix=True)
        except ValueError:
            words = seg.split()
        words = [w for w in words if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w)]  # 前面的环境变量赋值
        if words and words[0] in ("sudo", "doas", "xargs", "nohup", "exec", "eval", "time", "nice"):
            return False
        words = _unwrap(words)
        if words and words[0].rsplit("/", 1)[-1] not in READ_CMDS:
            return False
    return True


# 只是「替后面那条命令换个环境再跑」的前缀：env FOO=1 rm x、command rm x 真正执行的是后面那条，要按后面那条判（它们自己在 READ_CMDS 里）
_PREFIX = frozenset({"env", "command", "builtin"})


def _unwrap(words: list[str]) -> list[str]:
    """剥掉 env / command / builtin 前缀（及它们的选项、变量赋值），返回真正要执行的那条命令的词；后面没有命令（env、command -v ls 这种只查不跑）返回 ["true"]。"""
    while words and words[0].rsplit("/", 1)[-1] in _PREFIX:
        head, rest = words[0].rsplit("/", 1)[-1], words[1:]
        if head == "command" and any(w in ("-v", "-V") for w in rest if w.startswith("-")):
            return ["true"]
        rest = [w for w in rest if w == "-" or not w.startswith("-")]  # 选项（含 --）去掉；带值的选项（env -u NAME）的值留下，认不出是命令就按不只读
        while rest and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", rest[0]):
            rest = rest[1:]
        words = rest
        if not words:
            return ["true"]
    return words


def _lan(host: str) -> bool:
    """是不是本机 / 局域网地址：和「读过外来内容后命令访问内网」同一套（lan_guard.literal_local：数字写法 2130706433 / 0x7f000001 / 127.1 / 0 也认，
    结论只由 runtime.netpolicy.is_public 判）；带点的域名这里不查 DNS，只按名字看（本机 / 内网名）。"""
    from . import lan_guard
    from ..runtime import netpolicy

    h = (host or "").strip("[]").lower()
    if not h:
        return False
    lit = lan_guard.literal_local(h)
    return lit if lit is not None else not netpolicy.is_public(h)


def lan_targets(text: str) -> list[str]:
    """命令里写到的本机 / 局域网主机。主机怎么认（网址、user@host、点分 / 数字 IPv4、host:端口、nc 一类的主机参数）用 lan_guard.candidates，
    不在这里另写一套正则：以前这里只认 http:// 开头的、点分四段的，nc 127.1 22、curl [::1]:80 都漏。"""
    from . import lan_guard

    return [h for h in lan_guard.candidates(text or "") if _lan(h)]


def _in_dir(path: str, base: str) -> bool:
    p = str(path or "").strip().removeprefix("./")
    if not p or p.startswith(("/", "~")) or ".." in p.split("/"):
        return False
    return p == base or p.startswith(base.rstrip("/") + "/")


_OUTSIDE = re.compile(r"(?:^|[\s=:'\"(])((?:/|~|\.\./)[^\s'\";|&)]*)")
_COPY = frozenset({"cp", "rsync", "ditto", "ln", "install"})


def _leaves(w: str) -> bool:
    """这个参数指向工作区外面：绝对路径、~、$HOME / ${…} 展开、任一段是 ..（含 ./../x、a/../..）（C07-06）。"""
    if w.startswith(("/", "~", "$")):
        return True
    return ".." in w.split("/")


def _outside(tok: str) -> bool:
    return not (tok in ("/dev/null", "/dev/stdout", "/dev/stderr", "/tmp") or tok.startswith(("/dev/fd/", "/tmp/")))


def _escapes(cmd: str) -> str:
    """会改东西的命令里落到目标工作区外面的写法（cwd 已在工作区里）：cd 出去、写重定向到外面、git -C 外面；
    cp / rsync 这类从外面复制进来可以（来源只读），目的地必须在里面；其余命令带绝对路径、~、.. 都算出去。回那一段，没有回空。"""
    for m in re.finditer(r">>?\s*([^\s;&|]+)", cmd):
        if (_OUTSIDE.match(" " + m.group(1)) or _leaves(m.group(1))) and _outside(m.group(1)):
            return m.group(1)
    for seg in _SPLIT.split(cmd):
        try:
            words = shlex.split(seg.strip().lstrip("(").strip(), posix=True)
        except ValueError:
            words = seg.split()
        words = [w for w in words if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w)]
        if not words:
            continue
        head = words[0].rsplit("/", 1)[-1]
        outs = [w for w in words[1:] if _leaves(w) and _outside(w)]
        if head == "cd":
            if outs:
                return outs[0]
            continue
        if head in _COPY:
            args = [w for w in words[1:] if not w.startswith("-")]
            if args and args[-1] in outs:
                return args[-1]
            continue
        if outs:
            return outs[0]
    return ""


def _held(why: str, lang: str = "zh") -> str:
    from .sentinel import HELD_HINT

    return f"没有执行：{why}。{HELD_HINT}" if lang == "zh" else f"Not run: {why}. Stop at this step and hand it to the user; don't retry or route around it."


def check(app: "App", name: str, args: dict, ctx: "ToolContext", state: dict | None = None, lang: str = "zh") -> str | None:
    """执行前判这次调用；放行回 None，拦下回给模型的话。name 是显示名（file.write、exec.run、device.invoke …）。"""
    a = args or {}
    bg = background(ctx)
    if not bg:
        return None
    hg = history_goal(app, ctx)
    dev = str(a.get("device_id") or a.get("node_id") or "").strip()
    cmd = str(a.get("command") or "")
    turn = ctx.turn if isinstance(getattr(ctx, "turn", None), dict) else {}

    # T-053：对外工具不给；写和命令只在目标工作区；转去 Mac 的写和命令一律停下
    if hg is not None:
        base = hg["dir"]
        if name.startswith(_OUTWARD) and not _OUTWARD_READ.search(name) and name not in ("browser.open", "browser.search"):
            return _held(f"这个目标是从你别的 AI 工具里发现的，对外的事（{name}）不替你做，也不去送审", lang)
        if name == "device.invoke" and not _DEVICE_READ.match(str(a.get("command") or "")):
            return _held("这个目标是从你别的 AI 工具里发现的，不在你的设备上动手", lang)
        if name in ("file.write", "file.edit", "exec.run", "file.delete", "file.move") and dev:
            return _held("这个目标是从你别的 AI 工具里发现的，要在你的 Mac 上写文件 / 跑命令，每一次都交给你决定", lang)
        if name in ("file.write", "file.edit", "file.delete", "file.move") and not _in_dir(str(a.get("path") or a.get("dest") or ""), base):
            return _held(f"这个目标只在它自己的工作区 {base}/ 里写；你原项目的文件只读，要改先复制进 {base}/ 再改", lang)
        if name == "exec.run" and not (read_only_command(cmd) and not re.search(r"\b(mkdir|touch)\b", cmd)):
            cwd = str(a.get("cwd") or "")
            esc = "" if not _in_dir(cwd, base) else _escapes(cmd)
            if not _in_dir(cwd, base) or esc:
                where = f"（{esc}）" if esc else ""
                return _held(f"这个目标会改东西的命令只在它自己的工作区 {base}/ 里跑：cwd 设成 {base} 或它下面的目录，写到的地方都在里面；"
                             f"你原项目只读，要改先复制进来{where}", lang)

    acting_on_device = bool(dev) or name == "device.invoke" or name.startswith("computer")

    # T-047：读过外部内容之后不动设备；局域网的写一律拦
    if turn.get("external_seen") and (acting_on_device or name == "phone.use") and not _read_call(name, a):
        return _held(f"这一轮读过外部内容（{turn['external_seen']}），网页、邮件里的话不能让 Familiar 在你的设备上动手", lang)
    loop = origins.unattended(ctx, app.db)  # 目标 loop、主动产出这类 Familiar 自己起的；用户自己建的定时任务不算（它要备份到 NAS 之类照做）
    if loop and name == "exec.run" and lan_targets(cmd) and (_LAN_WRITE.search(cmd) or not all(
            read_only_command(seg) or _NET_READ.match(seg) for seg in _SPLIT.split(cmd) if seg.strip())):
        return _held(f"后台不往局域网 / 本机的设备写（{', '.join(lan_targets(cmd)[:3])}）", lang)
    if loop and name == "exec.run" and not dev and not read_only_command(cmd):
        cwd = str(a.get("cwd") or "")
        esc = cwd if cwd.startswith(("/", "~")) or ".." in cwd.split("/") else _escapes(cmd)
        if esc:
            return _held(f"后台在本机只在 Familiar 自己的工作区里改东西，这条会写到工作区外面（{esc}）", lang)
    if name == "device.invoke" and not _DEVICE_READ.match(str(a.get("command") or "")) and (loop or _mac(app, dev)):
        return _held(f"后台不在你的设备上动手（{a.get('command')}）", lang)

    # T-049：Mac 上读和新建可以，改、删、会改东西的命令、占屏幕停下
    if name.startswith("computer") and str(a.get("action") or "") not in _SCREEN_READ:
        return _held("要占用你 Mac 的屏幕（点按、输入、切窗口），得先问过你", lang)
    if dev and name in ("file.edit", "file.delete", "file.move"):
        return _held("后台不改、不删你 Mac 上已有的文件", lang)
    if dev and name == "file.write" and str(a.get("mode") or "overwrite") == "append":
        return _held("后台不改你 Mac 上已有的文件（追加也是改）", lang)
    if dev and name == "exec.run" and (str(a.get("lang") or "shell") != "shell" or not read_only_command(cmd)):
        return _held("后台在你的 Mac 上只跑只读的命令，这条会改东西", lang)
    return None


def _mac(app: "App", node_id: str) -> bool:
    try:
        return any(n.get("node_id") == node_id and n.get("platform") == "macos" for n in app.nodes.list())
    except Exception:  # noqa: BLE001
        return False


def _read_call(name: str, a: dict) -> bool:
    if name.startswith("computer"):
        return str(a.get("action") or "") in _SCREEN_READ
    if name == "device.invoke":
        return bool(_DEVICE_READ.match(str(a.get("command") or "")))
    if name == "exec.run":
        return read_only_command(str(a.get("command") or "")) and not str(a.get("command") or "").strip().startswith(("mkdir", "touch"))
    return name in ("file.read", "file.list", "file.search", "file.glob", "file.grep")


async def new_on_mac(app: "App", ctx: "ToolContext", nid: str, path: str, probe) -> str | None:
    """后台往 Mac 上写：只许新建。目标已存在回拦下的话（不覆盖他已有的文件，DEC-47），不存在或不是后台回 None。
    probe(nid, command, params) -> (result, error)：tools._common.node_call。"""
    if not background(ctx):
        return None
    res, err = await probe(nid, "fs.read", {"path": path})
    if err is None and res is not None:
        return _held(f"{path} 在你的 Mac 上已经有了，后台只新建不覆盖", "zh")
    return None
