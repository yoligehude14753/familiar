# 步 9 · 用户对排队的事调序（docs/design/task-system.md）。
# 只改管理器各队列里的先后，不改档位、不改模型门：先做（front）/ 正常（none）/ 往后放（back）三档，
# 排序键 ＝ (是不是交办档, user_pin 带 front<none<back, 带内顺序, 今天的 rank, 先来后到)；
#   · front 里最后点的排最前，back 里最后点的排最后（pinned_at）；
#   · 不越过交办档（交办档本来不排队）、不打断在做的、不绕过总数上限（总数满了，提到队首也只是「下一个」）；
#   · 放到队尾不会饿死：它仍受统一等待规则管（到期照样处理）；
#   · 调序结果跟登记表一起落盘（kv jobs.registry 里 Job.user_pin / pinned_at），重启后保持；同一件被合并时保留最靠前的 user_pin（wait.merge_waiting 调 merged_pin）。
# 生效的队列有三条（都是「排队的事」）：任务闸门的排队名单（Admission.waiting）、工单队列（proactive_work._queue_rows）、触发队列（proactive_triggers._process）。
# 手机 / 子任务 / 工作流 / 浏览器各有自己的队（手机有「先做这件」按钮），不在这里调序。
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from . import registry as R
from .native import _reg

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.jobs")
PINS = ("front", "none", "back")
BAND = {"front": 0, "none": 1, "back": 2}
QUEUEABLE = frozenset({R.QUEUED, R.WAITING_COMPUTE})   # 能被调序的：排队中、等模型


class NotQueued(Exception):
    """这件事不在排队（在做、已做完、不存在）：调序没有意义。"""


def job_id_of(app: "App", kind: str, key: str) -> str:
    """闸门票 / 工单 / 触发 (kind, key) 在登记表里的 job_id（工单按所属触发合进同一个 job）。"""
    from . import admission

    if kind == "card_gen":
        return f"card_gen:{key}"
    return admission.job_id_of(kind, key, app)


def band_of(app: "App", job_id: str) -> tuple[int, float]:
    """(带, 带内顺序)：front 带内最后点的排最前（-pinned_at），back 带内最后点的排最后（+pinned_at），其余 (1, 0)。"""
    reg = _reg(app)
    j = reg.jobs.get(job_id) if reg is not None else None
    if j is None or j.user_pin not in BAND or j.user_pin == "none":
        return 1, 0.0
    return BAND[j.user_pin], (-j.pinned_at if j.user_pin == "front" else j.pinned_at)


def sort_key(app: "App", job_id: str, rank: int, enq: float, key: str, delegated_rank: int) -> tuple:
    """队列里一件的排序键。"""
    band, order = band_of(app, job_id)
    return (0 if rank == delegated_rank else 1, band, order, rank, enq, key)


def order_sql(app: "App", column: str) -> tuple[str, tuple]:
    """给 SQL 的 ORDER BY 前面加一段按 user_pin 排的 CASE（触发队列用）：没调过序的不出现，没人调过 → ("", ())，SQL 不变。
    column 是触发的 trigger_id（登记表里触发的 job 是 card_gen:trg:<id>）。"""
    reg = _reg(app)
    if reg is None:
        return "", ()
    pinned = [(j, tid) for j in reg.jobs.values() if j.live and j.kind == "card_gen" and j.key.startswith("trg:") and j.user_pin in ("front", "back") and (tid := j.key.removeprefix("trg:"))]
    if not pinned:
        return "", ()
    pinned.sort(key=lambda p: (BAND[p[0].user_pin], -p[0].pinned_at if p[0].user_pin == "front" else p[0].pinned_at))
    whens, params = [], []
    for i, (j, tid) in enumerate(pinned):
        whens.append("WHEN ? THEN ?")
        params += [tid, -1000 + i if j.user_pin == "front" else 1000 + i]
    return f"CASE {column} {' '.join(whens)} ELSE 0 END, ", tuple(params)


def stable_sort(app: "App", rows: list, job_id_fn: Any) -> list:
    """队列里的行按用户调序的带稳定排一遍（先做的在前、往后放的在后，其余保持原来的先后）。"""
    if not rows:
        return rows
    return sorted(rows, key=lambda r: band_of(app, job_id_fn(r)))


def pins(app: "App") -> dict[str, str]:
    """登记表里现在被调过序的：{job_id: front|back}（运行中心行、测试读）。"""
    reg = _reg(app)
    return {j.job_id: j.user_pin for j in (reg.jobs.values() if reg else ()) if j.live and j.user_pin in ("front", "back")}


def merged_pin(keep: R.Job, dup: R.Job) -> None:
    """同一件被合并（§3.10）：保留最靠前的 user_pin（front 最前，其次 none，其次 back）；front 里取点得更晚的。"""
    if BAND.get(dup.user_pin, 1) < BAND.get(keep.user_pin, 1) or (dup.user_pin == keep.user_pin == "front" and dup.pinned_at > keep.pinned_at):
        keep.user_pin, keep.pinned_at = dup.user_pin, dup.pinned_at


def find(app: "App", kind: str, key: str, job_id: str = "") -> R.Job | None:
    reg = _reg(app)
    if reg is None:
        return None
    tried = [job_id] if job_id else [job_id_of(app, kind, key), f"{kind}:{key}", f"card_gen:{key}", f"card_gen:trg:{key.removeprefix('trg:')}"]
    for jid in tried:
        j = reg.jobs.get(jid)
        if j is not None and j.live:
            return j
    return None


def reorder(app: "App", pin: str, *, kind: str = "", key: str = "", job_id: str = "") -> dict:
    """runs.reorder：先做 / 往后放 / 恢复默认。只对排队中、等模型的有效（NotQueued）。落盘、叫醒各队列（排在最前的下一个就能开）。"""
    if pin not in PINS:
        raise ValueError(f"pin 只能是 {' / '.join(PINS)}")
    jm = app.job_manager
    from . import card

    card.rebook_all(app)  # 排着的触发整体对一遍（静音 / 恢复）；别的排着的事各 owner 已经原生登记
    j = find(app, kind, key, job_id)
    if j is None or j.state not in QUEUEABLE:
        raise NotQueued(job_id or f"{kind}:{key}")
    j.user_pin, j.pinned_at = pin, (0.0 if pin == "none" else jm.clock())
    _reg(app).save()
    wake(app)
    return {"status": "ok", "job_id": j.job_id, "pin": j.user_pin}


def wake(app: "App") -> None:
    """排序变了：叫醒各队列重新看一遍谁是下一个（只叫醒，不改任何状态）。"""
    try:
        gate = getattr(getattr(app, "job_manager", None), "gate", None)
        if gate is not None:
            gate._notify()
        pw = getattr(app, "proactive_work", None)
        if pw is not None:
            pw.pump()
    except Exception:
        log.warning("调序：叫醒队列出错（顺序已经记下）", exc_info=True)
