# B:reply-style：reply 领域 policy 读取、分气泡（<message_break/>）拆分与清理、本轮指令触发、块序、破折号与语音兜底
# 运行：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_reply_style.py
# 依赖 conftest 的 app / fake_llm（fake LLM 每 8 个字符回调一次 on_text，记号会跨块）
import json

import pytest

from pam.base import design
from pam import prompts
from pam.turn import reply
from conftest import prompt_of, streamed_text


def _policy(text: str) -> None:
    d = design.design_dir() / "policies"
    d.mkdir(parents=True, exist_ok=True)
    (d / "reply.toml").write_text(text, encoding="utf-8")


@pytest.fixture
def clean_policy(app):
    yield
    p = design.design_dir() / "policies" / "reply.toml"
    if p.exists():
        p.unlink()


def sys_of(call) -> str:
    return prompt_of(call["messages"])


@pytest.fixture
def directive_markers(monkeypatch):
    """替换指令正文，按块 ID 和变量验证选择/注入，不依赖自然语言措辞。"""
    load = prompts.load

    def marked(name):
        if name.startswith("blocks/turn_directives/output_language"):
            return f"[{name.rsplit('/', 1)[1]}:{{{{locale}}}}]"
        if name.startswith("blocks/shared/long_task_ack_"):
            return f"[{name.rsplit('/', 1)[1]}]"
        return load(name)

    monkeypatch.setattr(prompts, "load", marked)


# ---------- policy ----------
def test_policy_defaults(app):
    p = design.policy("reply")
    assert p.get("message_breaks.enabled", None) is True and p.get("message_breaks.max_segments", 0) == 4
    assert design.check() == []


# ---------- 拆分函数 ----------
def test_split_breaks_rules(app):
    assert reply.split_breaks("好的") == ["好的"]
    assert reply.split_breaks("做好了。\n<message_break/>\n要不要我发给他？") == ["做好了。", "要不要我发给他？"]
    assert reply.split_breaks("a\n<message_break />\nb") == ["a", "b"]  # 多一个空格也认
    assert reply.split_breaks("<message_break/>\na\n<message_break/>\n\n<message_break/>\nb") == ["a", "b"]  # 空段丢弃
    code = "看这段：\n```\nx\n<message_break/>\ny\n```\n<message_break/>\n完"
    assert reply.split_breaks(code) == ["看这段：\n```\nx\n<message_break/>\ny\n```", "完"]  # 代码块里的不算
    assert reply.split_breaks("1\n<message_break/>\n2\n<message_break/>\n3", limit=2) == ["1", "2\n\n3"]  # 超出并进最后一段
    assert reply.strip_breaks("a\n<message_break/>\nb") == "a\n\nb" and reply.strip_breaks("无记号") == "无记号"


@pytest.mark.parametrize("size", [1, 3, 8, 50])
def test_break_stream_matches_split(app, size):
    text = "结果一句。\n<message_break/>\n[[widget:wgt_1]]\n<message_break/>\n```\n<message_break/>\n```\n<message_break />\n要不要再改？ <x"
    bs, segs, cur = reply.BreakStream(split=True), [], ""
    for i in range(0, len(text), size):
        for x in bs.feed(text[i:i + size]):
            if x is reply.BREAK:
                segs.append(cur)
                cur = ""
            else:
                cur += x
    cur += "".join(bs.flush())
    segs.append(cur)
    assert [s.strip() for s in segs] == reply.split_breaks(text)
    nb = reply.BreakStream(split=False)
    flat = "".join(x for i in range(0, len(text), size) for x in nb.feed(text[i:i + size])) + "".join(nb.flush())
    assert "<message_break" not in flat.split("```")[0] and reply.BREAK not in [flat]


# ---------- 块序与本轮指令 ----------
def test_layout_order_and_no_dash(app):
    # 0.3.9.5 提示词瘦身后：简短、追问并入 shared/writing_style，分成几条并入 shared/formatting（worker 也用同一份）
    for name in ("user_chat", "side_chat", "proactive_delivery", "scheduler_worker"):
        s = prompts.assemble(name, {})
        marks = ["# 写作风格", "默认几句话说完：闲聊和简单的问题一两句", "结尾要追问，只问一件", "# 格式", "<message_break/>"]
        pos = [s.index(m) for m in marks]
        assert pos == sorted(pos), name
        assert not any(h in s for h in ("# 简短", "# 追问", "# 分成几条")), name
    assert "<message_break/>" not in prompts.assemble("subagent", {}) and "# 写作风格" not in prompts.assemble("pipeline_step", {})
    for name in prompts.LAYOUTS:
        assert "—" not in prompts.assemble(name, {}), name


async def test_turn_directives_language_and_voice(app, fake_llm):
    fake_llm.push("好")
    await app.agent.run_turn("你好", session_id="main")
    s = sys_of(fake_llm.calls[-1]).split("# 本轮指令")[1]
    assert "跟着他用的语言和文字" in s and "简体中文" in s and "念出来" not in s and "看不到屏幕" not in s
    app.cfg.language = "en"
    try:
        fake_llm.push("Hi")
        await app.agent.run_turn("明天有什么安排", session_id="main")
        s = sys_of(fake_llm.calls[-1]).split("# 本轮指令")[1]
        assert "reply in theirs" in s and "Respond in English" not in s  # 聊天类块集不再强制英文
        sub = app.session_store.new_session("subagent", title="x")
        assert "Respond in English" in app.agent.prompt.build_system(sub, "", None)  # 子 agent 仍用 lang_instruction
    finally:
        app.cfg.language = "zh"


# ---------- Core 拆分 ----------
def _assistant(app, sid):
    return [m for m in app.session_store.history(sid, limit=100) if m["role"] == "assistant"]


async def test_reply_split_into_bubbles(app, fake_llm, stream_frames):
    fake_llm.push("做好了，周报在这。\n<message_break/>\n要不要我顺手发给老板？")
    r = await app.agent.run_turn("帮我做个周报", session_id="main")
    rows = _assistant(app, "main")
    assert [m["content"] for m in rows] == ["做好了，周报在这。", "要不要我顺手发给老板？"]
    assert [json.loads(m["meta"]).get("segment") for m in rows] == [0, 1]
    assert r["text"] == "做好了，周报在这。\n\n要不要我顺手发给老板？" and len(r["message_ids"]) == 2
    ev = [e for e in app.bus.since(0, limit=10000) if e["event"] in ("delta.message_start", "delta.message_done") and e["payload"].get("role") != "user"]
    # 分段边界不提前发终态：两段各一个开始、各一个终态（各自落库时提交），终态在自己的开始之后
    for mid in r["message_ids"]:
        mine = [e for e in ev if e["payload"]["message_id"] == mid]
        assert [e["event"] for e in mine] == ["delta.message_start", "delta.message_done"]
    assert len(ev) == 4
    streamed = streamed_text(stream_frames)
    assert "message_break" not in streamed and [streamed_text(stream_frames, mid).strip() for mid in r["message_ids"]] == [m["content"] for m in rows]
    hist = app.agent.prompt.to_openai(app.session_store.history("main"))  # 给模型看的历史拼回一条
    assert [m["content"] for m in hist if m["role"] == "assistant"] == ["做好了，周报在这。\n\n<message_break/>\n\n要不要我顺手发给老板？"]


async def test_reply_split_disabled_by_policy(app, fake_llm, clean_policy):
    _policy("[message_breaks]\nenabled = false\n")
    fake_llm.push("一\n<message_break/>\n二")
    await app.agent.run_turn("说两句", session_id="main")
    assert [m["content"] for m in _assistant(app, "main")] == ["一\n\n二"]


async def test_post_agent_message_splits(app, fake_llm):
    mid = app.session_store.post_agent_message("main", "早报好了。\n<message_break/>\n今天要不要提前出门？", meta={"source": "task"})
    rows = _assistant(app, "main")
    assert [m["content"] for m in rows] == ["早报好了。", "今天要不要提前出门？"] and rows[0]["message_id"] == mid


# ---------- 破折号：程序不再替它换成逗号（R-13），「不用破折号」只在提示词「写作风格」里 ----------
async def test_dash_is_sent_as_written(app, fake_llm, clean_policy):
    _policy('[dash]\nenforce = "replace"\n')  # 线上覆盖文件里留着旧键：不读、不报错
    t = "今天——明天都行。Fine — really. `a—b`"
    fake_llm.push(t)
    r = await app.agent.run_turn("哪天方便", session_id="main")
    assert r["text"] == t and "不用破折号" in sys_of(fake_llm.calls[-1])


# ---------- 审查补测 ----------
async def test_trailing_break_no_empty_bubble(app, fake_llm):
    s0 = app.bus.last_seq()
    fake_llm.push("好了。\n<message_break/>\n")
    r = await app.agent.run_turn("弄好了吗", session_id="main")
    assert [m["content"] for m in _assistant(app, "main")] == ["好了。"] and len(r["message_ids"]) == 1
    assert len([e for e in app.bus.since(s0, limit=5000) if e["event"] == "delta.message_start" and e["payload"]["role"] == "assistant"]) == 1


async def test_break_before_tool_call_rejoined(app, fake_llm):
    from conftest import tool_call

    fake_llm.push({"text": "我先翻一下记忆。\n<message_break/>\n马上好。", "tool_calls": tool_call("memory__search", queries=["周报"])["tool_calls"]}, "找到了。")
    await app.agent.run_turn("上次周报写了啥", session_id="main")
    fake_llm.push("嗯")
    await app.agent.run_turn("好", session_id="main")
    sent = [m for m in fake_llm.calls[-1]["messages"] if m["role"] == "assistant" and m.get("tool_calls")]
    assert sent and sent[-1]["content"] == "我先翻一下记忆。\n\n<message_break/>\n\n马上好。"
    h = await __import__("pam.entry.rpc", fromlist=["Rpc"]).Rpc(app, lambda c: None).call("chat.history", {})
    segs = [m.get("segment") for m in h["messages"] if m["role"] == "assistant"]
    assert 1 in segs and segs.count(0) == 0  # 第一段不带 segment，第二段带 1


async def test_reply_tag_in_second_segment(app, fake_llm):
    from pam.turn.reactions import label

    app.session_store.main_session_id()
    u1 = app.session_store.add_message("main", "user", "帮我订周五的餐厅")
    fake_llm.push(f"明天 18 度。\n<message_break/>\n[[reply:{label(u1)}]]\n餐厅订好了。")
    r = await app.agent.run_turn("明天几度", session_id="main")
    assert r["text"] == "明天 18 度。\n\n餐厅订好了。"
    fake_llm.push("嗯")
    await app.agent.run_turn("好", session_id="main")
    a = [m["content"] for m in fake_llm.calls[-1]["messages"] if m["role"] == "assistant"]
    assert f"明天 18 度。\n\n<message_break/>\n\n[[reply:{label(u1)}]]\n餐厅订好了。" in a


async def test_post_agent_message_job_id_and_enforce(app, fake_llm):
    emoji = app.persona.identity()["emoji"]
    dd = design.design_dir() / "policies"
    dd.mkdir(parents=True, exist_ok=True)
    (dd / "persona.toml").write_text('[signature_emoji]\nenforce = "strip_all"\n')
    s0 = app.bus.last_seq()
    try:
        app.session_store.post_agent_message("main", f"早报好了 {emoji}\n<message_break/>\n要提前出门吗？", meta={"source": "task", "job_id": "j1", "run_id": "r1"})
    finally:
        (dd / "persona.toml").unlink()
    rows = _assistant(app, "main")
    assert emoji not in rows[0]["content"]
    metas = [json.loads(m["meta"]) for m in rows]
    assert metas[0]["job_id"] == "j1" and "job_id" not in metas[1] and "run_id" not in metas[1]
    starts = [e["payload"] for e in app.bus.since(s0, limit=5000) if e["event"] == "delta.message_start"]
    assert "segment" not in starts[0] and starts[1]["segment"] == 1


async def test_system_input_language_and_long_task_ack(app, directive_markers):
    app.cfg.language = "en"
    try:
        sid = app.session_store.new_session("task", title="x")
        s = app.agent.prompt.build_system(sid, "", None)
        assert "[output_language_system:English]" in s
        assert "[output_language:" not in s and "[output_language_en:" not in s
        assert "[long_task_ack_detached]" in s and "[long_task_ack_react]" not in s
    finally:
        app.cfg.language = "zh"
    main = app.agent.prompt.build_system(app.session_store.main_session_id(), "", None)
    assert "[long_task_ack_react]" in main and "[long_task_ack_detached]" not in main
    assert "[output_language:简体中文]" in main


# ---------- 审查 2：语音覆盖、没人等回话的回合、子 agent 语言、英文说法 ----------
def test_detached_turns_no_ack_and_subagent_language(app):
    sub = app.agent.prompt.build_system(app.session_store.new_session("subagent", title="x"), "", None).split("# 本轮指令")[1]
    assert "主助理写给你的任务说明" in sub and "跟着他用的语言和文字" not in sub
    app.cfg.language = "en"
    try:
        main = app.agent.prompt.build_system(app.session_store.main_session_id(), "", None).split("# 本轮指令")[1]
        assert "Got it, I'll remember that" in main
    finally:
        app.cfg.language = "zh"


# ---------- 审查 3：只有用户自己写的那句才跟他的语言；分气泡不再有交付说法扣留（R5：流式扣句已删） ----------
def test_language_only_follows_user_written_turns(app, directive_markers):
    ag = app.agent
    idea = ag.app.session_store.new_session("idea", title="点子")
    for kw in ({"origin": "idea"}, {"origin": "todo"}, {"layout": "pipeline_step"}):
        sid = idea if "origin" in kw else ag.app.session_store.main_session_id()
        td = ag.prompt.build_system(sid, "", None, **kw)
        assert "[output_language_system:简体中文]" in td and "[output_language:" not in td, kw
    td = ag.prompt.build_system(idea, "", None).split("# 本轮指令")[1]  # 他在点子会话里自己打字：照样跟着他
    assert "[output_language:简体中文]" in td and "[output_language_system:" not in td
    app.cfg.language = "en"
    try:
        td = ag.prompt.build_system(idea, "", None, origin="idea").split("# 本轮指令")[1]
        assert "[output_language_system:English]" in td and "[output_language:" not in td
        td = ag.prompt.build_system(ag.app.session_store.main_session_id(), "", None).split("# 本轮指令")[1]
        assert "[output_language:English]" in td and "[output_language_en:English]" in td
        assert "[output_language_system:" not in td
    finally:
        app.cfg.language = "zh"


def _streamed(app, s0, frames, f0):
    evs = app.bus.since(s0, limit=5000)
    return streamed_text(frames[f0:]), [e["payload"] for e in evs if e["event"] == "delta.message_done"]


async def test_break_stream_is_not_held_for_delivery_phrases(app, fake_llm, stream_frames):
    # R5：流式时不再按交付说法扣句（ClaimHold 已删）：分气泡照常逐段流出，说法在第二段也先出来，记号不流出；没动手、没挂卡的回合不核对、不删句
    fake_llm.push("周报的结构想好了，分三部分。\n<message_break/>\n已经发给你了，在你眼前。")
    s0, f0 = app.bus.last_seq(), len(stream_frames)
    await app.agent.run_turn("做个周报", session_id="main")
    out, _ = _streamed(app, s0, stream_frames, f0)
    assert "周报的结构想好了，分三部分。" in out and "已经发给你了，在你眼前。" in out and "message_break" not in out
    rows = [m["content"] for m in _assistant(app, "main")]
    assert rows == ["周报的结构想好了，分三部分。", "已经发给你了，在你眼前。"], rows
    fake_llm.push("已经发给你了。\n<message_break/>\n要不要我顺手转给老板？")
    s0, f0 = app.bus.last_seq(), len(stream_frames)
    await app.agent.run_turn("再做一个", session_id="main")
    out, dones = _streamed(app, s0, stream_frames, f0)
    assert "已经发给你了。" in out and "要不要我顺手转给老板？" in out and "message_break" not in out
    complete = [d for d in dones if d.get("status") == "complete"]
    assert len(complete) == 2 and all(d.get("summary") for d in complete)  # 两段各自的终态都带着真推出去的摘要，不给空
