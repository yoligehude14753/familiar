# 网页卡（html_widget）/ 图片选择卡（image_picker）的跨端契约：Core 产出的 data 字段与 proto/CONTRACT.md 一致，
# CSP 插在页面自带内容之前；web / Android 都把这两种 kind 报进 supported_presentations，且端上沙箱只给脚本权限。
# 跑：uv run pytest tests/test_widget_cards_contract.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import json
import re
from pathlib import Path

from pam.base.tool_api import ToolContext

ROOT = Path(__file__).resolve().parents[2]
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


async def call(app, name, **args):
    out = await app.tool_executor.exec_tool("c", name, args, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return json.loads(out["content"])


async def test_html_widget_data_shape(app):
    r = await call(app, "widget", action="html", html="<html><head><title>T</title></head><body><p>hi</p></body></html>")
    d = app.presentations.get(r["presentation_id"])["data"]
    assert set(d) == {"artifact_id", "title", "html", "sandbox", "network", "url"}  # 没给 height 就不带，端上自适应
    assert d["sandbox"] == "allow-scripts" and d["network"] is False and d["title"] == "T"
    assert d["url"] == f"/v1/artifacts/{d['artifact_id']}/file"
    assert d["html"].index("Content-Security-Policy") < d["html"].index("<title>")  # 页面自己的 meta 只能再收紧，不能放宽


async def test_image_picker_data_shape(app):
    for n in ("a", "b"):
        app.ws.path(f"outputs/{n}.png").parent.mkdir(parents=True, exist_ok=True)
        app.ws.path(f"outputs/{n}.png").write_bytes(PNG)
    r = await call(app, "widget", action="image_picker", prompt="挑一张", paths=["outputs/a.png", "outputs/b.png"], labels=["甲"])
    d = app.presentations.get(r["presentation_id"])["data"]
    assert set(d) == {"prompt", "images", "multiple", "max_select"} and d["multiple"] is False and d["max_select"] == 1
    for im in d["images"]:
        assert re.fullmatch(r"/v1/artifacts/[^/]+/file", im["url"]) and im["artifact_id"] in im["url"]
        assert set(im) <= {"artifact_id", "url", "name", "label", "width", "height"}
    assert d["images"][0]["label"] == "甲" and "label" not in d["images"][1]


def test_clients_render_both_kinds():
    web = (ROOT / "web/src/lib/chat.ts").read_text(encoding="utf-8")
    kt = (ROOT / "android/app/src/main/java/dev/yoli/pam/ui/ChatCards.kt").read_text(encoding="utf-8")
    for src in (re.search(r"SUPPORTED_PRESENTATIONS = \[(.*?)\]", web).group(1), re.search(r"SUPPORTED_PRESENTATIONS = listOf\((.*?)\)", kt).group(1)):
        assert "'html_widget'" in src or '"html_widget"' in src
        assert "'image_picker'" in src or '"image_picker"' in src
    sandbox = re.search(r"WIDGET_SANDBOX = '([^']*)'", (ROOT / "web/src/lib/widgetCards.ts").read_text(encoding="utf-8")).group(1)
    assert sandbox == "allow-scripts"  # 不给 allow-same-origin：卡内脚本读不到主页面和令牌
    wv = (ROOT / "android/app/src/main/java/dev/yoli/pam/ui/WidgetCards.kt").read_text(encoding="utf-8")
    assert "addJavascriptInterface" not in wv and "allowFileAccess = false" in wv and "blockNetworkLoads = true" in wv
