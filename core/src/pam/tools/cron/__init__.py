# cron 工具：定时任务的建、改、删、立即运行、运行记录和调度状态。（X35 拆分，纯搬家）
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import TYPE_CHECKING

from ...base import design, locale as i18n
from ...works.builders import tool_cron_artifact_action
from ...store.db import new_id, now
from ...tasking.tasks import DONE
from ...base.tool_api import ALL, Action, action_tool
from .. import ToolRegistry
from .._schema import INT, RULES, STR

log = logging.getLogger("pam.tools.cron")

if TYPE_CHECKING:
    from ...app import App




def cron_until(app, v) -> float | None:
    """until（截止时间）：ISO 日期或日期时间，按用户时区；没给 → None。格式不对抛 ValueError。"""
    from datetime import time

    if v in (None, ""):
        return None
    s = str(v).strip()
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        raise ValueError(f"until 要写成 2026-11-20 或 2026-11-20T18:00：{s}") from None
    if len(s) <= 10:  # 只给日期：当天结束
        d = datetime.combine(d.date(), time(23, 59))
    return (d if d.tzinfo else d.replace(tzinfo=app.tasks.tz)).timestamp()


def _iso_ts(app, ts):
    from datetime import datetime

    return datetime.fromtimestamp(ts, tz=app.tasks.tz).isoformat(timespec="minutes") if ts else None


GOAL_MAX = 120  # 目标标题上限（跟任务标题同口径：卡上一眼能懂，不写成一整句话）


def goal_spec(a: dict) -> dict | None:
    """`goal` 参数：可以只给标题字符串，也可以给 {title, summary, description, category}。
    给空 / 没给 → None（这一次只建任务，老调用方不用改）。
    """
    v = a.get("goal")
    if isinstance(v, str):
        v = {"title": v}
    if not isinstance(v, dict):
        return None
    title = str(v.get("title") or "").strip()
    if not title:
        return None
    out = {"title": title}
    for k in ("summary", "description"):
        if str(v.get(k) or "").strip():
            out[k] = str(v[k]).strip()
    if str(v.get("category") or "").strip():
        out["category"] = str(v["category"]).strip()
    return out


def _new_goal(app, spec: dict) -> dict:
    """把这次要跟的事记成一个目标（source=user_goal：它出现在目标页，用户自己能改名 / 标完成）。
    和任务在同一轮里写：目标先建，任务建不成再把它撤掉，不留半截。"""
    g = app.goals.create(spec["title"], spec.get("summary", ""), spec.get("description", ""), category=spec.get("category"))
    return {"goal_id": g["goal_id"], "title": g["title"]}


async def cron_add(app, ctx, a):
    cap = design.policy("goals").get("tasks.title_max_chars", 120)
    if len((a.get("title") or "").strip()) > cap:
        return {"error": f"标题最多 {cap} 个字，换一个用户一眼能懂的短说法"}
    # 他不在场的那一轮（投递 / 后台）不替他建目标，只认 ctx 里已有的归属；
    # 已经给了 goal_id（挂到现成的目标上）就不再新建一个，免得同一件事多出一条目标
    spec = goal_spec(a) if (ctx.audience in USER and not a.get("goal_id")) else None
    if spec and len(spec["title"]) > GOAL_MAX:
        return {"error": f"目标标题最多 {GOAL_MAX} 个字，换一个用户一眼能懂的短说法"}
    from ...base import schedule as sch

    a = {**a, "schedule_key": sch.normalize(a["schedule_key"])}
    # 排程先校验：写错时不建目标（也不建 goals/<slug>/ 工作文件），照旧把 ScheduleError 抛给上层
    sch.validate(a["schedule_key"])
    try:
        until = cron_until(app, a.get("until"))
    except ValueError as e:
        return {"error": str(e)}
    if ctx.audience not in USER:  # 用户不在场（投递回合等）→ 后台建：走 tasks.track，必须有结束条件和跟踪对象，同一对象不重复建（主动性设计 §5）
        try:
            r = app.tasks.track(a["title"], a["prompt"], a["schedule_key"], done_when=a.get("done_when") or "", object_key=a.get("object_key") or "",
                                until_at=until, goal_id=a.get("goal_id") or ctx.goal_id,
                                source={"by": ctx.origin, "audience": ctx.audience, "session_id": ctx.session_id, "job_id": ctx.job_id})
        except ValueError as e:
            return {"error": str(e)}
        t = app.tasks.get(r["job_id"])
        return {**r, "schedule_key": t["schedule_key"], "next_run_at": _iso_ts(app, t["next_run_at"]), "done_when": t["done_when"],
                "until": _iso_ts(app, t["until_at"]), "delivers_to": "主聊天"}
    goal = _new_goal(app, spec) if spec else None
    job_id = new_id("job")
    created_job_id = job_id

    def _rollback_new() -> None:
        """建目标之后的任一步失败：撤掉刚建的定时任务与目标，不留半截孤儿。"""
        if created_job_id:
            try:
                if app.db.one("SELECT 1 AS x FROM tasks WHERE job_id=?", (created_job_id,)):
                    app.tasks.delete(created_job_id)
            except Exception:  # 清理失败不掩盖原始错误
                log.exception("定时任务回滚：删除刚建的任务 %s 失败", created_job_id)
        if goal:
            try:
                app.goals.discard_new(goal["goal_id"])
            except Exception:
                log.exception("定时任务回滚：撤销刚建的目标 %s 失败", goal["goal_id"])

    try:
        t = app.tasks.create(a["title"], a["prompt"], a["schedule_key"], goal_id=(goal or {}).get("goal_id") or a.get("goal_id") or ctx.goal_id,
                             acceptance_rules=a.get("acceptance_rules"), done_when=a.get("done_when"), until_at=until, object_key=a.get("object_key"),
                             created_by="user", remind=a.get("reminder"), job_id=job_id)
        created_job_id = t["job_id"]
        app.tasks.set_state(created_job_id, session_id=ctx.session_id, touch=False)
        delivers = "主聊天" if ctx.session_id == app.session_store.main_session_id() else "这个对话（归档或删除后改发主聊天）"
        out = {"job_id": t["job_id"], "title": t["title"], "schedule_key": t["schedule_key"], "next_run_at": when(app, t["next_run_at"]), "goal_id": t["goal_id"],
               "delivers_to": delivers, "reminder": t["remind"] or "none"}
        if goal:  # 一起建的：两样都落地了才这么回（有 goal_id 才能说「记成目标了」）
            out["goal"] = {**goal, "tasks": len(app.tasks.list(goal_id=goal["goal_id"]))}
        if t["done_when"] or t["until_at"]:
            out.update(done_when=t["done_when"], until=_iso_ts(app, t["until_at"]))
        return out
    except sch.ScheduleError:  # 排程写错：照旧抛给上层（它自己会变成一句人话的错误回执），但刚建的目标要一起撤掉
        _rollback_new()
        raise
    except ValueError as e:  # 任务没建成：刚建的目标一起撤掉，不留一条没人跟的目标
        _rollback_new()
        return {"error": str(e)}
    except BaseException:  # 其它任何失败（DB / 状态写入 / 取消 / 退出等）：先补偿回滚，再把原始错误抛给上层
        _rollback_new()
        raise


def when(app, ts: float | None) -> str | None:
    """定时任务工具交给模型的时间：他时区下能直接念的说法（「明天 08:30」），不带 Asia/Shanghai、+08:00（MC25）。"""
    from ...guard.safety import readable_time

    return readable_time(ts, app.tasks.tz, i18n.effective(app))


async def cron_list(app, ctx, a):
    return {"tasks": [{**{k: t[k] for k in ("job_id", "title", "prompt", "schedule_key", "goal_id", "enabled")}, "next_run_at": when(app, t["next_run_at"]),
                       **({"reminder": t["remind"]} if t.get("remind") else {}),
                       **({"done_when": t["done_when"], "until": _iso_ts(app, t["until_at"])} if t["done_when"] or t["until_at"] else {}),
                       **({"object_key": t["object_key"]} if t["object_key"] else {})} for t in app.tasks.list()]}


async def cron_runs(app, ctx, a):
    """运行记录（问“发了没有”时看这个，不拿计划时间当证据）。"""
    app.tasks.get(a["job_id"])
    rows = app.tasks.runs(a["job_id"], limit=max(1, min(int(a.get("limit") or 10), 50)))
    return {"runs": [{"status": r["status"], "trigger": r["trigger"], "started_at": when(app, r["started_at"]), "finished_at": when(app, r["finished_at"]),
                      "delivered": bool(r["message_id"]), "result": (r["result"] or "")[:500], "error": r["error"]} for r in rows]}


WORKER_LOCKED = ("title", "prompt", "done_when", "until")  # 运行中的定时任务不许从任务里改的字段（可以改的只有 schedule_key，和把自己停掉 enabled=false）


def _not_self(ctx, a) -> dict | None:
    """定时任务运行中（worker）只能动这个任务自己，不能改 / 删别的任务。"""
    if ctx.audience == "worker" and a.get("job_id") != ctx.job_id:
        return {"error": "定时任务运行中只能调整这个任务自己，不能改或删别的任务"}
    return None


async def cron_update(app, ctx, a):
    if ctx.audience == "worker":  # 运行中的任务改自己：worker 的输入里不给 job_id（F02），不填就是这个任务；推不推到手机是建任务时定的，运行中不改
        a = {**{k: v for k, v in a.items() if k != "reminder"}, "job_id": a.get("job_id") or ctx.job_id}
    if not a.get("job_id"):
        return {"error": "缺 job_id（cron.list 查）"}
    if err := _not_self(ctx, a):
        return err
    if ctx.audience == "worker":  # 运行中的任务只许调自己的节奏：它读过外来网页 / 邮件，被夹带的话能借改指令、完成条件、期限把自己的下一次改写成别的事，还留下来常驻
        locked = [k for k in WORKER_LOCKED if a.get(k) is not None]
        if a.get("enabled") not in (None, False):  # 停掉自己（不值得再跟了，F-04）是产品设计的出口且只减不增；开启 / 恢复只由用户来
            locked.append("enabled")
        if locked:
            return {"error": "定时任务运行中只能调整下一次什么时候再跑（schedule_key），或把自己停掉（enabled=false）。" + "、".join(locked) + " 要改请告诉用户，由他在聊天里改"}
    cap = design.policy("goals").get("tasks.title_max_chars", 120)
    if a.get("title") is not None and len(str(a["title"]).strip()) > cap:
        return {"error": f"标题最多 {cap} 个字，换一个用户一眼能懂的短说法"}
    from ...base import schedule as sch

    if a.get("schedule_key"):
        a = {**a, "schedule_key": sch.normalize(a["schedule_key"])}
        if ctx.audience == "worker":  # 运行中自己调节奏：和后台建任务同一个下限（tasks.background_min_interval_m），免得把自己改成几分钟一次
            try:
                kind, spec = sch.parse(a["schedule_key"])
                min_m = float(design.policy("goals").get("tasks.background_min_interval_m", 5))
                if kind == "interval" and sch.interval_seconds(spec) < min_m * 60:
                    return {"error": f"最密 {min_m:g} 分钟一次"}
                if kind == "runonce" and app.tasks.get(a["job_id"]).get("done_when"):  # 一次性的跑完任务就结束：还在跟的事会就此没了下文
                    return {"error": "这个任务还在跟一件事，改成一次性的跑完就结束了。N 小时后再看写 interval@Nh，某个钟点再看写 daily@HH:MM"}
            except ValueError as e:
                return {"error": str(e)}
    fields = {k: a[k] for k in ("title", "prompt", "schedule_key", "enabled", "done_when") if k in a}
    if a.get("reminder"):
        fields["remind"] = a["reminder"]
    try:
        if a.get("until"):
            fields["until_at"] = cron_until(app, a["until"])
        out = app.tasks.update(a["job_id"], **fields)
    except ValueError as e:
        return {"error": str(e)}
    return {**out, "next_run_at": _iso_ts(app, out["next_run_at"]), "until_at": _iso_ts(app, out["until_at"])}


async def cron_remove(app, ctx, a):
    if err := _not_self(ctx, a):
        return err
    if ctx.job_id and a.get("job_id") == ctx.job_id:  # 运行中删自己：先送达这次结果再结束（Hermes #111039 remove_after_run），不当场删
        app.tasks.request_finish(ctx.job_id, "removed_by_run")
        return {"finishing": ctx.job_id, "note": "这次的结果会照常发给他，发完这个任务就结束（定时任务页显示已完成）。"}
    await app.tasks.remove(a["job_id"], keep_session=ctx.session_id)  # 任务在自己的运行会话里删自己：这条会话不能边跑边删，下次启动回收
    return {"deleted": a["job_id"]}


USER = frozenset({"chat", "side"})


def _proposal_copy(app, a: dict, *, update: bool) -> dict:
    """修改节奏时沿用任务名，卡面不展示 job_id 或排程表达式。"""
    from ...tasking.schedule_card import when_text

    lang = i18n.effective(app)
    name = str(a.get("title") or "").strip()
    if update and not name:
        job = _job(app, a)
        if job and not job["is_heartbeat"] and job["kind"] == "agent":
            name = job["title"]
    if lang == "en":
        what = "Change scheduled task" if update else "Scheduled task"
        if name:
            what += f" “{name}”"
    else:
        what = "调整定时任务" if update else "定时任务"
        if name:
            what += f"「{name}」"
    details = []
    if update and a.get("enabled") is not None:
        details.append(("Resume" if a["enabled"] else "Pause") if lang == "en" else ("恢复" if a["enabled"] else "暂停"))
    if key := a.get("schedule_key"):
        details.append(when_text(str(key), lang, app.tasks.tz))
    return {"what": what, "when": " · ".join(filter(None, details))}


# 投递回合里交回后台结果的那一轮也能建任务跟一件事（C4，bugs-0.3.9.3 T3）；主动消息那一轮不给（tools.PROACTIVE_WITHHELD）。改、删、立即运行仍只在他在的对话里
ADD = USER | {"delivery"}


_BG: set[asyncio.Task] = set()  # 后台运行的引用，防止被回收


SCHEDULE_HELP = ("schedule_key：runonce@2026-11-01T09:00 | interval@30m | hourly@15 | daily@09:00 | weekly@mon,wed-09:00 | "
                 "monthly@1,15-09:00 | yearly@3:15-09:00")


def _job(app: "App", a: dict) -> dict | None:
    try:
        return app.tasks.get(str(a.get("job_id") or ""))
    except KeyError:
        return None


async def _view(app, ctx, a):
    t = _job(app, a)
    if not t or t["is_heartbeat"]:  # 内置后台作业不给模型看
        return {"error": "没有这个定时任务（cron.list 查 job_id）"}
    state = "done" if t["enabled"] == DONE else "active" if t["enabled"] == 1 else "paused"
    runs = app.tasks.runs(t["job_id"], limit=3)
    return {"job_id": t["job_id"], "title": t["title"], "prompt": t["prompt"], "schedule_key": t["schedule_key"], "state": state,
            "paused_reason": t.get("paused_reason"), "goal_id": t["goal_id"], "next_run_at": when(app, t["next_run_at"]),
            "done_when": t["done_when"], "until": when(app, t["until_at"]), "finished_reason": t["finished_reason"], "created_by": t["created_by"],
            "reminder": t.get("remind") or "none",
            "running": bool(app.tasks.running_run(t["job_id"])),
            "recent_runs": [{"run_id": r["run_id"], "status": r["status"], "trigger": r["trigger"], "started_at": when(app, r["started_at"]),
                             "finished_at": when(app, r["finished_at"]), "delivered": bool(r["message_id"]), "result": (r["result"] or "")[:300],
                             "error": r["error"]} for r in runs]}


async def _run(app, ctx, a):
    t = _job(app, a)
    if not t or t["is_heartbeat"]:
        return {"error": "没有这个定时任务（cron.list 查 job_id；内置后台作业不能手动跑）"}
    if t["enabled"] == DONE:
        return {"error": "这个一次性任务已经跑完了"}
    rid = app.tasks.claim_run(t["job_id"], "manual")
    if rid is None:
        return {"error": "这个任务正在跑，等它跑完再试（cron.view 看进度）"}
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return {"error": "现在不能在后台运行"}
    tk = loop.create_task(app.tasks.run(rid))
    _BG.add(tk)
    tk.add_done_callback(_BG.discard)
    return {"run_id": rid, "job_id": t["job_id"], "note": "已在后台开始运行；结果会作为一条消息发回创建这个任务的对话（那个对话已归档或删除时发主聊天），不用在这里等，也不要重复运行。cron.runs 可查结果。"}


async def _finish(app, ctx, a):
    """worker 判断结束条件达成：只对正在运行的这个任务自己，这次结果送达后任务结束（不在送达前删，Hermes #111039）。"""
    if not ctx.job_id or not _job(app, {"job_id": ctx.job_id}):
        return {"error": "只有定时任务运行中能用，用来结束这个任务自己"}
    app.tasks.request_finish(ctx.job_id, str(a.get("reason") or ""))
    return {"finishing": True, "note": "这次的结果照常写给他（说清现在的情况、告诉他这件事不再跟了），发出后这个任务就结束。"}


async def _status(app, ctx, a):
    s = app.tasks.status()
    nxt = s["next"]
    return {"enabled_tasks": s["enabled_tasks"],
            "next": {**nxt, "next_run_at": when(app, nxt["next_run_at"])} if nxt else None,
            "running": [{**r, "started_at": when(app, r["started_at"])} for r in s["running"]],
            "scheduler_alive": s["daemon_heartbeat_at"] is not None and now() - s["daemon_heartbeat_at"] <= max(30, app.cfg.tick_s * 3),
            "scheduler_heartbeat_at": when(app, s["daemon_heartbeat_at"])}


GOAL_ARG = {"type": "object",
            "description": "一起记成一个目标并挂上这条任务（盯盘 / 持续跟一件事时用，Tier 1 直接建，不要先问他要不要）："
                           "标题写他在跟的那件事，说明里写清范围和他定的界限。回来带 goal_id，两边互相可查。也可以只给标题字符串。",
            "properties": {"title": STR, "summary": STR, "description": STR, "category": STR},
            "required": ["title"]}


def register(reg: ToolRegistry) -> None:
    JOB = {"job_id": STR}
    END = {"done_when": STR, "until": STR}
    REMIND = {"reminder": {"type": "string", "enum": ["plain", "check", "none"],
                           "description": "这是不是他要的提醒（到点会推到他的手机和电脑）：plain = 纯提醒，到点把 prompt 原样发给他、不跑模型，prompt 直接写对他说的那句话"
                                          "；check = 先查再提醒，到点照 prompt 去查，结果当提醒推给他；none / 不写 = 普通定时任务，结果只发进对话、不推通知"}}
    # 同意分级（W2）：建 / 改定时任务会长期留着，声明 commit；只说方案时 tools.stage 把它改成提议。
    # effect_args 是提议卡上一眼能看懂的摘要（做什么、什么时候）。
    ADD_FX = lambda app, a: _proposal_copy(app, a, update=False)  # noqa: E731
    UPD_FX = lambda app, a: _proposal_copy(app, a, update=True)  # noqa: E731
    reg.register(action_tool("cron", "定时任务：按时间表自动跑一轮 agent，结果作为一条消息发回创建它的对话（在旁聊里建的就发回那条旁聊；已归档或删除时发主聊天）。", {
        "add": Action(cron_add, {"title": STR, "prompt": STR, "schedule_key": STR, "goal_id": STR, "goal": GOAL_ARG, "acceptance_rules": RULES, **END, "object_key": STR, **REMIND},
                      ["title", "prompt", "schedule_key"],
                      f"创建定时任务（Tier 1 低风险内部写入：这一轮直接建，不要只给口头方案、也不要先出一张确认卡等他点；只有他明确说只要方案、先别做时才先不动手）。{SCHEDULE_HELP}。"
                      "盯盘 / 持续跟同一件事（价格、库存、到货、进度）：任务和目标一起写（这一条带 goal 参数，建任务的同时把目标也建上），回来两个 id 都有才算做完；"
                      "他已经说了在跟什么就直接建，不要先出一张选项卡问他「要不要盯」，做完再说节奏和下一次什么时候看。"
                      "这是唯一会把提醒真正设上的地方：提醒、定时、日程类需求必须先调用这个动作并成功拿到返回的 job_id，"
                      "拿到之后才可以对他说「设好了」；没调到、报错、或者还没调，一律不许说「已帮你设好 / 我记着了，到点提醒你」——口头答应不算设上，"
                      "结果里没有 job_id 就是没建成，照实说这次没设上、卡在哪。prompt 要自成一体，运行时看不到这段对话：写清做什么、看哪里、什么情况下不用发，他没再说一遍、这件事用得上的事实也写在里面。他要你到点提醒他的，写 reminder（只说一句的用 plain，要先查一下再提醒的用 check）。跟一件会结束的事（快递、订单、等回复）时写 done_when"
                      "（什么情况算结束，如「物流显示已签收」，每次运行会检查，满足就发完这次结果后自动停）和可选 until（截止日期 2026-11-20 或 2026-11-20T18:00，到了自动停），"
                      "object_key 写跟的对象（订单号、快递单号或那件事的短名），同一对象已有任务就不会再建。后台（没有用户在场）建时 done_when 和 object_key 必填，结果发主聊天。",
                      audiences=USER | {"delivery"}, effect="commit", effect_args=ADD_FX),
        "list": Action(cron_list, {}, [], "列出定时任务，含每个任务保存的完整说明（prompt）。改任务前先读它。", audiences=ALL),
        "view": Action(_view, JOB, ["job_id"], "看一个任务的完整说明、状态、结束条件、下次运行时间和最近 3 次运行。", audiences=ALL),
        "update": Action(cron_update, {**JOB, "title": STR, "prompt": STR, "schedule_key": STR, "enabled": {"type": "boolean"}, **END, **REMIND}, [],
                         "修改定时任务（title/prompt/schedule_key/enabled/done_when/until/reminder）。Tier 1 低风险内部写入："
                         "他要改时间、改说明、停掉这个任务，这一轮直接改，不要只给口头方案。改 prompt 要交完整的新说明，不是只写改动。"
                         "和 cron.add 一样：改完拿到返回的 job_id 才能说改好了，没调到就说没改成、卡在哪。"
                         "定时任务运行中只能改这个任务自己（不用填 job_id）：改 schedule_key 定下次什么时候再运行。", audiences=USER | {"worker"},
                         effect="commit", effect_args=UPD_FX),
        "remove": Action(cron_remove, JOB, ["job_id"], "删除定时任务。", audiences=USER | {"worker"}),
        "finish": Action(_finish, {"reason": STR}, ["reason"],
                         "定时任务运行中用：这个任务的结束条件已经满足（reason 写依据，如「物流显示 11-12 已签收」）。这次结果照常发给他，发出后任务结束、不再运行。只作用于正在运行的这个任务。"
                         "这次没读到、查不到不算满足；截止时间到了系统会自动停，不用调这个。",
                         audiences=frozenset({"worker"})),
        "run": Action(_run, JOB, ["job_id"], "立即在后台跑一次（不改排程）。返回 run_id；结果会发回创建任务的对话。", audiences=USER),
        "runs": Action(cron_runs, {**JOB, "limit": INT}, ["job_id"],
                       "看一个任务最近的运行记录：状态、触发方式、时间、是否发出了消息、结果摘要、错误。", audiences=USER),
        "status": Action(_status, {}, [], "调度器状态：启用的任务数、下一个要跑的、正在跑的、调度器是否在运行。", audiences=ALL),
        "add_artifact_action": Action(tool_cron_artifact_action, {"artifact_id": STR, "instruction": STR, "schedule_key": STR, "title": STR},
                                      ["artifact_id", "instruction", "schedule_key"],
                                      "给产物挂一个定时任务：按 schedule_key 定时按 instruction 原地更新这个产物（例如每周一刷新表格里的数字）。", audiences=USER),
    }, resident=False, summary="定时任务：建、改、删、立即运行、查运行记录和调度状态，也能给产物挂定时更新",
       read_only=("list", "view", "runs", "status"), volatile=("runs", "status"), approval="never"))
