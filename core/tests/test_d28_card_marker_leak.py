# D28：回复正文里**绝不许**出现未渲染的卡片标记原文。
# 真机 A/B 两轮（device-user-story.md:7,13；截图 story-02-answer.png / story-B-02-answer.png）末尾直接漏出 `[[widget:options]]`。
# 机制：presentations.TOKEN 只认 `[a-z]+_[0-9a-f]{12}` 的 id；模型照提示里的占位写法写 `[[widget:options]]` 时它既挂不上卡，
# 端上 Markdown.kt:77 的正则也认不出（`(wgt|pres|card)_` 前缀不匹配）⇒ 整段标记原样渲染给用户。
# 修法：回复入库前的兜底 `Agent._enforce` 先过 strip_card_markers —— 认不出的整段剥掉并留一条 warn；合法 token 一个字不动。
# 跑：uv run pytest tests/test_d28_card_marker_leak.py -q
import json
import logging

from conftest import tool_call
from pam.chat.presentations import strip_card_markers, token


def assistant_rows(app) -> list[dict]:
    return app.db.all("SELECT message_id, content FROM messages WHERE role='assistant' ORDER BY created_at, rowid")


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


# ---------- 正例：真机上那条泄漏的原样形状 ----------

async def test_unparsable_widget_marker_never_reaches_the_user(app, fake_llm, caplog):
    """真机 A 轮/ B 轮同一个形状：正文末尾 `[[widget:options]]` → 用户读到的正文里没有裸标记，正文其余部分逐字留着。"""
    fake_llm.push("最近的一场取不到内容，卡在两处：设备打错了、转写还没出来。\n\n[[widget:options]]")
    with caplog.at_level(logging.WARNING):
        await app.agent.run_turn("把我手机里的会议录音整理一下，先拿最近的一场", session_id="main")
    rows = assistant_rows(app)
    assert rows
    for r in rows:  # 一条都不许带标记（含中间几步、补写的段）
        assert "[[widget:" not in (r["content"] or ""), r["content"]
        assert "[[" not in (r["content"] or ""), r["content"]
    assert any("最近的一场取不到内容" in (r["content"] or "") for r in rows)  # 只剥标记，正文不动
    assert any("unparsable card marker" in x.getMessage() and "[[widget:options]]" in x.getMessage() for x in caplog.records)


# ---------- 反例：合法 token 必须留着（挂卡靠它认领），不能被这条兜底顺手剥掉 ----------

async def test_valid_token_is_kept_and_its_card_still_binds(app, fake_llm):
    """合法 token（`[[widget:wgt_…]]`）不进剥离名单：正文里留着，卡照样认领到这条消息上。"""
    fake_llm.push(tool_call("widget.letter", title="车次", points=["一", "二"]),
                  lambda m, r, t: {"text": "往返票都查好了。" + tokens(m)[-1]})
    await app.agent.run_turn("查票", session_id="main")
    body = [r for r in assistant_rows(app) if "[[widget:" in (r["content"] or "")]
    assert len(body) == 1  # 合法 token 原样保留
    mid = body[0]["message_id"]
    assert [p["kind"] for p in app.presentations.for_message(mid)] == ["letter"]  # 卡没丢


# ---------- 反例：没有标记的正文逐字不动（不 rstrip、不改写） ----------

def test_strip_card_markers_leaves_clean_text_untouched():
    assert strip_card_markers("") == ""
    assert strip_card_markers("都办完了。") == "都办完了。"
    assert strip_card_markers("正文  \n\n") == "正文  \n\n"  # 没标记：连尾空白都不动
    assert strip_card_markers("看 [这里](https://example.com) 和 `a[0]`") == "看 [这里](https://example.com) 和 `a[0]`"


def test_strip_card_markers_edges():
    tok = token("wgt_0123456789ab")
    assert strip_card_markers("A " + tok) == "A " + tok  # 合法 token 不走
    assert strip_card_markers("A[[hatch_widget:wgt_x]]B") == "AB"  # hatch_ 旧写法
    assert strip_card_markers("A[[widget：我要选一个]]B") == "AB"  # 全角冒号
    assert strip_card_markers("A[[widget:wgt_bad_hex]]B") == "AB"  # id 形状像、不合 TOKEN
    assert strip_card_markers("[[widget:options]]") == ""  # 整条正文只有标记 → 空正文，不留空白气泡
