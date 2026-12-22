# 验证请求身份、原子消费和一次迁移，不执行外部动作。
# 运行：UV_OFFLINE=1 uv run pytest tests/test_approval_request_identity.py -q
# 依赖：现有 app / tmp_path 夹具。
import asyncio

from _switches import mail_send_on, send_tool  # noqa: F401  message.use 发邮件归「发邮件」模块（默认关）
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from pam.base.tool_api import ALLOW_ALL, Tool, ToolContext
from pam.store.db import DB, dumps
from pam.tasking.sentinel import scope_of


ARGS = {"recipient": "a@example.com", "body": "正文"}


def context(call="call-a", owner="turn-a", sid="main"):
    return ToolContext(session_id=sid, origin="chat", turn_id=owner, turn={"tool_call_id": call}, allow=ALLOW_ALL)


def prepare(app, ctx, args=None):
    tool = send_tool(app)
    args = args or ARGS
    return app.sentinel.prepare_request(tool, args, scope_of(tool, args), ctx, "确认")


def test_same_invocation_is_one_request_but_equal_arguments_are_not_identity(app):
    ctx = context()
    first = prepare(app, ctx)
    assert prepare(app, ctx) == first
    assert prepare(app, context("call-b")) != first
    with pytest.raises(ValueError, match="参数已改变"):
        prepare(app, ctx, {**ARGS, "body": "改了"})


def test_only_one_concurrent_consumer_can_dispatch(app):
    ctx = context()
    aid = prepare(app, ctx)
    app.sentinel.decide(aid, "allow_once")
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(app.sentinel.execute_request, aid, ctx, "message.use", ARGS) for _ in range(2)]
        assert sum(c.result().allowed for c in calls) == 1
    row = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,))
    assert row["execution_state"] == "executing" and row["consumed_at"]
    assert app.db.all("SELECT * FROM grants") == []


def test_consumer_must_match_owner_session_tool_and_payload(app):
    ctx = context()
    aid = prepare(app, ctx)
    app.sentinel.decide(aid, "allow_once")
    for changed, tool, args in [(context(owner="other"), "message.use", ARGS),
                                (context(sid="elsewhere"), "message.use", ARGS),
                                (ctx, "phone.sms", ARGS), (ctx, "message.use", {**ARGS, "body": "不同"})]:
        with pytest.raises(ValueError):
            app.sentinel.execute_request(aid, changed, tool, args)
    assert app.sentinel.execute_request(aid, ctx, "message.use", ARGS).allowed


def test_edit_creates_new_request_and_voids_original(app):
    ctx = context()
    aid = prepare(app, ctx)
    edited = {**ARGS, "body": "批准这份"}
    new = app.sentinel.decide(aid, "allow_once", edited_payload=edited)
    assert new["approval_id"] != aid
    old = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,))
    assert old["execution_state"] == "cancelled" and old["replaced_by"] == new["approval_id"]
    gate = app.sentinel.execute_request(aid, ctx, "message.use", ARGS)
    assert gate.allowed and gate.args == edited and gate.approval_id == new["approval_id"]
    assert not app.sentinel.execute_request(aid, ctx, "message.use", ARGS).allowed


async def test_explicit_rule_approves_distinct_consumable_requests_until_revoked(app):
    tool = send_tool(app)
    gid = app.sentinel.grant("channel:email", "allow", "recipient", "a@example.com")
    first = await app.sentinel.gate(tool, ARGS, context())
    second = await app.sentinel.gate(tool, ARGS, context("call-b"))
    assert first.allowed and second.allowed and first.approval_id != second.approval_id
    assert len(app.db.all("SELECT * FROM approvals WHERE consumed_at IS NOT NULL")) == 2
    app.sentinel.revoke(gid)
    app.sentinel.timeout_s = 0.01
    assert not (await app.sentinel.gate(tool, ARGS, context("call-c"))).allowed


def test_explicit_deny_wins_even_over_ready_request(app):
    ctx = context()
    aid = prepare(app, ctx)
    app.sentinel.decide(aid, "allow_once")
    app.sentinel.grant("channel:email", "deny", "recipient", "a@example.com")
    assert not app.sentinel.execute_request(aid, ctx, "message.use", ARGS).allowed
    assert app.db.one("SELECT consumed_at FROM approvals WHERE approval_id=?", (aid,))["consumed_at"] is None


def test_explicit_task_rule_is_bound_to_run_and_no_today_option(app):
    aid = prepare(app, context())
    app.sentinel.decide(aid, "allow_session")
    tool = send_tool(app)
    assert app.sentinel.match_grant(tool, scope_of(tool, ARGS), "main", context())
    assert app.sentinel.match_grant(tool, scope_of(tool, ARGS), "main", context(owner="next-run")) is None
    with pytest.raises(ValueError):
        app.sentinel.grant("channel:email", "allow", "recipient", "b@example.com", "today")


async def test_unrelated_speech_retains_original_and_core_executes_without_model_recall(app, monkeypatch):
    seen = []
    async def handler(app, ctx, args):
        seen.append(dict(args))
        return {"sent": True}
    tool = Tool("identity.send", "", {"type": "object"}, handler, approval="ask")
    app.tools.register(tool)
    ctx = context()
    pending = asyncio.create_task(app.agent.executor.exec_tool("call-a", tool.name, ARGS, ctx, "msg-a"))
    for _ in range(100):
        rows = app.sentinel.list("pending")
        if rows:
            break
        await asyncio.sleep(0.01)
    aid = rows[0]["approval_id"]
    app.sentinel.user_spoke("main")
    await pending
    assert not seen and app.db.one("SELECT status FROM approvals WHERE approval_id=?", (aid,))["status"] == "pending"
    app.sentinel.decide(aid, "allow_once")
    from pam.jobs import bg
    await asyncio.gather(*bg.pending("approval."))
    assert seen == [ARGS]
    assert (await app.agent.executor.resume_request(aid))["status"] == "not_ready"
    assert seen == [ARGS]


async def test_cancelled_request_is_not_resumed(app):
    aid = prepare(app, context())
    app.sentinel.decide(aid, "deny")
    assert (await app.agent.executor.resume_request(aid))["status"] == "not_ready"


def test_source_session_is_not_card_display_session(app):
    sid = app.session_store.new_session("subagent", title="child", parent_id="main")
    aid = prepare(app, context(sid=sid))
    row = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,))
    assert row["session_id"] == "main" and row["source_session_id"] == sid


def test_pre_rename_migration_is_one_time_and_does_not_promote_old_approvals(tmp_path):
    path = tmp_path / "migration.sqlite"
    db = DB(path)
    cols = ("source_session_id", "source_message_id", "owner_id", "invocation_id", "executor", "execution_tool",
            "execution_payload", "request_context", "execution_state", "consumed_at", "replaced_by", "principal", "detached")
    with db.write() as c:
        c.execute("DROP INDEX ix_approval_invocation")
        for col in cols:
            c.execute(f"ALTER TABLE approvals DROP COLUMN {col}")
        for aid, status, audit, later in [("old-approved", "approved", 0, None), ("old-audit", "approved", 1, None),
                                         ("lost-pending", "pending", 0, None),
                                         ("known-later", "pending", 0, dumps({"sid": "s-task", "payload": dumps(ARGS), "parked_at": 1}))]:
            c.execute("INSERT INTO approvals(approval_id,tool,payload,status,decision,audit,later,job_id,created_at) VALUES(?,?,?,?,?,?,?,?,1)",
                      (aid, "message.use", dumps(ARGS), status, "allow_once" if status == "approved" else None, audit, later, "job-a"))
        for gid, source, lifetime, expires in [("implicit", "old-approved", "session", None), ("explicit", None, "durable", None),
                                                ("limited", None, "durable", 9999999999), ("today", None, "today", None)]:
            c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,source_approval,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?,1)",
                      (gid, "channel:email", "allow", "recipient", "a@example.com", lifetime, source, expires))
    db.close()
    db = DB(path)
    assert db.one("SELECT execution_state FROM approvals WHERE approval_id='old-approved'")["execution_state"] == "historical"
    assert db.one("SELECT execution_state FROM approvals WHERE approval_id='old-audit'")["execution_state"] == "historical"
    assert db.one("SELECT reason FROM approvals WHERE approval_id='lost-pending'")["reason"] == "旧版请求需重新确认"
    row = db.one("SELECT * FROM approvals WHERE approval_id='known-later'")
    assert row["execution_state"] == "pending" and row["source_session_id"] == "s-task"
    assert [g["grant_id"] for g in db.all("SELECT * FROM grants")] == ["explicit"]
    db.close()
    db = DB(path)
    assert db.one("SELECT execution_state FROM approvals WHERE approval_id='known-later'")["execution_state"] == "pending"
    db.close()


async def test_danger_request_saves_full_exec_args_and_resumes_original_id(app):
    from pam.jobs import bg
    from test_danger_confirm import card
    app.ws.write("delete-me/file.txt", "test")
    ctx = context()
    args = {"command": "rm -rf delete-me && echo completed", "cwd": ".", "yield_ms": 1000}
    task = asyncio.create_task(app.tool_executor.exec_tool("danger-call", "exec.run", args, ctx, "msg-danger"))
    view = await card(app)
    aid = view["approval_id"]
    row = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,))
    assert row["execution_tool"] == "exec.run" and json.loads(row["execution_payload"])["yield_ms"] == 1000
    app.sentinel.user_spoke("main")
    out = await task
    body = json.loads(out["content"])
    assert body["business_status"] == "not_run" and body["retryable"] is False
    assert body["decision"] == "user_spoke" and body["approval_id"] == aid
    assert "没有同意" not in body["user_wording"]
    assert (app.ws.root / "delete-me/file.txt").exists()
    app.sentinel.decide(aid, "allow_once")
    await asyncio.gather(*bg.pending("approval."))
    assert not (app.ws.root / "delete-me").exists()
    assert app.db.one("SELECT consumed_at FROM approvals WHERE approval_id=?", (aid,))["consumed_at"]
    assert len(app.db.all("SELECT * FROM approvals WHERE tool='exec.danger'")) == 1


def test_payment_record_dedups_only_its_own_transaction(app):
    """付款记录只认同一笔交易（同一件任务）：同一件任务里点过付款就不再点；另一件任务里同店同价的新一笔不被它挡住，也不变成规则。"""
    from types import SimpleNamespace
    from pam.phone import phone_pay
    facts = {"total_minor": 1650, "shop": "shop", "origin_run": "old-run", "stage": "pay"}
    with app.db.write() as c:
        c.execute("INSERT INTO pay_consents(consent_id,session_id,app,facts,source,source_id,created_at,expires_at,taps) VALUES(?,?,?,?,?,?,?,?,?)",
                  ("payment-record", "main", "app", dumps(facts), "card", "old-request", 1, 1,
                   dumps([{"label": "付款", "kind": "pay", "primary": True, "at": 1, "run": "old-run"}])))
    same_transaction = SimpleNamespace(run_id="old-run", ctx=context())
    another_purchase = SimpleNamespace(run_id="new-run", ctx=context())
    assert phone_pay.initiated(app, same_transaction)["source_id"] == "old-request"
    assert phone_pay.initiated(app, another_purchase) is None
    assert app.sentinel.active_rules() == []


async def test_workflow_new_run_has_its_own_request_and_script_arguments(app):
    from test_workflows import SCRIPT, ON, settle
    app.modules.set("workflows", True)
    first = await app.workflows.start("main", script=SCRIPT)
    rid = first["run_id"]
    row = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (first["approval_id"],))
    payload = json.loads(row["execution_payload"])
    assert payload["run"] == rid and payload["script_sha"] and "args" in payload
    app.sentinel.decide(row["approval_id"], "deny")
    await settle(app, rid)
    second = await app.workflows.start("main", resume_from=rid)
    assert second["approval_id"] != first["approval_id"]
    app.sentinel.decide(second["approval_id"], "deny")
    await settle(app, second["run_id"])


from test_phone_pay import on  # noqa: E402,F401 existing offline phone fixture


async def test_phone_each_payment_action_requires_its_own_request(on):
    from test_phone_pay import Driver, CONFIRM, wait_cards
    driver = await Driver(on).start()
    first = asyncio.create_task(driver.tap(CONFIRM, "@e14", "极速支付", key="payment-action-1"))
    (row,) = await wait_cards(on, driver.run_id)
    on.sentinel.decide(row["approval_id"], "allow_once")
    assert (await first)["allowed"]
    assert json.loads(on.db.one("SELECT execution_payload FROM approvals WHERE approval_id=?", (row["approval_id"],))["execution_payload"])["action"]["ref"] == "@e14"
    second = asyncio.create_task(driver.tap(CONFIRM, "@e14", "极速支付", key="payment-action-2"))
    for _ in range(100):
        pending = on.sentinel.list("pending")
        if pending:
            break
        await asyncio.sleep(0.01)
    assert pending and pending[0]["approval_id"] != row["approval_id"] and not second.done()
    on.sentinel.decide(pending[0]["approval_id"], "deny")
    assert not (await second)["allowed"]
    assert on.sentinel.active_rules() == []


async def test_phone_request_identity_cannot_be_reused_for_changed_action_or_redispatch(on):
    from test_phone_pay import Driver, CONFIRM, wait_cards, PKG
    driver = await Driver(on).start()
    await driver.see(CONFIRM, {"action": "tap", "ref": "@e14", "label": "极速支付"})
    params = {"run_token": driver.tok, "risk": "money", "label": "极速支付", "app": PKG,
              "approve_key": "one-action", "action": {"type": "tap", "ref": "@e14"}}
    first = asyncio.create_task(driver.r.call("phone.task.approve", params, driver.c))
    (row,) = await wait_cards(on, driver.run_id)
    on.sentinel.decide(row["approval_id"], "allow_once")
    granted = await first
    assert granted["allowed"]
    # 回包丢了、手机用同一 key 重发：回原结果，不出第二张卡（S16-F1）；每个 key 至多点一次由手机保证
    repeat = await driver.r.call("phone.task.approve", params, driver.c)
    assert repeat["allowed"] and repeat["approval_id"] == granted["approval_id"] == row["approval_id"]
    assert len(await wait_cards(on, driver.run_id)) == 1
    taps = [t for r in on.db.all("SELECT taps FROM pay_consents") for t in json.loads(r["taps"] or "[]")]
    assert len(taps) <= 1  # 重发不在付款记录上多记一下
    changed = await driver.r.call("phone.task.approve", {**params, "action": {"type": "tap", "ref": "@e13"}}, driver.c)
    assert not changed["allowed"] and changed["decision"] == "changed"


def test_no_parameter_ticket_or_second_consumption_entry():
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "src/pam"
    sentinel = (root / "tasking/sentinel.py").read_text()
    for removed in ("_take_ticket", "_take_session_ticket", "_pending_same", "_later_dup", "_conversation", "_ongoing_plan", "TICKET_TTL_S", "USER_SPOKE_HINT"):
        assert removed not in sentinel
    consumers = []
    for path in root.rglob("*.py"):
        source = path.read_text()
        if "consumed_at=?" not in source:
            continue
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and "consumed_at=?" in (ast.get_source_segment(source, node) or ""):
                consumers.append((str(path.relative_to(root)), node.name))
    assert consumers == [("tasking/sentinel.py", "execute_request")]
    assert "decision in ALLOW" not in (root / "hybrid/remote.py").read_text()
    assert "preapproved" not in (root / "workflows/__init__.py").read_text()


async def test_saved_request_preserves_execution_constraints(app):
    ctx = context()
    ctx.audience = "subagent"
    ctx.depth = 2
    ctx.allow = frozenset({"message.use"})
    ctx.turn["outside_read"] = "external-document"
    aid = prepare(app, ctx)
    saved = json.loads(app.db.one("SELECT request_context FROM approvals WHERE approval_id=?", (aid,))["request_context"])
    assert saved["audience"] == "subagent" and saved["depth"] == 2
    assert saved["allow"] == ["message.use"] and saved["turn"]["outside_read"] == "external-document"
