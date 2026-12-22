# goal / tracking 工具：用户目标和替他追踪的事（含 loop）。（X35 拆分，纯搬家）
from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from ...base import design, locale as i18n
from ...base.goal_kind import is_user_goal
from ...store.db import now
from ...base.tool_api import Action, action_tool
from .. import ToolRegistry, err
from .._schema import INT, RULES, STR, STRS, USER_FACING, WRITERS

if TYPE_CHECKING:
    pass


U, W = USER_FACING, WRITERS
CS = frozenset({"chat", "side"})  # 写类 / 只在用户对话里


async def goal_create(app, ctx, a):
    source = a.get("source", "user_goal")
    if source == "assistant_tracking" and not design.policy("goals").get("tracking.enabled", False):
        return {"error": "现在不开追踪项：和用户目标有关的记在那个目标上，要提醒的用 cron.add"}
    g = app.goals.create(a["title"], a.get("summary", ""), a.get("description", ""), parent_id=a.get("parent_id"),
                         source=source, momentum=a.get("momentum", ""), acceptance_rules=a.get("acceptance_rules"), category=a.get("category"))
    out = {"goal_id": g["goal_id"], "title": g["title"], "thread_session_id": g["thread_session_id"]}
    if source == "user_goal" and design.policy("goals").get("goals.goal_file", True):
        out["goal_file"] = app.goals.goal_file(g)  # 工作文件 goals/<slug>/GOAL.md（P2-2）：了解到的情况和约束记在这里
    return out


GOAL_TOOL_FIELDS = ("title", "summary", "description", "momentum", "momentum_status", "status", "category")  # parent_id / source 不经模型工具改（子目标层数、追踪开关）


WORKER_GOAL_FIELDS = ("momentum", "momentum_status")  # 定时任务只更新进展（GT-W12）；完成要用户确认（GT-G12）


def worker_goal(ctx, a) -> str | None:
    """worker 只能动自己任务所属的目标；goal_id 不用填。返回 None 表示这次任务不属于目标。"""
    return ctx.goal_id if ctx.audience == "worker" else (a.get("goal_id") or ctx.goal_id)


async def goal_update(app, ctx, a):
    if a.get("status") not in (None, "active", "completed"):  # 用户目标只有进行中和完成；想放一放就记一条（Muse docs/goals.md）
        return {"error": "status 只能是 active 或 completed；用户想先放一放，用 goal.add_update 记一条，之后少提"}
    gid = worker_goal(ctx, a)
    if not gid:
        return {"error": "这次任务不属于任何目标" if ctx.audience == "worker" else "缺 goal_id"}
    allowed = WORKER_GOAL_FIELDS if ctx.audience == "worker" else GOAL_TOOL_FIELDS
    if ctx.audience == "worker" and any(a.get(k) is not None for k in GOAL_TOOL_FIELDS if k not in allowed):
        return {"error": "定时任务里只能更新 momentum 和 momentum_status；目标完成要用户确认"}
    if ctx.audience == "worker" and a.get("kind") == "run_log":  # 模型声明这条写的是这次运行的记录、不是目标本身的进展：不写进副标题
        try:
            g = app.goals.get(gid)
        except KeyError:
            return {"error": "目标不存在"}
        return {**{k: g[k] for k in ("goal_id", "title", "momentum", "momentum_status", "status")}, "skipped": "run_log"}
    try:
        g = app.goals.update(gid, **{k: a[k] for k in allowed if k in a})
    except KeyError:  # goal_id 不存在（goal.update / tracking.update 同一个实现）：别把 KeyError 原样抛给模型
        return {"error": "目标不存在"}
    out = {k: g[k] for k in ("goal_id", "title", "momentum", "momentum_status", "status")}
    return {**out, **parent_hint(app, gid)} if a.get("status") == "completed" else out


def parent_hint(app, gid: str) -> dict:
    """刚完成的子目标是父目标的最后一个：结果里带上父目标，提示问用户要不要收尾（不替用户标完成）。"""
    p = app.goals.parent_ready(gid)
    if not p:
        return {}
    if i18n.effective(app) == "en":
        hint = f"All sub-goals of “{p['title']}” are done now. Ask the user whether to mark it completed too; do not mark it yourself."
    else:
        hint = f"「{p['title']}」的子目标都完成了：问用户要不要把它也标完成，别自己标。"
    return {"parent_ready": {**p, "hint": hint}}


async def goal_dismiss_lead(app, ctx, a):
    return app.studying.dismiss_lead(a.get("title", ""))


async def goal_add_update(app, ctx, a):
    gid = worker_goal(ctx, a)
    if not gid:
        return {"error": "这次任务不属于任何目标" if ctx.audience == "worker" else "缺 goal_id"}
    try:
        return app.goals.add_update(gid, a["title"], a.get("summary", ""))
    except KeyError:  # goal.add_update / tracking.add_entry 同一个实现
        return {"error": "目标不存在"}


async def goal_list(app, ctx, a):
    st = a.get("status") or "active"
    src = a.get("source") or None
    rows = app.goals.list(None if st == "all" else st, source=src)
    if src == "user_goal":  # 「用户自己的目标」不含 Familiar 从别的 AI 工具会话接来的（它们 source 也是 user_goal，一百个也有，会把真目标淹掉）
        rows = [g for g in rows if is_user_goal(g)]
    return {"goals": [{k: g[k] for k in ("goal_id", "title", "summary", "momentum", "momentum_status", "status", "category")} for g in rows]}


async def goal_get(app, ctx, a):
    """一个目标的说明和时间线（GT-G13）：用户定的界限、偏好记在 description 和时间线上，帮这个目标之前读它。"""
    gid = worker_goal(ctx, a)
    if not gid:
        return {"error": "这次任务不属于任何目标" if ctx.audience == "worker" else "缺 goal_id"}
    try:
        g = app.goals.get(gid)
    except KeyError:
        return {"error": "目标不存在"}
    limit = max(1, min(int(a.get("limit") or 10), 50))
    gf = app.goals.goal_file(g) if (g.get("source") or "user_goal") == "user_goal" and design.policy("goals").get("goals.goal_file", True) else None
    return {**{k: g[k] for k in ("goal_id", "title", "summary", "description", "momentum", "momentum_status", "status", "category")},
            **({"goal_file": gf} if gf else {}),
            "sub_goals": [{k: c[k] for k in ("goal_id", "title", "status", "momentum")} for c in g["children"]],
            # 挂在它上面的定时任务（cron.add 带 goal 落的那条）：两边互相可查，改节奏前先看这里，别重复新建
            "tasks": [{k: t[k] for k in ("job_id", "title", "schedule_key", "enabled")} for t in app.tasks.list(goal_id=gid)],
            "updates": [{"title": u["title"], "summary": u["summary"], "at": u["effective_at"]} for u in g["updates"][:limit]]}


CAT = {"type": "string", "enum": ["health", "relationships", "money", "career", "interests", "productivity", "something_else"]}


MOM = {"type": "string", "enum": ["on_track", "at_risk", "behind"],
       "description": "只能三选一：on_track 进展顺利 / at_risk 有风险、可能赶不上 / behind 已经落后或卡住（等人、走不通也填 behind）"}


GOAL_ST = {"type": "string", "enum": ["active", "completed", "all"], "description": "不填 = 进行中（active）；all = 所有状态"}


TRACK_ST = {"type": "string", "enum": ["active", "completed", "retired", "all"], "description": "不填 = 进行中（active）；all = 所有状态"}


GOAL_FIELDS = ("goal_id", "title", "summary", "momentum", "momentum_status", "status", "category")


def _check_source(app, ctx, a, want: str) -> dict | None:
    """goal 只动用户目标，tracking 只动追踪项；定时任务（worker）只动所属的那一项，不在这里拦。"""
    gid = a.get("goal_id") or ctx.goal_id
    if ctx.audience == "worker" or not gid:
        return None
    r = app.db.one("SELECT source FROM goals WHERE goal_id=?", (gid,))
    if r and (r["source"] or "user_goal") != want:
        return {"error": "这是追踪项，用 tracking 工具" if want == "user_goal" else "这是用户目标，用 goal 工具"}
    return None


def _scoped(h, want: str):
    async def run(app, ctx, a):
        return _check_source(app, ctx, a, want) or await h(app, ctx, a)
    return run


async def _goal_new(app, ctx, a):
    # 旧名 user_goal.create 带 source=assistant_tracking 时照旧建追踪项（别名期兼容）；goal 工具本身不露 source
    return await goal_create(app, ctx, {**a, "source": "assistant_tracking" if a.get("source") == "assistant_tracking" else "user_goal"})


async def _tracking_new(app, ctx, a):
    return await goal_create(app, ctx, {**a, "source": "assistant_tracking", "parent_id": None})


def _lister(source: str):
    async def run(app, ctx, a):
        return await goal_list(app, ctx, {**a, "source": a.get("source") or source})
    return run


def _searcher(source: str):
    async def run(app, ctx, a):
        q = str(a.get("query") or "").strip()
        if not q:
            return {"error": "缺 query"}
        st = a.get("status") if a.get("status") not in (None, "", "all") else None
        gs = app.goals.search(q, status=st, source=source, limit=max(1, min(int(a.get("limit") or 10), 30)), own=source == "user_goal")  # 接来的目标不混进「用户自己的目标」
        return {"goals": [{k: g[k] for k in GOAL_FIELDS} for g in gs]}
    return run


def _status_setter(source: str, allowed: tuple[str, ...]):
    async def run(app, ctx, a):
        st = a.get("status")
        if st not in allowed:
            return {"error": f"status 只能是 {' / '.join(allowed)}"}
        gid = a.get("goal_id") or ctx.goal_id
        if not gid:
            return {"error": "缺 goal_id"}
        bad = _check_source(app, ctx, a, source)
        if bad:
            return bad
        try:
            g = app.goals.update(gid, status=st)
        except (KeyError, ValueError) as e:
            return err(e)
        out = {k: g[k] for k in ("goal_id", "title", "status")}
        if g.get("ended"):  # 一起结束了的持续推进 / 定时任务 / 子目标：回他时一句话列出来
            out["ended"] = g["ended"]
        return {**out, **parent_hint(app, gid)} if st == "completed" and source == "user_goal" else out
    return run


def _in_round(app, ctx) -> bool:
    """worker 只有在目标 loop 的一圈里才看得到 loop 动作；定时任务的 worker 没有。对话里一直有。"""
    return ctx.audience != "worker" or app.loops.current(ctx.goal_id) is not None


def _round_only(app, ctx) -> bool:
    """存状态、定下次、交结果、说一句：只在一圈里有。对话里没有——对话只管开、看、暂停、恢复、停。"""
    return ctx.audience == "worker" and app.loops.current(ctx.goal_id) is not None


def _fmt(app, ts: float | None) -> str | None:

    return datetime.fromtimestamp(ts, tz=app.tasks.tz).strftime("%Y-%m-%d %H:%M") if ts else None


def _loop_brief(app, g: dict) -> dict:
    v = app.loops.view(g) or {}
    last = v.get("last_run") or {}
    return {"goal_id": g["goal_id"], "title": g["title"], "status": v.get("status"), "reason": v.get("reason"), "done_when": v.get("done_when") or "（一直做）",
            "progress": v.get("progress"), "next": v.get("next"), "rounds": v.get("rounds"), "running": v.get("running"),
            "next_run": _fmt(app, v.get("next_run_at")) or ("等新东西" if v.get("waiting_for") else None),
            "last_run": {"at": _fmt(app, last.get("started_at")), "status": last.get("status"), "note": (last.get("note") or "")[:200]} if last else None,
            "tokens_today": v.get("tokens_today"), **({"system": True} if (g.get("source") or "") == "system" else {}),
            **({"handoff": True} if v.get("origin") else {})}


def _loop_goal(app, ctx, a, need_loop: bool = True) -> tuple[dict | None, dict | None]:
    gid = worker_goal(ctx, a)
    if not gid:
        return None, {"error": "缺 goal_id（goal.loop_list 看有哪些）"}
    g = app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))
    if not g:
        return None, {"error": "目标不存在"}
    if need_loop and not g.get("loop"):
        return None, {"error": "这个目标没开 loop：goal.loop_start 开"}
    return g, None


async def _loop_start(app, ctx, a):
    """模型想开持续推进：提议 + 用户确认（G-04）。已经开着的 loop 改设置 / 马上接着做照旧直接生效（开的那一下他确认过）；
    新开 / 停了再开 / 目标还没建的：先把参数校验一遍（缺 done_when、排程写错在这里就报给模型），通过了存成提议、出确认卡，他点「开始」才真开（loop_proposals.accept，经 app.loops.proposals）。"""
    from ...tasking.loops import parse_wake, until_ts

    gid = a.get("goal_id") or ctx.goal_id
    old = app.db.one("SELECT loop, status, title FROM goals WHERE goal_id=?", (gid,)) if gid else None
    if old and old["loop"] and old["loop"] != "finished":
        return await loop_start_apply(app, ctx, a)  # 已经开着：改设置，不用再问
    had = bool(old and old["loop"])
    if not had and not (a.get("done_when") or "").strip() and not a.get("forever"):
        return {"error": "写 done_when（什么情况算做完，要能查得出来）；确实是一直做下去、没有做完那一天的事填 forever=true"}
    if not gid and not (a.get("title") or "").strip():
        return {"error": "给已有目标开 loop 填 goal_id；这件事还没有目标就填 title（会先建目标再开）"}
    if gid and not old:
        return {"error": "目标不存在"}
    if old and old["status"] != "active":
        return {"error": "这个目标已经结束了，先重新打开再开 loop"}
    try:  # 排程写错的现在就报，不等他点了开始才发现
        if a.get("every"):
            from ...base import schedule as sch

            ev = sch.normalize(a["every"])
            sch.validate(ev)
            if sch.parse(ev)[0] == "runonce":
                raise ValueError("every 是重复的节奏（interval@2h、daily@09:00）；只跑一次的事用 first 定时间")
        if a.get("until"):
            if until_ts(a["until"], app.tasks.tz) <= now():
                raise ValueError("截止时间已经过了：写一个以后的时间，或者不写")
        parse_wake(a.get("first") or "now", now(), app.tasks.tz)
    except (KeyError, ValueError) as e:
        return err(e)
    title = (old["title"] if old else (a.get("title") or "")).strip()
    prop = app.loops.proposals.propose(ctx, a, title)
    return {"proposed": True, "proposal_id": prop["id"], "goal_id": gid or None,
            "note": "已经把「开持续推进」作为提议发给他了（主聊天里有一张确认卡），他点「开始」才会开，现在还没开。这一轮不要再调 goal.loop_*，也不要说已经开了；"
                    "只告诉他：我提了一个，点开始就会在后台一圈一圈做、想停说一声；缺了就做不下去的信息问他一个问题。"}


async def loop_start_apply(app, ctx, a):
    """真开 loop（已经开着的改设置走这里）：开的动作在 tasking.loop_start，这里只负责给模型的措辞。"""
    started = await app.loops.starter.apply(ctx, a)
    if started.get("error"):
        return started
    gid = started["goal_id"]
    from ...initiative import push

    push.want_tell(app, ctx, f"loop:{gid}")
    return {**_loop_brief(app, started["row"]), "goal_file": started["goal_file"],
            "note": ("已按新的设置接着做。" if started["again"] else "开好了。") + "接下来由后台一圈一圈去做，第一步也由它做：这一轮不要再调 goal.loop_*，也不用自己先去查、先去做。"
                    "现在只回他一两句：会跟到什么时候为止、有进展才说、想停说一声；缺了就做不下去的信息问他一个问题。"}


async def _loop_state(app, ctx, a):
    g, bad = _loop_goal(app, ctx, a)
    if bad:
        return bad
    st = app.loops.state(g["goal_id"])
    runs = [{"at": _fmt(app, r["started_at"]), "trigger": r["trigger"], "status": r["status"], "note": (r["note"] or "")[:300]}
            for r in app.loops.runs(g["goal_id"], max(1, min(int(a.get("limit") or 5), 30)))]
    return {**_loop_brief(app, g), "state": {k: st.get(k) for k in ("progress", "next", "cursor", "tried", "notes", "segments") if st.get(k)}, "runs": runs}


async def _loop_save(app, ctx, a):
    g, bad = _loop_goal(app, ctx, a)
    if bad:
        return bad
    patch = {k: a[k] for k in ("progress", "next", "cursor", "tried", "notes", "blocked") if a.get(k) is not None}
    if not patch:
        return {"error": "至少写 progress（做到哪）和 next（下一步）"}
    rnd = app.loops.current(g["goal_id"]) if ctx.audience == "worker" else None
    try:
        st = rnd.save(**patch) if rnd else app.loops.save_state(g["goal_id"], patch)
    except ValueError as e:
        return err(e)
    return {"saved": True, "progress": st.get("progress"), "next": st.get("next")}


async def _loop_wake(app, ctx, a):
    g, bad = _loop_goal(app, ctx, a)
    if bad:
        return bad
    rnd = app.loops.current(g["goal_id"]) if ctx.audience == "worker" else None
    try:
        if rnd:
            kind, at = rnd.wake(a.get("when"))
        else:
            kind, at = app.loops.set_next(g["goal_id"], a.get("when"))
    except ValueError as e:
        return err(e)
    return {"next": "这一圈结束后马上接着做（前台空着时）" if kind == "now" else "等新东西来了再醒" if kind == "new" else _fmt(app, at)}


async def _loop_finish(app, ctx, a):
    g, bad = _loop_goal(app, ctx, a)
    if bad:
        return bad
    rnd = app.loops.current(g["goal_id"])
    if not rnd:
        return {"error": "只在目标 loop 的一圈里用"}
    if not (a.get("result") or "").strip():
        return {"error": "result 写给用户看的结果：结束条件怎么达成的（证据、链接），或者卡在哪、试过什么"}
    handed_over = {"did": a.get("did"), "where": a.get("where"), "step": a.get("last_step"), "effect": a.get("effect"),
                   "button": a.get("button"), "no": a.get("no")}
    last = False  # 这次是不是接过来的目标交出最后一步（last_step 字段给了，或 result 里按「最后一步是什么：」写了；同 loops._decide 的判法）
    if app.loops.cfg(g).get("origin"):
        from ...mem import last_step

        last = bool(last_step.fields(a["result"], handed_over).get("step"))
        if last and not str(a.get("button") or "").strip():
            return {"error": "交出最后一步要写 button：卡上点了就去做最后一步的按钮字（4–10 字，写要做的那个动作）。没有它卡上就没有可点的入口，他只能看不能定。"
                             "带上 button 再调一次 goal.loop_finish，其余字段照原样填"}
    rnd.finish(a["result"], handed_over)
    if last:
        return {"finishing": True, "note": "这一圈结束后停在「等你定」：卡上写你给的四样，他点卡上的按钮（字是你写的 button / no），你不用再做"}
    return {"finishing": True, "note": "这一圈结束后 loop 停下，result 会发给用户；目标本身等他确认后再标完成"}


async def _loop_stop(app, ctx, a):
    g, bad = _loop_goal(app, ctx, a)
    if bad:
        return bad
    app.loops.stop(g["goal_id"], "user")
    return {"stopped": True, "title": g["title"], "note": "不再自动推进；目标本身还在"}


async def _loop_tell(app, ctx, a):
    rnd = app.loops.current(ctx.goal_id)
    if not rnd:
        return {"error": "只在目标 loop 的一圈里用"}
    if rnd.told:
        return {"error": "这一圈已经说过一条了"}
    rnd.tell(a.get("text") or "")
    return {"queued": True, "note": "这一圈结束时发给他"}


async def _loop_list(app, ctx, a):
    rows = app.loops.list()
    return {"loops": [_loop_brief(app, g) for g in rows], "background_paused": app.background.paused()}


def _loop_switch(on: bool):
    async def run(app, ctx, a):
        g, bad = _loop_goal(app, ctx, a)
        if bad:
            return bad
        try:
            app.loops.resume(g["goal_id"]) if on else app.loops.pause(g["goal_id"], "user")
        except ValueError as e:
            return err(e)
        return _loop_brief(app, app.goals._row(g["goal_id"]))
    return run


async def _loop_renew(app, ctx, a):
    g, bad = _loop_goal(app, ctx, a)
    if bad:
        return bad
    try:
        app.loops.renew(g["goal_id"])
    except ValueError as e:
        return err(e)
    return {**_loop_brief(app, app.goals._row(g["goal_id"])), "note": "持续推进不再有自带的期限，不用续：它会一直做到结束条件达成、他定的截止时间或他叫停。"}


def _loop_actions() -> dict:
    OBJ = {"type": "object"}
    W_IN = frozenset({"chat", "side", "worker"})  # 对话、loop 的一圈（worker；定时任务的 worker 被 _in_round 挡掉）
    WK = frozenset({"worker"})
    # loop_start 自己就是「提议 + 用户确认」（tasking/loop_proposals 出卡）：它的 effect 保持默认的 prepare，
    # 不再走 tools.stage 那层（tools.SELF_GATED），免得同一件事出两张卡。
    return {
        "loop_start": Action(_loop_start, {"goal_id": STR, "title": STR, "summary": STR, "description": STR, "category": CAT,
                                           "done_when": {"type": "string", "description": "什么情况算做完，要能查得出来（「物流显示已签收」「三家报价都拿到并整理成表」）"},
                                           "forever": {"type": "boolean", "description": "没有做完的那一天、要一直做下去时填 true（不写 done_when）"},
                                           "every": {"type": "string", "description": "固定节奏（可不填，不填由它每圈自己定下次）：interval@2h、daily@09:00、weekly@mon-09:00"},
                                           "until": {"type": "string", "description": "最晚跟到什么时候（可不填）：2026-12-01 或 2026-12-01T18:00"},
                                           "first": {"type": "string", "description": "第一圈什么时候跑（可不填，默认马上）：now / 30m / 2h / ISO 时间"},
                                           "on_new": {"type": "array", "items": STR, "description": "这些来源有新内容就醒（可不填）：来源名前缀，如 android.photos"}}, [],
                             "让一个目标被持续推进（loop）：后台一圈一圈接着做，直到 done_when 达成或他叫停。已有目标填 goal_id，还没有就填 title（先建目标再开）。"
                             "新开的是「提议」：调用后他的聊天里出一张确认卡，他点「开始」才真开，调完不要说已经开了。"
                             "已经开着的再调一次 = 改设置并按 first 重新排下一圈（他补了信息、想让它马上接着做时用），没写的沿用原来的，这个直接生效。", audiences=CS),
        "loop_list": Action(_loop_list, {}, [], "列出正在被持续推进的目标（含系统自己在做的）：各自做到哪、上次和下次运行。", audiences=CS),
        "loop_state": Action(_loop_state, {"goal_id": STR, "limit": INT}, [], "看一个目标的 loop：状态、做到哪、下一步、游标、最近几圈的记录。", audiences=W_IN, available=_in_round),
        "loop_pause": Action(_loop_switch(False), {"goal_id": STR}, ["goal_id"], "暂停一个目标的 loop（状态留着，之后可以恢复）。", audiences=CS),
        "loop_resume": Action(_loop_switch(True), {"goal_id": STR}, ["goal_id"], "恢复暂停的、或因为没进展 / 连续出错停下的 loop，马上排一圈。已结束的不能恢复，用 loop_start 重新开始。", audiences=CS),
        "loop_renew": Action(_loop_renew, {"goal_id": STR}, ["goal_id"], "旧入口：loop 不再有自带的期限，调了只回当前状态。", audiences=CS, hidden=True),
        "loop_stop": Action(_loop_stop, {"goal_id": STR}, ["goal_id"], "他说这件事不用再跟了：停掉这个目标的 loop（目标本身还在）。", audiences=CS),
        # 下面四个只在 loop 的一圈里有
        "loop_save": Action(_loop_save, {"progress": STR, "next": STR, "cursor": OBJ, "tried": STRS, "notes": STR, "blocked": STR}, [],
                            "存工作状态（合并写）：progress 现在做到哪、next 下一圈第一件要做的事、cursor 游标（读到哪、最后一个 id、上次看到的状态）、"
                            "tried 试过走不通的路、notes 其它要带到下一圈的。这一圈没能往前走就写 blocked（卡在哪，一句话）。下一圈只看得到这里存的。",
                            audiences=WK, available=_round_only),
        "loop_wake": Action(_loop_wake, {"when": {"type": "string", "description": "now / new_data / 30m / 2h / 1d / ISO 时间"}}, ["when"],
                            "定下一圈什么时候跑：now 马上接着做；new_data 等新东西来了再醒；30m、2h、1d 多久以后；或一个具体时间。", audiences=WK, available=_round_only),
        "loop_finish": Action(_loop_finish, {"result": STR, "did": STR, "where": STR, "last_step": STR, "effect": STR, "button": STR, "no": STR}, ["result"],
                              "结束条件确实达成（或确定做不成）时调：这一圈结束后 loop 停下，result 是给用户看的结果。"
                              "从别的 AI 工具发现的目标做到只差最后一步时另填 did（做了什么）、where（产物在哪）、last_step（最后一步是什么）、effect（他点了会发生什么）、button（卡上点了就去做最后一步的按钮字，交出最后一步时必填，没写会报错让你补上）、no（表示不要的按钮字，可空）。",
                              audiences=WK, available=_round_only),
        "loop_tell": Action(_loop_tell, {"text": STR}, ["text"], "一圈里有他会想马上知道的事时发一条给他（一圈最多一条）。没变化不要发。",
                            audiences=WK, available=_round_only),
    }


KIND = {"type": "string", "enum": ["progress", "run_log"], "description": "progress = 目标本身现在的进展（在等什么、约在什么时候、最近一个结果）；run_log = 这次运行做了什么、什么时候运行（不改变进展，不会写进副标题）"}


def effect_args(app, a: dict) -> dict:
    """同意分级（W2）：这条 goal.create 在提议卡上怎么说（what / when）。标题里带日期地点是产品要求（goals.md），这里照原样用。"""
    title = str(a.get("title") or "").strip()
    kind = "子目标" if a.get("parent_id") else "目标"
    return {"what": f"{kind}「{title}」" if title else f"一个{kind}", "when": ""}


def _goal_tool():
    upd = {"goal_id": STR, "title": STR, "summary": STR, "description": STR, "momentum": STR, "momentum_status": MOM, "category": CAT, "kind": KIND}
    return action_tool("goal", "用户自己的目标（目标页里的那些）：建、读、找、改进展、标完成。帮某个目标之前先 get 读它，用户定的界限和偏好在说明和时间线里。定时任务里 goal_id 不用填。", {
        "create": Action(_goal_new, {"title": STR, "summary": STR, "description": STR, "momentum": STR, "parent_id": STR, "acceptance_rules": RULES, "category": CAT}, ["title"],
                         "建一个用户目标。parent_id 建子目标，子目标只有一层；category 填七类之一，以后帮这个目标读同一类的 scaffold。"
                         "盯盘 / 持续跟一件事：跟定时任务一起写（cron.add 带 goal 参数，一次落两样），只建目标没有任务跟着，他要的「盯着」就没有落地；"
                         "他已经说了在跟什么就直接建，不要先出一张选项卡问他「要不要」。",
                         audiences=W - {"subagent", "worker"}, effect="commit", effect_args=effect_args),
        "get": Action(_scoped(goal_get, "user_goal"), {"goal_id": STR, "limit": INT}, [], "看一个目标的完整说明、工作文件、子目标、时间线（新的在前，默认 10 条）和挂在这个目标上的定时任务。"),
        "list": Action(_lister("user_goal"), {"status": GOAL_ST}, [], "列出用户目标。status 默认 active，可填 completed / all。"),
        "search": Action(_searcher("user_goal"), {"query": STR, "status": GOAL_ST, "limit": INT}, ["query"],
                         "按关键词找目标（标题、说明、momentum、时间线）。status 不填 = 所有状态；填 active / completed 只看那一种。"),
        "update": Action(_scoped(goal_update, "user_goal"), upd, [],
                         "改目标：momentum（一句现在最有用的事实）、momentum_status（on_track/at_risk/behind，有证据才改）、标题、说明、category。"
                         "只改 momentum 不记时间线，要记进展用 add_update；标完成用 set_status。定时任务里只能改所属目标的 momentum 和 momentum_status，并用 kind 声明写的是 progress 还是 run_log（run_log 不写进目标）。",
                         audiences=W - {"subagent"}),
        "set_status": Action(_status_setter("user_goal", ("active", "completed")), {"goal_id": STR, "status": {"type": "string", "enum": ["active", "completed"]}},
                             ["goal_id", "status"], "标完成（completed，他说做完了或确认了才标）或重新打开（active）。想先放一放不是状态：用 add_update 记一条，之后少提。",
                             audiences=U),
        "add_update": Action(_scoped(goal_add_update, "user_goal"), {"goal_id": STR, "title": STR, "summary": STR}, ["title"], "给目标时间线追加一条进展记录。",
                             audiences=W - {"subagent"}),
        "dismiss_lead": Action(goal_dismiss_lead, {"title": STR}, ["title"], "他说「可能的目标」里的某一条不用追：按那条的标题记下，以后不再提。", audiences=CS),
        **_loop_actions(),
    }, summary="用户自己的目标：建目标、读说明和时间线、按关键词找、更新进展、标完成、不追某条可能的目标；让目标被持续推进（loop）",
        read_only=("list", "get", "search"), approval="never")


def _tracking_on(app, ctx) -> bool:
    """追踪开关（goals.tracking.enabled）关着时不给模型 tracking 工具：create 恒报「现在不开追踪项」，下发了只白占一步。"""
    return bool(design.policy("goals").get("tracking.enabled", False))


def _tracking_tool():
    upd = {"goal_id": STR, "title": STR, "summary": STR, "description": STR, "momentum": STR, "momentum_status": MOM, "kind": KIND}
    return action_tool("tracking", "追踪项：你替用户盯着的具体安排（订位、快递、行程、要提醒的事），和用户目标分开存。goal_id 就是追踪项的 id；定时任务里不用填。", {
        "create": Action(_tracking_new, {"title": STR, "summary": STR, "description": STR, "momentum": STR, "acceptance_rules": RULES}, ["title"],
                         "建一个追踪项（追踪开关关着时会报错，那时把事记在相关目标上，要提醒的用 cron.add）。"
                         "盯盘 / 持续跟一件事：和 cron.add 一起写（带 goal 参数一次落两样），不要先出一张选项卡问他「要不要盯」。", audiences=W - {"subagent", "worker"},
                         effect="commit", effect_args=effect_args),
        "get": Action(_scoped(goal_get, "assistant_tracking"), {"goal_id": STR, "limit": INT}, [], "看一个追踪项的说明和记录（新的在前，默认 10 条）。"),
        "list": Action(_lister("assistant_tracking"), {"status": TRACK_ST}, [], "列出追踪项。status 默认 active，可填 completed / retired / all。"),
        "search": Action(_searcher("assistant_tracking"), {"query": STR, "status": TRACK_ST, "limit": INT}, ["query"], "按关键词找追踪项（标题、说明、momentum、记录）。"),
        "update": Action(_scoped(goal_update, "assistant_tracking"), upd, [], "改追踪项的标题、说明、momentum、momentum_status。结束用 set_status。",
                         audiences=W - {"subagent"}),
        "set_status": Action(_status_setter("assistant_tracking", ("active", "completed", "retired")),
                             {"goal_id": STR, "status": {"type": "string", "enum": ["active", "completed", "retired"]}}, ["goal_id", "status"],
                             "了结（completed：事办完了）、不再追（retired：他说不用盯了）、重新打开（active）。", audiences=U),
        "add_entry": Action(_scoped(goal_add_update, "assistant_tracking"), {"goal_id": STR, "title": STR, "summary": STR}, ["title"], "给追踪项追加一条记录（查到的新状态、变化）。",
                            audiences=W - {"subagent"}),
    }, summary="替用户追踪的具体安排（订位、快递、行程）：建、读、找、更新、记一条、了结", read_only=("list", "get", "search"), available=_tracking_on, approval="never")


def register(reg: ToolRegistry) -> None:
    reg.register(_goal_tool())
    reg.register(_tracking_tool())
