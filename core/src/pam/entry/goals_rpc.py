# 目标页与后台总览的接口（goals.* / goal_prompt / background.*）：从 rpc.py 搬来（X37 批 ①），行为与返回结构不变。
# 用法：rpc.py 的 DOMAINS 调 routes(app, bg) 登记；goals.list 分页与 loop 轻量字段的常量在本文件。

from __future__ import annotations

import asyncio

from ..base import locale as i18n
from ..tasking import loop_display
from ..jobs import bg as jobs_bg
from ..mem import work_graph
from ..store.db import now
from ..tasking.goals import STATUS as GOAL_STATUS, make_title as make_goal_title
from ..base.rpc_base import Route, RpcError, need
from ..base.timeconv import ms


GOALS_PAGE_MAX = 500
GOALS_PAGE_DEFAULT = 50  # goals.list 不传 limit 时的一页
GOAL_LOOP_LITE = ("status", "reason", "running", "next_run_at", "waiting_for", "rounds", "held", "stall", "until_at", "every",
                  "continuous", "origin", "expires_at", "renew_due", "tokens_today")
GOAL_LITE_DESC = 200


async def _create_from_prompt(app, goals, prompt: str, parent: str | None, source: str) -> str:
    title = await make_goal_title(app, prompt)
    g = goals.create(title, description="" if title == prompt else prompt, parent_id=parent, source=source, check_depth=False)
    return g["goal_id"]


def _recent_same(app, goals, prompt: str, parent: str | None) -> str | None:
    """窗口（PAM_GOAL_PROMPT_DEDUP_S，0 = 不去重）内、同一个父目标下、原话相同的目标（原话 = 说明；标题就是原话时说明为空）。"""
    from ..runtime import vars as rvars

    win = float(rvars.resolve("PAM_GOAL_PROMPT_DEDUP_S", app=app))
    if win <= 0:
        return None
    return goals.recent_same(prompt, parent, now() - win)


def _goal(app, goal_id: str, ensure: bool = True) -> dict:
    """Goal（list 与 get 共用，goals-detail §4）：get / update 等单个目标缺线程时补建（ensure）；goals.list 只读，
    线程缺失时 session_id 为 null，不建会话不发事件；task_ids 不含心跳；
    sub_goals 只列直接子级（含已完成）；suggestions 带点子摘要，客户端只显示 state=pending 且 idea.status=active 的。"""
    g = app.goals.get(goal_id)
    if ensure and g["source"] != "system":  # 系统预设目标没有讨论线程
        sid = app.goals.ensure_thread(goal_id)
    else:
        sid = g.get("thread_session_id")
        if sid and not app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,)):
            sid = None
    ids = sorted({s["idea_id"] for s in g["suggestions"] if s["idea_id"]})
    ideas = {i["idea_id"]: i for i in app.db.all(
        f"SELECT idea_id, title, summary, rationale, status FROM ideas WHERE idea_id IN ({','.join('?' * len(ids))})", ids)} if ids else {}
    tasks = [t["job_id"] for t in g["tasks"] if not t["is_heartbeat"]]
    return {**_goal_out(g, sid, g["children"], g["updates"], g["suggestions"], ideas, tasks), **_loop_fields(app, g),
            **work_graph.under(app, goal_id=goal_id)}  # under / under_also：它属于哪件更大的事（没归过不带）


def _loop_fields(app, g: dict, v: dict | None | bool = False, tz=None) -> dict:
    """Goal 的 loop 字段（pam.loops.view，时间转毫秒）：没开 loop 时 loop 为 null；preset 是系统预设目标的键；
    origin 是 Familiar 从哪接过来的（agent_history = 别的 AI 工具里做到一半的），用户自己的为 null。
    v：批量时已经由 loops.views 算好的那条（False = 这里现算）。"""
    if v is False:
        v = app.loops.view(g)
    if v:
        lr = v.pop("last_run")
        v["until_at"], v["next_run_at"], v["expires_at"] = ms(v["until_at"]), ms(v["next_run_at"]), ms(v.get("expires_at"))
        v["last_run"] = {"run_id": lr["run_id"], "trigger": lr["trigger"], "status": lr["status"], "at": ms(lr["started_at"]),
                         "finished_at": ms(lr["finished_at"]), "note": lr["note"] or "", "error": lr["error"], "tokens": lr["tokens"] or 0} if lr else None
        for seg in v["segments"].values():
            seg["updated_at"] = ms(seg.get("updated_at"))
        if v.get("handoff"):
            v["handoff"]["since"] = ms(v["handoff"].get("since"))
        if v.get("last_step"):
            v["last_step"]["at"], v["last_step"]["taken_at"] = ms(v["last_step"].get("at")), ms(v["last_step"].get("taken_at"))
        v["display"] = loop_display.display(v, tz or app.tasks.tz, int(now() * 1000))  # 端上照字段显示，不再自己算（M30）
    return {"loop": v, "preset": g.get("preset"), "origin": app.loops.cfg(g).get("origin")}


def _goal_out(g: dict, sid: str | None, children: list, updates: list | None, suggestions: list, ideas: dict, task_ids: list) -> dict:
    """updates=None：不带 updates 键（goals.list；活动只在 goals.get 里，900 个目标时它占列表体积的大头）。"""
    sugs = []
    for s in suggestions:
        i = ideas.get(s["idea_id"])
        sugs.append({"suggestion_id": s["suggestion_id"], "idea_id": s["idea_id"], "title": s["idea_title"], "state": s["state"],
                     "idea": {"title": i["title"], "summary": i["summary"] or "", "rationale": i["rationale"] or "", "status": i["status"]} if i else None})
    out = {"goal_id": g["goal_id"], "title": g["title"], "summary": g["summary"], "description": g["description"],
            "momentum": g["momentum"], "momentum_status": g["momentum_status"], "source": g["source"], "parent_id": g["parent_id"],
            "parent_goal_id": g["parent_id"], "position": g["position"], "sort_order": g["position"], "session_id": sid,
            "created_at": ms(g["created_at"]), "updated_at": ms(g["updated_at"]),
            "completed_at": ms(g.get("completed_at")),  # goals-list E22：已完成的目标显示这个，没有（旧数据）时客户端退回 updated_at
            "status": g["status"], "children": [c["goal_id"] for c in children],
            "sub_goals": [{"goal_id": c["goal_id"], "title": c["title"], "status": c["status"],
                           "subtitle": c["momentum"] or c["summary"] or c["description"] or "", "sub_goal_count": c["sub_goal_count"]}
                          for c in children],
            "suggestions": sugs,
            "task_ids": task_ids}
    if updates is not None:
        out["updates"] = [{"update_id": u["update_id"], "title": u["title"], "summary": u["summary"], "at": ms(u["effective_at"]),
                           "source": u.get("source") or ""} for u in updates]
    return out


def _goals_batch(app, db, rows: list[dict], sn: work_graph.Snap | None, running_ids: frozenset[str]) -> list[dict]:
    """goals.list：字段同 _goal(ensure=False)、不带 updates（活动看 goals.get），子目标、建议（连点子）、任务、线程是否还在各一次查询，不逐条查（N+1）。"""
    if not rows:
        return []
    gids = [g["goal_id"] for g in rows]
    q = ",".join("?" * len(gids))
    by: dict[str, dict[str, list]] = {k: {gid: [] for gid in gids} for k in ("children", "suggestions", "tasks")}
    for c in db.all("SELECT g.parent_id, g.goal_id, g.title, g.status, g.momentum_status, g.momentum, g.summary, g.description,"
                    " (SELECT COUNT(*) FROM goals c WHERE c.parent_id=g.goal_id) AS sub_goal_count"
                    f" FROM goals g WHERE g.parent_id IN ({q}) ORDER BY g.position, g.created_at", gids):
        by["children"][c["parent_id"]].append(c)
    ideas: dict[str, dict] = {}
    for s in db.all("SELECT s.*, i.title AS idea_title, i.summary AS i_summary, i.rationale AS i_rationale, i.status AS i_status"
                    f" FROM goal_suggestions s LEFT JOIN ideas i ON i.idea_id=s.idea_id WHERE s.goal_id IN ({q}) ORDER BY s.created_at DESC", gids):
        by["suggestions"][s["goal_id"]].append(s)
        if s["i_status"] is not None:
            ideas[s["idea_id"]] = {"title": s["idea_title"], "summary": s["i_summary"], "rationale": s["i_rationale"], "status": s["i_status"]}
    for t in db.all(f"SELECT job_id, goal_id FROM tasks WHERE enabled>=0 AND is_heartbeat=0 AND goal_id IN ({q}) ORDER BY next_run_at", gids):
        by["tasks"][t["goal_id"]].append(t["job_id"])
    sids = sorted({g["thread_session_id"] for g in rows if g.get("thread_session_id")})
    alive = {r["session_id"] for r in db.all(f"SELECT session_id FROM sessions WHERE session_id IN ({','.join('?' * len(sids))})", sids)} if sids else set()
    views = app.loops.views(rows, running_ids=running_ids)
    tz = app.tasks.tz if any(views) else None  # loop.display 按用户时区算，时区一次取出来、不逐个目标查
    return [{**_goal_out(g, g["thread_session_id"] if g.get("thread_session_id") in alive else None, by["children"][g["goal_id"]],
                              None, by["suggestions"][g["goal_id"]], ideas, by["tasks"][g["goal_id"]]),
             **_loop_fields(app, g, v, tz), **(work_graph.out_fields(work_graph.goal_chains(sn, g)) if sn else {})} for g, v in zip(rows, views)]


def _goal_lite(g: dict) -> dict:
    """目标页列表用的轻量一项：loop 只留状态这几个短字段（做到哪、下一步、试过的路、每段进度这些长文字点进详情 goals.get 再取），
    description 截到列表副标题用得上的长度。线上 100 个进行中的目标，完整列表 430 KB，其中 loop 占六成、description 两成。"""
    lp = g.get("loop")
    if lp:
        lr = lp.get("last_run")
        lp = {k: lp.get(k) for k in GOAL_LOOP_LITE} | {"last_run": {k: lr.get(k) for k in ("status", "at", "finished_at")} if lr else None}
    desc = g.get("description") or ""
    return {**g, "description": desc if len(desc) <= GOAL_LITE_DESC else desc[:GOAL_LITE_DESC - 1] + "…", "loop": lp}


def goal_under(app, goal_id: str, cache: dict) -> dict:
    """chat.history 里带 goal_id 的助手消息：那个目标属于哪件更大的事（{under, under_also}，work_graph.out_fields；没归过是 {}）。
    归属一次 chat.history 只读一次，同一个目标只算一次。"""
    if "sn" not in cache:
        cache["sn"] = work_graph.snap(app) if work_graph.on() else None
    if cache["sn"] is None:
        return {}
    if goal_id not in cache:
        g = app.db.one("SELECT goal_id, loop_cfg FROM goals WHERE goal_id=?", (goal_id,))
        cache[goal_id] = work_graph.out_fields(work_graph.goal_chains(cache["sn"], g)) if g else {}
    return cache[goal_id]


def routes(app, bg) -> "list[Route]":
    async def goals_list(p: dict, conn) -> dict:
        status = p.get("status") or "active"
        if status not in ("active", "completed", "all"):
            raise RpcError("bad_request", "status 取 active / completed / all")
        source = p.get("source") or None
        if source not in (None, "user_goal", "assistant_tracking", "system"):
            raise RpcError("bad_request", "source 取 user_goal / assistant_tracking / system")
        view = p.get("view") or "full"
        if view not in ("full", "lite"):
            raise RpcError("bad_request", "view 取 full / lite")
        limit, cursor = p.get("limit", GOALS_PAGE_DEFAULT), p.get("cursor")
        if (not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= GOALS_PAGE_MAX):
            raise RpcError("bad_request", f"limit 取 1–{GOALS_PAGE_MAX}")
        if cursor is not None and not (isinstance(cursor, str) and cursor.isdigit()):
            raise RpcError("bad_request", "cursor 用上一页返回的 next_cursor")
        db = app.db
        running_ids = frozenset(app.loops.rounds)

        def read_page():
            with db.snapshot():
                all_rows = app.goals.list(None if status == "all" else status, source=source)
                if source == "system":  # 过滤后再计算 total 和分页，隐藏预设不占页面位置
                    all_rows = [g for g in all_rows if app.loops.live(g)]
                sn = work_graph.snap(app) if work_graph.on() else None
                total = len(all_rows)
                start = int(cursor or 0)
                page_rows = all_rows[start:start + limit]
                batch = _goals_batch(app, db, page_rows, sn, running_ids)
                return batch, sn, total, start

        goals, sn, total, start = await jobs_bg.current().thread(read_page, kind="goal_read", name="goals.list")
        page = {"next_cursor": str(start + limit) if start + limit < total else None, "total": total}
        if view == "lite":
            goals = [_goal_lite(g) for g in goals]
        return {"goals": goals, "groups": work_graph.groups(app, sn) if sn else [], **page}  # groups：现有的项目（分组标题、「挪到别处」的选项）

    async def goals_parent_candidates(p: dict, conn) -> dict:
        """「设为子目标」选择器：{goal_id} -> {goals:[{goal_id, title, status, parent_id}]}。进行中的目标，排除自己、自己的全部子孙（含挂在已完成子目标下面的）和现在的上级。"""
        need(p, "goal_id")
        g = app.goals.get(p["goal_id"])
        bad = {g["goal_id"]} | app.goals._descendants(g["goal_id"])
        up = g["parent_id"]
        return {"goals": [{k: x.get(k) for k in ("goal_id", "title", "status", "parent_id")} for x in app.goals.list("active")
                          if x["goal_id"] not in bad and x["goal_id"] != up]}

    async def goals_group_rename(p: dict, conn) -> dict:
        """目标页给一个分组改名：{node_id, name} -> {node_id, merged, groups}。之后这个名字不再由 Familiar 动；新名字和另一组一样就并成一组（merged=true）。"""
        need(p, "node_id", "name")
        try:
            out = work_graph.rename(app, str(p["node_id"]), str(p["name"]))
        except KeyError:
            raise RpcError("not_found", "没有这个分组") from None
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from e
        return {**out, "groups": work_graph.groups(app)}

    async def goals_group_move(p: dict, conn) -> dict:
        """目标页把一个目标挪到别的分组：{goal_id, node_id?, name?} -> {goals:[Goal], groups}。node_id 现有的分组，name 新起一组，都不给 = 不放进任何分组。
        之后这个目标放在哪不再由 Familiar 动。"""
        need(p, "goal_id")
        if (app.goals._row(p["goal_id"]).get("source") or "user_goal") == "system":
            raise RpcError("bad_request", "这是 Familiar 自己在做的事，不放进分组")
        try:
            work_graph.move(app, p["goal_id"], node_id=p.get("node_id") or None, name=p.get("name") or None)
        except KeyError:
            raise RpcError("not_found", "没有这个分组") from None
        return {"goals": [_goal(app, p["goal_id"], ensure=False)], "groups": work_graph.groups(app)}

    async def goals_update(p: dict, conn) -> dict:
        need(p, "goal_id")
        if p.get("status") not in (None, *GOAL_STATUS):  # 规格 §4：active / paused / retired / completed
            raise RpcError("bad_request", "status 取 active / paused / retired / completed")
        if "title" in p and not str(p["title"] or "").strip():
            raise RpcError("bad_request", "title 不能为空")
        if app.goals._row(p["goal_id"]).get("source") == "system":
            raise RpcError("bad_request", "这是 Familiar 自己在做的事，不能改，只能暂停或恢复")
        fields = {k: (p[k].strip() if k == "title" else p[k]) for k in ("title", "summary", "description", "status") if p.get(k) is not None}
        if p.get("parent_goal_id"):  # 先校验改挂再改字段：任何一项不合法都整体不生效
            app.goals._row(p["goal_id"])
            app.goals._check_parent(p["goal_id"], p["parent_goal_id"])
        ended = app.goals.update(p["goal_id"], **fields).get("ended") if fields else None
        if "parent_goal_id" in p:  # null = 变成根目标；校验存在、不成环
            app.goals.set_parent(p["goal_id"], p["parent_goal_id"] or None)
        return {"goals": [_goal(app, p["goal_id"])], **({"ended": ended} if ended else {})}

    async def goals_delete_preview(p: dict, conn) -> dict:
        """删除确认框用：{goal_id} -> {doing:[…]}，讨论线程和在跑的那圈里还在做、删了会先停下和作废的事。"""
        from ..datalife.cascade import busy_lines, goal_sessions

        need(p, "goal_id")
        return {"doing": busy_lines(app, sids=goal_sessions(app, p["goal_id"]))}

    async def goals_delete(p: dict, conn) -> dict:
        need(p, "goal_id")
        from ..datalife.cascade import goal_sessions, halt
        from ..tasking.goals import SYSTEM

        if (app.goals._row(p["goal_id"]).get("source") or "user_goal") == SYSTEM:
            raise RpcError("bad_request", "系统预设目标不能删除，可以暂停")
        if not await halt(app, goal_sessions(app, p["goal_id"])):  # 讨论线程和在跑的那圈：排着的作废、手机任务停掉、回合停稳再删
            raise RpcError("busy", "这个目标的对话还没停下来，稍后再删")
        try:
            app.goals.delete(p["goal_id"])
        except ValueError as e:  # 系统预设目标不能删
            raise RpcError("bad_request", str(e)) from e
        return {}

    async def goals_loop_update(p: dict, conn) -> dict:
        """目标页对 loop 的操作：op = start（开，或改设置）/ pause / resume / stop（结束，不再醒）/ run（立即跑一圈）/ renew（旧端的「再续」：loop 不再有自带的期限，只回当前状态）。
        start 只改传了的项（键在就改，值为 null / 空 = 清掉），没传的沿用原来的（对话里设的醒法、截止都留着），和对话工具 goal.loop_start 一致。"""
        need(p, "goal_id", "op")
        from ..tasking.loops import until_ts

        loops, gid = app.loops, p["goal_id"]
        try:
            if p["op"] == "start":
                g = app.goals._row(gid)
                old = loops.cfg(g) if g.get("loop") else {}
                until = until_ts(p.get("until"), app.tasks.tz) if "until" in p else old.get("until_at")
                if "until" not in p and until and until <= now():
                    until = None  # 上次的截止已经过了：重新开始不带它
                loops.start(gid, done_when=str((p.get("done_when") if "done_when" in p else old.get("done_when")) or ""), until_at=until,
                            every=(p.get("every") if "every" in p else old.get("every")) or None,
                            on_new=(p.get("on_new") if "on_new" in p else old.get("on_new")) or None, on_event=old.get("on_event") or None,
                            continuous=bool(old.get("continuous")), first=p.get("first") or "now")
            elif p["op"] in ("pause", "resume", "stop", "renew"):
                getattr(loops, p["op"])(gid)
            elif p["op"] == "run":
                loops.run_now(gid)
            else:
                raise RpcError("bad_request", "op 取 start / pause / resume / stop / run / renew")
        except KeyError as e:
            raise RpcError("not_found", "goal not found") from e
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from e
        return {"goals": [_goal(app, gid)]}

    async def goals_last_step(p: dict, conn) -> dict:
        """接过来的目标「等你定」：action = do（替我做最后一步，同点卡上的确认）/ no（不要）。回目标、卡（item）、做的那一轮在哪个会话（session_id）。"""
        need(p, "goal_id", "action")
        from ..mem import last_step

        try:
            raw_revision = p.get("card_revision")
            if raw_revision is not None and (isinstance(raw_revision, bool) or not isinstance(raw_revision, int)):
                raise ValueError("card_revision 必须是整数")
            out = await last_step.act(app, p["goal_id"], str(p["action"]), item_id=str(p["item_id"]) if p.get("item_id") else None,
                                      card_revision=raw_revision, request_id=str(p["request_id"]) if p.get("request_id") else None,
                                      retry_of=str(p["retry_of"]) if p.get("retry_of") else None)
        except KeyError as e:
            raise RpcError("not_found", "goal not found") from e
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from e
        except RuntimeError as e:
            raise RpcError("busy", str(e)) from e
        # 回执字段同 proactive.card.act；no / 只出卡时这几项是 null
        return {"goals": [_goal(app, p["goal_id"])], "item": out.get("item"), "session_id": out.get("session_id"),
                "accepted": out.get("accepted"), "reason": out.get("reason"), "attempt_id": out.get("attempt_id"),
                "card_revision": out.get("card_revision"), "request_id": out.get("request_id"), "message_id": out.get("message_id")}

    async def goals_loop_runs(p: dict, conn) -> dict:
        need(p, "goal_id")
        rows = app.loops.runs(p["goal_id"], int(p.get("limit") or 20))
        return {"runs": [{"run_id": r["run_id"], "trigger": r["trigger"], "status": r["status"], "segment": r["segment"], "started_at": ms(r["started_at"]),
                          "finished_at": ms(r["finished_at"]), "note": r["note"] or "", "error": r["error"], "tokens": r["tokens"] or 0} for r in rows]}

    async def background_status(p: dict, conn) -> dict:
        """后台总览（只读）：总暂停、正在跑的后台活、带 loop 的目标、内置后台作业（上次 / 下次运行）；
        scope = 暂停时停什么、不停什么，halted = 这次暂停停下的活，bg_paused = 这一项正被总暂停停着。"""
        from ..mem import history_loop
        from ..tasking.background import PAUSED
        from ..tasking.tasks import INTERNAL_KINDS, Scheduler

        gate, loops = app.background, app.loops
        q = ",".join("?" * len(INTERNAL_KINDS))
        jobs = []
        paused = gate.paused()
        for t in app.db.all(f"SELECT job_id, kind, title, prompt, created_by, schedule_key, next_run_at, enabled FROM tasks WHERE kind IN ({q}) ORDER BY title",
                            INTERNAL_KINDS):
            lr = app.db.one("SELECT status, reason_code, error, started_at FROM task_runs WHERE job_id=? ORDER BY started_at DESC LIMIT 1", (t["job_id"],))
            jobs.append({"job_id": t["job_id"], "kind": t["kind"], "name": t["title"], "schedule_key": t["schedule_key"], "next_run_at": ms(t["next_run_at"]),
                         "enabled": t["enabled"] == 1 and app.modules.job_ok(t["kind"], t["job_id"]),
                         "running": bool(lr and lr["status"] == "running"), "last_run": {"status": lr["status"], "reason_code": lr["reason_code"], "at": ms(lr["started_at"]),
                                                                                                  **({"error": PAUSED} if lr["error"] == PAUSED else {})} if lr else None,
                         "bg_paused": paused and Scheduler.yields(t)})
        ov = gate.overview()
        return {"paused": ov["paused"], "foreground": ov["foreground"], "capacity": ov["capacity"],
                "running": [{"kind": r["kind"], "key": r["key"], "name": r["name"], "started_at": ms(r["started_at"])} for r in ov["running"]],
                "loops": [{"goal_id": g["goal_id"], "title": g["title"], "system": g["source"] == "system", **_loop_fields(app, g),
                           "bg_paused": paused and loops.owned(g)} for g in loops.list()],
                "jobs": jobs, "yielded": {"steps": ov["yields"], "seconds": ov["yielded_s"], "calls": ov["preempted"]},
                "budget": loops.spend(), "candidates": history_loop.candidates(app), "handoff": history_loop.overview(app), "scope": ov["scope"], "halted": ov["halted"]}

    async def background_pause(p: dict, conn) -> dict:
        """总暂停 / 恢复（R3-15）：停 Familiar 自己发起的活，正在跑的立即收工、恢复后接着做；用户建的定时任务、提醒、他自己开的目标推进照常。"""
        if not isinstance(p.get("paused"), bool):
            raise RpcError("bad_request", "paused 是 true / false")
        return {"paused": app.background.set_paused(p["paused"])}

    async def background_candidate_drop(p: dict, conn) -> dict:
        """「接过来的事」里一件还没开做的候选，用户说不用接：收起，之后同一件事不再拉。"""
        from ..mem import history_loop

        cid = str(p.get("cand_id") or "").strip()
        if not cid:
            raise RpcError("bad_request", "要给 cand_id")
        if not history_loop.drop_candidate(app, cid):
            raise RpcError("not_found", "这件事已经不在排队里了")
        app.bus.emit("background.updated", {"change": "candidates"})
        return {"dropped": True, "candidates": history_loop.candidates(app)}

    async def background_budget(p: dict, conn) -> dict:
        """按量计费的云端 key 上，后台持续推进一天合计最多用多少 token：数字 = 上限，0 = 不限，null = 回到默认。"""
        from ..identity import trust

        trust.require_owner(conn, "只有你自己登录的设备能改后台云端额度")
        if "cloud_daily_tokens" not in p:
            raise RpcError("bad_request", "要给 cloud_daily_tokens（额度数，0 = 不限，null = 回到默认）")
        try:
            app.loops.set_cloud_cap(p["cloud_daily_tokens"])
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from e
        return {"budget": app.loops.spend()}

    async def goals_suggestions_decide(p: dict, conn) -> dict:
        """accept：点子按 ideas.execute 的路径执行，返回 chat.session_id；dismiss：同 ideas.dismiss。重复决定原样返回。"""
        need(p, "suggestion_id", "decision")
        from ..feeds.ideas import IdeaUnavailable

        try:
            s, run = app.goals.decide(p["suggestion_id"], p["decision"])
        except IdeaUnavailable as e:
            raise RpcError("idea_unavailable", i18n.t("idea.unavailable", i18n.effective(app))) from e
        if run:
            bg(app.ideas.do(s["idea_id"], session_id=run[0], retry=run[1]))
        out: dict = {"suggestion": {"suggestion_id": s["suggestion_id"], "idea_id": s["idea_id"], "state": s["state"]}}
        if s["state"] == "accepted":
            sid = s.get("session_id") or (app.db.one("SELECT session_id FROM ideas WHERE idea_id=?", (s["idea_id"],)) or {}).get("session_id")
            if sid:
                out["chat"] = {"session_id": sid}
        return out

    inflight: dict[tuple, asyncio.Future] = {}  # (原话, 父目标) -> 正在建的那个目标（goal_id）

    async def goal_prompt(p: dict, conn) -> dict:
        """一句话建目标（添加子目标）：标题由模型起（goals.make_title，结构化输出），模型不可用时回落到原话截断（展示用）；
        用户的原话另存成目标说明，标题和原话不一样时不丢；source 继承父目标。"""
        need(p, "prompt")
        prompt = str(p["prompt"]).strip()
        if not prompt:
            raise RpcError("bad_request", "prompt 不能为空")
        parent = p.get("parent_goal_id") or None
        goals = app.goals
        source = goals.get(parent)["source"] if parent else "user_goal"
        key = (prompt, parent)
        if (same := _recent_same(app, goals, prompt, parent)) is not None:  # 端上超时重试：不再建第二个
            return {"goals": [_goal(app, same)]}
        if (pending := inflight.get(key)) is not None:  # 第一次还在等模型起标题，重试来了：等同一个结果
            return {"goals": [_goal(app, await asyncio.shield(pending))]}
        fut = asyncio.ensure_future(_create_from_prompt(app, goals, prompt, parent, source))
        inflight[key] = fut
        fut.add_done_callback(lambda f, k=key: (inflight.pop(k, None), f.cancelled() or f.exception()))
        return {"goals": [_goal(app, await asyncio.shield(fut))]}

    async def goals_reorder(p: dict, conn) -> dict:
        ids = p.get("ids")
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids):
            raise RpcError("bad_request", "ids 是不重复的 goal_id 数组")
        app.goals.reorder(ids)
        return {}

    async def goals_get(p: dict, conn) -> dict:
        need(p, "goal_id")
        g = _goal(app, p["goal_id"], ensure=False)
        return {"goals": [{**g, "briefings": app.presentations.briefings(g["goal_id"]),  # cards-widgets §7.4
                           "artifacts": app.artifacts.for_goal(g["goal_id"])}]}  # 目标页「做出的文件」（T-146）

    return [
        Route("goals.list", goals_list, owner="U25-entry-shell", kind="read", shrink="limit"),
        Route("goals.parent_candidates", goals_parent_candidates, owner="U25-entry-shell", kind="read"),
        Route("goals.get", goals_get, owner="U25-entry-shell", kind="read"),
        Route("goals.update", goals_update, owner="U25-entry-shell", kind="write"),
        Route("goals.reorder", goals_reorder, owner="U25-entry-shell", kind="write"),
        Route("goals.delete", goals_delete, owner="U25-entry-shell", kind="write"),
        Route("goals.delete_preview", goals_delete_preview, owner="U25-entry-shell", kind="read"),
        Route("goals.suggestions.decide", goals_suggestions_decide, owner="U25-entry-shell", kind="write"),
        Route("goal_prompt", goal_prompt, owner="U25-entry-shell", kind="write"),
        Route("goals.loop.update", goals_loop_update, owner="U25-entry-shell", kind="write"),
        Route("goals.loop.runs", goals_loop_runs, owner="U25-entry-shell", kind="read"),  # 目标的 loop（pam.loops）
        Route("goals.group.rename", goals_group_rename, owner="U25-entry-shell", kind="write"),
        Route("goals.group.move", goals_group_move, owner="U25-entry-shell", kind="write"),  # 目标页按项目分组：改名 / 挪走（pam.work_graph）
        Route("goals.last_step", goals_last_step, owner="U25-entry-shell", kind="write"),  # 接过来的目标停在最后一步：替我做 / 不要（pam.last_step）
        Route("background.status", background_status, owner="U25-entry-shell", kind="read"),
        Route("background.pause", background_pause, owner="U25-entry-shell", kind="write"),
        Route("background.candidate_drop", background_candidate_drop, owner="U25-entry-shell", kind="write"),
        Route("background.budget", background_budget, owner="U25-entry-shell", kind="write"),  # 后台总览与总暂停（pam.background）
    ]
