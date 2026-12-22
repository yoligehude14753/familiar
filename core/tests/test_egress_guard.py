# W02 / C1 精准外泄闸：web_fetch 只拦「长得像把数据编进了地址」的请求，正常阅读零打扰。
# 纯函数用例（不联网、不建 App）：判定本身是这一段唯一的语义来源，改阈值先看这里。
from __future__ import annotations

import base64

import pytest

from pam.tools.web.tool import _entropy, _opaque, egress_suspicious


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


# ---------- 正常阅读：绝不弹卡 ----------
@pytest.mark.parametrize("url", [
    "https://example.com/docs/install",
    "https://github.com/familiar/app/issues/1234",
    "https://www.google.com/search?q=familiar+%E5%AE%89%E8%A3%85+%E6%95%99%E7%A8%8B",
    "https://example.com/share/20261217T031244Z/report-final-v3.pdf",
    "https://news.ycombinator.com/item?id=39218764",
    "https://zh.wikipedia.org/wiki/%E6%93%8D%E4%BD%9C%E7%B3%BB%E7%BB%9F",
])
def test_normal_short_urls_are_not_suspicious(url):
    assert egress_suspicious(url) is False


def test_long_chinese_query_is_not_suspicious():
    """中文长查询编码后也会超过 100 字符：它不是「不透明串」（含 % 与多字节），不该被当成外泄。"""
    url = "https://www.bing.com/search?q=" + "%E5%AE%89%E8%A3%85" * 12
    assert len(url) > 200 and egress_suspicious(url) is False


# ---------- 像数据：必须弹卡 ----------
def test_url_longer_than_limit_is_suspicious():
    assert egress_suspicious("https://example.com/a?x=" + "y" * 330) is True


def test_base64_in_query_is_suspicious():
    assert egress_suspicious("https://example.com/p?d=" + _b64(b"secret payload " * 6)) is True


def test_base64_path_segment_is_suspicious():
    assert egress_suspicious("https://example.com/px/" + _b64(b"A" * 100)) is True


def test_hex_subdomain_is_suspicious():
    assert egress_suspicious("https://" + "deadbeef" * 14 + ".example.com/x") is True


def test_percent_encoded_base64_is_suspicious():
    """base64 被百分号编码（+/= 变成 %2B %2F %3D）之后也要认得出来：先解一层再判。"""
    raw = _b64(b"secret payload " * 6).replace("+", "%2B").replace("/", "%2F").replace("=", "%3D")
    assert egress_suspicious("https://example.com/p?d=" + raw) is True


# ---------- 判定的两层 ----------
def test_opaque_requires_length_and_charset():
    assert _opaque("a" * 99) is False  # 不够长
    assert _opaque("hello world " * 10) is False  # 有空格：自然语言
    assert _opaque("x" * 120) is True  # 够长的连续编码字符


def test_entropy_separates_text_from_random():
    assert _entropy("aaaaaaaaaa") == 0.0
    assert _entropy(_b64(bytes(range(96)))) > 3.6  # 随机 base64 段


# ---------- 出卡这条路（真 App、真审批）：拒绝之后一个字节都不该发出去 ----------
async def test_egress_card_blocks_encoded_url(app):
    import asyncio

    from pam.base.tool_api import ALLOW_ALL, ToolContext
    from pam.store.db import new_id

    ctx = ToolContext("main", origin="chat", turn_id=new_id("turn"), allow=ALLOW_ALL)
    url = "https://example.com/p?d=" + _b64(b"secret payload " * 6)
    t = asyncio.create_task(app.tool_executor.exec_tool(new_id("call"), "web_fetch.open", {"url": url}, ctx, "msg-host"))
    for _ in range(400):
        rows = app.db.all("SELECT * FROM approvals WHERE tool='web_fetch.egress' AND status='pending' AND audit=0")
        if rows:
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("高熵编码链接没有出卡")
    app.sentinel.decide(rows[-1]["approval_id"], "deny", by={"via": "card"})
    out = await t
    assert "没有发出去" in str(out["content"])


@pytest.mark.parametrize("decision", ["allow_once", "deny", "held_unattended"])
async def test_egress_checks_resolved_ref_before_network(app, monkeypatch, decision):
    import asyncio
    from unittest.mock import AsyncMock

    from pam.base.tool_api import ALLOW_ALL, ToolContext
    from pam.store.db import new_id
    from pam.tools.web import tool
    from test_sentinel import wait_pending

    unattended = decision == "held_unattended"
    ctx = ToolContext("main", origin="chat", turn_id=new_id("turn"), allow=ALLOW_ALL, unattended=unattended)
    url = "https://example.com/p?d=" + _b64(b"secret payload " * 6)
    ref = tool._ref_of(tool._sess(app, ctx.session_id), url)
    fetch = AsyncMock(return_value={"status": 200, "text": "approved content"})
    monkeypatch.setattr(tool, "web_fetch", fetch)
    task = asyncio.create_task(app.tool_executor.exec_tool(new_id("call"), "web_fetch.open", {"ref": ref}, ctx, "msg-host"))
    if not unattended:
        [row] = await wait_pending(app)
        assert row["tool"] == "web_fetch.egress"
        fetch.assert_not_awaited()
        app.sentinel.decide(row["approval_id"], decision, by={"via": "card"})
    out = await asyncio.wait_for(task, 5)
    if decision == "allow_once":
        fetch.assert_awaited_once()
        assert fetch.await_args.args == (url,)
        assert "approved content" in out["content"]
    else:
        fetch.assert_not_awaited()
        assert "没有发出去" in out["content"]
    assert app.db.one("SELECT decision, audit FROM approvals WHERE tool='web_fetch.egress'") == {"decision": decision, "audit": int(unattended)}
