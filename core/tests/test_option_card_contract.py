# 契约：任何「等你选」的选项卡必须带可点的选项或输入框；Presentations.put 是唯一写入口，在这里兜底（没选项补「继续 / 取消」+ 自由输入）。
# 自由输入不是只有 Core 侧的字段：端上在卡上画输入框，回话走 chat.option.select{presentation_id, text}，
# 文字作为 typed 用户消息进会话、卡记成已答（selectedIndex=0）。端上实现在 web/src/components/Cards.tsx，Core 这边钉住协议。
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


@pytest.fixture
def rpc(app):
    return Rpc(app, background=lambda c: None)


def test_option_card_without_options_gets_continue_cancel_and_free_input(app):
    r = app.presentations.create("option", {"prompt": "请你看一眼金额", "options": []}, "main")
    p = app.presentations.get(r["presentation_id"])
    assert [o["text"] for o in p["data"]["options"]] == ["继续", "取消"]
    assert all(o.get("option_id") for o in p["data"]["options"]) and p["data"]["free_input"] is True


def test_option_card_with_options_is_untouched(app):
    r = app.presentations.create("option", {"prompt": "选一个", "options": [{"text": "好"}]}, "main")
    p = app.presentations.get(r["presentation_id"])
    assert [o["text"] for o in p["data"]["options"]] == ["好"] and "free_input" not in p["data"]


def test_phone_option_card_defaults_carry_structured_actions(app):
    r = app.presentations.create("option", {"prompt": "?", "options": [], "phone": {"run_id": "prun_x", "kind": "choose"}}, "main")
    assert [o["action"] for o in app.presentations.get(r["presentation_id"])["data"]["options"]] == ["answer", "stop"]


def test_phone_option_card_has_no_free_input(app):
    """手机任务卡的按钮是把动作送进那个任务，自由回答照常走聊天：它不长输入框。"""
    r = app.presentations.create("option", {"prompt": "?", "options": [], "phone": {"run_id": "prun_x", "kind": "choose"}}, "main")
    assert "free_input" not in app.presentations.get(r["presentation_id"])["data"]


async def test_free_text_answer_is_a_typed_user_message_and_marks_the_card(app, rpc):
    """自由输入回答：文字当他说的话进会话（via=typed，ref 指向这张卡），卡记成已答（selectedIndex=0）。"""
    app.session_store.main_session_id()
    r = app.presentations.create("option", {"prompt": "金额对吗", "options": []}, "main")
    ack = await rpc.call("chat.option.select", {"presentation_id": r["presentation_id"], "text": "改成 120 元"})
    assert ack["text"] == "改成 120 元"
    st = app.presentations.get(r["presentation_id"])["state"]
    assert st["selectedText"] == "改成 120 元" and st["selectedIndex"] == 0 and st["selectedOptionId"] == ""
    row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (ack["message_id"],))
    assert json.loads(row["meta"])["input"]["via"] == "typed"
    assert json.loads(row["meta"])["input"]["ref"]["card"] == r["presentation_id"]


async def test_free_text_twice_is_already_selected(app, rpc):
    r = app.presentations.create("option", {"prompt": "金额对吗", "options": []}, "main")
    await rpc.call("chat.option.select", {"presentation_id": r["presentation_id"], "text": "对"})
    with pytest.raises(RpcError) as e:
        await rpc.call("chat.option.select", {"presentation_id": r["presentation_id"], "text": "不对"})
    assert e.value.code == "already_selected"


async def test_free_text_needs_a_free_input_card(app, rpc):
    """有可点选项的卡不支持自由输入（那两句话就是答案，别的说法走聊天框）；给空话也拒。"""
    r = app.presentations.create("option", {"prompt": "选一个", "options": [{"text": "好"}]}, "main")
    with pytest.raises(RpcError) as e:
        await rpc.call("chat.option.select", {"presentation_id": r["presentation_id"], "text": "我改一下"})
    assert e.value.code == "bad_request"
    free = app.presentations.create("option", {"prompt": "金额对吗", "options": []}, "main")
    with pytest.raises(RpcError) as e2:
        await rpc.call("chat.option.select", {"presentation_id": free["presentation_id"], "text": "   "})
    assert e2.value.code == "bad_request"


# ---------- 三端共读的契约样例（proto/fixtures/option_cards/cards.json）----------
FIXTURE = Path(__file__).resolve().parents[2] / "proto/fixtures/option_cards/cards.json"


def cases() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


def test_fixture_card_shapes_are_stable(app):
    """fixture 里每个 case 的 data 都是 Core 存下来后端的形状：Core 不该把它改写成另一张脸。
    只校验两边都握得住的东西：按钮文字、free_input、手机卡的 phone。"""
    for c in cases():
        if not any(o.get("text") for o in c["data"].get("options") or []):
            continue  # 历史存量形状（老 Core 存下的 options: []）：put() 会按契约兜底改写，兜底下面那条用例专门测
        r = app.presentations.create("option", dict(c["data"]), "main")
        d = app.presentations.get(r["presentation_id"])["data"]
        assert [o["text"] for o in d["options"]] == c["expect"]["buttons"], c["name"]
        assert bool(d.get("free_input")) is c["expect"]["free_input_box"], c["name"]
        assert hasattr(d.get("phone"), "get") or not c["data"].get("phone"), c["name"]


def test_fixture_fallback_shape_matches_the_contract_case(app):
    """Core 的兜底（没给选项 → 补「继续 / 取消」+ free_input）必须和 fixture 里那个 case 一致：
    改契约时 fixture、Core、端上一起动，不能只在 Core 里悄悄换形状。"""
    c = next(x for x in cases() if x["name"] == "free_input_with_fallback_buttons")
    r = app.presentations.create("option", {"prompt": c["data"]["prompt"], "options": []}, "main")
    d = app.presentations.get(r["presentation_id"])["data"]
    assert [o["text"] for o in d["options"]] == c["expect"]["buttons"] and d["free_input"] is True


async def test_fixture_free_text_is_accepted_exactly_where_the_box_is_drawn(app, rpc):
    """端上按 fixture 画了输入框的卡，Core 必须收自由文本；没画的（普通选项 / 手机任务卡）必须拒——
    端上能画出来却发不回去（或反过来）都会让这张卡变成死路。"""
    for c in cases():
        r = app.presentations.create("option", dict(c["data"]), "main")
        pid = r["presentation_id"]
        if c["expect"]["free_input_box"]:
            ack = await rpc.call("chat.option.select", {"presentation_id": pid, "text": f"回一句-{c['name']}"})
            assert ack["text"] == f"回一句-{c['name']}" and app.presentations.get(pid)["state"]["selectedIndex"] == 0
        else:
            with pytest.raises(RpcError) as e:
                await rpc.call("chat.option.select", {"presentation_id": pid, "text": "随便说一句"})
            assert e.value.code == "bad_request", c["name"]
