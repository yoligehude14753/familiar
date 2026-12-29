# 观察记录 → 本地模型摘要（C0-5，设计 FAMILIAR-C0-C1 §3 Summarizer）。登记为 app.ingest 的 summarizer 钩子：C0-1 的 observations_to_items
# 每源每批把未摘要观察交给 Summarizer.summarize，这里分组调模型，交回 ItemSpec{text, refs, observed_at, kind}，由 C0-1 写进 memory_items。
# 触发：ingest.updated 之后去抖（安静 quiet_s 秒再跑，持续有新数据时最多拖 max_wait_s）；不按固定时段跑。不设每日条数上限。
# 摘要是闲时的活（没人在等，SCHED-IDLE 第 6 档）：有人在等的事在跑或在排、他刚在用（memory_guard.busy_ahead）就不做，这一批留到下次，不靠等久了往前挪；
# 同时调模型的组数 = runs.summarize，进模型门按闲时档排（门里闲时档最多占名额 − 1、不往前挪）。一次读进来十几万条旧会话也是这样慢慢摘，不让有人等的事等它。
# 他自己导入的（import.*，他在记忆页等结果）是他交办的：只让他正在说的那一轮。默认模型走共享算力时再按分享方的并发与剩余额度收。
# 采集端实际写进来的那些类别（浏览 / 文件元数据 / 通话 / 通知 / 读屏 / 位置 …）先由 rollup.py 归并成单元再给模型（一组几十个单元一次调用），位置由代码直接出；
# 他导入的那一批让路不会被饿死：超过 starve_s 没摘成过一批，就不再等前台（最久未跑保障）。
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from datetime import datetime
from typing import TYPE_CHECKING, Any

import anyio

from ..base import design
from ..base.outcome import best_effort
from .. import prompts
from ..conf import switches
from ..jobs import bg as jobs_bg, run_center
from ..store.db import ControlReadBusy, missing_table, now, write_off_loop
from ..mem.memory_guard import busy_ahead
from ..mem.memory_infer import clean_material, writer_rules
from ..mem import privacy_scope
from ..jobs.pipeline import NO_CHANGE, S, Workflow, obj
from ..model import context_budget
from ..model.tokens import estimate_text_budget
from . import file_origin, images, rollup

if TYPE_CHECKING:
    from . import WaitingSources
    from ..app import App
    from ..store.db import DB

log = logging.getLogger("pam.ingest.summarize")
JOB = "heartbeat-ingest-summarize"
WORKFLOW = "ingest_summarize"
ROLE = "memory_writer"
INGEST_UPDATED = "ingest.updated"
IMPORTED = "import."  # 他自己导入的来源：他等着看结果
DIGEST_KINDS = frozenset({"visit", "message", "call", "contact", "event", "reminder"})  # 量大、单条信息少：按周 + 来源 + 类别合并成一次调用
PASS_KINDS = frozenset({"note"})  # 用户自己贴的“它记得的我”逐行：已经是一句话，不过模型
ONE_KINDS = frozenset({"file", "mail", "session_intent", "session_project", "session_code", "conversation"})  # 一条就是一份完整材料：一条一次调用
# 别的 AI 编程工具的会话（agent_ingest/obs.py 写进来的类别）：
# 会话全文只留着查原文（history_loop、agent_recent 按 raw_ref 读），不摘要，读到就标已读、不调模型；
# 另外三类按（来源, 类别, 周）合起来摘、同一个项目的排在一起，一组一次调用（不按项目单独分组：一个任务一个工作目录的用法下目录有几百个，组会碎一倍）。
# 11-12 线上一次回读进来十几万条，全文和长条目一条一次调用，排了几万次、把模型占满。
AGENT_RAW = "agent.transcript"
AGENT_DIGEST = frozenset({"agent.intent", "agent.project", "agent.code_change"})
AGENT_FILES_MAX = 30  # 代码改动那一类只把改过的文件名给模型，一条最多列这么多个
PROGRESS_KEY = "ingest.summarize.progress_at"  # 最近一次摘成一批的时间（最久未跑保障用）
PROMPT_MARGIN_TOKENS = 2048  # 系统提示、输出格式说明这些不在 task 里的部分，按估计留出
FALLBACK_PROMPT_TOKENS = 4096  # 渲染提示词骨架失败时按这么多扣
MIN_DIGEST_BUDGET_TOKENS = 1024  # 窗口很小时也至少给材料留这么多（再小一条都放不下）
LOCATION_KEY = "ingest.location."  # + source：上次记下的位置摘要 {key, at, n}，没变化不重复记

def pol(key: str, default: Any) -> Any:
    return design.policy("ingest_summarize").get(key, default)


def runs(key: str, default: Any) -> Any:
    return run_center.limit(key, default)


class Deferred(Exception):
    """这批先不摘要（还在去抖、用户在用、共享额度到了）：observations_to_items 不标 summarized_at，下次再来。"""


def _day(t: float | None, tz) -> str:
    return datetime.fromtimestamp(t or now(), tz).strftime("%Y-%m-%d") if t else "日期不明"


def _week(t: float | None, tz) -> str:
    y, w, _ = datetime.fromtimestamp(t or now(), tz).isocalendar()
    return f"{y}-W{w:02d}"


SENSITIVE_HINT = "这批来源只记「有这件事」：只写有哪类记录、大致什么时候，不写任何数字、指标和细节。"


def sensitive(g: dict) -> bool:
    """组里有来自 sensitive_sources 的观察（默认健康数据）。"""
    srcs = set(pol("sensitive_sources", ["android.health"]) or [])
    return any(o.get("source") in srcs for o in g["obs"])


def agent_project(o: dict) -> str:
    """这条会话记录属于哪个项目（工作目录）：正文首行是「工具 · 目录 · 会话」，项目信息那一类是「工作目录：」一行。认不出返回空串。"""
    text = o.get("text") or ""
    if o["kind"] == "agent.project":
        m = re.search(r"^工作目录：(.*)$", text, re.M)
        return m.group(1).strip() if m else ""
    parts = text.split("\n", 1)[0].split(" · ")
    return parts[1].strip() if len(parts) > 1 else ""


def agent_compact(o: dict) -> dict:
    """交给模型的样子：代码改动只留首行（工具 · 目录 · 会话）和改过的文件名，不带代码；其余两类原样。id 不变，出处照旧对得上。"""
    if o["kind"] != "agent.code_change":
        return o
    lines = (o.get("text") or "").split("\n")
    files = list(dict.fromkeys(f.strip() for ln in lines if " ← " in ln for f in ln.rsplit(" ← ", 1)[0].split(", ") if f.strip()))
    more = f"（另有 {len(files) - AGENT_FILES_MAX} 个）" if len(files) > AGENT_FILES_MAX else ""
    return {**o, "text": f"{lines[0]}\n改过的文件：{'、'.join(files[:AGENT_FILES_MAX]) or '（没标文件）'}{more}"}


def plan(obs: list[dict], tz=None, names: dict | None = None, private_at: list[float] | None = None, budget_tokens: int | None = None) -> list[dict]:
    """分组：PASS 逐条直通；采集端的实际类别交 rollup.plan 归并成单元（组里带 units）；DIGEST 按（来源, 类别, ISO 周）合并，按 token 预算装箱（rollup.pack_by_budget）；
    budget_tokens = 摘要模型 input_max 扣掉提示词固定部分（Summarizer.digest_budget 算，None = 不按 token 切）：放得下整组原文一次调用，放不下分批，单条超了才切开那一条；
    一条就是一份完整材料的（ONE_KINDS，或没见过的类别里正文够长的）一条一次调用；没见过的短条目也按周合并，免得一条一次调用。
    别的 AI 编程工具的会话：全文（AGENT_RAW）进 skip 组、只标已读；另外三类（AGENT_DIGEST）按周合并、同项目的排在一起。组 = {mode, kind, obs[, units]}。"""
    one_min = int(pol("one_min_chars", 1500))
    out: list[dict] = rollup.plan([o for o in obs if rollup.handles(o["kind"])], tz, names, private_at, budget_tokens)
    buckets: dict[tuple, list[dict]] = {}
    raw: list[dict] = []
    for o in obs:
        k = o["kind"]
        if rollup.handles(k) or rollup.synthetic(o):  # 测试注入的不读（rollup.synthetic）；整批照常标已处理
            continue
        if k == AGENT_RAW:
            raw.append(o)
        elif k in AGENT_DIGEST:
            buckets.setdefault((o["source"], k, _week(o.get("observed_at"), tz)), []).append(agent_compact(o))
        elif k == images.KIND:  # 截图 / 照片：一张一次调用（文字 + 图），见 images.read
            out.append({"mode": "image", "kind": k, "obs": [o]})
        elif k in PASS_KINDS:
            out.append({"mode": "pass", "kind": k, "obs": [o]})
        elif k in DIGEST_KINDS or (k not in ONE_KINDS and len(o["text"]) < one_min):
            buckets.setdefault((o["source"], k, _week(o.get("observed_at"), tz)), []).append(o)
        else:
            out.append({"mode": "one", "kind": k, "obs": [o]})
    if raw:
        out.append({"mode": rollup.SKIP, "kind": rollup.SKIP, "units": [], "obs": raw})
    for (_, k, _), rows in buckets.items():
        if k in AGENT_DIGEST:
            rows = sorted(rows, key=agent_project)  # 稳定排序：同一个项目的挨着，项目内保持原来的时间顺序
        for cur in rollup.pack_by_budget(rows, budget_tokens):
            out.append({"mode": "digest", "kind": k, "obs": cur})
    return out


def group_key(g: dict) -> tuple:
    """组的缓存键：观察 id，加上切开的片号（一条超预算被切成几片时各片 id 相同，靠 part 区分）。"""
    parts = tuple(x["part"] for x in (g.get("units") or []) + g["obs"] if x.get("part"))
    return tuple(o["id"] for o in g["obs"]) + parts


ROWS = obj({"rows": {"type": "array", "items": obj({"text": S, "refs": {"type": "array", "items": S}}, ["text", "refs"])}}, ["rows"])


class Summarizer:
    def __init__(self, app: "App", db: "DB"):
        self.app = app
        self.db = db
        self.last_update = 0.0  # 最近一次有新观察的 ingest.updated
        self.first_pending: float | None = None  # 这一轮去抖窗口里第一条 ingest.updated（None = 没有等着的）
        self.kicked = False  # 导入这类用户等着看结果的：跳过去抖
        self.cache: dict[tuple, list[dict]] = {}  # 已摘完的组（同批里别的组被让路打断时下次直接用）
        self._cache_policy: tuple | None = None
        self.active = 0  # 正在调模型的组数（测试看并发）
        self.image_active = 0
        self.peak = 0
        self._timer: asyncio.TimerHandle | None = None
        self._sem: anyio.CapacityLimiter | None = None
        self._img_sem: anyio.CapacityLimiter | None = None
        self._running: asyncio.Task | None = None
        self._gate_wake: asyncio.Task | None = None
        self._gate_check: WaitingSources = {}
        self.gate_sources: WaitingSources = {}
        self._rerun = False
        self._wake_seq = 0  # 去抖窗口 / 手动 kick 的变化序号：异步检查待摘要期间来了新唤醒，不能被 retry 盖掉
        self._loop: asyncio.AbstractEventLoop | None = None

    # ---------- 去抖 ----------
    def on_event(self, ev: dict) -> None:
        if ev.get("event") != INGEST_UPDATED:
            return
        p = ev.get("payload") or {}
        if not p.get("added"):
            return
        if str(p.get("source", "")).startswith(IMPORTED):
            self.kick()
            return
        t = now()
        self.last_update = t
        if self.first_pending is None:
            self.first_pending = t
        self._wake_seq += 1
        self._arm(self.wait_left())

    def kick(self) -> None:
        """立即跑一轮（导入完成）。"""
        self.kicked = True
        if self.first_pending is None:
            self.first_pending = now()
        self._wake_seq += 1
        self._arm(0)

    def on_slot_free(self) -> None:
        """合并空位通知。自己的模型/作业释放名额时，这轮还在收尾，不另排一轮。"""
        if self.kicked or (self._running is not None and not self._running.done()):
            return
        ing = self.app.ingest
        if ing.summary_run_id in self.app.tasks.run_tasks:  # 周期作业也会释放外层票
            return
        waiting = ing.waiting_sources()
        if not waiting:
            return
        if self._gate_wake is not None and not self._gate_wake.done():
            # 同批通知合并。查库期间另有来源排队或同键重新请求，才需要看新票。
            if any(src not in self._gate_check or self._gate_check[src][0] is not t
                   or self._gate_check[src][1:] != (enq, touched) for src, (t, enq, touched) in waiting.items()):
                self._gate_check = waiting
            return
        self._gate_check = waiting
        self._gate_wake = jobs_bg.spawn(self._resume_waiting(), name="ingest.slot_free", quiet=True)

    async def _resume_waiting(self) -> None:
        # 查库不占用 _running，期间导入仍可直接开跑。检查结束时不能接管已启动的那轮。
        previous = self._running
        while True:
            waiting = self._gate_check
            sources = await self.app.ingest.reconcile_waiting(waiting)
            if self.kicked or self._running is not previous or (previous and not previous.done()):
                return
            if waiting is self._gate_check:
                break
        if not sources:
            return
        self._running = asyncio.current_task()
        self.gate_sources = {src: waiting[src] for src in sources}
        try:
            await self.run_now()
        finally:
            self.gate_sources.clear()
            if self.kicked and self._rerun:  # 取消打断了 run_now 的收尾，导入定时器已在 _fire 里消费
                self._rerun = False
                self._arm(0)

    def _has_pending(self) -> bool:
        """只判断有没有待摘要观察（SELECT 1 … LIMIT 1，只读）：真的计数留给 ingest.pending()。"""
        if self.db.one("SELECT 1 AS x FROM observations WHERE summarized_at IS NULL LIMIT 1") is not None:
            return True
        adb = getattr(self.app, "agent_db", None)
        if adb is not None:
            try:
                if adb.one("SELECT 1 AS x FROM agent_observations WHERE summarized_at IS NULL LIMIT 1") is not None:
                    return True
            except (sqlite3.DatabaseError, AttributeError, TypeError, ValueError) as e:
                if not missing_table(e):
                    return True
        return False

    async def _pending_any(self) -> bool:
        """在登记的工作线程里看有没有待摘要：不扫整表 COUNT，也不在事件循环里查库。读不到按还有处理，稍后再看。"""
        try:
            return bool(await self.db.control_read(self._has_pending))
        except ControlReadBusy:
            return True
        except Exception:
            log.warning("检查待摘要观察失败，稍后再看", exc_info=True)
            return True

    def wait_left(self) -> float:
        if self.kicked or self.first_pending is None:
            return 0.0
        t = now()
        quiet, cap = float(pol("debounce.quiet_s", 300)), float(pol("debounce.max_wait_s", 1800))
        return max(0.0, min(self.last_update + quiet, self.first_pending + cap) - t)

    def ready(self) -> bool:
        return self.wait_left() <= 0

    def _arm(self, delay: float) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # 导入在 to_thread 里写观察：回到主循环再排；从没见过循环（同步脚本 / 构造期）就等 C0-1 的周期作业
            if self._loop is not None and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(self._arm, delay)
            return
        self._loop = loop
        if self._timer is not None:
            self._timer.cancel()
        self._timer = loop.call_later(max(0.0, delay), self._fire)

    def _fire(self) -> None:
        self._timer = None
        if self._running is None or self._running.done():
            self._running = asyncio.ensure_future(self.run_now())
        else:
            self._rerun = True  # 正在跑的那轮可能已经读过待摘要列表：跑完紧接着再来一轮

    async def run_now(self) -> dict:
        """跑一轮 heartbeat-ingest-summarize：有这条作业就借它的运行记录（和周期调度互斥），没有就直接调 observations_to_items。"""
        ing = getattr(self.app, "ingest", None)
        if ing is None or not switches.on("ingest_summarize"):  # 总开关关着：不摘、不再排下一次，开回来下一条新观察或整点那次接着摘
            return {}
        out: dict = {}
        tasks = self.app.tasks
        kicked = self.kicked
        seq = self._wake_seq
        debounce = self._timer if self.gate_sources else None
        ing.last_run_items = 0
        if not kicked and not self.gate_sources and busy_ahead(self.app):  # 空位唤醒已在线程里检查过
            pending = await self._pending_any()
            if self._rerun or self._wake_seq != seq or self.kicked != kicked:
                again, self._rerun = self._rerun, False
                if again or self.kicked or self._wake_seq != seq:
                    self._arm(self.wait_left())  # 等检查时来了手动 kick / 新事件已经排了更早的定时，不能用 retry 覆盖
            elif pending:
                self._arm(max(self.wait_left(), float(pol("retry_s", 120))))
            return {}
        with best_effort("一轮摘要失败只记日志，不让后台定时任务崩，下一拍/下一次事件再试", log):
            has_job = bool(self.db.one("SELECT 1 AS x FROM tasks WHERE job_id=?", (JOB,)))
            if has_job:
                rid = tasks.claim_run(JOB, "manual")
                if rid is None:  # 周期那一轮正在跑：它跑完还有剩的就等下一次事件 / 周期
                    if not self.gate_sources:
                        self._arm(float(pol("debounce.quiet_s", 300)))
                    return {}
            if debounce is not None:  # 已领取，暂时接管旧定时器，避免它在本轮中途触发 _rerun
                debounce.cancel()
                self._timer = None
            out = (await tasks.run(rid) or {}) if has_job else await ing.observations_to_items()
        if kicked and not getattr(ing, "last_run_items", 0):  # 导入：摘完接着整理，用户在记忆页等着看（摘出了条目的那次 ingest.run 已经接着整理了）
            from .imports import consolidate_soon

            consolidate_soon(self.app, asked=True)
        again, self._rerun = self._rerun, False
        if again:
            self._arm(self.wait_left())
            return out
        if self._wake_seq == seq and self.kicked == kicked and self.ready():
            self.first_pending, self.kicked = None, False
        if self._wake_seq != seq or self.kicked != kicked:
            # 这一轮跑的时候来了新事件或手动 kick：它已经排了自己的定时，不清缓存、不拿 retry 覆盖
            return out
        pending = await self._pending_any()
        if self._rerun:
            self._rerun = False
            self._arm(self.wait_left())
        elif self._wake_seq != seq or self.kicked != kicked:
            # 等检查时来了手动 kick / 新事件：同样不能覆盖它排好的定时
            return out
        elif pending and debounce is not None:
            self._arm(debounce.when() - asyncio.get_running_loop().time())  # 其它来源仍按原定时间开工
        elif pending:
            self._arm(max(self.wait_left(), float(pol("retry_s", 120))))
        else:
            if self.gate_sources:
                self.first_pending = None
            self.cache.clear()
        return out

    # ---------- 闸 ----------
    def user_busy(self) -> bool:
        """前台有用户看得见的回合（主聊天 / 旁聊；定时、主动、子 agent、工作流这类安静回合不算）。"""
        return self.app.background.user_busy()  # 判断在 pam.background（后台的活过的同一个闸）

    def starved(self) -> bool:
        """最久未跑保障：有待摘要的观察，且超过 yield.starve_s 没摘成过一批（他一直在聊天时每次都让路就永远轮不到）。第一次见到时从现在起算。"""
        last = float(self.db.kv_get(PROGRESS_KEY) or 0)
        if not last:
            self.db.kv_set(PROGRESS_KEY, str(now()))
            return False
        return now() - last > float(pol("yield.starve_s", 1800))

    async def yield_to_user(self, asked: bool = False) -> None:
        """每次调模型之前问。闲时的活：有人在等的事在跑或在排、他刚在用（busy_ahead），这一批放下留到下次，不在原地等（做完的组在 cache 里，下次直接用）。
        asked（他自己导入的那一批）：前台有回合就等（最多 yield.max_wait_s，超了整批留到下次），饿了（starved）不再等。总暂停期间都不摘。"""
        gate = self.app.background
        if gate.paused():
            raise Deferred("后台已全部暂停")
        if not asked:
            if why := busy_ahead(self.app):
                raise Deferred(f"有人在等的事在做（{why}）")
            return
        if not await gate.wait_clear(max_wait=float(pol("yield.max_wait_s", 600)), poll=float(pol("yield.poll_s", 2)), starved=self.starved):
            raise Deferred("后台已全部暂停" if gate.paused() else "用户一直在用")

    def share(self) -> dict | None:
        """默认摘要模型是共享算力来源时，返回那一行（limits / today_left / state）；否则 None。"""
        return self.app.background.share_row(ROLE)

    def concurrency(self) -> int:
        raw = runs("runs.summarize", None)
        try:
            n = max(1, int(raw)) if raw is not None else 1
        except (TypeError, ValueError):
            n = 1
        sh = self.share()
        if sh is not None:
            lim = (sh.get("limits") or {}).get("concurrency")
            n = min(n, int(lim)) if lim else min(n, int(runs("runs.background_share", 1)))
        return max(1, n)

    def semaphore(self) -> anyio.CapacityLimiter:
        n = self.concurrency()
        if self._sem is None:
            self._sem = anyio.CapacityLimiter(n)
        else:
            self._sem.total_tokens = n
        return self._sem

    def image_semaphore(self) -> anyio.CapacityLimiter:
        """读图另算并发（runs.toml runs.images，显式资源上限，默认 1：一张一张来）：不跟模型容量二次取小。"""
        raw = runs("runs.images", 1)
        try:
            n = max(1, int(raw)) if raw is not None else 1
        except (TypeError, ValueError):
            n = 1
        if self._img_sem is None:
            self._img_sem = anyio.CapacityLimiter(n)
        else:
            self._img_sem.total_tokens = n
        return self._img_sem

    def check_share(self) -> None:
        """开工前问后台的统一检查（pam.background.check，按摘要实际会用的来源）：共享停了 / 只剩给对话留的额度、付费 key 没开给后台或到了上限 → 这一轮不做。"""
        gate, sh = self.app.background, self.share()
        why = (gate.share_stop(sh) if sh else None) or gate.check(ROLE)
        if why:
            raise Deferred(why)

    def private_visits(self, obs: list[dict]) -> list[float] | None:
        """这批浏览记录前后 PRIVATE_NEAR_S 秒内、全部浏览记录里成人站访问的时间（升序）；这批没有浏览记录返回 None。"""
        ts = [o["observed_at"] for o in obs if o["kind"] == "browser.visit" and o.get("observed_at")]
        if not ts:
            return None
        w = rollup.PRIVATE_NEAR_S
        rows = self.db.all("SELECT o.observed_at, b.text, o.entities FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.kind='browser.visit' AND o.observed_at BETWEEN ? AND ?",
                               (min(ts) - w, max(ts) + w))
        out = []
        for r in rows:
            o = dict(r)
            try:
                o["entities"] = json.loads(o.get("entities") or "[]")
            except ValueError:
                o["entities"] = []
            if rollup.is_private_visit(o):
                out.append(o["observed_at"])
        return sorted(out)

    def _bind_cache(self, scope: privacy_scope.PrivacyScope) -> None:
        fp = scope.fingerprint()
        if self._cache_policy != fp:
            self.cache.clear()
            self._cache_policy = fp

    @staticmethod
    def _cache_key(scope: privacy_scope.PrivacyScope, g: dict) -> tuple:
        return (scope.fingerprint(), *group_key(g))

    def _plan(self, obs: list[dict], tz, scope: privacy_scope.PrivacyScope | None = None) -> list[dict]:  # default-ok: 缺省按当前 app 策略读取，不跳过过滤
        """分组的同步部分（读通讯录 / 浏览记录、归并）：只给 summarize 放进线程里跑，别在事件循环线程直接调。"""
        scope = scope or privacy_scope.load(self.app)
        visible = []
        for o in obs:
            clean = scope.sanitize_observation(o)
            if clean is None:
                continue
            if not str(clean.get("text") or "").strip():
                continue
            visible.append(clean)
        return plan(visible, tz, self.contact_names(scope) if any(o["kind"] in ("call", "sms") for o in visible) else None,
                    self.private_visits(visible), self.digest_budget(tz))

    def _prepare(self, obs: list[dict], tz) -> tuple[privacy_scope.PrivacyScope, list[dict]]:
        scope = privacy_scope.load(self.app)
        return scope, self._plan(obs, tz, scope)

    def digest_budget(self, tz=None) -> int:
        """一组材料能用多少 token：摘要模型（cfg.model_for(ROLE)）的 input_max 扣掉提示词固定部分（空材料渲染一次估算，再留 PROMPT_MARGIN_TOKENS 给系统提示）。"""
        cfg = self.app.cfg
        model = cfg.model_for(ROLE)
        llm = getattr(self.app, "llm", None)
        learned_lookup = getattr(llm, "learned_ctx", None)
        learned = learned_lookup(model) if callable(learned_lookup) else None
        input_max = context_budget.budget_for(cfg, model, learned).input_max
        longest_hint = max(KIND_HINT.values(), key=len) + "\n" + SENSITIVE_HINT
        fixed = FALLBACK_PROMPT_TOKENS
        with best_effort("摘要提示词固定部分估算失败时按保守值扣，不让分组失败", log):
            skeleton = prompts.render("steps/ingest_summarize_digest", **writer_rules(self.app), kind="", kind_hint=longest_hint, count=0,
                                      max_rows=int(pol("max_rows_per_call", 8)), today=_day(now(), tz), material="", no_change_rule=max(NO_CHANGE_RULE.values(), key=len))
            fixed = estimate_text_budget(skeleton)
        return max(MIN_DIGEST_BUDGET_TOKENS, input_max - fixed - PROMPT_MARGIN_TOKENS)

    # ---------- 摘要 ----------
    async def summarize(self, app: "App", obs: list[dict]) -> list[dict]:
        """C0-1 的 summarizer 钩子：一批观察 → ItemSpec 列表。没到时候抛 Deferred（整批不标，下次再来）。"""
        if not self.ready() and not all(o["source"] in self.gate_sources or o["kind"] == images.KIND for o in obs):
            raise Deferred("去抖中")
        if not self.asked(obs) and (why := busy_ahead(self.app)):  # 有人在等的事：整批先不动（不建运行记录），下次再来
            raise Deferred(f"有人在等的事在做（{why}）")
        from ..guard.safety import user_tz

        tz = user_tz(self.app)
        try:
            scope, groups = await self._in_group_thread(self._prepare, obs, tz)
        except privacy_scope.PrivacyScopeUnavailable as e:
            raise Deferred(f"隐私策略不可读（{e.reason}），整批留到下次") from e
        self._bind_cache(scope)
        wf = Workflow(self.app, WORKFLOW, trigger="ingest")
        sem = self.semaphore()
        res = await asyncio.gather(*(self._group(wf, g, sem, tz, scope) for g in groups), return_exceptions=True)
        errs = [r for r in res if isinstance(r, BaseException)]
        if errs:
            first = errs[0]
            if isinstance(first, privacy_scope.PrivacyScopeUnavailable):
                first = Deferred(f"隐私策略不可读（{first.reason}），整批留到下次")
            wf.end("deferred" if isinstance(first, Deferred) else "error", str(first)[:300], status="succeeded" if isinstance(first, Deferred) else "failed")
            raise first
        specs = [s for r in res for s in r]  # type: ignore[union-attr]
        locations = [o for o in obs if o["kind"] == "location"]
        if locations:  # 位置归并还会写去重记录，已开工的写入必须结算完。
            specs += await jobs_bg.current().thread(self.location_specs, locations, tz, scope, kind="ingest_group", name="ingest.location", settle=True)
        for g in groups:
            self.cache.pop(self._cache_key(scope, g), None)
        await write_off_loop(self.db.kv_set, PROGRESS_KEY, str(now()))
        wf.end("ok", f"{len(obs)} 条观察 → {len(specs)} 条记忆（{len(groups)} 组）")
        return specs

    @staticmethod
    def _sanitize_specs(scope: privacy_scope.PrivacyScope, specs: list[dict]) -> list[dict]:
        out: list[dict] = []
        for sp in specs:
            if not isinstance(sp, dict):
                continue
            at = sp.get("observed_at")
            text = scope.scrub(str(sp.get("text") or ""), at=at).strip()
            if text:
                out.append({**sp, "text": text})
        return out

    def _writer_rules(self, scope: privacy_scope.PrivacyScope, at: float) -> dict:
        try:
            raw = writer_rules(self.app)
        except privacy_scope.PrivacyScopeUnavailable:
            raise
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error) as e:
            raise privacy_scope.PrivacyScopeUnavailable("forgotten_unreadable") from e
        # 标准里嵌了「不再记的话题」标签（可能直接含被忘掉的词）：摘要出站边界不能把它带进模型。
        return {k: scope.scrub(v, at=at, protect_no_record=False) for k, v in raw.items()}

    def _check_authorized(self, obs: list[dict]) -> None:
        """归并单元可能混合多台设备，授权变化后须重新取批，不能只删掉出处。"""
        checker = getattr(getattr(self.app, "ingest", None), "source_allowed_now", None)
        devices = {(o["source"], o.get("device_id")) for o in obs}
        if callable(checker) and any(not checker(source, device) for source, device in devices):
            raise Deferred("来源或设备授权已变更，重新取批")

    def _model_task(self, g: dict, tz, scope: privacy_scope.PrivacyScope) -> str:
        task = self.task(g, tz, scope)
        self._check_authorized(g["obs"])  # 路径检查和渲染期间也可能撤权
        return task

    @staticmethod
    async def _in_group_thread(fn, *args):
        """摘要里的隐私过滤 / 归并 / 清洗（含 realpath、正则）放已有 ingest_group 登记线程，事件循环只等结果。"""
        return await jobs_bg.current().thread(fn, *args, kind="ingest_group", name="ingest.group")

    @staticmethod
    def _pass_specs(scope: privacy_scope.PrivacyScope, observation: dict) -> list[dict]:
        clean = scope.sanitize_observation(observation)
        if clean is None:
            return []
        text = scope.scrub(str(clean.get("text") or ""), at=clean.get("created_at") or clean.get("observed_at")).strip()
        if not text:
            return []
        return [{"text": text, "refs": [clean["id"]], "observed_at": clean.get("observed_at"), "kind": clean["kind"]}]

    async def _group(self, wf: Workflow, g: dict, sem: anyio.CapacityLimiter, tz, scope: privacy_scope.PrivacyScope) -> list[dict]:
        if not g["obs"] or g["mode"] == rollup.SKIP:
            return []
        key = self._cache_key(scope, g)
        if key in self.cache or g["mode"] in ("image", "pass"):
            await self._in_group_thread(self._check_authorized, g["obs"])
        if key in self.cache:
            return await self._in_group_thread(self._sanitize_specs, scope, self.cache[key])
        if g["mode"] == "image":
            try:
                specs = await images.read(self, wf, g, tz, scope=scope)
            except privacy_scope.PrivacyScopeUnavailable as e:
                raise Deferred(f"隐私策略不可读（{e.reason}），整批留到下次") from e
            specs = await self._in_group_thread(self._sanitize_specs, scope, specs)
            self.cache[key] = specs
            return specs
        if g["mode"] == "pass":
            specs = await self._in_group_thread(self._pass_specs, scope, g["obs"][0])
            if not specs:
                return []
            self.cache[key] = specs
            return specs
        async with sem:
            await self.yield_to_user(self.asked(g["obs"]))
            self.check_share()
            self.active += 1
            self.peak = max(self.peak, self.active)
            try:
                task = await self._in_group_thread(self._model_task, g, tz, scope)
                data = await wf.model(f"{g['mode']}_{g['kind']}", role=ROLE, llm_kind="ingest.summarize", schema=ROWS, allow_no_change=not self.must(g), task=task)
            except privacy_scope.PrivacyScopeUnavailable as e:
                raise Deferred(f"隐私策略不可读（{e.reason}），整批留到下次") from e
            except Exception as e:
                if getattr(e, "kind", None) == "quota":
                    raise Deferred("模型额度用完") from e
                raise
            finally:
                self.active -= 1
        specs = await self._in_group_thread(self.specs, g, data, scope)
        self.cache[key] = specs
        return specs

    @staticmethod
    def asked(obs: list[dict]) -> bool:
        """这一批是他自己导入的（一批只有一个来源）：他交办的、在等结果，不算闲时的活。"""
        return bool(obs) and str(obs[0].get("source") or "").startswith(IMPORTED)

    @staticmethod
    def must(g: dict) -> bool:
        """归并后还有这么多单元的一组（一周几十个网站、几十个目录）一定有反复出现的东西：不给「整批不写」这个出口。
        真实数据上同样的材料有时写出八条、有时整批 no_change，而观察摘过就不再看第二遍。"""
        return len(g.get("units") or []) >= int(pol("digest.must_units", 12))

    def task(self, g: dict, tz, scope: privacy_scope.PrivacyScope | None = None) -> str:  # default-ok: 缺省按当前 app 策略读取，不跳过过滤
        scope = scope or privacy_scope.load(self.app)
        item_chars = int(pol("item_chars", 8000))
        lang = self.app.memory.lang()
        blocks = []
        shown_obs: list[dict] = []
        count = 0
        rule_at = now()
        rules = self._writer_rules(scope, rule_at)
        if g.get("units"):  # rollup 归并过的：一个单元一行，编号对单元
            src = g["obs"][0]["source"] if g.get("obs") else ""
            for i, u in enumerate(g["units"], 1):
                obs_rows = [o for o in (u.get("obs") or []) if isinstance(o, dict)]
                clean_rows = []
                blocked_row = False
                for o in obs_rows:
                    clean = scope.sanitize_observation(o)
                    if clean is None:
                        blocked_row = True
                        break
                    clean_rows.append(clean)
                if blocked_row:
                    continue
                at = u.get("at") or (clean_rows[0].get("created_at") or clean_rows[0].get("observed_at") if clean_rows else None)
                text = scope.scrub(clean_material(str(u.get("text") or ""), lang), at=at).strip()
                if not text:
                    continue
                blocks.append(f"[o{i}] {src} · {text}")
                count += 1
        for i, o in enumerate([] if g.get("units") else g["obs"], 1):
            clean = scope.sanitize_observation(o)
            if clean is None:
                continue
            at = clean.get("created_at") or clean.get("observed_at")
            text = clean_material(str(clean.get("text") or ""), lang)
            text = scope.scrub(text, at=at)
            if not text.strip():
                continue
            text = text if len(text) <= item_chars else text[:item_chars] + "\n…（后面略）"
            origin = file_origin.describe(clean, tz, en=lang == "en") if file_origin.is_file(clean) else ""  # 文件创建时间（距今）、来源、文件名：相对时间词按它算
            if origin:
                origin = scope.scrub(origin, at=at).strip()
            shown_obs.append(clean)
            count += 1
            blocks.append(f"[o{i}] {_day(clean.get('observed_at'), tz)} · {clean['source']} · {clean['kind']}\n" + (f"{origin}\n" if origin else "") + text)
        if any(file_origin.is_file(o) and file_origin.of(o)["created"] for o in shown_obs):
            blocks.append(file_origin.guide(lang == "en"))
        name = "steps/ingest_summarize_digest" if g["mode"] == "digest" else "steps/ingest_summarize"
        hint = KIND_HINT.get(g["kind"], KIND_HINT["*"])
        if sensitive(g):
            hint = f"{hint}\n{SENSITIVE_HINT}"
        return prompts.render(name, **rules, kind=g["kind"], kind_hint=hint, count=count,
                              max_rows=int(pol("max_rows_per_call", 8)), today=_day(now(), tz), material="\n\n".join(blocks),
                              **({"no_change_rule": NO_CHANGE_RULE[self.must(g)]} if g["mode"] == "digest" else {}))

    def contact_names(self, scope: privacy_scope.PrivacyScope | None = None) -> dict:  # default-ok: 缺省按当前 app 策略读取，不跳过过滤
        """通讯录观察里的 号码 → 名字（通话记录按号码合并时用名字称呼）。"""
        scope = scope or privacy_scope.load(self.app)
        out: dict[str, str] = {}
        for r in self.db.all("SELECT b.text, o.entities, o.raw_ref, o.created_at, o.observed_at FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.kind='contact'"):
            try:
                ents = json.loads(r["entities"] or "[]")
            except ValueError:
                continue
            clean = scope.sanitize_observation({"text": r["text"], "entities": ents, "raw_ref": r.get("raw_ref"),
                                                "created_at": r.get("created_at"), "observed_at": r.get("observed_at")})
            if clean is None:
                continue
            ents = clean.get("entities") if isinstance(clean.get("entities"), list) else []
            at = clean.get("created_at") or clean.get("observed_at")
            name = next((str(e.get("value")) for e in ents if isinstance(e, dict) and e.get("type") in ("person", "mention")), "") or scope.scrub(rollup.meta(clean["text"]).get("name", ""), at=at).strip()
            phones = [str(e.get("value")) for e in ents if isinstance(e, dict) and e.get("type") == "phone"] + re.findall(r"[\d() \-+]{7,}", rollup.body(clean["text"]))
            for ph in phones:
                d = rollup.digits(ph)
                if name and len(d) >= 7:
                    out.setdefault(d, name)
        return out

    def location_specs(self, rows: list[dict], tz, scope: privacy_scope.PrivacyScope | None = None) -> list[dict]:  # default-ok: 缺省按当前 app 策略读取，不跳过过滤
        """位置不过模型：把这个来源最近 location.window_days 天的全部定位聚成「在哪个城市、夜里 / 白天常在哪一片」一句话。
        和上次记的比，城市与夜里那一片都没变、次数没翻倍、也没过 location.repeat_days 天，就不重复记（只标已读）。"""
        scope = scope or privacy_scope.load(self.app)
        visible: list[dict] = []
        for o in rows:
            clean = scope.sanitize_observation(o)
            if clean is not None and str(clean.get("text") or "").strip():
                visible.append(clean)
        out: list[dict] = []
        db = self.db
        for src in dict.fromkeys(o["source"] for o in visible):
            mine = [o for o in visible if o["source"] == src]
            since = now() - float(pol("location.window_days", 60)) * 86400
            hist = db.all("SELECT o.id, o.source, o.kind, o.observed_at, o.created_at, o.raw_ref, b.text, o.entities FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.source=? AND o.kind='location' AND o.observed_at>=?"
                          " ORDER BY o.observed_at DESC LIMIT 5000", (src, since))
            clean_hist: list[dict] = []
            for h in hist:
                h["entities"] = json.loads(h["entities"] or "[]") if isinstance(h["entities"], str) else (h["entities"] or [])
                clean = scope.sanitize_observation(h)
                if clean is not None and str(clean.get("text") or "").strip():
                    clean_hist.append(clean)
            loc = rollup.locate(clean_hist or mine, tz, self.app.memory.lang())
            if not loc:
                continue
            loc_at = loc.get("at") or now()
            loc_text = scope.scrub(str(loc.get("text") or ""), at=loc_at).strip()
            loc_key = scope.scrub(str(loc.get("key") or ""), at=loc_at).strip()
            if not loc_text or not loc_key:
                continue
            try:
                last = json.loads(db.kv_get(LOCATION_KEY + src) or "{}")
            except ValueError:
                last = {}
            fresh = now() - float(last.get("at") or 0) < float(pol("location.repeat_days", 7)) * 86400
            if last.get("key") == loc_key and fresh and loc["n"] < 2 * int(last.get("n") or 0):
                continue
            db.kv_set(LOCATION_KEY + src, json.dumps({"key": loc_key, "at": now(), "n": loc["n"]}, ensure_ascii=False))
            out.append({"text": loc_text, "refs": [o["id"] for o in mine], "observed_at": loc_at, "kind": "location"})
        return out

    def specs(self, g: dict, data: dict, scope: privacy_scope.PrivacyScope | None = None) -> list[dict]:  # default-ok: 缺省按当前 app 策略读取，不跳过过滤
        scope = scope or privacy_scope.load(self.app)
        if data.get("outcome") == NO_CHANGE:
            return []
        units = g.get("units")
        label: dict[str, list[dict]] = {}
        if units:
            for i, u in enumerate(units, 1):
                rows = [o for o in (u.get("obs") or []) if isinstance(o, dict)]
                clean_rows = [scope.sanitize_observation(o) for o in rows]
                if rows and any(x is None for x in clean_rows):
                    continue
                label[f"o{i}"] = [x for x in clean_rows if x is not None]
        else:
            for i, o in enumerate(g.get("obs") or [], 1):
                clean = scope.sanitize_observation(o)
                if clean is not None:
                    label[f"o{i}"] = [clean]
        out: list[dict] = []
        for row in (data.get("rows") or [])[: int(pol("max_rows_per_call", 8))]:
            text = str(row.get("text") or "").strip()
            if not text:
                continue
            cited = [r.strip().strip("[]") for r in row.get("refs") or []]
            if units and not any(r in label for r in cited):
                continue  # 归并过的组里一句话对不上任何单元：没有出处，不记
            refs = [o for r in cited if r in label for o in label[r]] or [o for v in label.values() for o in v]
            if not refs:
                continue
            if units:
                refs.sort(key=lambda o: -(o.get("observed_at") or 0))  # 一个单元对很多条观察，出处只留得下几十条：近的在前
            ats = [o["observed_at"] for o in refs if o.get("observed_at")]
            at = max(ats) if ats else None
            text = scope.scrub(_TAIL.sub("", text), at=at).strip()  # 卡号/手机号尾号抹掉，模型偶发带回的遗忘内容也不落记忆
            if not text:
                continue
            out.append({"text": text[: int(pol("row_chars", 400))], "refs": [o["id"] for o in refs], "observed_at": max(ats) if ats else None,
                        "kind": g["kind"]})
        return out


_TAIL = re.compile(r"[（(]\s*尾号\s*\d{3,4}\s*[)）]|[，,、]\s*尾号\s*\d{3,4}|(?:卡号|账户|账号|号码)?尾号\s*(?:为|是)?\s*\d{3,4}\s*的?")
NO_CHANGE_RULE = {False: "只有整批都是系统提示、广告、测试产物时才返回 no_change。",
                  True: "这批材料量大，一定有反复出现的主题：把最主要的几个各写一行，不要整批不写。"}
KIND_HINT = {
    "browsing": "浏览器里一周内各网站的访问次数和页面标题（已按网站合并）。要写的是这一周他在做什么，不是他去过哪些网站：先把网站按「为了同一件事」归到一起（比几家同类产品的价格、找工作投简历、给某个项目查资料、办一件手续、追一部剧），每件事写一句，说清在做什么事、做到哪一步（在比较 / 已注册 / 在付费 / 反复回来查），网站名或标题最多举两个当依据放在句末括号里。不写成访问过哪些网站的清单；看不出是为了什么事的零散网站不写。成人内容、明星八卦这类不写；标题里的账号、邮箱不抄。",
    "bookmark": "浏览器书签，按书签夹合并（书签是他自己存的，往往是一段时间里在做的事留下的）。要写的是这些书签说明他在做或做过什么、关心哪些长期主题，不是逐个列书签：每个条目多的夹子归成一句「他收藏了一批关于 … 的资料，看起来在做 / 学 …」，举最多两个名字当依据；同一主题分在几个夹子里的合成一句。只有一两个条目的夹子、看不出主题的不写。",
    "files": "电脑上各目录里的文件名与数量（只有文件名、类型、修改时间，没有内容）。看得出他最近在做哪些项目、处理哪类文档就写；只凭文件名，不要猜内容。名字里带 test / tmp / 冒烟 / demo 的是测试产物，不写。",
    "calls": "手机通话记录，按对方合并（次数、时长、时间范围）。存了名字且通话多的人一定要写：和谁、这段时间通话多少次、大致多久一次（称呼照通讯录里的写）；一两次的、没存名字的陌生号码不写。",
    "contacts": "手机 / 电脑通讯录里的联系人。称呼本身就是关系的（奶奶、外公、房东、某公司的人）写成一两句；看不出的、平台客服号不写。",
    "notification": "手机各应用的通知，按应用合并（条数 + 最近几条正文）。写说明他在用什么、订了什么、和谁有往来（谁在哪个应用里给他发了消息、大致什么事）、有什么待办的；群里别人的闲聊、系统提示不写。",
    "sms": "手机短信，按发件方合并（营销短信和验证码已去掉）。写面试、订单、行程、账单、预约、服务到期这类和他有关的事，带上日期；剩下的推广不写。",
    "screen": "他看过的应用界面上出现的文字（已按应用合并，界面上的文字不一定都和他有关）。只写看得出他在做的事（在哪个应用里查什么、买什么、订什么）；界面上别人的内容不写。",
    "photo": "手机相册新增照片的统计（没有画面内容）。一般没有值得长期记的，返回 no_change；除非看得出明显规律。",
    "calendar": "日历事件。记有意义的安排与规律（每周固定做什么、哪天有什么事）。",
    "alarm": "手机闹钟时间。看得出固定的起床 / 提醒时间就写一句作息；否则 no_change。",
    "file": "用户电脑上的一个文件。说清它是什么、关于什么、看得出用户在做哪件事。",
    "mail": "一封邮件。只记对用户有长期意义的：谁、为了什么事、约定或结果；广告、通知、营销邮件返回 no_change。",
    "session_intent": "用户在编程助手（Claude Code / Codex / Cursor）里亲手打的话。记他想做成什么、在意什么、反复强调的偏好。",
    "session_project": "一次编程会话的项目与工具链。记他在做哪个项目、用什么语言和工具。",
    "session_code": "一次编程会话里改过的文件。记改了哪块功能、做成了什么；不要抄代码。",
    "agent.intent": "他在别的 AI 编程工具里亲手打的话，同一周的合在一起，每条开头是工具和工作目录。记他在做哪个项目、想做成什么、反复强调的要求；一次性的操作指令不记。",
    "agent.project": "他在别的 AI 编程工具里各次会话的项目信息（目录、分支、用到的工具、改过的文件）。记他在做哪些项目、用什么语言和工具；同一个项目写一行。",
    "agent.code_change": "别的 AI 编程工具在同一周里改过的文件名（没有代码内容），每条开头是工具和工作目录。记哪个项目这段时间在改哪块功能；只凭文件名，看不出就不写。",
    "conversation": "用户在别的 AI 助手里说过的话（只有用户这一侧）。记他问过什么、透露了哪些关于自己的事实、偏好与计划。",
    "visit": "浏览器某天访问过的网站与搜索词。合起来看这一周他在查什么、关注什么主题。",
    "message": "用户和某人某天的消息往来。记关系、约定、近况；不记聊天细节。",
    "call": "用户和某人某天的通话统计。只记联系频率说明的关系（常联系谁），一次两次的不记。",
    "contact": "通讯录里的人。只记关系与身份（同事、家人、在哪工作）。",
    "event": "日历事件。记有意义的安排与规律（每周固定做什么、哪天有什么事）；例行会议合并成一句。",
    "reminder": "用户自己写的提醒事项。记他要做的事和截止日。",
    "*": "一条用户数据。记对了解用户有长期意义的内容。",
}


def install(app: "App") -> Summarizer:
    """挂事件观察者；app.ingest（C0-1）在就登记成全部源的 summarizer。"""
    s = Summarizer(app, app.db)
    app.bus.observe(s.on_event)
    ing = getattr(app, "ingest", None)
    if ing is not None:
        ing.register_summarizer(s.summarize)
    return s
