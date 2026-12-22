# 产出偏好（docs/design/output-format.md）：简报卡带表格、全文做成一页不带脚本不联网的网页；output.prefs 切换提示里的默认格式。
import asyncio
import json

import pytest

from conftest import tool_call
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


def tokens(m, r, t):
    return "给你：" + " ".join(json.loads(x["content"]).get("embed_token", "") for x in m if x["role"] == "tool")


async def test_letter_table_and_page(app, fake_llm):
    table = {"columns": ["方案", "显存", "并发"], "rows": [["单卡", "80 GB", "4"], ["双卡"]]}
    fake_llm.push(tool_call("widget.letter", title="1M 上下文评估", points=["单卡够跑", "并发受限", "建议双卡"], table=table,
                            body_md="## 细节\n<script>alert(1)</script>\n| a | b |\n|---|---|\n| 1 | 2 |", sources=[{"title": "原文", "url": "https://example.com/a"}]),
                  tokens)
    res = await app.agent.run_turn("看看 https://example.com/a", session_id="main")
    p = next(x for x in res["presentations"] if x["kind"] == "letter")
    d = p["data"]
    assert d["page"] is True and d["table"]["rows"][1] == ["双卡", "", ""]  # 短行补齐
    row = app.db.one("SELECT kind, path FROM artifacts WHERE artifact_id=?", (d["artifact_id"],))
    assert row["kind"] == "html" and row["path"].endswith(".html")
    html = app.ws.read(row["path"])
    assert "script-src 'none'" in html and "connect-src 'none'" in html
    assert "<script" not in html and "&lt;script&gt;" in html  # 正文里的原始 HTML 不放行
    assert "<th>显存</th>" in html and "<td>80 GB</td>" in html and "<table>" in html.split("细节")[1]  # 卡上的表和正文里的 Markdown 表
    assert "href='https://example.com/a'" in html and "单卡够跑" in html


async def test_letter_table_shape_errors_only(app, fake_llm):
    """表格只有「渲染不了」才报错（agent-execution-contract §2.5）：列宽到卡面放不下不算——整表进全文页，卡上不画、内容一个字不改。"""
    big = {"columns": [str(i) for i in range(7)], "rows": [["x"] * 7]}
    fake_llm.push(tool_call("widget.letter", title="太宽", table=big),
                  tool_call("widget.letter", title="多一格", table={"columns": ["a"], "rows": [["1", "2"]]}),
                  tool_call("widget.letter", title="只有表", table={"columns": ["a", "b"], "rows": [["1", "2"]]}), tokens)
    res = await app.agent.run_turn("x", session_id="main")
    assert [c["status"] for c in res["tool_calls"]] == ["ok", "error", "ok"]  # 宽表出卡、格子比列名多才是结构错
    assert "有一行的格子比列名多" in json.dumps(res["tool_calls"][1], ensure_ascii=False)
    wide = next(p for p in res["presentations"] if p["kind"] == "letter" and p["data"]["title"] == "太宽")["data"]
    assert len(wide["table"]["columns"]) == 7 and wide.get("table_in_page") is True and wide["table_shown_rows"] == 0
    html = app.ws.read(wide["path"])
    assert "".join(f"<th>{i}</th>" for i in range(7)) in html and "卡面放不下" in html  # 七列都画在全文页里


async def test_output_prefs_switch_prompt(app):
    r = rpc(app)
    assert (await r.call("output.prefs.get", {})) == {"pref": "cards", "default": "cards", "choices": ["cards", "documents"], "feed_sync": True}
    sys = app.agent.prompt.build_system("main", "", None)
    assert "他选的是「卡片和网页」" in sys and "他选的是「文档」" not in sys
    out = await r.call("output.prefs.set", {"pref": "documents"})
    assert out["pref"] == "documents"
    assert any(e["event"] == "output.prefs.updated" and e["payload"]["pref"] == "documents" for e in app.bus.since(0, 100000))
    sys = app.agent.prompt.build_system("main", "", None)
    assert "他选的是「文档」" in sys and "他选的是「卡片和网页」" not in sys
    with pytest.raises(RpcError):
        await r.call("output.prefs.set", {"pref": "pdf"})
    assert (await r.call("output.prefs.get", {}))["pref"] == "documents"
