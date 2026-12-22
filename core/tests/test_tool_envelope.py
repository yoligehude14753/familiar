# W3 工具结果信封：运输层（送到了没有）与业务层（这件事成没成）分开。
# 以前全站只有一个 failed()，它看顶层 error / ok:false / outcome=unknown，而真实结论从来不在顶层：
#   exec 的结论活在 output 文本里（exit_code=0 + 「connection failed」照样判成功），
#   手机 / 节点回包活在 result 里（{ok:true, result:{outcome:"done"}} 就算做成了，哪怕没有订单状态、没有所停页面）。
# 于是事实表写「成功」、模型说「已查」、chat.vet 无从反驳。
# 这里锁住四件事：
#   1. exit_code=0 但正文里写着报错 → 不是成功（failed），事实表和 render 都不许出现「成功」
#   2. exit_code≠0 而正文干净（grep -c 没匹配）→ partial，别误伤成失败，也别当成成功
#   3. 手机只回「做完了」、没有订单状态 / 所停页面 / 凭据 → unknown（不能当成有据可查的结果）；带凭据才是 succeeded
#   4. 事实表带 goal（phone.use 的目标叫 goal，今天在事实表里是空的）
# 跑：cd core && .venv/bin/python -m pytest tests/test_tool_envelope.py -x -q
from __future__ import annotations

import json

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.base.toolresult import (FAILED, IN_PROGRESS, NOT_RUN, PARTIAL, STATUSES, SUCCEEDED, UNKNOWN, Envelope,  # noqa: F401
                                 exec_status, failed, failed_envelope, judged, normalize, signals, stamp)
from pam.store.db import new_id
from pam.tools import phone as mt
from pam.turn import honest, vet


def execc(exit_code=0, output="", **kw):
    """procs._shape 交回的形状（命令结果）。"""
    return {"exit_code": exit_code, "cwd": ".", "output": output, "truncated": False, **kw}


def call(name="exec.run", status="ok", content="{}", **extra):
    return {"name": name, "args": extra.pop("args", {}), "status": status, "content": content, **extra}


def facts(calls, **kw):
    return vet.build_facts(list(calls), [], acting=lambda n: True, **kw)


# ---------- 1. exit 0 + 失败正文：不是成功（核心回归点）----------

@pytest.mark.parametrize("code,output,status", [
    (0, "6 passed", SUCCEEDED), (1, "", PARTIAL), (None, "stopped", PARTIAL),
    (127, "command not found", FAILED),
])
def test_device_writes_survive_exec_and_fact_rendering(code, output, status):
    paths = ["/Users/dev/project/out/result.csv", "/Users/dev/project/summary.md"]
    raw = execc(code, output, written=paths, device_id="dev-mac")
    env = normalize("exec.run", raw)
    assert env.business_status == status
    assert env.effect["changed"] == paths and not env.retryable
    result = stamp(raw, env)
    assert result["written"] == paths and normalize("exec.run", result) == env
    f = facts([call(content=json.dumps(result), args={"device_id": "dev-mac"}, status=judged(result))])
    assert f["calls"][0]["device"] == "dev-mac"
    assert all(path in vet.render(f) for path in paths)


def test_exec_exit0_with_failure_body_is_not_success():
    """`python ticket.py query | head` 这种：正文写着 connection failed，退出码却是 0（管道吞了）——判「没做成」，不判成功。"""
    raw = execc(0, "query: 12306 connection failed: TimeoutError\n")
    env = normalize("exec.run", raw)
    assert env.transport_ok is True  # 命令真的跑了、输出也拿到了
    assert env.business_status == FAILED  # 但这件事没成
    assert "connection failed" in env.why  # 为什么：把正文里那一行原样说出来
    assert env.retryable is False  # 查询可能已经有后果，不自动重发
    out = stamp(raw, env)
    assert failed(out) and judged(out) == "error"  # 老判据也认它没做成（工具卡不再是 ok）
    assert out["exit_code"] == 0 and out["output"].startswith("query: 12306")  # 原有键一个没动
    assert out["business_status"] == FAILED and out["business_note"]


def test_failure_body_never_renders_as_done():
    """同一份结果进事实表：状态不是成功、正文摘要不许出现（没拿到的东西不是「结果」）、render 里不许有「成功」。"""
    out = stamp(execc(0, "query: 12306 connection failed: TimeoutError\n"), normalize("exec.run", execc(0, "connection failed")))
    f = facts([call("exec.run", "error", json.dumps(out, ensure_ascii=False), args={"action": "run", "command": "python ticket.py query | head"})])
    assert f["calls"][0]["status"] == "failed"
    assert f["calls"][0]["result"] == ""
    assert "connection failed" in f["calls"][0]["error"]
    text = vet.render(f)
    assert "—— 成功" not in text and "结果摘要" not in text  # 状态词不是成功、也没有正文摘要（报错行只作为原因出现）
    assert "exec.run run `python ticket.py query | head` —— 失败" in text


def test_exec_status_variants():
    assert exec_status(0, "验收\n") == (SUCCEEDED, "")
    assert exec_status(0, "fatal: not a git repository\n")[0] == FAILED
    assert exec_status(0, "Traceback (most recent call last):\n  File ...\n")[0] == FAILED
    assert exec_status(0, "HTTP status: 502 Bad Gateway\n")[0] == FAILED
    assert exec_status(2, "")[0] == PARTIAL
    assert exec_status(None, "")[0] == UNKNOWN


# ---------- 2. exit≠0 但正文干净：partial（grep -c 没匹配不许误伤）----------

def test_exec_nonzero_exit_with_clean_body_is_partial():
    """`grep -c foo x` 没匹配到返回 1、正文干净：跑完了但不是成功，也不该当成失败去重跑。"""
    raw = execc(1, "")
    env = normalize("exec.run", raw)
    assert env.business_status == PARTIAL
    assert "退出码 1" in env.why and env.why.count("报错") == 1
    assert failed(raw) is False  # 不算失败：loopguard 不会把它记成同一个报错反复重跑
    f = facts([call("exec.run", "ok", json.dumps(stamp(raw, env), ensure_ascii=False), args={"command": "grep -c foo x"})])
    assert f["calls"][0]["status"] == "partial"
    text = vet.render(f)
    assert "只做了一部分 / 跑完了但不是成功" in text and "—— 成功" not in text
    assert "不能说成已经做到了" in text  # partial 也不许被说成「已经查到了」


def test_signals_do_not_fire_on_benign_test_summaries():
    """正常输出里的「0 failed / 10 passed」不是报错信号：误判会天天把好命令记成失败。"""
    assert signals("10 passed, 0 failed in 1.2s") == []
    assert exec_status(0, "10 passed, 0 failed in 1.2s")[0] == SUCCEEDED
    assert exec_status(1, "2 failed, 8 passed in 1.2s")[0] == PARTIAL  # 非 0 退出 + 正文没有报错行：partial，不误伤
    assert signals("Error: could not resolve host api.example.com")  # 明确报错才认


# ---------- 3. 手机 / 节点回包：只回「做完了」= unknown ----------

def test_phone_done_without_receipt_is_unknown():
    """手机报 outcome=done，交回的只有一句 answer：不知道它到底做成了什么（没有订单状态、没有所停页面）→ unknown。"""
    reply = {"ok": True, "result": {"outcome": "done", "answer": "做完了"}}
    env = normalize("phone.sms", reply)
    assert env.transport_ok is True and env.business_status == UNKNOWN
    assert env.receipt is None and "做完了" in env.why
    out = mt.annotate(reply, "phone.sms", {"action": "send"})
    assert out["business_status"] == UNKNOWN and out["receipt"] is None and out["business_note"]
    assert out["result"] == {"outcome": "done", "answer": "做完了"}  # 回包原样：只加字段，不改既有键


def test_phone_done_with_receipt_is_succeeded():
    """同一句话 + 订单凭据：这才是有据可查的做成（事实表和回复都能说「订单已付款 ¥19.9（凭据 …）」）。"""
    reply = {"ok": True, "result": {"outcome": "done", "answer": "付好了", "order_id": "E123456789",
                                    "order_status": "已付款", "amount": "19.90", "screens": "phone-runs/prun_1/screens.json"}}
    env = normalize("phone.sms", reply)
    assert env.business_status == SUCCEEDED
    assert env.receipt == {"kind": "order", "id": "E123456789", "status": "已付款", "amount": "19.90", "evidence": "phone-runs/prun_1/screens.json"}
    out = mt.annotate(reply, "phone.sms", {"action": "send"})
    f = facts([call("phone.sms", "ok", json.dumps(out, ensure_ascii=False), args={"action": "send", "recipients": ["10086"]})])
    text = vet.render(f)
    assert f["calls"][0]["status"] == "ok" and "业务凭据" in text and "E123456789" in text


def test_phone_failed_without_ok_field_is_failed():
    """旧版节点 / 部分出口只回 {outcome:"failed"}、不带 ok:false：判据看 result 里的 outcome，不再当成功。"""
    reply = {"result": {"outcome": "failed", "steps": 3, "message": "停在订单页", "landed_on": "美团·订单详情"}}
    env = normalize("phone.ui", reply)
    assert env.business_status == FAILED
    assert env.effect["executed"] is True and env.effect["steps"] == 3 and env.effect["landed_on"] == "美团·订单详情"
    assert failed(reply) is False  # 老判据看不到 result 里的结论：这正是要补信封的原因
    out = mt.annotate(reply, "phone.ui", {"action": "navigate"})
    assert failed(out) and judged(out) == "error"
    text = vet.render(facts([call("phone.ui", "error", json.dumps(out, ensure_ascii=False), args={"action": "navigate"})]))
    assert "手机上已经做到第 3 步" in text and "停在「美团·订单详情」" in text  # 「去做了没做成」与「没去成」分开说


def test_node_no_retry_codes_are_not_retryable():
    for code in ("denied", "no_answer", "permission_denied"):
        env = normalize("phone.sms", {"ok": False, "error": {"code": code, "message": "用户没有同意"}})
        assert env.business_status == FAILED and env.retryable is False
        assert "不要重发" in vet.render(facts([call("phone.sms", "error", json.dumps(mt.annotate({"ok": False, "error": {"code": code, "message": "用户没有同意"}}, "phone.sms")))]))
    assert normalize("phone.sms", {"ok": False, "error": {"code": "timeout"}}).retryable is True


def test_phone_view_done_without_receipt_carries_run_id():
    """phone.use 的视图（phone_use._view_body）：W1 接上信封前先按 kind 判；done 没有凭据同样不能当成查到了。"""
    env = normalize("phone.use", {"run_id": "prun_x", "status": "finished", "kind": "done", "outcome": "done", "answer": "做完了"})
    assert env.business_status == UNKNOWN and env.receipt["id"] == "prun_x"
    working = normalize("phone.use", {"run_id": "prun_y", "status": "working", "kind": "working"})
    assert working.business_status == IN_PROGRESS and working.effect["handoff"] is True and working.retryable is False


# ---------- 4. 事实表带 goal ----------

def test_vet_facts_carry_goal_for_phone_use():
    """phone.use 的目标叫 goal：不收它，手机上做的事在事实表里连「查的是什么」都不知道（今天 target 是空的）。"""
    c = call("phone.use", "ok", json.dumps({"run_id": "prun_1", "status": "finished", "kind": "done"}), args={"action": "run", "goal": "查 12306 未出行订单"})
    f = facts([c])
    assert f["calls"][0]["target"] == "查 12306 未出行订单"
    assert "查 12306 未出行订单" in vet.render(f)


# ---------- 信封本身：向后兼容 / 幂等 ----------

@pytest.mark.parametrize("result,bad", [
    ({"error": "x"}, True),
    ({"error": "", "ok": True}, False),
    ({"ok": True}, False),
    ({"error": "断了", "outcome": "unknown"}, True),
    ({"business_status": "failed", "business_note": "正文报错"}, True),  # 信封里写着没做成
    ({"business_status": "not_run"}, True),
    ({"business_status": "partial"}, False),  # 跑完了但不是成功：不算失败（事实表另说）
    ({"business_status": "unknown"}, False),
    ("纯文本结果", False),
    (None, False),
])
def test_failed_stays_backwards_compatible(result, bad):
    assert failed(result) is bad


def test_stamp_is_idempotent_and_keeps_existing_keys():
    raw = {"ok": True, "result": {"outcome": "done", "answer": "做完了"}, "run_id": "prun_1"}
    before = json.loads(json.dumps(raw))
    once = stamp(raw, normalize("phone.sms", raw))
    twice = stamp(once, normalize("phone.sms", once))
    assert twice == once and raw == before  # 回包本身没被改（stamp 只加字段，不动原对象）
    assert set(once) >= {"ok", "result", "transport_ok", "business_status", "effect", "receipt", "retryable"}


def test_envelope_statuses_are_the_six_contract_values():
    assert STATUSES == ("succeeded", "failed", "unknown", "partial", "in_progress", "not_run")
    with pytest.raises(ValueError):
        Envelope(business_status="ok")


def test_failed_envelope_not_sent_is_not_run():
    """连回包都拼不出来、命令根本没送到：运输层 False、业务层 not_run（不是「做失败了」）。"""
    env = failed_envelope("手机没有这条命令 message.send", transport_ok=False)
    assert env.business_status == NOT_RUN and env.transport_ok is False and env.retryable is False
    out = stamp({"error": "手机没有这条命令 message.send"}, env)
    assert failed(out) and out["business_status"] == NOT_RUN


def test_backgrounded_command_is_in_progress_with_handoff():
    """转后台不是失败也不是成功：业务层 in_progress + 已经交出去（effect.handoff），并且说清不要重跑。"""
    env = normalize("exec.run", {"status": "running_in_background", "proc_id": "proc_1", "pid": 99, "output_path": "/tmp/o.log", "note": "…"})
    assert env.business_status == IN_PROGRESS and env.effect["handoff"] is True and env.retryable is False
    assert env.receipt["id"] == "proc_1" and "不要重跑" in env.why


# ---------- 5. 渲染面：没做成的东西不许当成「读到的内容」----------

def test_content_text_hides_failed_body_and_prefers_receipt_text():
    bad = call("exec.run", "error", json.dumps(stamp(execc(0, "connection failed"), normalize("exec.run", execc(0, "connection failed"))), ensure_ascii=False))
    assert honest.content_text(bad) == ""
    good = call("phone.sms", "ok", json.dumps({"business_status": "succeeded", "receipt": {"kind": "sms", "text": "快递到了 18:30 前台"}}, ensure_ascii=False))
    assert honest.content_text(good) == "快递到了 18:30 前台"
    assert honest.call_failed(bad).startswith("退出码 0，但正文写着")


# ---------- 6. 端到端：真的跑一条 exit 0 + 报错正文的命令 ----------

async def test_exec_run_carries_business_layer_end_to_end(app):
    """真起一个进程：退出码 0、正文写着 connection failed（`| head` 吞退出码的现场）→ 工具结果带 business_status=failed。"""
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await app.tool_executor.exec_tool(new_id("call"), "exec.run",
                                           {"command": "printf 'query: 12306 connection failed: TimeoutError\\n'"}, ctx, "msg")
    body = json.loads(out["content"])
    assert body["exit_code"] == 0 and body["output"].startswith("query: 12306")
    assert body["business_status"] == FAILED and "connection failed" in body["business_note"]
    assert out["status"] == "error"  # 工具卡不是 ok（failed() 认信封）
    f = facts([{"name": "exec.run", "args": {"command": "printf …"}, "status": out["status"], "content": out["content"]}])
    assert f["calls"][0]["status"] == "failed" and "—— 成功" not in vet.render(f)


async def test_shape_itself_carries_the_business_layer(app):
    """procs._shape 是进程层的出口：转后台的命令跑完也走它，所以业务层在这儿就得算出来（不只经过 exec.run 那层）。"""
    ok = await app.procs.run("main", "printf 'query: 12306 connection failed: TimeoutError\\n'", ".", yield_ms=30_000)
    assert ok["exit_code"] == 0 and ok["business_status"] == FAILED
    assert "connection failed" in ok["business_note"] and ok["output"].startswith("query: 12306")
    part = await app.procs.run("main", "exit 3", ".", yield_ms=30_000)
    assert part["exit_code"] == 3 and part["business_status"] == PARTIAL and "退出码 3" in part["business_note"]
    clean = await app.procs.run("main", "printf 'hi\\n'", ".", yield_ms=30_000)
    assert clean["exit_code"] == 0 and "business_status" not in clean  # 成功且干净：老形状一个字都不多


async def test_exec_run_clean_success_keeps_old_shape(app):
    """成功且干净的命令：原有键不变，但必须带 effect 契约（Evidence v5 的动作/停点轴要读 executed）。"""
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await app.tool_executor.exec_tool(new_id("call"), "exec.run", {"command": "printf 'hi\\n'"}, ctx, "msg")
    body = json.loads(out["content"])
    assert out["status"] == "ok" and body["exit_code"] == 0 and body["output"] == "hi\n"
    assert body["effect"] == {"executed": True, "steps": 0, "changed": [], "landed_on": "", "acted": [], "handoff": False}
