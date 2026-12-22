# 思考过程与步骤（docs/design/trace.md）：模型思考流实时推给端（delta.reasoning / reasoning_done）、按步存进消息、chat.history 取回、
# 不进下一轮上下文；工具步骤一行人话摘要（label）；回合级 turn.status；每个模型的思考模式开关按供应商落到请求体；识图手动开关盖过自动判断。
# 跑：uv run pytest tests/test_trace.py
import asyncio
import dataclasses
import json

import httpx
import pytest

from pam.base import steplabel
from pam.model import thinking
from pam.conf.config import Provider, load_config
from pam.store.events import DELTA_REASONING_DONE, DELTA_TOOL_COMPLETED, DELTA_TOOL_STARTED, TURN_STATUS
from pam.model.llm import LLMClient
from pam.model.model_sources import PLATFORM
from pam.entry.rpc import Rpc

from conftest import streamed_text, tool_call
from test_model_sources import KEY_A, _rpc, add, mapp, server  # noqa: F401  （夹具：真 LLMClient + 本机假 OpenAI 服务）

KEY = "sk-proj-AbCdEfGhIjKlMnOpQrStUv123456"
THINK1 = "他问天气，先搜一下上海今天的天气预报，再挑重点说。"
THINK2 = "搜到了：多云转小雨。提醒带伞就行，别太长。"


def sse(*chunks) -> bytes:
    body = ""
    for c in chunks:
        body += "data: " + (c if isinstance(c, str) else json.dumps(c)) + "\n\n"
    return body.encode()


def ch(delta=None, finish=None):
    return {"model": "m", "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]}


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path)
    c.providers = [Provider("relay", "http://relay/v1", None, ["*"])]
    c.max_retries = 0
    c.fallback = []
    c.probe_ttl_s = 0
    return c



# ---------- LLMClient：思考流逐块回调、先于正文、结束推 None ----------

async def test_llm_streams_reasoning_before_text(cfg):
    def handler(req):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(
            ch({"role": "assistant", "reasoning_content": "先想"}), ch({"reasoning_content": "一想。"}),
            ch({"content": "好的，"}), ch({"content": "这就办。"}, "stop"), "[DONE]"))

    seen: list[tuple[str, str | None]] = []

    async def on_text(t):
        seen.append(("text", t))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    r = await llm.chat([{"role": "user", "content": "hi"}], role="chat", on_text=on_text, on_reasoning=lambda t: seen.append(("think", t)))
    assert r.text == "好的，这就办。" and r.reasoning == "先想一想。"
    kinds = [k for k, _ in seen]
    first_text = kinds.index("text")
    assert [t for k, t in seen[:first_text] if k == "think"] == ["先想", "一想。", None]  # 正文开始前思考已推完并收尾
    assert "think" not in kinds[first_text:]


async def test_reasoning_only_reply_still_closes_block(cfg):
    """模型只想不说（content 为空）：思考照推，结束时推 None；reasoning_fallback 的老行为不变。"""
    def handler(req):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse(ch({"reasoning_content": "想了半天"}, "stop"), "[DONE]"))

    seen = []
    r = await LLMClient(cfg, transport=httpx.MockTransport(handler)).chat([{"role": "user", "content": "hi"}], role="chat", on_reasoning=seen.append)
    assert seen == ["想了半天", None] and r.reasoning == "想了半天"


def test_think_tags_split_from_content():
    f = thinking.ThinkStreamFilter()
    vis, th = "", ""
    for piece in ("<thi", "nk>先想", "想</think>", "答案"):
        v, t = f.feed(piece)
        vis, th = vis + v, th + t
    v, t = f.flush()
    assert (vis + v, th + t) == ("答案", "先想想")
    assert thinking.split_think("<think>abc</think>正文") == ("正文", "abc")


# ---------- 开关：关掉时带上这家的关法，开着带开法 ----------

@pytest.mark.parametrize("base, model, on, off", [
    ("https://api.deepseek.com/v1", "deepseek-chat", {"thinking": {"type": "enabled"}}, {"thinking": {"type": "disabled"}}),
    ("https://api.openai.com/v1", "gpt-5", {"reasoning_effort": "high"}, {"reasoning_effort": "minimal"}),
    ("https://api.openai.com/v1", "gpt-5.1", {"reasoning_effort": "high"}, {"reasoning_effort": "none"}),
    ("https://api.anthropic.com/v1", "claude-sonnet-4-6", {"thinking": {"type": "adaptive"}}, {"thinking": {"type": "disabled"}}),
    ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus", {"enable_thinking": True}, {"enable_thinking": False}),
    ("http://10.0.0.5:8000/v1", "Qwen3-32B", {"chat_template_kwargs": {"enable_thinking": True}}, {"chat_template_kwargs": {"enable_thinking": False}}),
    ("https://gateway.example/v1", "deepseek-v4.1-flash-1017", {"reasoning_effort": "high"}, {"reasoning_effort": "none"}),  # 经网关的 deepseek-v4：reasoning_effort=none 才关
])
async def test_switch_sends_vendor_parameter(cfg, base, model, on, off):
    cfg.providers = [Provider("p", base, None, ["*"])]
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    assert thinking.view(cfg, model) == {"on": True, "available": True}
    await llm.chat([{"role": "user", "content": "hi"}], role="chat", model=model)
    cfg.thinking_pref = {PLATFORM: False}
    assert thinking.view(cfg, model)["on"] is False
    await llm.chat([{"role": "user", "content": "hi"}], role="chat", model=model)
    for b, want in ((bodies[0], on), (bodies[1], off)):
        for k, v in want.items():
            assert b[k] == v, (model, k, b.get(k))
    await llm.chat([{"role": "user", "content": "hi"}], role="memory", model=model)  # 不归开关管的角色：不加思考字段
    assert all(bodies[2].get(k) != v for k, v in on.items() if k != "reasoning_effort")


@pytest.mark.parametrize("base, model, field, want", [
    ("https://gateway.example/v1", "deepseek-v4.1-flash-1017", "reasoning_effort", "none"),  # 默认就在深度思考的网关模型：手机 / 浏览器一步一调显式关，免得思考吃光 max_tokens
    ("https://api.openai.com/v1", "gpt-5", "reasoning_effort", "minimal"),  # think=False 对所有认得出关法的模型一视同仁（以前只有网关那一条规则会关）
    ("https://api.deepseek.com/v1", "deepseek-chat", "thinking", {"type": "disabled"}),
])
async def test_think_false_turns_thinking_off_wherever_the_vendor_has_an_off_switch(cfg, base, model, field, want):
    cfg.providers = [Provider("p", base, None, ["*"])]
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    await llm.chat([{"role": "user", "content": "hi"}], role="subagent", model=model, think=False)
    assert bodies[0][field] == want


@pytest.mark.parametrize("base, model, want", [
    ("http://10.0.0.5:8000/v1", "qwen3.8-flash", {"chat_template_kwargs": {"enable_thinking": False}}),  # 认得出关法：显式关（带 schema 的小调用开关管不到，不然思考吃光 max_tokens）
    ("https://gateway.example/v1", "deepseek-v4.1-flash-1017", {"reasoning_effort": "none"}),
    ("https://api.openai.com/v1", "o3-mini", None),  # 关不掉的（一直在想）：请求体不变，额度由登记的 max_tokens 给
])
async def test_short_json_calls_turn_thinking_off_even_with_schema_and_pref_on(cfg, base, model, want):
    cfg.providers = [Provider("p", base, None, ["*"])]
    cfg.thinking_pref = {PLATFORM: True}
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "{}"}, "stop"), "[DONE]"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    rf = {"type": "json_schema", "json_schema": {"name": "x", "strict": True, "schema": {"type": "object"}}}
    await llm.chat([{"role": "user", "content": "hi"}], role="subagent", model=model, response_format=rf, think="off")
    await llm.chat([{"role": "user", "content": "hi"}], role="subagent", model=model, response_format=rf)  # 不带 think：照旧不碰
    for k, v in (want or {}).items():
        assert bodies[0][k] == v
    assert all(bodies[1].get(k) != v for k, v in (want or {}).items())  # 不带 think 的同一调用：思考照模型原来的设置，不被关
    if want is None:
        assert bodies[0] == bodies[1]


def test_unknown_or_always_on_models_show_switch_unavailable(cfg):
    assert thinking.view(cfg, "some-unknown-model") == {"on": True, "available": False}
    assert thinking.view(cfg, "o3-mini") == {"on": True, "available": False, "always": True}


async def test_echo_reasoning_only_for_vendors_that_need_it(cfg):
    """同轮工具往来：DeepSeek 要把这一步的思考以 reasoning_content 交回；别家把私有的 _reasoning 去掉，不发给上游。"""
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": "ok"}, "stop"), "[DONE]"))

    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "x", "arguments": "{}"}}], "_reasoning": "想过"},
            {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
    cfg.providers = [Provider("p", "https://api.deepseek.com/v1", None, ["*"])]
    await LLMClient(cfg, transport=httpx.MockTransport(handler)).chat(msgs, role="chat", model="deepseek-chat")
    cfg.providers = [Provider("p", "https://api.openai.com/v1", None, ["*"])]
    await LLMClient(cfg, transport=httpx.MockTransport(handler)).chat(msgs, role="chat", model="gpt-5")
    a0, a1 = (next(m for m in b["messages"] if m["role"] == "assistant") for b in bodies)
    assert a0.get("reasoning_content") == "想过" and "_reasoning" not in a0
    assert "reasoning_content" not in a1 and "_reasoning" not in a1


# ---------- Agent：推送、入库、history、不进下一轮、turn.status、工具摘要 ----------

async def test_turn_thinking_tools_history_and_next_turn(app, fake_llm, stream_frames):
    async def search(app_, ctx, a):
        return {"answer": "多云转小雨", "results": []}

    app.tools.register(dataclasses.replace(app.tools.get("web_search"), handler=search))
    fake_llm.push({**tool_call("web_search", query="上海天气"), "reasoning": THINK1 + f" token={KEY}"},
                  {"text": "多云转小雨，出门带把伞。", "reasoning": THINK2})
    durable = (DELTA_REASONING_DONE, DELTA_TOOL_STARTED, DELTA_TOOL_COMPLETED, TURN_STATUS)
    timeline = stream_frames  # 思考 / 正文的 stream.frame 与持久事件按发生先后排在同一列
    app.bus.observe(lambda e: timeline.append(e) if e["event"] in durable else None)
    await app.agent.run_turn("上海今天天气怎么样", session_id="main")
    evs = [x for x in timeline if x["type"] == "event"]
    names = [x["event"] if x["type"] == "event" else "reasoning" if x["channel"].startswith("reasoning:") else "text" for x in timeline]

    # 实时：第一步的思考在工具开始前推完，第二步的思考在正文之前
    assert names.index("reasoning") < names.index(DELTA_REASONING_DONE) < names.index(DELTA_TOOL_STARTED)
    last_done = max(i for i, n in enumerate(names) if n == DELTA_REASONING_DONE)
    assert last_done < names.index("text")
    rs = [x for x in timeline if x["type"] == "stream.frame" and x["channel"].startswith("reasoning:")]
    assert len({(x["message_id"], x["channel"]) for x in rs}) == 2 and all(x["session_id"] == "main" for x in rs)
    streamed = streamed_text(rs, channel="reasoning")
    assert "上海今天的天气预报" in streamed and KEY not in streamed  # 推出去的和正文一样遮过 key
    dones = [e["payload"] for e in evs if e["event"] == DELTA_REASONING_DONE]
    assert len(dones) == 2 and all(d["ended_at"] >= d["started_at"] and d["duration_ms"] == d["ended_at"] - d["started_at"] for d in dones)
    assert len({e["seq"] for e in evs}) == len(evs)  # 持久事件同一套 seq：重连能补

    # 工具事件带一行人话和步号
    st = next(e["payload"] for e in evs if e["event"] == DELTA_TOOL_STARTED)
    cp = next(e["payload"] for e in evs if e["event"] == DELTA_TOOL_COMPLETED)
    assert st["label"] == "正在搜索：上海天气" and st["step"] == 0 and cp["label"] == "搜索了：上海天气"

    # turn.status：想 → 工具 → 想 → 写 → 空闲，只在变化时发
    ts = [(e["payload"]["phase"], e["payload"]["text"]) for e in evs if e["event"] == TURN_STATUS]
    assert [p for p, _ in ts] == ["thinking", "tool", "thinking", "writing", "idle"]
    assert ts[1][1] == "正在搜索：上海天气" and ts[0][1] == "正在思考"

    # 同轮第二步：上一步（带工具调用）的思考挂在 _reasoning 上，交给 llm 按服务商决定交回还是去掉
    step2 = fake_llm.calls[1]["messages"]
    assert any(m.get("_reasoning") and "上海今天的天气预报" in m["_reasoning"] for m in step2 if m["role"] == "assistant")

    # chat.history：思考和工具一起取回，按步排
    rpc = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    msgs = (await rpc.call("chat.history", {"session_id": "main"}))["messages"]
    a = [m for m in msgs if m["role"] == "assistant"][-1]
    assert a["text"] == "多云转小雨，出门带把伞。"
    assert [b["step"] for b in a["reasoning"]] == [0, 1]
    assert "上海今天的天气预报" in a["reasoning"][0]["text"] and KEY not in json.dumps(a["reasoning"])
    assert a["reasoning"][1]["text"] == THINK2 and a["reasoning"][1]["duration_ms"] is not None
    assert a["tools"][0]["step"] == 0 and a["tools"][0]["label"] == "搜索了：上海天气"

    # 下一轮：之前的思考一个字都不进给模型的上下文
    fake_llm.push("好的。")
    await app.agent.run_turn("谢谢", session_id="main")
    nxt = json.dumps(fake_llm.calls[-1]["messages"], ensure_ascii=False)
    assert "上海今天的天气预报" not in nxt and THINK2 not in nxt and "_reasoning" not in nxt and "reasoning_content" not in nxt


async def test_history_shows_live_thinking_before_text(app, fake_llm, stream_frames):
    """还在想、一个字没写：chat.history 返回这一步的思考快照（streaming 空正文），刷新后不丢；快照等于消息流里已流出的思考前缀。"""
    gate, half = asyncio.Event(), asyncio.Event()

    async def chat(messages, *, on_text=None, on_reasoning=None, **kw):
        fake_llm.calls.append({"messages": messages, **kw})
        on_reasoning("正在琢磨")
        half.set()
        await gate.wait()
        on_reasoning("怎么回。")
        on_reasoning(None)
        await on_text("回好了。")
        from pam.model.llm import LLMResult
        return LLMResult(text="回好了。", tool_calls=[], model="fake-model", usage={})

    fake_llm.chat = chat
    rpc = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    turn = asyncio.create_task(app.agent.run_turn("在吗", session_id="main"))
    await half.wait()
    snap = (await rpc.call("chat.history", {"session_id": "main"}))["messages"][-1]
    before = streamed_text(stream_frames, channel="reasoning")
    assert snap["role"] == "assistant" and snap["streaming"] is True and snap["text"] == ""
    assert snap["reasoning"][0]["ended_at"] is None
    gate.set()
    await turn
    assert snap["reasoning"][0]["text"] == before == "正在琢磨"
    assert streamed_text(stream_frames, channel="reasoning") == "正在琢磨怎么回。"
    done = [m for m in (await rpc.call("chat.history", {"session_id": "main"}))["messages"] if m["role"] == "assistant"][-1]
    assert done["text"] == "回好了。" and done["reasoning"][0]["text"] == "正在琢磨怎么回。" and "streaming" not in done


async def test_stopped_while_thinking_keeps_the_thinking(app, fake_llm):
    """想到一半被停下：已经想过的照样入库（空正文的半截消息挂着），回看还在。"""
    half = asyncio.Event()

    async def chat(messages, *, on_text=None, on_reasoning=None, **kw):
        on_reasoning("先看看他的日程")
        half.set()
        await asyncio.Event().wait()

    fake_llm.chat = chat
    turn = asyncio.create_task(app.agent.run_turn("明天有什么安排", session_id="main"))
    await half.wait()
    assert app.agent.cancel("main")
    await asyncio.gather(turn, return_exceptions=True)
    rpc = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    msgs = (await rpc.call("chat.history", {"session_id": "main"}))["messages"]
    assert any(b["text"] == "先看看他的日程" for m in msgs if m["role"] == "assistant" for b in m.get("reasoning", []))


# ---------- 识图手动开关 ----------

async def test_vision_manual_toggle_overrides_auto(mapp, server):
    from pam.conf.config import SRC_PREFIX

    sid = (await add(mapp, server, "v", KEY_A))["id"]
    model, images = SRC_PREFIX + sid, mapp.llm.sources.images
    auto = images.auto(model)
    view = await mapp.rpc_call("models.prefs.set", {"id": sid, "vision": not auto})
    row = next(s for s in view["sources"] if s["id"] == sid)
    assert row["vision"] == {"on": not auto, "auto": auto, "manual": not auto}
    assert await images.sees(model) is (not auto)
    await mapp.rpc_call("models.prefs.set", {"id": sid, "vision": True})
    assert await images.sees(model) is True
    view = await mapp.rpc_call("models.prefs.set", {"id": sid, "vision": None})  # 回到自动判断
    assert next(s for s in view["sources"] if s["id"] == sid)["vision"] == {"on": auto, "auto": auto, "manual": None}


async def test_prefs_rejects_bad_values(app):
    from pam.model.model_sources import SourceError

    with pytest.raises(SourceError):
        app.model_sources.set_prefs(PLATFORM, {"vision": "yes"})
    with pytest.raises(SourceError):
        app.model_sources.set_prefs("nope", {"thinking": False})


# ---------- 一行摘要 ----------

def test_step_labels():
    assert steplabel.label("web_search", {"query": "上海天气"}) == "正在搜索：上海天气"
    assert steplabel.label("web_fetch.open", {"url": "https://www.x.com/a/b"}, done=True, web={"title": "人民网首页"}) == "读了：人民网首页"
    assert steplabel.label("web_fetch.open", {"url": "https://www.x.com/a/b"}) == "正在读：www.x.com/a/b"
    assert steplabel.label("exec.run", {"command": "npm test"}, lang="en") == "Running: npm test"
    assert steplabel.label("phone.use", {"task": "查一下快递到哪了"}) == "正在操作手机：查一下快递到哪了"
    assert steplabel.label("file.read", {"path": "/ws/USER.md"}, done=True) == "读了：USER.md"
    assert len(steplabel.label("web_search", {"query": "很长" * 100})) <= 60


def test_failed_step_says_what_did_not_work_and_why():
    """没做成的步骤说清没做成什么、原因一句话（不是「处理了」配一个叉）；没批准 / 停下了按状态说。"""
    to = {"action": "send", "to": ["小周"], "body": "x"}
    assert steplabel.label("message.use", to) == "正在发消息给：小周"
    assert steplabel.label("message.use", to, status="ok") == "发了消息给：小周"
    why = steplabel.reason({"error": "HubError: 对方没有开通私信。请先加好友", "status": "failed"})
    assert why == "对方没有开通私信"
    assert steplabel.label("message.use", to, status="error", why=why) == "没发出去：小周 · 对方没有开通私信"
    assert steplabel.label("message.use", to, status="denied") == "没批准，没做：小周"
    assert steplabel.label("web_search", {"query": "天气"}, status="error", why="工具超时（30s）") == "没搜成：天气 · 工具超时（30s）"
    assert steplabel.label("goal.list", {}, status="error") == "没做成：目标"
    assert steplabel.label("goal.list", {}, status="cancelled", lang="en") == "Stopped: goals"
    assert steplabel.reason('{"error": "RuntimeError: relay down", "x": 1}') == "relay down"
    assert steplabel.reason("没有这个联系人") == "没有这个联系人"
    assert len(steplabel.reason({"error": "长" * 100})) <= 41


def test_every_registered_tool_has_words_never_internal_name(app):
    """每个注册的工具（含各个动作）在步骤行里要么有人话、要么走通用说法；中文界面上不出现工具的内部名（ui-trace 第 3 块：「处理了：message」）。"""
    import re

    leaked = []
    for t in app.tools._tools.values():
        for n in ([f"{t.name}.{a}" for a in t.actions] if t.actions else [t.name]):
            words = {n, t.name, *n.split(".")} - {""}
            for st in ("running", "ok", "error", "denied", "cancelled"):
                s = steplabel.label(n, {}, status=st)
                if {w for w in re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", s)} & words:
                    leaked.append((n, st, s))
    assert not leaked, leaked[:20]
