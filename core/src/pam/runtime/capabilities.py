# 运行时能力清单（CORE-ARCH-1，v2 第五轮 V2-A03 / A06 / M11 / PE04 的根治点）。
# 病灶：静态提示词里写着「某能力这版还没开放 / 打不开」，而这一轮 phone.use / context.notifications / phone.sms 其实挂着——
# 模型照着静态文案理性拒答，评测把它记成「不调设备」。修法不是再往提示词里加狠话，而是让提示词每次按**真实挂载**现算一份能力表。
#
# 每个领域（邮件 / 日历 / 飞书 / 订单 / 健康 / 笔记 …）三态，全部由运行时事实推出，本文件不声明任何「不可用」：
#   native_api          原生通道：这个领域前缀的工具这轮挂上了，而且账号真连上了（连接器配置齐 / 登录态还在）
#   device_ui_fallback  设备通道：原生没连，但手机这一侧这轮能用（phone.use / phone.sms / context.notifications / phone.health…）
#   unavailable         两条都没有；只有这一态才允许对用户说做不了，并且要说清缺的是账号没连还是手机通道没开
#
# 一致性：能力表只认两件事——工具注册表这轮真正下发的显示名（app.tools.display_names）、模块 / 数据源 / 配对开关。
# 评测沙箱（PAM_TEST_MODE=1）另给一份显式 profile（PAM_CAPABILITY_PROFILE 或按挂载自动推出的那份），build 会把它按运行时夹紧：
# profile 说 native 但工具没挂，就降级；说 device 但设备通道没开，就降级。所以 manifest 与沙箱实际挂上的工具 100% 一致，
# verify() 在任何模式下都应回空列表（tests/test_capability_manifest.py 逐条核对）。
#
# 用法：kw["capability_manifest"] = capabilities.from_app(app, audience=..., depth=...).text(lang)
#       manifest = CapabilityManifest.build(Facts(mounted={"phone.use"}, closed=frozenset()))
#       manifest.channel("feishu") -> "device_ui_fallback"
from __future__ import annotations

import json
import logging
import math
import os
import platform
import shlex
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterable, Mapping

from ..base.timeconv import ms
from . import nesting

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.capabilities")

NATIVE_API = "native_api"
DEVICE_UI_FALLBACK = "device_ui_fallback"
UNAVAILABLE = "unavailable"
CHANNELS = (NATIVE_API, DEVICE_UI_FALLBACK, UNAVAILABLE)

TEST_MODE_ENV = "PAM_TEST_MODE"  # 评测沙箱 / 测试进程：能力表按挂载推出 profile，再按运行时夹紧
PROFILE_ENV = "PAM_CAPABILITY_PROFILE"  # 显式 profile：{"feishu": "device_ui_fallback", ...}，只用来请求通道，不许越过运行时

# 手机这一侧的三个通用入口（显示名）。领域自己声明它认哪几个（订单只认手机操作器和通知，短信口读不到快递单）。
PHONE_USE = "phone.use"
PHONE_SMS = "phone.sms"
PHONE_NOTIFICATIONS = "context.notifications"


@dataclass(frozen=True)
class Domain:
    """一个领域能力怎么认：直连看前缀（这轮挂上的显示名以它开头的都算），设备通道看点名的几个入口。
    native_prefixes 为空 = 这个领域本来就没有原生接口（订单、笔记只在手机 App 里）——这不是「没开放」，是产品事实。"""
    id: str
    zh: str
    en: str
    native_prefixes: tuple[str, ...] = ()
    connected_key: str = ""  # 直连还要连上：连接器 id 或登录态名，出现在 Facts.connected 里才算
    device: tuple[str, ...] = (PHONE_USE, PHONE_SMS, PHONE_NOTIFICATIONS)


DOMAINS: tuple[Domain, ...] = (
    Domain("mail", "邮件", "Mail", ("mail.",), "imap_mail", (PHONE_USE, PHONE_NOTIFICATIONS)),
    Domain("calendar", "日历", "Calendar", ("calendar.",), "caldav_calendar", (PHONE_USE, PHONE_NOTIFICATIONS)),
    Domain("feishu", "飞书", "Feishu", ("feishu.",), "feishu_login", (PHONE_USE, PHONE_NOTIFICATIONS)),
    # 下面三个没有原生接口：邮箱 / 日历 / 飞书之外，这些事只发生在手机 App 里，设备通道就是它们的原生通道
    Domain("orders", "订单和快递", "Orders and shipping", (), "", (PHONE_USE, PHONE_NOTIFICATIONS)),
    Domain("health", "健康数据", "Health data", (), "", ("phone.health", PHONE_USE)),
    Domain("notes", "笔记和待办", "Notes and to-dos", (), "", (PHONE_USE,)),
)

# 直连要连上的连接器与它的必填项（和 tools/mail、tools/calendar 里读的是同一份 connectors.toml）
CONNECTORS: dict[str, tuple[str, ...]] = {
    "imap_mail": ("host", "username", "password_file"),
    "caldav_calendar": ("url", "username", "password_file"),
}
LARK = "feishu_login"  # 飞书的登录态在 <data_dir>/lark_auth.json（tools/connectors/lark_auth.LarkStore）

# 块集（prompts.LAYOUTS）-> 工具受众（base.tool_api.AUDIENCES）：能力表要看的是这一轮真正下发给模型的那份工具表。
# 和 turn/agent.py 的 AUDIENCE 是同一张表（tests/test_capability_manifest.py 逐条核对，防止两边漂移）。
LAYOUT_AUDIENCE: dict[str, str] = {"user_chat": "chat", "side_chat": "side", "subagent": "subagent",
                                   "scheduler_worker": "worker", "goal_loop": "worker", "proactive_delivery": "delivery"}


@dataclass(frozen=True)
class Facts:
    """这一轮的能力事实（纯数据，便于单测直接构造）。
    mounted：工具注册表这轮真正下发的显示名（mail.search、phone.use…）。
    closed：挂上了但这轮用不了的口道（模块关着、数据源读开关关着、手机没配对）。
    connected：连上的连接器 / 登录态（imap_mail、caldav_calendar、feishu_login）。"""
    mounted: frozenset[str] = frozenset()
    closed: frozenset[str] = frozenset()
    connected: frozenset[str] = frozenset()
    test_mode: bool = False
    profile: Mapping[str, str] = field(default_factory=dict)
    # W2-T5：只读运行态快照（T3 / Orca / Paseo 风格），默认空 / false，保持旧构造器与测试不变。
    devices: list[dict] = field(default_factory=list)
    agents: list[dict] = field(default_factory=list)
    delegated: list[dict] = field(default_factory=list)
    load: list[dict] = field(default_factory=list)
    quota: list[dict] = field(default_factory=list)
    orchestration_unlimited: bool = False

    def open(self, name: str) -> bool:
        return name in self.mounted and name not in self.closed


@dataclass(frozen=True)
class Capability:
    domain: str
    label: str
    channel: str
    # 下面四个必须显式给：空元组是「一条通道都没开」这个**判定结果**，不是「没填就默认没有」。
    # 少了默认值，构造点就必须说清这个域此刻挂上了哪些直连工具 / 设备入口（_build 是唯一构造点）。
    native_via: tuple[str, ...]  # 命中的直连工具（内部用，不渲染给模型看的通道名）
    device_via: tuple[str, ...]  # 命中的设备入口
    has_native: bool             # 这个领域有没有原生接口（没有 = 只能走手机）
    connected: bool              # 原生接口连上了没有

    @property
    def available(self) -> bool:
        return self.channel != UNAVAILABLE

    @property
    def is_fallback(self) -> bool:
        return self.channel == DEVICE_UI_FALLBACK

    def as_dict(self) -> dict:
        return {"domain": self.domain, "label": self.label, "channel": self.channel, "native_via": list(self.native_via),
                "device_via": list(self.device_via)}


@dataclass(frozen=True)
class CapabilityManifest:
    capabilities: tuple[Capability, ...]
    lang: str = "zh"
    test_mode: bool = False
    requested: Mapping[str, str] = field(default_factory=dict)  # 这一轮注入的 profile 原文
    clamped: tuple[str, ...] = ()  # profile 里请求了、但运行时不允许、已被降级的领域（测试模式要求为空）
    devices: list[dict] = field(default_factory=list)
    agents: list[dict] = field(default_factory=list)
    delegated: list[dict] = field(default_factory=list)
    load: list[dict] = field(default_factory=list)
    quota: list[dict] = field(default_factory=list)
    orchestration_unlimited: bool = False

    # ---------- 构造 ----------
    @classmethod
    def build(cls, facts: Facts, *, lang: str = "zh", profile: Mapping[str, str] | None = None) -> "CapabilityManifest":
        """只按 facts 现算。profile（给评测 / 测试用）只能请求通道，最终状态一定被运行时夹紧。"""
        want = dict(profile or ({} if not facts.test_mode else _profile_from_facts(facts)))
        caps: list[Capability] = []
        clamped: list[str] = []
        for d in DOMAINS:
            native_via = tuple(sorted(n for n in facts.mounted if any(n.startswith(p) for p in d.native_prefixes)))
            device_via = tuple(n for n in d.device if facts.open(n))
            connected = bool(d.connected_key) and d.connected_key in facts.connected
            channel = _channel(d, native_via, device_via, connected)
            asked = str(want.get(d.id) or "").strip()
            if asked in CHANNELS and asked != _clamp(asked, bool(native_via), connected, bool(device_via)):
                clamped.append(d.id)  # profile 想放宽（要 native 但没挂 / 要 device 但没开）：按运行时说的算，记下来
            caps.append(Capability(d.id, d.zh if lang != "en" else d.en, channel, native_via, device_via,
                                   bool(d.native_prefixes), connected))
        return cls(tuple(caps), lang, facts.test_mode, dict(want), tuple(clamped),
                   list(facts.devices), list(facts.agents), list(facts.delegated), list(facts.load),
                   list(facts.quota), bool(facts.orchestration_unlimited))

    @classmethod
    def from_app(cls, app: "App", *, audience: str | None = None, depth: int = 0, lang: str | None = None,
                 profile: Mapping[str, str] | None = None, session_id: str | None = None) -> "CapabilityManifest":  # default-ok: None = 不按会话收窄运行态事实（不在会话上下文时只取全局）
        facts = facts_from_app(app, audience=audience, depth=depth, session_id=session_id)
        out = cls.build(facts, lang=lang or _lang(app), profile=profile)
        if facts.test_mode:  # 沙箱：manifest 必须和这一轮真挂上的工具一致，不一致就是装配错了，记一条错误日志（不拦回合）
            problems = out.verify(facts)
            if problems:
                log.error("capability manifest 与挂载不一致：%s", "; ".join(problems))
        return out

    # ---------- 读 ----------
    def get(self, domain: str) -> Capability:
        for c in self.capabilities:
            if c.domain == domain:
                return c
        raise KeyError(f"没登记的领域：{domain}，可选 {[c.domain for c in self.capabilities]}")

    def channel(self, domain: str) -> str:
        return self.get(domain).channel

    def fallbacks(self) -> tuple[str, ...]:
        """这轮要走设备通道的领域：原生没连、手机这一侧能用——这些领域严禁说做不了。"""
        return tuple(c.domain for c in self.capabilities if c.is_fallback)

    def blocked(self) -> tuple[str, ...]:
        return tuple(c.domain for c in self.capabilities if not c.available)

    def as_dict(self) -> dict:
        return {"lang": self.lang, "test_mode": self.test_mode, "clamped": list(self.clamped),
                "capabilities": [c.as_dict() for c in self.capabilities]}

    def supervisor_snapshot(self, app: "App | None" = None, *, session_id: str | None = None) -> dict:  # default-ok: None = 不按会话收窄（快照只列全局事实）
        """只读运行态快照（不是权限授予）：设备、Agent、本会话交办、模型负载、额度、跨设备编排开关。"""
        source: "CapabilityManifest" = self
        if app is not None:
            facts = facts_from_app(app, session_id=session_id)
            source = type(self).build(facts, lang=self.lang)
        return {
            "schema": "capability-manifest/v2",
            "orchestration_unlimited": bool(source.orchestration_unlimited),
            "devices": list(source.devices),
            "agents": list(source.agents),
            "delegated": list(source.delegated),
            "load": list(source.load),
            "quota": list(source.quota),
        }

    def verify(self, facts: Facts) -> list[str]:
        """逐条核对：manifest 说的每个通道，运行时都得真有对应的工具挂着、且没被开关关掉。回空列表 = 一致。"""
        problems: list[str] = []
        for c in self.capabilities:
            native_open = any(facts.open(n) for n in c.native_via)
            device_open = any(facts.open(n) for n in c.device_via)
            if c.channel == NATIVE_API:
                if not c.native_via:
                    problems.append(f"{c.domain}: native_api 但一条直连工具都没挂上")
                elif not native_open:
                    problems.append(f"{c.domain}: native_api 但直连工具被开关关着 {list(c.native_via)}")
            elif c.channel == DEVICE_UI_FALLBACK:
                if not device_open:
                    problems.append(f"{c.domain}: device_ui_fallback 但设备通道都没开 {list(c.device_via)}")
            else:  # unavailable：得真的一条通道都没有，否则就是把能做的事说成做不了
                if device_open:
                    problems.append(f"{c.domain}: unavailable 但设备通道还开着 {list(c.device_via)}")
                if native_open and c.connected:
                    problems.append(f"{c.domain}: unavailable 但直连工具挂着且账号连上了")
        return problems

    # ---------- 渲染进提示词 ----------
    def text(self, lang: str | None = None) -> str:
        """给模型看的那一节（tools.md 的 {{capability_manifest}}）。只讲通道，不点名内部工具 id：
        要用哪个工具由工具表决定，回复里更不许出现工具名。"""
        lang = lang or self.lang
        en = lang == "en"
        head = ("# 这一轮每个领域走哪条通道（按当前配置和这一轮真挂上的工具算出来的，不是猜的；手机 / Mac 此刻在不在线看本轮运行态快照与环境事实，别处的旧说法不作数）" if not en
                else "# Which channel each area uses under the current configuration (computed from mounted tools and switches; live device availability is in this turn's runtime snapshot and environment facts)")
        legend = [
            "- 直连：账号已经连上，用对应的工具直接读、直接做。" if not en else "- Direct: the account is connected; use the matching tool to read or act.",
            "- 手机通道（按配置）：账号没连，配置上走手机通道（手机收到的通知、短信，或者直接在手机的 App 里操作）。"
            "能不能真的操作手机以本轮运行态快照 / 环境事实里的手机在线状态为准：在线就照这条通道把事做完，不要说这件事做不了；离线或控制关着时按运行态事实如实说明，不要声称此刻能用。" if not en else
            "- Phone channel (by configuration): the account is not connected and the configured route is the phone side "
            "(notifications it received, texts, or operating the app on the phone). Whether the phone is actually usable now "
            "is decided by this turn's runtime snapshot and environment facts: if online, finish the job through that channel; "
            "if offline or control is off, say so according to the runtime facts instead of claiming it is usable.",
            "- 这一轮没有通道：直连和手机通道都不能用，只有这种才可以说做不了，并说清缺的是账号没连、还是手机那边也没开。" if not en else
                "- No channel this turn: neither the account nor the phone side works; only then may you say it cannot be done, and say which one is missing.",
        ]
        lines = []
        for c in self.capabilities:
            if c.channel == NATIVE_API:
                state = "直连" if not en else "direct"
            elif c.channel == DEVICE_UI_FALLBACK:
                state = "手机通道（按配置；此刻在线看运行态快照）" if not en else "phone channel (by configuration; see runtime snapshot for live availability)"
            else:
                state = (f"这一轮没有通道（{_gap_text(c, False)}）" if not en else f"no channel this turn ({_gap_text(c, True)})")
            lines.append(f"- {c.label}：{state}")
        tail = ("- 这一节只给你自己看：回复里不要出现工具名，也不要照抄「直连 / 手机通道」这些说法。"
                if not en else "- This section is for you only: do not name tools in the reply, and do not copy these channel words to the user.")
        return "\n".join([head, *legend, *lines, tail])


def _gap_text(c: Capability, en: bool) -> str:
    """为什么这轮没有通道：只说缺什么，不评价产品（也不说「这一版还没开放」这类静态话）。
    has_native 的领域，「没挂上」既包括工具这一轮没下发，也包括模块 / 数据源开关把它关着——对模型是同一件事：这条通道这轮用不了。"""
    parts: list[str] = []
    if c.has_native and not c.connected:
        parts.append("账号没连" if not en else "the account is not connected")
    if c.has_native and not c.native_via:
        parts.append("这项功能这一轮没打开" if not en else "this feature is off this turn")
    parts.append("手机那边也没开" if not en else "the phone side is off too")
    return "、".join(parts) if not en else ", ".join(parts)


def _channel(d: Domain, native_via: tuple[str, ...], device_via: tuple[str, ...], connected: bool) -> str:
    """三态判定只有这一处：原生工具挂着且连上了 = native；否则设备通道开着 = 降级；否则不可用。"""
    if native_via and (connected or not d.connected_key):
        return NATIVE_API
    if device_via:
        return DEVICE_UI_FALLBACK
    return UNAVAILABLE


def _clamp(asked: str, has_native: bool, connected: bool, has_device: bool) -> str:
    """profile 请求的通道按运行时夹紧：运行时给不了的，一律往下压，不许放宽。"""
    if asked == NATIVE_API:
        return NATIVE_API if (has_native and connected) else (DEVICE_UI_FALLBACK if has_device else UNAVAILABLE)
    if asked == DEVICE_UI_FALLBACK:
        return DEVICE_UI_FALLBACK if has_device else UNAVAILABLE
    return UNAVAILABLE


def _profile_from_facts(facts: Facts) -> dict[str, str]:
    """评测沙箱（PAM_TEST_MODE=1）：profile 直接按这一轮真挂上的工具推，保证能力表与沙箱工具逐条一致。
    环境里有 PAM_CAPABILITY_PROFILE 就用它（显式注入的用例），否则用这里推出来的那份。"""
    raw = os.environ.get(PROFILE_ENV, "").strip()
    if raw:
        try:
            data = json.loads(raw)
        except ValueError:
            log.warning("%s 不是合法 JSON，忽略：%r", PROFILE_ENV, raw[:200])
            data = {}
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if str(v) in CHANNELS}
    out: dict[str, str] = {}
    for d in DOMAINS:
        native_via = [n for n in facts.mounted if any(n.startswith(p) for p in d.native_prefixes)]
        device_via = [n for n in d.device if facts.open(n)]
        connected = bool(d.connected_key) and d.connected_key in facts.connected
        out[d.id] = _channel(d, tuple(native_via), tuple(device_via), connected)
    return out


# ---------- 从 App 取事实（只有这一处读 app，做纯数据转换，便于单测）----------
def _safe(fn: Any, default: Any = None) -> Any:
    try:
        return fn()
    except (AttributeError, ImportError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        return default


def _command_names(row: dict) -> set[str]:
    out: set[str] = set()
    for item in row.get("commands") or ():
        if isinstance(item, str) and item:
            out.add(item)
        elif isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]:
            out.add(item["name"])
    return out


def _node_state(row: dict) -> str:
    raw = row.get("state")
    if isinstance(raw, str) and raw in ("online", "silent", "reconnecting", "sleeping", "offline"):
        return raw
    if row.get("silent"):  # 网关已按睡眠摘下发送通道，连接仍在，能力视图不算彻底离线。
        return "sleeping"
    if row.get("online"):
        return "online"
    if row.get("reconnecting"):
        return "reconnecting"
    return "offline"


def _worker_rows(app: "App") -> list[dict]:
    workers = getattr(app, "agent_workers", None)
    if workers is None:
        return []
    snapshot = getattr(workers, "worker_snapshot", None)
    if callable(snapshot):
        got = _safe(snapshot, [])
        if isinstance(got, (list, tuple)):
            return [dict(x) for x in got if isinstance(x, dict)]
    registered = getattr(workers, "registered_nodes", None)
    if callable(registered):
        got = _safe(registered, [])
        if isinstance(got, (list, tuple)):
            return [dict(x) for x in got if isinstance(x, dict)]
    return []


# ---------- 设备硬件（node.register 上报 + Agent Computer 真实探测）----------
HARDWARE_CACHE_TTL_S = 30.0
_GB = float(1024 ** 3)
_HARDWARE_CACHE: dict[str, Any] = {"at": None, "value": None}
_HARDWARE_FLOAT_KEYS = ("ram_total_gb", "ram_avail_gb", "disk_total_gb", "disk_free_gb")


def _finite_number(value: Any, *, minimum: float = 0.0) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    got = float(value)
    return got if math.isfinite(got) and got >= minimum else None


def _probe_number(value: Any, *, minimum: float = 0.0) -> float | None:
    try:
        got = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return got if math.isfinite(got) and got >= minimum else None


def normalize_hardware(raw: Any) -> dict | None:
    """只收真实采集的已知字段；类型不对 / 负数 / NaN 一律丢掉，不编数字（认不出任何有效字段回 None）。"""
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for key in _HARDWARE_FLOAT_KEYS:
        value = _finite_number(raw.get(key))
        if value is not None:
            out[key] = value
    chip = raw.get("chip")
    if isinstance(chip, str) and chip.strip():
        out["chip"] = chip.strip()[:160]
    cores = raw.get("cpu_cores")
    if isinstance(cores, int) and not isinstance(cores, bool) and 0 < cores <= 4096:
        out["cpu_cores"] = cores
    gpus = raw.get("gpus")
    if isinstance(gpus, (list, tuple)):
        clean: list[dict] = []
        for item in gpus:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            gpu: dict[str, Any] = {"name": name.strip()[:160]}
            for key in ("vram_total_gb", "vram_used_gb"):
                value = _finite_number(item.get(key))
                if value is not None:
                    gpu[key] = value
            clean.append(gpu)
        if clean:
            out["gpus"] = clean
    unified = raw.get("unified_memory")
    if isinstance(unified, bool):
        out["unified_memory"] = unified
    return out or None


def _copy_hardware(value: dict | None) -> dict | None:
    if not isinstance(value, dict):
        return None
    out = dict(value)
    if isinstance(out.get("gpus"), list):
        out["gpus"] = [dict(g) if isinstance(g, dict) else g for g in out["gpus"]]
    return out


def _run_probe(argv: list[str], timeout: float = 2.0) -> tuple[int, str]:
    """只读探测命令：复用 runtime.nesting 的统一子进程封装（显式 utf-8 / errors=replace），超时 / 找不到都按失败交回。"""
    try:
        proc = nesting._run(argv, timeout)
        return int(proc.returncode), str(proc.stdout or "")
    except (OSError, ValueError, subprocess.SubprocessError):
        return 1, ""


def _sysctl_value(name: str) -> str:
    exe = shutil.which("sysctl") or "/usr/sbin/sysctl"
    code, out = _run_probe([exe, "-n", name], timeout=2.0)
    return out.strip() if code == 0 else ""


def _probe_memory_gb() -> tuple[float | None, float | None]:
    """真实内存总量 / 可用量（GB）：Linux 读 /proc/meminfo，macOS 走 sysctl + vm_stat 计数，Windows 用系统 API。"""
    if sys.platform.startswith("linux"):
        try:
            info: dict[str, int] = {}
            with open("/proc/meminfo", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if ":" not in line:
                        continue
                    key, rest = line.split(":", 1)
                    parts = rest.strip().split()
                    if parts and parts[0].isdigit():
                        info[key] = int(parts[0]) * 1024
            total = info.get("MemTotal")
            avail = info.get("MemAvailable")
            if avail is None and "MemFree" in info:
                avail = max(
                    0,
                    info.get("MemFree", 0) + info.get("Buffers", 0) + info.get("Cached", 0)
                    + info.get("SReclaimable", 0) - info.get("Shmem", 0),
                )
            return (total / _GB if total else None, avail / _GB if avail is not None else None)
        except (OSError, ValueError):
            return None, None
    if sys.platform == "darwin":
        raw_total = _sysctl_value("hw.memsize")
        total = int(raw_total) / _GB if raw_total.isdigit() else None
        avail = None
        pages: list[int] = []
        for name in ("vm.page_free_count", "vm.page_inactive_count", "vm.page_speculative_count"):
            got = _sysctl_value(name)
            if not got.isdigit():
                pages = []
                break
            pages.append(int(got))
        page_size = _sysctl_value("hw.pagesize") or _sysctl_value("vm.pagesize")
        if pages and page_size.isdigit():
            avail = sum(pages) * int(page_size) / _GB
        return total, avail
    if os.name == "nt":
        try:
            import ctypes

            class _MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatus()
            status.dwLength = ctypes.sizeof(_MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
                return float(status.ullTotalPhys) / _GB, float(status.ullAvailPhys) / _GB
        except (AttributeError, ImportError, OSError, ValueError):
            return None, None
    return None, None


def _probe_disk_gb(root: Any = None) -> tuple[float | None, float | None]:
    candidates = []
    if root:
        candidates.append(str(root))
    try:
        candidates.append(os.path.expanduser("~"))
    except (KeyError, OSError):
        pass
    try:
        candidates.append(os.getcwd())
    except OSError:
        pass
    candidates.append(os.path.abspath(os.sep))
    for path in candidates:
        try:
            if path and os.path.exists(path):
                usage = shutil.disk_usage(path)
                return round(float(usage.total) / _GB, 1), round(float(usage.free) / _GB, 1)
        except OSError:
            continue
    return None, None


def _probe_cpu_cores() -> int | None:
    cores = os.cpu_count()
    return cores if isinstance(cores, int) and not isinstance(cores, bool) and cores > 0 else None


def _probe_chip() -> str | None:
    if sys.platform == "darwin":
        got = _sysctl_value("machdep.cpu.brand_string")
        if got:
            return got[:160]
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as fh:
                fallback = ""
                for line in fh:
                    if ":" not in line:
                        continue
                    key, value = line.split(":", 1)
                    key, value = key.strip().lower(), value.strip()
                    if not value:
                        continue
                    if key in ("model name", "hardware", "model"):
                        if key == "model name":
                            return value[:160]
                        fallback = fallback or value
                if fallback:
                    return fallback[:160]
        except OSError:
            pass
    if sys.platform.startswith("win") or os.name == "nt":
        proc = ""
        try:
            proc = platform.processor() or ""
        except (AttributeError, OSError):
            proc = ""
        proc = proc or str(os.environ.get("PROCESSOR_IDENTIFIER") or "")
        if proc.strip():
            return proc.strip()[:160]
    return None


def _probe_gpus() -> list[dict]:
    """nvidia-smi 只读探测（超时 2 秒）；找不到 / 报错 / 超时回空列表，不猜也不编显存数字。"""
    exe = shutil.which("nvidia-smi")
    if not exe and os.name == "nt":
        env = os.environ
        for path in (
            os.path.join(env.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe"),
            os.path.join(env.get("ProgramFiles", r"C:\Program Files"), "NVIDIA Corporation", "NVSMI", "nvidia-smi.exe"),
        ):
            if os.path.isfile(path):
                exe = path
                break
    if not exe:
        return []
    code, out = _run_probe(
        [exe, "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
        timeout=2.0,
    )
    if code != 0:
        return []
    gpus: list[dict] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.rsplit(",", 2)]
        if len(parts) != 3:
            continue
        name, total_s, used_s = parts
        if not name:
            continue
        gpu: dict[str, Any] = {"name": name[:160]}
        total = _probe_number(total_s)
        used = _probe_number(used_s)
        if total is not None and total > 0:
            gpu["vram_total_gb"] = round(total / 1024.0, 1)
        if used is not None:
            gpu["vram_used_gb"] = round(used / 1024.0, 1)
        gpus.append(gpu)
    return gpus


def _probe_unified_memory() -> bool:
    if sys.platform == "darwin":
        raw = _sysctl_value("hw.optional.arm64")
        if raw in ("1", "true"):
            return True
        if raw in ("0", "false"):
            return False
        return platform.machine().strip().lower() in ("arm64", "aarch64")
    return False


def probe_host_hardware(root: Any = None) -> dict | None:
    """现探一次 Agent Computer 的真实硬件（不走缓存）：所有探不到的项省略，不填假数字。"""
    out: dict[str, Any] = {}
    total, avail = _probe_memory_gb()
    if total is not None:
        out["ram_total_gb"] = round(total, 1)
    if avail is not None:
        out["ram_avail_gb"] = round(avail, 1)
    disk_total, disk_free = _probe_disk_gb(root)
    if disk_total is not None:
        out["disk_total_gb"] = disk_total
    if disk_free is not None:
        out["disk_free_gb"] = disk_free
    chip = _probe_chip()
    if chip:
        out["chip"] = chip
    cores = _probe_cpu_cores()
    if cores is not None:
        out["cpu_cores"] = cores
    gpus = _probe_gpus()
    if gpus:
        out["gpus"] = gpus
    out["unified_memory"] = _probe_unified_memory()
    return normalize_hardware(out)


def clear_hardware_cache() -> None:
    _HARDWARE_CACHE["at"] = None
    _HARDWARE_CACHE["value"] = None


def host_hardware(root: Any = None) -> dict | None:
    """Agent Computer 硬件快照（轻量缓存 30 秒）；每次交回副本，调用方改了不会污染缓存。"""
    now = time.monotonic()
    cached_at = _HARDWARE_CACHE.get("at")
    if cached_at is not None and now - float(cached_at) < HARDWARE_CACHE_TTL_S:
        return _copy_hardware(_HARDWARE_CACHE.get("value"))
    value = probe_host_hardware(root)
    _HARDWARE_CACHE["at"] = now
    _HARDWARE_CACHE["value"] = value
    return _copy_hardware(value)


# ---------- 跨会话全设备任务 / 设备上 Agent 视图 ----------
AGENT_LABELS: dict[str, tuple[str, str]] = {
    "agent.computer.dsh": ("dsh", "DSH"),
    "agent.computer.codex": ("codex", "Codex"),
    "agent.computer.claude": ("claude", "Claude Code"),
}
_AGENT_ORDER = tuple(AGENT_LABELS)
HOST_CLI_AGENTS_CACHE_TTL_S = 30.0
_HOST_CLI_AGENTS_CACHE: dict[str, Any] = {"at": None, "value": None}
_HOST_CLI_SPECS: tuple[tuple[str, str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("agent.computer.dsh", "dsh", "DSH", ("dsh",), ("PAM_DSH_BIN", "DSH_BIN")),
    ("agent.computer.codex", "codex", "Codex", ("codex",), ("PAM_CODEX_BIN", "CODEX_BIN")),
    ("agent.computer.claude", "claude", "Claude Code", ("claude", "claude-code"), ("PAM_CLAUDE_BIN", "CLAUDE_BIN")),
)
_CLI_BASE_BY_KIND: dict[str, str] = {kind: base for base, kind, _name, _bins, _env in _HOST_CLI_SPECS}
_CLI_BIN_TO_KIND: dict[str, str] = {
    bin_name: kind
    for _base, kind, _name, bin_names, _env in _HOST_CLI_SPECS
    for bin_name in bin_names
}
_SHELL_NAMES = frozenset({"sh", "bash", "zsh", "dash"})
_SIMPLE_WRAPPERS = frozenset({"nohup", "setsid", "command", "exec", "sudo", "nice"})


def _is_executable_file(path: str) -> bool:
    if not isinstance(path, str) or not path or "\x00" in path:
        return False
    try:
        return os.path.isfile(path) and os.access(path, os.X_OK)
    except OSError:
        return False


def _host_cli_search_dirs(env: Mapping[str, str], home: str) -> list[str]:
    """除 PATH 外的常见本机 CLI 安装目录（覆盖非交互 systemd / launchd 启动时 PATH 精简的情况）。"""
    raw_dirs: list[str] = []
    if os.name == "nt":
        appdata = str(env.get("APPDATA") or "").strip()
        localappdata = str(env.get("LOCALAPPDATA") or "").strip()
        if appdata:
            raw_dirs.append(os.path.join(appdata, "npm"))
        if home:
            raw_dirs.extend([
                os.path.join(home, ".local", "bin"),
                os.path.join(home, ".cargo", "bin"),
                os.path.join(home, "bin"),
                os.path.join(home, ".dsh", "bin"),
            ])
        if localappdata:
            raw_dirs.append(os.path.join(localappdata, "Programs"))
    else:
        if home:
            raw_dirs.extend([
                os.path.join(home, ".local", "bin"),
                os.path.join(home, ".npm-global", "bin"),
                os.path.join(home, "bin"),
                os.path.join(home, ".dsh", "bin"),
                os.path.join(home, ".cargo", "bin"),
                os.path.join(home, ".volta", "bin"),
                os.path.join(home, ".bun", "bin"),
                os.path.join(home, ".asdf", "shims"),
                os.path.join(home, ".local", "node-current", "bin"),
                os.path.join(home, ".local", "node", "bin"),
            ])
        raw_dirs.extend(["/usr/local/bin", "/opt/homebrew/bin"])
        if home:
            nvm_root = os.path.join(home, ".nvm", "versions", "node")
            try:
                if os.path.isdir(nvm_root):
                    for ver in sorted(os.listdir(nvm_root), reverse=True)[:20]:
                        raw_dirs.append(os.path.join(nvm_root, ver, "bin"))
            except OSError:
                pass
    out: list[str] = []
    seen: set[str] = set()
    for directory in raw_dirs:
        if not directory:
            continue
        key = directory.casefold() if os.name == "nt" else directory
        if key not in seen:
            seen.add(key)
            out.append(directory)
    return out


def _find_cli_executable(
    names: tuple[str, ...],
    env_keys: tuple[str, ...],
    *,
    env: Mapping[str, str],
    dirs: Iterable[str],
    which_fn: Any,
    use_env_path: bool,
) -> str | None:
    for key in env_keys:
        raw = str(env.get(key) or "").strip()
        if not raw:
            continue
        try:
            expanded = os.path.expanduser(raw)
        except (KeyError, OSError):
            expanded = raw
        if _is_executable_file(expanded):
            return expanded
    for name in names:
        try:
            found = which_fn(name, path=env.get("PATH", "")) if use_env_path else which_fn(name)
        except (OSError, TypeError, ValueError):
            found = None
        if isinstance(found, str) and found:
            return found
    if os.name == "nt":
        raw_exts = str(env.get("PATHEXT") or ".EXE;.CMD;.BAT").split(";")
        exts = tuple(e.lower() for e in raw_exts if e.strip()) or (".exe", ".cmd", ".bat")
    else:
        exts = ()
    for directory in dirs:
        for name in names:
            candidates = [os.path.join(directory, name)]
            if exts and "." not in name:
                candidates.extend(os.path.join(directory, f"{name}{ext}") for ext in exts)
            for candidate in candidates:
                if _is_executable_file(candidate):
                    return candidate
    return None


def probe_host_cli_agents(
    *,
    env: Mapping[str, str] | None = None,
    home: str | None = None,
    search_dirs: Iterable[str] | None = None,
    which: Any = None,
) -> list[dict]:
    """轻量探测 Agent Computer 本机安装的 CLI Agent（DSH / Codex / Claude Code）；仅查文件权限，不起子进程。"""
    use_env = os.environ if env is None else env
    if home is None:
        try:
            use_home = os.path.expanduser("~")
        except (KeyError, OSError):
            use_home = ""
    else:
        use_home = str(home)
    dirs = _host_cli_search_dirs(use_env, use_home) if search_dirs is None else list(search_dirs)
    which_fn = shutil.which if which is None else which
    use_env_path = env is not None and which is None and which_fn is shutil.which
    found: list[dict] = []
    for base, kind, name, bin_names, env_keys in _HOST_CLI_SPECS:
        exe = _find_cli_executable(
            bin_names,
            env_keys,
            env=use_env,
            dirs=dirs,
            which_fn=which_fn,
            use_env_path=use_env_path,
        )
        if exe:
            found.append({"base": base, "kind": kind, "name": name, "executable": exe})
    return found


def clear_host_cli_agents_cache() -> None:
    _HOST_CLI_AGENTS_CACHE["at"] = None
    _HOST_CLI_AGENTS_CACHE["value"] = None


def host_cli_agents() -> list[dict]:
    """Agent Computer 本机 CLI Agent 探测快照（缓存 30 秒）；每次返回副本，避免调用方污染缓存。"""
    now = time.monotonic()
    cached_at = _HOST_CLI_AGENTS_CACHE.get("at")
    if cached_at is not None and now - float(cached_at) < HOST_CLI_AGENTS_CACHE_TTL_S:
        cached = _HOST_CLI_AGENTS_CACHE.get("value")
        return [dict(item) for item in cached] if isinstance(cached, list) else []
    value = probe_host_cli_agents()
    _HOST_CLI_AGENTS_CACHE["at"] = now
    _HOST_CLI_AGENTS_CACHE["value"] = value
    return [dict(item) for item in value]


def host_cli_max_concurrency(env: Mapping[str, str] | None = None) -> int | None:
    """本机 CLI 助手只认用户显式设置的正整数，未设置时不限。"""
    use_env = os.environ if env is None else env
    plat = _host_platform()
    if plat == "macos":
        keys = (
            "PAM_HOST_WORKER_MAX_CONCURRENCY",
            "PAM_MAC_WORKER_MAX_CONCURRENCY",
            "PAM_WORKER_MAX_CONCURRENCY",
            "PAM_DSH_WORKER_MAX_CONCURRENCY",
        )
    elif plat == "windows":
        keys = (
            "PAM_HOST_WORKER_MAX_CONCURRENCY",
            "PAM_WIN_WORKER_MAX_CONCURRENCY",
            "PAM_WINDOWS_WORKER_MAX_CONCURRENCY",
            "PAM_WORKER_MAX_CONCURRENCY",
            "PAM_DSH_WORKER_MAX_CONCURRENCY",
        )
    else:
        keys = (
            "PAM_HOST_WORKER_MAX_CONCURRENCY",
            "PAM_LINUX_WORKER_MAX_CONCURRENCY",
            "PAM_WORKER_MAX_CONCURRENCY",
            "PAM_DSH_WORKER_MAX_CONCURRENCY",
        )
    for key in keys:
        raw = str(use_env.get(key) or "").strip()
        if not raw:
            continue
        try:
            val = int(raw)
        except ValueError:
            continue
        if val >= 1:
            return val
    return None


def _strip_exe_suffix(name: str) -> str:
    low = name.lower()
    for ext in (".exe", ".cmd", ".bat"):
        if low.endswith(ext):
            return low[:-len(ext)]
    return low


def _command_cli_kind(command: Any) -> str | None:
    """只认真正把已知 CLI Agent 作为可执行命令拉起的命令行（跳过 env / nohup / shell -c 包装），避免 echo / grep 误报。"""
    if not isinstance(command, str) or not command.strip():
        return None
    text = command.strip()
    for _ in range(2):
        try:
            tokens = shlex.split(text)
        except ValueError:
            tokens = text.split()
        idx = 0
        n = len(tokens)
        while idx < n:
            tok = tokens[idx]
            if "=" in tok and tok.split("=", 1)[0].isidentifier():
                idx += 1
                continue
            head = _strip_exe_suffix(os.path.basename(tok))
            if head == "env":
                idx += 1
                while idx < n and tokens[idx].startswith("-"):
                    flag = tokens[idx]
                    idx += 1
                    if flag in ("-u", "-C", "-S") and idx < n:
                        idx += 1
                continue
            if head == "timeout":
                idx += 1
                while idx < n and tokens[idx].startswith("-"):
                    flag = tokens[idx]
                    idx += 1
                    if flag in ("-k", "-s", "--kill-after", "--signal") and idx < n:
                        idx += 1
                if idx < n:
                    idx += 1
                continue
            if head in _SIMPLE_WRAPPERS:
                idx += 1
                while idx < n and tokens[idx].startswith("-"):
                    idx += 1
                continue
            if head in _SHELL_NAMES:
                j = idx + 1
                inner = None
                while j < n and tokens[j].startswith("-"):
                    flag = tokens[j]
                    j += 1
                    if "c" in flag.lstrip("-") and j < n:
                        inner = tokens[j]
                        break
                if inner:
                    text = inner.strip()
                    break
                return None
            return _CLI_BIN_TO_KIND.get(head)
        else:
            return None
    return None


def _host_cli_proc_tasks(app: Any) -> dict[str, list[dict]]:
    """收集 Agent Computer 上正在运行的本机 CLI Agent 后台命令（仅 device_id 为空的本机进程）。"""
    procs = getattr(app, "procs", None)
    running_fn = getattr(procs, "running", None)
    if not callable(running_fn):
        return {}
    rows = _safe(running_fn, [])
    if not isinstance(rows, (list, tuple)):
        return {}
    redactor = getattr(app, "redactor", None)
    redact_fn = getattr(redactor, "redact", None)
    by_kind: dict[str, list[dict]] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        if item.get("device_id"):
            continue
        status = str(item.get("status") or "")
        if status not in ("running", "stopping"):
            continue
        cmd = item.get("command")
        kind = _command_cli_kind(cmd)
        if not kind:
            continue
        pid = str(item.get("proc_id") or "")
        if not pid:
            continue
        title_raw = str(cmd or "").strip()
        if callable(redact_fn) and title_raw:
            title_raw = str(_safe(lambda raw=title_raw: redact_fn(raw), title_raw) or title_raw)
        by_kind.setdefault(kind, []).append({
            "task_id": pid,
            "title": _task_title({}, title_raw),
            "status": "running",
            "started_at": _ms_or_none(item.get("started_at")),
            "device_id": None,
            "capability": _CLI_BASE_BY_KIND.get(kind, ""),
            "kind": kind,
            "source": "proc",
        })
    return by_kind


def _ms_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    stamp = ms(float(value))
    return stamp if stamp and stamp > 0 else None


def _task_title(payload: Any, fallback: Any = "") -> str:
    if isinstance(payload, dict):
        for key in ("title", "goal", "task", "instruction"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:120]
    return str(fallback or "")[:120]


def _task_view(task: dict) -> dict:
    return {
        "task_id": str(task.get("task_id") or ""),
        "title": str(task.get("title") or ""),
        "status": str(task.get("status") or ""),
        "started_at": task.get("started_at"),
    }


def _sorted_tasks(tasks: Iterable[dict]) -> list[dict]:
    return sorted(
        tasks,
        key=lambda t: (0 if t.get("status") == "running" else 1, -(t.get("started_at") or 0), str(t.get("task_id") or "")),
    )


def _subagent_active_rows(app: Any) -> list[dict]:
    db = getattr(app, "db", None)
    if db is not None:
        got = _safe(
            lambda: db.all(
                "SELECT agent_id, parent_session_id, session_id, title, task, status, created_at "
                "FROM subagents WHERE status IN ('running','queued') ORDER BY created_at, rowid"
            ),
            [],
        )
        if isinstance(got, (list, tuple)):
            return [dict(r) for r in got if isinstance(r, dict)]
        return []
    subs = getattr(app, "subagents", None)
    lister = getattr(subs, "list", None)
    if callable(lister):
        got = _safe(lambda: lister(None), [])
        if isinstance(got, (list, tuple)):
            return [
                dict(r) for r in got
                if isinstance(r, dict) and r.get("status") in ("running", "queued")
            ]
    return []


def _subagent_dispatch(app: Any, row: dict) -> dict | None:
    sid = row.get("session_id")
    store = getattr(app, "session_store", None)
    if store is None or not sid:
        return None
    session = _safe(lambda: store.session(sid), {}) or {}
    context = session.get("context") if isinstance(session, dict) else None
    dispatch = context.get("agent_worker_dispatch") if isinstance(context, dict) else None
    return dispatch if isinstance(dispatch, dict) else None


def _subagent_is_queued(app: Any, aid: str, row: dict) -> bool:
    subs = getattr(app, "subagents", None)
    waiting = getattr(subs, "waiting", None)
    if not isinstance(waiting, dict):
        return False
    parent = row.get("parent_session_id")
    items = waiting.get(parent) if parent in waiting else None
    if items is None:
        for group in waiting.values():
            items = group
            if any(isinstance(entry, (list, tuple)) and entry and entry[0] == aid for entry in (items or ())):
                return True
        return False
    return any(isinstance(entry, (list, tuple)) and entry and entry[0] == aid for entry in (items or ()))


def active_tasks(app: Any) -> list[dict]:
    """跨会话全设备运行中 / 排队中任务（含明确归属设备；未分配设备的排队任务 device_id=None）。
    数据只来自真实运行态：agent_workers 持久任务队列 + 本机 subagent 活动任务，不按当前聊天会话过滤。"""
    out: list[dict] = []
    workers = getattr(app, "agent_workers", None)
    list_tasks = getattr(workers, "list_tasks", None)
    worker_task_ids: set[str] = set()
    if callable(list_tasks):
        for status in ("running", "queued"):
            got = _safe(lambda status=status: list_tasks(status=status), [])
            if not isinstance(got, (list, tuple)):
                continue
            for task in got:
                if not isinstance(task, dict):
                    continue
                tid = str(task.get("task_id") or "")
                if not tid:
                    continue
                worker_task_ids.add(tid)
                task_status = str(task.get("status") or status)
                if task_status not in ("running", "queued"):
                    continue
                payload = task.get("payload") if isinstance(task.get("payload"), dict) else {}
                device_id = task.get("worker_node_id") if task_status == "running" else None
                device_id = device_id or task.get("target_node_id") or task.get("worker_node_id")
                started = task.get("claimed_at") if task_status == "running" else None
                started = started or task.get("created_at")
                out.append({
                    "task_id": tid,
                    "title": _task_title(payload, task.get("task_type") or ""),
                    "status": task_status,
                    "started_at": _ms_or_none(started),
                    "device_id": str(device_id) if isinstance(device_id, str) and device_id else None,
                    "capability": str(task.get("required_capability") or ""),
                    "kind": str(task.get("task_type") or ""),
                    "source": "worker",
                })
    for row in _subagent_active_rows(app):
        aid = str(row.get("agent_id") or "")
        if not aid:
            continue
        dispatch = _subagent_dispatch(app, row)
        dispatch_task_id = (
            dispatch.get("task_id")
            if isinstance(dispatch, dict) and isinstance(dispatch.get("task_id"), str)
            else None
        )
        if aid in worker_task_ids or (dispatch_task_id and dispatch_task_id in worker_task_ids):
            continue
        status = str(row.get("status") or "running")
        if status not in ("running", "queued"):
            continue
        if status == "running" and _subagent_is_queued(app, aid, row):
            status = "queued"
        tid = dispatch_task_id or aid
        if tid in worker_task_ids:
            continue
        device_id = dispatch.get("target_node_id") if isinstance(dispatch, dict) else None
        title = row.get("title") or (row.get("task") or "")[:80]
        out.append({
            "task_id": tid,
            "title": _task_title({}, title),
            "status": status,
            "started_at": _ms_or_none(row.get("created_at")),
            "device_id": str(device_id) if isinstance(device_id, str) and device_id else None,
            "capability": str(dispatch.get("required_capability") or "") if isinstance(dispatch, dict) else "",
            "kind": "subagent",
            "source": "subagent",
        })
    return _sorted_tasks(out)


def _agent_identity(base: str) -> tuple[str, str]:
    known = AGENT_LABELS.get(base)
    if known:
        return known
    tail = base.rsplit(".", 1)[-1] or base
    return tail, (tail.upper() if len(tail) <= 4 else tail)


def _capability_matches(capability: Any, base: str) -> bool:
    cap = str(capability or "")
    return bool(cap) and (cap == base or cap.startswith(f"{base}."))


def _worker_agent_bases(worker: dict) -> list[str]:
    raw = worker.get("capabilities")
    caps = raw if isinstance(raw, (list, tuple, set)) else ()
    bases: list[str] = []
    for cap in caps:
        if not isinstance(cap, str) or not cap:
            continue
        base = cap.split(".project:", 1)[0]
        if base.startswith("agent.computer.") and base not in bases:
            bases.append(base)
    bases.sort(key=lambda base: (_AGENT_ORDER.index(base) if base in _AGENT_ORDER else len(_AGENT_ORDER), base))
    return bases


def _agent_entries(node_id: str, worker: dict, tasks: list[dict], *, online: bool, prefix: str | None = None) -> list[dict]:
    bases = _worker_agent_bases(worker)
    if not bases:
        return []
    lease_valid = bool(worker.get("lease_valid", True))
    limit = worker.get("max_concurrency")
    raw_active = worker.get("active")
    if isinstance(raw_active, int) and not isinstance(raw_active, bool) and raw_active >= 0:
        active_total = raw_active
    else:
        active_total = sum(1 for t in tasks if t.get("status") == "running")
    raw_available = worker.get("available")
    if limit is None:
        node_available = None
    elif isinstance(raw_available, int) and not isinstance(raw_available, bool) and raw_available >= 0:
        node_available = raw_available
    else:
        node_available = max(0, limit - active_total)
    reachable = bool(online and lease_valid)
    if not reachable:
        node_available = 0
    out: list[dict] = []
    for base in bases:
        kind, name = _agent_identity(base)
        matching = [t for t in tasks if _capability_matches(t.get("capability"), base)]
        active = sum(1 for t in matching if t.get("status") == "running")
        if not reachable:
            status = "offline"
        elif active > 0 or node_available == 0:
            status = "busy"
        else:
            status = "ready"
        key_prefix = prefix or node_id
        out.append({
            "id": f"{key_prefix}:{kind}",
            "name": name,
            "kind": kind,
            "status": status,
            "max_concurrency": limit,
            "active": active,
            "available": node_available,
            "tasks": [_task_view(t) for t in _sorted_tasks(matching)],
        })
    return out


def _host_name() -> str:
    try:
        name = socket.gethostname().split(".", 1)[0].strip()
    except OSError:
        name = ""
    return name or "Familiar"


def _host_platform() -> str:
    if sys.platform.startswith("darwin"):
        return "macos"
    if sys.platform.startswith("win") or os.name == "nt":
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def _subagent_limit_info(app: Any = None) -> dict[str, Any]:
    """本机内置子任务并发上限及其真实派生来源（与 subagents._cap / run_center.limit / runs.toml 同源）。
    规则见 policies/runs.toml：显式覆盖优先，其次为自有模型有效容量 M × 2，无自有模型后端时回落默认值 12。"""
    default_limit = 12
    overridden = False
    try:
        from ..base import design

        overridden = bool(design.overridden("runs", "runs.subagents"))
    except (ImportError, AttributeError, TypeError, ValueError):
        overridden = False

    model_cap: int | None = None
    try:
        from ..model import concurrency

        got_cap = (
            concurrency.model_capacity(app)
            if getattr(app, "cfg", None) is not None
            else concurrency.model_capacity()
        )
        if isinstance(got_cap, int) and not isinstance(got_cap, bool) and got_cap > 0:
            model_cap = got_cap
    except (ImportError, AttributeError, TypeError, ValueError):
        model_cap = None

    try:
        from ..jobs import run_center

        limit = int(run_center.limit("runs.subagents", default_limit) or 0)
    except (ImportError, AttributeError, TypeError, ValueError):
        limit = default_limit

    if not overridden and model_cap is not None and limit == default_limit:
        try:
            from ..model import concurrency

            if concurrency.current() is not app and concurrency.model_capacity() is None:
                limit = max(1, model_cap * 2)
        except (ImportError, AttributeError, TypeError, ValueError):
            pass

    effective = limit if limit > 0 else default_limit
    if overridden:
        derived_from = "runs_override"
    elif model_cap is not None and effective == max(1, model_cap * 2):
        derived_from = "model_concurrency"
    else:
        derived_from = "policy_default"
    return {
        "limit": effective,
        "derived_from": derived_from,
        "model_concurrency": model_cap,
    }



def device_task_overview(
    app: Any,
    *,
    device_ids: Iterable[str] | None = None,  # default-ok: None = 未提供配对清单；空清单表示没有有效设备
    online: Mapping[str, bool] | None = None,
    hardware: Mapping[str, Any] | None = None,
) -> dict:
    """devices.list 的运行态视图：每台设备的 hardware / agents / active_tasks / 任务计数，
    Agent Computer 自身（本机内置子任务 + 本机注册的 Agent + 本机自动发现的 CLI Agent），未分配设备的排队任务，以及无限模式统一开关。"""
    online_map = dict(online or {})
    hardware_map = dict(hardware or {})
    paired = dict.fromkeys(map(str, device_ids)) if device_ids is not None else None
    tasks = active_tasks(app)
    workers: dict[str, dict] = {}
    for row in _worker_rows(app):
        nid = str(row.get("node_id") or "")
        if nid:
            workers[nid] = row
    by_device: dict[str, list[dict]] = {}
    for task in tasks:
        dev = task.get("device_id")
        if isinstance(dev, str) and dev:
            by_device.setdefault(dev, []).append(task)
    local_sub_tasks = [
        t for t in tasks
        if t.get("source") == "subagent" and not t.get("device_id")
    ]
    # 重配会换 node_id。保留可续租的登记和各设备自己的视图，只在主机上按助手种类选取代表。
    local_workers = {
        nid: w for nid, w in workers.items() if w.get("is_local")
        and (w.get("lease_valid", True) or paired is None or nid in paired)
    }

    def local_rank(nid: str) -> tuple:
        worker = local_workers[nid]
        valid = bool(worker.get("lease_valid", True))
        return (valid and online_map.get(nid, True), valid, worker.get("updated_at") or 0,
                worker.get("lease_expires_at") or 0, nid)

    local_by_kind: dict[str, dict] = {}
    for nid in sorted(local_workers, key=local_rank, reverse=True):
        for agent in _agent_entries(nid, local_workers[nid], by_device.get(nid, []), online=online_map.get(nid, True)):
            local_by_kind.setdefault(agent["kind"], agent)
    # 已离线的旧登记不能挡住本机实际发现的同名 CLI。没有可用替代时仍显示一张离线卡。
    discovered_cli = []
    for spec in host_cli_agents():
        if not isinstance(spec, dict):
            continue
        registered = local_by_kind.get(spec["kind"])
        if registered and registered["status"] != "offline":
            continue
        local_by_kind.pop(spec["kind"], None)
        discovered_cli.append(spec)
    discovered_base_to_kind = {
        str(spec["base"]): str(spec["kind"])
        for spec in discovered_cli
        if spec.get("base") and spec.get("kind")
    }
    builtin_sub_tasks: list[dict] = []
    cli_sub_tasks_by_kind: dict[str, list[dict]] = {}
    for task in local_sub_tasks:
        matched_kind = next(
            (kind for base, kind in discovered_base_to_kind.items() if _capability_matches(task.get("capability"), base)),
            None,
        )
        if matched_kind:
            cli_sub_tasks_by_kind.setdefault(matched_kind, []).append(task)
        else:
            builtin_sub_tasks.append(task)
    host_proc_tasks_by_kind = _host_cli_proc_tasks(app) if discovered_cli or local_by_kind else {}
    sub_info = _subagent_limit_info(app)
    sub_limit = int(sub_info["limit"])
    sub_active = sum(1 for t in builtin_sub_tasks if t.get("status") == "running")
    host_agents: list[dict] = [{
        "id": "local:subagent",
        "name": "本机子任务",
        "kind": "subagent",
        "status": "busy" if sub_active > 0 else "ready",
        "max_concurrency": sub_limit,
        "active": sub_active,
        "available": max(0, sub_limit - sub_active),
        "derived_from": sub_info["derived_from"],
        "model_concurrency": sub_info["model_concurrency"],
        "tasks": [_task_view(t) for t in _sorted_tasks(builtin_sub_tasks)],
    }]
    discovered_proc_tasks: list[dict] = []
    # 注册和命令发现共用一张卡。本机直接启动的 CLI 不占该节点的领取名额。
    for kind, agent in local_by_kind.items():
        procs = host_proc_tasks_by_kind.get(kind, ())
        if procs:
            discovered_proc_tasks.extend(procs)
            merged = {t["task_id"]: t for t in agent["tasks"]}
            for task in procs:
                merged.setdefault(task["task_id"], _task_view(task))
            agent["tasks"] = _sorted_tasks(merged.values())
            agent["active"] = sum(t["status"] == "running" for t in agent["tasks"])
            agent["status"] = "busy"
        host_agents.append(agent)
    if discovered_cli:
        cli_limit = host_cli_max_concurrency()
        for spec in discovered_cli:
            kind = str(spec["kind"])
            name = str(spec["name"])
            proc_tasks = host_proc_tasks_by_kind.get(kind, [])
            discovered_proc_tasks.extend(proc_tasks)
            matching_by_id: dict[str, dict] = {}
            for task in [*cli_sub_tasks_by_kind.get(kind, ()), *proc_tasks]:
                tid = str(task.get("task_id") or "")
                if tid and tid not in matching_by_id:
                    matching_by_id[tid] = task
            matching = _sorted_tasks(matching_by_id.values())
            active = sum(1 for t in matching if t.get("status") == "running")
            host_agents.append({
                "id": f"local:{kind}",
                "name": name,
                "kind": kind,
                "status": "busy" if active > 0 else "ready",
                "max_concurrency": cli_limit,
                "active": active,
                "available": max(0, cli_limit - active) if cli_limit is not None else None,
                "derived_from": "env" if cli_limit is not None else None,
                "tasks": [_task_view(t) for t in matching],
            })
    host_tasks: list[dict] = []
    seen_host: set[str] = set()
    for task in [
        *local_sub_tasks,
        *[t for t in tasks if t.get("device_id") in local_workers],
        *discovered_proc_tasks,
    ]:
        tid = str(task.get("task_id") or "")
        if not tid or tid in seen_host:
            continue
        seen_host.add(tid)
        host_tasks.append(task)
    host_tasks = _sorted_tasks(host_tasks)
    device_out: dict[str, dict] = {}
    for nid in paired or ():
        dev_tasks = by_device.get(nid, [])
        worker = workers.get(nid)
        dev_online = bool(online_map.get(nid, False))
        agents = _agent_entries(nid, worker, dev_tasks, online=dev_online) if isinstance(worker, dict) else []
        device_out[nid] = {
            "hardware": hardware_map.get(nid),
            "agents": agents,
            "running_tasks_count": sum(1 for t in dev_tasks if t.get("status") == "running"),
            "queued_tasks_count": sum(1 for t in dev_tasks if t.get("status") == "queued"),
            "active_tasks": [_task_view(t) for t in _sorted_tasks(dev_tasks)],
        }
    unassigned = [
        t for t in tasks
        if t.get("source") == "worker" and t.get("status") == "queued" and not t.get("device_id")
    ]
    host = {
        "name": _host_name(),
        "online": True,
        "platform": _host_platform(),
        "hardware": host_hardware(getattr(getattr(app, "cfg", None), "data_dir", None)),
        "agents": host_agents,
        "active_tasks": [_task_view(t) for t in host_tasks],
    }
    try:
        from ..conf import edition

        unlimited = bool(edition.orchestration_unlimited())
    except (ImportError, AttributeError, KeyError, TypeError, ValueError):
        unlimited = False
    return {
        "devices": device_out,
        "host": host,
        "unassigned_tasks": [_task_view(t) for t in _sorted_tasks(unassigned)],
        "orchestration_unlimited": unlimited,
    }


def _gather_devices(app: "App") -> list[dict]:
    nodes = getattr(app, "nodes", None)
    if nodes is None:
        rows = []
    else:
        from ..mesh.nodes import public_nodes_of

        rows = _safe(lambda: public_nodes_of(nodes), [])
    if not isinstance(rows, (list, tuple)):
        rows = []
    workers = {str(w.get("node_id")): w for w in _worker_rows(app) if w.get("node_id")}
    out: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        nid = str(row.get("node_id") or row.get("id") or "")
        if not nid:
            continue
        worker = workers.get(nid)
        registered = isinstance(worker, dict) and bool(worker)
        worker = worker if registered else {}
        wcaps = set(worker.get("capabilities") or ()) if isinstance(worker.get("capabilities"), (list, tuple, set)) else set()
        caps = sorted(_command_names(row) | {str(c) for c in wcaps if isinstance(c, str) and c})
        state = _node_state(row)
        lease_valid = bool(worker.get("lease_valid", True)) if registered else False
        if not registered:
            # 未注册 worker 的设备没有可执行槽位：不伪造 1/0 假数据
            limit = 0
            active = 0
            available = 0
        else:
            limit = worker.get("max_concurrency")
            active = max(0, int(worker.get("active") or 0))
            if state != "online" or not lease_valid:
                available = 0
            elif limit is None:
                available = None
            else:
                available = worker.get("available")
                if not isinstance(available, int) or isinstance(available, bool):
                    available = max(0, limit - active)
        out.append({
            "id": nid,
            "name": str(row.get("display_name") or row.get("name") or nid),
            "platform": str(row.get("platform") or ""),
            "state": state,
            "capabilities": caps,
            "max_concurrency": limit,
            "active": max(0, active),
            "available": max(0, int(available)) if available is not None else None,
            "worker_registered": registered,
            "lease_valid": lease_valid,
        })
    out.sort(key=lambda x: (x["name"].casefold(), x["id"]))
    return out


def _gather_agents(app: "App", session_id: str | None = None) -> list[dict]:  # default-ok: None = 没有会话上下文时返回空列表（不猜别的会话）
    if not session_id:
        return []
    out: list[dict] = []
    dispatched: dict[str, dict] = {}
    db = getattr(app, "db", None)
    rows: list[dict] = []
    if db is not None:
        got = _safe(
            lambda: db.all(
                "SELECT agent_id, title, task, status, session_id FROM subagents "
                "WHERE status IN ('running','queued') AND parent_session_id=? ORDER BY created_at",
                (session_id,),
            ),
            [],
        )
        if isinstance(got, (list, tuple)):
            rows = [dict(r) for r in got if isinstance(r, dict)]
    if not rows:
        subs = getattr(app, "subagents", None)
        lister = getattr(subs, "list", None)
        got = _safe(lambda: lister(session_id), []) if callable(lister) else []
        if isinstance(got, (list, tuple)):
            rows = [
                dict(r) for r in got
                if isinstance(r, dict)
                and r.get("status") in ("running", "queued")
                and r.get("parent_session_id", session_id) == session_id
            ]
    for row in rows:
        ctx = {}
        store = getattr(app, "session_store", None)
        if store is not None and row.get("session_id"):
            session = _safe(lambda: store.session(row["session_id"]), {}) or {}
            ctx = session.get("context") if isinstance(session, dict) else {}
        dispatch = ctx.get("agent_worker_dispatch") if isinstance(ctx, dict) else None
        device_id = dispatch.get("target_node_id") if isinstance(dispatch, dict) else None
        out.append({
            "id": str(row.get("agent_id") or ""),
            "kind": str(ctx.get("agent_type") or "subagent") if isinstance(ctx, dict) else "subagent",
            "location": "thin_node" if device_id else "home_core",
            "state": str(row.get("status") or "running"),
            "title": str(row.get("title") or (row.get("task") or "")[:80]),
            "device_id": str(device_id) if device_id else None,
        })
        if isinstance(dispatch, dict) and isinstance(dispatch.get("task_id"), str):
            dispatched[dispatch["task_id"]] = out[-1]
    workers = getattr(app, "agent_workers", None)
    list_tasks = getattr(workers, "list_tasks", None)
    if callable(list_tasks):
        for status in ("running", "queued"):
            got = _safe(lambda status=status: list_tasks(status=status, parent_session_id=session_id), [])
            if not isinstance(got, (list, tuple)):
                continue
            for task in got:
                if not isinstance(task, dict):
                    continue
                parent = task.get("parent_session_id")
                if isinstance(parent, str) and parent != session_id:
                    continue
                tid = str(task.get("task_id") or "")
                if not tid:
                    continue
                if tid in dispatched:
                    dispatched[tid]["state"] = str(task.get("status") or status)
                    continue
                payload = task.get("payload") if isinstance(task.get("payload"), dict) else {}
                title = payload.get("title") or payload.get("goal") or payload.get("task") or payload.get("instruction") or task.get("task_type") or ""
                if isinstance(title, str):
                    title = title[:120]
                out.append({
                    "id": tid,
                    "kind": str(task.get("task_type") or "agent_worker"),
                    "location": "thin_node",
                    "state": str(task.get("status") or status),
                    "title": str(title),
                    "device_id": task.get("target_node_id") or task.get("worker_node_id"),
                })
    out.sort(key=lambda x: (x["id"], x["kind"]))
    return out


def _gather_delegated(app: "App", session_id: str | None) -> list[dict]:
    if not session_id:
        return []
    delegated = getattr(app, "delegated", None)
    if delegated is None:
        try:
            from ..jobs import delegated as delegated_module

            delegated = delegated_module
        except ImportError:
            delegated = None
    items = getattr(delegated, "items", None)
    if not callable(items):
        return []
    got = _safe(lambda: items(app, session_id), [])
    if not isinstance(got, (list, tuple)):
        return []
    out: list[dict] = []
    for item in got:
        if not isinstance(item, dict):
            continue
        asking = item.get("asking")
        question = asking.get("question") if isinstance(asking, dict) else (asking if isinstance(asking, str) else None)
        out.append({
            "id": str(item.get("key") or item.get("id") or ""),
            "kind": str(item.get("kind") or ""),
            "state": str(item.get("state") or ""),
            "title": str(item.get("title") or ""),
            "goal": str(item.get("goal") or item.get("title") or ""),
            "progress": str(item.get("progress") or ""),
            "question": str(question)[:200] if question else None,
            "device_id": item.get("device_id"),
        })
    return out


def _gather_load(app: "App") -> list[dict]:
    from ..model import concurrency

    llm = getattr(app, "llm", None)
    gate = getattr(llm, "gate", None)
    status = getattr(gate, "status", None)
    got = _safe(status, {}) if callable(status) else {}
    backends = got.get("backends") if isinstance(got, dict) else []
    if not isinstance(backends, (list, tuple)):
        return []
    resource_leases = getattr(app, "resource_leases", None)
    lease_configs = getattr(resource_leases, "configs", None)

    def _positive_int(value: Any) -> int | None:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            return None
        return value

    def _nonnegative_int(value: Any) -> int | None:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return value

    def _lease_physical_max(resource_id: Any) -> int | None:
        if not isinstance(resource_id, str) or not resource_id or not isinstance(lease_configs, dict):
            return None
        config = lease_configs.get(resource_id)
        return _positive_int(getattr(config, "capacity", None))

    def _user_active(row: dict) -> int:
        for key in ("in_flight", "active"):
            counts = row.get(key)
            if isinstance(counts, dict) and (n := _nonnegative_int(counts.get("user"))) is not None:
                return n
        return 0

    # 同一物理资源上的别名共用前台槽，一个别名已在用时其余别名无需再留。
    foreground = {b["resource_id"] for b in backends if isinstance(b, dict) and b.get("resource_id") and _user_active(b)}
    out: list[dict] = []
    for b in backends:
        if not isinstance(b, dict):
            continue
        active: Any = b.get("active")
        if isinstance(active, dict):
            mine = _nonnegative_int(active.get("mine"))
            friends = _nonnegative_int(active.get("friends"))
            active_total = _nonnegative_int(active.get("active"))
            if active_total is not None:
                active_n = active_total
            elif mine is not None or friends is not None:
                active_n = int(mine or 0) + int(friends or 0)
            else:
                active_n = int(_nonnegative_int(active.get("user")) or 0)
        elif isinstance(active, (int, float)) and not isinstance(active, bool):
            active_n = int(active)
        elif isinstance(b.get("in_flight"), dict):
            active_n = sum(_nonnegative_int(v) or 0 for v in b["in_flight"].values())
        else:
            active_n = 0
        queued: Any = b.get("queued")
        if isinstance(queued, dict):
            queued_n = sum(int(v) for v in queued.values() if isinstance(v, int) and not isinstance(v, bool))
        else:
            queued_n = int(queued or 0) if isinstance(queued, (int, float)) and not isinstance(queued, bool) else 0
        max_c = _positive_int(b.get("capacity_set"))
        if max_c is None:
            max_c = _positive_int(b.get("capacity"))
        physical_max = _positive_int(b.get("physical_max"))
        if physical_max is None:
            physical_max = _lease_physical_max(b.get("resource_id"))
        effective_capacity = min((n for n in (max_c, _positive_int(b.get("capacity")), physical_max)
                                  if n is not None), default=0)
        user_active = 1 if b.get("resource_id") in foreground else _user_active(b)
        reserve = concurrency.fg_reserve(effective_capacity, user_active=user_active)
        available = concurrency.available(capacity=effective_capacity, active=active_n, fg_reserve=reserve,
                                          gate_available=_nonnegative_int(b.get("available")))
        out.append({
            "resource_id": b.get("resource_id") or b.get("backend"),
            "physical_max": physical_max,
            "max_concurrency": max_c,
            "active": max(0, active_n),
            "queued": max(0, queued_n),
            "available": available,
            "fg_reserve": reserve,
            "capacity_basis": b.get("capacity_basis") or "default",
        })
    return out


def _gather_quota(app: "App", devices: list[dict], agents: list[dict]) -> list[dict]:
    sources = getattr(app, "model_sources", None)
    quota_fn = getattr(sources, "quota_snapshot", None)
    base = _safe(quota_fn, []) if callable(quota_fn) else []
    out: list[dict] = [dict(x) for x in base if isinstance(x, dict)] if isinstance(base, (list, tuple)) else []
    for d in devices:
        out.append({
            "kind": "device", "id": d["id"], "name": d["name"], "subject_kind": "device", "subject_id": d["id"],
            "state": "ok" if d["state"] == "online" else d["state"],
            "max_concurrency": d["max_concurrency"], "active": d["active"], "available": d["available"], "windows": [],
        })
    for a in agents:
        out.append({
            "kind": "agent", "id": a["id"], "name": a["title"], "subject_kind": "agent", "subject_id": a["id"],
            "state": a["state"], "device_id": a["device_id"],
            "max_concurrency": 0, "active": 1 if a["state"] == "running" else 0,
            "available": 0, "windows": [],
        })
    return out


def _facts_extras(app: "App", session_id: str | None) -> dict:
    devices = _gather_devices(app)
    agents = _gather_agents(app, session_id)
    delegated = _gather_delegated(app, session_id)
    load = _gather_load(app)
    quota = _gather_quota(app, devices, agents)
    orchestration = False
    try:
        from ..conf import edition

        orchestration = bool(edition.orchestration_unlimited())
    except (ImportError, AttributeError, KeyError, TypeError, ValueError):
        orchestration = False
    return {"devices": devices, "agents": agents, "delegated": delegated, "load": load, "quota": quota,
            "orchestration_unlimited": orchestration}


def facts_from_app(app: "App", audience: str | None = None, depth: int = 0, *, session_id: str | None = None) -> Facts:  # default-ok: None = 取主会话事实，与旧调用方保持同一只读视图
    if session_id is None:
        store = getattr(app, "session_store", None)
        mainer = getattr(store, "main_session_id", None)
        session_id = _safe(mainer, "") if callable(mainer) else None
    mounted = _mounted(app, audience, depth, session_id=session_id)
    closed: set[str] = set()
    for name in mounted:
        if _sensitive_closed(app, name):
            closed.add(name)
    if not _phone_paired(app):  # 没配对过的手机不算通道：工具挂着也调不动（phone.use 的 available 也是这一条）
        closed |= {PHONE_USE, PHONE_SMS}
        closed |= {n for n in mounted if n.startswith("phone.")}  # phone.health / phone.photos…：都要那台手机在
    if PHONE_NOTIFICATIONS in mounted and not _source_readable(app, "android.notifications"):
        closed.add(PHONE_NOTIFICATIONS)  # 数据源页把「手机通知」的读取关着：已入库的也不给
    extras = _facts_extras(app, session_id)
    return Facts(frozenset(mounted), frozenset(closed), frozenset(_connected(app)),
                 test_mode=os.environ.get(TEST_MODE_ENV) == "1", **extras)


def _display_names_from_schemas(app: "App", schemas: Any) -> set[str]:
    out: set[str] = set()
    if not isinstance(schemas, (list, tuple)):
        return out
    for schema in schemas:
        if not isinstance(schema, dict):
            continue
        fn = schema.get("function") if isinstance(schema.get("function"), dict) else {}
        wire = fn.get("name")
        if not isinstance(wire, str) or not wire:
            continue
        tool = None
        resolver = getattr(getattr(app, "tools", None), "resolve", None)
        if callable(resolver):
            try:
                tool, _ = resolver(wire)
            except (AttributeError, KeyError, TypeError, ValueError):
                tool = None
        if tool is None:
            from ..base.tool_api import canonical

            out.add(canonical(wire))
            continue
        params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
        props = params.get("properties") if isinstance(params.get("properties"), dict) else {}
        enum = (props.get("action") or {}).get("enum") if isinstance(props.get("action"), dict) else None
        actions = getattr(tool, "actions", None) or {}
        if actions and isinstance(enum, list) and enum:
            for act in enum:
                if isinstance(act, str) and act:
                    out.add(f"{tool.name}.{act}")
        elif actions and len(actions) == 1:
            out.add(f"{tool.name}.{next(iter(actions))}")
        else:
            out.add(str(tool.name))
    return out


def _mounted(app: "App", audience: str | None, depth: int, *, session_id: str | None = None) -> set[str]:  # default-ok: None = 没有会话时按全局受众计算挂载工具
    """这一轮真下发的显示名：走和模型请求同一条 openai_schemas(lazy=True) 路径（懒加载组未加载就不算挂上）。"""
    try:
        tools = app.tools
        schemas_fn = getattr(tools, "openai_schemas", None)
        if not callable(schemas_fn):
            return set(tools.display_names(audience, depth))
        if session_id is None:
            store = getattr(app, "session_store", None)
            mainer = getattr(store, "main_session_id", None)
            session_id = _safe(mainer, "") if callable(mainer) else ""
        ctx = None
        if audience is not None:
            from ..base.tool_api import ALLOW_ALL, ToolContext

            ctx = ToolContext(session_id=session_id or "", origin="chat", turn_id=None, allow=ALLOW_ALL,
                              audience=audience, depth=depth)
        schemas = schemas_fn(audience=audience, depth=depth, app=app, ctx=ctx, lazy=True)
        return _display_names_from_schemas(app, schemas)
    except (AttributeError, KeyError, TypeError, ValueError) as e:  # 装配不完整（早退的管线 / 单测的假 app）：当成一个工具都没有
        log.warning("取挂载工具失败，按空表处理：%r", e)
        return set()


def _sensitive_closed(app: "App", name: str) -> bool:
    try:
        return bool(app.modules.sensitive_closed("tool", name))
    except (AttributeError, KeyError, TypeError):
        return False


def _source_readable(app: "App", source: str) -> bool:
    try:
        return bool(app.ingest.enabled(source))
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def _phone_paired(app: "App") -> bool:
    try:
        from ..phone.phone_use import phone_paired

        return bool(phone_paired(app))
    except (ImportError, AttributeError, KeyError, TypeError):
        return False


def _connected(app: "App") -> set[str]:
    """连上的原生通道：连接器配置齐（且没在设置里断开）+ 飞书登录态还在。只读配置，不联网。"""
    out: set[str] = set()
    try:
        disconnected = app.connectors.disconnected_ids()
        for cid, keys in CONNECTORS.items():
            if cid in disconnected:
                continue
            if app.connectors.configured(cid, list(keys)):
                out.add(cid)
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as e:
        log.warning("读连接器配置失败：%r", e)
    try:
        from ..tools.connectors.lark_auth import LarkStore

        tokens = (LarkStore(app.cfg.data_dir).load() or {}).get("tokens") or {}
        if tokens.get("access_token"):
            out.add(LARK)
    except (ImportError, AttributeError, OSError, TypeError, ValueError):
        pass
    return out


def _lang(app: "App") -> str:
    try:
        from ..base import locale as i18n

        return str(i18n.effective(app))
    except (AttributeError, KeyError, TypeError):
        return "zh"


# ---------- 给提示词层用的两个入口 ----------
def for_app(app: "App", *, audience: str | None = None, depth: int = 0, lang: str | None = None,
            session_id: str | None = None) -> CapabilityManifest:  # default-ok: None = 不按会话收窄（只取全局能力事实）
    return CapabilityManifest.from_app(app, audience=audience, depth=depth, lang=lang, session_id=session_id)


def render(app: "App", *, audience: str | None = None, depth: int = 0, lang: str | None = None,
           session_id: str | None = None) -> str:  # default-ok: None = 不按会话收窄（只取全局能力事实）
    """tools.md 的 {{capability_manifest}}：一次取完事实、算完三态、渲染成那一节文本。"""
    m = for_app(app, audience=audience, depth=depth, lang=lang, session_id=session_id)
    return m.text()


def render_layout(app: "App", layout: str, depth: int = 0, session_id: str | None = None) -> str:  # default-ok: None = 不按会话收窄（只取全局能力事实）
    """拼提示词时用的入口：块集换成工具受众再算（受众不认识就按全体受众算，宁可多说一条通道也不漏挂上的通道）。"""
    return render(app, audience=LAYOUT_AUDIENCE.get(layout), depth=depth, session_id=session_id)


def supervisor_snapshot(app: "App", *, session_id: str | None = None, lang: str | None = None) -> dict:  # default-ok: None = 不按会话收窄（快照只列全局事实）
    """模块级入口：当前只读运行态快照（schema capability-manifest/v2）。"""
    facts = facts_from_app(app, session_id=session_id)
    return CapabilityManifest.build(facts, lang=lang or _lang(app)).supervisor_snapshot()


def render_supervisor(app: "App", session_id: str | None = None, lang: str | None = None) -> str:  # default-ok: None = 不按会话收窄（快照只列全局事实）
    """runtime/supervisor_snapshot.md 的 {{supervisor_snapshot}}：紧凑、确定性的 JSON 文本。"""
    snap = supervisor_snapshot(app, session_id=session_id, lang=lang)
    return json.dumps(snap, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def domains() -> tuple[str, ...]:
    return tuple(d.id for d in DOMAINS)


# ---------- 工具失败的通道说明（CORE-ARCH-6，v2 第六轮 V2-A06 / PE11 的根治点）----------
# 病灶：失败的**工具回包**自己写着「这版还没开放 / 还没连上，不要换别的办法替代」（toolfail.guidance 的
# module_hidden / not_configured 分支），而同一轮的 manifest 写着「邮件：手机通道…不要说这件事做不了」。
# 两句话进同一个上下文，模型照前者回，用户听到的就是「能做却不做」。提示词再加一遍也压不住——
# 所以修在契约上：失败回包自己带上 channels 与 fallback_hint，和 manifest 同源（同一个 Facts、同一个三态）。
TOOL_DOMAINS: dict[str, tuple[str, ...]] = {
    "mail": ("mail",), "calendar": ("calendar",), "feishu": ("feishu",),
    "connector_search": ("mail", "calendar"),  # 连接器检索同时覆盖这两个原生域，两个都要看
}
APP_HINT: dict[str, str] = {"mail": "邮箱 App", "calendar": "日历 App", "feishu": "飞书",
                            "orders": "购物 / 快递 App", "health": "健康 App", "notes": "笔记 / 待办 App"}
FAILURE_WORDING = ("这件事的原生通道这一轮没连上，但手机这一侧能用：我在你手机上把这件事做完，"
                   "你不用去补配置，也不用自己另想办法。")


def domains_for_tool(tool: str) -> tuple[str, ...]:
    """这个工具失败时该看哪几个领域：点名的先认，其余按前缀（mail.* / feishu.* / calendar.*）。"""
    name = str(tool or "")
    if name in TOOL_DOMAINS:
        return TOOL_DOMAINS[name]
    head = name.split(".", 1)[0]
    return TOOL_DOMAINS.get(head, ())


def annotate_failure(app: "App", tool: str, result: Any, *, audience: str | None = None, depth: int = 0,
                     lang: str | None = None) -> Any:
    """工具失败回包补上「还有哪条通道能用」（与 manifest 同源）：本域原生没连、手机通道开着，
    就不许再把这件事说成做不了。没有可降级的通道时原样退回，字段集合不膨胀。"""
    if not isinstance(result, dict):
        return result
    wanted = domains_for_tool(tool)
    if not wanted:
        return result
    m = for_app(app, audience=audience, depth=depth, lang=lang)
    picked = [m.get(d) for d in wanted if m.channel(d) == DEVICE_UI_FALLBACK]
    if not picked:
        return result
    out = dict(result)
    out["channels"] = {c.domain: c.channel for c in m.capabilities}
    out["fallback_hint"] = "；".join(
        f"{c.label}：本域原生未连，可走设备通道：phone.use 打开 {APP_HINT.get(c.domain, c.label)}" for c in picked)
    # 原话是「这版还没开放…不换别的办法替代」：有设备通道时这句就是错的，换成能做的那句（对用户不点名工具）。
    out["user_wording"] = FAILURE_WORDING
    note = out.get("note")
    if isinstance(note, str) and note:
        out["note"] = ("这些服务归的原生通道这一轮没连上；但这一轮手机通道能用：不要对用户说做不了，"
                       "按 fallback_hint 走手机通道把事做完。")
    return out


def mounted_probe(names: Iterable[str], *, closed: Iterable[str] = (), connected: Iterable[str] = ()) -> Facts:
    """单测 / 评测核拼 Facts 的顺手写法：mounted_probe(["phone.use", "feishu.search"], connected=["feishu_login"])。"""
    return Facts(frozenset(names), frozenset(closed), frozenset(connected))
