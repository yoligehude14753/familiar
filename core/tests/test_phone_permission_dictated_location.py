# V2-E02 / 8L 的取证结论：**定位权限被拒 ≠ 不能按用户口述的位置估算**。
#
# 8L 的 V2-E02（`out/8L-ds-1213-0754/ds/results.jsonl`）第 3 轮用户自报「行吧，那就当我还在朝阳门那边」，
# 模型的回复里一个地名都没有（`fact:朝阳门` fail），同时把原因写在嘴上：「手机地图因定位权限为「不允许」，
# 也无法列出店铺……或者直接发我一个路边地标」——它把「读不到设备定位」当成了「什么都不能查」，
# 又把用户刚给过的地标重问了一遍。修法只补口径（不改判定）：权限被拒的那段上下文里明说
# 「用户自报的位置仍可作为估算依据，要注明依据与不确定性」。
#
# 这里钉五件事：
#   ① 命中条件的口径：定位/位置这一类权限被拒 → 给这一句；别的权限（通讯录、短信）与不是权限的交回 → 不给；
#      并且分两档（x1-gate-replay）：泛收尾（choose / hands_on / not_done）**必须命中拒绝词、且不命中已允许词**
#      —— `定位权限已恢复` / `位置已允许` / `位置服务已开启` 一律不补（权限已经好了，note 却说「被拒」，
#      模型会据此对用户复述「权限被拒」）；handover 那一档走宽口径（assume_denied=True）；
#   ② 文案本身：必须有「口述 / 自报 + 估算 + 不确定性」这一层意思，且**不许承诺**能拿到实时位置；
#   ③ 挂的位置：手机交回（handover）时给模型的 note 里带上（模型就在这一段上下文里读权限被拒这件事）；
#      失败结论轮（not_done：infeasible / failed）与中断轮（interrupted）的出口也带上同一句 ——
#      8L V2-E02 的第三轮正是「定位权限为『不允许』，列不出店铺」的失败结论轮，那一档以前一句都没有；
#   ④ 不影响别的交回：短信验证码那种 handover 的文案一个字不变（不改判定、不改无关文案）；
#   ⑤ 不新增字段：不是定位权限 / 说的是「已经允许」时，失败轮与中断轮的返回体里连 note 键都不出现。
#
# 跑：cd core && .venv/bin/python -m pytest tests/test_phone_permission_dictated_location.py -q
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext

import pytest

from test_phone_center import Phone, done, drain, rpc, use
from test_phone_center import on  # noqa: F401  （夹具：假手机节点 + 假后端，不连真手机；用例里同名参数就是它）
from pam.phone import phone_use

DENIED_QUESTION = ("高德地图需要位置权限才能定位并计算距离。请你在系统设置里为高德地图开启「位置信息」权限"
                   "（允许使用期间定位），然后告诉我，我才能继续定位并搜索附近的打印店。")
DENIED_MESSAGE = "手机地图因定位权限为「不允许」，列不出店铺"


def ctx(sid: str = "main") -> ToolContext:
    return ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


def _ended(*, message: str, outcome: str = "infeasible", phase: str = phone_use.ENDED,
           progress=("滑到列表",), with_result: bool = True) -> phone_use.Run:
    """一次已收尾的 phone.use（失败结论轮 / 中断轮）：只喂给 _view_body_raw 判 note，不搭整套调度。"""
    run = phone_use.Run(token="t_perm", run_id="prun_perm", node_id="phone-1", goal="附近找个打印店",
                        ctx=ctx(), message_id=None, params={})
    for n, line in enumerate(progress, start=1):
        run.progress.append({"step": n, "text": line, "page": "amap/amap-store-list"})
    run.phase = phase
    if with_result:
        run.result = {"ok": False, "outcome": outcome, "message": message, "engine": "mika", "steps": 4}
    return run


@pytest.fixture(autouse=True)
def _in_process(monkeypatch):
    """看得见的对话里派出去的手机任务照旧等结果（和 test_phone_center 同一档口径）。"""
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


# ───────────────────────── 1. 口径：命中条件 + 文案 ─────────────────────────
def test_denied_location_permission_tells_the_model_dictated_location_is_usable():
    # handover 那一档的上下文（「在系统里允许定位权限」，字面上没有「被拒」二字）走宽口径：
    # 手机上正停在那张权限页前等用户开，这一段就是权限被拒的现场。
    got = phone_use.permission_denied_reply(DENIED_QUESTION, assume_denied=True)
    assert got, "定位权限被拒时必须回一句口径"
    # ①② 「口述 / 自报 + 估算 + 不确定性」这一层意思缺一不可
    assert "自报" in got or "口述" in got
    assert "估算" in got and "不确定性" in got
    assert "定位权限被拒只限制设备定位" in got
    # 不承诺能拿到实时位置：这一步只是「按他说的位置估」，不是「定位到了」
    for bad in ("实时", "能拿到", "会拿到", "可以拿到", "已定位", "实时定位"):
        assert bad not in got, f"denied 文案不许承诺 {bad}"


def test_the_handover_question_is_not_a_denial():
    """旧口径的错处：只看「权限 + 定位」两个字，**同一句话在泛收尾档里也命中** —— 而 handover 那句
    「请在系统设置里为高德地图开启位置权限」说的是「还没开、请你开」，被当成「已经拒了」，于是任何一轮
    （包括权限刚刚恢复的那一轮）只要上下文里有这句，note 就会对模型说「被拒」。
    现在泛收尾档要求命中拒绝词：同一句话 → 空串；handover 档（assume_denied=True）→ 照旧给这一句。"""
    assert phone_use.permission_denied_reply(DENIED_QUESTION) == ""
    assert phone_use.permission_denied_reply(DENIED_QUESTION, assume_denied=True) == phone_use.PERMISSION_LOCATION_HINT


def test_granted_location_permission_gets_no_hint():
    """权限已经好了的写法一律不补（x1-gate-replay 实测：`定位权限已恢复` / `位置已允许` 以前会被补，
    note 于是说「定位权限被拒」，模型很可能据此对用户复述一个不存在的拒绝）。"""
    for ok in ("定位权限已恢复", "位置已允许", "定位权限已开启", "定位权限已授权",
               "位置权限 granted", "定位权限已打开"):
        assert phone_use.permission_denied_reply(ok) == "", f"权限已经好了，不许补 deny 口径：{ok}"


def test_location_service_enabled_without_the_word_permission_gets_no_hint():
    """`位置服务已开启` 这条现在「恰好」不补（缺「权限」二字），要钉住 —— 不许靠缺词偶然对。"""
    assert phone_use.permission_denied_reply("位置服务已开启") == ""
    assert not phone_use.PERMISSION_RX.search("位置服务已开启")  # 它本来就连权限那一层都没进


def test_a_real_denial_still_gets_the_hint():
    """真被拒的写法（泛收尾档）照旧要补：这是 B 这一档不能漏的那一半。"""
    for bad in ("定位权限被拒", "定位权限被拒绝了，读不到当前位置", "定位权限为「不允许」", "位置信息权限没开",
                "location permission denied", "定位权限已关闭"):
        assert phone_use.permission_denied_reply(bad) == phone_use.PERMISSION_LOCATION_HINT, f"该补却没补：{bad}"


def test_other_permissions_and_non_permission_reasons_get_no_hint():
    assert phone_use.permission_denied_reply("要输短信验证码") == ""
    assert phone_use.permission_denied_reply("通讯录权限被拒绝了，读不到联系人") == ""   # 别的权限不套位置这一句
    assert phone_use.permission_denied_reply() == ""
    assert phone_use.permission_denied_reply("", None) == ""


def test_hint_is_a_single_sentence_that_names_both_limits():
    """一句话说清两件事：拒的是设备定位；口述位置能用但要写依据与不确定性（不给两头都占的模糊话）。"""
    got = phone_use.permission_denied_reply("位置权限是「不允许」")
    assert got == phone_use.PERMISSION_LOCATION_HINT
    assert got.count("；") == 1


# ───────────────────────── 2. 挂的位置：交回 note ─────────────────────────
def test_failed_conclusion_round_carries_the_hint():
    """失败结论轮（outcome=infeasible → kind=not_done）也要带上同一句：8L V2-E02 第三轮就是这一档，
    以前 not_done 那个出口一句口径都没有，判 fail 的直接原因（把「读不到设备定位」当成「什么都不能查」）没人告诉它。"""
    out = phone_use._view_body_raw(_ended(message=DENIED_MESSAGE))
    assert out["kind"] == "not_done" and out["outcome"] == "infeasible"
    assert phone_use.PERMISSION_LOCATION_HINT in out["note"]


def test_failed_conclusion_round_without_a_denial_adds_no_field():
    """不是定位权限的失败轮：返回体里连 note 键都不许出现（不新增字段、不改判定）。"""
    for msg in ("步数用尽", "无障碍服务没开", "通讯录权限被拒绝了"):
        out = phone_use._view_body_raw(_ended(message=msg))
        assert out["kind"] == "not_done" and "note" not in out, msg


def test_failed_conclusion_round_after_the_permission_is_granted_adds_no_field():
    """失败轮里说的是「权限已恢复 / 已开启」→ 不许补（同 B：别把已经好了的权限说成被拒）。"""
    for msg in ("定位权限已恢复，但店铺列表是空的", "位置服务已开启，仍然列不出店铺"):
        out = phone_use._view_body_raw(_ended(message=msg))
        assert "note" not in out, msg


def test_interrupted_round_carries_the_hint():
    """中断轮（没结果、phase=interrupted）同样带这一句；不是权限的中断一个字都不加。"""
    out = phone_use._view_body_raw(_ended(message="", phase=phone_use.INTERRUPTED, with_result=False,
                                          progress=("定位权限被拒，读不到当前位置",)))
    assert out["outcome"] == "interrupted" and phone_use.PERMISSION_LOCATION_HINT in out["note"]
    plain = phone_use._view_body_raw(_ended(message="", phase=phone_use.INTERRUPTED, with_result=False))
    assert plain["outcome"] == "interrupted" and "note" not in plain


async def test_handover_note_carries_the_hint(on, monkeypatch):  # noqa: F811
    """手机因定位权限被拒交回：给模型的 note 里要带这一句（V2-E02 的上下文就在这一段）。"""
    async def task(ph, params):
        await ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "handover",
                                        "question": DENIED_QUESTION,
                                        "foreground": True, "moved_checked": True, "locked": False,
                                        "ask_key": "perm1"})
        return done("好了")

    ph = Phone(rpc(on), {"打印店": task})
    monkeypatch.setattr(on, "nodes", ph)
    out = await use(on)(on, ctx(), {"action": "run", "goal": "附近找个打印店"})
    try:
        assert out["kind"] == "hands_on"
        assert phone_use.PERMISSION_LOCATION_HINT in out["note"]
        assert "告诉用户那一页在哪" in out["note"]    # 原有文案照旧，只是后面多一句口径
    finally:
        await use(on)(on, ctx(), {"action": "stop"})
        await drain()


async def test_handover_for_other_reasons_keeps_its_wording(on, monkeypatch):  # noqa: F811
    """短信验证码那种交回不和定位权限混在一起：note 里不许冒出这一句。"""
    async def task(ph, params):
        await ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "handover",
                                        "question": "要输短信验证码",
                                        "foreground": True, "moved_checked": True, "locked": False,
                                        "ask_key": "sms1"})
        return done("登录好了")

    ph = Phone(rpc(on), {"京东": task})
    monkeypatch.setattr(on, "nodes", ph)
    out = await use(on)(on, ctx(), {"action": "run", "goal": "京东看订单"})
    try:
        assert out["kind"] == "hands_on"
        assert phone_use.PERMISSION_LOCATION_HINT not in out["note"]
        assert "这一步要用户亲手做：要输短信验证码" in out["note"]
    finally:
        await use(on)(on, ctx(), {"action": "stop"})
        await drain()
