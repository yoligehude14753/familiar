# 节点：客户端（macOS / Android / web）经网关 node.register 登记命令；agent 的 device{action:invoke}（以及 file/exec 带 device_id）转成 invoke 帧下发，
# 等客户端回 client.invoke.result（超时即失败）。另保留进程内假节点 "echo" 供测试与无客户端时使用。describe(node_id) 给 device.describe 用。
# 审批照 Muse：节点命令直接执行，只有代表用户对外发送 / 付款的命令（OUTWARD）要审批。
# 设备有三种状态：在线；没响应（没答心跳、连接还留着，silence()）——不往它上面发命令，要用到时 rouse() 先试一次；断开（detach()）。
# 报给模型的说法只在 away() 一处出：没响应和不在线分开说。
from __future__ import annotations

import asyncio
import json
import logging
import platform
import re
import sqlite3
import time
from typing import TYPE_CHECKING, Awaitable, Callable

from ..base.toolresult import UNKNOWN
from ..base.turn_context import CURRENT_SESSION
from ..base import presence
from ..runtime import shutdown
from ..store.db import dumps, missing_table, new_id, now
from ..jobs import bg

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ..store.db import DB
    from ..store.events import EventBus

FAKE_NODES = {
    "echo": {
        "display_name": "Echo 假节点",
        "platform": "fake",
        "commands": {
            "echo": {"description": "原样返回 text", "timeout_ms": 10000},
            "device.info": {"description": "返回节点信息", "timeout_ms": 10000},
            "notify": {"description": "在节点上弹通知", "timeout_ms": 10000},
        },
    }
}
# 代表用户对外说话 / 花钱的节点命令（sms.draft 只拟稿，不在此列）
# phone.dial：安卓拨号命令；打电话替用户对外说话，每次出写明号码的卡（T-005，安卓 NodePolicy.OUTWARD 据此不再问第二遍）
OUTWARD = {"sms.send", "call.place", "phone.dial", "email.send", "message.send", "payment.pay", "purchase"}
DEFAULT_TIMEOUT_MS = 10000
SendFn = Callable[[dict], Awaitable[None]]
# 设备上在等用户点确认框（client.invoke.progress phase=confirming）的时间不算进执行时限，但最多这么久（Mac 那边排队 + 挂出来的确认框合计不超过它）
CONFIRM_MAX_S = 600
OUT_MAX = 256_000  # 每条 invoke 留最近这么多字节的流式输出（client.invoke.progress output）


NOT_SENT = "not_sent"
SCREEN_CMDS = ("computer.", "screen.")  # 要看得见、点得到屏幕的命令：Mac 锁屏时做不了
STATE_NOTE = {
    "locked": "这台 Mac 锁屏了，屏幕上的操作（点按、打字、截屏、读屏）现在做不了，要他先解锁；命令行和读写文件照样能做",
    "sleeping": "这台 Mac 睡着了（合盖或休眠），叫醒后会自己连回来",
    "quit": "这台 Mac 上的 Familiar 退出了，要他在 Mac 上重新打开 Familiar",
}
STATE_NOTE_BY_PLATFORM = {
    "macos": STATE_NOTE,
    "windows": {
        "locked": "这台 Windows 电脑锁屏了，屏幕上的操作（点按、打字、截屏、读屏）现在做不了，要他先解锁",
        "sleeping": "这台 Windows 电脑睡着了（睡眠或休眠），叫醒后会自己连回来",
        "quit": "这台 Windows 电脑上的 Familiar 退出了，要他在 Windows 上重新打开 Familiar",
    },
    "linux": {
        "locked": "这台 Linux 电脑锁屏了，屏幕上的操作（点按、打字、截屏、读屏）现在做不了，要他先解锁",
        "sleeping": "这台 Linux 电脑睡着了（睡眠或休眠），叫醒后会自己连回来",
        "quit": "这台 Linux 电脑上的 Familiar 退出了，要他在 Linux 上重新打开 Familiar",
    },
}


def state_note(platform_: str, state: str) -> str:
    """按平台说清楚这台电脑怎么用不了（Mac / Windows / Linux 措辞不同，查不到时退回通用/ Mac 说法）。"""
    table = STATE_NOTE_BY_PLATFORM.get(platform_ or "", STATE_NOTE)
    return table.get(state, "")
# bugs-0.3.9.1 M15：命令已经发到设备、还没回结果连接就断了（用户关了 App）或超时，设备上多半照样跑完了；
# 模型把旧文案「invoke 未完成」读成「没送到」，断言没做成并重发了一遍有副作用的命令。结果未知的失败带上这段说明。
UNKNOWN_NOTE = {
    "zh": "命令已经发到设备上，只是没等到回传结果：设备上可能已经做完了。不要说没做成，也不要重发同样的命令（可能会做两遍）；"
          "告诉用户结果还没确认，等设备重新连上后先用只读的方式核实（读文件、看输出、查列表），按核实到的事实说。",
    "en": "The command reached the device but no result came back, so it may well have finished there. Do not say it failed and do not send "
          "the same command again (it could run twice). Tell the user the result is not confirmed yet; once the device is back, check read-only "
          "(read the file, look at the output or list) and report what you find.",
}


def _cancelable(inv: "Invocation") -> bool:
    if inv.platform in DESKTOPS:
        return True
    return inv.platform == "android" and not inv.command.startswith("phone.task") and not shutdown.stopping()


class Invocation:
    """一条发出去的 invoke：fut 等结果；phase 是设备报的阶段（confirming = 在等用户点确认框，不计时）；buf/total 是设备流式报回的输出（环形，同 procs）。"""

    def __init__(self, iid: str, node_id: str, command: str, fut: asyncio.Future, platform_: str, clock: Callable[[], float]):
        self.iid, self.node_id, self.command, self.fut, self.platform = iid, node_id, command, fut, platform_
        self._clock = clock
        self.started = clock()
        self.phase = "running"
        self.paused = 0.0  # 累计在等确认的秒数
        self._pause_at: float | None = None
        self.buf = bytearray()
        self.total = 0
        self.cancelled = False
        self.offline = False  # survive 的 invoke：连接断了、在等设备连回来补交
        self.changed = asyncio.Event()

    def ran_s(self) -> float:
        """执行了多久：不含等确认的时间。"""
        t = self._clock()
        return t - self.started - self.paused - (t - self._pause_at if self._pause_at is not None else 0.0)

    def confirm_s(self) -> float:
        return self._clock() - self._pause_at if self._pause_at is not None else 0.0

    def set_phase(self, phase: str) -> None:
        if phase == self.phase or phase not in ("confirming", "running"):
            return
        t = self._clock()
        if phase == "confirming":
            self._pause_at = t
        elif self._pause_at is not None:
            self.paused += t - self._pause_at
            self._pause_at = None
        self.phase = phase
        self.changed.set()

    def add_output(self, text: str) -> None:
        b = text.encode()
        self.buf += b
        if len(self.buf) > OUT_MAX:
            del self.buf[: len(self.buf) - OUT_MAX]
        self.total += len(b)
        self.changed.set()


OFFLINE = "不在线"
# 没答心跳、连接还留着：和真断开分开说（16:53 的事故：机器只是忙，被说成了不在线）。电脑多半是忙或合盖，手机多半是被系统挂到后台
SILENT = "没响应：连接还在，心跳没回音，可能{why}；命令没有发出，过一会儿可以再试"
SILENT_WHY = {"android": "被系统挂到后台或正忙", "ios": "被系统挂到后台或正忙"}
SILENT_WHY_DEFAULT = "正忙或合盖睡着了"


class NodeError(RuntimeError):
    """outcome：not_sent = 命令没发出去（不在线、没响应、发送失败），可以照常重试；unknown = 已发出、结果没回来（连接断开、超时）。"""

    def __init__(self, message: str, outcome: str = NOT_SENT):
        super().__init__(message)
        self.outcome = outcome

    def as_result(self, app=None) -> dict:
        """工具返回：{"error"}；结果未知的再带 outcome=unknown 和 note（agent 据此不让重发、不许断言没做成）。"""
        if self.outcome != UNKNOWN:
            return {"error": str(self)}
        from ..base import locale as i18n
        try:
            lang = i18n.effective(app)
        except AttributeError:  # 测试替身没有 cfg
            lang = "zh"
        return {"error": str(self), "outcome": UNKNOWN, "note": UNKNOWN_NOTE.get(lang, UNKNOWN_NOTE["zh"])}


STOPPED = "stopped"  # 设备回的错误码：用户在设备上点了停止 / 按了 Esc（Mac 提示条，T-133）


def stopped_by_user(out) -> bool:
    """节点结果是不是「用户在设备上停下了」：{"ok": false, "error": {"code": "stopped"}}。"""
    if not isinstance(out, dict) or out.get("ok"):
        return False
    err = out.get("error")
    return isinstance(err, dict) and err.get("code") == STOPPED


def ask_switch(given: str, alt: str, key: str, alt_id: str, silent: bool = False) -> str:
    """DEC-33：用户点名的设备不在线、另一台同类设备在线时不自己换（只读、改动都一样），先问他。given / alt 是给人看的称呼。
    silent：点名的那台连接还在、只是没答心跳（刚试过），照实说没响应。这是给模型的工具结果：只交代事实，问用户的话由模型自己写。"""
    state = "没响应" if silent else "不在线"
    return (f"{given} {state}，没有做；{alt} 在线。换设备之前先用你自己的话问用户是否改用 {alt}，"
            f"他同意后把 {key} 改成 {alt_id} 再调；不要自己换")


def away(app, node_id: str) -> str:
    """工具层报「这台设备用不了」时的说法（Nodes.away）；测试替身没有这个方法时就是不在线。"""
    fn = getattr(getattr(app, "nodes", None), "away", None)
    return fn(node_id) if fn else OFFLINE


async def rouse(app, platforms: tuple[str, ...] | None = None, command: str | None = None) -> None:
    """没点名设备的工具在选设备前调（Nodes.rouse_for）：能做这件事的设备里有没响应的，先试一次。"""
    fn = getattr(getattr(app, "nodes", None), "rouse_for", None)
    if fn:
        await fn(platforms, command)


async def rouse_named(app, node_id: str) -> None:
    """点名用某台设备前调（Nodes.rouse）：它没答心跳、连接还在，先试一次；刚意外断开、多半在重连，先等它连回来（Nodes.come_back）；别的情况什么都不做。"""
    nodes = getattr(app, "nodes", None)
    if not node_id or not hasattr(nodes, "rouse"):
        return
    n = find(nodes.list(), node_id)  # 写的是设备名也认
    if n is not None and n.get("silent"):
        await nodes.rouse(n["node_id"])
    elif n is not None and n.get("reconnecting") and hasattr(nodes, "come_back"):
        await nodes.come_back(n["node_id"])


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", "", str(s or "")).casefold()


def _names(n: dict) -> list[str]:
    """一台设备能被叫的名字：设备名本身，和去掉「xxx的」前缀的部分（「admin的MacBook Air」也叫「MacBook Air」）。太短的不算"""
    full = _norm(n.get("display_name"))
    short = full.split("的", 1)[1] if "的" in full else ""
    return [x for x in (full, short) if len(x) >= 3]


def row_of(app, node_id: str) -> dict | None:
    """按 node_id 取节点那一行（device.list 里的样子）；没有这台是 None。手机 / 设备工具取「这台现在在不在线」都从这里读。"""
    return next((n for n in app.nodes.list() if n.get("node_id") == node_id), None)


def find(nodes: list[dict], ref: str | None) -> dict | None:
    """按 node_id 找；找不到再按设备名（忽略大小写和空格）找，名字对上不止一台时不猜，返回 None。"""
    ref = str(ref or "").strip()
    if not ref:
        return None
    hit = next((n for n in nodes if n.get("node_id") == ref), None)
    if hit is not None:
        return hit
    key = _norm(ref)
    named = [n for n in nodes if key in _names(n)]
    return named[0] if len(named) == 1 else None


def ranked(nodes: list[dict]) -> list[dict]:
    """选节点用的顺序：在线的排前面；同为在线 / 离线的按 last_seen_at 降序（最近连上或刚回过结果的排前）。稳定排序，没时间戳的排最后。"""
    return sorted(nodes, key=lambda n: (0 if n.get("online") else 1, -(n.get("last_seen_at") or 0)))


def cmd_names(n: dict) -> set[str]:
    """nodes.list() 里 commands 两种形状：注册节点是 [{name, description}]，假节点是 [name]。"""
    return {c["name"] if isinstance(c, dict) else c for c in n.get("commands") or []}


def public_nodes_of(source: object) -> list[dict]:
    """Public device rows from a Nodes service (or a test double that only exposes list()).
    Synthetic Echo nodes (platform == "fake") are internal and never part of the public device set."""
    fn = getattr(source, "public_nodes", None)
    if callable(fn):
        rows = fn()
    else:
        lister = getattr(source, "list", None)
        rows = lister() if callable(lister) else []
    if not isinstance(rows, (list, tuple)):
        return []
    return [n for n in rows if isinstance(n, dict) and n.get("platform") != "fake"]


def label(n: dict) -> str:
    """给人 / 给模型看的设备称呼：「设备名」(node_id)；没有设备名（或和 node_id 一样）只写 node_id。"""
    name = n.get("display_name") or ""
    return f"「{name}」({n['node_id']})" if name and name != n["node_id"] else n["node_id"]


# ---------- 选设备：手机任务 / 手机工具 / 对外发送 / 电脑与剪贴板 / 浏览器共用这一份 ----------
OK, NOT_FOUND, WRONG_PLATFORM, NO_COMMAND, ASK, OFFLINE_PICK, NONE_USABLE = "ok", "not_found", "wrong_platform", "no_command", "ask", "offline", "none"
PHONES = ("android", "ios")
DESKTOPS = ("macos", "windows", "linux")
_ready_check: Callable[[object], dict | None] | None = None


def set_ready_check(fn: Callable[[object], dict | None] | None) -> None:
    """「手机就绪」的判断由 phone_use 启动时登记进来（nodes 不反向 import phone_use）；fn(app) 返回最合适的那台就绪节点，没有返回 None。"""
    global _ready_check
    _ready_check = fn


class Pick:
    """pick 的结果。node：选中的节点（code=no_command 时是点名的那台，没报需要的命令，由调用方决定怎么说）；error：给模型看的说明，选不出才有；
    code：ok / not_found / wrong_platform / no_command / ask / offline / none；ready：need_ready 为真时有没有就绪的设备，没有就退回选最近活跃的在线那台。"""
    __slots__ = ("node", "error", "code", "ready")

    def __init__(self, node: dict | None = None, error: str | None = None, code: str = OK, ready: bool = True):
        self.node, self.error, self.code, self.ready = node, error, code, ready

    @property
    def node_id(self) -> str | None:
        return self.node["node_id"] if self.node else None

    def __iter__(self):  # node, err = pick(...)
        return iter((self.node, self.error))

    def __repr__(self) -> str:
        return f"Pick({self.code}, {self.node_id}, {self.error!r})"


def _kind(n: dict) -> str:
    return "phone" if n.get("platform") in PHONES else str(n.get("platform") or "")


def _noun(n: dict) -> str:
    """称呼这台设备的名词：手机 / iPhone / 这台 Mac / 这台 Windows 电脑 / 这台 Linux 电脑 / 这台设备。"""
    return {"android": "手机", "ios": "iPhone", "macos": "这台 Mac", "windows": "这台 Windows 电脑", "linux": "这台 Linux 电脑"}.get(
        str(n.get("platform")), "这台设备")


def _group(platforms: tuple[str, ...]) -> str:
    want = set(platforms)
    if want and want <= set(PHONES):
        return "手机"
    if want and want <= set(DESKTOPS):
        return "电脑"
    return "设备"


def pick(app, *, platforms: tuple[str, ...], need_cmds: dict[str, tuple[str, ...]] | None = None, device_id: str | None = None,
         need_ready: bool = False, what: str = "", ordered: bool = False) -> Pick:
    """选用哪台设备（DEC-33、bugs-0.3.7 A3）：
    · 给了 device_id（node_id 或设备名）→ 用它；它不在线而同类设备在线时不自己换，返回 code=ask 让模型先问用户；都不在线就说清每台的状态。
    · 没给 → 在线的、平台在 platforms 里的设备取最近活跃的（ordered=True 时先按 platforms 的顺序）；一台都没有返回 code=none 并说清原因。
    · need_cmds：{平台: 命令们}，该平台的设备必须登记了这些命令才算（没列的平台不查）。
    · need_ready：没点名时优先取「就绪」的那台（判断由 phone_use 登记，见 set_ready_check）；没有就绪的退回选最近活跃的在线设备，
      返回 ready=False，由调用方照那台的实际状态报差哪一步。
    · what：点名的设备平台不对时的说法。"""
    need = need_cmds or {}

    def has_cmds(n: dict) -> bool:
        return all(c in cmd_names(n) for c in need.get(str(n.get("platform")), ()))

    allnodes = public_nodes_of(app.nodes)
    rows = [n for n in allnodes if n.get("platform") in platforms and has_cmds(n)]
    online = ranked([n for n in rows if n.get("online")])
    if ordered:
        online.sort(key=lambda n: platforms.index(n["platform"]))
    group = _group(platforms)
    if device_id:
        hit = find(ranked(allnodes), device_id)
        if hit is None:
            return Pick(error=f"找不到设备 {device_id}（先 device.list 看已配对设备）", code=NOT_FOUND)
        who = f"{_noun(hit)} {label(hit)}"
        if hit.get("platform") not in platforms:
            return Pick(error=f"设备 {label(hit)}（platform={hit.get('platform') or '未知'}）不行：{what or f'这里只能用{group}'}", code=WRONG_PLATFORM)
        if not hit.get("online"):
            note = app.nodes.offline_note(hit["node_id"]) if hasattr(app.nodes, "offline_note") else ""
            note = f"（{note}）" if note else ""
            alt = next((n for n in online if n["node_id"] != hit["node_id"] and _kind(n) == _kind(hit)), None)
            if alt is not None:
                return Pick(error=ask_switch(who, f"{_noun(alt)} {label(alt)}", "device_id", alt["node_id"], bool(hit.get("silent"))) + note, code=ASK)
            others = [n for n in rows if n["node_id"] != hit["node_id"] and _kind(n) == _kind(hit)]
            tail = f"，{'、'.join(label(n) for n in others)} 也不在线" if others else ""
            return Pick(error=f"{who} {away(app, hit['node_id'])}{tail}{note}" + ("；手机要打开 Familiar 并连上才能用" if _kind(hit) == "phone" else ""), code=OFFLINE_PICK)
        if not has_cmds(hit):
            miss = [c for c in need.get(str(hit.get("platform")), ()) if c not in cmd_names(hit)]
            return Pick(node=hit, error=f"{who} 没有上报命令 {'、'.join(miss)}：App 版本旧，或这项能力没开", code=NO_COMMAND)
        return Pick(hit)
    ready = True
    if need_ready:
        best = _ready_check(app) if _ready_check else None
        if best is not None and best.get("platform") in platforms and best.get("online"):
            return Pick(best)
        ready = False
    if online:
        return Pick(online[0], ready=ready)
    quiet = next((n for n in ranked(rows) if n.get("silent")), None)
    if quiet is not None:
        return Pick(error=f"{_noun(quiet)} {label(quiet)} {away(app, quiet['node_id'])}", code=NONE_USABLE, ready=ready)
    if rows:
        return Pick(error=f"{group}都不在线：{'、'.join(label(n) for n in ranked(rows))}" + ("；手机要打开 Familiar 并连上才能用" if group == "手机" else ""),
                    code=NONE_USABLE, ready=ready)
    return Pick(error=f"没有可用的{group}：还没有配对，或没有上报需要的能力" + ("；手机要打开 Familiar 并连上才能用" if group == "手机" else ""), code=NONE_USABLE, ready=ready)


class Nodes:
    def __init__(self, db: "DB | None" = None, bus: "EventBus | None" = None):
        self.db = db
        self.bus = bus
        self.on_register: list[Callable[[str, str, str], None]] = []  # node.register 记完节点行后调 (node_id, platform, display_name)：设备登记簿（auth）据此补一行，节点这边不碰它的表
        # node_id -> 这台设备登记过的各条连接的发送协程，最新的在最后；同一设备可同时有几条（换线路重连时新旧并存、两个客户端共用 node_id），
        # 任一条还在就算在线，invoke 发最新那条（bugs-0.3.9.2 N3）
        self._conns: dict[str, list[SendFn]] = {}
        self._pending: dict[str, asyncio.Future] = {}
        self._owner: dict[str, tuple[str, SendFn]] = {}  # invoke_id -> (node_id, 发出它的连接)；连接断开时立即失败
        # 跨短暂断线的 invoke（phone.task，bugs-0.3.9.2 A9）：invoke_id -> 断线后最多再等几秒。期间节点重连上来照样收它的结果
        self._survive: dict[str, float] = {}
        self._left: dict[str, float] = {}  # node_id -> 最近一次断开的 monotonic 时间（短暂断线不当离线，A5）
        # node_id -> 没答心跳、但连接还留着的那些连接（silence）：不算在线，命令不往上发；醒了 attach 回来，真断了 detach 清掉
        self._quiet: dict[str, list[SendFn]] = {}
        self.prober: Callable[[str], Awaitable[bool]] | None = None  # 网关装上：对没响应的设备立刻补发一次心跳、等回音（rouse 用）
        # App 装上 agent.cancel(sid, how="user")：设备回 stopped 时按用户停止结束这一轮（user_stopped）；nodes 不反向 import turn
        self.on_user_stop: Callable[[str], object] | None = None
        self._rousing: dict[str, asyncio.Future] = {}  # 正在试的设备：同时来的几个调用等同一次
        self._roused: dict[str, float] = {}  # node_id -> 上次试过没回音的 monotonic 时间（retry_after_s 内不重复等）
        self._inv: dict[str, Invocation] = {}
        self._cancel_later: dict[str, set[str]] = {}  # node_id -> 要停的 invoke_id：停的时候设备不在线，连上就发 invoke.cancel
        self.clock: Callable[[], float] = time.monotonic  # 执行时限按它算（测试换成假时钟）
        # 电脑自己报的状态（node.state / node.register 的 state）：在线时 locked / active；断开前报的 sleeping / quitting 留到它再连上
        self._screen: dict[str, str] = {}
        self._gone: dict[str, str] = {}
        # node_id -> 连接意外断掉的 monotonic 时间（换线路、App 更新后重开）：presence 的 reconnect_wait_s 内算「在重连」，要用它的工具先等它连回来。
        # 被移除 / 重新配对（detach 不带 send）、先没响应再断（睡着或卡住）、断开前自己报了睡眠 / 退出的不算。
        self._dropped: dict[str, float] = {}
        self._boot()

    def _boot(self) -> None:
        """Core 刚起来：重启前不久还连着的设备（last_seen_at 在 presence 的 boot_recent_s 内）都还没来得及连回来，当它们这一刻刚断开，
        用到时先等它（重启那一下不算不在线）；早就断开的不算。"""
        if not self.db:
            return
        try:
            rows = self.db.all("SELECT node_id, last_seen_at FROM nodes")
        except sqlite3.OperationalError as e:  # 表还没建（新库）
            if not missing_table(e):
                raise
            return
        since = now() - presence.boot_recent_s()
        ids = [r["node_id"] for r in rows if (r["last_seen_at"] or 0) >= since]
        t = time.monotonic()
        for nid in ids:
            self._left.setdefault(nid, t)
            self._dropped.setdefault(nid, t)

    # ---------- 登记 / 在线 ----------
    def set_state(self, node_id: str, state: str) -> None:
        if state in ("locked", "active"):
            self._screen[node_id] = state
        elif state in ("sleeping", "quitting"):
            self._gone[node_id] = state

    def state(self, node_id: str) -> str | None:
        """在线：locked / active（没报过算 active）；不在线：sleeping（睡着了）/ quit（App 退出了）/ None（断网或说不清）"""
        if self.online(node_id):
            return self._screen.get(node_id, "active")
        return {"sleeping": "sleeping", "quitting": "quit"}.get(self._gone.get(node_id, ""))

    def offline_note(self, node_id: str) -> str:
        """不在线的原因（给模型照实转告）；说不清时空串"""
        plat = str((self._registered().get(node_id) or {}).get("platform") or "") if self.db else ""
        return state_note(plat, self.state(node_id) or "") if not self.online(node_id) else ""

    def register(self, node_id: str, display_name: str, platform_: str, commands: list[dict], permissions: dict | None = None) -> None:
        """permissions=None 表示这次没报（旧客户端），保留上次的值。"""
        # durable：节点把这条命令放在连接之外跑、重连后补交结果（有对外副作用的命令），工具出口据此给 survive_s（tools/phone.send）
        cmds = {c["name"]: {k: c.get(k) for k in ("description", "params_schema", "timeout_ms", "durable")} for c in commands if c.get("name")}
        t = now()
        perms = dumps(permissions) if permissions is not None else None
        with self.db.write() as c:
            c.execute("INSERT INTO nodes(node_id,display_name,platform,commands,registered_at,last_seen_at,permissions) VALUES(?,?,?,?,?,?,?)"
                      " ON CONFLICT(node_id) DO UPDATE SET display_name=excluded.display_name, platform=excluded.platform,"
                      " commands=excluded.commands, last_seen_at=excluded.last_seen_at,"
                      " permissions=COALESCE(excluded.permissions, nodes.permissions)",
                      (node_id, display_name or node_id, platform_ or "", dumps(cmds), t, t, perms))
            for fn in self.on_register:  # 设备页（A4:settings-devices §6.3、§8.1）：设备行归 auth，和节点行在同一个事务里一起记
                fn(node_id, platform_, display_name)

    def drop(self, node_id: str, c=None) -> None:
        """删这台设备的节点行（移除设备时 auth 调）。c：已经在写事务里的连接。"""
        if c is not None:
            c.execute("DELETE FROM nodes WHERE node_id=?", (node_id,))
            return
        with self.db.write() as cx:
            cx.execute("DELETE FROM nodes WHERE node_id=?", (node_id,))

    def attach(self, node_id: str, send: SendFn) -> None:
        sends = [s for s in self._conns.get(node_id, []) if s != send]  # 同一连接重报 node.register：挪到最后，不重复记
        self._conns[node_id] = [*sends, send]
        self._unquiet(node_id, send)
        self._roused.pop(node_id, None)
        self._gone.pop(node_id, None)
        self._dropped.pop(node_id, None)
        for iid, (nid, _s) in list(self._owner.items()):  # 断线期间留着的 invoke 改挂到新连接上（之后再断照样按新连接认）
            if nid == node_id and iid in self._survive:
                self._owner[iid] = (nid, send)
                if iid in self._inv:
                    self._inv[iid].offline = False
        for iid in self._cancel_later.pop(node_id, set()):
            bg.spawn(self._send_cancel(send, iid), name="nodes.send_cancel", quiet=True)  # 没有事件循环（同步测试）：不发
        self.touch(node_id)

    def detach(self, node_id: str, send: SendFn | None = None) -> None:
        """send=None：这台设备的连接全部作废（移除配对）；否则只去掉这一条，别的连接还在就仍在线。"""
        # 比较用 ==：conn.send 是绑定方法，每次取都是新对象，is 永远不成立（断开后节点一直挂在 _conns 里显示在线）
        was_quiet = self._unquiet(node_id, send)
        if send is not None and was_quiet and all(s != send for s in self._conns.get(node_id, [])):
            # 这条连接早就记成没响应、不在在线名单里：离线从那一刻算起，这里只收掉还留在它上面等结果的 invoke
            self._drop_pending(node_id, send)
            return
        self._offline(node_id, send, dropped=send is not None)

    def silence(self, node_id: str, send: SendFn, keep_running: bool = False) -> None:
        """这条连接没答心跳、但还留着：不再算在线，命令不往上发。keep_running=True 时已经发过去、在等结果的 invoke 接着等到它自己的时限
        （机器只是忙，结果多半还会回来）；False 时和断线一样立即收掉。醒了由 attach 恢复，真断了由 detach 清掉。"""
        if all(s != send for s in self._conns.get(node_id, [])):
            return
        self._quiet[node_id] = [*(s for s in self._quiet.get(node_id, []) if s != send), send]
        self._offline(node_id, send, drop_pending=not keep_running)

    def silent(self, node_id: str) -> bool:
        """没响应：不在线，但它的连接还留着，原因说不清（多半是忙）。它自己报过要睡了的不算：那是睡着了，不用试，原因照 offline_note 说。"""
        return not self.online(node_id) and bool(self._quiet.get(node_id)) and self._gone.get(node_id) != "sleeping"

    def away(self, node_id: str) -> str:
        """这台设备此刻为什么用不了，给模型和用户看的说法：没响应和真断开分开说。"""
        if not self.silent(node_id):
            note = self.offline_note(node_id)  # 它断开前自己报的：睡着了 / App 退出了
            return OFFLINE + (f"：{note}" if note else "")
        plat = (self._registered().get(node_id) or {}).get("platform") or "" if self.db else ""
        return SILENT.format(why=SILENT_WHY.get(plat, SILENT_WHY_DEFAULT))

    async def rouse(self, node_id: str) -> bool:
        """要用一台没响应的设备前先试一次：请网关立刻补发一次心跳、等它回音（等多久按 policies/presence.toml 的平台规则）。
        醒了返回 True（已恢复在线）。刚试过没回音的 retry_after_s 内不重复等；同时来的几个调用等同一次。"""
        if self.online(node_id):
            return True
        if not self.silent(node_id) or self.prober is None:
            return False
        at = self._roused.get(node_id)
        if at is not None and time.monotonic() - at < presence.retry_after_s():
            return False
        fut = self._rousing.get(node_id)
        if fut is None:
            fut = self._rousing[node_id] = asyncio.ensure_future(self.prober(node_id))
            fut.add_done_callback(lambda _f: self._rousing.pop(node_id, None))
        try:
            await asyncio.shield(fut)
        except Exception:  # noqa: BLE001  试的过程出错等同没回音
            pass
        if self.online(node_id):
            return True
        self._roused[node_id] = time.monotonic()
        return False

    def reconnecting(self, node_id: str, platform_: str | None = None) -> float:
        """连接意外断掉、多半在重连：还要等它几秒（policies/presence.toml 的 reconnect_wait_s 从断开那一刻算）；不是这种情况返回 0。"""
        t = self._dropped.get(node_id)
        if t is None or self.online(node_id) or self._quiet.get(node_id) or node_id in self._gone:
            return 0.0
        if platform_ is None:
            platform_ = str((self._registered().get(node_id) or {}).get("platform") or "")
        return max(0.0, float(presence.rule(platform_)["reconnect_wait_s"]) - (time.monotonic() - t))

    async def come_back(self, node_id: str) -> bool:
        """要用一台在重连的设备前先等它连回来，最多等到 reconnect_wait_s 用完；在线返回 True。"""
        rest = self.reconnecting(node_id)
        if rest <= 0:
            return self.online(node_id)
        return await self.wait_online(node_id, rest)

    async def rouse_for(self, platforms: tuple[str, ...] | None = None, command: str | None = None) -> None:
        """没点名设备时：按 platforms 的先后（None = 不分平台），这个平台有在线的就不用试；没有在线的、有没响应的，先试它们，有一台醒了就够；
        还没有就等刚断开、在重连的那台（最近在用的那台）连回来。command：只看登记了这条命令的设备。"""
        rows = [n for n in self.public_nodes() if command is None or self.command(n["node_id"], command) is not None]
        for plat in platforms or (None,):
            mine = [n for n in rows if plat is None or n.get("platform") == plat]
            if any(n.get("online") for n in mine):
                return
            quiet = [n["node_id"] for n in mine if n.get("silent")]
            if quiet and any(await asyncio.gather(*(self.rouse(nid) for nid in quiet))):
                return
            back = next((n["node_id"] for n in ranked(mine) if n.get("reconnecting")), None)
            if back and await self.come_back(back):
                return

    def _unquiet(self, node_id: str, send: SendFn | None) -> bool:
        """从「没响应」名单里去掉这条连接（send=None 去掉全部）；原来在名单里返回 True。"""
        had = self._quiet.get(node_id) or []
        rest = [] if send is None else [s for s in had if s != send]
        if rest:
            self._quiet[node_id] = rest
        else:
            self._quiet.pop(node_id, None)
        return len(rest) != len(had)

    def _offline(self, node_id: str, send: SendFn | None, drop_pending: bool = True, dropped: bool = False) -> None:
        """把一条连接（send=None：全部）从在线名单里拿掉；最后一条没了就记下离开的时刻。dropped：这条是意外断掉的（detach 带 send），算在重连。"""
        rest = [] if send is None else [s for s in self._conns.get(node_id, []) if s != send]
        if rest:
            self._conns[node_id] = rest
        else:
            self._conns.pop(node_id, None)
            self._screen.pop(node_id, None)
            self._left[node_id] = time.monotonic()
            if dropped:
                self._dropped[node_id] = self._left[node_id]
            else:
                self._dropped.pop(node_id, None)
        if drop_pending:
            self._drop_pending(node_id, send)
        self.touch(node_id)

    def _drop_pending(self, node_id: str, send: SendFn | None) -> None:
        for iid, (nid, s) in list(self._owner.items()):  # 这条连接上等结果的 invoke 不再等到超时
            fut = self._pending.get(iid)
            if nid == node_id and (send is None or s == send) and fut and not fut.done():
                if iid in self._survive and send is not None:  # send=None 是有意踢掉（移除设备 / 重新配对）：照旧立即失败
                    self._expire_later(iid, node_id, self._survive[iid])
                    if iid in self._inv:
                        self._inv[iid].offline = True
                        self._inv[iid].changed.set()
                else:
                    fut.set_exception(NodeError(f"命令已发到节点 {node_id}，还没回结果连接已断开，结果未知", UNKNOWN))

    def _expire_later(self, iid: str, node_id: str, wait_s: float) -> None:
        """断线 wait_s 秒后节点还没重连：这次 invoke 才按结果未知失败。"""
        def check() -> None:
            fut = self._pending.get(iid)
            left = self._left.get(node_id, 0.0)
            if not fut or fut.done() or self.online(node_id):
                return
            if time.monotonic() - left < wait_s - 0.05:  # 中途重连过又断了：从这次断开重新计
                asyncio.get_running_loop().call_later(wait_s - (time.monotonic() - left), check)
                return
            fut.set_exception(NodeError(f"命令已发到节点 {node_id}，连接断开后 {int(wait_s)} 秒没连回来，结果未知", UNKNOWN))
        try:
            asyncio.get_running_loop().call_later(wait_s, check)
        except RuntimeError:  # 没有事件循环（同步测试里直接 detach）：照旧立即失败
            fut = self._pending.get(iid)
            if fut and not fut.done():
                fut.set_exception(NodeError(f"命令已发到节点 {node_id}，还没回结果连接已断开，结果未知", UNKNOWN))

    def offline_for(self, node_id: str) -> float | None:
        """不在线已经多少秒（从最后一条连接断开算起）；在线、或从没连过为 None。"""
        t = self._left.get(node_id)
        return None if self.online(node_id) or t is None else max(0.0, time.monotonic() - t)

    def left_within(self, node_id: str, seconds: float) -> bool:
        """不在线，但 seconds 秒内刚断开（多半在重连）。"""
        t = self._left.get(node_id)
        return not self.online(node_id) and t is not None and time.monotonic() - t <= seconds

    async def wait_online(self, node_id: str, timeout_s: float, poll_s: float = 0.25) -> bool:
        """等节点重连，最多 timeout_s 秒；连上返回 True。"""
        deadline = time.monotonic() + timeout_s
        while not self.online(node_id):
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(poll_s)
        return True

    def touch(self, node_id: str) -> None:
        if self.db:
            with self.db.write() as c:
                c.execute("UPDATE nodes SET last_seen_at=? WHERE node_id=?", (now(), node_id))

    def online(self, node_id: str) -> bool:
        return node_id in FAKE_NODES or node_id in self._conns

    def _registered(self) -> dict[str, dict]:
        if not self.db:
            return {}
        return {r["node_id"]: {**r, "commands": json.loads(r["commands"] or "{}"), "permissions": json.loads(r["permissions"] or "{}")}
                for r in self.db.all("SELECT * FROM nodes ORDER BY registered_at")}

    def list(self) -> list[dict]:
        """silent=True（只在没响应时带）：没答心跳、连接还留着；online 仍是 False，选设备时照旧不选它。
        reconnecting=True（只在刚意外断开时带）：多半几秒内连回来，用到时先等它（come_back）。"""
        out = [{"node_id": k, "display_name": v["display_name"], "platform": v["platform"], "online": True, "last_seen_at": None,
                "commands": sorted(v["commands"])} for k, v in FAKE_NODES.items()]
        for nid, r in self._registered().items():
            out.append({"node_id": nid, "display_name": r["display_name"], "platform": r["platform"], "online": nid in self._conns,
                        **({"silent": True} if self.silent(nid) else {}),
                        **({"reconnecting": True} if self.reconnecting(nid, r["platform"]) > 0 else {}),
                        "last_seen_at": r["last_seen_at"], "permissions": r["permissions"], "state": self.state(nid),
                        "commands": [{"name": n, "description": (s or {}).get("description") or ""} for n, s in sorted(r["commands"].items())]})
        return out

    def _removed_device_ids(self) -> set[str]:
        """Device rows explicitly marked removed in the auth registry (boundary check when the table exists)."""
        if not self.db:
            return set()
        try:
            rows = self.db.all("SELECT node_id FROM devices WHERE removed_at IS NOT NULL")
        except sqlite3.OperationalError as e:
            if not missing_table(e):
                raise
            return set()
        return {str(r["node_id"]) for r in rows if r.get("node_id")}

    def public_nodes(self) -> list[dict]:
        """Single public device projection: real registered devices that are still present in the auth device
        boundary (not removed). Synthetic Echo (platform == "fake") stays in list() for internal test / Echo use only."""
        lister = self.list
        rows = lister() if callable(lister) else []
        if not isinstance(rows, (list, tuple)):
            return []
        removed = self._removed_device_ids()
        try:
            from ..identity.auth import INTERNAL_NODES

            internal = set(INTERNAL_NODES)
        except ImportError:
            internal = set()
        return [n for n in rows if isinstance(n, dict) and n.get("platform") != "fake"
                and n.get("node_id") not in removed and n.get("node_id") not in internal]

    def describe(self, node_id: str) -> dict | None:
        """一个节点的详情和完整命令表（含参数 schema、超时）；没登记过返回 None。"""
        if node_id in FAKE_NODES:
            v = FAKE_NODES[node_id]
            return {"node_id": node_id, "display_name": v["display_name"], "platform": v["platform"], "online": True, "last_seen_at": None,
                    "permissions": {}, "commands": [{"name": n, **s} for n, s in sorted(v["commands"].items())]}
        r = self._registered().get(node_id)
        if not r:
            return None
        return {"node_id": node_id, "display_name": r["display_name"], "platform": r["platform"], "online": node_id in self._conns,
                **({"silent": True} if self.silent(node_id) else {}),
                **({"reconnecting": True} if self.reconnecting(node_id, r["platform"]) > 0 else {}),
                "state": self.state(node_id), "registered_at": r["registered_at"], "last_seen_at": r["last_seen_at"], "permissions": r["permissions"],
                "commands": [{"name": n, **{k: v for k, v in (s or {}).items() if v is not None}} for n, s in sorted(r["commands"].items())]}

    def command(self, node_id: str, command: str) -> dict | None:
        if node_id in FAKE_NODES:
            return FAKE_NODES[node_id]["commands"].get(command)
        return self._registered().get(node_id, {}).get("commands", {}).get(command)

    # ---------- 选节点（bugs-0.3.7 A3：两台手机一台离线时，命令发到了离线的那台） ----------
    ranked = staticmethod(lambda nodes: ranked(nodes))

    def candidates(self, platform: str | tuple[str, ...] | None = None, command: str | None = None) -> list[dict]:
        """在线、平台匹配、（给了 command 时）登记了这条命令的真实节点，最近活跃的在前。不含假节点。"""
        plats = (platform,) if isinstance(platform, str) else platform
        out = [n for n in self.public_nodes() if n.get("online")
               and (plats is None or n.get("platform") in plats)
               and (command is None or self.command(n["node_id"], command) is not None)]
        return ranked(out)

    @staticmethod
    def approval_for(command: str) -> str:
        if command in ("payment.pay", "purchase"):
            return "payment"
        return "ask" if command in OUTWARD else "never"

    # ---------- 调用 ----------
    async def invoke(self, node_id: str, command: str, params: dict, survive_s: float = 0) -> dict:
        """survive_s > 0：连接断开后不立即失败，等节点 survive_s 秒内重连并交结果（节点端也要把这条命令放在连接之外跑）。
        Mac：执行时限不含设备报的等确认时间；超时或这一轮被停（CancelledError）时给 Mac 发 invoke.cancel，Mac 上的进程和键鼠动作一起停。"""
        if node_id in FAKE_NODES:
            return await self._fake(node_id, command, params)
        spec = self.command(node_id, command)
        if spec is None:
            raise KeyError(f"节点 {node_id} 没有命令 {command}（先 device.list）")
        timeout_ms = int((spec or {}).get("timeout_ms") or DEFAULT_TIMEOUT_MS)
        inv = await self.start(node_id, command, params, timeout_ms=timeout_ms, survive_s=survive_s)
        try:
            if not await self.wait(inv, timeout_ms / 1000):
                self.cancel(inv)
                raise NodeError(f"节点 {node_id} 执行 {command} 超时（{timeout_ms} ms），结果未知", UNKNOWN)
            out = inv.fut.result()
            if stopped_by_user(out):
                self.user_stopped()
            return out
        except asyncio.CancelledError:
            self.cancel(inv)
            raise
        finally:
            self.finish(inv)

    def user_stopped(self) -> None:
        """设备回了 stopped（用户在 Mac 上点了停止 / 按了 Esc）：当前这一轮按用户停止收尾，和端上发 chat.cancel 同一个结果。
        这里只叫停，不在本函数里抛 CancelledError：回合任务被 cancel 后，下一个 await（下一次调模型或下一条 invoke）就停住，
        同一轮里 system.run / applescript 之类的后续命令不会再发出去。不在回合里（没有会话）的调用什么都不做。"""
        sid = CURRENT_SESSION.get()
        if sid and self.on_user_stop is not None:
            try:
                self.on_user_stop(sid)
            except Exception:  # 叫停失败不影响把 stopped 结果交回去
                log.exception("user stop %s", sid)

    async def start(self, node_id: str, command: str, params: dict, timeout_ms: int | None = None, survive_s: float = 0) -> Invocation:
        """只发出去、不等：返回 Invocation，之后 wait / cancel / finish。timeout_ms 写进 invoke 帧，是设备自己的执行时限（同样不含等确认）。"""
        plat = (self._registered().get(node_id) or {}).get("platform") or ""
        send = (self._conns.get(node_id) or [None])[-1]
        if not send:
            raise NodeError(f"节点 {node_id} {self.away(node_id)}")
        if plat in DESKTOPS and self._screen.get(node_id) == "locked" and command.startswith(SCREEN_CMDS):
            raise NodeError(f"节点 {node_id}：{state_note(plat, 'locked')}")  # 锁屏时点按、截屏都做不成，不照发
        if timeout_ms is None:
            timeout_ms = int((self.command(node_id, command) or {}).get("timeout_ms") or DEFAULT_TIMEOUT_MS)
        iid = new_id("inv")
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        inv = Invocation(iid, node_id, command, fut, plat, self.clock)
        self._pending[iid] = fut
        self._owner[iid] = (node_id, send)
        self._inv[iid] = inv
        fut.add_done_callback(lambda _f: inv.changed.set())
        if survive_s > 0:
            self._survive[iid] = survive_s
        try:
            await send({"type": "invoke", "id": iid, "command": command, "params": params or {}, "timeout_ms": int(timeout_ms)})
        except (ConnectionError, RuntimeError) as e:
            self.finish(inv)
            self.detach(node_id, send)
            raise NodeError(f"节点 {node_id} 不在线（连接已断：{type(e).__name__}）") from e
        except BaseException:
            self.finish(inv)
            raise
        return inv

    async def wait(self, inv: Invocation, budget_s: float, until_offline: bool = False) -> bool:
        """等到有结果（True）或执行满 budget_s 秒（False，不发 cancel）。设备报 confirming 期间不计时，单次等确认超过 CONFIRM_MAX_S 也算超时。
        until_offline：survive 的 invoke 连接一断就返回 False（inv.offline），不干等设备连回来。"""
        while not inv.fut.done():
            if until_offline and inv.offline:
                return False
            left = CONFIRM_MAX_S - inv.confirm_s() if inv.phase == "confirming" else budget_s - inv.ran_s()
            if left <= 0:
                return False
            inv.changed.clear()
            ch = asyncio.ensure_future(inv.changed.wait())
            try:
                await asyncio.wait({inv.fut, ch}, timeout=left, return_when=asyncio.FIRST_COMPLETED)
            finally:
                ch.cancel()
        return True

    def cancel(self, inv: Invocation) -> None:
        """叫设备停掉这条命令（Mac；手机上的普通命令如批量写日历也停，T-174）。手机任务不发：它的停走 phone.task.cancel，
        Familiar 关停时也不叫手机停（重启后接回）。设备这时不在线就等它连上再发。可重复调用。"""
        if inv.cancelled or inv.fut.done() or not _cancelable(inv):
            return
        inv.cancelled = True
        send = (self._conns.get(inv.node_id) or [None])[-1]
        if send is None:
            self._cancel_later.setdefault(inv.node_id, set()).add(inv.iid)
            return
        bg.spawn(self._send_cancel(send, inv.iid), name="nodes.send_cancel", quiet=True)

    def finish(self, inv: Invocation) -> None:
        """不再等这条 invoke：之后设备再回的结果得到 not_found。"""
        for d in (self._pending, self._owner, self._survive, self._inv):
            d.pop(inv.iid, None)
        if not inv.fut.done():
            inv.fut.cancel()

    def progress(self, invoke_id: str, output: str | None = None, phase: str | None = None, owner: set[str] | None = None) -> bool:
        """client.invoke.progress：设备报阶段（confirming / running）和新输出。owner 校验同 resolve。"""
        inv = self._inv.get(invoke_id)
        if inv is None or inv.fut.done():
            return False
        if owner is not None and inv.node_id not in owner:
            return False
        if phase:
            inv.set_phase(phase)
        if output:
            inv.add_output(output)
        return True

    @staticmethod
    async def _send_cancel(send: SendFn, iid: str) -> None:
        try:
            await send({"type": "invoke.cancel", "id": iid})
        except (ConnectionError, RuntimeError):
            pass

    def resolve(self, invoke_id: str, ok: bool, result=None, error=None, owner: set[str] | None = None) -> bool:
        """owner：回结果的连接上登记的 node_id；不含发出 invoke 的节点时拒绝（别的连接不能冒充）。None = 进程内调用，不校验。"""
        fut = self._pending.get(invoke_id)
        if not fut or fut.done():
            return False
        if owner is not None and self._owner.get(invoke_id, ("",))[0] not in owner:
            return False
        nid = self._owner.get(invoke_id, ("",))[0]
        if nid:
            self.touch(nid)  # 刚回过结果 = 最近活跃，多台在线时 candidates() 优先选它
        fut.set_result({"ok": bool(ok), "result": result, **({"error": error} if error else {})})
        return True

    async def _fake(self, node_id: str, command: str, params: dict) -> dict:
        if command not in FAKE_NODES[node_id]["commands"]:
            raise KeyError(f"节点 {node_id} 没有命令 {command}")
        await asyncio.sleep(0)
        if command == "echo":
            return {"ok": True, "result": {"text": params.get("text", "")}}
        if command == "device.info":
            return {"ok": True, "result": {"node_id": node_id, "host_platform": platform.system(), "ts": time.time()}}
        return {"ok": True, "result": {"delivered": True, "title": params.get("title", ""), "fake": True}}
