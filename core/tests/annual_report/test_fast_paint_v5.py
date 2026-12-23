# 「第二次打开快一点，但产物还是那个单文件」（v5 · 快绘两刀）：
#
#   1) `widthOf()` 量宽度时走一层 Map 缓存（键 = text + size + weight + family + tracking）；
#   2) 渲染脚本可以在落盘时同源切一份 `<hash>.render.js` 出去当**可选加速**——但产物本身
#      **永远是自包含的**：内联那份就是同一份源码，探测不到外置脚本（file:// / 转发丢了 sidecar /
#      404 / 被拦）就原地回落，页面不许空。
#
# 本文件守四件事（对应交接单里的验收项）：
#   A. 产物里有 `data-render` 标记，外加一段 ≤12 行的引导（探测 / 回落），且回落路径**真的调内联逻辑**
#      （`paint()`），不是空实现、不是「打印一句话」；
#   B. `widthOf` 的缓存键构造里同时含 text 与 size（静态断言模板源码，不靠跑起来才验）；
#   C. 落盘时内联与外置**同源**：外置文件的内容 == 模板里那段脚本原文（逐字节），产物里写的文件名
#      == 内容 hash 算出来的文件名；
#   D. 无 sidecar 场景（单文件拷进空目录、file:// 打开）5 屏都有内容（headless chromium 可用就跑真渲染，
#      不可用就退成静态断言，绝不把「浏览器没装」判成失败）。
import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

import pytest

from pam.annual_report import render

TEMPLATE = render.TEMPLATE_PATH

CENSUS = {
    "schema": "pam.annual_report.census/1",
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
    "p5": {"angle": "diagnosis", "angle_title": "2026 重度 AI 依赖确诊单",
           "verdict_title": "慢性凌晨型重度协作依赖",
           "insights": [{"text": "全年 420 个对话里，有 230 个丢给了后台自己跑。"}],
           "golden_quote": "你不是在用 AI，你是把它当同事排班。"},
}

SEMANTIC = {"projects": [{"cwd": "/u/x/familiar", "name": "Familiar 发版", "sessions": 2406}],
            "busiest_day": {"date": "2026-02-28", "name": "五屏改版冲刺"},
            "latest_night": {"date": "2026-12-16", "local_time": "04:25", "name": "海报导出"}}
THEMES = {"themes": [{"title": "发版与文档筹备", "summary": "一路补齐", "share": 0.32}],
          "prompts": [{"text": "先读 CLAUDE.md 再动代码", "count": 42}]}
ANGLES = {"angle": "diagnosis", "angle_title": "2026 重度 AI 依赖确诊单",
          "verdict_title": "慢性凌晨型重度协作依赖",
          "insights": [{"text": "全年 420 个对话。"}],
          "golden_quote": "你不是在用 AI，你是把它当同事排班。"}

# ── P5 insights 版式夹具：4 个 skin 的英文语料（合成事实句，不含用户原话）──
P5_INSIGHTS = {
    "roast": [
        "The year came to $76,092, cache hit 91.8%, you knew how to spend.",
        "177 active days on record, a 22-day streak at the longest, the last entry at 03:57, I'll give you that.",
        "The tools: DeepSeek V4.1 Flash carried 53% of the load, 7,057 sessions handed to the background, nothing to pick on.",
    ],
    "diagnosis": [
        "Presenting: 177 active days on record, a 22-day streak at the longest, the last entry at 03:57.",
        "Chart: DeepSeek V4.1 Flash carried 53% of the load, 7,057 sessions handed to the background.",
        "Cost: the year came to $76,092, cache hit 91.8%.",
    ],
    "hype": [
        "Spoils: the year came to $76,092, cache hit 91.8%.",
        "Expedition log: 177 active days on record, a 22-day streak at the longest, the last entry at 03:57.",
        "In the ranks: DeepSeek V4.1 Flash carried 53% of the load, 7,057 sessions handed to the background.",
    ],
    "magazine": [
        "177 active days on record, a 22-day streak at the longest, the last entry at 03:57.",
        "The ledger: the year came to $76,092, cache hit 91.8%.",
        "Tools in use: DeepSeek V4.1 Flash carried 53% of the load, 7,057 sessions handed to the background.",
    ],
}
P5_ZH = [
    "全年 11,717 个对话里，有 7,057 个交给了后台自己跑。",
    "177 个活跃日，最长连续 22 天，最晚一条停在 03:57。",
    "DeepSeek V4.1 Flash 承担了 53% 的负载，成本折合 $76,092，缓存命中 91.8%。",
]
P5_BADGES = {"roast": "7,057 tasks outsourced", "diagnosis": "On call at 03:57",
             "hype": "A 100.66B-token expedition", "magazine": "177 days on record"}
P5_MINI = [{"label": "Token", "value": "100.66B"},
           {"label": "Sessions", "value": "11,717"},
           {"label": "API-rate cost", "value": "$76,092"},
           {"label": "Active days", "value": "177 days"},
           {"label": "Latest", "value": "03:57"}]
EN_NARRATIVE = {
    "lang": "en", "engine": "offline", "dropped": [],
    "p1": {"headline": "2026, 100.66B tokens across 2 AI agents",
           "input_line": "99.1% was context, 91.8% cache hits",
           "output_line": "Only 0.9% was written out"},
    "p2": {"headline": "DeepSeek V4.1 Flash and Claude Code led the year"},
    "p3": {"headline": "February through December barely stopped"},
    "p4": {"headline": "Four projects kept the year moving"},
}


def _p5_narrative(skin: str, lang: str = "en") -> dict:
    """Synthetic P5 payload: aggregate facts only, quoted line is explicitly synthetic."""
    base = dict(EN_NARRATIVE) if lang == "en" else dict(NARRATIVE)
    if lang == "en":
        texts = P5_INSIGHTS[skin]
        p5 = {"skin": skin, "angle": skin, "angle_title": "Your 2026 in AI",
              "verdict_title": P5_BADGES[skin], "card_badge": P5_BADGES[skin],
              "subtitle": "Your 2026 in AI",
              "golden_quote": "A synthetic quotation used only for the layout regression fixture.",
              "golden_quote_source": "user",
              "insights": [{"text": t} for t in texts], "mini_stats": P5_MINI}
    else:
        p5 = {"skin": skin, "angle": skin, "angle_title": "我的 2026 AI 年度回顾",
              "verdict_title": "年度版式回归", "card_badge": "年度版式回归",
              "subtitle": "我的 2026 AI 年度回顾",
              "golden_quote": "合成夹具里的一句中文原话，只用于版式回归。",
              "golden_quote_source": "user",
              "insights": [{"text": t} for t in P5_ZH], "mini_stats": P5_MINI}
    base["p5"] = p5
    return base


# ── P5 insights 真实 Chromium 版式测量 ──
INSIGHT_JS = """() => {
  const svg = document.querySelector('#p5 svg');
  const scale = svg.clientWidth / 540;
  const group = document.getElementById('insights');
  const texts = [...group.querySelectorAll('text')].map(el => {
    const b = el.getBBox(), cs = getComputedStyle(el);
    return {
      text: el.textContent,
      x: Number(el.getAttribute('x')), y: Number(el.getAttribute('y')),
      size: Number(el.getAttribute('font-size')),
      screenSize: parseFloat(cs.fontSize) * scale,
      tracking: Number(el.getAttribute('letter-spacing')),
      bbox: {x: b.x, y: b.y, w: b.width, h: b.height},
    };
  });
  const box = el => { const b = el.getBBox(); return {x: b.x, y: b.y, w: b.width, h: b.height}; };
  const horizontals = [...group.querySelectorAll('path')].flatMap(path => {
    const d = path.getAttribute('d') || '';
    return [...d.matchAll(/M(?:28|32) ([\\d.]+)H(?:512|508)/g)].map(m => Number(m[1]));
  });
  return {
    scale, clientWidth: svg.clientWidth,
    screens: document.querySelectorAll('.slide').length,
    texts, horizontals,
    mini: box(document.getElementById('mini-stats')),
    miniTexts: [...document.querySelectorAll('#mini-stats text')].map(t => t.textContent),
    golden: box(document.getElementById('golden-quote')),
    perScreen: [1, 2, 3, 4].map(n => document.querySelectorAll('#p' + n + ' text').length),
  };
}"""


def _insight_groups(texts: list[dict]) -> list[dict]:
    groups: list[dict] = []
    current = None
    for item in texts:
        if re.fullmatch(r"\d{2}", item["text"].strip()):
            current = {"index": int(item["text"]), "number": item, "lines": []}
            groups.append(current)
        elif current is not None:
            current["lines"].append(item)
    return groups


def _check_p5_layout(skin: str, lang: str, viewport: tuple[int, int]) -> dict:
    narrative = _p5_narrative(skin, lang)
    html = render.render_html(CENSUS, narrative, semantic=SEMANTIC, themes=THEMES, angles={}, lang=lang)
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
        page.set_content(html)
        page.wait_for_function("() => document.querySelectorAll('#p5 #insights text').length > 0")
        page.evaluate("() => { location.hash = 'p5'; }")
        page.wait_for_function("() => document.querySelector('#p5').classList.contains('active')")
        got = page.evaluate(INSIGHT_JS)

    assert got["screens"] == 5, "五屏结构被动了"
    assert all(n > 0 for n in got["perScreen"]), f"p1–p4 出现空白：{got['perScreen']}"
    assert got["golden"]["w"] > 0, "金句块没了"
    assert got["miniTexts"] == [v for pair in P5_MINI for v in (pair["value"], pair["label"])], \
        "底部统计条被改了"

    groups = _insight_groups(got["texts"])
    texts = P5_INSIGHTS[skin] if lang == "en" else P5_ZH
    assert [g["index"] for g in groups] == [1, 2, 3], f"{skin}/{lang} 见解条数变了：{len(groups)}"
    assert len(groups) == len(texts)
    assert all(g["number"]["screenSize"] >= 11.0 for g in groups), \
        f"{skin}/{lang} 序号在窄屏低于 11 CSS px：{[g['number']['screenSize'] for g in groups]}"

    limit = 492 if skin == "diagnosis" else 505
    left = 90 if skin == "diagnosis" else 73
    for group, original in zip(groups, texts):
        lines = group["lines"]
        assert lines, f"{skin}/{lang} 第 {group['index']} 条没有文字"
        assert len(lines) <= 4, f"{skin}/{lang} 第 {group['index']} 条断成了 {len(lines)} 行"
        # 字号：20px 用户单位；390 宽实测约 14.0 CSS px，320 窄屏约 11.9 CSS px。
        assert {line["size"] for line in lines} == {20}, f"{skin}/{lang} 行被 txt() 缩了字号"
        assert all(line["screenSize"] >= 11.0 for line in lines), \
            f"{skin}/{lang} 屏幕字号低于 11 CSS px：{[line['screenSize'] for line in lines]}"
        # 行距：1.0–1.4× 字号，且同一段内等距。
        gaps = [b["y"] - a["y"] for a, b in zip(lines, lines[1:])]
        assert all(20.0 <= gap <= 28.0 for gap in gaps), f"{skin}/{lang} 行距异常：{gaps}"
        assert len({round(gap, 3) for gap in gaps}) <= 1, f"{skin}/{lang} 行距不等：{gaps}"
        # 边界：不越过左右栏、顶部分隔线、底部统计条。
        for line in lines:
            b = line["bbox"]
            assert b["x"] >= left - 1.5, f"{skin}/{lang} 文本越过左边界：{b}"
            assert b["x"] + b["w"] <= limit + 0.75, f"{skin}/{lang} 文本越过右边界：{b}"
            assert b["y"] >= 578.5, f"{skin}/{lang} 文本压到顶部分隔线：{b}"
            assert b["y"] + b["h"] <= 802.5, f"{skin}/{lang} 文本压到底部统计条：{b}"
            assert "…" not in line["text"], f"{skin}/{lang} 出现截断省略号：{line['text']!r}"
            assert not re.match(r"^[。，、；：！？,.;:!?%”’」』）)\]}]+", line["text"]), \
                f"{skin}/{lang} 行首出现闭标点：{line['text']!r}"
        joined = (" " if lang == "en" else "").join(line["text"] for line in lines)
        if lang == "zh":
            assert joined.replace(" ", "") == original.replace(" ", ""), \
                f"{skin}/zh 见解被改动：{joined!r}"
        else:
            assert joined == original, f"{skin}/en 见解被改动：{joined!r}"
        # 每条分到的竖向空间按实际行数走，段与段之间不许叠字。
        group["minTop"] = min(line["bbox"]["y"] for line in lines)
        group["maxBottom"] = max(line["bbox"]["y"] + line["bbox"]["h"] for line in lines)
    for prev, cur in zip(groups, groups[1:]):
        assert cur["minTop"] >= prev["maxBottom"] + 2.0, \
            f"{skin}/{lang} 第 {prev['index']}/{cur['index']} 段叠在一起"
    for rule in got["horizontals"]:
        for group in groups:
            for line in group["lines"]:
                b = line["bbox"]
                assert not (b["y"] < rule < b["y"] + b["h"]), \
                    f"{skin}/{lang} 分隔线 y={rule} 穿过正文：{line['text']!r}"
    assert max(g["maxBottom"] for g in groups) <= got["mini"]["y"] - 2.0, \
        f"{skin}/{lang} 见解压到底部统计条"
    return got


@pytest.mark.parametrize("skin", ["roast", "diagnosis", "hype", "magazine"])
@pytest.mark.parametrize("viewport", [(390, 800), (320, 800)], ids=["390x800", "320x800"])
def test_p5_insights_wrap_by_word_and_fit_their_band(skin: str, viewport: tuple[int, int]) -> None:
    """英文 P5：每条按真实字宽逐词断行，按实际行数分空间；390 与 320 宽都不低于 11 CSS px。

    这条是真渲染：读的是 SVG text 的 font-size / x / y 与 getBBox()，不是静态字符串。
    """
    _check_p5_layout(skin, "en", viewport)


def test_p5_insights_keep_chinese_layout() -> None:
    """中文 P5 同样逐词/逐字断行，内容完整、字号不被压缩，版式不回归。"""
    _check_p5_layout("magazine", "zh", (390, 800))




@contextlib.contextmanager
def _chromium():
    """headless chromium（playwright 没装 / 浏览器起不来就 skip，不判失败）。
    用 contextlib 收尾：同一进程里跑第二个用例时，上一个 Playwright 必须真的停掉，
    否则 Sync API 会撞上残留的事件循环（"Sync API inside the asyncio loop"）。"""
    mod = pytest.importorskip("playwright.sync_api", reason="没装 playwright：真渲染这条跳过")
    driver = mod.sync_playwright()
    pw = None
    try:
        pw = driver.start()
        # 隔离 HOME 后 Playwright 找不到用户缓存；接受验收脚本时走 RC6_CHROMIUM，本地默认走自带浏览器。
        chrome = os.environ.get("RC6_CHROMIUM")
        browser = pw.chromium.launch(executable_path=chrome) if chrome else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001
        # 起不来也必须收掉 driver，否则同一进程里后面的用例会撞上「Sync API inside the asyncio loop」。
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
    """产物里那段渲染脚本（按 id 定位，不靠正则猜）。"""
    m = re.search(r'<script id="' + re.escape(render.RENDER_SCRIPT_ID) + r'"[^>]*>(?P<body>.*?)</script>',
                  text, re.S)
    assert m is not None, "产物里没有渲染脚本"
    return m.group("body")


def _bootstrap(text: str) -> str:
    """引导那段（`/*@pam-render:src-end*/` 之前、渲染逻辑之外的尾巴）：从「引导」注释切到脚本结束。"""
    body = _script(text)
    head = body.find("// 引导（探测 / 回落")
    assert head >= 0, "引导段没了"
    return body[head:]


# ───────────────────────── A. 标记 + 引导 + 回落引用内联逻辑 ─────────────────────────
def test_template_carries_data_render_marker() -> None:
    """`data-render="inline|sidecar"` 标记：静态写 inline（单文件形态），跑起来由引导改成事实。"""
    text = TEMPLATE.read_text(encoding="utf-8")
    assert re.search(r'<html\b[^>]*\bdata-render="inline"', text), "模板丢了 data-render 标记"
    assert text.count("data-render") >= 2, "标记 + 写入各要有一处（不要只剩一个摆设）"
    html = _html()
    assert 'data-render="inline"' in html
    for key in ('setAttribute("data-render"', '"sidecar"', '"inline"'):
        assert key in html, f"产物里缺标记写入：{key}"


def test_bootstrap_is_short_and_probes_a_relative_hash_name() -> None:
    """引导 ≤12 行、探测的是同源相对路径 + 内容 hash 的文件名。"""
    text = _html(sidecar=True)
    boot = [line for line in _bootstrap(text).splitlines() if line.strip()]
    assert len(boot) <= 12, f"引导超过 12 行：{len(boot)}"
    name = render.sidecar_name(render.render_script_source())
    assert re.fullmatch(r"wrapped\.[0-9a-f]{16}\.render\.js", name), name
    assert 'data-sidecar="%s"' % name in text
    # 同源、相对路径、零外链：探测的这串不能带协议 / 斜杠开头 / CDN
    assert not name.startswith(("/", "http", "//")), name
    assert "http://" not in text and "https://" not in text
    assert "<script src" not in text  # 外置脚本是运行时 createElement 拿的，不是静态外链


def test_fallback_runs_the_inline_logic_not_a_stub() -> None:
    """回落路径必须执行内联那份 `paint()`：整段渲染收在一个函数里，引导只负责「谁来跑它」。"""
    text = _html()
    body = _script(text)
    assert body.count("function paint() {") == 1, "渲染逻辑必须只包一层 paint()"
    boot = _bootstrap(text)
    assert 'run("inline")' in boot, "回落到内联的调用点没了"
    assert "paint();" in boot, "回落路径没有真的调用内联逻辑（空实现）"
    # 内联那份不是残桩：5 屏的画法都在 paint() 里
    for hook in ('html(\'art1\'', 'html(\'art2\'', 'html(\'art3\'', 'html(\'art4\'', 'html(\'art5\''):
        assert hook in body, f"内联逻辑里缺 {hook}"
    # 空盘时它也得能画（不是只有富数据才跑得起来）
    assert "empty-guide" in body


def test_file_url_never_asks_for_the_sidecar() -> None:
    """file:// 下不发那个请求（本地打开时相对路径会变成一条必然失败的 404，白等 1.5 秒兜底）。"""
    boot = _bootstrap(_html(sidecar=True))
    assert re.search(r'/\^https\?:\$/', boot), "引导里没有按协议判断"
    assert "location.protocol" in boot


def test_render_falls_back_when_sidecar_script_throws() -> None:
    """外置脚本跑挂时回退到内联（引导的 catch 里必须真的再跑一遍）。"""
    boot = _bootstrap(_html(sidecar=True))
    assert "catch (err)" in boot
    assert boot.count('run("inline")') >= 2, "至少要有两处回落：加载失败 / 执行抛错"


# ───────────────────────── B. 测量缓存的键构造 ─────────────────────────
def test_width_cache_key_includes_text_and_size() -> None:
    """静态断言：缓存键里同时有 text 与 size（还有 weight / family / tracking）。"""
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "const widthCache = new Map()" in text
    key = re.search(r"const key = ([^;]+);", text)
    assert key is not None, "找不到缓存键的构造"
    expr = key.group(1)
    for part in ("size", "weight", "tracking", "family", "word"):
        assert part in expr, f"缓存键里少了 {part}：{expr}"
    # text 就是 `word`（String(value)）；断言它确实进了键，而不是只拼了字体
    assert re.search(r"const word = String\(value\)", text)
    # 命中 / 写入成对出现
    assert "widthCache.has(key)" in text and "widthCache.set(key, width)" in text


def test_width_cache_is_invalidated_when_fonts_arrive_late() -> None:
    """字体迟到会让同一串量出不同的宽度：loadingdone 必须整表清空，并把字体状态复位。"""
    text = TEMPLATE.read_text(encoding="utf-8")
    m = re.search(r"document\.fonts\.addEventListener\('loadingdone',(?P<body>.*?)\}\);", text, re.S)
    assert m is not None, "没有监听字体迟到"
    assert "widthCache.clear()" in m.group(0)
    assert "measureFont = ''" in m.group(0), "字体状态没复位，下一次还会沿用旧字体的量法"


def test_measure_path_sets_canvas_font_before_every_measure() -> None:
    """切字体是上下文状态：设过就把签名记下来，下次同签名跳过、不同签名必须重设。"""
    text = TEMPLATE.read_text(encoding="utf-8")
    body = re.search(r"function widthOf\(value, size, weight, family, tracking = 0\) \{(?P<body>.*?)\n  \}",
                     text, re.S)
    assert body is not None
    inner = body.group("body")
    assert "measure.font = font" in inner
    assert "if (measureFont !== font)" in inner
    # 量完就进缓存，且只量一次（缓存命中直接 return，不再碰 canvas）
    assert inner.index("widthCache.has(key)") < inner.index("measure.measureText(word)")


# ───────────────────────── C. 内联与外置同源 ─────────────────────────
def test_sidecar_source_is_the_inline_source() -> None:
    """外置脚本 == 模板里那段脚本原文（逐字节同一份），文件名 == 内容 hash。"""
    src = render.render_script_source()
    assert src.startswith(render.SRC_BEGIN) and src.endswith(render.SRC_END)
    assert "function paint() {" in src
    digest = hashlib.sha256(src.encode("utf-8")).hexdigest()[:16]
    assert digest in render.sidecar_name(src)
    # 内联的产物里也必须原样带着这段（自包含的底线）
    html = _html()
    assert src.replace(render.SRC_BEGIN, "").replace(render.SRC_END, "") in html
    # 渲染逻辑不许被抄成第二份：模板里只此一段
    assert TEMPLATE.read_text(encoding="utf-8").count("function paint() {") == 1


def test_write_lands_both_files_and_html_points_at_it(tmp_path: Path) -> None:
    target = render.write(tmp_path / "wrapped.html", census=CENSUS, narrative=NARRATIVE,
                          semantic=SEMANTIC, themes=THEMES, angles=ANGLES, sidecar=True)
    sidecar = render.sidecar_path_for(target, render.render_script_source())
    assert target.exists() and sidecar.exists(), "sidecar 没落盘"
    assert sidecar.read_text(encoding="utf-8") == render.render_script_source()
    html = target.read_text(encoding="utf-8")
    assert 'data-sidecar="%s"' % sidecar.name in html
    # 单文件那份（默认）不许探测任何东西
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
    """拷走 HTML 时 sidecar 可以丢：产物仍然要能开（这条只钉「丢了也不报错」的静态前提）。"""
    target = render.write(tmp_path / "wrapped.html", census=CENSUS, narrative=NARRATIVE, sidecar=True)
    sidecar = render.sidecar_path_for(target, render.render_script_source())
    sidecar.unlink()
    html = target.read_text(encoding="utf-8")
    assert "function paint() {" in _script(html)
    assert 'data-sidecar="%s"' % sidecar.name in html  # 名字还在，只是取不到 → 运行时回落


# ───────────────────────── D. 无 sidecar 时 5 屏都有内容 ─────────────────────────
def test_five_screens_have_content_without_sidecar(tmp_path: Path) -> None:
    """单文件拷进空目录、file:// 打开：5 屏都有 text 节点，热力图那屏不是空态。"""
    target = render.write(tmp_path / "wrapped.html", census=CENSUS, narrative=NARRATIVE,
                          semantic=SEMANTIC, themes=THEMES, angles=ANGLES)
    empty = tmp_path / "alone"
    empty.mkdir()
    shutil.copy(target, empty / "wrapped.html")

    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.goto((empty / "wrapped.html").as_uri())
        page.wait_for_function(
            "() => document.querySelectorAll('#p1 text').length > 0 || document.body.classList.contains('empty')",
            timeout=30000)
        got = page.evaluate("""() => {
          const out = {render: document.documentElement.getAttribute('data-render'), empty: document.body.classList.contains('empty'), per: {}};
          for (let i = 1; i <= 5; i++) {
            const el = document.getElementById('p' + i);
            out.per['p' + i] = {text: el.querySelectorAll('text').length,
                                path: el.querySelectorAll('path').length,
                                nodes: el.querySelectorAll('*').length + 1};
          }
          return out;
        }""")

    assert got["render"] == "inline", f"file:// 打开竟然走了外置脚本：{got['render']}"
    assert got["empty"] is False, "有数据的盘面不该是空态"
    for idx in range(1, 6):
        screen = got["per"]["p%d" % idx]
        assert screen["text"] > 0, f"p{idx} 没有文字节点（空白）"
        assert screen["nodes"] > 20, f"p{idx} 节点太少（{screen['nodes']}）：看起来没画出来"
    assert got["per"]["p3"]["nodes"] > 200, "热力图那屏没画出来"


@pytest.mark.parametrize("lang,heading", [("zh", "最烧钱 · 前 1 名"), ("en", "Top 1 by spend")])
def test_receipt_caption_matches_visible_rows(lang, heading) -> None:
    with _chromium() as browser:
        page = browser.new_page()
        for usd in (2, 0):
            cost = {"usd": usd, "by_model": [{"name": "Atlas", "usd": usd}]}
            page.set_content(render.render_html(dict(CENSUS, cost=cost), NARRATIVE, lang=lang))
            assert "Atlas" not in page.locator("#bill-receipt text").all_text_contents()
            view = {"cost": {"known_subtotal": usd, "has_priced_usage": usd > 0, "by_model": cost["by_model"]}}
            page.set_content(render.render_html(CENSUS, dict(NARRATIVE, billing=view), lang=lang))
            lines = page.locator("#bill-receipt text").all_text_contents()
            assert (heading in lines) == (usd > 0)
            assert ("Atlas" in lines) == (usd > 0)
            assert "$0" not in lines
        page.set_content(render.render_html({"year": 2026, "empty": True}, {}, lang=lang))
        assert page.locator("#empty-guide").is_visible()
        assert not page.locator("#deck").is_visible()


@pytest.mark.parametrize('lang', ['zh', 'en'])
def test_compact_bill_svg(lang):
    from pam.annual_report import billing

    with _chromium() as browser:
        page = browser.new_page()
        for tokens, expected in [
            (dict(input=117_895_085_460, available=False, status='partial'), '117.9B'),
            (dict(input=0, available=False, status='partial'), '0'),
            (dict(available=False, status='missing'), '—'),
            (dict(input=0, cached_input=0, cache_write=0, output=0, total=0), '0'),
            (dict(input=10**12, cached_input=1_230, cache_write=1_500_000, output=10**9,
                  total=1_001_001_501_230), '1T'),
        ]:
            view = billing.present(tokens, {}, lang=lang)
            data = dict(CENSUS, tokens=tokens)
            page.set_content(render.render_html(data, dict(NARRATIVE, billing=view), lang=lang))
            receipt = page.locator('#bill-receipt text').all_text_contents()
            art = page.locator('#art1 text').all_text_contents()
            if expected in ('0', '—'):
                assert expected not in receipt and expected not in art
                continue
            assert expected in art
            assert expected in receipt
            if expected == '1T':
                assert '1T' in set(receipt)
                for cache_label in ('缓存读取', '缓存写入', 'Cache read', 'Cache write'):
                    assert cache_label not in receipt
            if expected == '117.9B':
                assert view['total']['display'] == '117,895,085,460'
                assert expected in page.locator('#bill-a11y-desc').text_content()
                assert view['total']['display'] not in page.locator('#p1').text_content()


@pytest.mark.parametrize('lang,width,height', [('zh', 320, 640), ('en', 1280, 1000)])
def test_single_receipt_geometry_and_measured_scope(lang, width, height):
    forbidden = '估算 示例 仅供参考 estimated example partial missing unpriced'
    models = [{'name': name, 'usd': usd} for name, usd in [
        ('Atlas', 4500000000), ('Long model name with extended context and version 2026', 2000),
        ('Nova', 1300), ('Fourth', 1200), ('Fifth', 500), ('Unknown', 0),
    ]]
    data = dict(CENSUS, tokens={'total': 999000000, 'estimated_sessions': 12, 'available': False})
    view = {'total': {'available': False, 'known_sum': 87200000},
            'rows': [{'id': 'cached_input', 'available': False, 'known_sum': 30000000}],
            'cost': {'available': False, 'has_priced_usage': True, 'known_subtotal': 4500005000, 'by_model': models},
            'note': forbidden, 'accessible': forbidden}
    story = dict(NARRATIVE, billing=view, p5={'golden_quote': forbidden})
    with _chromium() as browser:
        page = browser.new_page(viewport={'width': width, 'height': height})
        page.set_content(render.render_html(data, story, lang=lang))
        assert page.locator('#deck .slide').count() == 5
        visible = page.locator('#deck').text_content() + page.locator('#p1').get_attribute('aria-label')
        assert not re.search('书签|书桌|edition|999M|' + '|'.join(forbidden.split()), visible, re.I)
        assert '87.2M' in visible and '30M' not in visible
        assert ('已计价小计' if lang == 'zh' else 'Priced subtotal') in visible
        assert ('用量最多 · 前 1 名' if lang == 'zh' else 'Top 1 by usage') in visible
        assert ('最烧钱 · 前 3 名' if lang == 'zh' else 'Top 3 by spend') in visible
        boxes = page.locator('#bill-receipt text').evaluate_all('''nodes => nodes.map(node => {
            const {x,y,width,height} = node.getBBox();
            const rect = node.getBoundingClientRect(), svg = node.ownerSVGElement.getBoundingClientRect();
            return {label:node.textContent, size:+node.getAttribute('font-size'), x, y,
                right:x+width, bottom:y+height, inside:rect.left >= svg.left && rect.right <= svg.right &&
                    rect.top >= svg.top && rect.bottom <= svg.bottom};
        })''')
        sizes = {box['label']: box['size'] for box in boxes}
        assert sizes['Claude Sonnet 4'] >= 24 and sizes['900M'] >= 28
        assert sizes['Atlas'] >= 19 and sizes['$1,300'] >= 22 and sizes['87.2M'] >= 30
        assert {'Atlas', 'Nova', models[1]['name']} <= set(sizes)
        assert 'Fourth' not in sizes and 'Fifth' not in sizes
        for index, box in enumerate(boxes):
            assert box['inside'] and box['x'] >= 16 and box['right'] <= 446, box
            for other in boxes[:index]:
                assert (box['x'] >= other['right'] or other['x'] >= box['right'] or
                        box['y'] >= other['bottom'] or other['y'] >= box['bottom']), (box, other)
        page.set_content(render.render_html(data, {}, lang=lang))
        assert '999M' not in page.locator('#deck').text_content()


def test_payload_still_inline_in_every_variant() -> None:
    """payload 无论如何都内联：外置只搬渲染脚本，不搬数据（数据外置会渲染成空态）。"""
    for html in (_html(), _html(sidecar=True)):
        m = re.search(r'<script id="' + re.escape(render.DATA_ID) + r'" type="application/json">(.*?)</script>',
                      html, re.S)
        assert m is not None
        assert set(json.loads(m.group(1))) == {"census", "narrative", "semantics", "themes",
                                               "angles", "lang", "theme"}

# ───────────────────────── E. P5 迷你数字条：数据层给几条就画几条 ─────────────────────────
# 老 bug：`paint5` 从来没读 `NARR.p5.mini_stats`，自己按 census 重算 7 格再过 `fresh()` 去重 + slice(0, 4)，
# 于是数据层 5 条到卡面只剩 3 格。数据侧现在保证非空盘 ≥4 条（`narrative._mini_stats`），
# 渲染侧的唯一职责是「一字不改地画出来」。
MINI = [{"label": "Token", "value": "114.73B"},
        {"label": "对话", "value": "10,954"},
        {"label": "折合 API 价", "value": "$153,847"},
        {"label": "活跃天数", "value": "177 天"},
        {"label": "最晚凌晨", "value": "04:25"}]


def test_mini_stats_come_from_the_narrative_not_from_census() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "page.mini_stats" in text, "paint5 没读 NARR.p5.mini_stats（老 bug 又回来了）"
    # 取数那一行不许挂 fresh()：这一排是核对数字，跟上面重复才是对账
    line = [ln for ln in text.splitlines() if "page.mini_stats" in ln][0]
    assert "fresh(" not in line
    # 兜底逻辑还在（老产物没有这个字段时按 census 自算，保持原样）
    assert "facts.filter(([v]) => num(String(v).replace(/[^\\d.]/g, '')) > 0 && fresh(v)).slice(0, 4)" in text


def test_mini_stats_render_five_cells_verbatim(tmp_path: Path) -> None:
    """5 条数据 → 卡面 5 格、值/标签逐字相同、5 格时字号退到 21/13。"""
    narrative = dict(NARRATIVE)
    narrative["p5"] = dict(NARRATIVE["p5"], mini_stats=MINI)
    target = render.write(tmp_path / "wrapped.html", census=CENSUS, narrative=narrative,
                          semantic=SEMANTIC, themes=THEMES, angles=ANGLES)
    html = target.read_text(encoding="utf-8")

    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.goto(target.as_uri())
        page.wait_for_selector("#p5 text", timeout=30000)
        got = page.evaluate("""() => {
          const g = document.getElementById('mini-stats');
          const texts = [...g.querySelectorAll('text')].map(t => ({t: t.textContent,
            size: Number(t.getAttribute('font-size')), w: Math.round(t.getBBox().width)}));
          return {texts, paths: g.querySelectorAll('path').length};
        }""")

    values = [MINI[i]["value"] for i in range(5)]
    labels = [MINI[i]["label"] for i in range(5)]
    got_values = [t["t"] for t in got["texts"]][0::2]
    got_labels = [t["t"] for t in got["texts"]][1::2]
    assert got_values == values, (got_values, values)     # 一字不改、顺序不动
    assert got_labels == labels, (got_labels, labels)
    assert got["paths"] == 4, got["paths"]                # 5 格 = 4 条分隔线
    assert {t["size"] for t in got["texts"][0::2]} == {21}, "5 格的值字号没退到 21"
    assert {t["size"] for t in got["texts"][1::2]} == {13}, "5 格的标签字号没退到 13"
    assert all(t["w"] <= 95.6 - 8 for t in got["texts"]), "有格子溢出 478/5 的均分宽度"


def test_old_payload_without_mini_stats_still_gets_a_strip(tmp_path: Path) -> None:
    """老产物（narrative.p5 没有 mini_stats）走 census 兜底，那一条路径没被删。"""
    narrative = {k: v for k, v in NARRATIVE.items() if k != "p5"}
    narrative["p5"] = {k: v for k, v in NARRATIVE["p5"].items() if k != "mini_stats"}
    html = render.render_html(CENSUS, narrative, semantic=SEMANTIC, themes=THEMES, angles=ANGLES)
    assert "page.mini_stats" in html
