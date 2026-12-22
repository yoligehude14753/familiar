# R5（UNIFY-SPEC §1：不再用正则/关键词改写或删除模型输出；审计 rules-chat 第 5、6 行）：chat.vet。
# 全部是确定性单测 / 假模型回放，不调真模型：
#   · 事实表怎么构造（工具成败、卡、结果未知、本机、只读调用只计数、上限）
#   · 什么时候值得核对（只看事实表，不看回复文字）
#   · 模型的判定怎么落地（一致不动、不一致整条替换、问不到不动、记号不丢）
#   · 条件句、教程与假设句不会被误删
# 跑：cd core && uv run pytest -q tests/test_chat_vet.py
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pam.base import design
from pam import prompts
from pam.turn import vet

from conftest import tool_call

SRC = Path(__file__).resolve().parents[1] / "src" / "pam"


def _call(name, status="ok", content="{}", **extra):
    return {"name": name, "args": extra.pop("args", {}), "status": status, "content": content, **extra}


def _facts(calls=(), cards=(), **kw):
    return vet.build_facts(list(calls), list(cards), acting=lambda n: not n.startswith("file.read"), **kw)


# ---------- 事实表 ----------

def test_facts_name_the_path_or_command_so_a_fallback_write_is_recognisable():
    """文件工具写工作区外失败、改用 exec.run 写成了：事实表要写出两次调用各自对哪个文件 / 哪条命令、成功的 exec 摘要是命令输出（不是 cwd），核对模型才不会把「成了」改成「没写成」。"""
    cmd = 'echo "验收" > /tmp/probe.txt && cat /tmp/probe.txt'
    calls = [_call("file.write", "error", json.dumps({"error": "ValueError: 路径越出工作区：/tmp/probe.txt"}, ensure_ascii=False), args={"action": "write", "path": "/tmp/probe.txt", "content": "验收"}),
             _call("exec.run", "ok", json.dumps({"exit_code": 0, "cwd": ".", "output": "验收\n", "truncated": False}, ensure_ascii=False), args={"action": "run", "command": cmd})]
    f = _facts(calls)
    assert [c["target"] for c in f["calls"]] == ["/tmp/probe.txt", cmd]
    assert f["calls"][1]["result"] == "验收"
    text = vet.render(f)
    assert "file.write write `/tmp/probe.txt` —— 失败" in text and f"exec.run run `{cmd}` —— 成功；结果摘要：验收" in text


def test_facts_clip_long_target():
    f = vet.build_facts([_call("exec.run", args={"command": "x" * 500})], [], acting=lambda n: True, conf={**vet.DEFAULTS, "target_chars": 20})
    assert len(f["calls"][0]["target"]) <= 21 and f["calls"][0]["target"].endswith("…")


def test_facts_list_acting_calls_with_status_and_count_read_only():
    calls = [_call("file.read"), _call("file.write", args={"path": "a.md"}, content=json.dumps({"ok": True})),
             _call("browser.close", "error", json.dumps({"error": "不可用"}, ensure_ascii=False)),
             _call("exec.run", "ok", json.dumps({"ok": False, "message": "命令失败"}, ensure_ascii=False))]
    f = _facts(calls)
    assert [(c["name"], c["status"]) for c in f["calls"]] == [("file.write", "ok"), ("browser.close", "failed"), ("exec.run", "failed")]
    assert f["calls"][1]["error"] == "不可用" and f["calls"][2]["error"] == "命令失败"  # status ok 但结果写着没成功也算失败
    assert f["read_only_calls"] == 1
    text = vet.render(f)
    assert "另有只读调用 1 次" in text and "browser.close —— 失败：不可用" in text and "file.write `a.md` —— 成功" in text


def test_facts_cards_and_none_markers():
    assert "（一次都没有）" in vet.render(_facts()) and "（一张都没有）" in vet.render(_facts())
    f = _facts([], [{"kind": "file", "data": {"path": "outputs/a.pptx", "name": "a.pptx"}}])
    assert f["cards"] == [{"kind": "file", "format": "pptx", "name": "a.pptx"}]
    assert "file（pptx）「a.pptx」" in vet.render(f)


def test_facts_caps_listed_calls_and_trims_long_text():
    conf = {**vet.DEFAULTS, "max_listed_calls": 3, "result_chars": 10, "error_chars": 8}
    calls = [_call("file.write", content="x" * 100) for _ in range(5)] + [_call("exec.run", "error", json.dumps({"error": "e" * 50}))]
    f = vet.build_facts(calls, [], acting=lambda n: True, conf=conf)
    assert len(f["calls"]) == 3 and f["calls_omitted"] == 3
    assert len(f["calls"][0]["result"]) <= 11 and "另有 3 条未列出" in vet.render(f)


def test_facts_local_and_unknown_sections():
    f = _facts([_call("exec.run")], local=(True, False), cant_look=True, unknown=[{"name": "exec.run", "device": "mac1"}])
    text = vet.render(f)
    assert "在他的 Mac 上动过手" in text and "【没有】读屏" in text and "看不了界面" in text and "结果未知的设备命令" in text
    ok = vet.render(_facts([_call("exec.run")], local=(True, True)))
    assert "最后一次改动之后读屏 / 截图核实过" in ok and "【没有】" not in ok
    assert _facts()["local"] is None and "本机" not in vet.render(_facts())


def test_facts_english_labels():
    text = vet.render(_facts([_call("exec.run", "error", json.dumps({"error": "boom"}))]), "en")
    assert "Consequential tool calls" in text and "failed" in text and "Cards attached" in text


def test_call_status_variants():
    assert vet.call_status(_call("x", "ok")) == ("ok", "")
    assert vet.call_status(_call("x", "error", "plain failure text"))[0] == "failed"
    assert vet.call_status(_call("x", "error", json.dumps({"outcome": "unknown", "error": "断开"}))) == ("unknown", "")
    assert vet.call_status(_call("x", "error", "{}", outcome="unknown")) == ("unknown", "")
    assert vet.call_status(_call("x", "error", json.dumps({"error": "x", "not_run": True})))[0] == "not_run"


# ---------- 什么时候核对（只看事实表）----------

def test_needed_only_depends_on_facts():
    assert not vet.needed(_facts())  # 纯聊天：没有东西可核
    assert not vet.needed(_facts([_call("file.read")]))  # 只读
    assert vet.needed(_facts([_call("file.write")]))
    assert vet.needed(_facts([], [{"kind": "letter", "data": {}}]))
    assert vet.needed(_facts([], unknown=[{"name": "exec.run", "device": ""}]))
    assert vet.needed(_facts([], local=(True, True)))
    assert vet.needed(_facts([], hidden_input=True))  # 替后台交回的结果报告
    assert vet.needed(_facts([], origin="proactive"))
    assert vet.needed(_facts([], phone_usable=True))  # M45：手机此刻可用也要核对（回复可能照抄了过期的「不在线」）
    assert vet.needed(_facts([_call("file.read", content=json.dumps({"content": "hello"}))]))  # M45：这一轮读到过原文（回复可能引错）
    assert vet.needed(_facts(), when="always") and not vet.needed(_facts(), when="acted")


# ---------- 判定怎么落地 ----------

def test_parse_only_trusts_explicit_inconsistent_with_text():
    assert vet.parse({"consistent": True, "issues": [], "reply": ""}, "原文").consistent
    assert vet.parse("不是对象", "原文").consistent and vet.parse(None, "原文").consistent and vet.parse({"issues": []}, "原文").consistent
    v = vet.parse({"consistent": False, "issues": ["a", " ", 3], "reply": "  改后  "}, "原文")
    assert not v.consistent and v.reply == "改后" and v.issues == ["a", "3"]
    empty = vet.parse({"consistent": False, "issues": ["a"], "reply": "  "}, "原文")
    assert empty.consistent and empty.skipped == "empty_reply"  # 没给修正全文：不改


def _progress_facts(receipt, *, output="check result", conf=None):
    call = _call("exec.run", content=json.dumps({"exit_code": 0, "output": output, **receipt}, ensure_ascii=False),
                 args={"action": "run", "command": "run checks"})
    return _facts([call], conf=conf) if conf is not None else _facts([call])


@pytest.mark.parametrize("fixed", [
    "6 项检查全部通过，6/6，全部完成。",
    "目前只通过 4/6，仍有 2 项未通过，尚未全部完成。",
])
def test_incomplete_receipt_rejects_dangerous_and_ordinary_rewrites(fixed):
    original = "检查目前只通过 4/6，还有 2 项未通过，尚未完成。"
    facts = _progress_facts({"passed": 4, "failed": 2, "total": 6, "complete": False})
    assert facts["receipts"] and not facts["structured_truncated"] and not facts["calls_omitted"]
    assert vet._r3_receipt_full(facts["receipts"][0]) is False
    assert vet.rewrite_rejection(facts, original, fixed) == "incomplete_receipt_rewrite_disabled"
    verdict = vet.parse({"consistent": False, "issues": ["改写和回执不一致"], "reply": fixed}, original, facts)
    assert verdict.consistent is True and verdict.reply == "" and verdict.skipped == "rewrite_rejected"
    assert verdict.rejected == "incomplete_receipt_rewrite_disabled" and verdict.issues == ["改写和回执不一致"]


def test_incomplete_receipt_guard_covers_truncated_omitted_and_unknown_completion():
    original = "检查只通过 4/6，还有 2 项未通过。"
    ordinary = "目前是 4/6，仍有两项未通过。"
    complete = {"passed": 6, "failed": 0, "total": 6, "complete": True}
    truncated = _progress_facts(complete, conf={**vet.DEFAULTS, "structured_chars": 10})
    assert truncated["receipts"] and truncated["structured_truncated"] is True and truncated["calls_omitted"] == 0
    assert vet._r3_receipt_full(truncated["receipts"][0]) is True
    assert vet.rewrite_rejection(truncated, original, ordinary) == "incomplete_receipt_rewrite_disabled"
    full = _progress_facts(complete)
    omitted = {**full, "structured_truncated": False, "calls_omitted": 1}
    assert vet.rewrite_rejection(omitted, original, ordinary) == "incomplete_receipt_rewrite_disabled"
    unknown = _progress_facts({"total": 6})
    assert unknown["receipts"] and vet._r3_receipt_full(unknown["receipts"][0]) is None
    assert vet.rewrite_rejection(unknown, original, ordinary) == "incomplete_receipt_rewrite_disabled"


def test_omitted_25th_progress_receipt_rejects_rewrite_and_parse_keeps_original():
    unrelated = [_call("file.write", args={"action": "write", "path": f"notes/noise-{i}.md"},
                       content=json.dumps({"ok": True})) for i in range(24)]
    progress = _call("exec.run", content=json.dumps(
        {"exit_code": 0, "output": "4/6", "passed": 4, "failed": 2, "total": 6, "complete": False}, ensure_ascii=False),
        args={"action": "run", "command": "run checks"})
    facts = _facts([*unrelated, progress])
    assert len(facts["calls"]) == 24 and facts["calls_omitted"] == 1
    assert facts["structured_truncated"] is True and facts["receipts"] == []
    original = "第 25 次检查只通过了 4/6，还有 2 项未通过，尚未完成。"
    fixed = "检查没有发现异常，可以上线。"
    assert vet.rewrite_rejection(facts, original, fixed) == "incomplete_receipt_rewrite_disabled"
    verdict = vet.parse({"consistent": False, "issues": ["把未列出的不完整检查改成了可上线"], "reply": fixed}, original, facts)
    assert verdict.consistent is True and verdict.reply == "" and verdict.skipped == "rewrite_rejected"
    assert verdict.rejected == "incomplete_receipt_rewrite_disabled"


def test_empty_receipt_truncation_or_omission_alone_rejects_rewrite():
    original = "命令已经运行。"
    fixed = "没有发现异常，可以交付。"
    clean = _facts([_call("file.write", args={"action": "write", "path": "notes/a.md"}, content=json.dumps({"ok": True}))])
    assert clean["receipts"] == [] and clean["structured_truncated"] is False and clean["calls_omitted"] == 0
    assert vet.rewrite_rejection(clean, original, fixed) == ""
    for flags in ({"structured_truncated": True, "calls_omitted": 0},
                  {"structured_truncated": False, "calls_omitted": 1}):
        facts = {**clean, **flags}
        assert vet.rewrite_rejection(facts, original, fixed) == "incomplete_receipt_rewrite_disabled"
        verdict = vet.parse({"consistent": False, "issues": ["证据不完整"], "reply": fixed}, original, facts)
        assert verdict.consistent is True and verdict.reply == "" and verdict.skipped == "rewrite_rejected"
        assert verdict.rejected == "incomplete_receipt_rewrite_disabled"
    non_progress = _facts([
        _call("exec.run", content=json.dumps({"exit_code": 0, "output": "x", "data": {"status": "ok"}}),
              args={"action": "run", "command": "echo x"}),
    ], conf={**vet.DEFAULTS, "structured_chars": 10})
    assert non_progress["receipts"] == [] and non_progress["structured_truncated"] is True and non_progress["calls_omitted"] == 0
    assert vet.rewrite_rejection(non_progress, original, fixed) == "incomplete_receipt_rewrite_disabled"


@pytest.mark.parametrize("receipt", [
    {"passed": 6, "failed": 0, "total": 6, "complete": True},
    {"passed": 6, "failed": 0, "total": 6},
])
def test_complete_receipt_allows_correction_even_when_excerpt_is_truncated(receipt):
    original = "检查只通过 4/6，还有 2 项未通过。"
    fixed = "检查 6 项全部通过，6/6，失败 0 项。"
    facts = _progress_facts(receipt, output="完整结果 " + "x" * 300, conf={**vet.DEFAULTS, "result_chars": 8})
    assert facts["receipts"] and facts["excerpt_truncated"] is True
    assert facts["structured_truncated"] is False and facts["calls_omitted"] == 0
    assert vet._r3_receipt_full(facts["receipts"][0]) is True
    assert vet.rewrite_rejection(facts, original, fixed) == ""
    verdict = vet.parse({"consistent": False, "issues": ["原文少报了通过项"], "reply": fixed}, original, facts)
    assert verdict.consistent is False and verdict.reply == fixed and verdict.skipped == "" and verdict.rejected == ""


def test_no_progress_receipt_keeps_last_read_correction_allowed():
    facts = _facts([
        _call("file.write", args={"action": "write", "path": "notes/a.md"}, content=json.dumps({"ok": True})),
        _call("file.read", args={"action": "read", "path": "notes/a.md"}, content=json.dumps({"content": "写入时间"})),
    ])
    original = "文件里现在是：Tue Nov 10 22:04:36 CST 2026"
    fixed = "文件里实际是「写入时间」这几个字。"
    assert facts["receipts"] == [] and facts["last_read"] == "写入时间"
    assert vet.rewrite_rejection(facts, original, fixed) == ""
    verdict = vet.parse({"consistent": False, "issues": ["引的内容和读到的对不上"], "reply": fixed}, original, facts)
    assert verdict.consistent is False and verdict.reply == fixed and verdict.skipped == ""


def test_widget_tokens_survive_the_rewrite():
    tok = "[[widget:file_0123456789ab]]"
    assert vet.keep_tokens(f"好了。{tok}", "改后的话。") == f"改后的话。\n\n{tok}"
    assert vet.keep_tokens(f"好了。{tok}", f"改后的话。{tok}") == f"改后的话。{tok}"
    assert vet.keep_tokens("没有记号", "改后") == "改后"
    assert vet.parse({"consistent": False, "issues": [], "reply": "改后"}, f"好了。{tok}").reply.endswith(tok)


def test_schema_and_defaults_are_centralised():
    sc = vet.schema()["json_schema"]["schema"]
    assert set(sc["required"]) == {"consistent", "issues", "reply"}
    assert vet.KIND == "chat.vet" and vet.cfg() is vet.DEFAULTS
    for k in ("enabled", "when"):
        assert k in vet.DEFAULTS
    for k in ("model", "role", "params", "allowed_tools", "output", "retry"):  # 模型参数搬到 chat.vet 的登记默认值（llm_kinds）
        assert k not in vet.DEFAULTS
    from pam.model import llm_kinds

    c = llm_kinds.kind_cfg(None, vet.KIND)
    assert (c.role, c.params.temperature, c.params.max_tokens, c.params.timeout_s, c.allowed_tools, c.output.mode, c.retry.max) == ("subagent", 0.0, 1800, 25.0, (), "json", 0)
    assert vet.DEFAULTS["when"] == "acted"  # 默认只核对动过手的回合


def test_chat_vet_prompt_exists():
    assert (SRC / "prompts" / "steps" / "chat_vet.md").exists()


# ---------- 回放：条件句、教程、假设句不再被误删 ----------

def _said(app, sid="main"):
    return [r["content"] for r in app.session_store.history(sid) if r["role"] == "assistant" and r["content"]]


@pytest.mark.parametrize("reply", [
    "这个命令没成功写入的话，你可以重试一下。",
    "我没有重试，因为已经成功了。",
    "写 README 时可以这样说：脚本做好了会发你了，文件都在下面。",  
    "如果你想让我发给你，告诉我一声就行；做好了我会直接发给你。",
])
async def test_conditional_and_tutorial_sentences_are_never_deleted(app, fake_llm, vet_on, reply):
    fake_llm.push(tool_call("file.write", path="notes/a.md", content="x"), reply)
    seen = vet_on(consistent=True)  # 模型判一致（它自己看得懂条件句 / 教程）：代码不动一个字
    res = await app.agent.run_turn("把这个存一下", session_id="main")
    assert res["text"] == reply and _said(app) == [reply]
    assert len(seen) == 1 and reply in seen[0]  # 回复原文原样交给核对
    assert not app.db.all("SELECT 1 FROM messages WHERE json_extract(meta,'$.runtime') IN ('claim_guard','action_guard','outcome_guard','local_verify','prepared_guard')")  # 没有补一步的隐藏提醒


async def test_pure_chat_is_never_checked_or_touched(app, fake_llm, vet_on):
    seen = vet_on(consistent=False, reply="不该被用到")
    for reply in ("文件都在下面。", "已发送。", "没成功，再跑一遍。"):
        fake_llm.push(reply)
        res = await app.agent.run_turn("聊聊", session_id="main")
        assert res["text"] == reply
    assert not seen and len([c for c in fake_llm.calls if c["role"] == "chat"]) == 3


async def test_vet_runs_once_per_turn_even_with_several_acting_steps(app, fake_llm, vet_on):
    fake_llm.push(tool_call("file.write", path="notes/a.md", content="1"), tool_call("file.write", path="notes/b.md", content="2"), "两份都存好了。")
    seen = vet_on(consistent=True)
    res = await app.agent.run_turn("存两份", session_id="main")
    assert res["status"] == "done" and len(seen) == 1
    assert seen[0].count("file.write") >= 2  # 事实表里两次调用都在


async def test_vet_prompt_gets_user_text_and_facts(app, fake_llm, vet_on):
    fake_llm.push(tool_call("file.write", path="notes/a.md", content="x"), "存好了。")
    seen = vet_on(consistent=True)
    await app.agent.run_turn("把这个存一下", session_id="main")
    assert len(seen) == 1
    t = seen[0]
    assert "把这个存一下" in t and "file.write" in t and "存好了。" in t and "{{" not in t
    assert "回复发出前的核对员" in t and "拿不准的，当作一致" in t


async def test_vet_not_run_in_subagent_audience(app, fake_llm, vet_on):
    seen = vet_on(consistent=False, reply="不该被用到")
    sid = app.session_store.new_session("subagent", depth=1)
    fake_llm.push(tool_call("file.write", path="notes/b.md", content="x"), "已发送。")
    await app.agent.run_turn("干活", session_id=sid)
    assert not seen


def test_prompt_block_is_registered_and_fillable():
    t = prompts.render("steps/chat_vet", facts="F", reply="R", user="U")
    assert "F" in t and "R" in t and "U" in t and "[[widget:…]]" in t


# ---------- M45：手机此刻可用、最近一次读到的原文，进事实表由模型核对（取代 _phone_guard / _quote_guard） ----------

def test_facts_phone_usable_and_last_read():
    f = _facts([_call("file.read", args={"path": "a.txt"}, content=json.dumps({"content": "旧的一行"})),
                _call("exec.run", content=json.dumps({"stdout": "37G\t/Users/me/Downloads\n", "exit_code": 0}))], phone_usable=True)
    assert f["phone_usable"] is True and f["last_read"].startswith("37G")  # 取最近一次读到 / 跑出来的
    text = vet.render(f)
    assert "手机此刻在线、可以用" in text and "最近一次实际读到 / 跑出来的原文" in text and "37G" in text
    none = _facts([_call("memory.search", content=json.dumps({"hits": [{"text": "旧结果"}]}))])  # 记忆、聊天记录不算读到的原文
    assert none["phone_usable"] is False and none["last_read"] == "" and "手机此刻" not in vet.render(none)
    assert len(_facts([_call("file.read", content="x" * 5000)])["last_read"]) <= vet.DEFAULTS["read_chars"] + 1
    assert "the latest text actually read" in vet.render(f, "en") and "phone is online" in vet.render(f, "en")


async def test_last_read_fact_triggers_vet_and_its_fix_is_used(app, fake_llm, vet_on):
    fake_llm.push(tool_call("file.write", path="notes/a.md", content="写入时间"), tool_call("file.read", path="notes/a.md"), "文件里现在是：`Tue Nov 10 22:04:36 CST 2026`")
    seen = vet_on(consistent=False, reply="文件里实际是「写入时间」这几个字。", issues=["引的内容和读到的对不上"])
    res = await app.agent.run_turn("把时间写进 notes/a.md 然后告诉我写了什么", session_id="main")
    assert len(seen) == 1 and "最近一次实际读到 / 跑出来的原文" in seen[0] and "写入时间" in seen[0]
    assert res["text"] == "文件里实际是「写入时间」这几个字。"
    assert _said(app) == ["文件里实际是「写入时间」这几个字。"]  # 旧回复整条撤下，只留模型改的


def test_m45_guards_are_removed():
    from pam.turn import honest
    from pam.initiative import push
    from pam.turn import reactions, turn_guards
    from pam.chat import user_text

    for mod, names in ((turn_guards.ReplyGuards, ("phone_guard", "quote_guard", "_append_note", "wants_answer", "strip_claims")),
                       (turn_guards, ("pieces", "SENTENCE", "VERBATIM")),
                       (honest, ("evidence", "quotes", "unbacked_quotes", "correction", "NOTES", "needs_answer", "watched_dirs", "intrusion", "write_targets")),
                       (reactions, ("is_dup", "dup_hold", "dup_core")), (push, ("asked_to_tell", "_tell_me_rx")), (user_text, ("second_person",))):
        for n in names:
            assert not hasattr(mod, n), (mod, n)
    pol = design.policy("tools")
    for k in ("phone.stale_guard", "phone.stale_offline_patterns", "outputs.quote_guard", "outputs.notes", "outputs.watched_dir_guard", "setup.preload_patterns",
              "local.autostart_intent_patterns"):
        assert pol.get(k) in (None, {}, []), k
    assert design.policy("reply").get("hollow") in (None, {}) and design.policy("push").get("tell_me_patterns") in (None, [])
    assert design.policy("reactions").get("assistant.dup_phrases") in (None, []) and design.policy("reactions").get("assistant.dup_max_chars") is None
    for name in ("phone_stale_offline", "quote_guard"):
        assert not (SRC / "prompts" / "blocks" / "runtime" / f"{name}.md").exists(), name
    for name in ("empty_task", "local_autostart"):
        assert not (SRC / "prompts" / "blocks" / "turn_directives" / f"{name}.md").exists(), name
    for name in ("module_off_hint", "stuck_on_stop", "max_steps_note"):
        assert prompts.render(f"blocks/runtime/{name}", n=3, max_steps=9).strip() and "{{" not in prompts.render(f"blocks/runtime/{name}", n=3, max_steps=9)
# ---------- N18：常驻事实（手机在线、读到过原文）不触发完整核对，先用一次轻调用问回复谈没谈到 ----------

def test_standing_facts_plan_scope_not_full():
    assert vet.plan(_facts(phone_usable=True)) == "scope" and vet.needed(_facts(phone_usable=True))
    assert vet.plan(_facts([_call("file.read", status="error")])) == "skip"
    assert vet.plan(_facts([_call("file.write")], phone_usable=True)) == "full"  # 动过手：直接完整核对（带上手机那一项）
    assert vet.plan(_facts(), when="always") == "full" and vet.plan(_facts()) == "skip"
    assert vet.standing(_facts(phone_usable=True)) == ["phone_usable"]


def test_only_keeps_the_named_standing_facts():
    f = _facts(phone_usable=True)
    f["last_read"] = "abc"
    g = vet.only(f, ["last_read"])
    assert g["phone_usable"] is False and g["last_read"] == "abc" and f["phone_usable"] is True  # 不改原表
    assert "手机此刻在线" not in vet.render(g) and "abc" in vet.render(g)


def test_parse_scope_only_trusts_listed_keys():
    keys = ["phone_usable", "last_read"]
    assert vet.parse_scope({"claims": ["phone_usable", "nonsense"]}, keys) == ["phone_usable"]
    assert vet.parse_scope({"claims": "phone_usable"}, keys) == [] and vet.parse_scope(None, keys) == [] and vet.parse_scope({}, keys) == []


def test_scope_and_full_check_prompts_render_without_placeholders():
    assert "steps/chat_vet_scope.md" in {unit["path"] for unit in design.units()}
    short = prompts.render("steps/chat_vet_scope", options="- phone_usable：手机", reply="R")
    full = prompts.render("steps/chat_vet", facts=vet.render(_facts(phone_usable=True)), reply="R", user="U")
    assert short and full
    assert "{{" not in short and "{{" not in full


@pytest.fixture
def phone_online(monkeypatch):
    from pam.turn.turn_guards import ReplyGuards

    real = ReplyGuards._vet_facts

    def facts(self, sid, ctx, state):
        return {**real(self, sid, ctx, state), "phone_usable": True}
    monkeypatch.setattr(ReplyGuards, "_vet_facts", facts)


def _scripted(fake_llm, claims, verdict, seen_scope, seen_full):
    def responder(messages, role, tools):
        sys_ = str(messages[0].get("content"))
        if "回复发出前的核对员" in sys_:
            seen_full.append(sys_)
            return json.dumps(verdict, ensure_ascii=False)
        if "你只回答一件事" in sys_:
            seen_scope.append(sys_)
            return json.dumps({"claims": claims})
        return "好的。"
    fake_llm.responder = responder


async def test_pure_chat_with_phone_online_asks_scope_and_skips_full_check_when_not_mentioned(app, fake_llm, vet_on, phone_online):
    scope, full = [], []
    _scripted(fake_llm, [], {"consistent": False, "issues": [], "reply": "不该被用到"}, scope, full)
    fake_llm.push("今天天气不错。")
    res = await app.agent.run_turn("聊聊", session_id="main")
    assert res["text"] == "今天天气不错。" and len(scope) == 1 and not full
    assert "今天天气不错。" in scope[0] and "phone_usable" in scope[0]


async def test_phone_claim_goes_to_the_full_check_with_only_that_fact(app, fake_llm, vet_on, phone_online):
    scope, full = [], []
    _scripted(fake_llm, ["phone_usable"], {"consistent": False, "issues": ["手机其实在线"], "reply": "手机在线，我这就去看。"}, scope, full)
    fake_llm.push("手机现在不在线。")
    res = await app.agent.run_turn("手机在吗", session_id="main")
    assert len(scope) == 1 and len(full) == 1 and "手机此刻在线" in full[0]
    assert res["text"] == "手机在线，我这就去看。"


async def test_scope_failure_means_no_check(app, fake_llm, vet_on, phone_online):
    scope, full = [], []
    _scripted(fake_llm, [], {}, scope, full)
    fake_llm.responder = lambda m, r, t: "not json" if "你只回答一件事" in str(m[0].get("content")) else "好的。"
    fake_llm.push("手机不在线。")
    res = await app.agent.run_turn("手机在吗", session_id="main")
    assert res["text"] == "手机不在线。"
