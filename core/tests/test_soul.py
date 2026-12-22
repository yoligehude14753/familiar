# soul 状态引擎（B:soul-engine，规格 pam-muse-ref/specs/agent-soul-engine.md §10）：policy 读取与热加载、prompt 拼装顺序、
# 标签解析与流式剥离、生命周期 / 回复情绪 / avatar.set_state / 表情回应 / 困倦 / 快照与补推跳过。时钟注入，不睡真时间。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_soul.py tests/test_design.py
from __future__ import annotations

import json
import re
from datetime import datetime

import pytest

from conftest import modules_on, schema_names, streamed_text, tool_call
from pam.base import design
from pam import prompts
from pam.store.events import MESSAGE_REACTION, SOUL_STATE
from pam.chat.soul import SoulTagFilter, extract_tag, norm_emoji

_mods = modules_on("companion")  # 这里测陪伴与成长开着时的形象情绪


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def adv(self, ms):
        self.t += ms / 1000


@pytest.fixture
def clk(app):
    c = Clock()
    app.soul.clock = c
    app.soul.last_activity = c.t
    for s in app.soul.slots.values():
        s.last_action_at = -1e18
    return c


@pytest.fixture(autouse=True)
def _restore_design_state():
    saved = dict(design._state)
    yield
    design._state.update(saved)


def states(app, after=0, sid=None):
    out = [e["payload"] for e in app.bus.since(after, limit=5000) if e["event"] == SOUL_STATE]
    return [p for p in out if sid is None or p["session_id"] == sid]


def seq(app):
    return app.bus.last_seq()


def moods(rows):
    return [p["mood"] + (f"+{p['action']}" if p.get("action") else "") for p in rows]


def step(app, clk, ms, n=1):
    for _ in range(n):
        clk.adv(ms)
        app.soul.tick()


def ev(app, _event, **p):
    app.bus.emit(_event, p)


def override(app, text):
    d = app.cfg.data_dir / "design" / "policies"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "soul.toml"
    f.write_text(text)
    import os
    import time as _t
    st = f.stat()
    os.utime(f, (st.st_atime, st.st_mtime + 5 + _t.time() % 1))


# ---------- policy / prompt / 注册表 ----------
def test_policy_defaults_and_registry(app):
    p = design.policy("soul")
    assert p.get("lifecycle.debounce_ms", 0) == 700 and p.get("lifecycle.error_ttl_ms", 0) == 2500
    assert p.get("affect.mood.happy.ttl_ms", 0) == 6000 and p.get("intensity.max", 0.0) == 0.85
    assert p.get("reaction.map", {})["🎉"]["mood"] == "excited"
    ids = {u["id"] for u in design.registry() if u["id"].startswith("soul.")}
    assert ids == {"soul.policy", "soul.expression", "soul.tag_reminder", "soul.doc"}
    assert all(u.get("source") not in (None, "", "unknown") for u in design.registry() if u["id"].startswith("soul."))
    assert design.check() == []


def test_prompt_order_and_moods(app, fake_llm):
    for lay in ("user_chat", "side_chat"):
        b = prompts.blocks_of(lay)
        assert b.index("shared/soul") == b.index("shared/reactions") + 1 and b.index("shared/formatting") < b.index("shared/reactions")  # reactions.guide 紧挨在形象之前（B:react-core §6.1）
    pd = prompts.blocks_of("proactive_delivery")  # 陪伴层 §2：主动消息也带 soul 标签，块在“怎么说”之前
    assert pd.index("shared/formatting") < pd.index("shared/soul") < pd.index("proactive_delivery/handoff") and "shared/soul" not in prompts.blocks_of("subagent")
    sys_ = app.agent.prompt.build_system("main", "", None)
    i_fmt, i_soul, i_td = sys_.index("# 格式"), sys_.index("# 你的形象"), sys_.index("# 本轮指令")
    assert i_fmt < i_soul < i_td
    assert "happy、excited、surprised、concerned、sad、proud、playful" in sys_[i_soul:i_td]
    assert sys_.rstrip().count("[[soul:情绪]]") >= 2  # 块里一次、本轮指令末尾一次


def test_policy_override_changes_prompt_and_tag(app, fake_llm, clk):
    override(app, 'prompt = { tag_reminder = false }\n[affect]\nallowed = ["happy"]\n')
    sys_ = app.agent.prompt.build_system("main", "", None)
    assert "可选的情绪：happy。" in sys_ and "# 本轮指令" in sys_ and sys_.split("# 本轮指令")[1].count("[[soul:") == 0
    assert extract_tag("嗯\n[[soul:sad]]") == ("嗯", None)  # H2：sad 被当没写
    assert extract_tag("嗯\n[[soul:happy]]") == ("嗯", "happy")


def test_bad_type_falls_back(app, clk):
    override(app, '[lifecycle]\ndebounce_ms = "fast"\n')
    assert design.policy("soul").get("lifecycle.debounce_ms", 700) == 700


# ---------- 标签 ----------
def test_extract_tag_rules():
    assert extract_tag("好\n[[soul:Happy ]]") == ("好", "happy")  # B6
    assert extract_tag("x [[soul:angry]]") == ("x", None)  # B7
    assert extract_tag("[[soul:sad]]中间\n\n\n[[soul:happy]]") == ("中间", "happy")  # B8
    assert extract_tag("没有标签 [[widget:w1]]") == ("没有标签 [[widget:w1]]", None)


@pytest.mark.parametrize("chunks", [["好消息！\n[[so", "ul:happy]]"], ["好消息！\n[", "[soul:happy", "]", "]"], ["好消息！\n[[soul:happy]]"]])
def test_stream_filter_splits(chunks):
    f = SoulTagFilter()
    out = "".join(f.feed(c) for c in chunks) + f.flush()
    assert out == "好消息！\n" and "[[" not in out  # B9


def test_stream_filter_passes_other_brackets():
    f = SoulTagFilter()
    out = "".join(f.feed(c) for c in ["看 [[wid", "get:w1]] 和 [链接](u) [", "x]"]) + f.flush()
    assert out == "看 [[widget:w1]] 和 [链接](u) [x]"
    f = SoulTagFilter()
    assert f.feed("末尾 [[soul:hap") + f.flush() == "末尾 "


def test_norm_emoji():
    assert norm_emoji("❤️") == norm_emoji("❤") and norm_emoji("👍🏽") == "👍"


# ---------- A 生命周期 ----------
def test_a1_a2_a3_lifecycle_and_debounce(app, clk):
    s0 = seq(app)
    app.soul.typing("main", True)
    app.soul.turn_started("main", "chat")
    ev(app, "delta.tool_started", session_id="main", tool_call_id="c1", name="browser.search")
    step(app, clk, 800)
    ev(app, "delta.tool_completed", session_id="main", tool_call_id="c1", name="browser.search", status="ok")
    step(app, clk, 800)
    ev(app, "delta.turn_done", session_id="main", status="done")
    rows = states(app, s0)
    assert moods(rows) == ["listening", "thinking", "working+type", "thinking", "idle"]  # A1
    assert rows[2]["emoji"] == "🌐" and rows[2]["ttl_ms"] == 0 and rows[0]["source"] == "lifecycle"
    # A3：工具 200 ms 就回来，working 不出现
    s1 = seq(app)
    app.soul.turn_started("main", "chat")
    ev(app, "delta.tool_started", session_id="main", tool_call_id="c2", name="pam.memory_search")
    step(app, clk, 200)
    ev(app, "delta.tool_completed", session_id="main", tool_call_id="c2", name="pam.memory_search", status="ok")
    step(app, clk, 800, 2)
    ev(app, "delta.turn_done", session_id="main", status="done")
    assert moods(states(app, s1)) == ["thinking", "idle"]
    # A2：敲了几个字没发送
    s2 = seq(app)
    app.soul.typing("main", True)
    app.soul.typing("main", False)
    step(app, clk, 900)
    assert moods(states(app, s2)) == ["listening", "idle"]
    s3 = seq(app)
    app.soul.typing("main", True)
    step(app, clk, 3000)
    step(app, clk, 3100)
    assert moods(states(app, s3)) == ["listening", "idle"]  # 6 s 没 ping


async def test_a4_a5_cancel_and_error(app, fake_llm, clk):
    s0 = seq(app)

    async def boom(msgs):
        raise RuntimeError("模型挂了")

    fake_llm.hook = boom
    r = await app.agent.run_turn("你好", session_id="main")
    assert r["status"] == "error"
    rows = states(app, s0)
    assert moods(rows) == ["thinking", "concerned"] and rows[1]["ttl_ms"] == 2500 and rows[1]["next"] == "idle"  # A5
    assert rows[1]["intensity"] == 0.4
    step(app, clk, 2600)
    s1 = seq(app)
    app.soul.turn_started("main", "chat")
    ev(app, "delta.turn_done", session_id="main", status="cancelled")
    assert moods(states(app, s1)) == ["thinking", "idle"]  # A4：不担心


def test_a6_approval(app, clk):
    s0 = seq(app)
    app.soul.turn_started("main", "chat")
    ev(app, "delta.tool_started", session_id="main", tool_call_id="c1", name="message.use")
    step(app, clk, 800)
    ev(app, "approval.requested", approval_id="ap1", session_id="main", tool="message.use")
    ev(app, "approval.decided", approval_id="ap1", decision="allow_once")
    ev(app, "delta.tool_completed", session_id="main", tool_call_id="c1", name="message.use", status="ok")
    step(app, clk, 800)
    ev(app, "delta.turn_done", session_id="main", status="done")
    rows = states(app, s0)
    assert moods(rows) == ["thinking", "working", "listening+tilt", "working", "thinking", "idle"]
    assert rows[2]["reason"] == "message.use"


def test_a7_a8_background_turns(app, clk):
    s0 = seq(app)
    app.soul.turn_started("main", "proactive")
    ev(app, "delta.tool_started", session_id="main", tool_call_id="c1", name="browser.search")
    step(app, clk, 800)
    ev(app, "delta.turn_done", session_id="main", status="nothing_to_do")
    assert states(app, s0) == []  # A8
    app.soul.turn_started("ses_t", "schedule")
    ev(app, "delta.turn_done", session_id="ses_t", status="done")
    assert states(app, s0) == []
    app.session_store.post_agent_message("main", "定时任务结果", meta={"source": "task", "job_id": "j1", "task_title": "早报"})
    rows = states(app, s0)
    assert moods(rows) == ["idle+wave"] and rows[0]["ttl_ms"] == 3000 and rows[0]["source"] == "delivery"  # A7


def test_background_delivery_does_not_finish_the_active_chat(app, clk):
    app.soul.turn_started("main", "chat")
    ev(app, "delta.tool_started", session_id="main", tool_call_id="c1", name="browser.search")
    step(app, clk, 800)
    mark = seq(app)
    app.session_store.post_agent_message("main", "定时任务结果", meta={"source": "task"})
    assert moods(states(app, mark)) == ["working+wave"]
    assert app.soul.snapshot()["states"][0]["mood"] == "working"
    ev(app, "delta.tool_completed", session_id="main", tool_call_id="c1", name="browser.search", status="ok")
    step(app, clk, 800)
    assert app.soul.snapshot()["states"][0]["mood"] == "thinking"
    ev(app, "delta.turn_done", session_id="main", origin="chat", status="done")
    assert app.soul.snapshot()["states"][0]["mood"] == "idle"


async def test_a5_visible_turn_through_agent_has_no_tag_leak(app, fake_llm, clk, stream_frames):
    s0 = seq(app)
    fake_llm.push("恭喜你！这份 offer 来得不容易。\n[[soul:excited]]")
    r = await app.agent.run_turn("我拿到 offer 了！！", session_id="main")
    assert r["status"] == "done" and r["text"] == "恭喜你！这份 offer 来得不容易。"
    evs = app.bus.since(s0, limit=5000)
    txt = streamed_text(stream_frames)
    assert txt.strip() == "恭喜你！这份 offer 来得不容易。"  # B1 / G1
    assert all("[[soul" not in json.dumps(e["payload"], ensure_ascii=False) for e in evs if e["event"] != SOUL_STATE)
    row = app.db.one("SELECT content, meta FROM messages WHERE session_id='main' AND role='assistant' ORDER BY created_at DESC LIMIT 1")
    assert "[[soul" not in row["content"] and json.loads(row["meta"])["soul"] == "excited"
    rows = states(app, s0)
    assert moods(rows) == ["thinking", "excited+sparkle"] and rows[-1]["ttl_ms"] == 6000 and rows[-1]["source"] == "reply"
    assert rows[-1]["intensity"] == 0.8 and rows[-1]["next"] == "idle"


# ---------- B 回复情绪 ----------
def _reply(app, mood, status="done"):
    app.soul.turn_started("main", "chat")
    app.soul.reply_mood("main", mood)
    ev(app, "delta.turn_done", session_id="main", status=status)


def test_b4_b7_b10_reply_mood(app, clk):
    s0 = seq(app)
    _reply(app, None)
    assert moods(states(app, s0)) == ["thinking", "idle"]  # B4
    step(app, clk, 7000)
    s1 = seq(app)
    _reply(app, "angry")
    assert moods(states(app, s1)) == ["thinking", "idle"]  # B7：不认识的当没写
    step(app, clk, 7000)
    s2 = seq(app)
    _reply(app, "happy")
    step(app, clk, 7000)
    _reply(app, "happy")
    rows = [p for p in states(app, s2) if p["mood"] == "happy"]
    assert [p.get("action", "") for p in rows] == ["bounce", ""]  # B10：60 s 内重复只续 ttl
    assert rows[1]["ttl_ms"] == 6000


def test_no_mood_guess_from_user_words(app, clk):
    """R-05：模型没标情绪就是没有情绪，程序不按他的话查表猜；旧覆盖里留着词表不报错、也不起作用。"""
    override(app, '[affect.fallback_lexicon]\nenabled = true\nsleepy_ttl_ms = 6000\n[affect.fallback_lexicon.keywords.zh]\nhappy = ["谢谢"]\nsleepy = ["晚安"]\n')
    app.soul.turn_started("main", "chat")
    for text in ("今天下雨", "谢谢你", "哈哈哈", "太好了！", "糟了", "晚安", "谢谢，不用了"):
        app.soul.reply_mood("main", None, text)
        assert app.soul.slot("main").turn_mood is None, text
    app.soul.reply_mood("main", "happy", "谢谢")
    assert app.soul.slot("main").turn_mood == "happy"  # 模型标的照用
    app.soul.reply_mood("main", "idle", "谢谢")
    assert app.soul.slot("main").turn_mood is None
    assert extract_tag("好的\n[[soul:idle]]") == ("好的", "idle") and extract_tag("咦\n[[soul:curious]]")[1] == "surprised"
    s0 = seq(app)
    app.soul.reply_mood("main", None, "晚安")
    ev(app, "delta.turn_done", session_id="main", status="done")
    assert not [r for r in states(app, s0) if r["mood"] == "sleepy" or r["source"] == "reply"]


def test_h1_override_mood_hot(app, clk):
    override(app, '[affect.mood]\nhappy = { intensity = 0.6, ttl_ms = 2000, actions = ["nod"] }\n')
    s0 = seq(app)
    _reply(app, "happy")
    row = states(app, s0)[-1]
    assert row["mood"] == "happy" and row["ttl_ms"] == 2000 and row["action"] == "nod"


# ---------- C 表情回应 ----------
def _amsg(app, text="好的"):
    return app.session_store.add_message("main", "assistant", text)


def test_c1_c2_c6_reactions_idle(app, clk):
    m = _amsg(app)
    s0 = seq(app)
    ev(app, MESSAGE_REACTION, session_id="main", message_id=m, by="user", emoji="❤️")
    r = states(app, s0)[-1]
    assert (r["mood"], r["action"], r["emoji"], r["ttl_ms"], r["source"]) == ("happy", "bounce", "❤️", 6000, "reaction")  # C1
    step(app, clk, 7000)
    s1 = seq(app)
    ev(app, MESSAGE_REACTION, session_id="main", message_id=m, by="user", emoji="😂")
    assert moods(states(app, s1)) == ["playful+bounce"]  # C2
    step(app, clk, 7000)
    s2 = seq(app)
    ev(app, MESSAGE_REACTION, session_id="main", message_id=m, by="user", emoji="🦄")
    r = states(app, s2)[-1]
    assert (r["mood"], r["action"], r["emoji"]) == ("idle", "nod", "🦄")  # C6：mood 不变
    assert app.session_store.history("main")  # 不开新回合
    assert not app.agent.busy("main")


def test_c3_reaction_while_replying(app, clk):
    m = _amsg(app)
    app.soul.turn_started("main", "chat")
    s0 = seq(app)
    ev(app, MESSAGE_REACTION, session_id="main", message_id=m, by="user", emoji="👍")
    r = states(app, s0)[-1]
    assert (r["mood"], r["action"], r["emoji"]) == ("thinking", "nod", "👍")
    assert app.soul._view_now(app.soul.slot("main"))[0] == "thinking"


def test_c4_merge_burst(app, clk):
    m = _amsg(app)
    s0 = seq(app)
    for e in ("👍", "🎉", "❤️"):
        ev(app, MESSAGE_REACTION, session_id="main", message_id=m, by="user", emoji=e)
        step(app, clk, 300)
    step(app, clk, 600)
    assert moods(states(app, s0)) == ["happy+nod", "excited+sparkle"]


def test_c5_c7_reaction_targets(app, clk):
    u = app.session_store.add_message("main", "user", "我到家了")
    m = _amsg(app)
    s0 = seq(app)
    ev(app, MESSAGE_REACTION, session_id="main", message_id=m, by="user", emoji=None)
    ev(app, MESSAGE_REACTION, session_id="main", message_id=u, by="user", emoji="❤️")
    assert states(app, s0) == []  # C5
    ev(app, MESSAGE_REACTION, session_id="main", message_id=u, by="assistant", emoji="❤️")
    r = states(app, s0)[-1]
    assert (r["mood"], r["action"], r["source"]) == ("happy", "bounce", "reaction")  # C7


# ---------- D avatar.set_state ----------
async def test_d1_tool_overlay_holds_then_returns(app, clk):
    s0 = seq(app)
    app.soul.turn_started("main", "chat")
    ev(app, "delta.tool_started", session_id="main", tool_call_id="c1", name="browser.open")
    step(app, clk, 800)
    assert app.soul.tool_state("main", {"mood": "excited"}) == {"ok": True}
    ev(app, "delta.tool_completed", session_id="main", tool_call_id="c1", name="browser.open", status="ok")
    step(app, clk, 800)
    assert moods(states(app, s0)) == ["thinking", "working+type", "excited+sparkle"]  # 最短显示期内顺延
    step(app, clk, 800)
    rows = states(app, s0)
    assert moods(rows)[-1] == "thinking" and rows[2]["next"] == "working" and rows[2]["source"] == "tool"


def test_d3_d4_d5_tool_validation(app, clk):
    app.soul.turn_started("main", "chat")
    assert "系统" in app.soul.tool_state("main", {"mood": "working"})["error"]  # D3
    s0 = seq(app)
    assert app.soul.tool_state("main", {"mood": "happy", "intensity": 5, "ttl_ms": 999999}) == {"ok": True}
    r = states(app, s0)[-1]
    assert r["intensity"] == 0.85 and r["ttl_ms"] == 15000  # D5
    step(app, clk, 1300)
    assert "error" in app.soul.tool_state("main", {"mood": "sad"})  # D4：每轮 1 次（陪伴层 §2）
    app.soul.turn_started("main", "chat")
    step(app, clk, 1300)
    assert app.soul.tool_state("main", {"mood": "proud", "action": "dance"}) == {"ok": True}
    assert states(app, s0)[-1].get("action") in ("sparkle", "nod")  # 不认识的 action 丢掉，按轮换取


async def test_d2_ends_turn_with_text_and_quiet(app, fake_llm, clk):
    s0 = seq(app)
    fake_llm.push({"text": "做完了，三份报告都核对过。", "tool_calls": [("avatar__set_state", {"mood": "proud"})]})
    r = await app.agent.run_turn("报告核对完了吗", session_id="main")
    assert r["status"] == "done" and r["text"] == "做完了，三份报告都核对过。"
    assert len([c for c in fake_llm.calls if c["role"] == "chat"]) == 1  # 没有多一次模型调用
    evs = app.bus.since(s0, limit=5000)
    assert not [e for e in evs if e["event"].startswith("delta.tool_")]  # avatar.* 不进活动显示
    done = [e["payload"] for e in evs if e["event"] == "delta.message_done"]
    patches = [e["payload"] for e in evs if e["event"] == "delta.message_patch" and e["payload"]["message_id"] == done[-1]["message_id"]]
    # 这一步带着工具调用先以 tool_calls 收口；只调了 avatar 就结束本轮，随后按「工具步状态改判」补丁改成 complete
    assert done[-1]["status"] == "tool_calls" and [p["status"] for p in patches if "status" in p] == ["complete"]
    assert "proud" in moods(states(app, s0))[1]


async def test_d2_history_hides_avatar_tool(app, fake_llm, clk):
    from pam.entry.rpc import Rpc

    fake_llm.push({"text": "找到了！", "tool_calls": [("avatar__set_state", {"mood": "excited"}), ("file__read", {"path": "USER.md"})]}, "好了。")
    r = await app.agent.run_turn("找一下", session_id="main")
    assert r["status"] == "done" and len([c for c in fake_llm.calls if c["role"] == "chat"]) == 2  # 和别的工具一起调照常继续
    h = await Rpc(app, lambda c: None).call("chat.history", {})
    tools = [t["name"] for m in h["messages"] for t in m.get("tools", [])]
    assert "file.read" in tools and not [t for t in tools if t.startswith("avatar.")]


def test_d6_audiences(app):
    t = app.tools
    for aud, want in (("chat", True), ("side", True), ("subagent", False), ("worker", False), ("delivery", False)):
        names = schema_names(t.openai_schemas(audience=aud, depth=1))
        assert ("avatar.set_state" in names) is want, aud


# ---------- E 困倦 ----------
def _wall(app, hhmm, tz="Asia/Shanghai"):
    from zoneinfo import ZoneInfo

    app.cfg.timezone = tz
    h, m = map(int, hhmm.split(":"))
    ts = datetime(2026, 10, 29, h, m, tzinfo=ZoneInfo(tz)).timestamp()
    app.soul.wall = lambda: ts


def test_e1_e5_night_by_user_tz(app, clk):
    _wall(app, "23:30")  # Core 在什么时区都按用户时区算
    s0 = seq(app)
    step(app, clk, 4 * 60_000)
    assert states(app, s0) == []
    step(app, clk, 61_000)
    r = states(app, s0)
    assert moods(r) == ["sleepy+sleep"] and r[0]["source"] == "rest"


def test_e2_e3_day_and_wake(app, clk):
    _wall(app, "12:00")
    s0 = seq(app)
    step(app, clk, 6 * 60_000)
    assert states(app, s0) == []
    for _ in range(25):
        step(app, clk, 60_000)
    assert moods(states(app, s0)) == ["sleepy+sleep"]  # E2
    s1 = seq(app)
    app.soul.typing("main", True)
    rows = states(app, s1)
    assert moods(rows) == ["surprised+wave"] and rows[0]["ttl_ms"] == 1600 and rows[0]["next"] == "listening"  # E3
    step(app, clk, 1700)
    assert app.soul._view_now(app.soul.slot("main"))[0] == "listening"


def test_e1_side_chat_typing_does_not_keep_main_awake(app, clk):
    _wall(app, "23:30")
    s0 = seq(app)
    for _ in range(6):
        app.soul.typing("side_x", True)
        app.soul.typing("side_x", False)
        step(app, clk, 61_000)
    assert "sleepy+sleep" in moods([r for r in states(app, s0) if r["session_id"] == "main"])


async def test_e4_sleepy_not_in_prompt(app, fake_llm, clk):
    _wall(app, "23:30")
    for _ in range(7):
        step(app, clk, 60_000)
    assert app.soul.slot("main").life == "sleepy"
    s0 = seq(app)
    fake_llm.push("没有，我在。")
    await app.agent.run_turn("你困了吗", session_id="main")
    sys_ = fake_llm.calls[-1]["messages"][0]["content"]
    assert "sleepy" not in sys_.split("可选的情绪")[0][-2000:] or "困" not in sys_
    assert "现在你很困" not in sys_
    rows = states(app, s0)
    assert moods(rows)[0] == "surprised+wave" and rows[0]["next"] == "thinking"


# ---------- F 快照 / 补推 ----------
def test_f3_f4_snapshot_ttl(app, clk):
    assert app.soul.snapshot()["states"] == [{"session_id": "main", "mood": "idle", "intensity": 0.5, "ttl_ms": 0, "next": "idle", "source": "lifecycle"}]  # F4
    _reply(app, "happy")
    step(app, clk, 5000)
    snap = app.soul.snapshot()
    st = snap["states"][0]
    assert st["mood"] == "happy" and 900 <= st["ttl_ms"] <= 1100 and "action" not in st and snap["seq"] == app.bus.last_seq()
    step(app, clk, 1100)
    assert app.soul.snapshot()["states"][0]["mood"] == "idle"
    app.soul.turn_started("ses_x", "chat")
    assert [s["session_id"] for s in app.soul.snapshot()["states"]] == ["main", "ses_x"]
    assert [s["session_id"] for s in app.soul.snapshot("ses_x")["states"]] == ["ses_x"]


async def test_f1_f2_hello_snapshot_and_replay_skip(app, tmp_path, clk):
    from aiohttp.test_utils import TestClient, TestServer

    from pam.entry.gateway import Gateway
    from test_gateway import connect, login

    web = tmp_path / "webdist"
    web.mkdir()
    (web / "index.html").write_text("<html></html>")
    c = TestClient(TestServer(Gateway(app, web).make_app()))
    await c.start_server()
    try:
        tok = (await login(c, app))["access_token"]
        app.soul.turn_started("main", "chat")
        w, ok = await connect(c, tok)  # F1：回复进行中新开页面
        assert ok["soul"]["states"][0]["mood"] == "thinking" and ok["soul"]["seq"] == ok["seq"]
        mark = ok["seq"]
        await w.ws.close()
        ev(app, "delta.tool_started", session_id="main", tool_call_id="c1", name="browser.search")
        step(app, clk, 800)
        ev(app, "delta.tool_completed", session_id="main", tool_call_id="c1", name="browser.search", status="ok")
        step(app, clk, 800)
        assert len(states(app, mark)) == 2
        w2, ok2 = await connect(c, tok, last_seq=mark)  # F2：断线期间的 soul.state 不补推，其他事件照常
        assert ok2["soul"]["states"][0]["mood"] == "thinking"
        end = (await w2.until(lambda f: f.get("event") == "delta.tool_completed"))["seq"]
        assert not [f for f in w2.frames if f.get("event") == SOUL_STATE]
        # 补推 = 断线后的全部事件去掉 seq <= hello_ok.soul.seq 的 soul.state：seq 有洞，但洞只能是这一类，其余一条不缺、顺序不变
        # （e2e test_7_resume 按同一条规则断言，bugs-0.3.8 C8）
        after = [e for e in app.bus.since(mark, 10000) if e["seq"] <= end]
        skipped = [e["seq"] for e in after if e["event"] == SOUL_STATE and e["seq"] <= ok2["soul"]["seq"]]
        got = [f["seq"] for f in w2.frames if f.get("type") == "event" and f["seq"] <= end]
        assert skipped and got == [e["seq"] for e in after if e["seq"] not in skipped]
        assert got != list(range(mark + 1, end + 1))  # 不连续是契约行为
        app.soul.typing("ses_side", True)
        await w2.until(lambda f: f.get("event") == SOUL_STATE and f["payload"]["session_id"] == "ses_side")  # 快照之后的新事件照推
        r = await w2.req("soul.get", {"session_id": "ses_side"})
        assert r["ok"] and r["result"]["states"][0]["mood"] == "listening"
        r = await w2.req("soul.typing", {"typing": "yes"})
        assert r["ok"] is False and r["error"]["code"] == "bad_request"
        r = await w2.req("core.status")
        assert r["result"]["features"]["soul_state"] is True
        await w2.ws.close()
    finally:
        await c.close()


# ---------- 陪伴层（companion/design.md §2）----------
def _turn(app, clk, mood, origin="chat", status="done"):
    app.soul.turn_started("main", origin)
    app.soul.reply_mood("main", mood)
    ev(app, "delta.turn_done", session_id="main", status=status)
    step(app, clk, 7000)


def test_companion_same_mood_not_reset_and_no_stage_cap(app, clk):
    s0 = seq(app)
    override(app, "[affect]\nsame_mood_max_turns = 3\nstage_cap = { new = { excited = 0.1, playful = 0.1 } }\n")  # 旧的线上覆盖还留着被删的键：不报错、也不起作用
    for _ in range(4):
        _turn(app, clk, "happy")
    got = [r["mood"] for r in states(app, s0) if r["source"] == "reply"]
    assert got == ["happy"] * 4  # R-04：模型每轮标了什么就显示什么，不再连着几轮就强制回 idle
    assert not re.search(r"[三3] ?轮", prompts.load("blocks/shared/soul"))
    s1 = seq(app)
    _turn(app, clk, "excited")
    r = [x for x in states(app, s1) if x["source"] == "reply"][-1]
    assert r["mood"] == "excited" and r["intensity"] == 0.8  # R-03：刚认识也不把兴奋、调皮压一半


def test_companion_proactive_mood_only_no_idle_rate(app, clk):
    s0 = seq(app)
    app.soul.turn_started("main", "proactive")
    ev(app, "delta.turn_done", session_id="main", status="nothing_to_do")
    assert states(app, s0) == []  # 没发就什么都不动，也不亮 thinking
    app.soul.turn_started("main", "proactive")
    ev(app, "delta.tool_started", session_id="main", tool_call_id="c1", name="browser.search")
    app.soul.reply_mood("main", "concerned")
    ev(app, "delta.turn_done", session_id="main", status="done")
    rows = states(app, s0)
    assert moods(rows) == ["concerned+nod"] and rows[0]["source"] == "reply"
    from pam.mem.alignment import STATE
    app.ws.write(STATE, json.dumps({"stage": "new", "idle_rate": 1.2}))  # 旧版夜间作业留下的每日底色
    assert "idle_rate" not in app.soul.hello()  # R-11：不再按前一天几次好评调形象小动作的频率，端上缺省按 1


# ---------- 审查修复（2026-10-31）----------
async def test_d2_overlay_keeps_ttl_after_turn_ends(app, fake_llm, clk):
    """回合内设的情绪，回合结束后照常停满 ttl，回落目标改成 idle（不在 min_show_ms 就被 idle 截掉）。"""
    s0 = seq(app)
    fake_llm.push({"text": "做完了。", "tool_calls": [("avatar__set_state", {"mood": "proud"})]})
    await app.agent.run_turn("报告核对完了吗", session_id="main")
    step(app, clk, 200, 10)  # 过了 min_show_ms
    rows = states(app, s0)
    assert rows[-1]["mood"] == "proud" and rows[-1]["next"] == "idle" and "action" not in rows[-1]
    assert app.soul._view_now(app.soul.slot("main"))[0] == "proud"
    step(app, clk, 200, 15)  # tool 默认 ttl 4000 ms 到期
    assert app.soul._view_now(app.soul.slot("main"))[0] == "idle"
    assert [r["mood"] for r in states(app, s0)].count("idle") == 0  # 客户端自己回落，不额外发 idle


@pytest.mark.parametrize("text", ["好\n[[ soul:happy]]", "好\n[[Soul : happy ]]", "好\n[[soul：happy]]", "好\n[[soul:开心]]"])
def test_tolerant_tag_stream_and_store_agree(text):
    clean, mood = extract_tag(text)
    assert clean == "好" and mood == "happy"
    for n in (1, 2, 3, 5):
        f = SoulTagFilter()
        out = "".join(f.feed(text[i:i + n]) for i in range(0, len(text), n)) + f.flush()
        assert out == "好\n", (n, out)


def test_reaction_payload_role_no_lookup(app, clk, monkeypatch):
    m = _amsg(app)
    calls = []
    real = app.db.one
    monkeypatch.setattr(app.db, "one", lambda q, a=(): (calls.append(q), real(q, a))[1])
    s0 = seq(app)
    ev(app, MESSAGE_REACTION, session_id="main", message_id=m, message_role="assistant", by="user", emoji="❤️")
    assert states(app, s0)[-1]["mood"] == "happy"
    assert not [q for q in calls if "FROM messages" in q]


def test_approval_cleared_on_turn_end(app, clk):
    app.soul.turn_started("main", "chat")
    ev(app, "approval.requested", approval_id="ap9", session_id="main", tool="message.use")
    ev(app, "delta.turn_done", session_id="main", status="cancelled")
    assert app.soul.approvals == {}


async def test_typing_rpc_ignores_unknown_session_and_gc(app, clk):
    from pam.chat.soul import routes as soul_routes
    from rpc_util import fns

    class R:
        pass

    r = R()
    r.app = app
    typing = fns(soul_routes(r.app))["soul.typing"]
    await typing({"typing": True, "session_id": "new"}, None)
    assert "new" not in app.soul.slots
    sid = app.session_store.new_session("side", title="x")
    await typing({"typing": True, "session_id": sid}, None)
    assert app.soul.slots[sid].life == "listening"
    await typing({"typing": False, "session_id": sid}, None)
    step(app, clk, 1000)
    assert app.soul.slots[sid].life == "idle"
    with app.db.write() as c:
        c.execute("UPDATE sessions SET archived=1 WHERE session_id=?", (sid,))
    step(app, clk, 61_000)
    assert sid not in app.soul.slots and "main" in app.soul.slots


def test_goal_completed_plays_milestone(app, clk):
    g = app.goals.create("跑完半马")
    s0 = seq(app)
    app.goals.update(g["goal_id"], momentum="还差 5 公里")
    assert states(app, s0) == []
    app.goals.update(g["goal_id"], status="completed")
    r = states(app, s0)
    assert len(r) == 1 and (r[0]["mood"], r[0]["action"], r[0]["source"], r[0]["session_id"]) == ("excited", "sparkle", "milestone", "main")
    s1 = seq(app)
    step(app, clk, 7000)
    app.goals.update(g["goal_id"], status="completed")  # 已经完成：不再播
    assert states(app, s1) == []


def test_foreign_process_turn_keeps_main_awake(app, clk):
    _wall(app, "23:30")
    s0 = seq(app)
    for _ in range(4):
        step(app, clk, 60_000)
        with app.db.write() as c:  # 另一个进程（pam chat）写的回合事件：本进程观察者看不到
            c.execute("INSERT INTO events(origin_core,type,payload,ts) VALUES(?,?,?,?)",
                      ("local", "delta.message_start", json.dumps({"session_id": "main"}), 0))
    step(app, clk, 61_000)
    step(app, clk, 61_000)
    assert states(app, s0) == []  # 一直有动静：不进困倦


def test_stats_counts_tags(app):
    from pam.chat.soul import stats

    u1 = app.session_store.add_message("main", "user", "谢谢你")
    app.session_store.add_message("main", "assistant", "不客气", meta={"origin": "chat", "soul_fallback": "happy"}, reply_to=u1)  # 旧消息里留着的兜底记录：不读
    u2 = app.session_store.add_message("main", "user", "我拿到 offer 了")
    app.session_store.add_message("main", "assistant", "太棒了！", meta={"origin": "chat", "segment": 0}, reply_to=u2)  # 分两段的一条回复
    app.session_store.add_message("main", "assistant", "什么时候入职？", meta={"origin": "chat", "segment": 1, "soul": "excited"}, reply_to=u2)
    u3 = app.session_store.add_message("main", "user", "帮我翻译一下")
    app.session_store.add_message("main", "assistant", "", tool_calls=[{"id": "c1"}], meta={"origin": "chat"}, reply_to=u3)  # 中间一步只有工具调用
    app.session_store.add_message("main", "assistant", "译文如下", meta={"origin": "chat"}, reply_to=u3)
    st = stats(app, 1)
    assert (st["replies"], st["tagged"], st["tag_rate"]) == (3, 1, 0.333) and "fallback_hits" not in st  # 按回合算，不按段
    assert st["by_mood"] == {"excited": 1} and st["shown"] == {"excited": 1}


async def test_reply_without_tag_records_no_mood(app, fake_llm, clk):
    """R-05：模型没写标签的回复，meta 里不记任何情绪（以前按「谢谢」猜成 happy 写进 meta.soul_fallback）。"""
    fake_llm.push("不客气～")
    r = await app.agent.run_turn("谢谢你", session_id="main")
    m = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (r["message_ids"][-1],))["meta"])
    assert "soul_fallback" not in m and "soul" not in m


def test_proactive_mood_survives_delivery_wave(app, clk):
    """主动推送：回复情绪先出，随后 bot_message 进来只挥手，不用 idle 盖掉情绪（S07 / S11）。"""
    s0 = seq(app)
    app.soul.turn_started("main", "proactive")
    app.soul.reply_mood("main", "concerned")
    ev(app, "delta.turn_done", session_id="main", status="done")
    ev(app, "bot_message", session_id="main", preview="今天降温了")
    step(app, clk, 200, 8)
    rows = states(app, s0)
    assert [(r["mood"], r.get("action", ""), r["source"]) for r in rows] == [("concerned", "nod", "reply"), ("concerned", "wave", "delivery")]
    assert app.soul._view_now(app.soul.slot("main"))[0] == "concerned"
    step(app, clk, 1000, 10)
    assert app.soul._view_now(app.soul.slot("main"))[0] == "idle"


def test_mirror_reaction_while_replying_only_plays_action(app, clk):
    """模型回合中自己点的表情：回合中只播动作（S21）；回合结束没写标签时再显示映射的情绪。"""
    u = app.session_store.add_message("main", "user", "我到家了")
    app.soul.turn_started("main", "chat")
    s0 = seq(app)
    ev(app, MESSAGE_REACTION, session_id="main", message_id=u, by="assistant", emoji="❤️")
    r = states(app, s0)[-1]
    assert (r["mood"], r["action"], r["emoji"]) == ("thinking", "bounce", "❤️")
    assert app.soul._view_now(app.soul.slot("main"))[0] == "thinking"
    step(app, clk, 1300)
    ev(app, "delta.turn_done", session_id="main", status="done")
    assert states(app, s0)[-1]["mood"] == "happy"


def test_tool_schema_follows_policy(app):
    """avatar.set_state 的 mood 枚举和次数跟 policy 走（F31 H2）：affect.allowed 去掉的情绪工具也设不了。"""
    def schema():
        return next(s["function"] for s in app.tools.openai_schemas(audience="chat", depth=0) if s["function"]["name"] == "avatar")
    assert "set_state" in schema()["parameters"]["properties"]["action"]["enum"]
    assert "sad" in schema()["parameters"]["properties"]["mood"]["enum"] and "最多 1 次" in schema()["description"]
    override(app, '[affect]\nallowed = ["happy", "proud"]\n[tool]\nmax_per_turn = 2\n')
    f = schema()
    assert f["parameters"]["properties"]["mood"]["enum"] == ["happy", "proud"] and "最多 2 次" in f["description"]
    app.soul.turn_started("main", "chat")
    assert "error" in app.soul.tool_state("main", {"mood": "sad"})
    assert app.soul.tool_state("main", {"mood": "happy"}) == {"ok": True}


@pytest.mark.parametrize("text, clean", [("好\n[[soul:happy]", "好"), ("a [[soul:happy] b", "a  b"), ("x [[soul:" + "啊" * 50 + "]] y", "x  y"),
                                         ("末尾 [[soul:happy", "末尾"), ("a [[soul:happy\nb", "a\nb")])
def test_g1_broken_tags_never_leak(text, clean):
    """G1：写坏的标签（少一个 ]、单 ] 后还有正文、内容超长、没闭合）流式和落库都剥掉。"""
    assert extract_tag(text)[0] == clean
    for n in (1, 2, 3, 7):
        f = SoulTagFilter()
        out = "".join(f.feed(text[i:i + n]) for i in range(0, len(text), n)) + f.flush()
        assert "[[soul" not in out and "]" not in out, (n, out)
    assert extract_tag("x [[soul:" + "啊" * 50 + "]]")[1] is None


def test_c1_reaction_while_typing_changes_mood(app, clk):
    """C1：会话空闲、用户在输入框里（listening，不在回合中）点 ❤️：照常 happy + bounce。"""
    m = _amsg(app)
    app.soul.typing("main", True)
    s0 = seq(app)
    ev(app, MESSAGE_REACTION, session_id="main", message_id=m, message_role="assistant", by="user", emoji="❤️")
    r = states(app, s0)[-1]
    assert (r["mood"], r["action"], r["source"]) == ("happy", "bounce", "reaction")


def test_model_reaction_mood_used_when_no_tag(app, clk):
    """S21：模型本轮自己点的表情（😢 → concerned）在没写标签时算这一轮的情绪；模型写的标签优先。"""
    u = app.session_store.add_message("main", "user", "谢谢你陪我，我还是很难受")
    app.soul.turn_started("main", "chat")
    ev(app, MESSAGE_REACTION, session_id="main", message_id=u, by="assistant", emoji="😢")
    app.soul.reply_mood("main", None, "谢谢你陪我，我还是很难受")
    s0 = seq(app)
    ev(app, "delta.turn_done", session_id="main", status="done")
    assert states(app, s0)[-1]["mood"] == "concerned"
    step(app, clk, 1000, 70)
    app.soul.turn_started("main", "chat")
    ev(app, MESSAGE_REACTION, session_id="main", message_id=u, by="assistant", emoji="😢")
    app.soul.reply_mood("main", "proud", "谢谢")
    s0 = seq(app)
    ev(app, "delta.turn_done", session_id="main", status="done")
    assert states(app, s0)[-1]["mood"] == "proud"


def test_feed_origin_does_not_drive(app, clk):
    s0 = seq(app)
    app.soul.turn_started("main", "feed")
    assert not states(app, s0)
