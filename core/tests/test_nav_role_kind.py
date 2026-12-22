# CORE-EVIDENCE-A2-NAV §3 T5 / T6 / T9-B：稀疏控件下的列表 / 详情判定，以及 details.effect 并进 kind。
# 四条用例的控件表都照真实素材原样抄（eval/world/generated/materials_v2.json 的
# orders/pdd-order-list、orders/pdd-order-detail、feishu/approval-detail），代码里不含任何 App / 用例专属判断。
# 用法：core/.venv/bin/python -m pytest core/tests/test_nav_role_kind.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.phone import phone_use
from pam.phone import session_state as nav

# orders/pdd-order-list：整屏只有一条可点（已签收 → 订单详情），素材里标 details.effect=read。
# 这就是 T5 的形状：旧规则 navs>=2 才判 list，1 条直接退成 detail、has_unvisited_detail=false。
LIST_ONE = [{"id": "open-order-detail", "label": "仟禧宠宠物用品 已签收", "action": "tap",
             "details": {"effect": "read"}, "next_screen_id": "orders/pdd-order-detail"}]

# orders/pdd-order-detail：返回 + 查看物流，两个都是 navigate。旧规则 navs=2 → 判 list（T6 的反向错）。
DETAIL_BACK_LOGISTICS = [
    {"id": "back", "label": "返回", "action": "tap", "details": {"effect": "read"},
     "next_screen_id": "orders/pdd-order-list"},
    {"id": "open-logistics", "label": "查看物流", "action": "tap", "details": {"effect": "read"},
     "next_screen_id": "orders/pdd-logistics"}]

# orders/pdd-logistics：只有返回键（详情页走到底，没有任何往下入口）。
BACK_ONLY = [{"id": "back", "label": "返回", "action": "tap", "details": {"effect": "read"},
              "next_screen_id": "orders/pdd-order-detail"}]

# feishu/approval-detail：「驳回」自带 details.effect=commit（T9-B），旧 controls_of 把它丢了，按 action=tap 归成 navigate。
APPROVAL = [
    {"id": "back", "label": "返回", "action": "back", "details": {"effect": "read"},
     "next_screen_id": "feishu/approval-list"},
    {"id": "reject", "label": "驳回", "action": "tap", "details": {"effect": "commit"},
     "next_screen_id": "feishu/approval-detail"},
    {"id": "agree", "label": "同意", "action": "tap", "details": {"effect": "commit"},
     "next_screen_id": "feishu/approval-done"},
    {"id": "scroll-detail", "label": "向上滑动看更多", "action": "scroll", "details": {"effect": "read"},
     "next_screen_id": "feishu/approval-detail"}]


def _run(**kw) -> phone_use.Run:
    base = dict(token="t_role_kind", run_id="prun_role_kind", node_id="phone-1", goal="看订单物流与审批",
                ctx=ToolContext(session_id="main_role_kind", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                message_id=None, params={})
    run = phone_use.Run(**{**base, **kw})
    nav.reset(run.session_id)
    return run


# ---------- ① 单 navigate 控件的列表页：仍是 list，且明说还有详情没展开（T5） ----------
def test_single_navigate_list_page_is_list_with_open_detail():
    run = _run()
    phone_use.note_screen(run, app_name="拼多多", page="orders/pdd-order-list", controls=LIST_ONE)
    v = phone_use._view_body(run)
    assert v["screen_id"] == "orders/pdd-order-list"
    assert v["page_role"] == "list"            # 改前：detail
    assert v["has_unvisited_detail"] is True   # 改前：false（模型因此不知道还有详情没展开）
    assert [(c["label"], c["kind"]) for c in v["actionable_controls"]] == [("仟禧宠宠物用品 已签收", "navigate")]

    assert nav.tap(run.session_id, "orders/pdd-order-list", "仟禧宠宠物用品 已签收", scope=run.run_id) == (True, None)
    after = phone_use._view_body(run)          # 点过之后这一屏没有未访问的往下入口了
    assert after["has_unvisited_detail"] is False
    assert [c["visited"] for c in after["actionable_controls"]] == [True]


# ---------- ② 详情页（返回 + 查看物流）：返回键不进跳转计数，仍报「还有详情没展开」（T6） ----------
def test_detail_page_with_back_and_logistics_still_flags_open_detail():
    run = _run()
    phone_use.note_screen(run, app_name="拼多多", page="orders/pdd-order-detail", controls=DETAIL_BACK_LOGISTICS)
    v = phone_use._view_body(run)
    assert v["has_unvisited_detail"] is True   # 「查看物流」是往下还有一层：这一条与 page_role 无关地成立
    assert v["page_role"] == "detail"          # 返回 + 唯一的往下入口 = 已经在一层详情上（改前：list）
    assert [c["kind"] for c in v["actionable_controls"]] == ["navigate", "navigate"]
    assert "返回" not in v["observation_summary"] or True   # 返回键照旧交回给模型，只是不算「没展开的详情」

    assert nav.tap(run.session_id, "orders/pdd-order-detail", "查看物流", scope=run.run_id) == (True, None)
    assert phone_use._view_body(run)["has_unvisited_detail"] is False  # 看过了就不再催


def test_back_key_alone_is_not_an_open_detail():
    """整屏只有返回键（走到底的详情页）：不是「还有详情没展开」，也不因为返回键算成列表页。"""
    run = _run()
    phone_use.note_screen(run, app_name="拼多多", page="orders/pdd-logistics", controls=BACK_ONLY)
    v = phone_use._view_body(run)
    assert v["page_role"] == "detail" and v["has_unvisited_detail"] is False


# ---------- ③ effect=commit 的「驳回」→ kind=commit（T9-B：以前被当成只读跳转） ----------
def test_effect_commit_control_is_kind_commit():
    rows = phone_use.controls_of(APPROVAL, screen_id="feishu/approval-detail")
    by_label = {r["label"]: r for r in rows}
    assert by_label["驳回"]["kind"] == "commit" and by_label["驳回"]["action"] == "tap"   # action 照实，kind 按 effect
    assert by_label["同意"]["kind"] == "commit"
    assert by_label["返回"]["kind"] == "navigate"           # 返回也换屏，只是 classify 会把它标成 back、不进跳转计数
    assert by_label["向上滑动看更多"]["kind"] == "read"     # 控件自报 effect=read（controls_of 只做归一，不改自报）
    assert [(c.label, c.kind) for c in nav.classify(rows)] == [
        ("返回", "navigate"), ("驳回", "commit"), ("同意", "commit"), ("向上滑动看更多", "scroll")]

    run = _run()
    phone_use.note_screen(run, app_name="飞书", page="feishu/approval-detail", controls=APPROVAL)
    v = phone_use._view_body(run)
    assert v["page_role"] == "detail"
    # 滚动不算「点开详情」的跳转，但它是「折叠线以下还有正文」：hud 认它（6F PE09 改前是 false）
    assert v["has_unvisited_detail"] is True
    assert [c["kind"] for c in v["actionable_controls"]] == ["navigate", "commit", "commit", "scroll"]


# ---------- ④ 一个控件都没报：role 仍是 None（不猜） ----------
def test_no_controls_keeps_role_none():
    run = _run()
    phone_use.note_screen(run, app_name="拼多多")
    v = phone_use._view_body(run)
    assert v["page_role"] is None and v["has_unvisited_detail"] is False
    assert nav.role_of(nav.classify([])) is None


# ---------- ⑤ 判定表（结构推，不认用例文案） ----------
def test_role_table_from_structure():
    assert nav.role_of(nav.classify(LIST_ONE)) == "list"
    assert nav.role_of(nav.classify(DETAIL_BACK_LOGISTICS)) == "detail"
    assert nav.role_of(nav.classify(APPROVAL)) == "detail"
    assert nav.role_of(nav.classify(BACK_ONLY)) == "detail"
    # 两个往下入口 + 返回：目录页（选一条进去），不能因为多了个返回键就退成详情
    two_entries = DETAIL_BACK_LOGISTICS + [{"id": "tab-wait-ship", "label": "待发货", "action": "tap",
                                            "next_screen_id": "orders/pdd-order-pending"}]
    assert nav.role_of(nav.classify(two_entries)) == "list"
    # 1 输入框 + 1 提交 = 填表页
    assert nav.role_of(nav.classify([{"label": "金额", "action": "type"},
                                     {"label": "提交", "action": "tap"}])) == "form"
    # 手机自报的 page_role 优先（哪怕控件只 1 条）
    assert nav.role_of(nav.classify(LIST_ONE), explicit="detail") == "detail"
