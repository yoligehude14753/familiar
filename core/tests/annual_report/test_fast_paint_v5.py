# v3 单文件 / 外置渲染脚本与 6 屏真渲染回归：
#   - `data-render` 标记、≤12 行引导（探测 / 回落），回落真的执行内联 `paint()`；
#   - 外置脚本与模板内联脚本逐字节同源，文件名按内容 hash；
#   - 无 sidecar（file:// / 拷进空目录）时 6 屏都有内容；
#   - 5 张静态 WebP 全部以 data URI 注入，导出默认隐藏完整来信。
import contextlib
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import pytest

from pam.annual_report import render

TEMPLATE = render.TEMPLATE_PATH

CENSUS = {
    "schema": "pam.annual_report.census/3",
    "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
    "generated_at": "2026-12-17T12:00:00+08:00", "empty": False,
    "tokens": {"total": 2_450_000_000, "input": 2_440_000_000, "cached_input": 2_170_000_000,
               "cache_write": 20_000_000, "output": 7_000_000,
               "input_ratio": 0.9973, "output_ratio": 0.0027, "cache_hit_ratio": 0.889},
    "cost": {"usd": 1234.5, "raw_cost_usd": 2611.0, "cache_savings_usd": 1376.5, "currency": "USD"},
    "sessions": {"human": 190, "spawned": 230, "total": 420},
    "agents": [{"id": "claude_code", "name": "Claude Code", "brand_id": "claude_code",
                "tokens": 1_200_000_000, "sessions": 180},
               {"id": "codex", "name": "Codex", "brand_id": "codex",
                "tokens": 800_000_000, "sessions": 120}],
    "models": [{"id": "claude-sonnet-4", "name": "Claude Sonnet 4", "brand_id": "anthropic",
                "tokens": 900_000_000, "sessions": 140}],
    "projects": {"count": 4, "top": [{"cwd": "/u/x/familiar", "name": "familiar", "sessions": 120}]},
    "activity": {
        "days_active": 177, "streak_days": 22,
        "busiest_day": {"date": "2026-02-28", "sessions": 22},
        "latest_night": {"date": "2026-12-16", "local_time": "04:25"},
        "heatmap": [{"date": "2026-01-0%d" % d, "tokens": 0} for d in range(1, 6)],
        "heatmap_quantiles": [10, 20, 30, 40],
    },
}

NARRATIVE = {
    "lang": "zh", "engine": "offline", "dropped": [],
    "p1": {"headline": "2026，你在 2 个 AI Agent 上一共烧了 2.45B Token",
           "input_line": "99.7% 都在读上下文，其中 88.9% 命中缓存",
           "output_line": "真正写出来的只有 0.3%"},
    "p2": {"headline": "今年最常用的是 Claude Code 与 Codex"},
    "p3": {"headline": "2 月到 12 月几乎没停过"},
    "p4": {"headline": "今年在折腾 4 个项目"},
    "p5": {"angle": "diagnosis", "angle_title": "2026 年度侧写",
           "verdict_title": "慢性凌晨型重度协作依赖",
           "insights": [{"text": "全年 420 个对话里，有 230 个丢给了后台自己跑。"}],
           "letter": "第一段私信正文。\n\n第二段私信正文。"},
}

SEMANTIC = {"projects": [{"cwd": "/u/x/familiar", "name": "Familiar 发版", "sessions": 2406}],
            "busiest_day": {"date": "2026-02-28", "name": "五屏改版冲刺"},
            "latest_night": {"date": "2026-12-16", "local_time": "04:25", "name": "海报导出"}}
THEMES = {"themes": [{"title": "发版与文档筹备", "summary": "一路补齐", "share": 0.32}],
          "prompts": [{"text": "先读 CLAUDE.md 再动代码", "count": 42}]}
ANGLES = {"angle": "diagnosis", "angle_title": "2026 年度侧写",
          "verdict_title": "慢性凌晨型重度协作依赖",
          "insights": [{"text": "全年 420 个对话。"}],
          "letter": "第一段私信正文。\n\n第二段私信正文。",
          "letter_preview": "第一段私信正文。"}


@contextlib.contextmanager
def _chromium():
    """headless chromium（playwright 没装 / 浏览器起不来就 skip，不判失败）。"""
    mod = pytest.importorskip("playwright.sync_api", reason="没装 playwright：真渲染这条跳过")
    driver = mod.sync_playwright()
    pw = None
    try:
        pw = driver.start()
        chrome = os.environ.get("RC6_CHROMIUM")
        browser = pw.chromium.launch(executable_path=chrome) if chrome else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001
        if pw is not None:
            with contextlib.suppress(Exception):
                pw.stop()
        with contextlib.suppress(Exception):
            driver.__exit__(None, None, None)
        pytest.skip(f"chromium 起不来：{exc}")
    try:
        yield browser
    finally:
        browser.close()
        pw.stop()
        driver.__exit__(None, None, None)


def _html(**kw) -> str:
    return render.render_html(CENSUS, NARRATIVE, semantic=SEMANTIC, themes=THEMES, angles=ANGLES, **kw)


def _script(text: str) -> str:
    m = re.search(r'<script id="' + re.escape(render.RENDER_SCRIPT_ID) + r'"[^>]*>(?P<body>.*?)</script>',
                  text, re.S)
    assert m is not None, "产物里没有渲染脚本"
    return m.group("body")


def _bootstrap(text: str) -> str:
    body = _script(text)
    head = body.find("// 引导（探测 / 回落")
    assert head >= 0, "引导段没了"
    return body[head:]


# ───────────────────────── A. 标记 + 引导 + 回落 ─────────────────────────
def test_template_carries_data_render_marker() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert re.search(r'<html\b[^>]*\bdata-render="inline"', text), "模板丢了 data-render 标记"
    assert text.count("data-render") >= 2
    html = _html()
    assert 'data-render="inline"' in html
    for key in ('setAttribute("data-render"', '"sidecar"', '"inline"'):
        assert key in html, f"产物里缺标记写入：{key}"


def test_bootstrap_is_short_and_probes_a_relative_hash_name() -> None:
    text = _html(sidecar=True)
    boot = [line for line in _bootstrap(text).splitlines() if line.strip()]
    assert len(boot) <= 12, f"引导超过 12 行：{len(boot)}"
    name = render.sidecar_name(render.render_script_source())
    assert re.fullmatch(r"wrapped\.[0-9a-f]{16}\.render\.js", name), name
    assert 'data-sidecar="%s"' % name in text
    assert not name.startswith(("/", "http", "//")), name
    assert "http://" not in text and "https://" not in text
    assert "<script src" not in text


def test_fallback_runs_the_inline_logic_not_a_stub() -> None:
    text = _html()
    body = _script(text)
    assert body.count("function paint() {") == 1, "渲染逻辑必须只包一层 paint()"
    boot = _bootstrap(text)
    assert 'run("inline")' in boot
    assert "paint();" in boot
    for hook in ('setText("p1-amount"', 'html("p2-pairs"', 'html("p3-grid"',
                 'setText("p4-copy"', 'setText("p5-title"', 'html("p6-preview"'):
        assert hook in body, f"内联逻辑里缺 {hook}"
    assert "empty-guide" in body


def test_file_url_never_asks_for_the_sidecar() -> None:
    boot = _bootstrap(_html(sidecar=True))
    assert re.search(r"/\^https\?:\$/", boot), "引导里没有按协议判断"
    assert "location.protocol" in boot


def test_render_falls_back_when_sidecar_script_throws() -> None:
    boot = _bootstrap(_html(sidecar=True))
    assert "catch (err)" in boot
    assert boot.count('run("inline")') >= 2, "至少要有两处回落：加载失败 / 执行抛错"


# ───────────────────────── B. 内联与外置同源 ─────────────────────────
def test_sidecar_source_is_the_inline_source() -> None:
    src = render.render_script_source()
    assert src.startswith(render.SRC_BEGIN) and src.endswith(render.SRC_END)
    assert "function paint() {" in src
    digest = hashlib.sha256(src.encode("utf-8")).hexdigest()[:16]
    assert digest in render.sidecar_name(src)
    html = _html()
    assert src.replace(render.SRC_BEGIN, "").replace(render.SRC_END, "") in html
    assert TEMPLATE.read_text(encoding="utf-8").count("function paint() {") == 1


def test_write_lands_both_files_and_html_points_at_it(tmp_path: Path) -> None:
    target = render.write(tmp_path / "wrapped.html", census=CENSUS, narrative=NARRATIVE,
                          semantic=SEMANTIC, themes=THEMES, angles=ANGLES, sidecar=True)
    sidecar = render.sidecar_path_for(target, render.render_script_source())
    assert target.exists() and sidecar.exists(), "sidecar 没落盘"
    assert sidecar.read_text(encoding="utf-8") == render.render_script_source()
    html = target.read_text(encoding="utf-8")
    assert 'data-sidecar="%s"' % sidecar.name in html
    plain = render.write(tmp_path / "plain.html", census=CENSUS, narrative=NARRATIVE,
                         semantic=SEMANTIC, themes=THEMES, angles=ANGLES)
    assert 'data-sidecar=""' in plain.read_text(encoding="utf-8")
    assert not list(tmp_path.glob("*.render.js"))[1:], "只该有一份 sidecar"


def test_sidecar_uses_the_same_template_snapshot_as_html(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = render.template_text()
    updated = original.replace(render.SRC_BEGIN, render.SRC_BEGIN + "/*next*/")
    snapshots = iter((original, updated, updated))
    monkeypatch.setattr(render, "template_text", lambda: next(snapshots))
    target = render.write(tmp_path / "wrapped.html", census=CENSUS, narrative=NARRATIVE, sidecar=True)
    script = render.render_script_source(original).encode("utf-8")
    name = f"wrapped.{hashlib.sha256(script).hexdigest()[:16]}.render.js"
    assert f'data-sidecar="{name}"' in target.read_text(encoding="utf-8")
    assert script in target.read_bytes()
    assert (tmp_path / name).read_bytes() == script


def test_sidecar_is_byte_equal_after_copy(tmp_path: Path) -> None:
    target = render.write(tmp_path / "wrapped.html", census=CENSUS, narrative=NARRATIVE, sidecar=True)
    sidecar = render.sidecar_path_for(target, render.render_script_source())
    sidecar.unlink()
    html = target.read_text(encoding="utf-8")
    assert "function paint() {" in _script(html)
    assert 'data-sidecar="%s"' % sidecar.name in html


# ───────────────────────── C. 无 sidecar 时 6 屏都有内容 ─────────────────────────
def test_six_screens_have_content_without_sidecar(tmp_path: Path) -> None:
    target = render.write(tmp_path / "wrapped.html", census=CENSUS, narrative=NARRATIVE,
                          semantic=SEMANTIC, themes=THEMES, angles=ANGLES)
    empty = tmp_path / "alone"
    empty.mkdir()
    shutil.copy(target, empty / "wrapped.html")
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.goto((empty / "wrapped.html").as_uri())
        page.wait_for_function(
            "() => document.querySelectorAll('#p3-grid i').length === 371 || document.body.classList.contains('empty')",
            timeout=30000)
        got = page.evaluate("""() => {
          const out = {render: document.documentElement.getAttribute('data-render'),
                       empty: document.body.classList.contains('empty'),
                       screens: document.querySelectorAll('#deck .slide').length, per: {}};
          for (let i = 1; i <= 6; i++) {
            const el = document.getElementById('p' + i);
            out.per['p' + i] = {text: (el.textContent || '').trim().length,
                                nodes: el.querySelectorAll('*').length + 1};
          }
          return out;
        }""")
    assert got["render"] == "inline", f"file:// 打开竟然走了外置脚本：{got['render']}"
    assert got["empty"] is False
    assert got["screens"] == 6
    for idx in range(1, 7):
        screen = got["per"]["p%d" % idx]
        assert screen["text"] > 0, f"p{idx} 没有文字（空白）"
        assert screen["nodes"] > 20, f"p{idx} 节点太少（{screen['nodes']}）：看起来没画出来"


def test_assets_are_embedded_without_external_urls() -> None:
    html = _html()
    assert html.count("data:image/webp;base64,") == 4
    assert '"extra3x1":""' in html
    assert "__PAM_ASSET" not in html
    assert "http://" not in html and "https://" not in html


def test_payload_still_inline_in_every_variant() -> None:
    for html in (_html(), _html(sidecar=True)):
        m = re.search(r'<script id="' + re.escape(render.DATA_ID) + r'" type="application/json">(.*?)</script>',
                      html, re.S)
        assert m is not None
        assert set(json.loads(m.group(1))) == {"census", "narrative", "semantics", "themes",
                                               "angles", "lang", "theme"}


def test_include_full_letter_false_never_ships_full_letter() -> None:
    html = _html(include_full_letter=False)
    assert "第二段私信正文" not in html
    m = re.search(r'<script id="' + re.escape(render.DATA_ID) + r'" type="application/json">(.*?)</script>',
                  html, re.S)
    payload = json.loads(m.group(1))
    assert "letter" not in payload["angles"]
    assert "letter" not in payload["narrative"]["p5"]
    assert payload["angles"]["letter_full_included"] is False
    assert payload["angles"]["letter_export_default_hidden"] is True
    assert payload["angles"]["letter_preview"] == "第一段私信正文。"


def test_receipt_hides_zero_priced_models() -> None:
    from pam.annual_report import billing

    with _chromium() as browser:
        page = browser.new_page()
        for usd in (2, 0):
            cost = {"usd": usd, "by_model": [{"name": "Atlas", "usd": usd}]}
            models = [{"id": "atlas", "name": "Atlas", "tokens": 900_000_000, "sessions": 10}]
            story = dict(NARRATIVE, billing=billing.present(CENSUS["tokens"], cost, "zh", 2026))
            page.set_content(render.render_html(dict(CENSUS, cost=cost, models=models), story,
                                                semantic=SEMANTIC, themes=THEMES, angles=ANGLES))
            text = page.locator("#bill-rows").inner_text()
            assert "Atlas" in text
            assert "—" not in text
            if usd > 0:
                assert "$2.00" in text
            else:
                assert "$0.00" not in text and "未计价" in text
        page.set_content(render.render_html({"year": 2026, "empty": True}, {}))
        assert page.locator("#empty-guide").is_visible()
        assert not page.locator("#deck").is_visible()
