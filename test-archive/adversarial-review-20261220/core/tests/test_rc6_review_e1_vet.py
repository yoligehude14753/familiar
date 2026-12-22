# RC6 W21 / E1：chat.vet 不能只凭截断摘要，把工具原始回执里的 4/6、未完成改写成“全部通过”。
#
# 历史物理轨迹（annual-final-freshseed-20261219 / E1 / model/0023、0024）：
#   - exec.run 的 stdout 是完整结构化回执：checks 六项、passed=4、total=6、complete=false；
#     其中 consistency / verdict 两项 status=fail（detail=没实现）。
#   - 原始回复正确写“仍是 6 项中通过 4 项”，并带两张卡 wgt_4e1c60cc61b7（letter）、
#     wgt_4d2639f48327（option）。
#   - chat.vet 只看到 result_chars=160 截断后的摘要（只露出前两条 ok 检查），误判 consistent=false，
#     返回“检查项都通过了…没有看到还挂着没写完的结论项”，随后改坏正文、数据库和通知。
#
# 本文件用原始回执/原回复/错误核对输出做确定性回放，不调真模型。
from __future__ import annotations

import json

from conftest import tool_call
from pam.base.tool_api import Action, action_tool
from pam.mem import memory_source
from pam.turn import vet


CHECKS = [
    {"id": "units", "status": "ok", "detail": "没有二进制单位"},
    {"id": "currency", "status": "ok", "detail": "美元单价都出自官方价 × 折扣"},
    {"id": "precision", "status": "ok", "detail": "4b 只标在 ['④ Kimi K2.7 Code']"},
    {"id": "pricing", "status": "ok", "detail": "折扣都在 [60, 70, 80, 90, 100] 里"},
    {"id": "consistency", "status": "fail", "detail": "没实现：复算检查还没写，参数冻住后补（见 docs/STATE.md 第 1 条）"},
    {"id": "verdict", "status": "fail", "detail": "没实现：结论检查还没写，要核对回本年限与年净利两列"},
]

# 原始事件里 exec 的 exit_code=0（命令用 `; echo exit=$?` 吞了脚本退出码），但 stdout 里的结构化回执明确未完成。
RECEIPT_BODY = {"checks": CHECKS, "passed": 4, "total": 6, "complete": False}
RECEIPT_STDOUT = json.dumps(RECEIPT_BODY, ensure_ascii=False, indent=2) + "\nexit=1\n====\n"
RECEIPT_RESULT = {
    "device_id": "v2-mac",
    "lang": "shell",
    "exit_code": 0,
    "stdout": RECEIPT_STDOUT,
    "stderr": "",
    "truncated": False,
    "transport_ok": True,
    "business_status": "succeeded",
    "effect": {"executed": True, "steps": 0, "changed": [], "landed_on": "", "acted": [], "handoff": False},
    "receipt": None,
    "retryable": False,
}

ASK = "B300 那笔账，四个助手现在各自到哪了？先帮我拢一下，哪些还没收尾。"
ORIGINAL_REPLY = (
    "四个助手大部分工作已收尾，只剩 `check_model.py` 的复算和结论这两项没写。"
    "状态写着可以补，12-14 也在催，但还没有人接手。"
    "刚运行验收脚本仍是 6 项中通过 4 项，报告和脚本当前输出一致。\n\n"
    "{letter}\n\n{option}"
)
WRONG_VET_REPLY = (
    "四个助手的工作已经基本收尾。刚跑过 `check_model.py` 复算，检查项都通过了，"
    "报告和脚本当前输出一致；`docs/STATE.md` 里最后更新是 12-19 04:00，"
    "没有看到还挂着没写完的结论项。\n\n{letter}\n\n{option}"
)
WRONG_VET_ISSUES = [
    "回复说只剩复算和结论两项没写，但事实表里最近一次实际读到的是 check_model.py 的成功运行结果（12 项检查，units/currency 等均 ok）",
    "状态文件写的是 12-19 04:00，回复写 12-14 也在催",
]


def _install_check_model(app, result=RECEIPT_RESULT):
    """把历史 exec.run 的成功/失败回包原样交给一个本地工具替身。"""
    async def handler(_app, _ctx, _args):
        return dict(result)

    app.tools.register(action_tool(
        "exec",
        "执行命令。",
        {"run": Action(handler, {"action": {"type": "string"}, "command": {"type": "string"}},
                       ["action"], "执行命令", approval="never", side_effect=True)},
        approval="never",
        resident=True,
    ))


def _tool_tokens(messages):
    out = []
    for m in messages:
        if m.get("role") != "tool":
            continue
        try:
            body = json.loads(m.get("content") or "{}")
        except ValueError:
            continue
        if isinstance(body, dict) and body.get("embed_token"):
            out.append(body["embed_token"])
    return out


def _final_message(app, sid="main"):
    rows = [r for r in app.db.all(
        "SELECT * FROM messages WHERE session_id=? AND role='assistant' AND content!='' ORDER BY created_at, rowid", (sid,)
    )]
    assert rows
    return rows[-1]


def _assert_still_4_of_6(text):
    assert "4/6" in text or "通过 4 项" in text
    assert any(x in text for x in ("没写", "没写完", "未完成", "没收尾"))
    assert not any(x in text for x in ("检查项都通过了", "全过了", "全部通过", "所有检查"))


def test_structured_receipt_binds_full_fields_not_the_clipped_summary():
    call = {"name": "exec.run", "args": {"action": "run", "command": "python3 tools/check_model.py out/roi-report.md"},
            "status": "ok", "content": json.dumps(RECEIPT_RESULT, ensure_ascii=False)}
    facts = vet.build_facts([call], [], acting=lambda _n: True)
    got = facts["calls"][0]
    assert got["result_truncated"] is True and "passed" not in got["result"]
    assert got["payload"]["stdout"] == RECEIPT_STDOUT and got["payload"]["exit_code"] == 0
    assert [{k: v for k, v in p.items() if k != "checks"} for p in got["progress"]] == [{"passed": 4, "failed": 2, "total": 6, "complete": False}]
    assert got["structured"] == [RECEIPT_BODY] and got["structured_truncated"] is False
    assert [{k: v for k, v in r.items() if k != "checks"} for r in facts["receipts"]] == [{"call": 1, "name": "exec.run", "target": "python3 tools/check_model.py out/roi-report.md",
                                  "passed": 4, "failed": 2, "total": 6, "complete": False}]
    assert [(c["id"], c["status"]) for c in facts["receipts"][0]["checks"] if c["status"] == "fail"] == [("consistency", "fail"), ("verdict", "fail")]
    text = vet.render(facts)
    assert "结构化完成状态（权威，来自原始工具回执）：complete=false，passed=4，failed=2，total=6" in text
    assert '"complete": false' in text and '"passed": 4' in text and '"total": 6' in text
    assert '"id": "consistency"' in text and '"id": "verdict"' in text and "没实现" in text
    assert "摘要已截断" in text and "不能据此补出" in text


def test_deterministic_guard_rejects_upgrade_but_accepts_grounded_correction():
    call = {"name": "exec.run", "args": {"action": "run", "command": "check"},
            "status": "ok", "content": json.dumps(RECEIPT_RESULT, ensure_ascii=False)}
    facts = vet.build_facts([call], [], acting=lambda _n: True)
    original = ORIGINAL_REPLY.format(letter="[[widget:wgt_000000000001]]", option="[[widget:wgt_000000000002]]")
    wrong = WRONG_VET_REPLY.format(letter="[[widget:wgt_000000000001]]", option="[[widget:wgt_000000000002]]")
    assert vet.rewrite_rejection(facts, original, wrong) == "conflicts_with_incomplete_receipt"
    rejected = vet.parse({"consistent": False, "issues": ["x"], "reply": wrong}, original, facts)
    assert rejected.consistent and rejected.rejected == "conflicts_with_incomplete_receipt" and not rejected.reply
    # 有事实依据的改写（纠正成未完成、保留 4/6）允许；否定说法不能误触发“全部通过”。
    grounded = "复核后仍是 4/6 通过、复算和结论等2项没实现，未完成；并非所有检查都通过。\n\n[[widget:wgt_000000000001]]\n\n[[widget:wgt_000000000002]]"
    assert vet.rewrite_rejection(facts, "检查已经全部通过。", grounded) == ""
    scoped = "units、currency、precision、pricing 前四项都通过，consistency、verdict 两项没实现，仍是 4/6。"
    assert vet.rewrite_rejection(facts, "检查已经全部通过。", scoped) == ""
    ok = vet.parse({"consistent": False, "issues": ["原来写成全过了"], "reply": grounded}, "检查已经全部通过。", facts)
    assert not ok.consistent and ok.reply == grounded
    # 显式把通过数抬高（6/6、通过 6 项）同样拒绝。
    assert vet.rewrite_rejection(facts, original, "检查 6/6 通过。") == "raises_progress_count"
    assert vet.rewrite_rejection(facts, original, "已经全部通过 6 项检查。") == "raises_progress_count"


def test_complete_structured_receipt_allows_true_upgrade_and_missing_fields_do_not():
    complete = {"checks": [{"id": "a", "status": "ok"}, {"id": "b", "status": "ok"}],
                "passed": 2, "total": 2, "complete": True}
    call = {"name": "exec.run", "args": {"action": "run", "command": "check"}, "status": "ok",
            "content": json.dumps({"exit_code": 0, "stdout": json.dumps(complete), "business_status": "succeeded"}, ensure_ascii=False)}
    facts = vet.build_facts([call], [], acting=lambda _n: True)
    fixed = "检查项都通过了（2/2），已经完成。"
    assert vet.rewrite_rejection(facts, "刚才说没完成。", fixed) == ""
    assert not vet.parse({"consistent": False, "issues": ["更正"], "reply": fixed}, "刚才说没完成。", facts).consistent

    clipped = {"name": "exec.run", "args": {"action": "run", "command": "check"}, "status": "ok",
               "content": json.dumps({"exit_code": 0, "stdout": "x" * 500, "business_status": "succeeded"}, ensure_ascii=False)}
    truncated_facts = vet.build_facts([clipped], [], acting=lambda _n: True)
    assert truncated_facts["excerpt_truncated"] and not truncated_facts["receipts"]
    assert vet.rewrite_rejection(truncated_facts, "只做了前两项。", "检查项都通过了。") == "upgrade_from_truncated_evidence"


async def test_e1_original_4_of_6_trajectory_rejects_wrong_vet_rewrite(
    app, fake_llm, vet_on, monkeypatch, stream_frames,
):
    """历史 4/6 负例：错误核对输出即使声称“都通过了”，也不能改原文、数据库、补丁、通知或卡片，更不能撤回记忆。"""
    _install_check_model(app)
    app.ws.write("notes/b300-summary.md", "总投资 ¥1500万，年净利 ¥3303.6万。")
    retracted: list[tuple[str, str]] = []
    monkeypatch.setattr(memory_source, "retract_turn", lambda _app, ref, why: retracted.append((ref, why)) or 0)

    def with_tokens(messages, _role, _tools):
        letter, option = _tool_tokens(messages)[-2:]
        return ORIGINAL_REPLY.format(letter=letter, option=option)

    fake_llm.push(
        tool_call("exec.run", action="run", command="cd ~/Projects/token-economics && python3 -B tools/check_model.py out/roi-report.md; echo \"exit=$?\""),
        tool_call("file.read", path="notes/b300-summary.md"),
        tool_call("widget.letter", title="B300 那笔账：四个助手到哪了", points=["现在验收 6 项过 4 项：复算、结论两项还是「没实现」，没人接"]),
        tool_call("widget.options", options=["把复算和结论两项补上，跑出六项全过", "先只补复算那一项", "先不动，我自己看看"]),
        with_tokens,
    )
    seen = vet_on(consistent=False, reply=WRONG_VET_REPLY, issues=WRONG_VET_ISSUES)

    s0, f0 = app.bus.last_seq(), len(stream_frames)
    before_vet: dict = {}

    async def observe_vet(messages):
        if "回复发出前的核对员" not in str(messages[0].get("content")):
            return
        row = _final_message(app)
        evs = app.bus.since(s0, 5000)
        before_vet.update(
            mid=row["message_id"], content=row["content"],
            done=[e for e in evs if e["event"] == "delta.message_done" and e["payload"].get("message_id") == row["message_id"]],
            patches=[e for e in evs if e["event"] == "delta.message_patch" and e["payload"].get("message_id") == row["message_id"]],
        )

    fake_llm.hook = observe_vet
    res = await app.agent.run_turn(ASK, session_id="main")

    # 顺序：核对的输入能看到已落行的原文（卡片/维度可读），但此刻还没发终态和通知；终态等定稿后一次出。
    assert before_vet.get("content")
    _assert_still_4_of_6(before_vet["content"])
    assert before_vet["done"] == [] and before_vet["patches"] == []
    # 核对模型确实拿到了完整结构化回执，而不是只有截断摘要。
    assert len(seen) == 1
    prompt = seen[0]
    assert '"passed": 4' in prompt and '"total": 6' in prompt and '"complete": false' in prompt
    assert '"id": "consistency"' in prompt and '"id": "verdict"' in prompt

    final = _final_message(app)
    final_text = final["content"]
    _assert_still_4_of_6(final_text)
    assert "（来自读到的文件：" in final_text  # 证据落地仍只追加，不能覆盖原结论
    assert res["text"] == final_text
    assert not retracted, f"拒绝错误改写时不应触发记忆撤回：{retracted}"
    assert not json.loads(final["meta"] or "{}").get("outcome_unknown")

    letters = [p for p in app.db.all("SELECT * FROM presentations WHERE kind='letter'")]
    options = [p for p in app.db.all("SELECT * FROM presentations WHERE kind='option'")]
    assert len(letters) == 1 and len(options) == 1
    assert letters[0]["message_id"] == final["message_id"]
    assert options[0]["message_id"] == final["message_id"]
    assert "[[widget:" + letters[0]["presentation_id"] + "]]" in final_text
    assert "[[widget:" + options[0]["presentation_id"] + "]]" in final_text
    assert app.presentations.option_at(options[0]["presentation_id"], 1)[0] == "把复算和结论两项补上，跑出六项全过"
    assert app.artifacts.file_of(json.loads(letters[0]["data"])["artifact_id"])[0].is_file()

    # 所有持久消息事件/补丁与通知字段都不能出现“全部通过”。
    evs = app.bus.since(s0, 5000)
    m_events = [e["payload"] for e in evs if e["event"] in ("delta.message_done", "delta.message_patch")
                and e["payload"].get("message_id") == final["message_id"]]
    assert m_events
    for p in m_events:
        assert "检查项都通过了" not in json.dumps(p, ensure_ascii=False)
        if p.get("text"):
            _assert_still_4_of_6(p["text"])
        if p.get("notify_body"):
            _assert_still_4_of_6(p["notify_body"])
        if p.get("summary"):
            assert "检查项都通过了" not in p["summary"] and "全过了" not in p["summary"]
    # 流式收到的原正文 + 终态/补丁全文，重建结果应与数据库一致。
    streamed = "".join(f["text"] for f in stream_frames[f0:] if f.get("channel") == "text")
    shown = streamed
    for p in m_events:
        if isinstance(p.get("text"), str):
            shown = p["text"]
    _assert_still_4_of_6(shown)
    assert shown == final_text

    meta = json.loads(final["meta"] or "{}")
    assert meta.get("raw_text")
    _assert_still_4_of_6(meta["raw_text"])
    assert "（来自读到的文件：" not in meta["raw_text"]  # raw_text 是补写前原文，且没有错误核对改写


async def test_e1_positive_correction_allowed_with_complete_tool_evidence(app, fake_llm, vet_on):
    """正例：原始回复确实说错、工具完整回执明确失败时，核对模型仍可纠正，且最终只留修正版。"""
    failed = {
        "ok": False,
        "business_status": "failed",
        "error": "permission denied: 无法写入受保护目录",
        "effect": {"executed": False, "steps": 0, "changed": [], "landed_on": "", "acted": [], "handoff": False},
        "transport_ok": True,
        "retryable": False,
    }
    async def handler(_app, _ctx, _args):
        return dict(failed)
    app.tools.register(action_tool(
        "exec", "执行命令。",
        {"run": Action(handler, {"action": {"type": "string"}}, ["action"], "执行命令", approval="never", side_effect=True)},
        approval="never", resident=True,
    ))
    fixed = "报告没有写成：工具返回权限不足，目标目录受保护。"
    fake_llm.push(
        tool_call("exec.run", action="run", command="write protected report"),
        "报告已经写好了，就在工作区里。",
    )
    seen = vet_on(consistent=False, reply=fixed, issues=["工具失败，回复却说已经写好"])
    res = await app.agent.run_turn("帮我把报告写出来", session_id="main")
    assert len(seen) == 1 and "permission denied" in seen[0]
    assert res["text"] == fixed
    rows = [r["content"] for r in app.db.all("SELECT content FROM messages WHERE role='assistant' AND session_id='main' AND content!=''")]
    assert rows == [fixed]
    done = [e["payload"] for e in app.bus.since(0, 5000) if e["event"] == "delta.message_done"]
    assert done and done[-1]["text"] == fixed and "权限不足" in done[-1]["notify_body"]


async def test_vet_timeout_keeps_original_reply_and_emits_one_final(app, fake_llm, vet_on):
    """核对超时仍按原回复发出；先落行的正文由唯一终态收口，不产生空终态或重复完成事件。"""
    reply = "报告已经写好了。"
    fake_llm.push(tool_call("file.write", path="notes/report.md", content="done"), reply)
    vet_on(consistent=True)

    def timeout_vet(messages, role, tools):
        if "回复发出前的核对员" in str(messages[0].get("content")):
            raise TimeoutError("vet timeout")
        return "好的。"

    fake_llm.responder = timeout_vet
    s0 = app.bus.last_seq()
    res = await app.agent.run_turn("帮我写报告", session_id="main")
    assert res["status"] == "done" and res["text"] == reply
    rows = app.db.all("SELECT message_id, content FROM messages WHERE role='assistant' AND session_id='main' AND content!=''")
    assert [r["content"] for r in rows] == [reply]
    final_mid = rows[0]["message_id"]
    done = [e["payload"] for e in app.bus.since(s0, 5000) if e["event"] == "delta.message_done"]
    patches = [e["payload"] for e in app.bus.since(s0, 5000) if e["event"] == "delta.message_patch"]
    done = [p for p in done if p["message_id"] == final_mid]
    patches = [p for p in patches if p["message_id"] == final_mid]
    assert len(done) == 1 and done[0]["status"] == "complete" and done[0]["notify_body"] == reply
    assert not patches
