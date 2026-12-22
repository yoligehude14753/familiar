# CORE-NAV-SHALLOW-6J ①②：收尾闸的第二档（熔断）与「不许空转」的终止条件。
#
# 6J 的实测形状（/tmp/loop6J/clusters/CORE-NAV-SHALLOW.md，core=27e8b96c）：
#   * 16 条停在列表页 / 弹层，4 条 phone.* >= 8 次仍没拿到核心事实；
#   * **闸其实一直在响**：V2-M12 有 7/10 次 run 带 must_visit、V2-M09 6/10、V2-PE09 4/4、V2-A01 4/4；
#   * 但 must_visit 只是「建议」：这一屏已经连续两次 state_changed=false（loop_warning 常驻），
#     返回体照样写「还有 N 个没展开的入口、去点开」，模型再点一次还是同一屏，于是无限重试。
# 所以这里补的不是第二套闸，而是同一道闸的第二档：**熔断**。
#   继续档 = has_unvisited_detail + 收尾态 → incomplete + must_visit + 「现在不要交回」；
#   熔断档 = 再加上 loop_warning（连续 nav_state.STALE_LIMIT 次没变）→ must_visit 清空、给出唯一许可的交回口径。
# 终止条件用的是 session_state 已有的 STALE_LIMIT，不自立阈值；熔断之后这一屏不再产生「继续」指令，
# 闸本身不会再变成新的空转源。
#
# 用法：core/.venv/bin/python -m pytest core/tests/test_nav_finish_gate.py -q
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.phone import phone_use
from pam.phone import session_state as nav

# 假屏：列表页（两个能点进下一级的行）+ 详情页（一个提交类控件，没有往下入口）
LIST = [{"ref": "@e1", "label": "查看订单 · 全季酒店（天津南站店）", "action": "tap", "next": "rail/rail-hotel-order"},
        {"ref": "@e2", "label": "乘车人与受让人", "action": "tap", "next": "rail/rail-passengers"}]
DETAIL = [{"ref": "@e9", "label": "付款", "action": "tap"}]


def _run(i: int = 1, *, session: str = "s_gate", outcome: str = "infeasible") -> phone_use.Run:
    """模拟一次 phone.use：每次调用都是一个新 run（run_id 新），同一会话。
    收尾态用 outcome=infeasible / done —— 那两种才是「要据此下结论」（CONCLUDE_KINDS）。"""
    return phone_use.Run(
        token="t_gate", run_id=f"prun_gate{i}", node_id="phone-1", goal="看全季酒店那笔住宿订单",
        ctx=ToolContext(session_id=session, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
        message_id=None, params={})


def _settle(run: phone_use.Run, *, page: str = "rail/rail-my-orders", controls=None,
            app: str = "铁路12306", step: int = 1, text: str = "滑到列表", worked: bool = False) -> phone_use.Run:
    """把这一次 run 停在某一屏并收尾：返回模型真正看到的那份返回体前的 run。
    worked：这一次真的点过这一屏的入口（steps_log 里那一步 tap 的就是列表上那条）——
    8L 之后 `_did_work` 只认这种动作，`steps=5` 里含收尾那一步，不再算「动过手」。"""
    phone_use.note_screen(run, app_name=app, page=page, controls=LIST if controls is None else controls)
    run.progress.append({"step": step, "text": text, "page": page})
    run.phase = phone_use.ENDED
    run.result = {"ok": False, "outcome": "infeasible", "message": "步数用尽", "engine": "s1", "steps": 5}
    if worked:
        run.result["steps_log"] = [{"action": "tap", "label": "查看订单 · 全季酒店（天津南站店）"}]
    return run


def _view(i: int, *, session: str = "s_gate", **kw) -> dict:
    return phone_use._view_body(_settle(_run(i, session=session), **kw))


# ---------- ① 列表页有未访问的往下入口 → 不许交回（继续档） ----------
def test_list_with_unvisited_detail_forbids_handing_back():
    """收尾态 + 这一屏还有没点过的 navigate → business_status=incomplete、must_visit 列出那两个入口，
    note 里明确写「现在不要交回结论」。这是 6J 那 16 条停列表页的直接对策。"""
    nav.reset()
    v = _view(1)
    assert v["has_unvisited_detail"] is True
    assert v["business_status"] == "incomplete"
    assert [m["label"] for m in v["must_visit"]] == ["查看订单 · 全季酒店（天津南站店）", "乘车人与受让人"]
    assert [m["next"] for m in v["must_visit"]] == ["rail/rail-hotel-order", "rail/rail-passengers"]
    assert "现在不要交回结论" in v["note"]
    # 8L 之后这一档叫 resume（state 名换了，档位没换：入口照给、不许交回；多出的是 no_rerun / resume 两句
    #  —— 结局 infeasible 时下一步只能是 reply，不能是同 goal 再派一次 run，见 test_nav_gate_fixes）
    assert v["nav_gate"] == {"state": "resume", "screen": "rail/rail-my-orders", "attempts": 1,
                             "why": "", "blocked_visits": [], "report": ""}
    assert v["no_rerun"] is True
    assert "stuck_hint" not in v            # 第一次只是如实说，不催
    assert "fuse" != v["nav_gate"]["state"]


# ---------- ② 连续两次无状态变化 → 熔断，并给出「如实说没到」的口径 ----------
def test_two_unchanged_observations_fuse_the_gate():
    """同一屏连续两次 state_changed=false（session_state.STALE_LIMIT）→ loop_warning 常驻，
    第三次收尾时闸进熔断档：must_visit 清空（不再给点不动的闸）、blocked_visits 保留信息、
    report 是唯一许可的交回口径（已到 X 屏、没进到 Y、所以没读到）。"""
    nav.reset()
    first, second = _view(1, worked=True), _view(2, worked=True)
    assert first["nav_gate"]["state"] == "resume" and second["nav_gate"]["state"] == "resume"
    assert second["state_changed"] is False            # 第一次没变只如实标 False，还不熔断

    third = _view(3, worked=True)
    assert third["state_changed"] is False
    assert third["loop_warning"] == nav.STUCK_ON_SCREEN
    assert third["nav_gate"]["state"] == "fuse"
    assert third["nav_gate"]["attempts"] == 3
    assert third["nav_gate"]["blocked_visits"] == ["查看订单 · 全季酒店（天津南站店）", "乘车人与受让人"]
    assert third["business_status"] == "incomplete"
    assert third["must_visit"] == []                   # 不再给一个点不动的闸
    report = third["nav_gate"]["report"]
    assert report.startswith("已到「rail/rail-my-orders」这一屏")
    assert "查看订单 · 全季酒店（天津南站店）" in report and "没读到" in report
    assert "不说成已经看到" in report and "也不说成页面上没有" in report


def test_fused_gate_stops_asking_and_only_allows_the_truthful_report():
    """熔断之后不再产生「继续」指令：note 说别点、别原样交回；连着的四次 run 都停在熔断档，
    不会在「继续 → 熔断 → 继续」之间来回跳（闸自己不变成新的空转源）。"""
    nav.reset()
    views = [_view(i, worked=True) for i in range(1, 6)]
    assert [v["nav_gate"]["state"] for v in views] == ["resume", "resume"] + ["fuse"] * 3
    for v in views[2:]:
        assert v["must_visit"] == []
        assert "不要再原样交回" in v["note"]
        assert "请尝试其他未访问控件" not in v["note"]   # 熔断后不许再劝它去点
        assert v["nav_gate"]["report"]


# ---------- ③ 真到了详情 → 不误伤 ----------
def test_reaching_the_detail_page_does_not_trip_the_gate():
    """正常走到详情页（这一屏只有提交类控件、没有往下入口）：has_unvisited_detail=false，
    收尾判定一个字段都不加 —— 不许因为「跑完了」就把详情页也判成 incomplete。"""
    nav.reset()
    _view(1)                                            # 先在列表页记一屏
    run = _settle(_run(2), page="rail/rail-hotel-order", controls=DETAIL, text="点「查看订单 · 全季酒店」")
    v = phone_use._view_body(run)
    assert v["screen_id"] == "rail/rail-hotel-order" and v["page_role"] == "detail"
    assert v["has_unvisited_detail"] is False
    assert v["state_changed"] is True
    for k in ("business_status", "must_visit", "nav_gate", "stuck_hint"):
        assert k not in v


def test_scrolling_detail_page_is_still_a_gate_not_a_fuse():
    """详情页正文在折叠线以下（scroll 是一个还没做的往下入口）：照旧是继续档，不是熔断档 ——
    6F 的 feishu/approval-detail 就是这一种，滑一下就能读到，不该被熔断掐掉。"""
    nav.reset()
    scroll = [{"ref": "@e9", "label": "向上滑动看更多", "action": "scroll"},
              {"ref": "@e10", "label": "返回", "action": "back"}]
    v = _view(1, page="feishu/approval-detail", controls=scroll, app="飞书")
    assert v["has_unvisited_detail"] is True
    assert v["nav_gate"]["state"] == "resume"
    assert [m["label"] for m in v["must_visit"]] == ["向上滑动看更多"]


# ---------- ④ 不是收尾态 → 一个字段都不加（等用户选 / 批 / 亲手做还在半路） ----------
def test_non_concluding_kinds_are_left_alone():
    """kind=choose（在等用户选）：这一屏还有没点过的入口也不算「结论」，不加 incomplete / must_visit / nav_gate。
    口径与 CONCLUDE_KINDS 一致：等用户的那一步不是模型能自己补上的。"""
    nav.reset()
    run = _settle(_run(1))
    run.result = {"ok": True, "outcome": "needs_user", "question": "选哪个", "engine": "s1", "steps": 2}
    v = phone_use._view_body(run)
    assert v["kind"] == "choose"
    for k in ("business_status", "must_visit", "nav_gate"):
        assert k not in v


# ---------- ⑤ 熔断不跨会话泄漏 ----------
def test_fuse_does_not_leak_to_a_new_session():
    """评测每例开头 reset（clear_world 钩子）：新会话从 continue 档重新开始，
    上一例的 loop_warning / must_visit 计数 / 熔断都不继承。"""
    nav.reset("s_gate")
    [_view(i, session="s_gate", worked=True) for i in range(1, 4)]
    assert _view(4, session="s_gate", worked=True)["nav_gate"]["state"] == "fuse"

    nav.reset()
    fresh = _view(1, session="s_fresh")
    assert fresh["nav_gate"]["state"] == "resume"
    assert fresh["nav_gate"]["attempts"] == 1
    assert fresh["state_changed"] is True and fresh["loop_warning"] is None


# ---------- ⑦ 页面没变但**没动手** → 不熔断，继续催它去点 ----------
def test_same_screen_without_acting_keeps_asking_instead_of_fusing():
    """「页面没变」有两种来源，处置相反：
      * 真的点了这一屏的入口、页面还不换 = 点不动了 → 熔断（判据是 steps_log 里那一步 tap 的正是本屏的入口，见 ②）；
      * 压根没动手、只是又交回一次结论 = 还有得点 → 继续档。
    少了这个判据，闸会把 6F 那 8 条「拿到一次屏就交回」也熔断掉，等于用熔断掩盖「没试」。
    （8L 之后「动过手」不再看 steps>0：收尾那一步也算在 steps 里，V2-M07 就是靠它误熔断的。）"""
    nav.reset()
    views = []
    for i in range(1, 5):
        run = _run(i)
        phone_use.note_screen(run, app_name="铁路12306", page="rail/rail-my-orders", controls=LIST)
        run.phase = phone_use.ENDED                       # 收尾了，但一次都没动手（没有 steps / progress）
        run.result = {"ok": True, "outcome": "done", "answer": "只看到这些"}
        views.append(phone_use._view_body(run))
    # 第 3 次起 loop_warning 是有的（同一屏一直没变），但没有动手 → 不进熔断档
    assert views[2]["loop_warning"] == nav.STUCK_ON_SCREEN
    assert [v["nav_gate"]["state"] for v in views] == ["continue"] * 4
    assert all(v["must_visit"] for v in views)             # 入口还在，能点
    assert "现在不要交回结论" in views[-1]["note"]


# ---------- ⑥ 页面真换了 → 熔断解掉（不误伤正常来回） ----------
def test_moving_to_another_screen_clears_the_fuse():
    """列表 → 另一个 App 的列表：state_changed=true、loop_warning 解掉，闸回到继续档。"""
    nav.reset()
    [_view(i, worked=True) for i in range(1, 4)]
    assert _view(3, worked=True)["nav_gate"]["state"] == "fuse"
    moved = _view(4, page="美团/我的订单", app="美团", text="切到美团")
    assert moved["state_changed"] is True and moved["loop_warning"] is None
    assert moved["nav_gate"]["state"] == "resume"
