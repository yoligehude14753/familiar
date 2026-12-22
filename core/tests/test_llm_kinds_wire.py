# 全仓「模型调用必须带调用类别」的守卫 + 各条线接入后的行为用例（合并自 test_llm_kinds_wire_general / _proactive / _phone）。
# 下面第一段起是原 W3：非主动、非手机的调用点接入 LLM 任务配置层（docs/design/llm-kinds.md §6）。只做确定性的——模型调用全是假的，不连网、不调真模型。
# 证明三件事：① 调用点取了 kind 配置（kind_cfg 取过它，测试里数）；② 参数（model / temperature / max_tokens / 超时 / 重试 / 工具白名单）来自配置，默认值 = 现状；③ 改 llm_kinds.toml 下一次就生效。
# 跑：ops/release/tools/remote_test.sh core（REMOTE_PYTEST_FILES="tests/test_llm_kinds_wire.py"），测试只在 daheng 上跑。
from __future__ import annotations

from pam.phone.phone_knowledge import NO_CONSTRAINTS

from pam.base.respath import pkg_file
import ast
import asyncio
import importlib
import inspect
import json
import logging
import os
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import finish, tool_call
from pam.datalife import cascade
from pam.model import kind_call, llm_kinds as lk
from pam.phone import llm_proxy, phone_knowledge, phone_pay, phone_use, phone_vision
from pam.model import vision_route
from pam.model.llm import LLMError, LLMResult
from pam.model.llm_kinds import CallRetry, KindCfg, Params, Retry
from pam.jobs.pipeline import StepError, Workflow
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from test_model_sources import KEY_A, KEY_B, _rpc, add, mapp, server  # noqa: F401  （夹具）
from test_engine_selftest import engine, ms  # noqa: F401  （夹具）
from test_coldstart import ready  # noqa: F401  （夹具）
from test_task_steer import mk, on  # noqa: F401  （夹具）
from test_phone_vision import IMG, Conn, _avail, _run, step_params  # noqa: F401
from test_browser_specialists import mgr, worker  # noqa: F401  （夹具）
from test_ingest_images import see  # noqa: F401  （夹具）
from pam.initiative import proactive_ledger as ledger
from pam.initiative import proactive_settings as ps

SRC = Path(pkg_file("llm_kinds")).parent


class _Counting(dict):
    """kind_cfg 每取一次登记表就记一次（原来 llm.kinds.list 的内存命中计数 hits 在 M38 删了，这个只在测试里数，不进产品代码）。"""

    taken: dict[str, int] = {}

    def get(self, key, default=None):
        _Counting.taken[key] = _Counting.taken.get(key, 0) + 1
        return super().get(key, default)


if not isinstance(lk._defaults, _Counting):
    lk._defaults = _Counting(lk._defaults)


def hits() -> dict[str, int]:
    return {k: _Counting.taken.get(k, 0) for k in lk.registered()}


def override(app, text: str) -> None:
    """写运行时覆盖文件（<data_dir>/design/policies/llm_kinds.toml），mtime 保证往前走；下一次 kind_cfg 就是新值，不重启。"""
    o = app.cfg.data_dir / "design" / "policies" / "llm_kinds.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text(text, encoding="utf-8")
    st = o.stat()
    # 热加载按 (mtime_ns, size) 判断文件改没改：同一文件里连写两份等长的内容、又落在同一个文件系统时钟刻度里，缓存就认成没改（daheng 偶发红）。
    # 所以 mtime 用单调递增的序号，不靠写入时刻：每次覆盖一定和上一次不同。
    override.n = getattr(override, "n", 0) + 1
    os.utime(o, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000 + override.n * 1_000_000_000))


def test_override_twice_with_same_size_text_is_always_seen(app):
    """override 连着写两份等长内容，缓存按 (mtime_ns, size) 判断：不保证 mtime 递增就会认成没改（旧写法在 daheng 偶发红）。"""
    for i in range(60):
        mx = 1 + i % 2  # max = 1 / max = 2：每次等长、写入间隔远小于文件系统时钟刻度
        override(app, f'[kinds."phone.operator"]\nretry = {{ max = {mx} }}\n')
        assert lk.kind_cfg(app, "phone.operator").retry.max == mx, i


@pytest.fixture
def rec(fake_llm, monkeypatch):
    """记下每次 llm.chat 实际收到的 role 和（传了才有的）model / temperature / max_tokens / tools。"""
    seen: list[dict] = []
    orig = fake_llm.chat

    async def chat(messages, *, role="chat", **kw):
        seen.append({"role": role, **kw})
        return await orig(messages, role=role, **kw)

    monkeypatch.setattr(fake_llm, "chat", chat)
    return seen


# ---------- ① 静态：每个 wf.model 调用点都带登记过的 llm_kind，role 和登记的一致 ----------
SKIP = ("proactive", "phone_")  # 别人接入：proactive*.py / phone_*.py（agent.py 里没有 wf.model）
WF_FILES = ["mem/alignment", "mem/quiet_moment", "tasking/task_done", "feeds/feed_gen", "feeds/feed", "feeds/feed_stream", "mem/memory_review", "mem/memory", "mem/relationships", "mem/memory_portrait",
            "tools/skills/skill_audit", "datalife/coldstart", "tasking/goals_bookkeeping", "feeds/ideas", "mem/studying", "ingest/images", "ingest/summarize"]


def wf_calls(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "model" and isinstance(n.func.value, ast.Name) and n.func.value.id == "wf":
            yield n


def role_const(mod, name: str) -> str:
    """role=ROLE 这种写法：先看模块里有没有，没有就按 import 找（ingest/images.py 的 ROLE 是从 summarize 取的）。"""
    if hasattr(mod, name):
        return getattr(mod, name)
    return getattr(importlib.import_module("pam.ingest.summarize"), name)


def test_every_in_scope_wf_model_call_site_names_a_registered_kind_with_the_same_role():
    total = 0
    for name in WF_FILES:
        mod = importlib.import_module("pam." + name.replace("/", "."))
        for call in wf_calls(SRC / f"{name}.py"):
            kw = {k.arg: k.value for k in call.keywords}
            where = f"{name}.py:{call.lineno}"
            assert "llm_kind" in kw and isinstance(kw["llm_kind"], ast.Constant), f"{where} 没有 llm_kind"
            kind = kw["llm_kind"].value
            assert kind in lk.BUILTIN, f"{where}：kind {kind} 没登记"
            role = kw["role"].value if isinstance(kw["role"], ast.Constant) else role_const(mod, kw["role"].id)
            assert lk.BUILTIN[kind]["role"] == role, f"{where}：调用点 role={role}，kind {kind} 登记的 role={lk.BUILTIN[kind]['role']}"
            total += 1
    assert total == 60  # 审计表：68 个 wf.model 里扣掉 proactive*.py 的 10 个，再加夜间学习简报推送的 study_push 1 个、统一媒体识别看图（ingest/images.recognize）1 个


def test_no_in_scope_wf_model_call_is_left_without_a_kind():
    """整个 pam 包里：除 proactive*.py / phone_*.py（别人接入）外，没有不带 llm_kind 的 wf.model 调用。"""
    left = []
    for p in SRC.rglob("*.py"):
        if p.name.startswith(SKIP) or p.name == "jobs/pipeline.py":
            continue
        left += [f"{p.relative_to(SRC)}:{c.lineno}" for c in wf_calls(p) if "llm_kind" not in {k.arg for k in c.keywords}]
    assert left == []


def test_new_kinds_are_registered_and_packaged_in_toml():
    for k in ("memory.consolidate", "memory.portrait", "memory.embed", "source.test", "engine.probe"):
        assert k in lk.registered() and lk.BUILTIN[k]["role"]
    assert lk.kind_cfg(None, "source.test").params.max_tokens == 400  # 旧常量 max_tokens=400 搬到了登记的默认值


# ---------- kind_call：超时 / 重试 / 参数合并 ----------
class StubLLM:
    def __init__(self, outcomes):
        self.outcomes, self.calls = list(outcomes), []

    async def chat(self, messages, **kw):
        self.calls.append(kw)
        o = self.outcomes.pop(0) if self.outcomes else LLMResult(text="ok")
        if isinstance(o, BaseException):
            raise o
        if o == "hang":
            await asyncio.Event().wait()  # 一直挂着（不用 sleep：下面的用例会把 asyncio.sleep 换成假的）
        return o if isinstance(o, LLMResult) else LLMResult(text="ok")


def cfgof(**kw) -> KindCfg:
    return KindCfg(kind="demo.kind", role=kw.pop("role", "subagent"), **kw)


async def test_kind_call_merges_params_and_role_and_explicit_model_wins():
    llm = StubLLM([])
    cfg = cfgof(model="m-cfg", params=Params(temperature=0.3, max_tokens=50))
    await kind_call.chat(llm, cfg, [], role="chat", fallback=False, temperature=0.9)
    assert llm.calls[-1] == {"role": "subagent", "fallback": False, "temperature": 0.3, "max_tokens": 50, "model": "m-cfg"}  # 配置盖过调用点的数；role 以登记为准（由 llm.chat 的 role= 传）
    await kind_call.chat(llm, cfg, [], role="chat", model="m-site")
    assert llm.calls[-1]["model"] == "m-site"  # 调用点显式挑的模型比 kind 配置的 model 优先
    await kind_call.chat(llm, cfgof(), [], role="chat")
    assert llm.calls[-1] == {"role": "subagent"}  # 全空 = 什么都不额外传（role 以登记为准）


async def test_kind_call_timeout_retry_backoff_and_on(monkeypatch):
    slept = []
    real_sleep = asyncio.sleep

    async def fake_sleep(s, *a):
        slept.append(s)
        await real_sleep(0)

    monkeypatch.setattr(kind_call.asyncio, "sleep", fake_sleep)
    # 超时：抛 LLMError(kind=timeout)，和传输层超时同一种错
    with pytest.raises(LLMError) as ei:
        await kind_call.chat(StubLLM(["hang"]), cfgof(params=Params(timeout_s=0.05)), [], role="x")
    assert ei.value.kind == "timeout"
    # 重试：max=2 → 最多 3 次；backoff 0.5 秒起、每次翻倍；中途成功就停
    llm = StubLLM([LLMError("x", 500), LLMError("x", 500)])
    r = await kind_call.chat(llm, cfgof(call_retry=CallRetry(max=2, backoff_s=0.5)), [], role="x")
    assert r.text == "ok" and len(llm.calls) == 3 and slept == [0.5, 1.0]
    # 默认（call_retry.max = 0）= 不重试，同现状
    llm = StubLLM([LLMError("x", 500)])
    with pytest.raises(LLMError):
        await kind_call.chat(llm, cfgof(), [], role="x")
    assert len(llm.calls) == 1
    # call_retry.on 非空：只重试名单里的错误类型
    llm = StubLLM([LLMError("x", 401)])
    with pytest.raises(LLMError):
        await kind_call.chat(llm, cfgof(call_retry=CallRetry(max=3, on=("timeout", "rate"))), [], role="x")
    assert len(llm.calls) == 1
    llm = StubLLM([LLMError("slow", None, "timeout")])
    assert (await kind_call.chat(llm, cfgof(call_retry=CallRetry(max=3, on=("timeout", "rate"))), [], role="x")).text == "ok" and len(llm.calls) == 2


# ---------- ② 管线（wf.model 的 58 个调用点共用这一处）----------
SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}


async def run_step(app, role="ideas_writer", **kw):
    wf = Workflow(app, "ideas", trigger="manual")
    return await wf.model("plan", role=role, schema=SCHEMA, task="做一步", **kw)


async def test_pipeline_step_takes_kind_cfg_defaults_equal_today_and_override_applies(app, fake_llm, rec):
    fake_llm.responder = lambda m, r, t: finish(x="好")
    before = hits()["ideas.write"]
    assert (await run_step(app, llm_kind="ideas.write")) == {"x": "好"}
    assert hits()["ideas.write"] == before + 1  # llm.kinds.list 里这个 kind 被取了
    assert rec[-1]["role"] == "ideas_writer" and not ({"model", "temperature", "max_tokens"} & set(rec[-1]))  # 默认值 = 现状：什么都不额外传
    # 不给 llm_kind = 原样（别人没接的调用点不受影响）
    n = hits()["ideas.write"]
    await run_step(app)
    assert hits()["ideas.write"] == n
    # 改配置立即生效：model / temperature / max_tokens
    override(app, '[kinds."ideas.write"]\nmodel = "m-x"\nparams = { temperature = 0.3, max_tokens = 77 }\n')
    await run_step(app, llm_kind="ideas.write")
    assert rec[-1]["model"] == "m-x" and rec[-1]["temperature"] == 0.3 and rec[-1]["max_tokens"] == 77 and rec[-1]["role"] == "ideas_writer"
    override(app, '[kinds."ideas.write"]\nparams = { max_tokens = 5 }\n')
    await run_step(app, llm_kind="ideas.write")
    assert rec[-1]["max_tokens"] == 5 and "model" not in rec[-1] and "temperature" not in rec[-1]


async def test_pipeline_retry_cfg_replaces_the_hardcoded_one_redo_with_fallback(app, fake_llm, rec):
    fake_llm.responder = lambda m, r, t: "不是 JSON"
    app.cfg.fallback = ["fb-model"]
    with pytest.raises(StepError):
        await run_step(app, "ideas_judge", llm_kind="ideas.judge")
    default_calls = len(rec)  # 现状：首次（含一次修复）+ 换回退模型重做 1 次（含一次修复）= 4
    assert default_calls == 4 and rec[-1]["model"] == "fb-model" and rec[-1]["temperature"] == app.cfg.retry_temperature
    rec.clear()
    override(app, '[kinds."ideas.judge"]\nretry = { max = 0 }\n')
    with pytest.raises(StepError):
        await run_step(app, "ideas_judge", llm_kind="ideas.judge")
    assert len(rec) == 1 and all("model" not in c for c in rec)  # max=0：不带错误重问，也不换回退模型
    rec.clear()
    override(app, '[kinds."ideas.judge"]\nretry = { max = 2 }\n')
    with pytest.raises(StepError):
        await run_step(app, "ideas_judge", llm_kind="ideas.judge")
    assert len(rec) == 6  # 同一个模型修 2 次（共 3 次）+ 换回退模型再来一遍（共 3 次）：max 在 pipeline 里和别处是同一个意思


async def test_pipeline_timeout_and_allowed_tools_from_cfg(app, fake_llm, rec):
    from conftest import schema_names

    fake_llm.responder = lambda m, r, t: finish(x="好")
    tools = ["file.read", "context.fetch"]
    await run_step(app, llm_kind="ideas.write", tools=tools)
    assert {"file.read", "context.fetch"} <= schema_names(fake_llm.calls[-1]["tools"])  # 默认不收窄
    override(app, '[kinds."ideas.write"]\nallowed_tools = ["file.read"]\n')
    await run_step(app, llm_kind="ideas.write", tools=tools)
    names = schema_names(fake_llm.calls[-1]["tools"])
    assert "file.read" in names and "context.fetch" not in names  # 白名单只收窄、不加调用点没给的
    override(app, '[kinds."ideas.write"]\nallowed_tools = []\nparams = { timeout_s = 0.05 }\n')

    async def slow(messages):
        await asyncio.sleep(5)

    fake_llm.hook = slow
    with pytest.raises(LLMError) as ei:
        await run_step(app, llm_kind="ideas.write", tools=tools)
    assert ei.value.kind == "timeout"
    assert not any(c.get("tools") and "file.read" in schema_names(c["tools"]) for c in fake_llm.calls[-1:])  # [] = 一个研究工具都不给


# ---------- ③ 真实路径：现有测试走到的调用点，kind 都被取了 ----------
def mark_of(fn):
    return getattr(fn, "pytestmark", [])


def case(mod: str, name: str, kinds: list[str], *, marks=(), mods=(), kw=None):
    fn = getattr(importlib.import_module(mod), name)
    return pytest.param(fn, kinds, mods, kw or {}, id=f"{name}", marks=[*mark_of(fn), *marks])


CASES = [
    case("test_pipelines", "test_feed_generate_interact_discuss", ["feed.write", "feed.judge"]),
    case("test_pipelines", "test_ideas_lanes_judge_dedup_reactions", ["ideas.write", "ideas.judge"]),
    case("test_goals_bookkeeping", "test_tracking_create_gated_and_pulse_closes_only_tracking", ["goal.bookkeeping"]),
    case("test_self_improvement", "test_alignment_window_lookback_reactions_and_repair", ["alignment.write", "alignment.judge"]),
    case("test_self_improvement", "test_quiet_moment_gate_lessons_and_limits", ["alignment.write"]),
    case("test_self_improvement", "test_studying_user_goals_only_valid_until_byline_and_leads", ["studying.write", "studying.judge"]),
    case("test_relationships", "test_reconcile_problems_go_into_the_one_repair", ["relationships.write", "relationships.judge"], mods=("relationships",)),
    case("test_memory_review", "test_idle_review_merges_supports_and_demotes", ["memory.judge"]),
    case("test_memory_review", "test_portrait_sentences_trace_back_to_entries", ["memory.portrait"]),
    case("test_coldstart", "test_answers_written_as_user_said", ["memory.digest"]),
    case("test_fix0394_memory_truth", "test_mc1_consolidate_drops_claim_only_assistant_said", ["memory.digest", "memory.consolidate", "memory.judge"]),
    case("test_agent", "test_compaction", ["chat.compaction", "memory.flush"]),
    case("test_delete_cascade", "test_model_picks_which_memories_to_forget", ["memory.forget_judge"]),
    case("test_ingest_summarize", "test_written_fields", ["ingest.summarize"]),
    case("test_ingest_images", "test_image_goes_to_model_and_only_user_facts_are_kept", ["ingest.image"]),
    case("test_diary", "test_run_writes_today_and_backfills", ["diary.write"], marks=[pytest.mark.cfg(modules={"diaries": True})]),
]


@pytest.mark.parametrize("fn,kinds,mods,kw", CASES)
async def test_existing_call_paths_take_their_kind_cfg(fn, kinds, mods, kw, request):
    """真路径：直接跑现有用例（同样的夹具、同样的假模型），前后对比 llm.kinds.list 的被取次数——没接上的调用点 hits 不会涨。"""
    args = {n: request.getfixturevalue(n) for n in inspect.signature(fn).parameters if n not in kw}
    for m in mods:
        args["app"].modules.set(m, True)
    before = hits()
    r = fn(**args, **kw)
    if inspect.isawaitable(r):
        await r
    after = hits()
    assert [k for k in kinds if after[k] <= before[k]] == [], f"没取到配置的 kind：{[k for k in kinds if after[k] <= before[k]]}"
    assert not [u for u in lk.list_kinds()["unknown_asked"] if u["kind"] in kinds]  # 没有把名字写错的


# ---------- 直连调用点：参数来自配置，默认 = 现状，改配置生效 ----------
@pytest.mark.cfg(modules={"diaries": True})
async def test_diary_write_temperature_comes_from_cfg(app, fake_llm, rec):
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    before = hits()["diary.write"]
    await app.diary.gen.complete(msgs)
    assert rec[-1] == {"role": "diary_writer", "temperature": 0.7} and hits()["diary.write"] == before + 1  # 旧常量 0.7 去了 llm_kinds 的登记
    override(app, '[kinds."diary.write"]\nparams = { temperature = 0.2, max_tokens = 400 }\n')
    await app.diary.gen.complete(msgs)
    assert rec[-1] == {"role": "diary_writer", "temperature": 0.2, "max_tokens": 400}


async def test_cascade_forget_judge_params_come_from_cfg(app, fake_llm, rec, monkeypatch):
    monkeypatch.setattr(cascade, "apply_forget", lambda app, snap, picked: picked)
    fake_llm.responder = lambda m, r, t: json.dumps({"forget": [1], "people": []})
    snap = {"text": "我在面试", "claims": [{"text": "他在面试"}], "people": []}
    before = hits()["memory.forget_judge"]
    assert await cascade.judge_forget(app, snap) == {"forget": [1], "people": []}
    assert rec[-1] == {"role": "memory_judge", "temperature": 0.1, "max_tokens": 800} and hits()["memory.forget_judge"] == before + 1  # 旧常量 0.1 / 800
    override(app, '[kinds."memory.forget_judge"]\nmodel = "m-j"\nparams = { temperature = 0, max_tokens = 123 }\n')
    await cascade.judge_forget(app, snap)
    assert rec[-1] == {"role": "memory_judge", "temperature": 0.0, "max_tokens": 123, "model": "m-j"}


async def test_app_knowledge_draft_max_tokens_comes_from_cfg(app, fake_llm, rec):
    from pam.phone import app_knowledge as ak

    async def draft():
        fake_llm.push("NONE")
        return await ak.draft(app, entry=ak.store().by_name("xiaohongshu"), package="com.xingin.xhs", kind=ak.DONE, goal="存一条草稿", said="存好了",
                              steps=[{"act": "点 「+」", "effect": "done"}], current=None, run_id="prun1")

    before = hits()["phone.app_notes"]
    await draft()
    assert rec[-1] == {"role": "subagent", "max_tokens": 1200, "think": False} and hits()["phone.app_notes"] == before + 1  # 旧常量 1200；起草笔记不跟思考开关（D-03）
    override(app, '[kinds."phone.app_notes"]\nparams = { max_tokens = 64, temperature = 0.4 }\n')
    await draft()
    assert rec[-1] == {"role": "subagent", "max_tokens": 64, "temperature": 0.4, "think": False}


async def test_compaction_override_applies(app, fake_llm, rec, monkeypatch):
    """压缩摘要（agent.py）：配置里指定了 model / max_tokens，压缩那一次就带上（默认什么都不传见上面真路径用例）。"""
    from test_agent import test_compaction

    override(app, '[kinds."chat.compaction"]\nmodel = "m-c"\nparams = { max_tokens = 300 }\n')
    await test_compaction(app, fake_llm, monkeypatch)
    comp = [c for c in rec if c["role"] == "compaction"]
    assert comp and all(c.get("model") == "m-c" and c.get("max_tokens") == 300 for c in comp)


async def test_vision_describe_params_come_from_cfg_and_model_override(mapp, server):
    from test_vision_route import IMG, MSGS, only  # noqa: F401

    vision_route._DESC.clear()
    vision_route._LEARNED.clear()
    vision_route._CAPS.clear()
    server.mode["t"] = "noimg"
    t = (await add(mapp, server, "t", KEY_A))["id"]
    v = (await add(mapp, server, "v", KEY_B))["id"]
    await only(mapp, t, v)
    server.calls.clear()
    before = hits()["phone.vision_look"]
    await mapp.llm.chat(MSGS, role="chat")
    look = [b for p, b in server.calls if p == "v"]
    assert hits()["phone.vision_look"] == before + 1
    assert look and look[0]["max_tokens"] == 1500 and look[0]["temperature"] == 0.1  # 旧常量 1500 / 0.1（原先借 phone_vision.LOOK_MAX_TOKENS）
    vision_route._DESC.clear()
    override(mapp, '[kinds."phone.vision_look"]\nparams = { temperature = 0.5, max_tokens = 321 }\n')
    server.calls.clear()
    await mapp.llm.chat(MSGS, role="chat")
    look = [b for p, b in server.calls if p == "v"]
    assert look and look[0]["max_tokens"] == 321 and look[0]["temperature"] == 0.5


# ---------- 绕过模型门的三处，改走模型门 ----------
def embed_prov():
    from pam.conf.config import Provider

    return Provider(name="embed-prov", base_url="http://embed.invalid/v1", token_file=None, models=["emb-1", "emb-2"], user=True)


async def test_memory_embed_goes_through_model_gate_with_cfg(app, monkeypatch):
    seen = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"data": [{"embedding": [1.0, 0.0]}, {"embedding": [0.0, 1.0]}]}

    class Client:
        async def post(self, url, json=None, headers=None):
            seen["url"], seen["body"] = url, json
            return Resp()

    from pam.model import model_gate

    monkeypatch.setattr(app.llm, "gate", model_gate.ModelGate(), raising=False)  # app 用的是 FakeLLM，没有门；换一个真的，看 _embed 有没有走它
    gate_calls = []
    real_run = app.llm.gate.run

    async def run(prov, call, **kw):
        gate_calls.append((prov.name, kw))
        return await real_run(prov, call, **kw)

    monkeypatch.setattr(app.llm.gate, "run", run)
    monkeypatch.setattr(app.llm, "embeddings", lambda prov, model, texts: Client().post(f"{prov.base_url}/embeddings", json={"model": model, "input": texts}), raising=False)
    monkeypatch.setattr(app.cfg, "providers_for", lambda model: [embed_prov()])
    from pam.mem import memory as memory_mod

    base = memory_mod.pol

    monkeypatch.setattr(memory_mod, "pol", lambda k, d=None: "emb-1" if k == "dedup.embed_model" else base(k, d))
    before = hits()["memory.embed"]
    assert await app.memory._embed(["a", "b"]) == [[1.0, 0.0], [0.0, 1.0]]
    assert hits()["memory.embed"] == before + 1
    assert gate_calls and gate_calls[0][0] == "embed-prov" and seen["body"]["model"] == "emb-1"  # 过了模型门（以前直接 post，门里看不见）
    # 配置里的 model 盖过 policies/memory.toml 的 dedup.embed_model
    override(app, '[kinds."memory.embed"]\nmodel = "emb-2"\n')
    await app.memory._embed(["a", "b"])
    assert seen["body"]["model"] == "emb-2"
    # 两边都没配 = 不调（同现状）
    override(app, '[kinds."memory.embed"]\nmodel = ""\n')
    monkeypatch.setattr(memory_mod, "pol", lambda k, d=None: "" if k == "dedup.embed_model" else base(k, d))
    n = len(gate_calls)
    assert await app.memory._embed(["a"]) is None and len(gate_calls) == n
    # 整轮来源都没成 = None（同现状）；call_retry.max 非空时按配置再试
    monkeypatch.setattr(memory_mod, "pol", lambda k, d=None: "emb-1" if k == "dedup.embed_model" else base(k, d))
    Resp.status_code = 500
    override(app, '[kinds."memory.embed"]\ncall_retry = { max = 2, on = ["unknown"] }\n')  # memory.py 抛的 LLMError("embedding 没有来源成功") 没带类型 = unknown，不在默认白名单里，要显式写进 on
    n = len(gate_calls)
    assert await app.memory._embed(["a"]) is None and len(gate_calls) == n + 3


async def test_models_test_goes_through_the_main_gate_and_takes_source_test_and_engine_probe_cfg(ms, engine, monkeypatch):
    from pam.model import engine_probe

    app = ms.app
    runs = []
    real_run = app.llm.gate.run

    async def run(prov, call, **kw):
        runs.append((prov.name, kw.get("prio")))
        return await real_run(prov, call, **kw)

    monkeypatch.setattr(app.llm.gate, "run", run)
    streams = []
    real_raw = engine_probe._cancel_stream_raw

    async def raw(p, body, wait):
        streams.append(p.timeout_s)
        return await real_raw(p, body, wait)

    monkeypatch.setattr(engine_probe, "_cancel_stream_raw", raw)
    b = hits()
    r = await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    assert r["ok"]
    a = hits()
    assert a["source.test"] == b["source.test"] + 1 and a["engine.probe"] == b["engine.probe"] + 1
    # 每一个发给引擎的 /chat/completions 请求（含直连的 tool call 取消流）都过了主门，且都在「test」后端上
    assert len(runs) == len(engine.calls) and all(n.startswith("test#") for n, _ in runs)
    assert streams == [None]  # engine.probe 默认 timeout_s 空 = 现状（等 tool call 的时间 + 15 s）
    assert "test" not in app.llm.gate.lanes  # 测完摘掉这个临时后端，退避 / 降档记录不留给下一次
    first = engine.calls[0]
    assert first["max_tokens"] == 400  # 旧常量 max_tokens=400（四项基本请求）
    # 改配置生效：基本请求的 max_tokens、直连流的超时
    override(app, '[kinds."source.test"]\nparams = { max_tokens = 123 }\n[kinds."engine.probe"]\nparams = { timeout_s = 7.5 }\n')
    engine.calls.clear()
    runs.clear()
    streams.clear()
    await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    assert engine.calls[0]["max_tokens"] == 123 and streams == [7.5] and len(runs) == len(engine.calls)


# ======== 主动消息 / 卡片 / 任务这条线（原 test_llm_kinds_wire_proactive.py）========
# ---------- ① 静态：调用点都带登记过的 kind，role 与登记一致 ----------
PRO_FILES = ["initiative/proactive_triggers", "initiative/proactive_exits", "initiative/proactive_work"]
RUN_TURN_FILES = ["initiative/proactive_deliver", "initiative/proactive_work", "tasking/tasks", "tools/hooks/__init__"]  # hooks 随 X36 搬进 tools/hooks


def calls_named(path: Path, attr: str, owner: str | None = None):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == attr:
            if owner is None or (isinstance(n.func.value, ast.Name) and n.func.value.id == owner):
                yield n


def test_every_proactive_wf_model_call_names_a_registered_kind_with_the_same_role():
    total = 0
    for name in PRO_FILES:
        for call in calls_named(SRC / f"{name}.py", "model", "wf"):
            kw = {k.arg: k.value for k in call.keywords}
            where = f"{name}.py:{call.lineno}"
            assert "llm_kind" in kw and isinstance(kw["llm_kind"], ast.Constant), f"{where} 没有 llm_kind"
            kind = kw["llm_kind"].value
            assert kind.startswith("proactive.") and kind in lk.BUILTIN, f"{where}：kind {kind} 没登记"
            assert isinstance(kw["role"], ast.Constant) and lk.BUILTIN[kind]["role"] == kw["role"].value, f"{where}：role 与 {kind} 登记的不一致"
            total += 1
    assert total == 4  # 审计表：proactive*.py 里 4 个 wf.model（M34 删旧管线后；原 10 个里 6 个随旧管线下线）


def test_every_run_turn_call_on_the_proactive_and_task_line_names_a_registered_kind():
    total = 0
    for name in RUN_TURN_FILES:
        for call in calls_named(SRC / f"{name}.py", "run_turn"):
            kw = {k.arg: k.value for k in call.keywords}
            where = f"{name}.py:{call.lineno}"
            assert "llm_kind" in kw, f"{where} run_turn 没有 llm_kind"
            if isinstance(kw["llm_kind"], ast.Constant):  # _worker_turn 里是变量（默认 proactive.act，核实传 proactive.research），下面单独核
                kind = kw["llm_kind"].value
                assert kind in lk.BUILTIN, f"{where}：kind {kind} 没登记"
                if isinstance(kw.get("role"), ast.Constant):
                    assert lk.BUILTIN[kind]["role"] == kw["role"].value, f"{where}：role 与 {kind} 登记的不一致"
            total += 1
    assert total == 4  # proactive_work 的 _worker_turn 1 + tasks.py 2 + hooks.py 1（投递回合已改走 queue.submit，不再直调 run_turn）
    sig = inspect.signature(importlib.import_module("pam.initiative.proactive_work").ProactiveWork._worker_turn)
    assert sig.parameters["llm_kind"].default == "proactive.act"
    for call in calls_named(SRC / "initiative/proactive_work.py", "run_step"):
        assert {k.arg: k.value for k in call.keywords}["llm_kind"].value == "proactive.work_research"
    for call in calls_named(SRC / "initiative/proactive_work.py", "_worker_turn"):
        kw = {k.arg: k.value for k in call.keywords}
        assert kw.get("llm_kind") is None or kw["llm_kind"].value in lk.BUILTIN


def test_exit_button_turn_is_left_to_chat_main_and_the_new_kinds_are_registered():
    """proactive_exits.py 点卡片按钮发起的那一轮是用户当面的话（chat.main，不在主动这条线上接）；新登记的三个 kind 的 role 是现状。"""
    assert list(calls_named(SRC / "initiative/proactive_exits.py", "run_turn")) == []  # 不再自己开轮：走收话入口 user_input.take(llm_kind="proactive.exit_turn")（M49）
    inputs = list(calls_named(SRC / "initiative/proactive_exits.py", "take"))
    assert inputs
    for call in inputs:
        assert {kw.arg: kw.value for kw in call.keywords}["llm_kind"].value == "proactive.exit_turn"
    for k, role in {"proactive.delivery": "chat", "proactive.work_research": "subagent"}.items():
        assert lk.BUILTIN[k]["role"] == role
        c = lk.kind_cfg(None, k)
        assert c.model == "" and c.params.temperature is None and c.params.max_tokens is None and c.params.timeout_s is None and c.retry.max is None


# ---------- ② 管线步骤（proactive 的 4 个 wf.model）----------


async def step(app, kind: str, role: str, **kw):
    wf = Workflow(app, "proactive", trigger="manual")
    return await wf.model("judge", role=role, schema=SCHEMA, task="做一步", llm_kind=kind, **kw)


@pytest.mark.parametrize("kind", ["proactive.judge", "proactive.offer", "proactive.card_gen", "proactive.exit"])
async def test_pipeline_kinds_default_is_today_and_override_applies(app, fake_llm, rec, kind):
    role = lk.BUILTIN[kind]["role"]
    fake_llm.responder = lambda m, r, t: finish(x="好")
    before = hits()[kind]
    assert await step(app, kind, role) == {"x": "好"}
    assert hits()[kind] == before + 1
    assert rec[-1]["role"] == role and not ({"model", "temperature", "max_tokens"} & set(rec[-1]))  # 空配置 = 现状：什么都不额外传
    override(app, f'[kinds."{kind}"]\nmodel = "m-p"\nparams = {{ temperature = 0.25, max_tokens = 99 }}\n')
    await step(app, kind, role)
    assert rec[-1]["model"] == "m-p" and rec[-1]["temperature"] == 0.25 and rec[-1]["max_tokens"] == 99 and rec[-1]["role"] == role


async def test_pipeline_timeout_retry_and_tools_for_a_proactive_kind(app, fake_llm, rec):
    from conftest import schema_names

    kind = "proactive.judge"
    role = lk.BUILTIN[kind]["role"]
    fake_llm.responder = lambda m, r, t: finish(x="好")
    tools = ["file.read", "context.fetch"]
    override(app, f'[kinds."{kind}"]\nallowed_tools = ["file.read"]\n')
    await step(app, kind, role, tools=tools)
    names = schema_names(fake_llm.calls[-1]["tools"])
    assert "file.read" in names and "context.fetch" not in names  # 白名单只收窄
    override(app, f'[kinds."{kind}"]\nparams = {{ timeout_s = 0.05 }}\n')

    async def slow(messages):
        await asyncio.sleep(5)

    fake_llm.hook = slow
    with pytest.raises(LLMError) as ei:
        await step(app, kind, role)
    assert ei.value.kind == "timeout"
    fake_llm.hook = None
    # 重试：形状不对时默认「修一次 + 换回退模型重做一次」，retry.max = 0 就一次都不再问（调用次数比默认少、且没有换回退模型）
    fake_llm.responder = lambda m, r, t: "不是 JSON"
    app.cfg.fallback = ["fb-model"]
    rec.clear()
    with pytest.raises(Exception):  # noqa: B017  StepError
        await step(app, kind, role)
    default_calls = len(rec)
    assert default_calls >= 2 and rec[-1]["model"] == "fb-model"
    override(app, f'[kinds."{kind}"]\nretry = {{ max = 0 }}\n')
    rec.clear()
    with pytest.raises(Exception):  # noqa: B017
        await step(app, kind, role)
    assert 1 <= len(rec) < default_calls and all("model" not in c for c in rec)


# ---------- ③ 回合（run_turn 的 llm_kind：proactive.act / proactive.research / proactive.delivery / task.schedule）----------
async def turn(app, kind: str, role: str, **kw):
    sid = app.session_store.new_session("task", title="kind turn")
    return await app.agent.run_turn("做一下", session_id=sid, origin="proactive_work", role=role, llm_kind=kind, **kw)


@pytest.mark.parametrize("kind", ["proactive.act", "proactive.research", "proactive.delivery", "task.schedule"])
async def test_run_turn_default_is_today_and_override_applies(app, fake_llm, rec, kind):
    role = lk.BUILTIN[kind]["role"]
    fake_llm.responder = lambda m, r, t: "好的。"
    before = hits()[kind]
    out = await turn(app, kind, role)
    assert out["status"] == "done" and hits()[kind] > before  # 每一步都现取（热更新）
    assert rec[-1]["role"] == role and not ({"model", "temperature", "max_tokens"} & set(rec[-1]))
    override(app, f'[kinds."{kind}"]\nmodel = "m-t"\nparams = {{ temperature = 0.2, max_tokens = 321 }}\n')
    await turn(app, kind, role)
    assert rec[-1]["model"] == "m-t" and rec[-1]["temperature"] == 0.2 and rec[-1]["max_tokens"] == 321 and rec[-1]["role"] == role
    # 不给 llm_kind 的回合按来源落类别（proactive_work → proactive.act）：不进别的类别，落到的类别的配置同样生效
    landed = lk.kind_for_origin("proactive_work")
    n = hits()
    sid = app.session_store.new_session("task", title="plain")
    await app.agent.run_turn("做一下", session_id=sid, origin="proactive_work", role=role)
    assert hits()[landed] > n[landed] and all(hits()[k] == n[k] for k in n if k not in (landed, "chat.main"))
    assert ("model" in rec[-1]) == (landed == kind)


async def test_run_turn_explicit_model_beats_kind_model(app, fake_llm, rec):
    override(app, '[kinds."proactive.act"]\nmodel = "m-kind"\n')
    await turn(app, "proactive.act", "tasks", model="m-step")  # 工作流步骤指定的模型比 kind 的 model 优先（docs §2）
    assert rec[-1]["model"] == "m-step"


async def test_run_turn_allowed_tools_timeout_and_retry(app, fake_llm, rec):
    fake_llm.responder = lambda m, r, t: "好的。"
    await turn(app, "proactive.act", "tasks")
    default_names = {t["function"]["name"] for t in fake_llm.calls[-1]["tools"] or []}
    assert len(default_names) > 2
    override(app, '[kinds."proactive.act"]\nallowed_tools = []\n')
    await turn(app, "proactive.act", "tasks")
    names = {t["function"]["name"] for t in fake_llm.calls[-1]["tools"] or []}
    assert names == default_names  # M53：回合类别写 [] 视为没设置（并在 field_errors 里报出），要禁工具用显式开关
    override(app, '[kinds."proactive.act"]\nallowed_tools = ["file.read"]\n')
    await turn(app, "proactive.act", "tasks")
    names = {t["function"]["name"] for t in fake_llm.calls[-1]["tools"] or []}
    assert "file" in names and len(names) < len(default_names)  # 白名单收窄（加载工具的入口留着）
    # 超时：这一次模型请求最多等 timeout_s，到点这一轮按出错收尾
    override(app, '[kinds."proactive.act"]\nparams = { timeout_s = 0.05 }\n')

    async def slow(messages):
        await asyncio.sleep(5)

    fake_llm.hook = slow
    out = await turn(app, "proactive.act", "tasks")
    assert out["status"] != "done"
    fake_llm.hook = None
    # 重试：第一次请求抛 500、还没吐过字 → call_retry.max = 1 就再问一次并成功；空配置不重试
    state = {"n": 0}

    async def flaky(messages):
        state["n"] += 1
        if state["n"] == 1:
            raise LLMError("上游 500", 500)

    fake_llm.hook = flaky
    override(app, '[kinds."proactive.act"]\ncall_retry = { max = 1 }\n')
    out = await turn(app, "proactive.act", "tasks")
    assert out["status"] == "done" and state["n"] == 2
    state["n"] = 0
    override(app, '[kinds."proactive.act"]\ncall_retry = { }\n')
    out = await turn(app, "proactive.act", "tasks")
    assert out["status"] != "done" and state["n"] == 1


async def test_kind_call_attempts_can_retry_guard():
    """流式回合已经往外吐了字就不重放：can_retry 返回 False 时错误直接抛出。"""
    cfg = lk.KindCfg(kind="demo.kind", role="chat", call_retry=lk.CallRetry(max=2))
    n = {"c": 0}

    async def call():
        n["c"] += 1
        raise LLMError("x", 500)

    with pytest.raises(LLMError):
        await kind_call.attempts(cfg, call, can_retry=lambda: False)
    assert n["c"] == 1
    n["c"] = 0
    with pytest.raises(LLMError):
        await kind_call.attempts(cfg, call, can_retry=lambda: True)
    assert n["c"] == 3


# ---------- ④ 真实路径：现有测试里的场景走一遍，kind 都被取了（前后对比 llm.kinds.list 的 hits）----------
def took(before: dict, kinds: list[str]) -> None:
    after = hits()
    assert [k for k in kinds if after[k] <= before[k]] == [], f"没取到配置的 kind：{[k for k in kinds if after[k] <= before[k]]}"
    assert not [u for u in lk.list_kinds()["unknown_asked"] if u["kind"] in kinds]  # 没有把名字写错的


@pytest.fixture
def companion(app, monkeypatch):
    """test_proactive_pipeline 的 autouse 夹具搬过来：伴随模块开着、用户正在用 App、白天。"""
    from test_proactive_pipeline import at, stage

    app.modules.set("companion", True)
    stage(app, "familiar")
    monkeypatch.setattr(ps, "user_active", lambda app=None: True)
    at(app, monkeypatch, 15)
    return app


async def test_trigger_judge_takes_judge_kind(companion, fake_llm):
    from test_proactive_pipeline import policy
    from test_proactive_triggers import BASE, claim, upload, worth_responder

    app = companion
    policy(app, BASE)
    app.proactive._executor = None
    claim(app, "clm_tibet", "他在准备十月去西藏自驾")
    upload(app, "file_t1", "西藏自驾路书.pdf")
    fake_llm.responder = worth_responder()
    before = hits()
    r = await app.proactive.tick()
    assert r["results"][0]["outcome"] == "enqueued"
    took(before, ["proactive.judge"])


async def test_side_chat_takes_exit_kind(companion, fake_llm):
    from test_proactive_side_chat import card, reply, side_say

    app = companion
    it = card(app)
    fake_llm.responder = reply([], side_card="")
    sid = app.session_store.new_session("side", title="t")
    before = hits()
    await side_say(app, sid, "天翼云那台续订要多少钱")
    took(before, ["proactive.exit"])
    assert app.proactive_exits.get(it["item_id"])["status"] == "new"


async def test_work_order_takes_work_research_and_card_gen_kinds(app, fake_llm, monkeypatch):
    from test_proactive_work import local_clock, pw, responder as work_responder, run

    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)
    local_clock(monkeypatch, 15)
    fake_llm.responder = work_responder()
    before = hits()
    assert (await run(app))["status"] == "succeeded"  # M31：工作单自己的状态词
    took(before, ["proactive.work_research", "proactive.card_gen"])


async def test_scheduled_task_and_hook_take_task_schedule_kind(app, fake_llm):
    from test_s1_cron_hooks import test_hook_fires_agent_turn_and_cooldown
    from test_tasks import test_create_daily_task_in_chat_and_run_posts_to_main

    before = hits()
    await test_create_daily_task_in_chat_and_run_posts_to_main(app, fake_llm)
    mid = hits()
    took(before, ["task.schedule"])
    await test_hook_fires_agent_turn_and_cooldown(app, fake_llm)
    took(mid, ["task.schedule"])


# ======== 手机 / 云浏览器 / 看屏这条线（原 test_llm_kinds_wire_phone.py）========
def args(call: dict, *keys: str) -> dict:
    return {k: call[k] for k in keys if k in call}


@pytest.fixture
def _caps(monkeypatch):
    """能不能看图：只有名字里带 vl 的能（不去探来源 /models）。"""
    vision_route._CAPS.clear()

    async def capable(app, model):
        return ("vl" in model), ("" if "vl" in model else "来源报了只收文字")

    monkeypatch.setattr(phone_vision, "capable", capable)


# ---------- ① 静态：这条线上不再有不经 kind 的 app.llm.chat ----------
LINE = ["phone/phone_vision", "phone/phone_pay", "jobs/task_steer", "phone/phone_knowledge", "phone/phone_use", "phone/phone_card", "phone/phone_risk", "phone/phone_tasks", "phone/phone_center", "chat/first_screen",
        "phone/llm_proxy", "browser/agent", "browser/runtime", "browser/egress_relay", "browser/manager"]


def direct_chat_calls(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "chat" and isinstance(n.func.value, ast.Attribute) and n.func.value.attr == "llm":
                yield fn.name, n.lineno


@pytest.mark.usefixtures("_caps")
def test_no_direct_llm_chat_left_on_the_phone_and_browser_line():
    left = [f"{name}.py:{ln}（{fn}）" for name in LINE if (SRC / f"{name}.py").exists() for fn, ln in direct_chat_calls(SRC / f"{name}.py")]
    # 唯一合法的直调：phone_vision.kind_chat 里 retry=False 那一路（重试由调用点自己的 llm_json 管，这里只包超时）
    assert [x for x in left if not (x.startswith("phone/phone_vision.py") and "kind_chat" in x)] == []


@pytest.mark.usefixtures("_caps")
def test_new_browser_wrapup_kind_is_registered_and_packaged():
    assert lk.BUILTIN["browser.wrapup"]["role"] == "subagent"
    assert lk.kind_cfg(None, "browser.wrapup").role == "subagent"


# ---------- phone.vision（截图模式每一步） ----------
@pytest.mark.usefixtures("_caps")
async def test_vision_step_defaults_then_override(on, fake_llm, rec, monkeypatch):
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    tok, run = await _run(on)
    reply = '{"thought":"t","action":"wait","seconds":1}'
    before = hits()["phone.vision"]
    fake_llm.push(reply)
    await Rpc(on, background=lambda c: None).call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert hits()["phone.vision"] == before + 1
    assert args(rec[-1], "model", "max_tokens", "temperature", "fallback") == {"model": "m-vl", "max_tokens": 2048, "temperature": 0.1, "fallback": False}  # 旧常量 2048 / 0.1
    override(on, '[kinds."phone.vision"]\nparams = { temperature = 0.3, max_tokens = 999 }\n')
    fake_llm.push(reply)
    await Rpc(on, background=lambda c: None).call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert args(rec[-1], "model", "max_tokens", "temperature") == {"model": "m-vl", "max_tokens": 999, "temperature": 0.3}


@pytest.mark.usefixtures("_caps")
async def test_vision_step_configured_model_that_sees_goes_first_and_blind_one_falls_back(on, fake_llm, rec, monkeypatch, caplog):
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    tok, run = await _run(on)
    reply = '{"thought":"t","action":"wait","seconds":1}'
    override(on, '[kinds."phone.vision"]\nmodel = "pin-vl"\n')
    fake_llm.push(reply)
    await Rpc(on, background=lambda c: None).call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert rec[-1]["model"] == "pin-vl" and rec[-1]["fallback"] is False  # 配的模型看得了图：排第一
    override(on, '[kinds."phone.vision"]\nmodel = "text-only"\n')
    fake_llm.push(reply)
    with caplog.at_level(logging.WARNING, logger="pam.phone_vision"):
        await Rpc(on, background=lambda c: None).call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert rec[-1]["model"] == "m-vl"  # 看不了图的模型没被塞进读图步骤
    assert any("text-only" in r.getMessage() and "回落" in r.getMessage() for r in caplog.records)


@pytest.mark.usefixtures("_caps")
async def test_vision_step_pinned_model_failure_falls_through_to_next(on, fake_llm, rec, monkeypatch):
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    tok, run = await _run(on)
    override(on, '[kinds."phone.vision"]\nmodel = "pin-vl"\n')
    orig = fake_llm.chat

    async def chat(messages, *, role="chat", **kw):
        if kw.get("model") == "pin-vl":
            rec.append({"role": role, **kw})
            raise LLMError("挂了", 500, "upstream")
        return await orig(messages, role=role, **kw)

    monkeypatch.setattr(fake_llm, "chat", chat)
    fake_llm.push('{"thought":"t","action":"wait","seconds":1}')
    out = await Rpc(on, background=lambda c: None).call("phone.vision.step", step_params(tok), Conn({"phone-1"}))
    assert out["action"]["action"] == "wait" and [c.get("model") for c in rec] == ["pin-vl", "m-vl"]  # 配的挂了，还是顺着原来的看图链往下


# ---------- phone.vision_look（看图：file.read 读到图片） ----------
@pytest.mark.usefixtures("_caps")
async def test_look_params_and_model_from_cfg(on, fake_llm, rec, monkeypatch, tmp_path):
    from pam.ingest import uploads

    p = tmp_path / "a.png"
    p.write_bytes(b"x")
    monkeypatch.setattr(uploads, "scaled_image", lambda path, mt, sz, mime: ("image/png", "QUJD"))
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    before = hits()["phone.vision_look"]
    fake_llm.push("一张图")
    assert (await phone_vision.look(on, p))["seen"] == "一张图"
    assert hits()["phone.vision_look"] == before + 1
    assert args(rec[-1], "model", "max_tokens", "temperature", "fallback") == {"model": "m-vl", "max_tokens": 1500, "temperature": 0.1, "fallback": False}  # 旧常量 1500 / 0.1
    override(on, '[kinds."phone.vision_look"]\nmodel = "look-vl"\nparams = { max_tokens = 222 }\n')
    fake_llm.push("又一张")
    await phone_vision.look(on, p)
    assert args(rec[-1], "model", "max_tokens") == {"model": "look-vl", "max_tokens": 222}
    override(on, '[kinds."phone.vision_look"]\nmodel = "plain"\n')
    fake_llm.push("再一张")
    await phone_vision.look(on, p)
    assert rec[-1]["model"] == "m-vl"  # 看不了图的模型回落


# ---------- phone.pay_facts ----------
@pytest.mark.usefixtures("_caps")
async def test_pay_read_defaults_override_timeout_and_legacy_policy(on, fake_llm, rec, monkeypatch):
    sid = on.session_store.new_session("side", title="付款")
    run = mk(sid)
    before = hits()["phone.pay_facts"]
    fake_llm.push('{"kind":"checkout"}')
    assert await phone_pay._model_read(on, run, "确认订单 合计 ¥16.50", None) == {"kind": "checkout"}
    assert hits()["phone.pay_facts"] == before + 1
    assert args(rec[-1], "role", "max_tokens", "temperature") == {"role": "subagent", "max_tokens": 900, "temperature": 0.1}  # 旧常量 900 / 0.1
    override(on, '[kinds."phone.pay_facts"]\nmodel = "m-p"\nparams = { max_tokens = 77, temperature = 0 }\n')
    fake_llm.push('{"kind":"pay"}')
    await phone_pay._model_read(on, run, "收银台", None)
    assert rec[-1]["model"] == "m-p" and args(rec[-1], "max_tokens", "temperature") == {"max_tokens": 77, "temperature": 0.0}

    async def hang(messages):
        await asyncio.Event().wait()

    fake_llm.hook = hang
    override(on, '[kinds."phone.pay_facts"]\nparams = { timeout_s = 0.05 }\n')
    assert await phone_pay._model_read(on, run, "收银台", None) is None  # kind 配的超时生效，退回正则页
    override(on, '')
    real = phone_pay._pol
    monkeypatch.setattr(phone_pay, "_pol", lambda k, d: 0.05 if k == "read_timeout_s" else real(k, d))
    assert await phone_pay._model_read(on, run, "收银台", None) is None  # kind 没改过超时：approvals.toml 的 read_timeout_s 照旧管用


@pytest.mark.usefixtures("_caps")
async def test_pay_read_with_image_never_uses_blind_configured_model(on, fake_llm, rec, monkeypatch, caplog):
    sid = on.session_store.new_session("side", title="付款")
    run = mk(sid)
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    override(on, '[kinds."phone.pay_facts"]\nmodel = "text-only"\n')
    fake_llm.push('{"kind":"pay"}')
    with caplog.at_level(logging.WARNING, logger="pam.phone_vision"):
        await phone_pay._model_read(on, run, "收银台", IMG)
    assert rec[-1]["model"] == "m-vl" and any("text-only" in r.getMessage() for r in caplog.records)
    override(on, '[kinds."phone.pay_facts"]\nmodel = "pin-vl"\n')
    fake_llm.push('{"kind":"pay"}')
    await phone_pay._model_read(on, run, "收银台", IMG)
    assert rec[-1]["model"] == "pin-vl"
    override(on, '[kinds."phone.pay_facts"]\nmodel = "plain"\n')  # 只有文字、没带图：配的模型照用，不用看图
    fake_llm.push('{"kind":"pay"}')
    await phone_pay._model_read(on, run, "收银台", None)
    assert rec[-1]["model"] == "plain"


# ---------- phone.verify ----------
@pytest.mark.usefixtures("_caps")
async def test_verify_keeps_old_values_and_takes_config(on, fake_llm, rec, monkeypatch):
    kn = phone_knowledge.Use(goal="查订单", constraints=list(NO_CONSTRAINTS))
    before = hits()["phone.verify"]
    fake_llm.push('{"verdict":"pass","reason":"对上了"}')
    assert (await phone_knowledge.verify(on, kn, "三单", "订单 3", None, "main"))["verdict"] == "pass"
    assert hits()["phone.verify"] == before + 1
    assert args(rec[-1], "role", "max_tokens", "temperature") == {"role": "subagent", "max_tokens": phone_vision.MAX_TOKENS, "temperature": 0.1}  # 旧的写死值照旧
    override(on, '[kinds."phone.verify"]\nmodel = "m-v"\nparams = { max_tokens = 88, temperature = 0.6 }\n')
    fake_llm.push('{"verdict":"pass","reason":"对上了"}')
    await phone_knowledge.verify(on, kn, "三单", "订单 3", None, "main")
    assert args(rec[-1], "model", "max_tokens", "temperature") == {"model": "m-v", "max_tokens": 88, "temperature": 0.6}
    # 带截图：配的模型看不了图就回落到免费的看图链
    monkeypatch.setattr(phone_vision, "status", lambda app: _avail(["m-vl"]))
    override(on, '[kinds."phone.verify"]\nmodel = "text-only"\n')
    fake_llm.push('{"verdict":"pass","reason":"对上了"}')
    await phone_knowledge.verify(on, kn, "三单", "订单 3", IMG, "main")
    assert rec[-1]["model"] == "m-vl"


# ---------- phone.operator（手机经 llm.proxy 调模型；退回重问） ----------
def proxy_call(app, tok, text="屏幕"):
    return Rpc(app, background=lambda c: None).call("llm.proxy", {"run_token": tok, "system": "你是手机操作器", "messages": [{"role": "user", "content": text}], "max_tokens": 700}, Conn({"phone-1"}))


@pytest.mark.usefixtures("_caps")
async def test_llm_proxy_uses_phone_operator_cfg(on, fake_llm, rec):
    tok = llm_proxy.grant("phone-1", "main", "x.test")
    try:
        before = hits()["phone.operator"]
        fake_llm.push("好")
        await proxy_call(on, tok)
        assert hits()["phone.operator"] == before + 1
        assert args(rec[-1], "role", "max_tokens") == {"role": "subagent", "max_tokens": 700} and "model" not in rec[-1] and "temperature" not in rec[-1]  # 空配置：手机给多少用多少
        override(on, '[kinds."phone.operator"]\nmodel = "m-o"\nparams = { max_tokens = 123, temperature = 0.2 }\n')
        fake_llm.push("好")
        await proxy_call(on, tok)
        assert args(rec[-1], "model", "max_tokens", "temperature") == {"model": "m-o", "max_tokens": 123, "temperature": 0.2}
    finally:
        llm_proxy.revoke(tok)


@pytest.mark.usefixtures("_caps")
async def test_llm_proxy_retry_and_timeout_from_cfg(on, fake_llm, rec, monkeypatch):
    tok = llm_proxy.grant("phone-1", "main", "x.test")
    try:
        override(on, '[kinds."phone.operator"]\ncall_retry = { max = 1, on = ["upstream"] }\n')
        orig = fake_llm.chat
        n = {"c": 0}

        async def chat(messages, *, role="chat", **kw):
            n["c"] += 1
            if n["c"] == 1:
                raise LLMError("上游挂了", 502, "upstream")
            return await orig(messages, role=role, **kw)

        monkeypatch.setattr(fake_llm, "chat", chat)
        fake_llm.push("好")
        out = await proxy_call(on, tok)
        assert out["text"] == "好" and n["c"] == 2  # 配了重试：第一次上游错、第二次成
        override(on, '[kinds."phone.operator"]\nparams = { timeout_s = 0.05 }\n')

        async def hang(messages):
            await asyncio.Event().wait()

        monkeypatch.setattr(fake_llm, "chat", orig)
        fake_llm.hook = hang
        with pytest.raises(RpcError) as e:
            await proxy_call(on, tok)
        assert e.value.code == "model_error" and "超过" in str(e.value)  # 超时用配置里的（0.05 秒）
    finally:
        llm_proxy.revoke(tok)


@pytest.mark.usefixtures("_caps")
async def test_llm_proxy_blind_configured_model_with_image_falls_back(on, fake_llm, rec, caplog):
    tok = llm_proxy.grant("phone-1", "main", "x.test")
    try:
        override(on, '[kinds."phone.operator"]\nmodel = "text-only"\n')
        fake_llm.push("好")
        img = [{"type": "text", "text": "屏"}, {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}]
        with caplog.at_level(logging.WARNING, logger="pam.phone_vision"):
            await Rpc(on, background=lambda c: None).call("llm.proxy", {"run_token": tok, "messages": [{"role": "user", "content": img}]}, Conn({"phone-1"}))
        assert "model" not in rec[-1] and any("text-only" in r.getMessage() for r in caplog.records)  # 带图而它看不了图：不用它
        fake_llm.push("好")
        await proxy_call(on, tok)
        assert rec[-1]["model"] == "text-only"  # 纯文字：照配
    finally:
        llm_proxy.revoke(tok)


@pytest.mark.usefixtures("_caps")
async def test_reask_takes_cfg_but_retry_stays_with_llm_json(on, fake_llm, rec):
    g = SimpleNamespace(session_id="s", calls=0)
    fake_llm.push('{"action":"tap","ref":"@e3"}')
    await phone_knowledge._reask(on, g, "系统", [{"role": "user", "content": "屏"}], '{"action":"look"}', "用元素表", 400, "look nudge")
    assert args(rec[-1], "role", "max_tokens") == {"role": "subagent", "max_tokens": 400} and "model" not in rec[-1]
    override(on, '[kinds."phone.operator"]\nmodel = "m-o"\nparams = { max_tokens = 55 }\n')
    fake_llm.push("没有动作", "不该被问")
    assert await phone_knowledge._reask(on, g, "s", [], '{"action":"look"}', "p", 400, "x") is None
    assert rec[-1]["model"] == "m-o" and rec[-1]["max_tokens"] == 55 and len(rec) == 2  # 每次重问一次调用（llm_json 管次数），没被 kind_call 再叠一层


# ---------- browser.agent / browser.wrapup ----------
@pytest.mark.usefixtures("_caps")
async def test_browser_step_cfg_and_tool_whitelist(worker, fake_llm, rec):
    names: list[list[str]] = []

    def responder(messages, role, tools):
        names.append([t["function"]["name"] for t in tools])
        return tool_call("browser__report", status="completed", summary="好了")

    fake_llm.responder = responder
    before = hits()["browser.agent"]
    out = await worker.run("查一下")
    assert out["status"] == "completed" and hits()["browser.agent"] == before + 1
    assert "model" not in rec[0] and "temperature" not in rec[0] and rec[0]["role"] == "subagent" and len(names[0]) > 3  # 空配置：现状，全部工具
    override(worker.app, '[kinds."browser.agent"]\nmodel = "m-b"\nparams = { temperature = 0.2, max_tokens = 400 }\nallowed_tools = ["browser.observe"]\n')
    await worker.run("再查一下")
    assert args(rec[-1], "model", "temperature", "max_tokens") == {"model": "m-b", "temperature": 0.2, "max_tokens": 400}
    assert sorted(n.split("__")[-1] for n in names[-1]) == ["observe", "report"]  # 白名单 + 始终保留的 report
    override(worker.app, '[kinds."browser.agent"]\nallowed_tools = []\n')
    await worker.run("三查")
    assert [n.split("__")[-1] for n in names[-1]] == ["report"]


@pytest.mark.usefixtures("_caps")
async def test_browser_wrapup_has_its_own_kind(worker, fake_llm, rec):
    seen: list = []

    def responder(messages, role, tools):
        seen.append(len(tools))
        if len(seen) == 1:
            return tool_call("browser__specialists")
        return tool_call("browser__report", status="completed", summary="查到 G7311")

    fake_llm.responder = responder
    override(worker.app, '[kinds."browser.agent"]\nallowed_tools = ["browser.specialists"]\n[kinds."browser.wrapup"]\nmodel = "m-w"\nparams = { max_tokens = 66 }\n')
    before = hits()["browser.wrapup"]
    worker.max_steps = 1
    out = await worker.run("查票")
    assert "G7311" in out["summary"] and hits()["browser.wrapup"] == before + 1
    assert args(rec[0], "model") == {} and args(rec[1], "model", "max_tokens") == {"model": "m-w", "max_tokens": 66}  # 步骤与收尾各用各的 kind
    assert seen == [2, 1]  # 步骤只给白名单 + report；收尾只给 report，不受 browser.agent 的 allowed_tools 影响


# ======== M37：全仓守卫——每一处模型调用都带调用类别（不带 = 这里红）========
from pam.jobs.origins import TIER  # noqa: E402

ALL_PY = sorted(p for p in SRC.rglob("*.py"))
# .llm.chat( 只允许这几处直调：回合循环（带 kind_cfg，按 kind_call.attempts）、管线、替朋友转发（share.forward，只记账）、phone_vision.kind_chat（只包超时）
DIRECT_LLM_CHAT_OK = {"turn/agent.py": 2, "jobs/pipeline.py": 2, "compute_share/forward.py": 1, "phone/phone_vision.py": 1}
# run_turn / run_step 不带 llm_kind、靠 origin 落类别（llm_kinds.ORIGIN_KIND）的调用点——每一处写明落到哪里
BY_ORIGIN = {
    "turn/turn_queue.py": 1,  # run_input：排队消息，参数随排队时记下（origin 默认 chat → chat.main；点子执行 origin=idea → idea.execute）
    "chat/user_input.py": 1,  # run：turn 参数里带 origin（idea / chat …）
    "tools/subagent/subagents.py": 1,  # run_turn(origin="subagent") → subagent.spawn
}


def _rel(p: Path) -> str:
    return str(p.relative_to(SRC))


def _calls(attr: str):
    for p in ALL_PY:
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == attr:
                yield p, n


def _is_kinds_table(n: ast.AST) -> bool:
    """`KINDS_BY_MODULE = {...}` / `KINDS_BY_MODULE: dict[str, str] = {...}`（带不带类型注解都认）。"""
    if isinstance(n, ast.AnnAssign):
        target, value = n.target, n.value
    elif isinstance(n, ast.Assign):
        target, value = (n.targets[0] if len(n.targets) == 1 else None), n.value
    else:
        return False
    return (isinstance(target, ast.Name) and target.id == "KINDS_BY_MODULE"
            and isinstance(value, ast.Dict))


def _referenced_kinds() -> set[str]:
    """代码里点名引用的类别：llm_kind= / kind= 关键字、kind_cfg(app, "x") 第二参、llm_kind 形参默认值与赋值、KIND = "x"、ORIGIN_KIND 的值。"""
    out: set[str] = set()

    def take(v):
        if isinstance(v, ast.Constant) and isinstance(v.value, str) and lk.KIND_RE.match(v.value):
            out.add(v.value)

    for p in ALL_PY:
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.Call):
                for k in n.keywords:
                    if k.arg in ("llm_kind", "kind"):
                        take(k.value)
                fn = n.func
                if (isinstance(fn, ast.Name) and fn.id == "kind_cfg" or isinstance(fn, ast.Attribute) and fn.attr == "kind_cfg") and len(n.args) >= 2:
                    take(n.args[1])
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = n.args
                pos = a.posonlyargs + a.args
                for arg, d in zip(pos[len(pos) - len(a.defaults):], a.defaults):
                    if arg.arg == "llm_kind":
                        take(d)
                for arg, d in zip(a.kwonlyargs, a.kw_defaults):
                    if arg.arg == "llm_kind" and d is not None:
                        take(d)
            elif isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("KIND", "llm_kind") for t in n.targets):
                take(n.value)
            elif _is_kinds_table(n):
                # 「模块 → kind」表（annual_report 的三段生成用）：值就是调用点真正发给 kind_cfg 的类别，
                # 而键是模块名（语义 / 主题 / 视角），拼出来的是 f-string，静态收集器看不见拼接结果。
                for value in n.value.values:
                    take(value)
    out |= set(lk.ORIGIN_KIND.values())
    return out


def test_only_the_whitelisted_files_call_llm_chat_directly():
    got: dict[str, int] = {}
    for p, n in _calls("chat"):
        v = n.func.value
        if isinstance(v, ast.Attribute) and v.attr == "llm":
            got[_rel(p)] = got.get(_rel(p), 0) + 1
    assert got == DIRECT_LLM_CHAT_OK, f"出现了新的 .llm.chat( 直调（或白名单里的数变了）：{got}"


def test_every_chat_json_call_names_its_kind():
    left = [f"{_rel(p)}:{n.lineno}" for p, n in _calls("chat_json") if "kind" not in {k.arg for k in n.keywords}]
    assert left == [], f"chat_json 没传 kind=：{left}"


def test_every_wf_model_call_names_a_kind():
    left = []
    for p, n in _calls("model"):
        if isinstance(n.func.value, ast.Name) and n.func.value.id == "wf" and "llm_kind" not in {k.arg for k in n.keywords}:
            left.append(f"{_rel(p)}:{n.lineno}")
    assert left == [], f"wf.model 没带 llm_kind=：{left}"


def test_every_run_turn_and_run_step_names_a_kind_or_is_on_the_by_origin_list():
    by_origin: dict[str, int] = {}
    for attr in ("run_turn", "run_step"):
        for p, n in _calls(attr):
            if "llm_kind" in {k.arg for k in n.keywords}:
                continue
            by_origin[_rel(p)] = by_origin.get(_rel(p), 0) + 1
    assert by_origin == BY_ORIGIN, f"run_turn / run_step 没带 llm_kind、又不在「靠来源落类别」名单里：{by_origin}"


def test_every_literal_kind_is_registered_and_every_registered_kind_is_referenced():
    refs = _referenced_kinds()
    assert sorted(refs - set(lk.BUILTIN)) == [], "代码里点名的类别没登记"
    assert sorted(set(lk.BUILTIN) - refs) == [], "登记了但全仓没有调用点引用的类别（删调用点的包要同时删登记、toml、文档条目和测试名单）"


def test_kind_total_and_toml_doc_in_sync():
    doc = (SRC.parent.parent.parent / "docs" / "design" / "llm-kinds.md").read_text(encoding="utf-8")
    count = re.search(r"<!-- kinds: (\d+) -->", doc)
    assert count is not None and int(count.group(1)) == len(lk.BUILTIN)
    packaged = tomllib.loads((SRC / "prompts/policies/llm_kinds.toml").read_text(encoding="utf-8"))
    assert set(packaged["kinds"]) == set(lk.BUILTIN)
    # 清单与后面的接入表都列 kind；不把前面的配置字段表、正文历史删除记录当成登记。
    table = doc.split("## 5.", 1)[1]
    documented = set()
    for cell in re.findall(r"^\|\s*(`[^|]+)\|", table, re.M):
        names = re.findall(r"`([a-z][a-z0-9_]*\.[a-z0-9_.]+|\.[a-z0-9_]+)`", cell)
        if not names:
            continue
        prefix = names[0].split(".")[0]
        documented.update(prefix + n if n.startswith(".") else n for n in names)
    assert documented and documented <= set(lk.BUILTIN)


# origin → 类别：覆盖 origins.TIER 的全部来源，再加 subagent / workflow（TIER 之外的来源）
EXPECT_ORIGIN = {
    "chat": "chat.main", "feed": "chat.main", "user": "chat.main", "upload": "chat.main", "artifact": "chat.main", "inspiration": "chat.main",
    "card_confirm": "chat.main", "handoff": "chat.handoff", "todo": "chat.todo", "workflow_done": "workflow.done", "idea": "idea.execute",
    "schedule": "task.schedule", "hook": "task.schedule", "workflow": "chat.subagent", "comm": "comm.reply",
    "proactive": "proactive.delivery", "proactive_work": "proactive.act", "subagent": "chat.subagent",
}


def test_origin_table_covers_every_origin_and_every_target_is_registered():
    assert set(TIER) <= set(EXPECT_ORIGIN)
    for origin, kind in EXPECT_ORIGIN.items():
        assert lk.kind_for_origin(origin) == kind, origin
        assert kind in lk.BUILTIN
    assert set(lk.ORIGIN_KIND) <= set(EXPECT_ORIGIN)  # voice 没有表项（V05 删来源），取不到落 chat.main，与上面期望一致
    assert lk.kind_for_origin("没见过") == lk.kind_for_origin(None) == "chat.main"


@pytest.mark.parametrize("origin", sorted(EXPECT_ORIGIN))
async def test_run_turn_without_llm_kind_lands_on_the_kind_of_its_origin(app, fake_llm, monkeypatch, origin):
    """假模型下 run_turn(origin=X) 不带 llm_kind：回合循环取的类别 == ORIGIN_KIND 的表；按来源落的类别不改调用点传的 role；记账上下文里带着这个类别。"""
    from pam.turn import agent as agent_mod
    from pam.store import ledger

    asked: list[str] = []
    seen_ctx: list = []
    real = agent_mod.kind_cfg

    def spy(a, kind):
        asked.append(kind)
        return real(a, kind)

    monkeypatch.setattr(agent_mod, "kind_cfg", spy)
    orig_chat = fake_llm.chat

    async def chat(messages, *, role="chat", **kw):
        seen_ctx.append((role, (ledger.CTX.get() or {}).get("kind")))
        return await orig_chat(messages, role=role, **kw)

    monkeypatch.setattr(fake_llm, "chat", chat)
    fake_llm.push("好的")
    out = await app.agent.run_turn("你好", session_id="main", origin=origin, role="tasks")
    assert out["status"] in ("done", "nothing_to_do", "max_steps")
    assert asked and set(asked) == {EXPECT_ORIGIN[origin]}
    assert seen_ctx and {k for _, k in seen_ctx} == {EXPECT_ORIGIN[origin]}
    assert {r for r, _ in seen_ctx} == {"tasks"}  # 来源落的类别不改调用点的 role


async def test_explicit_llm_kind_wins_over_origin_and_sets_role_from_registry(app, fake_llm, monkeypatch):
    from pam.store import ledger

    seen: list = []
    orig_chat = fake_llm.chat

    async def chat(messages, *, role="chat", **kw):
        seen.append((role, (ledger.CTX.get() or {}).get("kind")))
        return await orig_chat(messages, role=role, **kw)

    monkeypatch.setattr(fake_llm, "chat", chat)
    fake_llm.push("好的")
    await app.agent.run_turn("你好", session_id="main", origin="chat", llm_kind="chat.todo")
    assert seen and set(seen) == {("chat", "chat.todo")}


async def test_three_entrances_put_the_kind_into_the_ledger_context(app, fake_llm, monkeypatch):
    """三类入口（kind_call.chat / 管线 wf.model / 回合）进入时 CTX 里都有类别。"""
    from pam.store import ledger

    seen: dict[str, str | None] = {}
    orig_chat = fake_llm.chat

    async def chat(messages, *, role="chat", **kw):
        seen["last"] = (ledger.CTX.get() or {}).get("kind")
        return await orig_chat(messages, role=role, **kw)

    monkeypatch.setattr(fake_llm, "chat", chat)
    fake_llm.push("{}")
    await kind_call.chat(fake_llm, lk.kind_cfg(app, "option.supply"), [{"role": "user", "content": "x"}], role="subagent")
    assert seen["last"] == "option.supply"
    fake_llm.push(json.dumps({"x": "1"}))
    wf = Workflow(app, "demo")
    await wf.model("judge", role="subagent", schema={"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}, task="做一步", llm_kind="chat.vet")
    assert seen["last"] == "chat.vet"
    seen.clear()
    await kind_call.attempts(lk.kind_cfg(app, "goal.title"), lambda: chat([], role="tasks"))
    assert seen["last"] == "goal.title"


# 新类别的默认值 == 改动前调用点的实参（逐项写死：role、温度、输出长度、超时、工具、输出格式）
OLD_ARGS = {
    "chat.handoff": dict(role="chat"),                                      # agent.py 交回：role="chat"
    "chat.todo": dict(role="chat"),                                         # agent.py 清单续跑：role="chat"
    "chat.vet": dict(role="subagent", temperature=0.0, max_tokens=1800, timeout_s=25.0, tools=(), mode="json", retry=0),  # vet.DEFAULTS 原值
    "comm.reply": dict(role="chat"),                                        # comm.py：dst 是子任务时调用点传 subagent，其余 chat
    "hybrid.turn": dict(role="chat"),                                       # run_turn 默认 role
    "proactive.exit_turn": dict(role="chat"),
    "workflow.done": dict(role="chat"),                                     # workflows 做完通知：role="chat"
    "workflow.agent_step": dict(role="subagent"),                           # subagents.run_step：role="subagent"
    "workflow.structure": dict(role="subagent"),                            # _structured：role="subagent"，没传温度 / 长度
    "source.probe": dict(role="chat", max_tokens=400),                      # llm.probe：role="chat"、max_tokens=400
    "share.forward": dict(role="share"),                                    # forward.py：role="share"，参数全来自朋友的请求
    "option.supply": dict(role="subagent", temperature=0.1, max_tokens=300, timeout_s=20.0, tools=(), mode="json"),  # tools.toml [options] 原值（300 / 20）
}


@pytest.mark.parametrize("kind", sorted(OLD_ARGS))
def test_new_kind_defaults_equal_the_old_call_site_args(kind):
    want = OLD_ARGS[kind]
    c = lk.kind_cfg(None, kind)
    assert c.role == want["role"]
    assert c.params == lk.Params(want.get("temperature"), want.get("max_tokens"), want.get("timeout_s"))
    assert c.allowed_tools == want.get("tools")
    assert c.output.mode == want.get("mode", "free" if kind not in ("workflow.structure",) else "schema")
    assert c.retry.max == want.get("retry")
    assert c.model == "" and c.locked == (kind == "share.forward")


def test_option_supply_and_vet_no_longer_read_their_old_config_keys():
    from pam.turn import option_agent, vet
    from pam.base.design import policy

    src = (SRC / "turn/option_agent.py").read_text(encoding="utf-8") + (SRC / "turn/vet.py").read_text(encoding="utf-8")
    for old in ("agent_max_tokens", "agent_timeout_s"):
        assert old not in src and old not in (SRC / "prompts" / "policies" / "tools.toml").read_text(encoding="utf-8")
    assert not {"model", "role", "params", "allowed_tools", "output", "retry"} & set(vet.DEFAULTS)
    assert policy("tools").get("options.agent_timeout_s") is None and option_agent.kind_cfg is lk.kind_cfg


async def test_probe_and_share_test_send_the_shared_probe_question(app, monkeypatch):
    from pam.base.model_ports import PROBE_QUESTION
    from pam.model.llm import LLMClient

    seen = []

    async def chat(client, cfg, messages, **kw):
        seen.append((cfg.kind, messages, kw))
        return SimpleNamespace(text="42", provider="fake")

    monkeypatch.setattr(kind_call, "chat", chat)
    client = LLMClient(app.cfg)
    try:
        assert (await client.probe("probe-model"))[0] is True
        assert (await app.model_sources._share_test({"id": "shared-test"}))["ok"] is True
    finally:
        await client.aclose()
    assert [kind for kind, _, _ in seen] == ["source.probe", "source.test"]
    assert all(messages == [{"role": "user", "content": PROBE_QUESTION}] for _, messages, _ in seen)
    assert all(kw["fallback"] is False for _, _, kw in seen)
