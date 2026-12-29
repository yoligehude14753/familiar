# LLM 任务配置层（docs/design/llm-kinds.md；UNIFY-SPEC §3）：每一种「会调模型的事」是一个 kind（名字「域.用途」，如 proactive.judge），
# 在 policies/llm_kinds.toml 里写它用哪个模型、什么参数、能用哪些工具、输出什么格式、失败怎么重试。换模型、调参数只改配置，不改调用点。
# 一句话：kind → KindCfg(model, params, allowed_tools, output, retry, call_retry)。本层只回答「这种事该怎么调」，不发请求；
#   谁在想、想几件、谁先想归任务管理器（jobs/），模型门（model_gate）管名额与退避，选哪个来源归 Config.model_for / model_sources，这三处原样不动。
# 现状等价：所有字段「空」都表示沿用调用点现在的做法——model 空 = 照旧按 role 走 cfg.model_for(role) 与来源顺序；params 的数是 None = 调用点自己的值；
#   allowed_tools 是 None = 不另加限制；retry.max 是 None = 调用点自己的形状重问次数。默认值就是现状，所以现在没有任何调用点接入时，什么行为都不变。
# 重试两组（retry.on 已取消，覆盖文件里写了也不识别）：retry = 形状重问（解析 / 校验失败后带着错误再问同一个模型，llm_json / 管线读：max / feedback / switch_model / backoff_s）；
#   call_retry = 整次调用重试（调用抛错后整个再来，kind_call.attempts 读：max 默认 0 / on / backoff_s；auth / quota / context / paid_fallback_needs_ok 无论怎么配都不重试）。
# 用法（接口已定，别改签名）：
#   cfg = kind_cfg(app, "proactive.judge")           # → KindCfg；永远不抛错：没登记的 kind 回退到「全空」并记一次日志
#   await llm.chat(msgs, role=cfg.role or "chat", **cfg.chat_kwargs())   # chat_kwargs：只带非空的 model / temperature / max_tokens；thinking = off 时另带 think_off=True
#   register("my.kind", {"role": "subagent", "params": {"temperature": 0.1}})   # 新增 kind 时登记默认值；同名同值再登记是空操作，同名不同值抛 KindConflict
#   list_kinds(app)                                  # rpc llm.kinds.list：全部 kind 的默认 / 生效值 / 被配置改过的字段 / 被调用次数，接入后拿它核对
# 热更新：配置走 design.policy("llm_kinds")（包内 policies/llm_kinds.toml 叠加 <data_dir>/design/policies/llm_kinds.toml，按键深合并，按 mtime 复查），
#   改文件下一次 kind_cfg 就是新值，不用重启。文件读坏（语法错）：沿用上一次读好的内容（刚启动就坏：覆盖按「无覆盖」、包内文件坏按登记默认值），list_kinds 的 file_error 报出；
#   单个字段值不合法只忽略那个字段，field_errors 逐条报出（状态码见 CODES），各记一次警告。llm.kinds.check 在保存前检查一段 toml。
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any, Mapping

from ..base import design
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.llm_kinds")
DOMAIN = "llm_kinds"  # policies/llm_kinds.toml
OUTPUT_MODES = ("free", "json", "schema")
UNKNOWN_CAP = 200  # 「被问到却没登记」最多记几个名字（防调用点乱拼名字撑大内存）
KIND_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")  # 域.用途（可再往下分一级）

# 配置读坏 / 宿主半装配的真实失败面，本层「永远不抛错」按这一份列全：
#   读文件 —— OSError（不存在 / 权限）、UnicodeError（编码坏）、ValueError（tomllib 语法错 = TOMLDecodeError，
#     另有字段校验的 ValueError / KindConflict）；
#   字段畸形 —— TypeError / KeyError / IndexError；宿主对象半装配 —— AttributeError；
#   运行期 —— RuntimeError（宿主实现自己炸）；另加 LookupError / ArithmeticError 兜住下标与换算。
# **刻意不写 `Exception`**：吞错棘轮只许减不许增。`UnknownKind` 是 KeyError 子类，所以在 handler 里排在它前面。
CFG_ERRORS = (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError, RuntimeError,
              UnicodeError, LookupError, ArithmeticError)


class KindConflict(ValueError):
    """同一个 kind 登记了两份不同的默认值。"""


@dataclass(frozen=True)
class Params:
    temperature: float | None = None  # None = 调用点自己的值（再没有就是模型默认）
    max_tokens: int | None = None
    # 这一次调用最多等多久；None = 调用点自己的超时。两条路都读它：kind_call.attempts 整次调用包超时（timed=True），chat_json 的 apply_params 带进请求（kind_call 的 timed=False 就是调用方已自己包过）
    timeout_s: float | None = None


@dataclass(frozen=True)
class Output:
    mode: str = "free"  # free 自由文本 / json 要 JSON 但不带 schema / schema 带 schema 的结构化输出
    schema_name: str = ""  # mode = schema 时调用点用它找自己的 schema（本层不存 schema 本身）；空 = 调用点逐步骤自己定


@dataclass(frozen=True)
class Retry:
    """形状重问：解析 / 校验失败后，带着错误再问同一个模型几次（pam.llm_json.parse_with_retry、管线读）。调用本身抛错不归它管，归 CallRetry。"""

    max: int | None = None  # 同一个模型带错误重问几次；None = 沿用调用点（管线步骤是「重问一次 + 换回退模型」），0 = 不重问
    backoff_s: float | None = None  # 每次重问前等多久，之后翻倍；None = 沿用调用点
    feedback: bool | None = None  # 重问时要不要把上一次的输出和错误带给模型让它改；None = 沿用调用点
    switch_model: bool | None = None  # 同一个模型修完还不行，要不要换回退模型从头再来一遍（只在 max ≥ 1 时有意义）；None = 沿用调用点


CAPABILITY_REQUIRES = ("json_schema", "vision", "tools")  # 模型能力 require 的合法取值
# 对话协议层能力（与 model_sources 来源能力检查的 id 对齐：supports_system / supports_consecutive_user）。
# 它们不是模型能力 require 的合法取值：kind_call._meets 只判真实能力项，写进 require 会静默选中任意模型。
PROVIDER_CAPABILITIES = ("system_roles", "consecutive_user")
REQUIRES = CAPABILITY_REQUIRES  # require 的合法取值
# OpenAI 兼容线上只允许这四种角色；永远不发 developer（DeepSeek / Qwen 旧模板会拒或忽略）。
WIRE_ROLES = ("system", "user", "assistant", "tool")


NEVER_CALL_RETRY = ("auth", "quota", "context", "paid_fallback_needs_ok")  # 整次调用重试永远不碰的错误类型：重试只会重复一次必败的请求
DEFAULT_CALL_RETRY_ON = ("timeout", "rate", "upstream", "network", "connect")  # call_retry.on 为空时的白名单


@dataclass(frozen=True)
class CallRetry:
    """整次调用重试：调用抛错（超时、限流、上游错…）后整个再来一次（pam.kind_call.attempts 读）。"""

    max: int = 0  # 失败后额外再来几次；默认 0 = 不重试
    on: tuple[str, ...] = ()  # 哪些错误类型才重试（pam.model_errors.KINDS）；空 = DEFAULT_CALL_RETRY_ON；NEVER_CALL_RETRY 里的写了也不重试
    backoff_s: float | None = None  # 第一次重试前等多久，之后翻倍；None = 不等


def bg_json_timeout_s(data_dir: Any = None) -> float:
    """后台 JSON 调用单次请求的时限：家是配置表 PAM_BG_JSON_TIMEOUT_S（<数据目录>/familiar.env），没写或写得不合格用默认。"""
    from ..conf import config_table, familiar_env

    raw = (familiar_env.explicit("PAM_BG_JSON_TIMEOUT_S", data_dir) or "").strip()
    if raw and not config_table.validate_value("PAM_BG_JSON_TIMEOUT_S", raw):
        return float(config_table.typed("PAM_BG_JSON_TIMEOUT_S", raw))
    return float(config_table.typed("PAM_BG_JSON_TIMEOUT_S", str(config_table.default("PAM_BG_JSON_TIMEOUT_S"))))


@dataclass(frozen=True)
class KindCfg:
    model: str = ""  # 空 = 沿用现状的默认选择（cfg.model_for(role) + 来源顺序）；非空 = 模型别名（同 llm.chat(model=...)，可以是 src:<id>）
    params: Params = field(default_factory=Params)
    allowed_tools: tuple[str, ...] | None = None  # None = 不另加限制（沿用调用点）；() = 一个工具都不给；其余 = 白名单（工具显示名，同 wf.model(tools=...)）
    output: Output = field(default_factory=Output)
    retry: Retry = field(default_factory=Retry)
    call_retry: CallRetry = field(default_factory=CallRetry)
    kind: str = ""  # 回填：这份配置是哪个 kind 的
    role: str = ""  # 回填：现状调用点传给 llm.chat 的 role（它决定默认模型、朋友算力能不能用、档位猜法）；空 = 没登记过
    fallback: tuple[str, ...] = ()  # 本类别的回退模型别名（管线「同一个模型修不好就换模型」读，pam.kind_call.switch_target）；空 = 按角色链
    require: tuple[str, ...] = ()  # 这类调用必须具备的能力（REQUIRES 里的值）：选模型和决定输出方式时由 pam.kind_call.plan 判断，调用点不再自己判断
    locked: bool = False  # 只读：只登记用于记账、不开放参数（覆盖文件里写了也不生效；share.forward）
    thinking: str = ""  # 「off」= 这一种事不要思考（不管设置里思考模式开没开；走 pam.thinking 里这家模型自己的关法）；空 = 照思考模式开关（现状）。chat_kwargs / json_kwargs 两条路都认它
    apply_params: bool = False  # true = chat_json 把 params 的 max_tokens / timeout_s（和 temperature）真的带进请求；false（默认）= 照旧不带。逐个 kind 显式打开，别整批开

    def chat_kwargs(self) -> dict[str, Any]:
        """llm.chat 的关键字参数：只带非空的 model / temperature / max_tokens（空的不传，调用点原来的值照旧）；
        thinking = off 时另带 think_off=True——与 json_kwargs 同一语义、同一字段名，llm.chat 走 thinking.off() 发这家模型自己的关闭字段。"""
        out: dict[str, Any] = {}
        if self.thinking == "off":
            out["think_off"] = True
        if self.model:
            out["model"] = self.model
        if self.params.temperature is not None:
            out["temperature"] = self.params.temperature
        if self.params.max_tokens is not None:
            out["max_tokens"] = self.params.max_tokens
        return out

    def json_kwargs(self, data_dir: Any = None) -> dict[str, Any]:
        """chat_json 的请求参数：thinking = off 带 think_off；apply_params 才带 temperature / max_tokens / timeout_s。两个开关都没开 = 空（请求和以前完全一样）。"""
        out: dict[str, Any] = {}
        if self.thinking == "off":
            out["think_off"] = True
        if self.apply_params:
            if self.params.temperature is not None:
                out["temperature"] = self.params.temperature
            if self.params.max_tokens is not None:  # 只有覆盖文件里自己写了才带；内置的后台 JSON kind 不设输出上限
                out["max_tokens"] = self.params.max_tokens
            out["timeout_s"] = self.params.timeout_s if self.params.timeout_s is not None else bg_json_timeout_s(data_dir)
        return out

    def to_dict(self) -> dict[str, Any]:
        """可序列化的样子（rpc / 日志 / 比对用）；形状与 toml 里一个 kind 的表一致。"""
        return {"model": self.model, "params": asdict(self.params),
                "allowed_tools": None if self.allowed_tools is None else list(self.allowed_tools),
                "output": asdict(self.output), "retry": self._retry_dict(),
                "call_retry": {"max": self.call_retry.max, "on": list(self.call_retry.on), "backoff_s": self.call_retry.backoff_s},
                "fallback": list(self.fallback), "require": list(self.require),
                **({"thinking": self.thinking} if self.thinking else {}), **({"apply_params": True} if self.apply_params else {})}

    def _retry_dict(self) -> dict[str, Any]:
        r = {"max": self.retry.max, "backoff_s": self.retry.backoff_s}
        for k in ("feedback", "switch_model"):  # 新字段没配置（None）时不出现，已有的比对 / 展示不受影响
            if getattr(self.retry, k) is not None:
                r[k] = getattr(self.retry, k)
        return r


EMPTY = KindCfg()
_lock = threading.RLock()
_defaults: dict[str, KindCfg] = {}  # kind → 登记的默认值（= 现状）
_notes: dict[str, str] = {}  # kind → 一句话用途
_version = 0  # 登记表变一次加一，缓存据此作废
_unknown: dict[str, list] = {}  # 被问到但没登记也没写进配置的 kind → [次数, 最近一次]
_warned: set[tuple] = set()
_cache: dict[str, Any] = {"pol": None, "version": -1, "cfgs": {}}


def _warn_once(key: tuple, msg: str, *args: Any) -> None:
    if key not in _warned:
        _warned.add(key)
        log.warning(msg, *args)


# ---------- 解析 ----------
_BAD = object()  # 「这个字段不合法，保留上一层的值」

# 校验报出的状态码（固定英文，不放给人读的句子；全集写在 proto/CONTRACT.md 的 llm.kinds.list）。file_error.code：unreadable / not_a_table；
# field_errors[].code：not_a_table（某个 [kinds.x] 或字段要写成表）/ unknown_kind / unknown_field / bad_type / out_of_range（带 min / max）/ bad_value / empty_list。
CODES = ("unreadable", "not_a_table", "unknown_kind", "unknown_field", "bad_type", "out_of_range", "bad_value", "empty_list")
FIELDS = ("model", "params", "allowed_tools", "output", "retry", "call_retry", "fallback", "require", "thinking", "apply_params")
SUB_FIELDS = {"params": ("temperature", "max_tokens", "timeout_s"), "output": ("mode", "schema_name"),
              "retry": ("max", "backoff_s", "feedback", "switch_model"), "call_retry": ("max", "on", "backoff_s")}
MIN_TIMEOUT_S, MIN_MAX_TOKENS = 1.0, 16  # 覆盖文件里的护栏下限（登记的默认值不受限）
# 经 agent.run_turn 调用的类别：ORIGIN_KIND 的取值 + 代码里显式带 llm_kind= 的回合类别。它们的 allowed_tools = [] 视为没设置（要禁工具用显式开关）
EXPLICIT_TURN_KINDS = ("chat.main", "chat.handoff", "chat.todo", "chat.subagent", "task.schedule", "goal.round", "hybrid.turn", "workflow.agent_step",
                       "workflow.done", "proactive.delivery", "proactive.exit_turn", "proactive.research", "idea.execute", "comm.reply")


class UnknownKind(KeyError):
    """没登记的类别名（只在测试环境抛，线上回退到全默认）。"""


def _jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, Mapping):
        return {str(k): _jsonable(x) for k, x in v.items()}
    return repr(v)


def _err(errs: list | None, kind: str, field_: str, value: Any, code: str, **extra: Any) -> None:
    if errs is not None:
        errs.append({"kind": kind, "field": field_, "value": _jsonable(value), "code": code, **extra})


def _num(v: Any, kind: str, field_: str, errs: list | None = None, *, integer: bool, low: float, high: float | None = None) -> Any:
    """合法的数返回它，不合法返回 _BAD（调用方保留原值）。bool 不算数。"""
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and (not integer or (isinstance(v, int) or float(v).is_integer()))
    if ok and v >= low and (high is None or v <= high) and v == v:
        return int(v) if integer else float(v)
    lim = {"min": low, **({"max": high} if high is not None else {})}
    _err(errs, kind, field_, v, "out_of_range" if ok and v == v else "bad_type", **(lim if ok and v == v else {}))
    _warn_once((kind, field_, repr(v)), "llm_kinds %s.%s 的值 %r 不合法，忽略这个字段（沿用上一层）", kind, field_, v)
    return _BAD


def _strs(v: Any, kind: str, field_: str, errs: list | None = None) -> tuple[str, ...] | object:
    if isinstance(v, (list, tuple)) and all(isinstance(x, str) and x.strip() for x in v):
        return tuple(dict.fromkeys(x.strip() for x in v))
    _err(errs, kind, field_, v, "bad_type")
    _warn_once((kind, field_, repr(v)), "llm_kinds %s.%s 要写成字符串列表，实际 %r，忽略这个字段", kind, field_, v)
    return _BAD


def _alias_ok(app: Any, name: str) -> bool:
    """模型别名能不能解析：某个来源（含用户的 src:<id>）服务它。没有 app / 没有任何来源时不检查。"""
    cfg = getattr(app, "cfg", None)
    provs = getattr(cfg, "providers", None)
    if not provs:
        return True
    try:
        return any(p.serves(name) for p in provs)
    except CFG_ERRORS:  # 来源实现自己炸了：当作「服务得到」，不挡模型调用
        return True


def canonical_name(name: str) -> str:
    return name.strip().replace("__", ".").lower()


def _tool_ok(app: Any, name: str) -> bool:
    """工具名（显示名 / 新名 / 旧名）存在不存在，不看开关。没有 app 或登记表还是空的不检查。"""
    reg = getattr(app, "tools", None)
    try:
        if reg is None or not reg.names():
            return True
        if reg.resolve(name)[0] is not None:
            return True
        return canonical_name(name).startswith("browser.")  # browser.agent 的工具是浏览器自己的一套（browser.observe …），不在 app.tools 里，这里不查
    except CFG_ERRORS:  # 登记表半装配 / 解析炸了：当作「有这个工具」，不挡模型调用
        return True


def _is_turn_kind(kind: str) -> bool:
    return kind in ORIGIN_KIND.values() or kind in EXPLICIT_TURN_KINDS


def _merge_cfg(kind: str, base: KindCfg, raw: Mapping[str, Any], errs: list | None = None, app: Any = None, guard: bool = False) -> KindCfg:
    """把一份（登记的 / 配置文件里的）原始表按字段叠到 base 上：没写的字段沿用 base，不合法的字段忽略并记警告。
    errs 非 None 时每个被丢弃的字段逐条记进去（{kind, field, value, code}）；app 非 None 时另查模型别名和工具名；guard = 覆盖文件的护栏下限（登记默认值不用）。"""
    if base.locked:
        return base
    model, tools, params, out, retry, call_retry = base.model, base.allowed_tools, base.params, base.output, base.retry, base.call_retry
    fallback, require = base.fallback, base.require
    think_mode, apply_params = base.thinking, base.apply_params
    if "thinking" in raw:
        if isinstance(raw["thinking"], str) and raw["thinking"].strip().lower() in ("", "off"):
            think_mode = raw["thinking"].strip().lower()
        else:
            _err(errs, kind, "thinking", raw["thinking"], "bad_value")
            _warn_once((kind, "thinking", repr(raw["thinking"])), "llm_kinds %s.thinking 只能写 \"off\"（或留空），实际 %r，忽略这个字段", kind, raw["thinking"])
    if "apply_params" in raw:
        if isinstance(raw["apply_params"], bool):
            apply_params = raw["apply_params"]
        else:
            _err(errs, kind, "apply_params", raw["apply_params"], "bad_type")
            _warn_once((kind, "apply_params", repr(raw["apply_params"])), "llm_kinds %s.apply_params 要写成 true / false，实际 %r，忽略这个字段", kind, raw["apply_params"])
    if errs is not None:
        for k in raw:
            if k not in FIELDS:
                _err(errs, kind, str(k), raw[k], "unknown_field")
        for k, subs in SUB_FIELDS.items():
            if isinstance(raw.get(k), Mapping):
                for s in raw[k]:
                    if s not in subs:
                        _err(errs, kind, f"{k}.{s}", raw[k][s], "unknown_field")
    if "fallback" in raw:
        f = _strs(raw["fallback"], kind, "fallback", errs)
        if f is not _BAD:
            for x in f:  # type: ignore[union-attr]
                if not _alias_ok(app, x):
                    _err(errs, kind, "fallback", x, "bad_value")
                    _warn_once((kind, "fallback", x), "llm_kinds %s.fallback 里的 %r 解析不了，丢掉这一项", kind, x)
            fallback = tuple(x for x in f if _alias_ok(app, x))  # type: ignore[union-attr]
    if "require" in raw:
        r_ = _strs(raw["require"], kind, "require", errs)
        if r_ is not _BAD:
            for x in r_:  # type: ignore[union-attr]
                if x not in REQUIRES:
                    _err(errs, kind, "require", x, "bad_value")
                    _warn_once((kind, "require", x), "llm_kinds %s.require 里的 %r 不是能力名（%s），丢掉这一项", kind, x, "/".join(REQUIRES))
            require = tuple(x for x in r_ if x in REQUIRES)  # type: ignore[union-attr]
    if "model" in raw:
        if not isinstance(raw["model"], str):
            _err(errs, kind, "model", raw["model"], "bad_type")
            _warn_once((kind, "model", repr(raw["model"])), "llm_kinds %s.model 要写成字符串，实际 %r，忽略", kind, raw["model"])
        elif raw["model"].strip() and not _alias_ok(app, raw["model"].strip()):
            _err(errs, kind, "model", raw["model"], "bad_value")
            _warn_once((kind, "model", raw["model"]), "llm_kinds %s.model %r 解析不了，忽略这个字段", kind, raw["model"])
        else:
            model = raw["model"].strip()
    if "allowed_tools" in raw:
        t = _strs(raw["allowed_tools"], kind, "allowed_tools", errs)
        if t is not _BAD:
            bad = [x for x in t if not _tool_ok(app, x)]  # type: ignore[union-attr]
            for x in bad:
                _err(errs, kind, "allowed_tools", x, "bad_value")
                _warn_once((kind, "allowed_tools", x), "llm_kinds %s.allowed_tools 里的 %r 不是已有的工具，忽略这个字段", kind, x)
            if not bad and guard and not t and _is_turn_kind(kind):
                _err(errs, kind, "allowed_tools", [], "empty_list")
                _warn_once((kind, "allowed_tools", "empty"), "llm_kinds %s 是回合类别，allowed_tools = [] 视为没设置", kind)
            elif not bad:
                tools = t  # type: ignore[assignment]
    p = raw.get("params")
    if isinstance(p, Mapping):
        vals = {"temperature": params.temperature, "max_tokens": params.max_tokens, "timeout_s": params.timeout_s}
        for k, spec in (("temperature", dict(integer=False, low=0.0, high=2.0)),
                        ("max_tokens", dict(integer=True, low=MIN_MAX_TOKENS if guard else 1)),
                        ("timeout_s", dict(integer=False, low=MIN_TIMEOUT_S if guard else 0.001))):
            if k in p:
                v = _num(p[k], kind, f"params.{k}", errs, **spec)
                if v is not _BAD:
                    vals[k] = v
        params = Params(**vals)
    elif p is not None:
        _err(errs, kind, "params", p, "not_a_table")
        _warn_once((kind, "params", "type"), "llm_kinds %s.params 要写成表，忽略", kind)
    o = raw.get("output")
    if isinstance(o, Mapping):
        mode, schema = out.mode, out.schema_name
        if "mode" in o:
            if o["mode"] in OUTPUT_MODES:
                mode = o["mode"]
            else:
                _err(errs, kind, "output.mode", o["mode"], "bad_value")
                _warn_once((kind, "output.mode", repr(o["mode"])), "llm_kinds %s.output.mode 要写 %s 之一，实际 %r，忽略", kind, "/".join(OUTPUT_MODES), o["mode"])
        if "schema_name" in o:
            if isinstance(o["schema_name"], str):
                schema = o["schema_name"].strip()
            else:
                _err(errs, kind, "output.schema_name", o["schema_name"], "bad_type")
                _warn_once((kind, "output.schema_name", repr(o["schema_name"])), "llm_kinds %s.output.schema_name 要写成字符串，忽略", kind)
        out = Output(mode, schema)
    elif o is not None:
        _err(errs, kind, "output", o, "not_a_table")
        _warn_once((kind, "output", "type"), "llm_kinds %s.output 要写成表，忽略", kind)
    r = raw.get("retry")
    if isinstance(r, Mapping):
        rmax, back, fb, sw = retry.max, retry.backoff_s, retry.feedback, retry.switch_model
        if "max" in r:
            v = _num(r["max"], kind, "retry.max", errs, integer=True, low=0, high=10)
            if v is not _BAD:
                rmax = v
        if "backoff_s" in r:
            v = _num(r["backoff_s"], kind, "retry.backoff_s", errs, integer=False, low=0.0, high=3600)
            if v is not _BAD:
                back = v
        flags = {"feedback": fb, "switch_model": sw}
        for key in flags:
            if key in r:
                if isinstance(r[key], bool):
                    flags[key] = r[key]
                else:
                    _err(errs, kind, f"retry.{key}", r[key], "bad_type")
                    _warn_once((kind, f"retry.{key}", repr(r[key])), "llm_kinds %s.retry.%s 要写成 true / false，实际 %r，忽略这个字段", kind, key, r[key])
        fb, sw = flags["feedback"], flags["switch_model"]
        retry = Retry(rmax, back, fb, sw)
    elif r is not None:
        _err(errs, kind, "retry", r, "not_a_table")
        _warn_once((kind, "retry", "type"), "llm_kinds %s.retry 要写成表，忽略", kind)
    c = raw.get("call_retry")
    if isinstance(c, Mapping):
        cmax, con, cback = call_retry.max, call_retry.on, call_retry.backoff_s
        if "max" in c:
            v = _num(c["max"], kind, "call_retry.max", errs, integer=True, low=0, high=10)
            if v is not _BAD:
                cmax = v
        if "backoff_s" in c:
            v = _num(c["backoff_s"], kind, "call_retry.backoff_s", errs, integer=False, low=0.0, high=3600)
            if v is not _BAD:
                cback = v
        if "on" in c:
            v = _strs(c["on"], kind, "call_retry.on", errs)
            if v is not _BAD:
                from .model_errors import KINDS

                good = tuple(x for x in v if x in KINDS)  # type: ignore[union-attr]
                for x in v:  # type: ignore[union-attr]
                    if x not in KINDS:
                        _err(errs, kind, "call_retry.on", x, "bad_value")
                        _warn_once((kind, "call_retry.on", x), "llm_kinds %s.call_retry.on 里的 %r 不是已知错误类型，丢掉这一项", kind, x)
                con = good
        call_retry = CallRetry(cmax, con, cback)
    elif c is not None:
        _err(errs, kind, "call_retry", c, "not_a_table")
        _warn_once((kind, "call_retry", "type"), "llm_kinds %s.call_retry 要写成表，忽略", kind)
    return KindCfg(model, params, tools, out, retry, call_retry, kind, base.role, fallback=fallback, require=require, locked=base.locked,
                   thinking=think_mode, apply_params=apply_params)


def _check_kind(kind: Any) -> str:
    if not isinstance(kind, str) or not KIND_RE.match(kind):
        raise ValueError(f"kind 名要写成「域.用途」（小写字母 / 数字 / 下划线，用点分开）：{kind!r}")
    return kind


# ---------- 登记 ----------
def register(kind: str, defaults: Mapping[str, Any] | KindCfg | None = None) -> KindCfg:
    """登记一个 kind 的默认值（= 现状行为）。defaults 是和 toml 里一个 kind 同形状的表，另外可带 role（现状传给 llm.chat 的 role）和 note（一句话用途）。
    同名再登记：值相同是空操作（调用点和内置表都登记过也没事），值不同抛 KindConflict——默认值只能有一份。返回登记后的 KindCfg。"""
    global _version
    kind = _check_kind(kind)
    role, note = "", ""
    if isinstance(defaults, KindCfg):
        cfg = KindCfg(defaults.model, defaults.params, defaults.allowed_tools, defaults.output, defaults.retry, defaults.call_retry, kind, defaults.role,
                      fallback=defaults.fallback, require=defaults.require, locked=defaults.locked, thinking=defaults.thinking, apply_params=defaults.apply_params)
        role = defaults.role
    else:
        raw = dict(defaults or {})
        role, note, locked = str(raw.pop("role", "") or ""), str(raw.pop("note", "") or ""), bool(raw.pop("locked", False))
        cfg = _merge_cfg(kind, KindCfg(kind=kind, role=role), raw)
        if locked:
            cfg = replace(cfg, locked=True)
    with _lock:
        old = _defaults.get(kind)
        if old is not None:
            if old != cfg:
                raise KindConflict(f"kind {kind} 已登记过不同的默认值：已有 {old.to_dict()}（role={old.role!r}），新给 {cfg.to_dict()}（role={cfg.role!r}）")
            if note and not _notes.get(kind):
                _notes[kind] = note
            return old
        _defaults[kind] = cfg
        _notes[kind] = note
        _version += 1
    return cfg


def registered() -> list[str]:
    with _lock:
        return sorted(_defaults)


# ---------- 读取 ----------
_last_good: dict[str, Any] = {"pol": None, "raw": {}}  # 上一次读好的（包内 + 覆盖）配置：覆盖文件读坏时继续用它
_pkg_err_at: dict[str, int] = {}  # 包内文件读坏的首次发现时间（毫秒）
_RELPATH = f"policies/{DOMAIN}.toml"


def _kinds_table(data: Any, errs: list | None = None) -> tuple[dict[str, Any], str | None]:
    """合好的配置里的 [kinds] → ({kind: 原始表}, 整段读不了的状态码)。某个 [kinds.x] 不是表只丢它（记进 errs）。"""
    kinds = data.get("kinds") if isinstance(data, dict) else None
    if kinds is None:
        return {}, None
    if not isinstance(kinds, dict):
        _warn_once(("file", "kinds"), "llm_kinds 的 [kinds] 要写成表，整段忽略")
        return {}, "not_a_table"
    out = {}
    for k, v in kinds.items():
        if isinstance(v, dict):
            out[str(k)] = v
        else:
            _err(errs, str(k), "", v, "not_a_table")
            _warn_once(("file", "kind", str(k)), "llm_kinds 的 [kinds.%r] 要写成表，忽略", k)
    return out, None


def _file() -> tuple[Any, dict[str, Any], dict[str, Any] | None]:
    """(Policy, {kind: 原始表}, file_error)。整份读不了（包内文件或覆盖文件语法错、[kinds] 不是表）时：沿用上一次读好的内容；
    进程刚启动就读不了：覆盖文件坏按「无覆盖」，包内文件坏按「什么都没有」（全用登记的默认值）。file_error = {file, code, at(毫秒)} 或 None，文件修好后下一次读取自动清空。"""
    err: dict[str, Any] | None = None
    pol = None
    try:
        pol = design.policy(DOMAIN)
    except CFG_ERRORS as e:  # 配置读不了（读文件 / 语法错 / 字段畸形）不能拖垮任何一次模型调用
        _warn_once(("file", repr(e)), "llm_kinds 配置读不了，沿用上一次读好的（没有就用登记的默认值）：%s", e)
        f = str(design.PROMPTS_DIR / _RELPATH)
        err = {"file": f, "code": "unreadable", "at": _pkg_err_at.setdefault(f + repr(e), int(time.time() * 1000))}
    else:
        pe = design.policy_error(DOMAIN)
        if pe:
            err = {"file": pe["file"], "code": "unreadable", "at": pe["at"]}
    raw: dict[str, Any] = {}
    if pol is not None:
        raw, bad = _kinds_table(pol.data)
        if bad and err is None:
            err = {"file": (pol.sources or [""])[-1], "code": bad, "at": int(time.time() * 1000)}
    with _lock:
        if err is None:
            _last_good["pol"], _last_good["raw"] = pol, raw
        elif _last_good["pol"] is not None:
            return _last_good["pol"], _last_good["raw"], err
    return pol, ({} if err and err["code"] == "not_a_table" else raw), err


def _resolve(kind: str, base: KindCfg, raw: Mapping[str, Any] | None, errs: list | None = None, app: Any = None) -> KindCfg:
    return _merge_cfg(kind, base, raw, errs, app, guard=True) if raw else base
def _drop_disabled(app: Any, cfg: KindCfg) -> KindCfg:
    """kind 点名的 model / fallback 里属于被用户关掉的来源的，这次不算（缓存里的原样不动：来源重新打开后自然恢复）。"""
    conf = getattr(app, "cfg", None)
    off = getattr(conf, "is_disabled", None)
    if off is None:
        return cfg
    bad_model = bool(cfg.model) and off(cfg.model) is True
    bad_fb = [m for m in cfg.fallback if off(m) is True]
    if not bad_model and not bad_fb:
        return cfg
    log.info("%s 点名的来源已关闭，这次不用：%s", cfg.kind, ", ".join([cfg.model] * bad_model + bad_fb))
    from dataclasses import replace
    return replace(cfg, model="" if bad_model else cfg.model, fallback=tuple(m for m in cfg.fallback if m not in bad_fb))


def kind_cfg(app: "App | None", kind: str) -> KindCfg:
    """这种事该怎么调：登记的默认值（= 现状）按字段叠上 llm_kinds.toml 里写的。永远不抛错。
    没登记、配置里也没有的 kind：回退到「全空」（= 现状行为）并记一次警告；只在配置里有、没登记的：用配置里写的，也记一次警告。
    app 现在没用到（配置是进程级的，按 mtime 热加载）；留着是为了以后按 app 覆盖时调用点不用改。"""
    kind = kind if isinstance(kind, str) else str(kind)
    try:
        pol, raw_map, _err = _file()
        with _lock:
            c = _cache
            if c["pol"] is not pol or c["version"] != _version:
                c["pol"], c["version"], c["cfgs"] = pol, _version, {}
            hit = c["cfgs"].get(kind)
            base = _defaults.get(kind)
            if base is None and (kind in _unknown or len(_unknown) < UNKNOWN_CAP):  # 没登记的每问一次记一次（接入核对用），警告只记一次；名字乱传也只记前 UNKNOWN_CAP 个
                u = _unknown.setdefault(kind, [0, 0.0])
                u[0] += 1
                u[1] = time.time()
            if hit is not None:
                return _drop_disabled(app, hit)
            if base is None and kind not in raw_map and _strict():
                raise UnknownKind(f"kind {kind!r} 没登记（测试环境不回退默认；线上会回退到全默认）")
            if base is None:
                _warn_once(("unknown", kind), "llm_kinds：kind %r 没登记%s，%s", kind, "（配置里有）" if kind in raw_map else "", "用配置里写的" if kind in raw_map else "回退到默认（全部沿用调用点现状）")
                base = KindCfg(kind=kind)
            cfg = _resolve(kind, base, raw_map.get(kind), None, app)
            c["cfgs"][kind] = cfg
            return _drop_disabled(app, cfg)
    except UnknownKind:
        raise  # 测试环境的显式约定，原样上抛（KeyError 子类，所以排在 CFG_ERRORS 前面）
    except CFG_ERRORS as e:  # 任何内部错误（配置坏 / 字段畸形 / 宿主半装配）都回退到默认，不挡模型调用
        _warn_once(("internal", kind, repr(e)), "llm_kinds 取 %r 出错，回退到默认：%s", kind, e)
        with _lock:
            return _defaults.get(kind) or KindCfg(kind=kind)


strict_unknown_kinds = False  # 显式开关（B24 E-13，替代原来读 PYTEST_CURRENT_TEST）：True 时调用没登记的类别名抛 UnknownKind；默认 False = 线上回退到全默认。测试在 tests/conftest.py 里打开


def _strict() -> bool:
    return strict_unknown_kinds


def _diff(a: dict, b: dict, prefix: str = "") -> list[str]:
    out: list[str] = []
    for k in b:
        if isinstance(b[k], dict) and isinstance(a.get(k), dict):
            out += _diff(a[k], b[k], f"{prefix}{k}.")
        elif a.get(k) != b[k]:
            out.append(prefix + k)
    return out


def _rows(raw_map: Mapping[str, Any], app: Any, errs: list) -> tuple[list[dict[str, Any]], list[str]]:
    """全部登记 kind 的 {defaults, effective, overridden…} 行 + 配置里写了却没登记的名字；被丢弃的字段逐条记进 errs。list_kinds 和 check 共用这一份。"""
    with _lock:
        names = sorted(_defaults)
        defaults = {k: (_defaults[k], _notes.get(k, "")) for k in names}
    rows = []
    for k in names:
        base, note = defaults[k]
        eff = _resolve(k, base, raw_map.get(k), errs, app)
        d, e = base.to_dict(), eff.to_dict()
        rows.append({"kind": k, "role": base.role, "note": note, "locked": base.locked, "defaults": d, "effective": e, "overridden": _diff(d, e),
                     "in_file": k in raw_map})
    extra = sorted(k for k in raw_map if k not in defaults)
    for k in extra:
        _err(errs, k, "", None, "unknown_kind")
        _resolve(k, KindCfg(kind=k), raw_map[k], errs, app)
    return rows, extra


def list_kinds(app: "App | None" = None) -> dict[str, Any]:
    """rpc llm.kinds.list（内部，owner 可调）：全部 kind 的登记默认、生效值、被配置改过的字段，另列「被问到却没登记」和「配置里写了却没登记」的名字。
    file_error = {file, code, at} 或 null（整份读不了，期间沿用上一次读好的）；field_errors = 被丢弃的字段逐条 [{kind, field, value, code}]。时间一律 epoch 毫秒。近 7 天用量（usage_7d）不在这里：由 llm.kinds.list（本文件的 routes）从 usage 表补。"""
    pol, raw_map, err = _file()
    errs: list[dict[str, Any]] = []
    if pol is not None and err is None:
        _kinds_table(pol.data, errs)  # 某个 [kinds.x] 不是表：丢它并报出
    rows, extra = _rows(raw_map, app, errs)
    with _lock:
        unknown = {k: list(v) for k, v in _unknown.items()}
    return {"kinds": rows, "unregistered_in_file": extra,
            "unknown_asked": [{"kind": k, "count": v[0], "last_ms": int(v[1] * 1000)} for k, v in sorted(unknown.items())],
            "sources": list(pol.sources) if pol is not None else [], "file_error": err, "field_errors": errs}


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def check_text(text: str, app: "App | None" = None) -> dict[str, Any]:
    """rpc llm.kinds.check（内部，owner 可调）：给一段 toml 文本，返回它写进覆盖文件后会生效的结果（kinds 同 list_kinds）和逐条错误；不落盘、不影响现在生效的配置。
    走的是和实际加载同一套校验（_rows / _merge_cfg）。整段 toml 读不了：file_error = {file: "(text)", code: "unreadable", at}，kinds 按「无覆盖」给。"""
    import tomllib

    now = int(time.time() * 1000)
    errs: list[dict[str, Any]] = []
    err: dict[str, Any] | None = None
    try:
        base = tomllib.loads((design.PROMPTS_DIR / _RELPATH).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        base = {}
    data = base
    try:
        over = tomllib.loads(text if isinstance(text, str) else "")
    except tomllib.TOMLDecodeError:
        over = None
        err = {"file": "(text)", "code": "unreadable", "at": now}
    if over is not None:
        data = _deep_merge(base, over)
    raw_map, bad = _kinds_table(data, errs)
    if bad and err is None:
        err = {"file": "(text)", "code": bad, "at": now}
    rows, extra = _rows(raw_map, app, errs)
    return {"kinds": rows, "unregistered_in_file": extra, "file_error": err, "field_errors": errs}


def _check_routes(app: Any) -> list[Any]:
    """rpc 方法 llm.kinds.check（内部，owner 的设备可调；权限同 llm.kinds.list）：{text} 一段类别配置 toml → 它写进覆盖文件后会生效的结果（kinds 同 llm.kinds.list）
    和逐条错误（file_error / field_errors）。不落盘、不影响现在生效的配置。错误：invalid_params（text 不是字符串）。"""
    from ..base.rpc_base import Route, RpcError

    async def llm_kinds_check(p: dict, conn: Any) -> dict:
        text = p.get("text")
        if not isinstance(text, str):
            raise RpcError("invalid_params", "text 要写成字符串")
        r = check_text(text, app)
        return {"kinds": r["kinds"], "unregistered_in_file": r["unregistered_in_file"], "file_error": r["file_error"], "field_errors": r["field_errors"]}

    return [Route("llm.kinds.check", llm_kinds_check, owner="U25-entry-shell", audience="internal", kind="read")]


# ---------- 现状登记（只登记名字和现状默认；调用点接入由别的任务按 kind_cfg 来取）----------
# role = 现状调用点传给 llm.chat / wf.model 的 role；默认值只写代码里本来就有的常量（option_agent 8 秒 / 300 字等），其余 None / 空 = 沿用调用点。
def _j(schema: str = "") -> dict:
    return {"mode": "schema", "schema_name": schema}


_NO_TOOLS: list[str] = []
BUILTIN: dict[str, dict[str, Any]] = {
    # —— chat：用户当面的话与它派生的回合 ——
    "chat.main": {"role": "chat", "note": "用户当面一轮（打字 / 语音 / 排队消息 / 重启续跑 / 点卡片按钮 / 旁聊 / 动态讨论 / 灵感里的当面一轮），agent.run_turn 的主循环；没带类别的回合按来源落到这里或 ORIGIN_KIND 里写的类别"},
    "chat.handoff": {"role": "chat", "note": "交回回合：手机 / 浏览器 / 子任务 / 工作流派出去的事做完，把结果交回主聊天的一轮（agent.py 交回，缓冲回合）"},
    "chat.todo": {"role": "chat", "note": "清单续跑：他说的事还没做完，接着做的一轮（agent.py 清单续跑，缓冲回合）"},
    "chat.vet": {"role": "subagent", "params": {"temperature": 0, "max_tokens": 1800, "timeout_s": 25}, "allowed_tools": _NO_TOOLS, "output": {"mode": "json", "schema_name": "vet"}, "require": ["json_schema"], "retry": {"max": 0},
                 "note": "回复核对：回复里对「做了什么 / 成没成 / 交付了什么」的说法和事实表一致吗（vet.py check；问不到就照常发，不重试）"},
    "chat.subagent": {"role": "subagent", "note": "子任务 / 工作流里 agent 的回合（subagents.py）"},
    "chat.compaction": {"role": "compaction", "params": {"timeout_s": 120}, "thinking": "off", "note": "会话太长时压成摘要（agent.py 压缩）"},
    # —— proactive：主动判断、核实、写提议、生成卡片、出卡后的收口 ——
    "proactive.judge": {"role": "proactive_writer", "output": _j("JUDGE"), "note": "触发（事实）进来后判断要不要打扰他，一次一条（proactive_triggers.py 判断）"},
    "proactive.research": {"role": "tasks", "note": "动手前的只读核实：后台 worker 会话里查（手机 / 搜索，proactive_work.py _check）", "output": {"mode": "free"}},
    "proactive.work_research": {"role": "subagent", "note": "主动产出工作单的研究步骤：researcher 子 agent 查资料、收材料（proactive_work.py _research，经 subagents.run_step；role 是 subagent）"},
    "proactive.offer": {"role": "proactive_writer", "output": _j("offer"), "note": "核实完后写给他看的提议文字与「好 / 不」按钮文字（proactive_work offer 步骤）"},
    "proactive.card_gen": {"role": "proactive_writer", "output": _j("MAKE"), "note": "生成要给他看的内容 / 卡片（proactive_work.py _make）"},
    "proactive.act": {"role": "tasks", "note": "他点了「好，去办」之前系统自己做的那份工作（proactive_work.py _act，worker 会话，一小时上限在 proactive_work.toml）"},
    "proactive.exit": {"role": "proactive_judge", "output": _j("side_card"), "note": "出卡之后的收口判断：他说的话指的是哪张卡（proactive_exits side_card）"},
    "proactive.exit_turn": {"role": "chat", "note": "他点了「好，去办」后排的那一轮：主模型按卡上的事去办（proactive_exits.py _claim 认领后的回合）"},
    "proactive.delivery": {"role": "chat", "note": "主动投递回合：主 agent 用自己的口吻把要说的话写进主聊天，或判断没什么可说（proactive_deliver.py，缓冲回合）"},
    # —— option：选项 ——
    "option.supply": {"role": "subagent", "params": {"temperature": 0.1, "max_tokens": 300, "timeout_s": 20}, "allowed_tools": _NO_TOOLS,
                      "output": {"mode": "json", "schema_name": "option_supply"}, "require": ["json_schema"],
                      "note": "回复没带选项时单独补一次：按回复原文出选项（option_agent.py propose；失败就不出选项，不重试）"},
    "approval.options": {"role": "subagent", "params": {"temperature": 0.1, "max_tokens": 1200, "timeout_s": 12}, "allowed_tools": _NO_TOOLS,
                         "output": {"mode": "json", "schema_name": "approval_options"}, "require": ["json_schema"],
                         "note": "审批卡选项文字：选项有哪几个由代码定，文字走和普通选项卡同一个出选项入口（option_agent.py ask_model / label_approval；失败或超时就不下发 label，不重试）"},
    # —— phone：手机操作器 ——
    "phone.operator": {"role": "subagent", "note": "手机端规划循环经 Familiar 调模型（llm_proxy llm.proxy；操作器回复不合规时退回重问也算，phone_knowledge.py _reask）。max_tokens 由手机那端按任务给，默认不覆盖"},
    "phone.vision": {"role": "subagent", "params": {"temperature": 0.1, "max_tokens": 2048}, "note": "截图模式：看着整屏决定下一步动作（phone_vision.py；模型是能看图的来源，由 phone_vision.status 选，model 留空保持这个选法）"},
    "phone.vision_look": {"role": "subagent", "params": {"temperature": 0.1, "max_tokens": 1500}, "note": "「这张图里有什么」：描述一张图 / 一屏（phone_vision.py、vision_route.py）"},
    "phone.pay_facts": {"role": "subagent", "params": {"temperature": 0.1, "max_tokens": 900, "timeout_s": 30}, "allowed_tools": _NO_TOOLS, "output": {"mode": "json", "schema_name": "pay_facts"},
                        "note": "读这一屏的页面类型 / 金额 / 商家（phone_pay 读页）；付款授权只比数字不比文字，事实由这一步提取"},
    "phone.tap_effect": {"role": "subagent", "params": {"temperature": 0, "max_tokens": 512, "timeout_s": 12}, "allowed_tools": _NO_TOOLS, "output": {"mode": "json"},
                         "note": "操作器报 outbound 的点按，Familiar 再核一次点下去到底会发生什么（phone_risk.harmless_tap）；只有判成纯选择才免卡，判不出 / 调不通一律出卡"},
    "phone.verify": {"role": "subagent", "output": {"mode": "json", "schema_name": "verify"}, "allowed_tools": _NO_TOOLS, "note": "手机任务做完后拿最后一屏核实结果（phone_knowledge 核实）"},
    "phone.app_notes": {"role": "subagent", "params": {"max_tokens": 1200}, "note": "把这次手机任务学到的 App 用法起草成笔记（app_knowledge 起草）"},
    "browser.agent": {"role": "subagent", "note": "浏览器任务里模型一步一调（browser/agent.py）"},
    "browser.wrapup": {"role": "subagent", "note": "浏览器步数用完后的收尾：只让它把已经看到的结果用 browser.report 交回（browser/agent.py）；工具固定只有 browser.report，不受 allowed_tools 影响"},
    # —— memory：记忆整理 ——
    "memory.digest": {"role": "memory_writer", "output": _j(), "note": "整理记忆：从聊天 / 导入材料里提取、冷启动提取、任务做完摘要（memory.py extract / extract_import、coldstart、task_done 的写手步骤）"},
    "memory.consolidate": {"role": "memory_writer", "output": _j(), "note": "归并记忆：对账（reconcile）和复核没过后的修复（repair），memory.py 的写手步骤；复核步骤算 memory.judge"},
    "memory.portrait": {"role": "memory_writer", "output": _j(), "note": "记忆画像：把常用记忆写成一段画像（memory_portrait.py）"},
    "memory.about_you": {"role": "memory_writer", "output": _j(), "note": "关于你：每天按记忆和近期对话写一小段自述（about_you.py）"},
    "memory.embed": {"role": "memory_writer", "note": "记忆去重用的向量（memory.py _embed，直连 /embeddings 但过模型门）；model 空 = 用 policies/memory.toml 的 dedup.embed_model，那边也没配就不调、退回字符相似度"},
    "memory.judge": {"role": "memory_judge", "output": _j(), "note": "记忆核对与复核（verify_claims / review / preservation_review / memory_review，judge 步骤）"},
    "memory.flush": {"role": "flush", "output": _j(), "note": "压缩前把还没记下的写进记忆（memory.py flush 步骤）"},
    "memory.forget_judge": {"role": "memory_judge", "params": {"temperature": 0.1, "max_tokens": 800}, "output": {"mode": "json", "schema_name": "forget"}, "allowed_tools": _NO_TOOLS,
                            "note": "删消息时判断连带忘掉哪些记忆和人物（cascade.py judge_forget）"},
    # —— ingest：摄入 ——
    "ingest.summarize": {"role": "memory_writer", "output": _j("ROWS"), "note": "导入 / 摄入数据的摘要（ingest/summarize.py）"},
    "ingest.image": {"role": "memory_writer", "output": _j("SCHEMA"), "note": "读图（ingest/images.py；不许走朋友分享的来源，no_share 由调用点保证）"},
    # —— 管线类内容生成 ——
    "feed.write": {"role": "feed_writer", "output": _j(), "note": "动态：口味总结、计划、写一期、单条、打标、策展、导语、读反应（feed.py / feed_gen.py / feed_stream.py 写手步骤）"},
    "feed.judge": {"role": "feed_judge", "output": _j(), "note": "动态：审稿（feed / feed_gen 的 judge 步骤）"},
    "ideas.write": {"role": "ideas_writer", "output": _j(), "note": "点子：计划、起草、修（ideas.py 写手步骤）"},
    "ideas.judge": {"role": "ideas_judge", "output": _j(), "note": "点子：核对与复核（ideas.py judge 步骤）"},
    "relationships.write": {"role": "relationships_writer", "output": _j(), "note": "人物关系页（relationships.py 写手步骤）"},
    "relationships.judge": {"role": "relationships_judge", "output": _j(), "note": "人物关系页的核对与排序（relationships.py judge / ranker 步骤）"},
    "alignment.write": {"role": "alignment_writer", "output": _j(), "note": "夜间复盘与安静时刻小结（alignment.py / quiet_moment.py 写手步骤）"},
    "alignment.judge": {"role": "alignment_judge", "output": _j(), "note": "夜间复盘核对（alignment.py judge 步骤）"},
    "studying.write": {"role": "studying_writer", "output": _j(), "note": "夜间学习：选题、研究、写简报、找线索（studying.py 写手步骤）"},
    "studying.judge": {"role": "studying_judge", "output": _j(), "note": "夜间学习核对（studying.py judge 步骤）"},
    "skills.write": {"role": "skills_writer", "output": _j(), "note": "Skill 审计与修订提议（skill_audit.py 写手步骤）"},
    "skills.judge": {"role": "skills_judge", "output": _j(), "note": "Skill 审计核对（skill_audit.py judge 步骤）"},
    "diary.write": {"role": "diary_writer", "params": {"temperature": 0.7}, "note": "每日日记正文（diary.py）"},
    "goal.bookkeeping": {"role": "goals", "output": _j(), "note": "目标记账：提议、评估、脉搏（goals_bookkeeping.py）"},
    "goal.title": {"role": "tasks", "output": _j("goal_title"), "require": ["json_schema"], "note": "目标页「一句话建目标」给目标起标题（goals.py make_title；起不出来回落到原话截断）"},
    "goal.round": {"role": "tasks", "note": "目标 loop 的一圈（loops.py run_turn，没人在场的 worker 会话）"},
    "goal.history": {"role": "tasks", "output": {"mode": "json"}, "thinking": "off", "apply_params": True,
                     "note": "历史回读推出目标（history_loop，chat_json）：不思考（模型关得了的话）、不限输出长度，单次请求时限读配置表 PAM_BG_JSON_TIMEOUT_S"},
    "goal.last_step": {"role": "tasks", "output": {"mode": "json"}, "note": "收进来的目标停在最后一步：判断替他做还是不要（last_step，chat_json）"},
    "goal.grouping": {"role": "tasks", "output": {"mode": "json"}, "thinking": "off", "apply_params": True,
                      "note": "目标页按项目分组（work_graph，chat_json）：不思考（模型关得了的话）、不限输出长度，单次请求时限读配置表 PAM_BG_JSON_TIMEOUT_S"},
    "idea.execute": {"role": "chat", "note": "点「就这么办」后执行点子的回合（ideas.py do → user_input.run，来源 idea 经 ORIGIN_KIND 落到这里）"},
    "task.schedule": {"role": "tasks", "note": "定时任务一次运行 / 事件钩子触发的回合（tasks.py、hooks.py run_turn）"},
    "comm.reply": {"role": "chat", "note": "会话之间互发消息后，对方会话的那一轮（comm.py pump，来源 comm 经 ORIGIN_KIND 落到这里；按来源落的类别不改调用点传的 role，目标是子任务会话时 role 仍是 subagent）"},
    "hybrid.turn": {"role": "chat", "note": "桌面混合执行：桌面中断恢复 / 桌面交回的一轮（hybrid/__init__.py，隐藏输入）"},
    "workflow.done": {"role": "chat", "note": "工作流做完，把结果交回主聊天的一轮（workflows/__init__.py 做完通知，缓冲回合）"},
    "workflow.agent_step": {"role": "subagent", "note": "工作流里 agent 步骤：子任务的回合（workflows/__init__.py run_step → subagents.run_step）"},
    "workflow.structure": {"role": "subagent", "output": _j(), "note": "工作流 agent 步骤交回的文字，按 schema 整理成结构化结果（workflows/__init__.py _structured）"},
    # —— annual_report：年终总结三段生成（宿主内经 kind_call 各调各的；独立模式落到 annual_report/llm.py）——
    "annual_report.semantics": {"role": "subagent", "params": {"temperature": 0.2, "max_tokens": 2048, "timeout_s": 45}, "thinking": "off", "apply_params": True,
                                "note": "年终总结的语义抽取：给他的项目命名、找最忙的一天、挑出凌晨那一句（annual_report/semantics.py，chat_json）"},
    "annual_report.themes": {"role": "subagent", "params": {"temperature": 0.4, "max_tokens": 2048, "timeout_s": 45}, "thinking": "off", "apply_params": True,
                             "note": "年终总结的年度主题与高频 prompt：这一年反复在问什么、反复在做什么（annual_report/themes.py，chat_json）"},
    "annual_report.angles": {"role": "subagent", "params": {"temperature": 0.7, "max_tokens": 2048, "timeout_s": 45}, "thinking": "off", "apply_params": True,
                             "note": "年终总结第 5 屏：皮肤、专属称号与三条洞察（annual_report/angles.py；skin 只控视觉、不上屏）"},
    # —— 设置里的模型自检（被测的模型由调用方指定，model 不适用；过模型门）——
    "source.test": {"role": "test", "params": {"max_tokens": 400}, "note": "设置 › 模型「测试」的普通回复 / 工具调用 / json_schema / 看图四项真实请求（model_sources.py test；被测来源由调用方指定，model 不起作用；timeout_s 非空时代替测试的总超时）"},
    "source.probe": {"role": "chat", "params": {"max_tokens": 400}, "note": "模型来源探活：真实短问答，答案里要有 42（llm.py probe；被测模型由调用方指定）"},
    "share.forward": {"role": "share", "locked": True, "note": "替朋友转发的一次模型调用（compute_share/forward.py）：只登记用于记账，参数全由朋友的请求带来，不开放配置"},
    "engine.probe": {"role": "test", "note": "引擎自检里直连引擎的流式请求（engine_probe.py 的 tool call 后超时取消探测；被测引擎由调用方指定，model 不起作用；params.timeout_s 非空时代替这条流的超时，请求本身的输出长度是测试设计、不开放）"},
}


for _spec in BUILTIN.values():  # 带 schema 的结构化输出都要求 json_schema 能力：有就用 schema，没有改提示词方式（pam.kind_call.plan）
    if _spec.get("output", {}).get("mode") == "schema":
        _spec.setdefault("require", ["json_schema"])


# 没带 llm_kind 的回合按来源（origin）落到哪个类别（agent.run_turn 用）。origins.TIER 里的每个来源、再加 subagent / workflow，都在这里有一行；取不到用 chat.main。
ORIGIN_KIND: dict[str, str] = {
    "chat": "chat.main", "feed": "chat.main", "user": "chat.main", "upload": "chat.main", "artifact": "chat.main", "inspiration": "chat.main",
    "card_confirm": "chat.main",
    "handoff": "chat.handoff", "todo": "chat.todo", "workflow_done": "workflow.done", "idea": "idea.execute",
    "schedule": "task.schedule", "hook": "task.schedule",
    "workflow": "chat.subagent", "subagent": "chat.subagent",
    "comm": "comm.reply",
    "proactive": "proactive.delivery", "proactive_work": "proactive.act",
}
DEFAULT_ORIGIN_KIND = "chat.main"


def kind_for_origin(origin: str | None) -> str:
    """来源 → 默认类别；取不到（没见过的来源、空）用 chat.main。"""
    return ORIGIN_KIND.get(origin or "", DEFAULT_ORIGIN_KIND)


def _register_builtin() -> None:
    for kind, spec in BUILTIN.items():
        register(kind, spec)


_register_builtin()


def routes(app) -> "list[Route]":
    """rpc 方法 llm.kinds.list（近 7 天用量从 usage 表补）、llm.kinds.check（{text} 一段类别配置 toml → 它写进覆盖文件后会生效的结果和逐条错误；不落盘、不影响现在生效的配置。错误：invalid_params）。均内部、owner 的设备可调。"""
    from ..base.rpc_base import Route

    async def llm_kinds_list(p: dict, conn) -> dict:
        """内部、只读：每种 LLM 任务（kind，「域.用途」）的登记默认、当前生效配置、被配置文件改过的字段，加 usage_7d {calls, failed, cut}（近 7 天，从 usage 表算，重启不清零）。"""
        from ..store import ledger

        out = list_kinds(app)
        used = ledger.kind_usage(app.db, time.time() - 7 * 86400)
        for r in out["kinds"]:
            r["usage_7d"] = used.get(r["kind"]) or {"calls": 0, "failed": 0, "cut": 0}
        return out

    return [
        *_check_routes(app),
        Route("llm.kinds.list", llm_kinds_list, owner="U25-entry-shell", kind="read", audience="internal"),  # 内部（owner 的设备可调）：全部 LLM 任务 kind 的默认 / 生效配置与被取次数，给接入的人核对（pam.llm_kinds）
    ]
