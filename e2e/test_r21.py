# R21 本期完成条件的端到端验收：两个端（macos A / android B）同时在线，逐条打真实 `pam serve` + 真实模型。
# 用法：e2e/run.sh（会起临时 Core 并设置环境变量）；单条：e2e/run.sh -k approval
# 需要：conftest.py 的 clients fixture；对外发送只进 outbox（Core 的 message.send 不真发），收件人 test@example.com
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import subprocess
import tomllib
from pathlib import Path

import pytest

from conftest import CORE, CREATED_JOBS, DATA_DIR, EXTERNAL, SESSIONS, RpcFail, run, turn

# 交给模型的话只从场景库取（e2e/mvp/scenarios.toml），不为了触发某个接口现编任务。
SCN = tomllib.loads((Path(__file__).parent / "mvp" / "scenarios.toml").read_text(encoding="utf-8"))
NONCE = os.urandom(3).hex()
T_CHAT, T_TOOL, T_LONG = 180, 300, 600

# 环境类用例的显式分类（E-08）：marker 给跑批按类排除（pytest -m "not browser"），
# 缺环境时 skip；conftest 把它们写进结果 json 的 excluded，不进 fail 分子 —— 不再把
# 「浏览器没起 / 审批 300s 没等到」记成 11 条产品缺陷里的几条。
# E2E_SKIP_BROWSER / E2E_SKIP_APPROVAL / E2E_SKIP_DEVICE = 1 由跑批方在环境不具备时设。
pytestmark = pytest.mark.model        # R21 全部 11 条都要真实模型；provider 由 e2e/run.sh 的起跑闸先验（E-02）
SKIP_BROWSER = os.environ.get("E2E_SKIP_BROWSER") == "1"
SKIP_APPROVAL = os.environ.get("E2E_SKIP_APPROVAL") == "1"
SKIP_DEVICE = os.environ.get("E2E_SKIP_DEVICE") == "1"


def bigrams(s: str) -> set[str]:
    words = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]{3,}", s)}
    han = re.sub(r"[^一-鿿]", "", s)
    return words | {han[i:i + 2] for i in range(len(han) - 1)}


# ---------- 1 对话 ----------
def test_1a_chat_both_ends_same_session(clients, step):
    a, b = clients
    bstart = b.mark()
    r = run(turn(a, f"用一句话介绍你自己（暗号 {NONCE}，不用复述暗号）。", T_CHAT))
    step(f"A turn_done status={r['done']['payload']['status']}")
    assert r["done"]["payload"]["status"] == "done", r["done"]["payload"]
    assert r["sid"] == "main"
    bdone = run(b.event("delta.turn_done", 30, bstart, session_id="main"))
    btext = b.text_of("main", bstart)
    step(f"B 收到 turn_done，文本 {len(btext)} 字")
    assert r["text"].strip() and btext == r["text"], "两端 delta 文本不一致"
    assert bdone["seq"] == r["done"]["seq"]
    ha = run(a.req("chat.history", {"session_id": "main", "limit": 5}))
    hb = run(b.req("chat.history", {"session_id": "main", "limit": 5}))
    assert ha == hb and ha["messages"][-1]["role"] == "assistant"


def test_1b_side_chat(clients, step):
    a, b = clients
    r = run(turn(b, "17 乘 3 等于多少？只回答数字。", T_CHAT, side=True))
    step(f"旁聊 {r['sid']} status={r['done']['payload']['status']} 回复={r['text'].strip()[:40]!r}")
    assert r["sid"] != "main" and r["done"]["payload"]["status"] == "done"
    assert "51" in r["text"]
    kinds = {s["session_id"]: s["kind"] for s in run(a.req("sessions.list"))["sessions"]}
    assert kinds.get(r["sid"]) == "side"


LONG = SCN["T7"]["say"]  # 开发小游戏：要写一整页代码，够长，用来测做到一半喊停（T8 调研在临时环境里没附件，会先回一句就结束）


async def first_activity(c, sid: str, start: int, timeout: float) -> str:
    """等这一轮开始干活：先出字或先调工具都算。返回先到的事件名。"""
    tasks = {asyncio.ensure_future(c.event(n, timeout, start, session_id=sid)): n for n in ("delta.text_append", "delta.tool_started")}
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for t in pending:
        t.cancel()
    first = next(iter(done))
    first.result()
    return tasks[first]


def test_1c_chat_cancel(clients, step):
    a, b = clients
    start = a.mark()
    r = run(a.req("chat.stream", {"text": LONG, "side": True, "origin_kind": "test"}))
    sid = r["session_id"]
    SESSIONS.add(sid)
    what = run(first_activity(a, sid, start, T_CHAT))
    step(f"开始干活（{what}），B 发 chat.cancel")
    run(b.req("chat.cancel", {"session_id": sid}))
    done = run(a.event("delta.turn_done", 30, start, session_id=sid))
    step(f"turn_done status={done['payload']['status']}，已收 {len(a.text_of(sid, start))} 字")
    assert done["payload"]["status"] == "cancelled"


def test_1d_slash_stop(clients, step):
    a, b = clients
    start = a.mark()
    r = run(a.req("chat.stream", {"text": LONG, "side": True, "origin_kind": "test"}))
    sid = r["session_id"]
    SESSIONS.add(sid)
    run(first_activity(a, sid, start, T_CHAT))
    res = run(b.req("chat.stream", {"text": "/stop", "session_id": sid}))
    step(f"/stop -> {res.get('text')!r}")
    done = run(a.event("delta.turn_done", 30, start, session_id=sid))
    assert res["message_id"] is None and "已停止" in res["text"]
    assert done["payload"]["status"] == "cancelled"


# ---------- 2 定时任务 ----------
STATE: dict = {}


def test_2_daily_task(clients, step):
    a, b = clients
    name = f"e2e 猫抓板物流 {NONCE}"
    before = {t["job_id"] for t in run(a.req("tasks.list"))["tasks"]}
    r = run(turn(a, SCN["T1"]["task_say"].format(name=name), T_TOOL))
    step(f"建任务对话 status={r['done']['payload']['status']}")
    tasks = run(b.req("tasks.list"))["tasks"]
    new = [t for t in tasks if t["job_id"] not in before and NONCE in (t["name"] or "")]
    assert new, f"tasks.list 里没有新任务；新增：{[t['name'] for t in tasks if t['job_id'] not in before]}"
    job = new[0]
    CREATED_JOBS.add(job["job_id"])
    step(f"tasks.list 可见 {job['job_id']} {job['schedule_key']}")
    assert job["schedule_key"].startswith("daily@"), job["schedule_key"]
    assert job["next_run_at"] and job["next_run_at"] > 10**12  # epoch 毫秒

    sa, sb = a.mark(), b.mark()
    run_id = run(a.req("tasks.run", {"job_id": job["job_id"]}))["run_id"]
    bma = run(a.event("bot_message", T_TOOL, sa, job_id=job["job_id"]))
    bmb = run(b.event("bot_message", 30, sb, job_id=job["job_id"]))
    step(f"bot_message 到达两端 run_id={bma['payload']['run_id']}")
    assert bma["payload"]["message_id"] == bmb["payload"]["message_id"]
    assert bma["payload"]["run_id"] == run_id and bma["payload"]["source"] == "task"
    run(a.event("tasks.updated", 30, sa, run_id=run_id, change="run_finished"))
    runs = run(b.req("tasks.runs", {"job_id": job["job_id"]}))["runs"]
    rr = next(x for x in runs if x["run_id"] == run_id)
    step(f"tasks.runs status={rr['status']} message_id={rr['message_id']}")
    assert rr["status"] == "succeeded" and rr["trigger"] == "manual"
    assert rr["message_id"] == bma["payload"]["message_id"] and rr["session_id"] == bma["payload"]["session_id"]
    hist = run(a.req("chat.history", {"session_id": rr["session_id"], "limit": 20}))["messages"]
    m = next((x for x in hist if x["message_id"] == rr["message_id"]), None)
    assert m is not None, "chat.history 里找不到任务结果消息"
    assert m.get("task_id") == job["job_id"]
    STATE["job_id"] = job["job_id"]
    if EXTERNAL:  # 在用的实例：手动跑过一次就删掉
        run(a.req("tasks.delete", {"job_id": job["job_id"]}))
        assert job["job_id"] not in {t["job_id"] for t in run(b.req("tasks.list"))["tasks"]}
        step(f"已删除测试任务 {job['job_id']}")


# ---------- 3 点子 ----------
def test_3_ideas(clients, step):
    a, b = clients
    before = {i["idea_id"] for i in run(a.req("ideas.list"))["ideas"]}
    sa = a.mark()
    if EXTERNAL:  # 外部 Core 没有本地数据目录：走 RPC
        run(a.req("ideas.generate", {}))
        ev = run(a.event("ideas.updated", T_LONG, sa), T_LONG + 30)
        step(f"ideas.generate RPC → ideas.updated {ev['payload'].get('change')}")
        assert ev["payload"].get("change") != "failed", ev["payload"]
    else:
        p = subprocess.run(["uv", "run", "--quiet", "pam", "--data-dir", DATA_DIR, "ideas", "generate"], cwd=CORE,
                           capture_output=True, text=True, timeout=T_LONG)
        step(f"pam ideas generate rc={p.returncode}")
        assert p.returncode == 0, p.stderr[-800:]
        run(a.event("ideas.updated", 30, sa))  # 另一进程写的事件也经网关推到端
    la, lb = run(a.req("ideas.list"))["ideas"], run(b.req("ideas.list"))["ideas"]
    assert la == lb
    fresh = [i for i in la if i["idea_id"] not in before]
    step(f"新点子 {len(fresh)} 条：{[i['title'][:20] for i in fresh]}")
    axes = ("feasibility", "personalization", "novelty", "value")
    good = [i for i in fresh if all(isinstance(i["scores"][k], int) and 1 <= i["scores"][k] <= 5 for k in axes) and i["rationale"].strip()]
    assert good, f"没有带四轴分数和依据的新点子：{[i['scores'] for i in fresh]}"
    idea = good[0]
    sb = b.mark()
    sid = run(b.req("ideas.execute", {"idea_id": idea["idea_id"]}))["session_id"]
    SESSIONS.add(sid)
    done = run(b.event("delta.turn_done", T_LONG, sb, session_id=sid))
    text = b.text_of(sid, sb)
    step(f"ideas.execute {sid} status={done['payload']['status']} 回复 {len(text)} 字")
    assert done["payload"]["status"] in ("done", "max_steps") and text.strip()
    got = run(a.req("sessions.get", {"session_id": sid}))  # 点子执行会话不进旁聊列表（sidechat S-15），用 sessions.get 取
    assert got["kind"] == "idea" and got["listed"] is False


# ---------- 4 动态 ----------
def test_4_feed(clients, step):
    a, b = clients
    if not EXTERNAL:
        run(a.req("feed.prompt.update", {"prompt": "AI agent 与个人助理领域的新进展"}))
    elif not run(a.req("feed.prompt.get"))["prompts"]:  # 在用的实例不替用户建动态 prompt（RPC 删不掉，会留下每日生成）
        pytest.skip("外部 Core 没有动态 prompt，不替用户新建")
    sb = b.mark()
    ed = run(a.req("feed.regenerate", {}, timeout=T_LONG), T_LONG + 30)["edition_id"]
    step(f"feed.regenerate edition={ed}")
    run(b.event("feed.updated", 30, sb, change="edition_created", edition_id=ed))
    fa, fb = run(a.req("feed.list"))["editions"], run(b.req("feed.list"))["editions"]
    assert fa == fb
    e = next((x for x in fa if x["edition_id"] == ed), None)
    assert e and e["units"], "feed.list 里没有这期或没有 unit"
    unit = e["units"][0]
    step(f"两端同一期 {len(e['units'])} 帖，首帖《{unit['title'][:30]}》")
    sid = run(b.req("feed.unit.discuss", {"unit_id": unit["unit_id"]}))["session_id"]
    SESSIONS.add(sid)
    got = run(a.req("sessions.get", {"session_id": sid}))  # 讨论会话还没有消息，按 sidechat S-15 不进列表，用 sessions.get 取
    assert got["kind"] == "discuss" and got["title"] == unit["title"][:30]
    r = run(turn(b, "这条讲的是什么？用两三句话复述要点，不要搜索。", T_TOOL, session_id=sid))
    step(f"discuss status={r['done']['payload']['status']} 回复={r['text'].strip()[:60]!r}")
    assert r["done"]["payload"]["status"] == "done"
    hit = bigrams(unit["title"]) & bigrams(r["text"])
    assert hit, "讨论回复和 unit 标题没有任何共同词，疑似没带上下文"


# ---------- 5 审批 ----------
@pytest.mark.approval
@pytest.mark.skipif(SKIP_APPROVAL, reason="E2E_SKIP_APPROVAL=1：这条要的审批链路环境不具备，记 excluded，不记产品缺陷")
def test_5_approval_edit(clients, step):
    a, b = clients
    subject = f"e2e 测试 {NONCE}"
    edited = f"这是一条改写后的测试消息 {NONCE}"
    sa, sb = a.mark(), b.mark()
    r = run(a.req("chat.stream", {"text": f"给 test@example.com 发一条消息，主题「{subject}」，正文「这是一条测试消息」。我确认要发，不要做别的。",
                                  "side": True, "origin_kind": "test"}))
    sid = r["session_id"]
    SESSIONS.add(sid)
    req_b = run(b.event("approval.requested", T_TOOL, sb, session_id=sid))
    run(a.event("approval.requested", 30, sa, session_id=sid))
    pl = req_b["payload"]
    step(f"approval.requested 到达两端 {pl['approval_id']} tool={pl['tool']}")
    assert pl["tool"] == "message.send" and pl["payload"]["recipient"] == "test@example.com"
    pend = [x["approval_id"] for x in run(b.req("approvals.list"))["approvals"]]
    assert pl["approval_id"] in pend
    run(b.req("approval.decide", {"approval_id": pl["approval_id"], "decision": "allow_once", "body": edited}))
    dec = run(a.event("approval.decided", 30, sa, approval_id=pl["approval_id"]))
    done = run(a.event("delta.turn_done", T_TOOL, sa, session_id=sid))
    step(f"approval.decided edited={dec['payload']['edited']}；turn_done status={done['payload']['status']}")
    if EXTERNAL:  # 没有本地库：看 message.send 的工具结果（只写 outbox，status=queued）
        tc = [f["payload"] for f in a.events("delta.tool_completed", sa, session_id=sid) if f["payload"]["name"] == "message.send"]
        step(f"message.send 结果：{tc[-1]['summary'][:200] if tc else None}")
        assert tc and tc[-1]["status"] == "ok" and '"status": "queued"' in tc[-1]["summary"] and edited in tc[-1]["summary"]
        assert "test@example.com" in tc[-1]["summary"]
        return
    con = sqlite3.connect(f"file:{Path(DATA_DIR) / 'pam.db'}?mode=ro", uri=True)
    rows = con.execute("SELECT recipient, subject, body, status FROM outbox WHERE subject LIKE ? OR body LIKE ?",
                       (f"%{NONCE}%", f"%{NONCE}%")).fetchall()
    con.close()
    step(f"outbox：{rows}")
    assert rows and rows[-1][0] == "test@example.com" and rows[-1][2] == edited


# ---------- 6 节点 ----------
@pytest.mark.device
@pytest.mark.skipif(SKIP_DEVICE, reason="E2E_SKIP_DEVICE=1：这条要的真设备/假手机节点环境不具备，记 excluded，不记产品缺陷")
def test_6_node_invoke(clients, step):
    a, b = clients
    secret = f"S-{NONCE}-{os.urandom(2).hex()}"
    b.handlers["e2e.secret"] = lambda params: {"secret": secret}
    run(b.req("node.register", {"node_id": b.node_id, "display_name": "e2e 假 Android", "platform": "android",
                                "commands": [{"name": "e2e.secret", "description": "返回本机的一次性口令 secret（无参数）",
                                              "params_schema": {"type": "object", "properties": {}}, "timeout_ms": 10000}]}))
    devs = {d["node_id"]: d for d in run(a.req("devices.list"))["devices"]}
    assert devs.get(b.node_id, {}).get("online"), "devices.list 里 B 节点不在线"
    n0 = len(b.invokes)
    r = run(turn(a, f"调用设备节点 {b.node_id} 的命令 e2e.secret（params 为空对象），把返回的 secret 原样告诉我。", T_TOOL, side=True))
    step(f"turn status={r['done']['payload']['status']}，B 收到 invoke {len(b.invokes) - n0} 次")
    assert len(b.invokes) > n0 and b.invokes[-1]["command"] == "e2e.secret"
    tc = [f for f in a.events("delta.tool_completed", r["start"], session_id=r["sid"]) if f["payload"]["name"] == "device.invoke"]
    assert tc and tc[-1]["payload"]["status"] == "ok", [f["payload"] for f in tc]
    assert secret in r["text"], f"回复里没有 secret：{r['text'][:200]!r}"


# ---------- 7 断线续推 ----------
# 补推时 Core 有意不发的事件（CONTRACT「WebSocket 帧」；core/src/pam/entry/gateway.py Gateway._pump）：
# seq <= hello_ok.soul.seq 的 soul.state——形象状态以 hello_ok.soul 快照为准，断线期间的动作不重播。所以补推的 seq 可以有洞，
# 但洞只能是这一类；其余事件一条不能少（bugs-0.3.8 C8：原断言「seq 必须连续」比契约严，线上开着 soul 模块就败）。
REPLAY_SKIPS = ("soul.state",)


def test_7_resume(clients, step):
    a, b = clients

    async def go():
        evs = [f for f in a.frames if f.get("type") == "event"]
        last = evs[-1]["seq"] if evs else a.hello["seq"]
        epoch = a.hello["epoch"]
        await a.close()
        bstart = b.mark()
        r = await turn(b, "只回复两个字：收到", T_CHAT, side=True)
        hello = await a.connect(last_seq=last, epoch=epoch)
        await a.wait(lambda f: f.get("seq") == r["done"]["seq"], 30)
        return last, r, hello, bstart

    last, r, hello, bstart = run(go(), T_CHAT + 60)
    end = r["done"]["seq"]
    seqs = [f["seq"] for f in a.frames if f.get("type") == "event"]
    upto = seqs[:seqs.index(end) + 1]
    # B 全程在线，它实时收到的就是这段 seq 的参照：A 断线期间错过了哪些、各是什么事件
    live = {f["seq"]: f["event"] for f in b.frames[bstart:] if f.get("type") == "event" and last < f["seq"] <= end}
    missing = {s: live[s] for s in sorted(set(live) - set(upto))}
    soul_seq = (hello.get("soul") or {}).get("seq", 0)
    step(f"断线时 last_seq={last}，重连 hello_ok seq={hello['seq']} soul.seq={soul_seq}，补推 {len(upto)} 条 {upto[0]}…{upto[-1]}，"
         f"B 在线收到 {len(live)} 条，补推没发的：{missing or '无'}")
    assert not hello.get("reset")
    assert upto[0] > last and upto == sorted(upto), "补推乱序或带了 last_seq 之前的事件"
    assert len(seqs) == len(set(seqs)), "有重复 seq"
    lost = {s: e for s, e in missing.items() if not (e in REPLAY_SKIPS and s <= soul_seq)}
    assert not lost, f"补推丢了契约没允许跳过的事件：{lost}"
    assert a.text_of(r["sid"]) == r["text"]


# ---------- 8 云端浏览器 ----------
def _browser_ready() -> str | None:
    if EXTERNAL:
        return "外部 Core：不在用户在用的实例上开云端浏览器"
    if not (Path(CORE) / "src/pam/browser/__init__.py").exists():
        return "core 没有 browser 模块"
    p = subprocess.run(["uv", "run", "--quiet", "python", "-c",
                        "from playwright.sync_api import sync_playwright as s\nwith s() as p: b=p.chromium.launch(headless=True); b.close()"],
                       cwd=CORE, capture_output=True, text=True, timeout=120)
    return None if p.returncode == 0 else f"Playwright Chromium 不可用：{p.stderr.strip()[-200:]}"


@pytest.mark.browser
@pytest.mark.skipif(SKIP_BROWSER, reason="E2E_SKIP_BROWSER=1：这条要的云端浏览器环境不具备，记 excluded，不记产品缺陷")
def test_8_cloud_browser(clients, step):
    why = _browser_ready()
    if why:
        pytest.skip(why)
    a, b = clients
    sa = a.mark()
    r = run(turn(a, SCN["T8"]["browser_say"], T_LONG, side=True), T_LONG + 60)
    step(f"turn status={r['done']['payload']['status']} 回复={r['text'].strip()[:80]!r}")
    cards = [f for f in a.events("delta.presentation", sa, session_id=r["sid"]) if f["payload"]["kind"] == "browser_task"]
    assert cards, "没有 browser_task 卡片"
    tid = cards[-1]["payload"]["data"]["browserTask"]["browser_task_id"]
    sess = run(b.req("browser.sessions"))["sessions"]
    mine = next((s for s in sess if s["browser_task_id"] == tid), None)
    step(f"browser.sessions 共 {len(sess)} 个，本任务 status={mine and mine['status']} title={mine and mine['title']!r}")
    assert mine is not None, "browser.sessions 里没有本任务"
    rec = run(b.req("browser_task.get", {"browser_task_id": tid}))
    tab = ((rec.get("task") or {}).get("latest_tab") or rec.get("active_tab") or {})
    title, url = str(tab.get("title") or "").strip(), str(tab.get("url") or "")
    assert title and url.startswith("http") and "about:blank" not in url, f"窗口没有真正打开页面：tab={tab}"
    assert re.search(r"pi|hermes|opencode", f"{title} {url} {r['text']}", re.I), f"打开的页面与要查的三个 harness 无关：tab={tab}"
    try:
        run(b.req("browser_task.stop", {"browser_task_id": tid}))
    except RpcFail:
        pass
