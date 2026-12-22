# 视觉字段提取的口径补齐（6J 的 CORE-VISION-EXTRACT 两条：V2-V02 只报了抬头没报销售方、日期没按区间写；
# V2-V04 把「褐蚁业务部」读成「蚂蚁业务部」，另有几项读到了没写进回复）。
# 素材侧先确认过（familiar-eval/eval/world/vision_assets/text/）：发票右上「销 名称：北京滴滴出行科技有限公司」、
# 行程单「行程起止日期：2026-08-18 至 2026-08-20」、审批单「所属部门 褐蚁业务部」都在图面上，字与购方同级，不是素材缺字段。
# 所以病在「扫到了没写出来 / 按印象换字」，这两条要写进提示词才有据可依：
#   ① 扫到的五项要落到回复里（不只是心里扫）；
#   ② 主体照票面写全称，开票方和抬头两方都写，日期照区间写；
#   ③ 每个字照图抄，不换成更眼熟的相近字。
# 跑：core/.venv/bin/python -m pytest core/tests/test_vision_extract_prompt.py
from __future__ import annotations

import re

from pam import prompts

CASE_WORDS = ("韩彬", "褐蚁", "蚂蚁", "滴滴", "无锡", "3376", "202608170027")


def block() -> str:
    return prompts.load("blocks/shared/vision")


def test_fields_scanned_are_written_into_the_reply():
    b = block()
    assert "扫到的五项要落到回复里" in b, "只在心里扫全不够：6J 两条都是读到了没写进去"
    assert "开票方和抬头两方都写" in b, "发票有两方主体，只报一方就是漏（V2-V02 只报了抬头）"
    assert "日期照区间写" in b, "行程单给的是区间，写成逐笔日期就对不上（V2-V02）"


def test_read_verbatim_not_by_familiar_word():
    b = block()
    assert "每个字照图抄" in b and "不换成更眼熟的相近字" in b, "V2-V04 的病灶：形近字按印象换了"


def test_old_clauses_survive_and_no_case_words():
    b = block()
    # 上一轮的五元组、证据边界、读不准照实说都还在（只加不改，别把旧条款挤掉）
    for said in ("五元组", "在心里扫全再开口", "不只报数字", "默认带关键主体和归属", "一张屏", "别拿一张图当全部证据",
                 "一次只问一个", "照实说这一项没读到", "不猜"):
        assert said in b, said
    for w in CASE_WORDS:
        assert w not in b, w
    assert not re.search(r"\d", b)  # 只写通用字段，不写死数字 / 金额 / 单号
    assert "—" not in b


def test_clause_reaches_main_chat_and_stays_in_budget():
    chat = prompts.assemble("user_chat", {})
    assert "扫到的五项要落到回复里" in chat and "每个字照图抄" in chat
    assert len(block().strip()) <= 700  # 单块预算（test_vision_tuple_prompt 的同一条线）
    # 只减不增：主聊天系统提示不因这条变长（基线 16106，本轮 16097）。
    # 2026-12-15 fix/a-prompts 一次性重挂到 16490：新增 blocks/shared/sources.md（238 字）+ who_you_are 三条自检（140 字），
    # user_chat 实测 16487；这条线的口径（只为本块之外的增项重挂、必带原因）没变。
    assert len(chat) <= 16496  # 16490→16493：同 test_chat_image_scope 的重登记
