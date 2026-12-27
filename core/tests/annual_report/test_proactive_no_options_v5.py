# 交付成品后不再出选项：通用 deliverable_delivered 标记由 tools/reply 定义，任何交付工具打同一个键即可复用。
from __future__ import annotations

import asyncio

from pam.tools import reply
from pam.tools.annual_report import DELIVERABLE_DELIVERED, attach_card
from pam.tools.reply import create_options


class FakePresentations:
    def __init__(self):
        self.calls: list[tuple] = []

    def create(self, kind, data, sid):
        self.calls.append((kind, data, sid))
        return {"presentation_id": f"wgt_{len(self.calls)}"}


class FakeDB:
    def one(self, *_a, **_k):
        return None


class FakeCfg:
    def __init__(self, language: str = "zh"):
        self.language = language


class FakeApp:
    def __init__(self):
        self.presentations = FakePresentations()
        self.db = FakeDB()
        self.cfg = FakeCfg()


class FakeCtx:
    def __init__(self, *, audience: str = "chat"):
        self.turn: dict = {}
        self.session_id = "s_main"
        self.audience = audience


def test_deliverable_key_is_owned_by_tools_reply():
    assert reply.DELIVERABLE_DELIVERED == DELIVERABLE_DELIVERED == "deliverable_delivered"


def test_attach_card_marks_the_turn_when_a_product_is_attached():
    ctx = FakeCtx()
    out = attach_card(ctx, {"embed_token": "[[widget:wgt_abc123456789]]"})
    assert out["embed_token"] == "[[widget:wgt_abc123456789]]"
    assert ctx.turn["published"] == ["[[widget:wgt_abc123456789]]"]
    assert ctx.turn[DELIVERABLE_DELIVERED] is True


def test_attach_card_does_not_mark_an_empty_result():
    ctx = FakeCtx()
    attach_card(ctx, {"state": "empty"})
    assert ctx.turn.get(DELIVERABLE_DELIVERED) is None
    assert "published" not in ctx.turn


def test_options_refused_after_the_product_is_delivered():
    app = FakeApp()
    ctx = FakeCtx()
    attach_card(ctx, {"embed_token": "[[widget:wgt_abc123456789]]"})
    r = asyncio.run(create_options(app, ctx, {"options": ["换成杂志视角", "换成吹爆视角", "导出 Word", "先不用"]}))
    assert "error" in r and "不再出选项" in r["error"]
    assert app.presentations.calls == []
    assert ctx.turn.get("option_made") is None


def test_any_deliverable_tool_gets_the_same_refusal():
    app = FakeApp()
    ctx = FakeCtx()
    ctx.turn[reply.DELIVERABLE_DELIVERED] = True
    out = asyncio.run(create_options(app, ctx, {"options": ["换成杂志视角", "先不用"]}))
    assert "error" in out and app.presentations.calls == []


def test_options_unchanged_in_a_normal_turn():
    app = FakeApp()
    ctx = FakeCtx()
    bad = asyncio.run(create_options(app, ctx, {"options": []}))
    assert bad == {"error": "需要 1–4 个选项"}
    assert app.presentations.calls == []
    good = asyncio.run(create_options(app, ctx, {"options": ["查一下磁盘占用", "先不用查磁盘"]}))
    assert good["presentation_id"] == "wgt_1"
    assert [c[0] for c in app.presentations.calls] == ["option"]
    assert ctx.turn["option_made"] == "wgt_1"
