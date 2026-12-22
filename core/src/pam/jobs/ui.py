# 运行中心「行」：读登记表出行（docs/design/task-system.md；M44-e 起这是运行中心唯一的行，旧的 runs 列表已删，没有开关）。
# 今天的运行中心把几处各写各的行拼在一起：交办那几类、模型回合、后台、闸门票……开了 card.workers 以后排队的工单没有闸门票，只在登记表里，旧的行读不到它；
# 「生成卡片」又有主动判断 / 主动准备 / 主动帮你准备内容三个名字。这里一次读登记表：
#   · 每个 job 一行，用户看到的话（类、阶段、状态、为什么在等、你调过的顺序、能做哪几个操作）都由 Core 按实例语言写好，各端只管画，不再各自翻译；
#   · 生成卡片（card_gen）汇总成一行：在做几个 · 排队几个 · 等模型几个，展开才是逐条（逐条有 先做 / 往后放 / 取消）；
#   · 交办的子项记在交办根名下的，跟着根显示（parent）；
#   · 总暂停时排着的后台活写「已暂停」；你的事不受影响。
# 字段是 runs.status.jobs_ui（始终带）；gate / failed / envs 照旧；各端只读它，不再回退读别的字段。
from __future__ import annotations
from . import gate_of

import logging
from typing import TYPE_CHECKING

from ..base import locale as i18n
from ..base.timeconv import ms
from . import card, control, pins, view
from . import registry as R

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.jobs")
# 登记表的 kind → runs.stop 认的 kind（runs.stop 的 key 同 Job.key）
STOP_KIND = {"loop_round": "loop", "scheduled_run": "scheduled", "workflow_run": "workflow", "phone_task": "phone", "browser_task": "browser",
             "pipeline_step": "pipeline", "subagent": "subagent", "command": "command", "delegated": "delegated", "card_gen": "card_gen"}
ORDER = {R.RUNNING: 0, R.STARTING: 0, R.PARKED: 1, R.AWAITING_USER: 1, R.PAUSED: 2, R.WAITING_COMPUTE: 3, R.QUEUED: 4}


def state_label(state: str, lang: str) -> str:
    """状态词的人话（含 orphaned）：各端画这个字段，不再自己把状态词翻成文字。认不出的词原样返回。"""
    key = f"job.state_label.{state}"
    return i18n.t(key, lang) if key in i18n.STRINGS else state


def _ahead(reg: R.Registry, j: R.Job) -> int:
    """排在它前面还有几件（同样排队的、不算交办档的；调过序的先看带）。"""
    def key(x: R.Job) -> tuple:
        band = pins.BAND.get(x.user_pin, 1)
        return (band, -x.pinned_at if x.user_pin == "front" else x.pinned_at if x.user_pin == "back" else 0.0, x.enq_at or 0.0, x.key)

    me = key(j)
    return sum(1 for x in reg.jobs.values() if x.live and x.state in pins.QUEUEABLE and x.job_id != j.job_id and not x.delegated and key(x) < me)


def _row(app: "App", reg: R.Registry, j: R.Job, lang: str, now: float, reorder_on: bool) -> dict:
    state = control.display_state(app, j)
    queued = state in pins.QUEUEABLE
    ahead = _ahead(reg, j) if queued and state == R.QUEUED else 0
    if state == R.RUNNING or state == R.STARTING:
        why = i18n.t("job.state.running", lang)
    elif j.state == R.QUEUED and state == R.PAUSED:
        why = i18n.t("job.state.paused.total", lang)
    else:
        why = view.text(j, lang, n=ahead) or ""
    pin_text = {"front": i18n.t("job.state.queued.pinned_front", lang), "back": i18n.t("job.state.queued.pinned_back", lang)}.get(j.user_pin, "") if queued else ""
    stop = {"kind": STOP_KIND.get(j.kind, j.kind), "key": j.key}
    if j.kind == "scheduled_run":  # 停止目标是这次运行自己的 run_id（不是任务 id，也不是闸门票的 key）
        rid = control.active_run_id(app, j.key.removeprefix("sched:"))
        if rid:
            stop = {"kind": "scheduled", "key": rid}
    tk = control._gate_ticket_key(app, j) if queued else None
    if tk is not None:
        t = gate_of(app).tickets[tk]
        if j.kind != "scheduled_run":
            stop = {"kind": t.kind, "key": tk}                                # 闸门里排着的：runs.stop 认的是票的 kind / key
        if state == R.QUEUED:
            why = gate_of(app).why_of(t, lang)                                # 排着的票：为什么在等由闸门说（模型正忙 / 到了总数上限）
    if queued:
        # 排队的取消：闸门里排着的那张票，只有主人接了收尾钩子（gate.hooks）才真停得住——票撤了、主人下一拍又用同一个 key 排回来，
        # 按下去等于没按（摄入按来源排队：没有批次身份，它的主人也不认这张票）。没有票的排队卡片 / 交办、定时运行这一次走各自的收尾，照旧能取消。
        gate = gate_of(app)
        can_cancel = tk is None or (gate is not None and stop["kind"] in ("scheduled", *gate.hooks))
    else:
        can_cancel = j.kind in ("command", "subagent", "workflow_run", "browser_task", "phone_task", "scheduled_run")
    actions: list[dict] = []
    if reorder_on and queued:
        actions = [{"id": "front", "label": i18n.t("job.action.front", lang)}, {"id": "back", "label": i18n.t("job.action.back", lang)}]
        if j.user_pin in ("front", "back"):
            actions.append({"id": "none", "label": i18n.t("job.action.reset", lang)})
    if can_cancel:
        actions.append({"id": "cancel", "label": i18n.t("job.action.cancel", lang)})
    waited = max(0.0, now - (j.wait_since or j.enq_at)) if queued else 0.0
    return {"job_id": j.job_id, "kind": j.kind, "key": j.key, "stop": stop, "title": j.label,
            "kind_label": view.kind_label(j, lang), "stage_label": view.stage_label(j, lang), "state": state,
            "state_label": state_label(state, lang), "why": why, "pin": j.user_pin if j.user_pin in ("front", "back") else "none",
            "pin_text": pin_text, "position": ahead + 1 if state == R.QUEUED else 0, "ahead": ahead, "owner": j.owner, "delegated": j.delegated,
            "parent": j.parent or None, "session_id": j.session_id or None, "started_at": ms(j.admitted_at or j.state_since or j.enq_at),
            "waited_s": int(waited), "merged_n": j.merged_n, "actions": actions}


def payload(app: "App") -> dict | None:
    """runs.status.jobs_ui：{rows:[…], card_gen:{label, running, queued, waiting, paused, text, items:[…]}|None, paused}；读登记表出错 → None（runs.status 给空行）。"""
    jm = getattr(app, "job_manager", None)
    if jm is None:
        return None
    try:
        card.rebook_all(app)  # 总开关 / 静音变了会让排着的触发整体变成已暂停（或恢复）；别的事各 owner 已经原生登记
        reg = jm.registry
        lang, now = i18n.effective(app), jm.clock()
        reorder_on = True
        jobs = [j for j in reg.jobs.values() if j.live and j.via != "heavy"]  # 重活不进统一行（运行中心另有 heavy 一栏）
        jobs.sort(key=lambda j: (ORDER.get(control.display_state(app, j), 5), j.enq_at or 0.0, j.key))
        rows, cards = [], []
        for j in jobs:
            r = _row(app, reg, j, lang, now, reorder_on)
            (cards if j.kind == "card_gen" else rows).append(r)
        out: dict = {"rows": rows, "card_gen": None, "paused": bool(app.background.paused())}
        gate = gate_of(app)
        deg = gate.degraded() if gate is not None else None
        if deg:  # 准入闸门自己出过错、已放行：运行中心说一声（放行行为不变，只是让它看得见）
            out["notice"] = {"kind": "gate_degraded", "text": deg["text"], "count": deg["count"], "since": deg["since"]}
        if cards:
            n = {"running": sum(1 for r in cards if r["state"] in (R.RUNNING, R.STARTING, R.PARKED)), "queued": sum(1 for r in cards if r["state"] in (R.QUEUED, R.PAUSED)),
                 "waiting": sum(1 for r in cards if r["state"] == R.WAITING_COMPUTE)}
            out["card_gen"] = {"label": i18n.t("job.kind.card_gen", lang), **n, "text": i18n.t("job.card.summary", lang, r=n["running"], q=n["queued"], w=n["waiting"]), "items": cards}
        return out
    except Exception:  # 运行中心照常出，统一行读不出来就不带这个字段，各端画旧的行
        log.warning("运行中心统一行读登记表出错，这次不带", exc_info=True)
        return None
