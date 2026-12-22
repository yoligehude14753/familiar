# 首次引导的称呼（naming.get / naming.set）：写 USER.md 称呼、IDENTITY.md 名字，进系统提示；只问一次；共享算力署名回落到称呼。
from __future__ import annotations

import json

import pytest

from pam.store.events import IDENTITY_UPDATED
from pam.chat.naming import _set_line, clean
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.store.workspace import identity_fields


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


async def test_get_defaults_and_suggestions(app):
    r = rpc(app)
    g = await r.call("naming.get", {"hint": "Yoli Ge"})
    assert g["asked"] is False and g["user_name"] == "" and g["assistant_name"] == "mili"
    assert g["defaults"] == {"user": "Yoli Ge", "assistant": "mili"}
    assert "mili" in g["suggestions"]["assistant"] and len(g["suggestions"]["user"]) >= 8
    assert not [x for x in g["suggestions"]["assistant"] if "噗" in x], "改名前的旧品牌别名不再出现在建议里"
    en = await r.call("naming.get", {"lang": "en"})
    assert "Captain" in en["suggestions"]["user"] and en["defaults"]["user"] == ""


async def test_set_writes_files_and_prompt(app, fake_llm):
    r = rpc(app)
    app.persona.check_identity()  # 基线
    seq0 = app.db.one("SELECT COALESCE(MAX(seq),0) AS s FROM events")["s"]
    s = await r.call("naming.set", {"user_name": " 阿宝 ", "assistant_name": "团子"})
    assert s["asked"] and s["user_name"] == "阿宝" and s["assistant_name"] == "团子" and set(s["changed"]) == {"USER.md", "IDENTITY.md"}
    user = app.ws.read("USER.md")
    assert "称呼：阿宝" in user and user.count("称呼") == 1 + user.split("-->")[0].count("称呼")  # 改原行，不另加
    ident = app.ws.read("IDENTITY.md")
    assert ident.startswith("---\n") and "dials:" in ident  # frontmatter 原样保留
    assert identity_fields(ident)["name"] == "团子" and identity_fields(ident)["emoji"] == "✨"
    ev = app.db.all("SELECT payload FROM events WHERE type=? AND seq>?", (IDENTITY_UPDATED, seq0))
    assert json.loads(ev[-1]["payload"])["name"] == "团子"
    fake_llm.push("好")
    await app.agent.run_turn("在吗", session_id="main")
    sys = [c for c in fake_llm.calls if c["role"] == "chat"][-1]["messages"][0]["content"]
    assert s["assistant_name"] in sys and s["user_name"] in sys


async def test_skip_marks_asked_and_keeps_defaults(app):
    r = rpc(app)
    s = await r.call("naming.set", {})
    assert s["asked"] and s["changed"] == [] and s["assistant_name"] == "mili"
    assert (await r.call("naming.get", {}))["asked"]


async def test_existing_call_name_counts_as_asked_and_reset(app):
    app.ws.write("USER.md", "# USER\n称呼：小明\n")
    r = rpc(app)
    assert (await r.call("naming.get", {}))["asked"]
    s = await r.call("naming.set", {"user_name": "", "assistant_name": ""})
    assert s["user_name"] == "" and s["assistant_name"] == "mili"
    assert "称呼：\n" in app.ws.read("USER.md")


async def test_validation(app):
    r = rpc(app)
    with pytest.raises(RpcError) as e:
        await r.call("naming.set", {"user_name": "x" * 21})
    assert e.value.code == "bad_request"
    with pytest.raises(RpcError):
        await r.call("naming.set", {"assistant_name": 3})
    out = clean("  a<!--b-->\nc ")
    assert out.startswith("a") and not any(ch in out for ch in "<>\n")  # 名字写成一行，不会在 USER.md 里开出注释


def test_set_line_inserts_and_skips_comment():
    t = "# USER\n<!-- 称呼：注释里的不算 -->\n名字：\n"
    out = _set_line(t, ("称呼", "What to call them"), "Yoli", "称呼", "USER")
    assert out == "# USER\n<!-- 称呼：注释里的不算 -->\n称呼：Yoli\n名字：\n"
    en = _set_line("# USER\nWhat to call them:\n", ("称呼", "What to call them"), "Ace", "What to call them", "USER")
    assert en == "# USER\nWhat to call them: Ace\n"


async def test_share_label_falls_back_to_call_name(app, monkeypatch):
    app.modules.set("compute_share", True)
    svc = app.compute_share
    monkeypatch.setattr(svc, "model_ready", lambda: True)  # 测试 app 没配模型后端
    anon = svc.create("备注", {}, "unlimited")
    signed = svc.create("", {}, "unlimited", display_name="小宇")
    assert svc.share_frame(svc.store.get(anon["share_id"]))["label"] == ""  # 没称呼：接收方显示「一位朋友」
    sent: list[dict] = []
    svc.link.push = sent.append
    await rpc(app).call("naming.set", {"user_name": "Yoli"})
    frames = {f["share"]["share_id"]: f["share"]["label"] for f in sent if f["t"] == "share.put"}
    assert frames == {anon["share_id"]: "Yoli"}  # 只重发没单独署名的那条
    assert svc.share_frame(svc.store.get(signed["share_id"]))["label"] == "小宇"
    lst = {s["share_id"]: s["from_name"] for s in svc.listing()["shares"]}
    assert lst == {anon["share_id"]: "Yoli", signed["share_id"]: "小宇"}
    assert "备注" not in json.dumps(svc.sync_frame(), ensure_ascii=False)  # 备注仍不出本机
