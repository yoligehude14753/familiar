"""目标旁聊上下文串味（0.4.0.1）：会话绑了目标，模型要知道「这条聊天为它而开」、拿到子目标进展，「进度」这类泛词不能让别的目标抢全文名额。"""
from __future__ import annotations

Q = "这个进度怎么样了？"


def _setup(app):
    g = app.goals
    trip = g.create("11 月 21–22 日天津往返", summary="周六早上去天津，周日晚回北京", description="12306 订票")  # momentum 空
    out = g.create("去程车票", parent_id=trip["goal_id"], momentum="G1063 那单没付成，需要重订", momentum_status="behind")
    g.create("住宿", parent_id=trip["goal_id"], momentum="付款任务超时，状态不明", momentum_status="behind")
    other = g.create("浏览器验证进度组件动画", summary="Progress.tsx 复刻做到哪了",
                     description="进度动画还差什么，这件事做到一半", momentum="只剩在真实浏览器里点一遍看观感")
    sid = g.ensure_thread(trip["goal_id"])
    return trip, out, other, sid


def test_goal_thread_block_pinned_with_children(app):
    trip, out, other, sid = _setup(app)
    system, turn = app.agent.prompt.build_prompt(sid, Q, None)
    thread = app.goals.thread_item(trip["goal_id"])
    brief = app.goals.scope_brief((trip["goal_id"],), 20)
    assert thread and brief
    assert turn.index(thread) < turn.index(brief)
    assert "子目标（2 个）" in turn and "G1063 那单没付成" in turn and "付款任务超时" in turn  # momentum 空 → 子目标进展带进来
    assert "Momentum: （暂无）" not in turn.split("相关目标")[0]
    assert "# 浏览器验证进度组件动画" not in turn  # 「进度」不再抢全文名额
    assert other["title"] in turn  # 其余目标仍有一行


def test_generic_words_do_not_grab_full_text_in_main_chat(app):
    _, _, other, _ = _setup(app)
    assert app.goals.terms_for(Q) == []
    assert not app.goals.relevant(Q, limit=1)  # 多于 limit 个目标、话里没有具体词：谁也不抢
    app.goals.create("别的目标")
    app.goals.create("再一个目标")
    app.goals.create("第四个目标")
    assert app.goals.relevant(Q, limit=1) == []
    assert [g["goal_id"] for g in app.goals.relevant("组件动画怎么样了", limit=1)] == [other["goal_id"]]  # 具体词照常命中


def test_plain_side_chat_has_no_thread_block(app):
    trip, _, _, goal_sid = _setup(app)
    sid = app.session_store.new_session("side", title="闲聊")
    thread = app.goals.thread_item(trip["goal_id"])
    assert thread
    assert thread in app.agent.prompt.build_prompt(goal_sid, "你好呀", None)[1]
    assert thread not in app.agent.prompt.build_prompt(sid, "你好呀", None)[1]
