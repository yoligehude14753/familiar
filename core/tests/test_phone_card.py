# 聊天里的手机任务卡（phone-card，2026-11-11；docs/design/phone-card.md）：
#   - 每步一句人话：操作器这一步的 thought（去掉元素编号、坐标），没有就用动作的说法；
#   - 卡片随 delta.tool_progress 的 phone 字段推给发起 phone.use 的工具卡，标题是这件事、按状态带问题 / 审批 / 排队；
#   - 小画面：手机每做完一步传一帧（Core 只留最新一帧）；有人看时 phone.tasks.watch 续约 → progress 回 frame=true → 手机接着隔一会儿传 → phone.tasks.frame 取；
#     没画面时卡上写原因（frame_note：在手机屏幕前台做 / 后台屏还没画面）；
#   - 结束后卡片进 tool 消息 meta（chat.history 带回）并落工作区，「查看过程」能展开全部步骤。
# 跑：uv run pytest tests/test_phone_card.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.phone import llm_proxy, phone_card, phone_tasks, phone_use
from pam.store.events import DELTA_TOOL_PROGRESS
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


class Job:
    def done(self):
        return False


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    return app


def mk(goal="打开美团，复购上次的桶装水", card=("msg_1", "call_1"), app_name="美团", app=None):
    run = phone_use.Run(token="t1", run_id="prun_card", node_id="phone-1", goal=goal, ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id="msg_1",
                        card=card, app=app_name, params={})
    run.job = Job()
    phone_use.RUNS["t1"] = run
    llm_proxy.GRANTS["t1"] = llm_proxy.Grant("phone-1", "main", "phone.task", expires=9e12)
    if app is not None:
        phone_tasks.record(app, "prun_card", "phone-1", "main", "chat", goal, app_name)
    return run


@pytest.mark.parametrize("raw,want", [
    ("点 @e12 进入订单页", "点 进入订单页"),
    ("看到购物车在 (520,1880)，点它", "看到购物车在，点它"),
    ("元素 7 是「再来一单」，点它", "是「再来一单」，点它"),
])
def test_plain_drops_refs_and_coords(raw, want):
    assert phone_card.plain(raw) == want


def test_progress_line_is_cut_like_other_steps(on):
    """Core 自己写进进度的 line（换手机、步数上限接着做……）也按 STEP_MAX 字截、去掉编号，和 thought 那几步一致；只改卡上那句，进度原文不动。"""
    run = mk()
    long_line = "换到另一台手机接着做 @e3 " + "很长的说明" * 40
    run.progress.append({"step": 0, "text": long_line, "line": long_line, "ts_ms": 1})
    text = phone_card.view(on, run)["steps"][0]["text"]
    assert len(text) == phone_card.STEP_MAX + 1 and text.endswith("…") and "@e3" not in text
    assert run.progress[0]["line"] == long_line


async def test_step_line_prefers_thought_and_card_is_pushed(on, monkeypatch):
    run = mk(app=on)
    seen = []
    monkeypatch.setattr(on.bus, "emit_ephemeral", lambda t, p: seen.append((t, p)))
    phone_card.saw(run, '{"thought": "订单页里有上次的桶装水 @e14，点「再来一单」", "action": "tap", "ref": "e14"}')
    await rpc(on).call("phone.task.progress", {"run_token": "t1", "step": 3, "text": "点 @e14 「再来一单」", "app": "美团"}, Conn({"phone-1"}))
    await rpc(on).call("phone.task.progress", {"run_token": "t1", "step": 4, "text": "点 @e2 「去结算」", "app": "美团"}, Conn({"phone-1"}))
    t, p = seen[-1]
    assert t == DELTA_TOOL_PROGRESS and p["tool_call_id"] == "call_1" and p["doing"] == "第 4 步 · 美团 · 点了「去结算」"
    c = p["phone"]
    assert c["title"] == "美团 · 复购上次的桶装水" and c["state"] == "working"
    assert [s["text"] for s in c["steps"]] == ["订单页里有上次的桶装水，点「再来一单」", "点了「去结算」"]


async def test_model_title_wins(on):
    run = mk()
    phone_card.named(run, "复购桶装水")
    assert phone_card.view(on, run)["title"] == "美团 · 复购桶装水"


async def test_frame_every_step_and_streaming_only_while_watched(on, monkeypatch):
    mk(app=on)
    monkeypatch.setattr(on.bus, "emit_ephemeral", lambda t, p: None)
    r = rpc(on)
    out = await r.call("phone.task.progress", {"run_token": "t1", "step": 1, "text": "返回"}, Conn({"phone-1"}))
    assert out["frame"] is False
    up = await r.call("phone.task.frame", {"run_token": "t1", "jpeg_b64": "abc", "w": 240, "h": 520}, Conn({"phone-1"}))
    assert up == {"ok": True, "watch": False}  # 没人看也收下这一步的画面，只是别接着传
    w = await r.call("phone.tasks.watch", {"run_id": "prun_card"}, None)
    assert w["watch_s"] == phone_card.WATCH_S and w["phone"]["run_id"] == "prun_card"
    out = await r.call("phone.task.progress", {"run_token": "t1", "step": 2, "text": "返回"}, Conn({"phone-1"}))
    assert out["frame"] is True
    up = await r.call("phone.task.frame", {"run_token": "t1", "jpeg_b64": "abc", "w": 240, "h": 520}, Conn({"phone-1"}))
    assert up == {"ok": True, "watch": True}
    f = await r.call("phone.tasks.frame", {"run_id": "prun_card"}, None)
    assert f["jpeg_b64"] == "abc" and f["w"] == 240 and f["frame_ts"] > 0
    assert phone_card.view(on, phone_use._by_id("prun_card"))["frame_ts"] == f["frame_ts"]


async def test_no_frame_says_why(on, monkeypatch):
    run = mk(app=on)
    phone_card._FRAME.pop(run.run_id, None)
    monkeypatch.setattr(on.bus, "emit_ephemeral", lambda t, p: None)
    assert "frame_note" not in phone_card.view(on, run)  # 旧版手机不报 screen：端上照旧写「画面稍后出现」
    await rpc(on).call("phone.task.progress", {"run_token": "t1", "step": 1, "text": "返回", "screen": "foreground"}, Conn({"phone-1"}))
    assert "手机屏幕上直接做" in phone_card.view(on, run)["frame_note"]
    await rpc(on).call("phone.task.progress", {"run_token": "t1", "step": 2, "text": "返回", "screen": "display"}, Conn({"phone-1"}))
    assert phone_card.view(on, run)["frame_note"] == phone_card.FRAME_NOTES["display"]["zh"]
    await rpc(on).call("phone.task.frame", {"run_token": "t1", "jpeg_b64": "abc", "w": 240, "h": 520}, Conn({"phone-1"}))
    c = phone_card.view(on, run)
    assert "frame_note" not in c and c["frame_ts"] > 0
    phone_card._FRAME.pop(run.run_id, None)


async def test_choose_and_queued_faces(on):
    from pam.phone.phone_center import Pending

    run = mk()
    run.inbox.pending = Pending("ask", "a1", question="要 2 桶还是 3 桶？", options=["2 桶", "3 桶"])
    run.inbox.pending.card = "pres_1"
    c = phone_card.view(on, run)
    assert c["state"] == "choose" and c["question"] == "要 2 桶还是 3 桶？" and c["options"] == ["2 桶", "3 桶"] and c["option_card"] == "pres_1"
    run.inbox.pending = Pending("handover", "a2", question="请在手机上输入支付密码")
    run.inbox.pending.card = "pres_2"
    c = phone_card.view(on, run)
    assert c["state"] == "hands_on" and c["reason"] == "请在手机上输入支付密码"


async def test_final_card_goes_into_result_and_survives(on, tmp_path):
    run = mk()
    run.progress.append({"step": 1, "text": "返回", "line": "回到订单页", "ts_ms": 1})
    run.result = {"ok": True, "outcome": "done", "answer": "下好单了，明天上午送到"}
    run.phase = phone_use.ENDED
    phone_card.ended(on, run)
    c = phone_card.final(on, {"run_id": "prun_card", "status": "finished"})
    assert c["state"] == "done" and c["line"] == "下好单了，明天上午送到" and c["ended_ms"] > 0 and c["steps"][0]["text"] == "回到订单页"
    assert phone_card.final(on, {"tasks": []}) is None
    phone_use.RUNS.clear()
    import json

    from pam.datalife import cascade

    saved = json.loads((cascade.phone_run_dir(on, "prun_card") / "card.json").read_text(encoding="utf-8"))
    assert saved["line"] == "下好单了，明天上午送到"


async def test_card_records_which_screen_and_whether_it_returned_to_main(on):
    # 美团别在主屏：卡上写明这件任务在哪块屏做（background / main）、结束时 App 有没有被挪回主屏，以后查录屏闪屏不用猜
    import json

    from pam.datalife import cascade

    run = mk(app=on)
    await rpc(on).call("phone.task.progress", {"run_token": "t1", "step": 1, "text": "返回", "screen": "display"}, Conn({"phone-1"}))
    assert phone_card.view(on, run)["display"] == "background" and "returned_to_main" not in phone_card.view(on, run)
    run.result = {"ok": True, "outcome": "done", "answer": "好了", "channel": "display", "returned_to_main": False}
    run.phase = phone_use.ENDED
    phone_card.ended(on, run)
    assert run.run_id not in phone_card._SCREEN  # 内存里的屏记录清掉，只留落盘的
    saved = json.loads((cascade.phone_run_dir(on, run.run_id) / "card.json").read_text(encoding="utf-8"))
    assert saved["display"] == "background" and saved["returned_to_main"] is False
    cascade.prune_phone_runs(on, keep=0)
    assert not cascade.phone_run_dir(on, run.run_id).exists()  # 跟着 phone-runs 的保留规则一起清


async def test_card_screen_fields_main_handover_and_old_phone(on):
    run = mk()
    run.result = {"ok": True, "outcome": "needs_user", "channel": "display", "returned_to_main": True}  # 交给用户亲手做：App 被挪到了主屏
    run.phase = phone_use.ENDED
    phone_card.ended(on, run)
    c = phone_card.view(on, run)
    assert c["display"] == "background" and c["returned_to_main"] is True
    run2 = mk()
    run2.run_id = "prun_card2"
    run2.result = {"ok": True, "outcome": "done", "channel": "foreground", "returned_to_main": False}
    assert phone_card.where_fields(run2, True) == {"display": "main", "returned_to_main": False}
    run3 = mk()
    run3.run_id = "prun_card3"
    run3.result = {"ok": True, "outcome": "done"}  # 旧版手机不报：不写这两个字段，不猜
    assert phone_card.where_fields(run3, True) == {}
    run3.result = {"ok": True, "outcome": "done", "channel": "weird", "returned_to_main": "yes"}
    assert phone_card.where_fields(run3, True) == {}


async def test_interrupted_run_keeps_the_screen_it_was_on(on):
    import json

    from pam.datalife import cascade

    run = mk(app=on)
    await rpc(on).call("phone.task.progress", {"run_token": "t1", "step": 1, "text": "返回", "screen": "foreground"}, Conn({"phone-1"}))
    phone_card.ended(on, run)  # 没有手机结果（中断 / 手机掉线）：按进行中报的 screen 落
    saved = json.loads((cascade.phone_run_dir(on, run.run_id) / "card.json").read_text(encoding="utf-8"))
    assert saved["display"] == "main" and "returned_to_main" not in saved
    assert run.run_id not in phone_card._SCREEN


async def test_card_buttons_come_from_the_option_card(on):
    from pam.phone.phone_center import Pending

    run = mk()
    pid = phone_use._card(on, run, "手机正在做别的；这件排在后面", [(phone_use.JUMP, "jump"), (phone_use.WAIT, "wait"), (phone_use.DROP, "drop")], "choice")
    assert phone_card._options(on, pid) == [phone_use.JUMP, phone_use.WAIT, phone_use.DROP]
    assert phone_card._options(on, "nope") == [] and phone_card._options(on, None) == []
    run.inbox.pending = Pending("handover", "a3", question="请在手机上输入验证码")
    run.inbox.pending.foreground = run.inbox.pending.checked = True
    run.inbox.pending.card = phone_use._card(on, run, "这一步要你自己做", [(phone_use.HANDED_BACK, "handed_back"), (phone_use.DROP, "stop")], "handover", "a3")
    c = phone_card.view(on, run)
    assert c["state"] == "hands_on" and c["foreground"] is True and c["locked"] is False and c["card_options"] == [phone_use.HANDED_BACK, phone_use.DROP]


async def test_card_records_the_screen_policy_the_phone_applied(on):
    # 选屏策略（手机侧 ScreenPolicy）：卡上留下它的结论和原因码，「为什么落主屏」不用翻手机日志
    run = mk()
    run.result = {"ok": True, "outcome": "needs_user", "channel": "foreground",
                  "screen_policy": {"action": "ask_consent", "reason": "no_helper"}}
    assert phone_card.where_fields(run, True)["screen_policy"] == {"action": "ask_consent", "reason": "no_helper"}
    run.result = {"ok": True, "outcome": "done", "channel": "display", "screen_policy": {"action": "virtual", "reason": ""}}
    assert phone_card.where_fields(run, True)["screen_policy"] == {"action": "virtual", "reason": ""}
    run.result = {"ok": True, "outcome": "done", "channel": "display", "screen_policy": "weird"}  # 旧版手机不报 / 乱报：不写
    assert "screen_policy" not in phone_card.where_fields(run, True)
    assert "screen_policy" not in phone_card.where_fields(run, False)


# ---------- 「等你选」没选项 / 「停不下来」（claude/fix-needs-user-options）----------
NEEDS_USER = {"ok": False, "outcome": "needs_user", "message": "到付款这一步了，但读不出这一单的实付金额。请你看一眼金额，自己点付款；或者告诉我金额，我再核对。"}


def test_finished_needs_user_run_draws_ended_card_not_waiting_choose(on):
    """任务已经结束（outcome=needs_user）：卡必须画成已结束，不能还写「等你选」+ 空按钮（线上 21:28–21:40 四张卡）。"""
    run = mk()
    run.result = dict(NEEDS_USER)
    run.phase = phone_use.ENDED
    c = phone_card.view(on, run)
    assert c["ended"] is True and c["task_state"] == "failed" and c["state"] == "not_done"
    assert "请你看一眼金额" in c["line"]
    assert "options" not in c and "question" not in c


async def test_live_ask_without_options_is_not_labelled_choose(on):
    """进行中、操作器在问但没有可点的选项：标签不再是「等你选」，改成要你来 + 问题文字（用户在聊天里答）。"""
    from pam.phone.phone_center import Pending

    run = mk()
    run.inbox.pending = Pending(kind="ask", ask_id="a1", question="金额是多少？", options=[])
    c = phone_card.view(on, run)
    assert c["state"] == "hands_on" and c["reason"] == "金额是多少？" and c["task_state"] == "awaiting_user"


async def test_live_ask_with_options_stays_choose(on):
    from pam.phone.phone_center import Pending

    run = mk()
    run.inbox.pending = Pending(kind="ask", ask_id="a1", question="选哪个？", options=["一", "二"])
    c = phone_card.view(on, run)
    assert c["state"] == "choose" and c["options"] == ["一", "二"]


async def test_stop_on_ended_run_settles_card_and_broadcasts(on, monkeypatch):
    """phone.tasks.stop 回 not_found 之前：Core 自己把卡收成终态并广播，端上不用等刷新。"""
    run = mk()
    run.result = dict(NEEDS_USER)
    run.phase = phone_use.ENDED  # 真实已结束的任务阶段一定是 ENDED（finish() 是唯一出口）；只设结果算「lost」，停止要走完整收尾
    seen = []
    monkeypatch.setattr(on.bus, "emit_ephemeral", lambda t, p: seen.append((t, p)))
    with pytest.raises(Exception) as ei:
        await rpc(on).call("phone.tasks.stop", {"run_id": "prun_card"}, None)
    assert "not_found" in repr(ei.value) or getattr(ei.value, "code", "") == "not_found"
    ends = [p for t, p in seen if t == DELTA_TOOL_PROGRESS and p["phone"]["ended"]]
    assert ends and ends[-1]["tool_call_id"] == "call_1"


def test_reconcile_closes_chat_cards_stuck_open_when_ledger_is_terminal(on):
    """历史上卡在进行中 / 等你选的卡：账上终态的，对账一次收成真实结果（card_state.reconcile 只覆盖主动卡，漏了聊天里的任务卡）。"""
    from pam.phone import phone_tasks

    phone_tasks.record(on, "prun_old", "phone-1", "main", "user", "付款", None)
    phone_tasks.update(on, "prun_old", status="failed", outcome="needs_user", message="请你看一眼金额")
    on.session_store.add_message("main", "tool", "", meta={"phone": {"run_id": "prun_old", "state": "choose", "options": [], "task_state": "awaiting_user", "ended": False,
                                                                     "title": "付款", "started_ms": 1, "steps": []}})
    row = on.db.one("SELECT message_id, meta FROM messages WHERE role='tool' AND json_extract(meta,'$.phone.run_id')='prun_old'")
    assert row is not None
    assert phone_card.reconcile(on, force=True) == 1
    import json
    c = json.loads(on.db.one("SELECT meta FROM messages WHERE message_id=?", (row["message_id"],))["meta"])["phone"]
    assert c["state"] == "not_done" and c["ended"] is True and c["task_state"] == "failed"
