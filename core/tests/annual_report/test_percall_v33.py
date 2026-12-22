# 计价层 v3.3 尾巴剥离补丁：计费口径后缀（`-percall` / `-per-call` / `-per-token` / `-flat` / `-metered`）。
#
# 盯的两件事：
#   ① 真实盘面里同一型号会按「计费方式」多出一个名字（`claude-opus-5-5-percall`），规范化时必须先剥掉
#      这段计费口径尾巴，再走别名表落到 canonical id（`claude-opus-5.5`）；不剥就会在 models 榜里
#      多出一行（`Claude Opus 5` 与 `Claude Opus 5.5` 并存），账单看上去像两个型号；
#   ② 剥离只认「结尾那一段」：`percall` 出现在名字中间（`claude-percall-x`）就不是计费口径，原样保留，
#      免得把一个真模型名劈成两截。
# 断言里的期望值都是从别名表与快照手推出来的定值，不是「跑一遍看看」。
from __future__ import annotations

import pytest

from pam.annual_report.pricing import PriceBook, normalize_model

# 计费口径后缀的 5 种真实写法（大小写不敏感，剥完要能继续走别名表）。
BILLING_SUFFIXES = ("-percall", "-per-call", "-per-token", "-flat", "-metered")

# 反向用例：后缀词出现在中间段，不是计费口径，必须原样保留。
MID_STRING_NAMES = (
    "claude-percall-x",
    "gpt-5.6-per-call-luna",
    "gemini-3.8-metered-flash",
)


@pytest.fixture()
def book() -> PriceBook:
    """内置快照（不套用户覆盖：断言必须可复现）。"""
    return PriceBook.load(with_override=False)


# ---------------------------------------------------------------- 正向：4 条真实写法

@pytest.mark.parametrize(
    "raw, expected",
    [
        # 本次实锤：models 榜里单独成行的那条，剥完 -percall 再走别名表 → claude-opus-5.5
        ("claude-opus-5-5-percall", "claude-opus-5.5"),
        # OpenAI 族：-percall 剥完本身就是 canonical id（价目里有 gpt-5.6-sol 条目）
        ("gpt-5.6-sol-percall", "gpt-5.6-sol"),
        # Gemini 族：同上，剥完落到型号本体
        ("gemini-3.8-flash-percall", "gemini-3.8-flash"),
        # 叠着 MMDD 版本戳：-percall 剥掉后尾巴才露出 -1017，循环里再剥一轮
        ("DeepSeek-V4.1-Flash-1017-percall", "deepseek-v4.1-flash"),
    ],
)
def test_billing_suffix_is_stripped(raw: str, expected: str) -> None:
    """计费口径后缀必须先剥掉，剩下的名字才是要比价的型号。"""
    assert normalize_model(raw) == expected


# ---------------------------------------------------------------- 正向：其它同类写法

@pytest.mark.parametrize("suffix", BILLING_SUFFIXES)
def test_every_billing_suffix_stripped(suffix: str) -> None:
    """5 种计费口径后缀都要认（`-percall` / `-per-call` / `-per-token` / `-flat` / `-metered`）。"""
    assert normalize_model("claude-opus-5-5" + suffix) == "claude-opus-5.5"
    assert normalize_model("gpt-5.6-sol" + suffix) == "gpt-5.6-sol"


def test_billing_suffix_is_case_insensitive() -> None:
    """大小写不敏感：全大写 / 大小写混写的尾巴一样剥。"""
    assert normalize_model("Claude-Opus-5-5-PERCALL") == "claude-opus-5.5"
    assert normalize_model("GPT-5.6-Sol-PerCall") == "gpt-5.6-sol"
    assert normalize_model("deepseek-v4.1-flash-FLAT") == "deepseek-v4.1-flash"


def test_billing_suffix_with_underscore_and_route_prefix() -> None:
    """下划线写法与路由壳叠在一起也照样收敛（下划线先转连字符，前缀先剥）。"""
    assert normalize_model("cpa/claude-opus-5-5_percall") == "claude-opus-5.5"
    assert normalize_model("openrouter/anthropic/claude-opus-5-5-percall") == "claude-opus-5.5"


def test_billing_suffix_stacked_with_date_and_preview() -> None:
    """计费口径与日期 / 预览词叠着时不挑食：一轮剥不掉就再来一轮。"""
    assert normalize_model("claude-opus-5-5-percall-20260101") == "claude-opus-5.5"
    assert normalize_model("gpt-5.6-flat-preview") == "gpt-5.6"
    assert normalize_model("gpt-5.6-luna-metered-latest") == "gpt-5.6-luna"


def test_normalize_is_idempotent_on_billing_suffix() -> None:
    """已经剥干净的名字再走一遍不能再变（census 会对同一个模型反复调）。"""
    for raw in ("claude-opus-5-5-percall", "gpt-5.6-sol-percall",
                "gemini-3.8-flash-percall", "DeepSeek-V4.1-Flash-1017-percall",
                "claude-percall-x"):
        once = normalize_model(raw)
        assert normalize_model(once) == once


# ---------------------------------------------------------------- 反向：中间段不许剥

@pytest.mark.parametrize("raw", MID_STRING_NAMES)
def test_billing_word_in_the_middle_is_kept(raw: str) -> None:
    """后缀词出现在中间段（`claude-percall-x`）就不是计费口径，原样返回，绝不劈成两截。"""
    assert normalize_model(raw) == raw


def test_bare_suffix_word_is_kept() -> None:
    """光秃秃一个 `percall`（前面没有连字符）不是尾巴，不许剥成空串。"""
    assert normalize_model("percall") == "percall"
    assert normalize_model("flat") == "flat"


# ---------------------------------------------------------------- 落地：价目解析

def test_percall_row_merges_into_opus_5_5(book: PriceBook) -> None:
    """实锤那条：`claude-opus-5-5-percall` 必须解析到 `claude-opus-5.5` 且价 > 0。

    这条同时钉住「榜里不再单独成行」：带计费口径尾巴的名字与不带它的名字规范化结果完全一致，
    census 按规范化名聚合时只会剩一行。
    """
    canonical, price = book.resolve("claude-opus-5-5-percall")
    assert canonical == "claude-opus-5.5"
    assert price.input > 0 and price.output > 0
    # 同一型号的另一种写法：规范化结果与解析结果都必须一致，否则榜单会裂成两行
    assert normalize_model("claude-opus-5-5-percall") == normalize_model("claude-opus-5.5")
    assert book.resolve("claude-opus-5-5-percall") == book.resolve("claude-opus-5.5")
    assert book.is_priced("claude-opus-5-5-percall") is True


def test_other_billing_suffix_rows_are_priced(book: PriceBook) -> None:
    """另外两条在快照里有条目的写法也要解到型号本体并带真价（不许落 unknown 0 价）。"""
    for raw, expected in (
        ("gpt-5.6-sol-percall", "gpt-5.6-sol"),
        ("DeepSeek-V4.1-Flash-1017-percall", "deepseek-v4.1-flash"),
    ):
        canonical, price = book.resolve(raw)
        assert canonical == expected
        assert price.input > 0 and price.output > 0
