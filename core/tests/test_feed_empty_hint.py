# 0.3.8 B1：动态卡的黄色提醒框（verify_hint）里只有一个「无」。提示词改成没有就留空；入库、手工改帖、给端上时都把占位词归一成空串，旧卡同样过滤。
import asyncio

import pytest

from conftest import finish, step_of
from pam import prompts
from pam.feeds.feed import clean_hint
from pam.entry.rpc import Rpc


@pytest.mark.parametrize("v", [None, "", "  ", "无", "无。", "（无）", "「无」", "没有", "暂无", "暂无。", "并无", "无需核验", "N/A", "n/a", "NA", "none", "None.", "(none)",
                               "null", "Nothing", "-", "—", "--", "/", " 无 \n"])
def test_placeholders_become_empty(v):
    assert clean_hint(v) == ""


@pytest.mark.parametrize("v", ["需核实 MFlow 的具体技术细节与论文出处", "无法确认发布日期", "没有官方公告，价格待核实", "None of the benchmarks were reproduced", "- 数字来自二手转述"])
def test_real_hints_are_kept(v):
    assert clean_hint(f"  {v} ") == v


def test_prompts_ask_for_blank_not_placeholder():
    kw = dict(kind="morning", day="2026-11-10", prompt="p", taste="", context="", recent="", beats="", candidates="", max_units=4)
    for text in (prompts.render("steps/feed_write", **kw), prompts.render("steps/harvest_lede", user_block="", items="")):
        assert "留空" in text.split("verify_hint")[1][:40]  # 以前这里是「都确定写"无"」「没有写"无"」


def _responder(hint: str):
    def r(messages, role, tools):
        st = step_of(messages)
        if st == "feed/plan":
            return finish(beats=[{"beat": "AI", "query": "AI agent 新进展 本周"}])
        if st == "feed/write_edition":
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
async def test_generated_placeholder_is_stored_empty(app, fake_llm):
    fake_llm.responder = _responder("无。")
    app.feed.set_prompt("AI agent")
    await app.feed.generate()
    assert app.db.one("SELECT verify_hint FROM units")["verify_hint"] == ""
    assert (await _list(app))[0]["verify_hint"] == ""


@pytest.mark.cfg(modules={"feed": True})
async def test_real_hint_survives_and_old_rows_are_filtered_on_read(app, fake_llm):
    fake_llm.responder = _responder("发布日期需核验")
    app.feed.set_prompt("AI agent")
    await app.feed.generate()
    assert (await _list(app))[0]["verify_hint"] == "发布日期需核验"
    with app.db.write() as c:  # 修复前入库的旧卡：库里就是「无」
        c.execute("UPDATE units SET verify_hint='无'")
    assert (await _list(app))[0]["verify_hint"] == ""


@pytest.mark.cfg(modules={"feed": True})
async def test_manual_unit_placeholder_is_stored_empty(app):
    u = app.feed.add_unit("标题", "正文", verify_hint="N/A")
    assert u["verify_hint"] == ""
    assert app.feed.update_unit(u["unit_id"], verify_hint="暂无")["verify_hint"] == ""
    assert app.feed.update_unit(u["unit_id"], verify_hint="数字待核实")["verify_hint"] == "数字待核实"
