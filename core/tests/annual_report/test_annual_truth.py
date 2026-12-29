"""热图、夜间时刻、人格和来信口径回归。
在 core 下运行 pytest tests/annual_report/test_annual_truth.py。
只用隔离样本和 Chromium，不连接服务。
"""
from datetime import datetime
from itertools import groupby
from zoneinfo import ZoneInfo

import pytest

from pam.annual_report import angles, census, narrative, persona_v3, render, semantics
from pam.annual_report.types import Session
from tests.annual_report.test_angles_letter import board

ZONE = ZoneInfo("Asia/Shanghai")
_OLD = __import__("json").loads((__import__("pathlib").Path(__file__).resolve().parents[2] / "src/pam/data/pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"][0]
_OLD_LOW = _OLD.lower()


def _session(when, *, human=True):
    stamp = datetime.fromisoformat("2026-" + when).replace(tzinfo=ZONE).timestamp()
    return Session("claude", "claude", when, "", stamp, stamp + 20, cwd=f"/work/{_OLD}",
                   turns=1, human=human, user_texts=[f"帮我检查 {_OLD_LOW} 的渲染,确认结果"], user_times=(stamp,))


def _report(tmp_path, sessions):
    return census._aggregate(sessions, year=2026, zone=ZONE, tz_name="Asia/Shanghai", language="zh",
                             generated_at="2026-12-28", files=len(sessions), bytes_=0,
                             elapsed_ms=0, empty_note="", home=tmp_path)


def test_streak_is_longest_lit_run_including_zero_token_child_days(tmp_path):
    data = _report(tmp_path, [_session("06-10T03:42"), _session("06-11T04:54", human=False),
                              _session("06-12T01:00"), _session("12-27T00:48")])
    activity = render._with_heatmap_levels(data)["activity"]
    levels = activity["heatmap_levels"]
    lit = [row["date"] for row, level in zip(activity["heatmap"], levels, strict=True) if level]
    longest = max(sum(1 for _ in run) for on, run in groupby(levels, bool) if on)
    assert activity["days_active"] == len(lit) == 4
    assert activity["human_activity"]["days"] == 3
    assert activity["streak_days"] == longest == 3
    assert (activity["streak_start"], activity["streak_end"]) == ("2026-06-10", "2026-06-12")
    assert "最长连着 3 天" in angles.build(data)["letter"]
    assert data["topic_evidence"]["workspaces"][0]["label"] == "Familiar"
    assert data["prompt_pool"] == ["帮我检查 Familiar 的渲染，确认结果"]


@pytest.mark.parametrize("reverse", [True, False])
def test_years_latest_clock_then_latest_date(tmp_path, reverse):
    rows = [_session("06-10T03:42:01"), _session("05-07T03:42:59"), _session("12-27T00:48"),
            _session("12-27T04:59", human=False), _session("12-27T05:01")]
    data = _report(tmp_path, rows[::-1] if reverse else rows)
    for night in (data["activity"]["latest_night"], semantics.build(data)["latest_night"]):
        assert (night["date"], night["local_time"]) == ("2026-06-10", "03:42")
    letter = angles.build(data)["letter"]
    assert "最晚" in letter and "03:42" in letter and "最近一次" not in letter


def test_report_copy_before_prompts_and_after_generation():
    data = board(pool=[f"帮我核对 {_OLD_LOW} 的账单,对照昨天的记录"], projects_top=[{"name": _OLD}])
    data["activity"]["latest_night"]["text"] = f"核对 {_OLD} 的页面,再试一遍"
    themes = {"themes": [{"title": f"{_OLD} 的迭代", "summary": "修正展示,检查结果"}]}
    seen = []
    copy = f"夜里调试,你把 {_OLD} 的界面和日志并排摆好。遇到问题,你常常把步骤拆开来做，确认每处修改都有用。"
    result = persona_v3.build_persona(data, themes=themes, call=lambda p: seen.append(p) or copy)
    assert result["engine"] == "llm"
    assert result["copy"] == copy.replace(_OLD, "Familiar").replace(",", "，")
    material = semantics._material(data)
    seen.extend([semantics.prompt(material), semantics._repair_prompt(material),
                 angles.prompt(data, "magazine", themes=themes),
                 angles._repair_prompt(data, "magazine", {}, None, angles._context_signals(None), themes=themes)])
    assert all(_OLD_LOW not in s.lower() and "Familiar" in s and "展示," not in s for s in seen)
    assert semantics.normalize_report_copy(f"{_OLD}, 改完了,再看 5,054 个。Hello, world. Re{_OLD_LOW} {_OLD_LOW}-cli") == (
        f"Familiar，改完了，再看 5,054 个。Hello, world. Re{_OLD_LOW} {_OLD_LOW}-cli")
    letter = angles.build(data, call=lambda p, **kw: {"letter": copy})
    assert letter["engine"] == "llm" and letter["letter"] == result["copy"]
    assert "," not in letter["letter_preview"]
    for doc in (result, letter, angles.build(data)):
        assert _OLD_LOW not in str(doc).lower()


def test_other_metrics_cannot_supply_the_letter_streak_or_clock():
    data = board()
    data["activity"].update(days_active=205, streak_days=82, night_sessions=37)
    data["agents"][0]["sessions"] = 48
    first = "我记得你把几份材料整理在一起，反复确认每个步骤，再决定下一步怎么走。"
    for tail in ("最长连着 37 天没断。", "最晚记录在 00:48。"):
        assert angles._letter_rejection_reason(first + tail, census=data) == "numbers"
    assert angles._letter_ok(first + "最长连着 82 天没断，最晚记录在 03:15。", census=data)


@pytest.mark.parametrize(("claim", "reason"), [
    ("子任务占了 26.0%，也就是大约四分之一的问题被拆开、分头去做。", "subagent_share"),
    ("你把 26.0% 的问题交给了子任务。", "subagent_share"),
    ("你提出的问题里，有四分之一被拆成了子任务。", "subagent_share"),
    ("最近一次是 03:15。", "night_clock"),
])
def test_letter_checks_meaning_not_just_allowed_digits(claim, reason):
    data = board()
    data["sessions"].update(total=19409, human=14355, spawned=5054)
    data["activity"]["subagent_ratio"] = 0.26
    first = "我记得你把几份材料整理在一起，反复确认每个步骤，再决定下一步怎么走。"
    good = first + "全部对话里有 26.0% 是拆出去的子任务。这一年夜里最晚的消息发在 03:15。"
    assert angles._letter_rejection_reason(first + claim, census=data) == reason
    assert persona_v3.build_persona(data, call=lambda p: claim)["engine"] == "deterministic"
    assert angles._letter_ok(good, census=data)
    offline = angles.build(data)["letter"]
    assert "后台子任务占全部对话的 26.0%" in offline
    assert not narrative.fact_claim_reason(offline, data)


def test_quote_pool_excludes_path_remnants_after_scrubbing():
    bad = ["阅读 " + part + "10件单衣物案件 ，做成连续帧数据集" for part in ("）/", ")/", ".../", "…/", "（资料）/")]
    good = "阅读（冬季）这组材料，做成连续帧数据集"
    data = board(pool=bad + [good])
    data["activity"]["latest_night"]["text"] = bad[0]
    themes = {"prompts": [{"text": bad[-1]}]}
    ctx = angles._context_signals(None)
    assert angles._letter_quotes(data, ctx) == [good]
    assert angles._verified_prompt_quotes(data, ctx, themes=themes) == [good, "发版"]
    assert "10件单衣物案件" not in angles.prompt(data, "magazine", themes=themes)
    prompts = []
    result = persona_v3.build_persona(data, call=lambda p: prompts.append(p) or bad[0])
    assert "10件单衣物案件" not in prompts[0] and result["engine"] == "deterministic"


def test_deck_rescales_when_revealed_and_letter_scrolls_below_close():
    from tests.annual_report.test_fast_paint_v5 import _chromium

    letter = f"你把 {_OLD} 的改动写在纸上,又把两份记录放在一起看了看。\n\n" * 24
    html = render.render_html(board(), {}, angles={"letter": letter})
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 393, "height": 851})
        page.set_content(html.replace("</head>", '<style id="hide">#stage{display:none}</style></head>'))
        page.evaluate("""() => {
          document.getElementById('deck').style.cssText = 'width:295px;height:524px';
          document.getElementById('hide').remove();
        }""")
        page.wait_for_function("""() => {
          const deck = document.getElementById('deck').getBoundingClientRect();
          const card = document.querySelector('.active .card').getBoundingClientRect();
          return card.width > 294 && card.width <= deck.width && Math.abs(card.x - deck.x) < 1;
        }""")
        assert page.evaluate("""() => {
          const deck = document.getElementById('deck').getBoundingClientRect();
          return ['#bill-receipt', '.barcode'].every(selector => {
            const box = document.querySelector(selector).getBoundingClientRect();
            return box.left > deck.left && box.right < deck.right;
          });
        }""")
        page.keyboard.press("6")
        opener = page.locator("#letter-open")
        close = page.locator("#letter-close")
        body = page.locator("#letter-body")
        opener.click()
        assert body.evaluate("el => el === document.activeElement && getComputedStyle(el).outlineStyle === 'none'")
        assert close.evaluate("el => getComputedStyle(el).outlineStyle === 'none'")
        page.keyboard.press("Tab")
        assert close.evaluate("""el => el === document.activeElement && el.matches(':focus-visible') &&
          getComputedStyle(el).outline === 'rgb(135, 80, 51) solid 2px'""")
        assert "Familiar 的改动写在纸上，又" in body.inner_text()
        assert body.evaluate("""body => {
          const end = body.scrollHeight - body.clientHeight;
          const button = document.querySelector('#letter-close');
          return end > 0 && [0, end / 2, end].every(y => {
            body.scrollTop = y;
            return Math.abs(body.scrollTop - y) < 1 &&
              button.getBoundingClientRect().bottom <= body.getBoundingClientRect().top;
          });
        }""")
        close.click()
        assert opener.evaluate("el => el === document.activeElement")
        page.keyboard.press("Enter")
        assert body.evaluate("el => el === document.activeElement && getComputedStyle(el).outlineStyle === 'none'")
        assert close.evaluate("el => getComputedStyle(el).outlineStyle === 'none'")
        assert body.evaluate("body => body.scrollTop") == 0
        page.keyboard.press("Shift+Tab")
        assert close.evaluate("el => el === document.activeElement && el.matches(':focus-visible')")
        page.keyboard.press("Escape")
        assert opener.evaluate("el => el === document.activeElement && el.matches(':focus-visible')")
        page.keyboard.press("Space")
        assert body.is_visible()
        page.emulate_media(media="print")
        assert not page.locator("#letter").is_visible()
        page.emulate_media(media="screen")
        page.mouse.click(4, 4)
        assert not body.is_visible()
        assert opener.evaluate("el => el === document.activeElement && !!el.closest('#p6.active')")
