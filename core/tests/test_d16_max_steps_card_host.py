# D16：撞到 max_steps 上限时那张收尾卡走的是**另一套**出口（直接 attach_outputs），既不打 meta.card_host、也不认领正文 token
# （merge-card.md:10 的残留观察）。修法：与正常收尾同一个出口 _attach_segments，不复制一份。
# 这两条钉住：① max_steps 收尾的卡挂在**写了它 token 的那条正文**上，且那条带 card_host；② 同一轮别的消息一条都不带 card_host。
# 跑：uv run pytest tests/test_d16_max_steps_card_host.py -q
import json

from conftest import tool_call


def tokens(messages) -> list[str]:
    """模型看到的本轮工具结果里的 embed_token，按出现顺序。"""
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


def meta_of(app, mid: str) -> dict:
    return json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"] or "{}")


def content_of(app, mid: str) -> str:
    return (app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] or "")


async def _max_steps_turn_with_a_card(app, fake_llm):
    """一步建卡 → 一步把 token 写进正文并继续调工具 → 第三步撞上限收尾（收尾那条正文里没有 token）。"""
    app.cfg.max_steps = 3
    fake_llm.push(tool_call("widget.letter", title="车次", points=["一", "二"]),
                  lambda m, r, t: {"text": "往返票都查好了。" + tokens(m)[-1], "tool_calls": [("cron.list", {})]},
                  tool_call("cron.list"))
    return await app.agent.run_turn("查票", session_id="main")


async def test_max_steps_tail_card_goes_through_card_host(app, fake_llm):
    """正例：步数用完收尾时，卡仍挂在写了 token 的那条消息上，并标 meta.card_host（旧路径两条都不成立）。"""
    r = await _max_steps_turn_with_a_card(app, fake_llm)
    assert r["status"] == "max_steps"
    row = app.db.one("SELECT message_id FROM presentations WHERE kind='letter'")
    assert row and row["message_id"], "卡没挂上"
    host = row["message_id"]
    assert "[[widget:" in content_of(app, host)  # 认领：挂在写了它 token 的那条，不是收尾那条空正文
    assert meta_of(app, host).get("card_host")  # 收尾卡也打 card_host
    ev = [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == "delta.presentation"]
    assert ev and ev[-1]["host_message_id"] == host  # 推给端上的事件也指向这条


async def test_card_host_only_marks_the_hosting_message(app, fake_llm):
    """反例：只有承载卡的那条带 card_host，同一轮收尾那条（没卡）一条都不带。"""
    r = await _max_steps_turn_with_a_card(app, fake_llm)
    assert r["status"] == "max_steps"
    host = app.db.one("SELECT message_id FROM presentations WHERE kind='letter'")["message_id"]
    rows = app.db.all("SELECT message_id FROM messages WHERE role='assistant' ORDER BY created_at, rowid")
    marked = [x["message_id"] for x in rows if meta_of(app, x["message_id"]).get("card_host")]
    assert marked == [host] and rows[-1]["message_id"] != host
