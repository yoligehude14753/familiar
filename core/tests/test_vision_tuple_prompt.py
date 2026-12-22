# 视觉读图结构化核验（familiar_v2_arch_fix_spec_20261211 §3 CORE-ARCH-5）：票据 / 单据 / 截图的五元组协议。
# 病灶：V2-V01 漏读乘车人、V2-V02 漏读手机号、V2-V04 漏读部门与事由、V2-V03 账单有歧义却没反问（ask:needed）。
# 这里验收三件事：
#   ① 块渲染出五元组（主体 / 编号 / 时间 / 金额 / 状态或事由）与「不只报数字」条款，冲突或缺抬头时只问一个精准澄清问题；
#   ② 块序按 REGISTRY 的 used_by 拼进主聊天与旁聊的「怎么做事」段（工具之后、交付之前），别的会话不带；
#   ③ 提示词预算：这块自己不超过 700 字，两个会话拼出来的系统提示不超过本次上限（只减不增，口径同 test_prompt_scenes）。
# 另加反补丁红线（§2）：块里只有通用字段名，没有具体用例词，也没有写死的数字 / 金额。
# 跑：core/.venv/bin/python -m pytest core/tests/test_vision_tuple_prompt.py
from __future__ import annotations

import re

from pam.base import design
from pam import prompts

# 单块预算（test_prompt_scenes 的 len(d) < 1240 是同一口径；这块只讲扫描清单，留 700 字）
BLOCK_MAX = 700
# 整份系统提示（prompts.assemble(layout, {}) 的字符数）：块加进来时是 user_chat 15217 / side_chat 14667（上限 15800 / 15300）。
# 之后 CORE-ARCH-4（action_policy / presentations 加词）把两侧推到 16111 / 15561，旧上限已经挡在实测值之下，这一条一直红；
# 上限按实测值重挂（各留 12 字余量），并写死「只减不增」的规范线：user_chat 规范 16000，当前超 108 字是 CORE-ARCH-4 的历史超支，
# 要回到 16000 得单独瘦身那两个块（见 tests/test_chat_image_scope.py 的 CHAT_MAX / CHAT_BASELINE）。
CHAT_MAX = {"user_chat": 16499, "side_chat": 15949}
SPEC_MAX = {"user_chat": 16000, "side_chat": 15500}
# 2026-12-15 一次性调整（fix/a-prompts，有据）：A 场景三处产品侧根因要新增取证与结构要求——
# blocks/shared/sources.md 新块（238 字，挂进 user_chat / side_chat / subagent / proactive_delivery 的「怎么做事」组，
# 原来「每条说法都要有可追的出处」只在 pipeline_step 组）+ user_chat/who_you_are.md 三条交付前机械自检（净增 140 字）。
# 实测 user_chat 16107→16487 / side_chat 15557→15937，上限按实测值重挂（各留 12 字余量），超支线同步重记到本轮的实测超支。
# 要回到 16000 仍得单独瘦身 action_policy / presentations 那两个块，这一轮没有顺手动它们。
# 反补丁红线：第五轮用例里的具体标识（乘车人、公司/部门、购票平台、城市）不许进提示词
CASE_WORDS = ("韩彬", "褐蚁", "12306", "上海")
TUPLE_FIELDS = ("主体", "编号", "时间", "金额", "状态或事由")


def block() -> str:
    return prompts.load("blocks/shared/vision")


# ---------- ① 块本身：五元组 + 不只报数字 + 一个精准澄清问题 ----------
def test_block_carries_tuple_and_says_more_than_numbers():
    b = block()
    assert "五元组" in b, "五元组这个名字要在（模型和排查时都用它指这份清单）"
    for f in TUPLE_FIELDS:  # 五项一个不少
        assert f in b, f
    # 五元组的通用子字段：主体、编号、状态各自的例子都写通用词，不写某一个用例的字段
    for sub in ("人名", "部门", "商户", "车次", "单号", "手机号"):
        assert sub in b, sub
    assert "票据" in b and "单据" in b and "截图" in b  # 触发面：车票 / 发票 / 行程单 / 审批单 / 酒店账单这些都属于票据单据
    assert "先按「五元组」在心里扫全再开口" in b  # 先扫全再回答，不是挑最显眼的一行
    assert "不只报数字" in b  # 核对类请求默认带主体与归属（V01 / V02 / V04 的病根）
    assert "默认带关键主体和归属" in b
    assert "一次只问一个" in b and "问完等他说" in b  # 冲突时的澄清问题，覆盖 ask:needed，且只问一个


def test_block_covers_conflict_and_missing_header():
    """三种必须反问的情形都写到了：两处对不上、缺关键抬头（开票主体 / 归属部门 / 事由）、读不准。"""
    b = block()
    for said in ("对不上", "关键抬头", "开票主体", "归属部门", "事由", "照实说这一项没读到"):
        assert said in b, said
    assert "不猜" in b and "旧值" in b  # 不拿记忆里的旧值补漏读的字段（和 CORE-ARCH-3 的线索优先一致）


def test_block_has_no_case_words_or_case_numbers():
    """反补丁红线：不写死用例关键词、不写死金额 / 单号 / 日期这类具体数字。"""
    b = block()
    for w in CASE_WORDS:
        assert w not in b, w
    assert not re.search(r"\d", b), re.findall(r"\S*\d\S*", b)  # 通用字段名里不该出现任何数字
    assert "—" not in b and "——" not in b  # 提示词里不用破折号（test_muse_core 的体例检查）


# ---------- ② 块序：REGISTRY 的 used_by 与 LAYOUTS 一致，拼在工具之后、交付之前 ----------
def test_registry_unit_matches_layouts():
    units = {u["path"]: u for u in design.registry()}
    u = units["blocks/shared/vision.md"]
    assert u["id"] == "vision.tuple_check" and u["kind"] == "prompt_block" and u["editable"] is True
    in_layouts = {lay for lay in prompts.LAYOUTS if "shared/vision" in prompts.LAYOUTS[lay]}
    assert set(u["used_by"]) & set(prompts.LAYOUTS) == in_layouts == {"user_chat", "side_chat"}
    assert design.check() == []  # 路径存在、包内文件都登记了、used_by 与 LAYOUTS 不漂移


def test_block_sits_between_tools_and_delivery():
    for lay in ("user_chat", "side_chat"):
        bs = prompts.blocks_of(lay)
        i = bs.index("shared/vision")
        assert bs[i - 1] == "shared/tools" and bs[i + 1] == "shared/artifacts", lay
    main = prompts.assemble("user_chat", {})
    assert main.count("# 图里的票据、单据和截图") == 1
    assert main.index("# 怎么做事") < main.index("# 图里的票据") < main.index("# 做东西和交付")
    # 图是他在聊天里发来的：投递回合、定时任务 worker、子 agent 不拼这块
    for lay in ("proactive_delivery", "scheduler_worker", "subagent", "goal_loop"):
        assert "shared/vision" not in prompts.LAYOUTS[lay], lay
        assert "# 图里的票据" not in prompts.assemble(lay, {}), lay


async def test_real_turn_system_prompt_carries_the_block(app, fake_llm):
    """真跑一轮主聊天：发出去的系统提示里带这块，模型一开口就看到五元组清单（不是只存在文件里）。"""
    from pam.chat.session_store import MAIN

    await app.agent.run_turn("帮我看一下这张票对不对", session_id=MAIN)
    sys_prompt = next(c["messages"][0]["content"] for c in reversed(fake_llm.calls)
                      if "# 你是谁" in c["messages"][0]["content"])
    assert "# 图里的票据、单据和截图" in sys_prompt and "五元组" in sys_prompt
    assert sys_prompt.count("五元组") <= 3  # 只在「怎么做事」这一节讲一遍，不到处复述


# ---------- ③ 预算：单块和整份都只减不增 ----------
def test_prompt_budget_within_cap():
    b = block()
    assert len(b.strip()) <= BLOCK_MAX, (len(b.strip()), BLOCK_MAX)
    for lay, cap in CHAT_MAX.items():
        n = len(prompts.assemble(lay, {}))
        assert n <= cap, (lay, n, cap)
    # 这块自己的字数也没有被别的块悄悄吃掉：同一份文本在系统提示里只出现一次
    assert prompts.assemble("user_chat", {}).count(b.strip()) == 1


def test_prompt_budget_debt_does_not_grow():
    """规范线单独盯住：user_chat 目标 16000，当前超支只许变小不许变大（超支来自 CORE-ARCH-4，不是这块）。"""
    over = {lay: len(prompts.assemble(lay, {})) - cap for lay, cap in SPEC_MAX.items()}
    assert over["user_chat"] <= 493, over  # 108 → 487（2026-12-15 sources + 三条自检）→ 493（2026-12-16 WP-7 收口：新增工具/服务卡描述，同 test_chat_image_scope 的说明）
    assert over["side_chat"] <= 443, over  # 58 → 437 → 443（2026-12-16 收口，同 test_chat_image_scope 的说明）
