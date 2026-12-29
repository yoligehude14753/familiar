# 回合行为快照（治理包 M08）：用假模型把 8 个典型场景各跑一遍，把「对外发出的事件序列」和「落库的消息行 / 排队行」规范化后存成快照（tests/golden/turn_NN.json）。
# 后面拆 agent.py、改回合主循环的包，要么快照不变，要么在交付里逐行说明变了什么。这份快照长期留着当回归测试，不许删。
#   ① 一步直接回复  ② 两步、中间一次工具调用  ③ 一轮在跑时再发一句（排队，结束后接上）  ④ 用户停止（chat.cancel）
#   ⑤ 立即发送（chat.queue.send_now）  ⑥ 投递回合在跑、用户开口、投递被撤下（preempt_delivery）  ⑦ 步数用到上限（StepBudget）  ⑧ 重启打断（recover_turns + resume_after_restart）
# 比对器 check_golden：规范化 → 和快照文件逐项比。快照文件不存在或不一致时，把实际结果写到仓库根的 build/remote/golden-actual/turn_NN.json 再让用例失败
# （remote_test.sh 会把远端 build/remote/ 拉回本机日志目录；执行者把文件拷进 tests/golden/ 后再跑一遍确认通过。没有另加「更新快照」的开关）。
# 规范化：id 换成占位符（同一个 id 同一场景里同一个占位符）、时间戳 / 耗时不存、正文不存只存长度档（助手正文只走 stream v2、不进 events 表，长度看消息行）、
# 不存 usage 表（M27 要给它加列）、不存 turn.status / sessions.updated 这类随时序抖动的事件。
# 跑（只能在 daheng 上）：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_turn_golden.py" bash ops/release/tools/remote_test.sh core
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from conftest import agent_tasks, tool_call, wait_background
from pam.app import App
from pam.entry.rpc import Rpc
from pam.model import concurrency

GOLDEN = Path(__file__).parent / "golden"
ACTUAL = Path(__file__).resolve().parents[2] / "build" / "remote" / "golden-actual"  # 远端：<目录>/build/remote/golden-actual（core/ 的上一级）


# ---------- 比对器 ----------
# 事件：只收这几种；值是「原样保留的小字段」。别的字段一律不存。
EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "delta.message_start": ("role", "origin", "queued", "dequeued"),
    "delta.message_done": ("status",),
    "delta.tool_started": ("name", "step"),
    "delta.tool_completed": ("name", "status", "step"),
    "delta.turn_done": ("status", "origin", "error_kind"),
    "delta.presentation": ("kind",),
    "chat.queue.updated": (),
    "agent.status": ("activity", "background"),
    "bot_message": ("source", "origin"),
}
ID_KINDS = {"message_id": "m", "host_message_id": "m", "reply_to": "m", "tool_call_id": "c", "presentation_id": "p", "session_id": "s"}
# 消息 meta 里值也要留的键（别的键只记有没有）
META_VALUE_KEYS = ("origin", "tier", "hidden", "runtime", "stopped", "stop_report", "partial", "status", "queued_input", "segment",
                   "restart_resume", "interrupted_notice", "auto_resume", "source", "compaction", "credential_masked")


class Ids:
    """同一个 id 在同一场景里换成同一个占位符：「回的是哪条」的对应关系还在。"""

    def __init__(self):
        self.seen: dict[tuple[str, str], str] = {}

    def of(self, kind: str, value):
        if value is None:
            return None
        if kind == "s" and value == "main":
            return "main"
        key = (kind, str(value))
        if key not in self.seen:
            self.seen[key] = f"<{kind}{sum(1 for k in self.seen if k[0] == kind) + 1}>"
        return self.seen[key]


def size(n: int) -> str:
    return "0" if n == 0 else "1-20" if n <= 20 else "21-100" if n <= 100 else "101-500" if n <= 500 else ">500"


def _meta(raw) -> dict:
    try:
        m = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return m if isinstance(m, dict) else {}


def meta_view(meta: dict) -> dict:
    # context_manifest 是 W3-T5 只读观测元数据（每轮装配清单），不影响回合行为；快照只记行为相关键。
    out: dict = {"keys": sorted(k for k in meta if k != "context_manifest")}
    if vals := {k: meta[k] for k in META_VALUE_KEYS if k in meta}:
        out["values"] = vals
    if isinstance(inp := meta.get("input"), dict):
        out["input"] = {"origin": inp.get("origin"), "via": inp.get("via"), "ref": sorted(inp.get("ref") or {})}
    return out


def message_rows(db, ids: Ids, sid: str) -> list[dict]:
    out = []
    for r in db.all("SELECT * FROM messages WHERE session_id=? ORDER BY created_at, rowid", (sid,)):
        calls = []
        if r.get("tool_calls"):
            try:
                calls = [(c.get("function") or {}).get("name") for c in json.loads(r["tool_calls"])]
            except (TypeError, ValueError):
                calls = ["?"]
        out.append({"id": ids.of("m", r["message_id"]), "role": r["role"], "content": size(len(r["content"] or "")), "compacted": bool(r["compacted"]),
                    "meta": meta_view(_meta(r["meta"])), **({"tool_calls": calls} if calls else {}),
                    **({"tool_call_id": ids.of("c", r["tool_call_id"])} if r.get("tool_call_id") else {}), **({"name": r["name"]} if r.get("name") else {}),
                    **({"reply_to": ids.of("m", r["reply_to"])} if r.get("reply_to") else {}),
                    **({"reply_target": ids.of("m", r["reply_target"])} if r.get("reply_target") else {})})
    return out


def input_rows(db, ids: Ids, sid: str) -> list[dict]:
    out = []
    for r in db.all("SELECT * FROM hybrid_inputs WHERE session_id=? ORDER BY created_at, rowid", (sid,)):
        meta = _meta(r["meta"])
        run = _meta(r.get("run"))
        out.append({"id": ids.of("m", r["message_id"]), "status": r["status"], "meta_keys": sorted(meta), "run_keys": sorted(run),
                    "text": size(len(r["text"] or ""))})
    return out


def event_rows(db, ids: Ids) -> list[dict]:
    out: list[dict] = []
    for r in db.all("SELECT type, payload FROM events ORDER BY seq"):
        typ = r["type"]
        if typ not in EVENT_FIELDS:
            continue
        p = json.loads(r["payload"])
        ev: dict = {"type": typ}
        for key, kind in ID_KINDS.items():
            if p.get(key) is not None:
                ev[key] = ids.of(kind, p[key])
        for key in EVENT_FIELDS[typ]:
            if key in p:
                ev[key] = p[key]
        if typ == "delta.message_start" and "text" in p:
            ev["text"] = size(len(p["text"] or ""))
        if typ == "delta.message_done" and "summary" in p:
            ev["summary"] = size(len(p["summary"] or ""))
        if typ == "delta.turn_done":
            ev["error"] = bool(p.get("error"))
            if p.get("paid_ask"):
                ev["paid_ask"] = True
        if typ == "bot_message":
            ev["preview"] = size(len(p.get("preview") or ""))
        if typ == "delta.message_start":
            ev["attachments"] = bool(p.get("attachments"))
            ev["quoted"] = bool(p.get("reply_to"))
        if typ == "chat.queue.updated":
            ev["items"] = [ids.of("m", i.get("message_id")) for i in p.get("items") or []]
        out.append(ev)
    return out


def snapshot(db, sid: str = "main") -> dict:
    ids = Ids()
    messages = message_rows(db, ids, sid)  # 先按消息先后给编号，事件里再出现的 id 接着往后排
    return {"messages": messages, "hybrid_inputs": input_rows(db, ids, sid), "events": event_rows(db, ids)}


def check_golden(db, name: str, sid: str = "main") -> dict:
    actual = snapshot(db, sid)
    path = GOLDEN / f"{name}.json"
    want = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if want != actual:
        ACTUAL.mkdir(parents=True, exist_ok=True)
        (ACTUAL / f"{name}.json").write_text(json.dumps(actual, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        raise AssertionError(f"{name}：" + ("快照文件不存在" if want is None else "回合表现和快照不一致") + f"；实际结果已写到 {ACTUAL / (name + '.json')}")
    (ACTUAL / f"{name}.json").unlink(missing_ok=True)  # 通过了：上一次留下的实际结果文件不再留着
    return actual


# ---------- 小工具（照 test_chat_queue.py / test_stop_report.py，写在自己的文件里） ----------
def rpc(app) -> tuple[Rpc, list]:
    jobs: list = []
    return Rpc(app, background=lambda c: jobs.append(asyncio.ensure_future(c)) or jobs[-1]), jobs


async def idle(app, sid="main", timeout=10.0):
    end = time.monotonic() + timeout
    while app.agent.busy(sid) or app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE session_id=? AND status IN ('queued','running')", (sid,)):
        assert time.monotonic() < end, "等不到会话空闲"
        await asyncio.sleep(0.02)
    await wait_background(app)
    await asyncio.sleep(0.05)


async def until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < end
        await asyncio.sleep(0.01)


def script(fake_llm, *items):
    """聊天角色的模型调用按顺序给这几条回复（别的角色回「好的。」，不吃掉排队的回复）；用完了回「好的。」。"""
    left = list(items)
    fake_llm.responder = lambda messages, role, tools: (left.pop(0) if left else "好的。") if role == "chat" else "好的。"


def chat_calls(fake_llm) -> int:
    return sum(1 for c in fake_llm.calls if c["role"] == "chat")


def hang_at(fake_llm, n: int) -> tuple[asyncio.Event, asyncio.Event]:
    """第 n 次聊天模型调用（调用已记下、回复还没给）卡住，直到 release.set()（不放就一直卡，等被取消）；到达时 set entered。只卡这一次。"""
    entered, release = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if fake_llm.calls[-1]["role"] == "chat" and chat_calls(fake_llm) == n:
            entered.set()
            await release.wait()

    fake_llm.hook = hook
    return entered, release


def done_status(db) -> list[str]:
    return [json.loads(r["payload"])["status"] for r in db.all("SELECT payload FROM events WHERE type='delta.turn_done' ORDER BY seq")]


async def stop_running(app, r, sid="main"):
    """chat.cancel 并等这一轮收尾（照 test_stop_report._stop）。"""
    turn = app.agent.turns.task(sid)
    await r.call("chat.cancel", {"session_id": sid})
    await asyncio.wait({turn})


# ---------- 8 个场景 ----------
async def test_turn_01_direct_reply(app, fake_llm):
    script(fake_llm, "你好，我在。")
    r, _ = rpc(app)
    await r.call("chat.stream", {"text": "你好"})
    await idle(app)
    assert done_status(app.db) == ["done"] and chat_calls(fake_llm) == 1
    check_golden(app.db, "turn_01")


async def test_turn_02_tool_call_between_two_steps(app, fake_llm):
    script(fake_llm, tool_call("cron.list"), "现在没有定时任务。")
    r, _ = rpc(app)
    await r.call("chat.stream", {"text": "看看有哪些定时任务"})
    await idle(app)
    assert done_status(app.db) == ["done"] and chat_calls(fake_llm) == 2
    check_golden(app.db, "turn_02")


@pytest.fixture
def one_slot(monkeypatch):
    """第一句占满并发额度，第二句才能走排队和立即发送。"""
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)


async def test_turn_03_message_while_running_is_queued(app, fake_llm, one_slot):
    script(fake_llm, "第一句的回复", "第二句的回复")
    entered, release = hang_at(fake_llm, 1)
    r, _ = rpc(app)
    a = await r.call("chat.stream", {"text": "第一句"})
    await asyncio.wait_for(entered.wait(), 10)
    b = await r.call("chat.stream", {"text": "第二句"})
    assert b["queued"] is True and "queued" not in a
    release.set()
    await idle(app)
    assert done_status(app.db) == ["done", "done"] and chat_calls(fake_llm) == 2
    check_golden(app.db, "turn_03")


async def test_turn_04_user_stop(app, fake_llm):
    script(fake_llm, tool_call("cron.list"), "不会到这里")
    entered, _ = hang_at(fake_llm, 2)  # 第一步的工具已执行完，第二步的模型调用卡住
    r, _ = rpc(app)
    await r.call("chat.stream", {"text": "看看有哪些定时任务"})
    await asyncio.wait_for(entered.wait(), 10)
    await stop_running(app, r)
    await idle(app)
    assert done_status(app.db) == ["cancelled"]
    snap = check_golden(app.db, "turn_04")
    assert any(m["meta"].get("values", {}).get("stop_report") for m in snap["messages"] if m["role"] == "assistant")  # 有停止汇报
    assert any(m["meta"].get("values", {}).get("stopped") for m in snap["messages"] if m["role"] == "user")  # 输入打了 meta.stopped


async def test_turn_05_send_now_stops_current_and_sends_queued(app, fake_llm, one_slot):
    script(fake_llm, tool_call("cron.list"), "第二句的回复")  # 第 2 次调用（第一轮的第二步）卡住、被停掉，不取走回复
    entered, _ = hang_at(fake_llm, 2)
    r, _ = rpc(app)
    await r.call("chat.stream", {"text": "第一句"})
    await asyncio.wait_for(entered.wait(), 10)
    b = await r.call("chat.stream", {"text": "第二句"})
    assert b["queued"] is True
    turn = app.agent.turns.task("main")
    await r.call("chat.queue.send_now", {"message_id": b["message_id"]})
    await asyncio.wait({turn})
    await idle(app)
    assert done_status(app.db) == ["cancelled", "done"]
    check_golden(app.db, "turn_05")


async def test_turn_06_user_speaks_during_delivery_turn(app, fake_llm):
    script(fake_llm, "在。")  # 投递回合的那次调用卡住、被撤下，不取走回复
    entered, _ = hang_at(fake_llm, 1)
    delivery = asyncio.ensure_future(app.agent.run_turn("[后台更新] 快递到了", session_id="main", origin="proactive", layout="proactive_delivery",
                                                        hidden_input=True, buffered=True))
    await asyncio.wait_for(entered.wait(), 10)
    assert app.agent.delivering("main")
    r, jobs = rpc(app)
    a = await r.call("chat.stream", {"text": "在吗"})
    assert "queued" not in a  # 投递回合不算「正忙」：回执后撤下它，再开这一轮
    await asyncio.gather(*jobs)
    await asyncio.wait_for(delivery, 10)
    await idle(app)
    assert done_status(app.db) == ["cancelled", "done"]
    check_golden(app.db, "turn_06")


async def test_turn_07_step_budget(app, fake_llm):
    app.cfg.max_steps = 4
    fake_llm.responder = lambda messages, role, tools: tool_call("cron.list") if role == "chat" else "好的。"  # 一直要同一个只读工具，到最后一步仍不收尾
    r, _ = rpc(app)
    await r.call("chat.stream", {"text": "一直查下去"})
    await idle(app)
    assert done_status(app.db) == ["max_steps"] and chat_calls(fake_llm) == 4
    check_golden(app.db, "turn_07")


async def test_turn_08_restart_interrupts_turn(app, fake_llm):
    script(fake_llm, tool_call("cron.list"), "接着做完了。")  # 第 2 次调用（被杀的那一步）卡住不取回复；重启后接着做的是第 3 次调用
    entered, _ = hang_at(fake_llm, 2)
    r, _ = rpc(app)
    await r.call("chat.stream", {"text": "看看有哪些定时任务"})
    await asyncio.wait_for(entered.wait(), 10)  # 工具结果已入库，下一步模型调用没出结果：这一轮在这里「被杀」
    # 把崩溃前已发出的第 2 步 message_start 落库再起新 App，避免旧进程未收尾的异步写事件线程与新 App 重启后的 agent.status 竞态。
    inp = app.agent.turns.input_of("main")
    if inp and (ev := (inp[1].get("_cur") or {}).get("events")) is not None:
        await ev.drain()
    a2 = App(app.cfg, llm=fake_llm)  # 同数据目录新建一个 App = 重启（照 test_turn_recover）；原来那一轮留在原处不动，下面收集完再收掉
    try:
        a2.init()
        assert "main" in a2.agent.recovery._restart  # 被打断的聊天回合：recover_turns 补了 turn_done{interrupted}，并记下重启后接着做
        a2.agent.recovery.resume_after_restart()
        await until(lambda: agent_tasks() or chat_calls(fake_llm) >= 3)
        await wait_background(a2)
        await idle(a2)
        assert done_status(a2.db) == ["interrupted", "done", "done"]  # 补发的 interrupted；重启说明（post_agent_message）自带一个 done；接着做的那一轮的 done
        check_golden(a2.db, "turn_08")
    finally:
        if (hung := app.agent.turns.task("main")) is not None:
            hung.cancel()
            await asyncio.wait({hung})
        await a2.close()
