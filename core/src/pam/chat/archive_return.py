# 恢复归档对话时说一句「你归档期间有 N 个结果回来了」（T-154 补，用户 11-12 定）。
# 归档期间交回不往里起回合（agent.archived），结果留着没交回；恢复（sessions.set_archived on=False）时由代码拼好一条可见消息直接写进对话，
# 不起模型回合，每条带简要和链接（#/chat?s=…[&m=…] 打开过程或派它那句话、#/workflow_run?r=… 打开工作流运行；三端都认这两种）。
# 结果本身照旧留着没交回：他下一次开口时那一轮照常读到（agent._deliver_handoffs / 隐藏的工作流通知 / 排着的投递）。
# 他在归档的对话里直接发消息而自动恢复（sessions.on_user_message）不走这里：那一轮就会读到并告诉他。
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from ..base import jsonx
from ..base import locale as i18n

if TYPE_CHECKING:
    from ..app import App

SOURCE = "archive_return"
MAX_ITEMS = 10
BRIEF_CHARS = 80
APP_LINK = re.compile(r"[ \t]*\[[^\]\n]*\]\(#/[^)\s]*\)")  # 端内链接：只给端上点，进模型上下文前去掉（内部 id 不给模型）


def strip_app_links(text: str | None) -> str | None:
    return APP_LINK.sub("", text) if text and "](#/" in text else text


def _brief(app: "App", text: str) -> str:
    from .presentations import notify_line

    return notify_line(app.redactor.redact(str(text or ""), i18n.effective(app)), BRIEF_CHARS)


def _anchor(app: "App", sid: str, mid: str | None) -> str | None:
    """派这件事的那一轮里他看得见的那句话：助手消息顺 reply_to 找到输入；隐藏的输入（交回、续跑那类回合）不给链接。"""
    if not mid:
        return None
    r = app.db.one("SELECT message_id, role, reply_to, meta FROM messages WHERE message_id=? AND session_id=?", (mid, sid))
    if r and r["role"] == "assistant" and r["reply_to"]:
        r = app.db.one("SELECT message_id, role, reply_to, meta FROM messages WHERE message_id=? AND session_id=?", (r["reply_to"], sid))
    if not r or r["role"] != "user" or jsonx.loads_obj(r["meta"], {}).get("hidden"):
        return None
    return r["message_id"]


def _tool_anchor(app: "App", sid: str, needle: str) -> str | None:
    """工具结果里写着 needle（后台命令的 proc_id）的那次调用 → 发起调用的助手消息 → 那一轮的输入。"""
    t = app.db.one("SELECT tool_call_id FROM messages WHERE session_id=? AND role='tool' AND content LIKE ? ORDER BY created_at LIMIT 1",
                   (sid, f"%{needle}%"))
    if not t or not t["tool_call_id"]:
        return None
    a = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='assistant' AND tool_calls LIKE ? LIMIT 1",
                   (sid, f"%{t['tool_call_id']}%"))
    return _anchor(app, sid, a["message_id"]) if a else None


def _chat_link(sid: str, mid: str | None = None) -> str:
    return f"#/chat?s={sid}" + (f"&m={mid}" if mid else "")


def collect(app: "App", sid: str, since: float) -> list[dict]:
    """归档期间回来、还没交回的结果：[{key, kind, title, state, brief, link}]，按回来的先后。"""
    from ..base import handoff
    from ..phone import phone_use

    en = i18n.effective(app) == "en"
    lang = i18n.effective(app)
    out: list[dict] = []
    for r in handoff.source(app, "subagent").undelivered(sid):
        ok = r["status"] == "succeeded"
        web = (r["title"] or "").startswith("浏览器任务")
        title = (r["title"] or "").removeprefix("浏览器任务 · ") or (r["task"] or "")[:40]
        if en:
            state = "lost contact" if r.get("reason_code") == "lost" else {"succeeded": "finished", "failed": "failed", "cancelled": "was cancelled"}.get(r["status"], "ended")
        else:
            state = "失联了" if r.get("reason_code") == "lost" else {"succeeded": "完成了", "failed": "没做成", "cancelled": "取消了"}.get(r["status"], "结束了")
        out.append({"key": f"sub:{r['agent_id']}", "kind": "browser" if web else "subtask", "title": title, "state": state,
                    "brief": _brief(app, r["result"] if ok else (r["error"] or r["result"])), "link": _chat_link(r["session_id"]),
                    "at": r["finished_at"] or 0})
    from ..runtime.procs import end_key

    for item in handoff.source(app, "proc").undelivered(sid):
        res = item.get("result") or {}
        code = res.get("exit_code") if isinstance(res, dict) else None
        if en:
            state = {"finished": "finished" if code in (0, None) else f"exited with code {code}", "killed": "was stopped for running too long",
                     "cancelled": "was cancelled", "interrupted": "was ended when Familiar restarted"}.get(end_key(item), "ended")
        else:
            state = {"finished": "跑完了" if code in (0, None) else f"出错退出（{code}）", "killed": "跑太久被停掉了",
                     "cancelled": "取消了", "interrupted": "没跑完，Familiar 重启时被结束了"}.get(end_key(item), "结束了")
        tail = ""
        if isinstance(res, dict):
            lines = [x for x in str(res.get("output") or res.get("error") or "").splitlines() if x.strip()]
            tail = lines[-1] if lines else ""
        mid = _tool_anchor(app, sid, str(item.get("proc_id") or ""))
        out.append({"key": f"proc:{item['proc_id']}", "kind": "command", "title": app.redactor.redact(str(item.get("command") or "")[:40], lang),
                    "state": state, "brief": _brief(app, tail), "link": _chat_link(sid, mid) if mid else None, "at": item.get("finished_at") or 0})
    for item in handoff.source(app, "phone").undelivered(sid):
        if "row" in item:
            row = item["row"]
            out.append({"key": f"phone:{item['id']}", "kind": "phone", "title": (row.get("goal") or "")[:40],
                        "state": "was interrupted when Familiar restarted" if en else "没做成，Familiar 重启时中断了", "brief": "", "link": None,
                        "at": row.get("updated_at") or 0})
            continue
        run = item["run"]
        v = phone_use._view(run, app)
        mid = _anchor(app, sid, run.message_id)
        out.append({"key": f"phone:{item['id']}", "kind": "phone", "title": run.goal[:40], "state": v.get("kind_label") or "",
                    "brief": _brief(app, v.get("answer") or v.get("question") or v.get("message") or v.get("reason") or ""),
                    "link": _chat_link(sid, mid) if mid else None, "at": run.started})
    wf = getattr(app, "workflows", None)
    if wf is not None:
        rids = [jsonx.loads_obj(m["meta"], {}).get("workflow_run") for m in app.db.all(
            f"SELECT meta FROM messages WHERE session_id=? AND role='user' AND created_at>=? AND {jsonx.sql_meta('meta', '$.origin')}='workflow_done'"
            " ORDER BY created_at", (sid, since))]
        rids += [d["client_msg_id"] for d in app.db.all(
            "SELECT client_msg_id FROM comm_deliveries WHERE to_session=? AND status='queued' AND client_msg_id IN (SELECT run_id FROM wf_runs)"
            " ORDER BY created_at", (sid,))]
        for rid in dict.fromkeys(x for x in rids if x):
            try:
                v = wf.view(rid)
            except KeyError:
                continue
            if en:
                state = {"succeeded": "finished", "failed": "failed", "cancelled": "stopped"}.get(v["status"], v["status"])
            else:
                state = {"succeeded": "跑完了", "failed": "失败了", "cancelled": "停下了"}.get(v["status"], v["status"])
            res = v.get("result")
            body = res if isinstance(res, str) else (json.dumps(res, ensure_ascii=False) if res is not None else "")
            out.append({"key": f"wf:{rid}", "kind": "workflow", "title": v["title"], "state": state,
                        "brief": _brief(app, body if v["status"] == "succeeded" else (v.get("error") or "")), "link": f"#/workflow_run?r={rid}",
                        "at": v.get("ended_at") or 0})
    out.sort(key=lambda x: x["at"] or 0)
    return out


def note_text(items: list[dict], en: bool) -> str:
    n = len(items)
    kind_zh = {"subtask": "子任务", "browser": "浏览器任务", "command": "后台命令", "phone": "手机任务", "workflow": "工作流"}
    kind_en = {"subtask": "Sub-task", "browser": "Browser task", "command": "Background command", "phone": "Phone task", "workflow": "Workflow"}
    head = (f"{n} result{'s' if n > 1 else ''} came back while this chat was archived:" if en else f"你归档期间有 {n} 个结果回来了：")
    lines = []
    for i, x in enumerate(items[:MAX_ITEMS], 1):
        if en:
            s = f"{i}. {kind_en[x['kind']]} \"{x['title']}\" {x['state']}" + (f": {x['brief']}" if x["brief"] else ".")
        else:
            s = f"{i}. {kind_zh[x['kind']]}「{x['title']}」{x['state']}" + (f"：{x['brief']}" if x["brief"] else "。")
        if x["link"]:
            s += f" [{'Open' if en else '查看'}]({x['link']})"
        lines.append(s)
    if n > MAX_ITEMS:
        lines.append(f"…and {n - MAX_ITEMS} more." if en else f"还有 {n - MAX_ITEMS} 个没列出来。")
    return head + "\n\n" + "\n".join(lines)


def tell(app: "App", sid: str, archived_at: float | None) -> str | None:
    """恢复归档后调：有归档期间回来的结果就写一条可见消息（不起模型回合、只在站内），返回 message_id；没有返回 None。
    同一批结果只说一次（kv archive_told:<sid>）：再归档再恢复、中间没交回的不重复说。会话正忙（自己归档自己、那一轮还在跑）时不说，那一轮会读到。"""
    ag = app.agent
    if ag.busy(sid):
        return None
    items = collect(app, sid, archived_at or 0)
    told = set(json.loads(app.db.kv_get(f"archive_told:{sid}") or "[]"))
    fresh = [x for x in items if x["key"] not in told]
    app.db.kv_set(f"archive_told:{sid}", json.dumps(sorted({x["key"] for x in items})) if items else None)
    if not fresh:
        return None
    en = i18n.effective(app) == "en"
    results = [{k: x[k] for k in ("kind", "title", "state", "brief", "link")} for x in fresh[:MAX_ITEMS]]
    return ag.app.session_store.post_agent_message(sid, note_text(fresh, en), meta={"source": SOURCE, "route": "in_app", "archive_results": results})
