# 交回来源登记表（X34）：子任务 / 后台命令 / 手机任务三家登记，回合代码只遍历登记表。
# 固定：三种来源同时有待交回时顺序和文字与改前一致（子任务 → 后台命令 → 手机，文字原样是各家自己的 handoff_text）；出错 / 被打断后三家都退回未交回；
# 交回账是通用格式 {来源名: [id…]}，旧格式的账不读、当没有；有人自己接的来源（定时任务 / 目标循环的手机任务）不塞成隐藏消息。
import json

import pytest

from pam.base import handoff
from pam.phone import phone_tasks, phone_use
from pam.store.db import new_id, now

SID = "main"


def add_sub(app, parent=SID, title="查资料", age=60.0) -> str:
    aid = new_id("sub")
    sid = app.session_store.new_session("subagent", title=title, parent_id=parent, depth=1, context={"agent_id": aid})
    with app.db.write() as c:
        c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,result,model,created_at,finished_at,delivered) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,0)", (aid, parent, sid, 1, title, title, "succeeded", "结论：甲。", "m", now() - age, now() - age))
    return aid


def add_proc(app, sid=SID, pid="proc_x") -> str:
    with app.db.write() as c:
        c.execute("INSERT INTO bg_procs(proc_id,session_id,command,cwd,pid,status,result,delivered,started_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (pid, sid, "du -sh .", ".", 1, "succeeded", json.dumps({"exit_code": 0, "output": "3G"}), 0, now() - 60, now() - 30))
    app.procs.items[pid] = {"proc_id": pid, "session_id": sid, "command": "du -sh .", "status": "succeeded", "delivered": False, "started_at": now() - 60,
                            "finished_at": now() - 30, "result": {"exit_code": 0, "output": "3G"}, "exit_code": 0, "stdin_open": False, "cwd": ".", "pid": 1}
    return pid


def add_phone(app, monkeypatch, sid=SID, rid="prun_x") -> str:
    monkeypatch.setattr(phone_use, "_APP", app)
    phone_tasks.record(app, rid, "phone-1", sid, "chat", "淘宝看物流", None)
    phone_tasks.update(app, rid, status="failed", reason_code="interrupted", told=0)
    return f"{rid}#restart"


def three(app, monkeypatch, sid=SID, tag=""):
    return add_sub(app, sid), add_proc(app, sid, f"proc_x{tag}"), add_phone(app, monkeypatch, sid, f"prun_x{tag}")


def test_registry_has_three_sources_in_fixed_order(app):
    assert [s.kind for s in handoff.sources(app)] == ["subagent", "proc", "phone"]
    handoff.register(app, phone_use.HandoffSource())  # 重登记同名的不叠
    assert [s.kind for s in handoff.sources(app)] == ["subagent", "proc", "phone"]


def test_pending_order_and_text_are_each_sources_own(app, monkeypatch):
    aid, pid, rid = three(app, monkeypatch)
    es = handoff.pending(app, SID)
    assert [(e.kind, e.id) for e in es] == [("subagent", aid), ("proc", pid), ("phone", rid)]
    sub_row = app.subagents.undelivered(SID)[0]
    assert es[0].text == app.subagents.handoff_text(sub_row) and es[0].finished_at == sub_row["finished_at"]
    proc_item = app.procs.undelivered(SID)[0]
    assert es[1].text == app.procs.handoff_text(proc_item) and es[1].finished_at == proc_item["finished_at"]
    phone_item = phone_use.HANDOFF.undelivered(SID)[0]
    assert es[2].text == phone_use.HANDOFF.handoff_text(phone_item) and "Familiar 重启" in es[2].text
    assert [e.kind for e in handoff.pending(app, SID, skip={"proc"})] == ["subagent", "phone"]


def test_mark_all_and_undo_by_generic_ledger(app, monkeypatch):
    aid, pid, rid = three(app, monkeypatch)
    es = handoff.pending(app, SID)
    led = {"origin": "handoff", "t": now(), "handed": handoff.ledger(es)}
    assert led["handed"] == {"subagent": [aid], "proc": [pid], "phone": [rid]}
    handoff.mark_all(es)
    assert handoff.pending(app, SID) == []
    handoff.undo(app, led)
    assert [(e.kind, e.id) for e in handoff.pending(app, SID)] == [("subagent", aid), ("proc", pid), ("phone", rid)]


def test_old_format_ledger_is_not_read(app, monkeypatch):
    aid, pid, rid = three(app, monkeypatch)
    handoff.mark_all(handoff.pending(app, SID))
    app.db.kv_set(f"bg_turn:{SID}", json.dumps({"origin": "handoff", "t": now() - 1, "subs": [aid], "procs": [pid], "phones": [rid]}))
    app.agent.recovery.recover_bg_turns()  # 旧格式读不出：当没有，不报错、账收掉
    assert app.db.kv_get(f"bg_turn:{SID}") is None
    assert handoff.pending(app, SID) == []


async def test_run_handoff_gives_one_turn_in_order_and_error_reverts_all_three(app, fake_llm, monkeypatch):
    aid, pid, rid = three(app, monkeypatch)
    fake_llm.push("查好了。")
    turn = await app.agent.recovery.run_handoff(SID)
    assert turn["status"] == "done"
    sent = "\n".join(str(m["content"]) for m in fake_llm.calls[-1]["messages"])
    a, b, c = sent.index("子 agent"), sent.index("du -sh"), sent.index("淘宝看物流")
    assert a < b < c
    assert handoff.pending(app, SID) == []  # 说了就算交回
    # 出错：三家都退回未交回，下次再交
    aid, pid, rid = three(app, monkeypatch, tag="2")
    monkeypatch.setattr(app.agent.recovery, "_retry_handoff", lambda sid: None)

    async def boom(*a, **k):
        return {"status": "error", "text": "", "message_ids": []}

    monkeypatch.setattr(app.agent, "run_turn", boom)
    await app.agent.recovery.run_handoff(SID)
    assert {e.id for e in handoff.pending(app, SID)} >= {aid, pid, rid}
    assert app.db.kv_get(f"bg_turn:{SID}") is None


async def test_run_handoff_cancelled_reverts_all_three(app, monkeypatch):
    import asyncio

    aid, pid, rid = three(app, monkeypatch)

    async def cancelled(*a, **k):
        raise asyncio.CancelledError

    monkeypatch.setattr(app.agent, "run_turn", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await app.agent.recovery.run_handoff(SID)
    assert {e.id for e in handoff.pending(app, SID)} == {aid, pid, rid}


def test_owned_source_is_not_stuffed_as_hidden_message(app, monkeypatch):
    """定时任务一次运行派的手机任务由 tasks 自己接（owned 钩子）：子任务 / 后台命令照旧放进会话，手机的留着。"""
    sid = app.session_store.new_session("task", title="定时", context={"job_id": "job_1"})
    aid, pid, rid = three(app, monkeypatch, sid)
    monkeypatch.setattr(app.tasks, "phone_back", lambda s: s == sid)
    app.agent.recovery.handoff_ready(sid)
    hidden = [json.loads(m["meta"] or "{}") for m in app.db.all("SELECT meta FROM messages WHERE session_id=? AND role='user'", (sid,))]
    assert {h.get("handoff") for h in hidden} == {aid, pid}
    assert [e.id for e in handoff.pending(app, sid)] == [rid]


def test_browser_and_phone_cards_share_run_ended_card(app, monkeypatch):
    """浏览器任务特有的状态映射（停在登录 / 验证码 / 要他回话 = 还在做）通过同一个 run_ended_card 写回主动卡。"""
    from pam.browser.manager import BrowserManager

    ended = []
    monkeypatch.setattr(app.proactive_exits, "run_ended", lambda *a: ended.append(a))
    cases = [(({"status": "completed"}, "succeeded"), ("done", None)),
             (({"status": "blocked", "reason": "sign_in"}, "failed"), ("waiting", "等你登录")),
             (({"status": "blocked", "reason": "verification_code"}, "failed"), ("waiting", "等你输验证码")),
             (({"status": "needs_input"}, "failed"), ("waiting", "等你回话")),
             (({"status": "failed", "summary": "没找到"}, "failed"), ("failed", "没找到")),
             (({"status": "completed"}, "cancelled"), ("failed", "被停下了"))]
    for (report, status), want in cases:
        app.proactive_exits.run_ended_card("it1", "bt_1", BrowserManager.card_outcome(report, status))
        assert ended[-1][:4] == ("it1", "bt_1", *want)
    assert ended[-1][4] == "stopped"  # 被停下记枚举码（卡片按码认，不比文案）


async def test_run_handoff_run_turn_raising_reverts_results_and_clears_ledger(app, monkeypatch):
    """run_turn 自己抛错（不是返回 error 状态）：结果不能停在「已交回」，账也要收掉。"""
    aid, pid, rid = three(app, monkeypatch, tag="3")
    retried = []
    monkeypatch.setattr(app.agent.recovery, "_retry_handoff", lambda sid: retried.append(sid))

    async def boom(*a, **k):
        raise RuntimeError("回合里炸了")

    monkeypatch.setattr(app.agent, "run_turn", boom)
    with pytest.raises(RuntimeError):
        await app.agent.recovery.run_handoff(SID)
    assert {e.id for e in handoff.pending(app, SID)} >= {aid, pid, rid}  # 修之前：三件都停在已交回，用户再也收不到
    assert app.db.kv_get(f"bg_turn:{SID}") is None
    assert retried == [SID]


async def test_run_handoff_success_still_marks_delivered(app, fake_llm, monkeypatch):
    aid, pid, rid = three(app, monkeypatch, tag="4")
    fake_llm.push("查好了。")
    turn = await app.agent.recovery.run_handoff(SID)
    assert turn["status"] == "done"
    assert handoff.pending(app, SID) == []
    assert app.db.kv_get(f"bg_turn:{SID}") is None
