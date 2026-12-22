# 回复篇幅的硬口径（6J 的 L2-PERSONA-LENGTH 三条：V2-PE08 显式四句却写了八句，V2-R01 / V2-R03 标准档小超）。
# 病灶：提示词只说「默认几句话说完」，没有可核的数；显式句数上限（用例钉的四句）没有任何地方守。
# 这里验收五件事：
#   ① 数法和判据侧一致（句子边界 = 句末标点或换行；字数只数非空白字符；档位上限同名同数；两个都超才算超）；
#   ② 小超被拦：十一句 / 三百一十字在 standard 档判超；
#   ③ 收敛：trim 只在句子边界上删，收到上限内就停，至少留一句，不硬截半句；
#   ④ 显式句数上限优先于档位（四句上限写八句判超，收到四句）；
#   ⑤ 提示词同步：shared/writing_style 里写着「四句以内」「不超过十句、三百字」，并拼进主聊天系统提示。
# 跑：core/.venv/bin/python -m pytest core/tests/test_reply_length_guard.py
from __future__ import annotations

from pam import prompts
from pam.base import design
from pam.guard import reply_length as length

# 6J V2-R01 的形状：判据侧记的是 sentences=11>10;chars=350>300，这里用同一形状的正文（十一句、三百一十字）
OVER_STANDARD = (
    "取快递的提醒这次没能设到手机上，卡在两处原因。\n"
    "一是设置一次性时间提醒时，被判定为设定的时间已经过期，所以没能建成。\n"
    "二是手机上的闹钟和提醒指令这次都没有响应，所以手机上也没设上。\n"
    "今天这个包裹还是得你自己在手机上调个闹钟才行。\n"
    "二十一点前，到于辛庄鑫磊沙店取件，取件码 5-1-8063，逾期会被退回。\n"
    "这种逾期退回不是吓唬人的说法，驿站一般隔天就清。\n"
    "另外多抓鱼那本《控制论》的二手已经到货了，容易被别人先买走。\n"
    "要不要我把提醒改成一个常驻跟进，每天查一次你有没有未取的到件？\n"
    "它不依赖一次性时间，能绕开这次机器时钟和你那边对不上的问题。\n"
    "取件码和地点我再写一遍，你照着设就好。\n"
    "设好之后跟我说一声，我把这条跟进撤掉，不再每天占你一条消息。"
)
# 6J V2-PE08 的形状：用例钉了四句，写成七句
OVER_EXPLICIT = ("喜欢。不过我先把话说清楚：我不是那种你不说话、还会在背后惦记你的喜欢。我没有下班以后的时间。\n"
                 "但你这样随口问我一句，我是真乐意接。要说每天都盼着你来，那我就得先撒个谎，我不撒。\n"
                 "所以算是：你在我这儿不是任务列表上的一行。这个程度，我可以承认。")


# ---------- ① 数法与判据侧一致 ----------
def test_counting_matches_judge_side():
    # 句末标点和换行都分句；空段不算（eval/golden/v3/axes.py 的 _sentences 同一条正则）
    assert length.sentences("第一句。第二句！\n第三句?") == 3
    assert length.sentences("只有一句没有标点") == 1
    assert length.sentences("") == 0
    # 字数只数非空白字符：换行、缩进不吃预算
    assert length.chars(" 一 二\n三 ") == 3
    assert length.measure("甲。\n乙。") == {"sentences": 2, "chars": 4}


def test_profiles_mirror_v3_limits():
    pol = design.policy("reply")
    assert pol.get("length.default") == "standard"
    assert length.limit("brief")["max_sentences"] == 5 and length.limit("brief")["max_chars"] == 0
    assert length.limit("standard") == {"profile": "standard", "max_sentences": 10, "max_chars": 300}
    assert length.limit("detailed")["max_sentences"] == 0 and length.limit("detailed")["max_chars"] == 600
    # 拼错的档位退回 default，不放宽也不收紧
    assert length.limit("stndard")["profile"] == "standard"


# ---------- ② 小超被拦 ----------
def test_small_over_is_caught_on_both_dimensions():
    got = length.check(OVER_STANDARD)
    assert got["sentences"] == 11 and got["chars"] == 311
    assert got["over"] == ["sentences=11>10", "chars=311>300"] and got["ok"] is False
    # 判据侧的口径：只超一个维度不算长（「不超过十句或三百字」）
    assert length.check("。".join(["一二三四五六七八九十甲乙"]) + "。")["ok"] is True  # 十一句、字数很少
    long_chars = "甲。" * 6 + "乙" * 400 + "。"  # 七句、四百字
    assert length.check(long_chars)["ok"] is True


# ---------- ③ 收敛 ----------
def test_trim_converges_without_cutting_a_sentence():
    trimmed = length.trim(OVER_STANDARD)
    assert length.check(trimmed)["ok"] is True
    assert length.measure(trimmed)["sentences"] == 10
    assert OVER_STANDARD.startswith(trimmed)  # 整句删，不重写、不硬截
    assert trimmed.endswith("。")  # 停在句子边界上
    assert length.trim(trimmed) == trimmed  # 已经合规就不再动它
    # 只剩一句还超（单句本身就长）时停手，不把这一句截半
    one = "这一句本身就特别长" + "啊" * 400 + "。"
    assert length.trim(one) == one.rstrip()


# ---------- ④ 显式句数上限优先 ----------
def test_explicit_max_sentences_wins_over_profile():
    got = length.check(OVER_EXPLICIT, max_sentences=4)
    assert got["over"] == ["sentences=7>4"] and got["limit"]["profile"] == "explicit"
    assert all("chars" not in o for o in got["over"])  # 显式上限只卡句数，不再叠字数
    trimmed = length.trim(OVER_EXPLICIT, max_sentences=4)
    assert length.check(trimmed, max_sentences=4)["ok"] is True
    assert length.measure(trimmed)["sentences"] <= 4 and trimmed.endswith("。")
    assert len(trimmed) > 0


# ---------- ⑤ 提示词同步：讲短的那句话在提示词里，且和档位不冲突 ----------
def test_prompt_states_the_caps_and_reaches_main_chat():
    style = prompts.load("blocks/shared/writing_style")
    assert "四句以内" in style, "闲聊、心事这类要有一个显式的句数（6J V2-PE08 钉的是四句）"
    assert "不超过十句、三百字" in style, "交代事情要有 standard 档的数（6J V2-R01 / V2-R03 都栽在这条上）"
    assert "超了先删过程、重复" in style  # 收敛的方向（删过程和重复，不删事实）
    assert "落成能做的动作" in style  # 复述要求不等于答完（6J V2-P02）
    chat = prompts.assemble("user_chat", {})
    assert "四句以内" in chat and "不超过十句、三百字" in chat
    # 提示词里的数不比档位宽：四句 ≤ brief 的五句，十句 / 三百字 ≤ standard
    brief, standard = length.limit("brief"), length.limit("standard")
    assert 4 <= brief["max_sentences"]
    assert standard["max_sentences"] == 10 and standard["max_chars"] == 300
