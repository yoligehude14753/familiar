# Mock Agent Core（按 proto/CONTRACT.md）：用于真 `pam serve` 不在时验证 Android App。
# 运行：uv run --with aiohttp==3.13.2 python android/mock/mock_core.py [--port 18812] [--passphrase test]
# 截错误态：--fail chat.history（可多个，逗号分隔）让这些 RPC 一律返回错误。
# 截模块关闭：--modules-off diaries（逗号分隔）让 hello_ok 带模块表、这些模块记为关着（不传就不带表，客户端当全开）。
# 需要：uv。只监听 127.0.0.1（模拟器经 10.0.2.2 访问）。收到的帧记到 mock/mock_core.log，节点命令结果也记在里面。
import argparse
import asyncio
import json
import time
import uuid
from pathlib import Path

from aiohttp import WSMsgType, web

LOG = Path(__file__).with_name("mock_core.log")
PORT, PASS = 18812, "test"
FAIL: set[str] = set()           # --fail 指定的 RPC 一律报错（截「页面加载失败」用）
MODULES_OFF: set[str] = set()    # --modules-off 指定的模块在 hello_ok.modules 里记为关
events: list[dict] = []          # 全部事件（补推用）
SEQ0 = int(time.time()) * 1000    # 重启后 seq 仍单调递增，客户端 last_seq 不会卡住
conns: set[web.WebSocketResponse] = set()
pending_invokes: dict[str, asyncio.Future] = {}
approvals: dict[str, dict] = {}
history: dict[str, list[dict]] = {"main": []}
sessions = {"main": {"session_id": "main", "title": "主聊天", "kind": "main"}}
presentations: dict[str, dict] = {}   # presentation_id -> {session_id, host, data, state}
task_runs: dict[str, list[dict]] = {"job_1": []}
_t0 = int(time.time() * 1000) - 3 * 86400_000
for _i in range(44):
    history["main"].append({"message_id": f"seed_{_i:02d}", "role": "user" if _i % 2 == 0 else "assistant",
                            "text": (f"第 {_i // 2 + 1} 个历史问题" if _i % 2 == 0 else f"第 {_i // 2 + 1} 条历史回复：**要点**一、二。"),
                            "tools": [], "presentations": [], "created_at": _t0 + _i * 600_000})


def log(*a):
    line = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def now_iso():
    return int(time.time() * 1000)  # CONTRACT：时间字段一律 epoch 毫秒


async def emit(event: str, payload: dict):
    ev = {"type": "event", "event": event, "payload": payload, "seq": SEQ0 + len(events) + 1, "ts_ms": int(time.time() * 1000)}
    events.append(ev)
    for ws in list(conns):
        try:
            await ws.send_json(ev)
        except Exception:
            conns.discard(ws)


async def login(req: web.Request):
    b = await req.json()
    log("LOGIN", {k: v for k, v in b.items() if k != "passphrase"})
    if b.get("passphrase") != PASS:
        return web.json_response({"error": "unauthorized"}, status=401)
    return web.json_response({"access_token": "at_" + uuid.uuid4().hex, "refresh_token": "rt_x", "expires_in": 3600,
                              "owner_id": "own_1", "roster": [{"core_id": "mock", "url": f"http://10.0.2.2:{PORT}", "priority": 0}]})


async def refresh(req: web.Request):
    return web.json_response({"access_token": "at_" + uuid.uuid4().hex, "refresh_token": "rt_x", "expires_in": 3600, "owner_id": "own_1", "roster": []})


async def stream_reply(sid: str, text: str):
    """流式回复：message_start → 工具 → 分块 text_append → presentation → done。"""
    await asyncio.sleep(0.3)
    mid = "msg_" + uuid.uuid4().hex[:8]
    await emit("delta.message_start", {"session_id": sid, "message_id": mid, "role": "assistant"})
    if "电量" in text or "battery" in text:
        await emit("delta.tool_started", {"session_id": sid, "message_id": mid, "tool_call_id": "tc1", "name": "pam__device_battery", "args": {}})
        res = await invoke_any("device.battery", {})
        await emit("delta.tool_completed", {"session_id": sid, "message_id": mid, "tool_call_id": "tc1", "name": "pam__device_battery", "status": "ok", "summary": json.dumps(res, ensure_ascii=False)[:200]})
        reply = f"你手机现在电量 {res.get('result', {}).get('level', '?')}%。" if res.get("ok") else f"没读到电量：{res.get('error')}"
    elif "审批" in text or "发邮件" in text or "approve" in text.lower():
        aid = "apr_" + uuid.uuid4().hex[:8]
        approvals[aid] = {"approval_id": aid, "tool": "send_message", "payload": {"recipient": "test@example.com", "subject": "[冒烟] 测试", "body": "这是一条测试消息"},
                          "scope": {"recipient": "test@example.com"}, "session_id": sid, "reason": "要替你发一封邮件", "status": "pending"}
        await emit("approval.requested", {k: v for k, v in approvals[aid].items() if k != "status"})
        reply = "邮件草稿好了，等你批准后发出。"
    else:
        await emit("delta.tool_started", {"session_id": sid, "message_id": mid, "tool_call_id": "tc0", "name": "pam__web_search", "args": {"query": text, "top_k": 3}})
        await asyncio.sleep(1.2)
        await emit("delta.tool_completed", {"session_id": sid, "message_id": mid, "tool_call_id": "tc0", "name": "pam__web_search", "status": "ok", "summary": "3 条结果"})
        reply = f"收到：「{text.replace('（不再出选项）', '')}」。我是 mock Core，这是一段流式回复，用来验证 Android 端的逐字渲染、工具卡和选项卡。"
    for i in range(0, len(reply), 4):
        await emit("delta.text_append", {"session_id": sid, "message_id": mid, "text": reply[i:i + 4]})
        await asyncio.sleep(0.08)
    if ("选项" in text or sid == "main") and "不再出选项" not in text:
        pid = "wgt_" + uuid.uuid4().hex[:6]
        data = {"prompt": "接下来怎么做？", "options": [{"text": "好，就这么办", "option_id": f"{pid}:1"}, {"text": "换个方案", "option_id": f"{pid}:2"}]}
        presentations[pid] = {"session_id": sid, "host": mid, "data": data, "state": None}
        await emit("delta.presentation", {"session_id": sid, "host_message_id": mid, "presentation_id": pid, "kind": "option",
                                          "data": data, "state": None, "inline": True, "update": False})
        pres = [{"id": pid, "kind": "option", "data": data, "state": None}]
    else:
        pres = []
    history.setdefault(sid, []).append({"message_id": mid, "role": "assistant", "text": reply, "presentations": pres, "created_at": now_iso()})
    await emit("delta.message_done", {"session_id": sid, "message_id": mid, "status": "complete", "summary": reply[:120]})
    await emit("delta.turn_done", {"session_id": sid, "status": "done"})


TIMEOUTS = {"location.get": 120000, "calendar.list": 120000, "contacts.search": 120000}  # 照 CommandSpec：要权限的 120 s


async def invoke_any(command: str, params: dict, timeout=20) -> dict:
    if not conns:
        return {"ok": False, "error": "no node"}
    iid = "inv_" + uuid.uuid4().hex[:8]
    fut = asyncio.get_event_loop().create_future()
    pending_invokes[iid] = fut
    ws = next(iter(conns))
    await ws.send_json({"type": "invoke", "id": iid, "command": command, "params": params, "timeout_ms": TIMEOUTS.get(command, 10000)})
    try:
        return await asyncio.wait_for(fut, timeout)
    except asyncio.TimeoutError:
        return {"ok": False, "error": "timeout"}
    finally:
        pending_invokes.pop(iid, None)


_U = lambda uid, title, body, beat, stake, srcs, why, verify=None, act_by=None: {
    "unit_id": uid, "title": title, "body": body, "beat": beat, "stake_type": stake, "act_by": act_by,
    "sources": [{"title": t, "url": u} for t, u in srcs], "why_did_i_see_this": why, "verify_hint": verify, "reaction": None, "seen": False}
FEED = {"editions": [{"edition_id": "ed_1", "kind": "morning", "day": time.strftime("%Y-%m-%d"), "units": [
    _U("u1", "Claude Duet 开放候补名单", "Anthropic 发布双人协作模式，目前对 Pro/Max 用户逐步开放。两人可以在同一个会话里分别提问，模型会区分发言人并保留各自的上下文。"
       "官方说明里提到后续会加入共享项目和权限控制，具体时间没有给出。社区里有人已经拿到资格，反馈主要集中在延迟和长上下文下的角色混淆。", "AI agent", "机会",
       [("anthropic.com", "https://www.anthropic.com"), ("The Verge", "https://www.theverge.com"), ("Hacker News 讨论", "https://news.ycombinator.com")],
       "你在关注个人 AI 助理，最近三次聊天都提到多人协作。", "两家来源对开放范围说法不一"),
    _U("u2", "Pixel 11 系统更新改了后台限制", "新版本对长连接应用收紧了后台网络；前台服务类型要求更严格。", "Android", "风险",
       [("Android Developers Blog", "https://android-developers.googleblog.com")], "你的 Android 端依赖前台服务保活。", act_by=str(int(time.time() * 1000) + 5 * 86400_000)),
    _U("u3", "本周 3 个开源 agent 框架发布 1.0", "包括两个 Python 框架和一个 TypeScript 框架，都主打工具调用与长期记忆。", "开源", "参考",
       [("GitHub Trending", "https://github.com/trending")], "你收藏过同类项目。"),
]}]}

IDEAS = [
    {"idea_id": "idea_1", "title": "我可以帮你跟进机票退款", "rationale": "邮件里有 10 月 14 日航班取消确认，但还没看到退款。", "action": "起草跟进邮件并追踪到账",
     "lane": "exploit", "scores": {"feasibility": 5, "personalization": 5, "novelty": 2, "value": 4, "composite": 0.86}, "status": "open", "expires_at": None},
    {"idea_id": "idea_2", "title": "把每日简报改成语音版", "rationale": "你通勤时常听播客，简报目前只有文字。", "action": "每天 8:30 生成 3 分钟音频",
     "lane": "explore", "scores": {"feasibility": 4, "personalization": 4, "novelty": 4, "value": 3, "composite": 0.71}, "status": "open", "expires_at": None},
    {"idea_id": "idea_3", "title": "整理 Android 端的崩溃日志", "rationale": "最近两次冒烟测试都有 ANR 记录。", "action": "汇总堆栈并按频次排序",
     "lane": "stretch", "scores": {"feasibility": 3, "personalization": 3, "novelty": 3, "value": 4, "composite": 0.58}, "status": "open", "expires_at": None},
]

GOALS = [
    {"goal_id": "g1", "title": "做出个人 AI 助理", "summary": "复刻 Muse 的单用户版本", "momentum": 0.62, "momentum_status": "on_track", "status": "active",
     "children": ["g1a", "g1b"], "updates": [{"title": "Core 冒烟通过", "summary": "", "at": int(time.time() * 1000) - 86400_000},
                                           {"title": "Android 登录与聊天可用", "summary": "", "at": int(time.time() * 1000) - 2 * 86400_000}],
     "suggestions": [{"suggestion_id": "s1", "idea_id": "idea_3", "title": "先跑通 Android 交互细节", "state": "pending"}], "task_ids": ["job_1"]},
    {"goal_id": "g1a", "title": "Android 端交互打磨", "summary": "聊天、动态、点子、目标、产物五页", "momentum": 0.4, "momentum_status": "at_risk", "status": "active",
     "children": ["g1a1"], "updates": [], "suggestions": [], "task_ids": []},
    {"goal_id": "g1a1", "title": "可访问性标签", "summary": "TalkBack 全覆盖", "momentum": 0.2, "momentum_status": "behind", "status": "active",
     "children": [], "updates": [], "suggestions": [], "task_ids": []},
    {"goal_id": "g1b", "title": "macOS 菜单栏端", "summary": "", "momentum": 0.8, "momentum_status": "on_track", "status": "paused",
     "children": [], "updates": [], "suggestions": [], "task_ids": []},
    {"goal_id": "g2", "title": "每周运动 3 次", "summary": "", "momentum": 0.3, "momentum_status": "behind", "status": "active",
     "children": [], "updates": [], "suggestions": [], "task_ids": []},
]

ARTIFACTS = [
    {"artifact_id": "art_1", "title": "Claude Duet 核验笔记", "kind": "markdown", "created_at": int(time.time() * 1000) - 3600_000, "preview": "两家来源对开放范围说法不一…",
     "content": "# 核验笔记\n\n两家来源对**开放范围**说法不一。\n\n## 来源\n\n- 来源 A：已对 Pro 开放\n- 来源 B：仍是 waitlist\n\n> 结论：以官方页面为准，等下周再看。\n\n| 来源 | 说法 | 可信度 |\n|---|---|---|\n| A | 已开放 | 中 |\n| B | 候补 | 高 |\n\n`claude-duet` 的 [官方说明](https://www.anthropic.com)。"},
    {"artifact_id": "art_2", "title": "每日 AI agent 简报 · 10/27", "kind": "letter", "created_at": int(time.time() * 1000) - 86400_000, "preview": "今天 3 条：Duet 候补、Pixel 后台限制、开源框架 1.0",
     "content": "## 今日 3 条\n\n1. Duet 候补名单\n2. Pixel 后台限制\n3. 开源框架 1.0"},
    {"artifact_id": "art_3", "title": "Android 冒烟测试结果", "kind": "json", "created_at": int(time.time() * 1000) - 2 * 86400_000, "preview": "{\"passed\": 19}",
     "content": "{\n  \"passed\": 19,\n  \"failed\": 0\n}"},
    {"artifact_id": "art_4", "title": "周报草稿", "kind": "html", "created_at": int(time.time() * 1000) - 3 * 86400_000, "preview": "本周进展与下周计划",
     "content": "<h2>周报</h2><p>本周进展与下周计划。</p>"},
]


async def finish_run(run: dict):
    """手动运行：3 s 后成功，结果发进主聊天，发 tasks.updated。"""
    await asyncio.sleep(3)
    mid = "msg_" + uuid.uuid4().hex[:8]
    text = "手动运行结果：今天有 3 条值得看的更新。"
    history["main"].append({"message_id": mid, "role": "assistant", "text": text, "presentations": [], "created_at": now_iso(), "task_id": run["job_id"],
                            "task_title": TASKS[run["job_id"]]["name"], "run_id": run["run_id"]})
    run.update(status="succeeded", finished_at=now_iso(), result="", session_id="main", message_id=mid)
    TASKS[run["job_id"]]["state"] = "active" if TASKS[run["job_id"]]["enabled"] else "paused"
    await emit("bot_message", {"session_id": "main", "message_id": mid, "title": "Familiar", "preview": text, "source": "task", "job_id": run["job_id"], "run_id": run["run_id"]})
    await emit("tasks.updated", {"job_id": run["job_id"], "run_id": run["run_id"], "change": "run_finished", "status": "succeeded", "message_id": mid})


# 预置一条历史运行：结果消息是主聊天里较早的一条（验证"跳到对应消息并高亮"要往前翻页）
task_runs["job_1"].append({"run_id": "run_0", "job_id": "job_1", "trigger": "scheduled", "attempt": 1, "status": "succeeded", "scheduled_for": _t0 + 6 * 600_000, "started_at": _t0 + 6 * 600_000,
                           "finished_at": _t0 + 6 * 600_000 + 42_000, "result": "", "error": None, "session_id": "main", "message_id": "seed_07"})
task_runs["job_1"].append({"run_id": "run_00", "job_id": "job_1", "trigger": "scheduled", "attempt": 1, "status": "timeout", "scheduled_for": _t0, "started_at": _t0,
                           "finished_at": _t0 + 1800_000, "result": "", "error": "timeout", "session_id": None, "message_id": None})
# 任务：词表照 Core（tasks-tracking H2）；一个暂停的任务 + 留意清单行
TASKS = {
    "job_1": {"job_id": "job_1", "name": "每日 AI agent 简报", "schedule_key": "daily@09:00", "enabled": True, "is_heartbeat": False, "state": "active", "goal_id": "g1"},
    "job_2": {"job_id": "job_2", "name": "月初账单检查", "schedule_key": "monthly@1-10:00", "enabled": False, "is_heartbeat": False, "state": "paused", "goal_id": None},
    "heartbeat-check": {"job_id": "heartbeat-check", "name": "留意清单", "schedule_key": "interval@30m", "enabled": True, "is_heartbeat": True, "state": "active", "checklist_count": 2, "goal_id": None},
}
CHECKLIST = ["快递到哪了", "明天上午的会有没有改时间"]
# 日记（diaries.*）：从昨天往前约 40 篇、每 7 天空一天，够翻两页；今天的由 diaries.generate 写
_DIARY_LINES = ["今天陪你把周报理清楚了，最后一版比第一版短了一半。", "你说想早点睡，结果还是聊到了十二点。",
                "我们一起查了去京都的路线，红叶季的酒店真贵。", "<!-- 内部备注 -->下午你在赶方案，我帮你核了三遍数字。",
                "你提到最近跑步膝盖有点疼，我记下了，下次提醒你换双鞋。"]
DIARIES: dict[str, dict] = {}
for _d in range(1, 46):
    if _d % 7 == 0:
        continue
    _day = time.strftime("%Y-%m-%d", time.localtime(time.time() - _d * 86400))
    DIARIES[_day] = {"date": _day, "title": "" if _d % 5 == 0 else f"第 {_d} 天前的小事",
                     "diary": "\n\n".join(_DIARY_LINES[(_d + k) % len(_DIARY_LINES)] for k in range(3)), "generatedAt": _day + "T14:00:00Z"}


def task_obj(t: dict) -> dict:
    runs = task_runs.get(t["job_id"], [])
    last = runs[0] if runs else None
    nxt = now_iso() + (900_000 if t["is_heartbeat"] else 18 * 3600_000)
    return {**t, "next_run_at": nxt, "last_run": {"run_id": last["run_id"], "status": last["status"], "at": last["started_at"]} if last else None}
history["main"][7].update(task_id="job_1", task_title="每日 AI agent 简报", run_id="run_0")


class RpcErr(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


async def rpc(method: str, p: dict, ws) -> dict:
    if method in FAIL:
        raise RpcErr("internal", "mock fail")
    if method == "chat.stream":
        sid = p.get("session_id") or ("ses_" + uuid.uuid4().hex[:8] if p.get("side") else "main")
        if sid not in sessions:
            sessions[sid] = {"session_id": sid, "title": p["text"][:12], "kind": "side"}
            await emit("sessions.updated", {"session_id": sid, "change": "created", "kind": "side"})
        uid = "msg_" + uuid.uuid4().hex[:8]
        history.setdefault(sid, []).append({"message_id": uid, "role": "user", "text": p.get("text", ""), "presentations": [], "created_at": now_iso()})
        asyncio.create_task(stream_reply(sid, p.get("text", "")))
        return {"message_id": uid, "session_id": sid}
    if method == "chat.history":
        msgs = history.get(p.get("session_id") or "main", [])
        if p.get("before"):
            idx = next((i for i, m in enumerate(msgs) if m["message_id"] == p["before"]), len(msgs))
            msgs = msgs[:idx]
        lim = int(p.get("limit") or 80)
        return {"messages": [dict(m, presentations=[dict(x, state=presentations.get(x["id"], {}).get("state")) for x in m.get("presentations", [])])
                             for m in msgs[-lim:]]}
    if method == "chat.option.select":
        pid = p.get("presentation_id") or str(p.get("option_id", "")).split(":")[0]
        pr = presentations.get(pid)
        if not pr:
            raise KeyError(f"presentation {pid} not found")
        if pr["state"]:
            raise ValueError("already selected")
        idx = int(p.get("index") or str(p.get("option_id")).split(":")[1])
        opt = pr["data"]["options"][idx - 1]
        state = {"selectedText": opt["text"], "selectedIndex": idx, "selectedOptionId": opt["option_id"], "selectedAt": now_iso()}
        pr["state"] = state
        await emit("delta.presentation", {"session_id": pr["session_id"], "host_message_id": pr["host"], "presentation_id": pid, "kind": "option",
                                          "data": pr["data"], "state": state, "inline": True, "update": True})
        uid = "msg_" + uuid.uuid4().hex[:8]
        history.setdefault(pr["session_id"], []).append({"message_id": uid, "role": "user", "text": opt["text"], "presentations": [], "created_at": now_iso()})
        asyncio.create_task(stream_reply(pr["session_id"], opt["text"] + "（不再出选项）"))
        return {"message_id": uid, "session_id": pr["session_id"], "text": opt["text"], "state": state}
    if method == "chat.cancel":
        return {}
    if method == "sessions.list":
        return {"sessions": [dict(s, updated_at=now_iso()) for s in sessions.values()]}
    if method == "approvals.list":
        return {"approvals": [a for a in approvals.values() if a["status"] == "pending"]}
    if method == "approval.decide":
        a = approvals[p["approval_id"]]
        a["status"] = "approved" if p["decision"].startswith("allow") else "denied"
        await emit("approval.decided", {"approval_id": a["approval_id"], "decision": p["decision"], "status": a["status"], "body": p.get("body")})
        return {}
    if method == "node.register":
        log("NODE.REGISTER", p.get("node_id"), p.get("display_name"), [c["name"] for c in p.get("commands", [])])
        asyncio.create_task(probe_node())
        return {}
    if method == "client.invoke.result":
        log("INVOKE.RESULT", json.dumps(p, ensure_ascii=False)[:300])
        f = pending_invokes.get(p.get("invoke_id"))
        if f and not f.done():
            f.set_result(p)
        return {}
    if method == "feed.list":
        return FEED
    if method == "feed.unit.reaction":
        for u in FEED["editions"][0]["units"]:
            if u["unit_id"] == p["unit_id"]:
                u["reaction"] = p.get("reaction")
        return {}
    if method == "feed.units.seen":
        for u in FEED["editions"][0]["units"]:
            if u["unit_id"] in p.get("unit_ids", []):
                u["seen"] = True
        return {}
    if method == "feed.unit.discuss":
        sid = "ses_d_" + p["unit_id"]
        if sid not in sessions:
            sessions[sid] = {"session_id": sid, "title": "讨论：" + next((u["title"] for u in FEED["editions"][0]["units"] if u["unit_id"] == p["unit_id"]), "")[:10], "kind": "discuss"}
            history[sid] = [{"message_id": "d_" + p["unit_id"], "role": "assistant", "text": "想聊这条的哪一部分？我先把两家来源的说法对一下。", "presentations": [], "created_at": now_iso()}]
            await emit("sessions.updated", {"session_id": sid, "change": "created", "kind": "discuss"})
        await asyncio.sleep(0.6)
        return {"session_id": sid}
    if method == "feed.regenerate":
        await asyncio.sleep(4)
        await emit("feed.updated", {"change": "edition_created", "edition_id": "ed_1", "kind": "morning", "units": len(FEED["editions"][0]["units"])})
        return {"edition_id": "ed_1"}
    if method == "ideas.list":
        return {"ideas": [i for i in IDEAS if i["status"] != "dismissed"]}
    if method == "ideas.execute":
        idea = next(i for i in IDEAS if i["idea_id"] == p["idea_id"])
        await asyncio.sleep(1.2)
        sid = "ses_i_" + idea["idea_id"]
        idea["status"] = "executing"
        sessions[sid] = {"session_id": sid, "title": idea["title"][:12], "kind": "idea"}
        history[sid] = [{"message_id": "i_" + idea["idea_id"], "role": "assistant", "text": f"开始做：{idea['action']}。我先列一下步骤。", "presentations": [], "created_at": now_iso()}]
        await emit("sessions.updated", {"session_id": sid, "change": "created", "kind": "idea"})
        await emit("ideas.updated", {"idea_id": idea["idea_id"]})
        return {"session_id": sid}
    if method == "ideas.feedback":
        log("IDEA.FEEDBACK", p)
        if p.get("kind") == "dismiss":
            next(i for i in IDEAS if i["idea_id"] == p["idea_id"])["status"] = "dismissed"
        return {}
    if method in ("goals.list", "goals.get"):
        if method == "goals.get":
            return {"goals": [g for g in GOALS if g["goal_id"] == p["goal_id"]]}
        return {"goals": [g for g in GOALS if g["goal_id"] in ("g1", "g2")]}
    if method == "tasks.list":
        return {"tasks": [task_obj(t) for t in TASKS.values()]}
    if method == "tasks.runs":
        t = TASKS.get(p["job_id"])
        if not t:
            raise RpcErr("not_found", "task")
        return {"task": {**task_obj(t), **({"checklist": CHECKLIST} if t["is_heartbeat"] else {})}, "runs": task_runs.get(p["job_id"], [])}
    if method == "tasks.update":
        t = TASKS.get(p["job_id"])
        if not t:
            raise RpcErr("not_found", "task")
        t.update(enabled=bool(p["enabled"]), state=t["state"] if t["state"] == "running" else ("active" if p["enabled"] else "paused"))
        await emit("tasks.updated", {"job_id": t["job_id"], "change": "updated"})
        return {"task": task_obj(t)}
    if method == "tasks.run":
        t = TASKS.get(p["job_id"])
        if not t:
            raise RpcErr("not_found", "task")
        if t["state"] == "running":
            raise RpcErr("busy", "running")
        rid = "run_" + uuid.uuid4().hex[:6]
        run = {"run_id": rid, "job_id": p["job_id"], "trigger": "manual", "attempt": 1, "status": "running", "scheduled_for": None, "started_at": now_iso(), "finished_at": None,
               "result": None, "error": None, "session_id": None, "message_id": None}
        task_runs.setdefault(p["job_id"], []).insert(0, run)
        t["state"] = "running"
        await emit("tasks.updated", {"job_id": t["job_id"], "run_id": rid, "change": "run_started"})
        asyncio.create_task(finish_run(run))
        return {"run_id": rid}
    if method == "tasks.delete":
        t = TASKS.get(p["job_id"])
        if not t:
            raise RpcErr("not_found", "task")
        if t["is_heartbeat"]:
            raise RpcErr("bad_request", "builtin")
        del TASKS[p["job_id"]]
        await emit("tasks.updated", {"job_id": p["job_id"], "change": "deleted"})
        return {}
    if method == "artifacts.list":
        return {"artifacts": [{k: v for k, v in a.items() if k != "content"} for a in ARTIFACTS]}
    if method == "artifacts.get":
        return next(a for a in ARTIFACTS if a["artifact_id"] == p["artifact_id"])
    if method == "diaries.list":
        rows = sorted(DIARIES.values(), key=lambda d: d["date"], reverse=True)
        if p.get("cursor"):
            rows = [d for d in rows if d["date"] < p["cursor"]]
        page = rows[: int(p.get("limit") or 30)]
        await asyncio.sleep(0.4)
        return {"diaries": page, "next_cursor": page[-1]["date"] if page else "", "has_more": len(rows) > len(page), "total": len(DIARIES)}
    if method == "diaries.get":
        if p.get("date") not in DIARIES:
            raise RpcErr("not_found", "diary")
        return {"diary": DIARIES[p["date"]]}
    if method == "diaries.generate":
        day = p.get("date") or time.strftime("%Y-%m-%d")
        await asyncio.sleep(5)
        DIARIES[day] = {"date": day, "title": "今天写下的一页", "diary": "今天你问了我很多关于日记的问题。\n\n- 先把列表搭好\n- 再把详情页做完\n\n晚上你说明天继续。",
                        "generatedAt": day + "T14:00:00Z"}
        await emit("diaries.updated", {"date": day})
        return {"diary": DIARIES[day]}
    if method == "memory.files.get":
        return {"content": f"# {p['name']}\n\n（mock 内容）"}
    if method == "devices.list":
        return {"devices": [{"node_id": "mac-1", "display_name": "Yoli 的 Mac", "platform": "macos", "online": True, "last_seen_at": now_iso()}]}
    if method == "core.status":
        return {"core_id": "mock", "role": "primary", "models": {"chat": "claude-opus-5.5"}, "relay_ok": True, "peers": []}
    return {}


async def probe_node():
    """登记后探一次节点命令，验证 invoke 链路。"""
    await asyncio.sleep(1.5)
    for cmd, params in [("device.battery", {}), ("device.network", {})]:
        r = await invoke_any(cmd, params)
        log("PROBE", cmd, json.dumps(r, ensure_ascii=False)[:300])


async def ws_handler(req: web.Request):
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    msg = await ws.receive()
    hello = json.loads(msg.data) if msg.type == WSMsgType.TEXT else {}
    log("HELLO", {k: (v[:10] + "…" if k == "access_token" else v) for k, v in hello.items()})
    if hello.get("type") != "hello" or not str(hello.get("access_token", "")).startswith("at_"):
        await ws.send_json({"type": "error", "error": {"code": "unauthorized", "message": "bad token"}})
        await ws.close(code=4401)
        return ws
    await ws.send_json({"type": "hello_ok", "core_id": "mock", "seq": SEQ0 + len(events),
                        **({"modules": {m: {"enabled": False, "name": m} for m in MODULES_OFF}} if MODULES_OFF else {})})
    for ev in [e for e in events if e["seq"] > int(hello.get("last_seq") or 0)]:
        await ws.send_json(ev)
    conns.add(ws)
    try:
        async for m in ws:
            if m.type != WSMsgType.TEXT:
                continue
            f = json.loads(m.data)
            if f.get("type") == "ping":
                await ws.send_json({"type": "pong"})
                continue
            if f.get("type") == "req":
                if f["method"] not in ("client.invoke.result",):
                    log("REQ", f["method"], json.dumps(f.get("params"), ensure_ascii=False)[:160])
                try:
                    res = await rpc(f["method"], f.get("params") or {}, ws)
                    await ws.send_json({"type": "res", "id": f["id"], "ok": True, "result": res})
                except RpcErr as e:
                    await ws.send_json({"type": "res", "id": f["id"], "ok": False, "error": {"code": e.code, "message": str(e)}})
                except Exception as e:  # noqa: BLE001
                    await ws.send_json({"type": "res", "id": f["id"], "ok": False, "error": {"code": "internal", "message": str(e)}})
    finally:
        conns.discard(ws)
    return ws


async def push(req: web.Request):
    """调试口：POST /mock/bot_message {text} 模拟定时任务结果推送。"""
    b = await req.json() if req.can_read_body else {}
    mid = "msg_" + uuid.uuid4().hex[:8]
    text = b.get("text", "今天有 3 条值得看的更新。")
    history["main"].append({"message_id": mid, "role": "assistant", "text": text, "presentations": [], "created_at": now_iso(), "task_id": "job_1"})
    await emit("bot_message", {"session_id": "main", "message_id": mid, "title": "每日 AI agent 简报", "preview": text})
    return web.json_response({"ok": True, "message_id": mid})


async def do_invoke(req: web.Request):
    """调试口：POST /mock/invoke {command, params}。"""
    b = await req.json()
    return web.json_response(await invoke_any(b["command"], b.get("params", {}), timeout=130))


def main():
    global PORT, PASS, FAIL, MODULES_OFF
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--passphrase", default=PASS)
    ap.add_argument("--fail", default="", help="逗号分隔的 RPC 名，一律返回错误")
    ap.add_argument("--modules-off", default="", help="逗号分隔的模块 id，hello_ok 里记为关着")
    a = ap.parse_args()
    PORT, PASS = a.port, a.passphrase
    FAIL = {m for m in a.fail.split(",") if m}
    MODULES_OFF = {m for m in a.modules_off.split(",") if m}
    app = web.Application()
    app.add_routes([web.post("/v1/auth/login", login), web.post("/v1/auth/refresh", refresh),
                    web.get("/v1/health", lambda r: web.json_response({"ok": True})), web.get("/v1/ws", ws_handler),
                    web.post("/mock/bot_message", push), web.post("/mock/invoke", do_invoke)])
    log(f"mock core on 127.0.0.1:{PORT}")
    web.run_app(app, host="127.0.0.1", port=PORT, print=None)


if __name__ == "__main__":
    main()
