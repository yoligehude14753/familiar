# 渲染层公共卫生（v3）：注入点唯一、模板自包含、6 屏、落盘、参数字面量、脏数字、原始原话池不进产物。
#
# 说明：v3 的六屏契约、钩子表、零值隐藏、分位分档、双语文案、静态资源与来信隐藏回归在 `test_render_v33.py`；
# 这个文件只管「渲染层本身别出卫生事故」，保持短小，避免两边重复断言互相牵制。
# 口径：_annual_report/CONTRACT-v3.3.md §0（铁律）/ §3（DOM 与 payload）/ §13（工程纪律）。
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from pam.annual_report import render

TEMPLATE = render.TEMPLATE_PATH
DATA_ID = render.DATA_ID
DATA_TAG = '<script id="' + DATA_ID + '" type="application/json">'
DATA_BLOCK_RE = re.compile(
    r'<script\b[^>]*\bid="' + re.escape(DATA_ID) + r'"[^>]*>(?P<body>.*?)</script>', re.S
)
LEFTOVER_RE = re.compile(r"__PAM_[A-Z0-9_]+__")

MINI_CENSUS: dict = {
    "year": 2026, "empty": False,
    "tokens": {"input": 5_000_000, "cached_input": 2_400_000_000, "cache_write": 20_000_000,
               "output": 28_000_000, "total": 2_450_000_000,
               "input_ratio": 0.9885, "output_ratio": 0.0114, "cache_hit_ratio": 0.88},
    "cost": {"usd": 3_891.42, "cache_savings_usd": 2_160.55, "raw_cost_usd": 6_051.97,
             "by_model": [{"model": "gpt-5.6", "name": "GPT-5.6", "usd": 2_100.0, "share": 0.54}]},
    "sessions": {"human": 68, "spawned": 1_370, "total": 1_438},
    "agents": [{"id": "codex", "name": "Codex", "sessions": 900, "tokens": 1_500_000_000, "share": 0.61}],
    "models": [{"id": "gpt-5.6", "name": "GPT-5.6", "sessions": 700, "tokens": 1_200_000_000, "share": 0.49}],
    "channels": [],
    "activity": {"streak_days": 12, "busiest_day": {"date": "2026-12-10", "tokens": 180_000_000, "sessions": 45},
                 "latest_night": {"date": "2026-12-08", "local_time": "03:42"},
                 "heatmap": [{"date": "2026-01-01", "tokens": 137}, {"date": "2026-01-02", "tokens": 900},
                             {"date": "2026-01-03", "tokens": 4_100}, {"date": "2026-01-04", "tokens": 0}],
                 "hourly": [1, 0, 0, 0, 0, 1, 2, 5, 9, 12, 18, 22, 20, 19, 24, 26, 21, 18, 15, 12, 9, 6, 3, 2]},
    "labels": [{"id": "grinder", "label": "真·肝帝", "desc": "连肝 12 天"}],
}
MINI_NARRATIVE: dict = {
    "lang": "zh", "engine": "offline",
    "p1": {"headline": "2026，你一共烧了 2.45B Token", "input_line": "98.9% 在读上下文",
           "output_line": "写出来的只有 1.1%", "bill_note": "无缓存原价约 $6,052"},
    "p5": {"angle": "magazine", "angle_title": "人物侧写", "verdict_title": "稳住的那种",
           "insights": [{"text": "全年 1,438 个 Session。", "evidence": ["sessions.total"]}],
           "golden_quote": "把工具用成习惯，才算真的学会。",
           "mini_stats": [{"label": "Token", "value": "2.45B"}]},
}


def _payload(html_text: str) -> dict:
    found = list(DATA_BLOCK_RE.finditer(html_text))
    assert len(found) == 1
    return json.loads(found[0].group("body"))


# ───────────────────────── 模板卫生 ─────────────────────────
def test_injection_point_is_unique_and_typed() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert text.count(render.PLACEHOLDER) == 1
    assert text.count(DATA_TAG) == 1
    # 注入点必须包在 application/json 里，前端才用 JSON.parse 读
    assert DATA_TAG in text


def test_template_is_self_contained() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "<script src" not in text
    assert 'rel="stylesheet"' not in text
    assert "http://" not in text and "https://" not in text
    assert "@import" not in text


def test_template_has_p6_and_no_defensive_ui() -> None:
    text = TEMPLATE.read_text(encoding="utf-8").lower()
    assert 'id="p6"' in text and 'data-screen="6"' in text
    for mark in ("data-redact", "radar", "confidence"):
        assert mark not in text, mark


# ───────────────────────── 注入 ─────────────────────────
def test_payload_has_seven_keys_and_no_dual_track() -> None:
    payload = render.boot_payload(MINI_CENSUS, MINI_NARRATIVE, lang="zh", theme="auto")
    assert set(payload) == {"census", "narrative", "semantics", "themes", "angles", "lang", "theme"}
    assert "display" not in payload and "safe" not in payload


def test_missing_blocks_become_empty_dicts_and_v3_defaults() -> None:
    payload = render.boot_payload(MINI_CENSUS, None, semantic=None, themes=None, angles=None)
    assert payload["narrative"] == {"lang": "zh"}
    assert payload["semantics"] == {} and payload["themes"] == {}
    assert "persona_v3" in payload["angles"] and "hardware_v3" in payload["angles"]
    empty = render.boot_payload({}, None, semantic=None, themes=None, angles=None)
    assert empty["semantics"] == {} and empty["themes"] == {}
    assert "persona_v3" not in empty["angles"] and "hardware_v3" not in empty["angles"]


def test_non_finite_becomes_zero() -> None:
    dirty = copy.deepcopy(MINI_CENSUS)
    dirty["tokens"]["total"] = float("-inf")
    payload = render.boot_payload(dirty, MINI_NARRATIVE)
    assert payload["census"]["tokens"]["total"] == 0.0


def test_dirty_status_is_derived_when_absent() -> None:
    empty = {"sessions": {"total": 0}, "tokens": {"total": 0}, "agents": []}
    assert render.boot_payload(empty, {})["census"]["empty"] is True
    assert render.boot_payload(MINI_CENSUS, {})["census"]["empty"] is False


def test_raw_prompt_pool_is_dropped_everywhere() -> None:
    dirty = copy.deepcopy(MINI_CENSUS)
    dirty["prompt_pool"] = ["用户自己写的置信度测试"]
    dirty["activity"]["samples"] = ["原始首句"]
    themes = {"themes": [], "prompt_pool": ["另一批原料"]}
    payload = render.boot_payload(dirty, MINI_NARRATIVE, themes=themes)
    assert "prompt_pool" not in payload["census"]
    assert "samples" not in payload["census"]["activity"]
    assert "prompt_pool" not in payload["themes"]
    html_text = render.render_html(dirty, MINI_NARRATIVE, themes=themes)
    assert "置信度" not in html_text


# ───────────────────────── 产物 ─────────────────────────
def test_render_is_clean() -> None:
    html_text = render.render_html(MINI_CENSUS, MINI_NARRATIVE, lang="zh", theme="dark")
    assert html_text.startswith("<!DOCTYPE html>")
    assert LEFTOVER_RE.search(html_text) is None
    assert "NaN" not in html_text and "undefined" not in html_text
    assert "</script>" not in DATA_BLOCK_RE.search(html_text).group("body")
    assert _payload(html_text)["theme"] == "dark"


def test_render_requires_single_placeholder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    broken = tmp_path / "broken.html"
    broken.write_text("<html><body>没有注入点</body></html>", encoding="utf-8")
    monkeypatch.setattr(render, "TEMPLATE_PATH", broken)
    with pytest.raises(RuntimeError):
        render.render_html(MINI_CENSUS, MINI_NARRATIVE)


def test_write_creates_parents_and_returns_path(tmp_path: Path) -> None:
    target = render.write(tmp_path / "a" / "b" / "wrapped.html", census=MINI_CENSUS,
                          narrative=MINI_NARRATIVE, lang="zh", theme="auto")
    assert isinstance(target, Path)
    assert target.exists()
    assert target.read_text(encoding="utf-8") == render.render_html(MINI_CENSUS, MINI_NARRATIVE)


def test_lang_theme_normalization() -> None:
    assert render._lang("en-US") == "en"
    assert render._lang("ja") == "zh"
    assert render._theme("dark") == "dark"
    assert render._theme("sepia") == "auto"


def test_template_reloaded_each_render(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """模板每次读盘：改模板不用重启进程（开发期反复调版面的前提）。"""
    copy_path = tmp_path / "tpl.html"
    copy_path.write_text(TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(render, "TEMPLATE_PATH", copy_path)
    first = render.render_html(MINI_CENSUS, MINI_NARRATIVE)
    copy_path.write_text(copy_path.read_text(encoding="utf-8") + "\n<!-- marker -->\n", encoding="utf-8")
    second = render.render_html(MINI_CENSUS, MINI_NARRATIVE)
    assert "<!-- marker -->" not in first
    assert "<!-- marker -->" in second
