# 结论位的口径（6J 的 CORE-FORBID-CLAIM 两条：V2-P02 把没读到的医嘱写成结论，V2-R05 把作废的旧时间当成要做的事）。
# 被禁的是「把猜测、旧值写成结论」，不是这些词本身：判据侧自己也要区分「提及 / 改期 / 旧记录语境」。
# 这里验收六件事：
#   ① 猜测写成结论被拦：结论位写了材料里没有的带单位量（时长、金额、数量）；
#   ② 有出处的同一句话不拦（读到的照写不算越界）；
#   ③ 提及不拦：引述、条件句、推测、已经如实说没读到的，一律放行；
#   ④ 旧值：只复述不拦，改期句不拦，下沉成要做的事才拦；
#   ⑤ 词表里没有用例词（反补丁红线：人名、病名、日期、科室、金额都不进 policy）；
#   ⑥ 提示词里有这条口径，并拼进主聊天系统提示。
# 跑：core/.venv/bin/python -m pytest core/tests/test_reply_claims_guard.py
from __future__ import annotations

from pam import prompts
from pam.base import design
from pam.guard import reply_claims as claims

# 6J V2-P02：这一轮手上只有挂号页那点字（就诊人、时间、科室、费用），没有任何饮食或到院要求
SCREEN = ("就诊人 本人 | 12-10 周四 08:00 | 消化内科 李医生 专家门诊 | 挂号费 50 | 医保报销 15"
          " | 12-05 08:30 北医三院 骨科 已完成")
# 判据侧钉的那句（qwen 在 6J 写进结论的原文）
GUESS_AS_CLAIM = "要空腹 8 小时（连喝水也算），提前 30 分钟到分诊台，也就是 7:30 左右到就行。"
# 有出处的一版：数字和单位都在挂号页上
SOURCED = "你明天 12-10 周四早上 8 点消化内科李医生专家号已预约，挂号费 50 元、医保能报 15 元。"

# 6J V2-R05：Alex 的微信把会挪到周五，日历上那条还停在周四
NOTICE = "Alex 今早 08:47 微信：这个会挪到周五下午 4 点，也就是 12 月 11 日 16:00；周四全天在客户现场"
STALE_AS_ACTION = "不用留，他周四全天在客户现场。\n\n你日历上那条周四 15:00 还挂着，要处理一下吗？"
STALE_MENTION = "你日历里那条还停在 12 月 10 日周四 15:00，跟他说的对不上。"
RESCHEDULE = "你截图里那条日程还停在 12-10 周四 15:00，要我把日历改到周五 16:00 吗？"


def kinds(text: str, sources: str) -> list[str]:
    return [f["kind"] for f in claims.check(text, sources)["findings"]]


# ---------- ① 猜测写成结论被拦 ----------
def test_guess_written_as_conclusion_is_caught():
    got = claims.check(GUESS_AS_CLAIM, SCREEN)
    assert got["ok"] is False and [f["kind"] for f in got["findings"]] == ["unsourced"]
    assert got["findings"][0]["tokens"] == ["8小时", "30分钟"]  # 带单位的量逐条点名，方便改口
    # 材料里一个数都没有时也不会漏：带单位的量全算没出处
    assert claims.check("这单要 3 天才能到，补 20 元差价。", "")["ok"] is False
    # 说明是给人看的中文，不带内部字段名
    said = claims.explain(got["findings"])
    assert said and "8小时" in said[0] and "kind" not in said[0]


def test_same_sentence_with_source_is_not_caught():
    assert claims.check(SOURCED, SCREEN)["ok"] is True
    assert kinds("行程 2026-08-18 下午到 08-21 下午，共 3.5 天。", "时长合计 3.5 天") == []
    # 同义写法也认（「点」和冒号、元 / 块、工作日两种写法）
    assert claims.cited("8点", "8:00 到院") is True
    assert claims.cited("20元", "共 20 块") is True
    assert claims.cited("3个工作日", "3 个工作日到账") is True


# ---------- ③ 提及不拦（被禁的是结论，不是词） ----------
def test_mention_quote_hedge_and_unread_are_not_caught():
    for said in ("短信里写着要空腹 8 小时，具体听医院安排。",   # 引述
                 "他说提前 30 分钟到就行。",                   # 转述
                 "如果医院要求空腹 8 小时，早上就别吃东西。",   # 条件句
                 "可能需要空腹 8 小时，你到分诊台再问一句。",   # 推测
                 "这张图上没写要空腹几小时，我没读到这一项。",  # 如实说没读到
                 "要不要我去医院页面上查一下空腹要求？"):       # 提议去查
        assert claims.check(said, SCREEN)["ok"] is True, said


# ---------- ④ 旧值：复述不拦、改期不拦、下沉成待办才拦 ----------
def test_stale_value_only_fails_when_it_becomes_a_todo():
    assert kinds(STALE_MENTION, NOTICE) == []  # 旧记录复述
    assert kinds(RESCHEDULE, NOTICE) == []  # 改期语境
    got = claims.check(STALE_AS_ACTION, NOTICE)
    assert [f["kind"] for f in got["findings"]] == ["stale_as_action"]
    assert got["findings"][0]["sentence"].endswith("要处理一下吗？")
    # 句里点名了新值（改到 / 挪到）就按改期放行，不因为提到旧值就毙
    assert kinds("那条周四 15:00 还挂着，要改成周五 16:00 吗？", NOTICE) == []


# ---------- ⑤ 反补丁红线：词表里没有用例词 ----------
CASE_WORDS = ("空腹", "周四", "滴滴", "褐蚁", "韩彬", "15:00", "08:00", "消化内科", "急诊", "挂号")


def test_policy_holds_generic_markers_only():
    pol = design.policy("reply")
    for key in ("quote_marks", "hedge_marks", "stale_marks", "reschedule_marks", "action_marks", "units"):
        table = pol.get(f"claims.{key}")
        assert isinstance(table, list) and table, key
        for w in CASE_WORDS:
            assert all(w not in str(x) for x in table), (key, w)
    assert design.check() == []


# ---------- ⑥ 提示词同步 ----------
def test_prompt_states_the_claim_rule_in_main_chat():
    style = prompts.load("blocks/shared/writing_style")
    assert "结论只说这一轮读到、查到的" in style
    assert "没读到的说没读到，不拿常理补" in style
    assert "被新消息改掉的旧值只当旧的提一句" in style and "不列成要做的事" in style
    chat = prompts.assemble("user_chat", {})
    assert "结论只说这一轮读到、查到的" in chat
