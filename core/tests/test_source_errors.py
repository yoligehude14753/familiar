# 模型来源出错分清楚（T-248）、结构化输出按实际来源选（T-249）、两端同时改不互相覆盖（T-250）、平台行与没有可用来源（T-251）。全用假后端。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import json
import time

import pytest
from aiohttp import web

from pam.conf.config import NO_SOURCE, PLATFORM
from pam.model.llm import CHAT_CONTEXT_ROLES, LEARNED_CTX_RATIO, LLMClient, LLMError
from pam.model.model_errors import explain
from pam.model.tokens import estimate_budget
from pam.base.rpc_base import RpcError


class Fake:
    """/<path>/v1/chat/completions：mode[path] 决定怎么回。ok 回「来自 <path>」（带 tools 时回一个工具调用）；
    auth 401；quota 429 insufficient_quota；rate 429 限流；down 503；ctx:<n> 消息 JSON 超过 n 字回 400 上下文超长；
    silent:<n> 超过 n 字时静默超限（finish_reason=length、无输出、prompt_tokens 顶到窗口）；short_length 以 length 收尾但输入很小。"""

    def __init__(self):
        self.mode: dict[str, str] = {}
        self.calls: list[tuple[str, dict]] = []

    async def models(self, req: web.Request) -> web.Response:
        return web.json_response({"data": []})

    async def handle(self, req: web.Request) -> web.Response:
        path = req.match_info["path"]
        body = await req.json()
        self.calls.append((path, body))
        m = self.mode.get(path, "ok")
        if m == "auth":
            return web.json_response({"error": {"message": "Incorrect API key provided", "code": "invalid_api_key"}}, status=401)
        if m == "quota":
            return web.json_response({"error": {"message": "You exceeded your current quota", "code": "insufficient_quota"}}, status=429)
        if m == "rate":
            return web.json_response({"error": {"message": "Rate limit reached"}}, status=429)
        if m == "down":
            return web.json_response({"error": "engine restarting"}, status=503)
        if m.startswith("ctx:") and len(json.dumps(body["messages"], ensure_ascii=False)) > int(m[4:]):
            return web.json_response({"error": {"message": "This model's maximum context length is 4096 tokens", "code": "context_length_exceeded"}}, status=400)
        if m.startswith("silent:") and len(json.dumps(body["messages"], ensure_ascii=False)) > int(m[7:]):
            # 静默超限：不报错，以 length 收尾、没有输出，输入 token 顶到窗口（默认档 256k）
            return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": ""}, "finish_reason": "length"}],
                                      "usage": {"prompt_tokens": 260000, "completion_tokens": 0}})
        if m == "short_length":
            return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": ""}, "finish_reason": "length"}],
                                      "usage": {"prompt_tokens": 3, "completion_tokens": 0}})
        msg: dict = {"role": "assistant", "content": f"来自 {path}"}
        if body.get("tools"):
            name = body["tools"][0]["function"]["name"]
            msg = {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": name, "arguments": "{\"city\": \"上海\"}"}}]}
        return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                                  "usage": {"prompt_tokens": 3, "completion_tokens": 2}})

    def paths(self) -> list[str]:
        return [p for p, _ in self.calls]


@pytest.fixture
async def server():
    fake = Fake()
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


def real_llm(app) -> LLMClient:
    app.cfg.probe_ttl_s, app.cfg.max_retries = 0, 0
    llm = LLMClient(app.cfg, sources=app.model_sources)
    app.llm = llm
    return llm


def put(app, server, order: list[str], **extra) -> None:
    items = [{"id": p, "name": f"来源{p.upper()}", "preset": "custom", "base_url": f"{server.url}/{p}/v1", "model": f"m-{p}", "key": None,
              **(extra.get(p) or {})} for p in order]
    app.db.kv_set("models.sources", json.dumps({"items": items, "order": order + [PLATFORM], "disabled": [PLATFORM]}))
    app.model_sources.sync(force=True)


def row(app, sid: str) -> dict:
    return next(r for r in app.model_sources.view(refresh=False)["sources"] if r["id"] == sid)


MSGS = [{"role": "user", "content": "hi"}]


async def test_bad_key_cools_marks_list_and_edit_clears(app, server):
    llm = real_llm(app)
    put(app, server, ["a", "b"])
    server.mode["a"] = "auth"
    assert (await llm.chat(MSGS)).text == "来自 b"
    assert row(app, "a")["cooling"] is True and row(app, "a")["cool_why"] == "auth"
    server.calls.clear()
    assert (await llm.chat(MSGS)).text == "来自 b"
    assert server.paths() == ["b"]  # 坏 key 不再每次先撞一下
    server.mode["a"] = "ok"  # 用户去服务商那里换好了 key，编辑保存
    r = await app.model_sources.set({"id": "a", "base_url": f"{server.url}/a/v1", "model": "m-a"})
    assert r["saved"] is True
    assert row(app, "a")["cooling"] is False and row(app, "a")["cool_why"] is None
    server.calls.clear()
    assert (await llm.chat(MSGS)).text == "来自 a"


async def test_rate_limit_switches_and_marks(app, server):
    llm = real_llm(app)
    put(app, server, ["a", "b"])
    server.mode["a"] = "rate"
    assert (await llm.chat(MSGS)).text == "来自 b"
    assert row(app, "a")["cool_why"] == "rate"
    assert server.paths().count("a") == 1  # 有别的来源时不在被限流的那条上等着重试


async def test_quota_on_last_source_does_not_wait_like_rate_limit(app, server):
    llm = real_llm(app)
    put(app, server, ["a"])
    server.mode["a"] = "quota"
    t0 = time.monotonic()
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS)
    assert time.monotonic() - t0 < 5  # 不按限流等满 90 秒
    assert explain(ei.value)["kind"] == "quota"
    assert server.paths() == ["a"]
    assert row(app, "a")["cool_why"] == "quota"


async def test_all_fail_lists_each_source(app, server):
    llm = real_llm(app)
    put(app, server, ["a", "b"])
    server.mode.update(a="auth", b="quota")
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS)
    info = explain(ei.value)
    assert [s["name"] for s in info["sources"]] == ["来源A", "来源B"]
    assert [s["kind"] for s in info["sources"]] == ["auth", "quota"]
    assert "来源A" in info["message"] and "来源B" in info["message"] and "key" in info["message"] and "额度" in info["message"]


def long_msgs() -> list[dict]:
    """约 2500 token（estimate_budget）、JSON 约 2350 字的一段对话。"""
    old = [m for i in range(10) for m in ({"role": "user", "content": f"第{i}问" + "长" * 150}, {"role": "assistant", "content": f"第{i}答"})]
    return [{"role": "system", "content": "你是助手"}, *old, {"role": "user", "content": "现在的问题"}]


async def test_pipeline_context_with_no_removable_tools_fails_before_resend(app, server):
    """管线学到上限后仍走最终检查；没有可移除的工具组时报 too_long，不再偷偷删用户正文。"""
    llm = real_llm(app)
    put(app, server, ["a"])
    server.mode["a"] = "ctx:2200"
    msgs = long_msgs()
    with pytest.raises(LLMError) as err:
        await llm.chat(msgs, role="flush")
    assert err.value.kind == "too_long" and len(server.calls) == 1
    assert llm.learned_ctx("src:a") == int(estimate_budget(msgs) * LEARNED_CTX_RATIO)
    server.calls.clear()
    with pytest.raises(LLMError) as err:
        await llm.chat(msgs, role="flush")
    assert err.value.kind == "too_long" and not server.calls


@pytest.mark.parametrize("role", sorted(CHAT_CONTEXT_ROLES))
async def test_context_too_long_raises_for_chat_roles_and_learns(app, server, role):
    """聊天类角色：这一层不裁剪重试，记下学到的上限后直接抛 kind="context"，交回合层强制压缩。"""
    llm = real_llm(app)
    put(app, server, ["a"])
    server.mode["a"] = "ctx:2200"
    msgs = long_msgs()
    with pytest.raises(LLMError) as ei:
        await llm.chat(msgs, role=role)
    assert ei.value.kind == "context"
    assert len(server.calls) == 1  # 没有在这一层重试
    assert llm.learned_ctx("src:a") == int(estimate_budget(msgs) * LEARNED_CTX_RATIO)


async def test_context_error_kind_and_message():
    e = LLMError("HTTP 400: This model's maximum context length is 8192 tokens", 400)
    assert e.kind == "context"
    assert "长度" in explain(e)["message"]


async def test_context_limit_from_test_result(app, server):
    llm = real_llm(app)
    checks = [{"id": "context", "ok": False, "state": "fail", "engine_ctx": 1000, "need_tokens": 80000}]
    put(app, server, ["a"], a={"checks": checks})
    assert llm.ctx_limit("src:a") == 900  # 引擎自报 1000 token × 0.9（测试结果记成字数 1350，按 1.5 字/token 换回 token）
    llm.remember_ctx("某后端", "src:a", 700)
    assert llm.ctx_limit("src:a") == 700  # 与学到的上限取小


async def test_learned_ctx_per_backend_takes_min_and_persists(app):
    llm = real_llm(app)
    assert llm.learned_ctx("m") is None
    assert llm.remember_ctx("后端甲", "m", 1000) == 1000
    assert llm.remember_ctx("后端乙", "m", 500) == 500
    assert llm.remember_ctx("后端甲", "m", 2000) == 1000  # 同一后端 × 模型与已有值取小，不会变大
    assert llm.remember_ctx("后端甲", "其他模型", 300) == 300
    assert llm.learned_ctx("m") == 500  # 该模型所有后端取最小
    assert llm.learned_ctx("其他模型") == 300
    assert llm._ctx_learned == {"后端甲|m": 1000, "后端乙|m": 500, "后端甲|其他模型": 300}  # 键是「后端名|模型」，互不影响
    reopened = LLMClient(app.cfg, sources=app.model_sources)  # 重启后新实例读回落盘的值
    assert reopened.learned_ctx("m") == 500 and reopened.learned_ctx("其他模型") == 300


async def test_silent_overflow_is_treated_as_context(app, server):
    """静默超限：上游以 length 收尾、没有输出、输入接近窗口——聊天类角色上抛 context；管线类学到上限后走最终检查，没有可移除的工具组时报 too_long，不再偷偷删用户正文。"""
    llm = real_llm(app)
    put(app, server, ["a"])
    server.mode["a"] = "silent:2200"
    msgs = long_msgs()
    with pytest.raises(LLMError) as ei:
        await llm.chat(msgs, role="chat")
    assert ei.value.kind == "context" and len(server.calls) == 1
    assert llm.learned_ctx("src:a") == int(estimate_budget(msgs) * LEARNED_CTX_RATIO)

    llm2 = real_llm(app)
    llm2._ctx_learned.clear()
    server.calls.clear()
    with pytest.raises(LLMError) as err:
        await llm2.chat(msgs, role="flush")
    assert err.value.kind == "too_long" and len(server.calls) == 1  # 静默超限一次；学到上限后最终检查放不下，直接报错不重发


async def test_length_finish_far_from_window_is_not_overflow(app, server):
    """以 length 收尾但输入远小于窗口（只是输出被 max_tokens 截了）：照常返回，不当超长。"""
    llm = real_llm(app)
    put(app, server, ["a"])
    server.mode["a"] = "short_length"
    res = await llm.chat(MSGS)
    assert res.finish_reason == "length" and llm.learned_ctx("src:a") is None


async def test_result_usage_carries_tokens_and_model(app, server):
    llm = real_llm(app)
    put(app, server, ["a"])
    res = await llm.chat(MSGS)
    assert res.usage["prompt_tokens"] == 3 and res.usage["completion_tokens"] == 2
    assert res.usage["model"] == "src:a"  # Core 这边实际用的模型标识，回合层写进 meta.usage


async def test_structured_follows_actual_source(app, server):
    """主力支持 json_schema、出错后回退到只支持工具交结果的来源：回退那次不带 json_schema，改用工具交。"""
    llm = real_llm(app)
    put(app, server, ["a", "b"], a={"structured": "json_schema"}, b={"structured": "tool"})
    server.mode["a"] = "down"
    rf = {"type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "object"}}}
    tool = {"type": "function", "function": {"name": "pam__finish_step", "parameters": {"type": "object"}}}
    choice = {"type": "function", "function": {"name": "pam__finish_step"}}
    res = await llm.chat(MSGS, role="test", response_format=rf, structured_tool=(tool, choice))
    a_body = next(b for p, b in server.calls if p == "a")
    b_body = next(b for p, b in server.calls if p == "b")
    assert "response_format" in a_body and "tools" not in a_body
    assert "response_format" not in b_body and b_body["tools"] == [tool] and b_body["tool_choice"] == choice
    assert res.tool_calls and res.tool_calls[0].name.endswith("finish_step")


async def test_edit_conflict_and_no_resurrect(app, server, monkeypatch):
    real_llm(app)
    put(app, server, ["a"])
    ms = app.model_sources
    with pytest.raises(RpcError) as ei:  # 端上拿到的是旧版本：别处已经改过
        await ms.set({"id": "a", "base_url": f"{server.url}/a/v1", "model": "m-a", "rev": 5})
    assert ei.value.code == "conflict"
    r = await ms.set({"id": "a", "base_url": f"{server.url}/a/v1", "model": "m-a2", "rev": 0})
    assert r["saved"] and row(app, "a")["rev"] == 1

    orig = ms.test

    async def deleted_meanwhile(*a, **kw):  # 测试的几十秒里另一端删了这条
        res = await orig(*a, **kw)
        ms.remove("a")
        return res
    monkeypatch.setattr(ms, "test", deleted_meanwhile)
    with pytest.raises(KeyError):
        await ms.set({"id": "a", "base_url": f"{server.url}/a/v1", "model": "m-a3"})
    assert all(s["id"] != "a" for s in ms.view(refresh=False)["sources"])  # 没有复活


async def test_order_conflict(app, server):
    real_llm(app)
    put(app, server, ["a", "b"])
    ms = app.model_sources
    v = ms.view(refresh=False)
    ms.order(["b", "a", PLATFORM], None, v["order_rev"])  # 一端改了顺序
    with pytest.raises(RpcError) as ei:
        ms.order(None, [PLATFORM, "a"], v["order_rev"])  # 另一端拿着旧版本改开关：不覆盖
    assert ei.value.code == "conflict"
    assert [s["id"] for s in ms.view(refresh=False)["sources"]][:2] == ["b", "a"]


async def test_no_platform_row_without_platform_provider_and_no_internal_name(app, server):
    real_llm(app)
    app.cfg.providers = [p for p in app.cfg.providers if p.user]
    put(app, server, ["a"])
    v = app.model_sources.view(refresh=False)
    assert [s["id"] for s in v["sources"]] == ["a"]
    app.cfg.providers.append(type(app.cfg.providers[0])(name="internal-box", base_url=f"{server.url}/p/v1", models=["*"]))
    plat = row(app, PLATFORM)
    assert plat["model"] == app.cfg.base_model_for("chat") and plat["model"]
    assert plat["providers"] == ["p1"] and "internal-box" not in json.dumps(plat) and server.url not in json.dumps(plat)


async def test_module_off_keeps_platform_disabled(app, server):
    real_llm(app)
    put(app, server, ["a"])
    app.modules.set("model_sources", False)
    app.model_sources.sync(force=True)
    assert app.cfg.sources == [NO_SOURCE]  # 用户停用的平台组不被偷偷打开


async def test_removing_last_enabled_reports_none(app, server):
    real_llm(app)
    put(app, server, ["a", "b"])
    ms = app.model_sources
    ms.order(None, [PLATFORM, "b"])
    v = ms.remove("a")
    assert v["none_enabled"] is True and v["usable"] is False


# ---------- M66：「是不是用户本人让做的」只有 tools.source_error 一个函数（档位在权限登记表的 source_tiers）----------
def _said(app, text="好", **turn):
    from pam.base.tool_api import ToolContext

    return ToolContext(session_id="main", origin="chat", turn={"input_id": app.session_store.add_message("main", "user", text), **turn}, turn_id=NO_TURN, allow=ALLOW_ALL)


async def test_grant_refused_after_reading_web_but_works_for_the_user_alone(app):
    from pam.tools import permissions as misc_tools

    web = _said(app, "以后短信都直接发", outside_read="搜索")
    assert "外来内容" in (await misc_tools._perm_grant(app, web, {"channel": "sms"}))["error"]
    ok = _said(app, "随便一句话")  # 不要求原话、不接受 user_said
    out = await misc_tools._perm_grant(app, ok, {"channel": "sms"})  # 只出确认卡；他点了才写 Grant（F07）
    assert out["status"] == "confirm" and not app.db.all("SELECT * FROM grants")
    assert "user_said" not in app.tools.get("permissions.grant").parameters["properties"]


async def test_revoke_tools_are_loose_and_everything_refuses_unattended_turns(app):
    from pam.phone import phone_pay
    from pam.tools import permissions as misc_tools

    ok = _said(app, "以后短信先问我")
    from approval_helpers import confirm_rule

    card = await misc_tools._perm_grant(app, _said(app), {"channel": "sms"})
    await confirm_rule(app, card["approval_id"], "allow_always:channel")
    web = _said(app, "以后短信先问我", outside_read="搜索")
    assert (await misc_tools._perm_revoke(app, web, {"channel": "sms"}))["status"] == "revoked"  # 只会收紧：读过网页照常能撤
    from pam.base.tool_api import ToolContext

    for origin in ("schedule", "proactive"):  # 定时任务、主动消息触发的轮：strict 和 loose 都拒
        bg = ToolContext(session_id="main", origin=origin, turn={"input_id": ok.turn["input_id"]}, turn_id=NO_TURN, allow=ALLOW_ALL)
        assert "error" in await misc_tools._perm_grant(app, bg, {"channel": "email"})
        assert "error" in await misc_tools._perm_revoke(app, bg, {"channel": "sms"})


def test_offering_only_asks_and_never_refuses(app):
    """reply_tools 三处「这一轮给不给模型这个工具」：用户本人触发的轮给，定时 / 主动消息触发的轮不给；不查消息行、不产生拒绝文字。"""
    from pam.turn import reply_tools
    from pam.base.tool_api import ToolContext
    from pam.tools import source_ok

    user, sched = ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), ToolContext(session_id="main", origin="schedule", turn_id=NO_TURN, allow=ALLOW_ALL)
    assert source_ok(user) is True and source_ok(sched) is False
    assert reply_tools.CARD_ACTIONS["card_wait"].available(app, ToolContext(session_id="main", origin="chat", turn={"proactive": {"item_id": "x"}}, turn_id=NO_TURN, allow=ALLOW_ALL))
    assert not reply_tools.CARD_ACTIONS["card_wait"].available(app, ToolContext(session_id="main", origin="schedule", turn={"proactive": {"item_id": "x"}}, turn_id=NO_TURN, allow=ALLOW_ALL))


def test_unregistered_tool_name_fails_loudly(app):
    import pytest as _pytest

    from pam.tools import source_error

    with _pytest.raises(KeyError):
        source_error(app, _said(app), "no.such_tool", "做点什么")


# ---------- M2 / P1-11：平台按实际路径计算健康与凭据；错误解释只列真实尝试过的来源 ----------
async def test_blocked_sources_do_not_say_tried_sources_failed(app, server):
    from pam.model.llm import NETWORK_COOL_S
    from pam.model.runtime_health import FailureEffect

    llm = real_llm(app)
    put(app, server, ["a", "b"])
    llm._maybe_generation()
    a = next(p for p in app.cfg.providers if p.name.endswith("#a"))
    b = next(p for p in app.cfg.providers if p.name.endswith("#b"))
    now = __import__("time").monotonic() + 60
    app.llm._down[a.name] = app.llm._down[b.name] = now
    app.llm.down_why[a.name] = app.llm.down_why[b.name] = "upstream"
    server.calls.clear()
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS)
    assert server.calls == []
    info = explain(ei.value)
    assert ei.value.kind == "upstream" and info["kind"] == "upstream"
    assert "试过的模型来源都没成功" not in info["message"]
    assert not ei.value.per_source if hasattr(ei.value, "per_source") else True
    assert all(u.get("attempted") is False for u in info.get("unavailable_sources") or [])
    assert "暂不可用" in info["message"] or "尚未重试" in info["message"]


async def test_eligible_platform_path_health_credentials_and_earliest_retry(app, server, monkeypatch):
    from pam.conf.config import Provider

    llm = real_llm(app)
    app.cfg.providers = [p for p in app.cfg.providers if p.user]
    missing = tmp = app.cfg.data_dir / "missing-platform.token"
    no_token = Provider("free-local", f"{server.url}/a/v1", None, ["*"])
    need_token = Provider("needs-token", f"{server.url}/b/v1", missing, ["*"])
    app.cfg.providers += [no_token, need_token]
    app.model_sources.sync(force=True)
    v = app.model_sources.view(refresh=False)
    row = next(r for r in v["sources"] if r["id"] == PLATFORM)
    # 一条无需 token 的可用路径 + 一条缺 token 的路径：整组不能被误判成缺凭据
    assert row["credential_state"] in ("not_required", "readable") and row["availability"] != "credential_error"
    assert row["can_test"] is True and row["health"] == "unknown"
    alias = app.cfg.base_model_for("chat")
    # 一条路径成功 -> ready；另一条独立 Provider 冷却不妨碍整组 ready
    llm.health.success([no_token.name, f"{no_token.name}|{alias}"], generation=llm._generation)
    llm.health.cool([need_token.name, f"{need_token.name}|{alias}"], "network", 120.0, generation=llm._generation)
    row = next(r for r in app.model_sources.view(refresh=False)["sources"] if r["id"] == PLATFORM)
    assert row["availability"] == "ready" and row["health"] == "healthy" and not row["cooling"]
    # 两条都冷却：下一次可尝试时间取各路径到期最早的一个
    now = __import__("time").monotonic()
    llm.health.cool([f"{no_token.name}|{alias}"], "network", 30.0, generation=llm._generation)
    row = next(r for r in app.model_sources.view(refresh=False)["sources"] if r["id"] == PLATFORM)
    assert row["availability"] == "offline" and row["health"] == "cooling" and row["cooling"]
    retry_s = row["retry_after_s"]
    assert retry_s is not None and 20 <= retry_s <= 40  # 取最早到期（30s），不是较晚的 120s
    # 全部不可用路径：保留实际原因 blocked，不弹付费确认
    app.cfg.providers = [p for p in app.cfg.providers if p.user] + [Provider("only-personal", f"{server.url}/a/v1", missing, ["*"])]
    app.model_sources.sync(force=True)
    row = next(r for r in app.model_sources.view(refresh=False)["sources"] if r["id"] == PLATFORM)
    assert row["availability"] == "credential_error" and row["reason_code"] == "credential_missing"


def test_retryable_allows_attempted_unavailable_but_stops_blocked():
    from pam.model.kind_call import retryable
    from pam.model.llm_kinds import KindCfg

    cfg = KindCfg(kind="test", call_retry=__import__("pam.model.llm_kinds", fromlist=["CallRetry"]).CallRetry(max=1, on=[]))
    tried = LLMError("timeout", None, "timeout")
    tried.unavailable_sources = [{"id": "a", "kind": "timeout", "attempted": True}]
    assert retryable(cfg, tried) is True
    blocked = LLMError("blocked", None, "timeout")
    blocked.unavailable_sources = [{"id": "a", "kind": "upstream", "attempted": False}]
    blocked.blocked = True
    assert retryable(cfg, blocked) is False
