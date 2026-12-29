# 模型门（docs/design/run-center.md §2）：Core 里所有模型调用都过这一个门，按模型后端（provider）分别记名额。
# Mika 是单机连云端模型，没有这一层（只在每次调用上按 429 / Retry-After 退避）；这一块是 Familiar 自己补的，补得尽量少：
#   名额：每个后端同时在途几个请求（设置 › 模型 里设的「同时能处理几个请求」/ 后端自己写的 concurrency → 引擎自报的并行路数
#   （llama.cpp total_slots、Strata --parallel）→ 本机后端按内存的保守估计 → 按算力类别取 policies/runs.toml [model] 的默认）；满了按档排队，同档先来先走。自己的后端报错、断开或明显变慢时自动减半，平稳 10 分钟加回 1 个（step_down；变慢只降到 model.adapt_slow_floor，默认 2，同一块 GPU 上别的进程占着算力不算我并发太多；报错照降到 1）。
#   六档（pam-muse-ref SCHED-IDLE.md）：USER 当面说话 > DELEGATED 交办的事（手机、浏览器、子任务）> SCHEDULED 到点的提醒和定时任务，
#     以及主动消息链路（PROACTIVE：强信号的判断、它引出的工作单、投递回合和它们派出的子任务 / 手机 / 浏览器，用户 11-13：系统发起的都在 3 以下）
#     > EVENT 事件触发的其余工作 > GOAL 他开的目标 > IDLE 闲时的活（弱信号判断、补位研究、常驻目标、记忆整理和摘要、历史回读、读相册、夜间学习、动态预写）。
#   1、2 档只留给用户本人直接发起和交办的事；系统 / app 自己发起的最高到 3 档。
#   闲时档最多占「名额 − 1」个，永远给有人等的事留一个；闲时档排多久都不往前挪，档内先来先到。
#   用户当面说话排最前：名额满了就撤掉在途的低档请求（还没往外吐字的那种），被撤的排回原位、轮到了从头重做（最多 max_redo 次）；
#   没有能撤的就在队头等真实释放，不再有超额放行；所有档都受名额、硬槽、总闸（total_max，0 = 按有效容量动态推导）与后台/闲时约束。
#   交办档优先于系统自己发起的活（用户 2026-11-19 再拍板，改了 11-11「交办不撤后台」那一条：「不是让模型撤掉，而是它自己优先级高，后台任务得给它让路」）：
#   交办的调用（手机、浏览器、子任务）排到队头、名额却被第 3–6 档（到点、事件、目标、闲时；runs.toml model.delegated_preempt_from 起往下）的在途调用占满时，
#   自动让最晚开始、还没吐字、能重做的那一个让路——同一套「撤下、排回原位、轮到了从头重做、最多 max_redo 次」，调用方不用改；没有能让的照常排队。
#   用户在等的（当面、交办）仍是最高两档，但都必须满足当前名额（effective_cap）与硬槽；低档占满且撤不掉时在队头等，不再超额放行；
#   档位由来源推出（source_tier / serving），变慢判定只看首字之后的解码速度（observe），排队不进。
#   闲时档排多久都不往前挪、被反复撤最多 max_redo 次，所以不会饿死；朋友经中继来的请求最高按第 3 档排，不会借此抢分享方自己的 1、2 档。
#   用户优先 + 后台让路（默认开，runs.toml [admission] user_priority / max_background_concurrent，口径由任务闸门装进 background_limits）：
#   用户在等时第 3 档及更低的调用默认排队。仅普通定时任务等到 scheduled_fair_wait_s 后可借自有引擎的空位，后台同时在调不超过
#   max_background_concurrent（默认 1）。撤不掉的后台调用（已经在吐字）照样算在途，但新的不再进：单卡端点上多一路就把当面那句摊薄一路。
#   例外（preempt_on_user，首屏写动态这类只为首屏服务、可以重做的后台生成）：他一开口就撤、不看名额，等他这一轮说完再重做。
#   朋友经中继来的请求（分享方这台 Core）带着朋友那边的档位（pam_tier），但最高只按第 3 档排（friend_tier / share_max_tier），
#   占不到分享方自己的 1、2 档（用户 11-15 定）；同一档里先来先到。
#   规则出处：pam-muse-ref/product/FAMILIAR-并发与算力共享策略-2026-11-11.md（用户 11-11 拍板；交办档让后台一条 2026-11-19 再拍板改）。
#   退避：后端回 429 / 5xx 时记在这个后端上，退避期间除用户当面说话外都在门口等——所有后台调用一起慢下来，不各自狂重试。
#         等多久照 Mika core/agent/RetryPolicy.kt（Apache-2.0，main@c8178d2）逐项翻译，见 RetryPolicy；改动：Retry-After 对 503 也认，
#         连续出错次数记在后端上而不是每次调用自己数（几路调用同时撞上同一个后端时一起拉长间隔）。
#   限流（M19）：Provider.rpm / tpm（policies/model_limits.toml，0 = 不限）→ Lane 上的 AsyncLimiter；顺序「先拿名额 → 再等速率」，速率不够先还名额再等；用户当面不等速率。
# 档位跟着回合走：Agent 每一轮按来源设（enter_turn），手机 / 浏览器 / 子任务 / 管线按自己的事设（level / at_least）；都没设时按角色猜（guess）。
# 用法：gate = app.llm.gate；await gate.run(prov, lambda: 发一次请求, preemptible=lambda: 还没吐字)；gate.backoff(prov, status, retry_after)；gate.status()
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import itertools
import logging
import math
import random
import statistics
import time
import uuid
import weakref
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterator, TypeVar

from ..base import design
from ..conf.config import ModelResource
from . import model_config
from .resource_lease_peer import ResourceLeaseGrant, ResourceLeaseLostUnknown, ResourceLeaseUnavailable
from ..jobs import origins
from ..jobs.origins import DELEGATED, EVENT, GOAL, IDLE, PROACTIVE, SCHEDULED, USER  # noqa: F401  PROACTIVE = SCHEDULED
from ..jobs.run_clock import waiting_resource
from ..base.turn_context import PRIORITY

T = TypeVar("T")
log = logging.getLogger("pam.model_gate")
try:  # 每分钟请求数 / 字数限流（M19）；库缺失时不限流，门照常工作
    from aiolimiter import AsyncLimiter
except ImportError:  # pragma: no cover
    AsyncLimiter = None  # type: ignore[assignment,misc]

# 闲时档的名字仍叫 background：runs.status、网页端、老版本 Core 经中继传来的 pam_tier 都认这个名字
TIERS = ("user", "delegated", "scheduled", "event", "goal", "background")
ALIASES = {"idle": IDLE}
# 这一段里的调用被撤下、排回去重做时叫一下（朋友经中继来的请求：告诉朋友那端「分享方正忙，稍后继续」）
ON_PREEMPT: contextvars.ContextVar[Callable[[], Any] | None] = contextvars.ContextVar("pam_model_on_preempt", default=None)
# 这一段模型调用属于哪件后台生成（管线的 workflow 名）。runs.toml model.preempt_on_user 里列着的（只为首屏服务、可以重做的）：
# 用户一开口就撤、不看名额，等他这一轮说完再重做（本机一块 GPU 同时跑两个请求时，他的第一句回复首字会被拖到几十秒）
JOB: contextvars.ContextVar[str | None] = contextvars.ContextVar("pam_model_job", default=None)
_WAITED_COMPACTION: contextvars.ContextVar[Callable[[], bool] | None] = contextvars.ContextVar("pam_waited_compaction", default=None)
# 这一段里的调用排到名额、真正开始发给模型时叫一下（朋友经中继来的请求：排队中就被取消的不扣朋友额度）
ON_START: contextvars.ContextVar[Callable[[], Any] | None] = contextvars.ContextVar("pam_model_on_start", default=None)
# 活跃并发（docs/design/task-system.md）：这次调用是谁的、属于哪个后台任务、第一块数据什么时候到。
FRIEND: contextvars.ContextVar[bool] = contextvars.ContextVar("pam_model_friend", default=False)  # 朋友经中继来的请求（分享方这台 Core 上设）
TASK: contextvars.ContextVar[str | None] = contextvars.ContextVar("pam_model_task", default=None)  # 这次调用属于哪个后台任务（闸门票的 key）
ENTRY: contextvars.ContextVar["Entry | None"] = contextvars.ContextVar("pam_model_entry", default=None)  # 这一次在途调用自己（first_token 找它）
# 这一次调用估的字数（token），按每分钟字数限流（tpm）扣；run(cost=) 不传就读它，都没有 = 0 = 不扣字数（只按请求数限）
COST: contextvars.ContextVar[int] = contextvars.ContextVar("pam_model_cost", default=0)
# 对话类角色：没设档位时按「用户交办」算；其余（*_writer / *_judge、heartbeat、flush …）是管线，按后台算
TURN_ROLES = frozenset({"chat", "subagent", "tasks"})  # compaction 不在：压缩是用户没在看的整理，和 flush 一样按闲时档
# 回合来源 → 档位（Agent.enter_turn）：读 origins.TIER（发起方表只有那一份）；没列出的按 SCHEDULED


def pol(key: str, default: Any) -> Any:
    return design.policy("runs").get(f"model.{key}", default)


# ---------- 档位 ----------
def guess(role: str) -> int:
    """这次调用的档位：回合 / 任务设过就用设的，没设按角色猜。"""
    p = PRIORITY.get()
    if p is not None:
        return p
    return DELEGATED if role in TURN_ROLES else IDLE


def turn_priority(origin: str, *, background: bool | str = False, buffered: bool = False, tier: int | None = None) -> int:
    """Agent 一轮的档位。子 agent 跟着发起它的那一轮，但不高于「用户交办」。background="low"：Familiar 自己拉进来的常驻目标的一圈，按闲时档。
    tier：调用方按这件事定好的档（答应过的提醒按交办、主动产出的核实和动手按后台），给了就照它。
    buffered（交回 / 投递回合：写完才整条出现，没人盯着看字）：不算当面，其余照来源——交回、清单续跑、工作流交回是交办，主动投递是后台。"""
    if tier is not None:
        return tier
    if background == "low":
        return IDLE
    if background:
        return GOAL  # 他开的目标 loop 的一圈
    if origin in origins.INHERIT:
        cur = PRIORITY.get()
        return max(DELEGATED, cur if cur is not None else DELEGATED)
    p = origins.tier(origin)
    return max(p, DELEGATED) if buffered else p


# 替用户办事的来源：手机任务、浏览器任务、子任务。它们的每一次模型调用都是「用户在等」，不管调用点在哪、有没有套过档位，最低也是交办档。
# 档位只在这里按「来源」推一次（serving），调用点不各填一个数；系统自己发起的（ambient 已经是第 3 档及以下）不被抬高。
WAITING_SOURCES = frozenset({"phone", "browser", "subagent"})


def user_waiting(p: int | None) -> bool:
    """这一档是不是「有人在等」（当面 + 交办，第 1、2 档）。"""
    return p is not None and p <= DELEGATED


def source_tier(source: str, ambient: int | None = None) -> int:
    """这个来源的调用该排哪一档：替用户办事的来源（WAITING_SOURCES）至少交办档、不低于派它那一轮的档；
    没有 ambient（没人给过档，如端上直接触发）按交办；其余来源按发起方表（origins.TIER）。"""
    if source in WAITING_SOURCES:
        return DELEGATED if ambient is None else max(DELEGATED, ambient)
    return origins.tier(source)


@contextlib.contextmanager
def serving(source: str) -> Iterator[int]:
    """这一段里的模型调用替 source（phone / browser / subagent …）办事：档位由来源推出（source_tier），出来还原。
    取代各调用点自己 at_least(DELEGATED) / level(n)。"""
    with level(source_tier(source, PRIORITY.get())) as got:
        yield got


def tier_of(name: Any, default: int = DELEGATED) -> int:
    """档名（TIERS，另认 idle）→ 档位；认不出按 default。朋友经中继来的请求带 pam_tier。"""
    return TIERS.index(name) if name in TIERS else ALIASES.get(name, default) if isinstance(name, str) else default


def friend_tier(p: int) -> int:
    """朋友经中继来的请求，在分享方本机最高按哪一档排（runs.toml model.share_max_tier，默认 scheduled = 第 3 档）：
    朋友自报的 pam_tier 比它靠前（数字更小）的一律压到它，不能挤占分享方本机用户的 1、2 档（用户当面、交办）；更靠后的照旧。写 "user" = 不设上限。"""
    return max(p, tier_of(pol("share_max_tier", "scheduled"), SCHEDULED))


def wire_name(p: int) -> str:
    """经中继发给分享方的 pam_tier：事件和目标两档老版本不认（会按交办排），发成 scheduled。
    主动链路本身就是 scheduled（PROACTIVE），原样发出；分享方认不出的档名按 tier_of 的 default 落，不报错。"""
    return TIERS[SCHEDULED] if p in (EVENT, GOAL) else TIERS[p]


def enter_turn(origin: str, *, background: bool | str = False, buffered: bool = False, tier: int | None = None) -> int:
    """在这一轮自己的 task 里调（同 llm.share_scope）：之后这一轮里的模型调用都按这个档。"""
    p = turn_priority(origin, background=background, buffered=buffered, tier=tier)
    PRIORITY.set(p)
    return p


@contextlib.contextmanager
def level(p: int) -> Iterator[int]:
    """这一段里的模型调用按 p 档（管线、手机操作器、浏览器任务用）。出来还原。"""
    tok = PRIORITY.set(p)
    try:
        yield p
    finally:
        PRIORITY.reset(tok)


@contextlib.contextmanager
def compaction_scope(*, waited: Callable[[], bool]) -> Iterator[None]:
    """整理始终按闲时规则选择来源。前台同步等待时，本机排队环节在有别的当面请求竞争时提升到当面档，
    避免被其他会话持续不断的当面请求压住（前台一直在等这把压缩锁）；没有当面竞争时保持交办档。"""
    token = _WAITED_COMPACTION.set(waited)
    try:
        with level(IDLE):
            yield
    finally:
        _WAITED_COMPACTION.reset(token)


@contextlib.contextmanager
def job(name: str | None) -> Iterator[None]:
    """这一段里的模型调用记在 name 这件后台生成名下（管线按 workflow 名设），模型门据此认 preempt_on_user 的例外。"""
    tok = JOB.set(name)
    try:
        yield
    finally:
        JOB.reset(tok)


def eager(name: str | None) -> bool:
    """name 这件后台生成在不在 runs.toml model.preempt_on_user 里：用户一开口就撤、稍后重做。"""
    return bool(name) and name in set(pol("preempt_on_user", []) or [])


@contextlib.contextmanager
def at_least(p: int) -> Iterator[int]:
    """这一段至少降到 p 档：从用户回合里派出去的子任务 / 浏览器任务不再算「用户当面」，后台派的照旧是后台。"""
    cur = PRIORITY.get()
    with level(max(p, cur) if cur is not None else p) as got:
        yield got


# ---------- 上下文变量的读写入口（X30）：外部只经这些函数读写，不直接 .set / .get / .reset ----------
def priority() -> int | None:
    """这一轮 / 这一段设过的档位；没设 None（guess 按角色猜）。"""
    return PRIORITY.get()


def job_name() -> str | None:
    return JOB.get()


def current_task() -> str | None:
    """这次调用属于哪个后台任务（闸门票的 key）。"""
    return TASK.get()


@contextlib.contextmanager
def task_scope(key: str | None) -> Iterator[None]:
    """这一段里（含期间建的 task）发出的模型调用记在 key 这个后台任务名下；出来还原。"""
    tok = TASK.set(key)
    try:
        yield
    finally:
        TASK.reset(tok)


@contextlib.contextmanager
def as_friend(on: bool = True) -> Iterator[None]:
    """这一段里的调用记成朋友经中继来的（分享方这台 Core 上设）；出来还原。"""
    tok = FRIEND.set(on)
    try:
        yield
    finally:
        FRIEND.reset(tok)


@contextlib.contextmanager
def preempt_hook(fn: Callable[[], Any] | None) -> Iterator[None]:
    """这一段里的调用被撤下、排回去重做时叫 fn；出来还原。"""
    tok = ON_PREEMPT.set(fn)
    try:
        yield
    finally:
        ON_PREEMPT.reset(tok)


def preempt_cb() -> Callable[[], Any] | None:
    return ON_PREEMPT.get()


@contextlib.contextmanager
def start_hook(fn: Callable[[], Any] | None) -> Iterator[None]:
    """这一段里的调用排到名额、真正开始发给模型时叫 fn；出来还原。"""
    tok = ON_START.set(fn)
    try:
        yield
    finally:
        ON_START.reset(tok)


def start_cb() -> Callable[[], Any] | None:
    return ON_START.get()


def first_token() -> None:
    """上游回了第一块数据（响应头 + 第一条 SSE data，llm._once_body 里 first.reschedule 的同一处）：这次调用从「预填充」转成「流式生成」。
    不在模型门里的调用（ENTRY 没设）什么都不做。"""
    e = ENTRY.get()
    if e is not None and e.first_at is None:
        e.first_at = e.clk()
        if e.lane is not None:
            e.lane.note(e.first_at)


# ---------- 退避（Mika RetryPolicy） ----------
def retry_after_s(header: Any) -> float | None:
    """Mika HttpSupport.retryAfterMs：Retry-After 是秒数才认，日期格式不认。"""
    try:
        return float(str(header).strip()) if header not in (None, "") else None
    except ValueError:
        return None


def transient(status: int | None) -> bool:
    """RetryPolicy.transient：限流（429）、服务端出错（5xx）、连不上 / 断流（status 为 None）是一时的，过一会儿可能就好。
    408 / 409 / 425 也算（Core 一直对它们重试，Mika 的接口映射里没有这几种）。"""
    return status is None or status in (408, 409, 425, 429) or 500 <= status <= 599


@dataclass
class RetryPolicy:
    """模型调用遇到一时的故障要等多久再试（Mika core/agent/RetryPolicy.kt 逐项翻译）。
    限流带了 Retry-After 就照它等（有上限）；其余按指数退避加抖动：ceiling = min(max_backoff, base · 2^n)，一半固定、一半随机，
    同时出错的几路不会在同一刻再撞上去。等这一次会超过 task_wait_budget_s 就不再等（交给调用方报错）。"""
    max_retries: int = 3
    base_s: float = 1.0
    max_backoff_s: float = 8.0
    retry_after_cap_s: float = 30.0
    task_wait_budget_s: float = 300.0
    jitter: Callable[[], float] = random.random

    def delay_for(self, status: int | None, retry_after: Any, retries_so_far: int, waited_in_task: float = 0.0) -> float | None:
        if retries_so_far >= self.max_retries or not transient(status):
            return None
        ra = retry_after_s(retry_after)
        if ra is not None and status is not None:  # Mika 只认 429 的；503 带了也照它（推理服务重启时会给）
            wait = min(max(0.0, ra), self.retry_after_cap_s)
        else:
            ceiling = min(self.max_backoff_s, self.base_s * (2 ** min(retries_so_far, 20)))
            wait = ceiling / 2 + ceiling / 2 * min(1.0, max(0.0, self.jitter()))
        return wait if waited_in_task + wait <= self.task_wait_budget_s else None


def policy() -> RetryPolicy:
    return RetryPolicy(max_retries=1 << 30, base_s=float(pol("backoff_base_s", 1.0)), max_backoff_s=float(pol("max_backoff_s", 8.0)),
                       retry_after_cap_s=float(pol("retry_after_cap_s", 30.0)), task_wait_budget_s=float("inf"))


# ---------- 门 ----------
def act_pol(key: str, default: Any) -> Any:
    """runs.toml [activity]：活跃并发的口径、借用、实测最佳的参数。"""
    return design.policy("runs").get(f"activity.{key}", default)


def kind_of(prov: Any) -> str:
    """这个后端是哪类算力（compute_kind 同一个判断）：share = 朋友分享 / 官方免费算力，paid = 用户自己填的按量计费云端 key，own = 其余。"""
    from .compute_kind import provider_kind

    return provider_kind(prov)


GPU_BW_GBPS = {  # 常见显卡的显存带宽（GB/s，厂商规格）；runs.toml model.gpu_bw_gbps 可以补 / 改，按名字里最长的那个片段匹配
    "RTX 5090": 1792, "RTX 5080": 960, "RTX 5070 Ti": 896, "RTX 4090": 1008, "RTX 4080": 717, "RTX 3090": 936, "RTX 3080": 760,
    "A100": 2039, "H100": 3350, "H200": 4800, "L40S": 864, "L40": 864, "A6000": 768, "L4": 300,
}


def gpu_bandwidth(names: Any) -> float | None:
    """引擎报的显卡名（Strata /v1/status machine.gpu.name，几张卡用「 + 」连起来）→ 推理实际吃到的显存带宽 GB/s。
    多卡按层切开时一个 token 依次走过每张卡，带宽不叠加：第一张之外每多一张只按 model.gpu_extra_gain 算（默认 0）。
    认不出的卡返回 None。"""
    if not names:
        return None
    table = {**GPU_BW_GBPS, **(pol("gpu_bw_gbps", {}) or {})}
    cards = [c.strip() for c in (names if isinstance(names, (list, tuple)) else str(names).split("+")) if str(c).strip()]
    bws = []
    for c in cards:
        hit = max((k for k in table if k.lower() in str(c).lower()), key=len, default=None)
        if hit is None:
            return None
        bws.append(float(table[hit]))
    if not bws:
        return None
    bws.sort(reverse=True)
    return bws[0] + sum(bws[1:]) * float(pol("gpu_extra_gain", 0.0))


def best_estimate(prov: Any) -> tuple[int, str] | None:
    """最佳并发（建议值，不是上限；docs/compute-share-capacity.md「最佳并发怎么估」）：
    gpu    = 显存带宽 ÷（每出一个 token 实际要读的字节 model.bytes_per_token_gb × 每路想保住的出字速度 model.target_tok_s），向下取整、至少 1；
    engine = 认不出显卡、只知道引擎开了几路：取一半（引擎开的路数当「最多」看）。
    都没有返回 None。
    model.estimate_from_backend（默认 0）= 后端宣称的并行路数算不算这台机器的能耐：
      0  路数只当事实，不用来估（认不出显卡就走 own_default，显卡公式算多少是多少，不拿路数去夹）——引擎开 8 路不代表单卡能同时喂饱 8 路；
      1  旧行为：engine 取 路数 // 2，gpu 的结果不超过路数。"""
    slots = model_config.engine_slots(prov)
    slots = slots if isinstance(slots, int) and not isinstance(slots, bool) and slots > 0 else None
    trust = bool(pol("estimate_from_backend", 0))
    bw = gpu_bandwidth(model_config.engine_gpus(prov))
    if bw:
        per, tok = float(pol("bytes_per_token_gb", 5.6)), float(pol("target_tok_s", 80))
        if per > 0 and tok > 0:
            best = max(1, int(bw / (per * tok)))
            return (min(best, slots) if slots and trust else best), "gpu"
    if slots and trust:
        return max(1, slots // 2), "engine"
    return None


def capacity_source(prov: Any) -> tuple[int, str]:
    """这个后端的名额 N（模型门平时按它排）和它从哪来：
    set 设置 › 模型 里设的（或 config.toml 写的，可以超过建议值）→ gpu / engine 估出来的最佳并发（只认自己的后端，见 best_estimate）
    → default 按算力类别的默认。没有上限：建议的「最多」= 最佳 × model.max_factor，只给设置页看。
    出错、变慢时门里实际用的可能比它少（Lane.n）。"""
    for n in model_config.configured_concurrency(prov):
        if isinstance(n, int) and not isinstance(n, bool) and n > 0:
            return n, "set"
    kind = kind_of(prov)
    if kind == "own" and (est := best_estimate(prov)) is not None:
        return est
    return max(1, int(pol(f"{kind}_default", {"own": 2, "paid": 8, "share": 1}[kind]))), "default"


def capacity_of(prov: Any) -> int:
    """这个后端的名额 N（来源顺序见 capacity_source）。"""
    return capacity_source(prov)[0]


def suggestion(prov: Any) -> dict:
    """设置页那一行的建议：best 最佳并发、max 建议最多（= best × model.max_factor）、basis 按什么估的（gpu / engine / default），
    hint 给用户看的一句话。他自己设的数不受它限制。"""
    est = best_estimate(prov) if kind_of(prov) == "own" else None
    best, basis = est if est is not None else (max(1, int(pol("own_default", 2))), "default")
    top = max(best, int(round(best * float(pol("max_factor", 2)))))
    why = {"gpu": "按这台机器的显卡算", "engine": "按模型那边开的路数算", "default": "没读到这台机器的配置，先按保守的数"}[basis]
    if basis == "default" and not pol("estimate_from_backend", 0) and model_config.engine_slots(prov):
        # 读到了引擎开的路数，但默认不信它（model.estimate_from_backend = 0）：说清是「不当能耐」，不是「没读到」
        why = "模型那边报开了几路只是事实，不当这台机器的能耐：先按保守的数"
    return {"best": best, "max": top, "basis": basis,
            "hint": f"{why}：建议同时处理 {best} 个，最多 {top} 个。再多也能开，但每个都会变慢，也更容易把模型压垮。"}


@dataclass(eq=False)
class Entry:
    """在途的一次调用。"""
    prio: int
    started: float = field(default_factory=time.monotonic)
    task: asyncio.Future | None = None
    can_preempt: Callable[[], bool] = lambda: True
    preempted: bool = False
    place: tuple[int, float] | None = None  # 排队时的位置（先后, 进队时刻）：被撤下重排时照原位，不排到本档最后
    eager: bool = False  # preempt_on_user 里的后台生成：用户一开口就撤，不看名额
    friend: bool = False  # 朋友经中继来的请求（和分享方自己的分开统计）
    owner: str | None = None  # 属于哪个后台任务（闸门票的 key）；没有 = 用户当面的回合或没登记的调用
    sent_at: float = 0.0  # 排到名额、请求发给上游的时刻（门的钟）
    first_at: float | None = None  # 上游回第一块数据的时刻；None = 还在预填充
    clk: Callable[[], float] = time.monotonic
    lane: "Lane | None" = None
    role: str = ""  # run(role=) 记下来，日志里看「是谁占着」
    yielded_to: int | None = None  # 被撤下时是给哪一档让的路（USER / DELEGATED），日志用
    resource_lease: ResourceLeaseGrant | None = None
    resource_lease_error: ResourceLeaseUnavailable | None = None
    resource_lease_deadline: float | None = None

    @property
    def phase(self) -> str:
        """prefill = 已发出、还没收到首字；streaming = 在流式生成。排队等名额的不在 inflight 里，已收尾的已经出去了。"""
        return "prefill" if self.first_at is None else "streaming"


class Lane:
    """一个后端的名额、在途、排队和退避。"""

    def __init__(self, key: str, prov: Any):
        self.key = key
        self.prov = prov
        self.retired = False
        self.resource = explicit_resource(prov)
        self.inflight: list[Entry] = []
        self.waiting: list[tuple[int, int, float]] = []  # (档, 先后, 进队时刻)；谁排第一按 ModelGate.head（排久了往前挪）
        self.wakers: list[asyncio.Future] = []
        self.cool_until = 0.0  # monotonic
        self.errors = 0  # 连续出错次数（成功一次清零）
        self.preempted = 0
        self.served = [0] * len(TIERS)
        # 自动降档（自己的后端）：n = 现在实际用几个（None = 照设定的 N）；why = 为什么降（error / slow）；
        # down_at = 最近一次出事的时刻（平稳满 model.adapt_calm_s 才加回 1）；halved_at = 最近一次减半的时刻（几路同时出错只减一次）
        self.n: int | None = None
        self.why: str | None = None
        self.down_at = 0.0
        self.halved_at = float("-inf")
        self.rates: deque[float] = deque(maxlen=10)  # 最近几次的出字速度（token/s）
        self.solo: deque[float] = deque(maxlen=10)  # 其中只有它一个在途时的：变慢按它比
        self.ks: deque[float] = deque(maxlen=10)  # rates 里每个样本测的时候的活跃并发（时间加权平均）
        # 活跃并发的变化记录（时刻, 我的活跃数, 朋友的活跃数），每次有调用进门 / 出首字 / 出门就记一笔；算平均和峰值用，重启从零开始
        self.act: deque[tuple[float, int, int]] = deque(maxlen=4000)
        # 最近的实测（时刻, 活跃并发, 单请求 token/s, 首字延迟 s）：找「总吞吐不再增长」的点（measured_best）
        self.perf: deque[tuple[float, float, float, float | None]] = deque(maxlen=400)
        self.friend_waiting: set[int] = set()  # waiting 里属于朋友的那几个（先后号）
        self.waiting_owner: dict[int, str] = {}  # waiting 里属于哪个后台任务的（先后号 → 任务 key）
        # 每分钟请求数 / 字数限流（policies/model_limits.toml，Provider.rpm / tpm；0 = 不限）：两个都是 0 时不创建，路径与没有限流时一致
        rpm, tpm = model_config.rate_limits_of(prov)
        self.rpm_limiter = self._limiter(rpm)
        self.tpm_limiter = self._limiter(tpm)

    @staticmethod
    def _limiter(n: Any) -> Any:
        n = n if isinstance(n, int) and not isinstance(n, bool) else 0
        return AsyncLimiter(n, 60) if n > 0 and AsyncLimiter is not None else None

    def rate_ready(self, cost: int) -> bool:
        """此刻发一次请求（估 cost 个字）两个限额都够吗；不扣。"""
        if self.rpm_limiter is not None and not self.rpm_limiter.has_capacity(1):
            return False
        return self.tpm_limiter is None or cost <= 0 or self.tpm_limiter.has_capacity(min(cost, self.tpm_limiter.max_rate))

    async def rate_take(self, cost: int) -> bool:
        """够就扣（请求数 1、字数 cost，超过 tpm 的按 tpm 扣）并返回 True；不够返回 False，一个都不扣。扣的时候不会挂起。"""
        if not self.rate_ready(cost):
            return False
        if self.rpm_limiter is not None:
            await self.rpm_limiter.acquire(1)
        if self.tpm_limiter is not None and cost > 0:
            await self.tpm_limiter.acquire(min(cost, self.tpm_limiter.max_rate))
        return True

    def capacity(self) -> int:
        return capacity_of(self.prov)

    def counts(self) -> tuple[int, int]:
        """此刻活跃并发（我的, 朋友的）：已发给上游、还没结束的调用；预填充算不算看 runs.toml activity.count_prefill；被撤下正在收尾的不算。"""
        pre = bool(act_pol("count_prefill", True))
        mine = friends = 0
        for e in self.inflight:
            if e.preempted or (e.first_at is None and not pre):
                continue
            if e.friend:
                friends += 1
            else:
                mine += 1
        return mine, friends

    def note(self, now: float) -> None:
        """活跃数变了：记一笔（同一时刻的合并）。"""
        m, f = self.counts()
        if self.act and self.act[-1][1:] == (m, f):
            return
        if self.act and self.act[-1][0] == now:
            self.act[-1] = (now, m, f)
        else:
            self.act.append((now, m, f))
        keep = max(float(pol("adapt_calm_s", 600)), float(act_pol("window_s", 120))) + 120
        while len(self.act) > 1 and self.act[1][0] < now - keep:
            self.act.popleft()

    def _span(self, t0: float, t1: float):
        """[t0, t1] 里每一段（长度, 我的, 朋友的）；记录之前的时间按记录里最早那个值，没记录按现在的。"""
        pts = list(self.act)
        if not pts:
            m, f = self.counts()
            yield max(0.0, t1 - t0), m, f
            return
        cur = (pts[0][1], pts[0][2])
        i, t = 0, t0
        while i < len(pts) and pts[i][0] <= t0:
            cur = (pts[i][1], pts[i][2])
            i += 1
        while t < t1:
            nxt = pts[i][0] if i < len(pts) and pts[i][0] < t1 else t1
            yield max(0.0, nxt - t), cur[0], cur[1]
            t = nxt
            if i < len(pts) and pts[i][0] <= t:
                cur = (pts[i][1], pts[i][2])
                i += 1

    def avg_active(self, t0: float, t1: float, who: str = "all") -> float:
        """[t0, t1] 里活跃并发的时间加权平均；who = all / mine / friends。"""
        tot = acc = 0.0
        for dt, m, f in self._span(t0, t1):
            tot += dt
            acc += dt * (m + f if who == "all" else m if who == "mine" else f)
        if tot > 0:
            return acc / tot
        m, f = self.counts()
        return float(m + f if who == "all" else m if who == "mine" else f)

    def peak_active(self, t0: float, t1: float, who: str = "all") -> int:
        """[t0, t1] 里活跃并发的最大值（含此刻）。"""
        m, f = self.counts()
        best = m + f if who == "all" else m if who == "mine" else f
        for dt, m, f in self._span(t0, t1):
            if dt > 0:
                best = max(best, m + f if who == "all" else m if who == "mine" else f)
        return best

    def wake(self) -> None:
        for f in self.wakers:
            if not f.done():
                f.set_result(None)
        self.wakers.clear()


def explicit_resource(prov: Any) -> ModelResource | None:
    """只认显式绑定。来源名、URL 和并发建议值不能证明两条路属于同一物理引擎。
    合法并发范围与 model_sources.RANGE_MAX_INFLIGHT 同一份（1..4096，不再用 64 截断把大上限资源判成未绑定）。"""
    from .model_sources import RANGE_MAX_INFLIGHT

    resource = getattr(prov, "resource", None)
    if isinstance(resource, ModelResource):
        rid, cap = resource.resource_id, resource.max_inflight
        if (isinstance(rid, str) and rid and rid == rid.strip() and type(cap) is int
                and RANGE_MAX_INFLIGHT[0] <= cap <= RANGE_MAX_INFLIGHT[1]):
            return resource
    return None


class ModelGate:
    def __init__(self, capacity: Callable[[Any], int] = capacity_of):
        self.lanes: dict[str | tuple[str, str], Lane] = {}
        self._providers: dict[str | tuple[str, str], Any] | None = None  # None 表示尚未同步过来源
        self._capacity = capacity
        self._seq = itertools.count()
        self.preempted = 0
        self.clock: Callable[[], float] = time.monotonic  # 排了多久（升档）、首屏生成等了多久按它算；测试换成假钟
        # 用户这一轮还在不在跑（App 设成 agent.user_turn_active）：preempt_on_user 的生成等它结束再开始 / 重做；没设时看门里有没有当面的调用
        self.user_active: Callable[[], bool] | None = None
        # 后台（第 3 档及更低）进门前的第二道闸，由任务闸门装（Admission.attach → background_limits，runs.toml [admission]）：
        # 返回 (后台同时在调几件, 用户当面在等时是否退到 0)。没装 = 旧行为（只按档和名额排）。
        # 为什么在门上再拦一次：准入只管「放不放这件活开工」，已经放行的后台任务照样会调模型；用户当面那句要在一条流上跑满速，
        # 后台就得在门口停住（实测单卡 4 路时每路 27.8 tok/s，1 路 62–78）。
        self.background_limits: Callable[[], tuple[int, bool]] | None = None
        # 到点任务（闸门票的 key）此刻是不是真的到期在等，由任务闸门装（Admission.attach）；None = 不认（保守，不放到点例外）
        self.scheduled_waiting: Callable[[str, float], bool] | None = None
        self._preempted_tasks: "weakref.WeakSet[asyncio.Future]" = weakref.WeakSet()  # 被撤下的那几个调用的 task（记账时区分「被撤下」和「用户停了」，ledger.py）
        # 一个后台任务（闸门票的 key）的调用进门时叫一下：闸门据此知道这个任务已经在用模型了（和「刚放行、还没开始调模型」分开）
        self.on_call: Callable[[str], Any] | None = None
        self.resource_leases: Any = None
        self._lease_instance_id = uuid.uuid4().hex
        self.on_release: Callable[[], Any] | None = None

    def _mark(self, e: "Entry") -> None:
        e.preempted = True
        if e.task is not None:
            self._preempted_tasks.add(e.task)

    def was_preempted(self, task: Any) -> bool:
        """这个 task 刚才是被模型门撤下的（排回去重做），不是调用方取消的。"""
        return task is not None and task in self._preempted_tasks

    # 名额 / 速率 / 退避仍按来源，只有明确绑定同一物理引擎的别名才共用硬槽。
    def _resource_lanes(self, ln: Lane) -> tuple[Lane, ...]:
        if ln.resource is None:
            return (ln,)
        return tuple(other for other in self.lanes.values()
                     if other.resource and other.resource.resource_id == ln.resource.resource_id)

    def _active_resource_group(self, ln: Lane) -> tuple[Lane, ...]:
        """当前 lane + 同一 resource_id 上此刻真有在途 / 排队请求的兄弟 lane。
        空闲的兄弟 lane 可能还拿着更新前的旧 resource 上限，不能把刚调大的 max_inflight 又夹回去。"""
        if ln.resource is None:
            return (ln,)
        group = [ln]
        for other in self._resource_lanes(ln):
            if other is ln:
                continue
            if other.inflight or other.waiting:
                group.append(other)
        return tuple(group)

    def _physical_room(self, ln: Lane) -> int | None:
        """已发取消但未真正退出的请求仍占物理槽。热切换时对仍在用的旧额度取较小值。"""
        if ln.resource is None:
            return None
        group = self._active_resource_group(ln)
        limit = min(other.resource.max_inflight for other in group if other.resource is not None)
        return max(0, limit - sum(len(other.inflight) for other in group))

    def _hard_ok(self, ln: Lane) -> bool:
        room = self._physical_room(ln)
        return room is None or room > 0

    def _wake_group(self, ln: Lane) -> None:
        for other in self._resource_lanes(ln):
            other.wake()

    def _user_on_resource(self, ln: Lane) -> bool:
        if ln.resource is None:
            return self.user_on()
        group = self._resource_lanes(ln)
        return any(e.prio <= USER and not e.preempted for other in group for e in other.inflight) or \
            any(w[0] <= USER for other in group for w in other.waiting)

    def _at_head(self, ln: Lane, me: tuple[int, int, float]) -> bool:
        """本后端按原顺序出队，同引擎别名间优先放行更高档。冷却中的别名不占队头。"""
        if self.head(ln) != me:
            return False
        if ln.resource is None:
            return True
        t, now = self.clock(), time.monotonic()
        mine = self.tier_now(me, t)
        return not any(self.tier_now(w, t) < mine for other in self._resource_lanes(ln) if other is not ln
                       for w in other.waiting if w[0] <= USER or other.cool_until <= now)

    @staticmethod
    def _foreground_demand(ln: Lane) -> bool:
        """这个后端上有没有当面（USER）调用在途或在排队：只有存在竞争时，等压缩锁的前台整理才需要升到 USER 档。"""
        return (any(e.prio <= USER and not e.preempted for e in ln.inflight)
                or any(w[0] <= USER for w in ln.waiting))

    # ---------- 排太久的往前挪（R3-23） ----------
    def tier_now(self, w: tuple[int, int, float], t: float | None = None) -> int:
        """排队的这一个现在算哪档：事件和目标两档每排满 runs.toml model.age_promote_s（默认 120 秒）升一档，最多升到到点，不升到交办——
        积压时排久了的调用比手机那一步先进队，升到交办就会同档先来先到、排在它前面（11-12 手机首字 25–45 s）。
        闲时档不升（SCHED-IDLE 规则 4）：排多久都不排到有人等的事前面，档内先来先到。"""
        prio, _, t0 = w
        step = float(pol("age_promote_s", 120))
        if prio <= SCHEDULED or prio >= IDLE or step <= 0:
            return prio
        waited = (self.clock() if t is None else t) - t0
        return max(SCHEDULED, prio - int(max(0.0, waited) // step))

    def head(self, ln: Lane) -> tuple[int, int, float] | None:
        """队里下一个该放的：按现在的档（含升档），同档先来先到。"""
        if not ln.waiting:
            return None
        t = self.clock()
        return min(ln.waiting, key=lambda w: (self.tier_now(w, t), w[1]))

    @staticmethod
    def _lane_key(prov: Any) -> str | tuple[str, str]:
        key = getattr(prov, "name", None) or str(prov)
        resource = explicit_resource(prov)
        # 平台偏好生成的 engine:<名称> 和未设上限是同一条路。切到另一显式资源仍分开。
        return (key, resource.resource_id) if resource and resource.resource_id != f"engine:{key}" else key

    def bind_providers(self, providers: list) -> None:
        """同步已用通道的配置。排队、收尾和自检持有的旧 Provider 不能把新上限覆盖回去。"""
        self._providers = {self._lane_key(p): p for p in providers}
        for idx, ln in list(self.lanes.items()):
            ln.retired = idx not in self._providers
            if ln.retired:
                self._prune_retired(ln)
            else:
                ln.prov = self._providers[idx]
                ln.resource = explicit_resource(ln.prov)
                ln.wake()

    def _prune_retired(self, ln: Lane) -> None:
        # 已进门的请求和排队者仍持有此对象，最后一位退出前必须参与同资源的硬槽计数。
        if ln.retired and not ln.inflight and not ln.waiting:
            idx = self._lane_key(ln.prov)
            if self.lanes.get(idx) is ln:
                del self.lanes[idx]

    def bound_capacity(self, providers: Iterator[Any] | None) -> int | None:
        """只看当前绑定且在聊天链里的来源。首次调用前也能读到新来源的容量。"""
        if not self._providers:
            return None
        keys = self._providers.keys() if providers is None else {self._lane_key(p) for p in providers}
        return max((self.effective_cap(self.lane(self._providers[key])) for key in keys if key in self._providers),
                   default=None)

    def lane(self, prov: Any) -> Lane:
        idx = self._lane_key(prov)
        if self._providers is not None:
            prov = self._providers.get(idx, prov)
        ln = self.lanes.get(idx)
        if ln is None:
            key = idx[0] if isinstance(idx, tuple) else idx
            ln = Lane(key, prov)
            ln.retired = self._providers is not None and idx not in self._providers
            if not ln.retired:
                self.lanes[idx] = ln
        else:
            ln.resource = explicit_resource(prov)
            ln.prov = prov
        return ln

    def cap(self, ln: Lane) -> int:
        """这个后端现在的名额：设定的 N，降过档就是降下来的 n（平稳够久了先一个一个加回去）。"""
        full = max(1, int(self._capacity(ln.prov)))
        if ln.n is None:
            return full
        if ln.n >= full:
            ln.n = ln.why = None
            return full
        calm = float(pol("adapt_calm_s", 600))
        if self.clock() - ln.down_at >= calm and self.saturated(ln, calm):
            ln.n += 1
            ln.down_at = self.clock()
            log.info("模型门：%s 平稳了 %.0f 分钟，同时处理加回到 %d 个（设定 %d 个）", ln.key, calm / 60, ln.n, full)
            if ln.n >= full:
                ln.n = ln.why = None
                return full
        return ln.n

    def efficiency(self, ln: Lane) -> float | None:
        """最近几次出字速度相对「同样活跃并发下该有的速度」的中位数：1 = 正常，掉到 adapt_slow_ratio 以下算变慢。
        该有的速度 = 只有一个在途时的速度 × min(1, N ÷ 当时的活跃并发)：活跃数不超过名额 N 时不该变慢，超过了按份额摊。
        所以「活跃 2 个就慢到三分之一」和「活跃 8 个才慢到三分之一」含义不同——前者是引擎有问题，后者大半是排得满。样本不够返回 None。"""
        if not ln.solo or len(ln.rates) < int(pol("adapt_samples", 5)) or len(ln.solo) < 3:
            return None
        solo, n = statistics.median(ln.solo), max(1, int(self._capacity(ln.prov)))
        effs = [r / (solo * min(1.0, n / max(k, 1.0))) for r, k in zip(ln.rates, ln.ks)]
        return statistics.median(effs)

    def saturated(self, ln: Lane, window: float) -> bool:
        """往上加之前问：最近 window 秒里活跃并发有没有顶到当前名额（≥ activity.saturate_ratio × 名额），而且这时每个请求的速度还没掉到阈值以下。
        没顶到就不加（平稳不是加的理由，没人用就没必要涨）；速度样本不够时只看有没有顶到。activity.raise_needs_saturation = false 退回「平稳满了就加」。"""
        if not act_pol("raise_needs_saturation", True):
            return True
        now = self.clock()
        need = max(1, math.ceil(float(act_pol("saturate_ratio", 0.8)) * (ln.n if ln.n is not None else self.cap_full(ln))))
        if ln.peak_active(now - window, now) < need:
            return False
        eff = self.efficiency(ln)
        return eff is None or eff >= float(pol("adapt_slow_ratio", 1 / 3))

    def cap_full(self, ln: Lane) -> int:
        return max(1, int(self._capacity(ln.prov)))

    def physical_max(self, ln: Lane) -> int | None:
        """显式物理资源上限：当前 lane 与同 resource_id 上在途 / 排队的别名里最小的 max_inflight；未绑定资源返回 None。"""
        if ln.resource is None:
            return None
        group = list(self._active_resource_group(ln))
        caps = [other.resource.max_inflight for other in group if other.resource is not None]
        return min(caps) if caps else int(ln.resource.max_inflight)

    def effective_cap(self, ln: Lane) -> int:
        """这个后端此刻真正可用的名额：配置容量（含降档）与显式物理上限取小；未绑定资源时就是 cap(ln)。"""
        cap = max(1, int(self.cap(ln)))
        pm = self.physical_max(ln)
        return min(cap, pm) if pm is not None else cap

    # ---------- 自动降档（CONCURRENCY.md） ----------
    def adapts(self, ln: Lane) -> bool:
        """只管自己的后端（本机 / 局域网 / 自己的服务器）：朋友的分享按对方给的数，付费云端按量计费不会被压垮。"""
        return bool(pol("adapt", True)) and kind_of(ln.prov) == "own"

    def step_down(self, prov: Any, why: str) -> None:
        """后端报错、断开、首字超时或明显变慢：同时处理的数减半，最低降到 1（不再有固定 adapt_slow_floor=2），
        平稳 model.adapt_calm_s 之后一个一个加回去。几路同时出错只减一次（model.adapt_gap_s 内不再减），
        但每次出事都把「平稳」重新算起。"""
        ln = self.lane(prov)
        if not self.adapts(ln):
            return
        now = self.clock()
        cur = self.cap(ln)
        ln.down_at = now
        # 最低降到 1：物理能力未知时不能留一个固定双路地板把引擎与交办挤成一路之外的假下限。
        floor = 1
        if cur <= floor or now - ln.halved_at < float(pol("adapt_gap_s", 30)):
            if ln.n is not None:
                ln.why = why
            return
        ln.n, ln.why, ln.halved_at = max(floor, cur // 2), why, now
        ln.rates.clear()
        ln.ks.clear()
        log.warning("模型门：%s %s，同时处理从 %d 个降到 %d 个，平稳 %.0f 分钟后加回 1 个", ln.key,
                    "报错或连不上" if why == "error" else "明显变慢", cur, ln.n, float(pol("adapt_calm_s", 600)) / 60)

    def observe(self, prov: Any, result: Any, seconds: float, alone: bool, *, active: float | None = None,
                gen_s: float | None = None, ttft: float | None = None) -> None:
        """一次调用做完：按输出 token 数和生成用时记出字速度（gen_s = 首字到结束；不知道首字时刻就用整次调用的 seconds）。
        active 是这次生成期间的平均活跃并发（没给：只有它一个在途按 1，否则按 2）。变慢按「相对这个活跃并发该有的速度」比（efficiency），
        也记进实测表（perf）给「测到的最佳并发」用。"""
        ln = self.lane(prov)
        if not self.adapts(ln) or seconds <= 0:
            return
        usage = getattr(result, "usage", None)
        toks = usage.get("completion_tokens") if isinstance(usage, dict) else None
        if not isinstance(toks, int) or toks < int(pol("adapt_min_tokens", 32)):
            return
        if not gen_s or gen_s <= 0:
            return  # 没收到首字时刻（非流式）：整次用时含排队后的预填充，不是解码速度，不拿来判慢（排队更不算：seconds 本来就从排到名额后起算）
        rate = toks / gen_s
        k = float(active) if active is not None and active > 0 else (1.0 if alone else 2.0)
        ln.rates.append(rate)
        ln.ks.append(k)
        ln.perf.append((self.clock(), k, rate, ttft))
        if alone:
            ln.solo.append(rate)
        eff = self.efficiency(ln)
        if eff is not None and eff < float(pol("adapt_slow_ratio", 1 / 3)):
            self.step_down(prov, "slow")

    # ---------- 活跃并发的观察与实测 ----------
    def measured_best(self, prov: Any) -> dict:
        """测到的最佳并发：最近一段时间（activity.best_window_s）里，按当时的活跃并发分档，每档取单请求速度的中位数 r(k)，总吞吐 T(k) = k × r(k)；
        每档至少 activity.best_min_samples 个样本、至少两档才算。最佳 = 总吞吐不再明显增长的最小并发（离最高总吞吐不到 activity.best_gain_min）。
        最高总吞吐出现在测到的最大并发、而且还在涨：说明还没测到顶，best 为 None、at_least 给测到的最大并发。重启后从零开始。
        只是建议值：设置里显示，用户手填的永远优先。"""
        ln = self.lane(prov)
        now, keep = self.clock(), float(act_pol("best_window_s", 21600))
        by: dict[int, list[float]] = {}
        for t, k, r, _ in ln.perf:
            if now - t <= keep:
                by.setdefault(max(1, round(k)), []).append(r)
        need = int(act_pol("best_min_samples", 3))
        curve = [(k, statistics.median(rs), len(rs)) for k, rs in sorted(by.items()) if len(rs) >= need]
        out: dict[str, Any] = {"best": None, "at_least": None, "samples": sum(len(v) for v in by.values()),
                               "curve": [{"k": k, "per_req": round(r, 1), "total": round(k * r, 1), "n": n} for k, r, n in curve]}
        if len(curve) < 2:
            return out
        tp = [(k, k * r) for k, r, _ in curve]
        top, gain = max(t for _, t in tp), float(act_pol("best_gain_min", 0.1))
        best = min(k for k, t in tp if t >= top * (1 - gain))
        if best == tp[-1][0] and tp[-1][1] > tp[-2][1] * (1 + gain):
            out["at_least"] = best  # 还在涨：测到的最大并发上总吞吐还没停
        else:
            out["best"] = best
        return out

    def activity(self, prov: Any) -> dict:
        """这个后端此刻的活跃并发：我的 / 朋友的、预填充 / 流式；以及最近 activity.window_s 秒的平均和峰值。"""
        ln = self.lane(prov)
        return self._activity(ln)

    def _activity(self, ln: Lane) -> dict:
        now, win = self.clock(), float(act_pol("window_s", 120))
        mine, friends = ln.counts()
        live = [e for e in ln.inflight if not e.preempted]
        return {"mine": mine, "friends": friends, "active": mine + friends,
                "prefill": sum(1 for e in live if e.first_at is None), "streaming": sum(1 for e in live if e.first_at is not None),
                "waiting": len(ln.waiting), "waiting_friends": len(ln.friend_waiting & {w[1] for w in ln.waiting}),
                "avg": round(ln.avg_active(now - win, now), 2), "peak": ln.peak_active(now - win, now)}

    def own_active(self, own_only: bool = True) -> dict:
        """所有（自己的）后端上活跃并发合计：我的 / 朋友的、排队等名额的我的 / 朋友的、在途的任务 key。
        own_only：只数 kind = own 的后端（付费云端不受本机引擎限制）；一个都没有就数全部。"""
        lanes = [ln for ln in self.lanes.values() if not own_only or kind_of(ln.prov) == "own"] or list(self.lanes.values())
        out: dict[str, Any] = {"mine": 0, "friends": 0, "waiting": 0, "waiting_friends": 0, "owners": set(), "prefill": 0, "streaming": 0}
        for ln in lanes:
            m, f = ln.counts()
            wf = len(ln.friend_waiting & {w[1] for w in ln.waiting})
            out["mine"] += m
            out["friends"] += f
            out["waiting_friends"] += wf
            out["waiting"] += max(0, len(ln.waiting) - wf)
            out["owners"].update(ln.waiting_owner.values())
            for e in ln.inflight:
                if e.preempted:
                    continue
                if e.owner:
                    out["owners"].add(e.owner)
                out["prefill" if e.first_at is None else "streaming"] += 1
        return out

    def lane_view(self, prov: Any) -> dict:
        """设置 › 模型 那一行用：设定的 N、现在实际用几个、为什么降了。"""
        ln = self.lane(prov)
        return {"set": max(1, int(self._capacity(ln.prov))), "now": self.cap(ln), "why": ln.why if ln.n is not None else None}

    def idle_room(self, ln: Lane) -> bool:
        """闲时档还能不能再进一个：最多占「名额 − 1」个，留一个给有人等的事（SCHED-IDLE 规则 2）；名额只有 1 的后端照样能用这一个。"""
        return sum(1 for e in ln.inflight if e.prio >= IDLE and not e.preempted) < max(1, self.cap(ln) - 1)

    # ---------- 用户优先：后台让路（runs.toml [admission] user_priority / max_background_concurrent） ----------
    @staticmethod
    def bg_inflight(ln: Lane) -> int:
        """这个后端上「后台」档（第 3 档及更低：到点、事件、目标、闲时）在途的件数。
        当面（第 1 档）和交办（第 2 档）不算后台：它们都是有人在等的，各有自己的名额。
        朋友经中继来的请求也不算：它们按分享名额（share_host / 席位）和 model.share_preempt_from 管，不占本机后台的名额。"""
        return sum(1 for e in ln.inflight if not e.preempted and not e.friend and e.prio > DELEGATED)

    def spare_for_schedule(self, ln: Lane) -> bool:
        """到点老票（SCHEDULED）能不能在用户优先让路的拒绝分支借一个空位推进一次：
        只 own 后端，当前名额和同组显式硬槽都至少 2，总闸不是单席；同组未实际释放的 inflight 总数留出位置，
        并至少保留一席给前台；不允许已有后台在途（含已撤下还没真正释放的），也不允许有 USER / DELEGATED 排队
        （未绑定物理资源的组，用户优先是全局的，要跨所有后端看排队）。"""
        if kind_of(ln.prov) != "own":
            return False
        group = self._resource_lanes(ln)
        limit = self.effective_cap(ln)
        if limit < 2 or any(e.prio > DELEGATED for other in group for e in other.inflight):
            return False
        foreground_lanes = group if ln.resource else self.lanes.values()
        if any(w[0] <= DELEGATED for other in foreground_lanes for w in other.waiting):
            return False
        # 有当面请求在执行时可用剩余席位。前台还在准备输入时留一席，不让交办和定时占满。
        reserve = not any(e.prio == USER and not e.preempted for other in group for e in other.inflight)
        return (sum(len(other.inflight) for other in group) + reserve < limit
                and self.total() + reserve < self.total_max())

    def _background_room(self, ln: Lane, waiter: tuple[int, int, float] | None) -> bool:
        if FRIEND.get():
            return True
        if waiter is not None and waiter[0] <= DELEGATED:
            return True
        f = self.background_limits
        if f is None:
            return True
        try:
            mx, hold_for_user = f()
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 口径读不出来不能让后台全卡死
            log.warning("模型门：读后台上限出错，这次不拦", exc_info=True)
            return True
        if hold_for_user and self._user_on_resource(ln):
            allowed = False
            if waiter and waiter[0] == SCHEDULED and (key := TASK.get()) and self.scheduled_waiting is not None:
                try:
                    due = self.scheduled_waiting(key, self.clock() - waiter[2])
                except (AttributeError, LookupError, TypeError, ValueError, RuntimeError):  # 无法确认等待时间，保留前台余位
                    log.warning("模型门：读到点任务状态出错，这次不放到点例外", exc_info=True)
                    due = False
                allowed = due and self.spare_for_schedule(ln)
            if not allowed:
                return False
        if mx is None:
            return True
        bg = sum(self.bg_inflight(other) for other in self._resource_lanes(ln))
        return bg < max(0, int(mx))

    def background_room(self, ln: Lane) -> bool:
        """后台这一档此刻能不能进门：用户当面在等就让到 0（这一轮说完立刻放），其余时候不超过后台同时在调的上限。
        口径由任务闸门装进来（Admission.background_limits）；没装 = 旧行为，不拦。朋友的请求不拦（见 bg_inflight）。
        公开入口不带到点档位：保守按普通后台处理；只有 _wait_turn 按实际排队档位走 _background_room。"""
        return self._background_room(ln, None)

    def wake_all(self) -> None:
        """让所有后端的排队者都再看一眼：用户当面的回合结束、后台解禁时叫一次，后台调用不必等 poll_s 兜底。"""
        for ln in self.lanes.values():
            ln.wake()

    # ---------- 进门 / 出门 ----------
    def _make_room(self, ln: Lane, prio: int = USER) -> Entry | None:
        """用户当面 / 交办来了、名额满了：撤掉在途里该档以下（_preempt_floor 起往下）、最晚开始、还能撤（没往外吐字）的那一个。返回被撤的。
        朋友的分享另算（用户 11-13「后台不能挤掉当面那句」）：不看本机名额满没满——朋友那边的中继按分享方所有朋友合计排队，本机名额没满也可能轮不上——
        从 model.share_preempt_from（默认事件档）起往下，在途的全撤，撤下的照常排回原位重做（中继收到取消就停那边的请求）。"""
        share = kind_of(ln.prov) == "share" and prio <= USER
        group = self._resource_lanes(ln)
        # 已发出的撤销会腾出空间，等待真实 release 即可，不要每次轮询再撤一条。
        limit = self.physical_max(ln) if ln.resource is not None else None
        saturated = bool(ln.resource) and sum(self.busy(other) for other in group) >= (limit or ln.resource.max_inflight)
        if not share and not saturated and self.busy(ln) < self.effective_cap(ln):
            return None
        low = self._low_share() if share else self._preempt_floor(prio)
        cands = [e for other in (group if saturated and not share else (ln,)) for e in other.inflight
                 if e.prio >= low and not e.preempted and e.task is not None and not e.task.done() and e.can_preempt()]
        if not cands:
            return None
        if share:
            out = None
            for e in sorted(cands, key=lambda e: (e.prio, e.started), reverse=True):
                if e.task.cancel():
                    self._mark(e)
                    e.yielded_to = prio
                    out = out or e
            return out
        victim = max(cands, key=lambda e: (e.prio, e.started))
        if victim.task.cancel():
            self._mark(victim)
            victim.yielded_to = prio
            (victim.lane or ln).note(self.clock())
            return victim
        return None

    @staticmethod
    def _low() -> int:
        """从哪一档起能撤（runs.toml model.preempt_from；当面和交办从不撤）。"""
        return max(tier_of(pol("preempt_from", "background"), IDLE), DELEGATED)

    @staticmethod
    def _low_delegated() -> int:
        """交办档排到队头、名额满了时，从哪一档起能让路（runs.toml model.delegated_preempt_from，默认 scheduled = 第 3 档起：系统自己发起的都让交办先走）。
        当面和交办之间不互撤，所以最高只能写到 scheduled。"""
        return max(tier_of(pol("delegated_preempt_from", "scheduled"), SCHEDULED), SCHEDULED)

    def _preempt_floor(self, prio: int) -> int:
        """USER 与 DELEGATED 统一使用交办档的下限（不再出现当面只能撤闲时、交办却能撤到点的倒挂）；其余档用 _low()。"""
        return self._low_delegated() if prio <= DELEGATED else self._low()

    @staticmethod
    def _low_share() -> int:
        """朋友的分享上从哪一档起能撤（runs.toml model.share_preempt_from，默认 event：主动工单、目标、闲时的都让当面先走；到点的和交办的不撤）。"""
        return max(tier_of(pol("share_preempt_from", "event"), EVENT), SCHEDULED)

    def _drop_eager(self, ln: Lane) -> int:
        """用户开口：preempt_on_user 里的后台生成（后台档、还能撤的）不管名额满没满都撤下。
        显式资源只撤本资源的同组别名；未配置资源照旧所有后端一起。返回撤了几个。"""
        low = self._low()
        lanes = self._resource_lanes(ln) if ln.resource else self.lanes.values()
        n = 0
        for target in lanes:
            for e in target.inflight:
                if e.eager and e.prio >= low and not e.preempted and e.task is not None and not e.task.done() and e.can_preempt() and e.task.cancel():
                    self._mark(e)
                    n += 1
        return n

    def _entry(self, ln: Lane, prio: int, place: tuple[int, float] | None = None,
               resource_lease: ResourceLeaseGrant | None = None,
               resource_lease_deadline: float | None = None) -> Entry:
        """进门：记下它是谁的（朋友 / 我的）、属于哪个后台任务、请求发出的时刻，活跃并发记一笔。"""
        now = self.clock()
        e = Entry(prio, place=place, friend=FRIEND.get(), owner=TASK.get(), sent_at=now, clk=self.clock, lane=ln)
        e.resource_lease = resource_lease
        e.resource_lease_deadline = resource_lease_deadline
        ln.inflight.append(e)
        ln.note(now)
        if e.owner:
            self._called(e.owner)
        return e

    def _called(self, owner: str) -> None:
        if self.on_call is not None:
            try:
                self.on_call(owner)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 登记不上不挡调用
                log.warning("模型门：登记任务开始调用出错", exc_info=True)

    def user_on(self) -> bool:
        if self.user_active is not None:
            return bool(self.user_active())
        return any(e.prio <= USER and not e.preempted for ln in self.lanes.values() for e in ln.inflight) or \
            any(w[0] <= USER for ln in self.lanes.values() for w in ln.waiting)

    async def _user_quiet(self, ln: Lane) -> None:
        """首屏生成开始 / 重做前：等用户这一轮说完，最多 runs.toml model.eager_wait_max_s（他一直在聊也不把首屏饿死）。
        显式资源只看本资源的用户在途 / 排队；未配置资源照旧看全局 user_on。"""
        t0, cap = self.clock(), max(0.0, float(pol("eager_wait_max_s", 600)))
        while cap > 0 and self._user_on_resource(ln) and self.clock() - t0 < cap:
            await asyncio.sleep(float(pol("poll_s", 0.5)))

    # ---------- 总闸（T-233） ----------
    @staticmethod
    def busy(ln: Lane) -> int:
        """这个后端上真占着的：已经撤下、正在收尾的不算。"""
        return sum(1 for e in ln.inflight if not e.preempted)

    def total(self) -> int:
        """所有后端加起来还没真正 release 的在途请求（含被撤下、正在收尾的）：总闸按它算，避免短暂超额。"""
        return sum(len(ln.inflight) for ln in self.lanes.values())

    def total_max(self) -> int:
        """所有后端合计的总闸：runs.toml model.total_max > 0 时是显式上限；0 / 未设时按有效容量动态推导。"""
        try:
            cap = int(pol("total_max", 0) or 0)
        except (TypeError, ValueError):
            cap = 0
        if cap > 0:
            return cap
        total = 0
        for ln in self.lanes.values():
            capacity = self.effective_cap(ln)
            if ln.retired:  # 旧请求仍计入总在途，但不把删除来源的空闲名额留给新请求。
                capacity = min(capacity, len(ln.inflight) + len(ln.waiting))
            total += capacity
        return total

    def total_ok(self) -> bool:
        """所有后端加起来在途的没到总闸（当面也受它管，不冲到连接池上限）。"""
        return self.total() < self.total_max()

    async def acquire(self, prov: Any, prio: int, place: tuple[int, float] | None = None,
                      *, attempt: int = 1) -> Entry:
        """进门。place：被撤下的那次调用原来的位置，重排时排回原位（升档也照原来的进队时刻算）。
        所有档统一受名额 / 硬槽 / 总闸 / 后台与闲时规则约束；当面与交办先尝试撤让，撤不掉就在队头等真实释放。"""
        ln = self.lane(prov)
        if ln.retired:  # 临时自检或切换前已取得的引用，只在实际排队和占槽期间登记。
            self.lanes[self._lane_key(prov)] = ln
        me = (prio, *place) if place is not None else (prio, next(self._seq), self.clock())
        ln.waiting.append(me)
        if FRIEND.get():
            ln.friend_waiting.add(me[1])
        if (owner := TASK.get()):
            ln.waiting_owner[me[1]] = owner
            self._called(owner)  # 排上队也算「开始调模型了」：任务闸门不再把它当刚放行的
        waited_to = 0.0  # 已经为哪一次退避等过（退避又被拉长才再等）
        # 同一个排队号被抢占后重做时 attempt 会变（run 里每次重试 +1）：request_id 带上 attempt，
        # 新租约不与旧租约撞 owner_task/attempt（避免 authority 判 ALREADY_ACTIVE 让整次调用失败）
        request_id = f"{self._lease_instance_id}:{me[1]}:{attempt}"
        t0, ahead = time.monotonic(), self._ahead(ln) if prio < IDLE else ()  # 闲时档不记日志，热路径上不白算
        with waiting_resource():  # 资源入口：开始排队 / 拿到名额，报给当前这次执行的钟
            e = await self._wait_turn(ln, me, prio, waited_to, request_id=request_id, attempt=attempt)
        waited = time.monotonic() - t0
        if prio < IDLE and waited >= float(pol("log_wait_s", 2.0)):
            log.info("模型门：%s %s档排了 %.1f s，进队时在途 %s", ln.key, TIERS[prio], waited, self._ahead_text(ahead))
        return e

    def _ahead(self, ln: Lane) -> tuple[tuple[int, str, str | None, float], ...]:
        """进队时这个后端上占着名额的是谁：(档, role, 后台任务 key, 已跑秒)。只取数，排了够久才拼成字（_ahead_text）。"""
        now = self.clock()
        return tuple((e.prio, e.role, e.owner, now - e.sent_at) for e in ln.inflight if not e.preempted)

    @staticmethod
    def _ahead_text(ahead: tuple) -> str:
        """日志里看被谁挡的：先是各档计数，再展开每一项「档:role:任务:已跑秒」。"""
        n = [0] * len(TIERS)
        for prio, *_ in ahead:
            n[prio] += 1
        head = " ".join(f"{TIERS[i]}={c}" for i, c in enumerate(n) if c) or "无"
        who = ", ".join(f"{TIERS[p]}:{r or '?'}:{o or '-'}:{t:.0f}s" for p, r, o, t in sorted(ahead, key=lambda a: -a[3])[:8])
        return f"{head} [{who}]" if who else head

    def _resource_lease_managed(self, ln: Lane) -> bool:
        return bool(ln.resource and self.resource_leases is not None
                    and self.resource_leases.manages(ln.resource.resource_id))

    async def _wait_turn(self, ln: Lane, me: tuple[int, int, float], prio: int, waited_to: float,
                         *, request_id: str, attempt: int) -> Entry:
        waited = _WAITED_COMPACTION.get() if prio == IDLE else None
        try:
            while True:
                # 后来的前台可能正在等同一把压缩锁。沿用原排队号和时间，取消等待后还原闲时档。
                if waited is not None:
                    if waited():
                        target = USER if self._foreground_demand(ln) else DELEGATED
                    else:
                        target = IDLE
                    if target != prio:
                        prio = target
                        index = ln.waiting.index(me)
                        me = (prio, me[1], me[2])
                        ln.waiting[index] = me
                t = time.monotonic()
                if prio > USER and ln.cool_until > waited_to and t < ln.cool_until:
                    waited_to = ln.cool_until
                    await asyncio.sleep(waited_to - t)
                    continue
                if prio <= USER:
                    self._drop_eager(ln)
                    self._make_room(ln, prio)
                elif prio == DELEGATED and me[1] not in ln.friend_waiting and self._at_head(ln, me):
                    self._make_room(ln, prio)  # 交办排到队头、名额被系统自己发起的活占满：让最低档的那个让路（朋友的请求不走这条）
                room = (len(ln.inflight) < self.effective_cap(ln) and self._hard_ok(ln) and self.total_ok()
                        and (prio < IDLE or self.idle_room(ln)) and self._background_room(ln, me))
                if room and self._at_head(ln, me):
                    resource_lease = None
                    resource_lease_deadline = None
                    try:
                        if self._resource_lease_managed(ln):
                            lease_request_started = time.monotonic()
                            acquire_task = asyncio.ensure_future(self.resource_leases.acquire(
                                ln.resource.resource_id, request_id, attempt
                            ))
                            try:
                                resource_lease = await asyncio.shield(acquire_task)
                            except asyncio.CancelledError:
                                self._drop_late_lease(acquire_task)
                                raise
                            if resource_lease is None:
                                await asyncio.sleep(float(pol("poll_s", 0.5)))
                                continue
                            resource_lease_deadline = lease_request_started + resource_lease.ttl_s
                            if time.monotonic() >= resource_lease_deadline:
                                raise ResourceLeaseUnavailable(
                                    f"shared model resource lease expired before provider request start "
                                    f"({resource_lease.resource_id})"
                                )
                            # 等共享租约期间名额 / 硬槽 / 总闸 / 后台限制可能已变：返回后必须复核，
                            # 不够就立刻把这个已授予的租约还掉，回到队里重新等。
                            still = (len(ln.inflight) < self.effective_cap(ln) and self._hard_ok(ln) and self.total_ok()
                                     and (prio < IDLE or self.idle_room(ln)) and self._background_room(ln, me)
                                     and self._at_head(ln, me))
                            if not still:
                                grant, resource_lease = resource_lease, None
                                await self._release_grant(grant)
                                await asyncio.sleep(float(pol("poll_s", 0.5)))
                                continue
                        ln.waiting.remove(me)
                        e = self._entry(
                            ln, prio, place=(me[1], me[2]), resource_lease=resource_lease,
                            resource_lease_deadline=resource_lease_deadline,
                        )
                        resource_lease = None  # 所有权交给 Entry，_run/finally 负责还
                        ln.served[prio] += 1
                        self._wake_group(ln)  # 名额还有剩时下一个 / 同组别名也该看一眼
                        return e
                    finally:
                        if resource_lease is not None:
                            await self._release_grant(resource_lease)
                fut = asyncio.get_running_loop().create_future()
                ln.wakers.append(fut)
                try:
                    await asyncio.wait({fut}, timeout=float(pol("poll_s", 0.5)))
                finally:
                    if not fut.done():  # 超时或取消时 wake() 没有清走这次等待
                        ln.wakers.remove(fut)
                        fut.cancel()
        finally:
            ln.friend_waiting.discard(me[1])
            ln.waiting_owner.pop(me[1], None)
            if me in ln.waiting:
                ln.waiting.remove(me)
                self._wake_group(ln)
                self._prune_retired(ln)

    def release(self, prov: Any, e: Entry) -> None:
        ln = e.lane if e.lane is not None else self.lane(prov)
        full = not self.total_ok()
        if e in ln.inflight:
            ln.inflight.remove(e)
            ln.note(self.clock())
            self._prune_retired(ln)
        if full:  # 总闸满着时放出的名额别的后端也在等
            for other in self.lanes.values():
                other.wake()
        else:
            self._wake_group(ln)
        if self.on_release is not None:
            try:
                self.on_release()
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
                log.warning("模型门：释放后通知任务闸门出错", exc_info=True)

    async def _release_grant(self, grant: ResourceLeaseGrant) -> None:
        if grant is None or self.resource_leases is None:
            return
        try:
            await self.resource_leases.release(grant)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            # The authority keeps the slot until its lease expires. Never use a local fallback.
            log.warning("模型门：资源租约释放未确认（%s），等待租约到期回收", grant.resource_id, exc_info=True)
            raise

    def _drop_late_lease(self, acquire_task: asyncio.Future) -> None:
        """acquire 在等待中被取消：若后台线程随后仍授予了租约，立即还掉，不让它占着一个槽到 TTL。"""
        def done(task: asyncio.Future) -> None:
            if task.cancelled():
                return
            exc = task.exception()
            if exc is not None:
                return
            grant = task.result()
            if grant is None:
                return
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            loop.create_task(self._release_grant(grant))
        if acquire_task.done():
            done(acquire_task)
        else:
            acquire_task.add_done_callback(done)

    async def _release_resource_lease(self, e: Entry) -> None:
        grant = e.resource_lease
        if grant is None or self.resource_leases is None:
            return
        e.resource_lease = None
        await self._release_grant(grant)

    async def _keep_resource_lease(self, e: Entry, task: asyncio.Future) -> None:
        grant = e.resource_lease
        if grant is None or self.resource_leases is None:
            return
        interval = max(0.05, grant.ttl_s / 3.0)
        while not task.done():
            await asyncio.sleep(interval)
            if task.done():
                return
            deadline = e.resource_lease_deadline
            remaining = deadline - time.monotonic() if deadline is not None else 0.0
            if remaining <= 0.0:
                e.resource_lease_error = ResourceLeaseLostUnknown(
                    f"shared model resource lease expired while the provider request was active "
                    f"({grant.resource_id})"
                )
                task.cancel()
                return
            renew_started = time.monotonic()
            try:
                renewed = await asyncio.wait_for(self.resource_leases.renew(grant), timeout=remaining)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as exc:
                e.resource_lease_error = ResourceLeaseLostUnknown(
                    f"shared model resource renewal failed ({grant.resource_id})"
                )
                e.resource_lease_error.__cause__ = exc
                task.cancel()
                return
            e.resource_lease_deadline = renew_started + grant.ttl_s
            if not renewed:
                e.resource_lease_error = ResourceLeaseLostUnknown(
                    f"shared model resource lease was lost ({grant.resource_id})"
                )
                task.cancel()
                return

    async def run(self, prov: Any, call: Callable[[], Awaitable[T]], *, prio: int | None = None, role: str = "chat",
                  preemptible: Callable[[], bool] | None = None, cost: int | None = None) -> T:
        """过门调一次：排到了就调 call()；进行中被用户当面说话撤掉，就排回原来的位置、轮到了再从头调一次 call()。
        call 每次返回一个新的协程；preemptible() 为假（已经往外吐了字）时不会被撤。
        同一次调用最多被撤 runs.toml model.max_redo 次（默认 3）：再轮到时不再能撤，用户连着说话也不会让它一直白算。"""
        p = guess(role) if prio is None else prio
        place, redo = None, 0
        lease_attempt = 0
        hot = p >= self._low() and eager(JOB.get())  # 用户自己点的（交办档）不算
        n_cost = max(0, int(COST.get() if cost is None else cost))
        while True:
            if hot:
                await self._user_quiet(self.lane(prov))
            lease_attempt += 1
            e = await self.acquire(prov, p, place, attempt=lease_attempt)
            e.role = role
            ln = self.lane(prov)
            keeper = None
            try:
                if p > USER and (ln.rpm_limiter is not None or ln.tpm_limiter is not None) and not await ln.rate_take(n_cost):
                    # 等速率时先归还名额，等够后按原位重排。取消等待也不再占槽。
                    place = e.place
                    await self._release_resource_lease(e)
                    self.release(prov, e)
                    ln.served[e.prio] -= 1
                    while not ln.rate_ready(n_cost):
                        await asyncio.sleep(float(pol("poll_s", 0.5)))
                    continue
                started = ON_START.get()
                if started is not None:
                    started()
                alone, t_call = self.busy(self.lane(prov)) <= 1, self.clock()
                tok = ENTRY.set(e)  # call() 里（llm._once_body 收到首字时）靠它找到这一次在途调用；task 创建时复制上下文，出来就还原
                try:
                    task = asyncio.ensure_future(call())
                finally:
                    ENTRY.reset(tok)
                e.task, e.eager = task, hot
                if e.resource_lease is not None:
                    keeper = asyncio.create_task(self._keep_resource_lease(e, task))
                if preemptible is not None:
                    e.can_preempt = preemptible
                if redo >= int(pol("max_redo", 3)):
                    e.can_preempt = lambda: False
                res = await task
                if e.resource_lease_error is not None:
                    raise e.resource_lease_error
                if (e.resource_lease is not None and e.resource_lease_deadline is not None
                        and time.monotonic() >= e.resource_lease_deadline):
                    raise ResourceLeaseLostUnknown(
                        f"shared model resource lease expired before the provider request finished "
                        f"({e.resource_lease.resource_id})"
                    )
                t_end = self.clock()
                gen0 = e.first_at if e.first_at is not None else t_call
                self.observe(prov, res, t_end - t_call, alone, active=self.lane(prov).avg_active(gen0, t_end),
                             gen_s=(t_end - e.first_at) if e.first_at is not None else None,
                             ttft=(e.first_at - t_call) if e.first_at is not None else None)
                return res
            except asyncio.CancelledError:
                if e.resource_lease_error is not None:
                    raise e.resource_lease_error
                cur = asyncio.current_task()
                if not e.preempted or (cur is not None and cur.cancelling()):
                    raise
            finally:
                try:
                    try:
                        if keeper is not None:
                            keeper.cancel()
                            await asyncio.gather(keeper, return_exceptions=True)
                    finally:
                        await self._release_resource_lease(e)
                finally:
                    # 取消可以落在任一 await 上。本地名额只随本次 Entry 释放，限速重排时已归还。
                    if e in ln.inflight:
                        self.release(prov, e)
            redo, place = redo + 1, e.place
            self.preempted += 1
            self.lane(prov).preempted += 1
            log.info("模型门：%s 上一个%s档的调用（%s）让给%s，排回原位稍后重做（第 %d 次）", self.lane(prov).key, TIERS[p], role,
                     "交办的事" if e.yielded_to == DELEGATED else "用户当面说话", redo)
            cb = ON_PREEMPT.get()
            if cb is not None:
                try:
                    r = cb()
                    if asyncio.iscoroutine(r):
                        await r
                except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 提示发不出去不挡重做
                    log.warning("模型门：被撤下的提示没发出去", exc_info=True)

    # ---------- 退避 ----------
    def backoff(self, prov: Any, status: int | None, retry_after: Any = None) -> float:
        """后端回了 429 / 5xx（或连不上）：按 RetryPolicy 算出等多久，记在这个后端上，非用户当面的调用下次进门时等到那时。
        返回这段时间（用户当面说话不在门口等，调用方自己等这么久再试）。"""
        ln = self.lane(prov)
        d = policy().delay_for(status, retry_after, ln.errors) or 0.0
        ln.errors += 1
        ln.cool_until = max(ln.cool_until, time.monotonic() + d)
        if transient(status):
            self.step_down(prov, "error")
        if d:
            log.warning("模型门：%s 回 %s，整个后端退避 %.1f s（连续第 %d 次）", ln.key, status if status is not None else "连接错误", d, ln.errors)
        return d

    def ok(self, prov: Any) -> None:
        ln = self.lane(prov)
        ln.errors = 0

    def cooling(self, prov: Any) -> float:
        return max(0.0, self.lane(prov).cool_until - time.monotonic())

    # ---------- 观察 ----------
    def busy_above(self, tier: int) -> bool:
        """有比 tier 档更靠前的请求在途或在排队（闲时才跑的活用它判「现在有没有别的活在用模型」）。"""
        return any(e.prio < tier for ln in self.lanes.values() for e in ln.inflight) or \
            any(self.tier_now(w) < tier for ln in self.lanes.values() for w in ln.waiting)

    def status(self) -> dict:
        """runs.status 用：每个后端的名额、各档在途 / 排队、退避剩几秒；以及各档合计排了多少。"""
        t = time.monotonic()
        lanes, queued = [], [0] * len(TIERS)
        for ln in self.lanes.values():
            if ln.retired:
                continue
            inf, q = [0] * len(TIERS), [0] * len(TIERS)
            for e in ln.inflight:
                inf[e.prio] += 1
            for w in ln.waiting:
                p = self.tier_now(w)
                q[p] += 1
                queued[p] += 1
            if not ln.inflight and not ln.waiting and ln.cool_until <= t and not any(ln.served):
                continue
            try:
                basis = capacity_source(ln.prov)[1]
            except (AttributeError, KeyError, TypeError, ValueError):
                basis = "default"
            capacity = self.cap(ln)
            available = max(0, capacity - len(ln.inflight))
            physical_room = self._physical_room(ln)
            if physical_room is not None:
                available = min(available, physical_room)
            lanes.append({"backend": ln.key.split("#")[0], "kind": kind_of(ln.prov), "capacity": capacity,
                          "capacity_set": max(1, int(self._capacity(ln.prov))), "reduced": ln.why if ln.n is not None else None,
                          "resource_id": ln.resource.resource_id if ln.resource else None,
                          "physical_max": self.physical_max(ln), "capacity_basis": basis,
                          "available": available,
                          "in_flight": dict(zip(TIERS, inf)), "queued": dict(zip(TIERS, q)),
                          "cooling_s": round(max(0.0, ln.cool_until - t), 1), "errors": ln.errors, "preempted": ln.preempted,
                          "served": dict(zip(TIERS, ln.served)), "active": self._activity(ln)})
        mx, hold = (None, False)
        if self.background_limits is not None:
            try:
                mx, hold = self.background_limits()
            except (AttributeError, KeyError, TypeError, ValueError, OSError):  # 口径读不出来不影响 status（策略文件读不了 / 覆盖文件坏了 / 接错的 callable）
                log.debug("模型门：读后台上限出错，status 里按不限报", exc_info=True)
                mx, hold = None, False
        return {"backends": lanes, "queued": dict(zip(TIERS, queued)), "preempted": self.preempted,
                "total": self.total(), "total_max": self.total_max(),
                "background": {"max": mx, "hold_for_user": bool(hold), "in_flight": sum(self.bg_inflight(ln) for ln in self.lanes.values()),
                               "user_waiting": self.user_on()}}
