# M40：重试拆成两组——retry = 形状重问（llm_json / 管线），call_retry = 整次调用重试（kind_call.attempts）。确定性：假模型计数 + 假时钟，不真睡、不调真模型。
# 跑：测试只在 daheng 上跑（REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_kind_retry.py" bash ops/release/tools/remote_test.sh core）。
from __future__ import annotations

from pam.base.respath import pkg_file
import ast
import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.model import kind_call, llm_json, llm_kinds as lk
from pam.phone import llm_proxy
from pam.model import model_errors
from pam.phone import phone_knowledge
from pam.model.llm import LLMError, LLMResult
from pam.model.llm_kinds import CallRetry, KindCfg, Retry
from pam.base.rpc_base import RpcError
from test_llm_kinds_wire import _caps, override, proxy_call, rec  # noqa: F401  （夹具）
from test_task_steer import on  # noqa: F401  （夹具）

SRC = Path(pkg_file("llm_kinds")).parent
ROOT = SRC.parent.parent.parent
NEVER = ("auth", "quota", "context", "paid_fallback_needs_ok")
DEFAULT_ON = ("timeout", "rate", "upstream", "network", "connect")


@pytest.fixture(autouse=True)
def _kinds_restored():
    """用例里 register 的 demo.* kind 是进程级的：同一个 worker 后面的 test_llm_kinds 会数到它们（偶发红），用完还原。"""
    from pam.model import llm_kinds as lk
    saved = (dict(lk._defaults), dict(lk._notes))
    yield
    lk._defaults.clear(); lk._defaults.update(saved[0])
    lk._notes.clear(); lk._notes.update(saved[1])
    lk._cache.update(pol=None, version=-1, cfgs={})


@pytest.fixture(autouse=True)
def _blind_caps(_caps):  # 手机看图能力的假（原来 _caps 自己是 autouse）
    return None


@pytest.fixture
def clock(monkeypatch):
    """假时钟：asyncio.sleep 只记下要睡多久（> 0 的），不真睡。"""
    slept: list[float] = []
    real = asyncio.sleep

    async def fake(s, *a):
        if s and s > 0:
            slept.append(s)
        await real(0)

    monkeypatch.setattr(asyncio, "sleep", fake)
    return slept


class Counter:
    """每次调用抛同一种错（kind），数调了几次。"""

    def __init__(self, kind: str | None, ok_after: int | None = None):
        self.kind, self.n, self.ok_after = kind, 0, ok_after

    async def __call__(self):
        self.n += 1
        if self.kind is not None and (self.ok_after is None or self.n <= self.ok_after):
            raise LLMError(f"boom {self.kind}", None, self.kind)
        return LLMResult(text="ok")


# ---------- 1. 表驱动：错误类型 × call_retry.on × max ----------
def expect_calls(kind: str, on: tuple[str, ...], mx: int) -> int:
    """期望总调用次数：失败 mx 次重试都用完。"""
    allowed = kind not in NEVER and kind in (on or DEFAULT_ON)
    return 1 + (mx if allowed else 0)


@pytest.mark.parametrize("kind", list(dict.fromkeys(model_errors.KINDS)))
@pytest.mark.parametrize("on", [(), ("timeout", "rate"), ("unknown", "proxy")], ids=["empty", "timeout+rate", "unknown+proxy"])
@pytest.mark.parametrize("mx", [0, 2])
async def test_call_retry_table(kind, on, mx):
    cfg = KindCfg(kind="demo.kind", role="subagent", call_retry=CallRetry(mx, on))
    c = Counter(kind)
    with pytest.raises(LLMError):
        await kind_call.attempts(cfg, c)
    assert c.n == expect_calls(kind, on, mx), (kind, on, mx)


@pytest.mark.parametrize("kind", NEVER)
async def test_never_retry_kinds_even_when_listed_in_on(kind):
    # on 里写了也只调 1 次（on 的值必须在 KINDS 里，所以它们是合法值，只是永远不重试）
    cfg = lk.register(f"demo.never_{kind}", {"call_retry": {"max": 5, "on": [kind, "timeout"]}})
    assert kind in cfg.call_retry.on
    c = Counter(kind)
    with pytest.raises(LLMError):
        await kind_call.attempts(cfg, c)
    assert c.n == 1


async def test_call_retry_max_unset_is_zero_for_every_error():
    assert KindCfg().call_retry == CallRetry() and CallRetry().max == 0
    for kind in model_errors.KINDS:
        c = Counter(kind)
        with pytest.raises(LLMError):
            await kind_call.attempts(KindCfg(kind="demo.kind"), c)
        assert c.n == 1, kind


async def test_call_retry_succeeds_midway_and_backs_off(clock):
    cfg = KindCfg(kind="demo.kind", call_retry=CallRetry(3, ("upstream",), 0.5))
    c = Counter("upstream", ok_after=2)
    assert (await kind_call.attempts(cfg, c)).text == "ok" and c.n == 3 and clock == [0.5, 1.0]


async def test_call_retry_on_drops_unknown_kinds_and_warns_once():
    cfg = lk.register("demo.badon", {"call_retry": {"max": 1, "on": ["timeout", "没这种错"]}})
    assert cfg.call_retry.on == ("timeout",)
    cfg = lk.register("demo.allbad", {"call_retry": {"max": 1, "on": ["没这种错"]}})
    assert cfg.call_retry.on == ()  # 全丢 = 空 = 默认白名单


async def test_non_exception_and_untyped_errors_do_not_retry():
    cfg = KindCfg(kind="demo.kind", call_retry=CallRetry(3))
    assert not kind_call.retryable(cfg, ValueError("没有 kind"))


# ---------- 4. 管线：形状重问 retry，退避只睡一次 ----------
def _wf(app):
    from pam.jobs.pipeline import Workflow, obj

    return Workflow(app, "demo"), obj({"n": {"type": "integer"}})


async def test_pipeline_max0_one_call_no_model_switch(app, fake_llm, clock):
    from pam.jobs.pipeline import StepError

    wf, sc = _wf(app)
    fake_llm.push('{"n": "x"}', "不该被问")
    with pytest.raises(StepError):
        await wf.model("a", role="ideas_writer", task="t", schema=sc, retry=Retry(max=0, backoff_s=3.0))
    assert len(fake_llm.calls) == 1 and clock == []


async def test_pipeline_repair_then_switch_sequence_and_sleeps(app, fake_llm, clock):
    wf, sc = _wf(app)
    app.cfg.fallback = ["fb-model"]
    fake_llm.push('{"n": "x"}', '{"n": "y"}', '{"n": "z"}', '{"n": 5}')
    out = await wf.model("b", role="ideas_writer", task="t", schema=sc, retry=Retry(max=1, backoff_s=3.0, switch_model=True))
    assert out == {"n": 5} and len(fake_llm.calls) == 4
    # 一次调用序列：主模型、主模型带错误重问、回退模型、回退模型带错误重问；换回退模型前不睡，只在两次「重问前」各睡一次
    assert clock == [3.0, 3.0]


async def test_pipeline_no_sleep_before_switching_when_no_repair(app, fake_llm, clock):
    from pam.jobs.pipeline import StepError

    wf, sc = _wf(app)
    app.cfg.fallback = ["fb-model"]
    # max=1、switch_model=False：只在重问前睡一次，之后失败，不换模型、不再睡
    fake_llm.push('{"n": "x"}', '{"n": "y"}', "不该被问")
    with pytest.raises(StepError):
        await wf.model("c", role="ideas_writer", task="t", schema=sc, retry=Retry(max=1, backoff_s=3.0, switch_model=False))
    assert len(fake_llm.calls) == 2 and clock == [3.0]


async def test_pipeline_switches_models_without_sleep(app, fake_llm, clock, monkeypatch):
    wf, schema = _wf(app)
    app.cfg.fallback = ["fb-model"]
    models = []
    real_chat = fake_llm.chat

    async def chat(messages, *, role="chat", model=None, **kw):
        models.append(model)
        return await real_chat(messages, role=role, model=model, **kw)

    def exhausted(messages, role, tools):
        assert clock == [3.0]  # 同一模型内修一次，允许退避
        clock.clear()  # 从主模型最后一次响应起，专门观测切换阶段
        return '{"n": "still invalid"}'

    monkeypatch.setattr(fake_llm, "chat", chat)
    fake_llm.push('{"n": "invalid"}', exhausted, '{"n": 5}')
    result = await wf.model("switch", role="ideas_writer", task="t", schema=schema,
                            retry=Retry(max=1, backoff_s=3.0, switch_model=True))
    assert result == {"n": 5}
    assert models == [None, None, "fb-model"]  # 主模型沿用角色配置，切换才显式指定 model
    assert clock == []  # 切换前没有额外 sleep


# ---------- 5. phone.operator：两个数互不影响 ----------
async def test_phone_operator_two_numbers_are_independent(on, fake_llm, rec, monkeypatch, clock):
    tok = llm_proxy.grant("phone-1", "main", "x.test")
    try:
        orig = fake_llm.chat
        n = {"c": 0}

        async def flaky(messages, *, role="chat", **kw):
            n["c"] += 1
            if n["c"] == 1:
                raise LLMError("上游挂了", 502, "upstream")
            return await orig(messages, role=role, **kw)

        # 只改 retry.max（形状重问）：llm.proxy 那条路的调用次数不变（上游错 → 1 次，直接报错）
        override(on, '[kinds."phone.operator"]\nretry = { max = 4 }\n')
        monkeypatch.setattr(fake_llm, "chat", flaky)
        with pytest.raises(RpcError):
            await proxy_call(on, tok)
        assert n["c"] == 1
        # 再配 call_retry.max：同一条路多调一次
        n["c"] = 0
        override(on, '[kinds."phone.operator"]\nretry = { max = 4 }\ncall_retry = { max = 1, on = ["upstream"] }\n')
        fake_llm.push("好")
        assert (await proxy_call(on, tok))["text"] == "好" and n["c"] == 2
        monkeypatch.setattr(fake_llm, "chat", orig)

        # 退回重问（读 retry）：改 call_retry.max 不影响重问次数；改 retry.max 才影响
        g = SimpleNamespace(session_id="s", calls=0)
        rec.clear()
        override(on, '[kinds."phone.operator"]\nretry = { max = 1 }\ncall_retry = { max = 5 }\n')
        fake_llm.push("没有动作", "没有动作", "没有动作")
        assert await phone_knowledge._reask(on, g, "s", [], '{"action":"look"}', "p", 400, "x") is None
        assert len(rec) == 1
        rec.clear()
        override(on, '[kinds."phone.operator"]\nretry = { max = 2 }\ncall_retry = { max = 0 }\n')
        fake_llm.queue.clear()
        fake_llm.push("没有动作", "没有动作", "没有动作")
        assert await phone_knowledge._reask(on, g, "s", [], '{"action":"look"}', "p", 400, "x") is None
        assert len(rec) == 2
    finally:
        llm_proxy.revoke(tok)


# ---------- 6. parse_with_retry：调用抛错直接抛，解析失败按 retry.max 重问 ----------
async def test_parse_with_retry_call_errors_raise_and_shape_failures_retry():
    seen = []

    async def boom(t):
        seen.append(t)
        raise LLMError("x", None, "timeout")

    with pytest.raises(LLMError):
        await llm_json.parse_with_retry(boom, retry=Retry(max=3))
    assert len(seen) == 1

    replies = ["不是 JSON", "还不是", '{"a": 1}']
    calls = []

    async def shape(t):
        calls.append(t)
        return replies[len(calls) - 1]

    out = await llm_json.parse_with_retry(shape, retry=Retry(max=2))
    assert out.ok and len(calls) == 3
    calls.clear()
    out = await llm_json.parse_with_retry(shape, retry=Retry(max=1))
    assert not out.ok and len(calls) == 2


# ---------- 7. 流式回合：吐了字就不重试 ----------
async def test_streaming_turn_does_not_retry_after_text_was_emitted():
    cfg = KindCfg(kind="demo.kind", call_retry=CallRetry(3, ("upstream",)))
    cur = {"text": ""}
    n = {"c": 0}

    async def call():
        n["c"] += 1
        cur["text"] += "你"
        raise LLMError("断了", None, "upstream")

    with pytest.raises(LLMError):
        await kind_call.attempts(cfg, call, can_retry=lambda: not cur["text"])
    assert n["c"] == 1
    n["c"], cur["text"] = 0, ""

    async def quiet():
        n["c"] += 1
        raise LLMError("断了", None, "upstream")

    with pytest.raises(LLMError):
        await kind_call.attempts(cfg, quiet, can_retry=lambda: not cur["text"])
    assert n["c"] == 4  # 没吐过字：重试用满（1 + 3）


# ---------- 8. 文档类别数标记与 BUILTIN ----------
def test_doc_kinds_marker_matches_builtin():
    doc = (ROOT / "docs" / "design" / "llm-kinds.md").read_text(encoding="utf-8")
    m = re.findall(r"<!-- kinds: (\d+) -->", doc)
    assert len(m) == 1 and int(m[0]) == len(lk.BUILTIN)


# ---------- 9. 旧字段不再出现在源码里 ----------
def test_no_retry_on_left_in_source():
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and n.attr == "on" and isinstance(n.value, ast.Attribute) and n.value.attr == "retry":
                raise AssertionError(f"{path}:{n.lineno} 还在读 retry.on")
            if isinstance(n, ast.Call):
                name = n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", "")
                if name in ("Retry", "Policy"):
                    assert all(k.arg != "on" for k in n.keywords), (path, n.lineno)
    for path in SRC.rglob("*.toml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            assert not re.match(r"\s*retry\s*=\s*\{[^}]*\bon\b", line), path
    assert not hasattr(lk.Retry(), "on") and not hasattr(llm_json.Policy(), "on")
    # 覆盖文件里的旧 retry.on 不识别（按未知字段处理），retry 的其他字段照常
    c = lk.register("demo.oldon", {"retry": {"max": 2, "on": ["timeout"]}})
    assert c.retry.max == 2 and c.call_retry == CallRetry() and "on" not in c.to_dict()["retry"]
