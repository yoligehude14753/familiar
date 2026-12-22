# 停在等人的任务统一截止（B 类拍板批次 1 · B1）。
# 根因：登记表的 Job.deadline_at 字段定义了却没人用，「等你回话 / 已暂停 / 被你接管」的任务永远不过期，只能靠人手清。
# 做法：一个口径、一个入口——
#   · 盖章：registry._deadline_for 在任何路径进入 WAITING_STATES（parked / awaiting_user / paused）时盖 deadline_at = 进入时刻 + PAM_JOB_WAIT_EXPIRE_S（默认 7 天，0 = 不过期），离开这些状态就清掉；
#   · 收口：expire(app, jm, job) 是唯一的终止接口：先把登记表收成 expired（owner 随后的收尾回调发现它已不在办，什么都不做），再叫该 owner 自己的收尾（closer）把卡片 / 任务记成终态；
#   · 触发：sweep(app, jm) 由 Jobs.tick 每 15 秒叫一次，只看已盖了截止的在办 job。
# 新增一类 owner 只需 register_closer(kind, fn)，不用再写自己的过期判断。closer 出错只记警告：登记表已收口，不会因为 owner 收不干净而一直留着。
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Callable

from ..base import locale as i18n
from . import registry as R

if TYPE_CHECKING:
    from ..app import App
    from .manager import Jobs

log = logging.getLogger("pam.jobs")
Closer = Callable[["App", R.Job, str], Any]  # (app, job, 原因)；可以是协程函数，会排到事件循环里
_closers: dict[str, Closer] = {}
_BG: set = set()


def register_closer(kind: str, fn: Closer | None) -> None:
    """登记某类 job 过期时 owner 怎么收尾（同名覆盖；None = 取消登记）。"""
    if fn is None:
        _closers.pop(kind, None)
    else:
        _closers[kind] = fn


def reason_text(app: "App", j: R.Job) -> str:
    """写给用户看的过期原因（中英两套）。"""
    secs = R.wait_expire_s()
    lang = i18n.effective(app)
    if secs >= 86400:
        return i18n.t("job.expired.days", lang).format(n=int(round(secs / 86400)))
    return i18n.t("job.expired.short", lang)


def due(reg: R.Registry, now: float) -> list[R.Job]:
    return [j for j in list(reg.jobs.values()) if j.deadline_at and j.state in R.WAITING_STATES and now >= j.deadline_at]


def expire(app: "App", jm: "Jobs", j: R.Job, reason: str = "") -> bool:
    """把一件停在等人的任务收成「已过期」并同步它的卡片 / owner 状态（唯一终止接口）。返回登记表这一侧是不是收成功了。"""
    reg = jm.registry
    why = reason or reason_text(app, j)
    try:
        reg.finish(j, R.EXPIRED, why)
    except R.IllegalTransition:
        reg.jobs.pop(j.job_id, None)
        return False
    reg.save()
    closer = _closers.get(j.kind)
    if closer is not None:
        try:
            r = closer(app, j, why)
            if asyncio.iscoroutine(r):
                try:
                    t = asyncio.get_running_loop().create_task(_guard(r, j))
                    _BG.add(t)
                    t.add_done_callback(_BG.discard)
                except RuntimeError:
                    r.close()
                    log.warning("任务过期：%s 的收尾要在事件循环里做，当前没有循环，只收了登记表", j.job_id)
        except Exception:
            log.warning("任务过期：%s 的 owner 收尾出错（登记表已收成过期）", j.job_id, exc_info=True)
    log.info("任务停在等人超过期限，已收成过期：%s（%s）", j.job_id, j.state)
    return True


async def _guard(coro: Any, j: R.Job) -> None:
    try:
        await coro
    except Exception:
        log.warning("任务过期：%s 的 owner 收尾出错（登记表已收成过期）", j.job_id, exc_info=True)


def sweep(app: "App", jm: "Jobs") -> int:
    """扫一遍登记表，过了截止的统一收口。返回收了几件。出错不抛。"""
    reg = jm.peek()
    if reg is None:
        return 0
    n = 0
    for j in due(reg, jm.clock()):
        if expire(app, jm, j):
            n += 1
    return n


# ---------- 各 owner 的收尾（登记在这里，owner 模块不用 import 本模块） ----------
def _close_delegated(app: "App", j: R.Job, why: str) -> None:
    """交办根：「好，去办」的卡把状态写成没办成（卡上看得到原因）；点子执行没有卡，登记表收口即可（点子本身留在原处，可以重新办）。"""
    if not j.key.startswith("cf:"):
        return
    ex = getattr(app, "proactive_exits", None)
    if ex is not None:
        ex._set_run(j.key.removeprefix("cf:"), "failed", why, refs={})


def _close_card_gen(app: "App", j: R.Job, why: str) -> None:
    """主动触发（已暂停的那一条）：触发自己记成过期不出声。"""
    if not j.key.startswith("trg:"):
        return
    tr = getattr(app, "proactive", None)
    t = app.db.one("SELECT * FROM proactive_triggers WHERE trigger_id=? AND status='queued'", (j.key.removeprefix("trg:"),))
    if tr is not None and t is not None:
        tr._quiet(t, why, word="expired", code="wait_timeout")


async def _close_dispatched(app: "App", j: R.Job, why: str) -> None:
    """手机 / 浏览器 / 工作流 / 子任务 / 后台命令：走运行中心「停止」同一条路（delegated.stop），各自把任务记成已停止。"""
    from . import delegated, native

    kind = native.UI_KIND.get(j.kind)
    if kind is None:
        return
    try:
        await delegated.stop(app, kind, j.key, why)
    except KeyError:
        pass  # owner 那边已经没有这一件了


def install() -> None:
    register_closer("delegated", _close_delegated)
    register_closer("card_gen", _close_card_gen)
    for k in ("phone_task", "browser_task", "workflow_run", "subagent", "command"):
        register_closer(k, _close_dispatched)


install()
