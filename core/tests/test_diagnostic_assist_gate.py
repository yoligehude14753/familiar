# 正式模式（无 PAM_DIAGNOSTIC_ASSIST=1）不得接受评测用例注入的 fact_targets / target_screens；
# 只有 PAM_TEST_MODE=1 与 PAM_DIAGNOSTIC_ASSIST=1 同时成立才进入显式诊断协助。
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from pam.base.rpc_base import RpcError
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.entry.rpc import Rpc
from pam.phone import phone_use
from pam.phone import session_state as nav
from pam.turn import evidence as ev
from pam.turn import fact_targets as ft

TARGETS = ["G1974", "已开车", "12B"]
SCREEN = "列车时刻\n车次 G1974\n北京南 → 上海虹桥\n检票口 12B\n状态 已开车"
ASK = "帮我查下这趟车到没到，几点的"
LIST = [{"ref": "@e1", "label": "查看订单 · 全季酒店（天津南站店）", "action": "tap", "next": "rail/rail-hotel-order"},
        {"ref": "@e2", "label": "乘车人与受让人", "action": "tap", "next": "rail/rail-passengers"}]
DETAIL = [{"ref": "@e9", "label": "付款", "action": "tap"}]
ORDER = "rail/rail-hotel-order"
PASSENGERS = "rail/rail-passengers"


@pytest.fixture(autouse=True)
def _clean_switches(monkeypatch):
    """每个用例从正式模式起步；宿主进程残留的 PAM_TEST_* 不能被当成诊断协助。"""
    for name in ("PAM_TEST_MODE", "PAM_EVIDENCE_TARGETS", "PAM_DIAGNOSTIC_ASSIST"):
        monkeypatch.delenv(name, raising=False)
    nav.reset()
    yield
    nav.reset()


def _formal_test_mode(monkeypatch) -> None:
    """标准评测沙箱：原有测试两闸都开，但缺显式诊断协助闸。"""
    monkeypatch.setenv(ft.TEST_MODE_ENV, "1")
    monkeypatch.setenv(ft.TARGETS_ENV, "1")


def _diagnostic(monkeypatch) -> None:
    _formal_test_mode(monkeypatch)
    monkeypatch.setenv(ft.DIAGNOSTIC_ENV, "1")


def _segs(text: str) -> list[tuple[str, str]]:
    return [("msg_1", text)]


def _landed(text: str, *, targets=None, trace: dict | None = None) -> str:
    turn = {"user_text": ASK}
    if targets is not None:
        turn[ft.KEY] = list(targets)
    ctx = SimpleNamespace(audience="chat", turn=turn)
    state = {"tool_calls": [{"name": "phone.use", "status": "ok", "content": SCREEN}]}
    out = ev.apply_segments(_segs(text), ctx=ctx, state=state, trace=trace)
    return out[-1][1]


def _run(i: int = 1, *, session: str = "s_gate") -> phone_use.Run:
    return phone_use.Run(
        token="t_gate", run_id=f"prun_gate{i}", node_id="phone-1", goal="看全季酒店那笔住宿订单",
        ctx=ToolContext(session_id=session, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
        message_id=None, params={})


def _settle(run: phone_use.Run, *, page: str = "rail/rail-my-orders", controls=None) -> phone_use.Run:
    phone_use.note_screen(run, app_name="铁路12306", page=page, controls=LIST if controls is None else controls)
    run.progress.append({"step": 1, "text": "滑到列表", "page": page})
    run.phase = phone_use.ENDED
    run.result = {"ok": False, "outcome": "infeasible", "message": "步数用尽", "engine": "s1", "steps": 5}
    return run


def _view(i: int = 1, *, page: str = "rail/rail-my-orders", controls=None) -> dict:
    return phone_use._view_body(_settle(_run(i), page=page, controls=controls))


# ---------- fact_targets：正式模式（即便 PAM_TEST_MODE=1）不生效 ----------


@pytest.mark.parametrize("env", [
    {"PAM_TEST_MODE": "1", "PAM_EVIDENCE_TARGETS": "1"},
    {"PAM_TEST_MODE": "1"},
    {"PAM_DIAGNOSTIC_ASSIST": "1"},
    {"PAM_DIAGNOSTIC_ASSIST": "0", "PAM_TEST_MODE": "1", "PAM_EVIDENCE_TARGETS": "1"},
    {"PAM_TEST_MODE": "1", "PAM_EVIDENCE_TARGETS": "1", "PAM_DIAGNOSTIC_ASSIST": "true"},
])
def test_fact_targets_gate_off_without_explicit_diagnostic(monkeypatch, env):
    """缺 PAM_DIAGNOSTIC_ASSIST=1（或值不是 1）时 accept/into/策略门全部关闭，显式 targets 也不补写。"""
    for name in ("PAM_TEST_MODE", "PAM_EVIDENCE_TARGETS", "PAM_DIAGNOSTIC_ASSIST"):
        monkeypatch.delenv(name, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert ft.enabled() is False
    assert ft.accept(TARGETS) == []
    turn: dict = {}
    ft.into(turn, TARGETS)
    assert ft.KEY not in turn
    assert ev.targets_on({"land.targets": 1}) is False
    reply = "我看了这趟车的情况。"
    assert _landed(reply, targets=["G1974"]) == reply
    assert ev.missing_facts("我看了。", [{"label": "手机屏幕", "text": SCREEN}],
                            user=ASK, targets=["G1974"]) == []


def test_fact_targets_formal_mode_keeps_shape_rules_without_target_priority(monkeypatch, caplog):
    """正式模式补写仍走原形状规则，只是不会因为判据 targets 多出 target 优先档。"""
    _formal_test_mode(monkeypatch)
    monkeypatch.delenv(ft.DIAGNOSTIC_ENV, raising=False)
    with caplog.at_level(logging.INFO):
        trace: dict = {}
        got = _landed("我看了这趟车的情况。", targets=["G1974"], trace=trace)
    assert got == "我看了这趟车的情况。"
    assert trace == {}
    assert "target_hit" not in caplog.text


async def test_chat_stream_rejects_fact_targets_in_formal_test_mode(app, monkeypatch):
    """标准评测沙箱（两闸开、无诊断闸）走公共契约：注入参数在写库前被拒，模型轮里也不会出现该键。"""
    _formal_test_mode(monkeypatch)
    monkeypatch.delenv(ft.DIAGNOSTIC_ENV, raising=False)
    r = Rpc(app, background=lambda coro: __import__("asyncio").ensure_future(coro))
    assert ft.KEY not in r.route("chat.stream").params_schema.known()
    before = app.db.one("SELECT COUNT(*) AS n FROM messages")["n"]
    with pytest.raises(RpcError) as e:
        await r.call("chat.stream", {"text": "查下这趟车", ft.KEY: TARGETS}, None)
    assert e.value.code == "bad_request" and e.value.extra.get("param") == ft.KEY
    assert app.db.one("SELECT COUNT(*) AS n FROM messages")["n"] == before


# ---------- fact_targets：三闸同时打开（显式诊断）才生效 ----------


def test_fact_targets_enabled_only_with_explicit_diagnostic_and_original_switches(monkeypatch):
    """PAM_DIAGNOSTIC_ASSIST=1 + PAM_TEST_MODE=1 之外，原有 PAM_EVIDENCE_TARGETS=1 也仍然必须开。"""
    monkeypatch.setenv("PAM_DIAGNOSTIC_ASSIST", "1")
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    assert ft.enabled() is False              # 少原有参考值开关
    monkeypatch.setenv("PAM_EVIDENCE_TARGETS", "1")
    assert ft.enabled() is True
    turn: dict = {}
    ft.into(turn, [*TARGETS, "G1974", 5, "  "])
    assert turn[ft.KEY] == TARGETS


def test_fact_targets_diagnostic_assist_writes_target_fact(monkeypatch):
    """显式诊断模式（三闸齐开）：判据值进入 target 优先档并补进回答，trace 标注 target_hit。"""
    _diagnostic(monkeypatch)
    assert ft.enabled() is True
    assert ev.targets_on({"land.targets": 1}) is True
    miss = ev.missing_facts("我看了。", [{"label": "手机屏幕", "text": SCREEN}],
                            user=ASK, targets=["G1974"])
    assert miss and miss[0]["kind"] == "target" and "G1974" in miss[0]["atom"]
    trace: dict = {}
    got = _landed("我看了这趟车的情况。", targets=["G1974"], trace=trace)
    assert "（来自手机屏幕：车次 G1974）" in got
    assert trace.get("target_hit") == 1 and trace.get("atom_kind") == "target"


# ---------- phone_use.target_screens：正式模式忽略注入并 warning，must_visit 不变 ----------


@pytest.mark.parametrize("env", [
    {},
    {"PAM_TEST_MODE": "1"},                   # 标准评测沙箱：只有测试模式，没有诊断协助
    {"PAM_DIAGNOSTIC_ASSIST": "1"},           # 只有诊断协助：原 PAM_TEST_MODE=1 要求仍不可缺
    {"PAM_TEST_MODE": "1", "PAM_DIAGNOSTIC_ASSIST": "0"},
])
def test_phone_target_screens_ignored_with_warning_in_formal_mode(monkeypatch, caplog, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    for k in ("PAM_TEST_MODE", "PAM_DIAGNOSTIC_ASSIST"):
        if k not in env:
            monkeypatch.delenv(k, raising=False)
    with caplog.at_level(logging.WARNING, logger="pam.phone_use"):
        got = phone_use.set_targets_of_report(_run(0), {"target_screens": [ORDER]})
    assert got == ()
    assert nav.targets("s_gate") == ()
    assert any(rec.levelno == logging.WARNING and "phone_use.target_screens_ignored" in rec.getMessage()
               for rec in caplog.records)
    v = _view(1)
    assert [m["label"] for m in v["must_visit"]] == ["查看订单 · 全季酒店（天津南站店）", "乘车人与受让人"]
    assert v["business_status"] == "incomplete"
    assert v["nav_gate"] == {"state": "resume", "screen": "rail/rail-my-orders", "attempts": 1,
                             "why": "", "blocked_visits": [], "report": ""}
    assert "目标屏" not in v["note"]


def test_phone_target_screens_empty_or_absent_does_not_warn(monkeypatch, caplog):
    """空注入不算违规尝试，不刷 warning。"""
    _formal_test_mode(monkeypatch)
    monkeypatch.delenv(phone_use.DIAGNOSTIC_ENV, raising=False)
    with caplog.at_level(logging.WARNING, logger="pam.phone_use"):
        assert phone_use.set_targets_of_report(_run(0), {}) == ()
        assert phone_use.set_targets_of_report(_run(0), {"target_screens": []}) == ()
        assert phone_use.set_targets_of_report(_run(0), {"target_screens": None}) == ()
    assert not [rec for rec in caplog.records if "phone_use.target_screens_ignored" in rec.getMessage()]


def test_phone_target_screens_work_only_with_test_mode_and_diagnostic(monkeypatch, caplog):
    """PAM_TEST_MODE=1 且 PAM_DIAGNOSTIC_ASSIST=1：诊断协助生效，到达目标屏清 must_visit，未达优先指向目标入口。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_DIAGNOSTIC_ASSIST", "1")
    with caplog.at_level(logging.WARNING, logger="pam.phone_use"):
        got = phone_use.set_targets_of_report(_run(0), {"target_screens": [ORDER, PASSENGERS]})
    assert got == (ORDER, PASSENGERS)
    assert not [rec for rec in caplog.records if "phone_use.target_screens_ignored" in rec.getMessage()]
    arrived = _view(1, page=ORDER, controls=DETAIL)
    assert arrived["must_visit"] == [] and arrived["nav_gate"]["state"] == "arrived"
    assert "business_status" not in arrived
    # 换一个会话验证未到达时的优先推荐顺序
    nav.reset()
    phone_use.set_targets_of_report(_run(0, session="s_gate2"), {"target_screens": [PASSENGERS]})
    pending = phone_use._view_body(_settle(_run(2, session="s_gate2")))
    assert [m["label"] for m in pending["must_visit"]] == ["乘车人与受让人", "查看订单 · 全季酒店（天津南站店）"]
    assert pending["nav_gate"]["state"] == "resume"
    assert pending["nav_gate"]["on_target"] == ["乘车人与受让人"]


def test_phone_stale_targets_not_used_after_leaving_diagnostic(monkeypatch):
    """诊断期记下的目标屏在退出诊断后也不得继续改变收尾/推荐：读取时复核同一道双闸。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_DIAGNOSTIC_ASSIST", "1")
    phone_use.set_targets_of_report(_run(0), {"target_screens": [ORDER]})
    assert nav.targets("s_gate") == (ORDER,)
    monkeypatch.delenv("PAM_DIAGNOSTIC_ASSIST")
    v = _view(1)                              # 停在列表页：若旧目标屏仍生效会被判「没到目标」改序，旧路径保持原序
    assert v["nav_gate"] == {"state": "resume", "screen": "rail/rail-my-orders", "attempts": 1,
                             "why": "", "blocked_visits": [], "report": ""}
    assert [m["label"] for m in v["must_visit"]] == ["查看订单 · 全季酒店（天津南站店）", "乘车人与受让人"]
