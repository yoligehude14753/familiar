# 表情回应与引用回复（B:react-core，规格 pam-muse-ref/specs/agent-react-core.md §9）：policy 读取与热加载、prompt 拼装顺序、
# messages.react / message.reaction / chat.history、chat.react 的校验与闸门、end_turn、重复短句兜底、回流说明、引用与短标签、口味信号。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_reactions.py tests/test_design.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import os
import time

import pytest

from conftest import chat_rows, schema_names, streamed_text
from pam.entry import status_rpc
from pam.base import design
from pam import prompts
from pam.store.events import MESSAGE_REACTION
from pam.turn.reactions import ReplyTagFilter, extract_reply, label, normalize
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


@pytest.fixture(autouse=True)
def _restore_design_state():
    saved = dict(design._state)
    yield
    design._state.update(saved)


def override(app, text):
    d = app.cfg.data_dir / "design" / "policies"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "reactions.toml"
    f.write_text(text)
    st = f.stat()
    os.utime(f, (st.st_atime, st.st_mtime + 5 + time.time() % 1))


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def evs(app, s0, name):
    return [e["payload"] for e in app.bus.since(s0, limit=5000) if e["event"] == name]


def seed(app, *pairs, sid="main"):
    """[(role, text)] -> message_ids；时间递增。"""
    app.session_store.main_session_id()
    t, out = time.time() - 1000, []
    for i, (role, text) in enumerate(pairs):
        out.append(app.session_store.add_message(sid, role, text, created_at=t + i))
    return out


def chat_calls(fake):
    return [c for c in fake.calls if c["role"] == "chat"]


# ---------- policy / prompt / 注册表 ----------
def test_policy_defaults_prompt_order_and_registry(app):
    p = design.policy("reactions")
    assert p.get("assistant.level") == "normal" and p.get("assistant.min_user_turns_between.normal") is None and p.get("assistant.same_emoji_window") is None
    assert "🫶" in p.get("assistant.palette") and p.get("user.tray") == ["👍", "❤️", "😂", "😮", "😢", "🙏"]  # 托盘照 Muse 6 个
    for lay in ("user_chat", "side_chat"):
        b = prompts.LAYOUTS[lay]
        assert b.index("shared/formatting") < b.index("shared/reactions") < b.index("shared/soul")
    for lay in ("subagent", "scheduler_worker", "proactive_delivery", "pipeline_step"):
        assert "shared/reactions" not in prompts.LAYOUTS[lay]
    sysp = app.agent.prompt.build_system("main", "你好", None)
    assert "# 表情回应与引用" in sysp and "只用 🫶" in sysp and "👀 或 ✍️" in sysp and "{{" not in sysp
    whole = prompts.assemble("user_chat", {})
    head = lambda b: prompts.fill(prompts.load(f"blocks/{b}"), {}).strip()[:30]  # noqa: E731
    assert whole.index(head("shared/formatting")) < whole.index("# 表情回应与引用") < whole.index(head("shared/soul"))
    ids = {u["id"] for u in design.units()}
    assert {"reactions.policy", "reactions.guide", "reactions.notice", "reactions.quote_line", "reactions.doc"} <= ids
    assert design.check() == []


async def test_b12_level_off_hot_reload(app):
    from pam.base.tool_api import ToolContext

    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    app.session_store.main_session_id()
    names = lambda: schema_names(app.tools.openai_schemas(audience="chat", app=app, ctx=ctx))  # noqa: E731
    assert "chat.react" in names()
    override(app, '[assistant]\nlevel = "off"\n')
    assert "# 表情回应与引用" not in app.agent.prompt.build_system("main", "x", None) and "chat.react" not in names()
    override(app, '[assistant]\nlevel = "normal"\nsame_emoji_window = 0\n')
    assert "# 表情回应与引用" in app.agent.prompt.build_system("main", "x", None) and "chat.react" in names()


def test_b11_audiences(app):
    for aud in ("subagent", "worker", "delivery"):
        assert "chat.react" not in schema_names(app.tools.openai_schemas(audience=aud))
    t = app.tools.get("chat.react")
    assert t.silent and t.ends_turn_with_text and t.audiences == frozenset({"chat", "side"})


def test_normalize():
    assert normalize(" ❤️ ") == "❤️" and normalize("👍🏽") == "👍🏽" and normalize("✅") and normalize("‼️") and normalize("⁉️")
    for bad in ("ok", "👍" * 9, " ", "", "a👍", "👍 👍"):
        with pytest.raises(ValueError):
            normalize(bad)


# ---------- A 存储、RPC、事件、history ----------
async def test_a1_to_a5_messages_react(app):
    u, m1, t = seed(app, ("user", "提醒我交房租"), ("assistant", "好，明早九点提醒你交房租"), ("tool", "x"))
    hid = app.session_store.add_message("main", "user", "[后台更新]", meta={"hidden": True})
    r, s0 = rpc(app), app.bus.last_seq()
    out = await r.call("messages.react", {"message_id": m1, "emoji": "❤️"})
    assert {k: out[k] for k in ("message_id", "reactions")} == {"message_id": m1, "reactions": [{"by": "user", "emoji": "❤️", "tone": "red"}]}  # 另有 reaction_summary（test_client_fields.py）
    ev = evs(app, s0, MESSAGE_REACTION)
    assert len(ev) == 1 and ev[0]["message_role"] == "assistant" and ev[0]["by"] == "user" and ev[0]["emoji"] == "❤️"
    assert not evs(app, s0, "delta.message_start") and not evs(app, s0, "bot_message")  # 不开回合、不发通知
    h = await r.call("chat.history", {})
    assert [m["reactions"] for m in h["messages"] if m["message_id"] == m1] == [[{"by": "user", "emoji": "❤️", "tone": "red"}]]
    assert [m["reactions"] for m in h["messages"] if m["message_id"] == u] == [[]]
    s1 = app.bus.last_seq()
    await r.call("messages.react", {"message_id": m1, "emoji": "❤"})  # A2：无 FE0F 也算同一个
    assert not evs(app, s1, MESSAGE_REACTION)
    await r.call("messages.react", {"message_id": m1, "emoji": "😂"})
    out = await r.call("messages.react", {"message_id": m1, "emoji": None})
    assert out["reactions"] == [] and len(evs(app, s1, MESSAGE_REACTION)) == 2
    for bad in (f"{m1}:tools", t, hid, "msg_nope"):  # A4
        with pytest.raises(RpcError) as e:
            await r.call("messages.react", {"message_id": bad, "emoji": "👍"})
        assert e.value.code == "not_found"
    for bad in ("ok", "👍" * 9, " "):  # A5
        with pytest.raises(RpcError) as e:
            await r.call("messages.react", {"message_id": m1, "emoji": bad})
        assert e.value.code == "bad_request"
    assert app.db.one("SELECT COUNT(*) AS n FROM message_reactions WHERE message_id IN (?,?,?)", (t, hid, f"{m1}:tools"))["n"] == 0
    status_rpc.prime_relay(app)  # 不去探测模型 provider
    st = await r.call("core.status", {})
    assert st["features"]["reactions"] and st["reactions"]["tray"][0] == "👍" and st["reactions"]["tones"]["❤️"] == "red" and set(st["reactions"]["tones"]) == set(st["reactions"]["tray"])


async def test_a6_a7_a8_chat_stream_reply_to(app, fake_llm):
    u, m1 = seed(app, ("user", "预算多少"), ("assistant", "**预算** 3000 元 [[widget:opt_0123456789ab]]"))
    r = rpc(app)
    fake_llm.push("好，改成 5000。")
    out = await r.call("chat.stream", {"text": "这个呢", "reply_to": m1})
    assert out["reply_to_message_id"] is None
    await app.agent.turns.task("main")
    row = app.db.one("SELECT content, reply_target FROM messages WHERE message_id=?", (out["message_id"],))
    assert row == {"content": "这个呢", "reply_target": m1}
    h = await r.call("chat.history", {})
    mine = [m for m in h["messages"] if m["message_id"] == out["message_id"]][0]
    assert mine["text"] == "这个呢" and mine["reply_to"] == {"message_id": m1, "role": "assistant", "excerpt": "预算 3000 元"}
    sent = chat_calls(fake_llm)[-1]["messages"]
    assert any("[引用你之前说的：「预算 3000 元」]" in m["content"] and m["content"].endswith("这个呢") for m in sent if m["role"] == "user")
    other = app.session_store.new_session("side")
    om = app.session_store.add_message(other, "user", "别处的话")
    for p in ({"text": "x", "session_id": "main", "reply_to": om}, {"text": "x", "side": True, "reply_to": m1}):  # A7（不带 session_id 的通知回复另见下）
        with pytest.raises(RpcError) as e:
            await r.call("chat.stream", p)
        assert e.value.code == "bad_request"
    with app.db.write() as c:  # A8：被引的那条不在了
        c.execute("DELETE FROM messages WHERE message_id=?", (m1,))
    h = await r.call("chat.history", {})
    mine = [m for m in h["messages"] if m["message_id"] == out["message_id"]][0]
    assert mine["reply_to"] == {"message_id": m1, "role": None, "excerpt": "", "missing": True, "deleted": True}


async def test_a9_a10_b1_react_end_turn(app, fake_llm):
    s0 = app.bus.last_seq()
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "❤️", "end_turn": True})]})
    r = await app.agent.run_turn("谢谢！", session_id="main")
    assert r["status"] == "done" and len(chat_calls(fake_llm)) == 1 and r["text"] == ""
    start = [e for e in evs(app, s0, "delta.message_start") if e["role"] == "assistant"]
    assert "reply_to_message_id" in start[0] and "reply_to" not in start[0]
    assert not [e for e in app.bus.since(s0, limit=5000) if e["event"].startswith("delta.tool_")]
    ev = evs(app, s0, MESSAGE_REACTION)
    uid = app.db.one("SELECT message_id FROM messages WHERE role='user' AND content='谢谢！'")["message_id"]
    assert ev[0]["by"] == "assistant" and ev[0]["message_id"] == uid and ev[0]["message_role"] == "user"
    h = await rpc(app).call("chat.history", {})
    assert [m["role"] for m in h["messages"]] == ["user"]  # 没有助手气泡
    assert h["messages"][0]["reactions"] == [{"by": "assistant", "emoji": "❤️", "tone": "red"}]
    assert not [t for m in h["messages"] for t in m["tools"]]


async def test_b2_react_with_text_one_step(app, fake_llm):
    fake_llm.push({"text": "已经改到周五了。", "tool_calls": [("chat__react", {"emoji": "👍"})]})
    r = await app.agent.run_turn("改到周五吧", session_id="main")
    assert r["status"] == "done" and r["text"] == "已经改到周五了。" and len(chat_calls(fake_llm)) == 1


async def test_b3_b4_no_dup_filter_in_code(app, fake_llm, stream_frames):
    """M45：点了表情又写同义短句，代码不再按词表撤回（由提示词叫模型别写）；字照常落库。"""
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "👍"})]}, "好的👍")
    r = await app.agent.run_turn("明天十点开会", session_id="main")
    assert r["status"] == "done" and r["text"] == "好的👍"
    override(app, "[assistant]\nsame_emoji_window = 0\n[assistant.min_user_turns_between]\nnormal = 0\n")
    f1 = len(stream_frames)
    long = "好的，周五下午三点，地址我发你日历了"
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "👍"})]}, long)
    r = await app.agent.run_turn("周五下午三点见", session_id="main")
    assert r["text"] == long and streamed_text(stream_frames[f1:]) == long


async def test_b5_b6_b8_gates(app, fake_llm):
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "😂"})]}, "哈哈太好笑了，后来呢？")
    await app.agent.run_turn("我把盐当糖放了", session_id="main")
    assert app.db.one("SELECT COUNT(*) AS n FROM message_reactions WHERE by='assistant'")["n"] == 1
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "🎉"})]}, "那就重做一份吧。")
    r = await app.agent.run_turn("然后又放了一遍", session_id="main")  # R-10：紧接着下一条又点，程序不拦（以前要隔满 3 条）
    tool = [m for m in r["tool_calls"] if m["name"] == "chat.react"][0]
    assert tool["status"] == "ok" and json.loads(tool["content"]) == {"ok": True}
    assert r["text"] == "那就重做一份吧。" and app.db.one("SELECT COUNT(*) AS n FROM message_reactions WHERE by='assistant'")["n"] == 2
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "✍️"})]}, "好。")
    r = await app.agent.run_turn("嗯", session_id="main")  # 点了“收到”却没开工：放行但回合结束时撤回
    assert json.loads(r["tool_calls"][0]["content"]) == {"ok": True}
    assert app.db.one("SELECT COUNT(*) AS n FROM message_reactions WHERE by='assistant' AND emoji IS NOT NULL")["n"] == 2
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "👀"}), ("file.read", {"path": "SOUL.md"})]}, "比较完了：A 最好。")
    r = await app.agent.run_turn("帮我比较三款扫地机器人", session_id="main")  # B6：同一步在开工，ack 放行
    assert json.loads(r["tool_calls"][0]["content"]) == {"ok": True}
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "✍️"})]}, {"text": "", "tool_calls": [("file.read", {"path": "SOUL.md"})]}, "写好了。")
    r = await app.agent.run_turn("帮我写一份周报", session_id="main")  # 先单独点 ✍️、下一步才开工：照样算“收到”并留着
    assert json.loads(r["tool_calls"][0]["content"]) == {"ok": True}
    for t in ("再帮我查一下价格", "顺便整理成表"):  # 连着两轮都用 👀 当“收到”
        fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "👀"}), ("file.read", {"path": "SOUL.md"})]}, "好了。")
        r = await app.agent.run_turn(t, session_id="main")
        assert json.loads(r["tool_calls"][0]["content"]) == {"ok": True}
    override(app, "[assistant]\nsame_emoji_window = 2\n[assistant.min_user_turns_between]\nnormal = 3\n")  # 旧的线上覆盖还留着被删的键：不报错、也不起作用
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "😂"})]}, "然后呢")
    await app.agent.run_turn("哈哈", session_id="main")
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "😂"})]}, "你也太逗了")
    r = await app.agent.run_turn("笑死", session_id="main")  # R-10：连着用同一个表情，程序不拦
    assert json.loads(r["tool_calls"][0]["content"]) == {"ok": True}


async def test_ack_level_palette_and_voice(app, fake_llm):
    from pam.base.tool_api import ToolContext
    app.session_store.main_session_id()
    override(app, '[assistant]\nlevel = "ack"\n')
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "👍"})]}, "好。")
    r = await app.agent.run_turn("嗯", session_id="main")
    assert "error" in json.loads(r["tool_calls"][0]["content"])
    for t in ("查一下 A", "查一下 B", "查一下 C"):  # ack 档连续三次长任务都能点“收到”
        fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "👀"}), ("file.read", {"path": "SOUL.md"})]}, "好了。")
        r = await app.agent.run_turn(t, session_id="main")
        assert json.loads(r["tool_calls"][0]["content"]) == {"ok": True}
    override(app, '[assistant]\nlevel = "normal"\n')
    names = lambda o: schema_names(app.tools.openai_schemas(audience="chat", app=app, ctx=ToolContext(session_id="main", origin=o, turn_id=NO_TURN, allow=ALLOW_ALL)))  # noqa: E731
    assert "chat.react" in names("chat")


def test_excerpt_and_no_dup_guard(app):
    from pam.turn import reactions
    from pam.turn.reactions import excerpt
    for gone in ("is_dup", "dup_hold", "dup_core"):  # M45：点表情后同义短句不再由代码判断，改在 chat.react 的说明里写明
        assert not hasattr(reactions, gone), gone
    assert excerpt("1. 先买菜\n2) 再做饭", 50) == "先买菜 再做饭"


async def test_english_notice_and_quote(app, fake_llm):
    app.cfg.language = "en"
    u, m1 = seed(app, ("user", "remind me"), ("assistant", "I'll remind you at 9"))
    app.reactions.set(m1, "user", "❤️")
    note = app.reactions.pending_note("main")
    assert note.startswith("[Reaction]") and 'the user reacted ❤️' in note and "用户" not in note
    assert app.reactions.quote_line(m1) == '[Quoting what you said earlier: "I\'ll remind you at 9"]'
    assert app.reactions.quote_line(u) == '[Quoting what they said earlier: "remind me"]'


async def test_b7_b9_b10_validation(app, fake_llm):
    u1, a1, u2 = seed(app, ("user", "帮我订周五的餐厅"), ("assistant", "订哪家？"), ("user", "随便"))
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "🦄"})]}, "好。")
    r = await app.agent.run_turn("对了明天几度", session_id="main")
    c = json.loads(r["tool_calls"][0]["content"])
    assert "error" in c and "👍" in c["error"] and not app.db.one("SELECT 1 AS x FROM message_reactions")
    fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "🎉", "message_id": label(u1)})]}, "好。")
    await app.agent.run_turn("嗯", session_id="main")
    assert app.db.one("SELECT message_id FROM message_reactions WHERE by='assistant'")["message_id"] == u1
    for ref in (a1, "uffffff"):
        fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": "❤️", "message_id": ref})]}, "好。")
        r = await app.agent.run_turn("嗯嗯", session_id="main")
        assert "error" in json.loads(r["tool_calls"][0]["content"])
    assert not app.db.one("SELECT 1 AS x FROM message_reactions WHERE message_id=?", (a1,))


# ---------- C 回流与引用 ----------
async def test_c1_to_c4_notice(app, fake_llm):
    u, m1, m2 = seed(app, ("user", "提醒我"), ("assistant", "明早九点提醒你交房租"), ("assistant", "另一条"))
    r = rpc(app)
    await r.call("messages.react", {"message_id": m1, "emoji": "👍"})
    await r.call("messages.react", {"message_id": m1, "emoji": None})
    await r.call("messages.react", {"message_id": m1, "emoji": "👍"})  # C2：只剩一行
    await r.call("messages.react", {"message_id": u, "emoji": "😂"})  # C4：点在自己消息上不写
    await app.agent.run_turn("那周六呢", session_id="main")
    sent = chat_rows(chat_calls(fake_llm)[-1]["messages"])
    notes = [m["content"] for m in sent if m["content"].startswith("[表情回应]")]
    assert len(notes) == 1 and notes[0].count("\n- ") == 1 and "你那条“明早九点提醒你交房租”，用户点了 👍" in notes[0]
    i = [k for k, m in enumerate(sent) if m["content"].startswith("[表情回应]")][0]
    assert sent[i + 1]["content"].endswith("那周六呢")
    h = await r.call("chat.history", {})
    assert not [m for m in h["messages"] if "[表情回应]" in m["text"]]
    await app.agent.run_turn("还有呢", session_id="main")  # C3：没变化不再说
    assert sum(m["content"].startswith("[表情回应]") for m in chat_calls(fake_llm)[-1]["messages"]) == 1
    await r.call("messages.react", {"message_id": m1, "emoji": None})
    await app.agent.run_turn("再问", session_id="main")
    assert "用户撤回了 👍" in [m["content"] for m in chat_calls(fake_llm)[-1]["messages"] if m["content"].startswith("[表情回应]")][-1]


async def test_c4_reaction_during_reply_waits(app, fake_llm):
    (m1,) = seed(app, ("assistant", "上一条"))[-1:]

    async def hook(_):
        await rpc(app).call("messages.react", {"message_id": m1, "emoji": "❤️"})
        fake_llm.hook = None

    fake_llm.hook = hook
    await app.agent.run_turn("你好", session_id="main")
    assert not any(m["content"].startswith("[表情回应]") for m in chat_calls(fake_llm)[0]["messages"])
    await app.agent.run_turn("在吗", session_id="main")
    assert any("用户点了 ❤️" in m["content"] for m in chat_calls(fake_llm)[-1]["messages"])


async def test_c8_c9_assistant_quote_and_label_strip(app, fake_llm, stream_frames):
    u1, = seed(app, ("user", "帮我订周五的餐厅"))
    s0 = app.bus.last_seq()
    fake_llm.push(f"[[reply:{label(u1)}]]\n餐厅订好了，[{label(u1)}] 周五七点。")
    r = await app.agent.run_turn("对了明天几度", session_id="main")
    sent = chat_calls(fake_llm)[-1]["messages"]
    assert any(m["content"].startswith(f"[{label(u1)}]") for m in sent if m["role"] == "user")
    assert r["text"] == "餐厅订好了，周五七点。"
    streamed = streamed_text(stream_frames)
    assert streamed == "餐厅订好了，周五七点。"
    done = evs(app, s0, "delta.message_done")[-1]
    assert done["reply_to"]["message_id"] == u1 and done["reply_to"]["excerpt"] == "帮我订周五的餐厅"
    h = await rpc(app).call("chat.history", {})
    a = h["messages"][-1]
    assert a["reply_to"]["message_id"] == u1 and "reply" not in a["text"]
    assert "reply_to" not in [m for m in h["messages"] if m["text"] == "对了明天几度"][0]
    await app.agent.run_turn("好的", session_id="main")  # RC-QUOTE-9：给模型看的历史里标签放回段首
    assert any(m["content"].startswith(f"[[reply:{label(u1)}]]\n餐厅") for m in chat_calls(fake_llm)[-1]["messages"] if m["role"] == "assistant")


async def test_c8_bad_tag_dropped(app, fake_llm):
    fake_llm.push("[[reply:uabcdef]]\n照常回答。")
    r = await app.agent.run_turn("问", session_id="main")
    assert r["text"] == "照常回答。"
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE reply_target IS NOT NULL")


def test_reply_filter_streaming():
    src = "开头[[reply:u1a2b3c]]\n正文 [u3f9a2c] 那条记下了 [[widget:opt_0123456789ab]] [x] [[soul:happy]]"
    for size in (1, 2, 3, 5, 8):
        f, out = ReplyTagFilter({"u3f9a2c"}), ""
        for i in range(0, len(src + " [u00aa11]"), size):
            out += f.feed((src + " [u00aa11]")[i:i + size])
        out += f.flush()
        assert "[[reply" not in out and "[u3f9a2c]" not in out and "[[widget:opt_0123456789ab]]" in out and "[x]" in out and "[[soul:happy]]" in out
        assert "[u00aa11]" in out  # 没给过模型的标签形状原样保留（RC-QUOTE-8 不误伤）
    assert extract_reply("[[reply:u1a2b3c]]\n好的") == ("好的", ["u1a2b3c"])
    assert extract_reply("好的 [[reply:u1a2b3c]] 就这样") == ("好的  就这样", [])  # 不在段首单独一行：剥掉但不算引用（RC-QUOTE-6）
    assert extract_reply("颜色 [u1a2b3c] 不动", {"u999999"})[0] == "颜色 [u1a2b3c] 不动"


async def test_no_frequency_gate_per_session(app, fake_llm):
    """R-10：两次点表情之间不设间隔、不设同表情冷却，点不点由模型定；主聊天和旁聊都一样。"""
    def react(e):
        fake_llm.push({"text": "", "tool_calls": [("chat__react", {"emoji": e})]}, "后来怎么样了？")
    got = []
    for i, e in enumerate(["😂", "🎉", "🎉", "❤️"]):
        react(e)
        r = await app.agent.run_turn(f"第{i + 1}条", session_id="main")
        got.append(json.loads(r["tool_calls"][0]["content"]).get("ok", False))
    assert got == [True] * 4
    side = app.session_store.new_session("side")
    react("❤️")
    r = await app.agent.run_turn("旁聊里说", session_id=side)
    assert json.loads(r["tool_calls"][0]["content"]) == {"ok": True}


async def test_attachment_only_and_held_segment(app, fake_llm):
    u = seed(app, ("user", "x"))[0]
    with app.db.write() as c:  # 只发了图的用户消息
        c.execute("UPDATE messages SET content='', meta=? WHERE message_id=?", (json.dumps({"attachments": [{"file_id": "f_cat", "name": "猫.jpg", "mime": "image/jpeg", "size": 1, "kind": "image"}]}), u))
    r = rpc(app)
    out = await r.call("messages.react", {"message_id": u, "emoji": "❤️"})
    assert out["reactions"] == [{"by": "user", "emoji": "❤️", "tone": "red"}]
    s = await r.call("chat.stream", {"text": "这张怎么样", "reply_to": u})
    await asyncio.sleep(0.3)
    h = await r.call("chat.history", {})
    assert [m for m in h["messages"] if m["message_id"] == s["message_id"]][0]["reply_to"]["excerpt"] == "猫.jpg"
    app.reactions.hold("msg_pending")  # 分条回复的前几段：等入库再点
    t = asyncio.ensure_future(r.call("messages.react", {"message_id": "msg_pending", "emoji": "👍"}))
    await asyncio.sleep(0.05)
    assert not t.done()
    app.session_store.add_message("main", "assistant", "第一段", message_id="msg_pending")
    app.reactions.release("msg_pending")
    assert (await t)["reactions"] == [{"by": "user", "emoji": "👍", "tone": "yellow"}]


async def test_notification_reply_other_session_and_feed_no_notice(app, fake_llm):
    side = app.session_store.new_session("side")
    om = app.session_store.add_message(side, "assistant", "旁聊里的话")
    r = rpc(app)
    s = await r.call("chat.stream", {"text": "回通知", "reply_to": om})  # 不带 session_id：进主聊天、不带引用
    assert s["session_id"] == app.session_store.main_session_id()
    await asyncio.sleep(0.3)
    assert not app.db.one("SELECT reply_target FROM messages WHERE message_id=?", (s["message_id"],))["reply_target"]
    feed = app.session_store.new_session("feed")
    fm = app.session_store.add_message(feed, "assistant", "这条动态")
    await r.call("messages.react", {"message_id": fm, "emoji": "👍"})
    assert app.reactions.pending_note(feed) is None


# ---------- E 口味信号 ----------
async def test_e1_e2_taste(app):
    _, a1, a2 = seed(app, ("user", "x"), ("assistant", "推荐你去看海"), ("assistant", "今天下雨"))
    side = app.session_store.new_session("side")
    (a3,) = seed(app, ("assistant", "旁聊回复"), sid=side)
    a4 = seed(app, ("assistant", "撤回的"))[0]
    r = rpc(app)
    wm0 = app.ideas._signal_watermark()
    for mid, e in ((a1, "❤️"), (a2, "😢"), (a3, "👍"), (a4, "👍")):
        await r.call("messages.react", {"message_id": mid, "emoji": e})
    await r.call("messages.react", {"message_id": a4, "emoji": None})
    ev = app.reactions.taste_evidence()
    assert {(x["emoji"], x["excerpt"]) for x in ev} == {("❤️", "推荐你去看海"), ("😢", "今天下雨")}
    assert len(app.reactions.taste_evidence(include_side=True)) == 3
    assert app.ideas._signal_watermark() > wm0
    rr = app.ideas.research()["research_chat_reactions"]
    assert "❤️" in rr and "推荐你去看海" in rr  # 行文由 ideas 定


# ---------- 审查 r3 ----------
def test_picker_emojis_all_normalize():
    """两端完整选择器里的每个表情 Core 都收（‼️ ⁉️ 曾被拒）。"""
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "web/src/lib/reactions.ts").read_text()
    body = src.split("EMOJI-DATA-START")[1].split("EMOJI-DATA-END")[0]
    found = [e for chunk in re.findall(r"split\('([^']*)'\)", body) for e in re.findall("[^\ufe0f][\ufe0f]?", chunk)]
    assert len(found) > 300
    for e in found:
        normalize(e)


async def test_same_step_react_and_text_both_kept(app, fake_llm):
    """M45：同一步点 👍 又写“好的👍”，代码不撤回（原 RC-TOOL-9 的词表撤回已删）。"""
    fake_llm.push({"text": "好的👍", "tool_calls": [("chat__react", {"emoji": "👍"})]})
    r = await app.agent.run_turn("明天十点开会", session_id="main")
    assert r["status"] == "done" and r["text"] == "好的👍"
    assert app.db.one("SELECT 1 AS x FROM messages WHERE role='assistant' AND content!=''")


async def test_quotes_batch_and_deleted_flag(app):
    u1, a1, u2 = seed(app, ("user", "第一句"), ("assistant", "回第一句"), ("user", "第二句"))
    with app.db.write() as c:
        c.execute("UPDATE messages SET meta=? WHERE message_id=?", (json.dumps({"hidden": True}), a1))
    q = app.reactions.quotes([u1, a1, "msg_gone", None, u1])
    assert q[u1]["excerpt"] == "第一句" and not q[u1].get("missing")
    assert q[a1]["missing"] and "deleted" not in q[a1]
    assert q["msg_gone"]["missing"] and q["msg_gone"]["deleted"]
