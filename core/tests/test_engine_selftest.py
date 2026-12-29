# 引擎自检后五项（pam.engine_probe，models.test 第 4–8 项）：输出上限、上下文真实大小、闲置卸载、tool call 后超时取消、提前停止率。
# 本机起一个假引擎：Strata 式（/health service=strata、/slots 报 is_processing）或 Ollama 式（/api/ps、不报在跑的请求）；
# good = 守 max_tokens、报 finish_reason=length、断开就中止；bad = 到上限报 stop、断开后还占着 slot、上下文小。
from __future__ import annotations

import asyncio
import json
import time

import pytest
from aiohttp import web

from pam.model import engine_probe

from test_model_sources import make_app

NEW = ["output_limit", "context", "idle_unload", "cancel", "early_stop"]


def sse(obj: dict) -> bytes:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode()


class FakeEngine:
    def __init__(self):
        self.mode = "good"
        self.kind = "strata"
        self.n_ctx: int | None = 262144
        self.max_chars: int | None = None  # 长于这么多字的输入回 400 context
        self.busy_until = 0.0  # slot 0 在这之前算在跑
        self.calls: list[dict] = []
        self.unloaded = False
        self.status_api = False  # Strata 新版：/v1/status 报 activity.in_flight / requests（/slots 看不到在跑的请求）
        self.others = 0  # 取消探测发起时别人同时新开、一直在跑的请求数
        self.others_running = 0
        self.total = 0
        self.no_tool = False  # 只吐思考，不出 tool call
        self.reject_forced = False  # 不认 tool_choice 指定函数：回 400
        self.buffered = ""  # 生成完工具调用才吐：whole = 一片带完整参数；replay = 请求结束后再一小片一小片慢慢回放；burst = 请求结束后一口气发完

    def in_flight(self) -> int:
        return (1 if self.busy_until > time.monotonic() else 0) + self.others_running

    async def chat(self, req: web.Request) -> web.StreamResponse:
        body = await req.json()
        self.calls.append(body)
        self.total += 1
        text = body["messages"][-1]["content"]
        if self.max_chars and len(text) > self.max_chars:
            return web.json_response({"error": {"code": 400, "message": "the request exceeds the available context size, try increasing it"}}, status=400)
        tools = [t["function"]["name"] for t in body.get("tools") or []]
        if "save_note" in tools:  # 取消探测：流式吐 tool call 参数，直到客户端断开
            if self.reject_forced and isinstance(body.get("tool_choice"), dict):
                return web.json_response({"error": {"message": "tool_choice must be auto"}}, status=400)
            self.busy_until = float("inf")
            self.total += self.others
            self.others_running += self.others
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(req)
            try:
                if self.buffered:
                    await asyncio.sleep(0.3)
                    self.busy_until = 0.0  # 引擎里这次请求已经生成完了
                    args = json.dumps({"title": "数数", "content": ",".join(str(i) for i in range(1, 300))}, ensure_ascii=False)
                    whole = self.buffered == "whole"
                    parts = [] if whole else [args[i:i + 4] for i in range(0, len(args), 4)]
                    await resp.write(sse({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                                                                              "function": {"name": "save_note", "arguments": args if whole else ""}}]}}]}))
                    for x in parts:
                        if self.buffered == "replay":
                            await asyncio.sleep(0.05)
                        await resp.write(sse({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": x}}]}}]}))
                    await resp.write(sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}))
                    await resp.write(b"data: [DONE]\n\n")
                    return resp
                if self.no_tool:
                    for _ in range(400):
                        await asyncio.sleep(0.05)
                        await resp.write(sse({"choices": [{"index": 0, "delta": {"reasoning_content": "想"}}]}))
                await resp.write(sse({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                                                                          "function": {"name": "save_note", "arguments": ""}}]}}]}))
                for _ in range(400):
                    await asyncio.sleep(0.05)
                    await resp.write(sse({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "上海"}}]}}]}))
            except (ConnectionResetError, asyncio.CancelledError):
                pass
            finally:
                self.busy_until = time.monotonic() + (30 if self.mode == "bad" else 0)
            return resp
        if self.unloaded:
            await asyncio.sleep(0.3)
            self.unloaded = False
        usage = {"prompt_tokens": len(text) // 2, "completion_tokens": 1}
        msg: dict = {"role": "assistant", "content": "42"}
        if any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]) for m in body["messages"]):
            msg = {"role": "assistant", "content": "红色"}
        fr = "stop"
        if "get_weather" in tools:
            msg = {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "上海"}'}}]}
        elif body.get("response_format"):
            msg["content"] = '{"answer": 42, "unit": "个"}'
        elif text == engine_probe.COUNT_PROMPT:
            n = body["max_tokens"]
            msg["content"] = "\n".join(str(i) for i in range(1, n // 2))
            usage["completion_tokens"] = n
            fr = "length" if self.mode == "good" else "stop"
        elif text == engine_probe.EARLY_PROMPT.format(n=engine_probe.EARLY_N):
            assert body["messages"][0]["role"] == "system" and len(body["messages"][0]["content"]) > 2000  # 带 Familiar 的 system 提示测
            last = engine_probe.EARLY_N if self.mode == "good" else 12
            msg["content"] = "\n".join(f"{i}² = {i * i}" for i in range(1, last + 1)) + ("" if self.mode == "good" else "\n13² =")
        elif "填充" in text:
            msg["content"] = "好"
        return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": msg, "finish_reason": fr}], "usage": usage})

    async def models(self, req):
        return web.json_response({"data": [{"id": "m1", **({"meta": {"n_ctx": self.n_ctx}} if self.n_ctx else {})}]})

    async def health(self, req):
        if self.kind != "strata":
            return web.json_response({"error": "not found"}, status=404)
        return web.json_response({"status": "ok", "service": "strata", "loaded": True})

    async def slots(self, req):
        if self.kind != "strata":
            return web.json_response({"error": "not found"}, status=404)
        if self.status_api:  # 新版 Strata：槽里看不到在跑的请求
            return web.json_response([{"id": 0, "is_processing": False, "n_prompt_tokens": 26180}])
        return web.json_response([{"id": 0, "is_processing": self.busy_until > time.monotonic()}, {"id": 1, "is_processing": self.others_running > 0}])

    async def status(self, req):
        if not self.status_api:
            return web.json_response({"error": {"message": "not found"}}, status=404)
        return web.json_response({"service": "strata", "activity": {"requests": self.total, "in_flight": self.in_flight()}})

    async def ps(self, req):
        if self.kind != "ollama":
            return web.json_response({"error": "not found"}, status=404)
        return web.json_response({"models": [] if self.unloaded else [{"name": "m1", "expires_at": "2026-11-10T23:30:00+08:00"}]})

    async def generate(self, req):
        body = await req.json()
        if body.get("keep_alive") == 0:
            self.unloaded = True
        return web.json_response({"done": True})


@pytest.fixture
async def engine():
    fake = FakeEngine()
    wa = web.Application()
    wa.router.add_post("/v1/chat/completions", fake.chat)
    wa.router.add_get("/v1/models", fake.models)
    wa.router.add_get("/v1/status", fake.status)
    wa.router.add_get("/health", fake.health)
    wa.router.add_get("/slots", fake.slots)
    wa.router.add_get("/api/ps", fake.ps)
    wa.router.add_post("/api/generate", fake.generate)
    runner = web.AppRunner(wa)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    fake.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/v1"
    yield fake
    await runner.cleanup()


@pytest.fixture
async def ms(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_probe, "STOP_WAIT", 1.0)
    a = make_app(tmp_path / "pam")
    yield a.model_sources
    await a.llm.aclose()
    await a.close()


def by_id(r: dict) -> dict:
    return {c["id"]: c for c in r["checks"]}


async def test_quick_good_engine_all_four_pass(ms, engine):
    r = await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    c = by_id(r)
    assert [x["id"] for x in r["checks"]] == ["reply", "tools", "json_schema", "vision", *NEW] and r["ok"] and r["level"] == "quick"
    for k in NEW:
        assert c[k]["state"] == "pass" and c[k]["required"] is False and c[k]["detail"], (k, c[k])
    assert c["output_limit"]["cap"] == engine_probe.QUICK_CAP
    assert c["context"]["engine_ctx"] == engine.n_ctx and c["context"]["engine_ctx"] >= c["context"]["need_tokens"]
    assert c["idle_unload"]["engine"] == "strata"
    assert c["cancel"]["got_tool"] and c["cancel"]["busy_during"] == 1
    assert c["early_stop"]["complete"] == engine_probe.EARLY_RUNS["quick"] and c["early_stop"]["rate"] == 0
    note = next(b for b in engine.calls if b.get("tools") and b["tools"][0]["function"]["name"] == "save_note")
    assert note["tool_choice"] == engine_probe.FORCE_NOTE and note["chat_template_kwargs"] == {"enable_thinking": False}  # 指定工具、关思考：马上出 tool call
    assert note["messages"][0]["content"] == engine_probe.CANCEL_PROMPT


async def test_quick_bad_engine_reports_reasons_without_failing_ok(ms, engine):
    engine.mode, engine.n_ctx = "bad", 32768
    r = await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    c = by_id(r)
    assert r["ok"] is True  # 后四项不是必过项：不挡保存和使用
    assert c["output_limit"]["state"] == "fail" and "分不出" in c["output_limit"]["error"]
    assert c["context"]["state"] == "fail" and "32768" in c["context"]["error"] and "调大引擎的上下文" in c["context"]["error"] and "PAM_CONTEXT_TIER" not in c["context"]["error"]
    assert c["cancel"]["state"] == "fail" and "没中止" in c["cancel"]["error"]
    es = c["early_stop"]
    assert es["state"] == "fail" and es["rate"] == 1.0 and es["cut"] == engine_probe.EARLY_RUNS["quick"], es
    assert "提前停止" in es["error"] and "finish_reason" not in es["error"] and "13² =" in es["ends"][0]


async def test_early_stop_full_runs_more_and_paid_stays_quick(ms, engine, monkeypatch):
    import pam.model.model_sources as msmod

    r = await ms.test(engine.url, "", "m1", level="full", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    assert by_id(r)["early_stop"]["runs"] == engine_probe.EARLY_RUNS["full"] and by_id(r)["early_stop"]["state"] == "pass"
    monkeypatch.setattr(msmod, "is_paid", lambda _u: True)
    r = await ms.test(engine.url, "", "m1", level="full", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    assert by_id(r)["early_stop"]["runs"] == engine_probe.EARLY_RUNS["quick"]


async def test_early_stop_sends_what_chat_sends(ms, engine):
    off = {"chat_template_kwargs": {"enable_thinking": False}}
    ms.app.cfg.model_options["m1"] = off  # 对话时关 thinking：提前停止要按关着测
    await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    early = [b for b in engine.calls if b["messages"][-1]["content"] == engine_probe.EARLY_PROMPT.format(n=engine_probe.EARLY_N)]
    rest = [b for b in engine.calls if b not in early and not b.get("tools", [{}])[0].get("function", {}).get("name") == "save_note"]  # 取消探针自己关思考
    assert len(early) == engine_probe.EARLY_RUNS["quick"] and all(b.get("chat_template_kwargs") == off["chat_template_kwargs"] for b in early)
    assert rest and not any("chat_template_kwargs" in b for b in rest)


async def test_cloud_source_marks_idle_and_cancel_not_applicable(ms, engine, monkeypatch):
    import pam.model.model_sources as msmod

    monkeypatch.setattr(msmod, "is_paid", lambda _u: True)
    r = await ms.test(engine.url, "", "m1", level="full", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    c = by_id(r)
    assert c["idle_unload"]["state"] == "na" and "不适用" in c["idle_unload"]["detail"] and c["idle_unload"]["ok"]
    assert c["cancel"]["state"] == "na" and "不适用" in c["cancel"]["detail"]
    assert "付费来源不做长输入实测" in c["context"]["detail"]
    assert not any("填充" in b["messages"][-1]["content"] for b in engine.calls)


async def test_full_measures_output_cap_and_real_context(ms, engine):
    from pam.model import context_budget

    need = context_budget.budget_for(ms.cfg, "src:test").hard
    full_chars = len(engine_probe.filler_text(need))
    half_chars = len(engine_probe.filler_text(need // 2))
    engine.max_chars = (full_chars + half_chars) // 2  # 引擎只接得下一半那份
    r = await ms.test(engine.url, "", "m1", level="full", max_tokens=64, fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    c = by_id(r)
    assert c["output_limit"]["state"] == "pass" and c["output_limit"]["cap"] == 64 and "配置的" in c["output_limit"]["detail"]
    ctx = c["context"]
    assert ctx["state"] == "fail" and ctx["answered_by"] == "engine" and ctx["need_tokens"] == need, ctx
    assert "被引擎拒" in ctx["error"] and "调大引擎的上下文" in ctx["error"] and "PAM_CONTEXT_TIER" not in ctx["error"] and "和实测不符" in ctx["error"], ctx
    sizes = [len(b["messages"][-1]["content"]) for b in engine.calls if "填充" in b["messages"][-1]["content"]]
    assert sizes == [full_chars, half_chars]  # 两份长输入都真的发到了引擎：按发送前裁剪的同一套计量凑的，Familiar 本地不会拒


async def test_full_context_fits_the_same_budget_the_chat_request_uses(ms, engine):
    from pam.model import context_budget
    from pam.model.tokens import estimate_budget

    need = context_budget.budget_for(ms.cfg, "src:test").hard
    text = engine_probe.filler_text(need)
    assert estimate_budget([{"role": "user", "content": text}]) <= need - engine_probe.REQUEST_FIELDS_ALLOWANCE
    c = by_id(await ms.test(engine.url, "", "m1", level="full", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["context"]
    assert c["state"] == "pass" and c["answered_by"] == "engine", c


async def test_context_local_refusal_is_not_reported_as_engine_failure():
    async def refuse_locally(name, **_kw):
        return None, "这一轮的内容太多", 0.01

    probe = engine_probe.Probe(run=refuse_locally, http=None, base="http://127.0.0.1:1/v1", headers={}, wire_model="m1", opts={}, level="full",
                               local=True, paid=False, first_ms=10, warm_ms=10, first_token_s=30.0, budget_tokens=4000,
                               raw_error=lambda _cid: "LLMError: input about 9000 tokens / window 8000: too long",
                               error_kind=lambda _cid: "too_long", info={"n_ctx": 8192})
    c = await engine_probe.context(probe)
    assert c["state"] == "unknown" and c["answered_by"] == "local" and c["error"] is None and "没发给引擎" in c["detail"], c


async def test_ollama_idle_unload_and_cancel_by_follow_up(ms, engine):
    engine.kind = "ollama"
    r = await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    c = by_id(r)
    assert c["idle_unload"]["state"] == "pass" and "Ollama 闲置后会卸载" in c["idle_unload"]["detail"] and "23:30" in c["idle_unload"]["detail"]
    assert c["cancel"]["state"] == "pass" and "不报在跑的请求" in c["cancel"]["detail"]
    r = await ms.test(engine.url, "", "m1", level="full", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    c = by_id(r)["idle_unload"]
    assert c["state"] == "pass" and "实测：Ollama 卸载模型后第一次请求" in c["detail"] and c["cold_ms"] >= 300


async def test_rpc_level_and_set_stays_basic(ms, engine):
    from pam.entry.rpc import Rpc

    rpc = Rpc(ms.app, background=lambda c: None)
    r = await rpc.call("models.test", {"base_url": engine.url, "model": "m1", "level": "basic"})
    assert [x["id"] for x in r["checks"]] == ["reply", "tools", "json_schema", "vision"]  # 模型测试多一项看图（T-064）
    r = await rpc.call("models.set", {"preset": "custom", "base_url": engine.url, "model": "m1"})
    assert r["saved"] and len(r["checks"]) == 4
    r = await rpc.call("models.test", {"id": r["id"]})
    assert [x["id"] for x in r["checks"]][4:] == NEW
    assert [x["id"] for x in ms.view()["sources"][0]["checks"]][4:] == NEW  # 结果写回来源，模型页重开还看得到


# ---------- tool call 后超时取消：等不到工具调用、别人的并发请求都判「没测出」，不判不通过 ----------
async def test_cancel_without_tool_call_is_unknown_not_fail(ms, engine, monkeypatch):
    monkeypatch.setattr(engine_probe, "CANCEL_WAIT", {"quick": 1.0, "full": 1.0})
    engine.no_tool, engine.mode = True, "bad"
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "unknown" and not c["got_tool"] and c["error"] is None and "没测出" in c["detail"], c


async def test_cancel_strata_status_api(ms, engine):
    engine.status_api = True
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "pass" and c["busy_before"] == 0 and c["busy_during"] == 1 and "1 → 0" in c["detail"], c
    engine.mode = "bad"
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "fail" and "没中止" in c["error"], c


async def test_cancel_concurrent_new_requests_are_not_counted_as_ours(ms, engine):
    engine.status_api, engine.mode, engine.others = True, "bad", 2  # 测的同时别人新开了两个、一直在跑
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "unknown" and c["error"] is None and "新开了 3 个请求" in c["detail"], c


async def test_cancel_two_new_slots_is_unknown(ms, engine):
    engine.mode, engine.others = "bad", 1
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "unknown" and "分不清" in c["detail"], c


async def test_cancel_older_requests_do_not_confuse(ms, engine):
    engine.others_running = 1  # 测之前就在跑的别人请求（slot 1）：不算这次的，按 slot 0 认
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "pass" and c["busy_during"] == 2 and "2 → 1" in c["detail"], c
    engine.mode = "bad"
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "fail" and "没中止" in c["error"], c


async def test_cancel_falls_back_when_forced_tool_choice_rejected(ms, engine):
    engine.reject_forced = True
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "pass", c
    notes = [b["tool_choice"] for b in engine.calls if b.get("tools") and b["tools"][0]["function"]["name"] == "save_note"]
    assert notes == [engine_probe.FORCE_NOTE, engine_probe.FORCE_NOTE, "auto"]


# ---------- 0.3.9.4 C1：引擎生成完工具调用才吐（Strata 不指定工具时），中途取消无从发生：判不适用，不判通过 / 不通过 ----------
async def test_cancel_buffered_whole_tool_call_is_na(ms, engine):
    engine.status_api, engine.buffered, engine.others_running = True, "whole", 1
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "na" and c["ok"] and c["error"] is None and c["buffered"], c
    assert c["detail"].startswith("不适用：这个引擎生成完工具调用才返回，中途取消无从发生") and "参数就已经是完整的" in c["detail"], c


async def test_cancel_buffered_replay_seen_ended_on_slots(ms, engine):
    engine.buffered, engine.others_running = "replay", 1  # 别人的请求一直在跑（体检里「取消时多出来的那个槽」）
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "na" and "已经没有这次请求" in c["detail"], c


async def test_cancel_buffered_replay_idle_status_api(ms, engine):
    engine.status_api, engine.buffered = True, "replay"
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "na" and "在跑的请求 0" in c["detail"], c


async def test_cancel_buffered_burst_with_others_running(ms, engine):
    engine.status_api, engine.buffered, engine.others_running = True, "burst", 1
    c = by_id(await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None))["cancel"]
    assert c["state"] == "na" and "全部到齐" in c["detail"], c


def test_buffered_units():
    b = engine_probe.Busy
    base = {"b0": b(0), "b_hit": b(1), "first_args": "", "args_len": 8, "t_tool": 1.0, "t_end": None}
    assert engine_probe._buffered(base, "strata") == ""  # 正常流式：收到时还在跑、参数一点点来
    assert engine_probe._buffered({**base, "b0": b(0, frozenset()), "b_hit": b(1, frozenset({"0:"}))}, "slots") == ""
    assert engine_probe._buffered({**base, "first_args": '{"title": "数数", "content": "1,2,3,4,5,6,7,8,9,10"}'}, "strata")
    assert engine_probe._tool_args('{"choices": [{"delta": {"tool_calls": [{"function": {"arguments": "12"}}]}}]}') == "12"


# ---------- M3 / P1-07、P1-08：真实 Provider 诊断 lane、sid 与当前有效能力事实 ----------
async def test_diagnostic_lane_reuses_real_provider_and_actual_sid(ms, engine, monkeypatch):
    from pam.conf.config import SRC_PREFIX
    from test_model_sources import add, KEY_A, KEY_B

    class Rec:
        def __init__(self):
            self.rows = []
        def record(self, source, kind, model, usage, bg, preempted=False, **meta):
            self.rows.append((source, kind, model, meta))
            return len(self.rows)
        def bg_filter(self, models):
            return models, None, None

    rec = Rec()
    ms.app.llm.usage = rec
    # 已登记用户来源：自检必须走真实 Provider（真实后端名 + 实际 sid），不是 test# 临时 Provider
    r = await ms.set({"preset": "custom", "base_url": engine.url, "model": "m1", "key": KEY_A, "name": "本机"})
    assert r["saved"]
    sid = r["id"]
    lanes = []
    orig = ms.app.llm.gate.run
    async def spy(prov, call, *, prio=None, role="chat", preemptible=None, cost=None):
        lanes.append(prov.name)
        return await orig(prov, call, prio=prio, role=role, preemptible=preemptible, cost=cost)
    monkeypatch.setattr(ms.app.llm.gate, "run", spy)
    rec.rows.clear()
    res = await ms.retest(sid, level="basic")
    assert res["ok"] and not res.get("stale")
    assert lanes and all(n == f"user:本机#{sid}" for n in lanes)
    assert rec.rows and all(row[0] == sid for row in rec.rows)
    assert all(row[3].get("role") == "diagnostic" for row in rec.rows)


async def test_skipped_capabilities_keep_effective_evidence(ms, engine, monkeypatch):
    from pam.model import kind_call, vision_route
    from pam.model.model_sources import capability_checks_of
    from test_model_sources import add, KEY_A

    r = await ms.set({"preset": "custom", "base_url": engine.url, "model": "m1", "key": KEY_A, "name": "本机"})
    assert r["saved"]
    sid = r["id"]
    # 先得到明确能力事实：tools/vision pass，context 失败并记下较小上限
    engine.mode = "bad"
    engine.n_ctx = 32768
    res = await ms.retest(sid, level="quick")
    assert res["ok"]
    cap0 = {c["id"]: c for c in capability_checks_of(ms._load()["items"][0])}
    assert cap0["tools"]["state"] == "pass" and cap0["vision"]["state"] == "pass"
    assert cap0["context"]["state"] == "fail" and ms.ctx_chars(SRC := "src:" + sid) > 0
    # 网络故障期间再测：普通回复失败 → 其余项 skipped，不能覆盖既有能力事实
    async def fail_chat(*a, **k):
        raise RuntimeError("network down")
    orig = ms.app.llm.chat
    async def fail_fixed(*a, **k):
        from pam.model.llm import LLMError
        raise LLMError("connect failed", None, "connect")
    monkeypatch.setattr(type(ms.app.llm), "chat", fail_fixed)
    res2 = await ms.retest(sid, level="quick")
    assert res2["ok"] is False and any(c.get("state") == "skipped" for c in res2["checks"])
    item = ms._load()["items"][0]
    cap1 = {c["id"]: c for c in capability_checks_of(item)}
    assert cap1["tools"]["state"] == "pass" and cap1["vision"]["state"] == "pass"
    assert cap1["context"]["state"] == "fail"
    assert kind_call._tested(ms.app, SRC := "src:" + sid, "tools") is True
    assert ms.images.tested("src:" + sid) is True
    assert ms.ctx_chars("src:" + sid) > 0
    # 换模型/地址后旧能力不得继承
    d = ms._load()
    it = next(x for x in d["items"] if x["id"] == sid)
    it["capability_checks"] = []
    ms.db.kv_set("models.sources", __import__("json").dumps(d))
    assert capability_checks_of(ms._load()["items"][0]) == []

async def test_english_selftest_details_use_measurements_without_protocol_text(ms, engine):
    ms.cfg.language = "en"
    engine.mode, engine.n_ctx = "bad", 32768
    result = await ms.test(engine.url, "", "m1", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    checks = by_id(result)
    assert "32768" in checks["context"]["error"] and "context window" in checks["context"]["error"]
    assert "stopped early" in checks["early_stop"]["error"]
    for cid in NEW:
        row = checks[cid]
        assert row["detail"] and row["error_detail"] is None
        assert not any("一" <= ch <= "鿿" for ch in row["detail"])
        for name in ("max_tokens", "finish_reason", "familiar.env", "PAM_CONTEXT_TIER", "config.toml", "keep_alive", "HTTP"):
            assert name not in row["detail"]

async def test_english_output_limit_single_token():
    from types import SimpleNamespace

    async def one_token(*args, **kwargs):
        return SimpleNamespace(usage={"completion_tokens": 1}, finish_reason="stop"), None, 0.01

    probe = SimpleNamespace(level="quick", run=one_token, probe_text=lambda zh, en: en)
    row = await engine_probe.output_limit(probe)
    assert row["state"] == "unknown" and row["tokens"] == 1
    assert "after 1 token," in row["detail"] and "1 tokens" not in row["detail"]
