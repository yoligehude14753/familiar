# context 工具：近期对话、手机通知、其他 AI 工具的会话记录、后台运行的上下文，以及已经收进来的材料（录音 / 视频 / 附件）的正文。（X35 拆分，纯搬家）
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ...base.clock import window_now
from ...base import design
from ...guard.safety import iso_local
from ...base.tool_api import Action, action_tool, as_list
from .. import ToolRegistry
from .._schema import INT, STR, STRS
from .media import face_on, list_materials, read_material

if TYPE_CHECKING:
    from ...app import App


def _reach(app: "App") -> bool:
    """D20 的灰度键（policies/proactive.toml [work] deliver_reach）：关掉 = 这次调用的返回和以前一个字节都不差（没有 deliveries 这个键）。"""
    return bool(design.policy("proactive").get("work.deliver_reach", True))


def delivered(app: "App", since: float, limit: int = 50) -> list[dict]:
    """已经交付的主动产出（D20）：工单 status=succeeded 的那些，带文件标题和工作区路径。
    为什么不能只查 messages：主动产出发的是 work.done 事件 + 出口卡（proactive_exits 一行 + 卡消息），不是每次都有主聊天 assistant 消息；
    世界快照里直接写库的那种「已交付」工单连卡都没有（RUN-WORLD-B-WITHDUP.md:5）⇒ 只查 messages WHERE session_id='main' 的 context.fetch
    永远取不到，maker 只能反写「之前没有人交付过」。所以这里按工单表现查一遍，与主动判断里「已交付」那行同一批事实。"""
    rows = app.db.all("SELECT work_id, topic, summary, artifact_ids, created_at, finished_at FROM proactive_work"
                      " WHERE status='succeeded' AND created_at>=? ORDER BY created_at DESC LIMIT ?", (since, limit))
    if not rows:
        return []
    ids = {i for r in rows for i in _ids(r["artifact_ids"])}
    q = ",".join("?" * len(ids))
    arts = {r["artifact_id"]: r for r in app.db.all(
        f"SELECT artifact_id, title, kind, path, deleted FROM artifacts WHERE artifact_id IN ({q})", tuple(ids))} if ids else {}
    out = []
    for r in rows:
        got = [arts[i] for i in _ids(r["artifact_ids"]) if i in arts]
        out.append({"handle": f"pwk:{r['work_id']}", "work": r["work_id"],
                    "at": iso_local(app, r["finished_at"] or r["created_at"]),
                    "title": got[0]["title"] if got else str(r["topic"] or ""),
                    "files": [{"handle": f"art:{a['artifact_id']}", "artifact_id": a["artifact_id"], "title": a["title"],
                               "kind": a["kind"], "path": a["path"], **({"deleted": True} if a["deleted"] else {})} for a in got],
                    **({"note": "已交付但无文件（artifact_ids=[]）"} if not got else {})})
    return out


def _ids(blob) -> list[str]:
    try:
        v = json.loads(blob or "[]")
    except (TypeError, ValueError):
        return []
    return [x for x in v if isinstance(x, str) and x] if isinstance(v, list) else []


async def context_fetch(app: "App", ctx, a):
    """近期公开主聊天（不含旁聊、隐藏 handoff）；queries 关键词过滤；since_hours 时间窗（H1 context_fetch conversation 类）。"""
    hours = float(a.get("since_hours") or 72)
    limit = min(int(a.get("limit") or 40), 200)
    qs = [q for q in as_list(a.get("queries")) if q]
    # 窗口用 window_now()：窗口是「模型看到的现在」往回数（冻结时钟下跟着冻结时间走），行的时间戳仍是真实入库时间（store.db.now）。
    rows = app.db.all("SELECT message_id, role, content, created_at, meta FROM messages WHERE session_id='main' AND role IN ('user','assistant')"
                      " AND content!='' AND created_at>=? ORDER BY created_at DESC LIMIT 500", (window_now() - hours * 3600,))
    rows = [r for r in rows if not json.loads(r["meta"] or "{}").get("hidden")]
    if qs:
        rows = [r for r in rows if any(q.lower() in r["content"].lower() for q in qs)]
    rows = list(reversed(rows[:limit]))
    out = {"category": "conversation", "since_hours": hours, "messages": [
        {"handle": f"msg:{r['message_id']}", "role": r["role"], "from_user": r["role"] == "user",
         "at": iso_local(app, r["created_at"]), "text": r["content"][:1500]} for r in rows]}
    if _reach(app):  # D20：同一次调用把「已经交付给他的东西」也带上（标题 + 路径），maker 才知道自己交付过什么
        got = delivered(app, window_now() - hours * 3600)
        if qs:
            got = [d for d in got if any(q.lower() in (d["title"] + "\n" + "\n".join(f["path"] + " " + f["title"] for f in d.get("files") or [])).lower() for q in qs)]
        out["deliveries"] = got
    return out


NOTIF_SRC = "android.notifications"  # 手机通知的观察源（ingest/android.py 上报、inbox 归一后落 observations）


def notification_rows(app: "App", since: float, limit: int = 2000) -> list[dict]:
    """since 之后收到的手机通知（observations + 正文），新的在前。窗口基准由调用方给（都用 base.clock.window_now()）：
    「最近 N 小时」是「模型看到的现在」往回数（冻结时钟下跟着冻结时间走），行的时间戳仍是真实入库时间（store.db.now）。
    context.notifications 的过滤和本轮上下文的「新到事件」指向行都走这一处，口径不分成两份。"""
    return app.db.all("SELECT o.*, b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.source=? AND o.observed_at>=?"
                      " ORDER BY o.observed_at DESC LIMIT ?", (NOTIF_SRC, since, limit))


def new_events(app: "App", *, hours: float, limit: int = 500) -> dict:
    """近 hours 小时内新到的通知：只数条数和 App 名，不读正文（本轮上下文只给指向，原文由模型调 context.notifications 拿）。
    和 context.notifications 同一串开关：敏感模块关着 / 数据源「手机通知」读取关着 / 那台手机单独关着，都算看不到 → count=0（一行也不加）。"""
    if app.modules.sensitive_closed("tool", "context.notifications") or not app.ingest.enabled(NOTIF_SRC):
        return {"count": 0, "apps": []}
    rows = app.db.all("SELECT o.id, o.event, o.observed_at, o.device_id FROM observations o WHERE o.source=? AND o.observed_at>=?"
                      " AND EXISTS(SELECT 1 FROM observation_bodies b WHERE b.obs_id=o.id)"
                      " ORDER BY o.observed_at DESC LIMIT ?", (NOTIF_SRC, window_now() - hours * 3600, limit))
    apps: list[str] = []
    count = 0
    for r in rows:
        if not app.ingest.device_on(NOTIF_SRC, r.get("device_id")):  # 那台手机单独关了读取
            continue
        count += 1
        try:
            name = str((json.loads(r.get("event") or "{}") or {}).get("app") or "")
        except ValueError:
            name = ""
        if name and name not in apps:
            apps.append(name)
    return {"count": count, "apps": apps}


async def context_notifications(app: "App", ctx, a):
    """手机上报、已入库的通知消息（observations，source=android.notifications），只读。读的是入库后的文本：验证码、敏感通知在入库前已经遮过，这里不再碰原始通知。
    queries：一个 query 里空格隔开的词都出现才算命中，几个 query 命中任一个即可；app / sender 按 App 名、会话名或发言人包含匹配；since_hours 时间窗。"""
    from ...ingest.inbox import row_event

    src = NOTIF_SRC
    hours = float(a.get("since_hours") or 168)
    if (closed := app.modules.sensitive_closed("tool", "context.notifications")):  # 「读其他 App 的通知」关着：已入库的也不给（modules/sensitive.toml）
        return app.modules.off_result(app.modules.display_name(closed))
    if not app.ingest.enabled(src):  # 数据源页「手机通知」的读取开关关着（或数据接入整体关着）：一条也不给
        return {"category": "notifications", "since_hours": hours, "messages": [], "read_off": True,
                "note": "用户在 设置 › 数据源 关掉了「手机通知」的读取，读不到通知；要用得请用户自己打开"}
    limit = min(int(a.get("limit") or 20), 100)
    qs = [q.lower().split() for q in as_list(a.get("queries")) if isinstance(q, str) and q.strip()]
    app_q, who = str(a.get("app") or "").strip().lower(), str(a.get("sender") or "").strip().lower()
    out = []
    # since_hours 的窗口基准是 window_now()（冻结时钟下 = 冻结时间）：用真实 now 会把刚注入到冻结时间之前几小时的通知挡在外面。
    for r in notification_rows(app, window_now() - hours * 3600):
        if not app.ingest.device_on(src, r.get("device_id")):  # 那台手机单独关了读取
            continue
        ev = row_event(r)
        earlier = [str(x) for x in ev.get("context") or []]
        hay = "\n".join([r["text"], *earlier]).lower()
        if qs and not any(all(w in hay for w in q) for q in qs):
            continue
        if app_q and app_q not in f"{ev.get('app') or ''} {ev.get('package') or ''}".lower():
            continue
        if who and who not in f"{ev.get('conversation') or ''} {ev.get('actor') or ''}".lower() and not any(who in x.split("：")[0].lower() for x in earlier):
            continue
        out.append({"app": ev.get("app") or "", "conversation": ev.get("conversation") or "", "sender": ev.get("actor") or "",
                    "text": ev.get("body") or r["text"], **({"earlier": earlier} if earlier else {}),
                    "at": iso_local(app, r["observed_at"])})
        if len(out) >= limit:
            break
    return {"category": "notifications", "since_hours": hours, "messages": out}


def _clip(x, n: int = 600):
    return (x if isinstance(x, str) else json.dumps(x, ensure_ascii=False))[:n] if x is not None else None


def _run_record(app: "App", run_id: str) -> dict | None:
    r = app.db.one("SELECT run_id, workflow, trigger, status, outcome, summary, started_at, finished_at FROM workflow_runs WHERE run_id=?", (run_id,))
    if not r:
        return None
    steps = app.db.all("SELECT step, kind, status, output, error FROM workflow_steps WHERE run_id=? ORDER BY id", (run_id,))
    return {"workflow": r["workflow"], "trigger": r["trigger"], "status": r["status"], "outcome": r["outcome"], "summary": r["summary"],
            "started": iso_local(app, r["started_at"]),
            "finished": iso_local(app, r["finished_at"]),
            "steps": [{"step": s["step"], "kind": s["kind"], "status": s["status"], "excerpt": _clip(s["output"]), "error": _clip(s["error"], 300)} for s in steps]}


def _delivery(app: "App", key: str) -> dict:
    """主动推送有没有把它送到用户手上（proactive_log 最近一条）。"""
    r = app.db.one("SELECT outcome, reason, message_id, created_at FROM proactive_log WHERE item_key=? ORDER BY created_at DESC LIMIT 1", (key,))
    return {"delivery": {"outcome": r["outcome"], "reason": r["reason"], "sent": bool(r["message_id"]),
                         "at": iso_local(app, r["created_at"])} if r else None}


async def _run_explain(app: "App", ctx, a):
    """SI-EXP-2..4：查一个点子 / 信 / 动态 / 定时任务运行 / 管线运行当时保存的理由、证据、步骤和投递结局。只读，不返回模型原始输出全文。"""
    kind, oid = a.get("kind") or "", (a.get("id") or "").strip()
    out: dict = {"kind": kind, "id": oid}
    if kind == "run":
        out["run"] = _run_record(app, oid)
    elif kind == "idea":
        i = app.db.one("SELECT title, summary, rationale, signal, status, run_id, created_at FROM ideas WHERE idea_id=?", (oid,))
        if i:
            out.update(title=i["title"], reason=i["rationale"], evidence=_clip(i["signal"], 1200), status=i["status"],
                       run=_run_record(app, i["run_id"]) if i["run_id"] else None, **_delivery(app, f"idea:{oid}"))
    elif kind == "feed_unit":
        u = app.db.one("SELECT title, why_did_i_see_this, sources, run_id FROM units WHERE unit_id=?", (oid,))
        if u:
            out.update(title=u["title"], reason=u["why_did_i_see_this"], evidence=_clip(u["sources"], 1200), run=_run_record(app, u["run_id"]) if u["run_id"] else None)
    elif kind == "letter":  # id 可以是产物 id 或展示 id：找写它的 studying run
        like = f"%{oid}%"
        st = app.db.one("SELECT run_id FROM workflow_steps WHERE step='attach' AND output LIKE ? ORDER BY id DESC LIMIT 1", (like,))
        if st:
            run = _run_record(app, st["run_id"])
            out["run"] = run
            notes = [s for s in (run or {}).get("steps", []) if s["step"].startswith("note_") or s["step"].startswith("study_")]
            out["reason"] = [s["excerpt"] for s in notes]
    elif kind == "task_run":
        r = app.db.one("SELECT r.job_id, r.trigger, r.status, r.scheduled_for, r.started_at, r.finished_at, r.error, r.message_id, t.title FROM task_runs r"
                       " LEFT JOIN tasks t ON t.job_id=r.job_id WHERE r.run_id=?", (oid,))
        if r:
            fmt = lambda x: iso_local(app, x)  # noqa: E731
            out.update(title=r["title"], trigger=r["trigger"], status=r["status"], scheduled_for=fmt(r["scheduled_for"]), started=fmt(r["started_at"]),
                       finished=fmt(r["finished_at"]), error=_clip(r["error"], 300), sent_to_user=bool(r["message_id"]))
    else:
        return {"error": "kind 只能是 idea、letter、feed_unit、task_run、run"}
    if len(out) <= 2 or (kind == "run" and not out.get("run")):
        out["found"] = False
        out["note"] = "没有找到这条记录：照实说查不到当时的原因，不要从结果倒推。"
    else:
        out["note"] = "排上（registered / scheduled）、跑完（run.status）、送到他手上（delivery.sent / sent_to_user）是三回事，分开说；缺的就说缺。"
    return out


def register(reg: ToolRegistry) -> None:
    T = reg.register
    from ...ingest.agent_recent import agent_sessions

    media_face = lambda app, ctx: face_on()  # noqa: E731  灰度：policies/context.toml 的 media_face 关着 = 这两个动作不存在
    T(action_tool("context", "查对话、手机收到的通知消息、已经收进来的录音 / 视频 / 附件的正文、他用其他 AI 工具的会话记录和后台运行的上下文。", {
        "fetch": Action(context_fetch, {"queries": STRS, "since_hours": {"type": "number"}, "limit": INT}, [],
                        "读近期主聊天原文（公开消息，不含旁聊和后台隐藏消息），同一时间窗里已经交付的主动产出也一并给出（deliveries：标题 + 工作区路径，"
                        "没有文件的照实写「已交付但无文件」——先看这里再决定要不要重做一份）。queries 关键词过滤，since_hours 时间窗，返回带 handle 的消息",
                        audiences=frozenset({"subagent", "worker", "delivery"})),
        "notifications": Action(context_notifications, {"queries": STRS, "app": STR, "sender": STR, "since_hours": {"type": "number"}, "limit": INT}, [],
                                "读手机已收到的通知消息（微信 / 飞书 / 短信等 App 的通知，只读，不动手机，手机不在线也能查）。queries 关键词过滤（一个 query 里空格隔开的词要都出现），"
                                "app 按 App 名、sender 按会话或发言人过滤，since_hours 时间窗（默认 168）。返回 App、会话、发言人、原文、时间，同一条通知里更早的几句在 earlier",
                                audiences=frozenset({"chat", "side", "worker", "delivery"})),
        # 材料面（D 冒烟：三段真转写 4075 字全在库里，模型却去 ls 目录、装识别组件）：用户一提录音 / 会议 / 录音转出来的正文，先 list 再 read。
        "media_list": Action(list_materials, {"source": STR, "device": STR, "since_hours": {"type": "number"}, "limit": INT, "offset": INT}, [],
                             "列已经收进来的录音、视频和附件（本会话、本台设备里能看到的）：名字、时长、字数、转完没有（status=done / pending，pending 带 done/total 好到几段）、时间、设备。"
                             "**什么时候用**：他说到一段录音、一场会议、一个视频、一个附件，要你听内容、转述或总结时，先调这个列出材料，再拿返回的 key 调 context.media_read 读正文。"
                             "**不要做什么**：不要走 ls / file.read / exec 去翻目录找录音文件，不要装 whisper、ffmpeg 这类工具，也不要自己再转一遍——转好的正文已经在库里，沙箱里也读不到原始文件。"
                             "没列出来的不等于没收进来：先看回包的 total / has_more，没列全就是被 limit 截掉了，传 offset 翻下一页（has_more=false 才是真没有了）；还在转的 status=pending，过一会儿再读。"
                             "source 按来源名包含匹配，device 指定哪台手机，since_hours 时间窗（默认 168），limit 默认 20 / 上限 200，offset 从 0 起按 total 翻页",
                             audiences=frozenset({"chat", "side", "worker", "delivery"}), available=media_face),
        "media_read": Action(read_material, {"key": STR, "max_chars": INT, "offset": INT}, ["key"],
                             "读一条材料的正文（context.media_list 给的 key 原样传回来，也认 observation id、原件 key、raw: 开头的仓内引用）。"
                             "每页默认最多 8000 字，max_chars 上限 20000。has_more=true 时用原 key 和 offset=next_offset 续读，没读完要说明范围。"
                             "status 和 done/total 只表示转写进度，pending 时稍后再读。文件时间与文件名不能单独确定会议时间。",
                             audiences=frozenset({"chat", "side", "worker", "delivery"}), available=media_face),
        "agent_sessions": Action(agent_sessions, {"tool": STR, "project": STR, "queries": STRS, "since_hours": {"type": "number"}, "limit": INT}, [],
                                 "读他在各台设备上用其他 AI 工具（编程助手这类）的会话记录（后台持续采集，只读，不动设备，设备不在线也能查）。"
                                 "他问某个 AI 工具现在在做什么、进度怎样，先查这里：归纳成在做哪几件事、各到哪一步、有没有卡住，并说明记录新到几点；记录里没有、或他要看屏幕，再去动那台设备。"
                                 "tool 按工具名、project 按目录、queries 按关键词过滤，since_hours 时间窗（默认 24）。返回每段会话最近的要求（asked）、最新几步与回复（recent）、最后活动时间，和各工具的记录新到几点（tools）",
                                 audiences=frozenset({"chat", "side", "worker"})),  # 主动投递回合不读他用其他 AI 工具的会话（T2_09 F13）：主动消息不该外露这类来源，要看由他在聊天里问
        "explain_run": Action(_run_explain, {"kind": {"type": "string", "enum": ["idea", "letter", "feed_unit", "task_run", "run"]}, "id": STR}, ["kind", "id"],
                              "查后台为什么做了某件事、做到了哪一步：kind=idea|letter|feed_unit|task_run|run，id 给对应的 id。返回当时保存的理由、证据、运行步骤和有没有发给用户。"
                              "用户问\"为什么给我这个\"\"那件事做到哪了\"时用；查不到就照实说", audiences=frozenset({"chat", "side", "delivery"})),
    }, resident=True, read_only=("fetch", "notifications", "explain_run", "media_list", "media_read"),
        volatile=("notifications", "media_list"), approval="never"))
