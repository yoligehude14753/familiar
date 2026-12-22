# 后台 JSON 调用（chat_json）：goal.history / goal.grouping 不思考、不设输出上限、单次请求带可配置的超时、上游截断不重问；年报三段使用明确的输出和超时上限。
# 全是假上游（httpx.MockTransport）+ 假模型，不碰真模型。跑：uv run pytest tests/test_background_json_thinking.py
import asyncio
import json
import logging

import httpx
import pytest

from pam.conf import familiar_env

from pam.conf.config import Provider, load_config
from pam.model import llm_json, thinking
from pam.model import llm_kinds as lk
from pam.model.llm import LLMClient, LLMError

from test_llm_kinds import isolated, write_override  # noqa: F401  （夹具：登记表 / 缓存 / 覆盖目录用例间不串）

QWEN = "qwen3.8-flash-next-gyro-gyro-s"  # daheng 本机模型名，命中 trace.toml 的 *qwen3* 规则
MSGS = [{"role": "user", "content": "x"}]


def sse(text: str, finish: str = "stop") -> bytes:
    c = {"model": "m", "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish}]}
    return ("data: " + json.dumps(c) + "\n\ndata: [DONE]\n\n").encode()


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path)
    c.providers = [Provider("p", "http://10.0.0.5:8000/v1", None, ["*"])]
    c.max_retries = 0
    c.fallback = []
    c.probe_ttl_s = 0
    return c


def make(cfg, replies):
    """假上游：按顺序给 (正文, finish_reason)，用完了重复最后一个；返回 (llm, 收到的请求体列表)。"""
    bodies: list[dict] = []

    def handler(req):
        bodies.append(json.loads(req.content))
        text, fin = replies[min(len(bodies) - 1, len(replies) - 1)]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(text, fin))

    return LLMClient(cfg, transport=httpx.MockTransport(handler)), bodies


def wire(b: dict) -> dict:
    return {k: v for k, v in b.items() if k != "messages"}


# ---------- 证据：思考真的随请求发出去了（修之前 goal.history 的请求体里 enable_thinking=true） ----------

def test_tasks_role_default_is_thinking_on_for_qwen3(cfg):
    assert thinking.patch(cfg, QWEN, "tasks", None, provider=cfg.providers[0]) == ({"chat_template_kwargs": {"enable_thinking": True}}, False)
    assert thinking.patch(cfg, QWEN, "tasks", {"type": "json_object"}, provider=cfg.providers[0]) == (None, False)  # 带 response_format 的不归开关管；chat_json 没带


# ---------- (1) 按 kind 关思考，不是整个 tasks 角色 ----------

async def test_goal_history_and_grouping_turn_thinking_off(cfg):
    llm, bodies = make(cfg, [('{"a": 1}', "stop")])
    for kind in ("goal.history", "goal.grouping"):
        assert await llm.chat_json(MSGS, role="tasks", model=QWEN, kind=kind) == {"a": 1}
    assert [b["chat_template_kwargs"]["enable_thinking"] for b in bodies] == [False, False]


async def test_other_tasks_calls_keep_thinking(cfg):
    llm, bodies = make(cfg, [('{"a": 1}', "stop")])
    await llm.chat_json(MSGS, role="tasks", model=QWEN, kind="goal.last_step")  # 同是 tasks + chat_json，没有声明 thinking：照开关
    await llm.chat(MSGS, role="tasks", model=QWEN)  # goal.round / task.schedule 这类整轮对话：照开关
    assert [b["chat_template_kwargs"]["enable_thinking"] for b in bodies] == [True, True]


async def test_thinking_off_overrides_user_switch_and_unknown_model_untouched(cfg):
    cfg.thinking_pref = {"platform": True}
    llm, bodies = make(cfg, [('{"a": 1}', "stop")])
    await llm.chat_json(MSGS, role="tasks", model="plain-model", kind="goal.history")  # 认不出怎么关的模型：请求不加思考字段
    assert "chat_template_kwargs" not in bodies[0] and "enable_thinking" not in bodies[0]


def test_thinking_field_validation(isolated):  # noqa: F811
    write_override(isolated, '[kinds."goal.last_step"]\nthinking = "off"\napply_params = true\n[kinds."goal.round"]\nthinking = "maybe"\napply_params = "yes"\n')
    assert lk.kind_cfg(None, "goal.last_step").thinking == "off" and lk.kind_cfg(None, "goal.last_step").apply_params is True
    r = lk.kind_cfg(None, "goal.round")
    assert (r.thinking, r.apply_params) == ("", False)  # 不合法只忽略这个字段
    codes = {(e["kind"], e["field"], e["code"]) for e in lk.check_text(isolated.joinpath("policies/llm_kinds.toml").read_text(encoding="utf-8"))["field_errors"]}
    assert {("goal.round", "thinking", "bad_value"), ("goal.round", "apply_params", "bad_type")} <= codes


# ---------- (2) 参数 opt-in：没开的 kind 请求体和以前完全一样 ----------

def test_only_registered_background_and_annual_kinds_opt_in():
    on = {k for k in lk.BUILTIN if lk.kind_cfg(None, k).apply_params or lk.kind_cfg(None, k).thinking}
    goals = {"goal.grouping", "goal.history"}
    annual = {"annual_report.angles", "annual_report.semantics", "annual_report.themes"}
    assert on == goals | annual
    for k in on:
        c = lk.kind_cfg(None, k)
        assert (c.thinking, c.apply_params) == ("off", True), k
        assert (c.params.max_tokens, c.params.timeout_s) == ((2048, 45.0) if k in annual else (None, None)), k


async def test_kind_without_opt_in_sends_exactly_the_old_body(cfg, isolated):  # noqa: F811
    # 就算给它配了 temperature / max_tokens / timeout_s（很多 kind 配着却从来没生效过），没开 apply_params 就不能带
    write_override(isolated, '[kinds."goal.last_step"]\nparams = { temperature = 0.2, max_tokens = 777, timeout_s = 5 }\n')
    assert lk.kind_cfg(None, "goal.last_step").params.max_tokens == 777
    llm, bodies = make(cfg, [('{"a": 1}', "stop")])
    await llm.chat_json(MSGS, role="tasks", model=QWEN, kind="goal.last_step")
    await llm.chat_json(MSGS, role="tasks", model=QWEN)  # 不带 kind：更是
    assert wire(bodies[0]) == wire(bodies[1]) == {"model": QWEN, "stream": True, "chat_template_kwargs": {"enable_thinking": True}}  # 修改前的请求体（逐字段）
    assert bodies[0]["messages"] == bodies[1]["messages"]


async def test_every_non_opted_kind_json_kwargs_empty():
    for k in lk.BUILTIN:
        c = lk.kind_cfg(None, k)
        if not c.apply_params and not c.thinking:
            assert c.json_kwargs() == {}, k
    assert lk.kind_cfg(None, "goal.history").json_kwargs() == {"think_off": True, "timeout_s": 600.0}


async def test_background_json_has_no_output_limit(cfg):
    llm, bodies = make(cfg, [('{"a": 1}', "stop")])
    await llm.chat_json(MSGS, role="tasks", model=QWEN, kind="goal.history")
    assert "max_tokens" not in bodies[0] and "temperature" not in bodies[0]


async def test_override_can_still_set_max_tokens(cfg, isolated):  # noqa: F811
    write_override(isolated, '[kinds."goal.history"]\nparams = { max_tokens = 4321 }\n')
    llm, bodies = make(cfg, [('{"a": 1}', "stop")])
    await llm.chat_json(MSGS, role="tasks", model=QWEN, kind="goal.history")
    assert bodies[0]["max_tokens"] == 4321


async def test_apply_params_timeout(cfg, isolated):  # noqa: F811
    write_override(isolated, '[kinds."goal.history"]\nparams = { timeout_s = 1 }\n')

    async def slow(req):
        await asyncio.sleep(5)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse("{}"))

    llm = LLMClient(cfg, transport=httpx.MockTransport(slow))
    t0 = asyncio.get_running_loop().time()
    with pytest.raises((LLMError, TimeoutError)):
        await llm.chat_json(MSGS, role="tasks", model=QWEN, kind="goal.history")
    assert asyncio.get_running_loop().time() - t0 < 4  # 1 秒就收，不等 total_timeout_s（默认几百秒）


# ---------- (3) 上游自己把输出截断了：我们不设上限、不重发；半截 JSON 抛 JsonTruncated，不重问、记计数 ----------

async def test_upstream_truncation_raises_without_reasking(cfg, caplog):
    llm_json.COUNTS.clear()
    llm, bodies = make(cfg, [('{"a": ', "length")])
    with caplog.at_level(logging.WARNING, logger="pam.llm_json"):
        with pytest.raises(llm_json.JsonTruncated):
            await llm.chat_json(MSGS, role="tasks", model=QWEN, kind="goal.history")
    assert len(bodies) == 1 and not any("max_tokens" in b for b in bodies)  # 不重问、不加上限重发
    assert llm_json.COUNTS[("goal.history", "truncated")] == 1 and "输出被上游截断" in caplog.text


async def test_length_finish_but_complete_json_is_used(cfg):
    llm, bodies = make(cfg, [('{"a": 1}', "length")])
    assert await llm.chat_json(MSGS, role="tasks", model=QWEN, kind="goal.history") == {"a": 1}


async def test_truncated_reply_of_unopted_kind_behaves_as_before(cfg):
    llm, bodies = make(cfg, [('{"a": ', "length")])  # 没开：照旧走解析失败 → 带错误重问一次 → ValueError
    with pytest.raises(ValueError) as e:
        await llm.chat_json(MSGS, role="tasks", model=QWEN, kind="goal.last_step")
    assert not isinstance(e.value, llm_json.JsonTruncated) and len(bodies) == 2 and not any("max_tokens" in b for b in bodies)


# ---------- (4) 关思考后的输出形态：只测代码路径（假上游）；真模型上的 JSON 质量「未实测，需要在 Strata 上小量验证」 ----------

async def test_off_thinking_reply_shapes_still_parse(cfg):
    for text in ('```json\n{"a": 1}\n```', '好的，结果如下：{"a": 1}', '<think>先想想</think>{"a": 1}'):
        llm, bodies = make(cfg, [(text, "stop")])
        assert await llm.chat_json(MSGS, role="tasks", model=QWEN, kind="goal.history") == {"a": 1}, text
        assert len(bodies) == 1


async def test_off_thinking_non_json_reply_gets_one_reask_with_feedback(cfg):
    llm, bodies = make(cfg, [("我觉得没有要补的。", "stop"), ('{"a": 1}', "stop")])
    assert await llm.chat_json(MSGS, role="tasks", model=QWEN, kind="goal.history") == {"a": 1}
    assert len(bodies) == 2 and "我觉得没有要补的" in json.dumps(bodies[1]["messages"], ensure_ascii=False)
    assert all(b["chat_template_kwargs"]["enable_thinking"] is False and "max_tokens" not in b for b in bodies)


# ---------- 超时是配置项（PAM_BG_JSON_TIMEOUT_S），默认足够大 ----------

async def test_timeout_is_configurable(cfg):
    familiar_env.update(cfg.data_dir, {"PAM_BG_JSON_TIMEOUT_S": "90"})
    assert lk.kind_cfg(None, "goal.history").json_kwargs(cfg.data_dir)["timeout_s"] == 90.0
    familiar_env.update(cfg.data_dir, {"PAM_BG_JSON_TIMEOUT_S": "bad"})  # 写坏了用默认
    assert lk.kind_cfg(None, "goal.history").json_kwargs(cfg.data_dir)["timeout_s"] == 600.0


# ---------- 关不了思考的模型：请求体和不关思考的改前一样，不多不少（不设输出上限，思考吃不掉我们给的额度） ----------

async def test_model_without_off_field_keeps_body(cfg):
    unknown = "mystery-model-9"
    assert thinking.off(cfg, unknown, provider=cfg.providers[0]) is None  # 认不出怎么关
    llm, bodies = make(cfg, [('{"a": 1}', "stop")])
    llm2, plain = make(cfg, [('{"a": 1}', "stop")])
    await llm.chat_json(MSGS, role="tasks", model=unknown, kind="goal.history")
    await llm2.chat_json(MSGS, role="tasks", model=unknown)  # 不带 kind：改前的请求
    assert wire(bodies[0]) == wire(plain[0])
    assert "chat_template_kwargs" not in bodies[0] and "enable_thinking" not in bodies[0] and "max_tokens" not in bodies[0]


async def test_rule_with_on_but_no_off_is_left_alone(cfg, monkeypatch):
    monkeypatch.setattr(thinking, "resolve", lambda c, m, *, provider: {"label": "x", "on": {"reasoning_effort": "high"}, "off": None, "echo": False})
    assert thinking.off(cfg, "mystery-model-9", provider=cfg.providers[0]) is None
    llm, bodies = make(cfg, [('{"a": 1}', "stop")])
    await llm.chat_json(MSGS, role="tasks", model="mystery-model-9", kind="goal.history")
    assert "reasoning_effort" not in bodies[0] and "chat_template_kwargs" not in bodies[0] and "max_tokens" not in bodies[0]
