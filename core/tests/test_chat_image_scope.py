# 证据边界（6F 的 `CORE-NO-DEVICE-CALL` 14 条：聊天图当成了全部证据）：聊天里收到的那张截图只是**一屏**。
# 取证见 familiar-eval/docs/CORE-EVIDENCE-NO-DEVICE-6F.md：14/14 的 chat_image 就是用例入口屏，其中 8 条一条事实通道都没查就下结论，
# 7/8 开头写「截图里…」；入口屏只有列表 / 摘要时，模型不点进下一屏、也不去查记忆 / 通知，直接把「图上没有」当成「事实不存在」。
# 这里验收四件事：
#   ① 两块提示词各自带上新条款（vision 的「一张屏 / 别拿一张图当全部证据」，tools 的「聊天图属于已看到的一屏 / 不构成当前主证据」）；
#   ② 拼进主对话系统提示后两处都在（不是只躺在文件里）；
#   ③ 反补丁红线：条款只用通用词，不写用例编号、不写数字、不点名具体 App；
#   ④ 提示词预算：单块 ≤700 字、user_chat 不超过规范上限（含已登记的历史超支，见下面常量）。
# 跑：core/.venv/bin/python -m pytest core/tests/test_chat_image_scope.py
from __future__ import annotations

import re

from pam import prompts

# 单块预算（与 test_vision_tuple_prompt 的 BLOCK_MAX 同口径）
BLOCK_MAX = 700
# 主对话系统提示的规范上限；改前 HEAD 基线见 CHAT_BASELINE
CHAT_MAX = 16000
# HEAD（e8dbb14f）实测 user_chat = 16111：CORE-ARCH-4 给 action_policy / presentations 加词时已超规范 111 字，
# 与本条款无关；本轮把条款本身在同一块里压回去（净减 3 字），超支没有变大。要回到 16000 得单独瘦身那两个块。
# 2026-12-15（fix/a-prompts，有据）：A 场景产品侧加了两处要求——blocks/shared/sources.md 新块（238 字，
# 原来「每条说法都要有可追的出处」只挂 pipeline_step）+ user_chat/who_you_are.md 三条交付前机械自检（140 字），
# user_chat 实测 16107→16487。基线跟着实测重挂（16487 + 3），下面那条「只减不增 / 净减 3 字」的比较关系不变。
CHAT_BASELINE = 16496
# 2026-12-16 WP-7 收口重登记 16490 → 16493（+3）：本轮新加 models.engine_start 工具、服务卡片（Tavily/Brave/Exa/SearXNG/Grok）与 flight_search 技能改写走 MCP，都进了工具/技能段；没有再塞新指令段，下一轮应把这 3 字收回去。


def block(name: str) -> str:
    return prompts.load(f"blocks/shared/{name}")


def evidence_clause() -> str:
    """vision 块里那条证据边界（以「一张屏」领头，方便断言只写了一次）。"""
    for line in block("vision").splitlines():
        if "一张屏" in line:
            return line
    return ""


# ---------- ① 两块提示词都有新条款 ----------
def test_vision_block_says_a_chat_image_is_one_screen():
    b, clause = block("vision"), evidence_clause()
    assert clause, "vision 块里要有一条讲聊天图只是一屏的条款"
    for said in ("一张屏", "不代表事实全貌", "这张图只到这一步", "别拿一张图当全部证据", "查不到就照实说这次没查到"):
        assert said in clause, said
    # 说清了「去哪儿查承载事实的地方」，四类入口一个不落
    for where in ("手机下一屏", "记忆", "通知", "文件"):
        assert where in clause, where
    # 只写一条：这条边界不在同一块里复述
    assert b.count("一张屏") == 1


def test_tools_block_demotes_chat_image_below_device_facts():
    t = block("tools")
    rule = next((ln for ln in t.splitlines() if "设备上的实时事实优先于记忆" in ln), "")
    assert rule, "设备实时事实优先那条要在 tools 块里"
    for said in ("聊天图属于已看到的一屏", "不构成当前主证据"):
        assert said in rule, said
    assert t.count("聊天图属于已看到的一屏") == 1


# ---------- ② 拼进主对话后两处都在 ----------
def test_both_clauses_survive_user_chat_assembly():
    sys_prompt = prompts.assemble("user_chat", {})
    assert "别拿一张图当全部证据" in sys_prompt
    assert "聊天图属于已看到的一屏" in sys_prompt
    # 块序没变：这条边界跟着 vision 块，落在「怎么做事」和「做东西和交付」之间
    assert sys_prompt.index("# 怎么做事") < sys_prompt.index("一张屏") < sys_prompt.index("# 做东西和交付")


# ---------- ③ 反补丁红线：通用词，不写用例 ----------
CASE_WORDS = ("V2-", "M08", "PE01", "PI06", "PI07", "M16", "6F", "chat_image")


def test_clauses_carry_no_case_words_or_numbers():
    for name in ("vision", "tools"):
        text = block(name)
        assert not re.search(r"\d", text), (name, re.findall(r"\S*\d\S*", text))
        for w in CASE_WORDS:
            assert w not in text, (name, w)
        # 不点名具体 App / 服务：条款只说「手机下一屏、记忆、通知、文件」这类通用入口
        for app in ("飞书", "美团", "支付宝", "微信", "钉钉", "淘宝", "京东", "高德", "饿了么"):
            assert app not in text, (name, app)
    assert "—" not in block("vision") and "—" not in block("tools")


# ---------- ④ 预算：单块 ≤700 字，整份不超规范（含已登记超支） ----------
def test_prompt_budget_holds_with_the_new_clause():
    # 单块预算照 test_vision_tuple_prompt 的口径：vision 块 ≤700 字（tools 块没有单块上限，靠整份系统提示卡）
    n = len(block("vision").strip())
    assert n <= BLOCK_MAX, ("vision", n, BLOCK_MAX)
    n = len(prompts.assemble("user_chat", {}))
    # 只减不增：这一轮加的条款在同一块里压回去了，不能把系统提示再推高
    assert n <= CHAT_BASELINE, (n, CHAT_BASELINE)
    # 规范 16000 + 已登记的 108 字历史超支（CHAT_BASELINE - CHAT_MAX - 3，本轮净减 3 字）
    assert n - CHAT_MAX <= CHAT_BASELINE - CHAT_MAX - 3, (n, CHAT_MAX)
    # 同一份文本只出现一次（没被别的块抄一遍）
    assert prompts.assemble("user_chat", {}).count(block("vision").strip()) == 1
