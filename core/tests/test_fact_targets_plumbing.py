# 检查诊断参考值在请求、开轮和证据补写处的隔离。
# 执行方式为在 core 下运行 .venv/bin/python -m pytest tests/test_fact_targets_plumbing.py。
# 使用临时 app 与 fake_llm，不需要模型服务。
from __future__ import annotations

import asyncio
import json

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.store.db import new_id
from pam.turn import evidence, fact_targets as ft

"""asyncio_mode = auto（pyproject.toml）：async 用例不用挂 mark，混着纯函数用例也不会被告警。"""

TARGETS = ["G1974", "已开车", "12B"]


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda coro: asyncio.ensure_future(coro))


def _no_test_mode(monkeypatch) -> None:
    """生产口径：进程里没有 PAM_TEST_MODE（conftest 的 _own_environment 保留 PAM_TEST_*，所以每个用例显式清掉）。"""
    monkeypatch.delenv(ft.TEST_MODE_ENV, raising=False)
    monkeypatch.delenv(ft.DIAGNOSTIC_ENV, raising=False)


def _diagnostic(monkeypatch) -> None:
    monkeypatch.setenv(ft.TEST_MODE_ENV, "1")
    monkeypatch.setenv(ft.TARGETS_ENV, "1")
    monkeypatch.setenv(ft.DIAGNOSTIC_ENV, "1")


def _spy_ctx(monkeypatch) -> list:
    """抓住这一轮真正建出来的 ToolContext（agent 里只有一处构造点）：断言它带着什么进模型循环。"""
    from pam.turn import agent as agent_mod

    seen: list = []
    real = agent_mod.ToolContext

    def make(*a, **kw):
        ctx = real(*a, **kw)
        seen.append(ctx)
        return ctx

    monkeypatch.setattr(agent_mod, "ToolContext", make)
    return seen


def _open(app, meta: dict | None):
    """直接调 _open_turn（不起模型循环）：返回 (layout, ctx)，收尾把占位交还。"""
    handle = app.agent.turns.claim("main", new_id("run"))
    try:
        return app.agent._open_turn(handle, "查下这趟车到没到", origin="chat", layout=None, job_id=None, goal_id=None,
                                    idea_id=None, acceptance_rules=None, background=False, tier=None, on_interim=None,
                                    buffered=False, hidden_input=False, input_meta=meta, input_message_id=None, src=None)
    finally:
        app.agent.turns.finish(handle, "nothing_queued")


def _last_user_meta(app) -> dict:
    row = app.db.one("SELECT meta FROM messages WHERE role='user' ORDER BY created_at DESC LIMIT 1")
    return json.loads((row or {}).get("meta") or "{}")


async def _say(r: Rpc, app, **extra) -> dict:
    """发一句话并等这一轮真的跑完（chat.stream 只回执，回合在后台任务里）。"""
    ack = await r.call("chat.stream", {"text": "查下这趟车到没到", **extra}, None)
    async with asyncio.timeout(20):
        await app.agent.queue.result_of(ack["message_id"])
    return ack


# ============================================================ 清洗（纯函数：非法值丢掉、不抛）

def test_clean_keeps_only_short_non_empty_unique_strings():
    """非字符串 / 空白 / 超长 / 重复一律丢掉：截断过的值既不是他要的，又会冒充命中。"""
    raw = ["G1974", " G1974 ", "已开车", "", "   ", 12, None, {"a": 1}, ["12B"], "x" * (ft.MAX_CHARS + 1)]
    assert ft.clean(raw) == ["G1974", "已开车"]


def test_clean_caps_items_and_tolerates_wrong_shapes():
    """最多 12 条；形状整个不对（字符串 / 数字 / 对象 / None）回空列表，不抛。"""
    assert ft.clean([str(i) for i in range(20)]) == [str(i) for i in range(ft.MAX_ITEMS)]
    for bad in ("G1974", 7, {"fact_targets": ["G1974"]}, None):
        assert ft.clean(bad) == []


@pytest.mark.parametrize("mode,flag", [("0", "1"), ("1", "0"), ("1", ""), ("1", "true"), ("", "1")])
def test_diagnostic_requires_both_switches(monkeypatch, mode, flag):
    monkeypatch.setenv(ft.TEST_MODE_ENV, mode)
    monkeypatch.setenv(ft.TARGETS_ENV, flag)
    assert ft.accept(TARGETS) == []
    assert not evidence.targets_on({"land.targets": 1})


def test_turn_reuse_drops_old_targets(monkeypatch):
    _diagnostic(monkeypatch)
    turn = {}
    ft.into(turn, TARGETS)
    assert turn[ft.KEY] == TARGETS
    ft.into(turn, None)
    assert ft.KEY not in turn
    ft.into(turn, TARGETS)
    monkeypatch.delenv(ft.TARGETS_ENV)
    ft.into(turn, TARGETS)
    assert ft.KEY not in turn


async def test_diagnostic_does_not_change_public_contract(app, monkeypatch):
    _diagnostic(monkeypatch)
    r = rpc(app)
    assert ft.KEY not in r.route("chat.stream").params_schema.known()
    before = app.db.one("SELECT COUNT(*) AS n FROM messages")["n"]
    with pytest.raises(RpcError) as e:
        await r.call("chat.stream", {"text": "查下这趟车", "fact_target": TARGETS}, None)  # 少个 s
    assert e.value.code == "bad_request" and e.value.extra.get("param") == "fact_target"
    assert app.db.one("SELECT COUNT(*) AS n FROM messages")["n"] == before


# ============================================================ ②③ 端到端：参数 → ctx.turn

async def test_chat_stream_carries_targets_into_ctx_turn_in_test_mode(app, fake_llm, monkeypatch):
    """评测沙箱：参数里的判据值清洗后进 ctx.turn（并随消息 meta 落库），证据落地那一档才读得到。"""
    _diagnostic(monkeypatch)
    seen = _spy_ctx(monkeypatch)
    fake_llm.push("好")
    ack = await _say(rpc(app), app, fact_targets=[*TARGETS, "G1974", 5, "", "y" * 60])
    assert ack["message_id"]
    assert seen and seen[-1].turn.get(ft.KEY) == TARGETS
    assert _last_user_meta(app)[ft.KEY] == TARGETS


@pytest.mark.parametrize("mode,flag", [("0", "1"), ("1", "0"), ("0", "0")])
async def test_non_diagnostic_rejects_targets_before_writing(app, monkeypatch, mode, flag):
    _diagnostic(monkeypatch)
    r = rpc(app)
    monkeypatch.setenv(ft.TEST_MODE_ENV, mode)
    monkeypatch.setenv(ft.TARGETS_ENV, flag)
    before = app.db.one("SELECT COUNT(*) AS n FROM messages")["n"]
    with pytest.raises(RpcError) as e:
        await r.call("chat.stream", {"text": "查下这趟车", ft.KEY: TARGETS})
    assert e.value.code == "bad_request" and e.value.extra.get("param") == ft.KEY
    assert app.db.one("SELECT COUNT(*) AS n FROM messages")["n"] == before


async def test_bad_shapes_in_test_mode_are_dropped_not_errors(app, fake_llm, monkeypatch):
    """测试模式 + 形状不对（字符串 / 对象 / 混着数字和对象）：这一轮照跑，键不写（丢弃而不是抛错）。"""
    _diagnostic(monkeypatch)
    seen = _spy_ctx(monkeypatch)
    for bad in ("G1974", {"fact_targets": TARGETS}, [1, {"a": 1}, None], []):
        seen.clear()
        fake_llm.push("好")
        ack = await _say(rpc(app), app, fact_targets=bad)
        assert ack["message_id"]
        assert seen and ft.KEY not in seen[-1].turn, bad


# ============================================================ ③ _open_turn 的落键规则（空就不写）

async def test_open_turn_writes_cleaned_targets(app, monkeypatch):
    _diagnostic(monkeypatch)
    _lay, ctx = _open(app, {ft.KEY: [*TARGETS, TARGETS[0], 9, "  "]})
    assert ctx.turn[ft.KEY] == TARGETS


async def test_open_turn_leaves_the_key_absent_when_empty(app, monkeypatch):
    """空列表 / 没给 / 给了但不是列表 → 不写键：生产 turn 结构里不会多出一个空键。"""
    _diagnostic(monkeypatch)
    for meta in ({ft.KEY: []}, {}, None, {ft.KEY: "G1974"}, {ft.KEY: {"x": 1}}):
        _lay, ctx = _open(app, meta)
        assert ft.KEY not in ctx.turn, meta


async def test_open_turn_ignores_targets_in_production(app, monkeypatch):
    """生产：meta 里就算带着这个键也不落（判据只在 fact_targets.accept 一处，两层不各抄一份）。"""
    _no_test_mode(monkeypatch)
    _lay, ctx = _open(app, {ft.KEY: list(TARGETS)})
    assert ft.KEY not in ctx.turn
