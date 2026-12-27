# 块 5 收尾（B5c）：R5 复审里块 5 那五条缺口 + 一条低危的验收用例。
# 1) 单引号里的密文槽只被标进 SecretBinding.unsafe、全仓无消费点 → 执行前拒绝（not_run + code=secret_unsafe_shell）；
# 2) 编辑过的卡被自己的旧哈希拒 → 换用 edited_payload / 替换行重算的规范哈希并写回卡上；
# 3) secret 按上下文广播（作用域内 create_task / bg.spawn 都继承 PAM_SECRET_*）→ 只在领到租约的那个 task 上生效；
# 4) seal 不是单一出口（两条带密文的 not_run 拒绝 + hybrid 直返绕过封章）→ 都经同一个封章，远端回包带 business_status；
# 5) phone._scheduled_by_user 误拒用户自建的 reminder / 一次性任务 → 按 created_by/kind/心跳 的显式组合判；
# 低危：clip 把正文里普通的 `<<<` 当半截标记切掉 → 只对看起来像外部内容块的前缀生效。
from __future__ import annotations

import asyncio
import contextlib
import json
import types

from pam.base import oscompat
from pam.base.tool_api import ALLOW_ALL, Tool, ToolContext
from pam.guard import safety
from pam.turn import turn_tools


# ---------------- 1. 单引号里的槽：执行前拒绝（不是「跑一条拿不到密钥的命令」） ----------------
class _Cfg:
    providers: list = []
    data_dir = None


class _App:
    connectors = None
    db = None
    model_sources = None


def _redactor() -> safety.Redactor:
    return safety.Redactor(_App(), _Cfg())


def _ctx(turn: dict | None = None, origin: str = "chat") -> ToolContext:
    return ToolContext("main", origin=origin, turn_id="turn-a", turn=turn if turn is not None else {}, allow=ALLOW_ALL)


def test_secret_refusal_names_the_single_quoted_slots():
    red = _redactor()
    ref = red._ref_for("hunter2-value")
    bound = red.bind("exec.run", {"command": f"printf %s '{ref}'"})
    assert bound.unsafe_refs == (ref,), "拒绝时要能点名是哪个代号落进了单引号"
    refusal = safety.secret_refusal(bound, "zh")
    assert refusal is not None
    assert refusal["code"] == safety.SECRET_UNSAFE_SHELL and refusal["not_run"] is True
    assert ref in refusal["error"], "给模型的话要点名那个代号"
    assert refusal["user_wording"] and "PAM_SECRET" not in refusal["user_wording"], "用户话术里不该出现技术名"


def test_secret_refusal_is_none_for_a_double_quoted_slot():
    red = _redactor()
    ref = red._ref_for("hunter2-value")
    bound = red.bind("exec.run", {"command": f'printf %s "{ref}"'})
    assert safety.secret_refusal(bound, "zh") is None, "双引号里的槽 shell 会展开：不该当拒绝理由"


async def test_unsafe_slot_never_reaches_the_handler_and_carries_business_status(app, monkeypatch):
    """端到端：命令文本里的槽落在单引号里 → 拒绝执行（handler 一次都没跑），结果带 code 与业务层信封。"""
    ran = []

    async def handler(_app, _ctx, args):
        ran.append(dict(args))
        return {"output": "should-not-run", "exit_code": 0}

    monkeypatch.setattr(safety, "_SHELL_TOOLS", frozenset({*safety._SHELL_TOOLS, "probe.run"}))
    app.tools.register(Tool("probe.run", "", {"type": "object"}, handler, approval="never"))
    ref = app.redactor._ref_for("hunter2-value")
    out = await app.agent.executor.exec_tool("call-unsafe", "probe.run", {"command": f"printf %s '{ref}'"}, _ctx(), "msg-1")
    assert ran == [], "单引号里的槽拿不到密钥：这条命令不该被执行"
    assert out["status"] == "denied"
    body = json.loads(out["content"])
    assert body["code"] == "secret_unsafe_shell" and body["not_run"] is True
    assert body["business_status"] == "not_run", "拒绝也要走同一个出口封章（R5 第 4 条）"
    assert body.get("user_wording")


async def test_missing_ref_is_refused_before_execution(app):
    ran = []

    async def handler(_app, _ctx, args):
        ran.append(dict(args))
        return {"output": "should-not-run", "exit_code": 0}

    app.tools.register(Tool("probe.miss", "", {"type": "object"}, handler, approval="never"))
    out = await app.agent.executor.exec_tool("call-miss", "probe.miss", {"text": "${SECRET_deadbeef}"}, _ctx(), "msg-2")
    assert ran == []
    body = json.loads(out["content"])
    assert body["code"] == "secret_unknown_ref" and body["not_run"] is True
    assert body["business_status"] == "not_run"


# ---------------- 2. 编辑过的卡：按改后的参数重算哈希（不再被旧 sec_digest 拒） ----------------
class _Cursor:
    def __init__(self, sink: list):
        self.sink = sink

    def execute(self, sql, params):
        self.sink.append((sql, params))


class _Db:
    """只够 _approval_digest_problem 用的假库：一行审批记录 + 记下写回。"""

    def __init__(self, row: dict):
        self.row, self.writes = row, []

    def one(self, sql, args):
        return self.row

    @contextlib.contextmanager
    def write(self):
        yield _Cursor(self.writes)


def _executor(row: dict):
    red = _redactor()
    ex = object.__new__(turn_tools.ToolExecutor)
    ex.app = types.SimpleNamespace(redactor=red)
    ex.db = _Db(row)
    return ex, red


def _sealed_row(red, old_args, run_args, *, edited_payload=None, replaces=None):
    card = {"sec_digest": red.approval_digest("exec.run", old_args)}
    if replaces:
        card["replaces"] = replaces
    return {"tool": "exec.run", "execution_tool": "exec.run", "execution_payload": json.dumps(run_args),
            "payload": json.dumps(run_args), "edited_payload": edited_payload, "card": json.dumps(card)}


def test_edited_card_is_not_rejected_by_the_old_digest_and_gets_resealed():
    row_probe = {"tool": "exec.run", "execution_tool": "exec.run", "execution_payload": "{}", "payload": "{}",
                 "edited_payload": None, "card": "{}"}
    ex, red = _executor(row_probe)
    ref = red._ref_for("hunter2-value")
    old_args = {"command": f"echo {ref} one"}
    run_args = {"command": f"echo {ref} two"}  # 他在卡上把参数改了
    ex.db.row = _sealed_row(red, old_args, run_args, replaces="apr_old")  # sentinel 造的替换行：edited_payload 是 NULL
    assert ex._approval_digest_problem("exec.run", run_args, "apr_new") is None, "改过的卡不该被自己的旧哈希拒掉"
    assert ex.db.writes, "重算的规范哈希要写回卡上"
    written = json.loads(ex.db.writes[-1][1][0])
    assert written["sec_digest"] == red.approval_digest("exec.run", run_args)
    assert written["replaces"] == "apr_old", "写回只换 sec_digest，别的键原样留着"


def test_directly_edited_payload_is_accepted_and_resealed():
    ex, red = _executor({})
    ref = red._ref_for("hunter2-value")
    old_args = {"command": f"echo {ref} one"}
    run_args = {"command": f"echo {ref} three"}
    ex.db.row = _sealed_row(red, old_args, run_args, edited_payload=json.dumps(run_args))
    assert ex._approval_digest_problem("exec.run", run_args, "apr_edit") is None
    assert json.loads(ex.db.writes[-1][1][0])["sec_digest"] == red.approval_digest("exec.run", run_args)


def test_untouched_card_with_a_foreign_digest_is_still_rejected():
    """没编辑过的卡：卡上哈希对不上就是拒（这条行为不能被上面的放宽带走）。"""
    ex, red = _executor({})
    args = {"command": "echo hello"}
    row = _sealed_row(red, {"command": "echo other"}, args)
    ex.db.row = row
    assert ex._approval_digest_problem("exec.run", args, "apr_plain"), "没编辑过的卡换了参数模板必须拒"


# ---------------- 3. secret 只在领到租约的那个 task 上生效 ----------------
def test_secret_env_scope_still_works_in_the_same_task():
    with oscompat.secret_env_scope({"PAM_SECRET_abcdef12": "s3cret"}):
        assert oscompat.child_env(None)["PAM_SECRET_abcdef12"] == "s3cret"
    assert "PAM_SECRET_abcdef12" not in oscompat.child_env(None)


async def test_task_created_inside_the_scope_does_not_get_the_secret():
    seen = {}

    async def other():
        seen["env"] = oscompat.child_env(None)

    with oscompat.secret_env_scope({"PAM_SECRET_abcdef12": "s3cret"}):
        assert oscompat.secret_env() == {"PAM_SECRET_abcdef12": "s3cret"}, "领到租约的这个 task 照常拿"
        await asyncio.create_task(other())
    assert "PAM_SECRET_abcdef12" not in seen["env"], "作用域内 await 期间起的 task（bg.spawn / 看门狗）不该拿到真值"


async def test_grandchild_task_does_not_get_the_secret_either():
    seen = {}

    async def inner():
        seen["env"] = oscompat.child_env(None)

    async def outer():
        await asyncio.create_task(inner())

    with oscompat.secret_env_scope({"PAM_SECRET_abcdef12": "s3cret"}):
        await asyncio.create_task(outer())
    assert "PAM_SECRET_abcdef12" not in seen["env"]


async def test_secret_call_arms_the_scope_inside_the_executing_task():
    """执行器的用法：作用域在子任务内部挂，创建子任务的那一层从头到尾没有真值。"""
    got = {}

    async def handler():
        got["env"] = oscompat.child_env(None)
        got["foreign"] = {}

        async def nested():
            got["foreign"] = oscompat.child_env(None)

        await asyncio.create_task(nested())
        return "ok"

    async def runner():
        return await asyncio.ensure_future(oscompat.secret_call({"PAM_SECRET_abcdef12": "s3cret"}, handler))

    assert "PAM_SECRET_abcdef12" not in oscompat.child_env(None), "挂作用域之前那一层没有真值"
    assert await runner() == "ok"
    assert got["env"]["PAM_SECRET_abcdef12"] == "s3cret", "handler 自己的 task 拿得到"
    assert "PAM_SECRET_abcdef12" not in got["foreign"], "handler 里再起的 task 拿不到"


def test_turn_tools_arms_the_lease_inside_the_handler_task():
    src = (turn_tools.__file__ and open(turn_tools.__file__, encoding="utf-8").read()) or ""
    assert "oscompat.secret_call(live.env" in src, "执行器要在子任务内部挂租约，而不是包在创建子任务的那一层"
    assert "with oscompat.secret_env_scope(live.env):" not in src


# ---------------- 4. 封章是单一出口：远端回包也带 business_status ----------------
def test_seal_exit_is_the_only_place_that_seals():
    src = open(turn_tools.__file__, encoding="utf-8").read()
    assert src.count("toolresult.seal(") == 1, "封章只在一个函数里（_seal_exit）"
    assert "_remote_exit(" in src, "远端回包也要过同一个封章"


def test_remote_reply_with_failed_outcome_gets_a_business_status():
    ex = object.__new__(turn_tools.ToolExecutor)
    record = {"id": "call-r", "name": "exec.run", "args": {}, "status": "ok",
              "content": json.dumps({"ok": True, "result": {"outcome": "failed", "message": "设备说没做成"}})}
    out = ex._seal_exit("exec.run", record, whole=True)
    assert out["business_status"] == "failed", "远端 ok:true + outcome:failed 不能当成成功（X2-04）"
    assert out["status"] == "ok" and out["content"] == record["content"], "原键与正文不改，只加信封"


def test_remote_plain_success_reply_is_sealed_as_succeeded():
    ex = object.__new__(turn_tools.ToolExecutor)
    out = ex._seal_exit("file.read", {"id": "c", "name": "file.read", "args": {}, "status": "ok", "content": "读到正文"}, whole=True)
    assert out["business_status"] == "succeeded"


async def test_remote_exec_goes_through_the_shared_exit(app):
    """端到端：远端直返的那条也要过封章（以前 return await hybrid.execute(...) 回来什么都没有）。"""
    record = {"id": "call-remote", "name": "probe.remote", "args": {}, "status": "ok",
              "content": json.dumps({"ok": True, "result": {"outcome": "failed", "message": "没做成"}})}

    async def execute(call_id, tool, args, ctx, message_id):
        return dict(record, id=call_id)

    app.hybrid = types.SimpleNamespace(should_remote=lambda tool, args, ctx: True, execute=execute)

    async def handler(_app, _ctx, args):
        raise AssertionError("远端调用不该落到本机 handler")

    app.tools.register(Tool("probe.remote", "", {"type": "object"}, handler, approval="never"))
    out = await app.agent.executor.exec_tool("call-remote", "probe.remote", {"x": 1}, _ctx(), "msg-remote")
    assert out["business_status"] == "failed"
    assert out["status"] == "ok"


# ---------------- 5. phone：用户自建的提醒 / 一次性任务算授权 ----------------
def test_task_owner_uses_the_explicit_combination():
    from pam.phone import phone_use

    assert phone_use._task_owner({"created_by": "user"}) == "user"
    assert phone_use._task_owner({"created_by": "assistant", "kind": "agent"}) == "assistant"
    assert phone_use._task_owner({"created_by": None, "kind": "agent", "remind": "plain"}) == "user", \
        "他自建的提醒（created_by 走了默认值 system）算他的授权"
    assert phone_use._task_owner({"created_by": "system", "kind": "agent"}) == "user", "一次性 / agent 任务同理"
    assert phone_use._task_owner({"created_by": "system", "kind": "diary"}) == "system", "后台管线作业不是他建的"
    assert phone_use._task_owner({"created_by": "system", "kind": "agent", "is_heartbeat": 1}) == "system"
    assert phone_use._task_owner({"job_id": "heartbeat-ideas", "created_by": "system", "kind": "agent"}) == "system"


class _TaskDb:
    def __init__(self, row):
        self.row = row
        self.sql = ""

    def one(self, sql, args):
        self.sql = sql
        return self.row


class _TaskApp:
    def __init__(self, row):
        self.db = _TaskDb(row)


def test_scheduled_phone_dispatch_accepts_the_users_own_reminder():
    from pam.phone import phone_use

    ctx = _ctx(origin="schedule")
    ctx.job_id = "job_reminder"
    # 提醒 / 一次性任务：tasks.create 的默认值把它记成 system，以前这里会拒（到点了却不肯动手机）
    assert phone_use._scheduled_by_user(_TaskApp({"created_by": "system", "kind": "agent", "remind": "plain", "is_heartbeat": 0}), ctx) is True
    assert phone_use._scheduled_by_user(_TaskApp({"created_by": "user", "kind": "agent"}), ctx) is True
    # 助手自己建的、后台心跳作业：仍然不是他的授权
    assert phone_use._scheduled_by_user(_TaskApp({"created_by": "assistant", "kind": "agent"}), ctx) is False
    assert phone_use._scheduled_by_user(_TaskApp({"created_by": "system", "kind": "memory", "is_heartbeat": 1}), ctx) is False
    # 查不到任务行 / 不是在跑定时任务：fail closed
    assert phone_use._scheduled_by_user(_TaskApp(None), ctx) is False
    assert phone_use._scheduled_by_user(_TaskApp({"created_by": "user"}), _ctx(origin="chat")) is False


# ---------------- 6. phone.use 的出口契约：拒绝态也带 run_id（上层不 KeyError） ----------------
async def test_phone_use_denial_returns_a_complete_structure(app, monkeypatch):
    """派前就停下（授权闸 / 投放回合只读 / 参数写错）时还没有 Run：结果里必须有 run_id（None），
    并且照旧能从 not_run / code 判出「没开始」——上层读 out["run_id"] 不会 KeyError。"""
    from pam.phone import phone_use
    from pam.turn import consent as consent_mod

    monkeypatch.setattr(consent_mod, "check", lambda *a, **k: consent_mod.ConsentVerdict(consent_mod.PROPOSE, "这一轮没有你的话作依据", level=consent_mod.PLAN))
    before = dict(phone_use.RUNS)
    out = await phone_use._use(app, _ctx(origin="proactive"), {"action": "run", "goal": "看一下淘宝订单"})
    assert out["not_run"] is True and out["code"] == "phone_authorization_required"
    assert "run_id" in out and out["run_id"] is None, "拒绝时也要有 run_id 这个键"
    assert dict(phone_use.RUNS) == before, "被拒的派发不该建 Run"

    delivery = ToolContext("main", origin="proactive", audience="delivery", turn_id="turn-a", turn={}, allow=ALLOW_ALL)
    out = await phone_use._use(app, delivery, {"action": "run", "goal": "看一下淘宝订单"})
    assert "run_id" in out and out["run_id"] is None and out.get("error")

    out = await phone_use._use(app, _ctx(), {"action": "不是动作"})
    assert "run_id" in out and out["run_id"] is None and out.get("error")


# ---------------- 低危：clip 只对看起来像外部内容块的前缀去半截标记 ----------------
def test_clip_keeps_plain_triple_angle_text():
    assert safety.clip("a <<< b", 6) == "a <<< …", "正文里普通的 <<< 不是标记，不能当半截标记连正文一起切"
    assert "<<EOF" in safety.clip("cat <<EOF\nhi\n", 10), "heredoc 的开头不该被当标记切走"


def test_clip_still_drops_a_real_half_marker():
    body = safety.wrap_external("正文" * 40, "网页")
    cut = safety.clip(body, body.index("外部内容") + 6)  # 切在开标记中间
    assert "<<<" not in cut, "真的是（半截的）外部内容标记：整段去掉，不留下 `<<<外部内`"
