# 动态卡片的文字分两层（docs/design/feed.md）：给用户看的短层（标题、一句结论、要点、类目词、为什么）和 Familiar 自己读的后台层（全文、核对提示、来源）。
# 这里测：按上限收短不截半个词、超限交回模型重写一次、旧帖没有新字段时读的时候兜底、policy 覆盖文件热改生效、中文版和英文版提示词变量一致。
import json
import os
import re

import pytest

from conftest import finish, step_of
from pam.feeds import feed_card
from pam import prompts
from pam.store.db import new_id, now
from pam.feeds.feed_stream import unit_out
from pam.chat.user_text import fit, measure

PAIRS = ("steps/card_layer", "steps/feed_write", "steps/feed_repair", "steps/harvest_lede")


# ---------- 长度口径与收短 ----------
def test_measure_counts_halfwidth_as_half_in_zh_and_chars_in_en():
    assert measure("机票降价") == 4
    assert measure("GPT-5 发布") == 5  # 6 个半角（含空格）算 3，加 2 个汉字
    assert measure("abcd") == 2 and measure("abc") == 2
    assert measure("GPT-5 发布", "en") == 8


def test_fit_keeps_whole_sentences_first():
    s = "机票降到一千二。比上周便宜三成。周五前订最划算。"
    assert fit(s, 40) == s
    assert fit(s, 18) == "机票降到一千二。比上周便宜三成。"
    assert fit(s, 10) == "机票降到一千二。"
    assert fit(s, 40, sentences=2) == "机票降到一千二。比上周便宜三成。"
    assert fit("", 10) == "" and fit(None, 10) == ""
    assert fit("机票降到一千二。", 7) == "机票降到一千二"  # 只多一个句号：去掉句号，不截


def test_fit_falls_back_to_clause_then_word_boundary_never_mid_word():
    assert fit("上海到东京的机票降到一千二百元，比上周便宜了三成，周五前订最划算", 20) == "上海到东京的机票降到一千二百元…"
    out = fit("Apple releases a new MacBook Pro with M6 chips next week", 30, "en")
    assert out.endswith("…") and len(out) <= 30
    assert "Apple releases a new MacBook Pro with M6 chips next week".startswith(out[:-1]) and out[:-1].split()[-1] in ("a", "new", "MacBook", "releases")
    assert fit("推理成本下降到每百万 token 0.25 美元以内的新模型本周上线", 12) == "推理成本下降到每百万…"  # 放不下整个 token 就停在它前面
    for n in range(4, 40):  # 任何上限下都不超，也不切在英文单词或数字串中间
        o = fit("OpenAI 发布 GPT-5.5 Turbo，推理成本下降 50%，开发者周五起可用", n)
        assert measure(o) <= n
        body = o.removesuffix("…")
        rest = "OpenAI 发布 GPT-5.5 Turbo，推理成本下降 50%，开发者周五起可用"[len(body):]
        assert not (body and rest and re.match(r"[A-Za-z0-9]", body[-1]) and re.match(r"[A-Za-z0-9]", rest[0])), (n, o)


def test_fit_does_not_treat_abbreviation_or_decimal_as_sentence_end():
    assert fit("U.S. economy grows 3.2 percent this quarter, beating every forecast made in spring", 40, "en").startswith("U.S. economy grows 3.2 percent")


# ---------- 上限：issues / settle ----------
GOOD = {"title": "东京机票降到一千二", "summary": "上海飞东京的机票比上周便宜三成，周五前订最划算。", "points": ["最低 1200 元，含税", "周五 24 点前出票"], "kicker": "出行",
        "why_did_i_see_this": "你计划五月去东京。", "body_md": "全文。" * 30}


def test_issues_empty_when_within_limits_and_lists_each_overrun():
    assert feed_card.issues(GOOD) == []
    bad = {**GOOD, "title": "标" * 30, "summary": "结" * 50, "points": ["点" * 40, "短"], "kicker": "轻量级本地 AI 模型的最新进展", "why_did_i_see_this": "因" * 60}
    got = feed_card.issues(bad)
    assert len(got) == 5 and "title 现在 30 字，上限 24" in got[0] and "summary 现在 50 字，上限 40" in got[1]
    assert "points[1]" in got[2] and "kicker 要 2–6 字" in got[3] and "why_did_i_see_this" in got[4]
    assert any("缺 summary" in x for x in feed_card.issues({**GOOD, "summary": ""}))
    assert "summary is 200 characters, the limit is 120" in feed_card.issues({**GOOD, "kicker": "Travel", "summary": "x" * 200}, "en")[0]


def test_repair_citation_is_not_part_of_the_article():
    assert feed_card.strip_cites("修复了缓存问题（见 c28 材料），建议更新。") == "修复了缓存问题，建议更新。"
    assert feed_card.strip_cites("查看 C3 型号和 c28 材料的对照表。") == "查看 C3 型号和 c28 材料的对照表。"


def test_settle_shortens_on_boundaries_strips_cite_ids_and_caps_points():
    u = {**GOOD, "summary": "引用 [c12] 显示上海飞东京的机票比上周便宜三成。这是第二句而且写得特别特别特别特别特别特别特别特别长。",
         "points": ["一", "二", "三", "四"], "why_did_i_see_this": "你计划五月去东京 [c3]。"}
    f = feed_card.settle(u)
    assert f["summary"] == "上海飞东京的机票比上周便宜三成。" and f["points"] == ["一", "二", "三"] and f["why_did_i_see_this"] == "你计划五月去东京。"
    assert feed_card.settle({**GOOD, "title": GOOD["title"] + "。"})["title"] == GOOD["title"] and feed_card.issues({**GOOD, "title": "标" * 24 + "。"}) == []
    assert feed_card.settle({**GOOD, "summary": None, "points": "不是数组"}) == {"title": GOOD["title"], "summary": "", "points": [], "why_did_i_see_this": GOOD["why_did_i_see_this"]}


# ---------- 端上拿到的：新帖、旧帖兜底 ----------
def test_present_new_row_is_card_layer():
    row = {"kicker": "出行", "summary": "一句结论。", "points": json.dumps(["要点一", "要点二"]), "body_md": "很长的全文。" * 20}
    assert feed_card.present(row) == {"summary": "一句结论。", "points": ["要点一", "要点二"], "tags": ["出行"], "layer": "card"}


@pytest.mark.parametrize("lang,lead,expected", [
    ("zh", "已发布；", "已发布。"),
    ("zh", "已发布;", "已发布。"),
    ("zh", "更新了文档、", "更新了文档。"),
    ("en", "Available now;", "Available now."),
    ("zh", "已发布；下周开放。", "已发布；下周开放。"),
])
def test_feed_card_summary_closes_only_trailing_separators(lang, lead, expected):
    assert feed_card.settle({**GOOD, "summary": lead}, lang)["summary"] == expected
    assert feed_card.present({"summary": lead}, lang)["summary"] == expected
    assert feed_card.present({"body_md": lead}, lang)["summary"] == expected
    assert measure(expected, lang) <= feed_card.limits(lang)["summary_max_chars"]


def test_feed_card_full_width_stop_stays_within_budget():
    lead = "图" * 39 + "A"
    assert measure(lead + ";") == 40 and measure(lead + "。") == 41
    assert feed_card.settle({**GOOD, "summary": lead + ";"})["summary"] == lead
    assert feed_card.present({"summary": lead + ";"})["summary"] == lead
    assert feed_card.present({"body_md": lead + ";"})["summary"] == lead + "。"


def test_feed_card_summary_closes_clause_after_shortening():
    lead = "T3 Code 官网引用 DHH 的评价，称 Omarchy 计划提供 T3 Code 安装器"
    long = lead + "；" + "后续细节" * 20
    assert feed_card.settle({**GOOD, "summary": long})["summary"] == lead + "。"
    assert feed_card.present({"body_md": long})["summary"] == lead + "。"


def test_present_old_row_falls_back_without_touching_storage():
    old = {"kicker": "轻量级本地 AI 模型进展", "summary": None, "points": None,
           "body_md": "阿里发布了新的轻量模型，能在手机上跑。引用 [c4] 显示它的体积只有上一代的一半。第三句不该出现。第四句也不该出现。"}
    p = feed_card.present(old)
    assert p == {"summary": "阿里发布了新的轻量模型，能在手机上跑。它的体积只有上一代的一半。", "points": [], "tags": [], "layer": "body"}
    assert old["summary"] is None
    assert feed_card.present({"kicker": "", "body_md": ""}) == {"summary": "", "points": [], "tags": [], "layer": "body"}
    assert feed_card.present({"kicker": "理财", "summary": "有结论", "points": "坏的 JSON"})["points"] == []


# ---------- policy 热改 ----------
def _override(app, text: str) -> None:
    o = app.cfg.data_dir / "design" / "policies" / "feed.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text(text)
    st = o.stat()
    os.utime(o, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))


def test_policy_override_takes_effect_without_restart(app):
    assert feed_card.limits()["summary_max_chars"] == 40 and "不超过 40 字" in feed_card.spec()
    assert feed_card.limits("en")["summary_max_chars"] == 120
    _override(app, "[card]\nsummary_max_chars = 12\npoints_max = 1\n\n[card.en]\ntag_max_chars = 5\n")
    lim = feed_card.limits()
    assert lim["summary_max_chars"] == 12 and lim["points_max"] == 1 and lim["title_max_chars"] == 24  # 没写的键留默认
    assert "不超过 12 字" in feed_card.spec() and "最多 1 条" in feed_card.spec()
    assert any("上限 12" in x for x in feed_card.issues(GOOD))
    assert feed_card.settle(GOOD)["points"] == GOOD["points"][:1] and measure(feed_card.settle(GOOD)["summary"]) <= 12
    assert feed_card.present({"kicker": "Travel", "summary": "s"}, "en")["tags"] == [] and feed_card.present({"kicker": "Trip", "summary": "s"}, "en")["tags"] == ["Trip"]


def test_packaged_policy_matches_code_defaults(app):
    from pam.base import design
    pol = design.policy("feed")
    for k, v in feed_card.ZH.items():
        assert pol.get(f"card.{k}") == v, k
    for k, v in feed_card.EN.items():
        assert pol.get(f"card.en.{k}") == v, k


# ---------- 提示词：中文版、英文版 ----------
@pytest.mark.parametrize("name", PAIRS)
def test_zh_and_en_prompts_take_the_same_variables(name):
    zh, en = prompts.load(name), prompts.load(f"{name}_en")
    assert set(re.findall(r"\{\{(\w+)\}\}", zh)) == set(re.findall(r"\{\{(\w+)\}\}", en)) != set()
    assert not re.search(r"[\u4e00-\u9fff]", en), "英文版里不该有中文"
    assert zh.count("\n- ") == en.count("\n- "), "两版的条目数应相同"


def test_prompts_carry_no_hardcoded_lengths_and_render_fully():
    for lang in ("zh", "en"):
        for name in ("steps/feed_write", "steps/harvest_lede", "steps/card_layer"):
            raw = prompts.load(feed_card.tpl(name, lang))
            assert not re.search(r"\d+\s*(?:字|characters|条)", raw) and not re.search(r"\d+[–-]\d+", raw.replace("YYYY-MM-DD", "")), (name, lang)
        assert "{{" not in feed_card.spec(lang)
    lim = feed_card.limits("en")
    assert f"at most {lim['summary_max_chars']} characters" in feed_card.spec("en") and f"{lim['tag_min_chars']}–{lim['tag_max_chars']} characters" in feed_card.spec("en")


# ---------- 整条生成 ----------
def _unit(cid: str, **over) -> dict:
    return {"beat": "出行", "kicker": "出行", "title": "东京机票降到一千二", "summary": GOOD["summary"], "points": GOOD["points"], "body_md": "这是全文，背景和数字都在这里。" * 6,
            "source_ids": [cid], "why_did_i_see_this": "你计划五月去东京。", "verify_hint": "购票前确认价格是否含税。", "stake_type": "money", "act_by": "", **over}


def _responder(units_of, seen: dict, repaired=None):
    def r(messages, role, tools):
        st = step_of(messages)
        if st == "feed/plan":
            return finish(beats=[{"beat": "出行", "query": "东京 机票"}])
        if st == "feed/write_edition":
            seen["write"] = "\n".join(str(m.get("content") or "") for m in messages)
            cid = next(t.split("]")[0][1:] for t in messages[0]["content"].split("\n") if t.startswith("[c"))
            seen["cid"] = cid
            return finish(title="今日", units=units_of(cid))
        if st == "feed/judge":
            return finish(reviews=[{"index": i, "grounded": True, "fresh": True, "verdict": "keep", "fix": ""} for i in range(len(units_of("c1")))])
        if st == "feed/repair":
            seen["repair"] = "\n".join(str(m.get("content") or "") for m in messages)
            return finish(units=repaired(seen["cid"])) if repaired else "不是 JSON"
        return "好的。"
    return r


@pytest.mark.cfg(modules={"feed": True})
async def test_generated_unit_stores_both_layers_and_lists_card_layer(app, fake_llm):
    seen: dict = {}
    app.feed.set_prompt("东京出行")
    fake_llm.responder = _responder(lambda cid: [_unit(cid)], seen)
    await app.feed.generate(kind="morning")
    assert "repair" not in seen, "没超限就不多调一次模型"
    w = seen["write"]
    assert "不超过 40 字" in w and "给你自己读的" in w and "{{" not in w
    row = app.db.one("SELECT * FROM units")
    assert row["summary"] == GOOD["summary"] and json.loads(row["points"]) == GOOD["points"] and row["body_md"].startswith("这是全文")
    u = unit_out(app.feed.show(days=1)[0]["units"][0])
    assert u["layer"] == "card" and u["summary"] == GOOD["summary"] and u["points"] == GOOD["points"] and u["tags"] == ["出行"]
    assert u["body"].startswith("这是全文") and u["verify_hint"] == "购票前确认价格是否含税。"  # 后台层照旧下发，界面按 layer 决定画不画
    # 点「讨论」：他读到的那层和后台层都进这次会话的上下文
    sid = app.feed.discuss_session(u["unit_id"])
    extra = json.loads(app.db.one("SELECT context FROM sessions WHERE session_id=?", (sid,))["context"])["extra"]
    assert "他在卡片上读到的：\n" + GOOD["summary"] + "\n- " + GOOD["points"][0] in extra and "这是全文，背景和数字都在这里。" in extra and "购票前确认价格是否含税" in extra


@pytest.mark.cfg(modules={"feed": True})
async def test_overlong_goes_back_to_model_once_then_is_shortened_on_sentence_boundary(app, fake_llm):
    long = "上海飞东京的机票比上周便宜三成。" + "后面这半句写得非常非常非常非常非常非常非常非常非常非常非常非常长。"
    seen: dict = {}
    app.feed.set_prompt("东京出行")
    # 模型重写后合格：用重写的
    fake_llm.responder = _responder(lambda cid: [_unit(cid, summary=long)], seen, repaired=lambda cid: [{"index": 0, **_unit(cid, summary="机票便宜三成，周五前订。")}])
    await app.feed.generate(kind="morning")
    assert "summary 现在" in seen["repair"] and "上限 40" in seen["repair"]
    assert app.db.one("SELECT summary FROM units")["summary"] == "机票便宜三成，周五前订。"
    # 重写失败：按句子边界收短，不截半句
    with app.db.write() as c:
        c.execute("DELETE FROM units")
    seen.clear()
    fake_llm.responder = _responder(lambda cid: [_unit(cid, title="大阪机票也降了", summary=long, kicker="轻量级本地 AI 模型进展")], seen)
    await app.feed.generate(kind="evening")
    row = app.db.one("SELECT * FROM units")
    assert row["summary"] == "上海飞东京的机票比上周便宜三成。"
    assert unit_out(app.feed.show(days=1)[0]["units"][0])["tags"] == []  # 类目词太长：不截，不显示


@pytest.mark.cfg(modules={"feed": True})
async def test_model_without_summary_still_ships_as_body_layer(app, fake_llm):
    seen: dict = {}
    app.feed.set_prompt("东京出行")

    def units(cid):
        u = _unit(cid)
        del u["summary"], u["points"]
        return [u]
    fake_llm.responder = _responder(units, seen)
    await app.feed.generate(kind="morning")
    row = app.db.one("SELECT * FROM units")
    assert row["summary"] is None and row["points"] is None and "缺 summary" in seen["repair"]
    u = unit_out(app.feed.show(days=1)[0]["units"][0])
    assert u["layer"] == "body" and u["summary"] and u["points"] == []


@pytest.mark.cfg(modules={"feed": True})
async def test_legacy_rows_and_body_edit_fall_back_to_body_layer(app):
    app.feed.set_prompt("东京出行")
    p = app.db.one("SELECT prompt_id FROM feed_prompts LIMIT 1")
    eid, t = new_id("ed"), now()
    with app.db.write() as c:
        c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,title,trigger,generated_at) VALUES(?,?,?,?,?,?,?)", (eid, p["prompt_id"], "morning", "2026-01-01", "旧", "manual", t))
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,why_did_i_see_this,verify_hint,category,origin,created_at)"
                  " VALUES('unit_old',?,?,0,'今日芯片','旧帖','旧帖的第一句。旧帖的第二句。旧帖的第三句。','[]','','','','generated',?)", (eid, p["prompt_id"], t))
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,why_did_i_see_this,verify_hint,category,origin,created_at,summary,points)"
                  " VALUES('unit_new',?,?,1,'出行','新帖','全文。','[]','','','','generated',?,'一句结论。','[\"要点\"]')", (eid, p["prompt_id"], t))
    old = unit_out(app.feed.unit("unit_old"))
    assert old["layer"] == "body" and old["summary"] == "旧帖的第一句。旧帖的第二句。" and old["tags"] == ["今日芯片"] and old["body"].endswith("第三句。")
    assert app.db.one("SELECT summary FROM units WHERE unit_id='unit_old'")["summary"] is None  # 不回填
    assert unit_out(app.feed.unit("unit_new"))["layer"] == "card"
    app.feed.update_unit("unit_new", body_md="改过的全文，结论已经不一样了。")
    again = unit_out(app.feed.unit("unit_new"))
    assert again["layer"] == "body" and again["summary"] == "改过的全文，结论已经不一样了。" and again["points"] == []
    app.feed.update_unit("unit_new", title="只改标题")  # 不动全文就不清
    assert app.db.one("SELECT title FROM units WHERE unit_id='unit_new'")["title"] == "只改标题"


@pytest.mark.cfg(modules={"feed": True})
async def test_english_instance_uses_english_prompts_and_limits(app, fake_llm):
    app.cfg.language = "en"
    try:
        seen: dict = {}
        app.feed.set_prompt("Tokyo trip")
        en = _unit("c1", kicker="Travel", title="Tokyo fares drop to 1,200", summary="Shanghai–Tokyo fares are 30% cheaper than last week; book by Friday.",
                   points=["From 1,200 yuan, tax included"], why_did_i_see_this="You plan to visit Tokyo in May.")
        fake_llm.responder = _responder(lambda cid: [{**en, "source_ids": [cid]}], seen)
        await app.feed.generate(kind="morning")
        assert "at most 120 characters" in seen["write"] and "For you to read" in seen["write"] and "repair" not in seen
        u = unit_out(app.feed.show(days=1)[0]["units"][0], "en")
        assert u["layer"] == "card" and u["tags"] == ["Travel"] and u["summary"].startswith("Shanghai–Tokyo")
    finally:
        app.cfg.language = "zh"


# ---------- 库：加了两列但旧版本照样能开 ----------
