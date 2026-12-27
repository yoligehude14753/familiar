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
    if row.get("online") and row.get("silent"):
        return "silent"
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
        worker = workers.get(nid) or {}
        wcaps = set(worker.get("capabilities") or ()) if isinstance(worker.get("capabilities"), (list, tuple, set)) else set()
        caps = sorted(_command_names(row) | {str(c) for c in wcaps if isinstance(c, str) and c})
        state = _node_state(row)
        limit = int(worker.get("max_concurrency") or 1)
        active = int(worker.get("active") or 0)
        if state != "online":
            available = 0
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
            "max_concurrency": max(1, limit),
            "active": max(0, active),
            "available": max(0, int(available)),
        })
    out.sort(key=lambda x: (x["name"].casefold(), x["id"]))
    return out


def _gather_agents(app: "App", session_id: str | None = None) -> list[dict]:  # default-ok: None = 没有会话上下文时返回空列表（不猜别的会话）
    if not session_id:
        return []
    out: list[dict] = []
    seen_worker_ids: set[str] = set()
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
        if isinstance(dispatch, dict) and isinstance(dispatch.get("task_id"), str):
            seen_worker_ids.add(dispatch["task_id"])
        out.append({
            "id": str(row.get("agent_id") or ""),
            "kind": str(ctx.get("agent_type") or "subagent") if isinstance(ctx, dict) else "subagent",
            "location": "thin_node" if device_id else "home_core",
            "state": str(row.get("status") or "running"),
            "title": str(row.get("title") or (row.get("task") or "")[:80]),
            "device_id": str(device_id) if device_id else None,
        })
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
                if not tid or tid in seen_worker_ids:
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

    out: list[dict] = []
    for b in backends:
        if not isinstance(b, dict):
            continue
        active: Any = b.get("active")
        if isinstance(active, dict):
            active_n = int(active.get("active", int(active.get("mine") or 0) + int(active.get("friends") or 0)))
        elif isinstance(b.get("in_flight"), dict):
            active_n = sum(int(v) for v in b["in_flight"].values() if isinstance(v, int) and not isinstance(v, bool))
        else:
            active_n = int(active or 0) if isinstance(active, (int, float)) and not isinstance(active, bool) else 0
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
        available = _nonnegative_int(b.get("available"))
        out.append({
            "resource_id": b.get("resource_id") or b.get("backend"),
            "physical_max": physical_max,
            "max_concurrency": max_c,
            "active": max(0, active_n),
            "queued": max(0, queued_n),
            "available": available,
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
            "max_concurrency": 1, "active": 1 if a["state"] == "running" else 0,
            "available": 1 if a["state"] in ("queued", "running") else 0, "windows": [],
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
