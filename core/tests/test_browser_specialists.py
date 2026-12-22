# 浏览器专家行为测试：白名单、共享专家记录、嵌套转交、tab 排他、终止清理。
# 真实读取 steer、user 结果回流、验证码输入与拒绝、vision 消息顺序；只替换外部模型和运行时。
# 用法：cd core && uv run pytest tests/test_browser_specialists.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import base64
import json
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from conftest import tool_call
from test_browser import FakePage, FakeRuntime as BrowserFakeRuntime, tool_msgs
from pam.base import design
from pam.browser.agent import (
    ACT,
    BC_ASSESS,
    BC_GUIDE,
    BC_RECOVER,
    BOT_CHALLENGE_CALL,
    BOT_CHALLENGE_TOOLS,
    CHECKOUT_TOOLS,
    KILL_SPECIALIST,
    LOGIN_ADVANCE,
    LOGIN_TOOLS,
    OBSERVE,
    PLANNER_TOOLS,
    SPECIALISTS,
    STEER_SPECIALIST,
    BotChallengeSpecialist,
    Stop,
    BrowserWorker,
    CheckoutSpecialist,
    LoginSpecialist,
    system,
)
from pam.browser.lease import BrowserTask
from pam.browser.manager import Entry, get_manager
from pam.base.tool_api import ToolContext


# ---------- 白名单与 Muse toml 一致 ----------

def test_planner_tools_match_muse_toml():
    """PLANNER_TOOLS 包含 Muse browser_task.toml 列的全部工具 + Familiar 自己的 browser.submit / browser.ask_files（选文件卡）。"""
    muse_planner = {
        "browser.act", "browser.bot_challenge", "browser.cooldown", "browser.files",
        "browser.kill_specialist", "browser.login", "browser.observe", "browser.pay",
        "browser.report", "browser.request_input", "browser.specialists",
        "browser.steer_specialist", "browser.tabs",
    }
    familiar_extra = {"browser.submit", "browser.ask_files"}
    assert set(PLANNER_TOOLS) == muse_planner | familiar_extra


def test_login_tools_match_muse_toml():
    """LOGIN_TOOLS 包含 Muse browser_login.toml 列的全部工具。"""
    muse_login = {
        "browser.act", "browser.bot_challenge", "browser.cooldown", "browser.observe",
        "browser.report", "browser.request_input", "browser.tabs", "login.advance",
    }
    assert set(LOGIN_TOOLS) == muse_login


def test_bot_challenge_tools_match_muse_toml_plus_assess():
    """BOT_CHALLENGE_TOOLS 包含 Muse browser_bot_challenge.toml 列的全部工具 + bot_challenge.assess。
    偏差说明：Muse toml 没列 assess，但 recover 的说明要求每次换了一种拦截就再调 assess。"""
    muse_bc = {
        "bot_challenge.guide", "bot_challenge.recover", "browser.act",
        "browser.cooldown", "browser.observe", "browser.report", "browser.tabs",
    }
    familiar_extra = {"bot_challenge.assess"}  # Muse toml 没列，但 recover 说明要求
    assert set(BOT_CHALLENGE_TOOLS) == muse_bc | familiar_extra


def test_checkout_tools_match_muse_toml():
    """CHECKOUT_TOOLS 包含 Muse browser_checkout.toml 列的全部工具。"""
    muse_checkout = {
        "browser.act", "browser.bot_challenge", "browser.login", "browser.observe",
        "browser.report", "browser.request_input", "browser.tabs",
        "checkout.prepare", "checkout.submit",
    }
    assert set(CHECKOUT_TOOLS) == muse_checkout


def test_terminal_tool_is_report():
    """四种会话都以 browser.report 作为终止工具。"""
    for tools in (PLANNER_TOOLS, LOGIN_TOOLS, BOT_CHALLENGE_TOOLS, CHECKOUT_TOOLS):
        assert "browser.report" in tools


# ---------- schema 结构 ----------

def test_observe_has_image_field():
    assert "image" in OBSERVE["properties"]
    img = OBSERVE["properties"]["image"]
    assert img["type"] == "object"
    assert "source" in img["properties"]
    assert "crop" in img["properties"]
    assert "scale" in img["properties"]
    assert "annotations" in img["properties"]


def test_act_has_program_kind():
    kinds = ACT["properties"]["actions"]["items"]["properties"]["kind"]["enum"]
    assert "program" in kinds


def test_login_advance_schema():
    assert set(LOGIN_ADVANCE["required"]) == {"tab", "status", "evidence"}
    statuses = LOGIN_ADVANCE["properties"]["status"]["enum"]
    assert "authenticated" in statuses and "form" in statuses and "code" in statuses
    assert "code_sent_to" in LOGIN_ADVANCE["properties"]


def test_bc_assess_schema():
    assert set(BC_ASSESS["required"]) == {"tab", "status", "evidence"}
    statuses = BC_ASSESS["properties"]["status"]["enum"]
    assert "interactive" in statuses and "clear" in statuses and "ip_blocked" in statuses


def test_bc_recover_schema():
    actions = BC_RECOVER["properties"]["action"]["enum"]
    assert "reload_page" in actions and "replace_environment" in actions


def test_bot_challenge_call_schema():
    assert set(BOT_CHALLENGE_CALL["required"]) == {"tab", "instruction"}


def test_specialists_schema():
    assert SPECIALISTS["required"] == []


def test_steer_kill_schemas():
    assert "specialist" in STEER_SPECIALIST["required"]
    assert "message" in STEER_SPECIALIST["required"]
    assert "specialist" in KILL_SPECIALIST["required"]


# ---------- 复用 test_browser 的 FakeRuntime，仅补多动作和多 tab ----------

class FakeRuntime(BrowserFakeRuntime):
    async def view(self, tab=None, mode="auto", query=None, ref=None, fields=None):
        v = await super().view(tab, mode, query, ref, fields)
        v["tab"] = tab or self.active
        return v

    async def act(self, a):
        self.acts.append(a)
        return {"results": [{"index": i, "kind": step["kind"], "status": "done"}
                            for i, step in enumerate(a["actions"])], "view": await self.view(a.get("tab"))}

    async def tabs_op(self, a):
        kind = a.get("kind")
        if kind == "open":
            tab = f"t{len(self.tabs) + 1}"
            self.tabs[tab] = FakePage()
            self.active = tab
            return {"opened": tab, "tabs": [{"tab": t} for t in self.tabs], "view": await self.view(tab)}
        if kind == "select":
            self.active = a["tab"]
            return {"tabs": [{"tab": t} for t in self.tabs], "view": await self.view(a["tab"])}
        if kind == "close":
            self.tabs.pop(a["tab"])
            return {"closed": a["tab"], "tabs": [{"tab": t} for t in self.tabs]}
        return {"tabs": [{"tab": t} for t in self.tabs]}


def loop_kind(tools):
    names = {t["function"]["name"] for t in tools or []}
    for kind, name in (("login", "login__advance"), ("checkout", "checkout__prepare"),
                       ("bot_challenge", "bot_challenge__assess"), ("browser", "browser__specialists")):
        if name in names:
            return kind
    return None


def specialist_results(messages):
    return [json.loads(m["content"].split("：", 1)[1]) for m in messages
            if m.get("role") == "user" and isinstance(m.get("content"), str)
            and m["content"].startswith("[专家结果]")]


def assert_tools_closed(messages):
    pending = []
    for m in messages:
        if pending:
            assert m["role"] == "tool", m
            assert m["tool_call_id"] == pending.pop(0)
        else:
            assert m["role"] != "tool", m
            pending = [tc["id"] for tc in m.get("tool_calls", [])]
    assert pending == []


@pytest.fixture
async def mgr(app):
    m = get_manager(app)
    m.runtime_factory = FakeRuntime.start
    yield m
    await m.shutdown()


@pytest.fixture
async def worker(mgr):
    task = BrowserTask(task_id=f"browser-task:{uuid.uuid4()}", session_id="main", title="专家测试")
    task.set_status("running")
    entry = Entry(task=task, parent_session_id="main")
    mgr.entries[task.task_id] = entry
    w = BrowserWorker(mgr, entry)
    yield w
    await w._cancel_children()


def make_loop(cls, worker):
    return worker if cls is BrowserWorker else cls(worker.mgr, worker.entry, {"tab": "t1", "instruction": "测试"})


# ---------- 异步回流、真实 steer、共享子专家 ----------

async def test_async_specialist_result_flows_back(app, fake_llm, mgr):
    def responder(messages, role, tools):
        if loop_kind(tools) == "login":
            return tool_call("browser__report", status="completed", summary="已确认登录")
        if loop_kind(tools) == "browser":
            reports = specialist_results(messages)
            if reports:
                assert reports[0]["summary"] == "已确认登录"
                return tool_call("browser__report", status="completed", summary="登录完成")
            if not tool_msgs(messages):
                return tool_call("browser__login", tab="t1", instruction="登录")
            return "登录专家已启动，等待结果。"
        return "好"

    fake_llm.responder = responder
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "登录测试"})
    entry = mgr.entries[out["task_id"]]
    await asyncio.wait_for(entry.run, 5)
    assert entry.last_report == {"status": "completed", "summary": "登录完成"}
    reports = specialist_results(entry.history)
    assert len(reports) == 1 and reports[0]["status"] == "completed"
    assert not any("[专家结果]" in m["content"] for m in tool_msgs(entry.history))
    assert_tools_closed(entry.history)


async def test_steer_specialist_is_read_by_its_loop(worker, fake_llm):
    entered, release = asyncio.Event(), asyncio.Event()
    seen = []

    async def hook(messages):
        if loop_kind(fake_llm.calls[-1]["tools"]) == "login" and not tool_msgs(messages):
            entered.set()
            await release.wait()

    def responder(messages, role, tools):
        if not tool_msgs(messages):
            return tool_call("browser__observe", tab="t1")
        seen.extend(m["content"] for m in messages if m["role"] == "user" and "[专家指挥]" in m["content"])
        return tool_call("browser__report", status="completed", summary="按新指令完成")

    fake_llm.hook, fake_llm.responder = hook, responder
    launched = await worker.exec("browser.login", {"tab": "t1", "instruction": "登录"})
    await asyncio.wait_for(entered.wait(), 5)
    # manager 的指令不能被子专家抢走。
    worker.entry.task.steer_queue.append({"id": "root", "command": "planner 指令", "args": {}})
    result = await worker.exec("browser.steer_specialist", {"specialist": launched["specialist"], "message": "换成备用账号"})
    assert result["queued"] == 1
    release.set()
    report = await asyncio.wait_for(worker._specialists["s1"]["task"], 5)
    assert report["status"] == "completed"
    assert seen == ["[专家指挥] 换成备用账号"]
    assert worker._specialists["s1"]["inbox"] == []
    assert worker.entry.task.steer_queue == [{"id": "root", "command": "planner 指令", "args": {}}]


async def test_nested_bot_result_flows_to_login_and_planner(worker, fake_llm):
    login_reports = []

    def responder(messages, role, tools):
        kind, reports = loop_kind(tools), specialist_results(messages)
        if kind == "bot_challenge":
            return tool_call("browser__report", status="completed", summary="验证已清除")
        if kind == "login":
            if reports:
                login_reports.extend(reports)
                return tool_call("browser__report", status="completed", summary="登录完成")
            if not tool_msgs(messages):
                return tool_call("browser__bot_challenge", tab="t1", instruction="清除验证")
            return "等验证结果。"
        if reports:
            return tool_call("browser__report", status="completed", summary="任务完成")
        if not tool_msgs(messages):
            return tool_call("browser__login", tab="t1", instruction="登录")
        return "等登录结果。"

    fake_llm.responder = responder
    worker.max_steps = 2  # launch + 最终 report；等待不能耗掉剩余步数
    out = await asyncio.wait_for(worker.run("登录"), 5)
    assert out["status"] == "completed"
    assert len(worker._specialists) == 2
    assert worker._specialists["s1"]["parent"] is None
    assert worker._specialists["s2"]["parent"] == "s1"
    assert worker._specialists["s2"]["depth"] == 2
    assert [(r["kind"], r["summary"]) for r in login_reports] == [("bot_challenge", "验证已清除")]
    assert {r["specialist"] for r in specialist_results(worker.msgs)} == {"s1", "s2"}
    assert all(sp["task"].done() for sp in worker._specialists.values())
    assert_tools_closed(worker.msgs)


async def test_polling_specialists_while_login_waits_does_not_burn_steps(worker, fake_llm):
    """登录专家在等他接管时，planner 反复调 browser.specialists 看状态：不算工作步数，等专家交结果（T3 12306 登录等人时 30 步被轮询耗光）。"""
    release = asyncio.Event()
    polls = []

    async def hook(messages):
        kind = loop_kind(fake_llm.calls[-1]["tools"])
        if kind == "login" and not tool_msgs(messages):
            worker.entry.task.set_status("needs_user")  # 登录专家 ask_user_takeover 等他接管
            await release.wait()
            worker.entry.task.set_status("running")
        elif kind != "login" and tool_msgs(messages) and not release.is_set():
            while worker.entry.task.status != "needs_user":
                await asyncio.sleep(0.01)

    async def user_logs_in():
        while len(polls) < 1:
            await asyncio.sleep(0.05)
        await asyncio.sleep(1.5)
        release.set()

    def responder(messages, role, tools):
        kind, reports = loop_kind(tools), specialist_results(messages)
        if kind == "login":
            return tool_call("browser__report", status="completed", summary="他登录好了")
        if reports:
            return tool_call("browser__report", status="completed", summary="接着订票")
        if not tool_msgs(messages):
            return tool_call("browser__login", tab="t1", instruction="登录 12306")
        polls.append(1)
        return tool_call("browser__specialists")

    fake_llm.hook, fake_llm.responder = hook, responder
    worker.max_steps = 2
    bg = asyncio.create_task(user_logs_in())
    out = await asyncio.wait_for(worker.run("订票"), 10)
    await bg
    assert out == {"status": "completed", "summary": "接着订票"}, out
    assert_tools_closed(worker.msgs)


async def test_checkout_child_is_listed_steered_and_killed(worker, fake_llm):
    entered, never = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if loop_kind(fake_llm.calls[-1]["tools"]) == "login":
            entered.set()
            await never.wait()

    def responder(messages, role, tools):
        if not tool_msgs(messages):
            return tool_call("browser__login", tab="t1", instruction="登录商店")
        if specialist_results(messages):
            return tool_call("browser__report", status="needs_input", reason="sign_in", summary="登录已停止")
        return "等登录。"

    fake_llm.hook, fake_llm.responder = hook, responder
    await worker.exec("browser.pay", {"tab": "t1", "instruction": "整理结账"})
    await asyncio.wait_for(entered.wait(), 5)
    listed = (await worker.exec("browser.specialists", {}))["specialists"]
    assert [(s["specialist"], s["kind"], s["status"]) for s in listed] == [
        ("s1", "checkout", "running"), ("s2", "login", "running")]
    assert worker._specialists["s2"]["parent"] == "s1"
    await worker.exec("browser.steer_specialist", {"specialist": "s2", "message": "停止尝试旧账号"})
    assert worker._specialists["s2"]["inbox"] == ["停止尝试旧账号"]
    assert await worker.exec("browser.kill_specialist", {"specialist": "s2"}) == {"killed": "s2"}
    await asyncio.wait_for(worker._specialists["s1"]["task"], 5)
    listed = (await worker.exec("browser.specialists", {}))["specialists"]
    assert [s["status"] for s in listed] == ["needs_input", "blocked"]
    reports = worker._collect_finished()
    assert len(reports) == 2
    assert next(r for r in reports if r["specialist"] == "s2")["reason"] == "killed"
    assert worker._collect_finished() == []


async def test_checkout_login_cannot_launch_third_level(worker, fake_llm):
    depth_errors = []

    def responder(messages, role, tools):
        kind = loop_kind(tools)
        if kind == "checkout":
            if specialist_results(messages):
                return tool_call("browser__report", status="blocked", reason="browser_failure", summary="交回 planner")
            if not tool_msgs(messages):
                return tool_call("browser__login", tab="t1", instruction="登录")
            return "等登录。"
        if kind == "login":
            if not tool_msgs(messages):
                return tool_call("browser__bot_challenge", tab="t1", instruction="第三层")
            depth_errors.append(json.loads(tool_msgs(messages)[-1]["content"]))
            return tool_call("browser__report", status="blocked", reason="browser_failure", summary="需要 caller 处理验证")
        raise AssertionError(f"不应启动 {kind}")

    fake_llm.responder = responder
    await worker.exec("browser.pay", {"tab": "t1", "instruction": "整理结账"})
    await asyncio.wait_for(worker._specialists["s1"]["task"], 5)
    assert [e["error"] for e in depth_errors] == ["specialist_depth_limit"]
    assert len(worker._specialists) == 2
    assert all(sp["task"].done() for sp in worker._specialists.values())


# ---------- tab 排他、终止和收尾 ----------

async def test_busy_tab_blocks_caller_but_other_tabs_work(worker, fake_llm):
    entered, release = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        entered.set()
        await release.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda m, r, t: tool_call("browser__report", status="completed", summary="登录完成")
    rt = await worker.mgr.runtime(worker.entry)
    rt.tabs["t2"] = FakePage()
    await worker.exec("browser.login", {"tab": "t1", "instruction": "登录"})
    await asyncio.wait_for(entered.wait(), 5)
    for name, args in [
        ("browser.observe", {}), ("browser.act", {"intent": "点按钮", "actions": [{"kind": "click", "ref": "e1", "effect": "none"}]}),
        ("browser.tabs", {"kind": "select"}), ("browser.tabs", {"kind": "close"}),
        ("browser.tabs", {"kind": "open", "ref": "e1"}), ("browser.files", {"kind": "pdf"}),
        ("browser.cooldown", {"seconds": 1}),
        ("browser.submit", {"intent": "发出", "fields": [{"label": "内容", "value": "x"}], "submit_ref": "e1"}),
        ("browser.login", {"instruction": "重复登录"}), ("browser.pay", {"instruction": "结账"}),
        ("browser.bot_challenge", {"instruction": "验证"}),
    ]:
        out = await worker.exec(name, {"tab": "t1", **args})
        assert out["error"] == "tab_busy", (name, out)
        assert out["specialist"] == "s1"
    assert (await worker.exec("browser.observe", {}))["error"] == "tab_busy"  # active 不能绕过
    assert rt.acts == [] and rt.n == 0 and len(worker._specialists) == 1
    assert (await worker.exec("browser.observe", {"tab": "t2"}))["tab"] == "t2"
    assert (await worker.exec("browser.act", {"tab": "t2", "intent": "看另一页", "actions": [{"kind": "click", "ref": "e1", "effect": "none"}]}))["results"][0]["status"] == "done"
    assert len((await worker.exec("browser.tabs", {"kind": "list"}))["tabs"]) == 2
    assert (await worker.exec("browser.tabs", {"kind": "open", "url": "https://example.com"}))["opened"] == "t3"
    release.set()
    await asyncio.wait_for(worker._specialists["s1"]["task"], 5)
    assert (await worker.exec("browser.observe", {"tab": "t1"}))["tab"] == "t1"


async def test_parent_cannot_act_after_nested_tab_handoff(worker, fake_llm):
    errors = []

    def responder(messages, role, tools):
        if loop_kind(tools) == "bot_challenge":
            return tool_call("browser__report", status="completed", summary="验证完成")
        results = [json.loads(m["content"]) for m in tool_msgs(messages)]
        if not results:
            return {"tool_calls": [("browser__bot_challenge", {"tab": "t1", "instruction": "验证"}),
                                   ("browser__act", {"tab": "t1", "intent": "抢操作", "actions": [{"kind": "click", "ref": "e1", "effect": "none"}]})]}
        if specialist_results(messages):
            return tool_call("browser__report", status="completed", summary="登录完成")
        errors.append(results[-1])
        return "等验证。"

    fake_llm.responder = responder
    await worker.exec("browser.login", {"tab": "t1", "instruction": "登录"})
    await asyncio.wait_for(worker._specialists["s1"]["task"], 5)
    assert errors and errors[0]["error"] == "tab_busy"
    rt = await worker.mgr.runtime(worker.entry)
    assert rt.acts == []


async def test_launch_and_report_same_turn_is_refused(worker, fake_llm):
    entered, never = asyncio.Event(), asyncio.Event()
    refusals = []

    async def hook(messages):
        if loop_kind(fake_llm.calls[-1]["tools"]) == "login":
            entered.set()
            await never.wait()
        elif tool_msgs(messages) and not specialist_results(messages):
            await entered.wait()

    def responder(messages, role, tools):
        if not tool_msgs(messages):
            return {"tool_calls": [("browser__login", {"tab": "t1", "instruction": "登录"}),
                                   ("browser__report", {"status": "completed", "summary": "提前结束"})]}
        if specialist_results(messages):
            return tool_call("browser__report", status="completed", summary="已停止专家")
        refusals.append(json.loads(tool_msgs(messages)[-1]["content"]))
        return tool_call("browser__kill_specialist", specialist="s1")

    fake_llm.hook, fake_llm.responder = hook, responder
    out = await asyncio.wait_for(worker.run("登录"), 5)
    assert out["summary"] == "已停止专家"
    assert len(refusals) == 1 and "专家" in refusals[0]["error"]
    reports = specialist_results(worker.msgs)
    assert len(reports) == 1 and reports[0]["reason"] == "killed"
    assert worker._specialists["s1"]["task"].cancelled()
    assert_tools_closed(worker.msgs)


@pytest.mark.parametrize("ending", ["request_input", "limit", "cancel", "kill"])
async def test_terminal_paths_await_nested_children(worker, fake_llm, ending):
    bot_entered, parent_ready, never = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def hook(messages):
        kind = loop_kind(fake_llm.calls[-1]["tools"])
        if kind == "bot_challenge":
            bot_entered.set()
            await never.wait()
        elif kind == "browser" and tool_msgs(messages):
            await bot_entered.wait()
            parent_ready.set()
            if ending == "cancel":
                await never.wait()
            if ending == "kill":
                worker.entry.task.kill_requested = True

    def responder(messages, role, tools):
        if loop_kind(tools) == "login":
            return tool_call("browser__bot_challenge", tab="t1", instruction="验证") if not tool_msgs(messages) else "等验证。"
        if not tool_msgs(messages):
            return tool_call("browser__login", tab="t1", instruction="登录")
        if ending == "request_input":
            return tool_call("browser__request_input", question="缺哪个账号？", context="登录前确认", reason="missing_information")
        return tool_call("browser__specialists")

    fake_llm.hook, fake_llm.responder = hook, responder
    worker.max_steps = 2 if ending == "limit" else 4
    task = asyncio.create_task(worker.run("测试收尾"))
    try:
        await asyncio.wait_for(parent_ready.wait(), 5)
        if ending == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            out = await asyncio.wait_for(task, 5)
            if ending == "request_input":
                assert out["status"] == "needs_input" and out["reason"] == "missing_information"
                assert "登录前确认" in out["summary"] and out["question_id"].startswith("question_")
            else:
                assert out["status"] == "blocked"
                assert out["reason"] == ("killed" if ending == "kill" else "browser_failure")
        assert len(worker._specialists) == 2
        assert all(sp["task"].done() for sp in worker._specialists.values())
        reports = specialist_results(worker.msgs)
        assert len(reports) == 2 and all(r["reason"] == "killed" for r in reports)
        assert worker._collect_finished() == []
        assert_tools_closed(worker.msgs)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_step_limit_cleans_up_unstarted_child(worker, fake_llm):
    fake_llm.push(tool_call("browser__login", tab="t1", instruction="登录"))
    worker.max_steps = 1
    out = await worker.run("限制一步")
    assert out["reason"] == "browser_failure"
    assert len(worker._specialists) == 1 and worker._specialists["s1"]["task"].done()
    assert specialist_results(worker.msgs)[0]["reason"] == "killed"


async def test_step_limit_wraps_up_with_what_was_seen(worker, fake_llm):
    """步数用完：再给一次只能 report 的机会，查到的结果随上限一起交回（12306 查到一半到 30 步，父 agent 不用整个重跑）。"""
    seen: list = []

    def responder(messages, role, tools):
        seen.append([t["function"]["name"] for t in tools])
        if len(seen) == 1:
            return tool_call("browser__specialists")
        return tool_call("browser__report", status="completed", summary="G7311 13:05 上海虹桥→杭州东 二等座 73 元有票；回程还没查")

    fake_llm.responder = responder
    worker.max_steps = 1
    out = await worker.run("查票")
    assert out["status"] == "blocked" and out["reason"] == "browser_failure"
    assert "上限" in out["summary"] and "G7311" in out["summary"]
    assert len(seen[1]) == 1 and "report" in seen[1][0]
    # 同一窗口接着做：上一轮「不能再操作页面」还在上下文里，新一轮要明说步数重新算，工具也全给回来
    out = await worker.run("接着查回程")
    assert any("步数重新算" in str(m.get("content")) and "接着查回程" in str(m.get("content")) for m in worker.msgs)
    assert len(seen[2]) > 1


async def test_same_call_same_result_third_time_gets_a_nudge(worker, fake_llm):
    """T3 连跑：同一句 observe 连发 40 多次把步数耗光。第 3 次起结果里带一句「换做法」，中间换过别的调用就重新数。"""
    out = {"tab": "t1", "content": "（没有包含 \"G7591\" 的行）", "screenshot": {"action_id": "act_1"}}
    args = {"tab": "t1", "query": "G7591"}
    assert "repeat" not in worker._same_again("browser.observe", args, dict(out))
    assert "repeat" not in worker._same_again("browser.observe", args, {**out, "screenshot": {"action_id": "act_2"}})  # 截图编号每次不同，不算结果变了
    third = worker._same_again("browser.observe", args, {**out, "screenshot": {"action_id": "act_3"}})
    assert "连着做了 3 次" in third["repeat"] and third["content"] == out["content"]
    assert "repeat" not in worker._same_again("browser.observe", {"tab": "t1"}, dict(out))
    assert "repeat" not in worker._same_again("browser.observe", args, dict(out))


@pytest.mark.parametrize("status", ["completed", "needs_input", "blocked"])
async def test_specialists_list_reports_actual_status(worker, fake_llm, status):
    fake_llm.push(tool_call("browser__report", status=status, summary="专家结果", reason="sign_in"))
    await worker.exec("browser.login", {"tab": "t1", "instruction": "登录"})
    await worker._specialists["s1"]["task"]
    assert (await worker.exec("browser.specialists", {}))["specialists"][0]["status"] == status
    assert len(worker._collect_finished()) == 1
    assert worker._collect_finished() == []


@pytest.mark.parametrize("cls", [BrowserWorker, LoginSpecialist, BotChallengeSpecialist, CheckoutSpecialist])
async def test_text_without_report_never_completes(worker, fake_llm, cls):
    loop = make_loop(cls, worker)
    loop.max_steps = 3
    fake_llm.responder = lambda m, r, t: "任务完成了。"
    out = await loop.run("测试漏调 report")
    assert out["status"] == "blocked" and out["reason"] == "browser_failure"
    assert len(fake_llm.calls) == 2
    assert sum(m["role"] == "user" and "正文不能结束浏览器任务" in m["content"] for m in loop.msgs) == 1


async def test_missing_report_reminder_allows_real_report(worker, fake_llm):
    fake_llm.push("已完成。", tool_call("browser__report", status="completed", summary="实际报告"))
    assert await worker.run("完成任务") == {"status": "completed", "summary": "实际报告"}


async def test_report_answers_remaining_tool_calls_without_executing(worker, fake_llm):
    fake_llm.push({"tool_calls": [("browser__report", {"status": "completed", "summary": "已完成"}),
                                 ("browser__act", {"tab": "t1", "intent": "多余动作", "actions": [{"kind": "click", "ref": "e1", "effect": "none"}]})]})
    assert (await worker.run("报告"))["status"] == "completed"
    rt = await worker.mgr.runtime(worker.entry)
    assert rt.acts == []
    assert len(tool_msgs(worker.msgs)) == 2
    assert "error" in json.loads(tool_msgs(worker.msgs)[-1]["content"])
    assert_tools_closed(worker.msgs)


# ---------- vision 附件排在整轮 tool 结果之后 ----------

@pytest.mark.parametrize("vision", [False, True])
async def test_vision_attachment_uses_staged_path_after_all_tools(worker, fake_llm, monkeypatch, tmp_path, vision):
    shot = tmp_path / "shot.jpg"
    shot.write_bytes(b"fake-jpeg")

    class ShotRuntime(FakeRuntime):
        async def view(self, *args, **kwargs):
            v = await super().view(*args, **kwargs)
            v["screenshot"]["path"] = str(shot)
            return v

    original_get = design.Policy.get
    monkeypatch.setattr(design.Policy, "get", lambda policy, key, default=None:
                        vision if policy.domain == "tools" and key == "browser.vision" else original_get(policy, key, default))
    worker.mgr.runtime_factory = ShotRuntime.start
    fake_llm.push({"tool_calls": [("browser__observe", {"tab": "t1"}), ("browser__observe", {"tab": "t1"})]},
                  tool_call("browser__report", status="completed", summary="已观察"))
    assert (await worker.run("看页面"))["status"] == "completed"
    image_messages = [m for m in worker.msgs if m["role"] == "user" and isinstance(m["content"], list)]
    assert len(image_messages) == (1 if vision else 0)
    if vision:
        assert image_messages[0]["content"][1]["image_url"]["url"] == "data:image/jpeg;base64," + base64.b64encode(b"fake-jpeg").decode()
        image_index = worker.msgs.index(image_messages[0])
        assert [m["role"] for m in worker.msgs[image_index - 2:image_index]] == ["tool", "tool"]
    assert all(str(shot) not in m["content"] for m in tool_msgs(worker.msgs))
    assert worker._screenshots == []
    assert_tools_closed(worker.msgs)


# ---------- login.advance：验证码由用户本人在页面上输（T-114） ----------

async def test_login_code_never_fills_and_asks_user(worker):
    login = make_loop(LoginSpecialist, worker)
    out = await login.exec("login.advance", {"tab": "t1", "status": "code", "evidence": "验证码页", "code_sent_to": "138****0000"})
    assert out["state"] == "needs_input" and out["reason"] == "verification_code"
    assert (await worker.mgr.runtime(worker.entry)).acts == []


def test_login_schema_has_no_code_entry_fields():
    assert "code_fields" not in LOGIN_ADVANCE["properties"] and "code_submit_button" not in LOGIN_ADVANCE["properties"]


@pytest.mark.parametrize("status,state", [("authenticated", "signed_in"), ("form", "needs_input"), ("provider", "needs_input"),
                                         ("rejected", "rejected"), ("locked", "locked"), ("user_control", "needs_input")])
async def test_login_advance_states(worker, status, state):
    login = make_loop(LoginSpecialist, worker)
    out = await login.exec("login.advance", {"tab": "t1", "status": status, "evidence": "页面证据"})
    assert out["state"] == state
    assert (await worker.mgr.runtime(worker.entry)).acts == []


async def test_login_missing_code_requests_verification_input(worker):
    login = make_loop(LoginSpecialist, worker)
    out = await login.exec("login.advance", {"tab": "t1", "status": "code", "evidence": "验证码页"})
    assert out["state"] == "needs_input" and out["reason"] == "verification_code"
    assert (await worker.mgr.runtime(worker.entry)).acts == []


async def test_login_request_input_preserves_reason(worker, fake_llm):
    login = make_loop(LoginSpecialist, worker)
    fake_llm.push(tool_call("browser__request_input", question="提供验证码", reason="verification_code"))
    out = await login.run("继续登录")
    assert out["status"] == "needs_input" and out["reason"] == "verification_code"


# ---------- bot 状态与 program 权限 ----------

@pytest.mark.parametrize("status,state", [("interactive", "ready"), ("clear", "cleared"), ("ip_blocked", "blocked"), ("managed", "running")])
async def test_bc_assess_status_mapping(worker, status, state):
    bot = make_loop(BotChallengeSpecialist, worker)
    out = await bot.exec("bot_challenge.assess", {"tab": "t1", "status": status, "evidence": "页面证据"})
    assert out["state"] == state
    assert worker.entry.challenges[-1]["status"] == status


async def test_bc_guide_missing_section(worker):
    bot = make_loop(BotChallengeSpecialist, worker)
    result = await bot.exec("bot_challenge.guide", {"guide": "no-such-guide-5ec3b7"})
    assert result == {"name": "no-such-guide-5ec3b7", "available": False, "text": ""}


async def test_bc_recover_reload(worker):
    bot = make_loop(BotChallengeSpecialist, worker)
    result = await bot.exec("bot_challenge.recover", {"tab": "t1", "action": "reload_page"})
    assert result["done"] is True
    rt = await worker.mgr.runtime(worker.entry)
    assert rt.acts == [{"tab": "t1", "intent": "刷新页面", "actions": [{"kind": "reload"}]}]


async def test_bc_recover_replace_environment_refused(worker):
    bot = make_loop(BotChallengeSpecialist, worker)
    result = await bot.exec("bot_challenge.recover", {"tab": "t1", "action": "replace_environment"})
    assert result["refused"] is True and result["reason"] == "no_route"


@pytest.mark.parametrize("cls", [BrowserWorker, LoginSpecialist, CheckoutSpecialist, BotChallengeSpecialist])
async def test_program_only_allowed_for_bot_challenge(worker, cls):
    loop = make_loop(cls, worker)
    out = await loop.exec("browser.act", {"tab": "t1", "intent": "指针动作", "actions": [{"kind": "program", "source": "function step() { return []; }"}]})
    rt = await worker.mgr.runtime(worker.entry)
    if cls is BotChallengeSpecialist:
        assert out["results"][0]["status"] == "done" and len(rt.acts) == 1
    else:
        assert out["error"] == "unsupported" and rt.acts == []


# ---------- observe image 裁剪 ----------

async def test_observe_image_crop(tmp_path):
    """observe_image 裁剪一张 PIL 生成的假截图。"""
    from pam.browser.runtime import BrowserRuntime

    # 用 PIL 生成一张 100x100 测试图
    from PIL import Image
    img = Image.new("RGB", (100, 100), color=(128, 128, 128))
    # 画一个红色区域
    for x in range(20, 40):
        for y in range(20, 40):
            img.putpixel((x, y), (255, 0, 0))

    screens_dir = tmp_path / "screens"
    screens_dir.mkdir()
    img.save(str(screens_dir / "act_0001.jpg"), "JPEG")

    rt = BrowserRuntime.__new__(BrowserRuntime)
    rt.root = tmp_path
    rt._n = 1
    rt.tabs = {"t1": MagicMock(url="https://example.com")}
    rt.active = "t1"

    result = await rt.observe_image("t1", {
        "source": {"screenshot": "act_0001"},
        "crop": {"x": 10, "y": 10, "width": 50, "height": 50},
        "scale": 2.0,
    })
    assert result["width"] == 100  # 50 * 2
    assert result["height"] == 100
    assert result["scale"] == 2.0
    assert result["crop"] == {"x": 10, "y": 10, "width": 50, "height": 50}
    assert Path(result["path"]).exists()


async def test_observe_image_result_unsupported(tmp_path):
    """observe_image source.result 形式 -> unsupported。"""
    from pam.browser.runtime import BrowserRuntime

    rt = BrowserRuntime.__new__(BrowserRuntime)
    rt.root = tmp_path
    rt._n = 0
    rt.tabs = {"t1": MagicMock(url="https://example.com")}
    rt.active = "t1"

    result = await rt.observe_image("t1", {
        "source": {"result": "r1", "images": [0, 1]},
    })
    assert result.get("error") == "unsupported"


# ---------- system() 接受 bot_challenge ----------

def test_system_accepts_bot_challenge():
    """system("bot_challenge", instruction=...) 不报错。"""
    assert "测试" in system("bot_challenge", instruction="测试")


def test_system_accepts_all_specialist_names():
    """system() 接受 worker、login、bot_challenge、checkout。"""
    for name, kw in [
        ("worker", {"task_id": "t", "tab": "t1", "files": ""}),
        ("login", {"instruction": "x", "account": ""}),
        ("bot_challenge", {"instruction": "x"}),
        ("checkout", {"instruction": "x", "checkout": ""}),
    ]:
        assert system(name, **kw).strip()


# ---------- desc() 标题正则放开 ----------

def test_desc_regex_accepts_dotless_names():
    """_HEAD 正则匹配不带点的名字（如 slider-puzzle 指南名）。"""
    from pam.browser.agent import _HEAD
    assert _HEAD.search("## browser.observe\n")
    assert _HEAD.search("## browser\n")
    # 注意：指南名含连字符，但 _HEAD 只匹配 [a-z_] + 可选 .[a-z_]
    # 实际指南名由 design.py 的 _SECTION 正则处理（已含连字符）


# ---------- 浏览器循环走公共驱动 run_loop ----------

async def test_browser_task_is_driven_by_shared_loop(worker, fake_llm, monkeypatch):
    from pam.base import loop_contract

    owners = []
    original_run_loop = loop_contract.run_loop

    async def trace(hooks, ctx):
        owners.append((ctx.state_owner, ctx.state_key))
        return await original_run_loop(hooks, ctx)

    monkeypatch.setattr(loop_contract, "run_loop", trace)
    fake_llm.push(tool_call("browser__report", status="completed", summary="好了"))
    assert await worker.run("做事") == {"status": "completed", "summary": "好了"}
    assert owners == [(loop_contract.SESSION_OWNER, worker.entry.task.task_id)]


async def test_waiting_for_user_owned_specialist_is_bounded(worker, fake_llm):
    """planner 一直轮询 browser.specialists：让路期间不发模型请求，专家交结果后照常扣步数，最终在上限收尾。"""
    release = asyncio.Event()
    planner_calls_while_waiting = []

    async def hook(messages):
        if loop_kind(fake_llm.calls[-1]["tools"]) == "login":
            worker.entry.task.set_status("needs_user")
            await release.wait()
            worker.entry.task.set_status("running")
        elif not release.is_set():
            planner_calls_while_waiting.append(1)
            while tool_msgs(messages) and worker.entry.task.status != "needs_user":
                await asyncio.sleep(0.01)

    def responder(messages, role, tools):
        kind = loop_kind(tools)
        if kind == "login":
            return tool_call("browser__report", status="completed", summary="登录好了")
        if kind is None:
            return tool_call("browser__report", status="blocked", reason="browser_failure", summary="没做完")
        if not tool_msgs(messages):
            return tool_call("browser__login", tab="t1", instruction="登录")
        return tool_call("browser__specialists")

    async def user_logs_in_later():
        await asyncio.sleep(1.5)
        release.set()

    fake_llm.hook, fake_llm.responder = hook, responder
    worker.max_steps = 3
    releaser = asyncio.create_task(user_logs_in_later())
    out = await asyncio.wait_for(worker.run("订票"), 10)
    await releaser
    planner_calls = [call for call in fake_llm.calls if loop_kind(call["tools"]) == "browser"]
    assert out["status"] == "blocked" and out["reason"] == "browser_failure"
    assert len(planner_calls_while_waiting) <= 2  # 启动专家 + 一次轮询，其余时间在 hook 里等
    assert len(planner_calls) == worker.max_steps + 1  # 专家结果回流返还一次等待步
    assert_tools_closed(worker.msgs)


async def test_kill_between_tools_skips_remaining_calls(worker, fake_llm, monkeypatch):
    executed = []
    original_exec = worker.exec

    async def kill_after_first(name, args):
        executed.append(name)
        out = await original_exec(name, args)
        worker.entry.task.kill_requested = True
        return out

    monkeypatch.setattr(worker, "exec", kill_after_first)
    fake_llm.push({"tool_calls": [("browser__tabs", {"kind": "list"}), ("browser__observe", {"tab": "t1"})]})
    out = await worker.run("做事")
    assert out["reason"] == "killed"
    assert executed == ["browser.tabs"]
    assert "本轮被中断" in worker.msgs[-1]["content"]
    assert_tools_closed(worker.msgs)


# ---------- 正式版（browser.human_verification_only）：人机验证交给用户 ----------

@pytest.fixture
def official_edition(monkeypatch):
    from pam.browser import edition

    monkeypatch.setattr(edition, "human_verification_only", lambda: True)


@pytest.fixture
async def official_worker(official_edition, mgr):
    task = BrowserTask(task_id=f"browser-task:{uuid.uuid4()}", session_id="main", title="正式版专家测试")
    task.set_status("running")
    entry = Entry(task=task, parent_session_id="main")
    mgr.entries[task.task_id] = entry
    w = BrowserWorker(mgr, entry)
    yield w
    await w._cancel_children()


def test_daily_edition_keeps_bot_challenge():
    from pam.browser import agent, edition

    assert edition.human_verification_only() is False
    assert agent.planner_tools() is PLANNER_TOOLS and agent.login_tools() is LOGIN_TOOLS and agent.checkout_tools() is CHECKOUT_TOOLS
    assert "browser.bot_challenge" in PLANNER_TOOLS and "browser.human_verification" not in PLANNER_TOOLS


def test_official_tool_sets(official_edition):
    from pam.browser import agent

    planner, login, checkout = agent.planner_tools(), agent.login_tools(), agent.checkout_tools()
    assert set(planner) == {
        "browser.act", "browser.human_verification", "browser.cooldown", "browser.files", "browser.kill_specialist", "browser.login",
        "browser.observe", "browser.pay", "browser.report", "browser.request_input", "browser.specialists", "browser.steer_specialist",
        "browser.tabs", "browser.submit", "browser.ask_files",
    }
    assert set(login) == {"browser.act", "browser.human_verification", "browser.cooldown", "browser.observe",
                          "browser.report", "browser.request_input", "browser.tabs", "login.advance"}
    assert set(checkout) == {"browser.act", "browser.human_verification", "browser.login", "browser.observe", "browser.report",
                             "browser.request_input", "browser.tabs", "checkout.prepare", "checkout.submit"}
    for tools in (planner, login, checkout):
        assert "browser.bot_challenge" not in tools
        kinds = tools["browser.act"]["properties"]["actions"]["items"]["properties"]["kind"]["enum"]
        assert "program" not in kinds


async def test_official_worker_uses_official_tools(official_worker):
    from pam.browser import agent

    assert official_worker.tools is agent.PLANNER_TOOLS_HUMAN_VERIFICATION
    assert "browser.human_verification" in official_worker.system and "browser.bot_challenge" not in official_worker.system


@pytest.mark.parametrize("cls", [BrowserWorker, LoginSpecialist, CheckoutSpecialist])
@pytest.mark.parametrize("result", ["unavailable", "timed_out", "released"])
async def test_human_verification_hands_control_to_user(official_worker, cls, result):
    worker = official_worker
    loop = make_loop(cls, worker)
    rt = await worker.mgr.runtime(worker.entry)
    requests = []

    async def takeover(entry, why):
        requests.append(why)
        return result

    worker.mgr.ask_user_takeover = takeover
    if cls is LoginSpecialist:
        call = loop.exec("login.advance", {"tab": "t1", "status": "challenge", "evidence": "人机验证"})
    else:
        call = loop.exec("browser.human_verification", {"tab": "t1"})
    if result == "released":
        assert (await call)["state"] == "user_returned"
        assert worker.entry.verification_tab is None
    else:
        with pytest.raises(Stop) as pending:
            await call
        assert pending.value.report["reason"] == "captcha"
        with pytest.raises(Stop):
            await worker.exec("browser.report", {"status": "completed", "summary": "完毕"})
    assert requests == [worker.mgr.text("own_captcha")]
    assert rt.acts == []


async def test_daily_login_challenge_points_to_bot_challenge(worker):
    login = make_loop(LoginSpecialist, worker)
    out = await login.exec("login.advance", {"tab": "t1", "status": "challenge", "evidence": "人机验证"})
    assert out["state"] == "challenge" and "browser.bot_challenge" in out["note"]


@pytest.mark.parametrize("cls", [BrowserWorker, LoginSpecialist, CheckoutSpecialist])
async def test_official_program_refused(official_worker, cls):
    loop = make_loop(cls, official_worker)
    out = await loop.exec("browser.act", {"tab": "t1", "intent": "指针动作", "actions": [{"kind": "program", "source": "function step() { return []; }"}]})
    assert out["error"] == "unsupported"
    assert (await official_worker.mgr.runtime(official_worker.entry)).acts == []


def test_official_system_prompts(official_edition):
    for name, kw in [
        ("worker", {"task_id": "t", "tab": "t1", "files": ""}),
        ("login", {"instruction": "x", "account": ""}),
        ("checkout", {"instruction": "x", "checkout": ""}),
    ]:
        text = system(name, **kw)
        assert "人机验证" in text and "bot_challenge" not in text, name
