# 期刊、搜集卡和旧卡都不把核验疑点当作操作提醒。
import asyncio

import pytest

from conftest import finish, step_of
from pam.feeds import feed_card
from pam.feeds.feed import clean_hint
from pam.entry.rpc import Rpc


@pytest.mark.parametrize("v", [None, "", "  ", "无", "无。", "（无）", "「无」", "没有", "暂无", "暂无。", "并无", "无需核验", "N/A", "n/a", "NA", "none", "None.", "(none)",
                               "null", "Nothing", "-", "—", "--", "/", " 无 \n"])
def test_placeholders_become_empty(v):
    assert clean_hint(v) == ""


HEDGE = "同号多端互踢的提示来自镜像页的旧文档，最新版本是否仍如此未核实。"


@pytest.mark.parametrize("v", [HEDGE, "需核实 MFlow 的具体技术细节与论文出处", "无法确认发布日期", "没有官方公告，价格待核实",
                               "None of the benchmarks were reproduced", "- 数字来自二手转述", "发布日期需核验", "截止时间尚未证实",
                               "请先核实，消息仅供参考", "升级前备份。\n来源未经核实。", "Deadline not yet confirmed.",
                               "这条还没核实过，看之前先对一下来源。", "报名截止时间还不确定。", "请先对照官方来源核实。"])
def test_verification_notes_are_not_reminders(v):
    assert clean_hint(v) == ""


@pytest.mark.parametrize("v", ["购票前确认价格是否含税。", "报名周五截止。", "升级前请先备份。", "Back up your files before upgrading."])
def test_real_hints_are_kept(v):
    assert clean_hint(f"  {v} ") == v


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("name", ["steps/feed_write", "steps/harvest_lede", "steps/feed_repair"])
def test_prompts_omit_unverified_claims(name, lang):
    text = feed_card.write_prompt(name, lang, candidates="source", items="source")
    assert "verify_hint" not in text
    assert ("删去无法证实的说法" if lang == "zh" else "Omit unsupported claims") in text
    assert "source" in text


def _responder(hint: str):
    def r(messages, role, tools):
        st = step_of(messages)
        if st == "feed/plan":
            return finish(beats=[{"beat": "AI", "query": "AI agent 新进展 本周"}])
        if st == "feed/write_edition":
            assert "verify_hint" not in messages[0]["content"] and "verify_hint" not in str(tools)
            cid = next(t.split("]")[0][1:] for t in messages[0]["content"].split("\n") if t.startswith("[c"))
            return finish(title="今天", units=[{"beat": "AI", "kicker": "AI", "title": "主动提醒上线", "body_md": "个人助理 agent 发布了主动提醒功能。", "source_ids": [cid],
                                                "why_did_i_see_this": "你关注个人助理", "verify_hint": hint, "stake_type": "work", "act_by": "", "category": "ai"}])
        if st == "feed/judge":
            return finish(reviews=[{"index": 0, "grounded": True, "fresh": True, "verdict": "keep", "fix": ""}])
        return "好的。"
    return r


async def _list(app):
    return (await Rpc(app, lambda c: asyncio.ensure_future(c)).call("feed.list", {}, None))["editions"][0]["units"]


@pytest.mark.cfg(modules={"feed": True})
@pytest.mark.parametrize("hint", ["无。", HEDGE])
async def test_generated_placeholder_is_stored_empty(app, fake_llm, hint):
    fake_llm.responder = _responder(hint)
    app.feed.set_prompt("AI agent")
    await app.feed.generate()
    assert app.db.one("SELECT verify_hint FROM units")["verify_hint"] == ""
    assert (await _list(app))[0]["verify_hint"] == ""


@pytest.mark.cfg(modules={"feed": True})
async def test_real_hint_survives_and_old_rows_are_filtered_on_read(app, fake_llm):
    fake_llm.responder = _responder("升级前备份数据。")
    app.feed.set_prompt("AI agent")
    await app.feed.generate()
    assert (await _list(app))[0]["verify_hint"] == "升级前备份数据。"
    for old in ("无", HEDGE):
        with app.db.write() as c:
            c.execute("UPDATE units SET verify_hint=?", (old,))
        assert (await _list(app))[0]["verify_hint"] == ""
        assert app.db.one("SELECT verify_hint FROM units")["verify_hint"] == old


@pytest.mark.cfg(modules={"feed": True})
async def test_manual_unit_placeholder_is_stored_empty(app):
    u = app.feed.add_unit("标题", "正文", verify_hint="N/A")
    assert u["verify_hint"] == ""
    assert app.feed.update_unit(u["unit_id"], verify_hint="暂无")["verify_hint"] == ""
    assert app.feed.update_unit(u["unit_id"], verify_hint="数字待核实")["verify_hint"] == ""
    assert app.feed.update_unit(u["unit_id"], verify_hint="周五前完成报名")["verify_hint"] == "周五前完成报名"
