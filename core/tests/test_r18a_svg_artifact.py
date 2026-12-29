# 验证 create_file 的 SVG 落盘、聊天卡、带票预览与下载。
# 跑法：core/.venv/bin/pytest -q -p no:cacheprovider core/tests/test_r18a_svg_artifact.py
# 依赖：项目测试 App 和本机 aiohttp 网关。
from urllib.parse import unquote

import aiohttp
import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.works import artifacts
from pam.works.builders import tool_create_file, tool_edit
from test_gateway import client, connect, login  # noqa: F401

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 3"><circle r="1"/></svg>'


def test_auto_svg_stops_at_wrong_root(monkeypatch):
    create = artifacts.expat.ParserCreate
    parser = create(namespace_separator="\x1f")
    monkeypatch.setattr(artifacts.expat, "ParserCreate", lambda **kw: parser)
    assert not artifacts.is_svg_document("<doc>" + "<svg/>" * 10000 + "</doc>")
    assert parser.CurrentByteIndex <= len("<doc>")


def test_auto_svg_limits_only_detection(app, monkeypatch):
    depth = artifacts.MAX_AUTO_SVG_DEPTH
    assert artifacts.is_svg_document("<svg>" + "<g>" * (depth - 1) + "</g>" * (depth - 1) + "</svg>")
    assert not artifacts.is_svg_document("<svg>" + "<g>" * depth + "</g>" * depth + "</svg>")
    limit = artifacts.MAX_AUTO_SVG_BYTES
    content = "<svg>" + "x" * (limit - 11) + "</svg>"
    assert artifacts.is_svg_document(content)
    oversized = content.replace("x", "图", 1)
    monkeypatch.setattr(artifacts.expat, "ParserCreate", lambda **kw: pytest.fail("oversized XML parsed"))
    assert not artifacts.is_svg_document(oversized)
    assert not artifacts.is_svg_document(" " * (limit + 1))
    for kind in ("markdown", "svg"):
        row = app.artifacts.create("原文", oversized, kind)
        assert row["path"].endswith(".md" if kind == "markdown" else ".svg")
        assert app.ws.path(row["path"]).read_text() == oversized


@pytest.mark.parametrize("fmt,ext,content", [
    ("svg", None, SVG),
    ("code", "svg", "<svg/>"),
    ("code", None, SVG),
    ("text", "txt", "  <!-- 图 -->\n<!-- 第二行 -->\n" + SVG + "  "),
    ("markdown", None, '<?xml version="1.0"?>\n<!-- 图 -->\n' + SVG + "\n<!-- 结束 -->"),
    ("code", "unknown", " \n<SVG>\n</SVG>\n"),
])
async def test_svg_create_file_and_card(app, fmt, ext, content):
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    args = {"title": "鹈鹕骑自行车", "format": fmt, "content": content}
    if ext:
        args["ext"] = ext
    result = await tool_create_file(app, ctx, args)
    assert result["path"].endswith("-鹈鹕骑自行车.svg")
    assert app.ws.path(result["path"]).read_text() == content
    row = app.artifacts._live(result["artifact_id"])
    card = app.presentations.get(result["presentation_id"])["data"]
    for info in (app.artifacts.file_info(row), app.artifacts.card(row), card):
        assert info["ext"] == "svg"
        assert info["type"] == info["viewer"] == "image"
        assert info["mime"] == "image/svg+xml"
        assert info["name"] == info["download_name"] == "鹈鹕骑自行车.svg"


async def test_svg_remains_editable_after_switching_from_txt(app):
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    result = await tool_create_file(app, ctx, {"format": "code", "ext": "svg", "title": "线稿", "content": SVG})
    edit = await tool_edit(app, ctx, {"artifact_id": result["artifact_id"], "old_string": 'r="1"', "new_string": 'r="2"'})
    assert edit["updated"] and edit["artifact_id"] == result["artifact_id"]
    assert edit["name"] == "线稿.svg"
    assert app.ws.path(result["path"]).read_text() == SVG.replace('r="1"', 'r="2"')


def test_svg_detection_preserves_explicit_formats_and_embedded_examples(app):
    for kind, ext, content, suffix in [
        ("code", "xml", SVG, ".xml"),
        ("markdown", None, "```svg\n" + SVG + "\n```", ".md"),
        ("markdown", None, SVG + "\n\n# 正文", ".md"),
        ("text", None, "<svg-icon></svg>", ".txt"),
        ("code", None, "<svg>unfinished", ".txt"),
        ("text", None, "<!-- 顶部 -->正文<!-- 图 -->" + SVG, ".txt"),
        ("html", None, SVG, ".html"),
    ]:
        assert app.artifacts.create("示例", content, kind, ext=ext)["path"].endswith(suffix)


@pytest.mark.parametrize("content,suffix", [
    ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 3"><circle r="1"/></svg>', ".svg"),
    ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"/>', ".svg"),
    ('<svg:svg xmlns:svg="http://www.w3.org/2000/svg"><svg:path/></svg:svg>', ".svg"),
    ('<doc:svg xmlns:doc="urn:example:document"><doc:title>记录</doc:title></doc:svg>', ".md"),
    ('<svg xmlns="urn:example:document"/>', ".md"),
    ('<svg><text><![CDATA[<!DOCTYPE html>]]></text></svg>', ".svg"),
    ('<svg><!-- <!DOCTYPE html> --><!-- <!ENTITY x "y"> --></svg>', ".svg"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><circle r="1"/></svg>\n\n# Markdown 正文\n\n'
     '<svg xmlns="http://www.w3.org/2000/svg"><rect width="2" height="2"/></svg>', ".md"),
    ('<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"><circle r="1"/></svg>', ".md"),
    ('<!DOCTYPE svg [<!ENTITY title "图">]><svg><title>&title;</title></svg>', ".md"),
    ('<!DOCTYPE svg SYSTEM "example.dtd"><svg/>', ".md"),
    ('<!ENTITY x "y"><svg xmlns="http://www.w3.org/2000/svg"><circle r="1"/></svg>', ".md"),
])
def test_svg_detection_requires_single_xml_root_without_dtd(app, content, suffix):
    assert app.artifacts.create("检测", content, "markdown")["path"].endswith(suffix)


async def test_svg_ticket_inline_and_download(client, app):  # noqa: F811
    token = (await login(client, app))["access_token"]
    ws, _ = await connect(client, token)
    content = SVG.replace("</svg>", "<path/>" * 300 + "<script>document.title='changed'</script></svg>")
    result = app.artifacts.create("Pelican 骑车", content, "code", ext=".SVG")
    info = app.artifacts.file_info(app.artifacts._live(result["artifact_id"]))
    path = f"{info['url']}?inline=1&v={info['mtime']}"
    ticket = (await ws.req("auth.url_ticket", {"path": path}))["result"]["ticket"]
    # 和 Noise 隧道一样直接收字节，避免测试客户端自动解压掩盖图片解码失败。
    async with aiohttp.ClientSession(auto_decompress=False, headers={"Accept-Encoding": "gzip"}) as browser:
        async with browser.get(client.make_url(path + "&ticket=" + ticket)) as response:
            assert response.status == 200
            assert response.content_type == "image/svg+xml"
            assert "Content-Encoding" not in response.headers
            assert response.headers["Content-Disposition"].startswith("inline")
            csp = response.headers["Content-Security-Policy"]
            assert csp.startswith("sandbox") and "script-src 'none'" in csp
            assert await response.read() == content.encode()
    response = await client.get(info["url"], headers={"Authorization": f"Bearer {token}"})
    assert response.status == 200
    disposition = unquote(response.headers["Content-Disposition"])
    assert disposition.startswith("attachment") and "Pelican 骑车.svg" in disposition
    assert await response.read() == content.encode()


async def test_svg_head_and_get_agree_without_transform(client, app):  # noqa: F811
    token = (await login(client, app))["access_token"]
    content = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
               + '<path d="M0 0h10v10H0z"/>' * 120 + "</svg>")
    body = content.encode()
    assert len(body) > 2048
    result = app.artifacts.create("大图", content, "code", ext="svg")
    info = app.artifacts.file_info(app.artifacts._live(result["artifact_id"]))
    headers = {"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip"}
    get = await client.get(info["url"], headers=headers)
    head = await client.head(info["url"], headers=headers)
    assert get.status == head.status == 200
    assert "Content-Encoding" not in get.headers and "Content-Encoding" not in head.headers
    assert "no-transform" in get.headers["Cache-Control"] and "no-transform" in head.headers["Cache-Control"]
    assert int(get.headers["Content-Length"]) == int(head.headers["Content-Length"]) == len(body)
    assert head.headers["ETag"] == get.headers["ETag"]
    assert await get.read() == body
    assert await head.read() == b""
