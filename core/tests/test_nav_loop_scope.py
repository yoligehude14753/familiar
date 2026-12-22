# CORE-ARCH-2 补丁：导航熔断的**作用域**（CORE-EVIDENCE-A2-NAV §3-T3）。
# 旧代码 `phone_use.py:1075` 用 `scope=run.run_id`，而每次 `phone.use` 就是一个新 run
# → 同一 session 里连停 14 次也攒不到 STALE_LIMIT，熔断永远不触发（6C 的 V2-M09 14 次、6B 的 A04 12 次）。
# 这个文件锁四件事：跨 run 累积、跨屏来回不误触、换会话清零、14 次空转压在 2 次内。
# 全部走 phone_use 那一层（Run + _view_body），不直调 session_state：漏的正是「_nav_of 传什么 scope」这条线。
# 用法：core/.venv/bin/python -m pytest core/tests/test_nav_loop_scope.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.phone import phone_use
from pam.phone import session_state as nav

# 假屏：两个能点进下一级的行（列表页形状）+ 一个提交类控件（详情页形状）+ 一个纯读控件（物流页形状）
LIST = [{"ref": "@e1", "label": "查看物流", "action": "tap", "next": "物流详情"},
        {"ref": "@e2", "label": "订单详情", "action": "tap", "next": "订单详情页"}]
DETAIL = [{"ref": "@e9", "label": "再次购买", "action": "tap"}]
LOGISTICS = [{"ref": "@e21", "label": "复制单号", "action": "read"}]


def _run(run_id: str = "prun_1", *, session: str = "s_nav") -> phone_use.Run:
    return phone_use.Run(
        token="t_loop", run_id=run_id, node_id="phone-1", goal="看我的订单物流",
        ctx=ToolContext(session_id=session, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
        message_id=None, params={})


def _call(run_id: str, *, session: str = "s_nav", page: str = "订单列表", controls=None,
          text: str = "点「查看物流」", step: int = 1, app: str = "美团") -> dict:
    """模拟一次 phone.use：**每次调用都是一个新 run**（run_id 新），同一 session、同一屏、同一个动作。
    返回模型真正看到的那份返回体（含 Navigation State Envelope）。"""
    run = _run(run_id, session=session)
    phone_use.note_screen(run, app_name=app, page=page, controls=LIST if controls is None else controls)
    run.progress.append({"step": step, "text": text, "page": page})
    return phone_use._view_body(run)


# ---------- ① 跨 3 个 run 连续点同一控件：第 2 次起被拒 ----------
def test_same_control_across_three_runs_is_refused_from_second_call():
    """三个 run（prun_1/2/3）同一 session、同一屏、同一句「点「查看物流」」：
    第 1 次正常；第 2 次就 state_changed=false + STUCK_ON_SCREEN；第 3 次照旧卡住。
    旧代码 scope=run_id 时这里三次都是 state_changed=true、loop_warning=None（T3 的实测形状）。"""
    nav.reset()
    first = _call("prun_1")
    assert first["state_changed"] is True and first["loop_warning"] is None
    assert first["step_count"] == 1 and first["screen_id"] == "订单列表"

    second = _call("prun_2")
    assert second["state_changed"] is False
    assert second["loop_warning"] == nav.STUCK_ON_SCREEN
    assert second["step_count"] == 2          # 跨 run 也接着数，不回到 1
    assert second["breadcrumb"] == ["订单列表"]

    third = _call("prun_3")
    assert third["loop_warning"] == nav.STUCK_ON_SCREEN
    assert third["step_count"] == 3
    # 同一控件（这一步描述点得上的那个）被标 blocked；别的控件不受牵连
    assert [c["blocked"] for c in third["actionable_controls"] if c["label"] == "查看物流"] == [True]
    assert [c["blocked"] for c in third["actionable_controls"] if c["label"] == "订单详情"] == [False]

    # 点击入口同样按会话记：第一次准、第 2 次起一律拒（跨 run 也一样）
    nav.tap("s_nav", "订单列表", "查看物流", scope="s_nav")
    assert nav.tap("s_nav", "订单列表", "查看物流", scope="s_nav") == (False, nav.STUCK_ON_SCREEN)


# ---------- ② 列表 → 详情 → 返回 → 点另一行：全程不许误触熔断 ----------
def test_list_detail_back_then_another_row_never_triggers_the_breaker():
    """不同屏之间的正常来回（列表 → 详情 → 返回 → 点另一行 → 换 App 的列表）一步都不许出 loop_warning：
    换屏 = signature 变了 = stale 清零；点另一行 = 另一个 (screen_id, label)，第一次照样准。"""
    nav.reset()
    listing = _call("prun_a", text="滑到列表")
    assert listing["loop_warning"] is None and listing["page_role"] == "list"

    detail = _call("prun_b", page="订单详情页", controls=DETAIL, text="点「订单详情」")
    assert detail["loop_warning"] is None and detail["state_changed"] is True
    assert detail["page_role"] == "detail"
    assert detail["breadcrumb"] == ["订单列表", "订单详情页"]

    back = _call("prun_c", text="返回订单列表")
    assert back["loop_warning"] is None and back["state_changed"] is True   # 回到同一屏也是「变了」
    assert back["breadcrumb"] == ["订单列表", "订单详情页", "订单列表"]

    other = _call("prun_d", page="物流详情", controls=LOGISTICS, text="点「查看物流」")
    assert other["loop_warning"] is None and other["state_changed"] is True
    assert other["breadcrumb"] == ["订单列表", "订单详情页", "订单列表", "物流详情"]

    swapped = _call("prun_e", app="拼多多", page="我的订单", text="切到另一个 App 的订单列表")
    assert swapped["loop_warning"] is None and swapped["state_changed"] is True

    # 返回列表后点**另一行**：这是新的一对 (屏, 控件)，第一次必须准
    assert nav.tap("s_nav", "订单列表", "订单详情") == (True, None)
    assert nav.tap("s_nav", "订单列表", "查看物流") == (True, None)
    assert nav.visited("s_nav", "订单列表", "查看物流") is True


# ---------- ③ 新 session / 新用例：不继承上一会话的 visited 与卡住 ----------
def test_new_session_does_not_inherit_visited_or_warning():
    """换会话（reset 钩子，评测每例开头 `test.reset_case` 走的就是它）后：visited / 卡住 / step_count 全部归零，
    上一会话点过的控件在新会话里照样是「没点过」、第一次点照样准。"""
    nav.reset()
    _call("prun_old", session="s_old")
    assert nav.tap("s_old", "订单列表", "查看物流") == (True, None)
    assert nav.visited("s_old", "订单列表", "查看物流") is True
    assert nav.observe("s_old", "订单列表", controls=LIST, step=2, action_text="点「查看物流」").loop_warning == nav.STUCK_ON_SCREEN

    nav.reset()  # clear_world 的口径：全部清
    fresh = _call("prun_new", session="s_new")
    assert fresh["loop_warning"] is None and fresh["state_changed"] is True
    assert fresh["step_count"] == 1 and fresh["breadcrumb"] == ["订单列表"]
    assert [c["visited"] for c in fresh["actionable_controls"]] == [False, False]
    assert nav.visited("s_new", "订单列表", "查看物流") is False
    assert nav.tap("s_new", "订单列表", "查看物流") == (True, None)

    # 只清一个会话时，别的会话的历史不跟着掉
    nav.reset("s_old")
    assert nav.visited("s_new", "订单列表", "查看物流") is True
    assert nav.for_session("s_old") is not nav.for_session("s_new")


# ---------- ④ 14 次空转在 2 次内锁死 ----------
def test_fourteen_wasted_runs_are_cut_off_within_two():
    """V2-M09（14 次）/ 6B-A04（12 次）那种形状：14 个 run 全是同一屏、同一个动作。
    只有第 1 次算正常，第 2 次起每一步返回体里都带 STUCK_ON_SCREEN —— 不会再有「十几步不吭声」。"""
    nav.reset()
    views = [_call(f"prun_w{i}", text="点「查看物流」") for i in range(14)]
    assert views[0]["loop_warning"] is None and views[0]["state_changed"] is True
    assert all(v["loop_warning"] == nav.STUCK_ON_SCREEN for v in views[1:])
    assert all(v["state_changed"] is False for v in views[1:])
    assert [v["step_count"] for v in views[:4]] == [1, 2, 3, 4]

    # 点击入口同一口径：14 次里只准第 1 次
    nav.reset()
    nav.observe("s_cut", "订单列表", controls=LIST, step=1, epoch="prun_c0")
    verdicts = [nav.tap("s_cut", "订单列表", "查看物流", scope="s_cut")[0] for _ in range(14)]
    assert verdicts == [True] + [False] * 13


# ---------- ⑤ 同一 run 内反复 status 不算空转（缓存不能被 epoch 改坏） ----------
def test_repeated_status_inside_one_run_is_not_counted():
    """同一个 run 里同一 step 反复看一眼（模型反复查 status）：走缓存，不加 step_count、不出熔断。"""
    nav.reset()
    run = _run("prun_same")
    phone_use.note_screen(run, app_name="美团", page="订单列表", controls=LIST)
    run.progress.append({"step": 1, "text": "滑到列表", "page": "订单列表"})
    a = phone_use._view_body(run)
    b = phone_use._view_body(run)
    c = phone_use._view_body(run)
    for v in (a, b, c):
        assert v["state_changed"] is True and v["loop_warning"] is None
        assert v["step_count"] == 1
