# 目标的 loop（docs/design/loop.md）：一个目标带上 loop 之后会被一圈一圈地推进，直到结束条件达成或用户停掉。
# 定时任务（tasks.py / cron.*）不归这里管，照旧；这里只管「有做完的那一天、要记住上次做到哪」的事。
#   状态：goals.loop_state（做到哪 progress、下一步 next、游标 cursor、试过不通的路 tried、备注 notes），每圈开头给它看、结尾写回。
#   推进：按时间（loop_next_at）、来了新东西就醒（on_new 来源有新观察 / on_event 事件）、闲时连续（这一圈说 now，前台空着就接着做）。
#        这一圈可以自己定下一次（goal.loop_wake / rnd.wake），没定就按 cfg.every 或 loop.wake_default_s。
#   调度：没有自己的定时器，由 tasks.Scheduler 每拍调 tick()；开工前问 app.background（前台让路、并发、共享算力、总暂停）。
#   兜底：步数或时间用完记 partial，下一圈接着做；状态连着几圈没变，把圈数写进下一圈的输入，换做法、接着等、问他还是收尾由它定；
#        只留防打转的保险：连着 stall_stop 圈没变停下并告诉用户一次；
#        连续 fail_stop 圈出错同样停下；进程重启后 recover() 让被打断的那一圈接着做；每圈一条 goal_loop_runs。
#   系统预设目标（source='system'，preset=键）：Familiar 自己要持续做的事，用同一套 loop；它的一圈跑登记的工作段（register_segment），不跑模型回合。
# 用法：app.loops.start(goal_id, done_when="物流显示已签收", every="interval@2h")；app.loops.pause / resume / stop；app.loops.view(goal)；
#       app.loops.register_segment("portrait", "images", read_batch, sources=["android.photos"])；await app.loops.tick()（调度器调）
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from ..base import clock, design, handoff, jsonx, locale as i18n, schedule as sch
from ..store import ledger
from .. import prompts
from ..conf import switches
from ..mem import last_step
from ..mem.history_loop import goal_text
from ..model import model_gate
from ..phone import phone_use
from ..mem import work_graph
from ..runtime import shutdown as closing
from . import goals as goals_mod
from .background import OWNER, OWNER_KEY, PAUSED
from .bg_paid import CAP_EXEMPT
from ..store.db import ControlReadBusy, dumps, new_id, now, write_off_loop
from ..store.events import GOAL_UPDATED, is_real
from ..jobs import bg, vocab
from ..jobs.registry import offload_saves

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..store.events import EventBus

log = logging.getLogger("pam.loops")


def _sched_now() -> float:
    """调度判断的「现在」：冻结时钟生效时用冻结那一刻（模型看到的今天），否则真实钟。

    口径只有一份，在 `pam.base.clock.scheduler_now`（`tasking/tasks.py::_sched_now` 也调它）：用户说
    「明天 9 点」「每 2 小时」是相对模型看到的今天说的，算下一圈与判「这个点过没过」必须同一把尺。
    本模块的 `now` 传作回退（测试里换掉 `loops.now` 照样生效）；入库 / 审计时间戳（started_at、updated_at、
    wake_at 的落库值）仍用 `now()`。
    """
    return clock.scheduler_now(now)
SYSTEM = "system"  # goals.source：系统预设目标
CLOUD_CAP_KV = "loop.cloud_daily_tokens"  # 用户改过的云端 key 每日上限（token；"0" = 不限）；没有 = 按策略默认
HELD_KV = "loop.held"  # 先存着、到点合成一条发的消息 [{goal_id, text, run_id, due}]
FILE_CARDS = 3  # 一条进展消息每个目标最多带几张文件卡
TOLD_KV = "loop.last_told"  # loop.last_told:<goal_id> = {at, text}：这个目标最后说的一句
TOLD_SHOW = 300  # 上一条消息放进每圈输入时最多带多少字
HANDOFF_PROJECTS_KV = "loop.handoff_projects"  # {node_id: {at, text, mid}}：上次就这个项目发给他的那一条（last_step 经下面两个函数读写）
HANDOFF_FAILS_KV = "loop.handoff_say_fails"  # {node_id: 连续没写成的次数}：last_step.project_say 失败计数（经 handoff_fails / mark_handoff_fails 读写）
INGEST_UPDATED = "ingest.updated"
RETIRE_CHECK_INTERVAL_S = 6 * 3600
# 系统预设目标：键 -> 标题 / 说明的文案键。这一阶段只有画像；其余候选见 docs/design/loop.md §7
PRESETS: dict[str, dict] = {
    "portrait": {"title": "loop.preset.portrait.title", "summary": "loop.preset.portrait.summary"},
    "projects": {"title": "loop.preset.projects.title", "summary": "loop.preset.projects.summary"},  # history_loop.py
}
_REL = re.compile(r"^(\d+(?:\.\d+)?)\s*(s|sec|秒|m|min|分钟|分|h|hr|小时|d|天)(?:后|以后)?$", re.I)
_UNIT = {"s": "s", "sec": "s", "秒": "s", "m": "m", "min": "m", "分": "m", "分钟": "m", "h": "h", "hr": "h", "小时": "h", "d": "d", "天": "d"}
_NOW = {"now", "continue", "马上", "继续", "接着做"}
_NEW = {"new_data", "new", "event", "等新数据", "有新东西"}
WAKE_HELP = "when 写 now（马上接着做）、new_data（等新东西来了再醒）、30m / 2h / 1d（多久以后），或一个具体时间（2026-11-12T09:00）"
Segment = Callable[["App", "Round"], Awaitable[str | None]]


def lpol(key: str, default: Any) -> Any:
    return design.policy("goals").get(f"loop.{key}", default)


def parse_wake(spec: Any, at: float, tz) -> tuple[str, float | None]:
    """下一次什么时候醒：("now", at) 马上接着做 / ("new", None) 等新东西 / ("at", 时间戳)。认不出抛 ValueError。"""
    s = str(spec or "").strip()
    low = s.lower()
    if low in _NOW:
        return "now", at
    if low in _NEW:
        return "new", None
    m = _REL.match(low)
    if m:
        return "at", sch.step(at, float(m.group(1)), _UNIT[m.group(2).lower()], tz)
    try:
        d = datetime.fromisoformat(s)
        return "at", (d if d.tzinfo else d.replace(tzinfo=tz)).timestamp()
    except ValueError:
        pass
    try:
        nxt = sch.next_run(sch.normalize(s), datetime.fromtimestamp(at, tz=tz), tz=tz)
    except ValueError:
        nxt = None
    if nxt:
        return "at", nxt.timestamp()
    raise ValueError(WAKE_HELP)


FP_KEYS = ("progress", "cursor")


def fingerprint(state: dict) -> str:
    """工作状态的指纹：只看「做到哪」和游标（含各工作段）。连续几圈一样 = 没进展。
    不看下一步、试过的路、备注：卡住时这几样每圈都会多写一点，算进来就永远判不出卡住。也不看圈数和时间。"""
    norm = lambda v: " ".join(v.split()) if isinstance(v, str) else v  # noqa: E731
    body = {k: norm(state.get(k)) for k in FP_KEYS if state.get(k)}
    if state.get("segments"):
        body["segments"] = {n: {k: norm(s.get(k)) for k in FP_KEYS if s.get(k)} for n, s in state["segments"].items()}
    return hashlib.sha1(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:16]


def told(db, goal_id: str) -> dict:
    """这个目标最后对他说的那一句：{at, text, ask?}；没有 = {}。"""
    return json.loads(db.kv_get(f"{TOLD_KV}:{goal_id}") or "{}")


def mark_told(db, goal_id: str, rec: dict) -> None:
    db.kv_set(f"{TOLD_KV}:{goal_id}", dumps(rec))


def handoff_projects(db) -> dict:
    return json.loads(db.kv_get(HANDOFF_PROJECTS_KV) or "{}")


def mark_handoff_projects(db, sent: dict) -> None:
    db.kv_set(HANDOFF_PROJECTS_KV, dumps(sent))


def handoff_fails(db) -> dict:
    """{node_id: 连续没写成的次数}（last_step.project_say 失败的计数，落库，重启不归零）。"""
    try:
        d = json.loads(db.kv_get(HANDOFF_FAILS_KV) or "{}")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def mark_handoff_fails(db, d: dict) -> None:
    db.kv_set(HANDOFF_FAILS_KV, dumps(d))


@dataclass
class Round:
    """一圈的句柄：模型回合经 goal.loop_* 工具用它，系统预设目标的工作段直接拿到它。"""
    loops: "Loops"
    goal_id: str
    run_id: str
    trigger: str
    woke_by: str = ""  # 这次为什么醒（一句话）
    segment: str | None = None  # 系统预设目标：正在跑的工作段；状态读写落在这一段名下
    session_id: str | None = None
    saved: bool = False
    blocked: str = ""  # 这一圈自己说没能往前走，卡在哪（goal.loop_save 的 blocked）：算一圈没进展，不管「做到哪」换没换说法
    wake_req: tuple[str, float | None] | None = None
    finish_reason: str | None = None
    last_step: dict = field(default_factory=dict)  # 接过来的目标交出时 loop_finish 给的四样（did / where / step / effect），见 last_step.py
    told: list[str] = field(default_factory=list)
    tokens: int = 0  # 不走 llm.chat、usage 表里没有的额外用量（走 llm.chat 的按这一圈 run_id / 会话从 usage 表算，不用加；目前没有人写它）
    phone_wait: bool = False  # 这一圈派了手机任务、结果还没回来：先结束，回来时提前起下一圈（T-034）
    stop: asyncio.Event = field(default_factory=asyncio.Event)  # 这一圈该收工了（时间到、总暂停、Core 要退出）
    halted: bool = False  # 被后台总暂停叫停：记「已暂停后台」，恢复后从存下的状态接着做
    gave_way: bool = False  # 给更靠前的事让了位子（make_room 请下来的，或闲时才跑的圈自己发现不闲了，step_stop）：不算没进展，之后接着做
    lazy: bool = False  # 这一圈没人在等（闲时才跑的目标，且不是他亲手点的）：只在闲时跑，不闲了做完手上这一步就停
    feature: str | None = None  # 这一圈归哪个后台功能总开关（用户目标 goal_loops、接过来的 history）；系统预设目标按工作段，见 switches.segment_feature
    switched: str | None = None  # 跑到一半被哪个总开关停下

    @property
    def state(self) -> dict:
        return self.loops.state(self.goal_id, self.segment)

    def save(self, **patch: Any) -> dict:
        """写回工作状态（合并）：progress 做到哪、next 下一步、cursor 游标（字典，按键合并）、tried 试过不通的路（追加）、notes 备注。"""
        st = self.loops.save_state(self.goal_id, patch, self.segment)
        self.saved = True
        if patch.get("blocked") is not None:
            self.blocked = str(patch["blocked"]).strip()
        return st

    def wake(self, when: Any, reason: str = "") -> tuple[str, float | None]:
        """定下一次什么时候醒（见 parse_wake）。多个工作段各说各的时，取最早的那个。"""
        req = parse_wake(when, _sched_now(), self.loops.app.tasks.tz)
        rank = {"now": 0, "at": 1, "new": 2}
        cur = self.wake_req
        if cur is None or (rank[req[0]], req[1] or 0) < (rank[cur[0]], cur[1] or 0):
            self.wake_req = req
        return req

    def finish(self, reason: str, last_step: dict | None = None) -> None:
        """结束这个 loop（结束条件达成，或确定做不成）：这一圈收尾后不再醒，reason 告诉用户一次。
        last_step：接过来的目标做到只差最后一步时的四样，收尾时停在「等你定」（last_step.hand_over）。"""
        self.finish_reason = (reason or "").strip() or "done"
        self.last_step = dict(last_step or {})

    def tell(self, text: str) -> None:
        """有值得告诉用户的事（平时不出声）：这一圈收尾时发一条到他的对话。"""
        if (text or "").strip():
            self.told.append(text.strip())

    def step_stop(self) -> bool:
        """每一步之前问：这一圈该不该就此收工。被请下来了（stop）就是；没人在等的圈（lazy）发现有人在等的事在跑、或他刚在用，也是——
        做完手上这一步就停，位子让出来，闲下来从存下的状态接着做。"""
        if not self.stop.is_set() and self.lazy and self.loops.app.background.busy_ahead(skip=self.goal_id):
            self.gave_way = True
            self.stop.set()
        return self.stop.is_set()

    async def pause_point(self) -> bool:
        """工作段每处理一项 / 每次调模型前调：他自己开的目标遇到前台有对话回合就在这里等；返回 False = 该收工了，存好状态就 return。"""
        if self.step_stop() or switches.current_off():  # 被请下来、不闲了、这一段 / 这一圈的总开关关了：存好状态就收工
            return False
        try:
            await self.loops.app.background.step_yield(self.stop)
        except switches.SwitchedOff:  # 等前台的时候被关了
            return False
        return not self.stop.is_set() and not switches.current_off()


class Loops:
    def __init__(self, app: "App", db: "DB", bus: "EventBus"):
        self.app = app
        self.db, self.bus = db, bus
        self.starter = None  # 真开 loop 的动作（tasking.loop_start.LoopStart）与开启提议（tasking.loop_proposals.LoopProposals）：装配时接上，goal 工具经这里用
        self.proposals = None
        self.segments: dict[str, dict[str, dict]] = {}  # preset -> 段名 -> {fn, sources}
        self.refill: list[Callable[[], Any]] = []  # 每拍先调一遍：从后台候选里补开接过来的目标（history_loop.refill，同时在做的有上限）
        self.rounds: dict[str, Round] = {}  # 正在跑的圈：goal_id -> Round
        self._polled = 0.0
        self._swept = 0.0
        self._retire_checked = 0.0
        self._presets_at = 0.0
        # 只在配置变化时更新事件过滤器。观察者不查库，也不为每次通知留一份 payload 或起一个任务。
        self._event_filters = {g["goal_id"]: ws for g in db.all("SELECT goal_id,loop_cfg FROM goals WHERE loop='active' AND status='active'")
                               if (ws := self.cfg(g).get("on_event"))}
        self._wakes: dict[tuple[str, str], tuple[float, str, dict | None]] = {}
        self._waking: asyncio.Task | None = None
        self._wake_lock = asyncio.Lock()
        self._ticking = False
        self._loop: asyncio.AbstractEventLoop | None = None
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        self._tick_lock = asyncio.Lock()
        self._kick: asyncio.TimerHandle | None = None
        self.phone_sids: dict[str, str] = {}  # 派了手机任务的那一圈的会话 → goal_id（圈跑着时就登记）
        self.phone_results: dict[str, list[str]] = {}  # goal_id → 回来了、等下一圈读的手机结果（只在内存：Core 重启后接回的照旧进那个会话）
        app.bus.observe(self._on_event)

    # ---------- 读 ----------
    def _row(self, goal_id: str) -> dict:
        g = self.db.one("SELECT * FROM goals WHERE goal_id=?", (goal_id,))
        if not g:
            raise KeyError("目标不存在")
        return g

    @staticmethod
    def cfg(g: dict) -> dict:
        try:
            return json.loads(g.get("loop_cfg") or "{}")
        except ValueError:
            return {}

    def state(self, goal_id: str, segment: str | None = None) -> dict:
        try:
            st = json.loads(self._row(goal_id).get("loop_state") or "{}")
        except ValueError:
            st = {}
        return (st.get("segments") or {}).get(segment) or {} if segment else st

    def segment_state(self, preset: str, segment: str) -> dict:
        """系统预设目标某一段的工作状态（画像页「读到哪、还剩多少」从这里取）；目标还没建返回 {}。"""
        g = self.db.one("SELECT goal_id FROM goals WHERE preset=? AND source=?", (preset, SYSTEM))
        return self.state(g["goal_id"], segment) if g else {}

    def current(self, goal_id: str | None) -> Round | None:
        return self.rounds.get(goal_id or "")

    def sources(self, g: dict) -> list[str]:
        """来了新观察就醒的来源前缀：cfg.on_new，加上系统预设目标各工作段登记的。"""
        out = list(self.cfg(g).get("on_new") or [])
        for seg in self.segments.get(g.get("preset") or "", {}).values():
            srcs = seg["sources"]() if callable(seg["sources"]) else seg["sources"]
            out += [s for s in srcs if s not in out]
        return out

    def tokens(self, goal_id: str, since: float | None = None) -> int:
        r = self.db.one("SELECT COALESCE(SUM(tokens),0) AS n FROM goal_loop_runs WHERE goal_id=?" + (" AND started_at>=?" if since else ""),
                        (goal_id, since) if since else (goal_id,))
        return int(r["n"] or 0)

    def runs(self, goal_id: str, limit: int = 20) -> list[dict]:
        rows = self.db.all("SELECT * FROM goal_loop_runs WHERE goal_id=? ORDER BY started_at DESC LIMIT ?", (goal_id, max(1, min(int(limit), 200))))
        lang = i18n.effective(self.app)
        for row in rows:
            row["note"] = goal_text(row["note"], lang)
        return rows

    def billing(self) -> str:
        """loop 的一圈落在哪类算力上：own（本机 / 局域网 / 自己的服务器）/ cloud（用户自己配的、按量计费的云端 key）/ shared（朋友分享）/ none。
        按 compute_kind.step_kind：后台链实际先走的那类算力（平台组不论地址都算自己的）。"""
        from ..model.compute_kind import step_kind

        return {"own": "own", "share": "shared", "paid": "cloud"}.get(step_kind(self.app, "tasks") or "", "none")

    def cloud_cap(self) -> int:
        """按量计费的云端 key 上，所有后台（loop、主动判断、工作单、记忆整理…）一天合计最多用多少 token；0 = 不限。
        用户没改过按策略 cloud_daily_tokens。只存这一份：设置 › 模型「后台也用付费 key」和「后台在做什么」改的都是它（pam.bg_paid）。"""
        v = self.db.kv_get(CLOUD_CAP_KV)
        return self.cloud_default() if v is None else int(v)

    @staticmethod
    def cloud_default() -> int:
        return int(lpol("cloud_daily_tokens", 2_000_000))

    def set_cloud_cap(self, n: int | None) -> int:
        """用户在「后台在做什么」里改：n 是 token 数，0 = 不限，None = 回到默认。"""
        if n is not None and (not isinstance(n, int) or isinstance(n, bool) or n < 0):
            raise ValueError("cloud_daily_tokens 是不小于 0 的整数（0 = 不限），或 null 回到默认")
        self.db.kv_set(CLOUD_CAP_KV, None if n is None else str(n))
        self.bus.emit("background.updated", {"change": "budget"})
        return self.cloud_cap()

    def spend(self, at: float | None = None) -> dict:
        """给界面：现在落在哪类算力上、云端 key 的每日上限（默认 / 当前）、今天所有后台在付费 key 上合计用了多少（pam.bg_paid，同 设置 › 模型）。
        bg_paid：「后台也用付费 key」开没开（on）、到没到上限（held：off / cap）、约多少钱（cost / cap_cost，认不出价时为 null）。"""
        bp = self.app.bg_paid.view(at)
        return {"billing": self.billing(), "cloud_daily_tokens": self.cloud_cap(), "cloud_default": self.cloud_default(),
                "tokens_today": bp["today"], "bg_paid": bp}

    def held(self, g: dict, at: float | None = None) -> str | None:
        """今天不再开新的一圈："spend" = 按量计费的云端 key 上，今天所有后台合计用量到了上限（pam.bg_paid，用户可改可关）；没到 None。
        本机 / 自己的服务器 / 朋友分享的算力不设上限（朋友那边的额度由分享方自己设）。明天再接着，「立即跑一圈」不受上限管。
        「后台也用付费 key」没开不在这里：后台闸（pam.background.check）整个不开工，「后台在做什么」里写着。"""
        if self.billing() != "cloud":
            return None
        return "spend" if self.app.bg_paid.held(at) == "cap" else None

    def _day_start(self, at: float | None = None) -> float:
        d = datetime.fromtimestamp(at or now(), tz=self.app.tasks.tz)
        return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    def view(self, g: dict) -> dict | None:
        """给界面和模型看的 loop 摘要；没开 loop 返回 None。时间是秒级时间戳（RPC 层转毫秒）。"""
        if not g.get("loop"):
            return None
        return self.views([{**g, "loop_state": self._row(g["goal_id"]).get("loop_state")}])[0]

    def views(self, goals: list[dict], *, running_ids: frozenset[str] | None = None) -> list[dict | None]:
        """一批目标的 view（goals.list 用）：最近一圈、圈数、用量各一次查询，今天从几点算、用量上限这些和目标无关的只算一次。
        goals 是 goals 表的整行（要有 loop_state）；顺序和传入的一致。
        工作线程调用时由调度线程传入 running_ids，避免查询过程中读取实时 rounds。"""
        running_ids = frozenset(self.rounds) if running_ids is None else running_ids
        looped = [g for g in goals if g.get("loop")]
        if not looped:
            return [None] * len(goals)
        ids = [g["goal_id"] for g in looped]
        q = ",".join("?" * len(ids))
        day = self._day_start()
        agg = {r["goal_id"]: r for r in self.db.all(
            "SELECT goal_id, COUNT(*) AS n, COALESCE(SUM(tokens),0) AS total, COALESCE(SUM(CASE WHEN started_at>=? THEN tokens END),0) AS today"
            f" FROM goal_loop_runs WHERE goal_id IN ({q}) GROUP BY goal_id", (day, *ids))}
        last = {r.pop("goal_id"): r for r in self.db.all(
            "SELECT goal_id, run_id, trigger, status, reason_code, started_at, finished_at, note, error, tokens FROM ("
            " SELECT *, ROW_NUMBER() OVER (PARTITION BY goal_id ORDER BY started_at DESC) AS rn"
            f" FROM goal_loop_runs WHERE goal_id IN ({q})) WHERE rn=1", ids)}
        lang = i18n.effective(self.app)
        for run in last.values():
            run["note"] = goal_text(run["note"], lang)
        held: list = []  # 用量上限和目标无关：有在跑的 loop 时算一次
        bg_paused = self.app.background.paused()

        def one(g: dict) -> dict | None:
            if not g.get("loop"):
                return None
            gid, cfg = g["goal_id"], self.cfg(g)
            try:
                st = json.loads(g["loop_state"] or "{}") if "loop_state" in g else self.state(gid)
            except ValueError:
                st = {}
            waiting = None
            if g["loop"] == "active" and g.get("loop_next_at") is None and gid not in running_ids and not g.get("loop_wake_at"):
                waiting = "new_data"  # 没有定时间：等来源有新东西 / 等的事件
            segs = {n: {k: goal_text(s[k], lang) if k in ("progress", "next") else s[k]
                        for k in ("progress", "next", "cursor", "updated_at") if s.get(k) is not None} for n, s in (st.get("segments") or {}).items()}
            if g["loop"] == "active" and not held:
                held.append(self.held(g))
            a = agg.get(gid) or {}
            return {"status": g["loop"], "reason": g.get("loop_reason"), "origin": cfg.get("origin"),
                    "done_when": goal_text(cfg.get("done_when") or "", lang), "until_at": cfg.get("until_at"),
                    "expires_at": None, "renew_due": False,  # 旧端还读这两个字段：loop 不再有自带的寿命（G-04），一直是空
                    "every": cfg.get("every"), "on_new": self.sources(g), "continuous": bool(cfg.get("continuous")),
                    "progress": goal_text(st.get("progress") or "", lang), "next": goal_text(st.get("next") or "", lang),
                    "tried": [goal_text(x, lang) for x in st.get("tried") or []], "segments": segs,
                    "rounds": int(a.get("n") or 0), "running": gid in running_ids, "next_run_at": g.get("loop_next_at") if g["loop"] == "active" else None,
                    "waiting_for": waiting, "last_run": last.get(gid), "tokens_today": int(a.get("today") or 0), "tokens_total": int(a.get("total") or 0),
                    "stall": int(g.get("loop_stall") or 0), "held": held[0] if g["loop"] == "active" else None,
                    "awaiting_confirm": goals_mod.awaiting_confirm(g),
                    "handoff": last_step.source(self.app, g, cfg), "last_step": last_step.view(self.app, g, cfg, st),
                    "bg_paused": bg_paused and self.owned(g)}  # 后台总暂停管着它（只管 Familiar 自己的目标）

        return [one(g) for g in goals]

    def list(self, system: bool | None = None) -> list[dict]:
        """带 loop 的目标（结束的不列）。system=True 只要系统预设目标，False 只要用户的，None 全部。"""
        where = "loop IS NOT NULL AND loop<>'finished' AND status='active'"
        if system is not None:
            where += " AND COALESCE(source,'user_goal')" + ("=" if system else "<>") + f"'{SYSTEM}'"
        return [g for g in self.db.all(f"SELECT * FROM goals WHERE {where} ORDER BY position, created_at") if self.live(g)]

    # ---------- 写 ----------
    def _set(self, goal_id: str, emit: bool = True, **f: Any) -> None:
        self.app.goals.set_loop(goal_id, **f)
        if "loop" in f or "loop_cfg" in f:
            row = self._row(goal_id)
            ws = self.cfg(row).get("on_event") if row.get("loop") == "active" and row["status"] == "active" else None

            def update_filters() -> None:
                filters = dict(self._event_filters)
                if ws:
                    filters[goal_id] = ws
                else:
                    filters.pop(goal_id, None)
                self._event_filters = filters

            self.db.after_commit(update_filters)
        if emit:
            self.bus.emit(GOAL_UPDATED, {"goal_id": goal_id, "change": "loop"})

    def save_state(self, goal_id: str, patch: dict, segment: str | None = None) -> dict:
        """合并写回工作状态。太长（loop.state_max_chars）抛 ValueError：状态是给下一圈接着做用的，不是日志。"""
        whole = self.state(goal_id)
        st = whole.setdefault("segments", {}).setdefault(segment, {}) if segment else whole
        lang = i18n.effective(self.app)
        for k in ("progress", "next", "notes"):
            if patch.get(k) is not None:
                # 原始进度参与连续无进展判断，展示和写运行备注时再转成用户文案。
                st[k] = str(patch[k]).strip()
        if patch.get("blocked") is not None:  # 卡在哪：留到下一圈看；之后哪一圈存了新的「做到哪」而没再说卡住，就清掉
            st["blocked"] = str(patch["blocked"]).strip()
            if not st["blocked"]:
                st.pop("blocked")
        elif patch.get("progress") is not None:
            st.pop("blocked", None)
        if patch.get("cursor") is not None:
            cur = patch["cursor"]
            if not isinstance(cur, dict):
                cur = {"at": cur}
            st["cursor"] = {**(st.get("cursor") or {}), **cur}
        if patch.get("tried"):
            tried = patch["tried"] if isinstance(patch["tried"], list) else [patch["tried"]]
            attempts = [*(st.get("tried") or []), *tried]
            st["tried"] = list(dict.fromkeys(goal_text(str(x).strip(), lang) for x in attempts if str(x).strip()))[-int(lpol("tried_max", 12)):]
        st["updated_at"] = now()
        body = dumps(whole)
        cap = int(lpol("state_max_chars", 6000))
        if len(body) > cap:
            raise ValueError(f"工作状态太长（{len(body)} 字，上限 {cap}）：只留接着做要用的东西，长内容写进目标的工作文件")
        self._set(goal_id, emit=False, loop_state=body)
        return st

    def start(self, goal_id: str, *, done_when: str = "", until_at: float | None = None, every: str | None = None,
              on_new: list[str] | None = None, on_event: list[dict] | None = None, continuous: bool = False,
              first: Any = "now", session_id: str | None = None, steps: int | None = None, origin: str | None = None,
              meta: dict | None = None, origin_from: str | None = None) -> dict:
        """给目标开 loop（已经开着就改设置，状态留着）。done_when 空 = 一直做到用户停。first：第一圈什么时候跑。
        origin：Familiar 自己从历史里拉进来的（history_loop.ORIGIN）；这一类同时在做的个数由 history_loop 从候选里补开时管，
        一圈按后台档、只在闲时跑。meta：附加信息（如 project、device），记进 cfg。"""
        g = self._row(goal_id)
        if g["status"] != "active":
            raise ValueError("这个目标已经结束了，先重新打开再开 loop")
        if every:
            every = sch.normalize(every)
            sch.validate(every)
            if sch.parse(every)[0] == "runonce":
                raise ValueError("every 是重复的节奏（interval@2h、daily@09:00）；只跑一次的事用 first 定时间")
        fresh = g.get("loop") in (None, "finished")
        if until_at and until_at <= _sched_now():
            raise ValueError("截止时间已经过了：写一个以后的时间，或者不写")
        cfg = {**self.cfg(g), "done_when": (done_when or "").strip(), "until_at": until_at, "every": every, "on_new": list(on_new or []),
               "on_event": list(on_event or []), "continuous": bool(continuous)}
        if fresh:  # 新开或停了再开：开始时间从现在算（每一圈的输入里写着它开了多久）
            cfg["started_at"] = now()
        if session_id:
            cfg["session_id"] = session_id
        if origin:
            cfg["origin"] = origin
        if meta:
            cfg.update(meta)
        if origin_from:
            cfg["origin_from"] = origin_from  # 从哪个 AI 工具的会话拉来的：那个工具的读取关了就停（history_loop.readable）
        if steps:
            cfg["steps"] = int(steps)
        cfg.setdefault("started_at", now())
        kind, at = parse_wake(first, _sched_now(), self.app.tasks.tz)
        if kind == "new" and not (cfg["on_new"] or cfg["on_event"] or self.sources(g)):
            raise ValueError("first=new_data 要先写 on_new（等哪个来源的新东西）")
        self._set(goal_id, loop="active", loop_cfg=dumps(cfg), loop_next_at=at, loop_reason=None, loop_stall=0, loop_fails=0,
                  loop_seen_at=g.get("loop_seen_at") or now())
        self.kick()
        return self.view(self._row(goal_id))

    def pause(self, goal_id: str, reason: str = "user") -> dict:
        g = self._row(goal_id)
        if g.get("loop") in ("active", "stalled", "failing"):
            self._set(goal_id, loop="paused", loop_reason=reason)
            rnd = self.rounds.get(goal_id)
            if rnd:
                rnd.stop.set()
        return self.view(self._row(goal_id))

    def resume(self, goal_id: str, first: Any = "now") -> dict:
        """恢复：只对暂停的、因为没进展或连续出错停下的有效，计数清零，马上排一圈。已结束的不从这里开（走 start）。"""
        g = self._row(goal_id)
        if not g.get("loop"):
            raise ValueError("这个目标没开 loop")
        if g["status"] != "active":
            raise ValueError("这个目标已经结束了，先重新打开再接着推进")
        if g["loop"] == "finished":
            raise ValueError("这个持续推进已经结束了：要接着做就重新开始")
        if g["loop"] == "active":
            return self.view(g)
        kind, at = parse_wake(first, _sched_now(), self.app.tasks.tz)
        st = self.state(goal_id)
        st.pop("auto_resumes", None)  # 他亲手恢复：连续出错时照样先自动歇一歇再试
        self._set(goal_id, loop="active", loop_reason=None, loop_stall=0, loop_fails=0, loop_next_at=at if kind != "new" else None, loop_state=dumps(st))
        self.kick()
        return self.view(self._row(goal_id))

    def handoffs(self) -> list[dict]:
        """loop 开着的接过来的目标（cfg.origin）：就是「在做」的那几个（候选还没建成目标，不在这里）。"""
        rows = self.db.all("SELECT * FROM goals WHERE loop='active' AND status='active' AND loop_cfg LIKE '%\"origin\"%'")
        return [g for g in rows if self.cfg(g).get("origin")]

    def stop(self, goal_id: str, reason: str = "user") -> dict:
        """结束 loop：不再醒；目标本身和工作状态留着（目标完不完成由用户确认）。正在跑的那一圈就地收工。"""
        self._row(goal_id)
        self._set(goal_id, loop="finished", loop_reason=reason, loop_next_at=None, loop_wake_at=None)
        rnd = self.rounds.get(goal_id)
        if rnd:
            rnd.stop.set()
        if reason == "user":  # 他停了这个目标：它派到手机上还在做的也停
            for sid in [s for s, g in self.phone_sids.items() if g == goal_id]:
                phone_use.user_stopped(self.app, sid, "用户停了这个目标")
                self.phone_sids.pop(sid, None)
            self.phone_results.pop(goal_id, None)
        return self.view(self._row(goal_id))

    def drop_unreadable(self) -> int:
        """从 AI 工具会话里拉进来的目标：「其他 AI 工具的会话」「目标」或那个工具的读取关了就停下（T-110，loop 结束、原因 stopped，开回来不恢复）。"""
        from ..mem import history_loop

        n = 0
        for g in self.db.all("SELECT * FROM goals WHERE loop IN ('active','stalled','failing','paused')"):
            cfg = self.cfg(g)
            if cfg.get("origin") == history_loop.ORIGIN and not history_loop.readable(self.app, cfg.get("origin_from")):
                self.stop(g["goal_id"], reason="stopped")
                n += 1
        return n

    def halt_user_rounds(self) -> int:
        """关掉目标（modules/halt.py）：用户目标正在跑的那一圈立刻停（连带它派出的子任务、后台命令、手机任务）；系统预设的照跑（R3-10）。
        loop 状态不改，开回来照常醒。"""
        n = 0
        for gid, rnd in list(self.rounds.items()):
            g = self.db.one("SELECT source FROM goals WHERE goal_id=?", (gid,))
            if g and (g["source"] or "user_goal") != SYSTEM and not rnd.stop.is_set():
                rnd.stop.set()
                if rnd.session_id:
                    from ..modules.halt import reason

                    self.app.agent.cancel(rnd.session_id, how="host")  # 循环收工不是用户点停止，不连带手机 / 浏览器任务；这里显式连带子任务、后台命令
                    self.app.subagents.cancel_for(rnd.session_id, reason(self.app))
                    self.app.procs.cancel_for(rnd.session_id, reason(self.app))
                n += 1
        return n

    # ---------- 手机任务的结果（T-034：派出去这一圈就结束，回来提前起下一圈） ----------
    def phone_back(self, sid: str) -> bool:
        """agent.recovery.handoff_ready 转来的：这个 loop 会话的手机任务有结果了。那一圈还在跑 → 留给它（回合里会读到，跑完再看一次）；
        已结束 → 结果记下、提前起下一圈。不是登记过的会话（Core 重启后接回的）返回 False。"""
        gid = self.phone_sids.get(sid)
        if gid is None:
            return False
        rnd = self.rounds.get(gid)
        if rnd is not None and rnd.session_id == sid:
            return True
        phones = handoff.source(self.app, "phone")
        items = phones.undelivered(sid)
        for i in items:
            self.phone_results.setdefault(gid, []).append(phones.text(i))
            phones.mark(i["id"])
        if not phone_use.pending(sid):
            self.phone_sids.pop(sid, None)
        g = self.db.one("SELECT loop FROM goals WHERE goal_id=?", (gid,))
        if items and g and g["loop"] == "active":
            self._set(gid, emit=False, loop_wake_at=now(), loop_wake_why="phone")
            self.kick()
        return True

    def renew(self, goal_id: str) -> dict:
        """旧入口（以前没写截止时间的 loop 开满 30 天要他续）：loop 不再有自带的寿命，旧卡片、旧端点了「再续」照常回当前状态，什么都不改。"""
        g = self._row(goal_id)
        if g.get("loop") in (None, "finished"):
            raise ValueError("这个持续推进已经停了：要接着做就重新开始")
        return self.view(g)

    def _sweep(self, at: float) -> None:
        """每 loop.new_data_poll_s 看一遍所有没结束的 loop（不只是到点要跑的）：过了他定的截止时间的停下说一次。"""
        if at - self._swept < float(lpol("new_data_poll_s", 60)):
            return
        self._swept = at
        for g in self.db.all("SELECT * FROM goals WHERE loop IN ('active','paused','stalled','failing') AND status='active'"):
            if self.cfg(g).get("until_at") and g["goal_id"] not in self.rounds and self.live(g):
                self._expired(g, at)
        if at - self._retire_checked >= RETIRE_CHECK_INTERVAL_S:  # 阈值是按天算的；它要扫消息表，跑在事件循环线程上，不能每分钟来一遍
            self._retire_checked = at
            self.retire_idle_imports(at)

    def retire_idle_imports(self, at: float) -> int:
        """接过来的目标 loop 已经停了（没进展 / 出错 / 做完 / 来源关了）、又很久没人碰（没有新的一圈、他也没提过）：收起来（放弃，挂着的一起结束）。
        不收起它们，目标页上永远是「在办」，数量只增不减，还一直占着去重名额；停在「等你定」的（最后一步卡）不动，那是等他拍板。"""
        days = float(lpol("import_idle_retire_days", 14))
        if days <= 0:
            return 0
        cutoff, n = at - days * 86400, 0
        for g in self.db.all("SELECT * FROM goals WHERE status='active' AND loop IN ('stalled','failing','finished') AND loop_cfg LIKE '%\"origin\"%'"):
            gid = g["goal_id"]
            if gid in self.rounds or not self.cfg(g).get("origin") or g.get("loop_reason") == last_step.REASON:
                continue
            ran = (self.db.one("SELECT MAX(COALESCE(finished_at, started_at)) AS t FROM goal_loop_runs WHERE goal_id=?", (gid,)) or {}).get("t")
            if (ran or g["created_at"]) > cutoff:
                continue  # 跑过的时间已经够新：不用再去扫消息表找他有没有提过
            if (self._mentioned_at(g) or 0) > cutoff:
                continue
            try:
                self.app.goals.update(gid, status="retired", celebrate=False)
                self.app.goals.add_update(gid, i18n.t("goal.update_idle_retired", i18n.effective(self.app)), "", source="proactive")
                n += 1
            except Exception:  # 一个收不起来不挡别的
                log.exception("retire idle import %s", gid)
        return n

    def set_next(self, goal_id: str, when: Any) -> tuple[str, float | None]:
        """对话里改下一圈的时间（用户说「晚上再看」）：只动下次醒来，别的不变。"""
        g = self._row(goal_id)
        if g.get("loop") != "active":
            raise ValueError("loop 没在运行，先恢复")
        kind, at = parse_wake(when, _sched_now(), self.app.tasks.tz)
        if kind == "new" and not (self.sources(g) or self.cfg(g).get("on_event")):
            raise ValueError("这个目标没有登记等哪个来源的新东西，写一个时间")
        self._set(goal_id, loop_next_at=at)
        self.kick()
        return kind, at

    def retime(self, old_tz, new_tz) -> int:
        """所在地时区变了（location.refresh）：节奏按钟点写的（「每天 9 点」）、下次醒来正是按旧时区算出的那一次的，按新时区重排。"""
        t, n = now(), 0
        ts = _sched_now()
        for g in self.db.all("SELECT * FROM goals WHERE loop='active' AND loop_next_at IS NOT NULL AND loop_next_at>?", (ts,)):
            every = self.cfg(g).get("every")
            try:
                if not every or sch.parse(sch.normalize(every))[0] not in sch.WALL_KINDS:
                    continue
                was = self.app.tasks.compute_next(sch.normalize(every), t, tz=old_tz)
                nxt = self.app.tasks.compute_next(sch.normalize(every), t, tz=new_tz)
            except ValueError:
                continue
            if was is None or nxt is None or abs(was - g["loop_next_at"]) > 60:
                continue
            self._set(g["goal_id"], emit=False, loop_next_at=nxt)
            n += 1
        return n

    def run_now(self, goal_id: str) -> dict:
        """界面「立即跑一圈」：排到现在；正在跑就不动。"""
        g = self._row(goal_id)
        if g.get("loop") != "active":
            raise ValueError("loop 没在运行，先恢复")
        if goal_id not in self.rounds:
            self._set(goal_id, loop_next_at=now(), loop_wake_why="manual")
            self.kick()
        return self.view(self._row(goal_id))

    def cancel_queued(self, goal_id: str) -> None:
        """他在运行中心取消了这张排着的票（任务闸门的 hooks["loop"]）：这一圈不开了，按它自己的周期等下一次（没有周期就等下一次唤醒）。
        撤了票却把下次时间留在过去，due() 每一拍都会用同一个 key 再排回来——取消等于没做，反复点也停不掉。"""
        g = self.db.one("SELECT * FROM goals WHERE goal_id=?", (goal_id,))
        if g is None or g.get("loop") != "active":
            return  # 目标没了 / 已经不推进了：票撤了就是撤了
        every = self.cfg(g).get("every")
        self._set(goal_id, loop_next_at=self.app.tasks.compute_next(sch.normalize(every)) if every else None,
                  loop_wake_at=None, loop_wake_why=None)

    # ---------- 系统预设目标 ----------
    def register_segment(self, preset: str, name: str, fn: Segment, sources: list[str] | Callable[[], list[str]] | None = None,
                         replaces: list[str] | None = None, applies: Callable[[], bool] | None = None) -> None:
        """登记系统预设目标的一段工作：async fn(app, rnd) -> 这一圈做了什么（一句话；没事可做返回空）。
        做有限的一小批就返回；游标用 rnd.save(cursor=…) 存，下一圈从 rnd.state 读；每处理一项 await rnd.pause_point()。
        sources：observations.source 的前缀（或返回前缀列表的函数，来源是设备连上后才登记的），这些来源有新观察时唤醒这个目标。
        replaces：这一段接管的内置作业 job_id；预设目标建好后那些作业停用（不删），同一件事不两边各跑一遍。
        applies：这一段对这个用户有没有用（比如还没有任何设备传图）；一段都用不上的预设目标不建、不列、不跑，用得上了下一拍自己建。"""
        if preset not in PRESETS:
            raise KeyError(f"没有这个系统预设目标：{preset}")
        self.segments.setdefault(preset, {})[name] = {"fn": fn, "sources": sources if callable(sources) else list(sources or []),
                                                      "replaces": list(replaces or []), "applies": applies}

    def live(self, g: dict) -> bool:
        """这个目标的 loop 现在有没有人干活：用户目标一直有（模型）；系统预设目标要有登记的工作段——没有就不跑、不列（功能还没装上）。"""
        return (g.get("source") or "user_goal") != SYSTEM or self.applies(g.get("preset") or "")

    def applies(self, preset: str) -> bool:
        """这个预设目标有没有一段用得上（登记了、且 applies 为真或没给）。"""
        for seg in self.segments.get(preset, {}).values():
            try:
                if seg["applies"] is None or seg["applies"]():
                    return True
            except Exception:  # 判断出错按用不上
                log.exception("preset %s applies", preset)
        return False

    def ensure_presets(self) -> None:
        """启动时：有登记工作段的系统预设目标没有就建（不建讨论线程、不建工作文件），loop 一直开着；从没排过就排第一圈。"""
        self._install_presets(self._preset_changes())

    def _preset_changes(self) -> list[str]:
        changes = []
        for key in PRESETS:
            if not self.applies(key):
                continue
            g = self.db.one("SELECT * FROM goals WHERE preset=? AND source=?", (key, SYSTEM))
            if not g or (g.get("loop") == "active" and g.get("loop_next_at") is None and not g.get("loop_state")) or any(
                    self.db.one("SELECT 1 FROM tasks WHERE job_id=? AND is_heartbeat=1 AND enabled=1", (job,))
                    for seg in self.segments[key].values() for job in seg["replaces"]):
                changes.append(key)
        return changes

    def _install_presets(self, keys: list[str]) -> None:
        if not keys:
            return
        with self.db.write() as c:
            lang = i18n.effective(self.app)
            for key in keys:
                p = PRESETS[key]
                g = self.db.one("SELECT * FROM goals WHERE preset=? AND source=?", (key, SYSTEM))
                if not g:
                    gid = self.app.goals.create_preset(i18n.t(p["title"], lang), i18n.t(p["summary"], lang), key, {"continuous": True, "started_at": now()})
                    g = self._row(gid)
                if g.get("loop") == "active" and g.get("loop_next_at") is None and not g.get("loop_state"):
                    self._set(g["goal_id"], emit=False, loop_next_at=now() + float(lpol("preset_first_delay_s", 60)))
                jobs = [j for seg in self.segments[key].values() for j in seg["replaces"]]
                if jobs:
                    c.executemany("UPDATE tasks SET enabled=0, updated_at=? WHERE job_id=? AND is_heartbeat=1 AND enabled=1", [(now(), j) for j in jobs])

    # ---------- 唤醒 ----------
    def kick(self) -> None:
        """有 loop 刚到期（新开、恢复、来了新东西）：不等调度器的下一拍，一两秒后就看一眼。没有事件循环（CLI、测试里同步调用）就算了。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._loop = loop
        if self._kick is None or self._kick.cancelled() or self._kick.when() <= loop.time():
            self._kick = loop.call_later(float(lpol("kick_delay_s", 2)), lambda: bg.spawn(self.tick(), name="loops.tick"))

    @property
    def running(self) -> set[asyncio.Task]:
        """在跑的圈和调度拍（jobs/bg.py 登记里名字以 loops. 开头、还没结束的）。"""
        return set(bg.pending("loops."))


    def owned(self, g: dict) -> bool:
        """Familiar 自己的目标：系统预设的、Familiar 自己建的跟进（assistant_tracking），和从别的 AI 工具接过来的（cfg.origin）。
        用户自己开的目标推进不归总暂停管（R3-15）。"""
        return (g.get("source") or "user_goal") in (SYSTEM, "assistant_tracking") or bool(self.cfg(g).get("origin"))

    def halt(self) -> list[dict]:
        """后台总暂停：Familiar 自己的目标正在跑的那一圈收工（工作段在 pause_point、模型回合由 background 取消），恢复后接着做。"""
        out = []
        for gid, rnd in list(self.rounds.items()):
            g = self.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))
            if g and self.owned(g):
                rnd.halted = True
                rnd.stop.set()
                out.append({"kind": "loop", "name": g["title"]})
        return out

    def watched(self) -> set[str]:
        """当前在等的事件名（内存里的过滤器缓存，更新在 _set；不查库）。"""
        return {w.get("event") for ws in self._event_filters.values() for w in ws}

    def _on_event(self, ev: dict) -> None:
        """只记唤醒意图，不查库、不写库。来源按源合并，带过滤器的事件先匹配、再按目标合并，后来的无关事件不会覆盖命中。"""
        name = ev.get("event") or ""
        if not is_real(ev) or (name != INGEST_UPDATED and not self._event_filters):
            return
        p = ev.get("payload") or {}
        loop: asyncio.AbstractEventLoop | None = None
        try:
            loop = asyncio.get_running_loop()
            self._loop = loop
        except RuntimeError:
            bus_loop = getattr(self.bus, "_loop", None)
            loop = self._loop if self._loop is not None and self._loop.is_running() else (
                bus_loop if bus_loop is not None and bus_loop.is_running() else None)
        if self.db.in_write():
            if loop is None:
                return

            def later() -> None:
                if loop is None or loop.is_closed():
                    return
                try:
                    running = asyncio.get_running_loop()
                except RuntimeError:
                    running = None
                try:
                    if running is loop:
                        self._on_event(ev)
                    else:
                        loop.call_soon_threadsafe(self._on_event, ev)
                except RuntimeError:
                    pass
            self.db.after_commit(later)
            return
        if loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not loop:
            try:
                loop.call_soon_threadsafe(self._on_event, ev)
            except RuntimeError:
                pass
            return
        if name == INGEST_UPDATED:
            if int(p.get("added") or 0) <= 0:
                return
            src = str(p.get("source") or "")
            self._wakes.pop(("source", src), None)
            self._wakes["source", src] = (now(), f"new_data:{src}", None)
        else:
            matched = False
            for gid, filters in self._event_filters.items():
                for w in filters:
                    if w.get("event") == name and all(p.get(k) == v for k, v in (w.get("filter") or {}).items()):
                        self._wakes.pop(("goal", gid), None)
                        self._wakes["goal", gid] = (now(), f"event:{name}", w)
                        matched = True
                        break
            if not matched:
                return
        if self._wakes and (self._waking is None or self._waking.done()):
            self._waking = bg.spawn(self._drain_wakes(), name="loops.wake", mode="wait")

    def _match_wakes(self, pending: dict) -> list[tuple[dict, float, str]]:
        hits = []
        for g in self.db.all("SELECT * FROM goals WHERE loop='active' AND status='active'"):
            sources = None
            for (kind, key), (at, why, watch) in reversed(pending.items()):
                if kind == "source":
                    if sources is None:
                        sources = tuple(self.sources(g))
                    matched = key.startswith(sources)
                else:
                    matched = key == g["goal_id"] and watch in (self.cfg(g).get("on_event") or [])
                if matched:
                    hits.append((g, at, why))
                    break
        return hits

    def _write_wakes(self, hits: list[tuple[dict, float, str]]) -> bool:
        changed = False
        with self.db.write():
            for g, at, why in hits:
                gid = g["goal_id"]
                current = self.db.one("SELECT * FROM goals WHERE goal_id=? AND loop='active' AND status='active'", (gid,))
                if not current or current["loop_cfg"] != g["loop_cfg"] or current["loop_wake_why"] == "manual":
                    continue
                if current["loop_seen_at"] != g["loop_seen_at"] or current["loop_wake_at"] != g["loop_wake_at"]:
                    continue
                self._set(gid, emit=False, loop_wake_at=at, loop_wake_why=why)
                changed = True
        return changed

    def _restore_wakes(self, pending: dict) -> None:
        # 没写成的这批放回去；等待期间新到的同名意图更新，不能被旧值盖掉。
        self._wakes = {k: v for k, v in pending.items() if k not in self._wakes} | self._wakes

    async def _drain_wakes(self) -> None:
        # 和 tick 共用兜底读连接。只处理一批，持续到达的事件留给下一拍，不能一直占着调度锁。
        async with self._tick_lock:
            await self._flush_wakes()
            if self._wakes:
                self.kick()

    async def _flush_wakes(self) -> bool:
        """把收到的唤醒意图写到目标上。失败/取消不丢意图，等下一次 tick 或稍后重试；返回是否还要继续处理新到的意图。"""
        # 每次只取一批。tick 也通过这把锁排在已收到的通知之后，持续新到的通知留给下一批。
        async with self._wake_lock:
            if not self._wakes:
                return True
            pending, self._wakes = self._wakes, {}
            try:
                hits = await self.db.control_read(self._match_wakes, pending)
                if not hits:
                    return True
                changed, cancelled = await self.app.tasks._settled(write_off_loop(self._write_wakes, hits))
            except asyncio.CancelledError:
                self._restore_wakes(pending)
                raise
            except ControlReadBusy as exc:
                self._restore_wakes(pending)
                log.debug("loops 唤醒读取被占用，稍后重试：%s", exc)
                self.kick()
                return False
            except Exception:
                self._restore_wakes(pending)
                self.kick()
                raise
            if changed:
                self.kick()
            if cancelled is not None:
                raise cancelled
            return True

    def _poll_sources(self, at: float, running_ids: frozenset[str]) -> list[tuple[dict, float, str]]:
        """兜底（事件漏了、Core 当时没在跑）：只找比上次开工更新的观察，写唤醒时再核对。"""
        hits = []
        for g in self.db.all("SELECT * FROM goals WHERE loop='active' AND status='active' AND loop_wake_at IS NULL"):
            if g["goal_id"] in running_ids:
                continue
            for src in self.sources(g):
                src = str(src or "")
                pat = src + "%"
                seen = g.get("loop_seen_at") or 0
                if src.startswith("agent"):
                    adb = getattr(self.app, "agent_db", None)
                    obs = (adb or self.db).one("SELECT 1 AS x FROM agent_observations WHERE source LIKE ? AND created_at>? LIMIT 1", (pat, seen)) if adb is not None else None
                else:
                    obs = self.db.one("SELECT 1 AS x FROM observations WHERE source LIKE ? AND created_at>? LIMIT 1", (pat, seen))
                if obs:
                    hits.append((g, at, f"new_data:{src}"))
                    break
        return hits

    def due(self, at: float) -> list[dict]:
        rows = self.db.all("SELECT * FROM goals WHERE loop='active' AND status='active' AND ((loop_next_at IS NOT NULL AND loop_next_at<=?)"
                           " OR loop_wake_at IS NOT NULL) ORDER BY COALESCE(loop_next_at, loop_wake_at)", (at,))
        return [g for g in rows if self.live(g)]

    def _claim_round(self, g: dict, at: float, run_id: str, trigger: str) -> bool:
        # 读到期列表后他可能已改期或取消。认领与运行记录一起提交，任一步写失败都保留下次时间和唤醒。
        gid = g["goal_id"]
        with self.db.write() as c:
            current = self.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))
            if not current or any(current[k] != g[k] for k in (
                    "loop", "status", "loop_cfg", "loop_next_at", "loop_seen_at", "loop_wake_at", "loop_wake_why")):
                return False
            if not self.app.goals.claim_loop(gid, at):
                return False
            c.execute("INSERT INTO goal_loop_runs(run_id,goal_id,trigger,status,started_at) VALUES(?,?,?,?,?)", (run_id, gid, trigger, "running", now()))
            return True

    async def tick(self, at: float | None = None) -> int:
        """调度器每拍调：到期的 loop 过闸（总暂停、前台在忙、并发满都留到下一拍，不丢）后各开一圈。返回开了几圈。
        总暂停只拦 Familiar 自己的目标（owned），用户自己开的目标推进照常。"""
        if self._ticking:
            self.kick()
            return 0
        self._ticking = True
        try:
            async with self._tick_lock:
                return await self._tick(at or now())
        except Exception:
            self.kick()
            raise
        finally:
            self._ticking = False

    async def _tick(self, at: float) -> int:
        gate = self.app.background
        self.bus.bind_loop()  # 下面这些写库交给工作线程；线程里发的事件交回这个循环通知
        await write_off_loop(self._flush_tells, at)
        await write_off_loop(self._sweep, at)
        if at - self._polled >= float(lpol("new_data_poll_s", 60)):
            try:
                hits = await self.db.control_read(self._poll_sources, at, frozenset(self.rounds))
            except ControlReadBusy:
                self.kick()  # 读池/线程忙：这一拍先不推进轮询水位，稍后重试
            else:
                if hits:
                    _, cancelled = await self.app.tasks._settled(write_off_loop(self._write_wakes, hits))
                    if cancelled is not None:
                        raise cancelled
                self._polled = at
        await write_off_loop(self.drop_unreadable)
        if at - self._presets_at >= float(lpol("new_data_poll_s", 60)):  # 预设目标的工作段刚用得上（第一台设备开始传图）：不等重启就建
            try:
                keys = await self.db.control_read(self._preset_changes)
            except ControlReadBusy:
                self.kick()
            else:
                if keys:
                    _, cancelled = await self.app.tasks._settled(write_off_loop(self._install_presets, keys))
                    if cancelled is not None:
                        raise cancelled
                self._presets_at = at
        n, waiting = 0, False
        for f in self.refill:
            try:
                await write_off_loop(f)  # 补开接过来的目标 / 放回攒着的最后一步都要查库 / 写库，不能占事件循环
            except Exception:  # best-effort: 补开出错不挡这一拍
                log.exception("loop refill")
        await self._flush_wakes()
        try:
            due = await self.db.control_read(self.due, at)
        except asyncio.CancelledError:
            raise
        except ControlReadBusy:
            self.kick()
            due = []
        except Exception:
            log.exception("loops 到期查询失败，稍后重试")
            self.kick()
            due = []
        paused = gate.paused()
        ahead = self._work_waiting()  # 排着的主动工单最先：每张留一个位子
        # 这一拍的位子账只减不增：认领要等写锁，先开的圈可能在等的时候跑完让出位子，不能在同一拍又拿来多开一圈。
        slots, idle_slots = gate.free(), gate.idle_free()
        # 他亲手点的「立即跑一圈」排在前面：位子全满 / 前台在忙时下面会 break，按到期先后排的话他自己点的那一圈会被前面的目标挡掉
        for g in sorted(due, key=lambda x: ((x.get("loop_wake_why") or "") != "manual", self.idle_only(x))):  # 闲时才跑的排在最后
            gid = g["goal_id"]
            if gid in self.rounds:
                continue
            mine = self.owned(g)
            if paused and mine:
                continue  # 总暂停：Familiar 自己的目标留着，恢复后的下一拍接着做
            if self.switched_off(g):
                continue  # 后台功能总开关关着（policies/features.toml）：不开这一圈，下次时间不动，开回来接着
            lazy = self.idle_only(g) and (g.get("loop_wake_why") or "") != "manual"  # 他亲手点的「立即跑一圈」照常排
            if lazy and (waiting or ahead or gate.busy_ahead() or min(gate.idle_free(), idle_slots) <= 0):
                # 闲时才跑：有工单在排、有他开的目标在等位子、有人在等的事（前台 / 交办 / 定时 / 工单 / 他开的目标）在跑或在用模型、
                # 或闲时的活已经占到「总位数 − 1」个位子，都不开。同是闲时的按到期先后来，前一个没开成后面的也不越过去。
                # 这一拍里忙不会自己变闲（开了一圈只会更忙），后面同类的不再逐个问：几百个这类目标时每拍逐个查库卡住事件循环约 1 s
                waiting = True
                continue
            if (g.get("source") or "user_goal") != SYSTEM and not self.app.modules.enabled("goals"):
                continue  # 目标模块关着：用户目标的 loop 不跑（goal 工具也没下发），留着等模块开回来
            if self._expired(g, at):
                continue
            tok = CAP_EXEMPT.set(True)  # 付费 key 的每日上限下面按目标单独看（held：手动的一圈不受限）
            try:
                front = gate.foreground()
                free = min(gate.free(), slots)
                full = free <= 0
                stop = front or full or gate.blocked(owned=mine) or gate.share_reserved()
            finally:
                CAP_EXEMPT.reset(tok)
            if stop:
                if full and not front and not lazy:
                    self.make_room(1, users=False)  # 他要的目标没有位子：闲时才跑的那一圈做完手上这一步让出来，位子一空就回到这里
                break
            if ahead >= free and (g.get("loop_wake_why") or "") != "manual":
                waiting = True
                continue  # 剩下的空位留给排着的主动工单（它在等他把话说完）：这个目标等下一个位子
            if self.held(g, at) and (g.get("loop_wake_why") or "") != "manual":
                waiting = True
                continue  # 云端 key 今天的花费到上限：下次时间不动，每一拍重看——过了零点、他调高或关掉上限、换成不计费的模型就接着做
            tg = getattr(getattr(self.app, "job_manager", None), "gate", None)  # 任务准入闸门：在办的任务总数到上限，这一圈留着不认领（下次时间不动），位子空了 tg 叫 kick 再来
            async with offload_saves():
                if tg is not None and not tg.request("loop", gid, g["title"], rank=tg.rank_of("loop_idle" if lazy else "loop")):
                    waiting = True
                    continue
                # 等写锁前占位，不能让另一批后台工作重用同一个位子。只有数据库事务交给线程。
                trigger, why = self._trigger(g, at)
                rnd = Round(self, gid, new_id("lrun"), trigger, why, lazy=lazy)
                self.rounds[gid] = rnd
                claimed = False
                try:
                    gate.enter("loop", gid, g["title"], idle=lazy)
                    claimed, cancelled = await self.app.tasks._settled(write_off_loop(self._claim_round, g, at, rnd.run_id, trigger))
                finally:
                    if not claimed:
                        self.rounds.pop(gid, None)
                        if tg is not None:
                            tg.release(gid)
                        gate.leave(gid)
                if claimed:
                    otok = OWNER.set(f"loop:{gid}") if mine else None
                    try:
                        with model_gate.task_scope(gid):
                            bg.spawn(self._run(g, rnd), name="loops.round", owner=f"loop:{gid}" if mine else None, mode="wait", stop=rnd.stop, grace_s=closing.GRACE_S)
                    finally:
                        if otok is not None:
                            OWNER.reset(otok)
                    n += 1
                    slots -= 1
                    if lazy:
                        idle_slots -= 1
                if cancelled is not None:  # 已提交的圈必须先交给唯一执行者，不能留下无人运行的记录。
                    raise cancelled
        return n

    # ---------- 谁先用位子（pam.background 开头那段） ----------
    def idle_only(self, g: dict) -> bool:
        """闲时才跑的目标：不是他要的——Familiar 自己的常驻目标（系统预设）和从别的 AI 工具接过来的（cfg.origin）。他自己开的、Familiar 替他跟的照常排。"""
        return (g.get("source") or "user_goal") == SYSTEM or bool(self.cfg(g).get("origin"))

    def _work_waiting(self) -> int:
        """排着、还没开工的主动工单有几张。先叫工单队列看一眼：有空位它现在就开，剩下的才算在等。"""
        pw = getattr(self.app, "proactive_work", None)
        if pw is None or not pw.waiting():
            return 0
        pw.pump()
        return pw.waiting()

    def make_room(self, n: int = 1, users: bool = True, hand: int = 0) -> int:
        """更靠前的事没有位子：占着位子的最低一档让 n 个出来。先请闲时才跑的圈；不够、且来的是主动工单（users）时，再请他自己开的目标
        （同一档里后开工的先让）。被请的做完手上这一步就收工（工作段在下一处 pause_point，模型回合在下一步开头；这一步过了宽限还没完才取消），
        做到的已存进状态，位子再有了接着做。已经在收工的算在 n 里。他亲手点的那一圈最后才请、最多请 hand 圈：只有他这边的事引出的主动工单
        （别人发来的消息、订单变化，SCHED-IDLE 第 4 档，排在他开的目标前面）还缺位子时才请，别的不叫停它。返回这次请了几圈。"""
        n -= sum(1 for r in self.rounds.values() if r.stop.is_set())
        if n <= 0:
            return 0
        act = self.app.background.active
        late = lambda x: -float((act.get(x[0]) or {}).get("started_at") or 0)  # noqa: E731
        cand = [(gid, r) for gid, r in self.rounds.items() if r.trigger != "manual" and not r.stop.is_set() and (r.lazy or users)]
        cand.sort(key=lambda x: (not x[1].lazy, late(x)))
        pick = cand[:n]
        if hand > len(pick):  # 那几张工单先用上面让出来的位子，还不够的才请他亲手点的
            mine = sorted(((gid, r) for gid, r in self.rounds.items() if r.trigger == "manual" and not r.stop.is_set()), key=late)
            pick += mine[:min(hand, n) - len(pick)]
        for _, rnd in pick:
            rnd.gave_way = True
            rnd.stop.set()
        return len(pick)

    def step_stop(self, sid: str) -> bool:
        """后台回合每一步开头问（pam.agent）：这个会话是不是哪个目标正在跑的一圈、这一圈该不该就此收工（Round.step_stop）。不是目标的圈返回 False。"""
        for rnd in self.rounds.values():
            if rnd.session_id == sid:
                return rnd.step_stop()
        return False

    def switched_off(self, g: dict) -> bool:
        """这个目标的圈归的总开关关着：用户目标看 goal_loops、接过来的看来源（history）；系统预设目标要每一段都关了才算。"""
        if (g.get("source") or "user_goal") == SYSTEM:
            names = list(self.segments.get(g.get("preset") or "", {}))
            return bool(names) and all(switches.off(switches.segment_feature(g["preset"], n)) for n in names)
        return switches.off(switches.goal_feature(g, self.cfg(g).get("origin")))

    @staticmethod
    def _trigger(g: dict, at: float) -> tuple[str, str]:
        why = g.get("loop_wake_why") or ""
        if why == "manual":
            return "manual", why
        if why in ("resume", "retry", "continue", "start", "unpause"):
            return why, why
        if g.get("loop_wake_at") and (g.get("loop_next_at") is None or g["loop_next_at"] > at):
            return "wake", why or "new_data"
        return ("start" if not g.get("loop_state") else "schedule"), why

    @staticmethod
    def _stop_details(st: dict, lang: str, *, stalled: bool) -> str:
        progress = [st.get("progress")]
        if stalled:
            progress.append(st.get("blocked"))
        details = ""
        for key, values, sep in (("progress", progress, ". " if lang == "en" else "。"),
                                 ("tried", st.get("tried") or [] if stalled else [], ", " if lang == "en" else "、")):
            parts = [x.strip().rstrip("。.") for x in values if x and x.strip() != "—"]
            if text := sep.join(filter(None, parts)):
                details += i18n.t(f"loop.msg.{key}", lang, text=text)
        return details

    def _expired(self, g: dict, at: float) -> bool:
        """到了他定的截止时间：停下并告诉用户一次。没写截止时间的不按开了多久停：开了多久、他最近一次提到它写进每一圈的输入，还要不要接着做由那一圈判断。"""
        until = self.cfg(g).get("until_at")
        if not until or at < until:
            return False
        st = self.state(g["goal_id"])
        lang = i18n.effective(self.app)
        text = i18n.t("loop.msg.deadline", lang, title=g["title"], details=self._stop_details(st, lang, stalled=False))
        self.await_confirm(g, "deadline", at, text)
        return True

    def await_confirm(self, g: dict, reason: str, at: float, text: str, *, patch: dict | None = None, run_id: str | None = None,
                      detail: str = "") -> None:
        """loop 因「到截止时间 / 模型说做完了」停下，记时间线、告诉他一次。用户自己的目标由此进「待确认」（goals.awaiting_confirm）：
        目标本身不替他关，他确认完成才收尾（goals.update），没做完就重新开始持续推进；到点和做完走这一个入口，两边的用户可见状态才一致。
        接来的目标做完（没有最后一步可交）照旧只记「说做完了」；到点的接来目标只发消息，不记时间线。"""
        gid, lang = g["goal_id"], i18n.effective(self.app)
        own = goals_mod.is_user_goal(g)
        self._set(gid, emit=False, **{**(patch or {}), "loop": "finished", "loop_reason": reason, "loop_next_at": None, "loop_wake_at": None})
        if reason == "done" or own:
            self.app.goals.add_update(gid, i18n.t("goal.update_maybe_done" if reason == "done" else "goal.update_deadline_confirm", lang), detail[:500])
        self._deliver(g, text + (i18n.t("loop.msg.confirm_hint", lang) if own else ""), at, run_id=run_id, force=True, end="done" if reason == "done" else None, state=reason)

    # ---------- 一圈 ----------
    async def _run(self, g: dict, rnd: Round) -> None:
        gid = g["goal_id"]
        self.bus.bind_loop()  # 收尾的写库在登记线程；线程里发的事件交回这个循环通知
        self.bus.emit(GOAL_UPDATED, {"goal_id": gid, "change": "loop", "run_id": rnd.run_id, "status": "running"})
        status, note, error = "succeeded", "", None
        if rnd.trigger == "manual":
            CAP_EXEMPT.set(True)  # 他亲手点的「立即跑一圈」：这一圈的模型调用不受付费 key 每日上限管
        rnd.feature = switches.goal_feature(g, self.cfg(g).get("origin"))
        with switches.scope(rnd.feature):  # 这一圈里的模型调用、让路口按它问总开关（系统预设目标在工作段里各自设）
            work = asyncio.ensure_future(self._execute(g, rnd))
        try:
            budget, used, poll = float(self.cfg(g).get("round_s") or lpol("round_s", 900)), 0.0, float(lpol("budget_poll_s", 2))
            grace, parked, park_cap = float(lpol("stop_grace_s", 20)), 0.0, float(lpol("yield_cap_s", 1800))
            while not work.done():
                await asyncio.wait({work}, timeout=poll)
                gate = self.app.background
                if not (gate.user_busy() or gate.halted()):  # 给前台让路、总暂停停着的时间不算这一圈的
                    used += poll
                else:
                    parked += poll
                    if parked >= park_cap > 0 and not rnd.stop.is_set():
                        # 让路不计时是对的，但不能没有头：前台那一轮一直不结束（卡住的回合），这一圈会攥着后台位子一直停在原地，
                        # 别的活也上不来。停够 yield_cap_s 就按「给更靠前的事让了位子」收工，做到的已存进状态，前台空了从那里接着做
                        rnd.gave_way = True
                        rnd.stop.set()
                if used >= budget and not rnd.stop.is_set():
                    rnd.stop.set()  # 时间用完：先请它收工（工作段在 pause_point 看到），过了宽限还没停就取消
                if rnd.feature and not rnd.stop.is_set() and switches.off(rnd.feature):
                    rnd.switched = rnd.feature  # 跑到一半总开关关了：同样先请它收工，过了宽限取消
                    rnd.stop.set()
                if rnd.stop.is_set() and not work.done():
                    grace -= poll
                    if grace <= 0:
                        work.cancel()
                        await asyncio.wait({work})
            if work.cancelled():
                status, error = "partial", "switched_off" if rnd.switched else "time_up" if used >= budget else "stopped"
            elif isinstance(work.exception(), switches.SwitchedOff):  # 模型调用前发现总开关关了：这一圈就此收工，开回来接着做
                status, error = "partial", "switched_off"
            elif work.exception():
                e = work.exception()
                status, error = "failed", f"{type(e).__name__}: {e}"[:1000]
                log.error("loop %s 这一圈出错：%s", gid, error)
            else:
                note, status = work.result()
                if rnd.stop.is_set() and status == "succeeded":
                    status, error = "partial", "switched_off" if rnd.switched else "time_up" if used >= budget else "stopped"
            if rnd.halted:  # 总暂停叫停的：不算出错，做到的已存进状态，恢复后接着做
                status, error = "partial", PAUSED
        except asyncio.CancelledError:  # Core 要退出：这一圈记被打断，下次启动接着做
            work.cancel()
            await asyncio.wait({work})
            status, error = "cancelled", "interrupted"
            raise
        finally:
            tg = getattr(getattr(self.app, "job_manager", None), "gate", None)
            cancelled = None
            try:
                # 准入/后台位仍在本线程维护活账，只有登记表快照落盘交给工作线程；离开位子也并进同一批。
                async with offload_saves():
                    try:
                        if tg is not None:
                            tg.release(gid)
                    finally:
                        self.app.background.leave(gid)
            except asyncio.CancelledError as exc:
                cancelled = exc
            except Exception:
                log.exception("loop %s 释放准入/后台位失败", gid)
            try:
                _, interrupted = await self.app.tasks._settled(
                    write_off_loop(self._settle, gid, rnd, status, note, error))
                if interrupted is not None:
                    cancelled = cancelled or interrupted
            finally:
                # 收尾仍在等写锁时，不能让另一拍重新认领同一目标。失败交给后台登记，保留运行记录供 recover 接续。
                self.rounds.pop(gid, None)
            if rnd.session_id and rnd.session_id in self.phone_sids:  # 圈快结束时回来的结果：圈收完再接
                self.phone_back(rnd.session_id)
            if cancelled is not None:
                raise cancelled

    async def _execute(self, g: dict, rnd: Round) -> tuple[str, str]:
        if (g.get("source") or "user_goal") == SYSTEM:
            return await self._run_segments(g, rnd)
        return await self._agent_round(g, rnd)

    async def _run_segments(self, g: dict, rnd: Round) -> tuple[str, str]:
        """系统预设目标的一圈：登记的工作段挨个跑一小批。都没事可做 = quiet。某一段出错不挡别的段，这一圈记失败。"""
        notes, err = [], None
        for name, seg in list(self.segments.get(g.get("preset") or "", {}).items()):
            if rnd.stop.is_set():
                break
            fid = switches.segment_feature(g.get("preset") or "", name)
            if switches.off(fid):
                continue  # 这一段的后台功能总开关关着（读图、复核、读 AI 工具会话…）：这一段不跑，别的段照常
            if not await rnd.pause_point():
                break
            rnd.segment = name
            try:
                with switches.scope(fid):
                    note = await seg["fn"](self.app, rnd)
            except asyncio.CancelledError:
                raise
            except switches.SwitchedOff:  # 跑到一半这一段的总开关关了：这一段就此停下
                continue
            except Exception as e:
                log.exception("loop %s 的工作段 %s 出错", g["goal_id"], name)
                err = err or f"{name}: {type(e).__name__}: {e}"
                continue
            finally:
                rnd.segment = None
            if note and str(note).strip():
                notes.append(f"{name}：{str(note).strip()}" if len(self.segments[g["preset"]]) > 1 else str(note).strip())
        if err and not notes:
            raise RuntimeError(err)
        if err:  # 有的段做成了、有的段出错：圈算做成，但出错的那段写进这一圈的记录，别让它悄悄消失
            notes.append(f"（有一段出错：{err[:200]}）")
        if notes:
            self.save_state(g["goal_id"], {"progress": "；".join(notes)[:500]})
        return "；".join(notes), ("succeeded" if notes else "quiet")

    def _mentioned_at(self, g: dict) -> float | None:
        """他最近一次提到这个目标：它的讨论线程、它的会话里他发的话，或别处他的话里出现了目标标题。系统插的、后台回合的输入不算。"""
        r = self.db.one(
            f"SELECT MAX(created_at) AS t FROM messages WHERE role='user' AND COALESCE({jsonx.sql_meta('meta', '$.hidden')},0)=0"
            f" AND COALESCE({jsonx.sql_meta('meta', '$.origin')},'chat') IN ('chat','todo')"
            " AND (session_id=? OR session_id IN (SELECT session_id FROM sessions WHERE json_extract(context,'$.goal_id')=?) OR instr(content, ?) > 0)",
            (g.get("thread_session_id") or "", g["goal_id"], g["title"]))
        return (r or {}).get("t")

    def _reached(self, gid: str) -> tuple[int, float | None]:
        """就这个目标往他的对话里发过几条、最近一次什么时候（一条拆成几段的只算一次）。"""
        r = self.db.one(
            f"SELECT COUNT(*) AS n, MAX(created_at) AS t FROM messages WHERE role='assistant' AND {jsonx.sql_meta('meta', '$.source')}='goal_loop'"
            f" AND COALESCE({jsonx.sql_meta('meta', '$.segment')},0)=0"
            f" AND ({jsonx.sql_meta('meta', '$.goal_id')}=? OR instr(COALESCE({jsonx.sql_meta('meta', '$.goal_ids')},''), ?) > 0)", (gid, f'"{gid}"'))
        return int((r or {}).get("n") or 0), (r or {}).get("t")

    def _brief(self, text: str) -> tuple[str, str | None]:
        """这一圈写给他的那段话按主动消息的长度收（policies/proactive.toml [card] message_max_sentences；user_text.fit 在句子边界上收，不硬截）。
        返回（发出去的, 收短了才有的原文）：原文在真发出去时记进这个目标的进展（_deliver 的 full），目标页看得到。"""
        from ..initiative import proactive_settings
        from ..chat import user_text

        full = (text or "").strip()
        short = user_text.fit(full, 10 ** 6, i18n.effective(self.app), int(proactive_settings.pol().get("card.message_max_sentences", 3)))
        return (short, full) if short and short != full else (full, None)

    def _round_text(self, g: dict, rnd: Round) -> str:
        cfg, st = self.cfg(g), self.state(g["goal_id"])
        tz, lang = self.app.tasks.tz, "zh"  # worker 的输入统一用中文写，输出语言另由 output_language 指令定（同 task_run）
        fmt = lambda ts: datetime.fromtimestamp(ts, tz=tz).strftime("%Y-%m-%d %H:%M")  # noqa: E731
        rules = json.loads(g.get("acceptance_rules") or "[]")
        done = cfg.get("done_when") or ""
        if rules:
            done = (done + "\n" if done else "") + "\n".join(f"- {r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)}" for r in rules)
        why = rnd.woke_by or ""
        woke = i18n.t(f"loop.woke.{rnd.trigger}", lang) + (f"（{why.split(':', 1)[1]}）" if ":" in why else "")
        recent = self.db.all("SELECT started_at, status, reason_code, note FROM goal_loop_runs WHERE goal_id=? AND status<>'running' ORDER BY started_at DESC LIMIT ?",
                             (g["goal_id"], int(lpol("recent_runs", 3))))
        stall = int(g.get("loop_stall") or 0)
        said = self._mentioned_at(g)
        n_told, told_at = self._reached(g["goal_id"])
        hand = ""
        if cfg.get("origin"):  # 接过来的目标：规矩更严，交出时怎么对他说要用到来路（哪项功能、哪个工具、什么时候接的）
            from ..initiative.proactive_exits import from_text

            from ..mem import history_loop

            moved = history_loop.last_activity(self.app, str(cfg.get("device") or ""), str(cfg.get("project") or ""))
            hand = prompts.render("loop_round_handoff", source=from_text(last_step.provenance(self.app, g), lang == "en"),
                                  project_last=fmt(moved) if moved else "（没有记录）", known=last_step.known_lines(self.app, g))
        return prompts.render(
            "loop_round", title=g["title"], summary=g.get("summary") or "", description=g.get("description") or "",
            goal_file=self.app.goals.goal_file(g) if design.policy("goals").get("goals.goal_file", True) else "（无）",
            done_when=done or "（没有结束条件：一直做，直到用户说停）", until=fmt(cfg["until_at"]) if cfg.get("until_at") else "（没有）",
            now=fmt(now()), round=int(st.get("round") or 0) + 1, woke=woke,
            origin=i18n.t("loop.origin.handoff" if cfg.get("origin") else "loop.origin.user", lang),
            started=fmt(float(cfg.get("started_at") or g["created_at"])), mentioned=fmt(said) if said else "（没有记录）",
            reached=f"{n_told} 次，最近一次 {fmt(told_at)}" if n_told and told_at else "还没有",
            under=work_graph.round_lines(self.app, g) or "（还没归到哪件更大的事下面）",
            progress=st.get("progress") or "（第一圈，还没有记录）", next=st.get("next") or "（还没定）",
            cursor=json.dumps(st.get("cursor") or {}, ensure_ascii=False), tried="\n".join(f"- {x}" for x in st.get("tried") or []) or "（无）",
            notes=st.get("notes") or "（无）", blocked=st.get("blocked") or "（无）",
            recent="\n".join(f"- {fmt(r['started_at'])} {r['reason_code'] or r['status']}：{(r['note'] or '').strip()[:200]}" for r in recent) or "（无）",
            stalled=prompts.render("loop_round_stalled", n=stall) if stall else "",
            told=self._told_line(g["goal_id"], fmt),
            wake_default=cfg.get("every") or f"{int(lpol('wake_default_s', 1800)) // 60} 分钟后") + hand

    async def _agent_round(self, g: dict, rnd: Round) -> tuple[str, str]:
        """用户目标的一圈：新开一个内部会话跑一轮 agent（块集 goal_loop），输入是目标、结束条件和上一圈留下的工作状态。"""
        gid, agent = g["goal_id"], self.app.agent
        cfg = self.cfg(g)
        owner = self.app.background.owner()
        sid = agent.app.session_store.new_session("task", title=g["title"], parent_id=gid, context={"goal_id": gid, "loop_run": rnd.run_id, **({OWNER_KEY: owner} if owner else {})})
        rnd.session_id = sid
        with self.db.write() as c:
            c.execute("UPDATE goal_loop_runs SET session_id=? WHERE run_id=?", (sid, rnd.run_id))
        self.app.tools.load_groups(self.app, sid, ["goal"])
        steps = int(cfg.get("steps") or lpol("steps", 24))
        kw = dict(session_id=sid, origin="schedule", goal_id=gid, acceptance_rules=json.loads(g.get("acceptance_rules") or "[]"),
                  role="tasks", layout="goal_loop", background="low" if cfg.get("origin") else True)
        text = await bg.current().thread(self._round_text, g, rnd, kind="goal_read", name="goal.round_text")
        if rnd.stop.is_set():
            raise asyncio.CancelledError()
        back = self.phone_results.pop(gid, None)
        if back:
            text += prompts.render("loop_round_phone_back", results="\n\n".join(back))
        self.phone_sids[sid] = gid
        with ledger.scope(run_id=rnd.run_id):  # 这一圈里所有模型调用记同一个 run_id（goal_loop_runs.run_id，F-8）
            turn = await agent.run_turn(text, max_steps=steps, llm_kind="goal.round", **kw)
        if phone_use.pending(sid):
            rnd.phone_wait = True
        else:
            self.phone_sids.pop(sid, None)
        st = turn["status"]
        if st == "error":
            raise RuntimeError(turn.get("error") or "agent turn error")
        if st == "cancelled":
            raise asyncio.CancelledError()
        if not rnd.saved and not rnd.finish_reason and st != "nothing_to_do" and not rnd.stop.is_set():
            # 这一圈做了事却没存状态（多半是步数用完）：补一个只让它存状态的小回合；还不存就把它最后写的话记成「做到哪」，不丢
            with ledger.scope(run_id=rnd.run_id):
                await agent.run_turn(prompts.load("loop_save_nudge"), max_steps=2, hidden_input=True, llm_kind="goal.round", **kw)
            if not rnd.saved and (turn.get("text") or "").strip():
                rnd.save(progress=turn["text"].strip()[:400])
        note = (self.state(gid).get("progress") if rnd.saved else "") or (turn.get("reason") if st == "nothing_to_do" else "") or (turn.get("text") or "")
        if st == "nothing_to_do":
            return str(note).strip()[:1000], "quiet"
        # 用满了步数（最后一步只能写字）：这一圈是被上限收住的，记 partial，下一圈马上接着做
        return str(note).strip()[:1000], "partial" if st == "max_steps" or int(turn.get("steps") or 0) >= steps else "succeeded"

    # ---------- 收尾 ----------
    def _settle(self, gid: str, rnd: Round, status: str, note: str, error: str | None) -> None:
        self._decide(gid, rnd, status, note, error)
        word, code = vocab.convert("goal_loop_runs", status)
        self.bus.emit(GOAL_UPDATED, {"goal_id": gid, "change": "loop", "run_id": rnd.run_id, "status": word, **({"reason_code": code} if code else {})})

    def _decide(self, gid: str, rnd: Round, status: str, note: str, error: str | None) -> None:
        """一圈跑完：记运行、算有没有进展、定下一次。goal 可能已在这一圈里被暂停 / 停止 / 删除，按现在库里的为准。"""
        t = now()
        # 这一圈花的 token：usage 表里记着这一圈 run_id 的（系统预设目标的工作段、管线都是直接调 llm.chat，只有 run_id 没有会话），
        # 加上这一圈模型回合的会话用量；一行同时命中两样只算一次
        args: tuple = (rnd.run_id, rnd.session_id) if rnd.session_id else (rnd.run_id,)
        tokens = rnd.tokens + int(self.db.one("SELECT COALESCE(SUM(prompt_tokens+completion_tokens),0) AS n FROM usage WHERE run_id=?" + (" OR session_id=?" if rnd.session_id else ""),
                                              args)["n"] or 0)
        g = self.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))
        with self.db.write() as c:
            word, code = vocab.convert("goal_loop_runs", status)  # 这一圈的内部结局词（partial / quiet / timeout）落库成统一词 + 原因码
            if not code and word in (vocab.R.FAILED, vocab.R.CANCELLED):
                code = error or ("error" if word == vocab.R.FAILED else "cancelled")
            c.execute("UPDATE goal_loop_runs SET status=?, reason_code=?, note=?, error=?, tokens=tokens+?, finished_at=? WHERE run_id=?",
                      (word, code or None, goal_text(note or "", i18n.effective(self.app))[:2000], error, tokens, t, rnd.run_id))
        if not g:
            return
        self._prune(gid)
        cfg, st = self.cfg(g), self.state(gid)
        lang = i18n.effective(self.app)
        f: dict[str, Any] = {}
        if status in ("succeeded", "partial", "quiet"):
            st["round"] = int(st.get("round") or 0) + 1
            f["loop_state"] = dumps(st)
        told, full = [], None  # 每圈至多一条
        for x in rnd.told[:1]:
            short, full = self._brief(x)
            told.append(short)
        fp = fingerprint(st)
        stuck = status in ("succeeded", "partial") and g.get("loop") == "active" and not rnd.finish_reason and (rnd.blocked or fp == g.get("loop_fp"))
        if not stuck:
            for text in told:
                self._deliver(g, text, t, run_id=rnd.run_id, full=full)
        if g.get("loop") != "active":  # 这一圈里被暂停 / 停止了
            if f:
                self._set(gid, emit=False, **f)
            return
        if error == PAUSED or (rnd.gave_way and status in ("partial", "quiet") and not rnd.finish_reason):
            # 后台总暂停停下的、给更靠前的事让了位子的：下次时间排到现在（暂停期间、有更靠前的事时 tick 不开），之后的下一拍接着做；不算没进展
            f.update(loop_next_at=t, loop_wake_why="unpause" if error == PAUSED else "continue")
            self._set(gid, emit=False, **f)
            return
        if rnd.finish_reason:
            ls = last_step.fields(rnd.finish_reason, rnd.last_step) if cfg.get("origin") else {}
            if ls.get("step"):  # 接过来的目标做到只差最后一步：停在「等你定」，出「替我做最后一步 / 不要」
                last_step.hand_over(self.app, g, ls, f, t)
                return
            if (g.get("source") or "user_goal") != SYSTEM:  # 用户自己的目标进「待确认」；接来的目标照旧记「说做完了」
                self.await_confirm(g, "done", t, self._brief(rnd.finish_reason)[0], patch=f, run_id=rnd.run_id, detail=rnd.finish_reason)
                return
            f.update(loop="finished", loop_reason="done", loop_next_at=None, loop_wake_at=None)
            self._set(gid, emit=False, **f)
            return
        nxt: float | None
        if status == "failed":
            fails = int(g.get("loop_fails") or 0) + 1
            f["loop_fails"] = fails
            if fails >= int(lpol("fail_stop", 3)):
                resumes = int(st.get("auto_resumes") or 0)
                system = (g.get("source") or "user_goal") == SYSTEM
                if system or resumes < int(lpol("fail_auto_resumes", 1)):
                    # 连续出错先歇一歇、到点自动恢复（N-D32-02）：多半是模型服务一时不可用；系统预设目标一直这样退避重试，不往聊天里发（N-D10-07）
                    wait = min(float(lpol("fail_resume_s", 1800)) * (2 ** min(max(0, resumes), 30)), float(lpol("fail_resume_max_s", 21600)))
                    st["auto_resumes"] = resumes + 1
                    f.update(loop_fails=0, loop_state=dumps(st), loop_next_at=t + wait, loop_wake_why="retry")
                    self._set(gid, emit=False, **f)
                    return
                f.update(loop="failing", loop_reason=(error or "")[:300], loop_next_at=None)  # 用户目标自动恢复后还出错：标「卡住」，只告诉一次
                self._set(gid, emit=False, **f)
                self._deliver(g, i18n.t("loop.msg.failing", lang, title=g["title"], n=fails), t, force=True, end="failed", state="failing")
                return
            f.update(loop_next_at=t + min(float(lpol("fail_base_delay_s", 60)) * (2 ** min(max(0, fails - 1), 30)), float(lpol("fail_resume_max_s", 21600))), loop_wake_why="retry")
            self._set(gid, emit=False, **f)
            return
        if status == "cancelled":  # 进程退出打断：留给 recover()；这里先排一个很近的时间，没走到 recover（同进程取消）也能接着做
            f.update(loop_next_at=t + float(lpol("resume_delay_s", 30)), loop_wake_why="resume")
            self._set(gid, emit=False, **f)
            return
        f["loop_fails"] = 0
        if st.pop("auto_resumes", None) is not None:  # 跑通了一圈：自动恢复的次数重新算
            f["loop_state"] = dumps(st)
        if stuck and told and rnd.blocked:  # 卡住了、要告诉他：再试也是一样，停下等他，这就是唯一的一条
            f.update(loop_fp=fp, loop_stall=int(g.get("loop_stall") or 0) + 1, loop="stalled", loop_reason="no_progress", loop_next_at=None)
            self._set(gid, emit=False, **f)
            self._deliver(g, told[0], t, run_id=rnd.run_id, force=True, end="failed", full=full, state="waiting")
            return
        if stuck and told and st.get("told_fp") != fp:  # 没进展：同一个情况只说一次
            self._deliver(g, told[0], t, run_id=rnd.run_id, full=full)
            st["told_fp"] = fp
            f["loop_state"] = dumps(st)
        if status == "quiet" or rnd.phone_wait:  # 查过了、没有新东西 / 派给手机在等结果：正常的等待，不算没进展也不清零
            stall = int(g.get("loop_stall") or 0)
        else:
            stall = int(g.get("loop_stall") or 0) + 1 if (fp == g.get("loop_fp") or rnd.blocked) else 0
        f.update(loop_fp=fp, loop_stall=stall)
        if stall >= int(lpol("stall_stop", 20)):  # 防打转的保险：平时停不停由每一圈自己定
            f.update(loop="stalled", loop_reason="no_progress", loop_next_at=None)
            self._set(gid, emit=False, **f)
            details = self._stop_details(st, lang, stalled=True)
            self._deliver(g, goal_text(i18n.t("loop.msg.stalled", lang, title=g["title"], details=details), lang),
                          t, force=True, end="failed", state="stuck")
            return
        quiet_n = int(st.get("quiet_n") or 0)  # 连着几圈「查过了没有新东西」：自己没定下次时间的，间隔越来越长，别每半小时空醒一次
        quiet_now = quiet_n + 1 if status == "quiet" else 0
        if quiet_now != quiet_n:
            st["quiet_n"] = quiet_now
            f["loop_state"] = dumps(st)
        kind, at = rnd.wake_req or (None, None)
        lo = float(lpol("wake_min_s", 60))  # 只留下限（防一圈接一圈空转）；多久以后再看由它按这件事多久会变来定，不设上限
        if rnd.phone_wait and kind in (None, "now"):
            # 等手机的结果：回来时 phone_back 提前起下一圈；这里只排一个兜底时间（结果一直没回来也会再看一眼）
            nxt, why = t + float(lpol("phone_wait_s", 7200)), None
            every = self.app.tasks.compute_next(cfg["every"], t) if cfg.get("every") else None
            nxt = min(nxt, every) if every else nxt
            f.update(loop_next_at=nxt, loop_wake_why=why)
            self._set(gid, emit=False, **f)
            return
        if kind is None and status == "partial":
            kind = "now"  # 步数 / 时间用完：状态存好了，接着做
        if kind == "now":
            nxt, why = t + float(lpol("continue_gap_s", 5)), "continue"
        elif kind == "new" and (self.sources(g) or cfg.get("on_event")):
            nxt, why = None, None
            if cfg.get("every"):  # 有固定节奏的照常到点看一眼，新东西来了提前醒
                nxt = self.app.tasks.compute_next(cfg["every"], t)
        elif kind == "at":
            nxt, why = max(at or t, t + lo), None
            if cfg.get("every"):  # 用户定的节奏是最晚多久看一次：可以提前，不往后推
                nxt = min(nxt, self.app.tasks.compute_next(cfg["every"], t))
        else:  # 没说：按固定节奏，没有节奏就默认间隔（连着 quiet 的每多一圈翻一倍，到 quiet_max_s 为止）
            base = float(lpol("wake_default_s", 1800))
            gap = min(base * 2 ** min(max(quiet_now - 1, 0), 30), max(base, float(lpol("quiet_max_s", 21600))))
            nxt = self.app.tasks.compute_next(cfg["every"], t) if cfg.get("every") else t + gap
            why = None
        f.update(loop_next_at=nxt, loop_wake_why=why)
        self._set(gid, emit=False, **f)
        if nxt is not None and nxt <= t + 10:
            self.kick()

    def _prune(self, gid: str) -> None:
        """运行记录和每圈的内部会话只留最近的（loop.runs_keep / loop.sessions_keep）。"""
        keep_r, keep_s = int(lpol("runs_keep", 300)), int(lpol("sessions_keep", 20))
        old = self.db.all("SELECT run_id FROM goal_loop_runs WHERE goal_id=? ORDER BY started_at DESC LIMIT -1 OFFSET ?", (gid, keep_r))
        if old:
            with self.db.write() as c:
                c.executemany("DELETE FROM goal_loop_runs WHERE run_id=?", [(r["run_id"],) for r in old])
        for r in self.db.all("SELECT session_id FROM sessions WHERE kind='task' AND parent_id=? ORDER BY created_at DESC LIMIT -1 OFFSET ?", (gid, keep_s)):
            self.app.session_store.delete_session(r["session_id"])

    # ---------- 出声 ----------
    def _target(self, g: dict) -> str:
        """消息发到哪：开 loop 时所在的对话还在就发回那里，否则主聊天（同定时任务的 delivery_session）。"""
        return self.app.tasks.delivery_session({"session_id": self.cfg(g).get("session_id")})

    def _deliver(self, g: dict, text: str, at: float, run_id: str | None = None, force: bool = False, end: str | None = None,
                 full: str | None = None, state: str = "progress") -> bool:
        """发一条给用户。没有两条之间的最小间隔：要不要再说一条由这一圈自己定（每圈的输入里有上一条是什么时候、说了什么，见 _told_line）。
        程序只管三件：和这个目标上一条一字不差的不再发；非收尾的进展受软预算 / 安静时段管（restraint，超出先存着、放开时合成一条发，用户 Q12）；要他回应的挂满了也先存着。
        force（结束、卡住、出错、到期由系统说的那一条）现在和别的一样处理，参数留着只为调用处读得出是哪一种。
        full：这段话收短过时的原文（_brief），确实要发才记进这个目标的进展。
        state：这一条是哪一种（progress 进展 / waiting 停下等他定 / done 做完了 / stuck 卡住了 / failing 一直出错 / deadline 到期），
        记进消息 meta.tell_state，聊天里那条消息顶上的标签按它写状态（msg_label.py）。"""
        from ..initiative import proactive_settings as ps
        from ..initiative import restraint

        gid = g["goal_id"]
        if (g.get("source") or "user_goal") == SYSTEM:
            return False  # 系统预设目标不往对话里发：状态在目标页看；有值得说的发现走主动消息那条线
        text = text.strip()
        last = json.loads(self.db.kv_get(f"{TOLD_KV}:{gid}") or "{}")
        held = json.loads(self.db.kv_get(HELD_KV) or "[]")
        if not text or text == last.get("text") or any(m["goal_id"] == gid and m["text"] == text for m in held):
            return False
        if full:  # 这段话收短过（_brief）：原文留在目标的进展里
            self.app.goals.add_update(gid, i18n.t("goal.update_told_full", i18n.effective(self.app)), full[:4000])
        # 接过来的目标停下来问他的那一条：要他回应的已经挂满（last_step.room）就先存着，他理了其中一条再发（_flush_tells）
        ask = state in last_step.ASKS and bool(self.cfg(g).get("origin"))
        if ask and last_step.hold_ask(self.app, g, text, at, state):
            return True  # 归在某个项目下面：不单发，等这个项目一起说（last_step.project_say）
        m = {"goal_id": gid, "text": text, "run_id": run_id, "state": state, **({"end": end} if end else {}), **({"ask": True} if ask else {})}
        # 类别闸 + 软预算（restraint.py，一条准入两个维度）：设置里关掉「目标进展」就不再发，连收尾也不发（关掉就是不想收到）；
        # 类别开着时，收尾 / 出事（done / stuck / failing / deadline）不受预算与安静时段约束；别的进展超出滚动预算或在安静时段先存着，
        # 预算腾出来 / 时段结束后 _flush_tells 把同一个对话里存着的合成一条发（不丢）；要他回应的挂满了也一样先存着
        over = restraint.hold(self.app, urgent=state in restraint.PASS_STATES, gate=ps.outlet_category("goal_loop"))
        if over and over[0] == restraint.CATEGORY_HELD:
            return False  # 设置里关掉「目标进展」：不发，也不存着（存着等设置变好 = 以后一次性倒出来，更打扰）
        if (ask and last_step.room(self.app) <= 0) or over:
            held.append({**m, "due": at})
            self.db.kv_set(HELD_KV, dumps(held[-50:]))
            return True
        self._post(self._target(g), [m], at)
        return True

    def _told_line(self, gid: str, fmt) -> str:
        """这个目标上一条给他的消息：什么时候、说了什么（存着还没发出去的也算）。给这一圈当输入，要不要再说一条由它定。"""
        held = [m for m in json.loads(self.db.kv_get(HELD_KV) or "[]") if m.get("goal_id") == gid]
        if held:
            return f"{fmt(float(held[-1].get('due') or now()))}（先存着，还没发出去）：{held[-1]['text'][:TOLD_SHOW]}"
        last = json.loads(self.db.kv_get(f"{TOLD_KV}:{gid}") or "{}")
        return f"{fmt(float(last['at']))}：{(last.get('text') or '')[:TOLD_SHOW]}" if last.get("at") else "（还没发过）"

    def _post(self, sid: str, items: list[dict], at: float) -> None:
        """同一个对话里的几条合成一条发；每个目标记下最后说的那句（下一条去重、下一圈的输入）。"""
        from ..initiative import proactive_settings as ps
        from ..initiative import push, restraint

        text = "\n\n".join(m["text"] for m in items)
        gids = list(dict.fromkeys(m["goal_id"] for m in items))
        made = self._made_since(gids)
        ends = {f"loop:{m['goal_id']}": m["end"] for m in items if m.get("end")}
        states = {m.get("state") for m in items} - {None}  # 合成一条发的几句不是同一种就不标状态
        ref = push.take_tell(self.app, list(ends))  # 他说过「做完告诉我」的 loop 做完 / 做不下去了：推一次
        # 要不要发已由调用方同步判过（hold，和这里之间没有 await）；这里只把这一条记进同一份预算：先占位、发完写上消息 id，发不出去就还回去
        priority = "high" if all((m.get("state") or "progress") in restraint.PASS_STATES for m in items) else None
        slot, _ = restraint.reserve(self.app, f"loop:{gids[0]}", run_id=None, urgent=True, priority=priority, category="D",
                                    gate=ps.outlet_category("goal_loop"))
        try:
            mid = self.app.session_store.post_agent_message(sid, text, meta={"goal_id": items[0]["goal_id"], "goal_ids": gids,
                                                                     "loop_run_id": items[-1].get("run_id"), "source": "goal_loop",
                                                                     **({"tell_state": states.pop()} if len(states) == 1 else {}),
                                                                     **push.tell_kw(ref, ends.get(ref or "") == "failed", text)})
        except BaseException:
            restraint.release(self.app, slot)
            raise
        restraint.settle(self.app, slot, "delivered", mid, priority=priority, key=f"loop:{gids[0]}:{mid}")
        if made and mid:
            self._attach_files(sid, mid, made)
        for m in items:  # ask：要他回应的那一条是哪条消息（last_step.asks_open 按它看他理了没有）
            mark_told(self.db, m["goal_id"], {"at": at, "text": m["text"], **({"ask": mid} if m.get("ask") and mid else {})})

    def _made_since(self, gids: list[str]) -> list[dict]:
        """上一句进展之后这几个目标新做出或改过的文件（登记时记了 goal_id 的；改过看 meta.edited_at），每个目标最多 FILE_CARDS 张，旧的在前。"""
        out = []
        for gid in gids:
            since = float(jsonx.loads_obj(self.db.kv_get(f"{TOLD_KV}:{gid}"), {}).get("at") or 0)
            rows = self.db.all("SELECT *, MAX(created_at, " + jsonx.sql_meta_num('meta', '$.edited_at') + ") AS touched FROM artifacts "
                               f"WHERE deleted=0 AND {jsonx.sql_meta('meta', '$.goal_id')}=? AND touched>? ORDER BY touched DESC LIMIT ?",
                               (gid, since, FILE_CARDS))
            out += reversed(self.app.artifacts.unique(rows))
        return out

    def _attach_files(self, sid: str, mid: str, rows: list[dict]) -> None:
        """进展消息带上这一段做出的文件卡（T-146）：由代码挂，不靠模型抄 token。卡挂不上不影响消息本身。"""
        pids = []
        for a in rows:
            try:
                pids.append(self.app.presentations.create("file", self.app.artifacts.card(a), sid)["presentation_id"])
            except (OSError, ValueError, KeyError) as e:
                log.warning("目标进展文件卡生成失败 %s: %s", a.get("artifact_id"), e)
        if pids:
            self.app.presentations.attach_ids(pids, sid, mid)

    def _flush_tells(self, at: float) -> None:
        from ..initiative import proactive_settings as ps
        from ..initiative import restraint

        raw = self.db.kv_get(HELD_KV)
        if not raw:
            return
        held = json.loads(raw)  # 安静时段照发（旧版在安静时段存下的也在这里发出去），通知由 push 按安静时段压
        if restraint.category_gate(self.app, ps.outlet_category("goal_loop")):
            # 设置里关掉「目标进展」：已经存着的这些也不再发（关掉就是不想收到），别留着以后倒出来
            self.db.kv_set(HELD_KV, dumps([m for m in held if float(m.get("due") or 0) > at]))
            return
        due = [m for m in held if float(m.get("due") or 0) <= at]
        if not due:
            return
        by: dict[str, list[dict]] = {}
        free = None
        blocked = restraint.hold(self.app, gate=ps.outlet_category("goal_loop"))  # 类别关着 / 预算 / 安静时段仍挡着：非收尾的留着
        for m in due:
            if blocked and (m.get("state") or "progress") not in restraint.PASS_STATES:
                held = [*held, m]
                continue
            g = self.db.one("SELECT * FROM goals WHERE goal_id=?", (m["goal_id"],))
            if g and m.get("ask"):  # 要他回应的那一条：存着的这段时间他续上了 / 不要了就不发了；挂着的还满着就接着存
                if g["status"] != "active" or g.get("loop") not in last_step.ASK_LOOPS:
                    continue
                free = last_step.room(self.app) if free is None else free
                if free <= 0:
                    held = [*held, m]  # 留到下一拍（下面按「不在 due 里」留，这一条单独放回去）
                    continue
                free -= 1
            if g:
                by.setdefault(self._target(g), []).append(m)
        rest = [m for m in held if m not in due] + held[len(json.loads(raw)):]
        self.db.kv_set(HELD_KV, dumps(rest) if rest else None)
        failed: list[dict] = []
        for sid, items in by.items():
            try:
                self._post(sid, items, at)
            except Exception:  # 一个对话发不出去：别的对话照发，这几条放回去下一拍再发（以前上面已经从存着的里删掉，一抛错整批静默丢了，还带着这一拍的 tick 一起挂掉）
                log.exception("存着的进展消息发不出去，留到下一拍：%s", sid)
                failed += items
        if failed:
            again = json.loads(self.db.kv_get(HELD_KV) or "[]")  # 重新读：发消息时别处可能又存了新的
            self.db.kv_set(HELD_KV, dumps([*again, *failed]))

    # ---------- 重启 ----------
    def recover(self) -> int:
        """启动时：上次进程留下的 running 圈记被打断，这个 loop 过 loop.resume_delay_s 接着做（状态在库里，从上一次存的地方继续）。
        连续被打断 loop.resume_max 次就不再马上续（可能是这一圈把进程拖垮了），按平常的间隔再来。返回续上了几个。"""
        rows = self.db.all("SELECT run_id, goal_id FROM goal_loop_runs WHERE status='running'")
        t, n = now(), 0
        for r in rows:
            with self.db.write() as c:
                c.execute("UPDATE goal_loop_runs SET status='cancelled', error='interrupted', reason_code='interrupted', finished_at=? WHERE run_id=?", (t, r["run_id"]))
        for gid in {r["goal_id"] for r in rows}:
            g = self.db.one("SELECT * FROM goals WHERE goal_id=? AND loop='active'", (gid,))
            if not g:
                continue
            last = self.db.all("SELECT status FROM goal_loop_runs WHERE goal_id=? ORDER BY started_at DESC LIMIT ?", (gid, int(lpol("resume_max", 3))))
            again = len(last) >= int(lpol("resume_max", 3)) and all(x["status"] == "cancelled" for x in last)
            delay = float(lpol("wake_default_s", 1800)) if again else float(lpol("resume_delay_s", 30))
            self._set(gid, emit=False, loop_next_at=t + delay, loop_wake_why="resume")
            n += 1
        # 认领了（loop_next_at 已清空）但还没来得及插运行记录就退出的：没有下次时间、也不是在等新东西 → 补一个
        for g in self.db.all("SELECT * FROM goals WHERE loop='active' AND status='active' AND loop_next_at IS NULL AND loop_wake_at IS NULL"):
            if self.live(g) and not (self.sources(g) or self.cfg(g).get("on_event")):
                self._set(g["goal_id"], emit=False, loop_next_at=t + float(lpol("resume_delay_s", 30)), loop_wake_why="resume")
                n += 1
        # 旧版连续出错停成 failing 的系统预设目标：现在它们一直退避重试，启动时接着做（N-D32-02）
        for g in self.db.all("SELECT goal_id FROM goals WHERE loop='failing' AND status='active' AND source=?", (SYSTEM,)):
            self._set(g["goal_id"], emit=False, loop="active", loop_reason=None, loop_fails=0, loop_next_at=t + float(lpol("resume_delay_s", 30)),
                      loop_wake_why="retry")
            n += 1
        if n:
            log.info("重启后接着跑 %d 个 loop", n)
        return n

    def request_stop(self) -> list[asyncio.Task]:
        """Core 退出：请在跑的圈收工，返回还没结束的圈（调度器和定时任务一起等、到点一起取消，Scheduler.run_forever）。"""
        for rnd in self.rounds.values():
            rnd.stop.set()
        return [t for t in self.running if not t.done()]

    async def shutdown(self, grace: float = closing.GRACE_S) -> None:
        """Core 退出：请在跑的圈收工，等一小会儿，没停的取消（记被打断，下次启动接着做）。"""
        live = self.request_stop()
        if live:
            await asyncio.wait(live, timeout=grace)
            for tk in live:
                if not tk.done():
                    tk.cancel()
            await asyncio.wait(live, timeout=grace)


def until_ts(spec: Any, tz) -> float | None:
    """截止时间：ISO 时间或日期（只写日期算当天 23:59）；空 = 没有。"""
    s = str(spec or "").strip()
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s)
    except ValueError as e:
        raise ValueError("until 写 ISO 日期或时间，如 2026-11-20 或 2026-11-20T18:00") from e
    if len(s) <= 10:
        d = d + timedelta(hours=23, minutes=59)
    return (d if d.tzinfo else d.replace(tzinfo=tz)).timestamp()


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（forget_run，loop.* 键值的属主）：这几处存着对他说过的话，写到被忘掉的事的要清：
    loop.last_told:<目标>：{at, text, …}——只清 text、行留着（「同一句不重复发」和「上次什么时候说的」靠 at 和有没有这一行）；
    loop.held：先存着、还没发出去的消息——命中的整条删（没发出去就不发了）；
    loop.handoff_projects：{项目: {at, text, mid}}——命中的整项删（下次就这个项目重新说）。返回的层：goals。"""
    if not scope.matching:
        return {}
    d = scope.conn(app, cx)
    n = 0
    for key, raw in d.kv_rows(TOLD_KV + ":"):
        try:
            rec = json.loads(raw or "{}")
        except ValueError:
            rec = None
        if rec is None or (isinstance(rec, dict) and scope.hit(str(rec.get("text") or ""))):
            if isinstance(rec, dict):
                rec["text"] = ""
                d.kv_set(f"{TOLD_KV}:{key[len(TOLD_KV) + 1:]}", dumps(rec))
            else:
                d.kv_set(f"{TOLD_KV}:{key[len(TOLD_KV) + 1:]}", dumps({"at": 0, "text": ""}))
            n += 1
    raw = d.kv_get(HELD_KV)
    if raw:
        try:
            held = json.loads(raw)
            keep = [m for m in held if not scope.hit(str(m.get("text") or ""))]
        except (ValueError, AttributeError, TypeError):
            held, keep = [None], []  # 读不出来的当作整条作废
        if len(keep) != len(held):
            d.kv_set(HELD_KV, dumps(keep) if keep else None)
            n += len(held) - len(keep)
    raw = d.kv_get(HANDOFF_PROJECTS_KV)
    if raw:
        try:
            sent = json.loads(raw)
            keep = {k: x for k, x in sent.items() if not scope.hit(str(x.get("text") or ""))}
        except (ValueError, AttributeError, TypeError):
            sent, keep = {None: None}, {}
        if len(keep) != len(sent):
            d.kv_set(HANDOFF_PROJECTS_KV, dumps(keep) if keep else None)
            n += len(sent) - len(keep)
    return {"goals": n} if n else {}
