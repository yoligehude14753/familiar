# 防打转的三处漏检（A18-002 那一组）：不报错的原地重复到了次数也要叫停、先卡死一个工具不挡别的工具被认出来、
# 回包正文一个字都没提失败、只在结构化字段里写着没做成的同样算一处。用法：cd core && uv run pytest tests/test_loopguard_stuck.py
from __future__ import annotations

import json

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.turn import loopguard


def ctx() -> ToolContext:
    return ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


def out(body: dict, status: str = "ok") -> dict:
    return {"status": status, "content": json.dumps(body, ensure_ascii=False)}


def test_a_repeat_without_any_error_also_stops_at_the_limit():
    """缺口 1：同一份结果反复读（一个报错都没有）也要叫停，只是 failing 为 False——结束时不写「卡在报错上」（agent.py 只认 failing）。"""
    c = ctx()
    got = [loopguard.after(c, "file.read", {"path": "~/notes.md"}, out({"content": "一样的一段"}), "zh") for _ in range(5)]
    assert [g and g[0] for g in got] == [None, None, "warn", None, "stop"]
    st = loopguard.stuck(c)
    assert (st["n"], st["failing"], st["err"]) == (5, False, "")
    assert loopguard.blocked(c, "file.read", {"path": "~/notes.md"}, "zh") is not None  # 叫停的那一条被封
    assert loopguard.blocked(c, "file.read", {"path": "~/other.md"}, "zh") is None  # 同一工具的别的用法照常


def test_two_tools_stuck_one_after_another_are_each_warned_and_stopped():
    """缺口 2：先一个工具卡住被叫停，再换另一个工具原地打转，第二个照样自己提醒、自己叫停，两处各自独立封住。"""
    c = ctx()
    clone = out({"stdout": "fatal: repository not found", "exit_code": 128})
    for _ in range(5):
        loopguard.after(c, "exec.run", {"command": "git clone https://example.com/a.git"}, clone, "zh")
    assert [s["name"] for s in c.turn["loop"]["stopped"]] == ["exec.run"]
    hosts = out({"stdout": "permission denied: /etc/hosts", "exit_code": 1})
    got = [loopguard.after(c, "file.write", {"path": "/etc/hosts"}, hosts, "zh") for _ in range(5)]
    assert [g and g[0] for g in got] == [None, None, "warn", None, "stop"]
    assert [s["name"] for s in c.turn["loop"]["stopped"]] == ["exec.run", "file.write"]
    assert loopguard.blocked(c, "exec.run", {"command": "git clone https://example.com/a.git"}, "zh") is not None
    assert loopguard.blocked(c, "file.write", {"path": "/etc/hosts"}, "zh") is not None


def test_structured_failures_with_no_text_are_recognized():
    """缺口 3：正文一个字都没提失败、只在结构化字段里写着的（ok=false / outcome / 业务层信封 / no_rerun / paused）也算同一处；
    这种回包的指纹不再是一个常数，不然「结果每次都一样」会把不同的结果判成一样。"""
    assert loopguard.error_sig(json.dumps({"ok": False})) == "ok=false"
    assert loopguard.error_sig(json.dumps({"outcome": "infeasible"})) == "outcome=infeasible"
    assert loopguard.error_sig(json.dumps({"outcome": "cancelled"})) == "outcome=cancelled"
    assert loopguard.error_sig(json.dumps({"business_status": "not_run"})) == "business=not_run"
    assert loopguard.error_sig(json.dumps({"no_rerun": True})) == "no_rerun"
    assert loopguard.error_sig(json.dumps({"paused": True, "reason": "waiting_user_confirm"})) == "paused=waiting_user_confirm"
    assert loopguard.error_sig(json.dumps({"ok": True, "outcome": "done"})) == ""  # 做成了的不算
    assert loopguard._out_sig(json.dumps({"ok": True, "answer": "一号"})) != loopguard._out_sig(json.dumps({"ok": True, "answer": "二号"}))
