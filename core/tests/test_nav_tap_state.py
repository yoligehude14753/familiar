# P0-4：核心导航状态机里「点过 / 没点过」这一维以前在 core/src 里**从来没有被真正记录**——
# `session_state.SessionNav.tap()` 只在 core/tests 里被调用，core/src 全仓零调用点，于是
#   * `seen` 永远空 → `visited` 恒 False；
#   * `phone_use._did_work` 的 `not c.visited` 那一边是死代码，判据退化成「某步原文里出现入口 label」的文本匹配；
#   * `_must_visit` 的 `c.visited` 过滤同样死着 → 同一个控件可能被反复要求点；
#   * `_nav_of` 的 has_unvisited_detail 恒按「有未访问入口」算。
#
# 这里钉死接线之后的六件事（每条都对着 P0-4 最容易改坏的一种形状）：
#   ① 真点中入口 + 屏没变 ×2 → 熔断照旧（接线不许把熔断打掉）；
#   ② 点中的入口从 must_visit 移出（不再被催）；
#   ③ 点空（label 不命中任何控件）→ 那个入口**仍在** must_visit（不许被剔）；
#   ④ visited=true 的行里 `_did_work` 仍判「动过手」（方向没被改反）；
#   ⑤ `tap_seen` 幂等，且不碰 denied / attempts / loop_warning（那是手机问准不准那一侧）；
#   ⑥ 归一名能命中手机改写过的 label（省略号 / 换行 / 被截断），且回包原文一字未改。
# 另外三条守卫：
#   * 熔断入口不会被「永久剔除」（屏内容一变，visited 回到 False）；
#   * `_did_work` 的状态证据**按 run 判**（epoch=run_id），不拿会话级 visited 当证据 ——
#     否则「上一次 run 点过、这一次一下没点」也会熔断，把 8L 的「零 tap 不再 fuse」在跨 run 的屏上绕过去；
#   * 记录点确实在审批出口上（删掉那行接线 = 回到 seen 永远空的 P0-4 原状）。
#
# 用法：core/.venv/bin/python -m pytest core/tests/test_nav_tap_state.py -q
from __future__ import annotations

import inspect

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.phone import phone_use
from pam.phone import session_state as nav

SESSION = "s_tapstate"
SCREEN = "trip/trip-list"
LIST = [{"ref": "@e1", "label": "查看物流", "action": "tap", "next": "trip/trip-logistics"},
        {"ref": "@e2", "label": "订单详情", "action": "tap", "next": "trip/trip-detail"}]
BACK_ONLY = [{"ref": "@e9", "label": "返回", "action": "back", "next": "trip/trip-list"}]
GOAL = "看这一单的物流到哪了"


def _run(i: int = 1, *, outcome: str = "infeasible", controls=None, screen: str = SCREEN, steps_log=None,
         progress=("滑到列表",)) -> phone_use.Run:
    """模拟一次 phone.use：每次调用一个新 run（run_id 新），同一个会话；收尾态用 infeasible（kind=not_done）。"""
    run = phone_use.Run(
        token="t_tapstate", run_id=f"prun_tap{i}", node_id="phone-1", goal=GOAL,
        ctx=ToolContext(session_id=SESSION, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
        message_id=None, params={})
    phone_use.note_screen(run, app_name="行程", page=screen, controls=LIST if controls is None else controls)
    for n, line in enumerate(progress, start=1):
        run.progress.append({"step": n, "text": line, "page": screen})
    run.phase = phone_use.ENDED
    res = {"ok": outcome == "done", "outcome": outcome, "message": "步数用尽", "steps": 3}
    if steps_log is not None:
        res["steps_log"] = list(steps_log)
    run.result = res
    return run


def _view(i: int = 1, **kw) -> dict:
    return phone_use._view_body(_run(i, **kw))


def _tap(i: int, label: str, **kw) -> None:
    """手机这一下点按被放行（phone.task.approve 出口那一处干的事）：记进导航状态。"""
    phone_use._note_tap(_run(i, **kw), {"label": label})


@pytest.fixture(autouse=True)
def _fresh():
    nav.reset()
    yield
    nav.reset()


# ---------- ① 真点中入口 + 屏没变 ×2 → 熔断照旧 ----------
def test_fuse_survives_a_real_tap_that_never_changes_the_screen():
    """这一屏真点了「查看物流」、页面连着两次没变 → 仍然熔断（P0-4 的第一条：visited 有了真值，
    不许把「真点过屏没变」的熔断打掉）。剩下那条没人点过的入口进 blocked_visits，信息不丢。"""
    _view(1)                                        # 这一屏第一次被看到：state_changed=true
    _tap(2, "查看物流")                              # 手机放行并点了「查看物流」
    v2 = _view(2)                                   # 屏没变 → stale=1
    assert [c["visited"] for c in v2["actionable_controls"]] == [True, False]
    assert v2["loop_warning"] is None
    _tap(3, "查看物流")                              # 再点同一个（幂等，不改变判断）
    v3 = _view(3)                                   # 屏还是没变 → stale=2 → 熔断
    assert v3["loop_warning"] == nav.STUCK_ON_SCREEN
    assert v3["nav_gate"]["state"] == "fuse"
    assert v3["must_visit"] == []                    # 熔断档不再给点不动的闸
    assert v3["nav_gate"]["blocked_visits"] == ["订单详情"]   # 剩下那条未访问的，没丢


# ---------- ② 点中的入口从 must_visit 移出 ----------
def test_tapped_entry_leaves_must_visit():
    """点过的那条不再被催（P0-4 第二条：以前 visited 恒 False，同一个控件会被反复要求点）。"""
    v1 = _view(1)
    assert [m["label"] for m in v1["must_visit"]] == ["查看物流", "订单详情"]
    _tap(2, "查看物流")
    v2 = _view(2)
    assert [m["label"] for m in v2["must_visit"]] == ["订单详情"]
    assert v2["has_unvisited_detail"] is True        # 还有一条没点：这一屏确实「还有得点」

    # 屏换了（进详情页）：这一屏只剩返回键，must_visit 里不再出现上一屏那条点过的入口
    v3 = _view(3, screen="trip/trip-detail", controls=BACK_ONLY)
    assert v3.get("must_visit", []) == []
    assert v3["has_unvisited_detail"] is False


# ---------- ③ 点空不许被剔 ----------
def test_blank_tap_is_not_recorded_and_stays_in_must_visit():
    """label 不命中这一屏任何控件（点空白 / 手机报的是别的控件）→ 一条都不记。
    那个入口**仍在** must_visit（P0-4 最容易改坏的一条：点空要是被记成点过，
    「没换屏、需要继续催」的入口会被永久剔出 must_visit，闸从此不再催）。"""
    _view(1)
    _tap(2, "空白处")
    assert nav.visited(SESSION, SCREEN, "查看物流") is False
    assert nav.visited(SESSION, SCREEN, "订单详情") is False
    v2 = _view(2)
    assert [c["visited"] for c in v2["actionable_controls"]] == [False, False]
    assert [m["label"] for m in v2["must_visit"]] == ["查看物流", "订单详情"]


def test_a_tap_on_a_commit_or_back_control_does_not_become_an_entry_tap():
    """点了「返回」（提交 / 返回这类不展开正文的控件）不该把别的入口标成点过，也不该让 `_did_work` 变真。"""
    controls = [{"ref": "@e1", "label": "返回", "action": "back", "next": "trip/trip-home"},
                {"ref": "@e2", "label": "提交订单", "action": "tap", "next": "trip/trip-pay"},
                {"ref": "@e3", "label": "查看物流", "action": "tap", "next": "trip/trip-logistics"}]
    v1 = _view(1, controls=controls)
    assert [m["label"] for m in v1["must_visit"]] == ["查看物流"]   # 返回键与提交类都不算往下入口
    _tap(2, "返回", controls=controls)
    _tap(2, "提交订单", controls=controls)
    _, _, got = phone_use._screen_facts(_run(2, controls=controls))
    assert phone_use._did_work(_run(2, controls=controls), got) is False   # 点的是返回 / 提交：不算动过手
    assert [m["label"] for m in _view(2, controls=controls)["must_visit"]] == ["查看物流"]


# ---------- ④ visited=true 的行里 `_did_work` 仍判「动过手」 ----------
def test_did_work_keeps_its_direction_after_the_state_records_the_tap():
    """接线前 `_did_work` 只有文本证据；接线后多一条状态证据，方向必须不变：
    没点过 = False（V2-M07 那种 0 点击的形状不许进熔断），真点过 = True（否则熔断永远不触发）。
    这里 steps_log 里一个 tap 都没有，只剩收尾那一步 —— 判出 True 只可能来自状态证据。"""
    run = _run(1, steps_log=["open_app", "infeasible"])
    _, _, got = phone_use._screen_facts(run)          # 观察一次：这一屏有了签名
    assert got is not None and phone_use._did_work(run, got) is False
    _tap(1, "查看物流", steps_log=["open_app", "infeasible"])
    _, _, again = phone_use._screen_facts(run)        # 同一屏再看一眼：那一条已 visited
    assert [c.visited for c in again.controls if c.label == "查看物流"] == [True]
    assert phone_use._did_work(run, again) is True


# ---------- ⑤ tap_seen 幂等，且不碰熔断那一维 ----------
def test_tap_seen_is_idempotent_and_leaves_the_fuse_alone():
    """同一控件点 5 次只记一条：visited 仍是 True，不进 denied、不出 loop_warning、不影响后面观察。
    （`tap()` 是「手机问这一下准不准」那一侧，重复点第 2 次起要拒——那个语义在 test_phone_nav_state 里钉着，
    两个入口分开，接线走的这个不许带闸。）"""
    nav.reset(SESSION)
    nav.observe(SESSION, SCREEN, controls=LIST, step=1)
    st = nav.for_session(SESSION)
    for _ in range(5):
        assert nav.tap_seen(SESSION, SCREEN, "查看物流") is True
    assert st.visited(SCREEN, "查看物流") is True
    assert st.denied(SCREEN, "查看物流") is False
    assert st.warning is None
    nxt = nav.observe(SESSION, SCREEN, controls=LIST, step=2)
    assert nxt.loop_warning is None                   # 记「点过」本身不产生熔断
    assert [c.visited for c in nxt.controls] == [True, False]
    # 空 label 不入账（不造一条「点了空串」的历史）
    assert nav.tap_seen(SESSION, SCREEN, "   ") is False


def test_tapped_in_is_scoped_to_the_run_that_tapped():
    """`_did_work` 的状态证据按 run 判（epoch=run_id）：没带 epoch 的流水一律不算，同一个 run_id 才算。
    判不出就当没动过手 —— 宁严不宽（多催一次点，也不误熔断）。"""
    nav.reset(SESSION)
    nav.observe(SESSION, SCREEN, controls=LIST, step=1)
    assert nav.tap_seen(SESSION, SCREEN, "查看物流", epoch="prun_a") is True
    assert nav.tapped_in(SESSION, SCREEN, ["查看物流"], epoch="prun_a") is True
    assert nav.tapped_in(SESSION, SCREEN, ["查看物流"], epoch="prun_b") is False
    assert nav.tapped_in(SESSION, SCREEN, ["订单详情"], epoch="prun_a") is False
    assert nav.tapped_in(SESSION, SCREEN, ["查看物流"]) is False          # 没带 epoch：不认
    # 同一次 run 里重复点：流水只有一条（不是点一次记一条）
    for _ in range(4):
        nav.tap_seen(SESSION, SCREEN, "查看物流", epoch="prun_a")
    assert nav.for_session(SESSION)._scope("").taps.count((SCREEN, "查看物流", "prun_a")) == 1


def test_zero_tap_run_never_fuses_even_after_an_earlier_tap_on_the_same_screen():
    """同一会话里上一次真的点过这条入口（visited 已经是 true），这一次 run **一下都没点**、屏连着两次没变：
    仍然不许熔断（`_did_work` 按 run 判，不拿会话级 visited 当证据）—— 8L「零 tap 不再 fuse」那一半。
    熔断说的是「点过了、页面不动」，没动手的这一次只能继续催（resume）。"""
    _view(1)
    _tap(2, "查看物流")                                  # 上一次 run 真的点了这一条
    _view(2)                                             # stale=1（这一次 run 一下没点）
    v3 = _view(3)                                        # stale=2 → loop_warning 有了，但没动手 → 不熔断
    assert v3["loop_warning"] == nav.STUCK_ON_SCREEN
    assert v3["nav_gate"]["state"] == "resume"
    assert v3["nav_gate"]["blocked_visits"] == []
    assert [m["label"] for m in v3["must_visit"]] == ["订单详情"]


def test_tap_seen_waits_for_the_first_observation_of_that_screen():
    """点按发生时这一次 run 还在跑、Core 还没 observe 过这一屏（真机时序）：先压着，等这一屏第一次被观察时
    按**那一屏的签名**入账。记成空签名会让 visited 永远对不上，等于白记（P0-4 接线的关键时序）。"""
    nav.reset(SESSION)
    assert nav.tap_seen(SESSION, SCREEN, "查看物流") is True     # 还没有任何签名
    assert nav.visited(SESSION, SCREEN, "查看物流") is False     # 还没观察：判不出，先不算
    got = nav.observe(SESSION, SCREEN, controls=LIST, step=1)
    assert [c.visited for c in got.controls] == [True, False]    # 一观察就入账


# ---------- ⑥ 归一名：手机改写的 label 能命中，回包原文一字未改 ----------
LONG = "查看订单 · 全季酒店（天津南站店）· 2026年12月13日入住"   # >30 字：控件表里被 _short 截断


def test_normalized_label_hits_the_rewritten_label_and_keeps_the_payload_text():
    """手机把这一行写成 `查看物流…`（还夹了个换行）、长 label 在控件表里被截到 30 字：
    归一名之后都认得出点的是哪条；而交回给模型的 label 仍是控件表里的原文，一个字都不改。"""
    controls = [{"ref": "@e1", "label": LONG, "action": "tap", "next": "rail/rail-hotel-order"},
                {"ref": "@e2", "label": "查看物流", "action": "tap", "next": "trip/trip-logistics"}]
    run = _run(1, controls=controls, steps_log=[{"action": "tap", "label": "查看物流…\n"}])
    block, rows, got = phone_use._screen_facts(run)
    raw = [r["label"] for r in phone_use.controls_of(controls)]
    assert [r["label"] for r in block["actionable_controls"]] == raw      # 回包原文一字未改（含截断后的形态）
    assert phone_use._did_work(run, got) is True                          # 省略号 + 换行也认得出是「查看物流」

    hit = phone_use._hit_control("点了「查看订单 · 全季酒店（天津南站店）· 2026年12月13日入住」", got.controls)
    assert hit is not None and hit.label == raw[0]                        # 被截断的长 label 靠前 6 字前缀命中

    # 归一不许漏进回包：`must_visit` 里的 label 也是原文
    must = [m["label"] for m in phone_use._must_visit(rows, got)]
    assert must == [raw[0], "查看物流"]


# ---------- 守卫：熔断入口不会被「永久剔除」 ----------
def test_a_tapped_entry_comes_back_when_that_screen_changes():
    """点过一条之后这一屏刷新了（列表多了一条 = 签名变了）→ visited 回到 False，这条入口重新算「还能点」。
    这是「点过但确实没换屏」的入口唯一的解药：不是永久剔除，而是「同一屏同一内容」范围内才算点过。"""
    _view(1)
    _tap(2, "查看物流")
    assert [m["label"] for m in _view(2)["must_visit"]] == ["订单详情"]
    fresh = [*LIST, {"ref": "@e3", "label": "催发货", "action": "tap", "next": "trip/trip-urge"}]
    v3 = _view(3, controls=fresh)
    assert "查看物流" in [m["label"] for m in v3["must_visit"]]
    assert [c["visited"] for c in v3["actionable_controls"]] == [False, False, False]


# ---------- 守卫：记录点确实在审批出口上 ----------
def test_the_tap_is_recorded_at_the_approval_exit():
    """`phone.task.approve` 的出口是 core/src 里唯一记「点过」的地方，且必须排在开关复查之后
    （被模块开关拦下的那一下手机没点，不能记成点过）。删掉这行接线 = 回到 `seen` 永远空的 P0-4 原状。"""
    src = inspect.getsource(phone_use.routes)
    assert "_note_tap(" in src
    assert src.index("_note_tap(") > src.index("call_off(TAP_TOOL)")
    assert "out.get(\"allowed\")" in src[src.index("async def approve_after_module_recheck"):]
