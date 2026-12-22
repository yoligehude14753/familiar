# CORE-EVIDENCE-NAV-SHALLOW-6F §五-C1：has_unvisited_detail 的消费方。
# 6F 的 23 条「停列表页」里 8 条停留屏 has_unvisited_detail=true、next 直指目标屏，模型照样交回——
# 因为这个信号以前只躺在返回体里，全仓没有一处读它做闸门。这里测的就是那道闸：
#   收尾态（做完了 / 只看到这些）+ 这一屏还有没点过的往下入口 → business_status=incomplete + must_visit + note；
#   点过之后 / 没有未访问入口 → 一个字段都不加（纯增量，status / kind 原值保留）；
#   同一 session 里同一屏同一批 must_visit 第 3 次原样交回 → stuck_hint（计数在 session_state 熔断那份 scope 里）。
# 控件表照真实素材的形状抄（orders/pdd-order-list：整屏只有一条「已签收 → 订单详情」），代码里没有任何 App / 用例专属判断。
# 用法：core/.venv/bin/python -m pytest core/tests/test_hud_consumed.py
from __future__ import annotations

from pam.base import toolresult
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.phone import phone_use
from pam.phone import session_state as nav

SESSION = "main_hud_consumed"
PAGE = "orders/pdd-order-list"
DETAIL = "orders/pdd-order-detail"

# orders/pdd-order-list：整屏只有一条可点（已签收 → 订单详情），素材里标 details.effect=read。
LIST_ONE = [{"id": "open-order-detail", "label": "仟禧宠宠物用品 已签收", "action": "tap",
             "details": {"effect": "read"}, "next_screen_id": DETAIL}]
# 只剩返回键：回上一级，不是「还有详情没展开」。
BACK_ONLY = [{"id": "back", "label": "返回", "action": "back", "next_screen_id": PAGE}]
# 提交类控件：会对外落地，但不换屏，不算「还没展开的入口」。
COMMIT_ONLY = [{"id": "submit", "label": "提交订单", "action": "tap", "next_screen_id": PAGE}]
# 滚动：正文在折叠线以下（6F 的 feishu/approval-detail），滑一下才出来 —— 也算「还没展开的入口」。
SCROLL_ONLY = [{"id": "scroll-detail", "label": "向上滑动看更多", "action": "scroll", "next_screen_id": PAGE}]
CONSUMER_KEYS = ("business_status", "must_visit", "stuck_hint")


def _finished(run_id: str = "prun_hud_1", *, controls=LIST_ONE, outcome: str = "done") -> phone_use.Run:
    """一件收完的手机任务：停在某一屏（默认订单列表），结果 kind 由 outcome 定（done / failed → not_done）。"""
    run = phone_use.Run(token="t_hud", run_id=run_id, node_id="phone-1", goal="看这单的物流",
                        ctx=ToolContext(session_id=SESSION, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                        message_id=None, params={})
    if controls is not None:  # None = 这一件连屏事实都没上报（和 _view_body 的纯增量判据同一个入口）
        phone_use.note_screen(run, app_name="拼多多", page=PAGE, controls=controls)
    run.phase = phone_use.ENDED
    run.result = {"ok": outcome == "done", "outcome": outcome, "answer": "看完了", "message": "只看到这些"}
    return run


# ---------- ① 列表页有未访问 navigate + 结果 finished → incomplete，must_visit 列出那个控件 ----------
def test_finished_on_a_list_with_unvisited_entry_is_incomplete():
    nav.reset(SESSION)
    v = phone_use._view_body(_finished())
    assert v["status"] == "finished" and v["kind"] == "done"      # 老键原值保留（纯增量，不破坏老调用方）
    assert v["has_unvisited_detail"] is True
    assert v["business_status"] == "incomplete"
    assert v["must_visit"] == [{"label": "仟禧宠宠物用品 已签收", "id": "open-order-detail", "next": DETAIL}]
    assert "1 个没展开的入口" in v["note"] and "must_visit" in v["note"]
    assert "stuck_hint" not in v                                  # 第一次只是如实标，不催


def test_not_done_on_a_list_with_unvisited_entry_is_incomplete_too():
    """「只看到这些」也是收尾结论：没做成 + 屏上还有入口，同样不能据此下结论。"""
    nav.reset(SESSION)
    v = phone_use._view_body(_finished(outcome="failed"))
    assert v["status"] == "finished" and v["kind"] == "not_done"
    assert v["business_status"] == "incomplete" and [m["label"] for m in v["must_visit"]] == ["仟禧宠宠物用品 已签收"]


# ---------- ② 点过之后 → 结论成立（不再报 incomplete） ----------
def test_after_the_entry_is_tapped_the_conclusion_stands():
    nav.reset(SESSION)
    run = _finished()
    assert phone_use._view_body(run)["business_status"] == "incomplete"   # 先看一眼：这一屏记进导航历史
    assert nav.tap(run.session_id, PAGE, "仟禧宠宠物用品 已签收", scope=run.run_id) == (True, None)
    v = phone_use._view_body(run)
    assert v["has_unvisited_detail"] is False
    assert [c["visited"] for c in v["actionable_controls"]] == [True]
    assert v.get("business_status", "complete") == "complete"             # 不写 = 结论成立（同 ④ 的纯增量口径）
    assert not any(k in v for k in CONSUMER_KEYS)


# ---------- ③ 同一 session 第三次 incomplete 且 must_visit 未变 → stuck_hint ----------
def test_third_incomplete_with_unchanged_must_visit_carries_stuck_hint():
    nav.reset(SESSION)
    views = [phone_use._view_body(_finished(f"prun_hud_{i}")) for i in (1, 2, 3)]
    assert all(v["business_status"] == "incomplete" for v in views)
    assert [v["must_visit"] for v in views] == [views[0]["must_visit"]] * 3   # 一批入口一个字没变
    assert "stuck_hint" not in views[0] and "stuck_hint" not in views[1]
    assert views[2]["stuck_hint"].startswith("STUCK_HINT")
    assert "第 3 次" in views[2]["stuck_hint"] and "must_visit" in views[2]["stuck_hint"]


def test_repeated_views_of_the_same_run_do_not_inflate_the_count():
    """同一件任务被反复 status 看一眼不算「又交回一次」：epoch 是 run_id，和 observe 的缓存同一条口径。"""
    nav.reset(SESSION)
    run = _finished("prun_hud_same")
    for _ in range(5):
        assert "stuck_hint" not in phone_use._view_body(run)
    nav.reset(SESSION)  # 换一段干净历史：数的是「第几次交回」，不是「看了几次」
    assert "stuck_hint" not in phone_use._view_body(_finished("prun_hud_a"))
    assert "stuck_hint" not in phone_use._view_body(_finished("prun_hud_b"))
    assert "stuck_hint" in phone_use._view_body(_finished("prun_hud_c"))


def test_changed_must_visit_restarts_the_count():
    """入口换了一批（列表刷新 / 多点出来一条）就从 1 重新数：那是新的入口，不是原地不动。"""
    nav.reset(SESSION)
    for i in (1, 2, 3):
        phone_use._view_body(_finished(f"prun_hud_{i}"))
    wider = LIST_ONE + [{"id": "open-order-2", "label": "待发货", "action": "tap", "next_screen_id": "orders/pdd-order-pending"}]
    v = phone_use._view_body(_finished("prun_hud_wider", controls=wider))
    assert v["business_status"] == "incomplete" and len(v["must_visit"]) == 2
    assert "stuck_hint" not in v


# ---------- ④ 无未访问 navigate 时这些字段一个都不出现（纯增量） ----------
def test_no_unvisited_entry_adds_no_consumer_field():
    nav.reset(SESSION)
    bare = _finished("prun_hud_bare", controls=None)  # 连屏事实都没有：回包与改动前逐字一样
    keys = set(phone_use._view_body(bare))
    assert keys == {"run_id", "status", "ok", "outcome", "answer", "message", "kind", "kind_label"}

    for controls in (BACK_ONLY, COMMIT_ONLY):        # 只有返回键 / 只有提交类控件：没有可点进去的入口
        v = phone_use._view_body(_finished("prun_hud_none", controls=controls))
        assert v["has_unvisited_detail"] is False
        assert not any(k in v for k in CONSUMER_KEYS)
        assert v["status"] == "finished" and v["kind"] == "done"


def test_pending_states_are_not_concluded():
    """还在等用户选 / 批 / 亲手做（kind=choose）不算收尾结论：不写 incomplete，也不催 must_visit。"""
    nav.reset(SESSION)
    run = _finished("prun_hud_ask")
    run.result = {"ok": True, "outcome": "needs_user", "question": "选哪一条？", "options": ["A", "B"]}
    v = phone_use._view_body(run)
    assert v["kind"] == "choose" and v["has_unvisited_detail"] is True
    assert not any(k in v for k in CONSUMER_KEYS)


def test_scroll_counted_as_an_unexpanded_entry():
    """has_unvisited_detail 因滚动为 true 时（session_state 把 scroll 算进 open_detail），must_visit 里必须有它：
    两边口径不一致就等于给了一个点不动的闸（6F 的「向上滑动看更多」正文在折叠线以下）。"""
    nav.reset(SESSION)
    v = phone_use._view_body(_finished("prun_hud_scroll", controls=SCROLL_ONLY))
    assert v["has_unvisited_detail"] is True
    assert v["business_status"] == "incomplete"
    assert [(m["label"], m["id"]) for m in v["must_visit"]] == [("向上滑动看更多", "scroll-detail")]


# ---------- ⑤ 封章层不许把这个结论盖掉（唯一出口 seal → stamp） ----------
def test_seal_keeps_the_incomplete_conclusion():
    """工具结果唯一封章处（base/toolresult 的 seal → stamp 会重写 business_status）必须让这一句活下来：
    否则模型读到的又变成 succeeded / unknown，「没点就交回」在回包里就看不出来了。
    信封自己的六态不动（冻结接口）：normalize 读回时按 partial 算，所以这一态不会被判成失败 / 成功。"""
    nav.reset(SESSION)
    v = phone_use._view_body(_finished())
    sealed = toolresult.seal("phone.use", v)
    assert sealed["business_status"] == "incomplete" and sealed["must_visit"]
    assert "没展开的入口" in sealed["business_note"]                    # note 同时进了 business_note
    assert toolresult.failed(sealed) is False                           # 不是失败：点按真的发生了
    assert toolresult.normalize("phone.use", sealed).business_status == toolresult.PARTIAL  # 幂等：读回按 partial
    assert toolresult.INCOMPLETE not in toolresult.STATUSES             # 六态冻结接口没被扩成七态
