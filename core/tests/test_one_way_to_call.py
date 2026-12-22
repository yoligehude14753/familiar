# 同一件事只教模型一种调法，新旧入口受同样的管（pg-conflict）。假模型。
# - 被新入口取代的旧动作标 Action.hidden：照常能调，但不进下发的动作表和说明。卡片工具的六个旧入口在 test_result_route.py；
#   这里是回收站：只下发 list，旧的 put / restore 和 artifact.delete / artifact.restore 是同一个动作（核对是不是他亲口要删、恢复后刷新卡片）。
# - 工具开关、主动回合「先问再做」的闸按这次调用实际出的东西判：经 widget.result 出网页卡、文件卡，和直接调旧入口一样拦。
# - widget.result 的说明和 shape 取值只列这个受众出得了的、设置里没关掉的。
# - 另存 PDF 两条路（artifact.export to=pdf、artifact.invoke export_pdf）在主动回合一样先问再做。
# - 主动消息那一轮（origin=proactive）拿不到建定时任务、建目标 / 追踪项、改文件的工具；后台结果交回的那一轮照旧。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import json

from conftest import schema_names, tool_call

from pam.works import builders
from pam.base import design
from pam.chat import output_prefs
from pam import prompts
from pam.turn import reply
from pam.chat import result_route
from pam.base.tool_api import ToolContext
from pam.tools import PROACTIVE_WITHHELD

HTML = "<p>小工具</p>"


async def call(app, name, said=None, **args):
    turn = {"input_id": app.session_store.add_message("main", "user", said)} if said is not None else {}
    out = await app.tool_executor.exec_tool("c", name, args, ToolContext(session_id="main", origin="chat", turn=turn, turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return json.loads(out["content"])


# ---------- 回收站 ----------
async def test_trash_teaches_list_only_and_old_calls_go_the_artifact_way(app, monkeypatch):
    app.session_store.main_session_id()
    full = app.tools.guide(app.tools.get("trash"), "chat", 0, app, None)
    assert "- list：" in full and "- put：" not in full and "- restore：" not in full and "artifact.delete" in full
    assert {"trash.put", "trash.restore"}.isdisjoint(app.tools.display_names("chat")) and "trash.list" in app.tools.display_names("chat")
    aid = app.artifacts.create("要删的", "内容", session_id="main")["artifact_id"]
    # 旧的 put 和 artifact.delete 同一道核对：没带 confirmed 就先问，不删；没有用户消息 / 后台轮次不删；模型判断他说了删、带 confirmed 才删
    r = await call(app, "trash", said="看看这个文件", action="put", id=aid)
    assert r.get("needs_confirmation") and not app.artifacts.trashed(), r
    assert "error" in await call(app, "trash", action="put", id=aid, confirmed=True) and not app.artifacts.trashed()
    out = await app.tool_executor.exec_tool("c", "trash", {"action": "put", "id": aid, "confirmed": True}, ToolContext(session_id="main", origin="schedule", audience="worker", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    assert "error" in json.loads(out["content"]) and not app.artifacts.trashed()
    assert (await call(app, "trash", said="把它删了", action="put", id=aid, confirmed=True))["trashed"]
    assert [x["artifact_id"] for x in (await call(app, "trash", action="list"))["items"]] == [aid]
    # 旧的 restore 和 artifact.restore 一样，恢复后刷新聊天里的卡
    seen = []
    monkeypatch.setattr(builders, "refresh_cards", lambda _app, x: seen.append(x))
    assert (await call(app, "trash", action="restore", id=aid))["restored"] and seen == [aid]


# ---------- 开关和主动回合的闸：按实际出的东西判 ----------
async def test_switch_follows_what_is_made_not_which_entry(app):
    app.session_store.main_session_id()
    app.modules.set_tool("widget.html", False)
    for args in ({"action": "result", "shape": "interactive", "html": HTML}, {"action": "html", "html": HTML}):
        assert "error" in await call(app, "widget", **args), args
    assert "error" not in await call(app, "widget", action="result", shape="points", title="结论", points=["一", "二", "三"])  # 别的卡不受影响
    app.modules.set_tool("widget.html", True)
    assert "error" not in await call(app, "widget", action="result", shape="interactive", html=HTML)
    app.modules.set_tool("artifact.create_file", False)
    assert "artifact.create_file" in (await call(app, "widget", action="result", format="markdown", title="清单", content="# 清单"))["error"]
    app.modules.set_tool("artifact.create_file", True)
    app.modules.set_tool("widget.result", False)  # 关了交结果，旧入口也出不了
    assert "widget.result" in (await call(app, "widget", action="letter", title="结论", points=["一", "二", "三"]))["error"]
    assert len(app.db.all("SELECT 1 FROM presentations")) == 2  # 只有那两次放行的出了卡


async def test_proactive_turn_holds_result_cards_like_old_entries(app, fake_llm):
    fake_llm.push(tool_call("widget.result", shape="interactive", html=HTML), tool_call("widget.html", html=HTML),
                  tool_call("widget.result", format="markdown", title="清单", content="# 清单"),
                  tool_call("artifact.create_file", format="markdown", title="清单", content="# 清单"),
                  tool_call("widget.result", shape="points", title="结论", points=["一", "二", "三"]), "要我把清单做成文件吗？")
    res = await app.agent.run_turn("[后台更新] 主动推送草稿", session_id="main", origin="proactive", layout="proactive_delivery", hidden_input=True, buffered=True)
    held = [json.loads(c["content"]).get("not_run") for c in res["tool_calls"]]
    assert held == [True, True, True, True, None], [(c["name"], c["content"][:120]) for c in res["tool_calls"]]
    assert [p["kind"] for p in app.db.all("SELECT kind FROM presentations")] == ["letter"]  # 只有简报卡出了，网页卡、文件卡都没出


# ---------- widget.result 的说明按受众 ----------
def test_result_guide_lists_only_shapes_this_audience_can_make(app):
    w = app.tools.get("widget")
    user_only = {"checklist", "links", "link", "places", "images"}
    for aud in ("chat", "delivery"):
        s = next(x["function"] for x in app.tools.openai_schemas(audience=aud) if x["function"]["name"] == "widget")
        assert s["parameters"]["properties"]["shape"]["enum"] == result_route.shapes()
        assert "places [{name" in app.tools.guide(w, aud, 0, app, None)
    for aud in ("subagent", "worker"):
        s = next(x["function"] for x in app.tools.openai_schemas(audience=aud) if x["function"]["name"] == "widget")
        enum = s["parameters"]["properties"]["shape"]["enum"]
        assert enum == [x for x in result_route.shapes() if x not in user_only]
        full = app.tools.guide(w, aud, 0, app, None)
        assert not any(f"{x}（" in full for x in user_only) and "places [{name" not in full and "items [{title" not in full
        assert "interactive（" in full and "points（几条都收" in full and "format" in full  # 容量只限展示：不再把 8 条摆成硬上限


# ---------- 主动消息那一轮不给的工具、不拼的块 ----------
async def test_proactive_turn_gets_no_tools_that_build_or_edit(app):
    app.session_store.main_session_id()
    names = lambda origin: schema_names(app.tools.openai_schemas(audience="delivery", app=app, ctx=ToolContext("main", origin=origin, audience="delivery", turn_id=NO_TURN, allow=ALLOW_ALL)))  # noqa: E731
    pro, back = names("proactive"), names("handoff")
    assert PROACTIVE_WITHHELD == {"cron.add", "goal.create", "tracking.create", "file.write", "file.edit"}
    assert PROACTIVE_WITHHELD.isdisjoint(pro) and {"cron.list", "goal.list", "file.read", "widget.options", "nothing_to_do"} <= pro
    assert back - pro == PROACTIVE_WITHHELD & back and {"cron.add", "goal.create", "file.write", "file.edit"} <= back  # 交回后台结果的那一轮照旧
    # 模型照旧名字硬调也不执行
    for name, args in (("cron", {"action": "add", "title": "跟进", "prompt": "看物流", "schedule_key": "interval@4h", "done_when": "签收", "object_key": "快递"}),
                       ("file", {"action": "write", "path": "notes.md", "content": "x"}), ("goal", {"action": "create", "title": "去杭州"})):
        out = await app.tool_executor.exec_tool("c", name, args, ToolContext("main", origin="proactive", audience="delivery", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
        assert out["status"] == "error" and "主动消息这一轮不可用" in out["content"], out
    assert not app.tasks.list() and not app.goals.list("active") and not app.ws.path("notes.md").exists()


def test_layouts_drop_blocks_that_contradict_the_round():
    d, g = prompts.LAYOUTS["proactive_delivery"], prompts.LAYOUTS["goal_loop"]
    assert {"user_chat/goals", "user_chat/persona_files"}.isdisjoint(d)  # 这一轮不建目标、不建定时任务、不改文件
    assert "shared/formatting" not in g and "shared/writing_style" in g  # 一圈的最后一段话不发给他；对他说的话（loop_tell / loop_finish）仍照写作风格
    text = prompts.assemble("proactive_delivery", {})
    assert "# 目标\n" not in text and "# 你的人设文件" not in text and "goal.create" not in text and "file.edit" not in text


def test_bubble_count_told_to_model_is_the_one_the_splitter_uses(app, monkeypatch):
    # R-15：提示词写「一般不超过三个」、程序上限 4 个，两个数各写各的；现在提示词里的数取自 message_breaks.max_segments
    main = app.agent.prompt.build_system(app.session_store.main_session_id(), "", None)
    assert f"最多 {reply.max_segments()} 个，列表和代码块不从中间拆开" in main and "不超过三个" not in main
    real = design.policy

    class Two:
        def get(self, key, default=None):
            return 2 if key == "message_breaks.max_segments" else real("reply").get(key, default)

    monkeypatch.setattr(design, "policy", lambda name: Two() if name == "reply" else real(name))
    assert "最多 2 个，列表和代码块" in app.agent.prompt.build_system(app.session_store.main_session_id(), "", None)
    assert reply.split_breaks("1\n<message_break/>\n2\n<message_break/>\n3") == ["1", "2\n\n3"]


# ---------- 第 4 块：说明按开关列、另存 PDF 两条路一样拦、交回回合不拼「不建定时任务」 ----------
def _result_view(app, aud="chat"):
    s = next(x["function"] for x in app.tools.openai_schemas(audience=aud) if x["function"]["name"] == "widget")
    return s["parameters"]["properties"]["shape"]["enum"], app.tools.guide(app.tools.get("widget"), aud, 0, app, None)


def test_result_guide_drops_shapes_whose_card_is_switched_off(app):
    enum, full = _result_view(app)
    assert enum == result_route.shapes() and "interactive（" in full and "html 或 path" in full
    app.modules.set_tool("widget.html", False)
    enum, full = _result_view(app)
    assert "interactive" not in enum and "interactive（" not in full and "html 或 path" not in full and "points（" in full
    app.modules.set_tool("widget.html", True)
    app.modules.set_tool("widget.letter", False)  # 简报卡关了：按他现在的产出偏好会出简报卡的都不列
    try:
        assert output_prefs.pref(app) == "cards"
        assert not {"points", "compare", "report"} & set(_result_view(app)[0]) and "points（几条都收" not in _result_view(app)[1]
        output_prefs.update(app, "documents")  # 偏好换成文档：长报告出文件卡，出得了，列回来
        enum, full = _result_view(app)
        assert "report" in enum and "report（" in full and not {"points", "compare"} & set(enum)
    finally:
        output_prefs.update(app, "cards")
        app.modules.set_tool("widget.letter", True)
    assert _result_view(app)[0] == result_route.shapes()


async def test_proactive_turn_asks_first_on_both_ways_to_save_a_pdf(app, fake_llm):
    app.session_store.main_session_id()
    made = await call(app, "artifact", action="create_file", format="markdown", title="清单", content="# 清单\n\n一条")
    aid = made["artifact_id"]
    fake_llm.push(tool_call("artifact.export", artifact_id=aid, to="pdf"), tool_call("artifact.invoke", artifact_id=aid, operation="export_pdf"),
                  tool_call("artifact.export", artifact_id=aid, to="zip"), tool_call("artifact.export", artifact_id=aid), "清单在这里，要我另存一份 PDF 吗？")
    res = await app.agent.run_turn("[后台更新] 主动推送草稿", session_id="main", origin="proactive", layout="proactive_delivery", hidden_input=True, buffered=True)
    held = [json.loads(c["content"]).get("not_run") for c in res["tool_calls"]]
    assert held == [True, True, True, None], [(c["name"], c["content"][:120]) for c in res["tool_calls"]]  # 原格式下载只是给已有文件出卡，不拦
    assert len(app.db.all("SELECT 1 FROM artifacts")) == 1  # 没有多做出文件


def test_handoff_block_no_longer_says_no_cron():
    text = prompts.assemble("proactive_delivery", {})
    assert "不改 PROACTIVE_PREFERENCES.md、HEARTBEAT.md 和主动设置。" in text and "不建定时任务" not in text
