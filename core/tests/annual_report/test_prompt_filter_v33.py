# x3-prompt-filter 单测（契约 v3.3 §6 高频 Prompt 3–5 条）：年度高频 Prompt 的四道闸 + 人话优先打分。
#   闸 1 清洗：跨 Agent 注入前缀（整条丢）+ 行首「用户：」标签 + 首尾标点统一；
#   闸 2 形态：命令行 / 日志 / 代码片段（整条丢）；
#   闸 3 频次：count == 1 且整条 > 60 字的一次性长文（整条丢）；
#   闸 4 去重：前 12 字相同视为同一条（计次相加、取最短的写法）。
# 追这个 bug 的起因：本机 p4.png 正中央最大字是 `Another Claude session sent a message: B2-2 我接了
# （云电脑查看器黑边/比例）(×3)`，后面 4 条全是 count=1 的一次性运维排查长指令——那些是子 Agent 的系统注入
# 和临时动作，不是用户的高频习惯。
# 纪律：只用内存里造的假 census，不读真实 $HOME、不联网、不调模型。
from __future__ import annotations

from pam.annual_report import themes
from pam.annual_report.themes import (
    PROMPT_DEDUP,
    PROMPT_MAX,
    PROMPT_ONCE_LEN_MAX,
    _cjk_ratio,
    _dedup_key,
    _prompt_score,
    extract_prompts,
)

# ---------------------------------------------------------------- 夹具

# 两条真口头禅（各 3 次）+ 一条同义重复 + 一条带说话人标签的重复
CHIME_A = "先读 CLAUDE.md 再动代码"
CHIME_B = "别自己发挥，按 AGENTS.md 的规范来"
VARIANT_A = "先读 CLAUDE.md 再动代码，别猜"
SPEAKER_A = "用户：先读 CLAUDE.md 再动代码"

# count == 1 的 25 字短指令：像人话口吻，保留
SHORT_ONCE = "把我刚才说的那版方案整理成一页文档，今天下班前发我"

# count == 1 的 68 字一次性运维排查：整条丢
LONG_ONCE = (
    "帮我排查一下云电脑查看器黑边比例不对的问题，把分辨率、缩放比例和显卡驱动都过一遍，"
    "再对照上周的截图逐项确认，最后写一段结论发到群里说清楚"
)

# 跨 Agent 的系统注入（真机上出现了 3 次，靠频次闸拦不住，只能整条丢）
INJECT = "Another Claude session sent a message: B2-2 我接了（云电脑查看器黑边/比例）"

# 一次性运维命令：管道 + python3 - 现场解析 JSON
OPS_CMD = (
    'curl -s http://127.0.0.1:3210/api/health | python3 -c '
    '"import sys,json;print(json.load(sys.stdin))" 顺手看下 univpn 状态'
)


def _census(pool: list[str] | None = None, *, phrases: list[str] | None = None) -> dict:
    """假 census：只给 Prompt 抽取用得到的那几个键，别的块一律不参与。"""
    census: dict = {"prompt_pool": list(pool or []), "keywords": {"phrases": list(phrases or [])}}
    return census


MIXED_POOL: list[str] = [
    CHIME_A, CHIME_A, CHIME_A,          # 真口头禅 A：3 次
    CHIME_B, CHIME_B, CHIME_B,          # 真口头禅 B：3 次
    VARIANT_A,                          # 同义重复：前 12 字与 A 相同 → 计次相加
    SPEAKER_A,                          # 带「用户：」标签的重复 → 洗掉标签后仍属 A
    INJECT, INJECT, INJECT,             # 注入：3 次也一条都不许进结果
    OPS_CMD,                            # 命令行：整条丢
    LONG_ONCE,                          # count=1 的 68 字长文：整条丢
    SHORT_ONCE,                         # count=1 的 25 字短指令：保留
]


# ---------------------------------------------------------------- 混合语料的总验收
def test_mixed_corpus_keeps_two_chimes_plus_short_instruction():
    """混合语料只留那 2 条有重复事件支持的口头禅；一次性短指令也不再升为“常说”。"""
    got = extract_prompts(_census(MIXED_POOL))
    texts = [row["text"] for row in got]

    assert texts == [CHIME_A, CHIME_B]                    # 人话优先：A > B；单次短指令不上常说
    assert len(got) == 2                                  # 不拿注入或一次性原话凑数

    # A 的次数 = 3 次原话 + 1 次同义重复 + 1 次带「用户：」标签的重复
    assert got[0] == {"text": CHIME_A, "count": 5}        # 同一条取最短的写法
    assert got[1] == {"text": CHIME_B, "count": 3}

    joined = "".join(texts)
    for noise in ("Another Claude session", "B2-2 我接了", "云电脑查看器", "univpn", "curl", "python3",
                  "分辨率", "显卡驱动", "别猜"):
        assert noise not in joined


def test_injection_prefix_dropped_even_at_high_frequency():
    """注入前缀命中即整条丢：出现 5 次（比真口头禅还高频）也不会出现在结果里，后面那句人话一起丢。"""
    prefixes = [
        "Another Claude session sent a message: B2-2 我接了（云电脑查看器黑边/比例）",
        "Another agent sent a message: 云电脑查看器的黑边问题我这边看着正常",
        "Message Type: task-notification\nSender: agent-lead\n把年度报告的字数基线重新跑一遍",
        "Background (from the session that started this one)\n先把这个脚本的注释补齐再提交",
        "<task-notification>先跑一遍单测再发版</task-notification>",
        "<system-reminder>先跑一遍单测再发版</system-reminder>",
        "This session is being continued from a previous conversation: 先跑一遍单测再发版",
        "Caveat: 先跑一遍单测再发版",
        "tool_result: 先跑一遍单测再发版",
    ]
    for raw in prefixes:
        pool = [raw] * 5 + [CHIME_A, CHIME_A]
        texts = [row["text"] for row in extract_prompts(_census(pool))]
        assert texts == [CHIME_A], f"注入漏进来了：{raw!r} → {texts}"


# ---------------------------------------------------------------- 闸 2：命令行 / 日志 / 代码
def test_command_log_and_code_shapes_dropped():
    """命令行 / 日志 / 代码片段整条丢：反引号、$(、管道、&&、sudo、curl、python3 -、npm、git diff、
    ===、Traceback、ERROR、{"、[{、以及以 - / > / | 开头的行，后面跟着的那句人话也不救。"""
    shapes = [
        "`npm run build` 跑一下再发版",
        "看下这个 $(pwd) 到底在哪个目录",
        "curl -s http://127.0.0.1:8080/health | python3 -m json.tool",
        "先 sudo 装一下依赖再跑单测",
        "git diff 看一眼再提交",
        "=== 基线数据 ===\n再把字数基线重跑一遍",
        'Traceback (most recent call last):\n先看下是不是空指针',
        "ERROR: 连接超时，重试一下看看",
        "WARN 这条日志是不是同一批请求带出来的，查一下",
        '{"ok": false} 这个响应不对，查一下',
        '[{"a": 1}] 这个数组不对，查一下',
        "- 先读 CLAUDE.md 再动代码",
        "> 先跑一遍单测再发版",
        "| 字段 | 值 |\n把这个表格整理成人话",
        "先跑一遍单测 && 再谈发版",
    ]
    for raw in shapes:
        assert extract_prompts(_census([raw] * 3)) == [], f"命令/日志片段漏进来了：{raw!r}"


def test_pure_command_pool_returns_empty():
    """池子里全是命令与注入时返回空（不许拿它们凑数）。"""
    pool = [INJECT, OPS_CMD, "Traceback (most recent call last): 先看日志", "<system-reminder>先跑单测</system-reminder>"]
    assert extract_prompts(_census(pool)) == []


# ---------------------------------------------------------------- 闸 3：一次性长文
def test_one_off_long_text_dropped_and_short_one_off_not_displayed_as_habit():
    """v3.3 收严：**整条原始长度 > 60 字就不参与挖掘**（成段贴的需求/派单不是口头禅）。

    这条是 2026-12-16 真实盘面逼出来的：用户成段贴的派单被断句后，碎片
    「用户要求：**把所有功能做完」被当成高频习惯印到了 P4 最大字上。
    """
    assert len(LONG_ONCE) > PROMPT_ONCE_LEN_MAX
    assert len(SHORT_ONCE) <= PROMPT_ONCE_LEN_MAX
    assert extract_prompts(_census([LONG_ONCE, SHORT_ONCE])) == []
    assert extract_prompts(_census([LONG_ONCE, SHORT_ONCE, SHORT_ONCE])) == [
        {"text": SHORT_ONCE, "count": 2}]
    # 同一条长指令重复多少次都不进池（不再靠「说两次就救回来」）
    got = extract_prompts(_census([LONG_ONCE, LONG_ONCE + " 补一句", LONG_ONCE + " 再补一句"]))
    assert got == []


# ---------------------------------------------------------------- 闸 4：去重 / 合并
def test_dedup_merges_first_twelve_chars_and_takes_shortest():
    """前 12 字相同合并成一条：计次相加、取最短写法、首尾标点统一、去掉行首「用户：」。"""
    assert _dedup_key(VARIANT_A) == _dedup_key(CHIME_A)
    assert len(_dedup_key(CHIME_A)) <= PROMPT_DEDUP
    got = extract_prompts(_census([VARIANT_A, CHIME_A, SPEAKER_A + "。", "「先读 CLAUDE.md 再动代码」"]))
    assert got == [{"text": CHIME_A, "count": 4}]


def test_different_beyond_twelve_chars_are_two_rows():
    """前 12 字不同就是两条，不会并成一条。"""
    a = "把这版文案里的英文术语全换成中文"
    b = "把这版文案的标题再短一点，别超过十个字"
    assert _dedup_key(a)[:6] != _dedup_key(b)[:6]
    got = extract_prompts(_census([a, b, a, b]))
    assert {row["text"] for row in got} == {a, b}


# ---------------------------------------------------------------- 打分：人话优先
def test_score_prefers_plain_chinese_and_penalizes_long_sentences():
    """同样出现 2 次：纯中文短句 > 夹英文的 > 长句（长度惩罚封顶，只降权不判死）。"""
    pure = "先把单测跑全再发版"
    mixed = "先跑一遍 smoke 用例再发版"
    long_body = "先把完整的单测和集成测试都跑一遍再谈发版" + "，另外把日志也贴到评论里" * 2
    assert len(long_body) <= themes.PROMPT_LEN_MAX
    got = extract_prompts(_census([pure, pure, mixed, mixed, long_body, long_body]))
    assert [row["text"] for row in got] == [pure, mixed, long_body]
    # 打分公式按文档写的来：count * 2 + 中文占比 * 3 - 长度惩罚
    assert _cjk_ratio(pure) == 1.0
    assert _prompt_score({"text": pure, "count": 2}) > _prompt_score({"text": long_body, "count": 2})
    assert _prompt_score({"text": pure, "count": 2}) > _prompt_score({"text": mixed, "count": 2})
    # 频次仍然是主信号：出现 3 次的长句压得过出现 2 次的短句
    assert _prompt_score({"text": long_body, "count": 3}) > _prompt_score({"text": pure, "count": 2})


# ---------------------------------------------------------------- 形状 / 边界
def test_shape_bounds_and_determinism():
    """对外形状只有 text / count，条数 ≤ 5，同样的池子跑两次逐字相同。"""
    got = extract_prompts(_census(MIXED_POOL))
    assert 2 <= len(got) <= PROMPT_MAX
    for row in got:
        assert set(row) == {"text", "count"}
        assert isinstance(row["count"], int) and row["count"] >= 2
        assert 1 <= len(row["text"]) <= themes.PROMPT_LEN_MAX
    assert got == extract_prompts(_census(MIXED_POOL))
    # 上限：7 条不同口头禅各 3 次，只出 5 条
    many = [f"把这个模块的第{i}段注释补齐再提交" for i in range(7)]
    assert len(extract_prompts(_census([line for line in many for _ in range(3)]))) == PROMPT_MAX


def test_empty_and_broken_inputs_return_empty():
    """空池 / 非 dict 入参 / 只有关键词短语时都返回空，不抛异常也不编。"""
    assert extract_prompts({}) == []
    assert extract_prompts(None) == []          # type: ignore[arg-type]
    assert extract_prompts({"prompt_pool": []}) == []
    assert extract_prompts({"prompt_pool": ["   ", "\n\n"]}) == []
    assert extract_prompts(_census([], phrases=["先读", "分支"])) == []


# ---------------------------------------------------------------- 真机 p4 回归语料
def test_p4_incident_corpus_regression():
    """复刻本机 p4.png 的语料：1 条注入（3 次）+ 4 条 count=1 的一次性运维指令，只留那句真口头禅。"""
    pool = [
        INJECT, INJECT, INJECT,
        OPS_CMD,
        "帮我排查一下 univpn 连不上的问题，先看客户端日志再重启服务，然后确认内网路由和证书有效期都正常，"
        "最后把结论和下一步动作发到群里",
        "把这条 ERROR 日志贴给我，再顺手看下 WARN 那条是不是同一批请求带出来的",
        "先读 CLAUDE.md 再动代码",
        LONG_ONCE,
    ]
    got = extract_prompts(_census(pool))
    assert got == [], "一次性真指令 count=1 保留真实计数，但不能再被展示成口头禅"
    assert extract_prompts(_census(pool + ["先读 CLAUDE.md 再动代码"])) == [
        {"text": "先读 CLAUDE.md 再动代码", "count": 2}]


if __name__ == "__main__":  # pragma: no cover - 手动跑
    raise SystemExit(__import__("pytest").main([__file__, "-q"]))
