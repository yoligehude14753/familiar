# 检视的**模型轴**（D-04 / WP-05 ④）：规则轴跑完之后的那一次模型请求，以及它失败时怎么如实降级。
#
# 为什么单独一个文件：``review/model_resolver`` 只回答「这次该用哪个模型」，``review/cloud_gate`` 只回答
# 「能不能发出去」，真正**发请求**的那一步以前没人接（``review/rpc.py`` 里 ``wired = provider.runner is not None``
# 恒为假：配置里的 Provider 只有描述、没有 runner），于是「配置了检视模型」被静默降级成 rules_only——
# 端上以为模型看过了，其实一次调用都没发生（D-04 实测：夹具模型 /hits 恒为 0）。
#
# 三条硬规矩：
#   ① **用既有模型客户端发**（``app.llm.chat``，走与主会话同一条来源 / 门禁 / 重试 / 记账的栈），不新造 HTTP 栈；
#   ② **点名模型、不换来源**（``fallback=False``）：解析出来的就是这次要用的那个模型，失败就如实报失败，
#      不许悄悄换到另一条（可能是云端）的出口——云端门禁在 Provider 之前就把关，换路等于绕过它；
#   ③ **降级必须显式**：没有模型 / 调用失败 / 超时 → 结论里写 ``degraded=true`` + 原因词
#      （``no_model`` / ``provider_error:<code>`` / ``timeout``，另加 ``bad_output``：模型答了但取不到结构化结论），
#      报告页看得见「本次只有规则轴」。静默降级是缺陷，不是容错。
#   ④ **空结论不算「看过了」**（L4 beta.29-2）：模型跑完、token 花掉、返回的却是空 ``findings`` 数组时，
#      结果是 ``degraded=true`` + ``reason=empty_model_findings``。空的 findings 在提示词口径下是合法的
#      「没有意见」，但用户没法把它跟「模型敷衍/没真看」区分开——所以它必须作为**这一轮没有可执行结论**
#      显式写进结论，不能让 `ran=true + findings=0 + degraded=false` 冒充一次有效检视。不编造结论，
#      只把「模型这轮没给东西」这件事说出来。
#
# 用法（review/rpc.py 的 reviews.start）::
#
#     outcome = await model_axis.run(app, provider=provider, resolved=resolved, payload={...}, timeout_s=timeout)
#     build_review(..., model_findings=outcome.findings, axes={"rules": {...}, "model": outcome.axis()},
#                  degraded=outcome.degraded, degraded_reason=outcome.reason)
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Mapping

from .. import prompts
from ..group_core.schemas.review import _findings as validate_findings
from ..model import llm_json
from ..model.llm import LLMError

if TYPE_CHECKING:
    from ..app import App
    from ..model.providers import ProviderSpec
    from .model_resolver import ResolvedModel

log = logging.getLogger("pam.review.model_axis")

ROLE = "tasks"
"""这次调用算哪一档（``pam.model.llm`` 的角色名）：检视是用户在报告页上等着结果的动作，
按「用户交办」算——不落进后台来源过滤（付费来源的后台开关 / 朋友分享的后台白名单），也不用 ``reviewer``
这种没登记的模型角色去猜档位。模型本身仍由 ``model_resolver`` 的解析结果点名，跟角色无关。"""

PROMPT = "steps/review_model_axis"

NO_MODEL = "no_model"
TIMEOUT = "timeout"
PROVIDER_ERROR = "provider_error"
BAD_OUTPUT = "bad_output"
EMPTY_FINDINGS = "empty_model_findings"
"""模型真答了、结构化结论也取到了，但 ``findings`` 是空数组：这一轮没有可执行结论（详情见 ``run``）。"""
RULES_ONLY_PROFILE = "rules_only_profile"
"""检视档自己写了 ``rules_only=true``：用户点名只要规则轴，不算降级（``degraded=False``），但原因照记。"""

DEFAULT_TIMEOUT_S = 120.0
"""没给超时预算时的上限（检视档的 timeout_s 缺省也是 120）。"""
MAX_TIMEOUT_S = 600.0
"""硬上限：超时预算再大也不许把一次检视挂在这里一小时。"""

TOKENS_MAX = 10**9


class BadOutput(ValueError):
    """模型答了，但正文里取不到 ``{"findings": [...]}`` 这种结构化结论（不是网络 / 服务端错误）。"""


@dataclass(frozen=True, slots=True)
class Outcome:
    """模型轴这一次的结果（``review.json`` 的 ``axes.model`` 就是 ``axis()``，报告页读它）。

    ``model_id`` / ``provider`` **必填**：这次点名的是哪个模型、走的是哪条 Provider，一律由构造点显式说清
    （没有出口的那种情况写空串），不许留默认值——默认值会让「这次到底调了谁」变成猜的。
    """

    model_id: str
    provider: str
    ran: bool = False
    degraded: bool = True
    reason: str = NO_MODEL
    detail: str = ""
    findings: tuple[dict[str, Any], ...] = ()
    tokens: int = 0
    wall_ms: int = 0

    def axis(self) -> dict[str, Any]:
        """``review.json::axes.model``：跑了没有、降级没有、为什么、几条结论、花了多少。"""
        return {"ran": bool(self.ran), "degraded": bool(self.degraded), "reason": str(self.reason),
                "detail": str(self.detail), "findings": len(self.findings),
                "model_id": str(self.model_id), "provider": str(self.provider),
                "tokens": int(self.tokens), "wall_ms": int(self.wall_ms)}


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def findings_of(out: Any) -> list[dict[str, Any]]:
    """只有明确返回空数组才表示没有问题。缺字段、空壳或无引用的结论按坏输出降级。"""
    rows = out.get("findings") if isinstance(out, Mapping) else out
    if not isinstance(rows, (list, tuple)):
        raise BadOutput("findings 必须是数组")
    # 提示词不要求模型分配编号。先用临时编号复用报告的校验，合并去重后再统一编号。
    numbered = [{**row, "id": f"M{i}"} if isinstance(row, Mapping) else row
                for i, row in enumerate(rows, 1)]
    try:
        return validate_findings(numbered)
    except ValueError as exc:
        raise BadOutput("findings 中的问题或引用格式无效") from exc


def _tokens_of(out: Any, res: Any) -> int:
    """这一趟的 token 数：Provider 自己报了就用它，否则读 LLMResult.usage（prompt + completion）。"""
    for source in (out if isinstance(out, Mapping) else {}, getattr(res, "usage", None) or {}):
        if not isinstance(source, Mapping):
            continue
        for key in ("tokens", "total_tokens"):
            value = source.get(key)
            if type(value) is int and value >= 0:
                return min(value, TOKENS_MAX)
        total = sum(value for key in ("prompt_tokens", "completion_tokens")
                    if type(value := source.get(key)) is int and value > 0)
        if total:
            return min(total, TOKENS_MAX)
    return 0


def messages(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """喂给模型的这一对消息：系统侧是登记过的提示（``review.model_axis``），用户侧是已过 nonce 边界的证据正文。

    证据不进系统提示：``evidence_packager`` 把工作区正文装进 ``<<<…>>>`` 一次性边界并转义过伪造标记，
    它属于「资料」，只能出现在 user 消息里（D-09 / WP-04 的同一条口径）。
    """
    deliverables = [str(p) for p in payload.get("deliverables") or ()]
    system = prompts.render(PROMPT, iteration=_text(payload.get("iteration")),
                            profile=_text(payload.get("profile")) or "default_reviewer",
                            deliverables="\n".join(f"- {path}" for path in deliverables) or "（这一版没有登记交付物）")
    evidence = _text(payload.get("evidence"))
    sessions = [str(s) for s in payload.get("sessions") or ()]
    parts = []
    if sessions:
        parts.append("会话：" + "、".join(sessions))
    parts.append(evidence or "（这一版没有可入包的正文：交付物文件与会话记录都是空的）")
    return [{"role": "system", "content": system},
            {"role": "user", "content": "\n\n".join(parts)}]


def llm_runner(app: "App", provider: "ProviderSpec"):
    """用这个 App 的模型客户端现接一条 runner：``payload`` 进来，``{"findings": [...], "tokens": n}`` 出去。"""

    async def runner(payload: Mapping[str, Any]) -> dict[str, Any]:
        chat = getattr(getattr(app, "llm", None), "chat", None)
        if not callable(chat):  # 没有客户端（纯描述环境 / 测试替身）：如实说没接上，不假装调过
            raise NotWired(provider.id)
        model = _text(payload.get("model"))
        started = time.perf_counter()
        timeout = payload.get("timeout_s")
        res = await chat(messages(payload), role=ROLE, model=model or None, fallback=False,
                         timeout_s=timeout if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) else None)
        passed = time.perf_counter() - started
        parsed = llm_json.extract(getattr(res, "text", "") or "", want="object")
        # 在 run() 统一校验，坏输出也要记录实际用量，原文不写入报告。
        return {"findings": parsed.get("findings") if isinstance(parsed, Mapping) else None,
                "tokens": _tokens_of(None, res),
                "wall_ms": int(passed * 1000)}

    return runner


class NotWired(LookupError):
    """这条 Provider 没有可用的调用入口（没有模型客户端）：当作「没有可用模型」，不静默假装调过。"""


def wire(app: "App", provider: "ProviderSpec | None") -> "ProviderSpec | None":
    """给只有描述的 Provider 现接一条 runner（幂等：装配期已经接过 runner 的原样返回）。

    接线放在这里而不是 ``model.registry.bootstrap``：这条 runner 的口径（检视提示 + 结构化结论）属于检视域，
    模型包不该反向 import 检视包；ProviderSpec 的 ``runner=None = 没接线`` 这条语义也保持不变。
    """
    if provider is None:
        return None
    if getattr(provider, "runner", None) is not None:
        return provider
    return replace(provider, runner=llm_runner(app, provider))


def _error_code(err: BaseException) -> str:
    """失败原因里的那一段：优先 HTTP 状态（500 / 401），其次模型客户端的错误类型（timeout / rate …）。"""
    status = getattr(err, "status", None)
    if isinstance(status, int) and not isinstance(status, bool) and status > 0:
        return str(status)
    kind = getattr(err, "kind", None)
    if isinstance(kind, str) and kind.strip():
        return kind.strip()
    return type(err).__name__


def _budget(timeout_s: Any) -> float:
    """超时预算：接受 int / float（挡掉 bool），钳在 1 秒到 MAX_TIMEOUT_S 之间；没给就用缺省。"""
    if isinstance(timeout_s, (int, float)) and not isinstance(timeout_s, bool) and timeout_s > 0:
        return min(float(timeout_s), MAX_TIMEOUT_S)
    return DEFAULT_TIMEOUT_S


async def run(app: "App", *, provider: "ProviderSpec | None", resolved: "ResolvedModel",
              payload: Mapping[str, Any], timeout_s: Any = None, rules_only: bool = False) -> Outcome:
    """跑一次模型轴。**永远返回 Outcome，不抛异常**：失败就是 ``degraded=True`` + 原因，结论照常落盘。

    ``rules_only``：检视档点名只要规则轴 → 不调用模型、也不算降级（``degraded=False``，
    ``reason=rules_only_profile``），端上照样能看出这次没有模型轴。
    """
    model_id = _text(getattr(resolved, "model_id", "") or resolved)
    if rules_only:
        return Outcome(model_id=model_id, provider="", ran=False, degraded=False, reason=RULES_ONLY_PROFILE)
    if provider is None:
        return Outcome(model_id=model_id, provider="", ran=False, degraded=True, reason=NO_MODEL,
                       detail="解析到的检视模型没有可用的出口（没配 Provider）")
    spec = wire(app, provider)
    budget = _budget(timeout_s)
    body = {**dict(payload), "timeout_s": budget}
    started = time.perf_counter()
    out = None
    try:
        out = await asyncio.wait_for(spec.complete(body), timeout=budget + 1.0)
        rows = findings_of(out)
    except (asyncio.TimeoutError, TimeoutError) as err:  # asyncio 3.11 起 TimeoutError 就是它的别名
        passed = int((time.perf_counter() - started) * 1000)
        return Outcome(ran=True, degraded=True, reason=TIMEOUT, model_id=model_id,
                       provider=_text(getattr(spec, "id", "")), wall_ms=passed,
                       detail=f"模型 {budget:g} 秒没有回应：{err or '超时'}")
    except BadOutput as err:
        passed = int((time.perf_counter() - started) * 1000)
        return Outcome(ran=True, degraded=True, reason=BAD_OUTPUT, model_id=model_id,
                       provider=_text(getattr(spec, "id", "")), wall_ms=passed, tokens=_tokens_of(out, None),
                       detail=f"模型的回答里取不到结构化结论：{err}"[:300])
    except NotWired:
        return Outcome(model_id=model_id, provider="", ran=False, degraded=True, reason=NO_MODEL,
                       detail="这条 Provider 没有可用的模型客户端")
    except (LLMError, OSError, TimeoutError, ValueError) as err:  # 服务端 5xx / 连不上 / 401 / 来源全被挡：如实成 provider_error:<code>
        passed = int((time.perf_counter() - started) * 1000)
        log.warning("检视模型调用失败（%s/%s）：%s", _text(getattr(spec, "id", "")), model_id, err)
        return Outcome(ran=True, degraded=True, reason=f"{PROVIDER_ERROR}:{_error_code(err)}", model_id=model_id,
                       provider=_text(getattr(spec, "id", "")), wall_ms=passed, detail=_text(err)[:300])
    passed = int((time.perf_counter() - started) * 1000)
    reported = out.get("wall_ms") if isinstance(out, Mapping) else None
    wall = int(reported) if isinstance(reported, (int, float)) and not isinstance(reported, bool) and reported >= 0 else passed
    if not rows:
        # 空数组不是坏输出（提示词允许「没问题」这么答），但它也不是一次有效检视：token 花了，结论没有。
        return Outcome(ran=True, degraded=True, reason=EMPTY_FINDINGS, model_id=model_id,
                       provider=_text(getattr(spec, "id", "")), tokens=_tokens_of(out, None), wall_ms=wall,
                       detail="模型这一轮返回了空的 findings 数组：没有给出任何可执行结论（用量照记，结论只来自规则轴）")
    return Outcome(ran=True, degraded=False, reason="", findings=tuple(rows), model_id=model_id,
                   provider=_text(getattr(spec, "id", "")), tokens=_tokens_of(out, None),
                   wall_ms=wall)


__all__ = [
    "BAD_OUTPUT", "BadOutput", "DEFAULT_TIMEOUT_S", "EMPTY_FINDINGS", "MAX_TIMEOUT_S", "NO_MODEL", "NotWired",
    "Outcome", "PROMPT", "PROVIDER_ERROR", "ROLE", "RULES_ONLY_PROFILE", "TIMEOUT", "findings_of", "llm_runner",
    "messages", "run", "wire",
]
