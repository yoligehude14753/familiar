# card-split：一轮分成几步 / 几段时，卡片必须挂在**正文里写了它那条 token**的消息上。
# 复现 run-world-c2-20261214-205438：正文（带 [[widget:wgt_b2fc…]] letter token）在 msg_dbcc…，卡却被「本轮兜底挂最后一条」
# 扫到最后那条只有 option token 的 msg_5659…，用户看到的是「一条长文字 + 一条只剩卡片的气泡」。
# 跑：uv run pytest tests/test_card_bind_split.py -q
import json

from conftest import tool_call

BLOCKED = [{"text": "等返程定下来", "status": "blocked"}]  # 只是为了让回合多走一步（全部 blocked 不触发隐藏续跑）


def tokens(messages) -> list[str]:
    """模型看到的本轮工具结果里的 embed_token，按出现顺序（letter 在前、option 在后）。"""
    out = []
    for m in messages:
        if m.get("role") != "tool":
            continue
        try:
            tok = json.loads(m["content"] or "{}").get("embed_token")
        except ValueError:
            continue
        if tok:
            out.append(tok)
    return out


def assistant_rows(app) -> list[dict]:
    return app.db.all("SELECT message_id, content, meta FROM messages WHERE role='assistant' ORDER BY created_at, rowid")


def meta_of(app, mid: str) -> dict:
    return json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"] or "{}")


def host_of(app, kind: str) -> str:
    rows = app.db.all("SELECT message_id FROM presentations WHERE kind=?", (kind,))
    assert len(rows) == 1, rows
    return rows[0]["message_id"]


def pres_events(app) -> list[dict]:
    return [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == "delta.presentation"]


async def test_long_body_keeps_its_card_in_the_same_message(app, fake_llm):
    """① 长正文 + 1 张卡：卡和 token 在同一条消息上（不会被兜底扫到后面那条没 token 的消息）。"""
    fake_llm.push(tool_call("widget.letter", title="车次", points=["一", "二"]),
                  lambda m, r, t: {"text": "往返票都查好了，去程挑了 G969。\n\n" + tokens(m)[-1],
                                   "tool_calls": [("todo.write", {"items": BLOCKED})]},
                  "返程要不要改？")
    await app.agent.run_turn("查票", session_id="main")
    body = [r for r in assistant_rows(app) if "[[widget:" in (r["content"] or "")]
    assert len(body) == 1  # 只有这一条正文里写了 token
    letter = host_of(app, "letter")
    assert letter == body[0]["message_id"]  # 卡挂在含 token 的那条上
    assert meta_of(app, letter).get("card_host")  # 这条被标成「承载卡的消息」（SQLite 里是 1）
    assert [p["kind"] for p in app.presentations.for_message(letter)] == ["letter"]
    assert app.presentations.for_message(assistant_rows(app)[-1]["message_id"]) == []  # 最后那条没有卡
    assert pres_events(app)[0]["host_message_id"] == letter  # 推给端上的事件也指向这条


async def test_long_body_two_cards_letter_and_option_do_not_cross(app, fake_llm):
    """② 长正文 + 2 张卡（letter 与 option 各一）：各归各条，不串条，inline 与 attached_to 对得上。"""
    fake_llm.push(tool_call("widget.letter", title="车次", points=["一", "二"]),
                  lambda m, r, t: {"text": "往返票都查好了。\n\n" + tokens(m)[-1],
                                   "tool_calls": [("widget.options", {"options": ["返程订 G324", "返程订 D966"]})]},
                  lambda m, r, t: tokens(m)[-1])
    await app.agent.run_turn("查票", session_id="main")
    letter, option = host_of(app, "letter"), host_of(app, "option")
    assert letter != option
    body = [r for r in assistant_rows(app) if "[[widget:" in (r["content"] or "")]
    assert [r["message_id"] for r in body] == [letter, option]  # 正文那条挂 letter，最后那条挂 option
    assert "[[widget:" + app.presentations.for_message(letter)[0]["presentation_id"] + "]]" in body[0]["content"]
    assert app.presentations.for_message(letter)[0]["attached_to"] == letter
    assert [p["kind"] for p in app.presentations.for_message(option)] == ["option"]
    assert app.presentations.for_message(option)[0]["attached_to"] == option
    by = {e["kind"]: e for e in pres_events(app)}
    assert by["letter"]["inline"] is False and by["letter"]["attached_to"] == letter
    assert by["option"]["inline"] is True and by["option"]["attached_to"] == option


async def test_card_never_lands_on_the_segment_without_its_token(app, fake_llm):
    """③ 回复被切成两条（<message_break/>）：带 token 的第一条拿卡，没 token 的尾段和最后一步都不拿。"""
    fake_llm.push(tool_call("widget.letter", title="车次", points=["一", "二"]),
                  lambda m, r, t: {"text": "往返票都查好了。\n\n" + tokens(m)[-1] + "\n<message_break/>\n还想改哪趟？",
                                   "tool_calls": [("todo.write", {"items": BLOCKED})]},
                  "好，等你看完再说。")
    await app.agent.run_turn("查票", session_id="main")
    rows = assistant_rows(app)
    with_token = [r for r in rows if "[[widget:" in (r["content"] or "")]
    without = [r for r in rows if "[[widget:" not in (r["content"] or "") and (r["content"] or "").strip()]
    assert len(with_token) == 1 and len(without) == 2  # 尾段「还想改哪趟？」+ 最后一步
    assert host_of(app, "letter") == with_token[0]["message_id"]
    assert all(app.presentations.for_message(r["message_id"]) == [] for r in without)


async def test_two_tokens_in_one_message_bind_in_appearance_order(app, fake_llm):
    """同一条消息里两个 token：按正文出现顺序绑（这里 option 的 token 写在 letter 之前）。"""
    fake_llm.push(tool_call("widget.letter", title="车次", points=["一", "二"]),
                  tool_call("widget.options", options=["返程订 G324", "返程订 D966"]),
                  lambda m, r, t: "\n\n".join(reversed(tokens(m))))  # option 的 token 在前、letter 的在后
    await app.agent.run_turn("查票", session_id="main")
    mid = host_of(app, "letter")
    assert host_of(app, "option") == mid  # 同一张消息
    assert [e["kind"] for e in pres_events(app) if e["host_message_id"] == mid] == ["option", "letter"]  # 按出现顺序
    assert [p["kind"] for p in app.presentations.for_message(mid)] == ["letter", "option"]  # 读数时选项卡仍排最后
