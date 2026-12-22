# 节点调模型（C0-9，契约「手机无障碍服务」§5）：RPC llm.proxy —— 手机端的规划循环（Android hands/mika）经 Core 调模型，手机上不配模型。
# 凭证：发起方（phone.use）先 grant(node_id, session_id, purpose) 拿一次性 run_token，交给节点；节点每次 llm.proxy 带它，任务结束 revoke。
# 模型：app.llm.chat(role="subagent")，按 model_sources 顺序走整条链；共享算力额度用尽回 quota_exceeded（不会自动切到用户付费 key，见 llm.chat 的来源链）。
# 用量记到发起会话（ledger.scope(session_id=…)）。每个凭证最多 MAX_CALLS 次调用、TTL 秒内有效。
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterator

from ..store import ledger
from ..model import model_gate, thinking
from ..base.rpc_base import Route
from ..identity import trust

if TYPE_CHECKING:
    from ..entry.gateway_conn import Conn

log = logging.getLogger("pam.llm_proxy")

MAX_SYSTEM = 40_000
MAX_MESSAGES_BYTES = 3_000_000  # 偶尔带一张 720 px JPEG（约 100 KB）；挡住失控的请求
MAX_CALLS = 240
TTL_S = 35 * 60  # 手机任务干活最长 30 分钟，多留 5 分钟；等用户的那段另算（renew）
PURPOSE_MODULE = {"phone.task": "phone_control"}  # 凭证用途 → 功能模块（modules/REGISTRY.toml）
DEFAULT_MAX_TOKENS = 1500
MAX_TOKENS_CAP = 4000


@dataclass
class Grant:
    node_id: str
    session_id: str | None
    purpose: str
    expires: float
    calls: int = 0
    slots: dict[str, "Slot"] = field(default_factory=dict)  # 在途 / 刚做完还没交出去的请求，按请求内容的指纹（once）


GRANTS: dict[str, Grant] = {}

# ---------- 一次手机模型请求的总预算与幂等 ----------
# 手机等一次代调最多 120 秒（MODEL_TIMEOUT_MS），超时就原样重发，最多 3 次；Core 这边一次请求里还串着读页、重问、核对好几次模型调用，
# 原来没有总时限，也认不出重发——原请求照跑、重发又开一份，kn 的计数（left / missed / scrolled）翻倍。
# 总预算：从请求进来起算，请求里每一次模型调用（主调用、读页、重问、核对）都只能用剩下的时间，用完按超时失败，各调用点原有的失败处理接住（读页退回正则读页、重问不再问、核对给「没能核实」）。
# 幂等：同一个请求（内容一样）在途就等原来那一份的结果，不开第二份；原请求做完而手机没收到（它已经放弃），重发直接拿这份结果；交出去之后再来同样的请求算新的一次。
BUDGET: contextvars.ContextVar[float | None] = contextvars.ContextVar("pam_phone_budget", default=None)  # 这一次请求的截止时刻（time.monotonic）
BUDGET_VAR = "PAM_PHONE_MODEL_BUDGET_S"
SLOTS_KEEP = 8


def budget_s(app: Any) -> float:
    """一次手机模型请求的总预算（秒）：配置表 PAM_PHONE_MODEL_BUDGET_S；要比手机端的 120 秒短，手机才先收到 Core 的回包而不是先超时重发。"""
    from ..runtime import vars as v

    n = v.resolve(BUDGET_VAR, app=app)
    return float(n) if n else 90.0


async def within_budget(coro: Awaitable[Any], what: str = "手机模型调用") -> Any:
    """当前请求设了总预算（task_call(budget=True)）时，这一次模型调用最多用剩下的时间；没设 = 原样。到点抛 LLMError(kind=timeout)，不改输出 token 上限。"""
    from ..model.llm import LLMError

    deadline = BUDGET.get()
    if deadline is None:
        return await coro
    left = deadline - time.monotonic()
    if left <= 0:
        getattr(coro, "close", lambda: None)()
        raise LLMError(f"{what}：这一步的总时间已用完", None, "timeout")
    try:
        async with asyncio.timeout(left) as cm:
            return await coro
    except TimeoutError as e:
        if not cm.expired():
            raise
        raise LLMError(f"{what}：这一步的总时间已用完", None, "timeout") from e


@dataclass
class Slot:
    task: "asyncio.Future[Any]"
    delivered: bool = False


def fingerprint(p: dict) -> str:
    return hashlib.sha1(json.dumps(p, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


async def once(g: "Grant", key: str, make: Callable[[], Awaitable[Any]]) -> Any:
    """同一个请求只做一次：在途 / 做完没交出去的就用它的结果。失败不留（重发重新做）。shield：等的这一个被取消（连接断了）不拖垮原请求。"""
    slot = g.slots.get(key)
    if slot is None or slot.delivered:
        fut = asyncio.ensure_future(make())
        fut.add_done_callback(lambda f: f.cancelled() or f.exception())  # 没人等了的失败也取走，免得「从没取过的异常」日志
        slot = g.slots[key] = Slot(fut)
        fut.add_done_callback(lambda f, k=key, s=slot: g.slots.get(k) is s and (f.cancelled() or f.exception() is not None) and g.slots.pop(k, None))
        for old in list(g.slots)[:-SLOTS_KEEP]:
            if g.slots[old].task.done():
                g.slots.pop(old, None)
    out = await asyncio.shield(slot.task)
    slot.delivered = True
    return out


@contextlib.contextmanager
def task_scope(run: Any, *, budget: float | None = None) -> Iterator[None]:
    """这次手机任务里的模型调用都按任务自己的档（run.gate_tier）排，一处设置；budget：这一次请求的总预算（秒）。"""
    with contextlib.ExitStack() as st:
        if run is not None:
            st.enter_context(model_gate.level(run.gate_tier))
        if budget is not None:
            tok = BUDGET.set(time.monotonic() + budget)
            st.callback(BUDGET.reset, tok)
        yield


def task_call(app: Any, fn: Callable[[dict, Any], Awaitable[Any]], *, budget: bool = False, idempotent: bool = False) -> Callable[[dict, Any], Awaitable[Any]]:
    """手机回调 RPC（llm.proxy、phone.vision.step、phone.task.approve）的统一入口：整个请求在任务的档位下跑；
    budget=True 再加总预算；idempotent=True 再让同一个请求只做一次。其余 phone.* 的模型调用在 phone_use._execute 里同样按任务的档位。"""

    async def call(p: dict, conn: Any) -> Any:
        from . import phone_use

        run = phone_use.by_token(str(p.get("run_token") or ""))

        async def work() -> Any:
            with task_scope(run, budget=budget_s(app) if budget else None):
                return await fn(p, conn)

        if not idempotent:
            return await work()
        g = own(str(p.get("run_token") or ""), conn)  # 凭证无效 / 不是执行节点：和原来一样报错，不进幂等表
        return await once(g, fingerprint(p), work)

    call.__wrapped__ = fn  # type: ignore[attr-defined]  # 接口表导出（contract_export._unwrap）顺着它读真正的处理函数读了 p 的哪些键；外壳只多读 run_token
    return call


def grant(node_id: str, session_id: str | None, purpose: str, ttl_s: float = TTL_S) -> str:
    now = time.time()
    for t in [t for t, g in GRANTS.items() if g.expires < now]:
        GRANTS.pop(t, None)
    token = secrets.token_urlsafe(18)
    GRANTS[token] = Grant(node_id=node_id, session_id=session_id, purpose=purpose, expires=now + ttl_s)
    return token


def restore(token: str, node_id: str, session_id: str | None, purpose: str, ttl_s: float = TTL_S) -> None:
    """Core 重启后接回手机上还在跑的任务（phone_use.recover）：原来那张凭证照旧有效，手机不用中断。"""
    GRANTS[token] = Grant(node_id=node_id, session_id=session_id, purpose=purpose, expires=time.time() + ttl_s)


def renew(token: str, ttl_s: float = TTL_S, fresh: bool = False) -> None:
    """手机任务挂着等用户（phone.task.ask）：等的这段不算进任务时长；用户回了话（[fresh]）算这件事的后续，时长和调用次数重新算。"""
    g = GRANTS.get(token)
    if g is None:
        return
    g.expires = max(g.expires, time.time() + ttl_s)
    if fresh:
        g.calls = 0


def revoke(token: str) -> None:
    GRANTS.pop(token, None)


def timing_of(t0: float, t1: float, t2: float, first: float | None, usage: dict | None, admitted: float | None = None) -> dict:
    """一次代调的分段（毫秒）：core_ms = Core 收到请求到回出去，model_ms = 模型总时长，ttft_ms = 首字；手机拿它把整段往返拆成「线路」和「模型」。
    queue_ms = 在模型门里排了多久（第一次排到名额）；model_ms、ttft_ms 都从进门前算起，含这一段。"""
    u = usage or {}
    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") if isinstance(u.get("prompt_tokens_details"), dict) else None
    out = {"core_ms": int((time.monotonic() - t0) * 1000), "model_ms": int((t2 - t1) * 1000),
           "queue_ms": int((admitted - t1) * 1000) if admitted is not None else None,
           "ttft_ms": int((first - t1) * 1000) if first is not None else None,
           "in_tok": u.get("prompt_tokens"), "out_tok": u.get("completion_tokens"), "cached_tok": cached}
    return {k: v for k, v in out.items() if v is not None}


def own(token: str, conn: "Conn | None") -> Grant:
    """凭证有效且是执行这次任务的节点连接在用；否则 RpcError。conn=None 是进程内调用，不校验节点。"""
    from ..base.rpc_base import RpcError

    g = GRANTS.get(token)
    if g is None or g.expires < time.time():
        raise RpcError("not_found", "没有这次任务的凭证（已结束、过期或 Familiar 重启过）")
    if conn is not None and g.node_id not in trust.subject_nodes(conn):
        raise RpcError("denied", "只有执行这次任务的设备能调用")
    return g


def routes(app) -> "list[Route]":

    async def proxy(p: dict, conn: "Conn | None") -> dict:
        from ..model.llm import LLMError
        from ..base.rpc_base import RpcError, need

        need(p, "run_token")
        t0 = time.monotonic()
        g = own(str(p["run_token"]), conn)
        if (mid := PURPOSE_MODULE.get(g.purpose)) and not app.modules.enabled(mid):  # 调模型的通道归发起它的功能：关了就不再花额度
            raise RpcError("module_disabled", f"功能模块 {mid} 已关闭")
        system, messages = str(p.get("system") or ""), p.get("messages")
        if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) and m.get("role") in ("user", "assistant") for m in messages):
            raise RpcError("bad_request", "messages 要是非空的 [{role: user|assistant, content}] 数组")
        if len(system) > MAX_SYSTEM or len(json.dumps(messages, ensure_ascii=False)) > MAX_MESSAGES_BYTES:
            raise RpcError("bad_request", "请求太大（系统提示或消息超限）")
        if g.calls >= MAX_CALLS:
            raise RpcError("quota_exceeded", f"这次任务的模型调用已到上限 {MAX_CALLS} 次")
        g.calls += 1
        max_tokens = min(int(p.get("max_tokens") or DEFAULT_MAX_TOKENS), MAX_TOKENS_CAP)
        # 手机操作器的调用：按这一屏的前台包名接上那个 App 的使用知识（只在这里，不进别的提示）；回复是 done 时和读到的屏幕对一遍
        kn = run = None
        extra = ""
        if g.purpose == "phone.task":
            from . import phone_card, phone_knowledge, phone_pay, phone_use

            run = phone_use.by_token(str(p["run_token"]))
            kn = getattr(run, "kn", None)
            inline = p.get("knowledge") == "inline"
            system, extra = phone_knowledge.on_request(app, kn, system, messages, links=p.get("links") is True, inline=inline)
            system += phone_use.steer_block(run)
            system += phone_pay.operator_note(run)
            moved = phone_knowledge.append_to_last_user(messages, extra)
            messages, extra = (moved, extra) if moved is not None else (messages, "")
            phone_pay.observe(app, run)  # 这一屏是确认订单 / 收银台就记下，用来核对「用户看过哪一单」
        first: list[float] = []

        def _first(_t: str) -> None:
            if not first:
                first.append(time.monotonic())

        admitted: list[float] = []
        t1 = time.monotonic()
        from . import phone_vision
        from ..model.llm_kinds import kind_cfg

        kcfg = kind_cfg(app, "phone.operator")  # model / temperature / max_tokens（覆盖手机给的）/ 超时 / 整次调用重试（call_retry；退回重问读的 retry 在 phone_knowledge，两个数互不影响）；全空 = 手机给多少用多少、走整条来源链
        msgs = [{"role": "system", "content": system}, *messages]
        try:
            with model_gate.start_hook(lambda: admitted or admitted.append(time.monotonic())):
                pin = await phone_vision.pinned_model(app, kcfg, msgs)  # 消息带图而配的模型看不了图：回落并记日志
                with ledger.scope(session_id=g.session_id, origin="phone"):
                    res = await phone_vision.kind_chat(app, kcfg, msgs, model=pin or None, max_tokens=max_tokens, on_text=_first,
                                                       think=thinking.phone_steps() if g.purpose == "phone.task" else None)
        except LLMError as e:
            code = "quota_exceeded" if e.kind == "quota" else "model_error"
            raise RpcError(code, app.redactor.mask_text(str(e))) from e  # 上游回包可能带 key，回给手机前遮掉
        t2 = time.monotonic()
        text = res.text
        if run is not None:
            from . import phone_risk

            text = phone_risk.gate_reply(run, text)  # 在系统授权框上动手 → 交给用户，不管任务里写了谁同意过
            text = await phone_risk.gate_pay(app, run, text)  # 点的是读屏判出的付款主按钮：不管模型报的 risk，改成 money 走付款判断
        if kn is not None:
            text = await phone_knowledge.on_reply(app, kn, g, system, messages, text, max_tokens)
        if run is not None:
            text = await phone_pay.on_reply(app, run, g, system, messages, text, max_tokens)  # 停在付款前说「做不下去」：退回让它去点付款按钮
        if run is not None:
            phone_pay.observe(app, run, reply=text)
            phone_card.saw(run, text)  # 这一步的 thought：手机报这一步进展时配成卡上那句话
        timing = timing_of(t0, t1, t2, first[0] if first else None, res.usage, admitted[0] if admitted else None)
        log.info("llm.proxy %s run=%s %s", g.purpose, getattr(run, "run_id", None), " ".join(f"{k}={v}" for k, v in timing.items()))
        out = {"text": text, "model": res.model, "source": getattr(res, "provider", None), "timing": timing}
        if extra:
            out["inline"] = extra  # 手机把它接在自己记的这一屏后面，以后每次原样带着
        return out

    return [Route("llm.proxy", task_call(app, proxy, budget=True, idempotent=True), owner="U05-llm", kind="write")]
