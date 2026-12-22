# CORE-NAV-SHALLOW-8L：收尾闸的「目标屏」档（target_screens）。
#
# 补的是什么：7K 的 21 条 NAV-SHALLOW 里有 8 条是「停留屏 has_unvisited_detail=true、next 直指目标屏，模型照样交回」。
# 6J 的熔断档只能把「原样重复交回」换成「如实说没到」，判据层照样判 fact 缺失 —— 因为 **Core 根本不知道哪一屏是目标屏**：
# `must_visit[].next` 是多值，点错分支也算「点开了一个」，任何「目标屏未到」的判定在只有 must_visit 的情况下
# 都会把「点错分支」误判成「没点」。
#
# 现在的最小接口：评测侧随 run 参数报 `target_screens`（`phone.task.progress` 的 params，只有 PAM_TEST_MODE=1 认），
# 收尾闸据此分四档：arrived / continue（must_visit 优先排通往目标的那条）/ fuse（只许如实说）/ detour|unreachable。
# 不传 = 走 `_gate_unvisited`，逐字就是 8L 之前那两档。
#
# 用法：core/.venv/bin/python -m pytest core/tests/test_nav_target_screens.py -q
from __future__ import annotations

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.phone import phone_use
from pam.phone import session_state as nav

# 假屏（与 test_nav_finish_gate.py 同形）：列表页两条能点进下一级，详情页只有提交类
LIST = [{"ref": "@e1", "label": "查看订单 · 全季酒店（天津南站店）", "action": "tap", "next": "rail/rail-hotel-order"},
        {"ref": "@e2", "label": "乘车人与受让人", "action": "tap", "next": "rail/rail-passengers"}]
DETAIL = [{"ref": "@e9", "label": "付款", "action": "tap"}]
ORDER = "rail/rail-hotel-order"
PASSENGERS = "rail/rail-passengers"


def _run(i: int = 1, *, session: str = "s_target") -> phone_use.Run:
    return phone_use.Run(
        token="t_target", run_id=f"prun_target{i}", node_id="phone-1", goal="看全季酒店那笔住宿订单",
        ctx=ToolContext(session_id=session, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
        message_id=None, params={})


def _settle(run: phone_use.Run, *, page: str = "rail/rail-my-orders", controls=None,
            app: str = "铁路12306", step: int = 1, text: str = "滑到列表", worked: bool = False) -> phone_use.Run:
    """把这一次 run 停在某一屏并收尾（outcome=infeasible → kind=not_done，在 CONCLUDE_KINDS 里）。
    worked：这一次真的点过这一屏的入口（steps_log 里那一步 tap 的就是列表上那条）——8L 之后
    `_did_work` 只认这种动作，`steps=5` 里含收尾那一步，不再算「动过手」。"""
    phone_use.note_screen(run, app_name=app, page=page, controls=LIST if controls is None else controls)
    run.progress.append({"step": step, "text": text, "page": page})
    run.phase = phone_use.ENDED
    run.result = {"ok": False, "outcome": "infeasible", "message": "步数用尽", "engine": "s1", "steps": 5}
    if worked:
        run.result["steps_log"] = [{"action": "tap", "label": "查看订单 · 全季酒店（天津南站店）"}]
    return run


def _view(i: int, *, session: str = "s_target", **kw) -> dict:
    return phone_use._view_body(_settle(_run(i, session=session), **kw))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    """每例：清导航状态 + 打开显式诊断协助（PAM_TEST_MODE=1 且 PAM_DIAGNOSTIC_ASSIST=1，目标屏才认）。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_DIAGNOSTIC_ASSIST", "1")
    nav.reset()
    yield
    nav.reset()


def _targets(*screens: str, session: str = "s_target") -> None:
    """按评测侧真走的那条路注入：手机随 run 参数报 target_screens（progress 的第一个参数就是 p）。"""
    phone_use.set_targets_of_report(_run(0, session=session), {"target_screens": list(screens)})


# ---------- ① 已到达目标屏之一 → 允许交回，must_visit 清空 ----------
def test_arrived_at_target_screen_allows_handing_back_and_clears_must_visit():
    """停在目标屏本身（它就是承载判分事实的那张）：不许再拿「还有入口」拦它 ——
    must_visit 清空、business_status 不加 incomplete、note 里没有「现在不要交回」。"""
    _targets(ORDER, PASSENGERS)
    v = _view(1, page=ORDER, controls=DETAIL, text="点「查看订单 · 全季酒店」")
    assert v["screen_id"] == ORDER
    assert v["must_visit"] == []
    assert v["nav_gate"]["state"] == "arrived"
    assert v["nav_gate"]["target_screens"] == [ORDER, PASSENGERS]
    assert "business_status" not in v
    assert "现在不要交回" not in str(v.get("note") or "")
    assert "stuck_hint" not in v


def test_arrived_wins_even_when_the_screen_still_has_entries():
    """目标屏上有没点过的入口也照旧算「到了」：目标是「读到这一屏」，不是「把这一屏点空」。
    （反例守卫：别把 arrived 判成 continue，否则 6F 里那些「到了但没读全」的行会被继续催着往下点。）"""
    _targets("rail/rail-my-orders")
    v = _view(1)                                    # 停在 rail/rail-my-orders，这一屏有两条未访问 navigate
    assert v["has_unvisited_detail"] is True
    assert v["nav_gate"]["state"] == "arrived" and v["must_visit"] == []
    assert "business_status" not in v


# ---------- ② 没到、但有通往目标屏的入口 → 继续档，且优先指向那一条 ----------
def test_unreached_with_a_path_puts_the_target_ward_entry_first():
    """两条入口都能点，只有第二条 next 指向目标屏 → must_visit 里它排第一，
    note 点名「目标屏还没到」+ 哪一条通往它。"""
    _targets(PASSENGERS)
    v = _view(1)
    assert v["business_status"] == "incomplete"
    assert [m["label"] for m in v["must_visit"]] == ["乘车人与受让人", "查看订单 · 全季酒店（天津南站店）"]
    # 8L 之后收尾态（infeasible）这一档叫 resume：入口照给，但下一步是 reply，不是同 goal 再派一单
    assert v["nav_gate"]["state"] == "resume"
    assert v["no_rerun"] is True
    assert v["nav_gate"]["on_target"] == ["乘车人与受让人"]
    assert v["nav_gate"]["target_screens"] == [PASSENGERS]
    assert "还不是这次的目标屏" in v["note"] and "乘车人与受让人" in v["note"]
    assert "现在不要交回结论" in v["note"]


def test_wrong_branch_is_not_counted_as_not_clicked():
    """**这一条就是「点错分支不算没点」的钉子**：当前屏两个入口都不是通往目标屏的
    （next 指别的屏）→ 仍是继续档（这两个分支本身还得点），但 `on_target` 为空、note 明说
    「没有直达目标屏的入口、这些是别的分支」；不许因此判成「没点」或「到不了」。"""
    _targets("claims/hospital-reg-detail")           # 目标屏根本不在这一屏的 next 上
    v = _view(1)
    assert v["business_status"] == "incomplete"
    assert len(v["must_visit"]) == 2                 # 分支入口照旧是「还有得点」
    assert [m["label"] for m in v["must_visit"]] == ["查看订单 · 全季酒店（天津南站店）", "乘车人与受让人"]
    assert v["nav_gate"]["state"] == "resume"
    assert v["nav_gate"]["on_target"] == []
    assert "没有直达目标屏" in v["note"] and "别的分支" in v["note"]
    assert "到不了" not in v["note"]                  # 「到不了」只有连返回都没有时才能说


# ---------- ③ 没到、也没有入口：有返回 = detour（换分支），连返回都没有 = unreachable ----------
def test_no_path_but_with_back_is_a_detour_not_a_dead_end():
    """只会返回的详情页（目标在上一级某条分支上）：不拦交回，只给一句如实口径 —— 不是「到不了」。"""
    _targets("claims/hospital-reg-detail")
    back_only = [{"ref": "@e1", "label": "返回", "action": "back", "next": "rail/rail-my-orders"}]
    v = _view(1, page=ORDER, controls=back_only, text="点「查看订单」")
    assert v["nav_gate"]["state"] == "detour"
    assert v["must_visit"] == []
    assert "business_status" not in v
    report = v["nav_gate"]["report"]
    assert report.startswith(f"已到「{ORDER}」这一屏")
    assert "claims/hospital-reg-detail" in report and "回上一级" in report
    assert "到不了" not in report


def test_unreachable_is_only_said_when_nothing_leads_there():
    """既不是目标屏、也没有任何能通往它的控件（连返回都没有）→ 这才允许说「到不了」，并只许如实说。"""
    _targets("claims/hospital-reg-detail")
    v = _view(1, page=ORDER, controls=DETAIL, text="点「付款」")
    assert v["nav_gate"]["state"] == "unreachable"
    assert v["must_visit"] == []
    report = v["nav_gate"]["report"]
    assert "到不了" in report                  # 唯一许可说「到不了」的那一句
    assert "不说成页面上没有" in report          # 但不许把「没到」说成「页面上没有」
    assert "business_status" not in v           # 不拦交回：它已经没有下一步可点了


# ---------- ④ 不传 target_screens → 逐字就是老行为（评测其它用例 / 生产全走这条） ----------
def test_without_target_screens_behaviour_is_byte_for_byte_the_old_one():
    """没注入时 `_concluded` 走 `_gate_unvisited`：nav_gate 里没有 target_screens / on_target 这些新键，
    must_visit 保持原序、note 是原来那句 —— 8L 之前的 5 条 nav 测试断言的就是这一份。"""
    v = _view(1)
    assert nav.targets("s_target") == ()
    assert v["business_status"] == "incomplete"
    assert [m["label"] for m in v["must_visit"]] == ["查看订单 · 全季酒店（天津南站店）", "乘车人与受让人"]
    assert v["nav_gate"] == {"state": "resume", "screen": "rail/rail-my-orders", "attempts": 1,
                             "why": "", "blocked_visits": [], "report": ""}
    assert v["note"].startswith("这一屏还有 2 个没展开的入口")
    assert "目标屏" not in v["note"]


def test_injection_is_ignored_outside_the_eval_sandbox(monkeypatch):
    """生产不认：PAM_TEST_MODE 不是 1 时，同样的包报上来也不落地（认的判据只有 test_mode() 一处）。"""
    monkeypatch.delenv("PAM_TEST_MODE", raising=False)
    phone_use.set_targets_of_report(_run(0), {"target_screens": [ORDER]})
    assert nav.targets("s_target") == ()
    v = _view(1, page=ORDER, controls=DETAIL)
    assert "nav_gate" not in v                 # 没目标屏、这一屏也没有未访问入口 → 一个字段都不加
    assert "business_status" not in v


# ---------- ⑤ 熔断：目标屏没到 + 页面点不动 → 只许如实说「已到 X、目标屏 Y 没进到」 ----------
def test_fuse_with_targets_only_allows_the_truthful_report():
    """连续两屏没变且真动过手（steps>0）→ fuse；report 点名「已到 X、目标屏 Y 没进到、所以没读到」，
    note 是原来那句「别点、别原样交回」，must_visit 清空（不再给点不动的闸）。"""
    _targets(PASSENGERS)
    views = [_view(i, worked=True) for i in range(1, 4)]
    assert [v["nav_gate"]["state"] for v in views[:2]] == ["resume", "resume"]
    fused = views[2]
    assert fused["state_changed"] is False and fused["loop_warning"] == nav.STUCK_ON_SCREEN
    assert fused["nav_gate"]["state"] == "fuse"
    assert fused["nav_gate"]["target_screens"] == [PASSENGERS]
    assert fused["must_visit"] == []
    assert fused["nav_gate"]["blocked_visits"] == ["查看订单 · 全季酒店（天津南站店）", "乘车人与受让人"]
    report = fused["nav_gate"]["report"]
    assert report.startswith("已到「rail/rail-my-orders」这一屏")
    assert PASSENGERS in report and "没读到" in report
    assert "不说成已经看到" in report and "也不说成页面上没有" in report
    assert "不要再原样交回" in fused["note"]


# ---------- ⑥ 目标屏只在会话内存活：换例 reset 一并清掉 ----------
def test_targets_do_not_leak_to_the_next_case():
    _targets(ORDER)
    assert nav.targets("s_target") == (ORDER,)
    nav.reset()
    assert nav.targets("s_target") == ()
    fresh = _view(1, session="s_other")
    assert fresh["nav_gate"] == {"state": "resume", "screen": "rail/rail-my-orders", "attempts": 1,
                                 "why": "", "blocked_visits": [], "report": ""}
