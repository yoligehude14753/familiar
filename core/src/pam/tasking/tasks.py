# 定时任务与调度器：tasks 表（schedule_key 7 种 + heartbeat）、task_runs（trigger scheduled/retry/manual/dependency_probe）。
# 任务运行 = 一轮 agent loop；结果原样作为一条 agent 消息发回创建它的会话（tasks.session_id；没记 / 已归档 / 已删除则发主聊天，delivery_session；worker 输入里不给任务名 / id，F02），worker 调 nothing_to_do 时不发、运行记 nothing_to_do（手动立即运行不给这个工具，每次都发）；
# 没写出交付物（空正文，或步数用完停在半路）记 failed 走重试，不把中间话发给用户；
# 写 task_runs、推 tasks.updated。重试次数与间隔读 policies/goals.toml [tasks]。
# 内置后台作业（逆向 E0/H5/H6 节奏）：Feed edition（早午晚）、Ideas（每天）、记忆整理（每小时，有新信号时）、主动推送（每小时）、Heartbeat（30 分钟）、
# 人物关系页（每小时）、夜间复盘（每晚）、夜间学习（每天夜间）、Skill 审计（每天）。
# agent 任务的会话 kind=task → 块集 scheduler_worker（脱机 worker，结果发回创建任务的会话，兜底主聊天）。
# 用法：app.tasks.create(...); await app.tasks.run(app.tasks.claim_run(job_id, "manual")); await Scheduler(app, app.db, app.cfg).run_forever()
from __future__ import annotations
from ..jobs import gate_of, pipeline, run_center, run_ledger, bg, vocab

import asyncio
import contextlib
import json
import logging
import re
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any, Callable

from ..base import clock, design, handoff, locale as i18n, schedule as sch
from ..base.outcome import best_effort
from ..store import ledger
from .. import prompts
from ..conf import switches
from ..model import model_gate
from ..initiative import proactive_ledger
from ..phone import phone_tasks, phone_use
from ..runtime import shutdown
from .background import OWNER_KEY, PAUSED, Halted
from .temporal import evaluate_ephemeral_task_expiry, infer_ephemeral_task_until
from ..conf.config_check import policy_schedule
from ..store.db import dumps, new_id, now, write_off_loop
from ..store.events import TASKS_UPDATED
from ..jobs.origins import DELEGATED
from ..jobs.registry import offload_saves

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..conf.config import Config
    from ..store.events import EventBus

log = logging.getLogger("pam.tasks")


def _sched_now() -> float:
    """调度判断的「现在」：冻结时钟生效时用冻结那一刻（模型看到的今天），否则真实钟。

    口径只有一份，在 `pam.base.clock.scheduler_now`（`tasking/loops.py` 也调它）。这里把本模块的 `now`
    传作回退，保留测试里 `monkeypatch.setattr(tasks, "now", ...)` 这个老口子：只用于**调度决策**——下次触发、
    到点、一次性是否过期、错过点：用户说「明天 9:45」是相对模型看到的今天说的，跟算它、判它必须同一把尺。
    入库 / 审计时间戳（created_at、updated_at、started_at、ready_at）仍用 `now()`，不许拿这个写库。
    """
    return clock.scheduler_now(fallback=now)
KINDS = ("agent", "feed", "ideas", "memory", "proactive", "heartbeat", "relationships", "alignment", "studying", "skill_audit", "diary", "quiet_moment", "memory_portrait", "goals_bookkeeping", "trash_purge", "ingest", "self_update")
MAX_RETRIES = 2  # 默认值；现取 goals.toml tasks.max_retries
USER_FACING_KINDS = ("agent", "heartbeat")  # 用户看得见、管得着的作业类型；新增 kind 默认算内部，要让用户可见必须写进这里（test_task_kinds_partition）
INTERNAL_KINDS = tuple(k for k in KINDS if k not in USER_FACING_KINDS)  # 后台管线作业：不进目标页（tasks-tracking A3）
VISIBLE_HEARTBEAT = "heartbeat-check"  # 用户可见的那一个 heartbeat（留意清单）；其余内置作业只给 CLI / 诊断
DONE = -1  # tasks.enabled：跑完的一次性任务（A5），不进列表、不再触发；0 = 用户暂停，1 = 启用
PROBE = "dependency_probe"  # task_runs.trigger：自动暂停后的探测运行，成功就恢复任务（G2）
QUIET = "nothing_to_do"  # 无事可报的运行：task_runs.status = succeeded、reason_code = nothing_to_do（不算失败、不重试），result 只存 worker 给自己的 reason，客户端不显示
AUTOMATION_MIGRATION_KEY = "tasks.automation_migration.v1"  # 一次性自动化老数据规整的完成标记（属主前缀 tasks.，见 store/tables.py）
STOP_GRACE_S = shutdown.GRACE_S  # Core 关停时在跑的定时任务和 loop 圈：一起等这么久让快收尾的收完
STOP_CANCEL_S = shutdown.CANCEL_S  # 然后取消，再等这么久让它们记完运行结果
_PAUSE_CANCEL = object()  # 只认 Scheduler.halt 发给本协程的取消，不能靠同 job_id 的暂停标记吞掉用户停止或关停。


REMIND = ("plain", "check")  # tasks.remind：纯提醒（原样发、不过模型）/ 先查再提醒；都推站外（push asked），DEC-32
_REMINDER_WORDS = re.compile(r"提醒|叫我|喊我|remind", re.I)
# Familiar 自己建的定时任务只「到点去看一件事有没有变化」（主动性设计 §4）：这句加在任务说明最前面，该不该建、怎么写由建它的那一步判断
CHECK_ONLY = "这是 Familiar 自己建的跟进：只去看「{key}」现在有没有变化，没有他需要知道的就调用 nothing_to_do，不发消息。不写提醒、问候、汇总。\n\n"


def norm_object(s: str | None) -> str:
    """跟踪对象的比较键：小写，去掉空白和标点（「拼多多 猫抓板」=「拼多多·猫抓板」）。"""
    return re.sub(r"[\W_]+", "", str(s or "")).lower()[:120]


def is_reminder(task: dict) -> bool:
    """任务标题或指令里有提醒的说法：只用来给提醒那一轮排交办档，推送按 remind 字段判断。"""
    return bool(_REMINDER_WORDS.search(f"{task.get('title') or ''} {task.get('prompt') or ''}"))


def norm_remind(v) -> str | None:
    return v if v in REMIND else None


async def _within_run(coro, timeout: float):
    """一次任务的执行预算：排队、等审批由这次运行自己的钟扣掉。"""
    from ..jobs.run_clock import Overdue, run_child

    try:
        # 立即开跑：和原来 wait_for 一样在当前这一拍进入本次运行，不多让一拍给别的会话抢先
        return await run_child(lambda: asyncio.Task(coro, loop=asyncio.get_running_loop(), eager_start=True), timeout)
    except Overdue as e:
        raise TimeoutError(e.message()) from e


class Quiet(str):
    """_execute 的返回值：这次无事可报，内容是 worker 写给自己的 reason（只进 task_runs.result，给 cron.runs 看）。"""


class _TurnInterrupted(Exception):
    """定时任务关联的 agent 回合因 Core 关停被打断（turn.status == interrupted）：按关停中断收尾并留重启接续，不记失败。"""


class PhoneWait(str):
    """_execute 的返回值：这次运行派了手机任务，这一轮先结束（R3-01 / T-034）。不发结果、不收尾，运行记录保持 running、让出并发位；
    手机结果回来由 phone_back 在同一个运行会话里接着做，做完才发结果。"""


PHONE_ROUNDS = 12  # 一次运行最多接着做几轮手机结果，防止一直派一直等


_WEEK = {"mon": "一", "tue": "二", "wed": "三", "thu": "四", "fri": "五", "sat": "六", "sun": "日"}
_UNIT = {"s": "秒", "m": "分钟", "h": "小时", "d": "天"}


def cadence(schedule_key: str) -> str:
    """排程写成一句平常话（「每天 09:00」「每 4 小时」「只做这一次」），给 worker 交代来路用；认不出的返回空，不把 schedule_key 原样给出去。"""
    try:
        kind, spec = sch.parse(schedule_key)
        if kind == "runonce":
            return "只做这一次"
        if kind == "interval":
            n, unit = sch.interval_parts(spec)
            return f"每 {n} {_UNIT[unit]}"
        if kind == "hourly":
            return "每小时"
        if kind == "daily":
            return f"每天 {spec}"
        days, _, hm = spec.rpartition("-")
        if kind == "weekly":
            return "每周" + "、".join(_WEEK[d.strip().lower()[:3]] for d in days.split(",")) + f" {hm}"
        if kind == "monthly":
            return f"每月 {'、'.join(d.strip() for d in days.split(','))} 号 {hm}"
        if kind == "yearly":
            m, _, d = days.partition(":")
            return f"每年 {int(m)} 月 {int(d)} 日 {hm}"
    except (sch.ScheduleError, KeyError, ValueError):
        pass
    return ""


SCHEDULED_RESOURCE, SCHEDULED_BG_RESOURCE = "scheduled", "scheduled_bg"  # 定时运行的两组执行资源（jobs/resources.py，容量见 jobs/policy.py RUNS_CAPACITY_KEYS）


class Tasks:
    def __init__(self, app: "App", db: "DB", cfg: "Config", bus: "EventBus"):
        self.app = app
        self.db, self.cfg, self.bus = db, cfg, bus
        self.stopping = False  # 调度器在关停：这时被取消的运行按原定时间留着，下次启动补跑
        self.live: dict[str, asyncio.Task] = {}  # job_id -> 正在跑这次运行的协程（关模块时取消，modules/halt.py）
        self._halted: dict[str, str] = {}  # job_id -> 被关模块停下的原因：运行记录的 error 写它
        self._changed = asyncio.Event()
        self._ready: dict[str, str] = {}  # run_id -> 它排的执行资源（scheduled / scheduled_bg）
        self._starting: set[str] = set()
        self._quota_subscribed = False
        self._approval_running: set[str] = set()
        self.phone_waits: dict[str, dict] = {}  # 运行会话 → 这次运行（跑着时就登记，回合结束时到的手机结果不会被当成没人收）
        self.run_tasks: dict[str, asyncio.Task] = {}  # 正在跑的运行 run_id → 跑它的 asyncio 任务（「停止这一次」取消它，T-021）
        self.user_stopped: set[str] = set()  # 被「停止这一次」停下的 run_id：记 cancelled / stopped，不重试
        self._gate_users: dict[str, set[str]] = {}  # 准入票 key（sched:<job_id>）→ 已经获准、还没退出这次运行的 run_id：票只在这个集合空了才还

        self._loop: asyncio.AbstractEventLoop | None = None
        self._migrate_continuations()
        self._migrate_automation_v1()

    @property
    def quota(self) -> Any:
        """执行资源配额（app.job_manager.resources）：定时运行的执行位只从这里拿；名额一有变动就叫醒排着的候选运行（包括从等审批返回的）。"""
        quota = self.app.job_manager.resources
        if not self._quota_subscribed:
            self._quota_subscribed = True
            quota.subscribe(self._on_quota_change)
        return quota

    def _on_quota_change(self, resource_id: str) -> None:
        if resource_id not in (SCHEDULED_RESOURCE, SCHEDULED_BG_RESOURCE):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = self._loop
            if loop is None or loop.is_closed():
                return
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._wake_changed)  # 配额可能在工作线程里释放：Event.set 必须回事件循环线程
            return
        self._loop = loop
        self._wake_changed()

    def _bind_loop(self) -> None:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    def _wake_changed(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = self._loop
            if loop is not None and not loop.is_closed():
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._changed.set)
            return
        self._loop = loop
        with contextlib.suppress(RuntimeError):  # 这个调度器所在的事件循环已经关了（同进程先后多个 App）
            self._changed.set()

    def slot_for(self, task: dict, run_id: str) -> "run_center.Slot":
        """这次运行的执行位：Familiar 自己推进的活排 scheduled_bg，其余排 scheduled（哪类共用哪个资源只在这里定）。"""
        resource_id = SCHEDULED_BG_RESOURCE if Scheduler.yields(task) else SCHEDULED_RESOURCE
        self.quota  # 先订阅变动，再进队
        return run_center.Slot(self.app, resource_id, run_id)

    @property
    def tz(self):
        """唯一时区（S-TM-9，safety.user_tz）：所在地（location.py）→ USER.md 的"时区：/Timezone:"行 → [schedule] timezone → 本机时区。"""
        from ..guard.safety import user_tz

        return user_tz(self.app)

    def compute_next(self, schedule_key: str, after: float | None = None, tz=None) -> float | None:
        tz = tz or self.tz
        base = datetime.fromtimestamp(after if after is not None else _sched_now(), tz=tz)
        nxt = sch.next_run(schedule_key, base, tz=tz)
        return nxt.timestamp() if nxt else None

    def retime(self, old_tz, new_tz) -> int:
        """所在地时区变了（location.refresh）：按钟点排的任务（每天 / 每周几点、内置夜间作业）按新时区重排下次时间。
        只动「下次时间就是按旧时区算出来的那一次」的：等重试、自动暂停后的试运行、已经过点在排队的原样不动；一次性和每隔 N 不动。"""
        t, n = now(), 0
        ts = _sched_now()
        for r in self.db.all("SELECT job_id, schedule_key, next_run_at FROM tasks WHERE enabled=1 AND next_run_at IS NOT NULL AND next_run_at>?", (ts,)):
            try:
                if sch.parse(r["schedule_key"])[0] not in sch.WALL_KINDS:
                    continue
                was, nxt = self.compute_next(r["schedule_key"], ts, tz=old_tz), self.compute_next(r["schedule_key"], ts, tz=new_tz)
            except ValueError:
                continue
            if was is None or nxt is None or abs(was - r["next_run_at"]) > 60 or abs(nxt - r["next_run_at"]) < 1:
                continue
            with self.db.write() as c:
                c.execute("UPDATE tasks SET next_run_at=?, updated_at=? WHERE job_id=? AND next_run_at=?", (nxt, t, r["job_id"], r["next_run_at"]))
            n += 1
        if n:
            self.bus.emit(TASKS_UPDATED, {"change": "retimed", "count": n})
        return n

    def _zone_name(self) -> str | None:
        """建任务时所在的时区（tasks.timezone）：一次性提醒到点时和现在比，换了地方就在正文写一句「北京时间 9 点」（location.reminder_note）。"""
        z = self.tz
        return getattr(z, "key", None) or None

    def create(self, title: str, prompt: str, schedule_key: str, *, kind: str = "agent", goal_id: str | None = None,
               acceptance_rules: list | None = None, is_heartbeat: bool = False, job_id: str | None = None,
               done_when: str | None = None, until_at: float | None = None, created_by: str | None = None,
               object_key: str | None = None, source: dict | None = None, remind: str | None = None, due_at: float | None = None) -> dict:
        """due_at：一次性任务的到点时间已经过了也照建、马上补跑（答应过的提醒扫描晚了才入账、Core 停着时错过的，DEC-31），正文写明晚了。"""
        sch.validate(schedule_key)
        schedule_key = sch.pin(schedule_key, self.tz)
        if kind not in KINDS:
            raise ValueError(f"kind 必须是 {KINDS}")
        if goal_id and not self.db.one("SELECT 1 AS x FROM goals WHERE goal_id=?", (goal_id,)):
            raise ValueError(f"目标不存在：{goal_id}")
        jid = job_id or new_id("job")
        t = now()
        if until_at is not None and until_at <= _sched_now():
            raise ValueError("截止时间已经过了")
        next_at = self.compute_next(schedule_key) if due_at is None else due_at
        if next_at is None and sch.parse(schedule_key)[0] == "runonce":
            raise ValueError("一次性任务的时间已过期")
        with self.db.write() as c:
            c.execute(
                "INSERT INTO tasks(job_id,title,kind,prompt,schedule_key,timezone,next_run_at,is_heartbeat,goal_id,acceptance_rules,created_at,updated_at,"
                "done_when,until_at,created_by,object_key,source,remind)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (jid, title, kind, prompt, schedule_key, self._zone_name(), next_at, int(is_heartbeat),
                 goal_id, dumps(acceptance_rules or []), t, t, (done_when or "").strip() or None, until_at,
                 created_by or ("system" if is_heartbeat or kind != "agent" else "user"), norm_object(object_key) or None,
                 dumps(source) if source else None, norm_remind(remind) if kind == "agent" else None),
            )
        self.bus.emit(TASKS_UPDATED, {"job_id": jid, "change": "created"})
        return self.get(jid)

    # ---------- 后台自建的「跟一件事」任务（C4） ----------
    def tracking_for(self, object_key: str, title: str = "") -> dict | None:
        """同一个跟踪对象已有的任务：object_key 相同（含 finished_visible_days 内结束的），或在跑 / 暂停的 agent 任务标题里写着这个对象。"""
        key = norm_object(object_key)
        if not key:
            return None
        keep = now() - float(design.policy("goals").get("tasks.finished_visible_days", 7)) * 86400
        r = self.db.one("SELECT * FROM tasks WHERE kind='agent' AND object_key=? AND (enabled>=0 OR COALESCE(finished_at, 0)>=?)"
                        " ORDER BY created_at DESC LIMIT 1", (key, keep))
        if r:
            return r
        if len(key) < 2:
            return None
        for r in self.db.all("SELECT * FROM tasks WHERE kind='agent' AND enabled>=0 ORDER BY created_at DESC"):
            if key in norm_object(r["title"]) or (r["object_key"] and len(r["object_key"]) >= 2 and r["object_key"] in key):
                return r
        return None

    def following(self, limit: int = 20) -> str:
        """Familiar 自己替他跟着的事，一行一件（标题、什么时候开始跟的）：给决定要不要再跟一件的那一步看，由它取舍，代码不设个数上限（F-03）。"""
        rows = self.db.all("SELECT title, created_at FROM tasks WHERE kind='agent' AND created_by='assistant' AND enabled=1 ORDER BY created_at DESC LIMIT ?",
                           (limit,))
        return "\n".join(f"- {r['title']}（{self._ago(r['created_at'])}开始跟）" for r in rows) or "（没有）"

    def _exits(self):
        """主动出口比任务单元晚构造：用到时现取。"""
        return self.app.proactive_exits

    def assistant_active(self) -> int:
        """Familiar 自己建、还在跑的跟进任务和目标的个数（自建目标那边还在用，proactive_exits.self_goal）。"""
        n = self.db.one("SELECT COUNT(*) AS n FROM tasks WHERE kind='agent' AND created_by='assistant' AND enabled=1")["n"]
        return n + self._exits().self_goals_active()

    def track(self, title: str, prompt: str, schedule_key: str, *, done_when: str, object_key: str, until_at: float | None = None,
              goal_id: str | None = None, source: dict | None = None, announce: bool = True) -> dict:
        """后台（主动工作、计划步骤、投递回合）建「跟一件事」的任务：必须写结束条件和跟踪对象；没给截止时间就没有截止（F-05），跟到什么时候由每次运行的 worker 判断；
        同一对象已有任务 → 不新建（后台建的就地更新说明 / 频率 / 条件，用户建的原样不动）。
        结果发主聊天（session_id=main），用户在定时任务页看得到、能停。返回 {job_id, title, created|updated|existing, finished?}。
        主动性设计 §4/§5：只建「到点去看有没有变化、有才说」的任务（prompt 前面加 CHECK_ONLY）；自建的跟进任务和目标合计最多 `tasks.background_active_max`（5）件，现在跟着哪些由
        following() 给到建它的那一步；announce：新建后主聊天说一句、带「撤销」（proactive_work 的跟进由做完卡带撤销，传 False）。"""
        pol = design.policy("goals")
        done_when, key = (done_when or "").strip(), norm_object(object_key)
        if not done_when:
            raise ValueError("后台建的跟进任务要写结束条件 done_when（比如「物流显示已签收」）")
        if not key:
            raise ValueError("要写跟踪对象 object_key（订单、快递、那件事的名字），同一对象不会重复建")
        sch.validate(schedule_key)
        kind, spec = sch.parse(schedule_key)
        min_m = float(pol.get("tasks.background_min_interval_m", 5))
        if kind == "interval" and sch.interval_seconds(spec) < min_m * 60:
            raise ValueError(f"后台建的任务最密 {min_m:g} 分钟一次")
        inferred_until = None
        if until_at is None:
            inferred_until, _ = infer_ephemeral_task_until(title, prompt, done_when, key, schedule_key=schedule_key, created_at=now(), tz=self.tz)
        effective_until = until_at if until_at is not None else inferred_until
        old = self.tracking_for(key, title)
        if old:
            out = {"job_id": old["job_id"], "title": old["title"], "object_key": key}
            if old["enabled"] == DONE:
                return {**out, "existing": True, "finished": True, "finished_reason": old["finished_reason"]}
            if old["created_by"] != "assistant":
                return {**out, "existing": True}
            upd_until = until_at if until_at is not None else (inferred_until if old.get("until_at") is None else None)
            fields = {"title": title, "prompt": prompt, "done_when": done_when, "until_at": upd_until}
            if schedule_key != old["schedule_key"]:
                fields["schedule_key"] = schedule_key
            self.update(old["job_id"], **fields)
            return {**out, "title": title, "updated": True}
        cap = int(pol.get("tasks.background_active_max", 5))  # 用户决定（D-PRO-09）：自建的跟进任务 + 目标合计上限 5；到上限不再新建（已有的照常更新）
        if self.assistant_active() >= cap:
            raise ValueError(f"Familiar 自己替他跟着的事已到 {cap} 件上限，先收掉一件再建")
        task = self.create(title, CHECK_ONLY.format(key=key) + prompt, schedule_key, goal_id=goal_id, done_when=done_when, until_at=effective_until,
                           created_by="assistant", object_key=key, source=source)
        from ..chat.session_store import MAIN

        with self.db.write() as c:
            c.execute("UPDATE tasks SET session_id=? WHERE job_id=?", (MAIN, task["job_id"]))
        if announce:
            self._exits().tracking_notice(task["job_id"], title, key, done_when, seen=str((source or {}).get("seen") or ""))
        return {"job_id": task["job_id"], "title": task["title"], "object_key": key, "created": True}

    def request_finish(self, job_id: str, reason: str) -> None:
        """运行中的 worker 判断结束条件达成（cron.finish）：只记下来，这次结果照常送达后 _finish 才把任务标为结束（不在送达前删，Hermes #111039）。"""
        with self.db.write() as c:
            c.execute("UPDATE tasks SET finish_requested=?, updated_at=? WHERE job_id=?", ((reason or "").strip()[:300] or "condition_met", now(), job_id))

    def finish_done(self, job_id: str, reason: str) -> bool:
        """跟的这件事在别处办成了（task_done，T-210）：Familiar 自己建的跟进结束（condition_met），正在跑的这次跑完再结。他自己建的不动。"""
        r = self.db.one("SELECT enabled FROM tasks WHERE job_id=? AND kind='agent' AND created_by='assistant' AND enabled>=0", (job_id,))
        if not r:
            return False
        if self.running_run(job_id):
            self.request_finish(job_id, reason)
            return True
        t = now()
        with self.db.write() as c:
            c.execute("UPDATE tasks SET enabled=?, next_run_at=NULL, retry_count=0, finish_requested=NULL, finished_reason='condition_met',"
                      " finished_at=?, updated_at=? WHERE job_id=?", (DONE, t, t, job_id))
        self.bus.emit(TASKS_UPDATED, {"job_id": job_id, "change": "finished", "finished_reason": "condition_met"})
        return True

    def expire(self, at: float | None = None, *, _defer: list[Callable] | None = None) -> int:
        """到了截止时间（until_at）还没结束的 agent 任务：标为结束（finished_reason=deadline），不再触发。调度器每轮 tick 调。"""
        t = at or _sched_now()
        rows = self.db.all("SELECT job_id FROM tasks WHERE kind='agent' AND enabled>=0 AND until_at IS NOT NULL AND until_at<=?", (t,))
        expired = 0
        for r in rows:
            if self.running_run(r["job_id"]):
                continue  # 正在跑的这次跑完再结（_finish 会看截止时间）
            with self.db.write() as c:
                # 等写锁期间用户可能延期，调度器也可能已领取。只通知实际结束的任务。
                changed = c.execute(
                    "UPDATE tasks SET enabled=?, next_run_at=NULL, finished_reason='deadline', finished_at=?, finish_requested=NULL, updated_at=?"
                    " WHERE job_id=? AND kind='agent' AND enabled>=0 AND until_at<=?"
                    " AND NOT EXISTS (SELECT 1 FROM task_runs WHERE job_id=tasks.job_id AND status IN ('queued','running'))",
                    (DONE, t, t, r["job_id"], t),
                ).rowcount
            if not changed:
                continue
            expired += 1
            payload = {"job_id": r["job_id"], "change": "finished", "finished_reason": "deadline"}
            if _defer is not None:  # 事务在工作线程里提交：事件回到原循环、提交后再发
                _defer.append(lambda p=payload: self.bus.emit(TASKS_UPDATED, p))
            else:
                self.bus.emit(TASKS_UPDATED, payload)
        # 历史遗留的无截止时间敏感跟进任务（仅助手自建，不动用户自建提醒和工程监控）：超期自动结束
        pol = design.policy("goals")
        past_days = int(pol.get("tasks.ephemeral_past_event_days", 7))
        max_age_days = int(pol.get("tasks.ephemeral_max_age_days", 14))
        unbounded = self.db.all(
            "SELECT job_id, title, prompt, done_when, object_key, schedule_key, created_by, until_at, created_at"
            " FROM tasks WHERE kind='agent' AND enabled>=0 AND until_at IS NULL AND created_by='assistant'"
        )
        for r in unbounded:
            if not evaluate_ephemeral_task_expiry(r, now_ts=t, tz=self.tz, past_event_days=past_days, max_age_days=max_age_days):
                continue
            if self.running_run(r["job_id"]):
                continue
            with self.db.write() as c:
                changed = c.execute(
                    "UPDATE tasks SET enabled=?, next_run_at=NULL, finished_reason='expired', finished_at=?, finish_requested=NULL, updated_at=?"
                    " WHERE job_id=? AND kind='agent' AND enabled>=0 AND until_at IS NULL AND created_by='assistant'"
                    " AND NOT EXISTS (SELECT 1 FROM task_runs WHERE job_id=tasks.job_id AND status IN ('queued','running'))",
                    (DONE, t, t, r["job_id"]),
                ).rowcount
            if not changed:
                continue
            expired += 1
            payload = {"job_id": r["job_id"], "change": "finished", "finished_reason": "expired"}
            if _defer is not None:
                _defer.append(lambda p=payload: self.bus.emit(TASKS_UPDATED, p))
            else:
                self.bus.emit(TASKS_UPDATED, payload)
        return expired

    def ensure_builtin(self) -> None:
        """内置心跳任务；配置改了就同步 schedule_key。"""
        cfg = self.cfg
        # 动态不按固定时刻分早报 / 午报 / 晚报：一个作业隔一阵查一次能不能看（只查库，feed.refresh_due），能看就让选题那一步判断要不要写
        want = {"heartbeat-feed-refresh": ("动态更新", "feed", str(design.policy("feed").get("refresh.check_schedule", "interval@20m")), "refresh")}
        with self.db.write() as c:
            c.execute("DELETE FROM tasks WHERE job_id IN ('heartbeat-feed-morning','heartbeat-feed-midday','heartbeat-feed-evening')")
        want["heartbeat-ideas"] = ("点子（Ideas）", "ideas", cfg.ideas_schedule, "")
        want["heartbeat-memory"] = ("记忆整理", "memory", cfg.memory_schedule, "")
        want["heartbeat-proactive"] = ("主动推送", "proactive", cfg.proactive_schedule, "")
        want["heartbeat-check"] = (i18n.t("task.watch_list", cfg.language), "heartbeat", cfg.heartbeat_schedule, "")
        want["heartbeat-relationships"] = ("人物关系页", "relationships", cfg.relationships_schedule, "")
        want["heartbeat-alignment"] = ("夜间复盘（Dream）", "alignment", cfg.alignment_schedule, "")
        want["heartbeat-studying"] = ("夜间学习（Studying）", "studying", cfg.studying_schedule, "")
        want["heartbeat-skill-audit"] = ("Skill 审计", "skill_audit", cfg.skill_audit_schedule, "")
        want["heartbeat-diary"] = ("日记", "diary", cfg.diary_schedule, "")
        want["heartbeat-trash-purge"] = ("回收站清理", "trash_purge", "daily@03:00", "")
        want["heartbeat-memory-review"] = ("画像复核", "memory", policy_schedule(design.policy("memory").get("review.schedule", "interval@20m"), "interval@20m", "policies/memory.toml review.schedule"), "review")  # 闲时：重读、复核、合并
        want["heartbeat-memory-portrait"] = ("记忆画像", "memory_portrait", cfg.memory_portrait_schedule, "")  # 记忆页「我了解的你」（G5）
        want["heartbeat-quiet"] = ("安静时刻整理", "quiet_moment", getattr(cfg, "quiet_moment_schedule", "interval@15m"), "")  # SI-QM-1：每 15 分钟查一次条件
        gb = design.policy("goals")
        want["heartbeat-goals-bookkeeping"] = ("目标记账", "goals_bookkeeping", policy_schedule(gb.get("bookkeeping.schedule", "hourly@50"), "hourly@50", "policies/goals.toml bookkeeping.schedule"), "")  # P2-3：读新对话更新目标与追踪项
        ing = design.policy("ingest")  # 数据摄取（ingest 模块）：待摘要观察交给 summarizer、观察 TTL 清理；都不投递消息
        want["heartbeat-ingest-summarize"] = ("数据摄取摘要", "ingest", policy_schedule(ing.get("summarize.schedule", "interval@5m"), "interval@5m", "policies/ingest.toml summarize.schedule"), "summarize")
        want["heartbeat-ingest-ttl"] = ("数据摄取清理", "ingest", policy_schedule(ing.get("ttl.schedule", "daily@04:10"), "daily@04:10", "policies/ingest.toml ttl.schedule"), "ttl")
        want["heartbeat-media-text"] = ("录音和视频转成文字", "ingest", policy_schedule(ing.get("media_text.schedule", "interval@5m"), "interval@5m", "policies/ingest.toml media_text.schedule"), "media_text")
        want["heartbeat-self-update"] = ("Familiar 更新检查", "self_update", policy_schedule(design.policy("update").get("schedule", "daily@05:20"), "daily@05:20", "policies/update.toml schedule"), "")
        for jid, (title, kind, key, prompt) in want.items():
            row = self.db.one("SELECT schedule_key, title FROM tasks WHERE job_id=?", (jid,))
            if not row:
                self.create(title, prompt, key, kind=kind, is_heartbeat=True, job_id=jid)
            elif row["schedule_key"] != key or row["title"] != title:
                with self.db.write() as c:
                    c.execute("UPDATE tasks SET schedule_key=?, title=?, next_run_at=?, updated_at=? WHERE job_id=?", (key, title, self.compute_next(key), now(), jid))
        # diaries 模块（旧键 [features] diaries）：关闭时停掉日记心跳任务（不删），打开时恢复；其余模块的作业在 due() 按归属过滤，不改 enabled
        on = int(self.app.modules.enabled("diaries"))
        with self.db.write() as c:
            c.execute("UPDATE tasks SET enabled=?, updated_at=? WHERE job_id='heartbeat-diary' AND enabled>=0 AND enabled!=?", (on, now(), on))
            gon = int(bool(gb.get("bookkeeping.enabled", True)))  # policies/goals.toml bookkeeping.enabled：关就停掉记账作业（不删）
            c.execute("UPDATE tasks SET enabled=?, updated_at=? WHERE job_id='heartbeat-goals-bookkeeping' AND enabled>=0 AND enabled!=?", (gon, now(), gon))

    def sync_modules(self, changed: list[str] | None = None) -> None:
        """功能模块开关变了（app.modules.set）：日记心跳任务跟着开关；重新打开的模块，过期的下次运行重排。
        用户的提醒 / 定时任务排到关着期间错过的最后一个时间点，马上补一次、写明本该几点（T-087）；内置后台作业从现在重算，不补跑。"""
        self.ensure_builtin()
        for mid in changed or []:
            if not self.app.modules.enabled(mid):
                continue
            for r in self.db.all("SELECT job_id, kind, schedule_key, next_run_at FROM tasks WHERE enabled=1 AND next_run_at IS NOT NULL AND next_run_at<?", (_sched_now(),)):
                if self.app.modules.owner_of_job(r["kind"], r["job_id"]) == mid:
                    with self.db.write() as c:
                        nxt = None if r["kind"] in INTERNAL_KINDS else self.missed_slot(r["schedule_key"], r["next_run_at"])
                        c.execute("UPDATE tasks SET next_run_at=?, retry_count=0, updated_at=? WHERE job_id=?",
                                  (nxt or self.compute_next(r["schedule_key"]), now(), r["job_id"]))

    def _module_on(self, rows: list[dict]) -> list[dict]:
        """关着的模块的作业不调度（tasks 行原样保留，打开后照常调度）；总开关关着的后台功能（policies/features.toml）同样不认领。"""
        return [r for r in rows if self.module_of(r) is None
                and not switches.off(switches.job_feature(r["job_id"], r["kind"], r.get("created_by")))]

    def module_of(self, task: dict) -> str | None:
        """这个任务现在被哪个关着的模块挡住；没被挡返回 None。按种类归属（owns.jobs）；Bot 单聊里建的任务另归多 Bot（G-D22-09）。"""
        mods = self.app.modules
        if not mods.job_ok(task["kind"], task["job_id"]):
            return mods.owner_of_job(task["kind"], task["job_id"])
        if task["kind"] == "agent" and task.get("session_id") and not mods.enabled("bots"):
            from ..modules.halt import _session_module

            if _session_module(self.app, task["session_id"]) == "bots":
                return "bots"
        return None

    def halt(self, off: list[str], why: str) -> int:
        """关模块（modules/halt.py）：归这些模块的、正在跑的运行立刻取消，运行记录写原因；用户的定时任务在它发结果的对话里说一句。"""
        n = 0
        for jid, tk in list(self.live.items()):
            if tk.done():
                continue
            try:
                task = self.get(jid)
            except KeyError:
                continue
            if self.module_of(task) not in off:
                continue
            self._halted[jid] = why
            tk.cancel()
            if s := self.db.one("SELECT session_id FROM sessions WHERE kind='task' AND parent_id=? ORDER BY created_at DESC LIMIT 1", (jid,)):
                sid = s["session_id"]
                self.app.agent.cancel(sid, how="host")  # 关功能收场不是用户点停止，不连带手机 / 浏览器任务；这里显式连带这次运行派出的子任务、后台命令一起停
                self.app.subagents.cancel_for(sid, why)
                self.app.procs.cancel_for(sid, why)
            n += 1
            if task["kind"] == "agent":
                zh = i18n.effective(self.app) != "en"
                self.app.session_store.post_agent_message(self.delivery_session(task), f"定时任务「{task['title']}」这次没跑完：{why}。" if zh
                                                  else f"Scheduled task \"{task['title']}\" didn't finish this time: {why}.",
                                                  meta={"job_id": jid, "source": "task"})
        return n

    def skip_switched(self, at: float | None = None) -> int:
        """总开关关着的后台功能：到点的内置作业顺延到下一次（不跑、不记运行），开回来从那时起照常，不补跑关着期间错过的。
        Familiar 建的跟进任务（kind=agent）不顺延：一次性的跟进顺延就没了，留着到点状态，开回来补一次。"""
        t = at or _sched_now()
        n = 0
        for r in self.db.all("SELECT job_id, kind, created_by, schedule_key, next_run_at FROM tasks WHERE enabled=1 AND kind<>'agent'"
                             " AND next_run_at IS NOT NULL AND next_run_at<=?", (t,)):
            if not switches.off(switches.job_feature(r["job_id"], r["kind"], r["created_by"])):
                continue
            with self.db.write() as c:
                c.execute("UPDATE tasks SET next_run_at=?, retry_count=0, updated_at=? WHERE job_id=? AND next_run_at=?",
                          (self.compute_next(r["schedule_key"], t), now(), r["job_id"], r["next_run_at"]))
            n += 1
        return n

    def visible(self) -> list[dict]:
        """目标页「追踪」里显示的任务（tasks-tracking A2–A5）：agent 建的任务（不含跑完的一次性任务）+ 清单不为空时的 heartbeat-check。
        启用或运行中、暂停、已结束依次排列。各状态内普通任务按计划时间排，留意清单排在同状态的最后。"""
        keep = now() - float(design.policy("goals").get("tasks.finished_visible_days", 7)) * 86400  # 条件达成 / 到期结束的留几天，显示「已完成」
        rows = self.db.all("SELECT * FROM tasks WHERE (enabled>=0 AND (kind='agent' OR job_id=?))"
                           " OR (kind='agent' AND enabled=? AND finished_reason IS NOT NULL AND finished_at>=?)", (VISIBLE_HEARTBEAT, DONE, keep))
        hb_items = None
        out = []
        for r in rows:
            self._decorate(r)
            running = r["state"] == "running"
            if r["job_id"] == VISIBLE_HEARTBEAT:
                hb_items = proactive_ledger.checklist(self.app)
                if not hb_items:
                    continue
                r["checklist_count"] = len(hb_items)
            r["_sort_at"] = (r["last_run"]["scheduled_for"] or r["last_run"]["started_at"]) if running else r["next_run_at"]
            out.append(r)
        out.sort(key=lambda r: (r["state"] == "done", r["state"] == "paused", r["job_id"] == VISIBLE_HEARTBEAT,
                                r["_sort_at"] is None, r["_sort_at"] or 0, r["created_at"]))
        for r in out:
            r.pop("_sort_at", None)
        return out

    def _decorate(self, r: dict) -> dict:
        r["acceptance_rules"] = json.loads(r["acceptance_rules"] or "[]") if isinstance(r["acceptance_rules"], str) else r["acceptance_rules"]
        r["last_run"] = self.db.one("SELECT run_id, status, reason_code, trigger, scheduled_for, started_at, finished_at FROM task_runs WHERE job_id=?"
                                    " ORDER BY started_at DESC LIMIT 1", (r["job_id"],))
        running = bool(r["last_run"] and r["last_run"]["status"] == "running")
        r["state"] = "running" if running else ("done" if r["enabled"] == DONE else "active" if r["enabled"] == 1 else "paused")
        return r

    def detail(self, job_id: str) -> dict:
        """任务详情（tasks.runs / tasks.run 用）：列表里的任务，加上跑完的一次性 agent 任务（A5：结果消息仍能打开运行记录）。
        内置后台作业、已删除的 → KeyError。"""
        for r in self.visible():
            if r["job_id"] == job_id:
                return r
        r = self.db.one("SELECT * FROM tasks WHERE job_id=? AND kind='agent' AND enabled=?", (job_id, DONE))
        if not r:
            raise KeyError(f"任务不存在：{job_id}")
        return self._decorate(r)

    def is_builtin(self, job_id: str) -> bool:
        return self.get(job_id)["kind"] != "agent"

    def set_enabled(self, job_id: str, enabled: bool) -> dict:
        """界面开关（tasks.update）：暂停只关 enabled；恢复时暂停期间到过点的补一次（DEC-31、R3-17，T-087）：
        next_run_at 排到错过的最后一个时间点，调度器马上跑一次、按它写明本该几点，之后照常按排程；一次性任务也补这一次，不再直接记成跑完。
        暂停期间没到过点的从现在重算。"""
        t = self.get(job_id)
        if t["enabled"] == DONE:
            raise KeyError(f"任务已结束：{job_id}")
        with self.db.write() as c:
            if enabled:
                nxt = self.missed_slot(t["schedule_key"], t["next_run_at"]) if t["enabled"] == 0 and not t["paused_reason"] else None  # 连续失败自动停的不补
                nxt = nxt or self.compute_next(t["schedule_key"])
                c.execute("UPDATE tasks SET enabled=?, next_run_at=?, retry_count=0, paused_reason=NULL, streak_from=?, updated_at=? WHERE job_id=?",
                          (1 if nxt else DONE, nxt, now(), now(), job_id))
            else:
                c.execute("UPDATE tasks SET enabled=0, paused_reason=NULL, updated_at=? WHERE job_id=?", (now(), job_id))
        self.bus.emit(TASKS_UPDATED, {"job_id": job_id, "change": "updated"})
        return self.get(job_id)

    def missed_slot(self, schedule_key: str, first: float | None, at: float | None = None) -> float | None:
        """停着（暂停、模块关着）期间错过的最后一个时间点：first 是停下时排着的那次；没错过（first 还没到）返回 None。
        从现在往回按 1 小时 / 1 天 / 35 天 / 400 天找到有时间点的最近一段，只在那段里往后走，不从 first 一次次数到现在。"""
        t = at or _sched_now()
        if not first or first > t:
            return None
        for w in (3600, 86400, 35 * 86400, 400 * 86400):
            slot = max(first, self.compute_next(schedule_key, max(first, t - w) - 1e-3) or t + 1)
            if slot > t:
                continue
            for _ in range(5000):
                n = self.compute_next(schedule_key, slot)
                if n is None or n > t or n <= slot:
                    break
                slot = n
            return slot
        return first

    def running_run(self, job_id: str) -> str | None:
        r = self.db.one("SELECT run_id FROM task_runs WHERE job_id=? AND status IN ('queued','running') ORDER BY started_at DESC LIMIT 1", (job_id,))
        return r["run_id"] if r else None

    @staticmethod
    def _cancelled_at(c, root_run_id: str | None) -> float | None:
        """这一条接续链的根行上有没有「用户停止」的持久事实（没有 / 链根也不在了返回 None）。
        领取、接续、开跑资格、结束结果都只读这一处：不另记一套状态，也不从票据 / 登记表反推。"""
        if not root_run_id:
            return None
        row = c.execute("SELECT cancel_requested_at FROM task_runs WHERE run_id=?", (root_run_id,)).fetchone()
        return row["cancel_requested_at"] if row is not None else None

    @staticmethod
    def _root_of(row) -> str:
        """一次运行的链根：旧行没记链根时它自己就是根。"""
        return row["root_run_id"] or row["run_id"]

    @staticmethod
    def _paused_continuation(parent, trigger: str) -> bool:
        """总暂停停下的接续：触发词照旧是 interrupted，但父运行记了 error=PAUSED，不算失败、不占重试次数。"""
        return parent is not None and trigger == "interrupted" and parent["error"] == PAUSED

    def _action_pending(self, run_id: str) -> bool:
        """这条链上有没有已经开始、结果还没回的对外动作（run_ledger 记的 pending）：有就不能自动接着做。"""
        root = run_ledger.root_of(self.db, run_id) or run_id
        return any(r.get("pending") and r.get("run") == run_id for r in run_ledger._chain(self.db, root))


    def recover(self) -> int:
        """调度器启动时（只在 daemon 里调，CLI 不调）：上次进程退出时还在跑的运行按实例证据逐个收尾，能接着做的排接续、
        重试用完的照常收尾（领取不动 next_run_at，下次时间由那次收尾按当时配置算，tasks-tracking F4）。
        证据从这一条链自己的行上读，不按 kind 批量重放：链根被用户停过 → 收尾、不建任何接续；对外动作结果未知（run_ledger pending）
        → 保留结果未知、不自动重跑（走已有 tool_unknown.replay 请用户确认）；其余按现有重试上限接续。"""
        t = now()
        self.purge_orphan_sessions()  # 任务已删、运行会话还留着的（bugs-0.3.8 C6）
        max_retries = design.policy("goals").get("tasks.max_retries", MAX_RETRIES)
        interrupted = self.db.all("SELECT * FROM task_runs WHERE status='running'")
        n = 0
        for row in interrupted:
            rid, root = row["run_id"], self._root_of(row)
            task = self.db.one("SELECT * FROM tasks WHERE job_id=?", (row["job_id"],))
            if task is None:  # 任务已经删了：只把这次运行收尾，不接续、不猜它属于谁
                with self.db.write() as c:
                    c.execute("UPDATE task_runs SET status='cancelled', error='interrupted', reason_code='interrupted', finished_at=? "
                              "WHERE run_id=? AND status='running'", (t, rid))
                n += 1
                continue
            cancelled = self.db.one("SELECT cancel_requested_at FROM task_runs WHERE run_id=?", (root,))
            if cancelled is not None and cancelled["cancel_requested_at"] is not None:  # 用户停过这一条链：收尾残留实例，不创建接续
                self._finish(self.get(row["job_id"]), rid, row["trigger"], "cancelled", "", "stopped", None)
            elif self._action_pending(rid):  # 对外动作已经派出、结果没回：不假称成功，也不自动重跑
                log.info("运行 %s 上次被中断且有一条结果未知的对外动作，不自动接续（等用户确认）", rid)
                self._finish(self.get(row["job_id"]), rid, row["trigger"], "failed", "", "interrupted", None)
            elif row["attempt"] <= max_retries:
                # 收尾旧实例和建立接续必须在同一个事务里：接续建不起来（库错 / 领取被拒）时这一行仍是 running，
                # 下次恢复还找得到它；先提交 cancelled 再另开事务，失败就成了「旧运行终态、没有接续」，
                # 调度器按新的一根重跑，已经发出去的对外动作会被再做一遍。
                with self.db.write() as c:
                    c.execute("UPDATE task_runs SET status='cancelled', error='interrupted', reason_code='interrupted', finished_at=? "
                              "WHERE run_id=? AND status='running'", (t, rid))
                    self.add_continuation(rid, "interrupted", ready_at=t)
            else:
                self._finish(self.get(row["job_id"]), rid, row["trigger"], "failed", "", "interrupted", None)
            n += 1
        with self.db.write() as c:
            pipeline.fail_stale_runs(self.db, "interrupted", t, c=c)
            # 旧版本领取时把 next_run_at 置空、没跑完就退出的：启用中、没有在途运行的按钉住的排程重算（一次性任务回到原定时刻）
            for jid, key in c.execute("SELECT job_id, schedule_key FROM tasks t WHERE enabled=1 AND next_run_at IS NULL AND NOT EXISTS("
                                      "SELECT 1 FROM task_runs r WHERE r.job_id=t.job_id AND r.status IN ('queued','running'))").fetchall():
                nxt = self.compute_next(key, t)
                c.execute("UPDATE tasks SET next_run_at=?, enabled=?, updated_at=? WHERE job_id=?", (nxt, 1 if nxt else DONE, t, jid))
        # 自动暂停的任务（G2）：内置后台作业不该被暂停（旧版本会），恢复启用；其余按“暂停时间 + 已试运行次数”重排下次试运行，
        # 被中断的试运行、升级前就暂停（next_run_at 还是当时的计划时间）、改过 probe 设置的都按现在的规则算，不会一启动就试运行
        with self.db.write() as c:
            for r in c.execute("SELECT job_id, kind, schedule_key FROM tasks WHERE enabled=0 AND paused_reason='failures'").fetchall():
                jid = r[0]
                if r[1] in INTERNAL_KINDS:
                    nxt = self.compute_next(r[2], t)
                    c.execute("UPDATE tasks SET enabled=?, next_run_at=?, paused_reason=NULL, streak_from=?, retry_count=0,"
                              " updated_at=? WHERE job_id=?", (1 if nxt else DONE, nxt, t, t, jid))
                    continue
                last = c.execute("SELECT MAX(COALESCE(finished_at, started_at)) FROM task_runs WHERE job_id=?", (jid,)).fetchone()[0] or t
                nxt = self._probe_next(last, self._probes_since_pause(c, jid))
                c.execute("UPDATE tasks SET next_run_at=?, updated_at=? WHERE job_id=?", (nxt, t, jid))
        if n:
            self.bus.emit(TASKS_UPDATED, {"change": "recovered"})
        return n

    def get(self, job_id: str) -> dict:
        t = self.db.one("SELECT * FROM tasks WHERE job_id=?", (job_id,))
        if not t:
            raise KeyError(f"任务不存在：{job_id}")
        t["acceptance_rules"] = json.loads(t["acceptance_rules"] or "[]")
        return t

    def list(self, *, include_heartbeat: bool = False, goal_id: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM tasks WHERE enabled>=0", []
        if not include_heartbeat:
            sql += " AND is_heartbeat=0"
        if goal_id:
            sql += " AND goal_id=?"
            args.append(goal_id)
        rows = self.db.all(sql + " ORDER BY is_heartbeat, next_run_at", args)
        for r in rows:
            r["acceptance_rules"] = json.loads(r["acceptance_rules"] or "[]")
            last = self.db.one("SELECT status, reason_code, trigger, finished_at FROM task_runs WHERE job_id=? ORDER BY started_at DESC LIMIT 1", (r["job_id"],))
            r["last_run"] = last
        return rows

    def update(self, job_id: str, **fields) -> dict:
        t = self.get(job_id)
        sets, args = [], []
        if t["enabled"] == DONE and t["finished_reason"]:
            raise ValueError("这个任务已经结束了（条件达成或到期），要继续跟就新建一个")
        if "remind" in fields and fields["remind"] is not None and t["kind"] == "agent":
            sets.append("remind=?")
            args.append(norm_remind(fields["remind"]))
        if fields.get("schedule_key"):
            sch.validate(fields["schedule_key"])
            fields["schedule_key"] = sch.pin(fields["schedule_key"], self.tz)
            if fields["schedule_key"].startswith("runonce@"):
                fields["timezone"] = self._zone_name()
        for k in ("title", "prompt", "schedule_key", "timezone", "enabled", "done_when", "until_at"):
            if k in fields and fields[k] is not None:
                if k == "schedule_key":
                    sch.validate(fields[k])
                if k == "until_at" and float(fields[k]) <= _sched_now():
                    raise ValueError("截止时间已经过了")
                sets.append(f"{k}=?")
                args.append(int(fields[k]) if k == "enabled" else (str(fields[k]).strip() or None) if k == "done_when" else fields[k])
        if "schedule_key" in fields or (fields.get("enabled") is not None and int(fields["enabled"]) == 1 and t["enabled"] != 1):
            sets.append("next_run_at=?")  # 改频率或恢复：从现在重算，不补跑暂停期间错过的次数
            args.append(self.compute_next(fields.get("schedule_key") or t["schedule_key"]))
        if fields.get("enabled") is not None:
            sets.append("paused_reason=NULL")
            if int(fields["enabled"]) == 1 and t["enabled"] != 1:
                sets.append("streak_from=?")  # 恢复后连续失败重新计数（G2）
                args.append(now())
        if sets:
            with self.db.write() as c:
                c.execute(f"UPDATE tasks SET {', '.join(sets)}, updated_at=? WHERE job_id=?", (*args, now(), job_id))
            self.bus.emit(TASKS_UPDATED, {"job_id": job_id, "change": "updated"})
        t = self.get(job_id)
        return {k: t[k] for k in ("job_id", "title", "schedule_key", "next_run_at", "enabled", "done_when", "until_at", "remind")}

    STATE_COLS = frozenset({"enabled", "next_run_at", "paused_reason", "finished_reason", "finished_at", "session_id"})

    def set_state(self, job_id: str, *, open_only: bool = False, touch: bool = True, c=None, **cols) -> int:
        """给别的模块改任务行的状态列用（enabled / next_run_at / paused_reason / finished_reason / finished_at / session_id）；touch 默认顺带记 updated_at。
        open_only：已结束（enabled<0）的不动。返回改到的行数。c：已经在写事务里的连接。"""
        bad = set(cols) - self.STATE_COLS
        if bad or not cols:
            raise ValueError(f"tasks.set_state 只改 {sorted(self.STATE_COLS)}：{sorted(bad) or '没给列'}")
        sets = [f"{k}=?" for k in cols]
        args = list(cols.values())
        if touch:
            sets.append("updated_at=?")
            args.append(now())
        sql = f"UPDATE tasks SET {', '.join(sets)} WHERE job_id=?" + (" AND enabled>=0" if open_only else "")
        if c is not None:
            return c.execute(sql, (*args, job_id)).rowcount
        with self.db.write() as cx:
            return cx.execute(sql, (*args, job_id)).rowcount

    def run_sessions(self, job_id: str) -> list[str]:
        """这个任务历次运行开的内部会话（kind=task，parent_id=job_id；sessions.list 默认不列）。"""
        return [r["session_id"] for r in self.db.all("SELECT session_id FROM sessions WHERE kind='task' AND parent_id=?", (job_id,))]

    def delete(self, job_id: str, keep_session: str | None = None) -> bool:
        """删任务，连同它的运行会话一起清掉（bugs-0.3.8 C6：以前只删任务行，运行会话成了看不见的孤儿，一直占库、进导出包）。
        有事件循环的调用方用 remove()（它先 halt 再删）。keep_session：发起删除的那条会话自己（任务在自己的运行里删自己），
        不能边跑边删，留给下次启动的 purge_orphan_sessions 回收。
        块4：halt 没成功就一条都不删——运行会话里还有在跑的回合时严格中止（抛 TimeoutError → 网关映射 busy），
        不再出现「任务行删了、运行会话还在跑」的半删状态。只看回合：手机任务和待批卡是 halt 自己作废的，
        作废之后的残留不该反过来把删除挡死（remove() 已经先 halt 过一遍）。"""
        if self.is_builtin(job_id):  # 内置作业删了下次启动又会建回来；要停用就暂停（C4）
            raise ValueError("内置任务不能删除，可以暂停")
        from ..datalife.cascade import task_sessions

        pending = task_sessions(self.app, job_id, keep_session)
        if any(self.app.agent.busy(s) for s in pending):  # 回合还在跑（halt 没成功）：严格中止，一条不删
            raise TimeoutError("这个任务还在跑、没停下来，稍后再删")
        sids = [s for s in self.run_sessions(job_id) if s != keep_session]
        for row in self.db.all("SELECT run_id FROM task_runs WHERE job_id=? AND status='queued'", (job_id,)):
            self.stop_run(row["run_id"])
        with self.db.write() as c:
            c.execute("DELETE FROM tasks WHERE job_id=?", (job_id,))
        try:
            self.app.sentinel.void_job(job_id, "gone")  # 它留着的「待你批准」卡跟着作废
        except Exception:  # 收卡失败不挡删任务
            log.exception("task %s: 作废待批准的卡失败", job_id)
        for sid in sids:
            self.app.session_store.delete_session(sid)
        self.bus.emit(TASKS_UPDATED, {"job_id": job_id, "change": "deleted"})
        return True

    async def remove(self, job_id: str, keep_session: str | None = None) -> bool:
        """tasks.delete / cron.remove 用：正在跑的运行会话（含它派出的子 agent）先停稳，再删任务和运行会话。"""
        if self.is_builtin(job_id):
            raise ValueError("内置任务不能删除，可以暂停")
        from ..datalife.cascade import halt, task_sessions

        if not await halt(self.app, task_sessions(self.app, job_id, keep_session)):  # 排着的作废、手机任务停掉、回合停稳再删
            raise TimeoutError("这个任务还在跑、没停下来，稍后再删")
        return self.delete(job_id, keep_session)

    def purge_orphan_sessions(self) -> int:
        """回收孤儿运行会话：kind=task 但所属任务已经不在了（旧版本删任务时留下的，或任务在自己的运行里删了自己）。启动时 recover() 调。
        事件触发（hooks）的运行会话 parent_id 是 hook_id，不归这里管。"""
        rows = self.db.all("SELECT session_id FROM sessions s WHERE kind='task' AND parent_id IS NOT NULL AND substr(parent_id, 1, 5)<>'hook_'"
                           " AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.job_id=s.parent_id)"
                           " AND NOT EXISTS (SELECT 1 FROM goals g WHERE g.goal_id=s.parent_id)")  # 目标 loop 每圈的会话挂在目标上（pam.loops），目标删了才回收
        for r in rows:
            self.app.session_store.delete_session(r["session_id"])
        if rows:
            log.info("回收 %d 条任务已删除的运行会话", len(rows))
        return len(rows)

    def next_due(self, limit: int = 1) -> list[dict]:
        """启用的用户定时任务里最先要跑的几个（cron.status）：job_id、title、next_run_at；模块关着的不算。"""
        rows = self.db.all("SELECT job_id, kind, title, next_run_at FROM tasks WHERE enabled=1 AND kind='agent' AND next_run_at IS NOT NULL"
                           " ORDER BY next_run_at")
        return [{k: r[k] for k in ("job_id", "title", "next_run_at")} for r in self._module_on(rows)][:limit]

    def running(self) -> list[dict]:
        """正在跑的运行（cron.status）：run_id、job_id、title、trigger、started_at。领取后排着等执行位的也算（cron.run 已拒绝再起一份）；还没到点的重试接续不算。"""
        return self.db.all("SELECT r.run_id, r.job_id, t.title, r.trigger, r.started_at FROM task_runs r LEFT JOIN tasks t ON t.job_id=r.job_id"
                           " WHERE r.status='running' OR (r.status='queued' AND COALESCE(r.ready_at, 0)<=?) ORDER BY r.started_at", (now(),))

    def status(self) -> dict:
        """调度器状态（cron.status）：启用的用户任务数、下一个要跑的、正在跑的、daemon 最近一次心跳（没跑 daemon 时为 None）。"""
        n = self.db.one("SELECT COUNT(*) AS n FROM tasks WHERE enabled=1 AND kind='agent'")["n"]
        hb = self.db.kv_get("daemon.heartbeat_at")
        return {"enabled_tasks": n, "next": (self.next_due() or [None])[0], "running": self.running(),
                "daemon_heartbeat_at": float(hb) if hb else None}

    def cancel_run(self, run_id: str) -> dict | None:
        """用户停止一次运行的唯一入口（runs.stop kind=scheduled、删任务前的停止、闸门取消都回到这里）。
        先在这一条接续链的根行提交取消意图（cancel_requested_at），再把本链还没开跑的尝试在同一个事务里收成 cancelled；
        已经在跑的尝试只提交意图，不假称执行体已经退出——它的收尾读同一事实，只提交一次 cancelled，资源仍由它自己退出时归还。
        重复取消读同一事实：不再排下一次、不复活旧行。返回 {"status","run_id","executing"}；没有这次运行返回 None。"""
        t = now()
        with self.db.write() as c:
            row = c.execute("SELECT * FROM task_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                return None
            job_id, root = row["job_id"], self._root_of(row)
            if self._cancelled_at(c, root) is None:
                c.execute("UPDATE task_runs SET cancel_requested_at=? WHERE run_id=?", (t, root))
                queued = c.execute("SELECT * FROM task_runs WHERE status='queued' AND (run_id=? OR root_run_id=?) ORDER BY started_at,rowid",
                                   (root, root)).fetchall()
                for q in queued:  # 没有执行体的尝试：终态就写在这里，领取路径读到的就是它
                    task = self.db.one("SELECT * FROM tasks WHERE job_id=?", (q["job_id"],))
                    if task is None:  # 任务已经删了：只把这次运行收尾，不排下一次
                        c.execute("UPDATE task_runs SET status='cancelled', error='stopped', reason_code='stopped', finished_at=? "
                                  "WHERE run_id=? AND status='queued'", (t, q["run_id"]))
                    else:
                        self._finish(self.get(q["job_id"]), q["run_id"], q["trigger"], "cancelled", "", "stopped", None)
            # 重复取消：读同一事实就够，不再收尾、不再排下一次、不复活旧行
            cur = c.execute("SELECT status, finished_at FROM task_runs WHERE run_id=?", (run_id,)).fetchone()
            executing = cur is not None and cur["finished_at"] is None
        self.user_stopped.add(run_id)
        self._wake_changed()
        self._book_run(job_id, False)  # 登记表只是投影：还没退出就仍是在做，退出了就按 Tasks 的表记结局
        return {"status": "cancelled", "run_id": run_id, "executing": bool(executing)}

    def stop_run(self, rid: str) -> bool:
        """定时任务「停止这一次」（runs.stop kind=scheduled，T-021）：先由 cancel_run 提交持久取消（唯一事实），
        再给这次运行的回合、派出去的事（含等着结果的手机任务）发停止信号。取消 ≠ 退出：执行体退出时才归还执行资源；
        跑它的任务不在本进程（上次进程留下的 running 行）就只提交取消、不假装它已经退出。没有这次运行返回 None。"""
        from ..jobs import delegated

        row = self.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))
        if row is None:
            return False
        if self.cancel_run(rid) is None:
            return False
        if row["status"] == "queued":
            waiter = self.run_tasks.get(rid)
            if waiter is not None and not waiter.done():
                waiter.cancel()
            return True
        sids = set(self.run_sessions(row["job_id"])) if row["status"] == "running" else set()
        wsid, w = self._wait_of(rid)
        for sid in sids | ({wsid} if wsid else set()):
            if self.app.agent.busy(sid):
                self.app.agent.cancel(sid, how="host")
            delegated.stop_all(self.app, sid, "定时任务这一次被停止")
        t = self.run_tasks.get(rid)
        if t is not None and not t.done():
            t.cancel()  # 取消 ≠ 退出：执行体自己退出时才走结束入口、才还资源
        elif w is not None:  # 派了手机任务、正等结果的运行（这一轮已经结束）：直接收尾
            self.phone_waits.pop(wsid, None)
            task = self.get(row["job_id"])
            self._finish(task, rid, w["trigger"], "cancelled", "", "stopped", None, phoned=True)
        elif row["status"] == "running":  # 本进程里没有执行体（上次进程留下的 running 行）：没有谁会再写它的结束，这里收尾；任务排程不动，等启动恢复按当时配置算
            with self.db.write() as c:
                c.execute("UPDATE task_runs SET status='cancelled', error='stopped', reason_code='stopped', finished_at=? "
                          "WHERE run_id=? AND status='running'", (now(), rid))
            # 写终态后照统一入口发布收尾：登记表那件跟着收工、推 run_finished。
            # 只改库不发布的话运行中心那一行仍是「在跑」，它给的停止目标还是这次运行的 run_id，再点一次就找不到它了。
            self._book_run(row["job_id"], False)
            self._wake_changed()
            self._emit_run_finished(row["job_id"], rid, "cancelled", "stopped", row["trigger"])
        else:  # 已经不在跑：取消意图已经提交，其余留给它自己的结束入口 / 下次启动的 recover
            self._emit_run_finished(row["job_id"], rid, None, None, None)
        return True

    def runs(self, job_id: str | None = None, limit: int = 100) -> list[dict]:
        if job_id:
            return self.db.all("SELECT * FROM task_runs WHERE job_id=? ORDER BY started_at DESC LIMIT ?", (job_id, limit))
        return self.db.all("SELECT r.*, t.title FROM task_runs r LEFT JOIN tasks t ON t.job_id=r.job_id ORDER BY r.started_at DESC LIMIT ?", (limit,))

    # ---------- 运行 ----------
    def _book_run(self, jid: str, running: bool) -> None:
        """这个定时任务的一次运行在登记表里的那一件（jobs/native）：运行记录插进去时登记、收尾时收工。
        走闸门排过队的（gate_kind 非空）归闸门管：它放票时一并收，这里只在登记表里还没有它时补一件、收工时不碰；纯脚本不进。定时位的名额由 run_center.Slot 进位 / 放位时加减。"""
        from ..jobs import admission, native
        from ..jobs import registry as R

        try:
            t = self.db.one("SELECT job_id, title, kind, created_by, prompt FROM tasks WHERE job_id=?", (jid,))
            if t is None or admission.script_name(t["kind"], t["prompt"]):
                return
            key = f"sched:{jid}"
            reg = native._reg(self.app)
            j = reg.jobs.get(f"scheduled_run:{key}") if reg is not None else None
            active = self.db.one("SELECT status FROM task_runs WHERE job_id=? AND status IN ('running','queued') ORDER BY (status='running') DESC LIMIT 1", (jid,))
            if active:
                native.put(self.app, "scheduled_run", key, state=R.RUNNING if active["status"] == "running" else R.QUEUED, label=t["title"] or "", tier=model_gate.SCHEDULED,
                           owner="familiar" if Scheduler.yields(t) else "user", enq_at=now())
            elif j is not None and j.live and not j.gate_kind:
                native.settle(self.app, "scheduled_run", key)
        except Exception:  # 登记表出错不挡定时任务
            log.warning("定时任务 %s 登记出错", jid, exc_info=True)

    def claim_run(self, job_id: str, source: str, *, due_at: float | None = None,
                  continuation_id: str | None = None, parent_run_id: str | None = None,
                  ready_at: float | None = None, _defer: list[Callable] | None = None) -> str | None:
        """唯一领取入口：先落 queued 占位；手动与自动同池，真正开跑再改 running。
        只领这一次、记下这次本该跑的时刻（scheduled_for），不排下一次：下次几点在收尾时由 _schedule_after_run 按当时的配置统一算。
        返回 run_id 只表示「有这一次排在队里」，不等于拿到开跑资格：资格由 Tasks.run 在同一次写事务里按运行行与链根取消意图判。
        已经属于被用户停掉的那条链的尝试（续领 / 接续）不再领取——领取和取消读的是同一行上的同一事实。"""
        with self.db.write() as c:
            try:
                task = self.get(job_id)
            except KeyError:
                if source in ('scheduled', PROBE) and parent_run_id is None and continuation_id is None:
                    return None
                raise
            t = now()
            if continuation_id is not None:
                row = c.execute("SELECT run_id, root_run_id FROM task_runs WHERE run_id=? AND job_id=? AND status='queued' AND ready_at<=?",
                                (continuation_id, job_id, t)).fetchone()
                if row is None or self._cancelled_at(c, self._root_of(row)) is not None:
                    return None
                return row["run_id"]
            if source == "manual":
                if c.execute("SELECT 1 FROM task_runs WHERE job_id=? AND (status='running' OR (status='queued' AND trigger='manual'))", (job_id,)).fetchone():
                    return None
            elif parent_run_id is None:
                if c.execute("SELECT 1 FROM task_runs WHERE job_id=? AND status IN ('queued','running')", (job_id,)).fetchone():
                    return None
                if due_at is None or task["next_run_at"] != due_at:
                    return None
                if source == PROBE:
                    if task["enabled"] != 0 or task["paused_reason"] != "failures":
                        return None
                elif task["enabled"] != 1:
                    return None
                if not self._module_on([task]):
                    return None
                if task["kind"] == "quiet_moment" and not self.app.quiet_moment.due()[0]:
                    c.execute("UPDATE tasks SET next_run_at=?, updated_at=? WHERE job_id=?",
                              (self.compute_next(task["schedule_key"], t), t, job_id))
                    return None
            parent = c.execute("SELECT * FROM task_runs WHERE run_id=? AND job_id=?", (parent_run_id, job_id)).fetchone() if parent_run_id else None
            if parent_run_id and parent is None:
                raise KeyError(parent_run_id)
            if parent is not None and self._cancelled_at(c, self._root_of(parent)) is not None:
                return None  # 这条链被用户停过：不新建接续（下一次独立周期的新根不受影响）
            rid = new_id("run")
            attempt = (parent["attempt"] + int(source in ("failed", "interrupted")
                                                and not self._paused_continuation(parent, source))
                       if parent else 1)
            c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,scheduled_for,started_at,continues_run_id,root_run_id,ready_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (rid, job_id, source, "queued", attempt, parent["scheduled_for"] if parent else due_at, t,
                       parent_run_id, (parent["root_run_id"] or parent_run_id) if parent else rid, t if ready_at is None else ready_at))
            payload = {"job_id": job_id, "run_id": rid, "change": "run_queued", "trigger": source}
            if _defer is not None:
                event = self.bus.append_persistent_tx(c, TASKS_UPDATED, payload)
                _defer.append(partial(self._queued, job_id))
                _defer.append(partial(self.bus.dispatch_committed, [event]))
        if _defer is None:
            self._queued(job_id)
            self.bus.emit(TASKS_UPDATED, payload)
        return rid

    def _queued(self, job_id: str) -> None:
        self._wake_changed()
        self._book_run(job_id, True)

    def add_continuation(self, parent_run_id: str, reason: str, *, ready_at: float,
                         approval_id: str | None = None, _defer: list[Callable] | None = None) -> str | None:
        """给父运行排下一次尝试（失败重试、关停接续、审批恢复都走这里）：同一父尝试 + 同一原因只建一条。
        链根已经被用户停过的，这里不建——取消先提交则接续不能再生；接续先提交则 cancel_run 在同一事务里收掉它。"""
        with self.db.write() as c:
            parent = c.execute("SELECT * FROM task_runs WHERE run_id=?", (parent_run_id,)).fetchone()
            if parent is None:
                raise KeyError(parent_run_id)
            if self._cancelled_at(c, self._root_of(parent)) is not None:
                log.info("运行 %s 所属的这次执行已被用户停下，不再接续（%s）", parent_run_id, reason)
                return None
            existing = c.execute("SELECT run_id FROM task_runs WHERE continues_run_id=? AND trigger=? AND status IN ('queued','running')",
                                 (parent_run_id, reason)).fetchone()
            rid = existing[0] if existing else self.claim_run(parent["job_id"], reason, parent_run_id=parent_run_id, ready_at=ready_at, _defer=_defer)
            if rid is None:
                return None
            if not existing and reason in ("failed", "interrupted") and not self._paused_continuation(parent, reason):
                c.execute("UPDATE tasks SET retry_count=retry_count+1 WHERE job_id=?", (parent["job_id"],))
            if approval_id:
                c.execute("UPDATE approvals SET later=json_set(later,'$.run_id',?,'$.continuation_id',?) WHERE approval_id=?",
                          (parent_run_id, rid, approval_id))
            return rid

    def queue_approvals(self) -> int:
        rows = self.db.all("SELECT approval_id,later FROM approvals WHERE status='approved' AND later IS NOT NULL"
                           " AND json_extract(later,'$.parked_at') IS NOT NULL AND json_extract(later,'$.used') IS NULL AND json_extract(later,'$.continuation_id') IS NULL")
        queued = 0
        for row in rows:
            info = json.loads(row["later"])
            # 0.4.1 出的卡只记了 sid、没记 run_id：从那次运行的会话 context.idem.run 补上
            parent_run_id = info.get("run_id") or self.app.sentinel.run_of_session(info.get("sid"))
            if not parent_run_id:
                log.warning("approval %s 批准了但找不到它属于哪次运行，没有接着做", row["approval_id"])
                continue
            continuation = self.add_continuation(parent_run_id, "approved", ready_at=now(), approval_id=row["approval_id"])
            if continuation:
                queued += 1
        return queued

    def _migrate_continuations(self) -> None:
        """一次性把旧退避 / 已交接未执行审批转成有明确父运行的接续；旧字段不再参与调度。
        在开库的启动路径上跑，两条硬约束：不逐行改写整张 task_runs（非 retry 行一条集合 UPDATE），
        旧数据缺父运行时只记一行并跳过，不抛错——抛错 Core 就起不来、systemd 还会反复重拍（0.4.1 daheng 宕机）。"""
        if self.db.kv_get("tasks.continuations.v1"):
            return
        started_at = now()
        skipped_tasks, skipped_approvals = [], []
        cont = ("retry", "failed", "interrupted", "approved")
        marks = ",".join("?" * len(cont))
        with self.db.write() as c:
            c.execute(f"UPDATE task_runs SET root_run_id=run_id WHERE root_run_id IS NULL AND trigger NOT IN ({marks})", cont)
            retry_rows = c.execute(f"SELECT run_id, job_id FROM task_runs WHERE trigger IN ({marks}) AND root_run_id IS NULL ORDER BY started_at,rowid", cont).fetchall()
            for run_id, job_id in retry_rows:
                prev = c.execute(f"SELECT run_id,root_run_id FROM task_runs WHERE job_id=? AND trigger IN ('scheduled',{marks}) AND rowid<(SELECT rowid FROM task_runs WHERE run_id=?) ORDER BY started_at DESC,rowid DESC LIMIT 1",
                                 (job_id, *cont, run_id)).fetchone()
                if prev:
                    c.execute("UPDATE task_runs SET continues_run_id=?, root_run_id=? WHERE run_id=?", (prev[0], prev[1] or prev[0], run_id))
                else:
                    c.execute("UPDATE task_runs SET root_run_id=run_id WHERE run_id=?", (run_id,))
            for task in self.db.all("SELECT * FROM tasks WHERE pending_trigger='retry'"):
                parent = c.execute("SELECT run_id FROM task_runs WHERE job_id=? AND trigger IN ('scheduled','retry') AND status='failed' ORDER BY started_at DESC,rowid DESC LIMIT 1", (task["job_id"],)).fetchone()
                if parent is None:
                    # 找不到失败的那次运行就接不上退避：清掉旧的 retry 标记，按原排程照常跑下一次
                    skipped_tasks.append(task["job_id"])
                    c.execute("UPDATE tasks SET next_run_at=?, pending_trigger=NULL WHERE job_id=?",
                              (self.compute_next(task["schedule_key"], _sched_now()), task["job_id"]))
                    continue
                self.claim_run(task["job_id"], "failed", parent_run_id=parent[0], ready_at=task["next_run_at"] or now())
                c.execute("UPDATE tasks SET next_run_at=?, pending_trigger=NULL WHERE job_id=?",
                          (self.compute_next(task["schedule_key"], _sched_now()), task["job_id"]))
            for task in self.db.all("SELECT t.* FROM tasks t WHERE t.next_run_at IS NULL AND t.enabled=1 AND EXISTS(SELECT 1 FROM task_runs r WHERE r.job_id=t.job_id AND r.status='running' AND r.trigger!='manual')"):
                c.execute("UPDATE tasks SET next_run_at=? WHERE job_id=?", (self.compute_next(task["schedule_key"], _sched_now()), task["job_id"]))
            for row in self.db.all("SELECT approval_id,later,status FROM approvals WHERE later IS NOT NULL"):
                info = json.loads(row["later"])
                if not info.get("run_id"):
                    session = c.execute("SELECT context FROM sessions WHERE session_id=?", (info.get("sid"),)).fetchone()
                    parent = (json.loads(session[0] or "{}").get("idem") or {}).get("run") if session else None
                    if not parent:
                        # 上一版的卡没记属于哪次运行、会话里也找不回：接不上就不接，卡留在原状态由过期清理收掉
                        if row["status"] in ("pending", "approved") and not info.get("used"):
                            skipped_approvals.append(row["approval_id"])
                        continue
                    info["run_id"] = parent
                    c.execute("UPDATE approvals SET later=? WHERE approval_id=?", (dumps(info), row["approval_id"]))
                if row["status"] == "approved" and info.get("parked_at") and not info.get("used"):
                    if c.execute("SELECT 1 FROM task_runs WHERE run_id=?", (info["run_id"],)).fetchone() is None:
                        skipped_approvals.append(row["approval_id"])
                        continue
                    self.add_continuation(info["run_id"], "approved", ready_at=now(), approval_id=row["approval_id"])
            self.db.kv_set("tasks.continuations.v1", "1")
        if skipped_tasks or skipped_approvals:
            log.warning("任务接续迁移：%d 个等重试的任务、%d 张批准卡找不到父运行，已跳过（任务：%s；卡：%s）",
                        len(skipped_tasks), len(skipped_approvals), ",".join(skipped_tasks[:10]), ",".join(skipped_approvals[:10]))
        log.info("任务接续迁移完成（%.1f s）", now() - started_at)

    def _migrate_automation_v1(self) -> bool:
        """一次性规整旧版自动化数据（目标 / 持续推进 / 定时任务 / 运行链 / 审批接续 / 会话关联）。

        硬约束（与 `_migrate_continuations` 同一口径）：只补缺失的链字段，不删除、不改写已有值；
        旧数据缺父运行时记录到 skipped 并跳过，不猜；任何异常整体回滚且不写完成标记（下次启动重试）；
        缺表 / 缺列的旧库形态安全跳过。标记键 `tasks.automation_migration.v1`，值 `{at, counts, skipped}`。
        """
        if self.db.kv_get(AUTOMATION_MIGRATION_KEY):
            return True
        if not self.db.kv_get("tasks.continuations.v1"):
            try:
                self._migrate_continuations()
            except Exception:
                log.warning("自动化数据迁移：接续迁移失败，本次未写完成标记", exc_info=True)
                return False
        skipped: list[dict[str, Any]] = []

        def cols_of(c, table: str) -> set[str]:
            try:
                return {str(r[1]) for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
            except Exception:
                log.warning("自动化数据迁移：读取 %s 表结构失败，按缺表处理", table, exc_info=True)
                return set()

        def rows_of(c, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
            cur = c.execute(sql, args)
            names = [d[0] for d in (cur.description or ())]
            return [dict(zip(names, row)) for row in cur.fetchall()]

        try:
            with self.db.write() as c:
                counts: dict[str, int] = {"root_run_id_filled": 0, "continues_run_id_filled": 0}
                tables = ("goals", "tasks", "task_runs", "goal_loop_runs", "approvals")
                table_cols: dict[str, set[str]] = {}
                for table in tables:
                    cols = cols_of(c, table)
                    table_cols[table] = cols
                    if not cols:
                        skipped.append({"table": table, "reason": "missing_table"})
                        continue
                    counts[table] = int(c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

                tr_cols = table_cols["task_runs"]
                tr_need = {"run_id", "job_id", "trigger", "root_run_id", "continues_run_id"}
                if tr_cols and not tr_need <= tr_cols:
                    skipped.append({"table": "task_runs", "reason": "missing_columns",
                                    "missing": sorted(tr_need - tr_cols)})
                elif tr_cols:
                    has_started = "started_at" in tr_cols
                    select = "SELECT rowid AS _rowid, run_id, job_id, trigger, root_run_id, continues_run_id" + (
                        ", started_at" if has_started else "") + " FROM task_runs ORDER BY rowid"
                    blank_sql = "char(9)||char(10)||char(11)||char(12)||char(13)||' '"
                    root_blank = f"TRIM(COALESCE(root_run_id,''), {blank_sql})=''"
                    cont_blank = f"TRIM(COALESCE(continues_run_id,''), {blank_sql})=''"
                    cont_triggers = ("retry", "failed", "interrupted", "approved")
                    cont_marks = ",".join("?" * len(cont_triggers))
                    for row in rows_of(c, select):
                        run_id, job_id, trigger = row["run_id"], row["job_id"], row["trigger"]
                        root_missing = row["root_run_id"] is None or str(row["root_run_id"]).strip() == ""
                        cont_missing = row["continues_run_id"] is None or str(row["continues_run_id"]).strip() == ""
                        if trigger not in cont_triggers:
                            if root_missing:
                                cur = c.execute(f"UPDATE task_runs SET root_run_id=? WHERE run_id=? AND {root_blank}",
                                                (run_id, run_id))
                                if cur.rowcount > 0:
                                    counts["root_run_id_filled"] += 1
                            continue
                        order = "started_at DESC, rowid DESC" if has_started else "rowid DESC"
                        prev = c.execute(
                            f"SELECT run_id, root_run_id FROM task_runs WHERE job_id=? AND trigger IN ('scheduled',{cont_marks}) "
                            "AND rowid<? ORDER BY " + order + " LIMIT 1",
                            (job_id, *cont_triggers, row["_rowid"]),
                        ).fetchone()
                        if prev is None:
                            if root_missing or cont_missing:
                                skipped.append({"table": "task_runs", "run_id": run_id, "job_id": job_id,
                                                "reason": "parent_missing"})
                            continue
                        prev_root = prev[1] if prev[1] is not None and str(prev[1]).strip() != "" else prev[0]
                        prev_id = prev[0]
                        if root_missing:
                            cur = c.execute(f"UPDATE task_runs SET root_run_id=? WHERE run_id=? AND {root_blank}",
                                            (prev_root, run_id))
                            if cur.rowcount > 0:
                                counts["root_run_id_filled"] += 1
                        if cont_missing:
                            cur = c.execute(f"UPDATE task_runs SET continues_run_id=? WHERE run_id=? AND {cont_blank}",
                                            (prev_id, run_id))
                            if cur.rowcount > 0:
                                counts["continues_run_id_filled"] += 1

                tasks_cols = table_cols["tasks"]
                if "pending_trigger" in tasks_cols:
                    counts["tasks_pending_trigger"] = int(
                        c.execute("SELECT COUNT(*) FROM tasks WHERE pending_trigger IS NOT NULL AND pending_trigger!=''").fetchone()[0])

                approval_cols = table_cols["approvals"]
                if "later" in approval_cols:
                    for row in rows_of(c, "SELECT approval_id, later FROM approvals WHERE later IS NOT NULL AND later!=''"):
                        approval_id = row["approval_id"]
                        try:
                            info = json.loads(row["later"])
                        except (TypeError, ValueError):
                            skipped.append({"table": "approvals", "approval_id": approval_id, "reason": "invalid_later_json"})
                            continue
                        if not isinstance(info, dict):
                            skipped.append({"table": "approvals", "approval_id": approval_id, "reason": "invalid_later_shape"})
                            continue
                        parent_run = info.get("run_id")
                        if parent_run and tr_cols and tr_need <= tr_cols:
                            if isinstance(parent_run, bool) or not isinstance(parent_run, (str, int)):
                                skipped.append({"table": "approvals", "approval_id": approval_id,
                                                "reason": "invalid_later_shape", "run_id": repr(parent_run)[:120]})
                                continue
                            if c.execute("SELECT 1 FROM task_runs WHERE run_id=?", (parent_run,)).fetchone() is None:
                                skipped.append({"table": "approvals", "approval_id": approval_id,
                                                "reason": "later_run_missing", "run_id": str(parent_run)})

                payload = {"at": now(), "counts": counts, "skipped": skipped}
                self.db.kv_set_tx(c, AUTOMATION_MIGRATION_KEY, dumps(payload))
            if skipped:
                log.warning("自动化数据迁移：保留了 %d 条无法自动接续的旧数据（见 %s）", len(skipped), AUTOMATION_MIGRATION_KEY)
            log.info("自动化数据迁移完成：%s", counts)
            return True
        except Exception:  # best-effort: 失败已整体回滚并通过返回值 False / 警告日志暴露，下次启动重试
            log.warning("自动化数据迁移失败，已回滚且未写完成标记（下次启动重试）", exc_info=True)
            return False

    async def run(self, run_id: str) -> dict:
        """执行一条已领取的运行；所有来源共用等待、优先队列与执行位。
        同一 run_id 在本进程内只有一个启动 owner（run_tasks 里登记的唯一协程，登记在第一个 await 之前）：后来的调用只
        await shield(owner) 并返回，不取准入票、不取执行资源、不做任何清理；同一个协程再进来明确拒绝，不递归开跑。
        持久执行资格由 _start 在同一次写事务里按运行行与链根取消意图判：只有把 queued 改成 running 且命中 1 行的 owner 才真正开跑。"""
        self._bind_loop()
        row = self.db.one("SELECT * FROM task_runs WHERE run_id=?", (run_id,))
        if row is None:
            raise KeyError(run_id)
        owner = self.run_tasks.get(run_id)
        if owner is not None:
            if owner is asyncio.current_task():
                raise RuntimeError(f"run {run_id} 在这次启动里已经跑着（不递归开跑）")
            return await asyncio.shield(owner)
        if row["status"] == "cancelled":
            return row
        if row["status"] != "queued":
            raise RuntimeError(f"run {run_id} is {row['status']}")
        task = self.get(row["job_id"])  # 取任务、算执行位都是同步的：登记 owner 之前不 await
        mine = Scheduler.yields(task)
        slot = self.slot_for(task, run_id)
        gate = gate_of(self.app)
        if task["kind"] == "ingest" and task["prompt"] == "media_text":
            gate = None
        gkey = f"sched:{task['job_id']}"
        token = None
        began = False
        self.run_tasks[run_id] = asyncio.current_task()  # 唯一 owner：登记在第一个 await 之前
        try:
            marks_pam_owned_work = mine and row["trigger"] != "manual"  # 手动跑的沿用调用方设好的归属：他自己点的整理（imports._consolidate asked）不能被标成 Familiar 自己的闲时活
            with self.app.background.own(f"job:{task['kind']}") if marks_pam_owned_work else contextlib.nullcontext():
                if mine and row["trigger"] != "manual":
                    await self.app.background.wait_clear()
                self._ready[run_id] = slot.resource_id
                self._wake_changed()
                while True:
                    self._changed.clear()
                    if not self._still_queued(run_id):
                        return self.db.one("SELECT * FROM task_runs WHERE run_id=?", (run_id,))
                    candidates = self.db.all("SELECT r.* FROM task_runs r WHERE r.status='queued' AND r.ready_at<=?"
                                             " AND NOT EXISTS(SELECT 1 FROM task_runs busy WHERE busy.job_id=r.job_id AND busy.status='running')"
                                             " ORDER BY (r.trigger='manual') DESC,r.started_at,r.rowid", (now(),))
                    first = next((r["run_id"] for r in candidates
                                  if self._ready.get(r["run_id"]) == slot.resource_id
                                  or (r["trigger"] == "manual" and Scheduler.yields(self.get(r["job_id"])) == mine)), None)
                    if first == run_id and gkey not in self._starting and self.quota.has_room(slot.resource_id):
                        notifications = []
                        self._starting.add(gkey)
                        try:
                            await slot.acquire()
                            # 先拿到执行位再向任务闸门要票：不能持有 task_gate 的票等 slot.acquire（会占着在办名额空等，甚至互锁）。
                            if gate is not None:
                                async with offload_saves():
                                    await gate.admit("scheduled", gkey, str(task["title"])[:60], rank="delegated" if row["trigger"] == "manual" or task.get("remind") is not None or is_reminder(task) else None)
                                    # 已获准的这一层登记下自己这张：手动和计划同池排队时共用 sched:<job_id> 这张票，
                                    # 谁先退出都不能把另一层（已经获准、还没开跑）的票一起放掉
                                    self._gate_users.setdefault(gkey, set()).add(run_id)
                            started, cancelled = await self._settled(write_off_loop(self._start, run_id, _defer=notifications))
                        finally:
                            self._starting.discard(gkey)
                            self._wake_changed()
                        if not started:
                            await self._notify_committed(notifications)
                            if cancelled is not None:
                                raise cancelled
                            return self.db.one("SELECT * FROM task_runs WHERE run_id=?", (run_id,))
                        break
                    await self._changed.wait()
                self._ready.pop(run_id, None)
                self._wake_changed()
                token = run_center.SLOT.set(slot)
                _, interrupted = await self._settled(self._started(task["job_id"], run_id, row["trigger"]))
                began = True
                with model_gate.task_scope(gkey):
                    if cancelled or interrupted:
                        return await self._perform(row, cancelled or interrupted)
                    return await self._perform(row)
        except asyncio.CancelledError:
            if not began and run_id in self.user_stopped:
                await self._settled(write_off_loop(self._stop_queued, run_id))
            raise
        finally:
            self._ready.pop(run_id, None)
            if token is not None:
                run_center.SLOT.reset(token)
            slot.release()  # 只还这一次启动实际拿到的那张执行资源票
            try:
                if gate is not None:
                    async with offload_saves():
                        self._release_gate(gate, gkey, run_id)
            finally:
                if self.run_tasks.get(run_id) is asyncio.current_task():
                    self.run_tasks.pop(run_id, None)
                self._wake_changed()

    async def _started(self, jid, rid, trigger):
        async with offload_saves():
            self._book_run(jid, True)
        await self.bus.emit_async(TASKS_UPDATED, {"job_id": jid, "run_id": rid, "change": "run_started", "trigger": trigger})

    def _stop_queued(self, run_id):
        with self.db.write() as conn:
            conn.execute("UPDATE task_runs SET status='cancelled',reason_code='stopped',error='stopped',finished_at=? "
                         "WHERE run_id=? AND status='queued'", (now(), run_id))

    def _release_gate(self, gate: Any, gkey: str, run_id: str) -> None:
        """执行体退出时还准入票：票归这一次执行，不归任务这个聚合名。
        同一任务手动 / 计划两次运行共用一张 sched:<job_id> 的票时，只有最后一个退出（集合空了）才真的 release——
        先前退出的那次放掉它，已经获准、还没开跑的另一次就会带着一张不存在的票开跑，闸门的在办计数从此少一份。"""
        users = self._gate_users.get(gkey)
        if users is None:
            return
        users.discard(run_id)
        if users:
            return
        self._gate_users.pop(gkey, None)
        gate.release(gkey)

    def _still_queued(self, run_id: str) -> bool:
        """这次运行还在排队、且没有被用户停掉（等待期间的快路判断；拿资格仍由 _start 在同一事务里裁定）。"""
        row = self.db.one("SELECT r.status AS status, root.cancel_requested_at AS cancelled FROM task_runs r"
                          " LEFT JOIN task_runs root ON root.run_id=COALESCE(r.root_run_id, r.run_id) WHERE r.run_id=?", (run_id,))
        return row is not None and row["status"] == "queued" and row["cancelled"] is None

    def _start(self, run_id: str, *, _defer=None) -> bool:
        """取得开跑资格的唯一入口：在 DB.write 的同一次事务里重读这次运行与链根取消意图，
        只有仍是 queued、链根没被用户取消、且条件 UPDATE 命中 1 行的 owner 拿到资格（行数 0 就退出，不进入 _perform）。"""
        t = now()
        with self.db.write() as c:
            row = c.execute("SELECT * FROM task_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None or row["status"] != "queued":
                return False
            if self._cancelled_at(c, self._root_of(row)) is not None:  # 已经取消：按 owner 的结束入口收尾，不假称开跑
                self._finish(self.get(row["job_id"]), run_id, row["trigger"], "cancelled", "", "stopped", None, _defer=_defer)
                return False
            if c.execute("UPDATE task_runs SET status='running', started_at=? WHERE run_id=? AND status='queued'",
                         (t, run_id)).rowcount != 1:
                return False
            # 只清上次留下的请求。开跑提交后收到的结束请求属于这次，不能等到 _perform 再清。
            c.execute("UPDATE tasks SET finish_requested=NULL WHERE job_id=? AND finish_requested IS NOT NULL", (row["job_id"],))
            return True

    def _consume_pause(self, rid: str, exc: asyncio.CancelledError) -> bool:
        owner = asyncio.current_task()
        if (exc.args != (_PAUSE_CANCEL,) or owner is None or owner.cancelling() != 1
                or rid in self.user_stopped or self.stopping):
            return False
        owner.uncancel()
        return True

    async def _perform(self, row: dict, cancelled=None) -> dict:
        rid, job_id, trigger, scheduled_for = row["run_id"], row["job_id"], row["trigger"], row["scheduled_for"]
        task = self.get(job_id)
        status, result, error, msg_id = "succeeded", "", None, None
        if (me := asyncio.current_task()) is not None:
            self.live[job_id] = me
        parked = False
        try:
            if cancelled is not None:
                raise cancelled
            timeout = design.policy("goals").get("tasks.run_timeout_s", 1800)
            with switches.scope(switches.job_feature(job_id, task["kind"], task.get("created_by"))):  # 跑到一半总开关关了：下一步前停（SwitchedOff）
                result, msg_id = await _within_run(self._execute(task, trigger, rid, scheduled_for), timeout=timeout)
            if isinstance(result, PhoneWait):
                parked = True
                self._park(rid)
            elif isinstance(result, Quiet):
                status, result = QUIET, str(result)
        except asyncio.TimeoutError:
            status, error = "timeout", "timeout"
            log.warning("task %s timed out", job_id)
        except Halted:  # 管线的模型调用碰上总暂停（background.model_call）：这次收工，恢复后接着跑
            status, error = "cancelled", PAUSED
        except asyncio.CancelledError as exc:
            if self._consume_pause(rid, exc):
                status, error = "cancelled", PAUSED
            else:
                status, error = "cancelled", self._halted.pop(job_id, None) or ("stopped" if rid in self.user_stopped else "cancelled")
                raise
        except _TurnInterrupted:
            status, error = "cancelled", "interrupted"
            log.info("task %s 因重启中断，等待下次启动接续", job_id)
        except switches.SwitchedOff as e:  # 跑到一半总开关关了：记「没事可做」，不算失败、不重试
            status, result = QUIET, dumps({"skipped": f"features.{e.feature} = false"})
            log.info("task %s 停下：总开关 features.%s 关了", job_id, e.feature)
        except Exception as e:
            if (shutdown.stopping() or self.stopping) and getattr(e, "cancelled", False):
                status, error = "cancelled", "interrupted"
                log.info("task %s 因关停中断：%s", job_id, e)
            else:
                status, error = "failed", f"{type(e).__name__}: {e}"[:1000]
                from ..jobs.pipeline import StepError

                if isinstance(e, StepError):
                    log.warning("task %s failed (%s)", job_id, e)
                else:
                    log.exception("task %s failed", job_id)
        finally:
            if error:
                # 这次运行开的后台管线（heartbeat / proactive / memory …的 Workflow）在模型抛错时没走到 end()：
                # 一起记 failed，不然 workflow_runs 永远 running（F92）。feed / ideas 自己已收尾，重复调用无副作用
                from ..jobs.pipeline import fail_running
                fail_running(error, self.app)
            if self.live.get(job_id) is asyncio.current_task():
                self.live.pop(job_id, None)
            if not parked:
                sid = self._drop_wait(rid)
                await self._finish_async(task, rid, trigger, status, result, error, msg_id,
                                         phoned=bool(sid and phone_tasks.dispatched(self.app, sid)))
        return self.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))

    def late_by(self, trigger: str, scheduled_for: float | None) -> float:
        """这次比原定时间晚了多少秒（Core 停着、重启打断后补跑，DEC-31）；没晚过 tasks.late_note_after_s 记 0。手动运行不算晚。"""
        if trigger == "manual" or not scheduled_for:
            return 0.0
        d = now() - scheduled_for
        return d if d >= float(design.policy("goals").get("tasks.late_note_after_s", 300)) else 0.0

    def _late_note(self, scheduled_for: float, late: float, lang: str) -> str:
        at = datetime.fromtimestamp(scheduled_for, tz=self.tz)
        day = "" if at.date() == datetime.now(self.tz).date() else at.strftime("%m-%d ")
        m = int(late // 60)
        if lang == "en":
            dur = f"{m} min" if m < 60 else f"{m // 60} h" if m < 1440 else f"{m // 1440} d"
            return f"(This was due at {day}{at:%H:%M}; it's {dur} late.)"
        dur = f"{m} 分钟" if m < 60 else f"约 {m // 60} 小时" if m < 1440 else f"约 {m // 1440} 天"
        return f"（本该 {day}{at:%H:%M} 提醒你，晚了{dur}。）"

    def _remind_meta(self, task: dict, run_id: str | None, text: str) -> dict:
        """提醒任务的结果：按「你要的提醒」推到手机和电脑（push asked，每次运行推一次），通知标题写「提醒」、正文就是提醒的事。"""
        from ..chat.presentations import reminder_line

        return {"notify_kind": "reminder", "notify_text": reminder_line(text), "push_cls": "asked", "push_key": f"run:{run_id or task['job_id']}"}

    def _once_at(self, schedule_key: str) -> datetime | None:
        """一次性任务钉住的那一刻（runonce 建时已 pin 时区）；不是一次性的返回 None。"""
        if sch.parse(schedule_key)[0] != "runonce":
            return None
        return sch.next_run(schedule_key, datetime.fromtimestamp(0, self.tz), tz=self.tz, _validate=True)

    def _zone_note(self, task: dict, text: str) -> str:
        """一次性提醒建的时候和现在不在一个时区：建的那一刻照响，正文写明是哪里的几点（R3-29，location.reminder_note）。"""
        due = self._once_at(task["schedule_key"])
        if due is None:
            return text
        from ..base import location

        note = location.reminder_note(self.app, task, due)
        if note and i18n.effective(self.app) == "en":
            original = due.astimezone(location._zone(task.get("timezone")) or due.tzinfo)
            zone = getattr(original.tzinfo, "key", "")
            place = zone.rsplit("/", 1)[-1].replace("_", " ") if zone else original.tzname()
            note = f"(Originally set for {original:%H:%M} {place} time)"
        return f"{text}\n\n{note}" if note else text

    # ---------- 派了手机任务的运行：先结束这一轮，手机结果回来接着做（T-034） ----------
    def _wait_of(self, rid: str) -> tuple[str, dict] | tuple[None, None]:
        for sid, w in self.phone_waits.items():
            if w["rid"] == rid:
                return sid, w
        return None, None

    def _drop_wait(self, rid: str) -> str | None:
        sid, _ = self._wait_of(rid)
        if sid:
            self.phone_waits.pop(sid, None)
        return sid

    def _park(self, rid: str) -> None:
        sid, w = self._wait_of(rid)
        if not w:
            return
        w["parked"], w["resuming"] = True, False
        if handoff.source(self.app, "phone").undelivered(sid):  # 回合结束前后已经回来的
            self._spawn_resume(sid)

    def phone_back(self, sid: str) -> bool:
        """agent.recovery.handoff_ready 转来的：这个运行会话的手机任务有结果了。是在等的运行 → 接着做（还在跑那一轮就留给它，回合里会读到）、返回 True；
        不是（Core 重启后接回的）返回 False，照旧当隐藏消息放进会话。"""
        w = self.phone_waits.get(sid)
        if w is None:
            return False
        if w["parked"] and not w["resuming"]:
            self._spawn_resume(sid)
        return True

    def _spawn_resume(self, sid: str) -> None:
        self.phone_waits[sid]["resuming"] = True
        bg.spawn(self._resume(sid), name="tasks.resume")

    async def _resume(self, sid: str) -> None:
        w = self.phone_waits[sid]
        try:
            task = self.get(w["job_id"])
        except KeyError:  # 任务删了（删除时已停下它的手机任务）
            self.phone_waits.pop(sid, None)
            return
        slot = self.slot_for(task, f"{w['rid']}:phone:{w['rounds'] + 1}")
        await slot.acquire()
        token = run_center.SLOT.set(slot)
        status, result, error, msg_id, parked = "succeeded", "", None, None, False
        try:
            phones = handoff.source(self.app, "phone")
            items = phones.undelivered(sid)
            if not items:
                parked = True
                w["resuming"] = False
                return
            for i in items:
                phones.mark(i["id"])
            w["rounds"] += 1
            text = "\n\n".join(phones.text(i) for i in items) + "\n\n" + prompts.load("task_run_phone_back").strip()
            timeout = design.policy("goals").get("tasks.run_timeout_s", 1800)
            turn = await _within_run(self._turn(task, sid, text, w["rules"], hidden=True), timeout=timeout)
            result, msg_id = self._conclude(task, sid, w["rid"], turn, w["once"], w["rounds"] < PHONE_ROUNDS)
            if isinstance(result, PhoneWait):
                parked = True
                w["resuming"] = False
                if phones.undelivered(sid):
                    self._spawn_resume(sid)
            elif isinstance(result, Quiet):
                status, result = QUIET, str(result)
        except asyncio.TimeoutError:
            status, error = "timeout", "timeout"
            log.warning("task %s timed out (phone continuation)", task["job_id"])
        except asyncio.CancelledError:
            status, error = "cancelled", "cancelled"
            raise
        except Exception as e:
            status, error = "failed", f"{type(e).__name__}: {e}"[:1000]
            log.exception("task %s failed (phone continuation)", task["job_id"])
        finally:
            run_center.SLOT.reset(token)
            slot.release()
            if not parked:
                self.phone_waits.pop(sid, None)
                self._finish(task, w["rid"], w["trigger"], status, result, error, msg_id, phoned=True)

    # ---------- 「待你批准」的卡被批准了：在那次运行的会话里接着做那一步（R-03） ----------
    def resume_approved(self) -> int:
        """定时任务的审批等满没人批、留成「待你批准」（sentinel.park），用户之后批准了：取走、起一轮接着做。
        每拍调一次（也在 approval.decide 之后立刻调一次）：不论是端上、命令行还是重启前批的都接得住；执行器原子消费保证一张卡只执行一次。"""
        n = 0
        for row in self.app.sentinel.resumable():
            aid = row["approval_id"]
            if aid in self._approval_running:
                continue
            self._approval_running.add(aid)
            task = bg.spawn(self._resume_approved(row) if row["job_id"] else self.app.sentinel.resume_request(aid), name="tasks.resume_approved")
            if task is None:
                self._approval_running.discard(aid)
                continue
            task.add_done_callback(lambda _, aid=aid: self._approval_running.discard(aid))
            n += 1
        return n

    async def _resume_approved(self, row: dict) -> None:
        """按原请求编号执行，再把真实结果交给模型继续剩余工作。"""
        aid, sn = row["approval_id"], self.app.sentinel
        try:
            info = json.loads(row.get("later") or "{}")
        except ValueError:
            info = {}
        try:
            task = self.get(row["job_id"])
        except KeyError:  # 任务删了（删任务时已作废它的卡；批准和删除同时到的这一线）
            sn.set_outcome(aid, "failed", "这件任务已经不在了" if i18n.effective(self.app) != "en" else "the task is gone")
            return
        sid = info.get("sid")
        if not sid or not self.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,)):
            sn.set_outcome(aid, "failed", "原执行会话已不存在，请重新确认")
            return
        rules = list(task["acceptance_rules"])
        slot = self.slot_for(task, f"approval:{aid}")
        await slot.acquire()
        token = run_center.SLOT.set(slot)
        try:
            result = await sn.resume_request(aid)
            if result.get("status") == "not_ready":
                return
            text = prompts.render("task_run_approved", request_id=aid, result=result["content"]).strip()
            timeout = design.policy("goals").get("tasks.run_timeout_s", 1800)
            with switches.scope(switches.job_feature(task["job_id"], task["kind"], task.get("created_by"))):
                turn = await asyncio.wait_for(self.app.agent.run_turn(text, session_id=sid, origin="schedule", job_id=task["job_id"], goal_id=task["goal_id"],
                                                                      acceptance_rules=rules, role="tasks", llm_kind="task.schedule", hidden_input=True,
                                                                      tier=DELEGATED if is_reminder(task) else None), timeout=timeout or None)
            self._conclude(task, sid, None, turn, False, False)
        except (asyncio.TimeoutError, switches.SwitchedOff, Halted):
            log.warning("task %s: 批准后接着做没做完（超时或被暂停）", task["job_id"])
            self._tell_approved_failed(task, aid)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("task %s: 批准后接着做出错", task["job_id"])
            self._tell_approved_failed(task, aid)
        finally:
            run_center.SLOT.reset(token)
            slot.release()

    def _tell_approved_failed(self, task: dict, aid: str) -> None:
        """批准后接着做没成：卡上写没做成，并在聊天里照实说一句，不静默消失。"""
        en = i18n.effective(self.app) == "en"
        title = (task["title"] or "").strip()
        text = (f"You approved a step of \"{title}\", but I couldn't finish it just now. It's not done yet." if en
                else f"你批准了「{title}」里停下的那一步，但这次没能做完，那一步还没做成。")
        try:
            self.app.sentinel.set_outcome(aid, "failed")
            self.app.session_store.post_agent_message(self.delivery_session(task), text, meta={"job_id": task["job_id"], "source": "task"})
        except Exception:
            log.exception("task %s: 告诉他没做成也失败了", task["job_id"])

    async def _execute(self, task: dict, trigger: str, run_id: str | None = None, scheduled_for: float | None = None) -> tuple[str, str | None]:
        kind = task["kind"]
        if mid := self.module_of(task):  # 功能模块关着：手动触发也不跑
            return dumps({"skipped": f"modules.{mid} = false"}), None
        fid = switches.job_feature(task["job_id"], kind, task.get("created_by"))
        if switches.off(fid):  # 后台功能总开关关着（policies/features.toml）：手动触发也不跑
            return Quiet(dumps({"skipped": f"features.{fid} = false"})), None
        late = self.late_by(trigger, scheduled_for)
        if kind == "agent" and task.get("remind") == "plain":  # 纯提醒（DEC-32）：到点把原话发出去，不过模型；模型挂着也照发
            text = self._zone_note(task, (task["prompt"] or task["title"] or "").strip())
            if late:
                text += ("\n" if "\n" in text else " ") + self._late_note(scheduled_for, late, i18n.effective(self.app))
            meta = {"job_id": task["job_id"], "run_id": run_id, "source": "task", **self._remind_meta(task, run_id, task["prompt"] or task["title"] or "")}
            return text, self.app.session_store.post_agent_message(self.delivery_session(task), text, meta=meta)
        if kind == "self_update":
            from ..datalife.selfupdate import check

            return dumps(await check(self.app, trigger=trigger)), None
        if kind == "trash_purge":
            return dumps({"purged": self.app.artifacts.purge_expired()}), None
        if kind == "feed":
            r = await (self.app.feed.refresh(trigger) if task["prompt"] == "refresh" else self.app.feed.generate(kind=task["prompt"] or "adhoc", trigger=trigger))
            return dumps(r), None
        if kind == "ideas":
            return dumps(await self.app.ideas.generate(trigger=trigger)), None
        if kind == "memory":
            if task["prompt"] == "review":  # heartbeat-memory-review（memory_review.py）
                return dumps(await self.app.memory_review.run(trigger=trigger)), None
            return dumps(await self.app.memory.consolidate(trigger=trigger)), None
        if kind == "proactive":
            return dumps(await self.app.proactive.tick()), None
        if kind == "heartbeat":
            return dumps(await proactive_ledger.heartbeat(self.app, trigger=trigger)), None
        if kind in ("relationships", "alignment", "studying", "skill_audit", "diary", "quiet_moment", "goals_bookkeeping"):
            return dumps(await getattr(self.app, kind).run(trigger=trigger)), None
        if kind == "memory_portrait":
            res = await self.app.portrait.run(trigger=trigger)
            try:  # 「关于你」跟着夜间画像一起写（每天一次，about_you.py）；它失败不拖垮画像这一项
                res["about_you"] = await self.app.about_you.run(trigger=trigger)
            except Exception as e:
                if type(e).__name__ == "Deferred":
                    raise
                log.exception("about_you failed")
                res["about_you"] = {"outcome": "failed", "summary": str(e)[:200]}
            return dumps(res), None
        if kind == "ingest":
            return dumps(await self.app.ingest.run(task["prompt"], trigger=trigger)), None
        # agent 任务：一轮 agent loop，结果发回创建任务的会话（兜底主聊天）
        rules = list(task["acceptance_rules"])
        if task["goal_id"]:
            g = self.db.one("SELECT acceptance_rules FROM goals WHERE goal_id=?", (task["goal_id"],))
            if g:
                rules += json.loads(g["acceptance_rules"] or "[]")
        # 运行会话是内部会话：sessions.list 不列出（F02），标题只留任务名给运行记录 / CLI 查
        once = sch.parse(task["schedule_key"])[0] == "runonce"
        owner = self.app.background.owner()  # Familiar 自建的跟进：会话记上，暂停时连同它派出去的事一起停
        root = run_ledger.root_of(self.db, run_id)  # 重试链的根：对外动作幂等账按它记（R-04）
        row = self.db.one("SELECT * FROM task_runs WHERE run_id=?", (run_id,)) if run_id else None
        parent = self.db.one("SELECT * FROM task_runs WHERE run_id=?", (row["continues_run_id"],)) if row and row["continues_run_id"] else None
        approval = self.db.one("SELECT * FROM approvals WHERE json_extract(later,'$.continuation_id')=?", (run_id,)) if trigger == "approved" else None
        previous = self.db.one("SELECT session_id FROM sessions WHERE json_extract(context,'$.idem.run')=?", (parent["run_id"],)) if parent else None
        sid = json.loads(approval["later"])["sid"] if approval else previous["session_id"] if previous else None
        context = {"job_id": task["job_id"], "goal_id": task["goal_id"], "trigger": trigger, "once": once,
                   "idem": {"root": root, "run": run_id}, **({OWNER_KEY: owner} if owner else {})}
        if sid:
            self.app.session_store.session_patch(sid, context=dumps(context))
        else:
            sid = self.app.session_store.new_session("task", title=task["title"], parent_id=task["job_id"], context=context)
        retry = run_ledger.retry_brief(self.app, task, root, sid, parent["error"]) if parent and trigger in ("failed", "interrupted") else ""
        if task.get("done_when") or task.get("until_at"):  # 有结束条件：cron 组直接带上，条件达成时 cron.finish 不用先 tool_search
            self.app.tools.load_groups(self.app, sid, ["cron"])
        # 手动「立即运行」（用户刚点的）这一轮不下发 nothing_to_do：每次都要把结果发出去，不按「没到点 / 跟上次一样」静默（冒烟 444565）
        # 系统提示词与 worker 输入统一用中文写，输出语言另由 output_language 指令定（docs/design/goals.md）
        last, last_at = self.last_delivered_at(task["job_id"])
        text = prompts.render("task_run", trigger_label=i18n.t(f"task.trigger.{trigger}", "zh"), prompt=task["prompt"],
                              last_result=last or i18n.t("task.no_last_result", "zh"), last_written=f"（写于 {self._ago(last_at)}）" if last else "",
                              goal=self._goal_brief(task["goal_id"]), until=self._until_brief(task), origin=self._origin_brief(task),
                              late=self._late_brief(scheduled_for, late), last_note=self._note_brief(task["job_id"]))
        if approval:
            card = self.app.sentinel.view(approval).get("card") or {}
            who = card.get("recipient_display") or card.get("recipient") or ""
            text = prompts.render("task_run_approved", tool=approval["tool"], what=f"（{who}）" if who else "").strip()
        if retry:
            text += "\n\n" + retry
        if run_id:
            self.phone_waits[sid] = {"job_id": task["job_id"], "rid": run_id, "trigger": trigger, "rules": rules, "once": once,
                                     "parked": False, "resuming": False, "rounds": 0, "scheduled_for": scheduled_for}
        with ledger.scope(run_id=run_id):  # 这一次运行里所有模型调用（含重试、回退）记同一个 run_id（task_runs.run_id，F-8）
            turn = await self._turn(task, sid, text, rules, hidden=bool(parent))
        return self._conclude(task, sid, run_id, turn, once, bool(run_id))

    async def _turn(self, task: dict, sid: str, text: str, rules: list, *, hidden: bool) -> dict:
        return await self.app.agent.run_turn(text, session_id=sid, origin="schedule", job_id=task["job_id"],
                                             goal_id=task["goal_id"], acceptance_rules=rules, role="tasks", llm_kind="task.schedule",
                                             hidden_input=hidden, tier=DELEGATED if is_reminder(task) else None)

    def _conclude(self, task: dict, sid: str, run_id: str | None, turn: dict, once: bool, may_wait: bool) -> tuple[str, str | None]:
        """一轮跑完：派出去的手机任务还没回来 → PhoneWait（这一轮的话是中间话，不发）；否则按这一轮的结果发给用户。"""
        if may_wait and turn["status"] in ("done", "nothing_to_do", "max_steps") and phone_use.pending(sid):
            return PhoneWait(turn.get("text") or ""), None
        if turn["status"] == "nothing_to_do":  # worker 判断这次没新东西：不发消息，运行记 nothing_to_do
            return Quiet(turn.get("reason") or ""), None
        if turn["status"] == "max_steps":  # 步数用完还在调工具：留下的正文是中间话，不当交付物发出去（GT-W09）
            raise RuntimeError("步数用完，没写出结果")
        if turn["status"] == "interrupted":
            raise _TurnInterrupted()
        if turn["status"] != "done":
            raise RuntimeError(f"agent turn {turn['status']}: {turn.get('error') or ''}")
        result = turn["text"].strip()
        if not result:
            raise RuntimeError("没写出结果")
        target = self.delivery_session(task)
        meta = {"job_id": task["job_id"], "run_id": run_id, "task_session_id": sid, "source": "task"}
        if task.get("remind"):  # 建任务时标了「这是提醒」：推站外（push.py asked）；其余定时任务的结果只在站内（DEC-32，不再猜字眼）
            meta.update(self._remind_meta(task, run_id, result))
            result = self._zone_note(task, result)
        msg_id = self.app.session_store.post_agent_message(target, result, meta=meta)
        self.app.presentations.rehost(sid, target, msg_id)  # 这次运行生成的文件卡跟着结果一起出现在投递的会话里
        return result, msg_id

    def delivery_session(self, task: dict) -> str:
        """结果发到哪个会话（bugs-0.3.7 B3）：创建任务时所在的会话（tasks.session_id，cron.add 写入）仍存在、未归档且是用户看得到的聊天
        → 发回那里；没记（界面 / CLI 建的、旧任务）、已删除、已归档、或是隐藏的内部会话 → 主聊天。"""
        from ..chat.session_store import MAIN, VISIBLE_KINDS

        sid = task.get("session_id")
        if not sid or sid == MAIN:
            return self.app.session_store.main_session_id()
        kinds = ",".join("?" * len(VISIBLE_KINDS))
        if self.db.one(f"SELECT 1 AS x FROM sessions WHERE session_id=? AND archived=0 AND kind IN ({kinds})", (sid, *VISIBLE_KINDS)):
            return sid
        return self.app.session_store.main_session_id()

    def _origin_brief(self, task: dict) -> str:
        """这件事的来路，给 worker 对他说结果时开头交代用（事实按记录给，没有的那一行不出现，不让它编）：他自己建的——什么时候、当时怎么说的；
        还是 Familiar 自己建的跟进——那时看到了什么、哪项功能在哪看到的（建它的那张工作单记下的来路，同主动卡 proactive_exits.from_text）。
        两种都带多久做一次；任务名不给（F02：它标在消息顶上的标签里，正文不照念）。系统内置的任务不带。"""
        by = task.get("created_by") or "user"
        if by not in ("user", "assistant"):
            return ""
        rows = []
        if by == "user":
            head = "这件事怎么来的：他自己建的。\n"
            rows.append(("什么时候建的", self._ago(task.get("created_at"))))
            rows.append(("他当时说的", self._asked_brief(task)))
        else:
            from ..chat import msg_label
            from ..initiative.proactive_exits import from_text

            src = task.get("source")
            src = json.loads(src) if isinstance(src, str) and src else src if isinstance(src, dict) else {}
            frm = msg_label.task_from(self.app, task)  # 和聊天里那条结果顶上标签的「来自」同一份记录
            seen = str(src.get("trigger_summary") or "").strip()
            head = ("这件事怎么来的：你自己建的跟进，他没交代过。" + (f"当时看到的：{seen}\n" if seen else "\n")
                    + (f"来路（哪项功能看到的、在哪、什么时候；没有的那一行就是没有记录）：\n{from_text(frm)}\n" if frm else ""))
            rows.append(("什么时候开始跟的", self._ago(task.get("created_at"))))
        rows.append(("多久做一次", cadence(task.get("schedule_key") or "")))
        return head + "".join(f"- {k}：{v}\n" for k, v in rows if v)

    def _asked_brief(self, task: dict, limit: int = 160) -> str:
        """他建这件事时说的那句话：建任务那一轮里他发的消息（同一个对话里、任务建好之前最近的一条他看得见的消息）。在界面上建的、找不到的为空。"""
        if not task.get("session_id") or not task.get("created_at"):
            return ""
        for r in self.db.all("SELECT content, meta FROM messages WHERE session_id=? AND role='user' AND created_at<=? ORDER BY created_at DESC, rowid DESC LIMIT 5",
                             (task["session_id"], task["created_at"])):
            try:
                hidden = bool(json.loads(r.get("meta") or "{}").get("hidden"))
            except ValueError:
                hidden = False
            text = " ".join((r["content"] or "").split())
            if text and not hidden:
                return f"「{text[:limit]}」"
        return ""

    def _goal_brief(self, goal_id: str | None) -> str:
        """任务属于某个目标时给 worker 的一段（GT-W12）：目标标题、现在的进展与状态，不给 id；worker 的 user_goal.update 只能改这个目标。"""
        if not goal_id:
            return ""
        g = self.db.one("SELECT title, momentum, momentum_status, COALESCE(momentum_at, updated_at) AS at FROM goals WHERE goal_id=?", (goal_id,))
        if not g:
            return ""
        label = {"on_track": "进展顺利", "at_risk": "有风险", "behind": "落后了"}.get(g["momentum_status"], g["momentum_status"] or "")
        return prompts.render("task_run_goal", title=g["title"], momentum=g["momentum"] or "（还没写）", status=label,
                              written=f"（写于 {self._ago(g['at'])}）" if g["momentum"] else "")

    def _ago(self, ts: float | None) -> str:
        """「11-11 09:12，约 9 小时前」：给 worker 看的旧材料写于何时（MEITUAN-RUN-1824 第 15 条：拿早上写的「手机没连上」当现状去推断）。"""
        if not ts:
            return "（不知道什么时候写的）"
        d = max(0.0, now() - ts)
        rel = "刚刚" if d < 120 else f"约 {int(d // 60)} 分钟前" if d < 3600 else f"约 {int(d // 3600)} 小时前" if d < 86400 else f"约 {int(d // 86400)} 天前"
        return f"{datetime.fromtimestamp(ts, tz=self.tz).strftime('%m-%d %H:%M')}，{rel}"

    def _until_brief(self, task: dict) -> str:
        """任务带结束条件时给 worker 的一段（C4，跟一件事）：下次什么时候再看、结束了怎么说、什么时候说，满足就调 cron.finish。
        只有截止时间、没有结束条件的（「每天汇报到月底」）不是在跟一件事，只写截止时间。"""
        if not task.get("done_when") and not task.get("until_at"):
            return ""
        t = now()
        until = left = ""
        if task.get("until_at"):
            until = datetime.fromtimestamp(task["until_at"], tz=self.tz).strftime("%Y-%m-%d %H:%M")
            h = max(0.0, task["until_at"] - t) / 3600
            left = f"还剩 {h / 24:.0f} 天" if h >= 48 else f"还剩 {h:.0f} 小时"
        at = datetime.fromtimestamp(t, tz=self.tz).strftime("%Y-%m-%d %H:%M")
        if not task.get("done_when"):
            return f"这个任务的截止时间：{until}（现在是 {at}，{left}；到了系统自动停，不用你处理）。"
        seen = self.db.one("SELECT COUNT(*) AS n FROM task_runs WHERE job_id=? AND status='succeeded'", (task["job_id"],))["n"]
        return prompts.render("task_run_until", done_when=task["done_when"], now=at, next_run=self._next_brief(task),
                              deadline=f"截止时间 {until}（{left}，到了系统自动停）" if until else "没有截止时间",
                              since=f"{self._ago(task.get('created_at'))}开始跟的，之前看过 {seen} 次")

    def _next_brief(self, task: dict) -> str:
        """给跟进任务的 worker 看「不改的话下次什么时候再看」：它据此判断要不要用 cron.update 改。只给时间，不给 schedule_key（F02：排程不跟着结果走）。
        这次运行还没收尾，next_run_at 还是这次领的那一拍：按 _slot_after 预估收尾后排到哪。"""
        from ..guard.safety import readable_time

        if sch.parse(task["schedule_key"])[0] == "runonce":
            return "这是一次性的，这次跑完就结束"
        t = now()
        planned_at = task.get("next_run_at")
        nxt = self._slot_after(task["schedule_key"], planned_at, t) if planned_at and planned_at <= t else planned_at or self.compute_next(task["schedule_key"], t)
        return f"不改的话下次再看是{readable_time(nxt, self.tz, 'zh')}" if nxt else "没有排下一次"

    def _note_brief(self, job_id: str, limit: int = 3) -> str:
        """最近几次运行各看到了什么（新的在前）：没发消息的带 worker 当时记下的那句（nothing_to_do 的 reason），发了消息的带开头一段。
        这次据此接着判断（上次看到什么、打算什么时候说、是不是一直没动静）。最近几次都发了消息的不带（最新那条在「上次发给用户的结果」里）；
        总开关 / 模块关着记下的跳过标记不算。"""
        rows = self.db.all("SELECT reason_code, result, started_at FROM task_runs WHERE job_id=? AND status='succeeded' ORDER BY started_at DESC LIMIT ?",
                           (job_id, limit))
        lines, noted = [], False
        for r in rows:
            text = " ".join((r["result"] or "").split())
            if r["reason_code"] != QUIET:
                lines.append(f"- {self._ago(r['started_at'])}：发了消息：{text[:100]}")
            elif text and not text.startswith('{"skipped"'):
                lines.append(f"- {self._ago(r['started_at'])}：没发消息，记下的是：{text[:300]}")
                noted = True
        return prompts.render("task_run_note", runs="\n".join(lines)).strip() if noted else ""

    def _late_brief(self, scheduled_for: float | None, late: float) -> str:
        """补跑的这次比原定时间晚了（DEC-31）：告诉 worker 在结果里写明晚了。"""
        if not late or not scheduled_for:
            return ""
        at = datetime.fromtimestamp(scheduled_for, tz=self.tz).strftime("%m-%d %H:%M")
        return f"这次本该在 {at} 运行，Familiar 当时没能按时跑，现在晚了约 {max(1, int(late // 60))} 分钟才补上。结果里用一句话写明晚了、本该什么时候。\n"

    def last_delivered(self, job_id: str) -> str:
        """上一次真正发给用户的结果（截 tasks.last_result_chars），给 worker 判断这次有没有新东西；无事可报的运行不覆盖它。"""
        return self.last_delivered_at(job_id)[0]

    def last_delivered_at(self, job_id: str) -> tuple[str, float | None]:
        """同 last_delivered，另带那次运行的开始时间。"""
        r = self.db.one("SELECT result, started_at FROM task_runs WHERE job_id=? AND message_id IS NOT NULL AND message_id!='' AND status='succeeded'"
                        " ORDER BY started_at DESC LIMIT 1", (job_id,))
        return ((r["result"] or "")[: design.policy("goals").get("tasks.last_result_chars", 1500)], r["started_at"]) if r else ("", None)

    def _emit_run_finished(self, jid: str, rid: str, status: str | None, reason_code: str | None,
                           trigger: str | None, *, off_loop=False, **extra):
        """一次运行结束的事件只从这里发，status（task_runs 的终态词）必填：端上只认它判断成没成，不再猜。
        已经不在跑、状态由别人写的那种收尾传 status=None（只说「这次结束了」）。"""
        payload = {"job_id": jid, "run_id": rid, "change": "run_finished", "status": status,
                   "reason_code": reason_code or None, "trigger": trigger, **extra}
        if off_loop:
            return self.bus.emit_async(TASKS_UPDATED, payload)
        self.bus.emit(TASKS_UPDATED, payload)

    async def _finish_async(self, *args, **kwargs) -> None:
        """工作线程只做事务。即使等待时被取消，也要等提交并在原循环按序通知，再传播取消。"""
        notifications: list[Callable] = []
        _, cancelled = await self._settled(write_off_loop(self._finish, *args, **kwargs, _defer=notifications))
        await self._notify_committed(notifications)
        if cancelled is not None:
            raise cancelled

    @staticmethod
    async def _settled(coro):
        worker = asyncio.create_task(coro)
        cancelled = None
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError as exc:
                cancelled = exc
        return worker.result(), cancelled

    async def _notify_committed(self, notifications):
        cancelled = None
        for notify in notifications:
            try:
                async with offload_saves():
                    event = notify()
            except asyncio.CancelledError as exc:
                cancelled = exc
            if asyncio.iscoroutine(event):
                _, interrupted = await self._settled(event)
                cancelled = cancelled or interrupted
        if cancelled is not None:
            raise cancelled

    def _finish(self, task: dict, rid: str, trigger: str, status: str, result: str, error: str | None, msg_id: str | None,
                phoned: bool = False, _defer: list[Callable] | None = None, *, queued_only: bool = False) -> None:
        """phoned：这次运行派过手机任务。超时 / 失败也不自动整件重做（手机上可能已经对外做出去了，N-C2-03），照排程等下一次。
        超时（timeout）同样不自动重试（R-04：超时多半是确定性的，同一件事同样慢，再来一次只是白烧一轮算力；tasks.retry_on_timeout = true 才恢复旧行为）。
        failed 的重试是接着做：_execute 在 trigger=retry 时带上次做到哪，对外动作走 run_ledger 幂等账，不重复。"""
        jid = task["job_id"]
        t = now()
        gave_up = False
        with self.db.write() as c:
            run_row = c.execute("SELECT * FROM task_runs WHERE run_id=?", (rid,)).fetchone()
            if run_row is None or (queued_only and run_row["status"] != "queued"):
                return
            if run_row["finished_at"] is not None:
                return  # 这一次的结束结果已经提交过（重复取消、迟到回调、重复收尾）：不再改写
            if self._cancelled_at(c, self._root_of(run_row)) is not None and (status != "cancelled" or error == PAUSED):
                # 用户取消优先于迟到的结果：只提交一次 cancelled，不把取消中的这次记成成功（已经发出去的交付物仍留 message_id）
                status, result, error = "cancelled", "", "stopped"
            retries = max(0, run_row["attempt"] - 1)
            max_retries = design.policy("goals").get("tasks.max_retries", MAX_RETRIES)
            root = c.execute("SELECT trigger FROM task_runs WHERE run_id=?", (run_row["root_run_id"],)).fetchone()
            manual_chain = (root["trigger"] if root is not None else None) == "manual"
            word, code = vocab.convert("task_runs", status)  # 内部结局词（timeout / nothing_to_do）落库成统一词 + 原因码
            if not code and word in (vocab.R.FAILED, vocab.R.CANCELLED):
                code = error or ("error" if word == vocab.R.FAILED else "cancelled")
            c.execute("UPDATE task_runs SET status=?, reason_code=?, result=?, error=?, message_id=?, finished_at=? WHERE run_id=?",
                      (word, code or None, result[:20000], error, msg_id, t, rid))
            row = c.execute("SELECT enabled FROM tasks WHERE job_id=?", (jid,)).fetchone()
            if row and trigger != PROBE:
                nxt = self._schedule_after_run(c, jid, run_row["scheduled_for"], t, shifts_schedule=not manual_chain and trigger != "manual")
            if row and error == PAUSED:  # 总暂停停下的：下次时间排到现在（暂停期间不认领），恢复后的下一拍接着跑；不算失败、不动重试次数，不受失败重试上限限制
                self.add_continuation(rid, "interrupted", ready_at=t, _defer=_defer)
            elif row and trigger == PROBE:
                self._finish_probe(c, task, status in ("succeeded", QUIET), t)
            elif row and trigger != "manual" and status == "cancelled" and (self.stopping or shutdown.stopping()) and task["kind"] == "agent" and retries < max_retries:
                # Core 正在关停把这次掐了：按原定时间留着，下次启动补跑一次（一次性提醒不能就此记成跑完，G-D09-01、DEC-31）
                self.add_continuation(rid, "interrupted", ready_at=t, _defer=_defer)
            elif row and not manual_chain and trigger != "manual" and not c.execute("SELECT 1 FROM approvals WHERE status='pending' AND json_extract(later,'$.run_id')=? AND json_extract(later,'$.parked_at') IS NOT NULL", (rid,)).fetchone():  # 手动运行不动排程，也不改暂停状态（C2）
                pol = design.policy("goals")
                bad = status in ("failed", "timeout")
                root = run_ledger.root_of(self.db, rid) or rid  # 旧运行行没记链根：它自己就是根
                pending_action = any(r.get("pending") and r.get("run") == rid for r in run_ledger._chain(self.db, root))
                no_redo = phoned or pending_action or (status == "timeout" and not pol.get("tasks.retry_on_timeout", False))  # 不自动重跑：派过手机 / 动作待确认 / 超时
                gave_up = bad and task.get("remind") is not None and (no_redo or retries >= max_retries)
                if bad and not no_redo and retries < max_retries:
                    delay = pol.get("tasks.retry_base_delay_s", 60) * (2 ** retries)
                    self.add_continuation(rid, "failed", ready_at=t + delay, _defer=_defer)
                else:
                    enabled = row[0] if nxt else DONE  # 运行中被用户暂停的保持暂停；一次性任务跑完记 DONE
                    n_fail = pol.get("tasks.auto_pause_after_failures", 3)
                    reason = None
                    if bad and enabled == 1 and n_fail and task["kind"] not in INTERNAL_KINDS and self._failed_streak(c, jid, n_fail):
                        # 连续 n 次计划运行都失败（重试也用完）：自动暂停（G2）。内置后台作业不自动暂停（界面看不到也恢复不了），照常按计划重跑
                        enabled, reason = 0, "failures"
                    if reason:  # 暂停期间 next_run_at = 下次试运行时间；probe_interval_s / probe_max 为 0 = 不试运行，只能手动恢复
                        nxt = self._probe_next(t, 0)
                    c.execute("UPDATE tasks SET retry_count=0, next_run_at=?, enabled=?, updated_at=?"
                              + (", paused_reason=?" if reason else "") + " WHERE job_id=?", (nxt, enabled, t, *((reason,) if reason else ()), jid))
            continuing = c.execute("SELECT 1 FROM task_runs WHERE continues_run_id=? AND status='queued'", (rid,)).fetchone()
            waiting_approval = c.execute("SELECT 1 FROM approvals WHERE status='pending' AND json_extract(later,'$.run_id')=? AND json_extract(later,'$.parked_at') IS NOT NULL", (rid,)).fetchone()
            ended = self._settle_end(c, jid, status, t) if row and not continuing and not waiting_approval else None
            if ended is None and status not in ("succeeded", QUIET):  # 这次没送达：worker 的结束请求作废，下次重新判断（不因为排了重试就留着）
                c.execute("UPDATE tasks SET finish_requested=NULL WHERE job_id=? AND finish_requested IS NOT NULL", (jid,))
        notify = partial(self._finished, task, rid, trigger, status, msg_id, gave_up, word, code, ended, off_loop=_defer is not None)
        if _defer is None:
            notify()
        else:
            _defer.append(notify)

    def _finished(self, task, rid, trigger, status, msg_id, gave_up, word, code, ended, *, off_loop=False):
        jid = task["job_id"]
        self._wake_changed()
        self._book_run(jid, False)  # 这一次跑完：登记表那一件收工（native 自己写库，所以放在事务外）
        if trigger == "approved" and status not in ("succeeded", QUIET):
            approval = self.db.one("SELECT approval_id FROM approvals WHERE json_extract(later,'$.continuation_id')=?", (rid,))
            if approval:
                self._tell_approved_failed(task, approval["approval_id"])
        if gave_up:
            msg_id = self._tell_failed(task, rid, status) or msg_id
        return self._emit_run_finished(jid, rid, word, code, trigger, off_loop=off_loop, message_id=msg_id, **({"finished_reason": ended} if ended else {}))

    def _tell_failed(self, task: dict, rid: str, status: str) -> str | None:
        """提醒任务重试用完还是没成（模型挂了、超时）：照实告诉他，按「你要的提醒」推一次，不静默消失（G-D16-03）。"""
        en = i18n.effective(self.app) == "en"
        title = (task["title"] or "").strip()
        why = ("it timed out" if status == "timeout" else "it failed, and retrying didn't help") if en else ("超时了" if status == "timeout" else "出错了，重试也没成")
        text = (f"This reminder was due but I couldn't get it done: {title} ({why}). Please keep an eye on it yourself." if en
                else f"到点该提醒你：{title}。这次没办成（{why}），你自己留意一下。")
        try:
            return self.app.session_store.post_agent_message(self.delivery_session(task), text, meta={
                "job_id": task["job_id"], "run_id": rid, "source": "task", "notify_kind": "reminder", "notify_text": text,
                "push_cls": "asked", "push_key": f"fail:{rid}"})
        except Exception:  # 发不出去也不挡运行收尾
            log.exception("提醒任务 %s 没成，告诉他也失败了", task["job_id"])
            return None

    def _schedule_after_run(self, c, jid: str, planned_at: float | None, t: float, *, shifts_schedule: bool) -> float | None:
        """一次运行收尾后「下次几点」的唯一入口：领取不排下一次、执行端只报结果，这里按任务此刻的配置定下次时间并写回，返回它。
        shifts_schedule=False（手动「现在跑」）：不动周期排程，原样返回排着的那次。
        next_run_at 已不是这次领的那一拍（运行中改了排程、恢复、重新定点、顺延…）：以现在的安排为准，不拿领取时的旧值覆盖。"""
        schedule_key, current_next = c.execute("SELECT schedule_key, next_run_at FROM tasks WHERE job_id=?", (jid,)).fetchone()
        if not shifts_schedule or planned_at is None or current_next != planned_at:
            return current_next
        following = self._slot_after(schedule_key, planned_at, t)
        c.execute("UPDATE tasks SET next_run_at=?, updated_at=? WHERE job_id=?", (following, t, jid))
        return following

    def _slot_after(self, schedule_key: str, planned_at: float, t: float) -> float | None:
        """计划那一拍跑完后的下一拍（G-D09-27，照 cron 惯例锚定计划时刻）：一次性的没有下一拍；「每隔 N」从这次本该跑的时刻往后排，不随运行时长后移，
        跑得太久越过了一个或几个点只补一次（排到越过的最后一个点，调度器马上跑），之后接着原来的节拍。重试接着的那次沿用它那一拍。
        按钟点的写法（每天 / 每周几点…）本来就落在固定钟点上，从现在算。"""
        try:
            kind, spec = sch.parse(schedule_key)
        except ValueError:
            return self.compute_next(schedule_key, t)
        if kind == "runonce":
            return None
        if kind != "interval":
            return self.compute_next(schedule_key, t)
        slot = self.compute_next(schedule_key, planned_at)
        if slot is None or slot > t:
            return slot
        count, unit = sch.interval_parts(spec)
        if unit != "d":  # 越过了：走到越过的最后一个点（小时以下按真实时长，直接算）
            gap = count * sch.UNIT_S[unit]
            return planned_at + gap * ((t - planned_at) // gap)
        for _ in range(1000):
            following = self.compute_next(schedule_key, slot)
            if following is None or following > t:
                return slot
            slot = following
        return self.compute_next(schedule_key, t)

    @staticmethod
    def _settle_end(c, jid: str, status: str, t: float) -> str | None:
        """这次运行收尾后看结束条件（C4）：worker 调过 cron.finish 且这次结果已送达（或确实无事可报）→ condition_met；
        到了截止时间、或下次运行已在截止之后 → deadline。结束 = enabled=-1、不再触发，列表里显示「已完成」。送达失败的 finish 请求作废，下次重新判断。"""
        en, nxt, req, until = c.execute("SELECT enabled, next_run_at, finish_requested, until_at FROM tasks WHERE job_id=?", (jid,)).fetchone()
        why = None
        if req and status in ("succeeded", QUIET):
            why = "condition_met"
        elif en >= 0 and until and (until <= t or (nxt is not None and nxt > until)):
            why = "deadline"
        if req and not why:
            c.execute("UPDATE tasks SET finish_requested=NULL WHERE job_id=?", (jid,))
        if why:
            c.execute("UPDATE tasks SET enabled=?, next_run_at=NULL, retry_count=0, finish_requested=NULL, finished_reason=?,"
                      " finished_at=?, updated_at=? WHERE job_id=?", (DONE, why, t, t, jid))
        return why

    def _finish_probe(self, c, task: dict, ok: bool, t: float) -> None:
        """dependency_probe 跑完（G2）：仍是自动暂停才处理（期间用户动过开关就不管）。成功 → 恢复，从现在重算下次运行，连续失败重新计数；
        失败 → 没到 tasks.probe_max 次就再排一次试运行，到了就停止（next_run_at 置空），等用户手动恢复。试运行不走重试。"""
        jid = task["job_id"]
        cur = c.execute("SELECT enabled, paused_reason FROM tasks WHERE job_id=?", (jid,)).fetchone()
        if not cur or cur[0] != 0 or cur[1] != "failures":
            return
        if ok:
            nxt = self.compute_next(task["schedule_key"], t)
            c.execute("UPDATE tasks SET enabled=?, next_run_at=?, retry_count=0, paused_reason=NULL, streak_from=?, updated_at=?"
                      " WHERE job_id=?", (1 if nxt else DONE, nxt, t, t, jid))
            return
        nxt = self._probe_next(t, self._probes_since_pause(c, jid))
        c.execute("UPDATE tasks SET next_run_at=?, updated_at=? WHERE job_id=?", (nxt, t, jid))

    @staticmethod
    def _probe_next(t: float, done: int) -> float | None:
        """已试运行 done 次后的下次试运行时间；关了试运行（interval 或 max 为 0）或到了上限 → None（G2）。"""
        pol = design.policy("goals")
        gap, cap = pol.get("tasks.probe_interval_s", 21600), pol.get("tasks.probe_max", 4)
        return t + gap if gap and cap and done < cap else None

    @staticmethod
    def _probes_since_pause(c, jid: str) -> int:
        """这次自动暂停之后试运行了几次：从最后一次计划运行 / 重试（暂停就是它触发的）往后数；暂停期间的手动运行不重置次数。"""
        return c.execute("SELECT COUNT(*) FROM task_runs WHERE job_id=? AND trigger=? AND started_at>=COALESCE("
                         "(SELECT MAX(started_at) FROM task_runs WHERE job_id=? AND trigger IN ('scheduled', 'failed', 'interrupted', 'approved')), 0)",
                         (jid, PROBE, jid)).fetchone()[0]

    def due_probes(self, at: float | None = None) -> list[dict]:
        """连续失败自动暂停、到了探测时间的任务（G2）：调度器用 trigger=dependency_probe 跑一次。"""
        return self._module_on(self.db.all("SELECT * FROM tasks WHERE enabled=0 AND paused_reason='failures' AND next_run_at IS NOT NULL AND next_run_at<=?"
                                           " ORDER BY next_run_at", (at or _sched_now(),)))

    @staticmethod
    def _failed_streak(c, jid: str, n: int) -> bool:
        """上次恢复以来，最近 n 次计划运行（不算手动、试运行）是否都以失败 / 超时告终（每次的最后一次重试代表这次的结果）。"""
        since = (c.execute("SELECT streak_from FROM tasks WHERE job_id=?", (jid,)).fetchone() or (None,))[0] or 0  # 恢复之前的失败不算（G2）
        rows = c.execute("SELECT r.status FROM task_runs r JOIN task_runs root ON root.run_id=r.root_run_id"
                         " WHERE r.job_id=? AND root.trigger='scheduled' AND root.started_at>=?"
                         " AND NOT EXISTS(SELECT 1 FROM task_runs child WHERE child.continues_run_id=r.run_id)"
                         " ORDER BY root.started_at DESC,root.rowid DESC LIMIT ?", (jid, since, n)).fetchall()
        return len(rows) == n and all(r[0] in ("failed", "cancelled") for r in rows)

    def due(self, at: float | None = None) -> list[dict]:
        return self._module_on(self.db.all("SELECT * FROM tasks WHERE enabled=1 AND next_run_at IS NOT NULL AND next_run_at<=? ORDER BY next_run_at", (at or _sched_now(),)))


class Scheduler:
    """`pam daemon`：轮询到期任务；同一任务已有排队 / 在跑的运行就不再领（claim_run 查重），下次时间等这次收尾再算。"""

    def __init__(self, app: "App", db: "DB", cfg: "Config", concurrency: int | None = None):
        self.app = app
        self.db, self.cfg = db, cfg
        if concurrency is not None:  # 就地改两组执行位的容量：同一个池，在跑的照常跑完
            app.tasks.quota.set_capacity(SCHEDULED_RESOURCE, concurrency)
            app.tasks.quota.set_capacity(SCHEDULED_BG_RESOURCE, concurrency)
        self.running: set[asyncio.Task] = set()
        self.jobs: dict[str, tuple[dict, asyncio.Task]] = {}  # 正在跑的 Familiar 自己的作业：job_id -> (任务行, 跑它的 asyncio 任务)
        self.halting: set[str] = set()  # 这次总暂停已通知的作业，收尾期间不重复取消
        self._claim_lock = asyncio.Lock()
        self._handed: set[str] = set()  # 这一拍已经交出去的 run_id（派发备忘，不是开跑资格）：避免同一行在两拍里被反复选中
        app.background.scheduler = self

    @staticmethod
    def yields(t: dict) -> bool:
        """这个任务是 Familiar 自己推进的活（内置后台作业、Familiar 自建的跟进），要过 app.background 的闸：总暂停时不认领、正在跑的收工，
        到点时前台在忙先等一会儿。用户建的定时任务（含答应过的提醒建成的提醒任务）、留意清单、上一版的答应过的定点提醒（proactive 的 promised 任务）
        是他要的，照常到点。"""
        if t["kind"] == "agent":
            return t.get("created_by") == "assistant"
        return t["kind"] in INTERNAL_KINDS and not (t["kind"] == "proactive" and t.get("prompt") == "promised")

    def claim(self, at: float | None = None) -> list[str]:
        """这一拍要开跑的 run_id。只负责「创建 / 选出候选」：返回 run_id 不等于拿到开跑资格，资格由 Tasks.run 的 _start 判。
        续领读的是同一份持久事实——运行行仍 queued、链根没有被用户取消（取消提交后推进几拍、重启都不会再领它）。"""
        return self._select_claims(at, self._claim_due(at, self.app.background.paused()))

    def _claim_due(self, at, paused, notifications=None) -> list[str]:
        out = []
        for task in [*self.app.tasks.due(at), *self.app.tasks.due_probes(at)]:
            if paused and self.yields(task):
                continue
            rid = self.app.tasks.claim_run(task["job_id"], PROBE if task["enabled"] == 0 else "scheduled",
                                          due_at=task["next_run_at"], _defer=notifications)
            if rid:
                out.append(rid)
        return out

    async def _claim_async(self, at) -> list[str]:
        async with self._claim_lock:
            tasks = self.app.tasks
            notifications = []
            try:
                fresh, cancelled = await tasks._settled(write_off_loop(
                    self._claim_due, at, self.app.background.paused(), notifications))
            finally:
                await tasks._notify_committed(notifications)
            if cancelled:
                raise cancelled
            if self.app.freeze.on() or self.app.drain.active():
                return []
            return self._select_claims(at, fresh)

    def _select_claims(self, at, fresh) -> list[str]:
        paused = self.app.background.paused()
        out = []
        seen = set()
        rows = self.db.all("SELECT r.* FROM task_runs r WHERE r.status='queued' AND r.ready_at<=?"
                           " AND NOT EXISTS(SELECT 1 FROM task_runs root WHERE root.run_id=COALESCE(r.root_run_id, r.run_id)"
                           "                 AND root.cancel_requested_at IS NOT NULL)"
                           " ORDER BY (r.trigger='manual') DESC,r.started_at,r.rowid", (now() if at is None else at,))
        by_id = {row["run_id"]: row for row in rows}
        for rid in fresh:
            if rid not in by_id:
                row = self.db.one("SELECT * FROM task_runs WHERE run_id=? AND status='queued' AND cancel_requested_at IS NULL", (rid,))
                if row:
                    by_id[rid] = row
        rows = [by_id[rid] for rid in fresh if rid in by_id] + rows
        for row in rows:
            if row["run_id"] in seen or row["run_id"] in self.app.tasks.run_tasks or row["run_id"] in self._handed:
                continue
            task = self.app.tasks.get(row["job_id"])
            if paused and self.yields(task) and row["trigger"] != "manual":
                continue
            seen.add(row["run_id"])
            out.append(row["run_id"])
        out.sort(key=lambda rid: by_id[rid]["trigger"] != "manual")
        self._handed.update(out)
        return out

    def halt(self) -> list[dict]:
        """总暂停：Familiar 自己的作业正在跑的那次立即收工（取消），记「已暂停后台」，下次时间排到现在，恢复后接着跑。"""
        out = []
        for jid, (t, tk) in list(self.jobs.items()):
            if not tk.done() and not tk.cancelling() and jid not in self.halting:
                self.halting.add(jid)
                tk.cancel(_PAUSE_CANCEL)
                out.append({"kind": "job", "name": t["title"]})
        return out

    async def _run(self, rid: str) -> None:
        """调度器起一次运行：只登记自己这份「Familiar 自己的作业」视图；run_tasks 的唯一 owner 由 Tasks.run 自己登记、按身份清除。
        清理覆盖整个方法（读运行行、取任务都在 try 里）：这两步出错时也要撤掉派发备忘，否则这一行会被 claim 永久跳过，直到进程重启。"""
        jid: str | None = None
        try:
            row = self.db.one("SELECT job_id, trigger FROM task_runs WHERE run_id=?", (rid,))
            if row is None:
                return
            task = self.app.tasks.get(row["job_id"])
            jid = task["job_id"]
            if self.yields(task):
                self.jobs[jid] = (task, asyncio.current_task())
            try:
                await self.app.tasks.run(rid)
            except asyncio.CancelledError as exc:
                if not self.app.tasks._consume_pause(rid, exc):
                    raise
                # 准入落盘或等执行位期间还没进入 _perform。只结算仍排队的这一行，
                # 已提交的终态或别的进程已开始执行的运行不能被迟到的暂停覆盖。
                await self.app.tasks._finish_async(task, rid, row["trigger"], "cancelled", "", PAUSED, None, queued_only=True)
        finally:
            if jid is not None and self.jobs.get(jid, (None, None))[1] is asyncio.current_task():
                self.jobs.pop(jid, None)
            if jid is not None:
                self.halting.discard(jid)
            self._handed.discard(rid)

    async def tick(self, at: float | None = None) -> int:
        """调度器一拍。每一段各自兜住异常：一次库错误（锁住、磁盘满）只丢这一拍的这一段，下一拍照常（G-D32-005）。"""
        if self.app.freeze.on():  # 数据正在恢复 / 重置：这一拍什么都不认领，换完下一拍照常（到点的任务那时再跑）
            return 0
        if self.app.drain.active():  # 准备重启：到点的留着，重启后认领（过点的补一次），loop 的圈也不推
            return 0
        try:
            notifications: list[Callable] = []
            try:
                _, cancelled = await self.app.tasks._settled(
                    write_off_loop(self.app.tasks.expire, at, _defer=notifications))
            finally:
                await self.app.tasks._notify_committed(notifications)
            if cancelled is not None:
                raise cancelled
            _, cancelled = await self.app.tasks._settled(write_off_loop(self.app.tasks.skip_switched, at))
            if cancelled is not None:  # 总开关关着的后台功能：到点的作业顺延，不认领
                raise cancelled
        except Exception:  # best-effort: 这一拍过期清理失败只跳过该段，下一拍重试
            log.exception("tasks expire")
        try:
            self.app.sentinel.trim_later()  # 「待你批准」的卡太多的清掉最早的（不按时间过期）
            self.app.tasks.resume_approved()  # 用户批准了的「待你批准」卡：按原请求编号执行，再接着做那次运行（R-03）
        except Exception:
            log.exception("tasks resume_approved")
        try:
            pipeline.reap_overdue(self.app, at)  # 后台管线统一的超时回收（loop / 事件触发的管线没有定时任务那层的超时）
        except Exception:
            log.exception("pipeline reap_overdue")
        try:
            await self.app.loops.tick(at)  # 目标的 loop 也由这一个调度器推进（pam.loops）；它不占定时任务的表和并发位
        except Exception:  # loop 出错不挡定时任务
            log.exception("loops tick")
        try:
            await self.app.job_manager.tick_async()  # LLM 任务管理器：镜像 / 对账 / 池的影子对照（开关全关时第一行就返回，pam.jobs.manager）
        except Exception:
            log.exception("job_manager tick")
        try:
            from ..initiative import push

            push.catch_up(self.app)
        except Exception:
            log.exception("push quiet-hours catch-up")
        try:
            claimed = await self._claim_async(at)
        except Exception:
            log.exception("tasks claim")
            return 0
        for rid in claimed:
            tk = asyncio.create_task(self._run(rid))  # owner 由 Tasks.run 自己在第一个 await 之前登记（不在这里预登记）
            self.running.add(tk)
            tk.add_done_callback(self.running.discard)
        return len(claimed)

    def beat(self) -> None:
        with best_effort("调度心跳写入失败时健康页按上次成功时间判断，下一拍重试", log):
            self.db.kv_set("daemon.heartbeat_at", str(now()))

    # ---------- 调度循环：登记在 jobs/bg.py 的「拍」上（名字 sched） ----------
    def boot(self, stop: asyncio.Event) -> None:
        """起来时做一次：补内置任务、恢复上次没做完的、预置的 loop、登记表对账。每一步各自兜住，某一步出错不挡调度循环。"""
        for step in (self.app.tasks.ensure_builtin, self.app.tasks.recover, self.app.tasks.expire, self.app.goals.sweep_expired, self.app.loops.ensure_presets, self.app.loops.recover):
            try:
                step()
            except Exception:
                log.exception("scheduler start: %s", getattr(step, "__name__", step))
        self.app.job_manager.boot(phase="after_sched", stop=stop)  # 各 owner 的 recover 都跑过了：任务对账 + 每小时对账的登记循环（jobs/boot.py；失败不挡调度）

    async def beat_once(self) -> None:
        """一拍：认领到点的、推进 loop，然后写心跳。一拍里出了意外（tick 各段自己兜住的不算）：健康页的 scheduler.restarts 加一、error 记原因，异常交给登记（记日志、记失败），下一拍照跑（G-D32-005）。"""
        try:
            await self.tick()
        except Exception as e:
            state = getattr(self.app, "sched_state", None)
            if state is not None:
                state["restarts"] += 1
                state["error"] = f"{type(e).__name__}: {e}"[:300]
            raise
        finally:
            # 心跳是一次同步写（kv_set 拿库锁、落盘）：放到工作线程，别在事件循环上顶着库锁写（BUG-05）
            await write_off_loop(self.beat)

    async def drain(self) -> None:
        """关停：在跑的 loop 圈先请它收工，和在跑的定时任务一起等 STOP_GRACE_S，没完的取消再等 STOP_CANCEL_S（记被打断，下次启动接着做）。
        两边同一个时长、同时等（N-D32-11：原来 loop 5 s + 取消 5 s 之后才轮到定时任务 3 s + 2 s，网关却只等 6 s，后半截被硬切）。"""
        live = [*self.app.loops.request_stop(), *self.running]
        if live:
            await asyncio.wait(live, timeout=STOP_GRACE_S)
            self.app.tasks.stopping = True  # 这之后被取消的定时任务按原定时间留着，下次启动补跑
            late = [tk for tk in live if not tk.done()]
            for tk in late:
                tk.cancel()
            if late:
                await asyncio.wait(late, timeout=STOP_CANCEL_S)

    def start(self, stop: asyncio.Event) -> "asyncio.Task[None]":
        """起调度循环（拍式，登记名 sched）：先 boot，每 tick_s 一拍，停时在循环收尾里 drain。stop_all 先给 stop、等 drain 做完才取消。"""
        self.boot(stop)
        if getattr(self.app, "sched_state", None) is None:
            self.app.sched_state = {"restarts": 0, "error": None}  # 有它健康页才报 scheduler.on
        return self.app.job_manager.loop("sched", self.beat_once, every_s=lambda: float(self.cfg.tick_s), stop=stop, mode="wait",
                                         grace_s=STOP_GRACE_S + STOP_CANCEL_S + 1, on_exit=self.drain)

    async def run_forever(self, stop: asyncio.Event | None = None) -> None:
        """命令行 daemon 用：起调度循环并等它结束（网关里直接 start）。"""
        await self.start(stop or asyncio.Event())


def heartbeat(app: "App") -> dict:
    """健康页的调度器心跳：on = 这个进程开了调度器；ok = 心跳在 4 拍（至少 60 s）以内；restarts = 调度拍里意外出错（循环照常接着转）的次数。"""
    state = getattr(app, "sched_state", None)
    if state is None:
        return {"on": False}
    try:
        at = float(app.db.kv_get("daemon.heartbeat_at") or 0)
    except Exception:  # noqa: BLE001  库读不出来：照实报心跳不明
        at = 0.0
    stale = max(60.0, 4 * float(app.cfg.tick_s))
    return {"on": True, "heartbeat_at": int(at * 1000) if at else None, "ok": bool(at) and now() - at < stale,
            "restarts": state["restarts"], **({"error": state["error"]} if state["error"] else {})}


def services() -> list:
    from ..base.lifecycle import Service

    def scheduler(app, ctx) -> None:
        if ctx.scheduler:
            Scheduler(app, app.db, app.cfg).start(ctx.stop)

    async def stop_loops(app, ctx) -> None:
        left = await ctx.jm.stop_all(STOP_GRACE_S + STOP_CANCEL_S + 1)
        if left:
            log.warning("关停：到点没停下来的后台循环 / 任务：%s", "、".join(left))

    return [Service("tasks.ensure_builtin", "U21-goals-tasks", "recover", "tasks.ensure_builtin"),
            Service("scheduler", "U21-goals-tasks", "background", scheduler, kind="loop", needs_gateway=True),
            Service("jobs.loops", "U09-jobs", "background", stop=stop_loops, stop_timeout_s=STOP_GRACE_S + STOP_CANCEL_S + 3, needs_gateway=True)]
