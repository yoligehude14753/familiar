# 接过来的目标停在最后一步（T-079，last_step.py，接口 proto/CONTRACT.md goals.last_step）：
# 接过来的目标 loop_finish 交出四样 → loop 停在「等你定」（reason=last_step，目标仍 active，让出同时在做的名额），主聊天一张差一步的卡；
# 「替我做最后一步」= 确认：最后一步进主聊天照做，卡上写了的对外动作不再出审批卡，目标结束（completed）；「不要」= 目标结束（retired），不记成拒绝范围；
# 卡、目标页（goals.last_step）、聊天里回都走同一条路；老数据（reason=done）从时间线拆出四行，点了才补卡；自己建的目标、说不出最后一步的照旧。
# 假模型、不跑真 loop 圈（直接调 _decide），时间只用 now()。
from __future__ import annotations

import asyncio

from _switches import mail_send_on  # noqa: F401  message.use 发邮件归「发邮件」模块（默认关）

import pytest
from conftest import tool_call
from test_proactive_card_run import click_the_card
from test_proactive_exits import daytime  # noqa: F401  白天：卡直接进主聊天

from pam.mem import last_step as L
from pam.mem.history_loop import ORIGIN
from pam.tasking.loops import Round
from pam.entry.rpc import Rpc

FOUR = dict(did="导出改成 CSV，加了测试", where="工作区 exports/ 目录", step="给 bob@example.com 发消息：导出功能做好了", effect="你收到后就能用新导出")
TEXTS = dict(button="把导出发给 Bob", no="先放着")  # 两个按钮的字是模型交出最后一步时写的（loop_finish 的 button / no），代码里没有兜底字


def handoff_goal(app, title="给记账小工具补导出", **meta):
    gid = app.goals.create(title)["goal_id"]
    app.loops.start(gid, done_when="只差最后一步", origin=ORIGIN, first="7d", meta={"project": "/p/bookkeeping", "tool": "Claude Code", **meta})
    return gid


def finish(app, gid, result="做到只差最后一步", **four):
    rnd = Round(app.loops, gid, "lrun_t", "manual")
    rnd.finish(result, four)
    app.loops._decide(gid, rnd, "succeeded", "", None)


def goal(app, gid):
    return app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))


def view(app, gid):
    return app.loops.view(goal(app, gid))


def card_of(app, gid):
    return app.db.one("SELECT * FROM proactive_exits WHERE goal_id=? AND kind=?", (gid, L.KIND))


async def turn_done(app, iid):
    for _ in range(200):
        r = app.db.one("SELECT run_refs FROM proactive_exits WHERE item_id=?", (iid,))
        if '"_turn"' in (r["run_refs"] or ""):
            return
        await asyncio.sleep(0.05)
    raise AssertionError("回合没收尾")


@pytest.mark.parametrize("lang, clause", [("zh", "产物在"), ("en", "output at")])
def test_last_step_location_is_optional(app, lang, clause):
    app.cfg.language = lang
    goal = {"title": "Export"}
    text = L._do(app, goal, {"step": "Send", "where": " "})
    assert "Send" in text and "Export" in text and clause not in text and "—" not in text
    assert clause + " out/" in L._do(app, goal, {"step": "Send", "where": "out/"})


def test_parse_four_lines_and_fallback():
    p = L.parse("做了什么：导出改成 CSV\n加了测试\n产物在哪: exports/\n- 最后一步：合并到主分支\n点了（或照做了）会发生什么：下次打包带上")
    assert p == {"did": "导出改成 CSV 加了测试", "where": "exports/", "step": "合并到主分支", "effect": "下次打包带上"}
    assert L.parse("就是做完了") == {"did": "就是做完了"}
    # 工具给了的字段优先，没给的从 result 拆
    assert L.fields("最后一步：合并", {"did": "做了 A", "step": ""}) == {"did": "做了 A", "step": "合并"}


def test_last_step_buttons_only_when_model_wrote_them(app):
    """模型没写 button / no：卡上没有按钮（库里是空串、读出来的次要按钮也没有），目标页视图里也是空；动作还在（点不到按钮，但接口和聊天里照样能定）。"""
    gid = handoff_goal(app)
    finish(app, gid, **FOUR)
    c = card_of(app, gid)
    assert c["button_label"] == "" and not c["dismiss_label"] and c["button_action"] == "confirm"
    out = app.proactive_exits.get(c["item_id"])
    assert out["button"] == {"label": "", "action": "confirm"} and out["dismiss"] is None
    ls = view(app, gid)["last_step"]
    assert ls["button"] == "" and ls["no"] == ""
    only_no = handoff_goal(app, "只写了不要")
    finish(app, only_no, **FOUR, no="先放着")  # 只写了次要按钮：没有肯定项，卡上也不单独出
    assert app.proactive_exits.get(card_of(app, only_no)["item_id"])["dismiss"] is None


def test_hand_over_waits_for_you_with_card(app):
    gid = handoff_goal(app)
    assert gid in [g["goal_id"] for g in app.loops.handoffs()]
    finish(app, gid, **FOUR, **TEXTS)
    g = goal(app, gid)
    assert (g["loop"], g["loop_reason"], g["status"]) == ("finished", "last_step", "active")  # 等你定：不是「做到了」，目标还在
    assert gid not in [x["goal_id"] for x in app.loops.handoffs()]  # 让出同时在做的名额
    v = view(app, gid)
    ls = v["last_step"]
    assert ls["state"] == "waiting" and ls["step"] == FOUR["step"] and ls["where"] == FOUR["where"] and ls["item_id"]
    assert ls["button"] == TEXTS["button"] and ls["no"] == TEXTS["no"]  # 目标页两个按钮的字也是模型写的
    assert v["handoff"]["tool"] == "Claude Code" and v["handoff"]["project"] == "bookkeeping"
    c = card_of(app, gid)
    assert c["exit"] == "one_step" and c["button_label"] == TEXTS["button"] and c["dismiss_label"] == TEXTS["no"] and c["button_action"] == "confirm"
    assert c["did"] == "做到只差最后一步"  # 卡上是对他说的那一两句（loop_finish 的 result）；四样留在目标页（上面的 ls）和时间线
    assert c["why"].startswith("来自：跟上你在做的事 · Claude Code · ")  # 哪项功能、从哪个工具接过来的、什么时候
    assert FOUR["step"] in c["do"] and c["message_id"]  # 进了主聊天
    msg = app.db.one("SELECT content FROM messages WHERE message_id=?", (c["message_id"],))["content"]
    assert "备好了" not in msg and c["did"] in msg and "做了什么：" not in msg
    ups = [u["title"] for u in app.goals.recent_updates(gid, 5)]
    assert "做到只差最后一步，等你定" in ups and "说已经做完了，待确认" not in ups


async def test_take_last_step_runs_without_second_card_and_ends_goal(app, fake_llm):
    gid = handoff_goal(app)
    finish(app, gid, **FOUR)
    fake_llm.push(tool_call("message.use", action="send", to="bob@example.com", subject="", body="导出功能做好了"))
    shown = view(app, gid)["last_step"]  # 目标详情里那张卡的这一版
    assert shown["card_revision"] == 1 and shown["action_snapshot"]
    r = await Rpc(app, background=lambda c: None).call(
        "goals.last_step", {"goal_id": gid, "action": "do", "item_id": shown["item_id"], "card_revision": shown["card_revision"],
                            "request_id": "goal-do-1"}, None)
    assert r["accepted"] and r["attempt_id"] and r["session_id"] == app.session_store.main_session_id() and r["item"]["status"] == "acted"
    iid = card_of(app, gid)["item_id"]
    assert app.proactive_exits.attempt_snapshot(r["attempt_id"])["instruction"] == shown["action_snapshot"]["instruction"]
    await click_the_card(app, fake_llm, tool_call("message.use", action="send", to="bob@example.com", subject="", body="导出功能做好了"), "发好了。")
    await turn_done(app, iid)
    assert not app.sentinel.list("pending")
    assert app.proactive_exits.get(iid)["progress"]["label"] == "办成了"
    g = goal(app, gid)
    assert g["status"] == "completed"  # 点了就结束，不挂进行中
    ls = view(app, gid)["last_step"]
    assert ls["state"] == "taken" and ls["progress"]["state"] == "done"
    assert "你让我替你做最后一步" in [u["title"] for u in app.goals.recent_updates(gid, 5)]
    with pytest.raises(ValueError):  # 定过了：不能反过来说不要
        await L.act(app, gid, "no")
    again = await L.act(app, gid, "do", item_id=iid, card_revision=1, request_id="goal-do-2")  # 办成了的再点不再做一遍
    assert again["item"]["progress"]["state"] == "done" and not again["accepted"] and "session_id" not in again


async def test_no_ends_goal_without_boundary(app, monkeypatch):
    gid = handoff_goal(app)
    finish(app, gid, **FOUR)
    iid = card_of(app, gid)["item_id"]
    declined = []
    monkeypatch.setattr(app.proactive.events, "decline", lambda **kw: declined.append(kw), raising=False)
    await app.proactive_exits.act(iid, "no")  # 卡上点「不要」和目标页同一条路
    assert goal(app, gid)["status"] == "retired" and view(app, gid)["last_step"]["state"] == "declined"
    assert not declined  # 不是「近期不要再提」的拒绝范围
    from pam.mem import history_loop as H

    assert H._norm("给记账小工具补导出") in H._dropped(app)  # 同一件事不再拉进来


def test_own_goals_and_no_step_unchanged(app):
    mine = app.goals.create("学会做菜")["goal_id"]
    app.loops.start(mine, done_when="会做 5 道", first="7d")
    finish(app, mine, **FOUR)
    assert goal(app, mine)["loop_reason"] == "done" and view(app, mine)["last_step"] is None  # 自己的目标照旧
    gid = handoff_goal(app)
    finish(app, gid, result="确定做不成：原项目删了")
    assert goal(app, gid)["loop_reason"] == "done" and not card_of(app, gid)  # 说不出最后一步：照旧把结果发给他


def test_card_posts_even_when_proactive_module_off(app, monkeypatch):
    real = app.modules.enabled
    monkeypatch.setattr(app.modules, "enabled", lambda k: False if k == "proactive" else real(k))
    gid = handoff_goal(app)
    finish(app, gid, **FOUR)
    assert card_of(app, gid) and view(app, gid)["last_step"]["item_id"]


def told_notice(app, gid):
    from pam.mem import history_loop as H

    H._tell(app, app.goals._row(gid), {"tool": "Claude Code"})
    return app.db.one("SELECT * FROM proactive_exits WHERE goal_id=? AND kind=?", (gid, L.HANDOFF_NOTICE_KIND))


def test_hand_over_rewrites_the_handoff_notice_with_the_follow_up(app):
    """接手时那张「跟上你在做的事」通知卡有了下文：交出最后一步时原地改「做了」那一行（升版本、不另出一张），定了之后收起、「撤销」不再能点。"""
    gid = handoff_goal(app)
    notice = told_notice(app, gid)
    assert notice and notice["status"] == "new" and notice["button_action"] == "undo"
    finish(app, gid, **FOUR, **TEXTS)
    after = app.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (notice["item_id"],))
    assert after["did"].startswith("做到只差最后一步了，等你定") and FOUR["step"] in after["did"]
    assert after["card_revision"] == notice["card_revision"] + 1 and after["message_id"] == notice["message_id"]
    assert after["status"] == "new"
    assert len(app.db.all("SELECT 1 FROM proactive_exits WHERE goal_id=? AND kind=?", (gid, L.HANDOFF_NOTICE_KIND))) == 1
    shown = app.proactive_exits.get(notice["item_id"])
    assert shown["did"] == after["did"] and shown["goal_id"] == gid  # 端上拿到的就是新的一行，标签点了去这个目标

    assert shown["button"] == {"label": TEXTS["button"], "action": "confirm"} and shown["dismiss"]["label"] == TEXTS["no"]
    assert after["action_snapshot"] and FOUR["step"] in after["do"]

    finish_again = after["card_revision"]
    L._follow_up_notice(app, app.goals._row(gid), L.pending(app, app.loops._row(gid)))  # 同一个下文再来一次：不升版本
    assert app.db.one("SELECT card_revision FROM proactive_exits WHERE item_id=?", (notice["item_id"],))["card_revision"] == finish_again

    L.taken(app, card_of(app, gid)["item_id"], accepted=False)
    assert app.proactive_exits.get(notice["item_id"])["status"] == "declined"  # 卡上已是这一步的两个按钮：记成他定的那一样


def test_hand_over_without_button_keeps_undo_and_expires_later(app):
    """这条规则之前交出的（没写 button）：只改字、按钮还是「撤销」；定了之后记过期。"""
    gid = handoff_goal(app)
    notice = told_notice(app, gid)
    finish(app, gid, **FOUR)
    after = app.proactive_exits.get(notice["item_id"])
    assert "做到只差最后一步了" in after["did"] and after["button"]["action"] == "undo"
    L.taken(app, card_of(app, gid)["item_id"], accepted=True)
    assert app.proactive_exits.get(notice["item_id"])["status"] == "expired"


def test_rewrite_skips_deleted_and_handled_notices(app):
    """他删掉的、已经点过「撤销」的通知卡不再改。"""
    gid = handoff_goal(app)
    notice = told_notice(app, gid)
    with app.db.write() as c:
        c.execute("DELETE FROM messages WHERE message_id=?", (notice["message_id"],))
    finish(app, gid, **FOUR, **TEXTS)
    kept = app.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (notice["item_id"],))
    assert kept["card_revision"] == notice["card_revision"] and kept["button_action"] == "undo"


async def test_notice_buttons_decide_the_same_last_step(app):
    """通知卡上回写的「去做」：认领落在最后一步那张卡上（只做一次），两张卡一起收起；版本对不上回 stale_card；同一 request_id 重传取回原回执。"""
    gid = handoff_goal(app)
    notice = told_notice(app, gid)
    finish(app, gid, **FOUR, **TEXTS)
    shown = app.proactive_exits.get(notice["item_id"])
    exits = app.proactive_exits
    with pytest.raises(ValueError, match="更新 App"):
        await exits.act(notice["item_id"], "confirm")
    stale = await exits.act(notice["item_id"], "confirm", card_revision=shown["card_revision"] - 1, request_id="n-stale")
    assert stale["accepted"] is False and stale["reason"] == "stale_card"
    ok = await exits.act(notice["item_id"], "confirm", card_revision=shown["card_revision"], request_id="n-do")
    assert ok["accepted"] and ok["item"]["item_id"] == notice["item_id"]
    last_card = card_of(app, gid)
    assert last_card["status"] == "acted" and ok["attempt_id"] == last_card["active_attempt_id"]
    assert exits.get(notice["item_id"])["status"] == "acted"
    again = await exits.act(notice["item_id"], "confirm", card_revision=shown["card_revision"], request_id="n-do")
    assert again["attempt_id"] == ok["attempt_id"]
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_action_attempts WHERE item_id=?", (last_card["item_id"],))["n"] == 1


async def test_notice_no_retires_the_goal(app):
    gid = handoff_goal(app)
    notice = told_notice(app, gid)
    finish(app, gid, **FOUR, **TEXTS)
    out = await app.proactive_exits.act(notice["item_id"], "no")
    assert out["item"]["status"] == "declined"
    assert goal(app, gid)["status"] == "retired" and card_of(app, gid)["status"] == "declined"


def test_held_hand_over_still_rewrites_the_notice(app, monkeypatch):
    """要他回应的已经挂满、这一步先攒着：通知卡照样写上下文（目标页能点这一步）。"""
    monkeypatch.setattr(L, "room", lambda app: 0)
    gid = handoff_goal(app)
    notice = told_notice(app, gid)
    finish(app, gid, **FOUR, **TEXTS)
    assert not card_of(app, gid)
    assert "做到只差最后一步了" in app.proactive_exits.get(notice["item_id"])["did"]


async def test_loop_finish_handing_over_the_last_step_requires_a_button(app):
    """接过来的目标交出最后一步必须写 button（卡上唯一可点的入口）：没写就退回工具错误、这一圈不收尾；写了照常交出。自己的目标不受这条限。"""
    from types import SimpleNamespace

    from pam.tools.goal import _loop_finish

    gid = handoff_goal(app)
    rnd = Round(app.loops, gid, "lrun_btn", "manual")
    app.loops.rounds[gid] = rnd
    ctx = SimpleNamespace(audience="worker", goal_id=gid)
    try:
        refused = await _loop_finish(app, ctx, {"result": "做到只差最后一步", "did": FOUR["did"], "where": FOUR["where"],
                                                "last_step": FOUR["step"], "effect": FOUR["effect"]})
        assert "button" in refused["error"] and rnd.finish_reason is None
        parsed_step = await _loop_finish(app, ctx, {"result": "最后一步是什么：合并到主分支"})
        assert "button" in parsed_step["error"] and rnd.finish_reason is None  # 最后一步写在 result 里也算交出
        ok = await _loop_finish(app, ctx, {"result": "做到只差最后一步", "last_step": FOUR["step"], "button": TEXTS["button"]})
        assert ok["finishing"] and rnd.last_step["button"] == TEXTS["button"]
    finally:
        app.loops.rounds.pop(gid, None)

    mine = app.goals.create("学会做菜")["goal_id"]
    app.loops.start(mine, done_when="会做 5 道", first="7d")
    own_round = Round(app.loops, mine, "lrun_own", "manual")
    app.loops.rounds[mine] = own_round
    try:
        done = await _loop_finish(app, SimpleNamespace(audience="worker", goal_id=mine), {"result": "会做 5 道了", "last_step": "尝一口"})
        assert done["finishing"]
    finally:
        app.loops.rounds.pop(mine, None)


async def test_goal_page_do_needs_the_shown_revision_and_runs_from_the_attempt_snapshot(app):
    gid = handoff_goal(app)
    finish(app, gid, **FOUR)
    rpc = Rpc(app, background=lambda c: None)
    shown = view(app, gid)["last_step"]
    with pytest.raises(Exception, match="更新 App"):  # 旧端只带 goal_id + action：不执行
        await rpc.call("goals.last_step", {"goal_id": gid, "action": "do"}, None)
    assert app.proactive_exits.get(shown["item_id"])["status"] == "new"
    with pytest.raises(Exception, match="不是这张卡"):
        await rpc.call("goals.last_step", {"goal_id": gid, "action": "do", "item_id": "pci_other", "card_revision": 1, "request_id": "x"}, None)
    r = await rpc.call("goals.last_step", {"goal_id": gid, "action": "do", "item_id": shown["item_id"],
                                           "card_revision": shown["card_revision"], "request_id": "goal-do"}, None)
    attempt = app.db.one("SELECT via, snapshot FROM proactive_action_attempts WHERE attempt_id=?", (r["attempt_id"],))
    assert r["accepted"] and attempt["via"] == "click"
    assert app.proactive_exits.attempt_snapshot(r["attempt_id"])["instruction"] == shown["action_snapshot"]["instruction"]


def _hand_over_a_new_step(app, gid, step):
    """目标续上后又交出了新的一步：last_step 整份换新（新的 at）。只改状态、不碰通知卡，模拟另一台设备上还停着那张旧通知。"""
    import json

    from pam.store.db import dumps, now

    g = app.loops._row(gid)
    st = json.loads(g["loop_state"] or "{}")
    st["last_step"] = {**FOUR, **TEXTS, "step": step, "at": now() + 1000}
    with app.db.write() as c:
        c.execute("UPDATE goals SET status='active', loop='finished', loop_reason=?, loop_state=? WHERE goal_id=?", (L.REASON, dumps(st), gid))


async def test_old_notice_cannot_approve_a_step_it_never_showed(app):
    """旧通知只能定它当时显示的那一步：通知卡已收起、目标又交出新的一步后，拿旧通知（旧版本号、新 request_id）去点「去做」一律回 stale_card，不认领新那一步。"""
    gid = handoff_goal(app)
    notice = told_notice(app, gid)
    finish(app, gid, **FOUR, **TEXTS)
    shown = app.proactive_exits.get(notice["item_id"])
    L.taken(app, card_of(app, gid)["item_id"], accepted=False)
    assert app.proactive_exits.get(notice["item_id"])["status"] == "declined"

    _hand_over_a_new_step(app, gid, "给 alice@example.com 发邮件：合同改好了")
    stale = await app.proactive_exits.act(notice["item_id"], "confirm", card_revision=shown["card_revision"], request_id="old-notice-new-step")
    assert stale["accepted"] is False and stale["reason"] == "stale_card"
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_action_attempts")["n"] == 0


async def test_open_notice_is_refused_once_its_step_was_replaced(app):
    """通知卡还没收起、版本号也没变，但它绑定的那一步已经被新交出的一步换掉：点「去做」拒，点「不要」只收起这张通知、不去拒新那一步。"""
    gid = handoff_goal(app)
    notice = told_notice(app, gid)
    finish(app, gid, **FOUR, **TEXTS)
    shown = app.proactive_exits.get(notice["item_id"])
    _hand_over_a_new_step(app, gid, "给 alice@example.com 发邮件：合同改好了")

    stale = await app.proactive_exits.act(notice["item_id"], "confirm", card_revision=shown["card_revision"], request_id="replaced-step")
    assert stale["accepted"] is False and stale["reason"] == "stale_card"
    out = await app.proactive_exits.act(notice["item_id"], "no")
    assert out["item"]["status"] == "declined"
    assert goal(app, gid)["status"] == "active" and L.pending(app, app.loops._row(gid))["step"].startswith("给 alice")


async def test_notice_without_a_step_binding_is_treated_as_stale(app):
    """这一版之前改写的通知卡没记绑定：认不出它代理的是哪一步，按过期处理。"""
    import json

    from pam.store.db import dumps

    gid = handoff_goal(app)
    notice = told_notice(app, gid)
    finish(app, gid, **FOUR, **TEXTS)
    row = app.db.one("SELECT payload, card_revision FROM proactive_exits WHERE item_id=?", (notice["item_id"],))
    payload = json.loads(row["payload"])
    payload.pop(L.STEP_KEY)
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET payload=? WHERE item_id=?", (dumps(payload), notice["item_id"]))
    stale = await app.proactive_exits.act(notice["item_id"], "confirm", card_revision=row["card_revision"], request_id="legacy-notice")
    assert stale["accepted"] is False and stale["reason"] == "stale_card"


async def test_goal_page_do_without_item_id_is_refused_even_with_a_matching_revision(app):
    """goals.last_step 的 do 只带 goal_id + card_revision、不带 item_id：认不出他看的是哪张卡（每一步一张新卡、版本都从 1 起），
    不能按 goal_id 现取「现在等着的那一步」去执行。"""
    gid = handoff_goal(app)
    finish(app, gid, **FOUR)
    rpc = Rpc(app, background=lambda c: None)
    shown = view(app, gid)["last_step"]
    with pytest.raises(Exception, match="更新 App"):
        await rpc.call("goals.last_step", {"goal_id": gid, "action": "do", "card_revision": shown["card_revision"], "request_id": "no-item"}, None)
    assert app.proactive_exits.get(shown["item_id"])["status"] == "new"
    assert not app.db.one("SELECT 1 AS x FROM proactive_action_requests WHERE request_id='no-item'")
