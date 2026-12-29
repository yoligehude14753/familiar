# v3 渲染层自检：6 屏结构、DOM 钩子、注入 payload、零值隐藏、分位分档、双语文案、
# 年度人格 / Agent Computer补齐、岁末来信导出默认隐藏与静态 WebP 注入。
from __future__ import annotations

import copy
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pam.annual_report import hardware_v3, render, rpc
from tests.annual_report.test_fast_paint_v5 import _chromium

TEMPLATE = render.TEMPLATE_PATH
DATA_ID = render.DATA_ID

DATA_BLOCK_RE = re.compile(
    r'<script\b[^>]*\bid="' + re.escape(DATA_ID) + r'"[^>]*>(?P<body>.*?)</script>', re.S
)
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
XMLNS_RE = re.compile(r'xmlns(?::\w+)?="http[^"]*"')
LEFTOVER_RE = re.compile(r"__PAM_[A-Z0-9_]+__")

BANNED_WORDS = (
    "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式",
    "含估算来源", "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体",
    "Bonjour", "未标注模型", "某个凌晨的一次求助", "Project A", "Project B", "Project C",
)
FORBIDDEN_MARKS = ("data-redact", "confidence", "radar")
BANNED_KEYS = (
    "tokens.cache_hit_ratio", "cost.cache_savings_usd", "activity.latest_night",
    "tokens.total", "sessions.total", "cost.raw_cost_usd", "activity.heatmap_quantiles",
)
HOOKS = (
    "p1-amount", "p1-lead", "p1-meter", "p1-peek", "bill-receipt", "bill-rows",
    "bill-sum", "bill-note", "bill-barcode",
    "p2-duo", "p2-chart", "p2-pairs", "p2-agent-logo", "p2-model-logo",
    "p3-eyebrow", "p3-clock", "p3-lead", "p3-moon", "p3-city", "p3-desk",
    "p3-heatmap", "p3-grid", "p3-streak", "p3-busy",
    "p4-card", "p4-mili", "p4-copy", "p4-facts",
    "p5-card", "p5-title", "p5-lead", "p5-device", "p5-panel-title", "p5-facts", "p5-body",
    "p6-paper", "p6-preview", "letter-open",
    "letter", "letter-body", "letter-close", "empty-guide",
)
REMOVED_TOKENS = (
    "#landscape", "wide-art", "finish-wide", "paintWide", "STATE.wide",
    "data-mode", "data-theme", "#view-mode", "#theme-group", "#tools",
    'data-share="16:9"', 'data-share="copy"',
)
LETTER_BODY = (
    "今年你把很多个夜晚留给了同一张桌面。\n\n"
    "那些改到一半又推开重来的窗口，最后都变成了可以交付的东西。\n\n"
    "新的一年，愿你少一点返工，多一点笃定。"
)


# ───────────────────────── 夹具 ─────────────────────────
def _heatmap(days: int = 60, dominant: bool = False) -> list[dict]:
    cells = []
    for i in range(days):
        month = 1 + i // 30
        day = 1 + i % 30
        tokens = 10_000_000 + i * 1_000_000
        if dominant and i == days - 1:
            tokens = 8_000_000_000
        cells.append({"date": f"2026-{month:02d}-{day:02d}", "tokens": tokens, "sessions": 1 + i % 9})
    return cells


def _fixture(dominant: bool = False) -> dict:
    heat = _heatmap(dominant=dominant)
    nonzero = sorted(c["tokens"] for c in heat if c["tokens"] > 0)

    def q(p: float) -> float:
        pos = (len(nonzero) - 1) * p
        lo = math.floor(pos)
        hi = min(lo + 1, len(nonzero) - 1)
        w = pos - lo
        return nonzero[lo] * (1 - w) + nonzero[hi] * w

    total = 114_730_000_000
    input_t, cached_t, writes_t, output_t = 7_540_000_000, 101_610_000_000, 5_210_000_000, 375_000_000
    read_base = input_t + cached_t + writes_t
    return {
        "census": {
            "schema": "pam.annual_report.census/3",
            "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
            "empty": False,
            "scan": {"agents": ["claude", "codex"], "files": 6512, "sessions": 11015,
                     "bytes": 23_000_000, "elapsed_ms": 12_400,
                     "estimated_sessions": 0, "estimated_share": 0.0},
            "tokens": {"input": input_t, "cached_input": cached_t, "cache_write": writes_t,
                       "output": output_t, "total": total,
                       "input_ratio": read_base / total, "output_ratio": output_t / total,
                       "cache_hit_ratio": cached_t / read_base, "new_input_ratio": input_t / total},
            "cost": {"usd": 153_847.0, "cache_savings_usd": 412_964.0, "raw_cost_usd": 566_811.0,
                     "currency": "USD",
                     "by_model": [
                         {"model": "claude-opus-5.5", "name": "Claude Opus 5.5", "usd": 88_011.0, "share": 0.57},
                         {"model": "gpt-6-astra", "name": "GPT-6 Astra", "usd": 19_729.0, "share": 0.13},
                         {"model": "legacy-lab-model", "name": "Legacy Lab Model", "usd": 0.0, "share": 0.0},
                     ]},
            "sessions": {"human": 4_061, "spawned": 6_954, "total": 11_015,
                         "with_usage": 10_992, "estimated": 0},
            "agents": [
                {"id": "claude", "name": "Claude Code", "sessions": 4_182, "human": 2_140,
                 "tokens": 41_400_000_000, "usd": 62_300.0, "share": 0.361},
                {"id": "codex", "name": "Codex", "sessions": 3_106, "human": 1_402,
                 "tokens": 33_900_000_000, "usd": 48_120.0, "share": 0.296},
                {"id": "pi", "name": "Pi", "sessions": 0, "human": 0, "tokens": 0, "usd": 0.0, "share": 0.0},
            ],
            "models": [
                {"id": "claude-opus-5.5", "name": "Claude Opus 5.5", "sessions": 3_918,
                 "tokens": 46_100_000_000, "usd": 88_011.0, "share": 0.402},
                {"id": "gpt-6-astra", "name": "GPT-6 Astra", "sessions": 2_640,
                 "tokens": 28_400_000_000, "usd": 19_729.0, "share": 0.248},
            ],
            "projects": {"count": 48, "top": [
                {"name": "_pm_deliverable_assets", "sessions": 2_406, "tokens": 21_000_000_000},
            ]},
            "channels": [],
            "activity": {
                "days_active": 214, "first_day": heat[0]["date"], "last_day": heat[-1]["date"],
                "streak_days": 22, "longest_session_minutes": 223,
                "busiest_day": {"date": heat[-1]["date"], "tokens": heat[-1]["tokens"],
                                "turns": 88, "sessions": 1_394, "agents": ["claude", "codex"]},
                "latest_night": {"date": "2026-12-16", "local_time": "04:25",
                                 "agent": "Claude Code", "agent_id": "claude"},
                "night_share": 0.177, "night_sessions": 1_950,
                "weekend_share": 0.31, "weekend_days": 41,
                "median_active_day_sessions": 18, "subagent_ratio": 0.631,
                "heatmap": heat,
                "heatmap_quantiles": [q(0.25), q(0.50), q(0.75), q(0.90)],
                "hourly": [4, 2, 1, 0, 1, 3, 9, 26, 58, 141, 320, 512,
                           604, 588, 690, 742, 806, 744, 612, 548, 498, 402, 288, 164],
            },
            "keywords": {"phrases": [{"phrase": "先读 CLAUDE.md 再动代码", "count": 42}]},
            "labels": [
                {"id": "grinder", "label": "真·肝帝", "desc": "连肝 22 天不带喘", "tier": "high"},
                {"id": "big_spender", "label": "千亿烧钱大户", "desc": "全年烧掉 114.73B Token", "tier": "high"},
                {"id": "multi_agent", "label": "工具收集癖", "desc": "横跨 11 款 AI Agent", "tier": "high"},
            ],
            "notes": [],
        },
        "narrative": {
            "lang": "zh", "engine": "offline", "dropped": [],
            "p1": {"headline": "2026，你在 11 个 AI Agent 上一共烧了 114.73B Token",
                   "input_line": "99.7% 都在读上下文，其中 88.9% 命中缓存",
                   "output_line": "真正写出来的只有 0.3%",
                   "bill_note": "无缓存原价约 $566,811，缓存替你省下 $412,964，折合实估 $153,847"},
            "p2": {"headline": "今年最常用的是 Claude Code 与 Codex",
                   "agent_note": "四个主力都跑了四位数个对话",
                   "model_note": "贵的那几个都花在长上下文改代码上"},
            "p3": {"headline": "2 月到 12 月几乎没停过",
                   "busiest_note": "那天几乎把一整个版本改完了",
                   "late_note": "这一天之后作息再没回到两点前"},
            "p4": {"headline": "今年在折腾 48 个项目",
                   "labels_note": "全部按客观行为触发"},
            "p5": {"angle": "diagnosis",
                   "angle_title": "2026 重度 AI 依赖确诊单",
                   "verdict_title": "慢性凌晨型重度协作依赖",
                   "insights": [{"text": "全年 11,015 个对话。", "evidence": ["sessions.total"]}],
                   "golden_quote": "你不是在用 AI，你是把它当同事排班。",
                   "letter": LETTER_BODY,
                   "mini_stats": [{"label": "Token", "value": "114.73B"}]},
        },
        "semantics": {
            "projects": [{"cwd": "/Users/u/_pm_deliverable_assets",
                          "name": "Familiar 开源发版与文档筹备", "sessions": 2_406}],
            "busiest_day": {"date": "2026-02-28", "name": "年度总结五屏改版的最后冲刺",
                            "quote": "把六屏砍成五屏，今晚必须出图"},
            "latest_night": {"date": "2026-12-16", "local_time": "04:25",
                             "name": "海报导出与间距微调", "quote": "两个比例都导出，再压一遍间距"},
        },
        "themes": {
            "themes": [{"title": "Familiar 的发版与开源筹备", "summary": "一路补齐文档", "share": 0.32},
                       {"title": "年度总结的五屏改版", "summary": "重做热力图与海报", "share": 0.24}],
            "prompts": [{"text": "先读 CLAUDE.md 再动代码", "count": 42},
                        {"text": "别改别的文件", "count": 31}],
        },
        "angles": {
            "angle": "diagnosis",
            "angle_title": "2026 重度 AI 依赖确诊单",
            "verdict_title": "慢性凌晨型重度协作依赖",
            "insights": [{"text": "全年 11,015 个对话。", "evidence": ["sessions.total"]}],
            "golden_quote": "你不是在用 AI，你是把它当同事排班。",
            "letter": LETTER_BODY,
            "letter_preview": "今年你把很多个夜晚留给了同一张桌面。",
            "letter_salutation": "见字好，",
            "letter_signoff": "Mili\n二〇二六年十二月",
            "letter_date_label": "Dec. 2026",
            "letter_export_default_hidden": True,
        },
        "lang": "zh", "theme": "auto",
    }


@pytest.fixture()
def fix() -> dict:
    return _fixture()


@pytest.fixture()
def html(fix: dict) -> str:
    return render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                              themes=fix["themes"], angles=fix["angles"])


def payload_of(html_text: str) -> dict:
    found = list(DATA_BLOCK_RE.finditer(html_text))
    assert len(found) == 1, f"注入块必须恰好 1 个，实际 {len(found)} 个"
    body = found[0].group("body")
    assert LEFTOVER_RE.search(body) is None, "注入块里还有没被替换的占位符"
    return json.loads(body)


# ───────────────────────── 1. 注入与 payload ─────────────────────────
def test_template_single_injection_point() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert text.count(render.PLACEHOLDER) == 1
    assert text.count('<script id="' + DATA_ID + '" type="application/json">') == 1


def test_payload_shape_is_seven_keys(fix: dict) -> None:
    payload = render.boot_payload(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                 themes=fix["themes"], angles=fix["angles"], lang="zh", theme="auto")
    assert set(payload) == {"census", "narrative", "semantics", "themes", "angles", "lang", "theme"}
    assert "display" not in payload and "safe" not in payload


def test_injected_json_is_parseable(html: str) -> None:
    payload = payload_of(html)
    assert payload["census"]["year"] == 2026
    assert payload["narrative"]["p1"]["headline"].startswith("2026")
    assert payload["semantics"]["latest_night"]["local_time"] == "04:25"
    assert payload["themes"]["themes"][0]["share"] == 0.32
    assert payload["angles"]["angle"] == "diagnosis"
    assert payload["lang"] == "zh"


def test_script_close_is_escaped(fix: dict) -> None:
    tricky = copy.deepcopy(fix)
    tricky["census"]["notes"] = ["</script><script>alert(1)</script>"]
    html_text = render.render_html(tricky["census"], tricky["narrative"], semantic=tricky["semantics"],
                                   themes=tricky["themes"], angles=tricky["angles"])
    body = DATA_BLOCK_RE.search(html_text).group("body")
    assert "</script>" not in body
    assert "<\\/" in body
    assert json.loads(body)["census"]["notes"] == ["</script><script>alert(1)</script>"]


def test_non_finite_numbers_are_zeroed(fix: dict) -> None:
    dirty = copy.deepcopy(fix)
    dirty["census"]["tokens"]["total"] = float("nan")
    dirty["census"]["cost"]["usd"] = float("inf")
    html_text = render.render_html(dirty["census"], dirty["narrative"], semantic=dirty["semantics"],
                                   themes=dirty["themes"], angles=dirty["angles"])
    payload = payload_of(html_text)
    assert payload["census"]["tokens"]["total"] == 0.0
    assert payload["census"]["cost"]["usd"] == 0.0
    assert "NaN" not in html_text and "Infinity" not in html_text


# ───────────────────────── 2. 6 屏与钩子 ─────────────────────────
def test_six_screens_only(html: str) -> None:
    for n in range(1, 7):
        assert len(re.findall(rf'<section\b[^>]*\bid="p{n}"', html)) == 1
        assert len(re.findall(rf'<section\b[^>]*\bdata-screen="{n}"', html)) == 1
    assert 'id="p7"' not in html and 'data-screen="7"' not in html
    assert len(re.findall(r'<section\b[^>]*\bclass="slide"[^>]*\bid="p\d"', html)) == 6
    for source in (render.template_text(), html):
        assert not re.search(r"0[1-6] */ *06", source)
        assert source.count('<div class="foot"><span class="foot-left"></span></div>') == 6


def test_every_hook_present(html: str) -> None:
    for hook in HOOKS:
        assert f'id="{hook}"' in html, f"缺钩子 #{hook}"


def test_no_old_removed_controls(html: str) -> None:
    for token in REMOVED_TOKENS:
        assert token not in html, f"旧控制条残留：{token}"
    for removed in ("data-share", "save-dialog", "drawPoster", "previewFile", "annual-report-png",
                    "annual-report-close-save", "annual-report-copy", "保存竖屏海报", "Save 9:16 poster"):
        assert removed not in html


def test_no_redact_no_radar_no_confidence(html: str) -> None:
    for mark in FORBIDDEN_MARKS:
        assert mark not in html, f"产物里还留着 {mark}"
    assert "Project A" not in html
    assert "某个凌晨的一次求助" not in html


def test_banned_words_absent(html: str) -> None:
    for word in BANNED_WORDS:
        assert word not in html, f"出现禁用词：{word}"


def test_json_keys_never_printed(html: str) -> None:
    text = COMMENT_RE.sub("", html)
    visible = re.sub(r'<script\b.*?</script>', "", text, flags=re.S)
    for key in BANNED_KEYS:
        assert key not in visible, f"界面上印了 JSON 键名：{key}"
    for key in ("cache_hit_ratio", "raw_cost_usd", "heatmap_quantiles", "subagent_ratio"):
        assert key not in visible


# ───────────────────────── 3. 卫生：外链 / 脏数字 / emoji ─────────────────────────
def test_zero_external_links(html: str) -> None:
    stripped = XMLNS_RE.sub("", html)
    assert "http://" not in stripped
    assert "https://" not in stripped
    assert "<script src" not in html
    assert "<link " not in html.replace("<link rel=\"icon\"", "")


def test_no_dirty_numbers(html: str) -> None:
    assert "NaN" not in html
    assert "undefined" not in html
    assert "Infinity" not in html


def test_no_emoji(html: str) -> None:
    emoji = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u2B00-\u2BFF]")
    hits = emoji.findall(html)
    assert not hits, f"出现 emoji：{hits[:5]}"


def test_tabular_nums_in_place(html: str) -> None:
    assert html.count("tabular-nums") >= 5


def test_template_has_no_leftover_placeholder_syntax(html: str) -> None:
    assert LEFTOVER_RE.search(html) is None


# ───────────────────────── 4. 零值隐藏 ─────────────────────────
def test_zero_value_entries_are_filtered_in_template() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "num(model.tokens) > 0" in text and "text(model.name" in text
    assert 'var costText = belowCent ? "<$0.01" : cash(usd);' in text
    assert "usd > 0 ? cash(usd)" not in text
    assert "channels" not in text


@pytest.fixture()
def legacy_receipt(fix: dict) -> str:
    # 旧榜单有用量和零金额，账单只有总价。让前三名都实际经过 priceOf 的旧版分支。
    fix["census"]["models"].append({"id": "legacy-lab-model", "name": "Legacy Lab Model",
                                     "tokens": 4_000_000_000, "usd": 0.0})
    fix["narrative"]["billing"] = {
        "total": {"available": True, "value": fix["census"]["tokens"]["total"]},
        "cost": {"available": True, "amount": fix["census"]["cost"]["usd"]},
    }
    return render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                              themes=fix["themes"], angles=fix["angles"])


def test_zero_priced_legacy_model_is_unpriced_in_receipt(legacy_receipt: str) -> None:
    payload = payload_of(legacy_receipt)
    zero = [m for m in payload["census"]["cost"]["by_model"] if m["usd"] == 0]
    assert zero and zero[0]["name"] == "Legacy Lab Model"
    assert "by_model" not in payload["narrative"]["billing"]["cost"]
    assert "return num(model.usd) > 0 ? model : null;" in legacy_receipt
    assert "model.usd == null ? null : receiptCents(model.usd)" in legacy_receipt
    assert "if (usd == null) return T.unpriced;" in legacy_receipt


def test_legacy_receipt_rows_in_chromium(legacy_receipt: str) -> None:
    with _chromium() as browser:
        page = browser.new_page(offline=True)
        page.set_content(legacy_receipt)
        rows = page.locator("#bill-rows .row:not(.hd)")
        assert rows.nth(0).locator("span").all_text_contents() == ["Claude Opus 5.5", "46.1B", "$88,011"]
        assert rows.nth(2).locator("span").all_text_contents() == ["Legacy Lab Model", "4B", "未计价"]


def test_raw_prompt_pool_never_enters_payload(fix: dict) -> None:
    dirty = copy.deepcopy(fix)
    dirty["census"]["prompt_pool"] = ["我怀疑这个置信度是编的", "帮我算下置信度"]
    dirty["census"]["activity"]["samples"] = [{"text": "某个凌晨的一次求助"}]
    dirty["census"]["activity"]["quotes"] = ["含估算来源的截图"]
    dirty["themes"]["prompt_pool"] = ["硅谷 VC 视角写一段"]
    html_text = render.render_html(dirty["census"], dirty["narrative"], semantic=dirty["semantics"],
                                   themes=dirty["themes"], angles=dirty["angles"])
    payload = payload_of(html_text)
    assert "prompt_pool" not in payload["census"]
    assert "prompt_pool" not in payload["themes"]
    assert "samples" not in payload["census"]["activity"]
    assert "quotes" not in payload["census"]["activity"]
    for word in ("置信度", "含估算来源", "硅谷 VC", "某个凌晨的一次求助"):
        assert word not in html_text, f"原料漏进产物：{word}"


def test_zero_share_channels_not_rendered() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "channels" not in text


# ───────────────────────── 5. 热力图分位分档 ─────────────────────────
def test_heatmap_levels_use_quantiles_not_max() -> None:
    fix = _fixture(dominant=True)
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=fix["angles"])
    payload = payload_of(html_text)
    heat = payload["census"]["activity"]["heatmap"]
    levels = payload["census"]["activity"]["heatmap_levels"]
    assert len(levels) == len(heat)
    counts = {lv: levels.count(lv) for lv in (0, 1, 2, 3, 4)}
    assert counts[1] > 0, counts
    assert all(counts[lv] > 0 for lv in (1, 2, 3, 4)), counts
    peak_index = max(range(len(heat)), key=lambda i: heat[i]["tokens"])
    assert levels[peak_index] == 4


def test_heatmap_levels_boundaries() -> None:
    tokens = [0.0, 10.0, 20.0, 30.0, 40.0, 100.0]
    levels = render._heatmap_levels(tokens, [10.0, 20.0, 30.0, 40.0])
    assert levels == [0, 1, 2, 3, 4, 4]


def test_heatmap_quantiles_filled_when_missing() -> None:
    census = {"tokens": {"total": 1}, "sessions": {"total": 1},
              "activity": {"heatmap": [{"date": "2026-01-01", "tokens": 5},
                                       {"date": "2026-01-02", "tokens": 50},
                                       {"date": "2026-01-03", "tokens": 500},
                                       {"date": "2026-01-04", "tokens": 5000}]}}
    payload = render.boot_payload(census, {})
    activity = payload["census"]["activity"]
    assert len(activity["heatmap_quantiles"]) == 4
    assert activity["heatmap_levels"] == [1, 2, 3, 4]


# ───────────────────────── 6. 空态 / 双语 / 皮肤 ─────────────────────────
def test_empty_state(html: str) -> None:
    assert 'id="empty-guide"' in html
    assert all(f'id="{hook}"' in html for hook in HOOKS)
    empty = {"empty": True, "sessions": {"total": 0}, "tokens": {"total": 0},
             "scan": {"files": 0, "sessions": 0, "agents": []}, "agents": [], "activity": {}}
    html_empty = render.render_html(empty, {})
    payload = payload_of(html_empty)
    assert payload["census"]["empty"] is True
    assert payload["census"].get("activity", {}).get("heatmap_levels") in (None, [])
    assert "persona_v3" not in payload["angles"]
    assert "hardware_v3" not in payload["angles"]


def test_english_vocab(fix: dict) -> None:
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=fix["angles"], lang="en")
    payload = payload_of(html_text)
    assert payload["lang"] == "en"
    assert 'setAttribute("lang", "en")' in html_text
    for word in ("Annual Bill", "Top 5 tools", "Top 5 models", "Busiest day",
                 "Latest chat after midnight", "Read the full letter", "Year-End Letter"):
        assert word in html_text, f"英文词表缺：{word}"


def test_chinese_vocab(fix: dict) -> None:
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=fix["angles"], lang="zh")
    for word in ("年度账单", "年度搭档", "时间节律", "年度人格", "年度硬件", "岁末来信",
                 "读完整封信", "全部模型合计"):
        assert word in html_text, f"中文词表缺：{word}"
    assert "完整来信仅本地私密阅读" not in html_text
    assert " 个 Session" not in html_text and "Session 总数" not in html_text
    payload = payload_of(html_text)
    visible = json.dumps({key: payload[key] for key in ("narrative", "angles", "themes", "semantics")},
                         ensure_ascii=False)
    assert "Session" not in visible


def test_lang_and_theme_normalization() -> None:
    assert render._lang("EN-us") == "en"
    assert render._lang("fr") == "zh"
    assert render._lang(None) == "zh"
    assert render._theme("DARK") == "dark"
    assert render._theme("pink") == "auto"


def flat(html_text: str) -> str:
    return re.sub(r"\s+", " ", html_text)


# ───────────────────────── 7. 静态资源与交互桥 ─────────────────────────
@pytest.mark.parametrize(("form", "evidence_form", "long_box"), [
    ("compact", "long_box", False), ("long_box", "compact", True),
    (None, "long_box", True), (None, None, False),
])
def test_v3_assets_injected_as_webp_data_uris(fix: dict, form, evidence_form, long_box: bool) -> None:
    card = hardware_v3.build_hardware(fix["census"])
    card["device_form"] = form
    card["evidence"]["device_form"] = evidence_form
    html = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                              themes=fix["themes"], angles=fix["angles"] | {"hardware_v3": card}, sidecar=True)
    assert len(html.encode("utf-8")) <= rpc.PREVIEW_MAX == 512 * 1024
    assets = render._load_v3_assets()
    assert set(assets) == {mark for mark, _ in render._ASSET_PLACEHOLDERS}
    compact = assets["__PAM_ASSET_DEVICE_MILI__"]
    long_uri = assets["__PAM_ASSET_DEVICE_LONG_MILI__"]
    assert long_uri != compact
    unused = compact if long_box else long_uri
    for uri in assets.values():
        assert uri.startswith("data:image/webp;base64,")
        assert html.count(render._asset_js_uri(uri)) == (0 if uri == unused else 1)
    assert html.count("data:image/webp;base64,") == 5
    assert '"deviceLong":"__PAM_ASSET_DEVICE_LONG_MILI__"' in render.template_text()
    assert f'"device":"{render._asset_js_uri(compact) if not long_box else ""}"' in html
    assert f'"deviceLong":"{render._asset_js_uri(long_uri) if long_box else ""}"' in html
    paint = render.template_text().split("function paint5()", 1)[1].split("function paint6()", 1)[0]
    assert 'h.device_form || (h.evidence && h.evidence.device_form)' in paint
    assert 'form === "long_box" ? (longUri || compactUri) : (compactUri || longUri)' in paint
    assert '(form === "long_box" && longUri) ? "long_box" : "compact"' in paint
    assert "__PAM_ASSET" not in html
    assert "http://" not in html and "https://" not in html


@pytest.mark.parametrize("art", ["dispatch", "collect", "lab", "artist", "maker", "night", "neutral"])
def test_extra_sprite_is_embedded_only_for_the_three_matching_personas(fix, art):
    html = render.render_html(fix["census"], {}, angles={"persona_v3": {"art": art}})
    extra = render._asset_js_uri(render._load_v3_assets()["__PAM_ASSET_MILI_EXTRA__"])
    expected = art in {"dispatch", "collect", "lab"}
    assert html.count(extra) == int(expected)
    assert ('"extra3x1":""' in html) is not expected


@pytest.mark.parametrize("status", ["reported", "partial"])
def test_inline_marks_follow_visible_rank_after_filtering(status):
    ids = ["codex", "claude", "hermes", "dsh", "cursor", "pi", "new-tool"]
    agents = [{"id": item, "tokens": i + 1, "sessions": 10 - i} for i, item in enumerate(ids)]
    agents.insert(0, {"id": "synthetic", "brand_id": "kiro", "tokens": 1000, "sessions": 1000})
    data = {"year": 2026, "agents": agents, "tokens": {"status": status, "total": 28}}
    story = {"billing": {"total": {"available": True, "value": 28}}}
    payload = payload_of(render.render_html(data, story))
    assert len(payload["census"]["agents"]) == len(agents)
    expected = ({"unknown", "pi", "cursor", "dsh", "hermes"} if status == "reported" else
                {"codex", "claude_code", "hermes", "dsh", "cursor"})
    assert set(payload["census"]["brands"]["agent"]) == expected


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("long_names", [False, True])
def test_full_year_dispatch_preview_fits_both_devices(lang, reverse, long_names, monkeypatch):
    from pam.annual_report import angles, census, channels, narrative, persona_v3, semantics, themes
    from pam.annual_report.types import ProjectIdentity, ProjectIdentityProvenance, Session, Usage, UsageEvidence

    # 让图标最大的几家排在前列，账单、叙事和双份来信走实际生成路径。
    agents = ("hermes workbuddy qoder mimo_code copilot gemini droid grok_bot dsh codex "
              "codebuddy openclaw devin kimi grok windsurf kiro cline kilo cursor").split()
    models = ("glm-4.5 nova-pro deepseek-chat gpt-5.4 llama-3.1 minimax-m2 claude-opus-4-5 "
              "qwen3 doubao-seed-2-1-pro mistral-large").split()
    provenance = ProjectIdentityProvenance("tool_native", "agent", "project")
    projects = [ProjectIdentity(f"p{i}", str(i) + ("项" * 512 if long_names else "项目"), provenance)
                for i in range(5)]
    rows = []
    for i in range(363):
        agent, model = agents[i % 20], models[i % 10]
        # 元旦五个 Agent 同时推进五个项目，走真实人格分类，不改画稿标识。
        start = datetime(2026, 1, 1, 2, tzinfo=timezone.utc).timestamp() + (0 if i < 5 else i) * 86400
        row = Session(agent, agent, f"r{i}", f"/sessions/{i}", start, start + 120, model=model, turns=1,
                      project_identity=projects[i % 5])
        evidence = UsageEvidence(parser=agent, reported=("input", "cached_input", "cache_write", "output"))
        row.push_slice(Usage(input=4_000_000 - i * 1000, output=80_000, cached_input=7_000_000,
                             cache_write=34_000, evidence=evidence), model=model)
        rows.append(row)
    monkeypatch.setattr(channels, "load_agent_configs", lambda: {})
    data = census._aggregate(rows, year=2026, zone=timezone.utc, tz_name="UTC", language=lang,
                             generated_at="2026-12-31T23:59:00+00:00", files=len(rows), bytes_=0,
                             elapsed_ms=0, empty_note="")
    activity = data["activity"]
    for cell in activity["heatmap"]:
        if not cell["sessions"]:
            cell.update(tokens=11_000_000, sessions=1)
    activity.update(days_active=365, streak_days=365, last_day="2026-12-31", streak_end="2026-12-31")
    assert data["sessions"]["total"] == 363 and len(data["agents"]) == 20 and len(data["models"]) == 10
    assert len(activity["heatmap"]) == 365 and all(cell["sessions"] for cell in activity["heatmap"])
    sem = semantics.build(data)
    topics = themes.build(data, semantic=sem)
    angle = angles.build(data, "magazine", semantic=sem, themes=topics)
    story = narrative.offline(data, angle=angle, lang=lang, semantic=sem, themes=topics)
    angle["letter"] = (("你把每天的工作写进了这一封信。" if lang == "zh" else "Here is a story of your year. ") * 160)[:1800]
    angle.pop("letter_preview", None)
    rpc._sync_p5_from_angles(story, angle)
    angle["persona_v3"] = persona_v3.build_persona(data, sem, topics, lang=lang)
    assert angle["persona_v3"]["id"] == "MULTI_WINDOW" and angle["persona_v3"]["art"] == "dispatch"
    card = hardware_v3.build_hardware(data, sem, topics, lang=lang)
    assets = render._load_v3_assets()
    expected_levels = render._with_heatmap_levels(data)["activity"]["heatmap_levels"]
    if reverse:
        activity["heatmap"].reverse()
    for form, device in (("compact", "__PAM_ASSET_DEVICE_MILI__"), ("long_box", "__PAM_ASSET_DEVICE_LONG_MILI__")):
        angle["hardware_v3"] = card | {"device_form": form}
        html = render.render_html(data, story, semantic=sem, themes=topics, angles=angle, lang=lang, sidecar=True)
        assert len(html.encode("utf-8")) <= rpc.PREVIEW_MAX == 524_288
        for key in ("__PAM_ASSET_MILI_2X2__", "__PAM_ASSET_MILI_EXTRA__", device):
            assert html.count(render._asset_js_uri(assets[key])) == 1
        payload = payload_of(html)
        assert len(payload["angles"]["letter"]) == len(story["p5"]["letter"]) == 1800
        assert "letter" not in payload["narrative"]["p5"]
        assert payload["census"]["projects"]["count"] == data["projects"]["count"] == 5
        for source, saved in ((data["projects"]["top"], payload["census"]["projects"]["top"]),
                              (sem["projects"], payload["semantics"]["projects"])):
            assert len(source) == len(saved) == 5
            assert [row["sessions"] for row in source] == [row["sessions"] for row in saved]
            if long_names:
                assert all(len(row["name"]) == 513 and row["name"] not in html for row in source)
            else:
                assert [row["name"] for row in source] == [row["name"] for row in saved]
        assert "heatmap" not in payload["census"]["activity"]
        levels = payload["census"]["activity"]["heatmap_levels"]
        assert len(levels) == 365 and min(levels) > 0
        assert levels == expected_levels
        guest = render.guest_html(html.encode("utf-8"))
        assert payload_of(guest.decode("utf-8"))["census"]["activity"]["heatmap_levels"] == levels


def test_long_device_asset_uses_compact_only_when_missing(tmp_path: Path, monkeypatch) -> None:
    long_name = "device_long_mili.webp"
    for _, filename in render._ASSET_PLACEHOLDERS:
        if filename != long_name:
            (tmp_path / filename).write_bytes((render.ASSETS_PATH / filename).read_bytes())
    monkeypatch.setattr(render, "ASSETS_PATH", tmp_path)
    load = render._load_v3_assets.__wrapped__
    assets = load()
    assert assets["__PAM_ASSET_DEVICE_LONG_MILI__"] == assets["__PAM_ASSET_DEVICE_MILI__"]
    (tmp_path / long_name).write_bytes((tmp_path / "mili_duo.webp").read_bytes())
    assert load()["__PAM_ASSET_DEVICE_LONG_MILI__"] == assets["__PAM_ASSET_MILI_DUO__"]
    (tmp_path / "device_mili.webp").unlink()
    with pytest.raises(FileNotFoundError):
        load()


def test_hardware_device_and_three_facts_in_chromium(fix: dict) -> None:
    local = {"verified": True, "device_model": "2× RTX 5090 D", "device_form": "long_box",
             "stats_range": "2026-01-01 ~ 2026-12-31", "active_days": 211,
             "dedup_gpu_hours": 138.1, "task_count": 84681, "top_task_kind": "goal",
             "top_task_count": 24049}
    local_en = hardware_v3.build_hardware({}, local_hardware={**local, "top_task_count": 84681}, lang="en")
    del local_en["device_form"]  # 仅 evidence 带机身时也要选对图。
    cases = [
        ("zh", hardware_v3.build_hardware({}, local_hardware=local), "deviceLong",
         ["211 天", "138 小时", "8.5 万次"]),
        ("en", local_en, "deviceLong", ["211 d", "138 h", "85K"]),
    ]
    for tokens, days, sessions, gb, bandwidth, streams in (
        (0, 12, 84, 32, "400 GB/s", 1),
        (50_000_000, 40, 180, 96, "600 GB/s", 5),
        (1_000_000_000, 140, 900, 192, "800 GB/s", 3),
        (10_000_000_000, 211, 19692, 288, "1.2 TB/s", 5),
        (80_000_000_000, 365, 99999, 448, "1.8 TB/s", 5),
    ):
        data = {"tokens": {"total": tokens}, "activity": {"days_active": days}, "sessions": {"total": sessions}}
        if gb == 448:
            data.update(agents=[{"name": f"Tool {i}"} for i in range(15)], projects={"count": 23})
        for lang in ("zh", "en"):
            cases.append((lang, hardware_v3.build_hardware(data, lang=lang), "device" if gb == 32 else "deviceLong",
                          [f"{gb} GB", bandwidth, f"{streams} 路" if lang == "zh" else f"{streams}×"]))
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 405, "height": 720}, offline=True, reduced_motion="reduce")
        for lang, hardware, art, values in cases:
            page.set_content(render.render_html(fix["census"], fix["narrative"],
                                                angles={"hardware_v3": hardware}, lang=lang))
            page.keyboard.press("5")
            assert page.locator("#p5").get_attribute("aria-hidden") == "false"
            assert page.locator("#p5-card").get_attribute("data-state") == ("1" if hardware["mode"] == "local" else "0")
            assert page.locator("#p5-device").get_attribute("src") == page.evaluate("key => PAM_WRAPPED_ASSETS[key]", art)
            form = "long_box" if art == "deviceLong" else "compact"
            assert page.locator("#p5-card .device").get_attribute("data-form") == form
            prefix = (("你的现役", "Your Active") if hardware["mode"] == "local" else
                      ("最适合你的", "Your Best-Fit"))[lang == "en"]
            assert hardware["title"] == prefix + " Agent Computer"
            assert page.locator("#p5-card .top.has-eyebrow #p5-title > .ey").text_content() == prefix
            assert page.locator("#p5-title").evaluate("""title => {
                const main = title.lastChild, eyebrow = title.firstElementChild;
                const range = document.createRange();
                range.selectNodeContents(main);
                return main.nodeType === Node.TEXT_NODE && main.data === 'Agent Computer'
                    && range.getClientRects().length === 1
                    && range.getBoundingClientRect().top >= eyebrow.getBoundingClientRect().bottom;
            }""")
            assert page.locator("#p5-panel-title").text_content() == hardware["panel_title"]
            assert page.locator("#p5-facts b").all_text_contents() == values
            assert page.locator("#p5-body").text_content() == hardware["body"]
            assert hardware["footer_note"] == "" and page.locator("#p5-note").count() == 0
            visible = " ".join(page.locator("#p5-card .top, #p5-card .panel").all_inner_texts())
            assert not hardware_v3._PRIVATE_COPY.search(visible.replace("B/s", "B"))
            assert "TPS" not in visible
            assert page.locator("#p5-facts, #p5-facts b").evaluate_all(
                "els => els.every(el => el.scrollWidth <= el.clientWidth)")
            assert page.locator("#p5-facts b").evaluate_all("""async values => {
                await document.fonts.ready;
                return values.length === 3 && values.every(el => {
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    const box = el.getBoundingClientRect(), ink = range.getBoundingClientRect();
                    const rects = Array.from(range.getClientRects());
                    const oneLine = Math.max(...rects.map(r => r.top)) < Math.min(...rects.map(r => r.bottom));
                    return oneLine && ink.width > 0
                        && ink.left >= box.left - 0.5 && ink.right <= box.right + 0.5
                        && el.scrollWidth <= el.clientWidth && getComputedStyle(el).overflow === 'visible';
                });
            }""")
            assert page.locator("#p5-card .panel").evaluate("""panel => {
                const title = panel.querySelector('h2');
                return title.scrollWidth <= title.clientWidth
                    && title.offsetHeight <= Math.ceil(parseFloat(getComputedStyle(title).lineHeight))
                    && panel.scrollHeight <= panel.clientHeight && panel.scrollWidth <= panel.clientWidth;
            }""")
            assert page.locator("#p5-device").evaluate("""async img => {
                await img.decode();
                const card = img.closest('.card');
                const top = card.querySelector('.top'), panel = card.querySelector('.panel');
                return img.offsetHeight <= 215 && top.offsetTop + top.offsetHeight <= img.parentElement.offsetTop
                    && img.parentElement.offsetTop + img.offsetHeight <= panel.offsetTop;
            }""")


def test_p5_title_escapes_the_prefix_and_preserves_custom_titles(fix: dict) -> None:
    with _chromium() as browser:
        page = browser.new_page(offline=True, reduced_motion="reduce")
        for lang, fallback in (("zh", "桌面算力"), ("en", "Desktop Compute")):
            for title, eyebrow in (("<img src=x> Agent Computer", "<img src=x>"), ("Old <b>title", "")):
                card = {"mode": "ideal", "title": title, "panel_title": "", "body": "<b>text"}
                page.set_content(render.render_html(fix["census"], {}, angles={"hardware_v3": card}, lang=lang))
                page.keyboard.press("5")
                assert page.locator("#p5-title img, #p5-title b, #p5-body b").count() == 0
                assert page.locator("#p5-card .top.has-eyebrow").count() == int(bool(eyebrow))
                assert page.locator("#p5-title .ey").all_text_contents() == ([eyebrow] if eyebrow else [])
                assert page.locator("#p5-title").text_content() == (eyebrow + "Agent Computer" if eyebrow else title)
                assert page.locator("#p5-panel-title").text_content() == fallback
                assert page.locator("#p5-body").text_content() == "<b>text"


def test_interaction_bridges(html: str) -> None:
    for bridge in ('annual-report-key', 'annual-report-screen', 'annual-report-page',
                   'annual-report-theme', 'annual-report-host', 'pam: "esc"'):
        assert bridge in html
    assert "showModal()" in html
    assert "dlg.close()" in html
    for key in ("ArrowRight", "ArrowLeft", "Home", "End", "Escape"):
        assert key in html, f"缺按键：{key}"
    assert "/^[1-6]$/" in html


def test_no_synthetic_download(html: str) -> None:
    for token in ("createObjectURL", "Blob(", "link.click()", "a.download",
                  ".download =", 'download="', "msSaveBlob", "toBlob("):
        assert token not in html, f"还在合成下载：{token}"


def test_iframe_navigation_bridge(html: str) -> None:
    text = flat(html)
    assert "touch-action:pan-y" in text
    assert "overscroll-behavior:contain" in text
    assert "el(\"stage\").addEventListener(\"touchstart\"" in text
    assert "{ passive: true }" in text
    assert '<main id="stage" tabindex="-1">' in html
    assert "if (!hosted) takeFocus();" in text
    assert "annual-report-screen" in html and "annual-report-key" in html
    assert "n >= 1 && n <= slides.length" in text
    assert "Math.abs(dx) > 38" in text
    assert "annual-report-page" in html


# ───────────────────────── 8. 年度人格 / Agent Computer补齐 ─────────────────────────
def test_v3_persona_and_hardware_built_when_missing(fix: dict) -> None:
    payload = render.boot_payload(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                  themes=fix["themes"], angles=fix["angles"], lang="zh")
    p = payload["angles"]["persona_v3"]
    h = payload["angles"]["hardware_v3"]
    assert set(p) >= {"id", "matched", "name", "art", "line", "copy", "facts", "evidence", "engine"}
    assert set(h) >= {"mode", "title", "lead", "panel_title", "facts", "body", "footer_note", "evidence"}
    assert p["engine"] == "deterministic" and h["engine"] == "deterministic"


def test_v3_existing_angles_values_are_preferred(fix: dict) -> None:
    angles = copy.deepcopy(fix["angles"])
    persona = {"id": "MULTI_WINDOW", "matched": True, "name": "多窗指挥官", "art": "dispatch",
               "line": "一个人在电脑前，三个项目在开工。", "copy": "测试文案。",
               "facts": [["并行 Agent 峰值", "4 款"]], "evidence": {}, "engine": "llm"}
    hardware = {"mode": "local", "title": "你的现役 Agent Computer", "lead": "测试导语。",
                "panel_title": "本地工作站 · 测试", "facts": [["统一内存", "64 GB"]],
                "body": "测试正文。", "footer_note": "统计周期说明", "evidence": {}, "engine": "llm"}
    angles["persona_v3"] = persona
    angles["hardware_v3"] = hardware
    payload = render.boot_payload(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                  themes=fix["themes"], angles=angles, lang="zh")
    assert payload["angles"]["persona_v3"] == persona
    assert payload["angles"]["hardware_v3"] == hardware | {"footer_note": ""}
    assert hardware["footer_note"] == "统计周期说明"


def test_v3_census_fallback_is_moved_into_angles(fix: dict) -> None:
    census = copy.deepcopy(fix["census"])
    persona = {"id": "OBSERVED_HABIT", "matched": False, "name": "稳步推进中", "art": "neutral",
               "line": "", "copy": "仅记录。", "facts": [], "evidence": {}, "engine": "deterministic"}
    census["persona_v3"] = persona
    payload = render.boot_payload(census, fix["narrative"], semantic=fix["semantics"],
                                  themes=fix["themes"], angles=fix["angles"], lang="zh")
    assert payload["angles"]["persona_v3"]["id"] == "OBSERVED_HABIT"
    assert "hardware_v3" in payload["angles"]


def test_old_hardware_copy_is_rebuilt_from_the_saved_evidence(fix: dict) -> None:
    old = {"mode": "ideal", "facts": [["存储", "4 TB"]], "lead": "峰值 6 个 Agent",
           "body": "错误型号 / 旧配置", "footer_note": "旧版说明"}
    fresh = render.boot_payload(fix["census"], {}, angles={"hardware_v3": old})["angles"]["hardware_v3"]
    assert fresh["mode"] == "ideal" and fresh["facts"][-1][0] == "流畅并发"
    assert fresh["footer_note"] == "" and "错误型号" not in fresh["body"]
    stale = fresh | {"body": "5 路并发各 40 TPS。", "footer_note": "旧版说明"}
    html = render.render_html(fix["census"] | {"hardware_v3": stale}, {})
    assert "40 TPS" not in html and "旧版说明" not in html
    assert payload_of(html)["angles"]["hardware_v3"] == fresh
    machine = {"hostname": "drawingdesk", "serial": "private-serial", "gpu_count": 1}
    saved = fresh | {"evidence": fresh["evidence"] | {"detected_machine": machine}}
    html = render.render_html(fix["census"] | {"detected_machine": machine}, {}, angles={"hardware_v3": saved})
    assert "drawingdesk" not in html and "private-serial" not in html
    assert payload_of(html)["angles"]["hardware_v3"]["evidence"]["detected_machine"] == {"gpu_count": 1}
    legacy_goal = "后台" + "目标"
    old = {"mode": "local", "facts": [[legacy_goal, "3 次"]], "footer_note": "旧版说明",
           "evidence": {"device_model": "2× RTX 5090 D", "task_count": 4, "top_task_label": legacy_goal,
                        "top_task_count": 3, "active_days": 2, "stats_range": "2026-11-02 ~ 2026-11-03",
                        "dedup_gpu_hours": 3, "merged_intervals": 2}}
    local = render.boot_payload(fix["census"], {}, angles={"hardware_v3": old})["angles"]["hardware_v3"]
    assert local["mode"] == "local" and local["device_form"] == "long_box"
    assert local["panel_title"] == "本地工作站 · 2× RTX 5090 D"
    assert local["facts"][-1] == ["本地推理", "4 次"] and local["footer_note"] == ""
    assert local["evidence"]["merged_intervals"] == 2 and local["evidence"]["top_task_count"] == 3
    assert "推进目标" in local["body"] and legacy_goal not in json.dumps(local, ensure_ascii=False)


@pytest.mark.parametrize(("lang", "old_title", "title", "label", "old_value", "value"), [
    ("zh", "你的本地工作站", "你的现役 Agent Computer", "本地推理", "7 次", "11 次"),
    ("en", "Your Local Workstation", "Your Active Agent Computer", "Local Runs", "7", "11"),
])
@pytest.mark.parametrize("stale", ["legacy", "title", "device_form", "count"])
def test_guest_html_rebuilds_legacy_local_runs(fix, lang, old_title, title, label, old_value, value, stale):
    model = "2× RTX 5090 D"
    evidence = {"has_local_history": True, "device_model": model, "stats_range": "2026-11-02 ~ 2026-11-03",
                "dedup_gpu_hours": 3, "active_days": 2, "task_count": 11, "top_task_label": label,
                "top_task_count": 7, "merged_intervals": 2}
    facts = ([["Active days", "2 d"], ["GPU time", "3 h"]] if lang == "en" else
             [["AI 活跃天数", "2 天"], ["GPU 任务时长", "3 小时"]])
    old = {"mode": "local", "title": old_title if stale in ("legacy", "title") else title,
           "panel_title": ("Local · " if lang == "en" else "本地工作站 · ") + model,
           "facts": [*facts, [label, old_value if stale in ("legacy", "count") else value]],
           "footer_note": evidence["stats_range"], "evidence": evidence}
    if stale != "legacy":
        old["device_form"] = "compact" if stale == "device_form" else "long_box"
    # 直接序列化旧版 payload，避免在进入访客入口之前就被新版 boot_payload 纠正。
    payload = {"lang": lang, "census": fix["census"], "angles": {"hardware_v3": old}}
    original, _ = render._render_document(payload, False)
    exported = render.guest_html(original.encode("utf-8"))
    assert exported is not None
    html = exported.decode("utf-8")
    card = payload_of(html)["angles"]["hardware_v3"]
    assert card["mode"] == "local" and card["title"] == title
    assert card["device_form"] == "long_box" and '"device":""' in html
    assert card["facts"][2] == [label, value]
    assert card["evidence"]["top_task_count"] == 7 and card["evidence"]["task_count"] == 11


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_sensitive_legacy_task_labels_never_reach_the_card_or_guest_html(fix, lang):
    local = {"device_model": "RTX 4090", "stats_range": "2026-11-02", "dedup_gpu_hours": 3,
             "active_days": 1, "task_count": 11, "top_task_count": 7,
             "top_task_label": "财务资料", "top_task_label_en": "Payroll"}
    card = hardware_v3.build_hardware({}, local_hardware=local, lang=lang)
    assert card["mode"] == "local"
    legacy = card | {"body": "Payroll" if lang == "en" else "财务资料", "evidence": local}
    args = {"lang": lang, "census": fix["census"], "angles": {"hardware_v3": legacy}}
    original, _ = render._render_document(args, False)
    guest = render.guest_html(original.encode("utf-8"))
    for text in (json.dumps(card, ensure_ascii=False), render.render_html(narrative={}, **args), guest.decode("utf-8")):
        assert "财务资料" not in text and "Payroll" not in text
    assert payload_of(guest.decode("utf-8"))["angles"]["hardware_v3"]["facts"] == card["facts"]


@pytest.mark.parametrize("field", ["top_task_label", "top_task_label_en"])
def test_legacy_custom_task_cannot_restore_outer_hostname_on_rebuild(fix, field):
    local = {"device_model": "RTX 4090", "stats_range": "2026-11-02", "dedup_gpu_hours": 3,
             "active_days": 1, "task_count": 11, "top_task_count": 7,
             "detected_machine": {"gpu_count": 1}, field: "Testdesk"}
    census = fix["census"] | {"detected_machine": {"hostname": "testdesk.local"}}
    card = hardware_v3.build_hardware(census, local_hardware=local, lang="en")
    assert card["mode"] == "local" and card["evidence"]["top_task_label"] == "Local Runs"
    legacy = card | {"evidence": local, "body": "Most runs were for Testdesk."}
    args = {"lang": "en", "census": census, "angles": {"hardware_v3": legacy}}
    original, _ = render._render_document(args, False)
    guest = render.guest_html(original.encode("utf-8"))
    for html in (render.render_html(narrative={}, **args), guest.decode("utf-8")):
        assert "testdesk" not in html.casefold()
        assert payload_of(html)["angles"]["hardware_v3"] == card


def test_saved_local_card_cannot_reuse_hostname_as_model(fix):
    local = {"device_model": "testdesk", "stats_range": "2026-11-02", "dedup_gpu_hours": 1,
             "active_days": 1, "task_count": 1}
    card = hardware_v3.build_hardware({}, local_hardware=local)
    card["evidence"]["hostname"] = "testdesk.local"
    args = {"census": fix["census"], "angles": {"hardware_v3": card}}
    original, _ = render._render_document(args, False)
    guest = render.guest_html(original.encode("utf-8"))
    for html in (render.render_html(narrative={}, **args), guest.decode("utf-8")):
        assert "testdesk" not in html
        assert payload_of(html)["angles"]["hardware_v3"]["mode"] == "ideal"


def test_v3_hardware_local_mode_maps_to_state_one(fix: dict) -> None:
    angles = copy.deepcopy(fix["angles"])
    angles["hardware_v3"] = {
        "mode": "local", "title": "你的现役 Agent Computer", "lead": "9 月到 12 月，它陪你跑了 326 次任务。",
        "panel_title": "本地工作站 · RTX 4080",
        "facts": [["AI 活跃天数", "76 天"], ["GPU 实际用时", "118 小时"], ["本地推理", "326 次"]],
        "body": "近六成任务都在处理图像。", "footer_note": "9 月 1 日至 12 月 18 日",
        "evidence": {"has_local_history": True}, "engine": "deterministic"}
    payload = render.boot_payload(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                  themes=fix["themes"], angles=angles, lang="zh")
    assert payload["angles"]["hardware_v3"]["mode"] == "local"
    assert payload["angles"]["hardware_v3"]["footer_note"] == ""
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=angles, lang="zh")
    assert payload_of(html_text)["angles"]["hardware_v3"] == payload["angles"]["hardware_v3"]
    assert "9 月 1 日至 12 月 18 日" not in html_text


def test_v3_degraded_persona_is_neutral(fix: dict) -> None:
    angles = copy.deepcopy(fix["angles"])
    angles["persona_v3"] = {
        "id": "OBSERVED_HABIT", "matched": False, "name": "刚开启的协作", "art": "neutral",
        "line": "先把真实记录留好。", "copy": "只展示确实践测到的数字。",
        "facts": [["活跃天数", "2 天"]], "evidence": {}, "engine": "deterministic"}
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=angles, lang="zh")
    assert "data-look=\"neutral\"" not in html_text
    assert "刚开启的协作" in html_text


# ───────────────────────── 9. 岁末来信与导出默认隐藏 ─────────────────────────
def test_include_full_letter_true_keeps_letter_and_flag(fix: dict) -> None:
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=fix["angles"],
                                   include_full_letter=True)
    payload = payload_of(html_text)
    assert payload["angles"]["letter"] == LETTER_BODY
    assert payload["angles"]["letter_full_included"] is True
    assert "letter" not in payload["narrative"]["p5"]
    assert fix["narrative"]["p5"]["letter"] == LETTER_BODY
    assert html_text.count(json.dumps(LETTER_BODY, ensure_ascii=False)) == 1


def test_include_full_letter_false_strips_letter_and_extracts_preview(fix: dict) -> None:
    dirty = copy.deepcopy(fix)
    dirty["angles"].pop("letter_preview", None)
    secret = (
        "这是不应该出现在导出产物里的完整私人来信正文，用来确认导出与分享时整段全文都会被彻底剥离，"
        "卡面只保留开头那一小段摘录，其余段落只留在本地，不会跟着卡片一起发出去。"
        "\n\n第二段的私密内容也不能泄露。"
    )
    dirty["angles"]["letter"] = secret
    dirty["narrative"]["p5"]["letter"] = secret
    html_text = render.render_html(dirty["census"], dirty["narrative"], semantic=dirty["semantics"],
                                   themes=dirty["themes"], angles=dirty["angles"],
                                   include_full_letter=False)
    payload = payload_of(html_text)
    assert "letter" not in payload["angles"]
    assert "letter" not in payload["narrative"]["p5"]
    assert payload["angles"]["letter_full_included"] is False
    assert payload["angles"]["letter_export_default_hidden"] is True
    assert payload["angles"]["letter_preview"].startswith("这是不应该出现在导出产物里的")
    assert "第二段的私密内容也不能泄露" not in html_text
    assert "不会跟着卡片一起发出去" not in html_text


def test_include_full_letter_false_keeps_existing_preview(fix: dict) -> None:
    dirty = copy.deepcopy(fix)
    dirty["angles"]["letter_preview"] = "保留这段开头。"
    payload = render.boot_payload(dirty["census"], dirty["narrative"], semantic=dirty["semantics"],
                                  themes=dirty["themes"], angles=dirty["angles"],
                                  include_full_letter=False)
    assert payload["angles"]["letter_preview"] == "保留这段开头。"
    assert "letter" not in payload["angles"]


def test_letter_modal_is_outside_cards_and_print_hidden() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert re.search(r"@media print\s*\{\s*#letter\s*\{\s*display\s*:\s*none\s*!important;?\s*\}\s*\}", text)
    deck_end = text.index("</div>", text.index('<div id="deck">'))
    dialog_at = text.index('<dialog id="letter">')
    assert dialog_at > deck_end
    assert 'id="letter-open"' in text
    assert "letter-private" not in text
    assert "完整来信仅本地私密阅读" not in text


# ───────────────────────── 10. 落盘与兼容 ─────────────────────────
def test_write_to_path(tmp_path: Path, fix: dict) -> None:
    target = render.write(tmp_path / "sub" / "wrapped.html", census=fix["census"],
                          narrative=fix["narrative"], semantic=fix["semantics"],
                          themes=fix["themes"], angles=fix["angles"], lang="zh", theme="dark")
    assert target.exists()
    text = target.read_text(encoding="utf-8")
    assert text == render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                      themes=fix["themes"], angles=fix["angles"],
                                      lang="zh", theme="dark")
    assert payload_of(text)["theme"] == "dark"


def test_write_include_full_letter_false(tmp_path: Path, fix: dict) -> None:
    target = render.write(tmp_path / "export.html", census=fix["census"],
                          narrative=fix["narrative"], semantic=fix["semantics"],
                          themes=fix["themes"], angles=fix["angles"], include_full_letter=False)
    text = target.read_text(encoding="utf-8")
    assert "第二段的私密内容" not in text
    payload = payload_of(text)
    assert payload["angles"]["letter_full_included"] is False
    assert "letter" not in payload["angles"] and "letter" not in payload["narrative"]["p5"]


def test_write_rejects_unknown_keyword(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        render.write(tmp_path / "x.html", census={}, narrative={}, safe={})


def test_missing_blocks_do_not_crash() -> None:
    html_text = render.render_html({"tokens": {"total": 1000}, "sessions": {"total": 10}},
                                   {"p1": {"headline": "只有一句标题"}})
    payload = payload_of(html_text)
    assert payload["semantics"] == {} and payload["themes"] == {}
    assert "persona_v3" in payload["angles"] and "hardware_v3" in payload["angles"]
    for hook in HOOKS:
        assert f'id="{hook}"' in html_text


def test_two_calls_are_identical(fix: dict) -> None:
    a = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                           themes=fix["themes"], angles=fix["angles"])
    b = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                           themes=fix["themes"], angles=fix["angles"])
    assert a == b


# ───────────────────────── 11. 真渲染回归（Chromium 不可用则跳过） ─────────────────────────
@pytest.mark.parametrize("year", [2026, 2028])
def test_full_calendar_colors_match_the_same_dates_in_reverse_order(year):
    from pam.annual_report.census import _year_days

    cells = [{"date": day, "sessions": 1, "tokens": (i % 5 + 1) * 100} for i, day in enumerate(_year_days(year))]
    colors = []
    with _chromium() as browser:
        page = browser.new_page()
        for heat in (cells, cells[::-1]):
            data = {"year": year, "sessions": {"total": len(cells)}, "activity": {"heatmap": heat}}
            html = render.render_html(data, {})
            assert "heatmap" not in payload_of(html)["census"]["activity"]
            page.set_content(html)
            page.wait_for_function("() => document.querySelectorAll('#p3-grid i').length === 371")
            colors.append(page.locator("#p3-grid i").evaluate_all("items => items.map(i => i.style.backgroundColor)"))
    assert len(set(colors[0])) == 5
    assert colors[0] == colors[1]


def test_six_screens_render_and_letter_modal_flow() -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    fix = _fixture()
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page(viewport={"width": 390, "height": 844})
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                       themes=fix["themes"], angles=fix["angles"], lang="zh")
        page.set_content(html_text)
        page.wait_for_function("() => document.querySelectorAll('#p3-grid i').length === 371")
        assert page.locator("#deck .slide").count() == 6
        for index in range(1, 7):
            text = " ".join((page.locator(f"#p{index}").inner_text() or "").split())
            assert text, f"p{index} 空白"
            assert not re.search(r"0[1-6] */ *06", text)
            assert "FAMILIAR / 2026" in text
            assert page.locator(f"#p{index} .foot b").count() == 0
        assert "年度账单" in page.locator("#p1").inner_text()
        assert "Claude Opus 5.5" in page.locator("#p2").inner_text()
        assert "04:25" in page.locator("#p3").inner_text()
        assert "最长连续活跃" in page.locator("#p3").inner_text()
        assert page.locator("#p4-title").inner_text().strip()
        assert page.locator("#p5-panel-title").inner_text().strip()
        assert page.locator("#p5-device").get_attribute("src").startswith("data:image/webp;base64,")
        assert "Dec. 2026" in page.locator("#p6-paper").inner_text()
        page.keyboard.press("6")
        page.wait_for_function("() => document.body.dataset.card === '6'")
        page.locator("#letter-open").click()
        page.wait_for_function("() => document.getElementById('letter').open === true")
        body = page.locator("#letter-body").inner_text()
        assert "第一段" not in body and "第二段的私密内容" not in body
        assert "那些改到一半又推开重来的窗口" in body
        assert "Mili" in body and "二〇二六年十二月" in body
        page.keyboard.press("Escape")
        page.wait_for_function("() => document.getElementById('letter').open === false")
        assert not errors, errors
        browser.close()


def test_export_excerpt_has_no_full_letter_or_dead_button() -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    fix = _fixture()
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page(viewport={"width": 390, "height": 844})
        html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                       themes=fix["themes"], angles=fix["angles"],
                                       include_full_letter=False)
        assert "那些改到一半又推开重来的窗口" not in html_text
        assert "完整来信仅本地私密阅读" not in html_text
        page.set_content(html_text)
        page.keyboard.press("6")
        page.wait_for_function("() => document.body.dataset.card === '6'")
        assert page.locator("#letter-open").is_hidden()
        assert page.locator("#letter-body").inner_text().strip() == ""
        assert page.locator("#p6-preview").inner_text() == fix["angles"]["letter_preview"]
        assert page.locator("#letter-private").count() == 0
        browser.close()
