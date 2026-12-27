"""W2-T4 付费防火墙（硬闸）：可信本地免费 / 明确朋友共享才 unlimited_eligible。

覆盖：
- localhost 带 API key 的付费代理、未知局域网/公网自定义端点绝不算 unlimited_eligible（kind == OWN 不等于免费）；
- 明确的朋友共享与可信本地直连引擎才 unlimited_eligible；
- auto_expanded=True 时本地免费来源不可用 / 被占用 / 额度耗尽 / 429 限流，永不自动改走付费 key，
  即使 models.paid_fallback=allow；同时保留普通请求的 paid_fallback 行为；
- 429 / 额度耗尽触发干净的冷却并切到下一个合格本地层级。
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from aiohttp import web

from pam.app import App
from pam.conf.config import PLATFORM, SRC_PREFIX, Provider, load_config
from pam.model import compute_kind as ck, model_sources
from pam.model.llm import LLMClient, LLMError


class FakeOpenAI:
    def __init__(self):
        self.mode: dict[str, str] = {}
        self.calls: list[str] = []
        self.started: dict[str, asyncio.Event] = {}
        self.gates: dict[str, asyncio.Event] = {}

    async def models(self, req: web.Request) -> web.Response:
        return web.json_response({"data": []})

    async def handle(self, req: web.Request) -> web.StreamResponse:
        path = req.match_info["path"]
        body = await req.json()
        self.calls.append(path)
        mode = self.mode.get(path, "ok")
        if mode == "hold":
            if path in self.started:
                self.started[path].set()
            gate = self.gates.get(path)
            if gate is not None:
                await gate.wait()
        if mode == "429":
            return web.json_response({"error": {"message": "rate limit exceeded"}}, status=429, headers={"Retry-After": "1"})
        if mode == "quota":
            return web.json_response({"error": {"message": "insufficient_quota"}}, status=402)
        if mode == "down":
            return web.json_response({"error": "engine restarting"}, status=503)
        return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": f"来自 {path}"},
                                                                       "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}})


@pytest.fixture
async def server():
    fake = FakeOpenAI()
    wa = web.Application()
    wa.router.add_post("/{path}/v1/chat/completions", fake.handle)
    wa.router.add_get("/{path}/v1/models", fake.models)
    runner = web.AppRunner(wa)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    fake.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    yield fake
    await runner.cleanup()


def make_app(data_dir) -> App:
    cfg = load_config(data_dir)
    cfg.probe_ttl_s, cfg.max_retries = 0, 0
    return App(cfg, llm_factory=LLMClient)


@pytest.fixture
async def mapp(tmp_path):
    a = make_app(tmp_path / "pam")
    yield a
    await a.llm.aclose()
    await a.close()


def set_sources(app, server, order: list[str], paid: set[str], monkeypatch, **extra) -> None:
    items = []
    for p in order:
        item = {"id": p, "name": f"来源{p}", "preset": "custom", "base_url": f"{server.url}/{p}/v1",
                "model": f"m-{p}", "key": None, **extra}
        if p not in paid:
            item.setdefault("engine", "vllm")  # 已发现的本地推理引擎（引擎探测确认）
        items.append(item)
    app.db.kv_set("models.sources", json.dumps({"items": items, "order": order + [PLATFORM], "disabled": [PLATFORM]}))
    monkeypatch.setattr("pam.model.model_sources.is_paid", lambda u: any(f"/{p}/v1" in u for p in paid))
    app.model_sources.sync(force=True)


def clear_down(llm: LLMClient) -> None:
    for k in list(llm._down):
        llm._down.pop(k)


MSGS = [{"role": "user", "content": "hi"}]


async def test_localhost_paid_proxy_and_untrusted_endpoints_are_not_unlimited_eligible(mapp, server, tmp_path, monkeypatch):
    # 通过来源簿建的 localhost 付费代理（is_paid 标为付费）与真正本机无 key 引擎
    set_sources(mapp, server, ["free", "paid"], {"paid"}, monkeypatch)
    free = next(x for x in mapp.model_sources.view(refresh=False)["sources"] if x["id"] == "free")
    paid = next(x for x in mapp.model_sources.view(refresh=False)["sources"] if x["id"] == "paid")
    assert free["unlimited_eligible"] is True and free["cost_class"] == "trusted_local_free"
    assert free["resource"] == {"resource_id": "engine:free", "max_inflight": 2, "auto": True}
    assert paid["unlimited_eligible"] is False and paid["cost_class"] == "paid_key"
    assert paid["resource"] is None
    assert mapp.model_sources.source_info(SRC_PREFIX + "paid")["unlimited_eligible"] is False
    assert mapp.model_sources.source_info(SRC_PREFIX + "free")["unlimited_eligible"] is True

    # localhost + API key（真实 is_paid=false，kind==OWN）：仍是付费代理，绝不当作免费
    key_file = tmp_path / "proxy.key"
    key_file.write_text("sk-local-proxy", encoding="utf-8")
    local_key_proxy = Provider(name="user:proxy#p1", base_url="http://127.0.0.1:8080/v1", token_file=key_file,
                               models=["src:p1"], upstream={"src:p1": "gpt"}, user=True)
    assert model_sources.is_paid(local_key_proxy.base_url) is False
    assert ck.provider_kind(local_key_proxy) == "own"  # 既有计费分类仍是 own
    assert ck.is_trusted_local_inference(local_key_proxy) is False
    assert ck.is_unlimited_eligible(local_key_proxy) is False
    assert ck.cost_class(local_key_proxy) == "paid_key"

    # 未知局域网端点（无 key 也没有引擎事实/受管标记）→ 未知，不算可信本地免费
    lan_unknown = Provider(name="user:lan#p2", base_url="http://192.168.50.10:8000/v1", token_file=None,
                           models=["src:p2"], upstream={"src:p2": "m"}, user=True)
    assert ck.is_trusted_local_inference(lan_unknown) is False
    assert ck.is_unlimited_eligible(lan_unknown) is False
    assert ck.cost_class(lan_unknown) == "paid_key"

    # 公网自定义端点 → 明确付费
    cloud = Provider(name="user:cloud#p3", base_url="https://api.example.com/v1", token_file=key_file,
                     models=["src:p3"], upstream={"src:p3": "m"}, user=True)
    assert ck.is_trusted_local_inference(cloud) is False
    assert ck.is_unlimited_eligible(cloud) is False and ck.cost_class(cloud) == "paid_key"

    # 未验证的本机无凭据回环代理（可能转给云端）：不算可信本地免费
    loopback_unknown = Provider(name="user:proxy#p5", base_url="http://127.0.0.1:18080/v1", token_file=None,
                                models=["src:p5"], upstream={"src:p5": "m"}, user=True)
    assert ck.is_trusted_local_inference(loopback_unknown) is False
    assert ck.is_unlimited_eligible(loopback_unknown) is False
    assert ck.cost_class(loopback_unknown) == "paid_key"

    # 已发现的本地引擎（strata / llamacpp / ollama / vllm / sglang）或引擎事实：才算可信本地免费
    for kind in ("strata", "llamacpp", "ollama", "vllm", "sglang"):
        eng = Provider(name=f"user:{kind}#{kind}", base_url="http://127.0.0.1:11434/v1", token_file=None,
                       models=[f"src:{kind}"], upstream={f"src:{kind}": "qwen"}, user=True)
        eng.engine_kind = kind
        assert ck.is_trusted_local_inference(eng) is True, kind
        assert ck.is_unlimited_eligible(eng) is True and ck.cost_class(eng) == "trusted_local_free"
    for fact in ({"engine_ctx": 32768}, {"auto_concurrency": 4}, {"engine_gpus": "NVIDIA GeForce RTX 4090"}):
        local_fact = Provider(name="user:fact#p6", base_url="http://127.0.0.1:11434/v1", token_file=None,
                              models=["src:p6"], upstream={"src:p6": "qwen"}, user=True)
        for k, v in fact.items():
            setattr(local_fact, k, v)
        assert ck.is_trusted_local_inference(local_fact) is True, fact

    local = Provider(name="user:local#p4", base_url="http://127.0.0.1:11434/v1", token_file=None,
                     models=["src:p4"], upstream={"src:p4": "qwen"}, user=True)
    local.engine_kind = "ollama"
    assert ck.is_trusted_local_inference(local) is True
    assert ck.is_unlimited_eligible(local) is True and ck.cost_class(local) == "trusted_local_free"
    friend = Provider(name="share:老王#s1", base_url="https://relay.example/share/v1", token_file=None,
                      sign=lambda m, u, b: {}, friend=True, models=["src:s1"], upstream={"src:s1": "m"}, user=True)
    assert ck.is_trusted_local_inference(friend) is False
    assert ck.is_unlimited_eligible(friend) is True and ck.cost_class(friend) == "friend_share"
    assert ck.COST_RANK["trusted_local_free"] < ck.COST_RANK["friend_share"] < ck.COST_RANK["external_subscription_agent"] < ck.COST_RANK["paid_key"]


async def test_unauthenticated_loopback_proxy_source_is_not_unlimited_eligible(mapp, server, monkeypatch):
    """未验证的 localhost 无凭据代理（可能转给云端 API）经来源簿建出来也不能是 trusted_local_free。"""
    mapp.db.kv_set("models.sources", json.dumps({
        "items": [{"id": "proxy", "name": "本机未知代理", "preset": "custom", "base_url": f"{server.url}/proxy/v1",
                   "model": "m-proxy", "key": None}],
        "order": ["proxy", PLATFORM], "disabled": [PLATFORM],
    }))
    monkeypatch.setattr("pam.model.model_sources.is_paid", lambda u: False)
    mapp.model_sources.sync(force=True)
    row = next(x for x in mapp.model_sources.view(refresh=False)["sources"] if x["id"] == "proxy")
    assert row["unlimited_eligible"] is False and row["cost_class"] == "paid_key"
    assert mapp.model_sources.source_info(SRC_PREFIX + "proxy")["unlimited_eligible"] is False


async def test_auto_expanded_hard_blocks_paid_even_with_policy_allow(mapp, server, monkeypatch):
    llm = mapp.llm
    set_sources(mapp, server, ["free", "paid"], {"paid"}, monkeypatch)
    # 普通请求：paid_fallback=allow 仍按原行为改用付费（保留既有付费授权）
    server.mode["free"] = "down"
    mapp.model_sources.set_paid_policy("allow")
    r = await llm.chat(MSGS)
    assert r.text == "来自 paid" and server.calls == ["free", "paid"]
    clear_down(llm)
    server.calls.clear()

    # 自动扩展：即使 allow，也绝不退到付费 key
    server.mode["free"] = "down"
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS, auto_expanded=True)
    assert ei.value.kind == "paid_fallback_needs_ok"
    assert "paid" not in server.calls
    assert ei.value.paid_source["id"] == "paid"

    # request_plan 直接检查：付费候选进入 held 而不是可执行 models
    clear_down(llm)
    plan = llm.request_plan("subagent", None, allow_cloud_images=None, auto_expanded=True)
    assert SRC_PREFIX + "paid" not in plan["models"]
    assert any(h.get("auto_expanded_blocked") for h in plan["held"])


async def test_auto_expanded_reports_actual_paid_user_source_not_platform_shell(mapp, server, monkeypatch):
    ms = mapp.model_sources
    key = ms._seal("paid", "sk-local-proxy-1234")
    items = [
        {"id": "free", "name": "免费本地", "preset": "custom", "base_url": f"{server.url}/free/v1",
         "model": "m-free", "key": None, "engine": "vllm"},
        {"id": "paid", "name": "本机付费代理", "preset": "custom", "base_url": f"{server.url}/paid/v1",
         "model": "m-paid", "key": key, "key_hint": "1234"},
    ]
    mapp.db.kv_set("models.sources", json.dumps({"items": items, "order": ["free", "paid", PLATFORM], "disabled": [PLATFORM]}))
    monkeypatch.setattr("pam.model.model_sources.is_paid", lambda u: False)  # localhost 付费代理：不是公网地址，但带 key
    ms.sync(force=True)
    server.mode["free"] = "down"
    with pytest.raises(LLMError) as ei:
        await mapp.llm.chat(MSGS, auto_expanded=True)
    assert ei.value.kind == "paid_fallback_needs_ok"
    assert ei.value.paid_source == {"id": "paid", "name": "本机付费代理"}  # 不能误报成目录里的 platform 壳
    assert "paid" not in server.calls


async def test_auto_expanded_unconfigured_platform_shell_is_not_paid_source(mapp):
    mapp.db.kv_set("models.sources", json.dumps({"items": [], "order": [], "disabled": [PLATFORM]}))
    mapp.model_sources.sync(force=True)
    with pytest.raises(LLMError) as ei:
        await mapp.llm.chat(MSGS, auto_expanded=True)
    assert ei.value.kind == "no_source"
    assert (getattr(ei.value, "paid_source", None) or {}).get("id") != PLATFORM


async def test_autonomous_subagent_call_enforces_auto_expanded_paid_firewall(mapp, server, monkeypatch):
    set_sources(mapp, server, ["free", "paid"], {"paid"}, monkeypatch)
    mapp.model_sources.set_paid_policy("allow")
    server.mode["free"] = "down"
    res = await mapp.agent.run_turn("你好", session_id="main", origin="subagent", role="subagent")
    assert res["status"] == "error"
    assert "paid" not in server.calls  # 自主子任务调用也不能改走付费来源


async def test_auto_expanded_preserves_explicit_user_selected_paid_model(mapp, server, monkeypatch):
    set_sources(mapp, server, ["free", "paid"], {"paid"}, monkeypatch)
    server.mode["free"] = "down"
    r = await mapp.llm.chat(MSGS, model=SRC_PREFIX + "paid", auto_expanded=True)
    assert r.text == "来自 paid" and server.calls == ["paid"]  # 用户点名选中的付费模型仍可用


async def test_auto_expanded_paid_firewall_when_local_busy(mapp, server, monkeypatch):
    # 免费本地来源物理并发上限 1：一个请求占着时，另一个自动扩展请求排队等本地，绝不改走付费 key
    set_sources(mapp, server, ["free", "paid"], {"paid"}, monkeypatch,
                resource_id="engine:free-gpu", max_inflight=1, resource_auto=False)
    llm = mapp.llm
    server.mode["free"] = "hold"
    server.started["free"] = asyncio.Event()
    server.gates["free"] = asyncio.Event()
    first = asyncio.create_task(llm.chat(MSGS, auto_expanded=True))
    await asyncio.wait_for(server.started["free"].wait(), 5)
    second = asyncio.create_task(llm.chat(MSGS, auto_expanded=True))
    await asyncio.sleep(0.1)
    assert not second.done()
    assert "paid" not in server.calls
    server.gates["free"].set()
    r1, r2 = await asyncio.wait_for(asyncio.gather(first, second), 10)
    assert r1.text == r2.text == "来自 free"
    assert "paid" not in server.calls


async def test_auto_expanded_paid_firewall_when_local_exhausted(mapp, server, monkeypatch):
    set_sources(mapp, server, ["free", "paid"], {"paid"}, monkeypatch)
    llm = mapp.llm
    server.mode["free"] = "down"
    with pytest.raises(LLMError):
        await llm.chat(MSGS, auto_expanded=True)
    # 下一次本地来源还在冷却：仍不碰付费 key
    server.calls.clear()
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS, auto_expanded=True)
    assert ei.value.kind == "paid_fallback_needs_ok"
    assert "paid" not in server.calls

    # 本地被限流 / 额度耗尽冷却：付费仍为 0 次请求
    clear_down(llm)
    server.mode["free"] = "quota"
    server.calls.clear()
    with pytest.raises(LLMError):
        await llm.chat(MSGS, auto_expanded=True)
    assert "paid" not in server.calls
    pfree = next(p.name for p in mapp.cfg.providers if p.name.endswith("#free"))
    assert llm.down_reason(pfree) == "quota"
    assert llm.down_until(pfree) > time.monotonic()


@pytest.mark.parametrize("mode,reason", [("429", "rate"), ("quota", "quota")])
async def test_429_and_quota_fail_over_cleanly_to_next_local_tier(mapp, server, monkeypatch, mode, reason):
    set_sources(mapp, server, ["free1", "free2", "paid"], {"paid"}, monkeypatch)
    llm = mapp.llm
    server.mode["free1"] = mode
    r = await llm.chat(MSGS, auto_expanded=True)
    assert r.text == "来自 free2"
    assert server.calls == ["free1", "free2"]
    assert "paid" not in server.calls
    p1 = next(p.name for p in mapp.cfg.providers if p.name.endswith("#free1"))
    keys = [p1, f"{p1}|{SRC_PREFIX}free1"]
    assert any(llm.down_reason(k) == reason for k in keys)
    assert any(llm.down_until(k) > time.monotonic() for k in keys)

    # 冷却后下一次自动扩展直接走 free2，不再撞已冷却的 free1，更不碰付费
    server.calls.clear()
    r2 = await llm.chat(MSGS, auto_expanded=True)
    assert r2.text == "来自 free2" and server.calls == ["free2"]


async def test_kind_call_plan_and_switch_respect_paid_firewall(mapp, server, monkeypatch):
    """回归：免费主力不支持 json_schema 而付费备用支持时，kind_call.plan / ask_json / switch_target
    在 paid_fallback=ask/never、bg_paid=off 或 auto_expanded=True 下绝不能跳到付费备用绕过 skip_hold。"""
    from pam.model import kind_call
    from pam.model.llm_kinds import KindCfg

    set_sources(mapp, server, ["free", "paid"], {"paid"}, monkeypatch)
    # 仅付费备用支持 json_schema，免费主力仅支持 tool/提示词降级
    monkeypatch.setattr(mapp.cfg, "structured_mode", lambda m: "json_schema" if m == "src:paid" else "tool")
    schema = {
        "type": "json_schema",
        "json_schema": {
            "name": "opt",
            "strict": True,
            "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
        },
    }
    fg_cfg = KindCfg(role="subagent", kind="option.supply", require=("json_schema",))
    bg_cfg = KindCfg(role="feed_writer", kind="feed.write", require=("json_schema",))

    # 1) paid_fallback = ask（默认）：前台 subagent 与后台 feed_writer 均留在免费主力降级执行，不跳付费
    mapp.model_sources.set_paid_policy("ask")
    pl_fg = await kind_call.plan(mapp, fg_cfg, role="subagent", schema=schema)
    assert pl_fg.model is None and pl_fg.json_mode is False and pl_fg.response_format is None
    assert kind_call.switch_target(mapp, fg_cfg, "subagent", "src:free") is None
    pl_bg = await kind_call.plan(mapp, bg_cfg, role="feed_writer", schema=schema)
    assert pl_bg.model is None and pl_bg.json_mode is False and pl_bg.response_format is None
    assert kind_call.switch_target(mapp, bg_cfg, "feed_writer", "src:free") is None

    # 端到端 ask_json：即使免费主力输出非 JSON 触发重试与 switch_target，也绝不请求 paid
    server.calls.clear()
    res = await kind_call.ask_json(mapp, fg_cfg, [{"role": "user", "content": "hi"}], role="subagent", schema=schema)
    assert res is None
    assert "paid" not in server.calls and server.calls and all(c == "free" for c in server.calls)

    # 2) paid_fallback = never：同样绝不跳付费
    mapp.model_sources.set_paid_policy("never")
    pl_never = await kind_call.plan(mapp, fg_cfg, role="subagent", schema=schema)
    assert pl_never.model is None and pl_never.json_mode is False

    # 3) paid_fallback = allow，但 auto_expanded=True 或后台角色（bg_paid=off / own>paid）：仍硬拦付费
    mapp.model_sources.set_paid_policy("allow")
    pl_auto = await kind_call.plan(mapp, fg_cfg, role="subagent", schema=schema, auto_expanded=True)
    assert pl_auto.model is None and pl_auto.json_mode is False
    assert kind_call.switch_target(mapp, fg_cfg, "subagent", "src:free", auto_expanded=True) is None
    pl_bg_allow = await kind_call.plan(mapp, bg_cfg, role="feed_writer", schema=schema)
    assert pl_bg_allow.model is None and pl_bg_allow.json_mode is False

    # 4) paid_fallback = allow 且普通前台（auto_expanded=False）：按用户授权允许能力跳选
    pl_fg_allow = await kind_call.plan(mapp, fg_cfg, role="subagent", schema=schema)
    assert pl_fg_allow.model == "src:paid" and pl_fg_allow.json_mode is True


async def test_auto_expanded_scope_propagates_through_workflows_and_nested_calls(mapp, server, monkeypatch):
    """回归：auto_expanded_scope 通过 ContextVar 贯通 kind_call.plan / switch_target / workflows._structured / llm.chat，
    即使 paid_fallback=allow 也不会在自主扩展链路中切到付费备用。"""
    from pam.model import kind_call
    from pam.model.llm import auto_expanded_scope
    from pam.model.llm_kinds import KindCfg

    set_sources(mapp, server, ["free", "paid"], {"paid"}, monkeypatch)
    monkeypatch.setattr(mapp.cfg, "structured_mode", lambda m: "json_schema" if m == "src:paid" else "tool")
    mapp.model_sources.set_paid_policy("allow")
    schema = {
        "type": "json_schema",
        "json_schema": {
            "name": "wf",
            "strict": True,
            "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
        },
    }
    fg_cfg = KindCfg(role="subagent", kind="workflow.structure", require=("json_schema",))

    pl_out = await kind_call.plan(mapp, fg_cfg, role="subagent", schema=schema)
    assert pl_out.model == "src:paid"

    with auto_expanded_scope(True):
        pl_in = await kind_call.plan(mapp, fg_cfg, role="subagent", schema=schema)
        assert pl_in.model is None and pl_in.json_mode is False
        assert kind_call.switch_target(mapp, fg_cfg, "subagent", "src:free") is None
        server.calls.clear()
        await kind_call.ask_json(mapp, fg_cfg, [{"role": "user", "content": "hi"}], role="subagent", schema=schema)
        assert "paid" not in server.calls
        server.mode["free"] = "down"
        clear_down(mapp.llm)
        server.calls.clear()
        with pytest.raises(LLMError) as ei:
            await mapp.llm.chat(MSGS, role="subagent")
        assert ei.value.kind == "paid_fallback_needs_ok" and "paid" not in server.calls
