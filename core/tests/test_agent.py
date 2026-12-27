# 对话、工具、事件、compaction、/stop、斜杠命令
import asyncio
import json

from conftest import finish, step_of, streamed_text, tool_call, prompt_of


def events(app, prefix=""):
    return [e["event"] for e in app.bus.since(0, limit=10000) if e["event"].startswith(prefix)]


async def test_chat_with_tools_and_delta_events(app, fake_llm, stream_frames):
    app.memory.append("用户住在上海，喜欢简短回答")
    fake_llm.push(tool_call("memory__search", queries=["上海", "住在哪"]), tool_call("Device.Invoke", node_id="echo", command="echo", params={"text": "hi"}),
                  "你住在上海。echo 回显 hi。")
    r = await app.agent.run_turn("我住在哪个城市？顺便 echo 一下 hi", session_id="main")
    assert r["status"] == "done"
    assert "上海" in r["text"]
    assert [c["name"] for c in r["tool_calls"]] == ["memory.search", "device.invoke"]  # 旧名/大小写归一到新的工具显示名
    assert "上海" in r["tool_calls"][0]["content"]
    assert json.loads(r["tool_calls"][1]["content"])["result"]["text"] == "hi"
    # 系统提示包含 SOUL；记忆不再按本轮原话自动检索进提示，上海只经模型调的 memory.search 拿到（上面断言了工具结果）
    sys_prompt = prompt_of(fake_llm.calls[0]["messages"])
    assert "SOUL" in sys_prompt and "上海" not in sys_prompt
    ev = events(app, "delta.")
    for name in ("delta.message_start", "delta.tool_started", "delta.tool_completed", "delta.message_done", "delta.turn_done"):
        assert name in ev
    assert "delta.text_append" not in ev and "上海" in streamed_text(stream_frames)  # 正文只经 stream v2 推出，不进事件表
    # 第二次调用模型时历史里带 assistant tool_calls 与 tool 结果
    msgs = fake_llm.calls[1]["messages"]
    assert any(m.get("tool_calls") for m in msgs) and any(m["role"] == "tool" for m in msgs)


async def test_side_chat_new_session(app, fake_llm):
    fake_llm.push("旁聊回答")
    r = await app.agent.run_turn("问个旁的")
    assert r["session_id"] != "main"
    assert app.session_store.session(r["session_id"])["kind"] == "side"


async def test_max_steps(app, fake_llm):
    app.cfg.max_steps = 2
    fake_llm.responder = lambda m, r, t: tool_call("cron.list")
    r = await app.agent.run_turn("循环", session_id="main")
    assert r["status"] == "max_steps"


async def test_compaction(app, fake_llm, monkeypatch):
    from compaction_fakes import set_budget

    for i in range(6):
        fake_llm.push("回答" * 60)
        await app.agent.run_turn(f"第{i}个问题 " + "x" * 50, session_id="main")
    fake_llm.queue.clear()
    comp = app.agent.compaction
    fixed = comp._fixed_tokens(*comp._fixed_context("main", None, None))
    before = comp.measure("main", comp._compact_rows("main"))
    # 预算按实测固定开销缩放：回合开头 history 超过 hard 触发同步压，压完固定开销 + 保留原文低于 trigger，不再补一轮后台压。
    set_budget(monkeypatch, trigger=fixed + 900, hard=before - 1)

    flush_prompts: list[str] = []

    def responder(m, role, t):
        if step_of(m) == "memory_flush/flush":
            # 小预算下对话按 flush 模型的 input_max 分段、每段各调一次 flush；只让带开头那段的调用交出条目
            flush_prompt = prompt_of(m)
            flush_prompts.append(flush_prompt)
            if "第0个问题" not in flush_prompt:
                return finish(entries=[])
            return finish(entries=[{"kind": "fact", "text": "用户连续问了六个编号问题"}])
        if role == "compaction":
            summary_payload = {
                "goal": ["用户问了很多问题"], "constraints_preferences": [],
                "progress": {"done": [], "in_progress": [], "blocked": []},
                "key_decisions": [], "next_steps": [], "critical_context": [],
            }
            return json.dumps(summary_payload, ensure_ascii=False)
        return "ok"

    fake_llm.responder = responder
    await app.agent.run_turn("新问题", session_id="main")
    s = app.session_store.session("main")
    assert "## 目标" in s["summary"] and "用户问了很多问题" in s["summary"]  # 六节 JSON 由 compaction_summary.render_summary 拼成文字
    n_old = app.db.one("SELECT COUNT(*) AS n FROM messages WHERE compacted=1")["n"]
    assert n_old > 0
    assert "delta.compaction_done" in events(app, "delta.compaction")
    # 摘要替换一段历史区间：compactions 记首末消息，摘要作为隐藏消息留在原位置
    cp = app.db.one("SELECT * FROM compactions")
    assert cp["replaced"] == n_old and cp["flushed"] == 1 and cp["first_message_id"] and cp["last_message_id"]
    assert any("第0个问题" in flush_prompt for flush_prompt in flush_prompts)
    roles = [c["role"] for c in fake_llm.calls]
    assert roles.index("flush") < roles.index("compaction")  # 先 flush 再压缩，且用便宜模型角色
    # 压缩前 flush 追加到当天日记
    assert "用户连续问了六个编号问题" in app.ws.read(f"memory/{app.memory.today()}.md")
    last = fake_llm.calls[-1]["messages"]
    assert any("[早前对话摘要]" in (x.get("content") or "") and "用户问了很多问题" in x["content"] for x in last[1:])
    assert "刚刚压缩过上下文" in prompt_of(last)  # 压缩后提示重读 todo
    # 再一轮：after_compaction 只出现一次
    await app.agent.run_turn("再问", session_id="main")
    assert "刚刚压缩过上下文" not in prompt_of(fake_llm.calls[-1]["messages"])


async def test_stop_cancels_turn(app, fake_llm):
    started = asyncio.Event()

    async def hook(msgs):
        started.set()
        await asyncio.sleep(10)

    fake_llm.hook = hook
    t = asyncio.create_task(app.agent.run_turn("慢慢说", session_id="main"))
    await started.wait()
    r = await app.agent.run_turn("/stop", session_id="main")
    assert "已停止" in r["text"]
    res = await t
    assert res["status"] == "cancelled"
    done = [e for e in app.bus.since(0, 10000) if e["event"] == "delta.turn_done"]
    assert done[-1]["payload"]["status"] == "cancelled"


async def test_stop_from_another_client_cancels_the_turn(app, fake_llm):
    """另一台端 / 另一条 RPC 连进来点停止（chat.cancel → agent.cancel）：不再靠 kv stop:<sid> 标志 + 0.5s 轮询，
    停止当场置 cancel_event 并落 turns.stop_how（块1，C1-04）。"""
    started = asyncio.Event()

    async def hook(msgs):
        started.set()
        await asyncio.sleep(10)

    fake_llm.hook = hook
    t = asyncio.create_task(app.agent.run_turn("慢慢说", session_id="main"))
    await started.wait()
    assert app.agent.cancel("main", how="user") is True
    res = await asyncio.wait_for(t, 5)
    assert res["status"] == "cancelled"
    assert app.db.kv_get("stop:main") is None  # 停止不再写 kv（这条通道已删）


async def test_slash_commands(app, fake_llm):
    fake_llm.push("hi")
    await app.agent.run_turn("hello", session_id="main")
    for cmd in ("/status", "/usage", "/subagents", "/latest", "/activity", "/clear"):
        r = await app.agent.run_turn(cmd, session_id="main")
        assert r["status"] == "slash" and r["text"]
    assert app.session_store.history("main") == []  # /clear 同「清空对话」：记分界点，之前的不进上下文，消息本身还在（chat_clear）
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main'")["n"] > 0
