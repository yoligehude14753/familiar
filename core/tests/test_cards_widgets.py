# 选项卡与富卡片（cards-widgets）：option 只挂本轮、一轮一张、拒绝词整项匹配；清单卡点选 chat.list.select；简报 presentations.opened；
# 链接来源校验；地点卡；半截 token 不外推；端渲染能力记录。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_cards_widgets.py
import asyncio
import json

import pytest

from conftest import schema_names, tool_call
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.stream import DeltaCoalescer


def rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


def pres_events(app):
    return [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == "delta.presentation"]


async def test_option_binds_only_this_turn_and_once_per_turn(app, fake_llm):
    # 上一轮建了没挂（例如投递回合走了 nothing_to_do）：不能挂到之后无关的回复上
    stale = app.presentations.create("option", {"prompt": "", "options": [{"text": "A"}, {"text": "B"}]}, "main")
    app.session_store.post_agent_message("main", "定时任务跑完了。")
    fake_llm.push(tool_call("widget.options", options=["订周五", "订周六"]),
                  tool_call("widget.options", options=["订周日", "订下周"]),
                  "周五便宜。")
    res = await app.agent.run_turn("看看票", session_id="main")
    assert res["tool_calls"][1]["status"] == "error"  # 同一轮第二组被拒
    bound = [p for p in res["presentations"] if p["kind"] == "option"]
    assert len(bound) == 1 and bound[0]["data"]["options"][0]["text"] == "订周五"
    assert app.presentations.get(stale["presentation_id"])["message_id"] is None


async def test_no_decline_wordlist_any_wording_is_an_ordinary_option(app, fake_llm):
    """旧的「整项匹配不用 / 算了」词表已删（UNIFY-SPEC）：「不用了，谢谢」「不用改格式，直接发」都是模型写的普通选项；同一轮第二组被拒只因为一条回复只放一组。"""
    fake_llm.push(tool_call("widget.options", options=["不用了，谢谢", "订周五"]), tool_call("widget.options", options=["不用改格式，直接发", "改成表格"]), "好。")
    res = await app.agent.run_turn("x", session_id="main")
    assert [c["status"] for c in res["tool_calls"]] == ["ok", "error"]
    assert "只放一组" in res["tool_calls"][1]["content"]


async def test_list_select_link_map_letter(app, fake_llm):
    fake_llm.push(tool_call("widget.link", url="https://made.up/x"),
                  tool_call("widget.link", url="https://example.com/a", title=""),
                  tool_call("widget.list", title="", items=[{"title": "甲店", "send_text": "订甲店"}, {"title": "乙店", "url": "https://example.com/a"}]),
                  tool_call("widget.map", places=[{"name": "西湖", "address": "杭州市西湖区"}]),
                  tool_call("widget.letter", title="要点", points=["一", "二", "三"], sources=[{"title": "原文", "url": "https://example.com/a"}]),
                  lambda m, r, t: "给你：" + " ".join(json.loads(x["content"]).get("embed_token", "") for x in m if x["role"] == "tool"))
    res = await app.agent.run_turn("看看 https://example.com/a", session_id="main")
    assert res["tool_calls"][0]["status"] == "error"  # 编的网址不出卡
    by = {p["kind"]: p for p in res["presentations"]}
    assert set(by) == {"external_link", "generic_list", "local_map", "letter"}
    assert by["external_link"]["data"]["title"] == "" and by["external_link"]["data"]["domain"] == "example.com"  # 不拿域名兜底标题
    assert by["generic_list"]["data"]["items"][1] == {"title": "乙店", "subtitle": "", "kind": "external_link", "url": "https://example.com/a"}
    assert by["letter"]["data"]["points"] == ["一", "二", "三"] and by["letter"]["data"]["sources"][0]["url"] == "https://example.com/a"
    assert "原文" in app.ws.read(by["letter"]["data"]["path"])

    r = rpc(app)
    lid = by["generic_list"]["presentation_id"]
    with pytest.raises(RpcError) as e:
        await r.call("chat.list.select", {"presentation_id": lid, "index": 2})  # url 项不能代发
    assert e.value.code == "bad_request"
    fake_llm.push("好，订甲店。")
    out = await r.call("chat.list.select", {"presentation_id": lid, "index": 1})
    assert out["text"] == "订甲店" and out["state"]["selectedIndex"] == 1
    while app.agent.busy("main"):
        await asyncio.sleep(0.01)
    with pytest.raises(RpcError) as e:
        await r.call("chat.list.select", {"presentation_id": lid, "index": 1})
    assert e.value.code == "already_selected"

    st = await r.call("presentations.opened", {"presentation_id": by["letter"]["presentation_id"]})
    assert st["state"]["openedAt"] and st["state"]["lastOpenedAt"]
    assert any(p["update"] and p["kind"] == "letter" for p in pres_events(app))
    h = (await r.call("chat.history", {"session_id": "main"}, None))["messages"]
    assert any(x["kind"] == "letter" and x["state"].get("openedAt") for m in h for x in m["presentations"])


async def test_file_preview_receipt_requires_matching_artifact_and_explicit_result(app, monkeypatch):
    r = rpc(app)
    pid = app.presentations.create("file", {"artifact_id": "art_1"}, "main")["presentation_id"]
    params = {"presentation_id": pid, "artifact_id": "art_1"}
    for bad in ({"presentation_id": pid}, params, {**params, "ok": 1}, {**params, "artifact_id": "art_2", "ok": True}):
        with pytest.raises(RpcError) as exc:
            await r.call("presentations.opened", bad)
        assert exc.value.code == "bad_request"
    for field in ("openedAt", "lastOpenedAt", "lastOpenFailedAt", "lastOpenOk"):
        with pytest.raises(ValueError):
            app.presentations.set_state(pid, {field: True})
    assert not app.presentations.get(pid)["state"]
    app.presentations.set_state(pid, {"note": "保留"})
    monkeypatch.setattr("pam.chat.presentations.now", lambda: 1)
    failed = await r.call("presentations.opened", {**params, "ok": False})
    assert failed["state"] == {"lastOpenOk": False, "lastOpenFailedAt": 1000, "note": "保留"}
    for second, ok in [(2, True), (3, True), (4, False)]:
        monkeypatch.setattr("pam.chat.presentations.now", lambda: second)
        result = await r.call("presentations.opened", {**params, "ok": ok})
        state = result["state"]
        assert state["lastOpenOk"] is ok and state["openedAt"] == 2000
        assert state["lastOpenedAt"] == min(second, 3) * 1000
        assert state["lastOpenFailedAt"] == (1000 if ok else 4000)
        assert app.presentations.get(pid)["state"] == state
        event = pres_events(app)[-1]
        assert event["update"] and event["presentation_id"] == pid and event["state"] == state


async def test_option_errors_are_codes(app, fake_llm):
    r = rpc(app)
    with pytest.raises(RpcError) as e:
        await r.call("chat.option.select", {"presentation_id": "wgt_000000000000", "index": 1})
    assert e.value.code == "not_found"


async def test_coalescer_holds_partial_token():
    out = []
    co = DeltaCoalescer(out.append, window_ms=0)
    co.push("文档在这：[[wid")
    co.push("get:wgt_0123456789ab]] 好")
    co.push("[")
    co.flush()
    assert out[0] == "文档在这：" and "[[widget:wgt_0123456789ab]]" in out[1] and "".join(out).endswith("[")


async def test_register_rendering_only(app):
    await rpc(app).call("client.register_capabilities", {"client_id": "web1", "platform": "web",
                                                          "capabilities": {"rendering": {"supported_presentations": ["option", "letter"]}}})
    assert json.loads(app.db.kv_get("rendering:web1"))["supported_presentations"] == ["option", "letter"]
    assert not app.db.one("SELECT 1 AS x FROM nodes WHERE node_id='web1'")


def tokens(m, r, t):
    return "给你：" + " ".join(json.loads(x["content"]).get("embed_token", "") for x in m if x["role"] == "tool")


def letter_html(app, data):
    return app.ws.read(data["path"])


async def test_letter_points_bounds_and_option_last(app, fake_llm):
    """要点条数只管卡面画几条（agent-execution-contract §2.5）：9 条不再报错，两条也照常出卡（T-11：不要求至少 3 条）。"""
    fake_llm.push(tool_call("widget.letter", title="多", points=[str(i) for i in range(9)]),
                  tool_call("widget.options", options=["好", "再看看"]),
                  tool_call("widget.letter", title="两条", points=["一", "二"]),
                  "整理好了。")
    res = await app.agent.run_turn("x", session_id="main")
    assert [c["status"] for c in res["tool_calls"]] == ["ok", "ok", "ok"]
    h = (await rpc(app).call("chat.history", {"session_id": "main"}, None))["messages"]
    kinds = [x["kind"] for m in h for x in m["presentations"]]
    assert kinds.count("letter") == 2 and kinds[-1] == "option"  # 选项卡先建也排最后（§2.5）


async def test_letter_points_overflow_is_display_only(app, fake_llm):
    """9 条要点：一条都不丢——全量落进卡数据、全量进全文页，卡面只画前 8 条并在回包里说清；正文照旧全量存。"""
    pts = [f"要点{i}" for i in range(1, 10)]
    body = "## 细节\n" + "长" * 3000
    fake_llm.push(tool_call("widget.letter", title="九条", points=pts, body_md=body), tokens)
    res = await app.agent.run_turn("x", session_id="main")
    assert res["tool_calls"][0]["status"] == "ok", res["tool_calls"][0]["content"]
    cap = json.loads(res["tool_calls"][0]["content"])["capacity"]
    assert cap["kept"] is True and cap["points_total"] == 9 and cap["points_shown"] == 8
    assert cap["points_more"] == 1 and cap["moved_to_page"]["points"] == 1 and "不要再改写" in cap["note"]
    d = next(p for p in res["presentations"] if p["kind"] == "letter")["data"]
    assert d["points"] == pts and d["points_shown"] == 8 and d["points_more"] == 1  # 条目数不变
    html = letter_html(app, d)
    assert html.count("<li>") == 9 and pts[-1] in html  # 全文页里第 9 条逐字在
    assert "全部 9 条" in html  # 页头写明全量
    assert d["chars"] == len(body) and d["chars_page"] >= d["chars"]  # chars 仍是正文字数，另给整页字节


async def test_letter_table_13_rows_keeps_amounts_separate(app, fake_llm):
    """13 行表：13 行全存、卡面画 12 行，最后一行进全文页；3,500 与 8,000 各自一行，不合并、不改金额。"""
    rows = [["打样费", "3,500", "上周已付"], ["回款", "8,000", "还没到"]] + [[f"明细{i}", str(i * 100), ""] for i in range(3, 14)]
    assert len(rows) == 13
    fake_llm.push(tool_call("widget.letter", title="对账", table={"columns": ["项目", "金额", "说明"], "rows": rows}), tokens)
    res = await app.agent.run_turn("x", session_id="main")
    assert res["tool_calls"][0]["status"] == "ok", res["tool_calls"][0]["content"]
    cap = json.loads(res["tool_calls"][0]["content"])["capacity"]
    assert cap["rows_total"] == 13 and cap["rows_shown"] == 12 and cap["moved_to_page"]["rows"] == 1
    d = next(p for p in res["presentations"] if p["kind"] == "letter")["data"]
    assert len(d["table"]["rows"]) == 13 and d["table"]["rows"][0] == ["打样费", "3,500", "上周已付"]  # 条目与金额都在
    assert d["table"]["rows"][1] == ["回款", "8,000", "还没到"] and d["table_shown_rows"] == 12 and d["table_more"] == 1
    html = letter_html(app, d)
    assert html.count("<tr>") == 14 and "<td>打样费</td>" in html and "<td>回款</td>" in html  # 表头 + 13 行
    assert "<td>3,500</td>" in html and "<td>8,000</td>" in html
    tr_of = lambda cell: next(x for x in html.split("<tr>") if f"<td>{cell}</td>" in x)  # noqa: E731
    assert "3,500" not in tr_of("回款") and "8,000" not in tr_of("打样费")  # 两笔钱不在同一行，没被并成一句


async def test_letter_long_cell_and_wide_table_are_not_truncated(app, fake_llm):
    """格子写长了不留字、列多到卡面放不下也不改内容：卡上不画宽表（整表在全文页），格子原样存。"""
    long = "说" * 300
    wide = {"columns": [f"列{i}" for i in range(7)], "rows": [[long] + [str(i) for i in range(1, 7)]]}
    fake_llm.push(tool_call("widget.letter", title="宽表", table=wide), tokens)
    res = await app.agent.run_turn("x", session_id="main")
    assert res["tool_calls"][0]["status"] == "ok", res["tool_calls"][0]["content"]
    d = next(p for p in res["presentations"] if p["kind"] == "letter")["data"]
    assert len(d["table"]["columns"]) == 7 and d["table"]["rows"][0][0] == long  # 一个字都没删
    assert d.get("table_in_page") is True and d["table_shown_rows"] == 0  # 卡上不画，全文页里画
    html = letter_html(app, d)
    assert long in html and "".join(f"<th>列{i}</th>" for i in range(7)) in html


async def test_list_over_cap_keeps_every_item_and_counts_the_rest(app, fake_llm):
    """清单卡 25 项 > 20：一项不丢，卡面画前 20 项，回包说清还有 5 项（旧实现静默切掉）。"""
    items = [{"title": f"店{i}", "send_text": f"订店{i}"} for i in range(1, 26)]
    fake_llm.push(tool_call("widget.list", title="二十五家", items=items), tokens)
    res = await app.agent.run_turn("x", session_id="main")
    assert res["tool_calls"][0]["status"] == "ok", res["tool_calls"][0]["content"]
    out = json.loads(res["tool_calls"][0]["content"])
    assert out["items_shown"] == 20 and out["items_more"] == 5
    d = next(p for p in res["presentations"] if p["kind"] == "generic_list")["data"]
    assert len(d["items"]) == 25 and d["items"][-1]["sendText"] == "订店25" and d["items_more"] == 5


async def test_list_without_token_attaches_to_final_reply(app, fake_llm):
    # F69：模型回复里没写 [[widget:…]]，本轮建的清单卡也挂到这轮最后一条回复上；上一轮剩下没挂的不挂
    stale = app.presentations.create("generic_list", {"title": "旧", "items": [{"title": "旧店"}]}, "main")
    app.session_store.post_agent_message("main", "定时任务跑完了。")
    fake_llm.push(tool_call("widget.list", title="三家店", items=[{"title": "甲店", "send_text": "订甲店"}, {"title": "乙店"}]),
                  "整理了三家店。")
    res = await app.agent.run_turn("附近有什么店", session_id="main")
    lists = [p for p in res["presentations"] if p["kind"] == "generic_list"]
    assert len(lists) == 1 and lists[0]["data"]["title"] == "三家店"
    h = (await rpc(app).call("chat.history", {"session_id": "main"}, None))["messages"]
    last = [m for m in h if m["role"] == "assistant"][-1]
    assert [x["kind"] for x in last["presentations"]] == ["generic_list"] and "[[widget:" not in last["text"]
    assert app.presentations.get(stale["presentation_id"])["message_id"] is None


@pytest.mark.cfg(modules={"ideas": True})  # 点子 11-05 起默认关；这里测点子本身
async def test_reply_to_card_and_idea_refresh(app, fake_llm):
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,summary,rationale,action,dedup_key,expires_at,status,created_at)"
                  " VALUES('idea_c','整理报销','s','r','a','kc',9e12,'active',1)")
    fake_llm.push(tool_call("widget.list", title="三家店", items=[{"title": "甲店", "send_text": "订甲店"}]),
                  tool_call("idea.present", idea_id="idea_c"),
                  lambda m, r, t: "看看：" + " ".join(json.loads(x["content"]).get("embed_token", "") for x in m if x["role"] == "tool"))
    res = await app.agent.run_turn("推荐", session_id="main")
    lst = next(p for p in res["presentations"] if p["kind"] == "generic_list")
    seen = []
    fake_llm.push(lambda m, r, t: seen.append(m) or "甲店近。")
    r = rpc(app)
    await r.call("chat.stream", {"text": "这几家哪个好", "reply_to": lst["presentation_id"]})
    while app.agent.busy("main"):
        await asyncio.sleep(0.01)
    users = [x for x in seen[0] if x["role"] == "user"]
    assert "三家店" in str(users[-1]["content"]) and "甲店" in str(users[-1]["content"])  # 模型看到的是这张卡
    h = (await r.call("chat.history", {"session_id": "main"}, None))["messages"]
    q = next(m["reply_to"] for m in h if m.get("reply_to"))
    assert q["presentation_id"] == lst["presentation_id"] and q["message_id"] == lst["host_message_id"] and q["excerpt"] == "三家店"
    with pytest.raises(RpcError) as e:
        await r.call("chat.stream", {"text": "x", "reply_to": "wgt_000000000000", "session_id": "main"})
    assert e.value.code == "bad_request"
    assert any(p["kind"] == "idea" for p in res["presentations"])
    # 点子状态变了，已挂出的点子卡跟着发 update
    n = len(pres_events(app))
    app.ideas._set("idea_c", build_status="in_progress", session_id="s1")
    ev = [x for x in pres_events(app)[n:] if x["kind"] == "idea"]
    assert ev and ev[-1]["update"] and ev[-1]["data"]["build_status"] == "in_progress"


async def test_idea_execute_points_card_is_letter_not_md(app, fake_llm):
    # F49：点子“生成要点卡片”——执行说明让它用 widget.result 交（卡由程序选）；点子写“要点文档”也一样，不出 .md 文件卡
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,summary,rationale,action,dedup_key,expires_at,status,created_at,items)"
                  " VALUES('idea_p','生成要点卡片','s','r','a','kp',9e12,'active',1,?)",
                  (json.dumps([{"kind": "document", "title": "一份要点文档", "summary": "三条要点"}]),))
    seen = []

    def first(m, r, t):
        seen.append((m, t))
        return tool_call("widget.letter", title="要点", points=["一", "二", "三"])
    fake_llm.push(first, "整理好了，要点在卡上。")
    await app.ideas.do("idea_p")
    msgs, tools = seen[0]
    hidden = next(x["content"] for x in msgs if x["role"] == "user" and "执行契约" in x["content"])
    assert "<<<外部内容" in hidden  # 卡片和契约是用户消息里的外部引用
    assert "用 widget.result 交" in msgs[0]["content"] and '卡上写的是"文档"也一样' in msgs[0]["content"] and "不另存 .md 文件" in msgs[0]["content"]  # 执行说明在系统提示（idea_execute.md）
    assert "# 卡片和选项" in msgs[0]["content"] and "才出文件卡" in msgs[0]["content"]  # side_chat 布局含 tools.presentations（0.3.9.5 提示词瘦身后的标题）
    # 交结果只教 result 一种调法：旧入口（letter 等）照常能调，但动作表、短说明、tool_search 返回的完整说明里都不列
    assert "widget.result" in schema_names(tools) and "widget.letter" not in schema_names(tools)
    widget = next(t["function"] for t in tools if t["function"]["name"] == "widget")
    full = app.tools.guide(app.tools.resolve("widget")[0], "side", 0, app, None)
    assert "- result：" in widget["description"] and "letter" not in widget["description"] and "- result：" in full and "- letter：" not in full
    assert "points" in widget["parameters"]["properties"]  # 旧入口的参数还在参数表里，result 收的是同一批
    sid = app.ideas.get("idea_p")["session_id"]
    h = (await rpc(app).call("chat.history", {"session_id": sid}, None))["messages"]
    kinds = [x["kind"] for m in h for x in m["presentations"]]
    assert kinds == ["letter"]


async def test_already_selected_pushes_state_and_goal_briefings(app, fake_llm):
    # 别处已选过：回 already_selected 前先推服务端 state，端上不回滚成可选
    fake_llm.push(tool_call("widget.options", options=["订周五", "订周六"]), "选哪天？")
    res = await app.agent.run_turn("看票", session_id="main")
    pid = next(p["presentation_id"] for p in res["presentations"] if p["kind"] == "option")
    r = rpc(app)
    fake_llm.push("好。")
    await r.call("chat.option.select", {"presentation_id": pid, "index": 1})
    while app.agent.busy("main"):
        await asyncio.sleep(0.01)
    n = len(pres_events(app))
    with pytest.raises(RpcError) as e:
        await r.call("chat.option.select", {"presentation_id": pid, "index": 2})
    assert e.value.code == "already_selected"
    pushed = pres_events(app)[n:]
    assert pushed and pushed[-1]["update"] and pushed[-1]["state"]["selectedText"] == "订周五"
    # 目标详情的简报：letter 卡带 goal_id，打开后 last_opened_at 有值
    g = app.goals.create("学吉他")
    gid = g["goal_id"] if isinstance(g, dict) else g
    a = app.artifacts.create("本周进展", "# 本周进展\n\n- 一", "markdown")
    lt = app.presentations.create("letter", {"artifact_id": a["artifact_id"], "title": "本周进展", "goal_id": gid}, None)
    b = (await r.call("goals.get", {"goal_id": gid}))["goals"][0]["briefings"]
    assert b == [{"presentation_id": lt["presentation_id"], "artifact_id": a["artifact_id"], "title": "本周进展",
                  "created_at": b[0]["created_at"], "last_opened_at": None}]
    st = await r.call("presentations.opened", {"presentation_id": lt["presentation_id"]})
    b = (await r.call("goals.get", {"goal_id": gid}))["goals"][0]["briefings"]
    assert b[0]["last_opened_at"] == st["state"]["lastOpenedAt"]
