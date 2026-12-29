"""英文年报原话、专名和产品文案的回归。
在 core 下运行 pytest tests/annual_report/test_r10d_en_quote_gate.py。
复用年报统计样本和 Chromium，不请求模型或外部服务。
"""
import json
import re
from datetime import timezone

import pytest

from pam.annual_report import (
    angles, archetypes, census, hardware_v3, llm, localization, narrative, persona_v3,
    render, rpc, semantics, themes,
)
from tests.annual_report.test_angles_english import census as board
from tests.annual_report.test_localization_contract import _visible_snapshot
from tests.annual_report.test_v3_persona_hardware import _session, _ts

MESSAGES = (
    "回复时，先确保全量翻译，然后再改排版。",
    "你还是优先在你之前的V8版本上进行修改，保留格式。",
    "昨天我说你做的太差了，今天再试试。",
    "现在好多了，继续优化！",
)
V8 = "你还是优先在你之前的V8版本上进行修改"
CJK = re.compile(r"[\u3400-\u9fff]")


def _letter(excerpt):
    return f"You said {excerpt} before we moved on. I remember the way you set priorities and made every change count."


@pytest.mark.parametrize("excerpt", [
    f'"{MESSAGES[0]}"', '"先确保全量翻译，然后再改排版"', "「你做的太差了」", "『好多了，继续优化』",
    f"“{V8}…”", f"‘{V8}...’", f"'{V8}…'", "'你做的太差了'",
])
def test_letter_preview_insights_and_each_narrative_page_keep_verified_words(excerpt):
    data = board(pool=MESSAGES)
    letter = _letter(excerpt)
    preview = f"You said {excerpt}\nbefore we moved on."
    calls = []

    def reply(prompt, **kwargs):
        calls.append(prompt)
        return {"letter": letter, "letter_preview": preview}

    accepted = angles.build(data, "magazine", call=reply)
    assert len(calls) == 1 and accepted["engine"] == "llm"
    assert llm.stage_diagnostic(accepted)["accepted_slots"] == 1
    assert (accepted["letter"], accepted["letter_preview"]) == (letter, preview)
    short = f"You said {excerpt} during our review."
    insight = {"text": f"Across 280 active days, you said {excerpt}.", "evidence": ["activity.days_active"]}
    badge = f"You said {excerpt}"
    card = angles.build(data, "magazine", call=lambda *_a, **_k: {"card_badge": badge, "insights": [insight]})
    assert card["card_badge"] == badge and card["insights"][0] == insight
    doc = {f"p{i}": {"headline": short} for i in range(1, 5)}
    doc.update(lang="en", p5={**accepted, "card_badge": badge, "subtitle": short, "insights": [insight]})
    result = narrative.scrub(doc, data)
    assert not result["rejections"]
    cleaned = result["narrative"]
    assert all(cleaned[f"p{i}"]["headline"] == short for i in range(1, 5))
    p5 = cleaned["p5"]
    assert (p5["letter"], p5["letter_preview"], p5["insights"]) == (letter, preview, [insight])
    assert persona_v3.llm_text_ok(short, census=data, max_width=100, lang="en")
    assert render.boot_payload(data, cleaned, angles=accepted, lang="en")["angles"]["letter"] == letter


@pytest.mark.parametrize("bad", [
    "模型新写的中文", "𠮷𠮷", "先确保全量翻译，然后再改排版", MESSAGES[0], "“凭空编造的话”", "「你做的太好了」",
    f'“{MESSAGES[0]}这是续写”', '“先确保全量翻译，继续优化”', '“先确保…改排版”',
    '“好多了，继续优化”后面加字', '“你做的太差了” and “伪造引文”',
    '“你做的太差了” and 你做的太差了', '“并非用户原话…”', '`假装代码`', 'https://docs.python.org/自写正文',
])
def test_chinese_prose_or_invented_quotes_are_rejected_as_language(bad):
    data = board(pool=MESSAGES)
    sentence = _letter(bad)
    terms = narrative.language_allow_terms(data)
    assert not localization.field_language_ok(sentence, "en", allowed_terms=terms, quote_pool=MESSAGES)
    assert angles._letter_rejection_reason(sentence, "en", census=data, allowed_terms=terms) == "language"
    assert angles._insight(sentence, "en", allowed_terms=terms, quote_pool=MESSAGES)[1] == "字段语言不符：en"
    assert not persona_v3.llm_text_ok(sentence, census=data, max_width=180, lang="en")
    ctx = narrative._slot_context(data, "en")
    for i in range(1, 5):
        assert narrative._slot_reason(f"p{i}", "headline", sentence, data, ctx) == "字段语言不符"
    result = narrative.scrub({"lang": "en", "p5": {"letter": sentence, "insights": [{"text": sentence}]}}, data)
    assert {"p5.letter", "p5.insights[0]"} <= set(result["dropped"])
    assert {"slot": "p5.letter", "reason": "字段语言不符"} in result["rejections"]


def test_quote_punctuation_and_dates_survive_both_checks():
    data = board(pool=("先确保全量翻译,然后再改排版", "这次要改成12 20 日再确认"))
    assert "先确保全量翻译,然后再改排版" in angles.prompt(data, "magazine")
    letter = _letter("“先确保全量翻译,然后再改排版”") + " You added “这次要改成12 20 日再确认”."
    accepted = angles.build(data, "magazine", call=lambda *_a, **_k: {"letter": letter})
    assert accepted["letter"] == letter
    doc = narrative.build(data, lang="en", angles_payload=accepted)
    assert doc["p5"]["letter"] == letter
    rendered = _visible_snapshot(render.render_html(data, doc, angles=accepted, lang="en"))
    assert letter in rendered["letter_body"]


def test_only_user_sources_and_exact_names_are_evidence():
    data = board()
    data["projects"]["top"][0].update(name="绣球花园", quotes=[{"text": MESSAGES[0]}])
    data["prompt_pool"] = [{"role": "assistant", "text": "不是用户所说的话"}]
    data["keywords"] = {"top": [{"word": "编造文案"}]}
    generated = {"themes": [{"title": "编造文案", "summary": "伪造的主题摘要"}]}
    pool = angles._verified_prompt_quotes(data, angles._context_signals(None), themes=generated)
    assert angles._letter_ok(_letter("绣球花园"), "en", census=data)
    assert angles._letter_ok(_letter("“先确保全量翻译”"), "en", census=data, quote_pool=pool)
    for bad in ("“不是用户所说的话”", "绣球花园里的新正文", "“绣球”", "“编造文案”", "“伪造的主题摘要”"):
        assert angles._letter_rejection_reason(_letter(bad), "en", census=data, quote_pool=pool) == "language"
    assert angles._letter_rejection_reason(
        _letter("“编造文案”"), "en", census={**data, "language": "zh"}) == "language"
    assert not angles._letter_ok(_letter("“先确保全量翻译”"), "en", census=data, quote_pool=[])
    assert not angles._letter_ok(_letter("“先确保全量翻译” ..."), "en", census=data)
    assert not angles._letter_ok(_letter("“先确保全量翻译” [redacted]"), "en", census=data)
    assert not angles._letter_ok(_letter("“先确保全量翻译”") + " You had 99999 active days.", "en", census=data)
    assert localization.field_language_ok("You worked on my_app版本 last week.", "en", allowed_terms=["my_app版本"])
    assert not semantics._accept_name("A task 模型新写的中文", language="en")
    assert narrative._checked_quote({"golden_quote": "我终于学会了新本事"}, data, "en")[0] != "我终于学会了新本事"


def test_theme_summary_and_repair_prompt_keep_quotes_but_english_hardware_has_no_cjk():
    data = board(pool=MESSAGES)
    data["projects"]["top"].append({"name": "Second tool", "sessions": 250})
    data["projects"]["top"][0]["quotes"] = list(MESSAGES)
    good = "You said “好多了，继续优化” during our review."
    bad = "You said “完全编造” during our review."
    card = hardware_v3.build_hardware(data, lang="en")
    for sentence, quote in ((good, "好多了，继续优化"), (bad, "完全编造")):
        assert persona_v3.llm_text_ok(sentence, census=data, max_width=62, lang="en") == (sentence == good)
        draft = {"lead": f"3 local streams “{quote}”", "body": card["body"]}
        assert persona_v3.fullwidth_len(draft["lead"]) <= 22
        assert not hardware_v3._hardware_copy_ok(draft["lead"], "en", None)
        assert hardware_v3.build_hardware(data, lang="en", call=lambda _: draft) == card
        assert not CJK.search(card["body"])
        payload = {"themes": [
            {"title": "Fine tuning", "summary": sentence, "projects": [0]},
            {"title": "Reviewing drafts", "summary": "You reviewed the earlier drafts.", "projects": [1]},
        ]}
        rows = themes._stitch(payload, data, {}, "en") or []
        assert (sentence in [r["summary"] for r in rows]) == (sentence == good)
    for prompt in (angles.prompt(data, "magazine"),
                   angles._repair_prompt(data, "magazine", {}, None, angles._context_signals(None))):
        assert "Use only English quotes" not in prompt
        assert "paired quotation marks" in prompt and "contiguous excerpt" in prompt
    assert localization.field_language_ok("这段话里你反复核对了每一步。", "zh", quote_pool=MESSAGES)
    assert not localization.field_language_ok("You kept checking the wording.", "zh", quote_pool=MESSAGES)
    assert not angles._letter_ok("这一年，你反复核对每一个细节，也一直记得那次你说的「好多了，继续优化…」。",
                                 "zh", census=board("zh", pool=MESSAGES))


def test_english_product_labels_in_json_and_rendered_report(tmp_path):
    item = _session(1, agent="codex", project=None, project_index=1, model="gpt-5",
                    start=_ts(14, 3), end=_ts(14, 4), texts=["I finished the layout before editing."])
    data = census._aggregate([item], year=2026, zone=timezone.utc, tz_name="UTC", language="en",
                             generated_at="2026-12-29T12:00:01+00:00", files=1, bytes_=0,
                             elapsed_ms=0, empty_note="", home=tmp_path)
    en = rpc._without_private_census(rpc._census_in_language(data, "en"))
    zh = rpc._census_in_language(en, "zh")
    assert zh["archetype"] == data["archetype"]
    assert zh["projects"]["top"][0]["name"] == data["projects"]["top"][0]["name"]
    sem = semantics.build(en)
    topics = themes.build(en)
    doc = narrative.offline(en, lang="en", semantic=sem)
    card = angles.build(en, "magazine", semantic=sem, themes=topics, narrative=doc)
    args = dict(semantic=sem, themes=topics, angles=card, lang="en")
    public = rpc._public_census_view(en)
    payload = render.boot_payload(public, doc, **args)
    assert not CJK.search(json.dumps(payload, ensure_ascii=False))
    html = render.render_html(public, doc, **args)
    assert not re.search(r"""["'][^"'\n]*[\u3400-\u9fff][^"'\n]*["']""",
                         "\n".join(line for line in html.splitlines() if not line.strip().startswith(("//", "/*", "<!--"))))
    snapshot = _visible_snapshot(html)
    assert not CJK.search(json.dumps(snapshot, ensure_ascii=False))
    assert "Jan" in snapshot["screens"]["p3"] and "Dec" in snapshot["screens"]["p3"]
    assert "Read the full letter" in snapshot["screens"]["p6"]
    assert "Top 5 tools" not in snapshot["screens"]["p2"]
    assert "Top 5 models" not in snapshot["screens"]["p2"]
    ranked = {**public, "agents": [{"name": f"Tool {i}", "sessions": i} for i in range(1, 7)],
              "models": [{"name": f"Model {i}", "sessions": i} for i in range(1, 6)]}
    full = _visible_snapshot(render.render_html(ranked, doc, **args))["screens"]["p2"]
    assert "Top 5 tools" in full and "Top 5 models" in full
    for key, pool in archetypes._SUBTAG_POOLS.items():
        for label, _ in pool:
            original = {"id": key, "name": archetypes.ARCHETYPE_NAMES[key], "subtag": label}
            translated = archetypes.localized_labels(original, "en")
            assert not CJK.search(str(translated))
            assert archetypes.localized_labels(translated, "zh") == original
