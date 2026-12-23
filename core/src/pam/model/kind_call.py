# 按 kind 配置调一次模型（docs/design/llm-kinds.md §6）：调用点取 cfg = kind_cfg(app, "域.用途")，把 cfg 交给这里，不再自己写死 temperature / max_tokens / 超时 / 业务重试。
# 一句话：cfg.role 当 role（现状的 role 回填在 cfg 里，配置改不了）；cfg.model / params.temperature / params.max_tokens 非空才传（空 = 调用点原样）；
#   params.timeout_s 非空才包超时（超时抛 LLMError(kind=timeout)，和传输层的超时同一种错）；call_retry.max 额外重试几次（默认 0 = 不重试；形状重问的 retry 不归这里管）。
# 不管的事：名额与退避归模型门（llm.chat 里已过门），选哪个来源归 Config.model_for；传输层的 429 / 5xx 重试在 llm.chat 里，这里不重复。
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from ..store import ledger
from . import model_config
from ..jobs import run_clock
from .llm import LLMError, LLMResult
from .llm_kinds import DEFAULT_CALL_RETRY_ON, NEVER_CALL_RETRY, KindCfg

if TYPE_CHECKING:
    from ..app import App
    from .llm import LLMClient

log = logging.getLogger("pam.kind_call")


def timeout_error(cfg: KindCfg) -> LLMError:
    return LLMError(f"{cfg.kind or '模型调用'} 实际执行超过 {cfg.params.timeout_s:g} 秒没有回应", None, "timeout")


async def with_timeout(cfg: KindCfg, coro: Any) -> Any:
    """params.timeout_s 非空时限制实际执行时间（排队、等人停表）；空 = 不包（调用点自己的超时 / 传输层的总超时照旧）。"""
    t = cfg.params.timeout_s
    if t is None:
        return await coro
    try:
        return await run_clock.run_child(lambda: coro, t)
    except run_clock.Overdue as e:
        raise timeout_error(cfg) from e


def retryable(cfg: KindCfg, e: BaseException) -> bool:
    """整次调用能不能重试：auth / quota / context / paid_fallback_needs_ok 永远不重试；其余看错误类型（LLMError.kind，pam.model_errors.KINDS）在不在
    call_retry.on 里（空 = 默认白名单 timeout / rate / upstream / network / connect）。取不到类型的错不重试。"""
    kind = getattr(e, "kind", None)
    if getattr(e, "blocked", False):
        return False
    if not isinstance(e, Exception) or not kind or kind in NEVER_CALL_RETRY:
        return False
    allowed = cfg.call_retry.on or DEFAULT_CALL_RETRY_ON
    unavailable = getattr(e, "unavailable_sources", None)
    if unavailable:
        # 来源记录本身不等于「没有可重试路径」：只有全部都是未尝试且明确不可重试的阻塞项才停；
        # 真正尝试过的可重试错误照常允许整次重试（已输出正文不重放等限制由 can_retry 管）。
        retryable_kinds = set(allowed) - set(NEVER_CALL_RETRY)
        if not any(u.get("attempted") for u in unavailable) and not any(u.get("kind") in retryable_kinds for u in unavailable):
            return False
    return kind in allowed


async def attempts(cfg: KindCfg, call: Any, *, timed: bool = True, can_retry: Any = None) -> Any:
    """call() 每次返回一个新协程。成功就返回；失败且还有重试次数（call_retry.max）、错误类型可重试（见 retryable）：等 call_retry.backoff_s（之后翻倍）再来。
    timed=False：调用方已经自己把 params.timeout_s 包在每个请求上，这里不再整体包一层。
    can_retry：失败后再问一次之前先问它（返回 False = 不重试直接抛）——流式回合已经往外吐了字就不能重放。"""
    with ledger.scope(kind=cfg.kind or None):  # 这一段里的模型调用记账时带上类别（usage.kind 由 ledger 读 CTX）
        return await _attempts(cfg, call, timed, can_retry)


async def _attempts(cfg: KindCfg, call: Any, timed: bool, can_retry: Any) -> Any:
    extra = cfg.call_retry.max or 0
    delay = cfg.call_retry.backoff_s or 0.0
    for i in range(extra + 1):
        try:
            return await (with_timeout(cfg, call()) if timed else call())
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if i >= extra or not retryable(cfg, e) or (can_retry is not None and not can_retry()):
                raise
            log.info("%s 第 %d 次没成（%s），重试", cfg.kind, i + 1, type(e).__name__)
            if delay:
                await asyncio.sleep(delay * (2 ** i))
    raise AssertionError("unreachable")


async def chat(llm: "LLMClient", cfg: KindCfg, messages: list[dict], *, role: str, role_override: str | None = None, **kw: Any) -> LLMResult:  # default-ok: None = 不覆盖角色，按 cfg.role → 调用点 role 取最终有效角色；空值在调用前显式拒绝
    """llm.chat 的按 kind 版：role = cfg.role（空则用调用点传的 role，即现状）；model / temperature / max_tokens 来自 cfg（空的不传）；
    kw 是调用点自己的其余参数（fallback / tools / response_format …），同名时以 cfg 为准——只有 model 例外：调用点显式指定的模型（调用点自己按能力 / 用户选择挑的）
    比 kind 配置的 model 优先（docs/design/llm-kinds.md §2 的优先级：显式指定 ＞ kind_cfg.model ＞ role 默认）。
    最终有效角色为空 / 全空白直接抛 ValueError（不把空 role 送进 llm.chat，避免落到不明角色档位或改变共享 / 权限判定）。"""
    effective_role = role_override or cfg.role or role
    if not isinstance(effective_role, str) or not effective_role.strip():
        raise ValueError("kind_call.chat 最终有效角色不能为空（role / cfg.role / role_override 均未给出有效角色）")
    args = {**kw, **cfg.chat_kwargs()}
    if kw.get("model"):
        args["model"] = kw["model"]
    return await attempts(cfg, lambda: llm.chat(messages, role=effective_role, **args))


# ---------- 能力：选哪个模型、带不带 schema（KindCfg.require / KindCfg.fallback） ----------
@dataclass(frozen=True)
class Plan:
    """plan() 的结果。model：显式传给 llm.chat 的模型，None = 不传（沿用角色默认选择，不把朋友分享的来源钉掉）；
    response_format：要带的 schema 方式（json_schema 实际生效时才有，没给 schema 时恒为 None）；json_mode：本次是 schema 方式（True）还是提示词方式（False）。"""

    model: str | None
    response_format: dict | None
    json_mode: bool
    input_max: int | None = None  # 只有 plan(with_input_max=True) 时才算：选中模型一次摘要 / 整理类调用的输入上限（context_budget.budget_for(...).input_max）


def _tested(app: "App", model: str, check_id: str) -> bool | None:
    """设置 › 模型「测试」存下的当前有效能力（capability_checks）：过了 True，明确失败 False，未执行 / 旧数据没结果 None。"""
    from ..conf.config import SRC_PREFIX
    from .model_sources import capability_checks_of

    if not model.startswith(SRC_PREFIX):
        return None
    try:
        items = json.loads(app.db.kv_get("models.sources") or "{}").get("items") or []
    except (ValueError, TypeError, AttributeError):
        return None
    it = next((x for x in items if x.get("id") == model[len(SRC_PREFIX):]), None)
    if it is None:
        return None
    ck = next((c for c in capability_checks_of(it) if c.get("id") == check_id), None)
    if ck is None:
        return None
    state = ck.get("state") or ("pass" if ck.get("ok") else "fail")
    if state == "pass":
        return True
    if state in ("skipped", "unknown", "na"):
        return None
    return False


async def _meets(app: "App", model: str, need: str) -> bool:
    if need == "json_schema":
        from .thinking import pref_key

        # 来源不执行 json_schema 但用户手动开了「照用」（schema_degrade）：算满足，由工具 / 提示词方式交结果（pipeline finish_step、下面的 ask_json）
        conf = app.cfg
        return model_config.structured_mode(conf, model) == "json_schema" or getattr(conf, "schema_degrade_pref", {}).get(pref_key(model)) is True
    if need == "tools":
        return _tested(app, model, "tools") is not False  # 没测过按支持
    if need == "vision":
        from .model_sources import images_of

        imgs = images_of(app)
        return imgs is None or await imgs.sees(model) is not False  # 不知道照常送图（同聊天带图的口径）；sees 在上层（vision_route）里已含来源自报的判断
    return True


def _candidates(app: "App", kcfg: KindCfg, role: str, model: str | None) -> list[str]:
    pin = model or kcfg.model
    chain = model_config.chain_for(app, kcfg.role or role)
    return [pin, *[m for m in chain if m != pin]] if pin else chain


async def plan(app: "App", kcfg: KindCfg, *, role: str, model: str | None = None, schema: dict | None = None, with_input_max: bool = False) -> Plan:
    """这一次调用用哪个模型、怎么要结构化输出。候选 = 显式 model（没有就 kcfg.model）排第一 + 角色链；按 kcfg.require 逐项判断，
    选中第一个全部满足的（显式 / 固定的模型对 json_schema 豁免：保留它、用提示词方式）；都不满足时用第一个候选并记一条日志（不抛）：json_schema 不满足 = 改提示词方式，vision 不满足 = 照用（由调用点现有的兜底处理图）。
    schema 给了且 require 含 json_schema 且选中的模型 structured_mode == json_schema 时，response_format 才有值。
    with_input_max：顺带给出选中模型的输入上限（放不下要分段的调用点用，如会话压缩摘要）。"""
    role = kcfg.role or role
    cands = _candidates(app, kcfg, role, model)
    conf = app.cfg
    default = model_config.model_for(app, role)
    pick: str | None = None
    pin = model or kcfg.model
    for m in cands:
        # 显式指定 / 配置里固定的模型是用户或调用点的选择：json_schema 不满足时保留它、改用提示词方式（不跳走）；vision / tools 不满足才跳
        if all([await _meets(app, m, n) for n in kcfg.require if not (m == pin and n == "json_schema")]):
            pick = m
            break
    if pick is None:
        pick = cands[0] if cands else default
        if kcfg.require:
            log.info("%s：候选里没有同时具备 %s 的模型，用 %s 并按现有降级方式走", kcfg.kind or role, "/".join(kcfg.require), pick)
    use_schema = "json_schema" in kcfg.require and model_config.structured_mode(conf, pick) == "json_schema"
    explicit = pick if (model or kcfg.model or pick != default) else None
    input_max = None
    if with_input_max:
        from .context_budget import budget_for

        llm = getattr(app, "llm", None)
        learned_lookup = getattr(llm, "learned_ctx", None)
        learned = learned_lookup(pick) if callable(learned_lookup) else None
        input_max = budget_for(conf, pick, learned).input_max
    return Plan(explicit, schema if (use_schema and schema is not None) else None, use_schema, input_max)


def _raw_schema(schema: dict | None) -> dict | None:
    """response_format 形状的 {"type":"json_schema","json_schema":{"schema":..}} 取出里面真正的 schema；本来就是裸 schema 原样返回。"""
    if isinstance(schema, dict) and schema.get("type") == "json_schema":
        return ((schema.get("json_schema") or {}).get("schema")) or None
    return schema


def with_shape(messages: list[dict], schema: dict) -> list[dict]:
    """不带 json_schema 时把要的 JSON 结构写进最后一条用户消息（不改入参）：只输出一个这样的 JSON 对象。"""
    import json as _json

    from . import llm_json

    raw = _raw_schema(schema)
    if not raw:
        return messages
    hint = "只输出一个 JSON 对象，不要任何别的文字，结构如下（... 处填真实内容，不要照抄示例）：\n" + _json.dumps(llm_json.shape_of(raw), ensure_ascii=False)[:1500]
    out = [dict(m) for m in messages]
    for m in reversed(out):
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            m["content"] = (m["content"] + "\n\n" + hint).strip()
            return out
    return [*out, {"role": "user", "content": hint}]


async def ask_json(app: "App", kcfg: KindCfg, messages: list[dict], *, role: str, schema: dict, model: str | None = None,
                   on_result: Callable[[LLMResult], None] | None = None, **kw: Any) -> dict | None:
    """要一个 JSON 对象的轻量调用（出选项、审批卡文字、回复核对、目标标题…）的统一入口：plan 选模型 → 来源执行 json_schema 就带 schema，
    不执行（被 schema_degrade 放行 / 被钉住）就把结构写进提示词（with_shape）→ 取 JSON、按 schema 校验 → 不合格带错误重问、再换回退模型（switch_target，通常是本机来源）。
    只有降级这一路默认重问 1 次 + 换回退模型；schema 路径保持原样（默认不重问），kcfg.retry 写了的字段两路都认。调用抛错照常往外抛（调用点各自处理）。
    on_result：每次模型回复先交给它看（如检查 finish_reason）；它抛错就照常往外抛、不再重问。
    返回解析出的 dict；取不到 None（调用点自己的 clean / parse 仍是最后一道门）。"""
    from . import llm_json

    pl = await plan(app, kcfg, role=role, model=model, schema=schema)
    degraded = pl.response_format is None
    base = llm_json.Policy(max=1, switch_model=True) if degraded else llm_json.Policy(max=0)
    raw = _raw_schema(schema)
    conf = app.cfg
    primary = pl.model or model_config.model_for(app, kcfg.role or role)

    async def call(t: "llm_json.Try") -> LLMResult:
        mdl = primary
        rf = pl.response_format
        if t.switch:
            mdl = switch_target(app, kcfg, kcfg.role or role, primary) or primary
            rf = schema if model_config.structured_mode(conf, mdl) == "json_schema" else None
        args = dict(kw)
        if mdl != model_config.model_for(app, kcfg.role or role) or pl.model:
            args["model"] = mdl
        if rf is not None:
            args["response_format"] = rf
        msgs = messages if rf is not None else with_shape(messages, schema)
        result = await chat(app.llm, kcfg, [*msgs, *t.fix], role=role, **args)
        if on_result is not None:
            on_result(result)
        return result

    out = await llm_json.parse_with_retry(call, raw, kcfg.retry, default=base,
                                          parse=lambda r: llm_json.extract(r.text or "", want="object"))
    return out.data if isinstance(out.data, dict) else None


def switch_target(app: "App", kcfg: KindCfg | None, role: str, primary: str) -> str | None:
    """管线「同一个模型修不好就换模型」换到哪个：kcfg.fallback 里第一个有可用来源的；没配或都没来源 = 角色链上主模型之后第一个有可用来源的
    （链之后是角色回退 + 全局回退的原始顺序，允许等于主模型：同一个模型换温度从头再来）；都没有 None（只做同模型重问，记日志）。
    「有可用来源」同 llm.py 的口径：cfg.providers_for(model) 非空。"""
    conf = app.cfg
    if kcfg is not None:
        for m in kcfg.fallback:
            if conf.providers_for(m) and not conf.is_disabled(m):
                return m
    chain = model_config.chain_of(conf, role)
    after = chain[chain.index(primary) + 1:] if primary in chain else chain
    for m in [*after, *conf.role_fallback.get(role, []), *conf.fallback]:
        if conf.providers_for(m) and not conf.is_disabled(m):
            return m
    log.info("%s：没有带可用来源的回退模型，同一个模型重问后不换模型", (kcfg.kind if kcfg is not None else "") or role)
    return None
