# 定时任务的接口（tasks.*）：从 rpc.py 搬来（X37 批 ①），行为与返回结构不变。

from __future__ import annotations

from ..initiative import proactive_ledger
from ..base.rpc_base import Route, RpcError, need
from ..tasking.sentinel import grant_scope_value
from ..tasking.tasks import VISIBLE_HEARTBEAT
from ..base.timeconv import ms


def task_ref(app, meta: dict) -> dict:
    """chat.history 里任务结果消息的任务字段（D8）：task_title 现查 tasks 表（任务删了就没有），run_id 取消息 meta。"""
    t = app.db.one("SELECT title FROM tasks WHERE job_id=?", (meta["job_id"],))
    return {"task_id": meta["job_id"], "task_title": t["title"] if t else None, "run_id": meta.get("run_id")}


def _task_obj(app, t: dict) -> dict:
    lr = t.get("last_run")
    out = {"job_id": t["job_id"], "name": t["title"], "schedule_key": t["schedule_key"], "next_run_at": ms(t["next_run_at"]),
           "enabled": t["enabled"] == 1, "is_heartbeat": t["job_id"] == VISIBLE_HEARTBEAT, "state": t.get("state") or ("done" if t["enabled"] == -1 else "active" if t["enabled"] == 1 else "paused"),
           "last_run": {"run_id": lr["run_id"], "status": lr["status"], "at": ms(lr["started_at"])} if lr else None, "goal_id": t["goal_id"],
           "paused_reason": t.get("paused_reason") if t["enabled"] == 0 else None,
           "done_when": t.get("done_when"), "until_at": ms(t.get("until_at")), "finished_reason": t.get("finished_reason") if t["enabled"] == -1 else None,
           "created_by": t.get("created_by") or "user"}
    if "checklist_count" in t:
        out["checklist_count"] = t["checklist_count"]
    return out


def _visible_task(app, job_id: str) -> dict:
    for t in app.tasks.visible():
        if t["job_id"] == job_id:
            return t
    raise RpcError("not_found", "task not found")


def _detail_task(app, job_id: str) -> dict:
    try:
        return app.tasks.detail(job_id)
    except KeyError:
        raise RpcError("not_found", "task not found") from None


def routes(app, bg) -> "list[Route]":
    async def tasks_list(p: dict, conn) -> dict:
        ts = list(app.tasks.visible())
        lim = p.get("limit")
        if isinstance(lim, int) and not isinstance(lim, bool) and lim >= 1 and len(ts) > lim:  # shrink="limit" 减半重跑时真的收窄
            return {"tasks": [_task_obj(app, t) for t in ts[:lim]], "truncated": True}
        return {"tasks": [_task_obj(app, t) for t in ts]}

    async def tasks_update(p: dict, conn) -> dict:
        need(p, "job_id", "enabled")
        if not isinstance(p["enabled"], bool):
            raise RpcError("bad_request", "enabled 必须是 true / false")
        if _visible_task(app, p["job_id"])["enabled"] == -1:  # 条件达成 / 到期结束的任务只显示，不能再开关
            raise RpcError("bad_request", "task finished")
        app.tasks.set_enabled(p["job_id"], p["enabled"])
        return {"task": _task_obj(app, _visible_task(app, p["job_id"]))}

    async def tasks_runs(p: dict, conn) -> dict:
        need(p, "job_id")
        limit = p.get("limit", 100)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
            raise RpcError("bad_request", "limit 必须是 1..500 的整数")
        t = _detail_task(app, p["job_id"])
        task = {k: v for k, v in _task_obj(app, t).items() if k in ("job_id", "name", "schedule_key", "next_run_at", "enabled", "is_heartbeat", "state", "paused_reason", "checklist_count", "goal_id",
                                                                   "done_when", "until_at", "finished_reason", "created_by")}
        if task["is_heartbeat"]:
            task["checklist"] = proactive_ledger.checklist(app)
        g = app.db.one("SELECT title FROM goals WHERE goal_id=?", (task["goal_id"],)) if task.get("goal_id") else None
        task["goal_title"] = g["title"] if g else None
        if not g:
            task["goal_id"] = None
        runs = []
        for r in app.tasks.runs(p["job_id"], limit=limit):
            m = app.db.one("SELECT session_id FROM messages WHERE message_id=?", (r["message_id"],)) if r["message_id"] else None
            runs.append({"run_id": r["run_id"], "job_id": r["job_id"], "trigger": r["trigger"], "status": r["status"], "reason_code": r["reason_code"], "attempt": r["attempt"],
                         "scheduled_for": ms(r["scheduled_for"]), "started_at": ms(r["started_at"]),
                         "finished_at": ms(r["finished_at"]), "result": "" if r["reason_code"] == "nothing_to_do" else (r["result"] or "")[:2000], "error": r["error"],
                         "session_id": m["session_id"] if m else None, "message_id": r["message_id"]})
        # 只对这个定时任务记下的放行 / 拒绝（C11，sentinel 的 scope_type=schedule），详情里可撤销；撤销走 grants.revoke
        grants = [{"grant_id": g["grant_id"], "tool": g["tool"], "effect": g["effect"], "scope_kind": g["scope_kind"], "scope_value": grant_scope_value(g),
                   "lifetime": g["lifetime"], "created_at": ms(g["created_at"])}
                  for g in app.db.all("SELECT * FROM grants WHERE scope_type='schedule' AND scope_id=? ORDER BY created_at DESC", (p["job_id"],))]
        return {"task": task, "runs": runs, "grants": grants}

    async def tasks_run(p: dict, conn) -> dict:
        need(p, "job_id")
        t = _detail_task(app, p["job_id"])  # 内置后台作业不能从界面触发（A3）
        if t["state"] == "done":  # 跑完的一次性任务不再运行（A5：详情里也不给「立即运行」）
            raise RpcError("bad_request", "task has finished")
        rid = app.tasks.claim_run(p["job_id"], "manual")  # 查重和插入在同一个写事务里，两端同时点只跑一份
        if rid is None:
            raise RpcError("busy", "task is already running")
        bg(app.tasks.run(rid))
        return {"run_id": rid}

    async def tasks_delete_preview(p: dict, conn) -> dict:
        """删除确认框用：{job_id} -> {doing:[…]}，这个任务的运行里还在做、删了会先停下和作废的事。"""
        from ..datalife.cascade import busy_lines, task_sessions

        need(p, "job_id")
        return {"doing": busy_lines(app, sids=task_sessions(app, p["job_id"]))}

    async def tasks_delete(p: dict, conn) -> dict:
        need(p, "job_id")
        try:
            await app.tasks.remove(p["job_id"])  # 运行会话一并清掉，正在跑的先停；不存在 -> not_found；内置任务 -> bad_request
        except TimeoutError as e:
            raise RpcError("busy", str(e)) from e
        return {}

    return [
        Route("tasks.list", tasks_list, owner="U25-entry-shell", kind="read", shrink="limit"),
        Route("tasks.runs", tasks_runs, owner="U25-entry-shell", kind="read"),
        Route("tasks.run", tasks_run, owner="U25-entry-shell", kind="write"),
        Route("tasks.delete", tasks_delete, owner="U25-entry-shell", kind="write"),
        Route("tasks.delete_preview", tasks_delete_preview, owner="U25-entry-shell", kind="read"),
        Route("tasks.update", tasks_update, owner="U25-entry-shell", kind="write"),
    ]
