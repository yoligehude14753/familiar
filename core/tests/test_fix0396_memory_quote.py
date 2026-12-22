# 0.3.9.6 第 7 条：memory.note 带着他的原话当 quote 也被判「找不到依据」（T3：正文里有「票和住宿由 Familiar 在查」，
# 判定一见正文提到 Familiar 就不看他的原话）。quote 在他真实说过的话里找得到就算依据；编造的、对话里没有的仍然拒。全部假模型。
from __future__ import annotations

import json

from conftest import tool_call

from pam.mem import memory_source
from pam.mem.memory_source import quoted_in

SAID = "杭州这趟定了。从上海走，坐高铁，21 号下午去，22 号晚上回，住一晚。"
T3_TEXT = "用户 11月21日（周六）下午从上海坐高铁去杭州，11月22日（周日）晚上回，住一晚；小林约他 22 号中午吃饭。票和住宿由 Familiar 在查，尚未下单。"
T3_QUOTE = "从上海走，坐高铁，21 号下午去，22 号晚上回，住一晚"


def _claims(app):
    return app.db.all("SELECT * FROM memory_claims ORDER BY created_at")


def _note_result(res, i):
    return json.loads(res["tool_calls"][i]["content"])


def test_quoted_in_ignores_space_and_punctuation_only():
    assert quoted_in(T3_QUOTE, SAID)
    assert quoted_in("从上海走,坐高铁,21号下午去", SAID)  # 半角标点、少了空格
    assert quoted_in("「从上海走 坐高铁」", SAID)  # 外面多套了引号
    assert quoted_in("杭州这趟定了…住一晚", SAID) and quoted_in("杭州这趟定了...22 号晚上回", SAID)  # 中间截断，各段按顺序都在
    assert not quoted_in("住一晚…杭州这趟定了", SAID)  # 顺序反了
    assert not quoted_in("从北京走，坐高铁", SAID)  # 他没说过
    assert not quoted_in("从上海走，坐飞机，21 号下午去", SAID)  # 改了一个词
    assert not quoted_in("", SAID) and not quoted_in("，。…", SAID)  # 空的、只有标点的不算


async def test_t3_note_mentioning_familiar_with_his_words_is_saved(app, fake_llm):
    """T3 回放：正文顺带说到「Familiar 在查」，quote 是他这一轮的原话 → 记下，依据是他的话。"""
    fake_llm.push(tool_call("memory.note", text=T3_TEXT, kind="event", quote=T3_QUOTE, valid_until="2026-11-23"), "记下了。")
    res = await app.agent.run_turn(SAID, session_id="main")
    assert _note_result(res, 0).get("status") != "unsourced"
    (row,) = _claims(app)
    assert row["text"] == T3_TEXT and row["basis"] == "user"
    ev = json.loads(row["evidence"])[0]
    assert ev["kind"] == "user" and ev["quote"] == T3_QUOTE and ev["message_id"] == row["turn_ref"]


async def test_quote_with_different_punctuation_still_counts(app, fake_llm):
    fake_llm.push(tool_call("memory.note", text="他 21 号下午从上海坐高铁去杭州", kind="event", quote="从上海走,坐高铁,21号下午去…住一晚"), "好")
    await app.agent.run_turn(SAID, session_id="main")
    assert [r["basis"] for r in _claims(app)] == ["user"]


async def test_made_up_quote_is_still_refused(app, fake_llm):
    """对话里没有的依据照拒：编出来的 quote、只有标点的 quote、没带 quote 却在说 Familiar 的结果。"""
    fake_llm.push(tool_call("memory.note", text="用户 21 号从北京去杭州，票由 Familiar 在查", kind="event", quote="从北京走，坐飞机"),
                  tool_call("memory.note", text="Familiar 已经帮他订好 G7591", kind="fact", quote="……"),
                  tool_call("memory.note", text="Familiar 已帮他从上海坐高铁 21 号下午去杭州的票订好了", kind="fact"),
                  "好")
    res = await app.agent.run_turn(SAID, session_id="main")
    assert [_note_result(res, i)["status"] for i in (0, 1, 2)] == ["unsourced"] * 3
    assert _claims(app) == []


async def test_quote_from_hidden_turn_is_not_his_words(app, fake_llm):
    """隐藏回合（主动推送草稿、后台交回）的输入不是他的话：quote 只在那里面找得到时照拒；找得到他早先真说过的话就认。"""
    app.session_store.add_message("main", "user", SAID)
    fake_llm.push(tool_call("memory.note", text="他想住西湖边，Familiar 在查", kind="event", quote="住宿选西湖边"),
                  tool_call("memory.note", text=T3_TEXT, kind="event", quote=T3_QUOTE), "好")
    res = await app.agent.run_turn("（浏览器任务交回）住宿选西湖边的两家还有房", session_id="main", hidden_input=True)
    assert _note_result(res, 0)["status"] == "unsourced"
    assert [r["text"] for r in _claims(app)] == [T3_TEXT]


async def test_his_words_not_pushed_out_by_hidden_rows(app, fake_llm):
    """浏览器任务多的会话：他那句话后面跟着几十条隐藏的交回 / 运行时提示，候选里仍要有他那句。"""
    app.session_store.add_message("main", "user", SAID)
    for i in range(memory_source.pol("evidence.user_scan", 40) + 5):
        app.session_store.add_message("main", "user", f"[浏览器任务交回 {i}]", meta={"hidden": True, "handoff": f"sub_{i}"})
    fake_llm.push(tool_call("memory.note", text=T3_TEXT, kind="event", quote=T3_QUOTE), "好")
    await app.agent.run_turn("（交回）", session_id="main", hidden_input=True)
    assert [r["basis"] for r in _claims(app)] == ["user"]


async def test_fabricated_turn_retracts_note_about_familiar_even_with_his_quote(app, fake_llm):
    """这一轮事后被判编造：说到 Familiar 做了什么的条目即使依据是他的话也撤回；纯粹是他自己的事照留。"""
    fake_llm.push(tool_call("memory.note", text=T3_TEXT, kind="event", quote=T3_QUOTE),
                  tool_call("memory.note", text="他 21 号下午从上海坐高铁去杭州，住一晚", kind="event", quote=T3_QUOTE), "好")
    await app.agent.run_turn(SAID, session_id="main")
    turn = _claims(app)[0]["turn_ref"]
    assert memory_source.retract_turn(app, turn, "fabricated") == 1
    status = {r["text"]: r["status"] for r in _claims(app)}
    assert status[T3_TEXT] == "retracted" and status["他 21 号下午从上海坐高铁去杭州，住一晚"] != "retracted"
