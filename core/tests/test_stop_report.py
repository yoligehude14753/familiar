# 停止后在途汇报与拒绝去重（MVP E13，C1'-5）：发出后停 → 汇报“已发送”；等审批时停 → 卡收掉、汇报“没有执行”；
# 草稿停 → “只起草了”；同一回合被拒 / 过期后再对同一对象送审（换工具也一样）→ 代码直接拒、不再弹卡。全部用假邮件，不连真实邮箱。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import sys
import types

import pytest

from conftest import finish, tool_call
from pam.tools import message as message_tool
from pam import prompts
from pam.jobs import stop_report
from pam.entry.rpc import Rpc
from pam.tasking.sentinel import targets_of


@pytest.fixture
def mt(app):
    app.modules.set("accounts", True)
    app.modules.set("mail_send", True)  # 邮件渠道的发送归「发邮件」（modules.call_owner），默认关
    if app.tools.get(message_tool.NAME) is None:  # 旧名 message.send 只是别名，跟着 message.use 一起登记（04 TA-F3）
        message_tool.register(app.tools)
    return app


@pytest.fixture
def fake_mail(monkeypatch):
    calls = []

    async def send_mail(app, ctx, *, to, subject, body, cc=None, bcc=None, attachments=None, in_reply_to=None, references=None):
        calls.append({"to": to, "subject": subject, "body": body})
        return {"status": "sent", "message_id": "<m1@x>", "outbox_id": "out_fake", "to": to, "subject": subject, "body": body}

    try:
        import pam.tools.mail  # noqa: F401
        monkeypatch.setattr("pam.tools.mail.send_mail", send_mail)
    except ImportError:
        mod = types.ModuleType("pam.tools.mail")
        mod.send_mail = send_mail
        monkeypatch.setitem(sys.modules, "pam.tools.mail", mod)
    return calls


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def email(to="bob@example.com", body="你好"):
    return tool_call(message_tool.NAME, action="send", channel="email", to=[to], subject="周报", body=body)


async def wait_pending(app, n=1, timeout=5):
    for _ in range(int(timeout / 0.05)):
        rows = app.sentinel.list("pending")
        if len(rows) >= n:
            return rows
        await asyncio.sleep(0.05)
    raise AssertionError("no pending approval")


async def _hang_at_call(fake_llm, n):
    """第 n 次模型调用卡住（前面的工具都已执行完），返回到达时 set 的事件。"""
    gate = asyncio.Event()

    async def hook(messages):
        if len(fake_llm.calls) >= n:
            gate.set()
            await asyncio.sleep(30)

    fake_llm.hook = hook
    return gate


async def _stop(app, r):
    turn = app.agent.turns.task("main")
    await r.call("chat.cancel", {"session_id": "main"})
    await asyncio.wait({turn})


def _meta(app, mid):
    return json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"])


def _last_assistant(app):
    return app.db.one("SELECT * FROM messages WHERE session_id='main' AND role='assistant' ORDER BY created_at DESC LIMIT 1")


async def test_stop_after_send_reports_sent(mt, fake_llm, fake_mail):
    app, r = mt, rpc(mt)
    fake_llm.push(email(), "本来要写的回答")
    gate = await _hang_at_call(fake_llm, 2)
    await r.call("chat.stream", {"text": "给 bob 发周报"})
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "allow_once")
    await asyncio.wait_for(gate.wait(), 5)
    await _stop(app, r)
    fake_llm.hook = None
    assert len(fake_mail) == 1
    last = _last_assistant(app)
    assert json.loads(last["meta"]).get("stop_report") is True
    assert "bob@example.com" in last["content"] and "已发送，无法撤回" in last["content"]
    assert "没有执行" not in last["content"]
    done = [e["payload"] for e in app.bus.since(0, 10000) if e["event"] == "delta.message_done" and e["payload"]["message_id"] == last["message_id"]]
    assert len(done) == 1 and "已发送" in (done[0].get("text") or "")  # 端上实时收到这条汇报（整条消息，正文在终态里）


async def test_stop_while_pending_voids_card(mt, fake_llm, fake_mail):
    app, r = mt, rpc(mt)
    fake_llm.push(email(), "不会到这里")
    await r.call("chat.stream", {"text": "给 bob 发周报"})
    rows = await wait_pending(app)
    await _stop(app, r)
    assert fake_mail == []
    row = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (rows[0]["approval_id"],))
    assert row["status"] == "timed_out"  # 停止时收卡（agent._expire_turn_approvals）
    decided = [e for e in app.bus.since(0, 10000) if e["event"] == "approval.decided" and e["payload"].get("approval_id") == row["approval_id"]]
    assert decided
    last = _last_assistant(app)
    assert "审批卡已作废，没有执行" in last["content"] and "已发送" not in last["content"]
    # 作废后再点批准：not_pending，不会发出
    with pytest.raises(Exception):
        app.sentinel.decide(row["approval_id"], "allow_once", strict=True)
    assert fake_mail == []


async def test_stop_after_draft_says_not_sent(mt, fake_llm, fake_mail):
    app, r = mt, rpc(mt)
    fake_llm.push(tool_call(message_tool.NAME, action="draft", channel="email", to="bob@example.com", subject="周报", body="草稿"), "不会到这里")
    gate = await _hang_at_call(fake_llm, 2)
    await r.call("chat.stream", {"text": "起草给 bob 的周报"})
    await asyncio.wait_for(gate.wait(), 5)
    await _stop(app, r)
    fake_llm.hook = None
    content = _last_assistant(app)["content"]
    assert "只起草了，没有发送" in content and "已发送" not in content


async def test_stop_before_any_step_writes_no_report(app, fake_llm):
    """停在第一个字之前、什么都没做：不发汇报；这条输入照样记成被停止，并留一条隐藏说明。"""
    r = rpc(app)
    fake_llm.push("不会到这里")
    gate = await _hang_at_call(fake_llm, 1)
    ack = await r.call("chat.stream", {"text": "写一篇 3000 字的故事"})
    await asyncio.wait_for(gate.wait(), 5)
    await _stop(app, r)
    fake_llm.hook = None
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE json_extract(meta,'$.stop_report')")
    assert _meta(app, ack["message_id"]).get("stopped") is True
    note = app.db.one("SELECT content, meta FROM messages WHERE session_id='main' AND json_extract(meta,'$.runtime')='stopped'")
    assert note and json.loads(note["meta"])["hidden"] is True and "按了停止" in note["content"]
    hist = await r.call("chat.history", {"session_id": "main"})
    assert all("按了停止" not in (m.get("text") or m.get("content") or "") for m in hist["messages"])  # 隐藏说明不给端上看


async def test_stop_after_steps_reports_progress(app, fake_llm):
    """bugs-0.3.9 A3：只做了几步读取（没有对外动作）就被停下，也要有一条「做到哪了」；不经模型、不再起回合。"""
    r = rpc(app)
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO todos(session_id, items, updated_at) VALUES('main', ?, 0)",
                  (json.dumps([{"text": "查三个城市", "status": "completed"}, {"text": "写对比报告", "status": "pending"}], ensure_ascii=False),))
    fake_llm.push({"text": "", "tool_calls": [("cron.list", {})]}, {"text": "", "tool_calls": [("memory.search", {"queries": ["东京人口"]})]}, "不会到这里")
    gate = await _hang_at_call(fake_llm, 3)
    ack = await r.call("chat.stream", {"text": "分三步查资料再写报告"})
    await asyncio.wait_for(gate.wait(), 5)
    await _stop(app, r)
    fake_llm.hook = None
    n_calls = len(fake_llm.calls)
    last = _last_assistant(app)
    assert json.loads(last["meta"]).get("stop_report") is True
    text = last["content"]
    assert text.startswith("已停止。停下之前做了 2 步：") and "看了你的定时任务" in text and "查记忆「东京人口」" in text
    assert "cron.list" not in text
    assert "清单里还没做的：写对比报告" in text and "后面的步骤没有继续做" in text and "对外动作" not in text
    ev = app.bus.since(0, 10000)
    starts = [e["payload"]["message_id"] for e in ev if e["event"] == "delta.message_start"]
    assert last["message_id"] in starts
    done = [e for e in ev if e["event"] == "delta.message_done" and e["payload"]["message_id"] == last["message_id"]]
    assert done and done[0]["payload"]["summary"].startswith("已停止")
    assert _meta(app, ack["message_id"]).get("stopped") is True
    await asyncio.sleep(0.3)
    assert len(fake_llm.calls) == n_calls and not app.agent.busy("main")  # 汇报不调模型；清单没做完也不起隐藏续跑
    assert app.db.kv_get("todo_nudged:main") == app.agent.recovery.todo_sig(app.agent.recovery.open_todo("main"))
    # 下一轮模型读到的上下文里，这个请求后面跟着「已取消」的说明
    fake_llm.push("好的")
    await app.agent.run_turn("在吗", session_id="main")
    sent = json.dumps(fake_llm.calls[-1]["messages"] if isinstance(fake_llm.calls[-1], dict) else fake_llm.calls[-1], ensure_ascii=False, default=str)
    assert "按了停止" in sent and "不要自己接着做" in sent


def _ctx(**turn):
    from pam.base.tool_api import ToolContext

    c = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    c.turn.update(turn)
    return c


def test_progress_lines():
    call = lambda name, status="ok", **a: {"id": "c" + name, "name": name, "args": a, "status": status, "content": json.dumps({"url": "https://example.com/p"})}  # noqa: E731
    ro = {"web_search", "web_fetch.open"}.__contains__  # 只读判断是个函数（agent 里按工具自己声明的属性判）
    # 一步没做完、在途的是只读：不写
    assert stop_report.progress(_ctx(running_tool={"id": "x", "name": "web_search", "args": {"query": "a"}}), [], [], ro, "zh") == []
    assert stop_report.progress(_ctx(), [], [], ro, "zh") == []
    # 一步没做完、在途的可能有后果：写
    lines = stop_report.progress(_ctx(running_tool={"id": "x", "name": "exec.run", "args": {"command": "make build"}}), [], [], ro, "zh")
    assert lines[0] == "已停止。停下时正在做：运行命令 make build（还没拿到结果）。"
    # 做完的逐条列，失败和没获批的标出来，在途的另起一行；web_fetch.open 只有 ref 时取结果里的 url
    calls = [call("web_search", query="日本最大的城市"), call("web_fetch.open", ref="r1"), call("file.write", "error", path="report.md"),
             call("message.use", "denied", action="send", to="bob"), call("chat.react", emoji="👍")]
    lines = stop_report.progress(_ctx(running_tool={"id": "x", "name": "web_search", "args": {"query": "东京人口"}}), calls, [], ro, "zh")
    assert lines == ["已停止。停下之前做了 4 步：", "- 搜索「日本最大的城市」", "- 打开网页 https://example.com/p", "- 写入文件 report.md（没成功）",
                     "- 没批准，没做：bob", "停下时正在做：搜索「东京人口」（还没拿到结果）。", "后面的步骤没有继续做；要接着做，再跟我说一声。"]
    assert all("message.use" not in line for line in lines)
    # 对外动作在自己的小节里写，不在步骤里重复
    lines = stop_report.progress(_ctx(actions=[{"call_id": "cweb_search"}]), calls[:2], [], ro, "zh")
    assert lines[0] == "已停止。停下之前做了 1 步：" and len(lines) == 3
    # 步骤多了只列最后几步
    many = [call("web_search", query=f"q{i}") | {"id": f"c{i}"} for i in range(stop_report.MAX_STEPS + 3)]
    lines = stop_report.progress(_ctx(), many, [], ro, "zh")
    assert lines[1] == "- （更早的 3 步略）" and len(lines) == stop_report.MAX_STEPS + 3
    en = stop_report.progress(_ctx(), calls[:1], [{"text": "write report", "status": "pending"}], ro, "en")
    assert en[0] == "Stopped. Steps done before you stopped (1):" and "Still open on the list: write report." in en


def test_step_label_keeps_urls_whole():
    """bugs-0.3.9.2 N5：网址截成「…issu…」后客户端把省略号连进链接、点开是错的页面；网址整条保留，太长就去掉查询串 / 路径，不加省略号。"""
    u = "https://github.com/ollama/ollama/issues?q=is%3Aissue+is%3Aopen+label%3Abug+sort%3Areactions-%2B1-desc"
    assert stop_report.step_label("web_fetch.open", {"url": u}, "", "zh") == f"打开网页 {u}"
    long = "https://example.com/a/b?" + "x=1&" * 100
    assert stop_report.step_label("web_fetch.open", {"url": long}, "", "zh") == "打开网页 https://example.com/a/b"
    huge = "https://example.com/" + "p" * 400
    assert stop_report.step_label("web_fetch.open", {"url": huge}, "", "zh") == "打开网页 https://example.com"
    assert stop_report.step_label("exec.run", {"command": "x" * 100}, "", "zh").endswith("…")  # 非网址照旧截断


def test_step_label_never_exposes_dotted_tool_names():
    expected = {
        "annual_report.generate": ("生成年终总结", "generate the annual report"),
        "annual_report.usage": ("核对今年的 AI 用量", "check this year's AI usage"),
        "annual_report.latest": ("查看已有年终总结", "view the latest annual report"),
        "annual_report.reangle": ("调整年终总结视角", "change the annual report angle"),
        "annual_report.restyle": ("调整年终总结样式", "restyle the annual report"),
    }
    for name, (zh, en) in expected.items():
        assert stop_report.step_label(name, {}, "", "zh") == zh
        assert stop_report.step_label(name, {}, "", "en") == en
    for name, args in (("cron.list", {}), ("message.use", {"action": "send", "to": "bob"}), ("unknown.dotted", {})):
        for lang in ("zh", "en"):
            assert name not in stop_report.step_label(name, args, "", lang)
    goal = stop_report.step_label("goal.create", {"title": "跑马拉松"}, "", "zh")
    assert "跑马拉松" in goal and "goal.create" not in goal
    assert "job_deadbeef" not in stop_report.step_label("unknown.dotted", {"id": "job_deadbeef"}, "", "zh")


def test_unanswered_approval_does_not_report_a_user_denial():
    for decision, reason in [("user_spoke", "等你批准"), ("held_unattended", "缺少授权")]:
        action = {}
        stop_report.gated(action, decision, False, None)
        assert reason in stop_report._outcome(action, "zh")


async def test_denied_then_same_target_blocked_in_turn(mt, fake_llm, fake_mail):
    app = mt
    # 第一次被拒；模型换旧名工具 message.send 对同一收件人再试 → 代码直接拒，不弹第二张卡
    fake_llm.push(email(), tool_call("message.send", recipient="Bob@example.com", subject="周报", body="换个说法"), "没发出去。")
    t = asyncio.create_task(app.agent.run_turn("给 bob 发周报", session_id="main"))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    res = await asyncio.wait_for(t, 5)
    first, second = res["tool_calls"][0], res["tool_calls"][1]
    assert first["status"] == "denied" and first["approval"]["decision"] == "deny"
    assert second["status"] == "denied" and second["approval"]["decision"] == "deny_repeat"
    assert "代码拦下" in json.loads(second["content"])["hint"]
    for call in (first, second):
        body = json.loads(call["content"])
        assert body["business_status"] == "not_run" and body["retryable"] is False
        assert body["fail"]["kind"] == "denied" and body["fail"]["retryable"] is False
    assert app.db.one("SELECT COUNT(*) AS n FROM approvals WHERE audit=0")["n"] == 1
    assert fake_mail == []
    # 新的一轮（用户重新开口）：同一收件人照常送审
    fake_llm.push(email(), "好的。")
    t = asyncio.create_task(app.agent.run_turn("还是发吧", session_id="main"))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "allow_once")
    res = await asyncio.wait_for(t, 5)
    assert res["tool_calls"][0]["status"] == "ok" and len(fake_mail) == 1


async def test_timed_out_then_same_target_blocked_other_target_asks(mt, fake_llm, fake_mail):
    app = mt
    fake_llm.push(email(), email(body="再试一次"), email(to="carol@example.com"), "完成。")
    t = asyncio.create_task(app.agent.run_turn("发周报", session_id="main"))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "timed_out")  # 同 wait 到点时记的决定
    for _ in range(100):  # 同一收件人再试被代码拦下；别的收件人照常弹卡
        rows = [x for x in app.sentinel.list("pending") if "carol" in x["payload"]]
        if rows:
            break
        await asyncio.sleep(0.05)
    app.sentinel.decide(rows[0]["approval_id"], "allow_once")
    res = await asyncio.wait_for(t, 5)
    decisions = [c["approval"]["decision"] for c in res["tool_calls"]]
    assert decisions == ["timed_out", "deny_repeat", "allow_once"]
    assert [m["to"] for m in fake_mail] == [["carol@example.com"]]


def test_targets_equivalent_across_tools():
    a = targets_of("message.use", {"action": "send", "channel": "sms", "to": ["+8613800000000"], "body": "x"}, "ask")
    b = targets_of("device.invoke", {"command": "sms.send", "params": {"to": "+8613800000000", "body": "y"}}, "ask")
    assert a[0] == b[0] == "send" and a[1] & b[1]
    p = targets_of("checkout.submit", {"merchant": "Shop", "url": "https://www.shop.com/pay"}, "payment")
    assert p == ("payment", frozenset({"shop", "shop.com"}))
    assert targets_of("browser.submit", {}, "ask") == ("send", frozenset({"tool:browser.submit"}))


def test_kind_of():
    assert stop_report.kind_of("message.use", "ask", {}) == "send"
    assert stop_report.kind_of("checkout.submit", "payment", {}) == "payment"
    assert stop_report.kind_of("artifacts.remove", "never", {}) == "delete"
    assert stop_report.kind_of("device.invoke", "never", {"command": "clipboard.get"}) is None
    assert stop_report.kind_of("device.invoke", "never", {"command": "alarm.set"}) == "device"
    assert stop_report.kind_of("file.read", "never", {}) is None


def test_block_in_chat_layouts():
    # 0.3.9.5 提示词瘦身后 shared/stop_report 并入 shared/approvals（标题「审批和停止」）
    for lay in ("user_chat", "side_chat"):
        blocks = prompts.LAYOUTS[lay]
        assert "shared/approvals" in blocks and "shared/stop_report" not in blocks
    text = prompts.load("blocks/shared/approvals")
    assert text.startswith("# 审批和停止") and "以运行时补的停止汇报和工具结果为准" in text
    assert "只有工具结果明确说已发出、已付款、已删除的才这样说，其余一律说没有" in text and "无法撤回" in text and "不要换个工具、写个脚本或换个说法再试" in text



def test_workflow_waiting_for_confirm_is_reported_as_not_started():
    """工作流启动结果的「等确认」是统一词 queued（M44-c 从 pending_approval 改的）：停止汇报要认它，
    说「等你批准、还没做」；以前这里还在比 pending_approval，永远不成立，会落到「已发送，无法撤回」。"""
    e = {"tool": "workflow.run", "kind": "send", "approval": "ask", "args": {}, "state": "running"}
    stop_report.finished(e, "ok", {"run_id": "wf_1", "status": "queued", "approval_id": "apr_1"})
    for lang in ("zh", "en"):
        assert stop_report._outcome(e, lang) == stop_report.t("pending_later", lang)
        assert stop_report._outcome(e, lang) != stop_report.t("done.send", lang)


def test_workflow_started_directly_still_counts_as_sent_out():
    e = {"tool": "workflow.run", "kind": "send", "approval": "ask", "args": {}, "state": "running"}
    stop_report.finished(e, "ok", {"run_id": "wf_1", "status": "running"})
    assert stop_report._outcome(e, "zh") == stop_report.t("done.send", "zh")
