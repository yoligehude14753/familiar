# 工具的基础类型与纯函数（Tool、ToolContext、Action、action_tool、名字归一）：底座层，只依赖标准库和 input_source。
# 注册表 ToolRegistry、受众策略、短说明 / 用法文本（依赖 design / app.db）留在 tools/__init__.py。
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Literal

from .input_source import is_user

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.tool_api")


class Origin(StrEnum):
    SYSTEM = "system"
    CHAT = "chat"
    SUBAGENT = "subagent"
    WORKFLOW = "workflow"


class ToolAccess(Enum):
    ALL = "all"


ALLOW_ALL = ToolAccess.ALL
NO_TURN = None  # 没有回合的内部调用，不授予回合许可

# 跨设备 / 混合执行线上可携带的 ToolContext 字段（wire envelope 的唯一清单）。
# turn 里的用户正文、工具回包、沙箱对象一律不上线；只带权限决策需要的字段与 provenance。
PORTABLE_FIELDS = ("session_id", "owner_epoch", "origin", "audience", "depth", "turn_id", "allow", "unattended",
                   "job_id", "goal_id", "idea_id")
_ORIGIN_RE = re.compile(r"[a-z_]{1,32}")


AUDIENCES = ("chat", "side", "subagent", "worker", "delivery")
ALL = frozenset(AUDIENCES)


def as_list(v) -> list:
    """schema 写数组、模型传了单个值（queries:"北京天气"）：整理成列表。直接 for 遍历字符串会拆成一个个字，
    查询变成「北」「京」「天」，关键词过滤等于没过滤。None / 空串 = 没给。"""
    if v is None or v == "":
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


QUIET_TOOLS = ("avatar.",)  # 不发 working、不进工具记录和活动显示


@dataclass
class ToolContext:
    session_id: str
    origin: str = field(kw_only=True)  # chat / schedule / idea / feed / proactive / subagent / workflow / hook（审批归属作用域）
    job_id: str | None = None
    goal_id: str | None = None
    idea_id: str | None = None
    acceptance_rules: list[dict] = field(default_factory=list)
    depth: int = 0
    audience: str = "chat"
    turn_id: str | None = field(kw_only=True)  # 一轮回复的 id：审批“只对这个任务允许”按它收窄（cards-approval CA-13）
    turn: dict = field(default_factory=dict)  # 本轮共享状态（spawned 子 agent、terminal 原因等）
    allow: frozenset | ToolAccess = field(kw_only=True)  # 工具白名单；不限必须显式传 ALLOW_ALL
    agent_type: str | None = None  # 子 agent 预设类型
    unattended: bool = False  # 没人在场（origins.unattended）：要批准的动作没有长期授权就不出卡、做到差一步交回
    # 路径级沙箱（tools/sandbox.py:ExecutionSandbox，Group §2.2 抽象 4 / T-104）：非空时由工具调度层统一按它判工具与路径
    # （tools/__init__.py:sandbox_why，唯一判定点）；None = 不限制，0.6.1 行为零变化。工具实现里不碰它。
    sandbox: Any = None
    # session ownership fence（混合执行里本机/云端会话的 epoch）；与 worker attempt/fence、ResourceLease 分开。
    owner_epoch: int | None = None  # default-ok: None = 本机普通上下文没有混合会话 epoch（远端重建时从 wire / 库行取）

    @classmethod
    def from_parent(cls, parent: "ToolContext", **overrides) -> "ToolContext":
        """从父 context 继承 origin/turn_id/allow/sandbox，只覆盖给定的字段。用于派生子 agent 或嵌套调用的 context，避免手写全部 7 个必填参数。"""
        return cls(
            session_id=overrides.pop("session_id"),
            origin=overrides.pop("origin", parent.origin),
            turn_id=overrides.pop("turn_id", parent.turn_id),
            allow=overrides.pop("allow", parent.allow),
            goal_id=overrides.pop("goal_id", parent.goal_id),
            acceptance_rules=overrides.pop("acceptance_rules", list(parent.acceptance_rules or [])),
            unattended=overrides.pop("unattended", parent.unattended),
            sandbox=overrides.pop("sandbox", parent.sandbox),
            owner_epoch=overrides.pop("owner_epoch", parent.owner_epoch),
            **overrides
        )

    # ---------- portable wire envelope（本地 / 远端同一份） ----------
    @staticmethod
    def _wire_allow(value: Any) -> "frozenset | ToolAccess":
        if value == "all" or value is ALLOW_ALL:
            return ALLOW_ALL
        if isinstance(value, (list, tuple)) and value and all(isinstance(x, str) and 0 < len(x) <= 120 for x in value):
            return frozenset(value)
        raise ValueError("ToolContext.allow 必填：'all' 或非空的字符串数组")

    @staticmethod
    def _wire_id(value: Any) -> str | None:
        return value if isinstance(value, str) and 0 < len(value) <= 80 else None

    def to_wire(self) -> dict:
        """跨设备/远端可携带的 ToolContext envelope：不含用户正文、工具结果或沙箱对象。"""
        allow: Any = "all" if self.allow is ALLOW_ALL or self.allow == "all" else sorted(str(x) for x in self.allow)
        turn = self.turn if isinstance(self.turn, dict) else {}
        steered = [x for x in (turn.get("steered_ids") or []) if isinstance(x, str) and 0 < len(x) <= 80][:20]
        return {
            "session_id": self.session_id,
            "owner_epoch": self.owner_epoch,
            "origin": self.origin,
            "audience": self.audience,
            "depth": self.depth,
            "turn_id": self.turn_id,
            "job_id": self.job_id,
            "goal_id": self.goal_id,
            "idea_id": self.idea_id,
            "allow": allow,
            "unattended": bool(self.unattended),
            "provenance": {
                "message_id": self._wire_id(turn.get("message_id")),
                "input_id": self._wire_id(turn.get("input_id")),
                "steered_ids": steered,
                "source_session": self._wire_id(turn.get("source_session")),
            },
        }

    @classmethod
    def from_wire(cls, data: dict, *, session_id: str | None = None) -> "ToolContext":  # default-ok: 不传时读 wire envelope 的 session_id 并强制校验非空
        """从 wire envelope 重建上下文：allow 必填；turn 只重建 provenance 字段，不吞整份 turn / 用户正文。"""
        if not isinstance(data, dict):
            raise ValueError("ToolContext.from_wire 需要对象")
        allow = cls._wire_allow(data.get("allow"))
        sid = session_id if session_id is not None else data.get("session_id")
        if not isinstance(sid, str) or not sid:
            raise ValueError("ToolContext.from_wire 需要 session_id")
        origin = data.get("origin")
        origin = origin if isinstance(origin, str) and _ORIGIN_RE.fullmatch(origin) else "chat"
        audience = data.get("audience")
        audience = audience if isinstance(audience, str) and audience in AUDIENCES else "chat"
        depth = data.get("depth")
        depth = depth if isinstance(depth, int) and not isinstance(depth, bool) and 0 <= depth <= 2 else 0
        owner_epoch = data.get("owner_epoch")
        owner_epoch = owner_epoch if isinstance(owner_epoch, int) and not isinstance(owner_epoch, bool) else None
        prov = data.get("provenance") if isinstance(data.get("provenance"), dict) else {}
        raw_input = prov.get("input_id") if prov.get("input_id") is not None else data.get("input_id")
        input_id = cls._wire_id(raw_input)
        raw_steered = prov.get("steered_ids") if prov.get("steered_ids") is not None else data.get("steered_ids")
        steered = [x for x in (raw_steered or []) if isinstance(x, str) and 0 < len(x) <= 80][:20] if isinstance(raw_steered, (list, tuple)) else []
        raw_source = prov.get("source_session") if prov.get("source_session") is not None else data.get("source_session")
        source_session = cls._wire_id(raw_source)
        turn: dict = {}
        if input_id:
            turn["input_id"] = input_id
        if steered:
            turn["steered_ids"] = [x for x in steered if x != input_id]
        if source_session:
            turn["source_session"] = source_session
        return cls(
            session_id=sid,
            origin=origin,
            audience=audience,
            depth=depth,
            turn_id=data.get("turn_id") if isinstance(data.get("turn_id"), str) else None,
            turn=turn,
            allow=allow,
            unattended=data.get("unattended") is True,
            owner_epoch=owner_epoch,
            job_id=cls._wire_id(data.get("job_id")),
            goal_id=cls._wire_id(data.get("goal_id")),
            idea_id=cls._wire_id(data.get("idea_id")),
        )


def user_driven(ctx: ToolContext) -> bool:
    """「这一轮是不是用户本人」的唯一判断：当轮输入的来源字段（user_input，meta.input）说它是用户本人发起的——
    打字、点卡 / 选项 / 点子 / 目标建议 / 动态页讨论、语音、命令行都算——前提是模型看到的隐藏说明里没有外部来源的文字（点子卡、主动卡的内容是据外部材料写的，带引用数据，盖 tainted，不算）；不是隐藏输入、后台交回、主动推送、定时任务、子 agent、渠道里别人的话。
    改设置、建授权、遗忘、删产物、移除设备都用这一处。
    看来源不看通道名（ctx.origin 记的是走哪条通道：点子是 idea、动态页是 feed，不能拿来判人）。
    不经 Agent.run_turn 构造的 ctx（混合模式影子会话、手机任务续用的 ctx）没有来源字段，按旧口径：通道是 chat 才算。"""
    if ctx.audience not in ("chat", "side") or ctx.turn.get("hidden_input"):
        return False
    if "input_source" in ctx.turn:
        # 带了外部来源文字的输入（tainted：隐藏那层有引用数据）不算，外部文字借不到用户的来源章
        return is_user(ctx.turn["input_source"])
    return ctx.origin == "chat"



def effect_summary(tool: Any, app: "App | None", args: dict) -> dict:
    """提议卡上的一行摘要 {what, when}：工具自己声明的 effect_args 优先，没声明 / 写坏了就用 summarize_args 兜底
    （摘要写坏不能让这次调用报错，它只是卡上的文案）。"""
    fn = getattr(tool, "effect_args", None)
    out: dict = {}
    if fn is not None:
        try:
            out = fn(app, args) or {}
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # best-effort: 摘要只是卡上的文案，写坏了用 summarize_args 兜底，不能把这次调用搞崩
            log.warning("effect_args 摘要算不出来：%s", getattr(tool, "name", tool), exc_info=True)
            out = {}
    if not out:
        out = summarize_args(args)
    return {k: str(v) for k, v in out.items() if v not in (None, "", [], {})}


Handler = Callable[["App", ToolContext, dict], Awaitable[Any]]
Placement = Literal["local", "cloud", "dual"]

# 副作用的级别（W2，docs/design/agent-execution-contract.md「同意分级」）：这个动作做下去会在世界上留下什么。
#   plan      只给方案：写进回复，什么都不建
#   prepare   准备 / 只读 / 只改本轮内的东西（默认）：读、查、算、出卡、写记忆
#   commit    落库、会长期留着的东西：建目标、建追踪项、建 / 改定时任务、写文件
#   follow-up 把一件事交给后台一直跟（持续推进这类）
# 判据在 turn/consent.py：这一轮他的话最高到哪一级，达不到的动作由 tools.stage() 改成「先提议」。
Effect = Literal["plan", "prepare", "commit", "follow-up"]
EFFECTS: tuple[str, ...] = ("plan", "prepare", "commit", "follow-up")
DEFAULT_EFFECT: Effect = "prepare"


def summarize_args(args: dict, keys: tuple[str, ...] = ("title", "schedule_key", "prompt", "goal_id", "parent_id", "until", "reminder", "path")) -> dict:
    """effect_args 的默认摘要：只留人一眼看得懂的几个键，长文本截到 120 字。
    工具不声明自己的摘要函数时，提议卡上就用它（不把整个参数塞给用户看）。"""
    out: dict = {}
    for k in keys:
        v = (args or {}).get(k)
        if v in (None, "", [], {}):
            continue
        s = str(v)
        out[k] = s[:120] + "…" if len(s) > 120 else s
    return out


@dataclass
class Tool:
    name: str  # 工具名（file、web_search）或旧写法 namespace.function；绑定到动作后是显示名 file.read
    description: str
    parameters: dict
    handler: Handler
    location: str = "core"  # core / node / mcp
    approval: str = field(kw_only=True)  # never / ask / payment
    scope_fields: tuple[str, ...] = ()
    approval_fn: Callable[["App", dict], str] | None = None  # 动态审批，返回 never/ask/payment
    audiences: frozenset = ALL
    terminal: bool = False  # 调用成功即结束本轮（nothing_to_do）
    max_depth: int | Callable[[], int] | None = None  # 只在 depth <= max_depth 的会话下发；可给函数现算（subagent 读 policies/subagent.toml）
    ends_turn_with_text: bool = False  # 这一步的工具调用全带它、且这一步有正文时：执行完就以这段正文结束本轮（avatar.set_state）
    desc_fn: Callable[[], str] | None = None  # 描述来自注册表文本时：每次下发现取（热加载），覆盖 description
    params_fn: Callable[[], dict] | None = None  # 参数 schema 跟 policy 走时：每次下发现取，覆盖 parameters
    silent: bool = False  # 不发 delta.tool_*、不进 chat.history.tools 和活动显示（chat.react）
    available: Callable[["App", ToolContext], bool] | None = None  # 按 policy / 会话现算要不要下发
    resident: bool = False  # 常驻组（D5）：每步带完整 schema；False = 懒加载
    summary: str = ""  # 懒加载时露给模型的一句话；空 = 取描述首句
    actions: dict[str, "Action"] | None = None  # action 工具的动作表；None = 单一函数工具
    base: str = ""  # 绑定到动作后：所属工具名
    action: str = ""  # 绑定到动作后：动作名
    placement: Placement | None = None  # local / cloud / dual；None 表示由执行层按上下文决定
    hidden: bool = False  # 旧名兼容：可调用，但不下发 schema、不进 tool_search
    timeout_s: float | None = None  # 这个工具自己的超时（phone.use 等到手机任务有结果才回）；None = [agent] tool_timeout_s
    # 送审前把参数补成真正会执行的样子（回复邮件实际回给谁、短信名字解析成号码）：卡上显示的就是将要执行的全部（原则 24）。
    # 返回补好的参数；抛 Refused(result) 时不出卡，result 直接作为工具结果交回
    prepare: Callable[["App", ToolContext, dict], Awaitable[dict]] | None = None
    # 有对外后果（写外部系统 / 动设备 / 跑命令）却不走审批的工具登记 True：超时后结果不确定，不自动重发（tool_unknown.outward）。
    # 要审批的对外动作（approval ask / payment）本来就算对外，不必再登记
    side_effect: bool = False
    # 回合代码读的三个属性，由注册的地方自己声明（没声明 = 当有副作用、可以直接做、结果不变，保守方向）：
    read_only: bool = False  # 只读：不改任何东西，本轮同参数第二次调用回放上次结果；也不算「有后果」的调用
    volatile_read: bool = False  # 只读但结果会自己变（后台输出、设备状态、进度）：轮询要看新结果，不回放
    proactive_ask_first: bool = False  # 主动消息那一轮不执行、只让模型再问他一句（会新建或改动他的文件 / 产物）；策略 outputs.proactive_ask_first 可覆盖名单
    no_consequence: bool = False  # 不是只读、但对外没有后果（记忆、待办、表情、形象、加载工具组）：不算「有后果」的调用，也不回放
    # 这个动作的副作用级别（W2）：默认 prepare = 只能准备和提出，不能落库。声明 commit / follow-up 的动作，
    # 这一轮他的话没到那一级时 turn_tools 不执行它，只落一条提议（tools.stage）。动作级声明经 bind() 转到这里。
    effect: Effect = DEFAULT_EFFECT
    effect_args: Callable[["App", dict], dict] | None = None  # 压成提议卡上一眼能看懂的摘要 {what, when}；None = summarize_args
    view: Callable[[Callable[[str], bool], str, dict], tuple[str, dict]] | None = None  # 下发给模型前按功能模块开关改说明和参数：view(模块是否开着, 说明, 参数) -> (说明, 参数)

    def depth_ok(self, depth: int) -> bool:
        cap = self.max_depth() if callable(self.max_depth) else self.max_depth
        return cap is None or depth <= cap

    @property
    def wire(self) -> str:
        return wire_name(self.base or self.name)

    @property
    def group(self) -> str:
        return group_of(self.base or self.name)

    def short(self) -> str:
        if self.summary:
            return self.summary
        d = (self.desc_fn() if self.desc_fn else self.description) or ""
        return re.split(r"(?<=[。.！!？?])\s*|\n", d.strip(), maxsplit=1)[0][:80]


class Refused(Exception):
    """Tool.prepare 判定这次调用不该出卡：result 是给模型的工具结果（{"error": ...}）。"""

    def __init__(self, result: dict):
        super().__init__(str(result.get("error") or result))
        self.result = result


@dataclass
class Action:
    """action 工具里的一个动作。没给的字段继承工具的（audiences、approval、max_depth…）。params 是这个动作用到的参数（合并进工具 schema）。"""
    handler: Handler
    params: dict = field(default_factory=dict)
    required: list[str] = field(default_factory=list)
    description: str = ""
    audiences: frozenset | None = None
    approval: str | None = None
    approval_fn: Callable[["App", dict], str] | None = None
    scope_fields: tuple[str, ...] | None = None
    max_depth: int | Callable[[], int] | None = None
    available: Callable[["App", ToolContext], bool] | None = None
    silent: bool | None = None
    ends_turn_with_text: bool | None = None
    terminal: bool | None = None
    location: str | None = None
    side_effect: bool | None = None
    desc_fn: Callable[[], str] | None = None
    params_fn: Callable[[], dict] | None = None  # 动作参数的热加载（例如 avatar.set_state 的 mood 枚举）
    resident: bool = False  # 组没加载时这个动作也常驻下发（chat.react：对齐 Muse 把 react_to_user_message 放在核心组）
    placement: Placement | None = None  # None 时继承工具组；未声明则由执行层决定
    prepare: Callable[["App", ToolContext, dict], Awaitable[dict]] | None = None  # 同 Tool.prepare
    hidden: bool = False  # 旧入口：照常能调，但不列进下发的动作表和说明（同一件事只教一种调法）；它的参数仍并进参数表，现在的入口收的是同一批
    read_only: bool | None = None  # 以下五项同 Tool 的同名字段；None = 继承工具的
    volatile_read: bool | None = None
    proactive_ask_first: bool | None = None
    no_consequence: bool | None = None
    timeout_s: float | None = None  # 这个动作自己的超时；None = 继承工具的
    effect: Effect | None = None  # 不写 = 继承工具（工具没写 = prepare）；声明 commit 的动作必须在 tools.CONSENT_GATED 里登记，注册期就断言
    effect_args: Callable[["App", dict], dict] | None = None  # 同 Tool.effect_args


async def _unbound(app, ctx, a):
    return {"error": "缺少 action"}  # action_tool 建好工具后换成带可选动作的 _no_action(t)


def action_tool(name: str, description: str, actions: dict[str, Action], *, resident: bool = False, summary: str = "",
                audiences: frozenset | None = None, approval: str, location: str = "core", max_depth=None,
                available=None, desc_fn: Callable[[], str] | None = None, common: dict | None = None,
                placement: Placement | None = None, read_only: bool | tuple[str, ...] = False, volatile: tuple[str, ...] = (),
                ask_first: tuple[str, ...] = (), no_consequence: bool | tuple[str, ...] = False,
                timeout_s: float | None = None) -> Tool:
    """建一个 action 工具。audiences 不给 = 各动作受众的并集；common：每个动作都认的参数；placement 是执行位置默认值。
    属性声明（没写 = 否，保守）：read_only / no_consequence 给 True 是整个工具，给动作名元组是这几个动作；
    volatile（只读且结果会自己变）、ask_first（主动消息那一轮先问）只能点名动作。点名的动作不存在直接报错，写错名字注册时就发现。"""
    aud = audiences or frozenset().union(*[(a.audiences or ALL) for a in actions.values()])
    t = Tool(name, description, {}, _unbound, location=location, approval=approval, audiences=aud, resident=resident, summary=summary,
             max_depth=max_depth, available=available, desc_fn=desc_fn, actions=dict(actions), placement=placement,
             timeout_s=timeout_s, read_only=read_only is True, no_consequence=no_consequence is True)
    for field_, names in (("read_only", () if read_only is True else read_only), ("volatile_read", volatile), ("proactive_ask_first", ask_first),
                          ("no_consequence", () if no_consequence is True else no_consequence)):
        for n in names or ():
            assert n in actions, f"{name}.{n}：声明 {field_} 的动作不存在"
            setattr(actions[n], field_, True)
    for n in volatile:
        assert t.read_only or actions[n].read_only, f"{name}.{n}：volatile 的动作必须同时是 read_only"
    t.parameters = action_schema(t, [n for n, a in actions.items() if not a.hidden], common or {}, [n for n, a in actions.items() if a.hidden])
    t._common = common or {}  # type: ignore[attr-defined]
    t.handler = _no_action(t)
    return t


def action_names(t: Tool) -> list[str]:
    """工具对外列出的动作名（不含旧入口 hidden）；缺 action、动作写错的报错都从这里取，不手写第二份。"""
    return [n for n, x in (t.actions or {}).items() if not x.hidden]


def _no_action(t: Tool):
    async def h(app, ctx, a):
        return {"error": f"{t.name} 缺少 action，可选：{', '.join(action_names(t))}。用 action 选一个再调一次"}

    return h


def _for(fn: Callable, audience: str | None):
    """desc_fn / params_fn 可以收一个 audience 参数：说明和取值只列这个受众用得了的（widget.result 的 shape）。"""
    return fn(audience) if fn.__code__.co_argcount else fn()


def action_schema(t: Tool, names: list[str], common: dict, old_hidden: list[str] | tuple = (), audience: str | None = None) -> dict:
    """names：列进 action 枚举的动作；old_hidden：旧入口（Action.hidden），不列名字，只把参数并进来。"""
    solo = len(t.actions or {}) == 1  # 只有一个动作的工具（tool_search.load、todo.write…）：get() 自动绑它，action 不必填（少一种漏填）
    props: dict = {"action": {"type": "string", "enum": names, **({} if solo else {"description": "必填：要做的动作"})}}
    for n in [*names, *old_hidden]:
        a = t.actions[n]
        schema = _for(a.params_fn, audience) if a.params_fn else {"properties": a.params}
        for k, v in (schema.get("properties") or {}).items():
            cur = props.setdefault(k, v)
            if cur is not v and isinstance(cur, dict) and isinstance(v, dict) and cur.get("enum") and v.get("enum") and cur.get("type") == v.get("type"):
                # 同名参数各动作取值不同（setup 的 op：engine 认 install…、entry 认 get…）：合并后的 schema 列全，免得模型照着前一个动作的枚举填不出后一个的值
                props[k] = {**cur, "enum": list(dict.fromkeys([*cur["enum"], *v["enum"]]))}
    for k, v in common.items():
        props.setdefault(k, v)
    return {"type": "object", "properties": props, **({} if solo else {"required": ["action"]})}


def action_desc(t: Tool, names: list[str], audience: str | None = None) -> str:
    head = (t.desc_fn() if t.desc_fn else t.description).strip()
    lines = []
    for n in names:
        a = t.actions[n]
        d = (_for(a.desc_fn, audience) if a.desc_fn else a.description).strip()
        req = [r for r in a.required]
        lines.append(f"- {n}：{d}" + (f"（必填 {', '.join(req)}）" if req else ""))
    return head + ("\naction：\n" + "\n".join(lines) if lines else "")


def bind(t: Tool, action: str) -> Tool:
    """把 action 工具绑定到一个动作：handler、审批、受众等取动作的，name 是显示名 工具.动作。"""
    a = t.actions[action]
    pick = lambda v, d: d if v is None else v  # noqa: E731
    return replace(t, name=f"{t.name}.{action}", base=t.name, action=action, handler=a.handler,
                   description=a.description or t.description, desc_fn=a.desc_fn, params_fn=a.params_fn,
                   audiences=a.audiences or t.audiences, approval=pick(a.approval, t.approval),
                   approval_fn=a.approval_fn or t.approval_fn, scope_fields=pick(a.scope_fields, t.scope_fields),
                   max_depth=pick(a.max_depth, t.max_depth), available=a.available or t.available,
                   silent=pick(a.silent, t.silent), ends_turn_with_text=pick(a.ends_turn_with_text, t.ends_turn_with_text),
                   terminal=pick(a.terminal, t.terminal), location=pick(a.location, t.location), placement=pick(a.placement, t.placement),
                   prepare=a.prepare or t.prepare, side_effect=pick(a.side_effect, t.side_effect),
                   timeout_s=pick(a.timeout_s, t.timeout_s), actions=None,
                   read_only=pick(a.read_only, t.read_only), volatile_read=pick(a.volatile_read, t.volatile_read),
                   proactive_ask_first=pick(a.proactive_ask_first, t.proactive_ask_first), no_consequence=pick(a.no_consequence, t.no_consequence),
                   effect=pick(a.effect, t.effect), effect_args=a.effect_args or t.effect_args)


_SIDE_KEYS = frozenset({"action", "step", "device_id", "node_id"})  # 不说明是哪个动作的参数（每个动作都可能带）：不当推断依据


def _props(a: "Action") -> dict:
    return ((a.params_fn() if a.params_fn else {"properties": a.params}).get("properties")) or {}


def _required(a: "Action") -> list[str]:
    return list(a.params_fn().get("required", []) if a.params_fn else a.required)


def infer_action(t: Tool, args: dict) -> str:
    """模型没写 action 时，从参数认出它要的动作；认不出（有歧义、没有任何依据）返回空串，仍由 handler 回「缺少 action，可选：…」。
    线上漏填的几乎都是这两种（近 14 天 file / exec / memory 约 250 次）：
    ① 动作名当成了参数名：file{read:{path}}、memory{search:"…"}、exec{run:"ls"}——恰好一个键是动作名、又不是任何动作的参数名，就是它；
    ② 只写了参数：exec{command}、file{path}、file{path,content}——所有给出的参数都在某一个动作里，而且这个动作的必填参数齐了，且只有这一个动作满足。
    写动作（file.write）靠 content 这类只有它认的参数才会被认出来，只有 path 一个参数时落在 read；有后果的动作照常走审批，推断不绕过任何闸。"""
    acts = {n: a for n, a in (t.actions or {}).items() if not a.hidden}
    if not acts or not isinstance(args, dict):
        return ""
    param_names = {k for a in (t.actions or {}).values() for k in _props(a)} | set(getattr(t, "_common", {}) or {})
    named = [k for k in args if k in acts and k not in param_names]
    if len(named) == 1:
        return named[0]
    own = [k for k in args if k not in _SIDE_KEYS and k not in (getattr(t, "_common", {}) or {})]
    if named or not own:
        return ""
    hits = [n for n, a in acts.items() if set(_required(a)) <= args.keys() and set(own) <= _props(a).keys()]
    return hits[0] if len(hits) == 1 else ""


def unwrap_action_key(t: Tool, action: str, args: dict) -> dict:
    """infer_action 认出的是「动作名当参数名」时，把它的值摊开：dict 并进参数（已有的键优先），字符串 / 列表交给这个动作唯一的必填参数。其余原样。"""
    if action not in args or action in {k for a in (t.actions or {}).values() for k in _props(a)}:
        return args
    out = {k: v for k, v in args.items() if k != action}
    v, a = args[action], t.actions[action]
    if isinstance(v, dict):
        for k, x in v.items():
            out.setdefault(k, x)
    elif v not in (None, "", [], {}) and len(_required(a)) == 1:
        k = _required(a)[0]
        want = (_props(a).get(k) or {}).get("type")
        out.setdefault(k, [v] if want == "array" and not isinstance(v, list) else v)
    return out


def wire_name(name: str) -> str:
    return name.replace(".", "__")


def group_of(name: str) -> str:
    """组 = 工具名（file）；旧写法取点前（workflows.run -> workflows）；MCP 按服务器分组（mcp.github.search -> mcp.github）。"""
    parts = name.split(".")
    if parts[0] == "mcp" and len(parts) > 2:
        return ".".join(parts[:2])
    return parts[0]


def canonical(name: str) -> str:
    """任意写法归一成小写点号形式：pam__read / Pam.Read / pamRead -> pam.read；file -> file"""
    s = name.strip().replace("__", ".")
    s = re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", s)
    parts = [re.sub(r"[^a-z0-9]+", "_", p.lower()).strip("_") for p in s.split(".")]
    return ".".join(p for p in parts if p)


# 旧名 -> (新工具名, 动作)：ToolRegistry.alias 登记时一并写进来。白名单、policy 名单（effective_approval）这类不持有注册表的纯函数
# 也要把旧名认成新名，否则写旧名的配置关不住、也收不紧（04 根因 A）。各 App 登记的别名相同，所以放一张进程级的表。
OLD_NAMES: dict[str, tuple[str, str]] = {}


def current_name(name: str) -> str:
    """旧名换成现名的显示名（browser.open -> web_fetch.open，message.send -> message.use.send）；不是旧名原样返回规范写法。"""
    c = canonical(name)
    if c not in OLD_NAMES:
        return c
    new, action = OLD_NAMES[c]
    return f"{new}.{action}" if action else new
