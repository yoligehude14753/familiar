# 手机任务的调度（docs/design/phone-tasks.md §2–§5）：Mika 任务中心的 Core 版，按 Mika main@c8178d2 的语义照搬，出处与改动见 third_party/mika/phone-tasks.md。
#   Inbox   ← core/run/RunInbox.kt：运行中输入的唯一入口。插话（steer）排队、下一次调模型前交给操作器；回答（answer）/ 交还（hand_back）
#             交给正在等的那一处（ask_user、交给用户、做完待续）；close_unless_steered：要收尾时还有插话就不收。
#   Center  ← task/TaskRegistry.kt（TaskCenter.tryStart / onEnded / cancelIfQueued）+ task/ResourceScheduler.kt（reserveApp）：
#             一台手机一个。同对话已有一件 → 排在它后面（FollowUpQueue）；不同对话、正在操作的不到上限、App 没被占 → 开始；否则排队，回第几个。
#             结束一件后按先后放行：先续上让过路的（paused），再按队列先后，跳过所在对话已有一件在跑的、App 被占的。
#   detect  ← task/ParallelCapability.kt：安卓 14+、不是低内存、第二块屏没建失败过才并行，上限默认 2、最多 3；旧版手机不报就是 1。
# 和 Mika 不同的两处（原因见设计文档 §3）：等用户回答 / 批准 / 做完待续 / 让路中的任务不占「正在操作」的名额（它们不碰输入，
# 11-11 实测等批的那件把整台手机占了 10 分钟，phone-tool-gaps B3）；交办的事（你让它去办的）遇到后台来源的任务，后台那件让路（暂停），不弹选择。
# 这里只有数据结构和规则，不调手机、不碰库；phone_use.py 用它。
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from ..jobs import run_center

# Mika RunPhase（core/run/RunContracts.kt）；preparing / finishing 在 Core 这边看不到，不用
QUEUED, RUNNING, WAITING_USER, PARKED, PAUSED, ENDED, INTERRUPTED = "queued", "running", "waiting_user", "parked", "paused", "ended", "interrupted"
LIVE = (QUEUED, RUNNING, WAITING_USER, PARKED, PAUSED)
STARTED = (RUNNING, WAITING_USER, PARKED, PAUSED)
MIN_SDK = 34


def default_max() -> int:  # 手机三项至少 1：写成 0 或负数不让手机任务永远排队（N-D33-08）
    return max(1, int(run_center.limit("phone.default_max", 2)))


def hard_max() -> int:
    return max(1, int(run_center.limit("phone.max", 3)))


def max_live() -> int:
    """一台手机上同时开着的后台屏（含等用户、待续、让路中的）最多这么多，再多排队（policies/runs.toml phone.max_live）。"""
    return max(1, int(run_center.limit("phone.max_live", 4)))

OLD_PHONE = "这台手机上的 Familiar 版本一次只做一件"
MAIN_APPS = ("com.tencent.mm",)  # 后台屏上做不了、只能在主屏上做的 App（同 Android hands/PhoneEngines.kt ForegroundApps）


@dataclass
class Limit:
    max: int
    reason: str | None = None
    exclusive: bool = False  # 只能在主屏上做（没有后台屏）：等着的任务也占着屏，不能和别的同时开着
    pausable: bool = False   # 手机认 phone.task.pause / resume（新版）
    main_only: bool = False  # 新开的任务都得在主屏上做（没有后台屏，或第二块后台屏建不出来）：独占整台手机（N-D05-02）
    main_apps: tuple[str, ...] = ()  # 手机报的只能在主屏上做的 App 包名（微信）；旧手机不报时用 MAIN_APPS


def detect(caps: dict | None) -> Limit:
    """手机 phone.task.status 报的 parallel：{sdk, low_ram, second_display_failed, user_max, exclusive, pausable}；没报（旧版）= 一次一件。"""
    if not isinstance(caps, dict):
        return Limit(1, OLD_PHONE)
    exclusive, pausable = bool(caps.get("exclusive")), bool(caps.get("pausable"))
    sdk = int(caps.get("sdk") or 0)
    apps = tuple(str(x) for x in caps.get("main_only_apps") or MAIN_APPS)
    if exclusive:
        return Limit(1, "这台手机没开后台屏，任务都在主屏上做，一次只做一件", True, pausable, True, apps)
    if sdk < MIN_SDK:
        return Limit(1, "安卓 14 以上才支持同时进行多个任务", False, pausable, False, apps)
    if caps.get("low_ram"):
        return Limit(1, "这台手机内存较小，一次只进行一个任务", False, pausable, False, apps)
    if caps.get("second_display_failed"):
        return Limit(1, "第二块后台屏没能建起来，这次一次只进行一个任务", False, pausable, True, apps)
    return Limit(max(1, min(hard_max(), int(caps.get("user_max") or default_max()))), None, False, pausable, False, apps)


class Task(Protocol):
    run_id: str
    phase: str
    app: str | None
    queued_at: float

    @property
    def session_id(self) -> str: ...

    @property
    def background(self) -> bool: ...


# ---------- 收件箱（RunInbox） ----------
ACCEPTED, NO_PENDING, NEXT_TASK, CLOSED = "accepted", "no_pending_interaction", "next_task", "closed"


@dataclass
class Pending:
    """正在等用户的那一处：ask（操作器问了一句，可带选项）/ handover（交给用户亲手做）/ done（做完了，等有没有下一句）。"""
    kind: str
    ask_id: str
    question: str = ""
    options: list[str] = field(default_factory=list)
    since: float = field(default_factory=time.time)
    future: asyncio.Future = field(default_factory=lambda: asyncio.get_running_loop().create_future())
    card: str | None = None  # 聊天里给这一问出的选项卡（presentation_id）
    foreground: bool = False  # 交给用户时：手机说那一页挪到了手机前台
    checked: bool = False     # 手机挪完看过主屏最上面确实是它（0.3.9.30 起）；旧版只报 foreground，挪没挪成不确定
    locked: bool | None = None  # 手机锁着屏 / 黑着屏；旧版不报为 None


class Inbox:
    def __init__(self) -> None:
        self.steers: list[str] = []
        self.steer_sources: list[str | None] = []  # 与 steers 一一对应：这一句来自哪条用户消息（task_steer 回执关联）
        self.taken: list[str] = []      # 已经交给操作器的插话（给界面 / 恢复看）
        self.said: list[str] = []       # 用户在这件任务中途说的每一句（插话和交给等着那一处的回答，按先后）：换引擎时整段带过去
        self.pending: Pending | None = None
        self.closed = False
        self.cancelled = False
        self.on_delivered: Callable[[list[str]], None] | None = None  # 操作器取走插话时回调（task_steer：来源消息 id 改 delivered）

    def steer(self, text: str, *, source_message_id: str | None = None) -> str:  # default-ok: None = 插话没有来源用户消息时只存正文
        """用户的一句话：有人在等就交给它（回答 / 交还 / 接着做），否则排进插话，下一次调模型前交给操作器。已收尾的回 NEXT_TASK。
        source_message_id：这句话来自本轮哪条用户消息（只记在插话队列里，取走时按 id 回执 delivered）。"""
        if self.closed:
            return NEXT_TASK
        self.said.append(text)
        if self.pending is not None and not self.pending.future.done():
            self.pending.future.set_result({"text": text})
            return ACCEPTED
        self.steers.append(text)
        self.steer_sources.append(str(source_message_id) if source_message_id else None)
        return ACCEPTED

    def answer(self, text: str, ask_id: str | None = None) -> str:
        if self.closed:
            return CLOSED
        p = self.pending
        if p is None or p.future.done() or (ask_id and ask_id != p.ask_id):
            return NO_PENDING
        self.said.append(text)
        p.future.set_result({"text": text})
        return ACCEPTED

    def hand_back(self, note: str = "", ask_id: str | None = None) -> str:
        p = self.pending
        if self.closed:
            return CLOSED
        if p is None or p.kind != "handover" or p.future.done() or (ask_id and ask_id != p.ask_id):
            return NO_PENDING
        p.future.set_result({"handed_back": True, "text": note})
        return ACCEPTED

    def take_steers(self) -> list[str]:
        """取走还没交给操作器的插话：返回正文（调用点仍只拿字符串拼给操作器）；on_delivered 回调拿来源消息 id 列表。"""
        out, sources = self.steers, self.steer_sources
        self.steers, self.steer_sources = [], []
        self.taken += out
        mids = [str(s) for s in sources if s]
        if out and mids and self.on_delivered is not None:
            self.on_delivered(mids)
        return out

    def clear_steers(self) -> None:
        self.steers, self.steer_sources = [], []

    def cancel(self) -> str:
        if self.closed:
            return CLOSED
        self.cancelled = True
        self.clear_steers()  # 任务被停：没交出去的插话作废，不再被当成下一件开出来
        if self.pending is not None and not self.pending.future.done():
            self.pending.future.set_result({"stop": True})
        return ACCEPTED

    async def wait(self, p: Pending, timeout: float | None) -> dict:
        """挂在 p 上等用户；还有没交出去的插话（close_unless_steered）立刻回它们。超时回 {timeout:true}。"""
        if self.cancelled:
            return {"stop": True}
        if self.steers:
            return {"text": "\n".join(self.take_steers())}
        self.pending = p
        try:
            return await asyncio.wait_for(asyncio.shield(p.future), timeout)
        except asyncio.TimeoutError:
            return {"timeout": True}
        finally:
            if self.pending is p:
                self.pending = None

    def close(self) -> list[str]:
        """收尾：之后的话不再进这件，返回没来得及交出去的插话（调用方排成下一件）。"""
        self.closed = True
        left, self.steers = self.steers, []
        self.steer_sources = []
        if self.pending is not None and not self.pending.future.done():
            self.pending.future.set_result({"stop": True})
        return left


# ---------- 任务中心（TaskCenter + ResourceScheduler 的 App 占用） ----------
@dataclass
class Start:
    kind: str                 # started / queued / follow_up（同对话排在上一件后面）
    position: int = 0         # 排队时第几个（从 1 起）
    ahead: list[Any] = field(default_factory=list)  # 排在前面、或挡着它的任务
    blocked_by: Any = None    # 挡着它的那件（别的对话 / 同一 App）
    pause: list[Any] = field(default_factory=list)  # 要让路的后台任务（调用方去暂停）
    close: list[Any] = field(default_factory=list)  # 要收掉的做完待续任务（调用方去结束）


def urgency_of(t: Any) -> int:
    """付款优先（支付倒计时是硬资源）：任务挂着一单还在倒计时的待付款订单、又不是只读核实 → 1，其余 0（Run.urgency）。"""
    return int(getattr(t, "urgency", 0) or 0)


def _rank(t: Any) -> tuple[int, float]:
    return (-urgency_of(t), t.queued_at)  # 排队先后：急的在前，同急的按先来后到


def order_key_of(t: Any) -> str:
    return getattr(t, "order_key", "") or ""


def app_key_of(t: Any) -> str | None:
    """任务「用哪个 App」的比较键：phone_use 算好的 app_key（包名，美团 / 美团外卖算一个）；只有 App 名的按名字比。"""
    return getattr(t, "app_key", None) or ((getattr(t, "app", None) or "").strip().lower() or None)


class Center:
    def __init__(self, node_id: str, limit: Callable[[], Limit]) -> None:
        self.node_id = node_id
        self.limit = limit
        self.tasks: list[Any] = []  # 这台手机上所有在途的（按进来的先后）

    # 查询
    def started(self) -> list[Any]:
        return [t for t in self.tasks if t.phase in STARTED]

    def queued(self) -> list[Any]:
        return [t for t in self.tasks if t.phase == QUEUED]

    def operating(self) -> list[Any]:
        """占「正在操作」名额的：在跑的。只有主屏的手机上所有开着的都算；一次只能一件的手机上等用户的也算（Mika 原样：没有独立焦点时不冒险）。"""
        lim = self.limit()
        if lim.exclusive:
            return self.started()
        if lim.max < 2:
            return [t for t in self.tasks if t.phase in (RUNNING, WAITING_USER) or (t.phase in STARTED and getattr(t, "stopping", None))]
        return [t for t in self.tasks if t.phase == RUNNING or (t.phase in STARTED and getattr(t, "stopping", None))]

    def in_conversation(self, session_id: str) -> list[Any]:
        return [t for t in self.tasks if t.session_id == session_id]

    def app_holder(self, app: Any, exclude: Any = None) -> Any:
        """ResourceScheduler.appFree：同一个 App 在一块屏上只能有一件（安卓会把它的任务栈挪走）。app 是任务（按 app_key 比）或 App 名。"""
        key = app_key_of(app) if not isinstance(app, str) else app.strip().lower()
        if not key:
            return None
        return next((t for t in self.started() if t is not exclude and not getattr(t, "yielded", False) and app_key_of(t) == key), None)

    def order_holder(self, task: Any, exclude: Any = None) -> Any:
        """同一订单同一时刻只有一件在做（不管 App 认没认出来：app_key 为空的任务不按 App 排队，3d4e 就是这样和核实任务同时在同一单上动）。"""
        key = order_key_of(task)
        if not key:
            return None
        return next((t for t in self.started() if t is not exclude and t is not task and not getattr(t, "yielded", False) and order_key_of(t) == key), None)

    @staticmethod
    def on_main(task: Any, lim: Limit) -> bool:
        """这件得在主屏上做：任务本身只能在主屏（main_only：要用微信，或手机回过忙 / 屏建不出来），或这台手机新开的都得在主屏。
        已经在后台屏上跑起来的不因为后来第二块屏建不出来就改算主屏。"""
        return bool(getattr(task, "main_only", False)) or (lim.main_only and task.phase == QUEUED)

    def position(self, task: Any) -> int:
        q = self.queued()
        return q.index(task) + 1 if task in q else 0

    # 规则
    def _blocker(self, task: Any) -> tuple[str, Any, list[Any], list[Any]]:
        """task 现在能不能开始：("ok", None, 要让路的, 要收掉的) 或 ("wait", 挡着它的, [], [])。"""
        if getattr(task, "held", ""):
            return "wait", None, [], []  # 后台总暂停扣着（Familiar 自己的活派的）：恢复前不开
        lim = self.limit()
        stopping = next((t for t in self.started() if t is not task and getattr(t, "stopping", None)), None)
        if stopping is not None:
            return "wait", stopping, [], []
        pause: list[Any] = []
        close: list[Any] = []
        mine = [t for t in self.in_conversation(task.session_id) if t is not task and t.phase in STARTED]
        for t in mine:
            if t.phase == PARKED:
                close.append(t)  # 同对话做完待续的那件：Mika 里它已经结束了，新的一件直接开始
            else:
                return "wait", t, [], []
        others = [t for t in self.started() if t is not task and t not in close]
        if self.on_main(task, lim) or any(self.on_main(t, lim) for t in others):
            # 只能在主屏上做的（微信、没有后台屏、第二块后台屏建不出来）独占整台手机：等别的都结束，不暂停别的那件（N-D05-01/02）
            live = [t for t in others if t.phase != PARKED]
            if live:
                return "wait", live[0], [], []
            return "ok", None, [], close + others
        holder = self.app_holder(task, exclude=task) or self.order_holder(task)
        if holder is not None and holder not in close:
            if holder.phase == PARKED:
                close.append(holder)
            elif lim.pausable and holder.phase in (RUNNING, WAITING_USER, PAUSED) and ((not task.background and holder.background) or urgency_of(task) > urgency_of(holder)):
                pause.append(holder)  # 用户交办的让后台的；付款（倒计时在走）让核实 / 别的：同一 App 或同一单上占着的先让出来
            else:
                return "wait", holder, [], []
        busy = [t for t in self.operating() if t not in close and t not in pause]
        if lim.exclusive:
            busy += [t for t in self.started() if t.phase == PARKED and t not in close and t not in busy]
        if len(busy) >= lim.max:
            parked = [t for t in busy if t.phase == PARKED]
            if parked:  # 只有主屏的手机：做完待续的先收掉给新的一件腾地方
                close += parked[: len(busy) - lim.max + 1]
                busy = [t for t in busy if t not in close]
        if len(busy) >= lim.max:
            bg = [t for t in busy if t.background and t.phase in (RUNNING, WAITING_USER)]  # 停在等批 / 等人的后台那件也让路
            if not task.background and lim.pausable and len(bg) >= len(busy) - lim.max + 1:
                pause += bg[: len(busy) - lim.max + 1]
            else:
                return "wait", busy[0], [], []
        if len([t for t in self.started() if t not in close]) >= max_live():
            return "wait", self.started()[0], [], []
        return "ok", None, pause, close

    def try_start(self, task: Any) -> Start:
        """TaskCenter.tryStart：开始、排队（回第几个），或同对话排在上一件后面。task 已在 self.tasks 里时按原位重判。"""
        if task not in self.tasks:
            task.queued_at = time.time()
            self.tasks.append(task)
        ahead = [t for t in self.queued() if t is not task and _rank(t) <= _rank(task)]
        verdict, blocker, pause, close = self._blocker(task)
        if verdict == "ok" and not [t for t in ahead if self._blocker(t)[0] == "ok"]:
            task.phase = RUNNING
            return Start("started", pause=pause, close=close)
        task.phase = QUEUED
        same = blocker is not None and blocker.session_id == task.session_id
        return Start("follow_up" if same else "queued", position=self.position(task), ahead=ahead or ([blocker] if blocker else []), blocked_by=blocker)

    def cancel_if_queued(self, task: Any) -> bool:
        """TaskCenter.cancelIfQueued：还没开始的直接拿掉，记成结束。"""
        if task in self.tasks and task.phase == QUEUED:
            self.tasks.remove(task)  # 只摘队列；run.phase 的终态由 phone_use.finish 一处赋
            return True
        return False

    def ended(self, task: Any) -> None:
        if task in self.tasks:
            self.tasks.remove(task)

    def next_ready(self) -> list[tuple[Any, Start]]:
        """TaskCenter.onEnded 的放行：先开始排着的当面 / 交办的，再续上让过路的，再按队列先后开始其余能开始的。返回 [(task, Start)]，调用方去发命令。
        当面 / 交办的先放（N-C2-07）：不然排在前面的后台任务先开一块屏、走一步，又被同一批里的用户任务暂停。"""
        out: list[tuple[Any, Start]] = []
        for t in sorted((t for t in self.queued() if not t.background), key=_rank):
            verdict, _, pause, close = self._blocker(t)
            if verdict == "ok":
                t.phase = RUNNING
                out.append((t, Start("started", pause=pause, close=close)))
        for t in [t for t in self.tasks if t.phase == PAUSED and getattr(t, "yielded", False) and not getattr(t, "held", "")]:
            lim = self.limit()
            # 占用判据与 _blocker 同一份（app_holder / order_holder）：等用户的同 App、同一单上在动的都挡住续上（S14-F1）
            if len(self.operating()) < lim.max and self.app_holder(t, exclude=t) is None and self.order_holder(t, exclude=t) is None:
                waiting = getattr(t, "waiting", None) or getattr(getattr(t, "inbox", None), "pending", None)
                t.phase = WAITING_USER if waiting else RUNNING  # 让路前停在等批 / 等人的，续上后照旧等
                out.append((t, Start("resumed")))
        for t in sorted(self.queued(), key=_rank):
            verdict, _, pause, close = self._blocker(t)
            if verdict == "ok":
                t.phase = RUNNING
                out.append((t, Start("started", pause=pause, close=close)))
        return out
