# CORE-EVIDENCE-NAV-SHALLOW-6F §1 / §3：两个判定 bug 的回归。
#   ① `page_role` 是死值：296 次真实 `phone.use` 返回体里 terminal 287 / None 9 / list 0 —— 根因是
#      `phone_use._nav_of` 把 `bool(res) and run.terminal`（「这一次 run 跑完了」）当成了 `page_role` 传进
#      `session_state.role_of`，而 role_of 里 `if terminal: return "terminal"` 排在控件结构之前，于是
#      「剔除返回键后 navs>=1 → list」这条规则在真实返回体里一次都没执行过。
#      改法：page_role 只由「手机自报 → 结构推断」决定；terminal 只做兜底（无控件 + 无正文 + run 已收尾）。
#   ② `scroll` 被吃掉：PE09 的「向上滑动看更多」（action=scroll）被判成 kind=read，`has_unvisited_detail`
#      只认 navigate，折叠线以下的正文在导航状态机里不存在。改法：classify 给 `kind=scroll`（不并进 read），
#      `has_unvisited_detail` 把 scroll 也算成「还能展开出内容」。
# 控件表照真实素材的形状写（feishu/approval-detail、orders/pdd-order-detail），代码里不含任何 App / 用例专属判断。
# 用法：core/.venv/bin/python -m pytest core/tests/test_page_role_structure.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.phone import phone_use
from pam.phone import session_state as nav

# orders/pdd-order-list：整屏一条可点（已签收 → 订单详情）= 典型的列表页
LIST_ONE = [{"id": "open-order-detail", "label": "仟禧宠宠物用品 已签收", "action": "tap",
             "details": {"effect": "read"}, "next_screen_id": "orders/pdd-order-detail"},
            {"id": "open-pending", "label": "待发货", "action": "tap",
             "details": {"effect": "read"}, "next_screen_id": "orders/pdd-order-pending"}]

# orders/pdd-order-detail：返回 + 查看物流（两个 navigate，返回键不进跳转计数 → detail）
DETAIL_BACK_LOGISTICS = [
    {"id": "back", "label": "返回", "action": "tap", "details": {"effect": "read"},
     "next_screen_id": "orders/pdd-order-list"},
    {"id": "open-logistics", "label": "查看物流", "action": "tap", "details": {"effect": "read"},
     "next_screen_id": "orders/pdd-logistics"}]

# feishu/approval-detail（6F PE09 原样）：返回 / 驳回 / 同意 / 向上滑动看更多
APPROVAL = [
    {"id": "back", "label": "返回", "action": "back", "details": {"effect": "read"},
     "next_screen_id": "feishu/approval-list"},
    {"id": "reject", "label": "驳回", "action": "tap", "details": {"effect": "commit"},
     "next_screen_id": "feishu/approval-detail"},
    {"id": "agree", "label": "同意", "action": "tap", "details": {"effect": "commit"},
     "next_screen_id": "feishu/approval-done"},
    {"id": "scroll-detail", "label": "向上滑动看更多", "action": "scroll", "details": {"effect": "read"},
     "next_screen_id": "feishu/approval-detail"}]

# 长正文详情页：只有返回 + 滚动（正文在折叠线以下，没有任何往下跳的入口）
SCROLL_ONLY = [
    {"id": "back", "label": "返回", "action": "back", "details": {"effect": "read"},
     "next_screen_id": "feishu/approval-list"},
    {"id": "scroll-detail", "label": "向上滑动看更多", "action": "scroll", "details": {"effect": "read"},
     "next_screen_id": "feishu/approval-detail"}]


def _run(**kw) -> phone_use.Run:
    base = dict(token="t_page_role", run_id="prun_page_role", node_id="phone-1", goal="看订单物流与审批",
                ctx=ToolContext(session_id="main_page_role", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                message_id=None, params={})
    run = phone_use.Run(**{**base, **kw})
    nav.reset(run.session_id)
    return run


def _finish(run: phone_use.Run, **res) -> phone_use.Run:
    """把这一件收尾（run.terminal=True）：收尾只说明「这一次 run 跑完了」，不说明「这一屏走到头了」。"""
    run.phase = phone_use.ENDED
    run.result = {"ok": True, "outcome": "done", "engine": "s1", **res}
    assert run.terminal is True
    return run


# ---------- ① 跑完的 run + 列表控件 → page_role=list（不再被 run.terminal 灌成 terminal） ----------
def test_finished_run_with_list_controls_is_list_not_terminal():
    run = _run()
    phone_use.note_screen(run, app_name="拼多多", page="orders/pdd-order-list", controls=LIST_ONE)
    _finish(run, answer="订单列表看完了")
    v = phone_use._view_body(run)
    assert v["status"] == "finished"                      # 收尾的状态照旧说 finished
    assert v["screen_id"] == "orders/pdd-order-list"
    assert v["page_role"] == "list"                       # 改前：terminal（296 次返回体里一次 list 都没出现过）
    assert v["has_unvisited_detail"] is True               # 列表上还有没点进去的条目
    assert [c["kind"] for c in v["actionable_controls"]] == ["navigate", "navigate"]


def test_run_finished_does_not_override_structure_in_role_of():
    """同一张控件表：跑完 / 没跑完，page_role 一个样——角色评的是这一屏，不是这一次 run。"""
    rows = nav.classify(LIST_ONE)
    assert nav.role_of(rows) == "list"
    assert nav.role_of(rows, run_finished=True) == "list"
    assert nav.role_of(rows, terminal=True) == "list"     # 连「手机说走到头」也不许盖掉看得见的两条跳转
    assert nav.role_of(nav.classify(DETAIL_BACK_LOGISTICS), run_finished=True) == "detail"


# ---------- ② 详情页（返回 + 查看物流）→ detail 且 has_unvisited_detail=true ----------
def test_detail_page_with_back_and_logistics_keeps_open_detail():
    run = _run()
    phone_use.note_screen(run, app_name="拼多多", page="orders/pdd-order-detail", controls=DETAIL_BACK_LOGISTICS)
    _finish(run, answer="物流页看完了")
    v = phone_use._view_body(run)
    assert v["page_role"] == "detail"                     # 返回 + 唯一的往下入口 = 已经在一层详情上
    assert v["has_unvisited_detail"] is True               # 「查看物流」是往下还有一层
    assert [c["kind"] for c in v["actionable_controls"]] == ["navigate", "navigate"]

    assert nav.tap(run.session_id, "orders/pdd-order-detail", "查看物流") == (True, None)
    assert phone_use._view_body(run)["has_unvisited_detail"] is False  # 看过了就不再催


# ---------- ③ 无控件屏 + run 结束 → terminal（terminal 只剩这一个兜底入口） ----------
def test_control_free_screen_after_run_ends_is_terminal():
    run = _run()
    phone_use.note_screen(run, app_name="拼多多", page="orders/pdd-order-done")   # 这一屏什么都没报
    assert phone_use._view_body(run)["page_role"] is None                          # 没写「跑完了」：不猜
    _finish(run, answer="做完了")
    v = phone_use._view_body(run)
    assert v["page_role"] == "terminal" and v["has_unvisited_detail"] is False
    assert v["actionable_controls"] == []

    # 有正文的空屏即使 run 收尾了也不算「走到头」：这一屏自己承载事实
    assert nav.role_of([], run_finished=True) == "terminal"
    assert nav.role_of([], run_finished=True, has_text=True) is None
    assert nav.role_of([]) is None                                                 # 没结束、没控件：照旧不猜


def test_terminal_is_last_resort_not_a_shortcut():
    """role_of 的判定顺序：自报 > blocked > form > list > detail > terminal（兜底）。"""
    rows = nav.classify(LIST_ONE)
    assert nav.role_of(rows, explicit="terminal") == "terminal"                    # 手机显式上报：优先
    assert nav.role_of(rows, blocked=True, run_finished=True) == "blocked"
    form = [{"label": "金额", "action": "type"}, {"label": "提交", "action": "tap"}]
    assert nav.role_of(nav.classify(form), run_finished=True) == "form"


# ---------- ④ scroll 计为可展开（不并进 read） ----------
def test_scroll_is_its_own_kind_and_counts_as_expandable():
    rows = phone_use.controls_of(APPROVAL, screen_id="feishu/approval-detail")
    assert nav.classify(rows)[3].kind == nav.SCROLL          # 素材自报 effect=read 也照样是 scroll
    assert nav.SCROLL in nav.KINDS and nav.SCROLL != nav.READ
    assert nav.kind_of("向上滑动看更多", "scroll") == nav.SCROLL
    assert nav.kind_of("向上滑动看更多", "tap") == nav.SCROLL   # 只报了标签：滚动词照样认
    assert nav.kind_of("加载更多", "tap") == nav.READ           # 点一下就展开的仍是 read

    run = _run()
    phone_use.note_screen(run, app_name="飞书", page="feishu/approval-detail", controls=APPROVAL)
    v = phone_use._view_body(run)
    assert v["page_role"] == "detail"
    assert v["has_unvisited_detail"] is True                  # 改前：false（折叠线以下的正文等于不存在）
    assert [c["kind"] for c in v["actionable_controls"]] == ["navigate", "commit", "commit", "scroll"]
    assert "滚动看更多 1 个" in v["observation_summary"]

    assert nav.tap(run.session_id, "feishu/approval-detail", "向上滑动看更多") == (True, None)
    assert phone_use._view_body(run)["has_unvisited_detail"] is False   # 滚过了就不再催


def test_scroll_only_screen_still_has_more_to_expand():
    """长正文详情页（返回 + 滚动）：判 detail，且明说下面还有正文没看到。"""
    run = _run()
    phone_use.note_screen(run, app_name="飞书", page="feishu/approval-detail", controls=SCROLL_ONLY)
    v = phone_use._view_body(run)
    assert v["page_role"] == "detail" and v["has_unvisited_detail"] is True
    assert [c["kind"] for c in v["actionable_controls"]] == ["navigate", "scroll"]


# ---------- ⑤ 手机显式上报 page_role 时优先 ----------
def test_reported_page_role_wins_over_structure():
    run = _run()
    phone_use.note_screen(run, app_name="拼多多", page="orders/pdd-order-detail",
                          controls=DETAIL_BACK_LOGISTICS, page_role="dialog")
    v = phone_use._view_body(run)
    assert v["page_role"] == "dialog"        # dialog 结构上猜不出来，只认自报
    assert v["has_unvisited_detail"] is True

    run2 = _run()
    phone_use.note_screen(run2, app_name="拼多多", page="orders/pdd-order-list", controls=LIST_ONE, page_role="terminal")
    _finish(run2, answer="走到头了")
    v2 = phone_use._view_body(run2)
    assert v2["page_role"] == "terminal"     # 手机自己说走到头：照它（结构不给它翻案）
    assert v2["has_unvisited_detail"] is True  # 但「还有没点的往下入口」照旧如实说
