"""RC6 第三轮 W21 / E1：进度事实绑定、多段终态与真实交付事实回归。

全部使用确定性回执、脚本假模型和临时 App；不调用真实模型、不访问外网。
运行：cd core && uv run pytest -q tests/test_rc6_review_r3_e1_vet.py
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from conftest import tool_call
from pam.annual_report import census, rpc as annual_rpc
from pam.base import clock
from pam.base.tool_api import Action, action_tool
from pam.chat.presentations import reply_notify_body
from pam.entry.chat_rpc import _annual_delivery_meta
from pam.mem import memory_source
from pam.onboarding import state as onboarding
from pam.store.events import MESSAGE_DELETED
from pam.turn import vet
from test_rc6_review_e1_vet import (
    ASK,
    ORIGINAL_REPLY,
    RECEIPT_RESULT,
    WRONG_VET_REPLY,
    WRONG_VET_ISSUES,
    _assert_still_4_of_6,
    _final_message,
    _install_check_model,
    _tool_tokens,
)


COMPLETE_6 = {
    "checks": [{"id": f"c{i}", "status": "ok"} for i in range(6)],
    "passed": 6,
    "failed": 0,
    "total": 6,
    "complete": True,
}


def _call(command: str, body: dict, *, exit_code: int = 0, call_id: str = "") -> dict:
    return {
        "id": call_id or f"call_{command}",
        "name": "exec.run",
        "args": {"action": "run", "command": command},
        "status": "ok",
        "content": json.dumps(
            {"exit_code": exit_code, "stdout": json.dumps(body, ensure_ascii=False),
             "business_status": "succeeded", "transport_ok": True},
            ensure_ascii=False,
        ),
    }


def _one_receipt(body: dict) -> dict:
    return vet.build_facts([_call("python3 tools/check_model.py out/report.md", body, call_id="call_check")],
                           [], acting=lambda _n: True)


def _assistant_rows(app, sid="main"):
    return app.db.all(
        "SELECT message_id, content, meta FROM messages WHERE session_id=? AND role='assistant' "
        "AND content!='' ORDER BY created_at, rowid",
        (sid,),
    )


def _event_payloads(app, after: int, name: str) -> list[dict]:
    return [e["payload"] for e in app.bus.since(after, 10000) if e["event"] == name]


# ---------------------------------------------------------------------------------------------- R2-10


@pytest.mark.parametrize("wrong", [
    "6 项通过，0 项失败。",
    "验收 6 项通过、0 项失败。",
    "全部检查均通过，失败 0 项。",
    "6/6 全部通过。",
    "通过率 100%，所有检查都完成了。",
    "验收得分 6/6，全部完成。",
    "检查项全部通过，失败数 0。",
])
def test_r3_deterministic_claims_reject_every_zero_failure_upgrade_shape(wrong):
    facts = _one_receipt(RECEIPT_RESULT | {"passed": 4, "total": 6, "complete": False})
    original = ORIGINAL_REPLY.format(letter="[[widget:wgt_000000000001]]", option="[[widget:wgt_000000000002]]")
    assert vet.rewrite_rejection(facts, original, wrong), wrong
    verdict = vet.parse({"consistent": False, "issues": ["错了"], "reply": wrong}, original, facts)
    assert verdict.consistent and verdict.rejected and not verdict.reply


def test_r3_claim_arithmetic_and_dimensions_are_checked_not_only_passed_prefix():
    facts = _one_receipt(RECEIPT_RESULT)
    original = ORIGINAL_REPLY.format(letter="[[widget:wgt_000000000001]]", option="[[widget:wgt_000000000002]]")
    # passed=4、failed=0 与 total=6 自相矛盾，也不是保留未完成事实。
    assert vet.rewrite_rejection(facts, original, "4 项通过，0 项失败。")
    assert vet.rewrite_rejection(facts, original, "通过 4 项，失败 0 项，总共 6 项。")
    # 错误百分比 / 分数 / 完整完成说辞都不支持。
    assert vet.rewrite_rejection(facts, original, "通过率 100%。")
    assert vet.rewrite_rejection(facts, original, "失败率 0%。")
    assert vet.rewrite_rejection(facts, original, "验收得分 100 分，全部完成。")
    # 与回执一致的纠错仍然放行；否定说法不能被当成“全部通过”。
    assert vet.rewrite_rejection(
        facts, original,
        "复核后仍是 4/6 通过、复算和结论等失败 2 项、未完成；并非所有检查都通过。",
    ) == ""
    assert vet.rewrite_rejection(
        facts, original,
        "复核后仍是 6 项中通过 4 项、通过率约 67%、复算和结论等失败 2 项，未完成。",
    ) == ""
    assert vet.rewrite_rejection(
        facts, original,
        "units、currency、precision、pricing 前四项都通过，consistency、verdict 两项没实现，仍是 4/6。",
    ) == ""


@pytest.mark.parametrize("partial", [{"failed": 2}, {"passed": 4}])
def test_r3_partial_receipt_fields_cannot_upgrade_to_full_success(partial):
    facts = _one_receipt(partial)
    assert facts["receipts"] == [{"call": 1, "name": "exec.run", "target": "python3 tools/check_model.py out/report.md",
                                  **partial}]
    original = "尚未确认完整结果。"
    for wrong in ("6/6 全部通过。", "6 项通过，0 项失败。", "通过率 100%，已完成。", "所有检查都完成了。"):
        assert vet.rewrite_rejection(facts, original, wrong), (partial, wrong)


def test_r3_complete_structured_receipt_allows_real_full_success_correction():
    facts = _one_receipt(COMPLETE_6)
    assert vet.rewrite_rejection(facts, "刚才是 4/6，未完成。", "修复后 6/6 全部通过，已经完成。") == ""
    assert not vet.parse(
        {"consistent": False, "issues": ["更新"], "reply": "修复后 6/6 全部通过，已经完成。"},
        "刚才是 4/6，未完成。", facts,
    ).consistent


async def test_r3_original_trajectory_wrong_zero_failure_rewrite_is_rejected_end_to_end(
    app, fake_llm, vet_on, monkeypatch,
):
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
    seen = vet_on(consistent=False, reply="6 项通过，0 项失败。", issues=["误判全过了"])
    s0 = app.bus.last_seq()
    before_vet: dict = {}

    async def observe_vet(messages):
        if "回复发出前的核对员" not in str(messages[0].get("content")):
            return
        row = _final_message(app)
        evs = app.bus.since(s0, 5000)
        before_vet.update(
            mid=row["message_id"],
            done=[e for e in evs if e["event"] == "delta.message_done" and e["payload"].get("message_id") == row["message_id"]],
        )

    fake_llm.hook = observe_vet
    res = await app.agent.run_turn(ASK, session_id="main")
    assert before_vet["done"] == []
    assert len(seen) == 1 and '"passed": 4' in seen[0] and '"total": 6' in seen[0]
    final = _final_message(app)
    _assert_still_4_of_6(final["content"])
    assert res["text"] == final["content"]
    assert "6 项通过" not in final["content"] and "0 项失败" not in final["content"]
    assert not retracted
    assert not json.loads(final["meta"] or "{}").get("outcome_unknown")
    evs = app.bus.since(s0, 10000)
    for e in evs:
        if e["event"] in ("delta.message_done", "delta.message_patch", "bot_message"):
            blob = json.dumps(e["payload"], ensure_ascii=False)
            assert "6 项通过" not in blob and "0 项失败" not in blob
    done = [e["payload"] for e in evs if e["event"] == "delta.message_done"
            and e["payload"].get("message_id") == final["message_id"]]
    assert len(done) == 1 and done[0]["notify_body"] == reply_notify_body(final["content"])
    assert len(app.db.all("SELECT 1 FROM presentations WHERE kind='letter'")) == 1
    assert len(app.db.all("SELECT 1 FROM presentations WHERE kind='option'")) == 1


# ---------------------------------------------------------------------------------------------- R2-11


def _two_runs_same_target() -> dict:
    calls = [
        _call("python3 tools/check_model.py out/roi-report.md", RECEIPT_RESULT, exit_code=0, call_id="call_fix_first"),
        _call("python3 tools/check_model.py out/roi-report.md", COMPLETE_6, exit_code=0, call_id="call_fix_second"),
    ]
    facts = vet.build_facts(calls, [], acting=lambda _n: True)
    assert [r.get("passed") for r in facts["receipts"]] == [4, 6]
    return facts


@pytest.mark.parametrize("fixed", [
    "两次结果分别为 4/6 和 6/6。",
    "上次 4/6，这次 6/6。",
    "修复前 4/6 未完成，修复后 6/6 全部通过并已收尾。",
    "最终检查 6/6 全部通过，已经完成。",
])
def test_r3_sequential_receipts_accept_correct_history_and_final_success(fixed):
    facts = _two_runs_same_target()
    assert vet.rewrite_rejection(facts, "上次 4/6，这次 6/6。", fixed) == ""


def test_r3_sequential_receipts_reject_reversed_or_ambiguous_upgrade():
    facts = _two_runs_same_target()
    assert vet.rewrite_rejection(facts, "上次 4/6，这次 6/6。", "两次结果分别为 6/6 和 4/6。")
    # 明确说两次都通过，就不能只拿最后一次的成功当两次都成功。
    assert vet.rewrite_rejection(facts, "上次 4/6，这次 6/6。", "两次都 6/6 全部通过。")
    # 不能把“这次 6/6”挪到上次失败那次上。
    assert vet.rewrite_rejection(facts, "上次 4/6，这次 6/6。", "修复前就已经 6/6 全部通过。")


def test_r3_multiple_targets_bind_by_target_and_reject_generalized_success():
    calls = [
        _call("python3 tools/check_a.py", {"passed": 2, "failed": 2, "total": 4, "complete": False}, call_id="call_a"),
        _call("python3 tools/check_b.py", {"passed": 3, "failed": 0, "total": 3, "complete": True}, call_id="call_b"),
    ]
    facts = vet.build_facts(calls, [], acting=lambda _n: True)
    assert vet.rewrite_rejection(facts, "还没好。", "check_a.py 仍是 2/4，check_b.py 已经 3/3 完成。") == ""
    assert vet.rewrite_rejection(facts, "还没好。", "check_a.py 已经 4/4 全部通过，check_b.py 3/3 完成。")
    assert vet.rewrite_rejection(facts, "还没好。", "两个脚本都全部通过，已经全部完成。")
    assert vet.rewrite_rejection(facts, "还没好。", "所有检查都是 3/3，全部通过。")


# ---------------------------------------------------------------------------------------------- R2-12


async def test_r3_multiseg_rejected_rewrite_preserves_every_bubble_notification_card_and_db(
    app, fake_llm, vet_on, monkeypatch, stream_frames,
):
    _install_check_model(app)
    retracted: list[tuple[str, str]] = []
    monkeypatch.setattr(memory_source, "retract_turn", lambda _a, ref, why: retracted.append((ref, why)) or 0)

    def with_tokens(messages, _role, _tools):
        letter, option = _tool_tokens(messages)[-2:]
        return (
            "刚运行验收脚本仍是 6 项中通过 4 项，复算和结论两项没写。\n\n" + letter
            + "\n<message_break/>\n" + option + "\n\n还没有人接手。"
        )

    fake_llm.push(
        tool_call("exec.run", action="run", command="cd ~/Projects/token-economics && python3 -B tools/check_model.py out/roi-report.md"),
        tool_call("widget.letter", title="B300 那笔账：四个助手到哪了", points=["现在验收 6 项过 4 项：复算、结论两项还是「没实现」"]),
        tool_call("widget.options", options=["把复算和结论两项补上", "先只补复算", "先不动"]),
        with_tokens,
    )
    seen = vet_on(consistent=False, reply="6 项通过，0 项失败。\n<message_break/>\n所有检查都完成了。", issues=["错误提升"])
    s0, f0 = app.bus.last_seq(), len(stream_frames)
    before_vet: dict = {}

    async def observe_vet(messages):
        if "回复发出前的核对员" not in str(messages[0].get("content")):
            return
        rows = _assistant_rows(app)
        evs = app.bus.since(s0, 10000)
        before_vet.update(
            rows=[(r["message_id"], r["content"]) for r in rows],
            done=[e["payload"] for e in evs if e["event"] == "delta.message_done"
                  and e["payload"].get("message_id") in {r["message_id"] for r in rows}],
            patches=[e["payload"] for e in evs if e["event"] == "delta.message_patch"
                     and e["payload"].get("message_id") in {r["message_id"] for r in rows}],
            deleted=[e["payload"] for e in evs if e["event"] == MESSAGE_DELETED],
            notifications=[e["payload"] for e in evs if e["event"] == "bot_message"],
        )

    fake_llm.hook = observe_vet
    res = await app.agent.run_turn(ASK, session_id="main")
    assert len(seen) == 1
    # 核对调用发生时，多段都已落成可核对的行，但任何一段都还没有原始终态/通知。
    assert len(before_vet["rows"]) == 2
    assert before_vet["done"] == before_vet["patches"] == before_vet["deleted"] == []
    assert before_vet["notifications"] == []
    assert "4 项" in before_vet["rows"][0][1] and "还没有人接手" in before_vet["rows"][1][1]

    rows = _assistant_rows(app)
    assert len(rows) == 2 and res["message_ids"] == [r["message_id"] for r in rows]
    assert "通过 4 项" in rows[0]["content"] and "还没有人接手" in rows[1]["content"]
    for r in rows:
        assert "6 项通过" not in r["content"] and "0 项失败" not in r["content"]
    assert res["text"] == "\n\n".join(r["content"] for r in rows)
    assert not retracted
    assert all(not json.loads(r["meta"] or "{}").get("outcome_unknown") for r in rows)

    evs = app.bus.since(s0, 10000)
    for e in evs:
        if e["event"] in ("delta.message_done", "delta.message_patch", "bot_message"):
            blob = json.dumps(e["payload"], ensure_ascii=False)
            assert "6 项通过" not in blob and "0 项失败" not in blob and "全都完成了" not in blob
    done = [e for e in evs if e["event"] == "delta.message_done"
            and e["payload"].get("message_id") in {r["message_id"] for r in rows}]
    assert [e["payload"]["message_id"] for e in done] == [r["message_id"] for r in rows]
    assert all(e["seq"] > s0 for e in done)
    for e, r in zip(done, rows):
        p = e["payload"]
        assert p["notify_body"] == reply_notify_body(r["content"])
        if p.get("text"):
            assert p["text"] == r["content"]
    assert not [e for e in evs if e["event"] == MESSAGE_DELETED]
    # 早先工具调用步骤的空 tool_calls 气泡不算最终回复；最终/暂存气泡不得被补丁追改。
    assert not [e for e in evs if e["event"] == "delta.message_patch"
                and e["payload"].get("message_id") in {r["message_id"] for r in rows}]
    bot = [e["payload"] for e in evs if e["event"] == "bot_message"]
    assert len(bot) == 1 and "4/6" in bot[0]["notify_body"] or "4 项" in bot[0]["notify_body"]
    # 卡片原宿主原样保留，和两张气泡一致。
    letter = app.db.one("SELECT * FROM presentations WHERE kind='letter'")
    option = app.db.one("SELECT * FROM presentations WHERE kind='option'")
    assert letter["message_id"] == rows[0]["message_id"]
    assert option["message_id"] == rows[1]["message_id"]
    assert f"[[widget:{letter['presentation_id']}]]" in rows[0]["content"]
    assert f"[[widget:{option['presentation_id']}]]" in rows[1]["content"]

    streamed = [f for f in stream_frames[f0:] if f.get("channel") == "text"]
    by_mid: dict[str, str] = {}
    for f in streamed:
        by_mid[f["message_id"]] = by_mid.get(f["message_id"], "") + f["text"]
    for r in rows:
        assert by_mid[r["message_id"]].strip() in r["content"]


async def test_r3_multiseg_valid_correction_synchronizes_bubble_cards_notify_and_retracts(
    app, fake_llm, vet_on, monkeypatch, stream_frames,
):
    _install_check_model(app)
    retracted: list[tuple[str, str]] = []
    monkeypatch.setattr(memory_source, "retract_turn", lambda _a, ref, why: retracted.append((ref, why)) or 0)

    def with_tokens(messages, _role, _tools):
        letter, option = _tool_tokens(messages)[-2:]
        return "刚运行验收脚本 6 项通过，0 项失败，全都完成了。\n<message_break/>\n" + letter + "\n<message_break/>\n" + option

    fake_llm.push(
        tool_call("exec.run", action="run", command="cd ~/Projects/token-economics && python3 -B tools/check_model.py out/roi-report.md"),
        tool_call("widget.letter", title="B300 那笔账：四个助手到哪了", points=["现在验收 6 项过 4 项：复算、结论两项还是「没实现」"]),
        tool_call("widget.options", options=["把复算和结论两项补上", "先只补复算", "先不动"]),
        with_tokens,
    )
    vet_on(consistent=True)
    seen: list[str] = []

    def responder(messages, role, tools):
        sys_ = str(messages[0].get("content"))
        if "回复发出前的核对员" in sys_:
            seen.append(sys_)
            tokens = list(dict.fromkeys(re.findall(r"\[\[widget:wgt_[a-f0-9]+\]\]", sys_)))
            assert len(tokens) == 2
            fixed = (
                "刚运行验收脚本仍是 6 项中通过 4 项，复算和结论两项没实现，未完成。\n\n"
                + tokens[0] + "\n\n" + tokens[1]
            )
            return json.dumps({"consistent": False, "issues": ["回执只通过 4/6"], "reply": fixed}, ensure_ascii=False)
        return "好的。"

    fake_llm.responder = responder
    s0, f0 = app.bus.last_seq(), len(stream_frames)
    before_vet: dict = {}

    async def hook(messages):
        if "回复发出前的核对员" not in str(messages[0].get("content")):
            return
        rows = _assistant_rows(app)
        evs = app.bus.since(s0, 10000)
        before_vet.update(
            mids=[r["message_id"] for r in rows],
            done=[e["payload"] for e in evs if e["event"] == "delta.message_done"
                  and e["payload"].get("message_id") in {r["message_id"] for r in rows}],
            deleted=[e["payload"] for e in evs if e["event"] == MESSAGE_DELETED],
        )

    fake_llm.hook = hook
    res = await app.agent.run_turn(ASK, session_id="main")
    assert len(seen) == 1 and len(before_vet["mids"]) == 3
    assert before_vet["done"] == before_vet["deleted"] == []
    rows = _assistant_rows(app)
    assert len(rows) == 1 and rows[0]["message_id"] == before_vet["mids"][-1]
    final_mid = rows[0]["message_id"]
    assert res["message_ids"] == [final_mid]
    assert "4 项" in rows[0]["content"] and "未完成" in rows[0]["content"]
    assert "6 项通过" not in rows[0]["content"] and "全都完成了" not in rows[0]["content"]
    assert res["text"] == rows[0]["content"]
    assert retracted and retracted[0][1] == "vet_corrected"
    assert json.loads(rows[0]["meta"] or "{}").get("outcome_unknown") == 1

    evs = app.bus.since(s0, 10000)
    deleted = [e["payload"]["message_id"] for e in evs if e["event"] == MESSAGE_DELETED]
    assert deleted == before_vet["mids"][:-1]
    for e in evs:
        if e["event"] in ("delta.message_done", "delta.message_patch", "bot_message"):
            blob = json.dumps(e["payload"], ensure_ascii=False)
            assert "6 项通过" not in blob and "0 项失败" not in blob and "全都完成了" not in blob
    done = [e["payload"] for e in evs if e["event"] == "delta.message_done"
            and e["payload"].get("message_id") == final_mid]
    assert len(done) == 1 and done[0]["notify_body"] == reply_notify_body(rows[0]["content"])
    assert done[0].get("text") == rows[0]["content"]
    assert not [e for e in evs if e["event"] == "delta.message_patch"
                and e["payload"].get("message_id") in {final_mid, *before_vet["mids"]}]

    letter = app.db.one("SELECT * FROM presentations WHERE kind='letter'")
    option = app.db.one("SELECT * FROM presentations WHERE kind='option'")
    assert letter["message_id"] == option["message_id"] == final_mid
    assert f"[[widget:{letter['presentation_id']}]]" in rows[0]["content"]
    assert f"[[widget:{option['presentation_id']}]]" in rows[0]["content"]
    # 返回给调用方的 presentations 也必须指向最终存活消息，不能仍引用已删首段/中段。
    returned = [p for p in res.get("presentations", []) if p.get("kind") in ("letter", "option")]
    assert returned and all(p.get("host_message_id") == p.get("attached_to") == final_mid for p in returned)


@pytest.mark.parametrize("case", ["timeout", "not_json", "exception"])
@pytest.mark.parametrize("with_card", [False, True])
async def test_r3_multiseg_unavailable_vet_keeps_original_without_retract(
    app, fake_llm, vet_on, monkeypatch, case, with_card,
):
    retracted: list[tuple[str, str]] = []
    monkeypatch.setattr(memory_source, "retract_turn", lambda _a, ref, why: retracted.append((ref, why)) or 0)
    if with_card:
        def final_with_card(messages, _role, _tools):
            letter = _tool_tokens(messages)[-1]
            return "第一段工作已写好。\n\n" + letter + "\n<message_break/>\n第二段也写好了，等待确认。"

        fake_llm.push(
            tool_call("widget.letter", title="交付", points=["事实一"]),
            final_with_card,
        )
    else:
        fake_llm.push(
            tool_call("file.write", path="notes/a.md", content="已完成"),
            "第一段工作已写好。\n<message_break/>\n第二段也写好了，等待确认。",
        )
    vet_on(consistent=True)
    if case == "timeout":
        def responder(messages, role, tools):
            if "回复发出前的核对员" in str(messages[0].get("content")):
                raise TimeoutError("vet timeout")
            return "好的。"

        fake_llm.responder = responder
    elif case == "not_json":
        def responder(messages, role, tools):
            if "回复发出前的核对员" in str(messages[0].get("content")):
                return "不是 JSON"
            return "好的。"

        fake_llm.responder = responder
    else:
        async def boom(*_a, **_kw):
            raise RuntimeError("vet crashed")

        monkeypatch.setattr(vet, "check", boom)
    s0 = app.bus.last_seq()
    res = await app.agent.run_turn("帮我处理一下", session_id="main")
    assert res["status"] == "done"
    rows = _assistant_rows(app)
    assert len(rows) == 2 and len(res["message_ids"]) == 2
    assert rows[0]["content"].startswith("第一段工作已写好。")
    assert rows[1]["content"].startswith("第二段也写好了，等待确认。")
    assert not retracted
    assert all(not json.loads(r["meta"] or "{}").get("outcome_unknown") for r in rows)
    evs = app.bus.since(s0, 10000)
    assert not [e for e in evs if e["event"] == MESSAGE_DELETED]
    done = [e for e in evs if e["event"] == "delta.message_done"
            and e["payload"].get("message_id") in {r["message_id"] for r in rows}]
    assert len(done) == 2
    assert not [e for e in evs if e["event"] == "delta.message_patch"
                and e["payload"].get("message_id") in {r["message_id"] for r in rows}]
    for r in rows:
        p = next(e["payload"] for e in done if e["payload"]["message_id"] == r["message_id"])
        assert p["notify_body"] == reply_notify_body(r["content"])
    if with_card:
        card = app.db.one("SELECT * FROM presentations WHERE kind='letter'")
        assert card["message_id"] == rows[0]["message_id"]


# ---------------------------------------------------------------------------------------------- R2-21


@pytest.fixture
def offline_census(monkeypatch):
    monkeypatch.setattr(annual_rpc, "_caller_for", lambda module, app: None)
    data = json.loads((Path(__file__).parent / "annual_report" / "fixtures" / "census_real_2026.json").read_text())
    data["year"] = clock.now_local().year
    data["censused_with"] = census.CENSUS_VERSION
    monkeypatch.setattr(census, "scan", Mock(return_value=data))
    return data


async def test_r3_agent_records_real_annual_delivery_before_closeout_can_fail(
    app, fake_llm, offline_census, monkeypatch,
):
    """成功挂卡并查库确认后，真实交付事实立即落到输入消息 meta / state；后续收尾异常不能抹掉。"""
    def boom(*_a, **_kw):
        raise RuntimeError("close_out boom")

    monkeypatch.setattr(app.agent, "_close_out", boom)
    year = clock.now_local().year
    with pytest.raises(RuntimeError, match="close_out boom"):
        await app.agent.run_turn(
            f"帮我生成 {year} 年年度总结", session_id="main",
            annual_report_trigger=True, annual_report_trigger_year=year,
        )
    row = app.db.one(
        "SELECT m.meta FROM messages m WHERE m.session_id='main' AND m.role='user' ORDER BY m.rowid DESC LIMIT 1"
    )
    meta = json.loads(row["meta"] or "{}")
    fact = meta.get("delivery", {}).get("annual_report") or {}
    assert fact.get("delivered") is True and fact.get("status") == "delivered"
    assert str(fact.get("artifact_id") or "") and str(fact.get("presentation_id") or "")
    assert _annual_delivery_meta(row["meta"]) is True
    card = app.db.one("SELECT * FROM presentations WHERE presentation_id=?", (fact["presentation_id"],))
    assert card["message_id"] == fact["message_id"]
    assert app.artifacts.file_of(fact["artifact_id"])[0].is_file()


async def test_r3_agent_exposes_delivery_fact_in_state_and_message_meta(app, fake_llm, offline_census):
    year = clock.now_local().year
    res = await app.agent.run_turn(
        f"帮我生成 {year} 年年度总结", session_id="main",
        annual_report_trigger=True, annual_report_trigger_year=year,
    )
    fact = (res.get("delivery_facts") or {}).get("annual_report") or {}
    assert fact.get("delivered") is True and fact.get("status") == "delivered"
    row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (res["user_mid"],))
    assert _annual_delivery_meta(row["meta"]) is True
    persisted = json.loads(row["meta"])["delivery"]["annual_report"]
    for key in ("delivered", "status", "artifact_id", "presentation_id", "message_id"):
        assert persisted[key] == fact[key]


# ---------------------------------------------------------------------------------------------- 第三轮复审新增（R2-10/11/12）

def test_r3_review_pass_all_and_no_progress_facts_are_rejected():
    partial = _one_receipt({"passed": 4, "failed": 2, "total": 6, "complete": False})
    assert vet.rewrite_rejection(partial, "4/6", "已通过全部 6 项检查。")
    # 工具调用存在但没有任何结构化进度字段：不能凭改写里的“6/6 全部通过”放行。
    bare = vet.build_facts([_call("python3 -c 'print(1)'", {}, call_id="call_bare")], [], acting=lambda _n: True)
    for bad in ("6/6 全部通过。", "已通过全部 6 项检查。", "检查全部通过，已经完成。"):
        assert vet.rewrite_rejection(bare, "结果还没核对。", bad), bad
    # 纯总数陈述没有升级为成功，不应被误拒。
    assert vet.rewrite_rejection(bare, "结果还没核对。", "一共 6 项检查。") == ""


def test_r3_review_explicit_time_words_override_text_order():
    facts = _two_runs_same_target()
    assert vet.rewrite_rejection(facts, "上次 4/6，这次 6/6。", "修复后 6/6，修复前 4/6。") == ""
    assert vet.rewrite_rejection(facts, "上次 4/6，这次 6/6。", "修复后 4/6，修复前 6/6。")


def test_r3_review_all_targets_with_collective_word_must_each_match():
    calls = [
        _call("python3 tools/check_a.py", {"passed": 4, "failed": 2, "total": 6, "complete": False}, call_id="call_a"),
        _call("python3 tools/check_b.py", {"passed": 6, "failed": 0, "total": 6, "complete": True}, call_id="call_b"),
    ]
    facts = vet.build_facts(calls, [], acting=lambda _n: True)
    assert vet.rewrite_rejection(facts, "a 是 4/6，b 是 6/6。", "check_a.py 和 check_b.py 均 6/6 全部通过。")
    assert vet.rewrite_rejection(facts, "a 是 4/6，b 是 6/6。", "check_a.py 和 check_b.py 均已完成。")


async def test_r3_review_stale_widget_marker_in_last_segment_does_not_collapse_earlier_segment(
    app, fake_llm, vet_on, monkeypatch,
):
    """清理末段不存在的 [[widget:wgt_000000000000]] 只清那一个标记，不得把已拒绝改写的多段折叠删除首段。"""
    _install_check_model(app)
    retracted: list[tuple[str, str]] = []
    monkeypatch.setattr(memory_source, "retract_turn", lambda _a, ref, why: retracted.append((ref, why)) or 0)

    def with_tokens(messages, _role, _tools):
        letter, option = _tool_tokens(messages)[-2:]
        return (
            "刚运行验收脚本仍是 6 项中通过 4 项，复算和结论两项没写。\n\n" + letter
            + "\n<message_break/>" + option + "\n\n还没有人接手。[[widget:wgt_000000000000]]"
        )

    fake_llm.push(
        tool_call("exec.run", action="run", command="cd ~/Projects/token-economics && python3 -B tools/check_model.py out/roi-report.md"),
        tool_call("widget.letter", title="B300 那笔账：四个助手到哪了", points=["现在验收 6 项过 4 项：复算、结论两项还是「没实现」"]),
        tool_call("widget.options", options=["把复算和结论两项补上", "先只补复算", "先不动"]),
        with_tokens,
    )
    vet_on(consistent=False, reply="6 项通过，0 项失败。\n<message_break/>\n所有检查都完成了。", issues=["错误提升"])
    res = await app.agent.run_turn(ASK, session_id="main")
    rows = _assistant_rows(app)
    assert len(rows) == 2 and res["message_ids"] == [r["message_id"] for r in rows]
    assert "4 项" in rows[0]["content"] and "还没有人接手" in rows[1]["content"]
    assert "wgt_000000000000" not in "".join(r["content"] for r in rows)
    assert "6 项通过" not in "".join(r["content"] for r in rows)
    assert not retracted
    letter = app.db.one("SELECT * FROM presentations WHERE kind='letter'")
    option = app.db.one("SELECT * FROM presentations WHERE kind='option'")
    assert letter["message_id"] == rows[0]["message_id"]
    assert option["message_id"] == rows[1]["message_id"]
    for row in rows:
        assert json.loads(row["meta"] or "{}").get("card_host"), row
    done = [e["payload"]["message_id"] for e in app.bus.since(0, 100000) if e["event"] == "delta.message_done"
            and e["payload"].get("message_id") in {r["message_id"] for r in rows}]
    assert done == [r["message_id"] for r in rows]


# ---------------------------------------------------------------------------------------------- 第四轮复审前加固（R3-08/09）

def test_r3_review_no_number_success_rewrite_is_not_accepted_for_incomplete_receipt():
    partial = _one_receipt({"passed": 4, "failed": 2, "total": 6, "complete": False})
    for bad in ("六项检查均已通过。", "验收通过，复算和结论均已实现。"):
        assert vet.rewrite_rejection(partial, "4/6", bad) in {"unsupported_progress_claim", "conflicts_with_incomplete_receipt"}
    # 只说明仍未完成的无数字改写仍可正常通过（不要误挡）。
    assert vet.rewrite_rejection(partial, "4/6", "还没完成，复算和结论两项仍缺。") == ""


def test_r3_review_ordinal_time_words_override_text_order():
    facts = _two_runs_same_target()
    assert vet.rewrite_rejection(facts, "上次 4/6，这次 6/6。", "第二次 6/6，第一次 4/6。") == ""
    assert vet.rewrite_rejection(facts, "上次 4/6，这次 6/6。", "第二次 4/6，第一次 6/6。")
    assert vet.rewrite_rejection(facts, "上次 4/6，这次 6/6。", "第一次就 6/6 全部通过。")


def test_r3_review_multi_target_same_count_and_collective_rate_are_bound_before_dedupe():
    calls = [
        _call("python3 tools/check_a.py out/report.md", {"passed": 4, "failed": 2, "total": 6, "complete": False}, call_id="call_a"),
        _call("python3 tools/check_b.py out/report.md", {"passed": 6, "failed": 0, "total": 6, "complete": True}, call_id="call_b"),
    ]
    facts = vet.build_facts(calls, [], acting=lambda _n: True)
    assert [r.get("passed") for r in facts["receipts"]] == [4, 6]
    assert vet.rewrite_rejection(facts, "a 4/6，b 6/6。", "check_b.py 通过 6 项，check_a.py 通过 6 项。")
    assert vet.rewrite_rejection(facts, "a 4/6，b 6/6。", "check_a.py 4/6，check_b.py 6/6。") == ""
    assert vet.rewrite_rejection(facts, "a 4/6，b 6/6。", "check_a.py 和 check_b.py 的通过率为 100%。")


def test_r5_incomplete_receipt_rejects_any_unmarked_positive_rewrite_and_preserves_original():
    partial = _one_receipt({"passed": 4, "failed": 2, "total": 6, "complete": False})
    for bad in ("上次只过了 4/6，这次六项检查均已通过。", "验收全绿，复算和结论也都补齐了。", "这次都弄妥了。"):
        assert vet.rewrite_rejection(partial, "4/6，仍未完成。", bad), bad
        verdict = vet.parse({"consistent": False, "issues": ["x"], "reply": bad}, "4/6，仍未完成。", partial)
        assert verdict.rejected and not verdict.reply
    assert vet.rewrite_rejection(partial, "4/6", "复核后仍是 4/6 通过、2 项没实现，未完成；并非所有检查都通过。") == ""


def test_r5_three_runs_ordinal_and_full_path_targets_binding():
    calls = [
        _call("python3 tools/check.py out/report.md", {"passed": 4, "failed": 2, "total": 6, "complete": False}, call_id="c1"),
        _call("python3 tools/check.py out/report.md", {"passed": 5, "failed": 1, "total": 6, "complete": False}, call_id="c2"),
        _call("python3 tools/check.py out/report.md", {"passed": 6, "failed": 0, "total": 6, "complete": True}, call_id="c3"),
    ]
    facts = vet.build_facts(calls, [], acting=lambda _n: True)
    assert vet.rewrite_rejection(facts, "4/6→5/6→6/6", "第二次就 6/6 全部通过") != ""
    assert vet.rewrite_rejection(facts, "4/6→5/6→6/6", "第二次 5/6") == ""
    assert vet.rewrite_rejection(facts, "4/6→5/6→6/6", "第三次 6/6，第二次 5/6，第一次 4/6") == ""
    two = [
        _call("python3 server/check.py out/report.md", {"passed": 4, "failed": 2, "total": 6, "complete": False}, call_id="s1"),
        _call("python3 client/check.py out/report.md", {"passed": 6, "failed": 0, "total": 6, "complete": True}, call_id="s2"),
    ]
    tfacts = vet.build_facts(two, [], acting=lambda _n: True)
    assert vet.rewrite_rejection(tfacts, "server 4/6，client 6/6", "server/check.py 4/6，client/check.py 6/6") == ""
    v1 = [
        _call("python3 tools/check_v1.py out/report.md", {"passed": 4, "failed": 2, "total": 6, "complete": False}, call_id="v1"),
        _call("python3 tools/check_v2.py out/report.md", {"passed": 6, "failed": 0, "total": 6, "complete": True}, call_id="v2"),
    ]
    vfacts = vet.build_facts(v1, [], acting=lambda _n: True)
    assert vet.rewrite_rejection(vfacts, "v1 4/6，v2 6/6", "check_v1.py 和 check_v2.py 的通过率为 100%。") != ""
