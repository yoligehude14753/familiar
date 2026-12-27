# 按 Muse 逆向升级的机制：提示积木与块序、namespace 工具与受众、管线骨架、记忆整理（claims/行级编辑）、主动推送两条路径、
# Heartbeat、presentation 事件、子 agent handoff 与深度、todo、审批范围（只对外发送/付款）、relay 元叙述过滤
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
from task_run_helpers import run_task
from test_sentinel import wait_pending

import asyncio
from datetime import datetime, timedelta
import json

import httpx
import pytest

from conftest import agent_tasks, finish, prompt_of, schema_names, step_of, tool_call, wait_background
from pam import prompts
from pam.jobs.pipeline import StepError, Workflow, obj, validate
from conftest import modules_on

_mods = modules_on("companion")  # 默认关（MVP V0.1），这里测它开着时


def sys_of(call) -> str:
    return prompt_of(call["messages"])


# ---------- 1 提示积木 ----------
async def test_user_chat_block_order_and_injection(app, fake_llm):
    app.ws.write("HEARTBEAT.md", "# HEARTBEAT\n- 看一眼 relay 健康\n")
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 偏好\n- 不吃香菜\n")  # 空模板（只有小节标题）整理后什么都没有，不注入
    fake_llm.push("好")
    await app.agent.run_turn("你好", session_id="main")
    s = sys_of(fake_llm.calls[0])
    # 0.3.9.5 提示词瘦身后的标题：一键选项并入「卡片和选项」，简短、追问并入「写作风格」，分成几条并入「格式」，「你怎么成长」删除
    marks = ["# 你是谁", "# 你为谁工作", "# 你的人设文件", "# 工作区", "# 怎么做事", "# 做东西和交付", "# 记忆", "# 手头的事", "# 目标\n", "# 提醒和定时任务",
             "# 主动消息", "# 卡片和选项", "# 审批和停止", "# 安全和隐私", "# 底线", "# 写作风格", "# 格式", "# 上下文管理", "# 常驻文件", "# 本轮上下文", "# 本轮指令"]
    pos = [s.index(m) for m in marks]
    assert pos == sorted(pos), list(zip(marks, pos))
    for f in ("SOUL.md", "IDENTITY.md", "USER.md", "MEMORY.md", "HEARTBEAT.md"):
        assert f'<file path="{f}">' in s  # 每轮注入（MEMORY.md 是整理后的摘要，docs/design/portrait.md §E）
    assert "不吃香菜" in s and "memory.search 查" in s
    assert "看一眼 relay 健康" in s and "简体中文" in s and "pam.memory_search" not in s.split("# 本轮指令")[1]  # 只在提到过去时提醒（companion §3.4）
    assert "我记住了" in s and "不用破折号" in s and "不是每条消息的落款" in s
    for name in prompts.LAYOUTS:  # 我们自己写的提示里不出现破折号（中文双长横、英文长横）
        text = prompts.assemble(name, {})
        assert "——" not in text and "—" not in text, name


async def test_layouts_by_session_kind_budget_and_locale(app, fake_llm):
    app.ws.write("MEMORY.md", "# MEMORY\n" + "很长的记忆。" * 200)  # 常驻文件不设总上限：再长也注入，不插省略提示
    fake_llm.push("Hi there")
    app.cfg.language = "en"  # 回复语言 = 实例语言版本（global 渠道）
    await app.agent.run_turn("What can you do for me today?")
    s = sys_of(fake_llm.calls[-1])
    assert "这是一条旁聊" in s and "English" in s
    app.cfg.language = "zh"
    assert '<file path="MEMORY.md">' in s and "有些常驻文件这轮没放进来" not in s
    job = app.tasks.create("t", "说你好", "daily@09:00")
    fake_llm.push("你好")
    await run_task(app, job['job_id'])
    w = sys_of(fake_llm.calls[-1])
    assert "执行定时任务的后台 worker" in w and "# 一键选项与卡片" not in w
    names = schema_names(fake_llm.calls[-1]["tools"])
    assert not {"cron.add", "widget.options", "message.use"} & names  # worker 不注入未加载的消息组
    loader = next(t["function"]["description"] for t in fake_llm.calls[-1]["tools"] if t["function"]["name"] == "tool_search")
    assert "message：" in loader  # 它仍可按需加载外发工具，审批不变


def test_tool_names_and_audiences(app):
    t = app.tools
    assert t.get("file__read").name == "file.read" and t.get("File.Read").name == "file.read" and t.get("memory__search").name == "memory.search"
    wire = {s["function"]["name"] for s in t.openai_schemas(audience="chat")}
    assert all("." not in n for n in wire)  # relay 不接受带点的函数名
    assert {"file", "todo", "cron", "subagent", "widget", "message__use"} <= wire
    assert "nothing_to_do" not in wire
    deliver = schema_names(t.openai_schemas(audience="delivery"))
    assert "nothing_to_do" in deliver and "subagent.spawn" not in deliver and "message.use" not in deliver
    assert "subagent.spawn" not in schema_names(t.openai_schemas(audience="subagent", depth=2))
    assert "subagent.spawn" in schema_names(t.openai_schemas(audience="subagent", depth=1))


# ---------- 2 工具：todo / exec ----------
async def test_todo_write_rules_and_injection(app, fake_llm):
    bad = [{"text": "a", "status": "in_progress"}, {"text": "b", "status": "in_progress"}]
    good = [{"text": "查航班", "status": "completed"}, {"text": "写清单", "status": "in_progress"}, {"text": "发给你", "status": "pending"}]
    fake_llm.push(tool_call("todo.write", items=bad), tool_call("todo.write", items=good), "好")
    r = await app.agent.run_turn("帮我做三件事", session_id="main")
    assert r["tool_calls"][0]["status"] == "error" and "恰好一项" in r["tool_calls"][0]["content"]
    assert r["tool_calls"][1]["status"] == "ok"
    await asyncio.gather(*list(agent_tasks()))  # 回合结束还有未完成项会起一轮隐藏续跑（P2-4），等它跑完再继续
    fake_llm.push("继续")
    await app.agent.run_turn("进度？", session_id="main")
    assert "- [in_progress] 写清单" in sys_of(fake_llm.calls[-1])
    assert "查航班" not in sys_of(fake_llm.calls[-1])  # 已完成项不注入（goals.toml todo.inject_finished=false）
    # 全都卡住时允许没有 in_progress；有能推进的项时仍要恰好一项 in_progress
    stuck = [{"text": "等子 agent 的结果", "status": "blocked"}, {"text": "汇总", "status": "blocked"}]
    half = [{"text": "等结果", "status": "blocked"}, {"text": "写表", "status": "pending"}]
    fake_llm.push(tool_call("todo.write", items=stuck), tool_call("todo.write", items=half), "好")
    r = await app.agent.run_turn("先等结果", session_id="main")
    assert r["tool_calls"][0]["status"] == "ok" and r["tool_calls"][1]["status"] == "error"


async def test_todo_continuation_once_per_list(app, fake_llm):
    """P2-4：回合结束还有 pending / in_progress 项时起一轮隐藏续跑；等别人的项标 blocked、不写正文就不发；
    同一份没变的未完成项只提醒一次；连着续跑有上限；policy 关掉就不续跑。"""
    from pam.base import design

    pol = design.policy("goals")
    assert pol.get("todo.continue_unfinished") is True and pol.get("todo.continue_max_chain") == 3
    plan = [{"text": "查三家的价格", "status": "in_progress"}, {"text": "做对比表发给你", "status": "pending"}]
    fake_llm.push(tool_call("todo.write", items=plan), "我先去查价格。",
                  tool_call("todo.write", items=[{**plan[0], "status": "blocked"}, {**plan[1], "status": "blocked"}]), "")
    await app.agent.run_turn("帮我比较三家宽带套餐，做成表发我", session_id="main")
    await asyncio.gather(*list(agent_tasks()))
    assert len(fake_llm.calls) == 4
    hidden = fake_llm.calls[2]["messages"][-1]["content"]
    assert "还没做完" in hidden and "◐ 查三家的价格" in hidden and "○ 做对比表发给你" in hidden and "{{" not in hidden
    assert "# 手头的事" in sys_of(fake_llm.calls[2])  # 续跑用会话自己的块集（能改清单、建任务）
    shown = [m["content"] for m in app.session_store.history("main") if m["role"] == "assistant" and m["content"]]
    assert shown == ["我先去查价格。"]  # 续跑没写正文：不发、不留空消息
    # 清单没变（都 blocked，没有未完成项）：下一轮结束不再续跑
    fake_llm.push("好")
    await app.agent.run_turn("嗯", session_id="main")
    await asyncio.gather(*list(agent_tasks()))
    assert len(fake_llm.calls) == 5
    # 同一份未完成项只提醒一次：续跑什么也没改，之后的回合不再提醒
    fake_llm.push(tool_call("todo.write", items=plan), "开始。", "")
    await app.agent.run_turn("那先查吧", session_id="main")
    await asyncio.gather(*list(agent_tasks()))
    assert len(fake_llm.calls) == 8
    fake_llm.push("好")
    await app.agent.run_turn("好", session_id="main")
    await asyncio.gather(*list(agent_tasks()))
    assert len(fake_llm.calls) == 9
    app.db.kv_set("todo_nudged:main", None)
    for _ in range(3):  # 他最后一句之后已经连着起了 3 轮自动回合：到上限（链长从数据里数，04 根因 C）
        app.session_store.add_message("main", "user", "续跑", meta={"hidden": True, "auto": "todo"})
    assert app.agent.recovery.auto_depth("main") == 3
    app.agent.recovery.maybe_continue_todo("main")
    assert not agent_tasks()
    (design.design_dir() / "policies").mkdir(parents=True, exist_ok=True)
    (design.design_dir() / "policies" / "goals.toml").write_text("[todo]\ncontinue_unfinished = false\n", encoding="utf-8")
    try:
        app.db.kv_set("todo_nudged:main", None)
        app.agent.recovery.maybe_continue_todo("main")
        assert not agent_tasks()
    finally:
        (design.design_dir() / "policies" / "goals.toml").unlink()


def _set_todo(app, items):
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO todos(session_id, items, updated_at) VALUES('main', ?, 0)", (json.dumps(items, ensure_ascii=False),))


async def _drain(app):
    while agent_tasks():
        await asyncio.gather(*list(agent_tasks()))


async def test_todo_continuation_silent_preempt_handoff_busy_question(app, fake_llm):
    """续跑的边界：只标 blocked 不写正文时端上什么都收不到；用户开口抢占续跑；以问句结束不续跑；
    会话正忙时续跑入队等待；回合末恰好有交回时 handoff 回合结束后补起续跑；续跑用实例语言指令。"""
    plan = [{"text": "查三家的价格", "status": "in_progress"}]
    # 1 不写正文：没有 delta / bot_message，隐藏输入移出上下文
    fake_llm.push("我先去查。", tool_call("todo.write", items=[{**plan[0], "status": "blocked"}]), "")
    _set_todo(app, plan)
    q = app.bus.subscribe()
    await app.agent.run_turn("帮我比价", session_id="main")
    seen = []
    while not q.empty():
        seen.append(q.get_nowait())
    await _drain(app)
    evs = []
    while not q.empty():
        evs.append(q.get_nowait())
    assert len(fake_llm.calls) == 3 and "这条提醒" in fake_llm.calls[1]["messages"][-1]["content"]
    assert not [e for e in evs if e["event"].startswith("delta.") and e["event"] != "delta.turn_done"]
    assert not [e for e in evs if e["event"] == "bot_message"]
    assert not [m for m in app.session_store.history("main") if "这条提醒" in (m["content"] or "")]
    assert "不是他写的话" in sys_of(fake_llm.calls[1])  # 续跑输入是 Core 模板：用 output_language_system
    # 2 「是不是在等他回答」不再看问号（UNIFY-SPEC）：放了选项卡才算在等他、不续跑，也不记签名；没放卡的问句照常续跑，由模型把等他答复的项标 blocked
    app.db.kv_set("todo_nudged:main", None)
    _set_todo(app, plan)
    n0 = len(fake_llm.calls)
    fake_llm.push(tool_call("widget.options", options=["包年", "包月"]), "你要包年还是包月？")
    await app.agent.run_turn("帮我比价", session_id="main")
    await _drain(app)
    assert len(fake_llm.calls) == n0 + 2 and app.db.kv_get("todo_nudged:main") is None  # 放了卡：没有续跑
    _set_todo(app, plan)
    n0 = len(fake_llm.calls)
    fake_llm.push("你要包年还是包月？", tool_call("todo.write", items=[{**plan[0], "status": "blocked"}]), "")  # 续跑那一轮：模型自己把等他答复的项标 blocked，不写话
    await app.agent.run_turn("帮我比价", session_id="main")
    await _drain(app)
    assert len(fake_llm.calls) == n0 + 3 and app.db.kv_get("todo_nudged:main")  # 没放卡：问号结尾也续跑（多出隐藏调用），并记了签名
    # 3 会话正忙：续跑入队，等自己的回合。
    _set_todo(app, plan)
    app.db.kv_set("todo_nudged:main", None)
    from conftest import hold_turn

    hold = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, "main", hold)
    waiting = asyncio.create_task(app.agent.recovery.run_todo_continue("main"))
    await asyncio.sleep(0)
    assert not waiting.done() and app.agent.queue.waiting_ids("main")
    fake_llm.push(tool_call("todo.write", items=[{**plan[0], "status": "blocked"}]), "")
    app.agent.turns.finish(holder, "done")
    app.agent.queue.open("main")
    await waiting
    assert app.db.kv_get("todo_nudged:main")
    # 4 用户开口抢占：续跑半截输出不发、不留上下文
    app.db.kv_del("todo_nudged:main")
    _set_todo(app, plan)  # 上面第 2 步里模型已把这一项标成 blocked，重新放回未完成
    started, release = asyncio.Event(), asyncio.Event()

    async def hook(m):
        if "这条提醒" in json.dumps(m[-1:], ensure_ascii=False):
            started.set()
            await release.wait()

    fake_llm.hook = hook
    fake_llm.push("好的，我去查。", "不该发出去")
    await app.agent.run_turn("包月", session_id="main")
    await asyncio.wait_for(started.wait(), 5)
    assert app.agent.delivering("main") and await app.agent.preempt_delivery("main")
    fake_llm.queue.clear()  # 被抢占的那一步没取走预排的回复
    release.set()
    await _drain(app)
    fake_llm.hook = None
    hist = app.session_store.history("main")
    assert not any("不该发出去" in (x["content"] or "") or "这条提醒" in (x["content"] or "") for x in hist)
    # 5 handoff 回合结束（nothing_to_do）后补起续跑
    app.db.kv_set("todo_nudged:main", None)
    n = len(fake_llm.calls)
    fake_llm.push(tool_call("nothing_to_do", reason="不用告诉他"), "价格查到了：A 家最便宜。")
    await app.agent.run_turn("[后台更新] 子任务结束", session_id="main", origin="handoff", layout="proactive_delivery",
                             hidden_input=True, role="chat", buffered=True)
    await _drain(app)
    assert len(fake_llm.calls) == n + 2 and "这条提醒" in fake_llm.calls[n + 1]["messages"][-1]["content"]
    assert "价格查到了：A 家最便宜。" in [m["content"] for m in app.session_store.history("main") if m["role"] == "assistant"]


async def test_goals_and_tracking_injected_apart(app, fake_llm):
    """P2-6：追踪项不进"相关目标"，也不进 proactive 的目标候选、停滞检测与组稿上下文；tracking 开着时另起"正在追踪"一段；
    user_goal.list / rpc goals.list 能按 source 过滤。"""
    from pam.base import design
    from pam.initiative.proactive_triggers import _goal_brief
    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    mine = app.goals.create("跑完半马")
    track = app.goals.create("周五晚上 4 人位", source="assistant_tracking")
    with app.db.write() as c:
        c.execute("UPDATE goals SET momentum_status='behind', created_at=created_at-86400*30 WHERE goal_id=?", (track["goal_id"],))
    assert [g["goal_id"] for g in app.goals.relevant("随便")] == [mine["goal_id"]]
    assert [g["goal_id"] for g in app.goals.relevant("随便", goal_id=track["goal_id"])][0] == track["goal_id"]  # 任务属于追踪项时钉住它
    # G-08：目标多了也都给模型——对得上词的带全文，其余各一行，和哪个有关由它自己看；追踪项不在这一行行里
    more = [app.goals.create(t, summary=s) for t, s in (("学吉他", "每周练三次"), ("装修厨房", "先定橱柜"), ("读完三体", ""), ("攒旅行基金", "每月存一笔"))]
    full = app.goals.relevant("厨房的橱柜什么时候到")
    assert full[0]["goal_id"] == more[1]["goal_id"] and len(full) < 5
    brief = app.goals.scope_brief(tuple(g["goal_id"] for g in full))
    rest = [g for g in (mine, *more) if g["goal_id"] not in {x["goal_id"] for x in full}]
    assert rest and all(g["title"] in brief and g["goal_id"] in brief for g in rest) and "4 人位" not in brief
    turn = app.agent.prompt.build_prompt("main", "厨房的橱柜什么时候到", None)[1]
    assert all(g["title"] in turn for g in (mine, *more)) and turn.index("# 装修厨房") < turn.index("其它进行中的目标")
    assert f"另有 {len(rest) - 1} 个没列出" in app.goals.scope_brief(tuple(g["goal_id"] for g in full), limit=1)
    for g in more:
        app.goals.update(g["goal_id"], status="retired")
    assert "4 人位" in app.goals.tracking_context() and not app.goals.tracking_context((track["goal_id"],))
    b = _goal_brief(app, True)
    assert b.index("跑完半马") < b.index("正在追踪的事") < b.index("4 人位")
    rpc = Rpc(app, background=asyncio.ensure_future)
    assert [g["goal_id"] for g in (await rpc.call("goals.list", {"source": "assistant_tracking"}))["goals"]] == [track["goal_id"]]
    with pytest.raises(RpcError):
        await rpc.call("goals.list", {"source": "x"})
    fake_llm.push(tool_call("goal.list", source="user_goal"), "好")
    await app.agent.run_turn("我有哪些目标", session_id="main")
    tool_out = [m for m in fake_llm.calls[-1]["messages"] if m.get("role") == "tool"][-1]["content"]
    assert "跑完半马" in tool_out and "4 人位" not in tool_out
    s = sys_of(fake_llm.calls[-1])
    assert "跑完半马" in s and "4 人位" not in s and "# 追踪" not in s
    (design.design_dir() / "policies").mkdir(parents=True, exist_ok=True)
    (design.design_dir() / "policies" / "goals.toml").write_text("[tracking]\nenabled = true\n", encoding="utf-8")
    try:
        fake_llm.push("好")
        await app.agent.run_turn("你好", session_id="main")
        s = sys_of(fake_llm.calls[-1])
        assert s.index("相关目标") < s.index("跑完半马") < s.index("正在追踪：") < s.index("4 人位")
    finally:
        (design.design_dir() / "policies" / "goals.toml").unlink()


def test_goals_list_source_filter_for_pipelines(app):
    """P2-6 前提：夜间学习线索、学习投影、点子只取用户自己的目标，追踪项不混进去。"""
    mine = app.goals.create("跑完半马")
    track = app.goals.create("周五 XX 餐厅 4 人位", source="assistant_tracking")
    assert {g["goal_id"] for g in app.goals.list("active")} == {mine["goal_id"], track["goal_id"]}
    assert [g["goal_id"] for g in app.goals.list("active", source="user_goal")] == [mine["goal_id"]]
    assert [g["goal_id"] for g in app.goals.list(None, source="assistant_tracking")] == [track["goal_id"]]


async def test_goal_and_task_prompt_order_and_policy(app, fake_llm):
    """拼装顺序：手头的事 → 目标 → 提醒和定时任务 → 主动消息（0.3.9.5 提示词瘦身后的标题）；追踪块按 tracking.enabled 条件拼；policy 数值渲染进提示词。"""
    from pam.base import design

    pol = design.policy("goals")
    assert pol.get("todo.max_items", 0) == 25 and pol.get("tracking.enabled", True) is False and pol.get("goals.max_depth", 0) == 1
    fake_llm.push("好")
    await app.agent.run_turn("你好", session_id="main")
    s = sys_of(fake_llm.calls[-1])
    idx = [s.index(h) for h in ("# 手头的事", "# 目标\n", "# 提醒和定时任务", "# 主动消息")]
    assert idx == sorted(idx) and "# 追踪" not in s
    todo_desc = lambda: next(t["function"]["description"] for t in app.tools.openai_schemas(audience="chat", app=app) if t["function"]["name"] == "todo")  # noqa: E731
    assert "最多 25 项" in todo_desc() and "{{" not in s  # 清单上限只写在 todo 的说明里（跟着 policy），系统提示不重复
    (design.design_dir() / "policies").mkdir(parents=True, exist_ok=True)
    (design.design_dir() / "policies" / "goals.toml").write_text("[tracking]\nenabled = true\n[todo]\nmax_items = 10\n", encoding="utf-8")
    try:
        fake_llm.push("好")
        await app.agent.run_turn("你好", session_id="main")
        s = sys_of(fake_llm.calls[-1])
        assert s.index("# 目标\n") < s.index("# 追踪") < s.index("# 提醒和定时任务") and "最多 10 项" in todo_desc()
    finally:
        (design.design_dir() / "policies" / "goals.toml").unlink()
    side = prompts.assemble("side_chat", {})
    assert side.index("# 手头的事") < side.index("# 这条旁聊里的事") < side.index("# 目标\n") < side.index("# 提醒和定时任务")
    assert "# 目标\n" not in prompts.assemble("proactive_delivery", {})  # 投递回合不建目标、不建定时任务，不拼这块（pg-conflict）


async def test_goal_tools_narrowed(app, fake_llm):
    """模型不能把目标标成暂停；worker 不能建目标；追踪关着时不能建 assistant_tracking；建任务标题超长报错。"""
    g = app.goals.create("跑完半马")
    fake_llm.push(tool_call("goal.update", goal_id=g["goal_id"], status="paused"),
                  tool_call("goal.create", title="盯快递", source="assistant_tracking"),
                  tool_call("cron.add", title="长" * 121, prompt="p", schedule_key="daily@09:00"), "好")
    r = await app.agent.run_turn("先放一放", session_id="main")
    assert [c["status"] for c in r["tool_calls"]] == ["error", "error", "error"]
    assert app.goals.get(g["goal_id"])["status"] == "active" and app.tasks.list() == []
    worker = schema_names(app.tools.openai_schemas(audience="worker"))
    assert "goal.create" not in worker and "goal.update" in worker and "nothing_to_do" in worker


def test_goals_seed_skill(app):
    """自带 goals skill（P2-1）：过 skill 体例校验、七类 creation 与 scaffold 齐全、拷进工作区；目标块指向它。"""
    from pam.base import yamlish
    from pam.tools.skills.skills import Skills

    d = app.skills.root / "goals"
    md = (d / "SKILL.md").read_text(encoding="utf-8")
    assert Skills.validate(yamlish.loads((d / "skill.yaml").read_text(encoding="utf-8")), md) == []
    for c in ("health", "relationships", "money", "career", "interests", "productivity", "something_else"):
        assert (d / "creation" / f"{c}.md").is_file() and (d / "guides" / c / "scaffold.md").is_file() and c in md
    assert "goals" in app.skills.builtin_names()
    assert "skills/goals/SKILL.md" in prompts.assemble("user_chat", {})


async def test_exec_runs_without_approval_and_stays_in_workspace(app, fake_llm):
    """照 Muse：exec 在工作区内不审批、直接执行；越出工作区必须先出卡，明确拒绝后命令不执行。"""
    fake_llm.push(tool_call("exec.run", command="pwd && echo hi > note.txt"), "完成")
    r = await app.agent.run_turn("跑个命令", session_id="main")
    assert app.sentinel.list(None) == []
    out = json.loads(r["tool_calls"][0]["content"])
    assert r["tool_calls"][0]["approval"]["decision"] == "not_required"
    assert out["exit_code"] == 0 and str(app.ws.root.resolve()) in out["output"]
    assert app.ws.read("note.txt").strip() == "hi"

    outside = app.ws.root.parents[1] / "outside-denied.txt"
    assert not outside.exists()
    fake_llm.push(tool_call("exec.run", command=f"touch {outside.name}", cwd="../.."), "x")
    turn = asyncio.create_task(app.agent.run_turn("越界", session_id="main"))
    [card] = await wait_pending(app)
    assert card["tool"] == "exec.outside_workspace" and json.loads(card["payload"])["paths"] == ["../.."]
    assert not outside.exists()
    app.sentinel.decide(card["approval_id"], "deny", by={"via": "card"})
    call = (await turn)["tool_calls"][0]
    assert call["status"] == "denied" and call["approval"]["decision"] == "deny"
    assert json.loads(call["content"])["effect"]["executed"] is False
    assert not outside.exists()


async def test_only_outward_and_payment_need_approval(app, fake_llm):
    """审批收敛到 Muse 原生：写文件、定时任务、节点命令（含写类）、点子执行都不弹审批；只有对外发送和付款要。"""
    # 注册表里的工具 + 浏览器 agent 现建送审的（sentinel.GATED），都按 sentinel.approval_of 读本 app 的类型（不读进程级全局表）
    from pam.tasking.sentinel import GATED
    names = {t.name for t in app.tools.all()} | set(GATED)
    needs = {n: app.sentinel.approval_of(n) for n in names if app.sentinel.approval_of(n) != "never"}
    # local_net.command：读过外来内容的回合里命令访问内网 / 本机才按它送审（lan_guard），平常命令照旧不弹
    # exec.danger：命中危险清单的命令（T-041，exec.run 本身不审批）
    # 发消息的审批按参数算（message.use 的 approval_fn：action=send 才问），不在按名字查的表里；旧名 message.send 只是它的别名
    assert app.tools.get("message.use").approval_fn(app, {"action": "send", "to": ["bob@example.com"], "body": "x"}) == "ask"
    assert needs == {"browser.submit": "ask", "browser.files": "ask", "checkout.submit": "payment", "phone.task.tap": "ask",
                     "local_net.command": "ask", "exec.danger": "ask"}
    assert app.nodes.approval_for("notify") == "never" and app.nodes.approval_for("system.run") == "never"
    assert app.nodes.approval_for("fs.write") == "never" and app.nodes.approval_for("sms.draft") == "never"
    assert app.nodes.approval_for("sms.send") == "ask" and app.nodes.approval_for("payment.pay") == "payment"
    fake_llm.push(tool_call("file.write", path="a.md", content="x"), tool_call("cron.add", title="t", prompt="p", schedule_key="daily@09:00"),
                  tool_call("device.invoke", node_id="echo", command="notify", params={"title": "x"}), "好")
    r = await app.agent.run_turn("写文件、建任务、弹通知", session_id="main")
    assert [c["status"] for c in r["tool_calls"]] == ["ok", "ok", "ok"]
    assert app.sentinel.list(None) == []


async def test_protected_files_read_only_for_worker(app, fake_llm):
    job = app.tasks.create("t", "改记忆", "daily@09:00")
    fake_llm.push(tool_call("file.write", path="MEMORY.md", content="# MEMORY\n乱写"), "没改成")
    run = await run_task(app, job['job_id'])
    assert run["status"] == "succeeded" and "乱写" not in app.ws.read("MEMORY.md")


# ---------- 4 管线骨架 ----------
def test_validate_subset():
    sc = obj({"a": {"type": "integer", "minimum": 1, "maximum": 5}, "b": {"type": "array", "maxItems": 1, "items": {"type": "string", "enum": ["x"]}}})
    assert validate({"a": 3, "b": ["x"]}, sc) == []
    errs = validate({"a": 9, "b": ["y", "x"]}, sc)
    assert any("不应大于" in e for e in errs) and any("最多 1 项" in e for e in errs) and any("取值应为" in e for e in errs)
    assert validate({"b": []}, sc) == ["$.a: 缺少必填字段"]


async def test_workflow_model_step_repair_and_no_change(app, fake_llm):
    fake_llm.push(finish(n="x"), finish(n=2))
    wf = Workflow(app, "demo")
    out = await wf.model("s1", role="ideas_writer", task="数一数", schema=obj({"n": {"type": "integer"}}))
    assert out == {"n": 2}
    assert "不符合 schema" in fake_llm.calls[1]["messages"][-1]["content"]
    rf = fake_llm.calls[0]["response_format"]  # Qwen 默认 json_schema 交付：无研究工具时不发 tools
    assert rf["type"] == "json_schema" and rf["json_schema"]["schema"]["properties"]["n"] == {"type": "integer"} and fake_llm.calls[0]["tools"] is None
    fake_llm.push(finish(outcome="no_change"))
    assert (await wf.model("s2", role="ideas_writer", task="t", schema=obj({"n": {"type": "integer"}}), allow_no_change=True))["outcome"] == "no_change"
    fake_llm.push("我不想调工具", "还是不调", "换模型也不调", "仍然不调")
    seen, orig = [], fake_llm.chat

    async def spy(messages, **kw):
        seen.append((kw.get("model"), kw.get("temperature")))
        return await orig(messages, **kw)

    fake_llm.chat = spy
    with pytest.raises(StepError):
        await wf.model("s3", role="ideas_writer", task="t", schema=obj({"n": {"type": "integer"}}))
    fake_llm.chat = orig
    q = app.cfg.model_for("ideas_writer")
    t = app.cfg.retry_temperature  # 两次交不对：默认按 fallback（同一个 Qwen）换温度从头再做一次
    # 角色的默认模型不显式传（交给 llm.candidates 按来源排序，后台不把朋友的分享钉第一）
    assert seen == [(None, None), (None, None), (None, t), (None, t)] and app.cfg.fallback == [q]
    rows = app.db.all("SELECT step, status, reason_code FROM workflow_steps WHERE run_id=? ORDER BY id", (wf.run_id,))
    assert [(r["step"], r["status"], r["reason_code"]) for r in rows] == [("s1", "succeeded", None), ("s2", "succeeded", "no_change"), ("s3", "failed", "retry_fallback"), ("s3", "failed", "schema")]
    assert "pam.finish_step" in sys_of(fake_llm.calls[0]) and "所有写盘都由代码完成" in sys_of(fake_llm.calls[0])


# ---------- 4 记忆整理 ----------
async def test_memory_consolidate_claims_and_line_edits(app, fake_llm):
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 偏好\n- 喜欢美式咖啡\n- 每天喝两杯茶\n")
    app.session_store.add_message("main", "user", "记一下，我对海鲜过敏")
    app.session_store.add_message("main", "assistant", "我记住了。")
    app.session_store.add_message("main", "user", "下周三去杭州出差，另外我现在不喝茶了")

    def r(m, role, t):
        st = step_of(m)
        if st == "memory/extract":
            assert "[m1 user" in sys_of({"messages": m}) and role == "memory_writer"
            return finish(claims=[{"kind": "boundary", "text": "用户对海鲜过敏", "source": "m1", "quote": "我对海鲜过敏"},
                                  {"kind": "event", "text": "用户下周三去杭州出差", "source": "m3", "quote": "下周三去杭州出差"},
                                  {"kind": "correction", "text": "用户不再喝茶", "source": "m3", "quote": "我现在不喝茶了"},
                                  {"kind": "preference", "text": "用户喜欢红酒", "source": "m2", "quote": "我爱红酒"}])  # 编的引用
        if st == "memory/verify_claims":
            assert role == "memory_judge" and "红酒" not in sys_of({"messages": m})  # 代码先核掉了编的引用
            return finish(verdicts=[{"index": 0, "verdict": "keep"}, {"index": 1, "verdict": "keep", "text": "用户 2026 年下周三去杭州出差"},
                                    {"index": 2, "verdict": "keep"}])
        if st == "memory/reconcile":
            s = sys_of({"messages": m})
            assert "  5| - 每天喝两杯茶" in s and "快照 hash：" in s
            return finish(edits=[{"op": "insert_after", "line": 4, "text": "- 对海鲜过敏"}, {"op": "replace", "line": 5, "text": "- 已不喝茶（2026-10 起）"},
                                 {"op": "delete", "line": 1}, {"op": "replace", "line": 99, "text": "x"}])
        if st == "memory/repair":  # 有问题时带问题清单修一次（M-PIPE-8）；这里 writer 交 no_change，保留已合规的那几条
            s = sys_of({"messages": m})
            assert "上一版修改计划有这些问题" in s and "越界" in s and "不能去掉 # MEMORY 标题" in s
            return finish(outcome="no_change")
        if st == "memory/review":
            assert "line 99" not in sys_of({"messages": m}) and "line 1:" not in sys_of({"messages": m})  # 代码校验已拦下
            return finish(reviews=[{"index": 0, "approve": True, "reason": "有证据"}, {"index": 1, "approve": True, "reason": "按时间更新"}])
        raise AssertionError(st)

    fake_llm.responder = r
    res = await app.memory.consolidate(trigger="manual")
    assert res["outcome"] == "applied", res
    md = app.ws.read("MEMORY.md")
    assert md.startswith("# MEMORY") and "- 对海鲜过敏" in md and "已不喝茶" in md and "每天喝两杯茶" not in md and "喜欢美式咖啡" in md
    diary = app.ws.read(f"memory/{app.memory.today()}.md")
    assert "用户对海鲜过敏" in diary and "“我对海鲜过敏”" in diary  # 带出处追加
    assert "从长期记忆移出" in diary and "每天喝两杯茶" in diary  # 被替换的行先进日记
    assert "[boundary]" not in diary  # 日记条目不带 kind 前缀（M-I18N-2）
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"] == 3
    steps = [s["step"] for s in app.db.all("SELECT step FROM workflow_steps WHERE run_id=? ORDER BY id", (res["run_id"],))]
    assert steps == ["window_summary", "extract", "check_citations", "verify_claims", "apply_claims", "reconciliation_context", "reconcile",
                     "verify_reconciliation", "repair", "review", "apply"]
    assert any("memory: reconcile" in ln for ln in app.ws.log(5))
    # 无新信号：直接结束
    n = len(fake_llm.calls)
    assert (await app.memory.consolidate())["outcome"] == "no_new_signal" and len(fake_llm.calls) == n


def test_check_edits():
    from pam.mem.memory import apply_edits, check_edits

    lines = ["# MEMORY", "", "- a", "- b"]
    ok, probs = check_edits(lines, [{"op": "replace", "line": 3, "text": "- A"}, {"op": "delete", "line": 3}, {"op": "insert_after", "line": 0, "text": "x"},
                                    {"op": "replace", "line": 1, "text": "标题没了"}], 1000)
    assert [e["index"] for e in ok] == [0, 2] and len(probs) == 2
    assert apply_edits(lines, ok) == "x\n# MEMORY\n\n- A\n- b\n"
    assert check_edits(lines, [{"op": "insert_after", "line": 4, "text": "y" * 2000}], 100)[0] == []


# ---------- 4 主动推送 ----------
def proactive_responder(delivery):
    def r(m, role, t):
        st = step_of(m)
        if st == "proactive/classify":
            assert "regular" in sys_of({"messages": m}) and "urgent" in sys_of({"messages": m})
            return finish(items=[{"id": "item:1", "urgency": "high", "why": "今天要知道"}])
        if st == "proactive/research":
            assert t[0]["function"]["name"] == "pam__finish_step" and "memory.search" in schema_names(t)
            return finish(opportunities=[{"key": "item:1", "title": "半马训练落后", "prepared_work": "排好了本周补练：周四 5km、周六 10km",
                                          "evidence": ["goal 更新：本周只跑了 1 次"], "action": "要不要我建两个提醒", "useful_until": "2099-01-01T00:00"}])
        if st == "proactive/compose":
            return finish(items=[{"key": "item:1", "destination": "send", "loss_if_silent": "这周再少练就赶不上半马计划", "ready_help": "补练安排", "reason": "落后"}],
                          messages=[{"items": ["item:1"], "handoff": "本周训练落后，给出补练安排", "priority": "high", "kind": "offer",
                                     "action": "建提醒", "evidence": ["只跑了 1 次"]}])
        # 投递回合（主 agent，块集 proactive_delivery）
        s = sys_of({"messages": m})
        assert "# 要不要发" in s and "# 怎么说" in s and "不想听早上的提醒" in s and any((x.get("content") or "").startswith("[后台更新] 主动推送草稿") for x in m)
        names = {x["function"]["name"] for x in t}
        assert "nothing_to_do" in names
        return delivery(m)
    return r


async def _proactive_setup(app):
    from pam.mem.alignment import STATE

    app.ws.write(STATE, json.dumps({"stage": "familiar"}))  # 目标类（D）从熟悉阶段起才主动说（companion design §4.2）
    app.ws.write("PROACTIVE_PREFERENCES.md", "# 主动消息偏好\n- 不想听早上的提醒\n")
    g = app.goals.create("三个月跑完半马", "每周 3 次")
    app.goals.update(g["goal_id"], momentum="本周只跑了 1 次", momentum_status="at_risk")
    return g


# ---------- 5 presentation ----------
async def test_create_options_presentation_event(app, fake_llm):
    def r(m, role, t):
        if m[-1]["role"] == "tool":
            out = json.loads(m[-1]["content"])
            if "error" in out:
                return tool_call("widget.options", options=["订周五的票", "订周六的票"])
            return f"票价我查好了，周五便宜 80。\n{out['embed_token']}"
        return tool_call("widget.options", options=["订周五的票", "订周六的票"])

    fake_llm.responder = r
    res = await app.agent.run_turn("帮我看看去杭州的票", session_id="main")
    assert res["tool_calls"][0]["status"] == "ok"
    ev = [e["payload"] for e in app.bus.since(0, 10000) if e["event"] == "delta.presentation"]
    assert len(ev) == 1 and ev[0]["kind"] == "option" and ev[0]["inline"] and ev[0]["host_message_id"] == res["message_ids"][-1]
    pid = ev[0]["presentation_id"]
    assert f"[[widget:{pid}]]" in res["text"]
    from pam.chat.presentations import render_card

    assert "(1) 订周五的票" in render_card("option", ev[0]["data"], pid)
    assert app.presentations.select_option(pid, 2) == "订周六的票"
    assert app.presentations.get(pid)["state"]["selectedText"] == "订周六的票"


async def test_letter_list_link_cards(app, fake_llm):
    fake_llm.push(tool_call("widget.letter", title="本周简报", byline="Muse", emoji="📮", body_md="# 本周\n三件事……"),
                  tool_call("widget.list", title="待办", items=[{"title": "买票", "send_text": "帮我买票"}]),
                  tool_call("widget.link", url="https://example.com/x", title="原文"),
                  lambda m, r, t: "给你：" + " ".join(json.loads(x["content"])["embed_token"] for x in m if x["role"] == "tool"))
    res = await app.agent.run_turn("给我一份简报，原文在 https://example.com/x", session_id="main")
    kinds = [p["kind"] for p in res["presentations"]]
    assert kinds == ["letter", "generic_list", "external_link"]
    assert res["presentations"][0]["data"]["body_preview"].startswith("本周") and res["presentations"][1]["data"]["items"][0]["kind"] == "send_message"


# ---------- 6 子 agent ----------
async def test_subagent_handoff_async_no_polling(app, fake_llm):
    def r(m, role, t):
        s = sys_of({"messages": m})
        if "子 agent（第 1 层）" in s:
            assert role == "subagent" and "message__send" not in {x["function"]["name"] for x in t}
            assert "subagent.spawn" in schema_names(t)  # coordinator 还能派一层
            return "查到了：杭州周三有雨。"
        if any("[后台更新] 子 agent" in (x.get("content") or "") for x in m):
            return "查完了，杭州周三有雨，记得带伞。"
        if m[-1]["role"] == "tool":
            return "我让一个子 agent 去查天气了，查到告诉你。"
        return tool_call("subagent.spawn", task="查杭州下周三天气", title="查天气")

    fake_llm.responder = r
    res = await app.agent.run_turn("帮我查下周三杭州天气", session_id="main")
    assert res["status"] == "done"
    await wait_background(app)
    rows = app.subagents.list("main")
    assert rows[0]["status"] == "succeeded" and rows[0]["delivered"] == 1 and rows[0]["depth"] == 1
    hidden = [x for x in app.session_store.history("main") if json.loads(x["meta"]).get("handoff")]
    assert hidden and "杭州周三有雨" in hidden[0]["content"]
    assert not [c for c in res["tool_calls"] if c["name"] == "subagent.list"]  # 没有轮询
    texts = [x["content"] for x in app.session_store.history("main") if x["role"] == "assistant" and x["content"]]
    assert texts == ["我让一个子 agent 去查天气了，查到告诉你。", "查完了，杭州周三有雨，记得带伞。"]
    out = await app.agent.run_turn("/subagents", session_id="main")
    assert "已完成" in out["text"] and "depth" not in out["text"] and rows[0]["agent_id"] not in out["text"]


async def test_subagent_depth_limit(app, fake_llm):
    from pam.base.tool_api import ToolContext

    ctx = ToolContext(session_id="main", depth=2, audience="subagent", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "嵌套到此为止" in (await app.subagents.spawn(ctx, "x", target_node_id=None))["error"]
    fake_llm.push(tool_call("subagent.spawn", task="再派"), "ok")
    sid = app.session_store.new_session("subagent", depth=2)
    r = await app.agent.run_turn("[子任务] 试试再派", session_id=sid)
    assert r["tool_calls"][0]["status"] == "error" and "不可用" in r["tool_calls"][0]["content"]


# ---------- 8 元叙述过滤 ----------
async def test_llm_strips_meta_preamble(tmp_path):
    from pam.conf.config import load_config
    from pam.model.llm import LLMClient

    from pam.conf.config import Provider

    cfg = load_config(tmp_path)
    (tmp_path / "tok").write_text("secret")
    cfg.providers = [Provider("relay", "http://relay/v1", tmp_path / "tok", ["*"])]

    def sse(*parts):
        body = "".join("data: " + json.dumps({"model": "m", "choices": [{"index": 0, "delta": {"content": p}}]}) + "\n\n" for p in parts)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=(body + "data: [DONE]\n\n").encode())

    replies = iter([("I should look this ", "up before answering.", "你住在上海。"), ("I should look this up before answering.\n\nYou live in Shanghai.",)])
    llm = LLMClient(cfg, transport=httpx.MockTransport(lambda req: sse(*next(replies))))
    seen: list[str] = []
    r = await llm.chat([{"role": "user", "content": "我住哪"}], on_text=seen.append)
    assert r.text == "你住在上海。" and "".join(seen) == "你住在上海。"
    r = await llm.chat([{"role": "user", "content": "where do I live"}])
    assert r.text.endswith("You live in Shanghai.") and r.text.startswith("I should")  # 纯英文对话不剥


def test_meta_filter_paragraph_leaks():
    from pam.model.llm import MetaFilter

    def run(chunks, tc=False):
        m = MetaFilter()
        return "".join(m.feed(c) for c in chunks) + m.finish(tc)

    leak = "For a weekend trip, I'll draft the itinerary from what I know.\n\nI need to double-check spots like 灵隐寺 and 浙江省博物馆.\n\n"
    assert run([leak[:30], leak[30:], "两天行程我排好了。"]) == "两天行程我排好了。"
    assert run(["I should set up a daily cron job, but first let me check memory."], tc=True) == ""
    assert run(["OpenAI released a new agent SDK today.\n\n这是要点。"]).startswith("OpenAI released")  # 不是第一人称：保留
    assert run(["GitHub Copilot Workspace 已经开放。"]) == "GitHub Copilot Workspace 已经开放。"


def test_config_roles_and_legacy(tmp_path, monkeypatch):
    from pam.conf.config import ROLES, load_config

    monkeypatch.delenv("PAM_DEV_PROVIDERS", raising=False)
    cfg = load_config(tmp_path)
    assert {cfg.model_for(r) for r in ROLES} and cfg.effort_for("chat") == "high" and cfg.effort_for("subagent") == "medium"
    from pam.conf.config import QWEN

    assert {cfg.model_for(r) for r in ROLES} == {QWEN} and cfg.fallback == [QWEN] and cfg.structured_mode(QWEN) == "json_schema"
    assert cfg.structured_mode("claude-opus-5.5") == "tool"
    assert cfg.model_options[QWEN] == {"chat_template_kwargs": {"enable_thinking": False}}
    # 新数据目录不带开发机的模型隧道（K12）；开发机冒烟脚本设 PAM_DEV_PROVIDERS=1 才有
    assert cfg.providers == [] and "18792" not in (tmp_path / "config.toml").read_text()
    (tmp_path / "dev").mkdir()
    monkeypatch.setenv("PAM_DEV_PROVIDERS", "1")
    dev = load_config(tmp_path / "dev")
    assert [p.name for p in dev.providers] == ["heyi-qwen-tunnel", "model-relay"] and dev.providers[0].token_file is None
    assert [p.name for p in dev.providers_for("claude-opus-5.5")] == ["model-relay"]
    assert [p.name for p in dev.providers_for(QWEN)] == ["heyi-qwen-tunnel", "model-relay"]
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "config.toml").write_text('[relay]\nurls = ["http://x/v1"]\ntoken_file = "/tmp/t"\n[models]\nchat = "a"\nideas_judge = "b"\nfallback = []\n')
    old = load_config(tmp_path / "old")
    assert old.model_for("ideas_judge") == "b" and old.model_for("chat") == "a" and old.ideas_schedule == "daily@07:30"
    assert [(p.base_url, str(p.token_file), p.models) for p in old.providers] == [("http://x/v1", "/tmp/t", ["*"])]


async def test_goal_category_get_and_recent_updates(app, fake_llm):
    """category 落库供选 scaffold；user_goal.get 读说明和时间线；注入的目标带 Category 和最近进展（GT-G13）。"""
    fake_llm.push(tool_call("goal.create", title="三个月跑完半马", description="每周跑 3 次", category="health"), "好")
    await app.agent.run_turn("帮我建个跑步目标", session_id="main")
    g = app.goals.list("active")[0]
    assert g["category"] == "health"
    app.goals.update(g["goal_id"], description="每周跑 3 次。别提卡路里。")
    app.goals.add_update(g["goal_id"], "定了界限", "别提卡路里")
    fake_llm.push(tool_call("goal.get", goal_id=g["goal_id"]), "好")
    r = await app.agent.run_turn("看看跑步目标", session_id="main")
    out = json.loads(r["tool_calls"][0]["content"])
    assert "别提卡路里" in out["description"] and out["updates"][0]["title"] == "定了界限" and out["category"] == "health"
    item = app.goals.scope_item(app.goals.get(g["goal_id"]))
    assert "Category: health" in item and "- 定了界限：别提卡路里" in item
