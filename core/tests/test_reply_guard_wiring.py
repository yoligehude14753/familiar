# 回复口径的量表接入（warn-only）：回复落库前量一次篇幅（guard.reply_length）和结论位（guard.reply_claims），
# 只写日志——不改写、不重试、不阻断、不动回复一个字，也不因此重跑模型。
#
# 为什么这一轮只量不拦（lead 口径）：两个判定器刚落地、阈值没经过真实分布校准。先跑一轮拿「按产品口径有多少回复
# 超篇幅 / 把旧值当成要做的事 / 量没有出处」的分布，下一轮再决定要不要真拦；现在拦会凭空制造行为变更。
#
# 跑：cd core && .venv/bin/python -m pytest tests/test_reply_guard_wiring.py -q
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from pam.guard import reply_claims, reply_length

LONG = "第一句说的是这件事。第二句接着说。第三句再补一句。第四句还没完。第五句继续。第六句收尾。"


def _segs(text: str) -> list[tuple[str, str]]:
    return [("msg_x", text)]


def _ctx(audience: str = "chat") -> SimpleNamespace:
    return SimpleNamespace(audience=audience)


def _state(calls: list[dict] | None = None) -> dict:
    return {"tool_calls": list(calls or ())}


def _tool(body: dict) -> dict:
    return {"name": "phone.use", "status": "ok", "content": json.dumps(body, ensure_ascii=False)}


# ---------- ① 超篇幅：日志里有，回复一个字都不变 ----------

def test_length_over_is_logged_and_the_reply_is_untouched(app, caplog):
    text = LONG
    with caplog.at_level(logging.INFO, logger="pam.turn_guards"):
        app.agent.guards.reply_warnings("main", _segs(text), _ctx("delivery"), _state())
    logged = caplog.text
    assert "reply_guard length_over=" in logged
    assert "sentences=6>3" in logged  # 主动消息按 card.message_max_sentences（默认 3）
    assert [t for _, t in _segs(text)] == [text]  # 传进去的段没被改（返回 None，也不返回新文本）


def test_short_reply_logs_no_overflow(app, caplog):
    with caplog.at_level(logging.INFO, logger="pam.turn_guards"):
        app.agent.guards.reply_warnings("main", _segs("就一句。"), _ctx("delivery"), _state())
    assert "reply_guard length_over=[] claims=[]" in caplog.text


# ---------- ② 结论位：拿这一轮的工具回包当材料 ----------

def test_unsourced_quantity_is_logged_with_the_sentence(app, caplog):
    """回复里写了「每晚 ¥600」，这一轮读到的屏上只有 ¥500：量没有出处 → 记一行，不改回复。"""
    text = "这单每晚 600 元，可以先报。"
    with caplog.at_level(logging.INFO, logger="pam.turn_guards"):
        app.agent.guards.reply_warnings("main", _segs(text), _ctx(), _state([_tool({"page_text": "住宿 ¥500/晚"})]))
    assert "claims=" in caplog.text and "unsourced" in caplog.text
    assert "没有出处的量" in caplog.text and "600" in caplog.text  # explain 的中文一行（只在日志里）
    assert [t for _, t in _segs(text)] == [text]


def test_quantity_with_source_is_not_flagged(app, caplog):
    text = "这单每晚 500 元，可以先报。"  # 量和回包里的一致
    with caplog.at_level(logging.INFO, logger="pam.turn_guards"):
        app.agent.guards.reply_warnings("main", _segs(text), _ctx(), _state([_tool({"page_text": "住宿 ¥500/晚"})]))
    assert "reply_guard length_over=[] claims=[]" in caplog.text


# ---------- ③ guard 自己抛错：回复照常、这一轮不受影响 ----------

def test_guard_raising_does_not_touch_the_reply(app, caplog, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("量表炸了")

    monkeypatch.setattr(reply_length, "check", boom)
    monkeypatch.setattr(reply_claims, "check", boom)
    with caplog.at_level(logging.INFO, logger="pam.turn_guards"):
        assert app.agent.guards.reply_warnings("main", _segs(LONG), _ctx("delivery"), _state()) is None
    assert "reply_length 量不出来" in caplog.text and "reply_claims 量不出来" in caplog.text
    assert "length:error" in caplog.text  # 日志里留痕：这一轮的数是坏的，别当成「没有超」


# ---------- ④ 接线真的在回复落库那一步（真跑一轮） ----------

async def test_a_real_turn_logs_the_measurement(app, fake_llm, caplog):
    """跑一整轮：回复落库前量了一次（日志有 reply_guard），而落库的正文和模型写的一字不差。"""
    fake_llm.push(LONG)
    with caplog.at_level(logging.INFO, logger="pam.turn_guards"):
        turn = await asyncio.wait_for(app.agent.run_turn("随便说点什么", session_id="main"), 15)
    body = app.db.one("SELECT content FROM messages WHERE message_id=?", (turn["message_ids"][-1],))["content"]
    assert body == LONG  # 量表不改回复
    assert "reply_guard length_over=" in caplog.text and turn["status"] == "done"


NOTE = ('— wait, "calm" isn\'t a valid emotion. Valid: happy, excited, surprised, concerned, sad, proud, playful. '
        'No strong emotion here, so omit.')


def test_emotion_note_across_every_stream_boundary():
    from pam.chat.soul import SoulTagFilter
    from pam.turn import reply

    plain = "— wait, this is a regular sentence.\n\x60\x60\x60\n1\n\x60\x60\x60"
    for text, want in (("已经清掉了。\n\n " + NOTE + "以后也不会再记。", "已经清掉了。\n\n 以后也不会再记。"),
                       (plain, plain),
                       ("— wait, this is a regular sentence.", "— wait, this is a regular sentence."),
                       ("讲讲 calm 是什么情绪", "讲讲 calm 是什么情绪"),
                       ("\x60\x60\x60\n" + NOTE + "\n\x60\x60\x60", "\x60\x60\x60\n" + NOTE + "\n\x60\x60\x60")):
        assert reply.strip_emotion_notes(text) == want
        filt = reply.EmotionFilter(SoulTagFilter())
        assert "".join(filt.feed(char) for char in text) + filt.flush() == want
        for i in range(len(text) + 1):
            filt = reply.EmotionFilter(SoulTagFilter())
            assert filt.feed(text[:i]) + filt.feed(text[i:]) + filt.flush() == want


async def test_emotion_note_never_reaches_stream_or_history(app, fake_llm, monkeypatch):
    from pam.turn.turn_stream import StreamEvents

    chunks = []
    emit = StreamEvents.emit

    def watch(self, kind, payload, *args, **kwargs):
        if kind == "delta.text_append":
            chunks.append(payload["text"])
        return emit(self, kind, payload, *args, **kwargs)

    monkeypatch.setattr(StreamEvents, "emit", watch)
    fake_llm.push("已经清掉了。\n\n" + NOTE + "以后也不会再记。")
    result = await app.agent.run_turn("核对一下", session_id="main")
    row = app.session_store.history("main", limit=1)[0]
    assert row["content"] == "".join(chunks) == result["text"] == "已经清掉了。\n\n以后也不会再记。"
    assert "valid emotion" not in str(row["meta"])
