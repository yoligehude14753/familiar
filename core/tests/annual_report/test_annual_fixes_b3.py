# 单元 B3-annual-fixes：年报里三处「用户能看见 / 会制造特判」的小修，一处一组用例。
#
#   A 兜底标题的年份：模板把 2026 写死在文案里（`你的 2026 AI 年度侧写`），而文件顶部早就有
#     `const YEAR = String(CEN.year)`。换一年打开这份产物，标题还印着 2026 就是一句假话 ——
#     现在一律由 `CEN.year` 拼，产物里不许再出现写死的年份。
#   B 价目兜底：`price_book.json` 的 `default`（$3 / $15，即 Sonnet 档）原来会把「价目里没有的模型」
#     折成一个美元数。现在 `default: null`：查不到价 = **没算**（`priced=false` / `cost=None`），
#     它不进 `cost.by_model`，也不许借别的模型的价补位。`as_of` 保留，产物照旧标注快照日期。
#   C 交付标记：判据从「是不是年报」变成「这一轮交没交成品」。tools/annual_report 往 ctx.turn 打
#     `deliverable_delivered`（`NO_OPTIONS` 留作别名），tools/reply 只对**字符串键**、不再 import
#     annual_report —— 别的产物类工具打同一个键就自动复用这条拒绝。
#
# 纪律：真模板 / 真价目 / 真策略文件；宿主的卡片表与一轮的 ctx 是假的（不碰真库、不碰真 $HOME）。
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pam.annual_report import localization, pricing, render
from pam.annual_report.types import Session, Usage
from pam.tools import annual_report as annual_tools
from pam.tools import reply

TEMPLATE = render.TEMPLATE_PATH
FIXTURES = Path(__file__).with_name("fixtures")
HARDCODED_YEAR = 2026  # 模板里原来写死的年份
OTHER_YEAR = 2031  # 换一个盘面年份来渲染：产物里出现 2026 就只可能来自模板
UNKNOWN_MODEL = "mystery-model-9000"  # 价目表里查不到的模型


@pytest.fixture()
def book() -> pricing.PriceBook:
    """内置价目快照（不套用户覆盖：断言必须可复现，也不读跑测试那台机器的 design_dir）。"""
    pricing.clear_threshold_cache()
    return pricing.PriceBook.load(with_override=False)


# ================================================================ A 兜底标题的年份

def _census_for(year: int) -> dict:
    """真实盘面，年份整体换掉（热力图日期、notes 里的价格快照日期一起换）。

    为什么连日期一起换：只改 `year` 字段的话，产物里还剩一堆 `2026-05-12` 这种日期，
    「产物里没有 2026」这条断言就再也测不出模板写死的那个字了。
    """
    raw = (FIXTURES / "census_real_2026.json").read_text(encoding="utf-8")
    data = json.loads(raw.replace(str(HARDCODED_YEAR), str(year)))
    assert data["year"] == year
    return data


def test_template_has_no_hardcoded_year() -> None:
    """模板里 0 处写死年份；年份统一由顶部 `YEAR`（= `CEN.year`）拼出来。"""
    text = TEMPLATE.read_text(encoding="utf-8")

    assert str(HARDCODED_YEAR) not in text, "模板里还有写死的年份，应改成 CEN.year（顶部那个 YEAR 常量）"
    # P5 岁末短来信取消写死标题后，模板内页脚与空态仍统一取自 YEAR（= CEN.year）。
    assert "FAMILIAR  /  ${YEAR}" in text
    assert "CEN.year" in text
    for language in ("zh", "en"):
        assert "{year}" in localization.template_copy(language)["neutralWithYear"]


def test_rendered_html_takes_the_year_from_census() -> None:
    """渲染出的 HTML：年份读的是注入盘面（`CEN.year`），不出现写死的那一年。"""
    html = render.render_html(_census_for(OTHER_YEAR), {})

    assert "CEN.year" in html, "年份应当从注入 JSON 读（CEN.year），不是模板里的常量"
    assert str(OTHER_YEAR) in html  # 新盘面的年份确实进了产物
    assert str(HARDCODED_YEAR) not in html, "产物里出现了写死的年份：换一年打开就会印错"


# ================================================================ B 价目兜底 = 不参与计价

def test_price_book_declares_no_default_price() -> None:
    """快照里 `default` 是 null（不声明兜底价），取价日期 `as_of` 保留。"""
    raw = json.loads(pricing.PRICE_BOOK_PATH.read_text(encoding="utf-8"))

    assert raw["default"] is None, "default 不许再给出一档美元价：未知模型会被折成钱"
    assert raw["as_of"], "as_of 要保留：产物里标注的就是这个快照日期"
    assert raw["models"], "价目主体不该被这次修改带掉"


def test_loaded_book_has_no_default_price(book: pricing.PriceBook) -> None:
    """装载出来的价目同样没有兜底价，且快照日期原样带出（产物照它标注）。"""
    raw = json.loads(pricing.PRICE_BOOK_PATH.read_text(encoding="utf-8"))

    assert book.default is None
    assert book.as_of == raw["as_of"]


def test_unknown_model_is_unpriced_not_dollars(book: pricing.PriceBook) -> None:
    """未知模型：`priced=false`、`cost=None`（不是 0），token 照记。"""
    usage = Usage(input=1_000_000, output=1_000_000)

    bill = book.bill(UNKNOWN_MODEL, usage)

    assert bill.priced is False
    assert bill.cost is None, "无价模型的 cost 必须是 None：0 会被当成「免费」，那是另一个意思"
    assert bill.tokens == 2_000_000, "token 一个都不许丢：只是不折成钱"
    # 名字照实留着（产物里要说得清是哪个模型没价），「无价」由 priced/cost 两个字段表达
    assert bill.model == UNKNOWN_MODEL
    # 老口径不许回潮：拿不到价就是四维全 0，不退到 Sonnet 的 $3 / $15
    _, price = book.resolve(UNKNOWN_MODEL)
    assert (price.input, price.cached_input, price.cache_write, price.output) == (0.0, 0.0, 0.0, 0.0)


def test_priced_model_without_usage_is_zero_not_none(book: pricing.PriceBook) -> None:
    """对照面：有价模型「这次没花钱」是 `cost=0.0` + `priced=true`，与无价模型的 None 分开。"""
    bill = book.bill("gpt-5.6", Usage())

    assert bill.priced is True
    assert bill.cost == 0.0


def test_unknown_model_never_lands_in_cost(book: pricing.PriceBook) -> None:
    """一场只有未知模型的会话：金额 0、进 unknown_models、不进账单名次。"""
    session = Session(source="claude", agent="claude", session_id="s1", path="/tmp/s1.jsonl",
                      started_at=0.0, ended_at=1.0, model=UNKNOWN_MODEL)
    session.push_slice(Usage(input=1_000_000, output=1_000_000), model=UNKNOWN_MODEL)

    priced = book.price_session(session)

    assert priced.usd == 0.0
    assert priced.unknown_models, "未知模型要记进 unknown_models（census 靠它过滤 by_model）"
    assert all(row.usd == 0.0 for row in priced.by_slice)


def test_entry_missing_fields_does_not_borrow_a_price() -> None:
    """条目在但字段缺了：缺的那一维按 0 记，不拿 $3 / $15 补位。"""
    book = pricing.PriceBook({"schema": "pam.annual_report.price_book/1", "currency": "USD",
                              "models": {"half-model": {"name": "Half", "input": 0.5}}})

    price = book.resolve("half-model")[1]

    assert price.input == 0.5
    assert price.output == 0.0, "缺 output 就是没价，不许折成 15 美元"
    assert price.cached_input == 0.5  # 缺缓存读价仍按「不打折」填（同 cockpit 口径）


# ================================================================ C 交付标记（通用，不是年报专用）

class FakePresentations:
    """假的卡片表：记下每一次 create（没被调用就是没落库）。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def create(self, kind, data, sid):
        self.calls.append((kind, data, sid))
        return {"presentation_id": f"wgt_{len(self.calls)}"}


class FakeDB:
    def one(self, *_a, **_k):
        return None


class FakeCtx:
    """假的一轮：turn 就是那个会被打标记的 dict。"""

    def __init__(self, *, audience: str = "chat") -> None:
        self.turn: dict = {}
        self.session_id = "s_main"
        self.audience = audience


class FakeCfg:
    def __init__(self) -> None:
        self.language = "zh"


class FakeApp:
    def __init__(self) -> None:
        self.presentations = FakePresentations()
        self.db = FakeDB()
        self.cfg = FakeCfg()


def test_reply_no_longer_imports_the_annual_report_module() -> None:
    """回复层不再 import annual_report（不是「年报专用 if」），两边共享的是同一个键名字面量。"""
    source = Path(reply.__file__).read_text(encoding="utf-8")
    # 只看代码行：注释里提一句「键名的来源在 tools/annual_report」不算绑定，绑定的是 import
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))

    assert "annual_report" not in code, "tools/reply 又绑回年报模块了：标记应当是通用的"
    # 键名只有一个值：reply 里的字面量与 annual_report 打的那个键必须相等（防两份字符串漂开）
    assert reply.DELIVERABLE_DELIVERED == annual_tools.DELIVERABLE_DELIVERED == annual_tools.NO_OPTIONS
    assert annual_tools.DELIVERABLE_DELIVERED == "deliverable_delivered"


def test_attach_card_stamps_the_generic_marker() -> None:
    """挂了产物 → 打通用的 `deliverable_delivered`（旧的 NO_OPTIONS 只是它的别名）。"""
    ctx = FakeCtx()

    annual_tools.attach_card(ctx, {"embed_token": "[[widget:wgt_abc123456789]]"})

    assert ctx.turn[annual_tools.DELIVERABLE_DELIVERED] is True
    assert ctx.turn[annual_tools.NO_OPTIONS] is True  # 同一个键，别名读得到
    assert "no_options" not in ctx.turn, "旧键名不许再落库"


def test_attach_card_leaves_an_empty_result_unmarked() -> None:
    """空态 / 没产物 → 不打标记（普通轮次行为一点都不变）。"""
    ctx = FakeCtx()

    annual_tools.attach_card(ctx, {"state": "empty"})

    assert ctx.turn.get(annual_tools.DELIVERABLE_DELIVERED) is None


async def test_options_refused_for_any_deliverable() -> None:
    """任何产物类工具打了这个键 → create_options 直接 error，一条 option 记录都不落库。

    这里**不经过 annual_report**：只往 ctx.turn 写那个键，证明判据是「交没交成品」而不是「是不是年报」。
    """
    app = FakeApp()
    ctx = FakeCtx()
    ctx.turn[reply.DELIVERABLE_DELIVERED] = True

    out = await reply.create_options(app, ctx, {"options": ["换成杂志视角", "先不用"]})

    assert "error" in out
    assert app.presentations.calls == [], "被拒绝时不许建卡"


async def test_options_still_work_without_the_marker() -> None:
    """没交付成品的那一轮逐字不变：同一条校验路径照走，卡片照建（拒绝的判据只有那个键）。"""
    app = FakeApp()
    ctx = FakeCtx()

    out = await reply.create_options(app, ctx, {"options": ["去办", "算了"]})

    assert "error" not in out
    assert len(app.presentations.calls) == 1
    assert [o["text"] for o in app.presentations.calls[0][1]["options"]] == ["去办", "算了"]
    assert ctx.turn["option_made"] == "wgt_1"
