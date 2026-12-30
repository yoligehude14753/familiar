# pam 命令行：驱动 Agent Core 的全部场景；将来 UI 走事件流（`pam events --follow` 同源）与 RPC。
# 用法：pam [--data-dir DIR] <command> ...；数据目录默认 ~/.pam（或环境变量 PAM_HOME）
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import logging
import os
import queue
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler

if not __package__:
    __package__ = "pam"  # anyio 重活子进程以 __mp_main__ 按文件重跑本模块，无包上下文，相对导入会失败

from .base import design, oscompat, lifecycle
from .guard import safety
from .chat import user_input
from .app import App
from .store.events import APPROVAL_DECIDED, APPROVAL_REQUESTED, DELTA_COMPACTION_DONE, DELTA_MESSAGE_DONE, DELTA_PRESENTATION, DELTA_TOOL_COMPLETED, DELTA_TOOL_STARTED, SUBAGENTS_UPDATED
from .feeds.feed import clean_hint
from .feeds import ideas as ideas_mod
from .chat.presentations import render_card

OPTION_SETTLE_TIMEOUT_SECONDS = 30


def out(s: str = "") -> None:
    print(s, flush=True)


def jdump(v) -> None:
    print(json.dumps(v, ensure_ascii=False, indent=2, default=str), flush=True)


# 启动阶段标记：壳（windows/src/local-core.ts 的 coreStageNote）读日志尾巴认这会儿真在做哪一步，
# 页面说「正在初始化数据库…」而不是一直泛化的「正在启动」。只加日志，不改任何启动逻辑。
STEP_PREFIX = "STEP:"


def _step(tag: str) -> None:
    """往 stderr 打一行 `STEP:<tag>`（db-init / db-ready / serving）。

    必须活着出得来：cmd_serve 里的 _quiet_captured_stderr() 会把 logging 的 StreamHandler 提到 WARNING 及以上
    （它的用途就是别往壳占着的 pam-core.log 里重复刷 INFO 长行），走 logging 的 handler 会被它吞掉。所以：
     1) 直接写控制台那一路（sys.__stderr__：壳用 `cmd /c … >> pam-core.log 2>&1` 起的，它就是那份日志文件），
        绕过 handler 的级别——quiet 模式照旧只压 INFO 长行，阶段标记不受影响；
     2) 再用独立 logger "pam.step" 记一条：handler 配好之后（cmd_serve 的 logs/core.log）那一份里也有，
        壳读 pam-core.log 或 logs/core.log 任一份都认。
    两个都写不出去（stderr 被关掉 / 编码不对）也不挡启动。
    """
    line = f"{STEP_PREFIX}{tag}"
    try:
        stream = sys.__stderr__ or sys.stderr
        if stream is not None:
            stream.write(line + "\n")
            stream.flush()
    except (OSError, ValueError):  # best-effort: 阶段标记只是日志，stderr 被关掉 / 编码不对不能挡启动
        pass
    try:
        logging.getLogger("pam.step").info(line)
    except (OSError, ValueError):  # 同上：日志写不出去不挡启动
        pass


def ts(t: float | None) -> str:
    return datetime.fromtimestamp(t).strftime("%m-%d %H:%M") if t else "-"


# ---------------- chat 流式打印 ----------------
async def stream_turn(app: App, coro, sid: str) -> dict:
    """边跑边打印：文字增量、工具卡片、审批卡片。回合期间本进程自己驱动 soul tick（网关进程看不到这里的回合，防抖和顺延要在这边发）。"""
    from .chat.soul import TICK_S

    async def _soul_ticks():
        while True:
            await asyncio.sleep(TICK_S)
            try:
                app.soul.tick()
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.DatabaseError):
                pass

    from . import cli_local

    ticker = None if cli_local.in_core() else asyncio.ensure_future(_soul_ticks())  # 在 Core 里执行时 Core 自己在 tick
    try:
        return await _stream_turn(app, coro, sid)
    finally:
        if ticker:
            ticker.cancel()


def _done_text(app: App, done: dict) -> str:
    """正文只走内存消息流、不进事件表：CLI 在消息终态时打印已入库的整条正文。"""
    if "text" in done:
        return str(done["text"])
    row = app.db.one("SELECT content FROM messages WHERE message_id=?", (done.get("message_id"),))
    return str(row["content"] or "") if row else ""


async def _stream_turn(app: App, coro, sid: str) -> dict:
    q = app.bus.subscribe()
    state = {"line_open": False}

    def nl():
        if state["line_open"]:
            sys.stdout.write("\n")
            state["line_open"] = False

    def handle(ev: dict):
        e, p = ev["event"], ev["payload"]
        if e == DELTA_MESSAGE_DONE and p.get("session_id") == sid:
            text = _done_text(app, p)
            sys.stdout.write(text)
            sys.stdout.flush()
            state["line_open"] = bool(text) and not text.endswith("\n")
        elif e == DELTA_TOOL_STARTED:
            nl()
            who = "" if p.get("session_id") == sid else "[子 agent] "
            out(f"{who}[工具] {p['name']}({json.dumps(p.get('args'), ensure_ascii=False)[:200]})")
        elif e == DELTA_TOOL_COMPLETED:
            nl()
            ap = p.get("approval") or {}
            extra = f" 审批={ap.get('decision')}" if ap.get("decision") and ap.get("decision") != "not_required" else ""
            who = "" if p.get("session_id") == sid else "[子 agent] "
            out(f"{who}[工具完成] {p['name']} {p['status']}{extra}：{p.get('summary', '')[:160]}")
        elif e == DELTA_PRESENTATION and p.get("session_id") == sid:
            nl()
            out(render_card(p["kind"], p["data"], p["presentation_id"]))
        elif e == SUBAGENTS_UPDATED:
            nl()
            out(f"[子 agent] {p['agent_id']} {p['change']}{' ' + p['status'] if p.get('status') else ''}")
        elif e == APPROVAL_REQUESTED:
            nl()
            out(f"[待审批] {p['approval_id']} {p['tool']} {json.dumps(p['payload'], ensure_ascii=False)[:200]}")
            out(f"         原因：{p['reason']}；决定：pam approve {p['approval_id']} allow_once|allow_session|deny（永久的要加 --confirm-always）")
        elif e == APPROVAL_DECIDED and not p.get("auto"):
            nl()
            out(f"[审批结果] {p['approval_id']} {p['decision']}")
        elif e == APPROVAL_DECIDED and p.get("auto"):
            nl()
            out(f"[自动审批] {p['decision']}：{p.get('reason', '')}")
        elif e == DELTA_COMPACTION_DONE:
            nl()
            out(f"[compaction] 压缩 {p['compacted']} 条消息")

    async def pump_events_until(awaited_future: asyncio.Future) -> None:
        while not awaited_future.done():
            getter = asyncio.ensure_future(q.get())
            done, _ = await asyncio.wait({getter, awaited_future}, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                handle(getter.result())
            else:
                getter.cancel()

    task = asyncio.ensure_future(coro)
    try:
        await pump_events_until(task)
        # 没带选项卡的回复会在回合结束后由后台补卡；CLI 一停止监听就打印不出来，所以先等补卡做完（设上限，补卡模型卡住时不拖住 CLI）
        pending_options = asyncio.ensure_future(asyncio.wait_for(app.agent.settle_options(), timeout=OPTION_SETTLE_TIMEOUT_SECONDS))
        await pump_events_until(pending_options)
        if not pending_options.cancelled() and isinstance(pending_options.exception(), asyncio.TimeoutError):
            out("[选项] 补选项卡超时，已跳过")
        while not q.empty():
            handle(q.get_nowait())
    finally:
        app.bus.unsubscribe(q)
    res = task.result()
    nl()
    if res["status"] == "slash":
        out(res["text"])
    elif res["status"] in ("queued", "steered"):
        out("[已收下] 会话正在回复或手机任务在跑，这一句排在后面 / 已交给手机任务" if res["status"] == "queued" else "[已收下] 这一句已交给手机任务")
    elif res["status"] == "nothing_to_do":
        out(f"[nothing_to_do] {res.get('reason', '')}")
    elif res["status"] not in ("done",):
        out(f"[turn {res['status']}] {res.get('error') or ''}")
    return res


# ---------------- 命令实现 ----------------
async def cmd_init(app: App, a) -> None:
    out(f"数据目录：{app.cfg.data_dir}")
    out(f"配置：{app.cfg.data_dir / 'config.toml'}")
    out(f"工作区：{app.cfg.workspace}（git: {'yes' if app.ws.has_git() else 'no'}）")
    out(f"主会话：{app.session_store.main_session_id()}；内置心跳任务 {len(app.tasks.list(include_heartbeat=True))} 个")


from .chat.sidechat import side_title  # noqa: E402


async def cmd_chat(app: App, a) -> None:
    text = " ".join(a.text)
    if a.side:
        sid = app.session_store.new_session("side", title=side_title(text))
        out(f"[旁聊] {sid}")
    else:
        sid = a.session or app.session_store.main_session_id()
    if text.strip().split()[0:1] == ["/stop"] and not a.side:
        out(app.agent.cancel(sid) and "已停止" or f"已写入停止标志（会话 {sid}）")
        return
    # 走统一收话口（user_input.take，来源 via=cli）：和打字同一套——打码、手机任务分拣、会话正忙就排在这一轮后面（不再直接退出）
    await stream_turn(app, take_and_wait(app, sid, text, via=user_input.CLI), sid)


async def take_and_wait(app: App, sid: str, text: str, **kw) -> dict:
    """命令行收话：会话空闲时等这一轮跑完；会话正忙（排队 / 并进当前这一轮）就回执后立即返回，不等排着的那一轮
    （命令行进程等不到别人占着的回合结束，否则一直挂着；test_one_core.test_cli_chat_queues_when_session_busy）。"""
    if user_input.is_slash(text):
        return await user_input.run(app, sid, text, **kw)
    ack = user_input.take(app, sid, text, **kw)
    if ack.get("delivery") == "steer":
        return {"status": "steered", "text": "", **ack}
    if ack.get("queued"):
        return {"status": "queued", "text": "", **ack}
    return {**await app.agent.queue.result_of(ack["message_id"]), "message_id": ack["message_id"]}


SESSION_OPS = (("archive", "session.archive"), ("unarchive", "session.unarchive"), ("pin", "session.pin"),
               ("unpin", "session.unpin"), ("delete", "session.delete"))


async def cmd_sessions(app: App, a) -> None:
    # 管理（sessions-rpc R-10）：走同一套 RPC 方法，规则与事件和端上一致
    op = next(((m, v) for k, m in SESSION_OPS if (v := getattr(a, k))), None) or (("session.rename", a.rename[0]) if a.rename else None)
    if op:
        import asyncio

        from .entry.rpc import Rpc
        from .base.rpc_base import RpcError

        method, sid = op
        params = {"session_id": sid, **({"title": a.rename[1]} if method == "session.rename" else {})}
        try:
            r = await Rpc(app, background=lambda c: asyncio.ensure_future(c)).call(method, params)
        except RpcError as e:
            return out(f"失败（{e.code}）：{e}")
        return out(f"已完成：{method} {sid}" + (f" -> {r['title']}" if method == "session.rename" else ""))
    if getattr(a, "purge_test", False):
        from .chat.sidechat import purge_tagged

        rows = purge_tagged(app, apply=bool(a.apply))
        for r in rows:
            out(f"{r['session_id']:<20} {r['kind']:<6} {r['origin_kind']:<6} {ts(r['updated_at'])}  {r['title'] or ''}")
        return out(f"{'已删除' if a.apply else '将删除（dry-run，加 --apply 才删）'} {len(rows)} 个带测试标记的会话")
    if a.show:
        for m in app.session_store.history(a.show, limit=a.last, include_compacted=True):
            meta = json.loads(m["meta"] or "{}")
            if meta.get("hidden") and not a.hidden:
                continue
            if meta.get("hidden"):
                out(f"{ts(m['created_at'])} [后台] {m['content'][:a.width]}")
                continue
            if m["role"] == "tool":
                out(f"  [tool:{m['name']}] {m['content'][:150]}")
            elif m["role"] == "assistant" and m["tool_calls"]:
                names = [tc["function"]["name"] for tc in json.loads(m["tool_calls"])]
                out(f"{ts(m['created_at'])} assistant -> {names} {m['content'][:200]}")
            else:
                tag = f" ({meta['task_title']})" if meta.get("task_title") else (" (主动)" if meta.get("source") == "proactive" else "")
                out(f"{ts(m['created_at'])} {m['role']}{tag}: {m['content'][:a.width]}")
                for pr in app.presentations.for_message(m["message_id"]):
                    out(render_card(pr["kind"], pr["data"], pr["presentation_id"]))
        return
    for s in app.session_store.sessions(include_hidden=a.all):
        out(f"{s['session_id']:<20} {s['kind']:<6} {s['n']:>4} 条  {ts(s['updated_at'])}  {s['title'] or ''}")


async def cmd_tasks(app: App, a) -> None:
    if a.op == "list":
        rows = app.tasks.list(include_heartbeat=a.all)
        if a.json:
            return jdump(rows)
        for t in rows:
            lr = t["last_run"] or {}
            out(f"{t['job_id']:<24} {t['schedule_key']:<18} 下次 {ts(t['next_run_at'])}  上次 {lr.get('status', '-')}  {'[心跳] ' if t['is_heartbeat'] else ''}{t['title']}")
    elif a.op == "run":
        rid = app.tasks.claim_run(a.job_id, "manual")  # 查重和插入在同一个写事务里：已经在跑就不再起一份
        if rid is None:
            raise SystemExit(f"定时任务 {a.job_id} 正在运行，等这次跑完")
        r = await stream_turn_task(app, a.job_id, rid)
        out(f"run {r['run_id']} status={r['status']} trigger={r['trigger']} message_id={r['message_id']}")
        if r["error"]:
            out(f"error: {r['error']}")
    elif a.op == "delete":
        await app.tasks.remove(a.job_id)  # 正在跑的运行先停稳，再删任务和运行会话（同 tasks.delete）
        out(f"已删除 {a.job_id}")
    elif a.op == "runs":
        rows = app.tasks.runs(a.job_id, limit=a.limit)
        if a.json:
            return jdump(rows)
        for r in rows:
            out(f"{r['run_id']} {r['job_id']} {r['trigger']:<9} {r['status']:<9} {ts(r['started_at'])} {(r['result'] or r['error'] or '')[:100]!r}")


async def stream_turn_task(app: App, job_id: str, run_id: str) -> dict:
    q = app.bus.subscribe(lambda ev: ev["event"] in (DELTA_TOOL_STARTED, DELTA_TOOL_COMPLETED, APPROVAL_REQUESTED))
    t = asyncio.ensure_future(app.tasks.run(run_id))
    while not t.done():
        g = asyncio.ensure_future(q.get())
        done, _ = await asyncio.wait({g, t}, return_when=asyncio.FIRST_COMPLETED)
        if g in done:
            p = g.result()["payload"]
            e = g.result()["event"]
            if e == APPROVAL_REQUESTED:
                out(f"[待审批] {p['approval_id']} {p['tool']}：pam approve {p['approval_id']} <decision>")
            else:
                out(f"[{'工具' if e == DELTA_TOOL_STARTED else '工具完成'}] {p['name']} {p.get('status', '')}")
        else:
            g.cancel()
    app.bus.unsubscribe(q)
    return t.result()


async def cmd_feed(app: App, a) -> None:
    if a.op == "prompt":
        if a.action == "set":
            p = app.feed.set_prompt(" ".join(a.text), name=a.name)
            out(f"已设置 feed 指令 [{p['name']}] {p['prompt_id']}：{p['prompt']}")
        elif a.action == "get":
            rows = [app.feed.get_prompt(a.name)] if a.name != "*" else app.feed.prompts()
            for p in rows:
                out(f"[{p['name']}] {p['prompt']}" if p else "（未设置）")
        elif a.action == "delete":
            app.feed.delete_prompt(a.name)
            out("已删除")
    elif a.op == "generate":
        if _module_off(app, "feed"):
            return
        r = await app.feed.generate(kind=a.kind, name=a.name)
        jdump(r)
    elif a.op == "show":
        eds = app.feed.show(a.name)
        if a.json:
            return jdump(eds)
        for e in eds:
            out(f"=== {e['day']} {e['kind']} [{e['prompt_name']}] {e['title']} ({e['edition_id']})")
            for u in e["units"]:
                out(f"- {u['unit_id']} 【{u['kicker']}】{u['title']}  reaction={u['reaction'] or '-'} seen={'y' if u['seen_at'] else 'n'}")
                out(f"    beat={u.get('beat') or '-'} stake={u.get('stake_type') or '-'} act_by={u.get('act_by') or '-'}")
                out(f"    {u['body_md'][:a.width]}")
                out(f"    为什么推给我：{u['why_did_i_see_this']}")
                if hint := clean_hint(u["verify_hint"]):
                    out(f"    需核验：{hint}")
                for s in u["sources"]:
                    out(f"    来源：{s['title'][:60]} {s['url']}")
    elif a.op == "react":
        app.feed.react(a.unit_id, a.reaction)
        out("ok")
    elif a.op == "seen":
        app.feed.seen(a.unit_id, a.dwell_ms)
        out("ok")
    elif a.op == "delete":
        app.feed.delete_unit(a.unit_id)
        out("已删除")
    elif a.op == "discuss":
        sid = app.feed.discuss_session(a.unit_id)
        out(f"[讨论会话] {sid}")
        await stream_turn(app, app.feed.discuss_turn(unit_id=a.unit_id, sid=sid, text=" ".join(a.text)), sid)


def _module_off(app: App, mid: str) -> bool:
    """命令行生成类命令也受功能模块管（G-C4-12）：关着就说一句、不生成。"""
    if app.modules.enabled(mid):
        return False
    out(f"「{app.modules.specs[mid].name_zh}」功能已关闭，可以在 设置 › 关于 › 开发者选项 里打开")
    return True


async def cmd_ideas(app: App, a) -> None:
    if a.op == "generate":
        if _module_off(app, "ideas"):
            return
        jdump(await app.ideas.generate(max_ideas=a.max, force=True))
    elif a.op == "list":
        rows = app.ideas.list(all_=a.all)
        if a.json:
            return jdump(rows)
        for i in rows:
            out(f"{i['idea_id']}  先后={i['composite'] or 0:.2f}  [{i['status']}/{i['build_status']}] {i['title']}")
            out(f"    依据：{i['rationale'][:a.width]}")
            out(f"    动作：{i['action'][:a.width]}")
            out(f"    lane={i.get('lane')} domain={i.get('domain')} {i.get('date_label') or ''}")
            out(f"    信号：{(i.get('signal') or '')[:a.width]}")
            if i.get("contract"):
                out(f"    契约：{i['contract'][:a.width]}")
            out(f"    dedupKey={i['dedup_key']} 过期 {ideas_mod.expiry_text(i['expires_at'])}{' 目标 ' + i['goal_id'] if i['goal_id'] else ''}")
    elif a.op == "do":
        idea = app.ideas.get(a.idea_id)
        out(f"[执行点子] {idea['title']}")
        task = app.ideas.do(a.idea_id)
        # 会话 id 在 do() 里创建；先等它出现再按会话过滤打印
        res = await stream_any(app, task)
        out(f"[点子会话] {res['session_id']} status={res['status']}")
    elif a.op in ("dismiss", "like", "dislike"):
        if a.op == "dismiss":
            app.ideas.dismiss(a.idea_id)
        else:
            app.ideas.feedback(a.idea_id, a.op)
        out("ok")


async def stream_any(app: App, coro) -> dict:
    """不预知会话 id：打印所有会话的文字增量与工具卡片。"""
    holder = {"sid": None}

    async def wrapped():
        return await coro

    q = app.bus.subscribe()
    t = asyncio.ensure_future(wrapped())
    open_line = False
    while True:
        if t.done() and q.empty():
            break
        if t.done():
            ev = q.get_nowait()
        else:
            g = asyncio.ensure_future(q.get())
            done, _ = await asyncio.wait({g, t}, return_when=asyncio.FIRST_COMPLETED)
            if g not in done:
                g.cancel()
                continue
            ev = g.result()
        e, p = ev["event"], ev["payload"]
        if e == DELTA_PRESENTATION:
            if open_line:
                out()
                open_line = False
            out(render_card(p["kind"], p["data"], p["presentation_id"]))
        elif e == DELTA_MESSAGE_DONE:
            holder["sid"] = holder["sid"] or p["session_id"]
            sys.stdout.write(_done_text(app, p))
            sys.stdout.flush()
            open_line = True
        elif e in (DELTA_TOOL_STARTED, DELTA_TOOL_COMPLETED, APPROVAL_REQUESTED):
            if open_line:
                out()
                open_line = False
            if e == APPROVAL_REQUESTED:
                out(f"[待审批] {p['approval_id']} {p['tool']}：pam approve {p['approval_id']} <decision>")
            elif e == DELTA_TOOL_STARTED:
                out(f"[工具] {p['name']}({json.dumps(p.get('args'), ensure_ascii=False)[:160]})")
            else:
                out(f"[工具完成] {p['name']} {p['status']}：{p.get('summary', '')[:120]}")
    app.bus.unsubscribe(q)
    if open_line:
        out()
    return t.result()


async def cmd_goals(app: App, a) -> None:
    if a.op == "list":
        for g in app.goals.list(None if a.all else "active"):
            out(f"{g['goal_id']}  [{g['status']}/{g['momentum_status']}] {g['title']} — {g['momentum'] or g['summary']}")
        out("")
        out("追踪（全部定时任务）：")
        for t in app.goals.tracking(runs_per_task=1):
            lr = t["runs"][0] if t["runs"] else {}
            out(f"  {t['job_id']:<24} {t['schedule_key']:<18} 下次 {ts(t['next_run_at'])} 上次 {lr.get('status', '-')}  {'[心跳] ' if t['is_heartbeat'] else ''}{t['title']}")
    elif a.op == "show":
        if not a.goal_id:
            out("追踪：全部定时任务与运行记录")
            for t in app.goals.tracking(runs_per_task=a.runs):
                out(f"- {t['job_id']} {t['title']} {t['schedule_key']} 下次 {ts(t['next_run_at'])}{' 目标 ' + t['goal_id'] if t['goal_id'] else ''}")
                for r in t["runs"]:
                    out(f"    {r['run_id']} {r['trigger']} {r['status']} {ts(r['started_at'])} {(r['result'] or r['error'] or '')[:80]!r}")
            return
        g = app.goals.get(a.goal_id)
        if a.json:
            return jdump(g)
        out(f"# {g['title']}  ({g['goal_id']}, {g['source']}, {g['status']})")
        out(f"Summary: {g['summary']}")
        out(f"Description: {g['description']}")
        out(f"Momentum: {g['momentum']}（{g['momentum_status']}）")
        out(f"讨论线程：{g['thread_session_id']}；验收规则：{json.dumps(g['acceptance_rules'], ensure_ascii=False)}")
        if g["children"]:
            out("子目标：" + "；".join(f"{c['goal_id']} {c['title']}" for c in g["children"]))
        out("时间线：")
        for u in g["updates"]:
            out(f"  {ts(u['effective_at'])} {u['title']}：{u['summary'][:120]}")
        out("建议：")
        for s in g["suggestions"]:
            out(f"  {s['suggestion_id']} [{s['state']}] {s['idea_title']}")
        out("定时任务：")
        for t in g["tasks"]:
            out(f"  {t['job_id']} {t['title']} {t['schedule_key']} 下次 {ts(t['next_run_at'])}")
            for r in app.tasks.runs(t["job_id"], limit=a.runs):
                out(f"    {r['run_id']} {r['trigger']} {r['status']} {ts(r['started_at'])}")
    elif a.op == "create":
        g = app.goals.create(a.title, a.summary, a.description, source=a.source,
                             acceptance_rules=json.loads(a.rules) if a.rules else None)
        out(f"已建目标 {g['goal_id']}：{g['title']}")
    elif a.op == "suggestion":
        s = app.goals.decide_suggestion(a.suggestion_id, a.decision)
        out(f"{s['suggestion_id']} -> {s['state']}")


async def cmd_approvals(app: App, a) -> None:
    rows = app.sentinel.list(None if a.all else "pending")
    if a.json:
        return jdump(rows)
    for r in rows:
        out(f"{r['approval_id']}  {r['status']:<9} {r['decision'] or '-':<13} {r['tool']:<14} origin={r['origin']} {ts(r['created_at'])}")
        out(f"    payload={r['payload'][:200]}  scope={r['scope']}")
        out(f"    原因：{r['reason']}")


ALWAYS_DECISIONS = ("allow_always", "deny_always")


async def cmd_approve(app: App, a) -> None:
    if a.decision in ALWAYS_DECISIONS and not getattr(a, "confirm_always", False):
        # 命令行经本机回环令牌进来，没有「是不是用户本人」的凭据；「永久允许 / 永久拒绝」会改以后的审批默认值，要明确加 --confirm-always
        raise ValueError(f"{a.decision} 会永久改变以后的审批结果：确认是你本人要这样做，请加 --confirm-always；或在 App 里点卡片")
    from .tasking import approval_decide

    r = approval_decide.apply(app, a.approval_id, {"decision": a.decision, "scope": a.scope,
                                                "body": a.body, "lifetime": a.lifetime},
                             {"via": "cli", "identity": "local"})
    out(f"{r['approval_id']} -> {r['status']} ({r['decision']})")


async def cmd_outbox(app: App, a) -> None:
    for r in app.db.all("SELECT * FROM outbox ORDER BY created_at DESC LIMIT 20"):
        # 发送记录（outward.record）：渠道 / 经哪条路 / 状态
        via = f"{r.get('channel') or ''}/{r.get('via') or ''}".strip("/")
        err = f" ({r['error']})" if r.get("error") else ""
        out(f"{r['outbox_id']} {r['status']} {via} -> {r['recipient']} [{r['subject']}] {r['body'][:120]}{err}")


async def cmd_memory(app: App, a) -> None:
    if a.op == "search":
        for h in app.memory.search(" ".join(a.text), top_k=a.k):
            out(f"[{h['ref']}] {h['text'][:300]}")
    elif a.op == "append":
        out(app.memory.append(" ".join(a.text), source="cli") or "没记：疑似密码、验证码、证件号或卡号")
    elif a.op == "consolidate":
        r = await app.memory.consolidate(trigger="manual")
        jdump(r)
        for st in app.db.all("SELECT step, kind, status, model FROM workflow_steps WHERE run_id=? ORDER BY id", (r["run_id"],)):
            out(f"  step {st['step']:<22} {st['kind']:<6} {st['status']}")
        out("\n".join(app.ws.log(3)))
    elif a.op == "discard-stuck":  # 只出条数和留底路径，不出正文；和整理同一把锁，那边正在写就等它写完
        from .mem.memory_source import discard_stuck

        async with app.memory_guard.hold("discard_stuck"):
            jdump(discard_stuck(app, a.origin, apply=a.apply, diary=a.diary))
    elif a.op == "diary":
        rel = f"memory/{a.day or app.memory.today()}.md"
        out(app.ws.read(rel) or f"（{rel} 不存在）")


async def cmd_proactive(app: App, a) -> None:
    if a.op == "run":
        r = await stream_any(app, app.proactive.tick())  # 新管线的扫描入口：采触发、判断、入工作单、出口例行事
        jdump(r)
    elif a.op == "log":
        for r in app.db.all("SELECT * FROM proactive_log ORDER BY created_at DESC LIMIT ?", (a.limit,)):
            out(f"{ts(r['created_at'])} {r['outcome']:<14} {r['priority'] or '-':<8} {r['item_key'] or '':<28} {(r['reason'] or '')[:100]}")


async def cmd_heartbeat(app: App, a) -> None:
    from .initiative import proactive_ledger

    jdump(await stream_any(app, proactive_ledger.heartbeat(app, trigger="manual")))


async def cmd_options(app: App, a) -> None:
    text = app.presentations.select_option(a.presentation_id, index=a.index)
    p = app.presentations.get(a.presentation_id)
    sid = p["session_id"] or app.session_store.main_session_id()
    out(f"[选择] {text}")
    # 点的是同一张卡：来源 via=click（和 App 里点按钮一样），ref 记哪张卡哪一项；按钮文字当用户的话发出去
    await stream_turn(app, take_and_wait(app, sid, text, via=user_input.CLICK, ref={"card": a.presentation_id, "kind": "option", **({"index": a.index} if a.index is not None else {})}), sid)


async def cmd_subagents(app: App, a) -> None:
    for r in app.subagents.list(None):
        out(f"{r['agent_id']} depth={r['depth']} {r['status']:<9} {'已交回' if r['delivered'] else '未交回'} 父={r['parent_session_id']} {r['title'] or ''}")
        if r["result"] or r["error"]:
            out(f"    {(r['result'] or r['error'])[:a.width]}")


async def cmd_workflows(app: App, a) -> None:
    if a.run:
        for st in app.db.all("SELECT * FROM workflow_steps WHERE run_id=? ORDER BY id", (a.run,)):
            out(f"{st['step']:<24} {st['kind']:<10} {st['status']:<9} {st['model'] or '':<18} {(st['error'] or st['output'] or '')[:a.width]}")
        return
    sql, args = "SELECT * FROM workflow_runs", []
    if a.workflow:
        sql += " WHERE workflow=?"
        args.append(a.workflow)
    for r in app.db.all(sql + " ORDER BY started_at DESC LIMIT ?", (*args, a.limit)):
        dur = f"{(r['finished_at'] - r['started_at']):.0f}s" if r["finished_at"] else "-"
        out(f"{r['run_id']} {r['workflow']:<13} {r['trigger'] or '':<9} {r['status']:<9} {r['outcome'] or '':<16} {dur:>5} {(r['summary'] or '')[:a.width]}")


async def cmd_artifacts(app: App, a) -> None:
    if a.op == "list":
        for r in app.artifacts.list():
            out(f"{r['artifact_id']}  {r['kind']:<8} {ts(r['created_at'])}  {r['title']}  ({r['path']})")
    elif a.op == "show":
        r = app.artifacts.show(a.artifact_id)
        out(f"# {r['title']} ({r['path']})\n")
        out(r["content"])


class _LogQueueHandler(QueueHandler):
    # 进程内传递。标准库默认的 prepare 会在调用线程提前格式化异常和参数。
    def prepare(self, record):
        return copy.copy(record)

    def handleError(self, record):
        # logging 的默认错误处理会把尚未脱敏的消息写到 stderr。
        if sys.stderr is not None:
            sys.stderr.write("[日志入队失败，原文已省略]\n")


class _LogListener(QueueListener):
    def __init__(self, app, channel, *handlers):
        super().__init__(channel, *handlers, respect_handler_level=True)
        self.redact = safety.LogRedactFilter(app.redactor)
        self.worker_id = None

    def handle(self, record):
        self.worker_id = threading.get_ident()
        try:
            self.redact.filter(record)  # 异常栈也只遮盖一次，然后再分发给所有输出
        except Exception as exc:  # noqa: BLE001  自定义脱敏器失败时不输出原文，监听线程继续处理下一条
            record.msg = f"[日志遮盖出错（{type(exc).__name__}），原文已省略]"
            record.args = record.exc_info = record.exc_text = record.stack_info = None
        super().handle(record)


@contextmanager
def _resident_logging(app: App, *, file: bool):
    """serve 和 daemon 共用一个日志线程，包含启动、业务和关停期间的日志。"""
    from .datalife.data_controls import RING

    root, pam = logging.getLogger(), logging.getLogger("pam")
    original, level = root.handlers[:], root.level
    fmt = "%(asctime)s %(name)s %(levelname)s %(message)s"
    logging.basicConfig(level=logging.INFO, format=fmt)
    root.setLevel(min(root.level, logging.INFO))
    oscompat.utf8_logging()
    if file:
        _quiet_captured_stderr()
    outputs = root.handlers[:]
    if not any(type(h) is logging.StreamHandler for h in outputs):
        stream = logging.StreamHandler()
        stream.setFormatter(logging.Formatter(fmt))
        if file and os.environ.get("PAM_CORE_LOG"):
            stream.setLevel(logging.WARNING)
        outputs.append(stream)
    if file:
        d = app.cfg.data_dir / "logs"
        d.mkdir(parents=True, exist_ok=True)
        log_file = RotatingFileHandler(d / "core.log", maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        log_file.setFormatter(logging.Formatter(fmt))
        outputs.append(log_file)
    attached = RING in pam.handlers
    pam.removeHandler(RING)
    only_pam = logging.Filter("pam")
    RING.addFilter(only_pam)
    channel = queue.SimpleQueue()
    listener = _LogListener(app, channel, *outputs, RING)
    sender = _LogQueueHandler(channel)
    # 读取密钥配置时产生的日志不能重新触发配置读取。
    sender.addFilter(lambda record: record.thread != listener.worker_id)
    listener.start()
    root.handlers = [sender]
    try:
        yield
    finally:
        listener.stop()  # 先排空，后关闭文件并恢复原处理器
        root.handlers = original
        root.setLevel(level)
        RING.removeFilter(only_pam)
        if attached:
            pam.addHandler(RING)
        for handler in outputs:
            if handler not in original:
                handler.close()


async def cmd_daemon(app: App, a) -> None:
    from .tasking.tasks import Scheduler

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    def on_stop() -> None:
        from .runtime import shutdown

        shutdown.begin()
        stop.set()

    oscompat.on_stop_signal(loop, on_stop)
    out(f"pam daemon 启动：tick={app.cfg.tick_s}s，数据目录 {app.cfg.data_dir}")
    await Scheduler(app, app.db, app.cfg).run_forever(stop)
    out("pam daemon 退出")


def _quiet_captured_stderr() -> None:
    """壳把 stderr 接进 pam-core.log（PAM_CORE_LOG 有值，Windows）时，控制台那路只留 WARNING 及以上：完整日志已经在会轮转的 logs/core.log 里，
    不再往壳占着、Core 自己截不断的 pam-core.log 里重复写一份；崩溃堆栈不走 logging，照旧进 pam-core.log。"""
    if not os.environ.get("PAM_CORE_LOG"):
        return
    for h in logging.getLogger().handlers:
        if type(h) is logging.StreamHandler:
            h.setLevel(logging.WARNING)


async def cmd_serve(app: App, a) -> None:
    from .conf.config import core_version
    from .entry.gateway import resolve_web_dir, serve

    # 启动瞬间把当前进程的 BUILD_INFO.json 锁进 lru_cache，避免后续原地替换 $REPO_DIR 时
    # 此前从未调用过 core_version() 的旧进程首次读盘漂移成盘上新版本。
    core_version()

    explicit_hosts = list(a.host or [])
    hosts = explicit_hosts or list(app.cfg.gw_hosts)
    port = a.port or app.cfg.gw_port
    # 只有命令行显式 --host 才覆盖配置里的监听地址：配置里用户自己加的局域网 / tailnet 地址不该被壳传来的默认值抹掉
    # （Host / Origin 校验与名册都读 cfg.gw_hosts）。[gateway] lan_auto 打开时，即便这里只有 127.0.0.1，
    # gateway 也会自己挂上动态局域网监听（entry/lan_listener.py），名册随之多一条 kind:"lan" 的私网入口。
    if explicit_hosts:
        app.cfg.gw_hosts = explicit_hosts
    app.cfg.gw_port = port  # 名册（auth.roster）按实际监听地址给
    web_dir = resolve_web_dir(app, a.web_dir)
    if app.cfg.auto_login:
        out("本机免登录（[auth] auto_login = true）：这台电脑上发起的登录直接放行；别的设备用一次性加入链接加入（pam pair 生成，默认 1 天有效、只能用一次）")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    lock = getattr(a, "core_lock", None)

    def ready() -> None:  # 端口开好：生成本机回环口令，命令行从 core.json 读到它就经回环请这边执行（cli_local.py）
        if lock:
            app.local_token = lock.serve_ready(port)

    def on_stop() -> None:  # 收到停止信号：照常走关停，同时开始计时——shutdown.LIMIT_S 到了还没退就结束浏览器进程并强制退出
        from .runtime import shutdown

        shutdown.arm()
        shutdown.begin()
        stop.set()
        if lock:
            lock.update(stopping=True)  # 紧接着起的新 Core 看到这个会等这边退完再拿锁

    oscompat.on_stop_signal(loop, on_stop)
    # 部署 / 升级脚本：USR1 = 准备重启（排空，health 报 drained 后再重启），USR2 = 撤销（pam.drain）；Windows 没有这两个信号
    oscompat.on_posix_signal(loop, "SIGUSR1", lambda: app.job_manager.drain(None, "upgrade"))
    oscompat.on_posix_signal(loop, "SIGUSR2", lambda: app.drain.cancel("部署脚本撤销"))
    out(f"pam serve：{', '.join(f'http://{h}:{port}' for h in hosts)}  WS /v1/ws  web={web_dir}{'' if web_dir.is_dir() else '（不存在，返回占位页）'}"
        f"{'  局域网自动监听（RFC1918 私网地址，每 %ds 复查）' % 15 if app.cfg.lan_auto else ''}"
        f"  调度器 tick={app.cfg.tick_s}s  数据目录 {app.cfg.data_dir}")
    _step("serving")  # 马上开始监听（壳回显「服务已就绪」）
    await serve(app, hosts, port, web_dir, stop, scheduler=not a.no_scheduler, ready=ready, restart=on_stop)
    out("pam serve 退出")


def _start_failed(e: "lifecycle.StartFailed") -> int:
    print(json.dumps({"start_failed": e.info}, ensure_ascii=False), file=sys.stderr)
    return 1


def read_secret(a) -> str | None:
    """owner set-claim 要的密钥：在终端这一侧读（经回环交给 Core 时由命令行先读好带过去）。"""
    import getpass

    if a.cmd != "owner" or a.op != "set-claim":
        return None
    if a.stdin or not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    return getpass.getpass("claim 密钥（至少 16 字符）：")


async def cmd_owner(app: App, a) -> None:
    from . import cli_local

    secret = getattr(a, "secret", None)
    if secret is None and not cli_local.in_core():
        secret = read_secret(a)
    if secret is None and a.op == "set-claim":
        raise ValueError("没有读到 claim 密钥")
    if a.op == "set-claim":
        claim = secret
        ttl = getattr(a, "ttl", 86400)
        app.auth.set_claim(claim, ttl_s=ttl)
        out(f"已设置 owner claim（24 小时内有效，只能用一次）")
    elif a.op == "status":
        claim_status = "有效" if app.auth.claim_pending() else "无"
        out(f"owner_id={app.auth.owner_id()}；claim {claim_status}；登录过的设备 {len(app.auth.devices())} 台")


PAIR_TTL_S = 86400  # 终端里的加入码 1 天有效：装完人可能不在跟前，与 identity.auth.PAIRING_TTL_S 同一个有效期
PAIR_TTL_MIN_S = 60  # 与 Auth.create_pairing 的领域层守卫同一区间；上界不许本地再写字面量，只从 identity.auth 取


QR_QUIET = 4  # 留白模块数（QR 规范最低值）


def qr_text(data: str) -> str:
    """终端里能扫的二维码：半高字符 ▀，**每格明确写前景 / 背景色**（黑码白底、4 模块白边），不依赖终端主题。
    原来用 segno 的无色 terminal 输出：亮处靠终端前景色、暗处靠终端背景色，浅色终端（macOS 自带 Terminal 默认）里整张码是反色的、白边只有 2 模块，扫描库认不了；
    没装 segno 返回空串，调用方只打印链接。"""
    try:
        import segno
    except ImportError:
        return ""
    try:
        m = segno.make(data, error="m", boost_error=False).matrix
    except segno.DataOverflowError:  # 内容太长，QR v40 也编不下（算力码很长时会出现）：当成没有二维码，链接照旧打印
        return ""
    except ValueError:  # segno 对空串 / 超规格输入的其它拒绝，同理
        return ""
    n = len(m)
    size = n + 2 * QR_QUIET

    def dark(r: int, c: int) -> bool:
        r, c = r - QR_QUIET, c - QR_QUIET
        return 0 <= r < n and 0 <= c < n and bool(m[r][c])

    lines = []
    for r in range(0, size, 2):
        out, last = [], None
        for c in range(size):
            sgr = f"{30 if dark(r, c) else 97};{40 if dark(r + 1, c) else 107}"  # 上半格用前景色（▀），下半格用背景色；黑 30/40，亮白 97/107
            if sgr != last:
                out.append(f"\x1b[{sgr}m")
                last = sgr
            out.append("\u2580")
        lines.append("".join(out) + "\x1b[0m")
    return "\n".join(lines) + "\n"


def ttl_text(ttl: int) -> tuple[str, str]:
    """有效期的中文 / 英文说法：整天按天、整小时按小时，其余按分钟（1 天显示「1 天」，不显示「1440 分钟」）。"""
    if ttl > 0 and ttl % 86400 == 0:
        n = ttl // 86400
        return f"{n} 天", f"{n} day" if n == 1 else f"{n} days"
    if ttl > 0 and ttl % 3600 == 0:
        n = ttl // 3600
        return f"{n} 小时", f"{n} hour" if n == 1 else f"{n} hours"
    return f"{ttl // 60} 分钟", f"{ttl // 60} minutes"


async def cmd_pair(app: App, a) -> None:
    """给新设备的一次性加入码：打印二维码和加入链接（scheme 随变体：familiar / familiar-gov）。手机扫码，或把链接粘进任何一端的入口框（做法照 tailscale up --qr）。"""
    from .identity.auth import PAIRING_TTL_MAX_S

    from .identity.auth import share_code_of

    ttl = min(max(int(a.ttl), PAIR_TTL_MIN_S), PAIRING_TTL_MAX_S)  # 上界只有 PAIRING_TTL_MAX_S 一个真源（create_pairing 里还有一道守卫）
    # 可选：把算力链接码一起编进载荷的 s（契约 CONTRACT-1plusn §3.1、proto/CONTRACT.md「Join 载荷可选 s」）。
    # 装在远程主机上时由 install_core.sh 拼成 --share-code 带下来：新设备扫一次码就同时拿到「连哪台 1」和「用哪份算力」，
    # 不必再手贴第二条链接（全链路手动输入 ≤ 1 次）。不设 = 链接与今天逐字节相同。
    # **只认 argv**（main() 里已经把 PAM_SHARE_CODE 落成参数）：这条命令可能被转交给常驻 Core 执行，而转交只传 argv；
    # 反过来，常驻 Core 的进程环境里可能还留着安装时的 PAM_SHARE_CODE，读环境就会把上次的码串进这次的新链接。
    # 校验放在签发之前：坏码 / 超长码不许先把令牌签好（那会作废上一条、还白占一个待用名额）。
    try:
        share_code = share_code_of(getattr(a, "share_code", ""))
    except ValueError as e:
        raise SystemExit(f"错误：{e}")
    token = app.auth.create_pairing("cli", ttl_s=ttl)["token"]
    link = app.auth.pairing_link_for_device(token, share_code=share_code)
    # 链接是给别的机器用的：名册里一条别的设备能连上的入口都没有（只听回环、没公网、中继没连上）时，
    # 链接里的名册是空的——照实说出来（别让人扫一张必连不上的码），但链接照旧打印：中继刚连上时可以再生成一次
    reachable = bool(app.auth.pairing_roster())
    if a.link_only:  # --link-only = 只输出链接一行（脚本用）：有没有入口都这样，脚本自己从名册 r 里判
        out(link)
        return
    en = app.cfg.language == "en"
    qr = ""
    if not a.no_qr:
        try:
            qr = qr_text(link)
        except ValueError:  # segno 的 DataOverflowError 是 ValueError 的子类：codex 复审那条「令牌已签、链接却拿不到」
            qr = ""  # qr_text 内部已经兜了一层，这里再兜一层：二维码画不出来绝不能连累这条已经有效的加入链接
    if qr:
        out(qr)
    elif not a.no_qr:  # 太长编不下（或没装 segno）：别让人以为漏了一段，明确让他手抄链接
        out("This link is too long for a QR code; copy the line below by hand." if en else
            "这条链接太长，画不成二维码；请手动复制下面这行链接。")
    if not reachable:
        out("Familiar has no entry another device can reach yet: put the phone on the same Wi-Fi (LAN direct) "
            "or turn on \"reachable from anywhere\" in Devices, then generate a new link." if en else
            "这台 Familiar 现在没有别的设备能连上的入口：手机先连同一张 Wi-Fi（局域网直连），"
            "或在设备页打开「在外面也能连回电脑」，再生成一条新的。")
    out(("Scan with the Familiar app, or paste this link into Familiar on any device:" if en else "用 Familiar 手机 App 扫上面的二维码，或把这行链接粘进 Familiar 任意一端的入口框：")
        if qr else ("Paste this link into Familiar on any device:" if en else "把这行链接粘进 Familiar 任意一端的入口框："))
    out(link)
    zh_ttl, en_ttl = ttl_text(ttl)
    out(f"Valid for {en_ttl}, single use." if en else f"{zh_ttl}内有效，只能用一次。")


async def cmd_shares(app: App, a) -> None:
    """pam shares revoke-all：撤销自己建的所有进行中的算力分享（npx @yoliyoli/familiar uninstall 在删设备密钥之前经本机回环调它；密钥还在，撤销才签得了名）。"""
    from .datalife.uninstall import revoke_shares

    n, failed = await revoke_shares(app)
    out(f"revoked {n}" + (f" failed {failed}" if failed else ""))
    if failed:
        raise SystemExit(1)


async def cmd_events(app: App, a) -> None:
    after = a.after if a.after is not None else (app.bus.last_seq() - a.tail if a.tail else None)
    types = set(a.type or [])
    if not a.follow:
        for ev in app.bus.since(after or 0, limit=a.tail or 100):
            if not types or ev["event"] in types:
                print(json.dumps(ev, ensure_ascii=False), flush=True)
        return
    async for ev in app.bus.follow(after):
        if not types or ev["event"] in types:
            print(json.dumps(ev, ensure_ascii=False), flush=True)


async def cmd_doctor(app: App, a) -> None:
    cfg = app.cfg
    import httpx

    out(f"数据目录 {cfg.data_dir}")
    from .conf.config_check import warnings as config_warnings

    for w in config_warnings(cfg):
        out(f"配置警告 {w}")
    for pv in cfg.providers:
        tok = pv.read_token()
        auth = "无鉴权" if not pv.token_file else f"token 文件{'存在' if tok else '缺失'}"  # 不打印值
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False) as c:
                r = await c.get(pv.base_url + "/models", headers={"Authorization": f"Bearer {tok}"} if tok else {})
            st = f"/models HTTP {r.status_code}"
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as e:  # 只把预期的连接 / 地址 / JSON 错误记成「连不上」
            st = f"连不上（{type(e).__name__}）"
        out(f"provider {pv.name} {pv.base_url} models={pv.models} {auth} {st}")
    models = []
    from .conf.config import ROLES

    out("模型分工：" + "，".join(f"{r}={cfg.model_for(r)}" for r in ROLES) + f"；effort={cfg.effort}")
    for m in [cfg.model_for(r) for r in ROLES] + [x for v in cfg.role_fallback.values() for x in v] + cfg.fallback:
        if m not in models:
            models.append(m)
    ok_any = False
    for m in models:
        ok, ans, dt = await app.llm.probe(m)
        ok_any |= ok
        out(f"probe {m}: {'OK' if ok else 'FAIL'} {dt:.1f}s 回答={ans!r}")
    # 搜索后端逐个列状态（WP5）：HTTP 就绪 / 脚本就绪 / 未配置跳过，外加它是否在 [search] backends 里生效。
    # 判断与 web_search 实例化共用 backend.provider_status，免得「配了什么」和「实际走哪条路」两处口径不一致；不打印任何 key
    from .tools.web import backend as web
    from .tools.web.search_providers import list_providers

    out(f"search backends={cfg.search_backends}")
    for name in list_providers():
        detail, state = web.provider_status(cfg, name)
        if state == "error":  # 实例化就炸了（配置写错）：单独标出来，别和「没配所以跳过」混在一起
            detail = f"配置有问题：{detail}"
        out(f"search 后端 {name}（{'在用' if name in cfg.search_backends else '未启用'}）: {detail}")
    if cfg.search_script is not None:
        out(f"search 脚本 {cfg.search_script}: {'存在' if cfg.search_script.exists() else '缺失'}")
    out(f"工作区 git: {'yes' if cfg.workspace.with_name(cfg.workspace.name + '.git').is_dir() else 'no'}；events 末尾 seq={app.bus.last_seq()}")
    hb = app.db.kv_get("daemon.heartbeat_at")
    out(f"daemon 心跳：{ts(float(hb)) if hb else '未运行'}")
    if not ok_any:
        raise SystemExit(2)


# ---------------- argparse ----------------
# 运维与调试命令统一放到 `pam dev <命令>` 下（B24 E-19）；旧的顶层命令名保留一版当别名，用到时在 stderr 打印弃用提示，下一版移除。
DEV_CMDS = ("doctor", "events", "outbox", "heartbeat", "proactive", "design", "soul", "subagents")
_GLOBAL_WITH_VALUE = ("--data-dir",)
_GLOBAL_FLAGS = ("-v", "--verbose")


def _cmd_index(argv: list[str]) -> int | None:
    """argv 里第一个顶层命令的位置（跳过 --data-dir X / -v 这些全局选项）；没有返回 None。"""
    i = 0
    while i < len(argv):
        t = argv[i]
        if t in _GLOBAL_WITH_VALUE:
            i += 2
        elif t.startswith("--data-dir=") or t in _GLOBAL_FLAGS:
            i += 1
        else:
            return None if t.startswith("-") else i
    return None


def normalize_argv(argv: list[str], warn: bool = False) -> list[str]:
    """`pam dev doctor` → `doctor`（内部命令名不变）；旧写法 `pam doctor` 照常能用，warn 时在 stderr 提示改用 `pam dev doctor`。"""
    i = _cmd_index(argv)
    if i is None:
        return argv
    if argv[i] == "dev":
        rest = argv[i + 1:]
        if not rest or rest[0] in ("-h", "--help"):
            print("用法：pam dev <命令> [参数]\n运维与调试命令：" + "、".join(DEV_CMDS) + "\n例：pam dev doctor；各命令的参数见 pam dev <命令> -h")
            raise SystemExit(0)
        if rest[0] not in DEV_CMDS:
            print(f"pam dev：没有这个命令 {rest[0]!r}（可用：{'、'.join(DEV_CMDS)}）", file=sys.stderr)
            raise SystemExit(2)
        return argv[:i] + rest
    if warn and argv[i] in DEV_CMDS:
        print(f"提示：`pam {argv[i]}` 已改到 `pam dev {argv[i]}`，旧写法下一版移除。", file=sys.stderr)
    return argv


class _PamParser(argparse.ArgumentParser):
    warn_old_names = False

    def parse_args(self, args=None, namespace=None):
        args = list(sys.argv[1:] if args is None else args)
        return super().parse_args(normalize_argv(args, self.warn_old_names), namespace)


def build_parser(warn: bool = False) -> argparse.ArgumentParser:
    p = _PamParser(prog="pam", description="personal-ai-muse Agent Core CLI")
    p.warn_old_names = warn
    p.add_argument("--data-dir", help="数据目录（默认 $PAM_HOME 或 ~/.pam）")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="<command>")

    sub.add_parser("init")
    c = sub.add_parser("chat")
    c.add_argument("text", nargs="+")
    c.add_argument("--side", action="store_true", help="开一个新旁聊")
    c.add_argument("--session")
    s = sub.add_parser("sessions")
    s.add_argument("--all", action="store_true")
    s.add_argument("--show", metavar="SESSION_ID")
    s.add_argument("--last", type=int, default=20)
    s.add_argument("--width", type=int, default=300)
    s.add_argument("--hidden", action="store_true", help="也显示后台隐藏消息（摘要、handoff、投递草稿）")
    sm = s.add_mutually_exclusive_group()
    for k, _ in SESSION_OPS:
        sm.add_argument(f"--{k}", metavar="SESSION_ID")
    sm.add_argument("--rename", nargs=2, metavar=("SESSION_ID", "TITLE"))
    s.add_argument("--purge-test", action="store_true", help="列出带测试 / 探针标记（context.origin_kind）的会话；加 --apply 才删，没有标记的会话不碰")
    s.add_argument("--apply", action="store_true", help="和 --purge-test 一起用：真的删除")

    t = sub.add_parser("tasks")
    tsub = t.add_subparsers(dest="op", required=True)
    x = tsub.add_parser("list")
    x.add_argument("--all", action="store_true", help="含心跳任务")
    x.add_argument("--json", action="store_true")
    for op in ("run", "delete"):
        tsub.add_parser(op).add_argument("job_id")
    x = tsub.add_parser("runs")
    x.add_argument("job_id", nargs="?")
    x.add_argument("--limit", type=int, default=20)
    x.add_argument("--json", action="store_true")

    f = sub.add_parser("feed")
    fsub = f.add_subparsers(dest="op", required=True)
    x = fsub.add_parser("prompt")
    x.add_argument("action", choices=["set", "get", "delete"])
    x.add_argument("text", nargs="*")
    x.add_argument("--name", default="default")
    x = fsub.add_parser("generate")
    x.add_argument("--kind", default="adhoc", choices=["update", "adhoc", "fill", "morning", "midday", "evening"])
    x.add_argument("--name")
    x = fsub.add_parser("show")
    x.add_argument("--name")
    x.add_argument("--json", action="store_true")
    x.add_argument("--width", type=int, default=400)
    x = fsub.add_parser("react")
    x.add_argument("unit_id")
    x.add_argument("reaction", help="任意一个表情；也接受 like / love / dislike")
    x = fsub.add_parser("seen")
    x.add_argument("unit_id")
    x.add_argument("--dwell-ms", type=int, default=0)
    fsub.add_parser("delete").add_argument("unit_id")
    x = fsub.add_parser("discuss")
    x.add_argument("unit_id")
    x.add_argument("text", nargs="*")

    i = sub.add_parser("ideas")
    isub = i.add_subparsers(dest="op", required=True)
    isub.add_parser("generate").add_argument("--max", type=int, default=3)
    x = isub.add_parser("list")
    x.add_argument("--all", action="store_true")
    x.add_argument("--json", action="store_true")
    x.add_argument("--width", type=int, default=200)
    for op in ("do", "dismiss", "like", "dislike"):
        isub.add_parser(op).add_argument("idea_id")

    g = sub.add_parser("goals")
    gsub = g.add_subparsers(dest="op", required=True)
    gsub.add_parser("list").add_argument("--all", action="store_true")
    x = gsub.add_parser("show")
    x.add_argument("goal_id", nargs="?", help="省略则显示追踪区：全部定时任务与运行记录")
    x.add_argument("--runs", type=int, default=5)
    x.add_argument("--json", action="store_true")
    x = gsub.add_parser("create")
    x.add_argument("title")
    x.add_argument("--summary", default="")
    x.add_argument("--description", default="")
    x.add_argument("--source", default="user_goal", choices=["user_goal", "assistant_tracking"])
    x.add_argument("--rules", help="acceptance_rules JSON")
    x = gsub.add_parser("suggestion")
    x.add_argument("suggestion_id")
    x.add_argument("decision", choices=["accept", "dismiss"])

    ap = sub.add_parser("approvals")
    apsub = ap.add_subparsers(dest="op")
    x = apsub.add_parser("list")
    x.add_argument("--all", action="store_true")
    x.add_argument("--json", action="store_true")
    ap.set_defaults(op="list", all=False, json=False)
    x = sub.add_parser("approve")
    x.add_argument("approval_id")
    x.add_argument("decision", choices=["allow_once", "allow_session", "allow_always", "deny", "deny_session", "deny_always"])
    x.add_argument("--scope", choices=["tool", "recipient", "domain", "destination", "entity", "connector_all_actions"])
    x.add_argument("--lifetime", choices=["durable", "session"])
    x.add_argument("--body", help="改写要发出的消息正文（editable-message）")
    x.add_argument("--confirm-always", action="store_true", help="allow_always / deny_always 必须带这个，确认是本人操作")
    sub.add_parser("outbox")

    m = sub.add_parser("memory")
    msub = m.add_subparsers(dest="op", required=True)
    x = msub.add_parser("search")
    x.add_argument("text", nargs="+")
    x.add_argument("-k", type=int, default=8)
    msub.add_parser("append").add_argument("text", nargs="+")
    msub.add_parser("consolidate")
    x = msub.add_parser("discard-stuck", help="「待整理」里某一类来源的条目整批丢弃（先留底；不留「不再记」的标记，不动别的条目）")
    x.add_argument("--origin", required=True, help="来源大类，如 agent_runtime")
    x.add_argument("--apply", action="store_true", help="不带就只数不改")
    x.add_argument("--diary", action="store_true", help="当初为这些条目写进日记的那一行也留底并删掉（默认不动日记）")
    msub.add_parser("diary").add_argument("day", nargs="?")

    pr = sub.add_parser("proactive")
    prsub = pr.add_subparsers(dest="op", required=True)
    prsub.add_parser("run")
    prsub.add_parser("log").add_argument("--limit", type=int, default=20)
    sub.add_parser("heartbeat")
    op = sub.add_parser("options")
    opsub = op.add_subparsers(dest="op", required=True)
    x = opsub.add_parser("pick")
    x.add_argument("presentation_id")
    x.add_argument("index", type=int)
    sub.add_parser("subagents").add_argument("--width", type=int, default=200)
    w = sub.add_parser("workflows")
    w.add_argument("--workflow")
    w.add_argument("--run")
    w.add_argument("--limit", type=int, default=20)
    w.add_argument("--width", type=int, default=120)

    ar = sub.add_parser("artifacts")
    arsub = ar.add_subparsers(dest="op")
    arsub.add_parser("list")
    arsub.add_parser("show").add_argument("artifact_id")
    ar.set_defaults(op="list")

    sub.add_parser("daemon")
    hid = sub.add_parser("host-id", help="打印这台 Core 的 host_id；中继注册用")
    hid.add_argument("--json", action="store_true", help="输出 {host_id, pubkey}（base64url 公钥），注册到支持校验的中继时用")
    rt = sub.add_parser("retire", help="这台电脑上的 Core 退休（设备已加入别处的 Familiar 之后）：数据移进存档不删，之后 pam serve 不再从这个数据目录起；--undo 取消")
    rt.add_argument("--to", default="", help="已加入的那台 Familiar 的 host_id（只记在标记里）")
    rt.add_argument("--undo", action="store_true", help="把存档移回来、去掉退休标记")
    sv = sub.add_parser("serve", help="网关：HTTP + WebSocket（proto/CONTRACT.md），进程内同时跑调度器")
    sv.add_argument("--host", action="append", help="可重复：127.0.0.1、tailnet 和局域网地址；不接受 0.0.0.0")
    sv.add_argument("--port", type=int)
    sv.add_argument("--web-dir", help="web 前端静态目录（默认 config [gateway] web_dir，相对仓库根）")
    sv.add_argument("--no-scheduler", action="store_true", help="不在进程内跑调度器（另有 pam daemon 时用）")
    ow = sub.add_parser("owner")
    owsub = ow.add_subparsers(dest="op", required=True)
    sc = owsub.add_parser("set-claim")
    sc.add_argument("--stdin", action="store_true", help="从标准输入读一行 claim 密钥")
    sc.add_argument("--ttl", type=int, default=86400, help="有效期（秒，默认 86400 = 24 小时）")
    owsub.add_parser("status")
    from .identity.auth import PAIRING_TTL_MAX_S, PAIRING_TTL_S

    pr = sub.add_parser("pair", help="给新设备的一次性加入码：打印二维码和加入链接（scheme 随变体：familiar / familiar-gov）（手机扫码，或把链接粘进入口框）")
    pr.add_argument("--ttl", type=int, default=PAIRING_TTL_S, help=f"有效期（秒，{PAIR_TTL_MIN_S}–{PAIRING_TTL_MAX_S}，默认 {PAIRING_TTL_S}）")
    pr.add_argument("--no-qr", action="store_true", help="不打印二维码，只打印链接和说明")
    pr.add_argument("--link-only", action="store_true", help="只输出链接一行（脚本用）")
    pr.add_argument("--share-code", default="", help="可选：把朋友的算力链接码一起编进加入链接（新设备扫一次就同时接上算力；也可用环境变量 PAM_SHARE_CODE）")
    sh = sub.add_parser("shares", help="共享算力：撤销自己建的全部分享链接（卸载 / 清理时用）")
    sh.add_argument("op", choices=["revoke-all"])
    e = sub.add_parser("events")
    e.add_argument("--follow", "-f", action="store_true")
    e.add_argument("--after", type=int)
    e.add_argument("--tail", type=int, default=0)
    e.add_argument("--type", action="append")
    sub.add_parser("doctor")
    from . import cli_setup

    cli_setup.add_parser(sub)  # pam setup status|discover|autosetup|adopt：调正在运行的 Core
    from .cli_muse import add_parsers  # 第二轮：relationships / dream / studying / skills / connectors

    add_parsers(sub)
    design.add_cli(sub)  # pam design list|show|where（只读）
    from .chat.soul import add_cli as soul_cli

    soul_cli(sub)  # pam soul stats（只读：情绪标签命中率）
    sub._choices_actions[:] = [x for x in sub._choices_actions if x.dest not in DEV_CMDS]  # 运维与调试命令不在默认帮助里列出
    sub.add_parser("dev", help="运维与调试命令：" + " / ".join(DEV_CMDS) + "（pam dev <命令>）")  # 只为帮助里有这一行；实际由 normalize_argv 去掉 dev 再解析
    return p


HANDLERS = {"init": cmd_init, "chat": cmd_chat, "sessions": cmd_sessions, "tasks": cmd_tasks, "feed": cmd_feed, "ideas": cmd_ideas,
            "goals": cmd_goals, "approvals": cmd_approvals, "approve": cmd_approve, "outbox": cmd_outbox, "memory": cmd_memory,
            "artifacts": cmd_artifacts, "daemon": cmd_daemon, "events": cmd_events, "doctor": cmd_doctor, "proactive": cmd_proactive,
            "heartbeat": cmd_heartbeat, "serve": cmd_serve, "owner": cmd_owner, "pair": cmd_pair, "shares": cmd_shares, "options": cmd_options, "subagents": cmd_subagents, "workflows": cmd_workflows}
from .cli_muse import handlers as _muse_handlers  # noqa: E402

HANDLERS.update(_muse_handlers(stream_any))
HANDLERS["design"] = design.cmd_design
from .chat.soul import cmd_soul as _cmd_soul  # noqa: E402

HANDLERS["soul"] = _cmd_soul


# ---------------- 启动期的两件安全收口（块 5 / C5-06 / 锁定决策 2A） ----------------
# 迁移实现住在 pam.conf.config（块 5 收口：desktop 直接构造 App 的路径也走同一份常量与同一份写法），这里只保留原来的入口名字：
# 老代码 / 测试 / 运维脚本 import 的是 pam.cli.migrate_exec_ask_all，签名和返回值都不变。
from .conf.config import (  # noqa: E402
    EXEC_ASK_ALL_DEFAULT, EXEC_ASK_ALL_KEY, PERMISSIONS_SECTION, migrate_exec_ask_all as _migrate_exec_ask_all)


def migrate_exec_ask_all(config_path) -> dict:
    """旧配置的显式迁移（块 5 / 锁定决策 2A）：没有 [permissions] 段、或有段缺 exec_ask_all 都写 true；显式 false 保留；幂等、原子替换。
    实现在 pam.conf.config.migrate_exec_ask_all（docs 见那里），这里只转发，别再往这份文件里加第二套写法。"""
    return _migrate_exec_ask_all(config_path)


def _permissions_migration(data_dir) -> dict:
    """启动时跑一次迁移：失败只记日志（App 打开后仍按兜底值 True 走）。"""
    from .conf.config import permissions_migration

    return permissions_migration(data_dir)


def _with_share_code(a, argv: list[str]) -> "tuple[object, list[str]]":
    """调用者环境里的 PAM_SHARE_CODE 落成显式 `--share-code`（在**转交常驻 Core 之前**做，转交只认 argv）。

    为什么必须在入口做（2026-12-15 codex 复审 P1）：
      ① Core 已经在跑时这条命令会被转交给它执行（cli_local.run），那里只传 argv + owner secret，**不传调用者的环境**；
         `PAM_SHARE_CODE=… pam pair` 在那种机器上就读不到这次的码，链接里没有 `s`。
      ② 反方向更糟：安装脚本无 systemd 启动的常驻 Core 会继承安装时的环境，如果读环境的是 cmd_pair 自己，
         之后任何一条不带码的 `pam pair` 都会把上次安装的算力码再编进新链接（串味）。
    所以：环境只在这一处读一次、只读一次，读到的值进 argv；`cmd_pair` 只看 `a.share_code`。
    显式给了 `--share-code`（哪怕给的是空串）就以参数为准，不再看环境。"""
    if getattr(a, "cmd", "") != "pair":
        return a, argv
    given = getattr(a, "share_code", "")
    if given:
        return a, argv
    value = (os.environ.get("PAM_SHARE_CODE") or "").strip()
    if not value:
        return a, argv
    a.share_code = value
    return a, [*argv, "--share-code", value]


def install_crash_redaction() -> None:
    """启动即装脱敏 excepthook（C5-06）：未捕获异常（httpx 的连接错误把完整 URL / 头 / token 带进异常串）
    落 stderr 之前先遮，之后才进 core.log / pam-core.log。App 开好后由 _bind_crash_redactor(app) 换成用它的 Redactor。"""
    safety.install_excepthook()


def _bind_crash_redactor(app: App) -> None:
    safety.install_excepthook(lambda: app)


def main(argv: list[str] | None = None) -> int:
    from .conf.config import private_umask

    private_umask()
    oscompat.utf8_runtime()
    install_crash_redaction()  # 崩在最前面（连配置都没读到）也要脱敏：先装钩子，拿到 App 之后再换成它的 Redactor
    argv = list(sys.argv[1:] if argv is None else argv)  # 后面转交常驻 Core 时要原样带上（cli_local.run）
    a = build_parser(warn=True).parse_args(argv)
    a, argv = _with_share_code(a, argv)  # PAM_SHARE_CODE → 显式 --share-code（必须在转交之前，见函数说明）
    from . import edition

    edition.current_or_exit()  # 版本门控（WP-01）：FAMILIAR_EDITION 写错就在装配之前按 2 退出（--help / --version 已经在解析时就退了）
    from .conf import group_variant

    group_variant.current_or_exit()  # 构建变体（PAM_GROUP=0 的 nogroup 构建）：写错同样在装配之前按 2 退出，不静默降级成带 Group 的构建
    if a.verbose:
        logging.basicConfig(level=logging.INFO)
        oscompat.utf8_logging()
    if a.cmd == "host-id":  # 只读密钥，不打开整个 App（安装脚本在 Core 启动前调用）
        from .conf.config import resolve_data_dir
        from .identity.keys import Keys

        keys = Keys(resolve_data_dir(a.data_dir))
        if getattr(a, "json", False):
            import json as _json
            out(_json.dumps({"host_id": keys.host_id, "pubkey": keys.pub_b64}, ensure_ascii=False))
        else:
            out(keys.host_id)
        return 0
    if a.cmd == "retire":  # 只动数据目录里的文件（拿着数据目录锁），不打开 App
        from .datalife import retire
        from .conf.config import resolve_data_dir

        return retire.main(resolve_data_dir(a.data_dir), to=a.to, undo_it=a.undo)
    if a.cmd == "setup":  # 经回环调正在运行的 Core，不打开 App
        from . import cli_setup

        return cli_setup.main(a)
    # 一个数据目录一个 Core（core_lock.py）：serve / daemon 先拿锁再打开 App、跑启动恢复；拿不到就说清楚退出，不碰数据库。
    # 其余命令：Core（serve）在跑就经本机回环请它执行（cli_local.py）；没在跑就自己开 App，但不跑启动恢复。
    from . import cli_local
    from .conf.config import resolve_data_dir
    from .runtime.core_lock import CoreLock, Held, describe

    data_dir = resolve_data_dir(a.data_dir)
    if a.cmd in ("serve", "daemon"):  # 退休的数据目录（retire.py）：这台电脑的设备已经加入别处的 Familiar，不再起一个独立的 Core；不打开数据库、不占端口
        from .datalife import retire

        if (info := retire.read(data_dir)) is not None:
            print(retire.describe(info, data_dir), file=sys.stderr)
            return retire.EXIT_CODE
    try:
        if a.cmd in ("serve", "daemon"):
            lock = CoreLock.acquire(data_dir, role=a.cmd, cmd=a.cmd)
        else:
            lock = CoreLock.try_acquire(data_dir, role="cli", cmd=a.cmd)
    except Held as h:
        info = h.info
        if a.cmd not in ("serve", "daemon") and info.get("role") == "serve":
            info = cli_local.wait_ready(data_dir, info)
            if info.get("token") and info.get("port"):
                try:
                    secret = read_secret(a)
                except ValueError as e:
                    print(f"错误：{e}", file=sys.stderr)
                    return 1
                try:
                    return cli_local.run(info, argv, secret)
                except KeyboardInterrupt:
                    return 130
            print("错误：Core 正在启动，还没准备好，稍后再试", file=sys.stderr)
            return 1
        print(describe(info), file=sys.stderr)
        return 3
    a.core_lock = lock
    if a.cmd == "serve":
        oscompat.limit_core_malloc_arenas()
    if a.cmd in ("serve", "daemon"):  # 长驻的 Core：Windows 上把自己和之后起的全部子进程收进一个作业，Core 退出 / 崩溃时系统一并结束（失败只记日志，不挡启动）
        oscompat.core_job_init()
    from .conf.config_check import EXIT_CODE, ConfigError
    from .store.db import SchemaTooNew

    perms = _permissions_migration(data_dir)  # 旧配置显式迁移：缺 exec_ask_all 就写 true（锁定决策 2A），在 App.open 读配置之前
    try:
        _step("db-init")  # 打开库 / 跑迁移这一段从这里开始（壳回显「正在初始化数据库…」）
        app = App.open(a.data_dir, recover=a.cmd in ("serve", "daemon"))
        _step("db-ready")  # 库和迁移都好了：接下来是装配、起监听（壳回显「数据库就绪，正在启动服务…」）
    except ConfigError as e:  # 配置写错：一行原因，不打栈
        lock.release()
        print(str(e), file=sys.stderr)
        return EXIT_CODE
    except SchemaTooNew as e:
        lock.release()
        print(f"错误：{e}", file=sys.stderr)
        return 1
    except lifecycle.StartFailed as e:
        lock.release()
        return _start_failed(e)
    except BaseException:
        lock.release()
        raise
    _bind_crash_redactor(app)  # 之后所有未捕获异常都经它的 Redactor 遮（已知值 / 格式 / 已封存代号）
    if not perms.get("present"):  # 旧配置缺这一项（迁移没写成 / 本来没有这一项）：代码默认同样是「每条命令都问」
        app.cfg.exec_ask_all = EXEC_ASK_ALL_DEFAULT
    if a.cmd == "events":  # 只读事件表：不占着数据目录，Core 照常能起
        lock.release()

    async def run():
        try:
            await HANDLERS[a.cmd](app, a)
        finally:
            # 停机关口必须走 shutdown：它在 close 之前 drain 在途的采集入账任务（Group AR-07），
            # 直接 close 会让最后一轮的账本写一半就断电。没有 shutdown 的装配（老桩 / 测试）退回 close。
            closer = getattr(app, "shutdown", None) or app.close
            await closer()

    try:
        with _resident_logging(app, file=a.cmd == "serve") if a.cmd in ("serve", "daemon") else nullcontext():
            asyncio.run(run())
    except KeyboardInterrupt:
        return 130
    except lifecycle.StartFailed as e:
        return _start_failed(e)
    except (KeyError, ValueError) as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
