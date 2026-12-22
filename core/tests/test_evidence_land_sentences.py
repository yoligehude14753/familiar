# 证据落地的「句数」守卫（CORE-EVIDENCE-LAND / 8L landing_over 回归）。
#
# 已实证的缺陷：旧的补写串是自带句号的独立一句 —— `（来自读到的文件）另外读到：2026-11-07。`，
# 每落一次就把正文句数 +1。8L qwen 线 V2-PE02：原文 5 句 / 140 字（上限 ≤5 句，正好合规），
# 补写 +25 字 → 6 句 / 165 字 → persona:length 判 fail。这是 landing_over（补写把行推过线）的第一例实证。
# 计划里写的「≤40 字 / 句数不变」当时只兑现了字数那一半。
#
# 现在的契约（turn/evidence.py）：括注形 `（来自读到的文件：2026-11-07）` 塞在最后一句的句末标点**前面**，
# 句末标点用原来那个 —— 句数不变；另有一道硬门：拼接后句数变多或超过这一轮的句数上限就整条不补
# （log: `evidence_skip length_over`）。
#
# 跑：cd core && .venv/bin/python -m pytest tests/test_evidence_land_sentences.py -q
from __future__ import annotations

import logging
from types import SimpleNamespace

from pam.guard import reply_length
from pam.turn import evidence as ev

# 读到的文件：排班表更新到哪一天（形状照真机回包：一栏一格）
FILE = "排班表 Excel\n更新时间\n2026-11-07"
TOOL = "file.read"          # label_of → 「读到的文件」
CC = "当月的换班"
ASK = "帮我看下这次的排班表，读到哪天了"

# 正文 5 句 / 140 字（与 8L qwen V2-PE02 同一形态：正好卡在 ≤5 句的线上）
FIVE = (
    "排班表我打开仔细看过了，十一月这一批的班已经定下来了。"
    "周一到周五都排的早班，早上八点开始，下午四点半收工回家。"
    "中间有两天要顶晚班，那两天会晚到九点多才能走，路上要留点时间。"
    "周末暂时还没人请假，先按现在这个排法一直走着，看着来。"
    "哪天有变化我提前一天在群里说一声，不用你天天盯着看了。"
)
# 旧写法（自带句号的独立一句）：留在这里当反证 —— 它才是把 5 句推成 6 句的那一下
OLD_TAIL = "（来自读到的文件）另外读到：2026-11-07。"


def _call(name: str = TOOL, text: str = FILE) -> dict:
    return {"name": name, "status": "ok", "content": text}


def _ctx(user: str = ASK) -> SimpleNamespace:
    return SimpleNamespace(audience="chat", turn={"user_text": user})


def _segs(text: str, mid: str = "msg_1") -> list[tuple[str, str]]:
    return [(mid, text)]


def _land(text: str = FIVE, *, user: str = ASK, max_sentences: int = 0, pol=None) -> str:
    segs = ev.apply_segments(_segs(text), ctx=_ctx(user), state={"tool_calls": [_call()]},
                             pol=pol, max_sentences=max_sentences)
    return segs[-1][1]


# ---------- ① 补写不再增加句数（8L V2-PE02 的回归）----------

def test_landing_does_not_add_a_sentence():
    """正文 5 句、上限 5 → 补完仍是 5 句，显式句数口径不判超。"""
    assert reply_length.sentences(FIVE) == 5 and reply_length.chars(FIVE) == 140
    got = _land(FIVE, max_sentences=5)
    assert got != FIVE, "这个样本本来就该补，不然这条用例钉不住东西"
    assert "2026-11-07" in got
    assert reply_length.sentences(got) == 5, "补写把句数推上去了：这一句又变成独立的第 6 句了"
    assert reply_length.chars(got) == 160  # 只多出括注那 20 字（旧写法是 +25 字）
    assert reply_length.check(got, max_sentences=5)["ok"] is True
    assert reply_length.check(got, max_sentences=5)["over"] == []


def test_the_old_form_would_have_pushed_it_over():
    """反证：同一行、同一句补写内容，旧写法（自带句号、接在正文末尾）就是 6 句 / 165 字 → fail。"""
    old = FIVE + OLD_TAIL
    assert reply_length.measure(old) == {"sentences": 6, "chars": 165}
    assert reply_length.check(old, max_sentences=5)["over"] == ["sentences=6>5"]
    # 新写法落在同一个位置，句数不动
    new = _land(FIVE, max_sentences=5)
    assert reply_length.sentences(new) < reply_length.sentences(old)


# ---------- ② 硬门：无处可嵌 + 正好卡线 → 不补，并留一条 evidence_skip ----------

def test_landing_respects_sentence_cap(caplog):
    """正文卡在 5 句上限、最后一段又只剩空白（没句子可嵌，只能另起一句）→ 原样返回 + evidence_skip。"""
    caplog.set_level(logging.INFO, logger="pam.turn.evidence")
    segs = [("msg_1", FIVE), ("msg_2", "\n\n")]
    out = ev.apply_segments(segs, ctx=_ctx(), state={"tool_calls": [_call()]}, max_sentences=5)
    assert out == segs, "这一补会多出一句，必须整条不放"
    assert "evidence_skip length_over" in caplog.text
    assert "sentences=6>5" in caplog.text


def test_landing_does_not_worsen_a_reply_that_already_overflows():
    """原文就已经超（8L 那 8 条 model_over）：补完还是那么多句 —— 不变差，事实照落地（拦了只是白丢一条事实）。"""
    segs = _segs(FIVE + "第六条。")
    assert reply_length.check(segs[-1][1], max_sentences=5)["over"] == ["sentences=6>5"]
    out = ev.apply_segments(segs, ctx=_ctx(), state={"tool_calls": [_call()]}, max_sentences=5)
    assert out != segs and "（来自读到的文件：2026-11-07）" in out[-1][1]
    assert reply_length.sentences(out[-1][1]) == 6  # 还是 6 句，没有被推到 7


# ---------- ③ 括注仍然说清「来自哪儿」 ----------

def test_landing_still_carries_source():
    """补完仍能从正文看出「来自读到的文件 / 屏幕」，且只报一个来源。"""
    got = _land(FIVE, max_sentences=5)
    assert "（来自读到的文件：2026-11-07）" in got
    assert got.count("（来自") == 1

    # 换一个来源（这轮注进来的屏原文）：标签跟着来源走，不是写死的
    segs = ev.apply_segments(_segs(FIVE), ctx=SimpleNamespace(audience="chat", turn={"user_text": ASK,
                                                                                 "screen_text": FILE}),
                             state={"tool_calls": []}, max_sentences=5)
    assert "（来自手机屏幕：2026-11-07）" in segs[-1][1]


def test_landing_keeps_the_models_words_verbatim():
    """只插不改：括注前面那段和原文逐字相同，句末标点还是原来那个（只是挪到括注后面）。"""
    got = _land(FIVE, max_sentences=5)
    assert got.startswith(FIVE[:-1])
    assert got.endswith("。")
    assert got[len(FIVE) - 1:] == "（来自读到的文件：2026-11-07）。"
    assert reply_length.chars(got) - reply_length.chars(FIVE) == reply_length.chars("（来自读到的文件：2026-11-07）")


# ---------- ④ 字数上限照旧 ----------

def test_landing_chars_still_capped():
    """[evidence].max_extra_chars 照旧生效：塞不下就不补；放宽后补的那一截不超过上限。"""
    tight = {"evidence.enabled": True, "evidence.max_extra_chars": 12, "evidence.max_items": 3}
    assert ev.settings(tight)["max_extra_chars"] == 12
    assert _land(FIVE, max_sentences=5, pol=tight) == FIVE, "括注 20 字 > 12 字，一句都不许补"

    loose = {"evidence.enabled": True, "evidence.max_extra_chars": 40, "evidence.max_items": 3}
    got = _land(FIVE, max_sentences=5, pol=loose)
    assert got != FIVE
    added = got[len(FIVE) - 1:-1]  # 括注本身（不含原来那个句号）
    assert reply_length.chars(added) <= 40 and added == "（来自读到的文件：2026-11-07）"
    # 字数上限踩到时也不许借机改句数
    assert reply_length.sentences(got) == 5
