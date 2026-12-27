# v3 渲染层自检：6 屏结构、DOM 钩子、注入 payload、零值隐藏、分位分档、双语文案、
# 年度人格 / 年度硬件补齐、岁末来信导出默认隐藏与 5 张静态 WebP 注入。
from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path

import pytest

from pam.annual_report import render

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
    "p5-card", "p5-device", "p5-panel-title", "p5-facts", "p5-body",
    "p6-paper", "p6-preview", "letter-open", "letter-private",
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
    for n in range(1, 7):
        assert f"0{n} / 06" in html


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
    assert "usd > 0 ? cash(usd)" in text
    assert "channels" not in text


def test_zero_priced_model_not_in_receipt_payload_guard(fix: dict) -> None:
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=fix["angles"])
    payload = payload_of(html_text)
    zero = [m for m in payload["census"]["cost"]["by_model"] if m["usd"] == 0]
    assert zero and zero[0]["name"] == "Legacy Lab Model"
    assert "usd > 0 ? cash(usd)" in html_text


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
                 "Latest night", "Read the full letter", "Year-End Letter"):
        assert word in html_text, f"英文词表缺：{word}"


def test_chinese_vocab(fix: dict) -> None:
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=fix["angles"], lang="zh")
    for word in ("年度账单", "年度搭档", "时间节律", "年度人格", "年度硬件", "岁末来信",
                 "读完整封信", "完整来信仅本地私密阅读", "全部模型合计"):
        assert word in html_text, f"中文词表缺：{word}"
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
def test_v3_assets_injected_as_webp_data_uris(html: str) -> None:
    assets = render._load_v3_assets()
    assert set(assets) == {mark for mark, _ in render._ASSET_PLACEHOLDERS}
    for uri in assets.values():
        assert uri.startswith("data:image/webp;base64,")
        assert render._asset_js_uri(uri) in html
    assert html.count("data:image/webp;base64,") >= 5
    assert "__PAM_ASSET" not in html
    assert "http://" not in html and "https://" not in html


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


# ───────────────────────── 8. 年度人格 / 年度硬件补齐 ─────────────────────────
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
    hardware = {"mode": "local", "title": "你的本地工作站", "lead": "测试导语。",
                "panel_title": "本地工作站 · 测试", "facts": [["统一内存", "64 GB"]],
                "body": "测试正文。", "footer_note": "统计周期说明", "evidence": {}, "engine": "llm"}
    angles["persona_v3"] = persona
    angles["hardware_v3"] = hardware
    payload = render.boot_payload(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                  themes=fix["themes"], angles=angles, lang="zh")
    assert payload["angles"]["persona_v3"] == persona
    assert payload["angles"]["hardware_v3"] == hardware


def test_v3_census_fallback_is_moved_into_angles(fix: dict) -> None:
    census = copy.deepcopy(fix["census"])
    persona = {"id": "OBSERVED_HABIT", "matched": False, "name": "稳步推进中", "art": "neutral",
               "line": "", "copy": "仅记录。", "facts": [], "evidence": {}, "engine": "deterministic"}
    census["persona_v3"] = persona
    payload = render.boot_payload(census, fix["narrative"], semantic=fix["semantics"],
                                  themes=fix["themes"], angles=fix["angles"], lang="zh")
    assert payload["angles"]["persona_v3"]["id"] == "OBSERVED_HABIT"
    assert "hardware_v3" in payload["angles"]


def test_v3_hardware_local_mode_maps_to_state_one(fix: dict) -> None:
    angles = copy.deepcopy(fix["angles"])
    angles["hardware_v3"] = {
        "mode": "local", "title": "你的本地工作站", "lead": "9 月到 12 月，它陪你跑了 326 次任务。",
        "panel_title": "本地工作站 · RTX 4080",
        "facts": [["AI 活跃天数", "76 天"], ["GPU 任务时长", "118 小时"], ["图像处理", "192 次"]],
        "body": "近六成任务都在处理图像。", "footer_note": "9 月 1 日至 12 月 18 日",
        "evidence": {"has_local_history": True}, "engine": "deterministic"}
    payload = render.boot_payload(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                  themes=fix["themes"], angles=angles, lang="zh")
    assert payload["angles"]["hardware_v3"]["mode"] == "local"
    html_text = render.render_html(fix["census"], fix["narrative"], semantic=fix["semantics"],
                                   themes=fix["themes"], angles=angles, lang="zh")
    assert 'data-state="1"' in html_text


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
    assert payload["narrative"]["p5"]["letter"] == LETTER_BODY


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
    assert "letter_full_included" in text
    assert "letter-private" in text
    assert "完整来信仅本地私密阅读" in text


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
            assert f"0{index} / 06" in text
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


def test_export_hidden_letter_renders_private_notice() -> None:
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
        page.set_content(html_text)
        page.keyboard.press("6")
        page.wait_for_function("() => document.body.dataset.card === '6'")
        assert page.locator("#letter-open").is_hidden()
        notice = page.locator("#letter-private")
        assert notice.is_visible()
        assert "完整来信仅本地私密阅读" in notice.inner_text()
        assert page.locator("#letter-body").inner_text().strip() == ""
        browser.close()
