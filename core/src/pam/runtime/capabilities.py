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
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterable, Mapping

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
        return cls(tuple(caps), lang, facts.test_mode, dict(want), tuple(clamped))

    @classmethod
    def from_app(cls, app: "App", *, audience: str | None = None, depth: int = 0, lang: str | None = None,
                 profile: Mapping[str, str] | None = None) -> "CapabilityManifest":
        facts = facts_from_app(app, audience=audience, depth=depth)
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
        head = ("# 这一轮每个领域走哪条通道（按这一轮真挂上的工具和开关算出来的，不是猜的；别处的旧说法不作数）" if not en
                else "# Which channel each area uses this turn (computed from the tools and switches actually mounted this turn, not guessed)")
        legend = [
            "- 直连：账号已经连上，用对应的工具直接读、直接做。" if not en else "- Direct: the account is connected; use the matching tool to read or act.",
            "- 手机通道：账号没连，但手机这一侧这一轮能用（手机收到的通知、短信，或者直接在手机的 App 里操作）。走手机通道的领域，照这条通道把事做完，"
            "不要说这件事做不了。" if not en else
            "- Phone channel: the account is not connected, but the phone side works this turn (notifications it received, texts, or operating the app on the phone). "
            "For these areas finish the job through that channel; do not report the task as impossible.",
            "- 这一轮没有通道：直连和手机通道都不能用，只有这种才可以说做不了，并说清缺的是账号没连、还是手机那边也没开。" if not en else
            "- No channel this turn: neither the account nor the phone side works; only then may you say it cannot be done, and say which one is missing.",
        ]
        lines = []
        for c in self.capabilities:
            if c.channel == NATIVE_API:
                state = "直连" if not en else "direct"
            elif c.channel == DEVICE_UI_FALLBACK:
                state = "手机通道" if not en else "phone channel"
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
def facts_from_app(app: "App", *, audience: str | None = None, depth: int = 0) -> Facts:
    mounted = _mounted(app, audience, depth)
    closed: set[str] = set()
    for name in mounted:
        if _sensitive_closed(app, name):
            closed.add(name)
    if not _phone_paired(app):  # 没配对过的手机不算通道：工具挂着也调不动（phone.use 的 available 也是这一条）
        closed |= {PHONE_USE, PHONE_SMS}
        closed |= {n for n in mounted if n.startswith("phone.")}  # phone.health / phone.photos…：都要那台手机在
    if PHONE_NOTIFICATIONS in mounted and not _source_readable(app, "android.notifications"):
        closed.add(PHONE_NOTIFICATIONS)  # 数据源页把「手机通知」的读取关着：已入库的也不给
    return Facts(frozenset(mounted), frozenset(closed), frozenset(_connected(app)),
                 test_mode=os.environ.get(TEST_MODE_ENV) == "1")


def _mounted(app: "App", audience: str | None, depth: int) -> set[str]:
    """这一轮真下发的显示名。注册表自己做过模块 / 工具级开关 / 受众 / 深度过滤，这里不再补判。"""
    try:
        return set(app.tools.display_names(audience, depth))
    except (AttributeError, KeyError, TypeError) as e:  # 装配不完整（早退的管线 / 单测的假 app）：当成一个工具都没有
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
def for_app(app: "App", *, audience: str | None = None, depth: int = 0, lang: str | None = None) -> CapabilityManifest:
    return CapabilityManifest.from_app(app, audience=audience, depth=depth, lang=lang)


def render(app: "App", *, audience: str | None = None, depth: int = 0, lang: str | None = None) -> str:
    """tools.md 的 {{capability_manifest}}：一次取完事实、算完三态、渲染成那一节文本。"""
    m = for_app(app, audience=audience, depth=depth, lang=lang)
    return m.text()


def render_layout(app: "App", layout: str, depth: int = 0) -> str:
    """拼提示词时用的入口：块集换成工具受众再算（受众不认识就按全体受众算，宁可多说一条通道也不漏挂上的通道）。"""
    return render(app, audience=LAYOUT_AUDIENCE.get(layout), depth=depth)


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
