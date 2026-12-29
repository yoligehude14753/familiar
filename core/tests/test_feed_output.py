# 做好的结果同步到动态（pam.feed_output，docs/design/output-format.md）：聊天里的长报告、定时任务 / 主动产出的结果出成动态一条；
# 短简报不进；同一份产物只一条，重交、改名更新它；删产物、删消息、删卡收掉；动态模块关着、开关关着都不出。
from __future__ import annotations

import asyncio
import contextlib
import json
import time

import pytest

from conftest import tool_call
from pam.feeds import feed_output
from pam.feeds.feed_stream import unit_out
from pam.entry.rpc import Rpc
from pam.chat.sessions import delete_card, delete_message


@pytest.fixture(autouse=True)
def _sync_on(app):
    app.db.kv_set("output.feed_sync", "1")


def rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


def outputs(app, deleted=0):
    return app.db.all("SELECT * FROM units WHERE origin='output' AND deleted=? ORDER BY created_at", (deleted,))


def tokens(m, r, t):
    return "给你：" + " ".join(json.loads(x["content"]).get("embed_token", "") for x in m if x["role"] == "tool")


def file_card(app, title):
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    app.ws.path(f"outputs/{title}.md").write_text("# " + title, encoding="utf-8")
    return app.artifacts.publish(f"outputs/{title}.md", "main", title=title)


def task_result(app, card, text="这周的竞品动态整理好了，三家都有新版本。"):
    with app.db.write() as c:
        c.execute("INSERT OR IGNORE INTO tasks(job_id, title, schedule_key, created_at, updated_at) VALUES('job_t1', '每周竞品', 'weekly', 0, 0)")
    return app.session_store.post_agent_message("main", f"{text}\n\n{card['embed_token']}", meta={"source": "task", "job_id": "job_t1"})


async def test_long_report_in_chat_goes_to_feed_short_letter_does_not(app, fake_llm):
    app.session_store.main_session_id()
    fake_llm.push(tool_call("widget.letter", title="1M 上下文评估", points=["单卡够跑", "并发受限", "建议双卡"], body_md="细节。" * 300),
                  tool_call("widget.letter", title="今天三件事", points=["一", "二", "三"]), tokens)
    res = await app.agent.run_turn("评估一下 1M 上下文", session_id="main")
    letters = [p for p in res["presentations"] if p["kind"] == "letter"]
    assert len(letters) == 2
    us = outputs(app)
    assert [u["title"] for u in us] == ["1M 上下文评估"]  # 短简报不进动态
    u = us[0]
    assert u["body_md"] == "单卡够跑；并发受限" and u["output_source"] == "chat" and u["source_session_id"] == "main"
    assert u["artifact_id"] == letters[0]["data"]["artifact_id"] and u["source_message_id"] and u["source_presentation_id"] == letters[0]["presentation_id"]
    assert "主聊天" in u["why_did_i_see_this"] and "让我做的" in u["why_did_i_see_this"]
    listed = [x for e in (await rpc(app).call("feed.list", {}))["editions"] for x in e["units"]]
    card = next(x["card"] for x in listed if x["unit_id"] == u["unit_id"])  # 端上靠它打开全文、回到对话（docs/design/cards.md）
    assert card == {"kind": "letter", "presentation_id": letters[0]["presentation_id"], "artifact_id": u["artifact_id"], "source": "chat",
                    "session_id": "main", "message_id": u["source_message_id"], "main": True}
    manual = app.feed.add_unit("手写的一条", "正文")
    assert next(x for x in [unit_out(app.feed.unit(manual["unit_id"]))])["card"] is None


async def test_scan_receipt_stays_in_chat_and_does_not_hide_a_real_report(app, fake_llm):
    title, receipt = "2026 年终总结", "已按 07:14 的扫描结果挂出"
    app.session_store.main_session_id()
    fake_llm.push(tool_call("widget", action="result", shape="report", title=title, body_md=receipt), tokens)
    result = await app.agent.run_turn("展示年终总结", session_id="main")
    card = next(p for p in result["presentations"] if p["kind"] == "letter")
    assert card["data"]["shape"] == "report" and card["data"]["body_preview"] == receipt
    assert card["data"]["points"] == [] and outputs(app) == []

    # 已落库的回执不回写，也不留下空日期。
    legacy = app.feed.add_unit(title, receipt, origin="output", links={"artifact_id": card["data"]["artifact_id"]})
    listing = await rpc(app).call("feed.list", {})
    assert listing["editions"] == listing["days"] == []
    assert app.feed.unit(legacy["unit_id"])["body_md"] == receipt

    highlight = "今年有 85 天使用了 AI 助手。"
    fake_llm.push(tool_call("widget", action="result", shape="report", title=title, points=[highlight], body_md=receipt), tokens)
    await app.agent.run_turn("总结今年的使用情况", session_id="main")
    listed = [u for e in (await rpc(app).call("feed.list", {}))["editions"] for u in e["units"]]
    assert [(u["title"], u["body"], u["card"]["kind"]) for u in listed] == [(title, highlight, "letter")]


@pytest.mark.parametrize("s", ["已按 7:14 的扫描结果挂出。", "已根据 21：08 的扫描结果更新", "基于扫描结果生成"])
def test_only_standalone_scan_receipts_are_excluded(s):
    assert feed_output.is_scan_receipt(s)
    assert not feed_output.is_scan_receipt(s + "今年完成了 18 个项目。")


async def test_report_or_not_is_what_the_model_said_not_a_char_count(app, fake_llm):
    """D-06：是不是长报告看交结果时说的 shape，不数字数；线上覆盖里留着旧的 report_min_chars 也不报错。"""
    f = app.cfg.data_dir / "design" / "policies" / "output.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("[route]\nreport_min_chars = 600\n", encoding="utf-8")
    app.session_store.main_session_id()
    fake_llm.push(tool_call("widget", action="result", shape="points", title="要点很长", points=["一", "二", "三"], body_md="细节。" * 300),
                  tool_call("widget", action="result", shape="report", title="一页方案", points=["一", "二", "三"], body_md="方案正文。"), tokens)
    res = await app.agent.run_turn("给我两份", session_id="main")
    assert len([p for p in res["presentations"] if p["kind"] == "letter"]) == 2
    assert [u["title"] for u in outputs(app)] == ["一页方案"]


async def test_task_file_once_per_artifact_and_follows_artifact(app):
    app.session_store.main_session_id()
    a = file_card(app, "竞品周报")
    task_result(app, a)
    us = outputs(app)
    assert len(us) == 1 and us[0]["output_source"] == "task" and "每周竞品" in us[0]["why_did_i_see_this"]
    assert us[0]["body_md"].startswith("这周的竞品动态整理好了")
    # 改了新版本重交：同一份产物再挂一次卡，只更新原来那条、挪到新消息
    card2 = app.presentations.create("file", app.artifacts.card(app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (a["artifact_id"],))), "main")
    mid2 = task_result(app, card2, "第二版：补了价格。")
    us = outputs(app)
    assert len(us) == 1 and us[0]["source_message_id"] == mid2 and us[0]["body_md"] == "第二版：补了价格。"
    app.artifacts.rename(a["artifact_id"], "竞品周报（终版）")
    assert outputs(app)[0]["title"] == "竞品周报（终版）"
    app.artifacts.trash(a["artifact_id"])
    assert outputs(app) == [] and len(outputs(app, deleted=1)) == 1
    app.artifacts.restore(a["artifact_id"])
    assert len(outputs(app)) == 1


async def test_message_and_card_delete_drop_feed_unit(app):
    app.session_store.main_session_id()
    a, b = file_card(app, "甲"), file_card(app, "乙")
    mid = task_result(app, a)
    time.sleep(0.01)
    mid_b = task_result(app, b, "乙也做好了。")
    assert len(outputs(app)) == 2
    with app.db.write() as c:  # 回合已结束：不在 in_flight
        c.execute("UPDATE messages SET created_at=created_at-100")
    delete_message(app, mid)
    assert [u["title"] for u in outputs(app)] == ["乙"]
    pid = app.db.one("SELECT presentation_id FROM presentations WHERE message_id=?", (mid_b,))["presentation_id"]
    delete_card(app, mid_b, pid)
    assert outputs(app) == []


async def test_off_when_module_or_switch_off(app):
    app.session_store.main_session_id()
    r = rpc(app)
    out = await r.call("output.prefs.set", {"feed_sync": False})
    assert out["feed_sync"] is False and out["pref"] == "cards"
    task_result(app, file_card(app, "关着"))
    assert outputs(app) == []
    await r.call("output.prefs.set", {"feed_sync": True})
    app.modules.set("feed", False)
    task_result(app, file_card(app, "模块关着"))
    assert outputs(app) == []
    app.modules.set("feed", True)
    task_result(app, file_card(app, "开着"))
    assert [u["title"] for u in outputs(app)] == ["开着"]


async def test_revive_keeps_a_card_forgotten_in_between(app):
    """产物从回收站恢复时，卡在「读到这一行」和「放回来」之间被遗忘清空了（deleted 还是 1）：不放回。
    「有没有被清空」并进同一条 UPDATE、按 rowcount 决定发不发事件——以前先 SELECT 再 UPDATE，这个缝隙里会放回一张空卡。"""
    app.session_store.main_session_id()
    u = app.feed.add_unit("竞品周报", "正文", origin="output", links={"artifact_id": "art_race"})
    app.feed.delete_unit(u["unit_id"])  # deleted=1：系统收掉，等产物恢复
    real_write, fired = app.db.write, []

    @contextlib.contextmanager
    def racing_write(*a, **k):  # 造出那个缝隙：遗忘在放回之前把标题和正文清空
        if not fired:
            fired.append(1)
            with real_write() as c:
                c.execute("UPDATE units SET title='', body_md='' WHERE unit_id=?", (u["unit_id"],))
        with real_write(*a, **k) as c:
            yield c

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(app.db, "write", racing_write)
        feed_output._revive(app, "art_race")
    row = app.db.one("SELECT deleted, title, body_md FROM units WHERE unit_id=?", (u["unit_id"],))
    assert (row["deleted"], row["title"], row["body_md"]) == (1, "", "")  # 仍是「系统收掉」：没有空白幽灵卡
    assert fired  # 缝隙确实造出来了
    assert not app.db.all("SELECT 1 AS x FROM events WHERE payload LIKE '%unit_restored%'")  # 没放回来就不发「放回来了」


async def test_revive_still_restores_a_card_with_content(app):
    """没被清空的照旧放回，事件照发（只发一次）。"""
    app.session_store.main_session_id()
    u = app.feed.add_unit("竞品周报", "正文", origin="output", links={"artifact_id": "art_ok"})
    app.feed.delete_unit(u["unit_id"])
    feed_output._revive(app, "art_ok")
    assert app.db.one("SELECT deleted FROM units WHERE unit_id=?", (u["unit_id"],))["deleted"] == 0
    assert len(app.db.all("SELECT 1 AS x FROM events WHERE payload LIKE '%unit_restored%'")) == 1
    # 再恢复一次（没有 deleted=1 的行了）：什么都不发生，也不重复发
    feed_output._revive(app, "art_ok")
    assert len(app.db.all("SELECT 1 AS x FROM events WHERE payload LIKE '%unit_restored%'")) == 1
