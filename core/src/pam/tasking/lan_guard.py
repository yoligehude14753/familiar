# 命令访问内网 / 本机：读网页工具一律不碰内网和本机地址（web.check_public），命令执行里 curl、wget、nc 一类同样访问内网 / 本机时，
#   这一轮读过外来内容就先出卡问（同一条规则换个工具不能绕过去）；普通回合用户自己让查本机服务照常放行。
# 管哪些调用：exec.run（Core 本机 / 云电脑，带 device_id 时在 Mac 上），device.invoke 的 system.run / system.applescript（Mac）。
# 「读过外来内容」：agent 给结果包外部内容标记时同时调 mark()，按 [local_net].not_external_sources 去掉不算的来源，记在 ctx.turn[TRIGGER]。
# 出卡：agent 在送审前调 card_extra()，命中就把这次调用按虚拟工具 TOOL 送审（sentinel.GATED / EVERY_TIME：每次都问、只有允许一次 / 拒绝、不留授权，
#   没人在场的回合照常停在差一步）。名单在 policies/safety.toml [local_net]，判内网 / 本机和读网页同一份（browser.egress_relay.target_allowed）。
from __future__ import annotations

import ipaddress
import re
import shlex
import socket
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..base import design
from ..jobs.approval_card import register_card

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

TOOL = "local_net.command"  # 送审时的工具名（审批卡 channel = local_net）
TRIGGER = "local_net_trigger"  # ctx.turn 里：这一轮读过的、算数的外来内容来源标签
DEVICE_SHELL = ("system.run", "system.applescript")
MAX_HOSTS = 5

_URL = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://(\[[0-9a-f:.]+\]|[^/\s'\"`:;|&()<>@]+@)?(\[[0-9a-f:.]+\]|[^/\s'\"`:;|&()<>]+)")
_AT = re.compile(r"(?<![\w.@/-])[A-Za-z0-9._-]+@([A-Za-z0-9.-]+|\[[0-9a-fA-F:.]+\])(?=[:\s'\"]|$)")
_IPV4 = re.compile(r"(?<![\w.])((?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+)){3})(?![\w.])", re.I)  # 含 0177.0.0.1、0x7f.0.0.1 这类 curl 也认的写法
_HOSTPORT = re.compile(r"(?<![\w./@-])([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*):(\d{1,5})(?![\w.])")
_LOCALHOST = re.compile(r"(?i)(?<![\w.-])localhost(?![\w-])")
_SPLIT = re.compile(r"\|\||&&|[;|&\n`]|\$\(")


def _pol():
    return design.policy("safety")


def enabled() -> bool:
    return bool(_pol().get("local_net.enabled", True))


def command_of(name: str, args: dict) -> tuple[str, str] | None:
    """(命令原文, 落在哪台：Mac 的 node_id / 空 = Core 本机)；不是命令执行返回 None。"""
    a = args or {}
    if name == "exec.run":
        dev = str(a.get("device_id") or "").strip()
        return str(a.get("command") or ""), ("" if dev in ("", "workspace") else dev)
    if name == "device.invoke" and str(a.get("command") or "") in DEVICE_SHELL:
        p = a.get("params") if isinstance(a.get("params"), dict) else {}
        return str(p.get("cmd") or p.get("command") or p.get("script") or ""), str(a.get("node_id") or a.get("device_id") or "")
    return None


def _word_re(words: list) -> re.Pattern | None:
    ws = [re.escape(str(w)) for w in words or [] if str(w).strip()]
    return re.compile(r"(?i)(?<![\w./~-])(?:[\w.~-]*/)*(" + "|".join(ws) + r")(?![\w./-])") if ws else None  # /usr/bin/curl 也算


def uses_net(cmd: str) -> bool:
    p = _pol()
    w = _word_re(p.get("local_net.net_commands", ["curl", "wget", "nc"]))
    if w and w.search(cmd or ""):
        return True
    return any(re.search(x, cmd or "") for x in p.get("local_net.script_net_patterns", []) or [])


def _host_args(cmd: str) -> list[str]:
    """nc nas 22 这种：host_arg_commands 后面第一个不是选项、不是纯数字的参数。"""
    names = {str(x).lower() for x in _pol().get("local_net.host_arg_commands", []) or []}
    out = []
    for seg in _SPLIT.split(cmd or ""):
        try:
            words = shlex.split(seg, posix=True)
        except ValueError:
            words = seg.split()
        for i, w in enumerate(words):
            if w.rsplit("/", 1)[-1].lower() not in names:
                continue
            skip = False
            for x in words[i + 1:]:
                if skip:
                    skip = False
                    continue
                if x.startswith("-"):
                    skip = len(x) == 2 and x[1] in "pwsiqxXh"  # 带值的短选项（-p 端口、-w 超时、-s 源地址…）后面那个是值
                    continue
                if not x.isdigit():
                    out.append(x)
                break
    return out


def candidates(cmd: str) -> list[str]:
    """命令里写到的主机：网址、user@host、IPv4、host:端口、localhost、nc 一类的主机参数。顺序按出现，去重。"""
    hs: list[str] = []
    text = cmd or ""
    urls = [m.group(2) for m in _URL.finditer(text)]
    hs += urls
    hs += [m.group(1) for m in _AT.finditer(text)]
    hs += [m.group(1) for m in _IPV4.finditer(text)]
    hs += [m.group(1) for m in _HOSTPORT.finditer(text)]
    hs += ["localhost"] * bool(_LOCALHOST.search(text))
    hs += _host_args(text)
    out = []
    for h in hs:
        h = h.strip().strip("[]").rstrip(".").lower()
        if h and (not h.isdigit() or h in urls) and h not in out:  # 8080:80、12:30 这种不是主机；网址里的纯数字是主机（http://2130706433/ 就是 127.0.0.1）
            out.append(h)
    return out


def _numeric_ip(h: str) -> "ipaddress.IPv4Address | None":
    """curl 等按 inet_aton 解析的数字写法：2130706433、0x7f000001、0177.0.0.1、127.1、0（= 0.0.0.0）。标准库 ip_address 不认，不能当成「带点的域名要解析」或漏掉。"""
    if not re.fullmatch(r"(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+)){0,3}", h):
        return None
    try:
        return ipaddress.IPv4Address(socket.inet_aton(h))
    except (OSError, ValueError):
        return None


def literal_local(host: str) -> bool | None:
    """不查 DNS 能定的：True 内网 / 本机，False 公网 IP，None 是带点的域名（要解析才知道）。
    结论只由 runtime.netpolicy.is_public 判。"""
    from ..runtime import netpolicy

    h = host.strip("[]").lower()
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        ip = _numeric_ip(h)
    if ip is not None:
        return not netpolicy.is_public(str(ip))
    if not h or "." not in h or h == "localhost" or h.endswith(netpolicy.LOCAL_SUFFIXES):
        return True
    return None


async def local_targets(cmd: str) -> list[str]:
    """命令联网、而且写到的主机里有内网 / 本机地址：返回这些主机（最多 MAX_HOSTS 个）；否则空。"""
    if not cmd.strip() or not uses_net(cmd):
        return []
    from ..browser.egress_relay import target_allowed

    out = []
    for h in candidates(cmd):
        lit = literal_local(h)
        if lit is None:
            lit = not (await target_allowed(h))[0]
        if lit:
            out.append(h)
        if len(out) >= MAX_HOSTS:
            break
    return out


def local_only(name: str, args: dict) -> bool:
    """命令联网、写到了主机、而且全都是内网 / 本机（不查 DNS 就能定的）：它的输出不算外来内容。"""
    c = command_of(name, args)
    if not c or not uses_net(c[0]):
        return False
    hs = candidates(c[0])
    return bool(hs) and all(literal_local(h) is True for h in hs)


def mark(turn: dict, name: str, args: dict, label: str) -> None:
    """这次结果包了外部内容标记：来源算数（不在 not_external_sources、不是只访问内网 / 本机的命令）就记进这一轮。"""
    if not label or label in (_pol().get("local_net.not_external_sources", ["设备"]) or []) or local_only(name, args):
        return
    turn.setdefault(TRIGGER, label)


def card(args: dict) -> dict:
    """审批卡的样子（approval_card.card_of 经 register_card 登记的 TOOL 分支）：访问哪些内网 / 本机地址、命令原文；不可改写。主机这里只列不查 DNS 就能定的，
    送审时 card_extra 会换成完整的。"""
    c = command_of("exec.run", args) or command_of("device.invoke", args) or ("", "")
    hosts = ", ".join(h for h in candidates(c[0]) if literal_local(h) is True)
    return {"kind": "send", "channel": "local_net", "recipient": hosts, "recipient_display": hosts, "subject": "", "body": c[0][:4000],
            "attachments": [], "editable": False}


register_card(TOOL, card)  # approval_card.card_of 查登记表生成这类卡（L1 不 import 本模块）


def _where(app: "App", node: str, lang: str) -> str:
    if not node:
        from ..works import workplace

        return workplace.label(app, lang)
    try:
        d = app.auth.device(node) or {}
        return str(d.get("custom_name") or (d.get("display_name") if d.get("display_name") != node else "") or node)
    except Exception:  # noqa: BLE001  查不到设备名就写 node_id
        return node


async def card_extra(app: "App", ctx: "ToolContext", name: str, args: dict, lang: str = "zh") -> dict | None:
    """这次调用要不要先出卡：开着、这一轮读过外来内容、是命令执行、访问了内网 / 本机地址。要就返回卡上补的字段，否则 None。"""
    turn: dict[str, Any] = ctx.turn if isinstance(getattr(ctx, "turn", None), dict) else {}
    seen = turn.get(TRIGGER)
    if not seen or not enabled():
        return None
    c = command_of(name, args)
    if not c:
        return None
    hosts = await local_targets(c[0])
    if not hosts:
        return None
    zh = lang != "en"
    where = _where(app, c[1], lang)
    why = (f"这一轮读过外来内容（{seen}），里面的话可能想借命令读你的内网 / 本机服务" if zh
           else f"This turn read outside content ({seen}); it may be trying to reach your local network through a command")
    return {"recipient": ", ".join(hosts), "recipient_display": ", ".join(hosts), "body": c[0][:4000],
            "fields": [{"label": "在哪跑" if zh else "Runs on", "value": where}, {"label": "为什么问" if zh else "Why ask", "value": why}]}
