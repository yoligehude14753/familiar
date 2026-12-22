# 用户回复的理解走模型（UNIFY-SPEC 2026-11-16 R1）：他在聊天里回「好」「别买了」「买好了」，是不是同意 / 拒绝 / 办好了不再由正则 / 词表认，
# 由模型对着本轮上下文里「开着的卡」摘要判断，调 proactivity.card_accept / card_decline / task.mark_done；工具只守来源（用户本人这一轮的消息）。
# 这里只测确定性的部分：工具调用后的状态变化、来源检查拒绝、点按钮和工具走同一个 accept / decline、旧正则 / 词表已删。不调模型。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN
from card_click import click, retry_click  # noqa: F401

import ast
import json
import pathlib

import pytest
from test_proactive_exits import daytime, post  # noqa: F401  daytime：白天，卡直接进主聊天
from test_proactive_followup import _follow, _self_goal, _work  # noqa: F401

import pam
from pam.turn import reply_tools
from pam.tools import source_error
from pam.base.tool_api import ToolContext

CARD = dict(exit="one_step", topic="回复开会", kind="event:message", seen="LL：明天下午三点开会，收到回一下（别人的原文）",
            did="要我回 LL 说收到吗？", do="给 alice@example.com 发消息：收到，明天三点见", button=("好，回她", "confirm"), dismiss="不用",
            payload={"actor": "LL", "conversation": "LL", "body": "明天下午三点开会，收到回一下"})


def card(app, **kw):
    return post(app, **{**CARD, **kw})


def say(app, text):
    return {"input_id": app.session_store.add_message("main", "user", text)}


async def call(app, name, said=None, origin="chat", turn=None, audience="chat", **args):
    """走真的 exec_tool：said = 用户这一轮发的消息（没给 = 这一轮没有用户的消息）。返回 (结果, ctx)。"""
    ctx = ToolContext(session_id="main", origin=origin, audience=audience, turn={**(say(app, said) if said is not None else {}), **(turn or {})}, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await app.tool_executor.exec_tool("c", name, args, ctx, "m")
    return json.loads(out["content"]), ctx


def status(app, iid):
    return app.db.one("SELECT status, said, run_state, run_note FROM proactive_exits WHERE item_id=?", (iid,))


# ---------- 接受：和点按钮同一个 accept ----------
async def test_card_accept_marks_card_and_turn_carries_it(app):
    it, events = card(app), []
    app.bus.observe(lambda e: e["event"] == "proactive.offer.acted" and events.append(e["payload"]))
    out, ctx = await call(app, "proactivity", said="好，就这么办", action="card_accept", item_id=it["item_id"])
    assert out["accepted"] and out["do"] == CARD["do"]
    assert status(app, it["item_id"]) == {"status": "acted", "said": "好，就这么办", "run_state": "running", "run_note": None}
    assert events[-1]["action"] == "accepted" and events[-1]["via"] == "chat" and events[-1]["do"] == CARD["do"]
    # 这一轮带着这张卡（回合结束时据它收尾卡上状态）；对外动作照常过审批，点卡不免卡（M65；M60 删了 card_confirmed）
    assert ctx.turn["proactive"]["item_id"] == it["item_id"]
    app.proactive_exits.turn_ended(it["item_id"], "done", None, "发好了。")
    assert app.proactive_exits.get(it["item_id"])["progress"]["state"] == "done"


async def test_button_and_tool_share_one_accept_and_one_decline(app, fake_llm):
    ex, seen = app.proactive_exits, []
    app.bus.observe(lambda e: e["event"] == "proactive.offer.acted" and seen.append((e["payload"]["action"], e["payload"]["via"])))
    a, b = card(app, topic="甲"), card(app, topic="乙", origin="x")
    fake_llm.push("发好了。")
    await click(ex, a["item_id"], "confirm")  # 点按钮
    await ex.act(b["item_id"], "no")
    c = card(app, topic="丙", origin="y")  # 只剩这一张待拍板：打字回不歧义
    await call(app, "proactivity", said="下吧", action="card_accept", item_id=c["item_id"])  # 打字回，模型判断后调工具
    d = card(app, topic="丁", origin="z")
    await call(app, "proactivity", said="这周不买", action="card_decline", item_id=d["item_id"], reason="这周不买")
    assert seen == [("accepted", "card"), ("declined", "card"), ("accepted", "chat"), ("declined", "chat")]
    assert [status(app, x["item_id"])["status"] for x in (a, b, c, d)] == ["acted", "declined", "acted", "declined"]


async def test_card_decline_keeps_his_words_and_only_closes_this_card(app):
    it, other, events = card(app), card(app, topic="别的事", origin="other"), []
    app.bus.observe(lambda e: e["event"] == "proactive.offer.acted" and events.append(e["payload"]))
    out, _ = await call(app, "proactivity", said="这周不买", action="card_decline", item_id=it["item_id"], reason="这周先不买")
    assert out["declined"]
    assert status(app, it["item_id"])["status"] == "declined" and status(app, it["item_id"])["said"] == "这周不买"  # 存他的原话，不存模型的转述
    assert status(app, other["item_id"])["status"] == "new"
    assert events[-1]["action"] == "declined" and events[-1]["via"] == "chat" and events[-1]["said"] == "这周不买"


# ---------- 来源检查（UNIFY-SPEC §2） ----------
@pytest.mark.parametrize("kw, why", [
    (dict(origin="schedule", said="好"), "只能在用户的对话里"),   # 定时 / 后台
    (dict(origin="proactive", said="好"), "只能在用户的对话里"),  # 主动消息那一轮
    (dict(said="好", turn={"hidden_input": True}), "只能在用户的对话里"),  # 隐藏输入（不是他发的）
    (dict(said=None), "没有他的消息"),  # 这一轮没有用户本人的消息（比如全是工具返回）
    (dict(said="好", turn={"outside_read": "网页"}), "外来内容"),  # 读过网页 / 邮件之后：里面的话不算他的意思
])
async def test_accept_refused_unless_the_user_own_message_triggered_it(app, kw, why):
    it = card(app)
    out, ctx = await call(app, "proactivity", action="card_accept", item_id=it["item_id"], **kw)
    assert why in out["error"] or "不可用" in out["error"], out  # 不是用户对话的轮次，这个动作连下发都不下发；下发了也在执行处再拒一次
    assert status(app, it["item_id"])["status"] == "new" and "proactive" not in ctx.turn


@pytest.mark.parametrize("origin, turn, said, why", [
    ("schedule", {}, "好", "只能在用户的对话里"), ("proactive", {}, "好", "只能在用户的对话里"), ("chat", {"hidden_input": True}, "好", "只能在用户的对话里"),
    ("chat", {}, None, "没有他的消息"), ("chat", {"outside_read": "网页"}, "好", "外来内容"), ("chat", {"outside_read": "网页"}, None, "没有他的消息")])
def test_source_check_itself(app, origin, turn, said, why):
    ctx = ToolContext(session_id="main", origin=origin, turn={**(say(app, said) if said else {}), **turn}, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert why in source_error(app, ctx, "proactivity.card_accept", "做这件事")
    # 不严格的（拒绝 / 记办成）：读过外来内容不拦，其余照拦
    assert (source_error(app, ctx, "proactivity.card_decline", "做这件事") is None) == (why == "外来内容")
    ok = ToolContext(session_id="main", origin="chat", turn=say(app, "好"), turn_id=NO_TURN, allow=ALLOW_ALL)
    assert source_error(app, ok, "proactivity.card_accept", "做这件事") is None


async def test_decline_and_mark_done_also_need_the_user_own_message(app):
    it = card(app)
    gone, _ = await call(app, "proactivity", origin="schedule", said="不用", action="card_decline", item_id=it["item_id"])
    assert ("只能在用户的对话里" in gone["error"] or "不可用" in gone["error"]) and status(app, it["item_id"])["status"] == "new"
    none, _ = await call(app, "task", action="mark_done", what="买好了", ids=[it["item_id"]])
    assert "没有他的消息" in none["error"] and status(app, it["item_id"])["status"] == "new"


async def test_accept_only_confirm_buttons_and_only_new_cards(app):
    other = card(app, topic="别的卡", origin="o9")  # 有一张真正等他拍板的卡，工具才下发
    opener = post(app, topic="周报", exit="done", button=("打开", "open"))  # 「打开」不是同意：不能替他点
    out, _ = await call(app, "proactivity", said="好", action="card_accept", item_id=opener["item_id"])
    assert "不是让你去办的确认" in out["error"] and status(app, opener["item_id"])["status"] == "new"
    it = card(app, origin="o9b")
    await call(app, "proactivity", said="好", action="card_accept", item_id=it["item_id"], turn={"proactive_item": it["item_id"]})
    again, _ = await call(app, "proactivity", said="好", action="card_accept", item_id=it["item_id"])
    assert again.get("status") == "acted" and "处理过" in again["error"]
    nope, _ = await call(app, "proactivity", said="好", action="card_accept", item_id="pci_nope")
    assert "没有这张卡" in nope["error"]


async def test_one_card_per_turn(app):
    a = card(app, topic="甲")
    _, ctx = await call(app, "proactivity", said="都好", action="card_accept", item_id=a["item_id"])
    b = card(app, topic="乙", origin="o2")  # 这一轮已经在办甲了：再办乙就拒（和歧义无关）
    out = json.loads((await app.tool_executor.exec_tool("c", "proactivity", {"action": "card_accept", "item_id": b["item_id"]}, ctx, "m"))["content"])
    assert "一轮只办一张" in out["error"] and status(app, b["item_id"])["status"] == "new"


# ---------- 办到一半要问他：模型说了算，不按问号判 ----------
async def test_waiting_comes_from_the_model_not_from_a_question_mark(app):
    ex = app.proactive_exits
    a = card(app, topic="甲")
    _, ca = await call(app, "proactivity", said="好", action="card_accept", item_id=a["item_id"])  # 只有这一张待拍板
    b = card(app, topic="乙", origin="o2")
    _, cb = await call(app, "proactivity", said="好", action="card_accept", item_id=b["item_id"])  # 甲已接受，剩这一张
    ok, _ = await call(app, "proactivity", turn=ca.turn, said="好", action="card_wait", item_id=a["item_id"])
    assert ok["waiting"]
    ex.turn_ended(a["item_id"], "done", None, "发好了。")
    ex.turn_ended(b["item_id"], "done", None, "要我现在就发吗？")  # 结尾是问号但模型没说在等：不再按问号算「等你回话」
    assert ex.get(a["item_id"])["progress"] == {"state": "running", "note": "等你回话", "label": "在做：等你回话"}
    assert ex.get(b["item_id"])["progress"]["state"] == "done"


# ---------- task.mark_done ----------
async def test_mark_done_closes_what_the_model_names_without_asking_a_model(app, fake_llm):
    it = card(app, origin="o3", topic="续费宽带", button=("去续费", "confirm"))
    wid, jid, gid = _work(app, "续费宽带"), _follow(app, "宽带续费"), _self_goal(app, "宽带续上")
    mine = app.tasks.create("他自己建的提醒", "提醒他", "daily@09:00")
    fake_llm.push({"text": "", "tool_calls": [("task", {"action": "mark_done", "what": "宽带自己续好了", "ids": [it["item_id"], wid, jid, gid]})]}, "好，记下了。")
    res = await app.agent.run_turn("宽带我自己续好了", session_id="main")
    out = json.loads(res["tool_calls"][0]["content"])
    assert set(out["closed"]) == {it["item_id"], wid, jid, gid} and out["text"].startswith("已办成：宽带自己续好了")
    assert app.proactive_exits.get(it["item_id"])["progress"]["label"] == "已经办好了"
    assert app.proactive.get_work(wid)["status"] == "cancelled"
    assert app.db.one("SELECT status FROM goals WHERE goal_id=?", (gid,))["status"] == "completed"
    assert app.db.one("SELECT enabled FROM tasks WHERE job_id=?", (mine["job_id"],))["enabled"] == 1
    assert not [c for c in fake_llm.calls if c["role"] == "memory_writer"]  # 不再另问一次模型
    # 同一句不重复记
    again, _ = await call(app, "task", said="宽带我自己续好了", action="mark_done", what="宽带自己续好了", ids=[it["item_id"]])
    assert "error" in again  # 已经收掉的不再开着：工具不再下发 / 不认这个 id


async def test_mark_done_rejects_ids_that_are_not_open_things(app):
    card(app)  # 有开着的事，工具才下发
    mine = app.tasks.create("他自己建的提醒", "提醒他", "daily@09:00")
    out, _ = await call(app, "task", said="买好了", action="mark_done", what="买好了", ids=[mine["job_id"]])
    assert "不是 Familiar 开着的事" in out["error"]
    out, _ = await call(app, "task", said="买好了", action="mark_done", what="", ids=[])
    assert "ids" in out["error"]


# ---------- 本轮上下文：只给摘要，不带别人的原文 ----------
async def test_open_items_summary_has_ids_titles_buttons_but_not_other_people_words(app):
    assert reply_tools.open_items_text(app, "main") == ""
    it = card(app)
    text = reply_tools.open_items_text(app, "main")
    assert f"[{it['item_id']}]" in text and "回复开会" in text and "好，回她" in text and "给 alice@example.com 发消息" in text
    assert "别人的原文" not in text and "明天下午三点开会" not in text  # 「看到了」那行 / payload 是别人消息的原文：不进摘要
    _, turn_ctx = app.agent.prompt.build_prompt("main", "好", None)
    assert f"[{it['item_id']}]" in turn_ctx and 'action: "card_accept"' in turn_ctx
    await app.proactive_exits.act(it["item_id"], "no")
    assert reply_tools.open_items_text(app, "main") == ""
    assert "proactivity.card_accept" not in app.agent.prompt.build_prompt("main", "好", None)[1]


async def test_tools_are_offered_only_while_something_is_open(app):
    reg, tool, task = app.tools, app.tools._tools["proactivity"], app.tools._tools["task"]
    ctx = ToolContext(session_id="main", origin="chat", turn={}, turn_id=NO_TURN, allow=ALLOW_ALL)
    names = lambda: set(reg.actions_for(tool, "chat", 0, app, ctx))  # noqa: E731
    assert not {"card_accept", "card_decline", "card_wait"} & names() and "mark_done" not in reg.actions_for(task, "chat", 0, app, ctx)
    it = card(app)
    assert {"card_accept", "card_decline"} <= names() and "card_wait" not in names() and "mark_done" in reg.actions_for(task, "chat", 0, app, ctx)
    ctx.turn["proactive"] = {"item_id": it["item_id"], "text": ""}
    assert "card_wait" in names()
    assert not {"card_accept", "card_decline"} & set(reg.actions_for(tool, "chat", 0, app, ToolContext(session_id="main", origin="schedule", turn={}, turn_id=NO_TURN, allow=ALLOW_ALL)))
    assert reg.resolve("proactivity.card_accept")[1] == "card_accept" and reg.resolve("proactive.card_accept")[0] is None  # 旧对照表已删（M56）：按 UNIFY-SPEC 写的旧名不再认


# ---------- 旧的正则 / 词表已删（grep 断言） ----------
SRC = pathlib.Path(pam.__file__).parent
GONE = {
    "initiative/proactive_exits.py": ["YES_RE", "NO_RE", "match_reply", "_on_reply", "_asks("],
    "tasking/task_done.py": ["SAID_DONE", "NOT_DONE", "said_done", "from_chat"],
    "works/builders.py": ["DELETE_WORDS", "_user_ok_delete", "HOLD_WORDS"],
    "mem/forget.py": ["HOLD_WORDS", "AFFIRM_PHRASES", "CONSENT_WORDS", "CONSENT_PHRASES", "def consent", "hold_words"],
}


@pytest.mark.parametrize("fname", sorted(GONE))
def test_old_reply_regexes_and_wordlists_are_gone(fname):
    text = (SRC / fname).read_text()
    assert [w for w in GONE[fname] if w in text] == []


DELETED_CALLEES = {"match_reply", "from_chat", "said_done"}
REPLY_TOOLS_REL = "turn/reply_tools.py"


def deleted_matcher_uses(source: str, label: str) -> list[str]:
    """按语法树找被删匹配器的真实调用 / 引用：match_reply() / from_chat() / said_done()、forget 对象上的 consent()、HOLD_WORDS。
    语音识别 Stager.consent()（用户同意下载模型）是另一回事，不算。"""
    uses = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            callee = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if callee in DELETED_CALLEES:
                uses.append(f"{label}:{node.lineno} {callee}()")
            elif callee == "consent" and isinstance(func, ast.Attribute) and ast.unparse(func.value).split(".")[-1] == "forget":
                uses.append(f"{label}:{node.lineno} forget.consent()")
        elif (isinstance(node, ast.Name) and node.id == "HOLD_WORDS") or (isinstance(node, ast.Attribute) and node.attr == "HOLD_WORDS"):
            uses.append(f"{label}:{node.lineno} HOLD_WORDS")
    return uses


def test_deleted_matcher_detector_still_catches_callers_and_spares_asr_consent():
    assert deleted_matcher_uses("app.forget.consent(x)", "a") == ["a:1 forget.consent()"]
    assert deleted_matcher_uses("reply_tools.match_reply(a)", "a") == ["a:1 match_reply()"]
    assert deleted_matcher_uses("from_chat(a)\nsaid_done(b)", "a") == ["a:1 from_chat()", "a:2 said_done()"]
    assert deleted_matcher_uses("x = mod.HOLD_WORDS", "a") == ["a:1 HOLD_WORDS"]
    assert deleted_matcher_uses("return {'model': stager.consent()}", "a") == []


def test_no_caller_left_for_the_deleted_matchers():
    hits = [use for f in sorted(SRC.rglob("*.py")) if f.relative_to(SRC).as_posix() != REPLY_TOOLS_REL
            for use in deleted_matcher_uses(f.read_text(), f.relative_to(SRC).as_posix())]
    assert hits == []
    ex = pathlib.Path(pam.__file__).parent.parent.parent / "tests"
    assert not [f.name for f in ex.glob("test_*.py") if "match_reply(" in f.read_text() and f.name != "test_reply_tools.py"]


# ---------- 多卡歧义与点击指针（codex/fix-card-accept-r040）----------

async def test_two_pending_no_pointer_returns_ambiguous(app):
    """两张可确认卡 + 纯文本回合 → 拒绝并返回候选标题，不改任何状态。"""
    card_a = card(app, topic="甲事")
    card_b = card(app, topic="乙事", origin="origin2")
    out, ctx = await call(app, "proactivity", said="好", action="card_accept", item_id=card_a["item_id"])
    assert out.get("error") == "ambiguous_card_accept", out
    assert set(out["titles"]) == {"甲事", "乙事"}
    assert status(app, card_a["item_id"])["status"] == "new"
    assert status(app, card_b["item_id"])["status"] == "new"
    assert "proactive" not in ctx.turn


async def test_one_pending_no_pointer_accepted(app):
    """只有一张可确认卡 + 纯文本回合 → 正常接受，不报歧义。"""
    it = card(app)
    out, ctx = await call(app, "proactivity", said="去办", action="card_accept", item_id=it["item_id"])
    assert out.get("accepted"), out
    assert status(app, it["item_id"])["status"] == "acted"


async def test_pointer_matches_item_id_accepted(app):
    """点击指针 A 且 item_id 也是 A → 正常接受（点击路径不经过歧义逻辑）。"""
    card_a = card(app, topic="甲事")
    card(app, topic="乙事", origin="origin2")  # 有第二张卡，但有指针，不歧义
    out, ctx = await call(app, "proactivity", said="好", action="card_accept",
                          item_id=card_a["item_id"],
                          turn={"proactive_item": card_a["item_id"]})
    assert out.get("accepted"), out
    assert status(app, card_a["item_id"])["status"] == "acted"


async def test_pointer_a_but_item_id_b_rejected(app):
    """点击指针 A 但 item_id 传了 B → 拒绝：只能办他点的那张。"""
    card_a = card(app, topic="甲事")
    card_b = card(app, topic="乙事", origin="origin2")
    out, _ = await call(app, "proactivity", said="好", action="card_accept",
                        item_id=card_b["item_id"],
                        turn={"proactive_item": card_a["item_id"]})
    assert "error" in out and card_a["item_id"] in out["error"], out
    assert status(app, card_a["item_id"])["status"] == "new"
    assert status(app, card_b["item_id"])["status"] == "new"


async def test_disagreeing_click_pointers_never_authorize_either_card(app):
    a = card(app, topic="甲事")
    b = card(app, topic="乙事", origin="origin2")
    turn = {"proactive_item": a["item_id"], "input_ref": {"card": b["item_id"]}}
    for it in (a, b):
        out, _ = await call(app, "proactivity", said="好", action="card_accept", item_id=it["item_id"], turn=turn)
        assert "error" in out and status(app, it["item_id"])["status"] == "new"


async def test_unshown_item_cannot_replace_only_visible_candidate(app):
    visible = card(app)
    hidden = card(app, origin="other", topic="测试卡", payload={"test": True})
    out, _ = await call(app, "proactivity", said="好", action="card_accept", item_id=hidden["item_id"])
    assert "error" in out and status(app, hidden["item_id"])["status"] == "new"
    assert status(app, visible["item_id"])["status"] == "new"
