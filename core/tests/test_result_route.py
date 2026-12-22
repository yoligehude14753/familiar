# 结果路由（pam/chat/result_route.py，docs/design/cards.md 第 2 步）：模型用 widget.result 交结果、说明 shape，程序按 policies/output.toml [route]
# 和产出偏好选卡；同一类结果总出同一张卡；点名格式出文件卡；旧卡片工具按内容认 shape 后走同一张表，默认偏好下出的卡和以前一样；表可热改。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import json
import time

import pytest

from pam.chat import cards, presentations, result_route
from pam.base.tool_api import ToolContext

URL = "https://example.com/a"
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


async def call(app, name, **args):
    out = await app.tool_executor.exec_tool("c", name, args, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return json.loads(out["content"])


def kind(app, r):
    assert "error" not in r, r
    pid = r.get("presentation_id") or presentations.card_id(r["embed_token"])
    return app.presentations.get(pid)["kind"]


@pytest.fixture
def ready(app):
    app.session_store.main_session_id()
    app.session_store.add_message("main", "tool", json.dumps({"url": URL, "url2": URL + "/b"}), created_at=time.time())
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    for n in ("a", "b"):
        app.ws.path(f"outputs/{n}.png").write_bytes(PNG)
    return app


def samples(shape: str, n: int) -> dict:
    """同一类结果的两份不同内容。"""
    t = f"第{n}份"
    return {
        "points": {"title": t, "points": [f"{t}结论{i}" for i in range(3 + n)]},
        "compare": {"title": t, "table": {"columns": ["方案", "价格"], "rows": [["A", str(n)], ["B", "2"]]}},
        "checklist": {"title": t, "items": [{"title": f"{t}事{i}", "send_text": "做"} for i in range(1 + n)]},
        "links": {"title": t, "items": [{"title": "页", "url": URL}, {"title": "页二", "url": URL + "/b"}][: 1 + n]},
        "link": {"title": t, "url": URL if n else URL + "/b"},
        "report": {"title": t, "points": ["一", "二", "三"], "body_md": f"{t}正文。" * 300},
        "deliverable": {"title": t, "body_md": f"{t}要打印的内容"},
        "places": {"title": t, "places": [{"name": f"店{i}", "address": f"路{i}号"} for i in range(1 + n)]},
        "images": {"paths": ["outputs/a.png", "outputs/b.png"][: 1 + n]},
        "interactive": {"html": f"<p>{t}</p>", "title": t},
    }[shape]


def test_route_targets_are_registered_result_cards():
    assert result_route.check() == []
    assert set(result_route.shapes()) >= {"points", "compare", "checklist", "links", "link", "report", "deliverable", "places", "images", "interactive"}


@pytest.mark.parametrize("pref", ["cards", "documents"])
async def test_same_shape_always_gives_same_card(ready, pref):
    from pam.chat.output_prefs import update

    update(ready, pref)
    for shape in result_route.shapes():
        want = result_route.card_for(shape, pref)
        got = [kind(ready, r) for r in [await call(ready, "widget", action="result", shape=shape, **samples(shape, n)) for n in (0, 1)]]
        assert got == [want, want], f"{pref}/{shape}: {got}"
        assert cards.get(want).category == "result"


async def test_named_format_is_a_file_and_long_report_follows_pref(ready):
    from pam.chat.output_prefs import update

    r = await call(ready, "widget", action="result", shape="points", format="pdf", title="清单", points=["一", "二", "三"])
    assert r["shape"] == "deliverable" and r["card"] == "file" and r["name"].endswith(".pdf")
    long = {"title": "评估", "points": ["一", "二", "三"], "body_md": "正文。" * 300}
    assert (await call(ready, "widget", action="result", shape="report", **long))["card"] == "letter"
    update(ready, "documents")
    r = await call(ready, "widget", action="result", shape="report", **long)
    assert r["card"] == "file" and r["name"].endswith(".docx")


async def test_old_widget_tools_route_and_keep_their_cards_by_default(ready):
    old = [("letter", {"title": "短", "points": ["一", "二", "三"]}, "letter"),
           ("letter", {"title": "长", "body_md": "正文。" * 300}, "letter"),
           ("list", samples("checklist", 0), "generic_list"), ("list", samples("links", 1), "generic_list"),
           ("link", samples("link", 1), "external_link"), ("map", samples("places", 0), "local_map"),
           ("image", samples("images", 0), "image"), ("html", samples("interactive", 0), "html_widget")]
    for action, args, want in old:
        r = await call(ready, "widget", action=action, **args)
        assert kind(ready, r) == want, (action, r)
    from pam.chat.output_prefs import update

    update(ready, "documents")
    r = await call(ready, "widget.letter", title="长", body_md="正文。" * 300)
    assert r["card"] == "file" and r["name"].endswith(".docx")
    r = await call(ready, "widget.letter", title="短", points=["一", "二", "三"])
    assert kind(ready, r) == "letter"


async def test_route_table_is_hot_reloadable(ready):
    o = ready.cfg.data_dir / "design" / "policies" / "output.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text('[route]\npoints = { label = "要点", cards = "generic_list", documents = "generic_list" }\n', encoding="utf-8")
    try:
        r = await call(ready, "widget", action="result", shape="points", title="x", items=[{"title": "一", "send_text": "一"}])
        assert r["card"] == "generic_list"
        assert result_route.card_for("compare", "cards") == "letter"
    finally:
        o.unlink()


async def test_bad_shape_and_wrong_audience(ready):
    assert "shape 只能是" in (await call(ready, "widget", action="result", shape="poem", title="x"))["error"]
    out = await ready.tool_executor.exec_tool("c", "widget", {"action": "result", "shape": "places", **samples("places", 0)},
                                      ToolContext(session_id="main", origin="subagent", audience="subagent", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    assert "出不了" in json.loads(out["content"])["error"]


def test_result_tool_is_one_action_with_short_prompt(app):
    w = app.tools.get("widget")
    assert list(w.actions)[0] == "result"
    schema = w.actions["result"].params_fn()
    assert schema["properties"]["shape"]["enum"] == result_route.shapes()


OLD = ("list", "link", "image", "map", "letter", "html")


async def test_old_entries_are_callable_but_not_taught(ready):
    """交结果只教 result 一种调法：六个旧入口照常能调（上面那条），但哪个受众的动作表、说明、tool_search 细则里都不列。"""
    from pam.base.tool_api import AUDIENCES

    w = ready.tools.get("widget")
    for aud in AUDIENCES:
        f = next(x["function"] for x in ready.tools.openai_schemas(audience=aud) if x["function"]["name"] == "widget")
        full = ready.tools.guide(w, aud, 0, None, None)
        assert "result" in f["parameters"]["properties"]["action"]["enum"] and not set(OLD) & set(f["parameters"]["properties"]["action"]["enum"]), aud
        assert "旧入口" not in f["description"] + full and not any(f"- {n}：" in f["description"] + full for n in OLD), aud
        assert not {f"widget.{n}" for n in OLD} & ready.tools.display_names(aud), aud
    # 参数表不变：旧入口的参数并进来给 result 用，受众出不了的卡（子 agent 的清单、地点、图片）参数也不带
    props = lambda aud: set(next(x["function"] for x in ready.tools.openai_schemas(audience=aud) if x["function"]["name"] == "widget")["parameters"]["properties"])  # noqa: E731
    assert {"points", "table", "body_md", "sources", "items", "url", "places", "paths", "html", "height"} <= props("chat")
    assert {"points", "table", "html"} <= props("subagent") and not {"items", "places", "paths"} & props("subagent")
    # 模型把数组写成 JSON 字符串时 result 和旧入口一样解开；写错动作名的报错不再提旧入口
    args = ready.tools.decode_json_args("widget", {"action": "result", "shape": "checklist", "items": json.dumps([{"title": "一", "send_text": "做"}])})
    assert args["items"] == [{"title": "一", "send_text": "做"}]
    err = (await call(ready, "widget", action="nope"))["error"]
    assert {x.strip() for x in err.split("可选：")[1].split(",")} == {"result", "options", "image_picker", "state"}
    for name in ("widget.letter", "widget.list"):  # 显示名照旧解析到旧入口
        assert ready.tools.get(name) is not None and ready.tools.get(name).name.split(".")[1] in OLD
