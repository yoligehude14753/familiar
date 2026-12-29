# tools / subagent 领域（B:tools-subagent-prompts）：块序、policy 读取与热改、审批只能加严、一键选项规则、只挂最新选项卡、
# artifact.publish（含子 agent）、chat.vet（R5：原 claim_guard）、子 agent 层数/并发/超时、spawn_rule 文本来自注册表。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_tools_prompts.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from conftest import agent_tasks, chat_rows, prompt_of, schema_names, streamed_text, tool_call, wait_background
from pam.base import design
from pam import prompts
from pam.jobs.run_clock import waiting_approval
from pam.tasking.sentinel import effective_approval
from pam.base.tool_api import Tool, ToolContext


@pytest.fixture
def override(tmp_path):
    saved = dict(design._state)
    d = tmp_path / "design"
    design.configure(d)

    def write(rel: str, text: str) -> None:
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    yield write
    design._state.update(saved)


def order(layout: str, *blocks: str) -> list[int]:
    seq = prompts.LAYOUTS[layout]
    return [seq.index(b) for b in blocks]


def test_layout_order():
    for lay in ("user_chat", "side_chat"):
        # 0.3.9.5 提示词瘦身后 shared/outputs 并入 shared/artifacts，user_chat/offer_options 并入 shared/presentations
        o = order(lay, "shared/tools", "shared/artifacts", "shared/subagents", "shared/browser_routing", "shared/presentations", "shared/approvals", "shared/safety")
        assert o == sorted(o), lay
    o = order("scheduler_worker", "shared/tools", "shared/artifacts", "shared/browser_routing_detached", "shared/safety_detached",
              "shared/approvals_detached", "scheduler_worker/detached_rules", "shared/skills_connectors", "shared/runtime_files")
    assert o == sorted(o)
    assert order("subagent", "shared/tools", "shared/artifacts") == sorted(order("subagent", "shared/tools", "shared/artifacts"))
    for lay in ("subagent", "proactive_delivery"):
        assert "shared/approvals" not in prompts.LAYOUTS[lay] and "shared/browser_routing" not in prompts.LAYOUTS[lay]
    assert "shared/presentations" in prompts.LAYOUTS["proactive_delivery"]  # 投递回合不做文件，不拼 shared/artifacts
    assert not any({"shared/outputs", "user_chat/offer_options"} & set(bs) for bs in prompts.LAYOUTS.values())


def test_policy_read_and_override(override):
    assert design.policy("tools").get("options.max_per_message", 0) == 1
    assert design.policy("subagent").get("max_depth", 0) == 2
    override("policies/tools.toml", "[options]\nmax_options = 3\n")
    pol = design.policy("tools")
    assert pol.get("options.max_options", 4) == 3 and pol.get("options.max_option_chars", 0) == 20  # 按键深合并


def test_approval_only_tightens(override):
    assert effective_approval("message.use", "ask") == "ask"
    assert effective_approval("pam.exec", "never") == "never"
    override("policies/tools.toml", '[approval]\nextra_outward_tools = ["pam.exec", "checkout.submit"]\nextra_payment_tools = ["message.use"]\n')
    assert effective_approval("pam.exec", "never") == "ask"
    assert effective_approval("checkout.submit", "payment") == "payment"  # 不会被降成 ask
    assert effective_approval("message.use", "ask") == "payment"


async def test_extra_outward_tool_gets_card(app, override):
    override("policies/tools.toml", '[approval]\nextra_outward_tools = ["demo.ping"]\n')

    async def ping(app_, ctx, a):
        return {"ok": True}

    app.tools.register(Tool("demo.ping", "测试", {"type": "object"}, ping, approval="never"))
    app.sentinel.timeout_s = 0.2
    out = await app.tool_executor.exec_tool("c1", "demo.ping", {}, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m1")
    assert out["status"] == "denied" and out["approval"]["decision"] == "timed_out"


def test_approval_timeout_from_policy(app, override):
    app.sentinel.timeout_s = None
    override("policies/approvals.toml", "timeout_s = 42\n")
    assert app.sentinel.timeout_s == 42
    override("policies/tools.toml", "[approval]\ntimeout_s = 7\n")
    assert app.sentinel.timeout_s == 42  # 等待时长归 approvals.toml（cards-approval），tools.toml 里写了也不认


async def test_create_options_policy(app, override):
    # 每次调用一个新的 ctx（各算一轮）：同一个 ctx 里第二组选项会报错（cards-widgets W02）
    run = lambda **a: app.tool_executor.exec_tool("c", "widget.options", a, ToolContext(session_id="main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m")  # noqa: E731
    assert (await run(options=["发给李雷"]))["status"] == "ok"  # 主聊天允许单个提议
    assert "最多 20" in (await run(options=["这是一个特别特别特别特别特别特别长的选项文字"]))["content"]
    assert (await run(options=["发给李雷", "算了"]))["status"] == "ok"  # 旧的「不用 / 算了」词表已删：选项文字全由模型写，不认词
    dctx = ToolContext(session_id="main", audience="delivery", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert (await app.tool_executor.exec_tool("c", "widget.options", {"options": ["好"]}, dctx, "m"))["status"] == "error"
    override("policies/tools.toml", '[options]\nmax_option_chars = 0\n')
    assert (await run(options=["算了", "这是一个特别特别特别特别特别特别长的选项文字"]))["status"] == "ok"


async def test_only_latest_option_card_binds(app, fake_llm):
    fake_llm.push(tool_call("widget.options", options=["改成周六"]), tool_call("widget.options", options=["发给李雷", "发给韩梅梅"]), "要发给谁？")
    res = await app.agent.run_turn("帮我约饭", session_id="main")
    opts = [p for p in res["presentations"] if p["kind"] == "option"]
    # cards-widgets W02（#108）：本轮已有一组时第二次调用直接报错，所以挂上的是第一组
    assert len(opts) == 1 and [o["text"] for o in opts[0]["data"]["options"]] == ["改成周六"]
    assert "已经有一组选项" in next(t for t in res["tool_calls"] if t["name"] == "widget.options" and t["status"] == "error")["content"]
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE kind='option' AND message_id IS NULL")["n"] == 0  # 旧的不会挂到以后的回复
    fake_llm.push("好的。")
    assert (await app.agent.run_turn("嗯", session_id="main"))["presentations"] == []


async def test_artifact_publish_old_file(app, fake_llm):
    app.ws.write("reports/上月周报.md", "# 上月周报\n- 一\n")
    fake_llm.push("这是上月那份。")
    await app.agent.run_turn("先随便聊聊", session_id="main")  # 文件不是下一轮写的，collect 不会再扫到它
    fake_llm.push(tool_call("artifact.publish", path="reports/上月周报.md", title="上月周报"), "找到了，上月那份在这里。")
    res = await app.agent.run_turn("把上月周报再发我一下", session_id="main")
    files = [p for p in res["presentations"] if p["kind"] == "file"]
    assert len(files) == 1 and files[0]["data"]["path"] == "reports/上月周报.md" and files[0]["data"]["title"] == "上月周报"
    out = next(t for t in res["tool_calls"] if t["name"] == "artifact.publish")
    assert json.loads(out["content"])["embed_token"].startswith("[[widget:")
    bad = await app.tool_executor.exec_tool("c", "artifact.publish", {"path": "nope.pdf"}, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    assert bad["status"] == "error"


async def test_subagent_publish_reaches_parent(app, fake_llm):
    app.ws.write("notes/旧清单.md", "# 清单\n- 牛奶\n")

    def responder(messages, role, tools):
        if role == "subagent":
            if not tool_msgs(messages):
                return tool_call("artifact.publish", path="notes/旧清单.md")
            return "清单已挂成卡。"
        if any("[后台更新] 子 agent" in (m.get("content") or "") for m in messages if m["role"] == "user"):
            return "清单在这里。"
        if not tool_msgs(messages):
            return tool_call("subagent.spawn", task="把 notes/旧清单.md 挂成文件卡交回")
        return "已派出清单任务。"

    fake_llm.responder = responder
    res = await app.agent.run_turn("把旧清单给我", session_id="main")
    assert res["status"] == "done"  # 可见父轮不再等子 agent，结果另起 handoff
    await wait_background(app)
    cards = app.db.all("SELECT p.session_id, p.message_id, m.session_id AS host_session_id FROM presentations p LEFT JOIN messages m ON m.message_id=p.message_id WHERE p.kind='file'")
    assert len(cards) == 1 and cards[0]["session_id"] == "main" and cards[0]["host_session_id"] == "main"
    row = app.db.one("SELECT result FROM subagents")
    assert "[[widget:" in row["result"]
    assert any("清单在这里" in r["content"] for r in app.session_store.history("main") if r["role"] == "assistant")


async def test_vet_sees_card_facts_and_leaves_consistent_reply(app, fake_llm, vet_on):
    """挂了文件卡再说「发给你了」：事实表写明这张卡（格式、名字），核对模型判一致就原样发出；没有额外的补一步。"""
    fake_llm.push(tool_call("file.write", path="outputs/周报.md", content="# 周报"), "写好了，已经发给你了。")
    seen = vet_on(consistent=True)
    res = await app.agent.run_turn("做个周报", session_id="main")
    assert [p["data"]["path"] for p in res["presentations"] if p["kind"] == "file"] == ["outputs/周报.md"]
    assert res["text"] == "写好了，已经发给你了。" and len(seen) == 1
    assert "file（md）" in seen[0] and "周报.md" in seen[0] and "file.write `outputs/周报.md` —— 成功" in seen[0]
    assert not app.db.all("SELECT 1 FROM messages WHERE meta LIKE '%claim_guard%'")
    assert len([c for c in fake_llm.calls if c["role"] == "chat"]) == 2  # 不补一步


async def test_vet_disabled_never_calls_the_checker(app, fake_llm, vet_on, monkeypatch):
    from pam.turn import vet

    seen = vet_on(consistent=False, reply="不该被用到")
    monkeypatch.setitem(vet.DEFAULTS, "enabled", False)
    fake_llm.push(tool_call("file.write", path="outputs/周报.md", content="# 周报"), "已经发给你了。")
    res = await app.agent.run_turn("做个周报", session_id="main")
    assert res["status"] == "done" and res["text"] == "已经发给你了。" and not seen


def test_spawn_rule_from_registry(app, override):
    assert "subagent.spawn" in app.tools.display_names("subagent", 1)
    assert "subagent.spawn" not in app.tools.display_names("subagent", 2)
    override("policies/subagent.toml", "max_depth = 1\n")
    assert "subagent.spawn" not in app.tools.display_names("subagent", 1)
    assert "subagent.spawn" in app.tools.display_names("chat", 0)


async def test_subagent_limits(app, fake_llm, override):
    ctx = ToolContext(session_id="main", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    override("policies/subagent.toml", "max_depth = 2\nrun_timeout_s = 0.3\n")
    override("policies/runs.toml", "[runs]\nsubagents_per_session = 1\n")
    gate = asyncio.Event()

    async def slow(*a, **k):
        await gate.wait()
        return type("R", (), {"text": "x", "tool_calls": [], "usage": None, "model": "fake"})()

    real = fake_llm.chat
    fake_llm.chat = slow
    try:
        first = await app.subagents.spawn(ctx, "慢活", target_node_id=None)
        assert first["status"] == "running"
        second = await app.subagents.spawn(ctx, "再来一个", target_node_id=None)  # 名额满了排队，不报错（T-025）
        assert "error" not in second and second["status"] == "queued" and second["position"] == 1
        await app.subagents.wait("main")
    finally:
        gate.set()
        fake_llm.chat = real
        await wait_background(app)  # 父聊天交回和回合后检查也要在本轮事件循环关闭前结束。
    rows = {r["agent_id"]: r for r in app.db.all("SELECT agent_id, status, error FROM subagents")}
    assert all(rows[x["agent_id"]]["status"] == "failed" and rows[x["agent_id"]]["error"].startswith("做太久") for x in (first, second))
    deep = ToolContext(session_id="main", depth=2, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "嵌套到此为止" in (await app.subagents.spawn(deep, "x", target_node_id=None))["error"]


def test_subagent_cannot_reach_approval_tools(app):

    names = {t.name for t in app.tools.for_audience("subagent", depth=1)}
    for n in ("message.use", "mail.use", "device.invoke", "phone.sms", "phone.notifications", "browser.browse", "browser"):
        assert n not in names
    assert {t.name for t in app.tools.all() if t.approval != "never" or t.approval_fn} <= {"message.use", "mail.use", "device.invoke", "phone.sms", "phone.notifications", "browser", "calendar.use", "skill_install"}


async def test_protected_files_readonly_for_subagent(app):
    ctx = ToolContext(session_id="main", audience="subagent", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    for f in ("AGENTS.md", "TOOLS.md"):
        out = await app.tool_executor.exec_tool("c", "file.write", {"path": f, "content": "x", "mode": "append"}, ctx, "m")
        assert out["status"] == "error" and "只读" in out["content"]


# ---------- 浏览器：提示词迁出代码、browser.submit 审批 ----------
from test_browser import FakeRuntime, tool_msgs, worker_of  # noqa: E402
from pam.browser.agent import PLANNER_TOOLS, desc, tool  # noqa: E402
from pam.browser.manager import get_manager  # noqa: E402


@pytest.fixture
async def bmgr(app):
    m = get_manager(app)
    m.runtime_factory = FakeRuntime.start
    yield m
    await m.shutdown()


def test_browser_prompts_from_registry(app, override):

    assert "browser.submit" in PLANNER_TOOLS and "批准后才点" in desc("browser.submit")
    browser_name = "browser"
    wire = browser_name.replace(".", "__")
    d = lambda: next(s["function"]["description"] for s in app.tools.openai_schemas(only=[browser_name], audience="chat") if s["function"]["name"] == wire)  # noqa: E731
    assert d().startswith(f"[{browser_name}] " + desc("browser"))
    override("browser/tool_descs.md", "## browser\n派浏览器去做。\n")
    assert d().startswith(f"[{browser_name}] 派浏览器去做。")  # 热加载
    assert tool("browser.observe", {})["function"]["description"].strip()  # 覆盖文件缺这一节：用包内默认


async def test_browser_submit_needs_approval(app, fake_llm, bmgr, override):
    override("browser/worker.md", "浏览器 agent（覆盖版）。窗口：{{task_id}}")
    override("policies/tools.toml", "[browser]\nmax_steps = 6\n")
    systems = []

    def responder(messages, role, tools):
        if worker_of(tools):
            systems.append(prompt_of(messages))
            done = [json.loads(m["content"]) for m in tool_msgs(messages)]
            if not done:
                return tool_call("browser__submit", tab="t1", intent="在这篇笔记下发表评论", fields=[{"label": "评论", "value": "写得真好"}], submit_ref="e9")
            return tool_call("browser__report", status="blocked", reason="approval_denied", summary=f"没发：{done[-1]['outcome']}")
        return "好"

    fake_llm.responder = responder

    async def deny():
        for _ in range(100):
            rows = app.sentinel.list("pending")
            if rows:
                app.sentinel.decide(rows[0]["approval_id"], "deny")
                return rows[0]
            await asyncio.sleep(0.05)

    d = asyncio.ensure_future(deny())
    out = await bmgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "评论一下"})
    e = bmgr.entries[out["task_id"]]
    await asyncio.wait_for(e.run, 10)
    apr = await d
    pay = json.loads(apr["payload"])
    assert apr["tool"] == "browser.submit" and pay["intent"] == "在这篇笔记下发表评论" and pay["submission"] == "评论：写得真好"
    assert pay["domain"] == "shop.example" and json.loads(apr["scope"])["domain"] == "shop.example"
    assert "not_submitted" in e.last_report["summary"]
    assert not [a for a in e.runtime.acts if a.get("intent") == "在这篇笔记下发表评论"] if e.runtime else True
    assert systems and systems[0].startswith("浏览器 agent（覆盖版）。窗口：browser-task:")
    assert bmgr.entries[out["task_id"]].task  # 窗口还在


def test_browser_steps_from_policy(override, monkeypatch):
    """策略文件是唯一的家：它里面写了的值优先于旧环境变量（familiar.env > 策略文件覆盖 > 旧环境变量 > 默认）。"""
    from pam.browser import agent as bagent

    monkeypatch.delenv("PAM_BROWSER_MAX_STEPS", raising=False)
    assert bagent.max_steps() == 60 and bagent.specialist_steps() == 20
    override("policies/tools.toml", "[browser]\nmax_steps = 12\nspecialist_steps = 5\n")
    assert bagent.max_steps() == 12 and bagent.specialist_steps() == 5
    monkeypatch.setenv("PAM_BROWSER_MAX_STEPS", "7")
    assert bagent.max_steps() == 12  # 策略文件里写了的优先于旧环境变量


async def test_browser_task_card_binds_without_token(app, fake_llm, bmgr):
    def responder(messages, role, tools):
        if worker_of(tools):
            return tool_call("browser__report", status="completed", summary="看过了")
        if any("browser_task_id" in (m.get("content") or "") for m in messages if m["role"] == "user"):
            return "看过了。"
        if tool_msgs(messages):
            return "在看了。"  # 没写 embed_token
        return tool_call("browser__browse", task_id="new", task="看一下 https://shop.example/cart", title="看购物车")

    fake_llm.responder = responder
    r = await app.agent.run_turn("看看购物车", session_id="main")
    cards = [p for p in r["presentations"] if p["kind"] == "browser_task"]
    assert len(cards) == 1


# ---------- 审查修复（#tools-subagent-prompts-3） ----------
async def test_subagent_file_after_parent_turn_gets_card(app, fake_llm):
    """父轮已结束、子 agent 才写完 outputs/：卡建在主聊天、token 带回，handoff 回合的回复挂上（模型没抄 token）。"""
    fake_llm.push("好的，我去查。")
    await app.agent.run_turn("帮我调研一下", session_id="main")
    fake_llm.push(tool_call("file.write", path="outputs/调研.md", content="# 调研"), "写好了，在 outputs/调研.md。",  # 子 agent
                  "调研写好了。")  # 主聊天 handoff 回合
    spawned = await app.subagents.spawn(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "写调研报告存进 outputs/", target_node_id=None)
    await app.subagents.tasks[spawned["agent_id"]]
    for _ in range(100):
        if not agent_tasks():
            break
        await asyncio.sleep(0.05)
    await asyncio.gather(*list(agent_tasks()))
    cards = app.db.all("SELECT p.*, m.session_id AS msid FROM presentations p JOIN messages m ON m.message_id=p.message_id WHERE p.kind='file'")
    assert len(cards) == 1 and cards[0]["msid"] == "main" and cards[0]["session_id"] == "main"
    row = app.db.one("SELECT result FROM subagents")
    assert "[[widget:" in row["result"] and "sub_" not in app.subagents.handoff_text({**row, "agent_id": "sub_x", "title": "t", "status": "succeeded", "error": None})


async def test_image_card_is_counted_in_facts(app, fake_llm, vet_on):
    """发了图片卡再说「图发你了」：事实表里有一张 image 卡；纯聊天、没动手的「周报做好了。已经发给你了。」不再被删句也不核对。"""
    seen = vet_on(consistent=True)
    fake_llm.push("周报做好了。已经发给你了。")
    res = await app.agent.run_turn("做个周报", session_id="main")
    assert res["text"] == "周报做好了。已经发给你了。" and not seen  # 代码不再按词删句
    app.ws.write("outputs/a.png", "x")
    fake_llm.push(tool_call("widget.image", path="outputs/a.png", caption="图"), "图发你了。")
    await app.agent.run_turn("出张图", session_id="main")
    assert len(seen) == 1 and "image" in seen[0]


def test_spawn_depth_is_hard_capped_at_two(app, override):
    names = lambda d: app.tools.display_names("subagent", d)  # noqa: E731
    assert "subagent.spawn" in names(1) and "subagent.spawn" not in names(2)
    override("policies/subagent.toml", "max_depth = 3\n")  # policy can tighten or request more, contract still caps at 2
    assert "subagent.spawn" in names(1) and "subagent.spawn" not in names(2) and "subagent.spawn" not in names(3)


async def test_subagent_timeout_cancels_children(app, fake_llm, override, monkeypatch):
    from types import SimpleNamespace
    from pam.jobs import run_clock

    override("policies/subagent.toml", "max_depth = 2\nrun_timeout_s = 0.4\n")
    gate = asyncio.Event()
    # 在第一个阻塞点开始计时，隔离临时库建会话的耗时。即使另一方没到，父任务仍会按原时限超时。
    loop = asyncio.get_running_loop()
    started = None
    reached = set()

    def elapsed():
        return 0.0 if started is None else loop.time() - started

    monkeypatch.setattr(run_clock, "time", SimpleNamespace(monotonic=elapsed))

    async def hold(state):
        nonlocal started
        if started is None:
            started = loop.time()
        reached.add(state)
        await gate.wait()

    async def hook(messages):
        if any("[子任务]\n孙" in (m.get("content") or "") for m in messages):
            with waiting_approval():  # 孙在等确认：不算执行，自己不会超时
                await hold("child_waiting")
        elif any("[子任务]\n协调" in (m.get("content") or "") for m in messages) and tool_msgs(messages):
            await hold("parent_running")

    fake_llm.hook = hook
    coord = {}

    def responder(messages, role, tools):
        task = next((m["content"] for m in chat_rows(messages) if m["role"] == "user" and "[子任务]" in (m.get("content") or "")), "")
        if "[子任务]\n协调" in task and not tool_msgs(messages):
            return tool_call("subagent.spawn", task="孙")
        if "[子任务]\n协调" in task:
            coord["waiting"] = True
            return "等孙级"
        return "x"

    fake_llm.responder = responder
    try:
        top = await app.subagents.spawn(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "协调", target_node_id=None)
        await app.subagents.tasks[top["agent_id"]]
    finally:
        gate.set()
        fake_llm.hook = None
        await wait_background(app)
    assert reached == {"parent_running", "child_waiting"}
    rows = {r["task"]: r for r in app.db.all("SELECT task, status, error FROM subagents")}
    assert "超过 0.4 秒" in rows["协调"]["error"]
    assert rows["协调"]["status"] == "failed" and rows["孙"]["status"] == "cancelled"


async def test_options_en_limit(app, monkeypatch):
    from pam.base import locale as i18n

    monkeypatch.setattr(i18n, "effective", lambda a: "en")
    out = await app.tool_executor.exec_tool("c", "widget.options", {"options": ["Change to Saturday departure"]}, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    assert out["status"] == "ok", out["content"]
    monkeypatch.setattr(i18n, "effective", lambda a: "zh")
    out = await app.tool_executor.exec_tool("c", "widget.options", {"options": ["改成星期六出发然后再顺路去一趟超市买点东西"]}, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    assert "选项太长" in out["content"]


async def test_browser_act_refuses_final_submit(app, fake_llm, bmgr):
    seen = []

    def responder(messages, role, tools):
        if worker_of(tools):
            done = [json.loads(m["content"]) for m in tool_msgs(messages)]
            seen[:] = done
            if not done:
                return tool_call("browser__act", tab="t1", intent="发评论", actions=[{"kind": "click", "look": "点 “发布” 按钮", "effect": "send"}])
            if len(done) == 1:
                return tool_call("browser__act", tab="t1", intent="展开评论框", actions=[{"kind": "click", "look": "点 “评论” 按钮", "effect": "none"}])
            return tool_call("browser__report", status="completed", summary="好")
        return "好"

    fake_llm.responder = responder
    out = await bmgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "评论一下"})
    e = bmgr.entries[out["task_id"]]
    await asyncio.wait_for(e.run, 10)
    assert seen[0]["error"] == "needs_approval" and "browser.submit" in seen[0]["detail"]
    assert "error" not in seen[1] and seen[1]["results"][0]["status"] == "done"  # 单独的“评论”只展开输入框，不拦


def test_browser_submit_card_fields(app):
    from pam.jobs.approval_card import card_of

    c = card_of("browser.submit", {"domain": "x.com", "intent": "发评论", "fields": [{"label": "评论", "value": "好"}], "submission": "评论：好"})
    assert c["intent"] == "发评论" and c["fields"] == [{"label": "评论", "value": "好"}] and c["recipient"] == "x.com"


def test_tool_descs_missing_section_reported(override):
    override("browser/tool_descs.md", "## browser.browse\n派浏览器去做。\n")
    u = next(x for x in design.units() if x["id"] == "tools.browser_tool_descs")
    assert u["effective"] == "override" and "browser.act" in (u["error"] or "")


# ---------- 审查 r4（#tools-subagent-prompts-5）----------
def test_attribution_header_not_sent(app):
    """复用了 grok-build / OpenClaw / Hermes 文本的块：文件头写出处，design.text 剥掉、不进 system prompt。"""
    for rel in ("blocks/shared/tools.md", "blocks/shared/approvals.md", "blocks/shared/subagents.md", "blocks/subagent/who_you_are.md",
                "blocks/subagent/reporting_back.md", "blocks/subagent/spawn_coordinator.md", "blocks/subagent/spawn_leaf.md", "browser/worker.md"):
        assert (design.PROMPTS_DIR / rel).read_text(encoding="utf-8").startswith("<!-- 出处："), rel
        assert "出处" not in design.text(rel), rel
    assert "<!-- 出处" not in app.agent.prompt.build_system("main", "", None)


class _Probe:
    """submit_probe 按步骤返回预设的元素信息（真运行时在页面上算）。"""

    def __init__(self, by_kind: dict):
        self.by_kind = by_kind

    async def submit_probe(self, tab, step, pointer=None):
        return self.by_kind.get(step["kind"] if step["kind"] != "press" else "press:" + step.get("key", ""))

    async def pointer_of(self, tab, step):
        return {"x": 1, "y": 2}


async def _submit_hit(actions, probe, label=""):
    from pam.browser.agent import Loop

    lp = Loop.__new__(Loop)
    lp.label = label
    acts = [{"effect": "none", **x} if x.get("kind") in ("click", "hold", "mouse_down", "mouse_up", "press") else x for x in actions]  # 模型标 none：只剩页面结构保护
    return (await lp._gate_step(probe, {"tab": "t1", "actions": acts}))[0]


async def test_browser_submit_other_paths_blocked(app):
    composer_btn = {"button": True, "label": "", "composer": True, "composer_box": True}
    box = {"editable": True, "multiline": True, "composer": False, "composer_box": True, "search": False}
    # 填好评论框后按回车
    assert await _submit_hit([{"kind": "fill", "ref": "e1", "text": "好"}, {"kind": "press", "key": "Enter"}], _Probe({"fill": box, "press:Enter": box}))
    # 纯图标发送按钮、评论框里的“回复”按钮，用 click / hold / 按下松开
    for k in ("click", "hold", "mouse_down"):
        assert await _submit_hit([{"kind": k, "look": "发送图标"}], _Probe({k: composer_btn}))
    # 有文字的按钮、不是 type=submit：效果只看模型标的 effect（none 放行，send 拦），不读按钮文字
    reply = {"mouse_up": {**composer_btn, "label": "Reply"}}
    assert not await _submit_hit([{"kind": "mouse_move", "look": "x"}, {"kind": "mouse_down"}, {"kind": "mouse_up"}], _Probe(reply))
    assert await _submit_hit([{"kind": "mouse_move", "look": "x"}, {"kind": "mouse_down"}, {"kind": "mouse_up", "effect": "send"}], _Probe(reply))
    # 不拦：搜索框回车、空评论框旁的“评论”（展开输入框）、结账表单的“继续”
    search = {**box, "search": True}
    assert not await _submit_hit([{"kind": "fill", "ref": "e1", "text": "牛奶"}, {"kind": "press", "key": "Enter"}], _Probe({"fill": search, "press:Enter": search}))
    # 12306 出发站这类选择框：「请输入或选择出发站，按回车确认输入」，回车是选中候选，不是对外提交
    picker = {**box, "multiline": False, "composer_box": False, "value": True, "picker": True}
    assert not await _submit_hit([{"kind": "fill", "ref": "e1", "text": "上海"}, {"kind": "press", "key": "Enter"}], _Probe({"fill": picker, "press:Enter": picker}))
    assert await _submit_hit([{"kind": "fill", "ref": "e1", "text": "上海"}, {"kind": "press", "key": "Enter"}], _Probe({"fill": picker, "press:Enter": {**picker, "picker": False}}))
    assert not await _submit_hit([{"kind": "click", "ref": "e2"}], _Probe({"click": {"button": True, "label": "评论", "composer": False, "composer_box": True}}))
    form_btn = {"button": True, "label": "继续", "submit": True, "composer": True, "composer_box": True}
    assert not await _submit_hit([{"kind": "click", "ref": "e3"}], _Probe({"click": form_btn}), label="checkout")
    assert await _submit_hit([{"kind": "click", "ref": "e3"}], _Probe({"click": form_btn}))  # 表单里 type=submit：不按文字放行
    assert await _submit_hit([{"kind": "click", "ref": "e3"}], _Probe({"click": {**form_btn, "label": "订阅"}}))


async def test_browser_act_notes_picker_fill_needs_pick(app):
    """只往选择框里 fill、后面没点候选也没回车：结果里提醒要选中（12306 出发站只打字不算选了站）；接着点了就不提醒。"""
    from pam.browser.agent import Loop

    class Rt(_Probe):
        async def act(self, a):
            return {"results": [], "view": {"tab": "t1", "url": "u", "title": "t"}}

    class Mgr:
        async def runtime(self, entry):
            return rt

        def set_activity(self, entry, intent):
            pass

    picker = {"editable": True, "picker": True, "search": False}
    rt = Rt({"fill": picker, "click": {"button": False, "label": "上海"}})
    lp = Loop.__new__(Loop)
    lp.label, lp.mgr, lp.entry = "", Mgr(), None
    acts = [{"kind": "fill", "ref": "e1", "text": "上海"}]
    out = await lp.t_browser_act({"tab": "t1", "actions": acts})
    assert "选择框" in out.get("note", "") and acts[0]["picker"] is True
    out = await lp.t_browser_act({"tab": "t1", "actions": [{"kind": "fill", "ref": "e1", "text": "上海"}, {"kind": "click", "look": "候选里的上海"}]})
    assert "note" not in out


async def test_subagent_artifact_create_one_card(app, fake_llm):
    """子 agent 用 artifact.create 生成、报告里抄了 token：父回复上只挂一张卡，挂在主聊天。"""
    def responder(messages, role, tools):
        sub = any("[子任务]" in (m.get("content") or "") for m in messages if m["role"] == "user")
        done = tool_msgs(messages)
        if sub:
            if not done:
                return tool_call("artifact.create_file", title="清单", content="- 牛奶")
            tok = json.loads(done[0]["content"])["embed_token"]
            return f"清单做好了 {tok}"
        if not done:
            return tool_call("subagent.spawn", task="做一份购物清单")
        return "清单在这里。"

    fake_llm.responder = responder
    res = await app.agent.run_turn("做个购物清单", session_id="main")
    await wait_background(app)
    cards = app.db.all("SELECT p.session_id, m.session_id AS msid FROM presentations p JOIN messages m ON m.message_id=p.message_id WHERE p.kind='file'")
    assert len(cards) == 1 and cards[0]["msid"] == "main" and cards[0]["session_id"] == "main", (cards, res["status"])
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE kind='file'")["n"] == 1


def test_vet_cards_describe_what_was_attached():
    """事实表里的卡：文件卡记扩展名（网页版记 html）、简报 letter、图片每张一条、浏览器任务卡单列（不算交付了文件）。"""
    from pam.turn import vet

    html = {"kind": "file", "data": {"path": "outputs/a.html", "kind": "web_static", "name": "a.html"}}
    ppt = {"kind": "file", "data": {"path": "outputs/b.pptx"}}
    got = vet.cards([html, ppt, {"kind": "letter", "data": {"title": "简报"}}, {"kind": "image", "data": {"images": [1, 2]}}, {"kind": "browser_task", "data": {"title": "报名"}}])
    assert [(c["kind"], c["format"]) for c in got] == [("file", "html"), ("file", "pptx"), ("letter", "letter"), ("image", "image"), ("image", "image"), ("browser_task", "")]
    assert got[0]["name"] == "a.html" and got[1]["name"] == "b.pptx"
    text = vet.render(vet.build_facts([], [html], acting=lambda n: True))
    assert "file（html）「a.html」" in text and "（一张都没有）" not in text
    assert "（一张都没有）" in vet.render(vet.build_facts([], [], acting=lambda n: True))


async def test_subagent_timeout_keeps_files(app, fake_llm, override):
    """子 agent 超时前已写进 outputs/ 的文件：登记成卡（主聊天），token 随失败交回带给父会话。"""
    override("policies/subagent.toml", "run_timeout_s = 0.6\n")
    gate = asyncio.Event()

    async def hook(messages):
        if any(m["role"] == "tool" for m in messages) and any("[子任务]" in (m.get("content") or "") for m in messages):
            await gate.wait()

    fake_llm.hook = hook
    fake_llm.push(tool_call("file.write", path="outputs/半成品.md", content="# 一半"), "不会走到这里")
    try:
        sp = await app.subagents.spawn(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "写报告", target_node_id=None)
        await app.subagents.tasks[sp["agent_id"]]
    finally:
        gate.set()
        fake_llm.hook = None
        await wait_background(app)
    row = app.db.one("SELECT status, result FROM subagents")
    assert row["status"] == "failed" and "[[widget:" in row["result"], row
    assert app.db.one("SELECT session_id FROM presentations WHERE kind='file'")["session_id"] == "main"


async def test_slash_subagents_scoped(app):
    side = app.session_store.new_session("side", title="旁聊")
    with app.db.write() as c:
        for aid, parent, title in (("sub_a", "main", "主聊天的"), ("sub_b", side, "旁聊的")):
            c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,model,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                      (aid, parent, f"s_{aid}", 1, title, title, "succeeded", "m", 1.0))
    out = await app.agent.slash(side, "/subagents")
    text = out.get("text") or ""
    assert "旁聊的" in text and "主聊天的" not in text, out


def test_routing_and_presentations_match_audience():
    assert "shared/browser_routing_detached" in prompts.LAYOUTS["scheduler_worker"] and "shared/browser_routing" not in prompts.LAYOUTS["scheduler_worker"]
    assert "接管" not in prompts.load("blocks/shared/browser_routing_detached").replace("没人能接管", "")
    assert "browser.browse" not in prompts.load("blocks/shared/presentations")


def _stream(app, s0, frames, f0):
    """s0 之后的持久终态 / 补丁，和 stream_frames 第 f0 帧之后经 stream v2 流出的正文。"""
    evs = app.bus.since(s0, 5000)
    done = [e["payload"] for e in evs if e["event"] == "delta.message_done"]
    patches = [e["payload"] for e in evs if e["event"] == "delta.message_patch"]
    return streamed_text(frames[f0:]), done, patches


async def test_delivery_phrases_are_streamed_not_held(app, fake_llm, vet_on, stream_frames):
    """R5：流式时不再按交付说法扣句（ClaimHold 已删）：命中旧词表的句子和普通句子一样逐段流出；回复结束时终态和补丁都不带全文替换（没被改过）。"""
    from pam.turn import agent as agent_mod

    assert not hasattr(agent_mod, "ClaimHold")
    text = "周报的结构我想好了，分三部分。已经发给你了，在你眼前。"
    fake_llm.push(text)
    s0, f0 = app.bus.last_seq(), len(stream_frames)
    await app.agent.run_turn("做个周报", session_id="main")
    appended, done, patches = _stream(app, s0, stream_frames, f0)
    assert appended == text and "text" not in done[-1] and not any("text" in p for p in patches)
    text = "今天上海多云，最高二十度。出门带件外套就行。"
    fake_llm.push(text)
    s0, f0 = app.bus.last_seq(), len(stream_frames)
    await app.agent.run_turn("天气", session_id="main")
    appended, done, patches = _stream(app, s0, stream_frames, f0)
    assert appended == text and "text" not in done[-1] and not any("text" in p for p in patches)


async def test_tool_step_text_is_not_deferred(app, fake_llm, stream_frames):
    """中间步（带工具调用）里的话不再扣着等最后一步：那一步的 message_done 带真实摘要，旧的 claim_deferred 机制没了。"""
    fake_llm.push({"text": "PPT 已经发给你了。", "tool_calls": [("file.read", {"path": "USER.md"})]}, "看完了。")
    s0, f0 = app.bus.last_seq(), len(stream_frames)
    await app.agent.run_turn("做个 PPT", session_id="main")
    appended, done, _ = _stream(app, s0, stream_frames, f0)
    assert "PPT 已经发给你了。" in appended
    assert any(d.get("status") == "tool_calls" and "发给你" in (d.get("summary") or "") for d in done), done


async def test_vet_corrected_reply_replaces_message_with_full_text(app, fake_llm, vet_on, stream_frames):
    """核对模型判不一致：流式正文先只落可核对的消息行，核对后的唯一终态一次提交修正全文、通知和库；不再先发旧终态再补丁。

    旧断言要求补丁带 text 是“流式消息先 complete 落库、再 vet”的旧契约；现在有事实依据的改写也走同一份定稿终态。
    """
    fake_llm.push(tool_call("file.write", path="notes/a.md", content="x"), "周报做好了，已经发给你了。")
    vet_on(consistent=False, reply="周报我只写了个草稿存在 notes/a.md，还没挂成文件卡给你。", issues=["没有文件卡"])
    s0, f0 = app.bus.last_seq(), len(stream_frames)
    res = await app.agent.run_turn("做个周报", session_id="main")
    assert res["text"] == "周报我只写了个草稿存在 notes/a.md，还没挂成文件卡给你。"
    _, done, patches = _stream(app, s0, stream_frames, f0)
    assert done[-1]["status"] == "complete" and done[-1]["text"] == res["text"]
    assert res["text"] in done[-1]["notify_body"] and "周报做好了" not in done[-1]["notify_body"]
    assert not [p for p in patches if p.get("message_id") == done[-1]["message_id"]]
    rows = [r["content"] for r in app.db.all("SELECT content FROM messages WHERE role='assistant' AND session_id='main' AND content!=''")]
    assert rows == [res["text"]]
    assert app.db.one("SELECT json_extract(meta,'$.outcome_unknown') AS u FROM messages WHERE role='assistant' AND content=?", (res["text"],))["u"] == 1


async def test_vet_rejected_incomplete_receipt_keeps_original_reply_and_terminal(app, fake_llm, vet_on, stream_frames, monkeypatch):
    """结构化回执不完整时，核对模型给的任何改写都在入口拒绝：保留原回复，终态/通知仍是原文，不标 outcome_unknown、不撤记忆。"""
    from pam.mem import memory_source

    retracted = []
    monkeypatch.setattr(memory_source, "retract_turn", lambda *args: retracted.append(args) or 0)
    original = "检查目前只通过 4/6，还有 2 项未通过，尚未完成。"
    proposed = "6 项检查全部通过，6/6，全部完成！"
    fake_llm.push(tool_call("exec.run", command="printf '%s\\n' '{\"passed\":4,\"failed\":2,\"total\":6,\"complete\":false}'"), original)
    seen = vet_on(consistent=False, reply=proposed, issues=["把 4/6 未完成改成了 6/6 全部通过"])
    s0, f0 = app.bus.last_seq(), len(stream_frames)
    res = await app.agent.run_turn("跑一下那 6 项检查", session_id="main")
    assert res["status"] == "done" and res["text"] == original
    assert len(seen) == 1 and "passed=4" in seen[0] and "complete=false" in seen[0]
    _, done, patches = _stream(app, s0, stream_frames, f0)
    assert done and done[-1]["status"] == "complete" and "text" not in done[-1]
    assert original in done[-1]["notify_body"] and proposed not in done[-1]["notify_body"]
    assert not [p for p in patches if p.get("message_id") == done[-1]["message_id"]]
    rows = [r["content"] for r in app.db.all("SELECT content FROM messages WHERE role='assistant' AND session_id='main' AND content!=''")]
    assert rows == [original]
    assert not app.db.all("SELECT 1 FROM messages WHERE role='assistant' AND meta LIKE '%outcome_unknown%'")
    assert retracted == []


async def test_vet_rejected_when_only_progress_receipt_is_25th_omitted_call(app, fake_llm, vet_on):
    """24 条无关有后果调用把唯一的 4/6 回执推到第 25 条：事实表漏列该回执仍拒绝改写，保留原回复。"""
    original = "检查只通过了 4/6，还有 2 项未通过，尚未完成。"
    proposed = "检查没有发现异常，可以上线。"
    calls = [("file.write", {"path": f"notes/noise-{i}.md", "content": "x"}) for i in range(24)]
    calls.append(("exec.run", {"command": "printf '%s\\n' '{\"passed\":4,\"failed\":2,\"total\":6,\"complete\":false}'"}))
    fake_llm.push({"text": "", "tool_calls": calls}, original)
    seen = vet_on(consistent=False, reply=proposed, issues=["忽略了第 25 条未列出的检查回执"])
    res = await app.agent.run_turn("写入这些笔记并跑检查", session_id="main")
    assert len(res["tool_calls"]) == 25 and res["tool_calls"][-1]["name"] == "exec.run"
    assert res["status"] == "done" and res["text"] == original
    assert len(seen) == 1 and "另有 1 条未列出" in seen[0] and "passed=4" not in seen[0]
    rows = [r["content"] for r in app.db.all("SELECT content FROM messages WHERE role='assistant' AND session_id='main' AND content!=''")]
    assert rows == [original]


async def test_vet_complete_structured_receipt_allows_legal_correction(app, fake_llm, vet_on):
    """完整 6/6 结构化回执仍允许核对模型按事实纠错。"""
    original = "检查只过了 4/6，还有 2 项失败。"
    fixed = "检查 6 项全部通过，6/6，失败 0 项。"
    fake_llm.push(tool_call("exec.run", command="printf '%s\\n' '{\"passed\":6,\"failed\":0,\"total\":6,\"complete\":true}'"), original)
    seen = vet_on(consistent=False, reply=fixed, issues=["原文少报了通过项"])
    res = await app.agent.run_turn("跑一下那 6 项检查", session_id="main")
    assert res["status"] == "done" and res["text"] == fixed
    assert len(seen) == 1 and "passed=6" in seen[0] and "complete=true" in seen[0]
    rows = [r["content"] for r in app.db.all("SELECT content FROM messages WHERE role='assistant' AND session_id='main' AND content!=''")]
    assert rows == [fixed]


async def test_vet_unavailable_leaves_reply_alone(app, fake_llm, vet_on):
    """核对模型问不到（出错 / 答非 JSON）：回复照常发，不报错。"""
    fake_llm.push(tool_call("file.write", path="notes/a.md", content="x"), "写好了。")
    fake_llm.responder = lambda m, r, t: "这不是 JSON"  # vet_on 已打开开关；核对问到的是一段非 JSON
    res = await app.agent.run_turn("记一下", session_id="main")
    assert res["status"] == "done" and res["text"] == "写好了。"


def test_vet_prompt_renders_all_parts(app):
    """核对提示词：他这句、事实表、回复原文都进去，没有残留占位符；写明条件句 / 教程不算、回复要整条替换。"""
    t = prompts.render("steps/chat_vet", facts="1. file.write —— 成功", reply="做好了。", user="做个周报")
    assert "做个周报" in t and "1. file.write —— 成功" in t and "做好了。" in t and "{{" not in t
    assert "条件句、假设句、建议" in t and "教程、示例、文档、代码里的措辞" in t and "整条替换原回复" in t


def test_handoff_text_no_ids_bilingual(app):
    row = {"agent_id": "sub_x", "title": "查资料", "status": "failed", "error": "超时", "result": ""}
    assert "sub_x" not in app.subagents.handoff_text(row) and "失败" in app.subagents.handoff_text(row)
    item = {"proc_id": "proc_abc", "command": "sleep 9", "status": "killed", "result": {"exit_code": None}}
    t = app.procs.handoff_text(item)
    assert "proc_abc" not in t and "killed" not in t
    app.cfg.language = "en"
    try:
        e = app.subagents.handoff_text(row)
        assert "Not finished" in e and "失败" not in e and "子 agent" not in e
        assert "后台" not in app.procs.handoff_text(item)
    finally:
        app.cfg.language = "zh"
