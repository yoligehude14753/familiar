# CORE-NAV-SHALLOW-8L 之后的三处口径修复（每条都对着 8L 的一条实测形状，行号锚点用 core=adc874bd 核）。
#
# ① `_did_work` 只认「点了本屏的控件」：以前 steps>0 就算动过手，而 result.steps 把收尾那一步
#    （infeasible / failed / done）也算一步 —— V2-M07（ds）steps_log=[open_app, open_app, infeasible]、0 次 tap，
#    闸回「已熔断…不要再点『太原』」，而『太原』正是 trip/trip-list 上唯一通往详情页的控件。
#    同形态：V2-A01（home ×2 → 禁点「查看订单 · G1974 · 二等座」）、V2-E02（open_app ×2 → 禁点「去设置开启」）。
# ② 收尾态不再只说「继续」：结局 infeasible / failed 时 must_visit 照给，但附 resume + no_rerun（reply 从这一页接着做）；
#    同一个语义 key + 同一个屏 + 屏签名没变 + 上次结局 infeasible → 不派新单（V2-A01 同 goal 连派 3 次、每次 0 点击；
#    V2-M09 11 次 phone.use 里 7 个 run 零点击）；reply 可以带 target: {id, label}，手机按 id 点、老手机回落 label
#    （V2-A04 / M13 / PI02：点「查看转写」「查看物流」4–6 次全部 final==entry）。
# ③ must_visit 只收能走的入口：next 没报 / next 就是当前屏的 navigate 不进 must_visit（V2-C01 的「我知道了」点了 2 次回原屏）；
#    scroll 只在「滚过之后正文变长」时继续给，否则只允许 1 次（V2-M05 的「向上滑动看更多」×4）。
# ④ 收尾态优先于空转档（x1-gate-replay 的 S1 实测）：`[open_app, open_app, infeasible]` 走 resume（must_visit 照给 +
#    no_rerun + reply 指针），只有「没到收尾态却连发 open_app / home / back」才走 reroute（清空 must_visit + 换一页话术）。
#    否则 M07 / E02 那种形状既拿不到唯一入口，也没有「别再派同 goal」的指针。
#
# 用法：core/.venv/bin/python -m pytest tests/test_nav_gate_fixes.py -q
from __future__ import annotations

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.phone import phone_use, query_cache
from pam.phone import session_state as nav

SESSION = "s_fix"
LIST = [{"ref": "@e1", "label": "太原", "action": "tap", "next": "trip/trip-detail"},
        {"ref": "@e2", "label": "日期", "action": "tap", "next": "trip/trip-calendar"}]
DETAIL = [{"ref": "@e9", "label": "取消订单", "action": "tap"}]
GOAL = "看太原那趟行程在哪一站"


def _run(i: int = 1, *, session: str = SESSION, outcome: str = "infeasible", steps_log=None,
         page: str = "trip/trip-list", controls=None, progress=("滑到列表",), text: str | None = None,
         goal: str = GOAL) -> phone_use.Run:
    """模拟一次 phone.use：每次调用一个新 run（run_id 新），同一会话；收尾态用 outcome=infeasible（kind=not_done）。"""
    run = phone_use.Run(
        token="t_fix", run_id=f"prun_fix{i}", node_id="phone-1", goal=goal,
        ctx=ToolContext(session_id=session, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
        message_id=None, params={})
    phone_use.note_screen(run, app_name="行程", page=page, controls=LIST if controls is None else controls)
    for n, line in enumerate(progress, start=1):
        run.progress.append({"step": n, "text": line, "page": page})
    run.phase = phone_use.ENDED
    res = {"ok": outcome == "done", "outcome": outcome, "message": "步数用尽", "engine": "s1", "steps": 3}
    if steps_log is not None:
        res["steps_log"] = list(steps_log)
    if text is not None:
        res["page_text"] = text
    run.result = res
    return run


def _view(i: int = 1, **kw) -> dict:
    return phone_use._view_body(_run(i, **kw))


@pytest.fixture(autouse=True)
def _fresh():
    nav.reset()
    query_cache.reset()
    yield
    nav.reset()
    query_cache.reset()


# ---------- ① `_did_work` 只认点了本屏的控件 ----------
def test_did_work_counts_only_control_interactions():
    """`[open_app, open_app, infeasible]`（V2-M07 的原形）一个控件都没点 → `_did_work` False，闸绝不进熔断档。

    老口径 `steps>0 or progress` 把收尾那一步也算成「动过手」，于是把这些控件列进 blocked_visits（别再点）——
    8L 之后同样的输入落在 resume 档（入口照给 + 不重派），不是 fuse：断言钉的是「不进 fuse、不禁任何入口」。"""
    run = _run(1, steps_log=["open_app", "open_app", "infeasible"])
    _, _, got = phone_use._screen_facts(run)
    assert got is not None
    assert phone_use._did_work(run, got) is False
    v = phone_use._view_body(run)
    assert v["nav_gate"]["state"] != "fuse"
    assert v["nav_gate"]["blocked_visits"] == []
    assert "不要再点" not in str(v.get("note") or "")


def test_fuse_requires_real_tap():
    """真的点了这一屏上那条还没点过的入口（tap「太原」）、页面连着两次没变 → 才进熔断档。

    这是 ① 的反面守卫：熔断不是不能有，而是要有「真点过」作前提（否则闸就把没试过的入口列成「别再点」）。"""
    views = [_view(i, outcome="done", steps_log=[{"action": "tap", "label": "太原"}]) for i in (1, 2, 3)]
    assert [v["nav_gate"]["state"] for v in views[:2]] == ["continue", "continue"]
    assert views[2]["loop_warning"] == nav.STUCK_ON_SCREEN
    assert views[2]["nav_gate"]["state"] == "fuse"
    assert views[2]["nav_gate"]["blocked_visits"] == ["太原", "日期"]


def test_non_nav_spam_gets_back_note():
    """**没到收尾态**、连着两步只是 open_app（一个控件都没点到）→ 换那句「先 back 回上一级或换 App」，
    而且**不带 must_visit**（带就是又给了一个点不动的闸）。"""
    v = _view(1, outcome="done", steps_log=["open_app", "open_app"])
    assert v["nav_gate"]["state"] == "reroute"
    assert v["must_visit"] == []
    assert "先 back 回上一级或换 App" in v["note"] and "别在同一屏重开" in v["note"]
    assert "现在不要交回结论" not in v["note"]      # 这一档不是「去点入口」，是「换一页」
    assert "no_rerun" not in v                      # 收尾态才有 no_rerun：这一档只是「这一屏没入口」


def test_non_nav_spam_in_a_conclude_state_still_resumes():
    """**收尾态优先于空转档**（x1-gate-replay 的 S1 实测）：`[open_app, open_app, infeasible]` 不许落在 reroute ——
    那种屏上通常确实有一条能走的入口（V2-M07 的「太原」），must_visit 被清空、又没有 no_rerun，
    模型既拿不到唯一那条路、也没有「别再派同 goal」的指针（重派抑制只剩 _ended_dup 那道内存态兜底）。

    断言钉三件事：① 档位是 resume；② must_visit 照给（不清空）；③ no_rerun + reply 指针都在。"""
    v = _view(1, steps_log=["open_app", "open_app", "infeasible"])
    assert v["nav_gate"]["state"] == "resume"
    assert v["no_rerun"] is True and "phone.use reply" in v["resume"]
    assert [m["label"] for m in v["must_visit"]] == ["太原", "日期"]
    assert "先 back 回上一级或换 App" not in v["note"]
    assert "现在不要交回结论" in v["note"] and "phone.use reply" in v["note"]
    assert v["business_status"] == "incomplete"


# ---------- ② 收尾态：resume 不重派 / 同屏同目标去重 / reply 按 id 点 ----------
def test_infeasible_run_returns_resume_not_continue():
    """结局 infeasible + 这一屏还有能走的入口：must_visit 照给，但闸写 resume + no_rerun，
    并明说要 reply 从这一页接着做（V2-A01 同 goal 连派 3 次、每次 0 点击的直接对策）。"""
    v = _view(1)
    assert v["nav_gate"]["state"] == "resume"
    assert v["no_rerun"] is True
    assert v["business_status"] == "incomplete"
    assert [m["label"] for m in v["must_visit"]] == ["太原", "日期"]
    assert "phone.use reply" in v["resume"] and "不要用同一个 goal 重派 run" in v["resume"]
    assert "现在不要交回结论" in v["note"] and "phone.use reply" in v["note"]
    assert "stuck_hint" not in v                     # 第一次只是如实说


def test_done_outcome_keeps_the_plain_continue():
    """做完了（done）但还停在有入口的这一屏：口径不变，仍是原来那句 continue（这一档的边界不许被 resume 吃掉）。"""
    v = _view(1, outcome="done")
    assert v["nav_gate"]["state"] == "continue"
    assert "no_rerun" not in v and "resume" not in v


def test_same_goal_after_infeasible_deduped_then_allowed_after_screen_change():
    """同一会话 + 同一个语义 key + 同一屏 + 屏签名没变 + 上次结局 infeasible → 不派新单（回 no_rerun）；
    这一屏换了（走进详情页，签名变了）→ 放行，照常可以再派。"""
    first = _run(1, steps_log=["open_app", "infeasible"])
    phone_use._view_body(first)                       # 这一屏被观察一次（签名有了）
    first.rerun_key = phone_use._rerun_key_of({"action": "run", "goal": GOAL})
    assert first.rerun_key
    phone_use._note_ended(first)                      # finish() 里那一步（这里直接调，不搭整套调度）
    a = {"action": "run", "goal": GOAL}

    dup = phone_use._ended_dup(None, first.ctx, a)
    assert dup is not None
    assert dup["no_rerun"] is True and dup["cached"] is True
    assert dup["run_id"] == first.run_id
    assert "phone.use reply" in dup["hint"] and "infeasible" in dup["hint"]

    phone_use._view_body(_run(2, page="trip/trip-detail", controls=DETAIL))   # 屏换了
    assert phone_use._ended_dup(None, first.ctx, a) is None


def test_reply_target_by_control_id():
    """reply 可选 target: {id, label}：手机按 id 点，没 id 的老手机回落 label；没带 target 时一个字节都不变
    （8L V2-A04 / M13 / PI02：短 label 按原文精确匹配点不中，final==entry）。

    这里钉的是 Core 侧的三件事：只收 id / label 两个键、交给手机时挂在答复上、取一次就清掉（不跟着后面每一步走）。"""
    assert phone_use._reply_target({"id": "c7", "label": "查看转写"}) == {"id": "c7", "label": "查看转写"}
    assert phone_use._reply_target({"label": "查看物流"}) == {"label": "查看物流"}    # 老手机没有 id：回落 label
    assert phone_use._reply_target({"id": ""}) is None
    assert phone_use._reply_target(None) is None and phone_use._reply_target("查看转写") is None

    run = _run(7)
    run.reply_target = {"id": "c7", "label": "查看转写"}
    out = phone_use._take_target(run, {"text": "点开查看转写"})
    assert out["target"] == {"id": "c7", "label": "查看转写"} and out["text"] == "点开查看转写"
    assert run.reply_target is None                   # 取一次就清
    assert phone_use._take_target(run, {"text": "下一句"}) == {"text": "下一句"}


async def test_reply_target_rides_into_the_next_task(monkeypatch):
    """上一件已经收尾时，reply 的 target 只能写进下一件的目标里（新 run 认不出旧 run 的控件表）：
    目标里带着 id 与 label 原文，操作器才能按 id 点。"""
    seen: dict = {}

    async def fake_start(app, ctx, a, wait=True, **kw):
        seen.update(a)
        return {"run_id": "prun_next", "status": "queued"}

    monkeypatch.setattr(phone_use, "_start", fake_start)
    prev = _run(9)
    await phone_use._next_task(None, prev, "点开查看转写", prev.ctx, target={"id": "c7", "label": "查看转写"})
    assert "id=c7" in seen["goal"] and "查看转写" in seen["goal"]
    assert "从那里接着做" in seen["goal"]


# ---------- ③ must_visit 只收能走的入口 ----------
def test_must_visit_excludes_self_loop_control():
    """next 没报 / next 就是当前这一屏的 navigate 不进 must_visit，也不进 blocked_visits
    （V2-C01 的「我知道了」next_screen_id=None，却被当成「还有入口」，模型点了 2 次都回原屏）。"""
    nav.reset()
    controls = [{"ref": "@e1", "label": "我知道了", "action": "tap"},                            # 没报 next
                {"ref": "@e2", "label": "再来一次", "action": "tap", "next": "trip/trip-list"},   # next 就是这一屏
                {"ref": "@e3", "label": "太原", "action": "tap", "next": "trip/trip-detail"}]
    v = _view(1, controls=controls)
    assert v["has_unvisited_detail"] is True          # 信封口径不动：这一屏确实还有控件没点
    assert [m["label"] for m in v["must_visit"]] == ["太原"]
    assert v["nav_gate"]["blocked_visits"] == []


def test_scroll_counts_only_when_text_grows():
    """scroll 只有在「滚过之后这一屏的正文变长」时才算入口；滚了一屏什么都没多出来 → 只允许 1 次
    （V2-M05 的「向上滑动看更多」被点了 4 次）。"""
    nav.reset()
    controls = [{"ref": "@e1", "label": "向上滑动看更多", "action": "scroll"},
                {"ref": "@e9", "label": "返回", "action": "back", "next": "trip/trip-list"}]
    first = _view(1, controls=controls, text="正文" * 10, progress=("打开行程",))
    assert [m["label"] for m in first["must_visit"]] == ["向上滑动看更多"]    # 还没滚过：给一次

    same = _view(2, controls=controls, text="正文" * 10, progress=("滚动 down",))
    assert same.get("must_visit", []) == []          # 滚过、正文一个字没多：不再给（没入口就不写 must_visit）
    assert same["has_unvisited_detail"] is True      # 信封照旧（filter 只在 must_visit 这一层）

    grew = _view(3, controls=controls, text="正文" * 30, progress=("滚动 down",))
    assert [m["label"] for m in grew["must_visit"]] == ["向上滑动看更多"]   # 真多出正文了：它还能接着往下滚
