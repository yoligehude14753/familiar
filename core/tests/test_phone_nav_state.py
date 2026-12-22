# CORE-ARCH-2（familiar_v2_arch_fix_spec_20261211 §3）：phone.use 的 Navigation State Envelope 与循环熔断。
# 两边都测：session_state 的导航判定（list→detail、state_changed、重复点击、熔断阈值），
# 以及 phone_use 把它们拼进返回体的那一层（Envelope 字段恒在、纯增量、旧键一个不少）。
# 这里不涉及任何具体 App / 用例文案：控件与页名都是本文件自己写的假屏。
# 用法：core/.venv/bin/python -m pytest core/tests/test_phone_nav_state.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.phone import phone_use
from pam.phone import session_state as nav

LIST = [{"ref": "@e1", "label": "查看物流", "action": "tap", "next": "物流详情"},
        {"ref": "@e2", "label": "订单详情", "action": "tap", "next": "订单详情页"}]
DETAIL = [{"ref": "@e9", "label": "再次购买", "action": "tap"}]


def _run(**kw) -> phone_use.Run:
    base = dict(token="t_nav", run_id="prun_nav", node_id="phone-1", goal="看我的订单物流",
                ctx=ToolContext(session_id="main_nav", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                message_id=None, params={})
    run = phone_use.Run(**{**base, **kw})
    nav.reset(run.session_id)  # 每条用例从干净的历史开始（同一个 session_id 会串）
    return run


# ---------- ① list → detail 的迁移 ----------
def test_list_to_detail_migration():
    """列表页：page_role=list，有没点过的跳转控件 → has_unvisited_detail=true；点进去换到详情页 → role 变 detail、breadcrumb 多一级。"""
    run = _run()
    phone_use.note_screen(run, app_name="美团", page="订单列表", controls=LIST)
    v = phone_use._view_body(run)
    assert v["screen_id"] == "订单列表" and v["page_role"] == "list"
    assert v["has_unvisited_detail"] is True
    assert v["step_count"] == 1 and v["state_changed"] is True and v["loop_warning"] is None
    assert v["breadcrumb"] == ["订单列表"]
    assert [c["kind"] for c in v["actionable_controls"]] == ["navigate", "navigate"]
    assert [c["visited"] for c in v["actionable_controls"]] == [False, False]
    assert "订单列表" in v["observation_summary"] and "可点 2 个" in v["observation_summary"]

    assert nav.tap(run.session_id, "订单列表", "订单详情") == (True, None)
    again = phone_use._view_body(run)  # 点过之后这一屏的控件标成 visited
    assert [c["visited"] for c in again["actionable_controls"]] == [False, True]
    assert again["has_unvisited_detail"] is True  # 还剩「查看物流」没点

    run.progress.append({"step": 2, "text": "点开「订单详情」", "page": "订单列表"})
    phone_use.note_screen(run, app_name="美团", page="订单详情页", controls=DETAIL)
    vb = phone_use._view_body(run)
    assert vb["screen_id"] == "订单详情页" and vb["page_role"] == "detail"
    assert vb["breadcrumb"] == ["订单列表", "订单详情页"]
    assert vb["step_count"] == 2 and vb["state_changed"] is True and vb["loop_warning"] is None
    assert vb["has_unvisited_detail"] is False  # 详情页没有「还要往里点」的目录
    assert [c["kind"] for c in vb["actionable_controls"]] == ["commit"]  # 「再次购买」是提交类，不是跳转


# ---------- ② 连续两次 state_changed=false → loop_warning ----------
def test_state_changed_false_twice_triggers_loop_warning():
    """第一步没变只如实标 False；连续第二步没变就出 STUCK_ON_SCREEN；页面真换了就解掉。"""
    nav.reset("s_stale")
    first = nav.observe("s_stale", "订单列表", controls=LIST, step=1, action_text="滑到列表")
    assert first.state_changed is True and first.loop_warning is None
    second = nav.observe("s_stale", "订单列表", controls=LIST, step=2, action_text="滑一下")
    assert second.state_changed is False and second.loop_warning is None
    third = nav.observe("s_stale", "订单列表", controls=LIST, step=3, action_text="再滑一下")
    assert third.state_changed is False and third.loop_warning == nav.STUCK_ON_SCREEN
    assert nav.observe("s_stale", "订单列表", controls=LIST, step=4).loop_warning == nav.STUCK_ON_SCREEN  # 一直卡着就一直说
    moved = nav.observe("s_stale", "订单详情页", controls=DETAIL, step=5, action_text="点「订单详情」")
    assert moved.state_changed is True and moved.loop_warning is None and moved.step_count == 5


def test_same_action_on_unchanged_screen_marks_the_control_blocked():
    """同一屏上第二步做了同一件事（操作器的 steps 描述一字不差）= 同一个控件被重复点：不解析语义，只认这一步自己的描述，
    把这一屏里对得上的那个控件标成 blocked。"""
    nav.reset("s_again")
    nav.observe("s_again", "订单列表", controls=LIST, step=1, action_text="点击「查看物流」")
    again = nav.observe("s_again", "订单列表", controls=LIST, step=2, action_text="点击「查看物流」")
    assert again.loop_warning == nav.STUCK_ON_SCREEN
    assert [c.blocked for c in again.controls if c.label == "查看物流"] == [True]
    assert [c.blocked for c in again.controls if c.label == "订单详情"] == [False]


# ---------- ③ 重复点击：visited 变 true，第二次被拒 ----------
def test_repeat_tap_visited_then_refused():
    """第一次准、记成 visited；同一屏没变时第 2 次起一律拒（第 2 次就熔断），别的控件不受影响。"""
    nav.reset("s_tap")
    state = nav.for_session("s_tap")
    state.observe("订单列表", controls=LIST, step=1)
    assert state.visited("订单列表", "查看物流") is False
    assert state.tap("订单列表", "查看物流") == (True, None)
    assert state.visited("订单列表", "查看物流") is True
    ok, warning = state.tap("订单列表", "查看物流")
    assert ok is False and warning == nav.STUCK_ON_SCREEN
    assert state.denied("订单列表", "查看物流") is True
    assert state.tap("订单列表", "订单详情") == (True, None)  # 没点过的照常准
    # 12–14 次空转被锁在 ≤2 次：第一次准，之后 13 次全拒
    assert all(state.tap("订单列表", "查看物流")[0] is False for _ in range(13))


def test_tap_allowed_again_after_the_screen_changes():
    """这一屏的内容变了（列表刷新、新结果进来）就不算复点：换个时机点同一行不算空转。"""
    nav.reset("s_refresh")
    state = nav.for_session("s_refresh")
    state.observe("订单列表", controls=LIST, step=1)
    assert state.tap("订单列表", "查看物流") == (True, None)
    assert state.tap("订单列表", "查看物流")[0] is False
    state.observe("订单列表", controls=[*LIST, {"ref": "@e3", "label": "催发货", "action": "tap"}], step=2)
    assert state.tap("订单列表", "查看物流") == (True, None)


# ---------- ④ 纯增量：没有屏事实时不出现新键 ----------
ENVELOPE_KEYS = ("screen_id", "page_role", "breadcrumb", "step_count", "state_changed", "loop_warning",
                 "has_unvisited_detail", "observation_summary")


def test_envelope_is_purely_additive():
    """没有屏事实（排队中 / 刚派出去 / 收尾没有控件）时一个新键都不加，和以前逐字一样；
    有屏事实时旧键（screen / actionable_controls）全在，Envelope 八个字段恒在。"""
    bare = _run()
    assert set(phone_use._view_body(bare)) == {"run_id", "status", "elapsed_s", "last_step", "ok", "outcome",
                                               "kind", "kind_label", "message"}
    assert not any(k in phone_use._view_body(bare) for k in ENVELOPE_KEYS)

    done = _run()
    done.phase = phone_use.ENDED
    done.result = {"ok": True, "outcome": "done", "answer": "已签收", "engine": "s1"}
    assert set(phone_use._view_body(done)) == {"run_id", "status", "ok", "outcome", "answer", "engine", "kind", "kind_label"}

    run = _run()
    phone_use.note_screen(run, app_name="美团", page="订单列表", controls=LIST)
    v = phone_use._view_body(run)
    assert {"screen", "actionable_controls"} <= set(v)  # 旧键一个不少
    assert all(k in v for k in ENVELOPE_KEYS)           # 新字段恒在
    for c in v["actionable_controls"]:                  # 控件：旧四键 + kind / visited / blocked
        assert {"id", "label", "action", "next"} <= set(c)
        assert {"kind", "visited", "blocked"} <= set(c)


def test_envelope_fields_present_with_no_value():
    """只报了 App（没有页名、没有控件）：字段照样恒在，没值的写 None / []，不猜页面里有什么。"""
    run = _run()
    phone_use.note_screen(run, app_name="美团")
    v = phone_use._view_body(run)
    assert all(k in v for k in ENVELOPE_KEYS)
    assert v["screen_id"] == "美团" and v["page_role"] is None
    assert v["breadcrumb"] == ["美团"] and v["step_count"] == 1
    assert v["state_changed"] is True and v["loop_warning"] is None and v["has_unvisited_detail"] is False
    assert v["actionable_controls"] == [] and "没有报上来能点的控件" in v["observation_summary"]


# ---------- ⑤ kind / page_role 的分类（结构推，不认用例文案） ----------
def test_kind_splits_read_from_commit():
    assert nav.kind_of("提交订单") == "commit"
    assert nav.kind_of("发送", "tap") == "commit"
    assert nav.kind_of("备注", "commit") == "commit"       # 控件自己报了 kind：照它
    assert nav.kind_of("查看物流", "tap", "物流详情") == "navigate"
    assert nav.kind_of("订单详情") == "navigate"
    assert nav.kind_of("展开", "tap") == "read"
    assert nav.kind_of("搜索框", "type") == "commit"       # 输入框：填表就是在改这一屏要提交的内容


def test_page_role_from_structure():
    assert nav.role_of(nav.classify(LIST)) == "list"
    assert nav.role_of(nav.classify(DETAIL)) == "detail"
    assert nav.role_of(nav.classify([])) is None  # 能点什么都不清楚：不猜
    form = [{"label": "姓名", "action": "type"}, {"label": "手机号", "action": "type"}]
    assert nav.role_of(nav.classify(form)) == "form"
    assert nav.role_of(nav.classify(LIST), blocked=True) == "blocked"      # 在等用户批 / 在问用户：这一步走不动
    assert nav.role_of(nav.classify(LIST), explicit="terminal") == "terminal"
    assert nav.role_of(nav.classify(LIST), explicit="dialog") == "dialog"  # dialog 只认自报，不从结构猜


# ---------- ⑥ 空转锁：同一屏走到第 3 步起，返回体里就一直带着熔断话术 ----------
def test_repeated_screen_gets_cut_off_within_two_wasted_steps():
    """模拟 V2-A04 / M02 / M09 那种「一直点、页面不动」：第 2 步只是如实说没变，第 3 步起 STUCK_ON_SCREEN 常驻，
    不会出现 12–14 次不吭声的空转。"""
    run = _run()
    phone_use.note_screen(run, app_name="美团", page="订单列表", controls=LIST)
    seen = []
    for step in range(1, 15):
        run.progress.append({"step": step, "text": "滑到列表", "page": "订单列表"})
        run.screen = {**run.screen, "at": 0.0}  # 每一步都重报同一屏（内容一字不差）
        seen.append(phone_use._view_body(run))
    assert seen[0]["loop_warning"] is None and seen[0]["state_changed"] is True
    assert seen[1]["state_changed"] is False and seen[1]["loop_warning"] is None
    assert all(v["loop_warning"] == nav.STUCK_ON_SCREEN for v in seen[2:])
    assert [v["step_count"] for v in seen[:4]] == [1, 2, 3, 4]
