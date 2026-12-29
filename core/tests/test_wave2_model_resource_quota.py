"""W2-T4：ModelResource 绑定数据面与只读额度窗口。

覆盖：
- UI 创建的本地自有来源绑定稳定 ModelResource（resource_id / max_inflight / resource_auto），编辑与重启后保持；
- models.set / models.prefs.set 接受 resource_id / max_inflight，auto 跟随 concurrency，显式上限固定不变；
- models.list / source_info 带 resource / unlimited_eligible / cost_class 事实；
- quota_snapshot() 正确报告 healthy / cooling / exhausted / unlimited，并派生出顶层 models.list.quota。
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from aiohttp import web

from pam.app import App
from pam.base.rpc_base import RpcError
from pam.conf.config import PLATFORM, SRC_PREFIX, ModelResource, load_config
from pam.model import model_sources
from pam.model.llm import LLMClient
from conftest import bg_tasks


class FakeOpenAI:
    """最小的 OpenAI 兼容假引擎：models.set 的四项检查 + /v1/models 自报 max_model_len。"""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def models(self, req: web.Request) -> web.Response:
        return web.json_response({"object": "list", "data": [
            {"id": "m-a", "object": "model", "owned_by": "vllm", "max_model_len": 32768},
            {"id": "m-b", "object": "model", "owned_by": "vllm", "max_model_len": 32768},
        ]})

    async def notfound(self, req: web.Request) -> web.Response:
        return web.Response(status=404)

    async def metrics(self, req: web.Request) -> web.Response:
        return web.Response(text='vllm:num_requests_running{model="m-a"} 0.0\n', content_type="text/plain")

    async def handle(self, req: web.Request) -> web.Response:
        body = await req.json()
        self.calls.append((req.match_info["path"], body))
        has_img = any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])
                      for m in body.get("messages") or [])
        msg: dict = {"role": "assistant", "content": "42"}
        if has_img:
            msg["content"] = "红色"
        elif body.get("tools"):
            msg = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "上海"}'}}]}
        elif body.get("response_format"):
            msg["content"] = '{"answer": 42, "unit": "个"}'
        return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                                  "usage": {"prompt_tokens": 3, "completion_tokens": 1}})


@pytest.fixture
async def server():
    fake = FakeOpenAI()
    wa = web.Application()
    wa.router.add_get("/{path}/v1/models", fake.models)
    wa.router.add_post("/{path}/v1/chat/completions", fake.handle)
    wa.router.add_get("/{path}/metrics", fake.metrics)
    wa.router.add_route("*", "/{tail:.*}", fake.notfound)
    runner = web.AppRunner(wa)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    fake.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    yield fake
    await runner.cleanup()


def make_app(data_dir) -> App:
    cfg = load_config(data_dir)
    cfg.probe_ttl_s = 0
    cfg.max_retries = 0
    return App(cfg, llm_factory=LLMClient)


async def close_app(a: App) -> None:
    tasks = [t for t in bg_tasks("engines.", "model_sources.") if not t.done()]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    await a.llm.aclose()
    await a.close()


@pytest.fixture(autouse=True)
def _rpc(monkeypatch):
    async def rpc_call(self, method, params):
        from pam.entry.rpc import Rpc

        if not hasattr(self, "_test_rpc"):
            self._test_rpc = Rpc(self, background=lambda c: None)
        return await self._test_rpc.call(method, params)

    monkeypatch.setattr(App, "rpc_call", rpc_call, raising=False)


async def _add(app: App, server: FakeOpenAI, path: str = "a", **kw) -> dict:
    return await app.rpc_call("models.set", {
        "preset": "custom", "name": kw.pop("name", f"本机 {path}"),
        "base_url": f"{server.url}/{path}/v1", "model": f"m-{path}", **kw,
    })


async def test_ui_local_source_binds_stable_model_resource_across_edits_and_restart(tmp_path, server):
    data_dir = tmp_path / "pam"
    app = make_app(data_dir)
    try:
        r = await _add(app, server, "a")
        assert r["saved"] is True
        sid = r["id"]
        row = next(s for s in r["sources"] if s["id"] == sid)
        assert row["resource"] == {"resource_id": f"engine:{sid}", "max_inflight": 2, "auto": True}
        assert row["unlimited_eligible"] is True and row["cost_class"] == "trusted_local_free"
        prov = next(p for p in app.cfg.providers if p.name.endswith("#" + sid))
        assert prov.engine_kind == "vllm"  # 引擎探测确认的本地推理引擎事实已落到 Provider
        assert prov.resource == ModelResource(f"engine:{sid}", 2)
        assert r["quota"] and any(q["source_id"] == sid and q["resource_id"] == f"engine:{sid}" for q in r["quota"])

        # 编辑名称（不传 max_inflight）：resource_id 与自动上限保持不变
        r2 = await app.rpc_call("models.set", {"id": sid, "name": "改个名"})
        assert r2["saved"] is True
        row2 = next(s for s in r2["sources"] if s["id"] == sid)
        assert row2["resource"] == {"resource_id": f"engine:{sid}", "max_inflight": 2, "auto": True}
        item = next(x for x in app.model_sources._load()["items"] if x["id"] == sid)
        assert (item["resource_id"], item["max_inflight"], item["resource_auto"]) == (f"engine:{sid}", 2, True)

        # 真实 GPU（vLLM max_num_seqs=128）远超 64：物理上限不再被硬编码 64 截断
        r_hi = await app.rpc_call("models.set", {"id": sid, "max_inflight": 128})
        assert r_hi["saved"] is True
        row_hi = next(s for s in r_hi["sources"] if s["id"] == sid)
        assert row_hi["resource"] == {"resource_id": f"engine:{sid}", "max_inflight": 128, "auto": False}
        prov_hi = next(p for p in app.cfg.providers if p.name.endswith("#" + sid))
        assert prov_hi.resource == ModelResource(f"engine:{sid}", 128)

        # 显式设物理上限：固定（auto=False），之后改 concurrency / 再编辑都不改它
        r3 = await app.rpc_call("models.set", {"id": sid, "max_inflight": 5})
        assert r3["saved"] is True
        row3 = next(s for s in r3["sources"] if s["id"] == sid)
        assert row3["resource"] == {"resource_id": f"engine:{sid}", "max_inflight": 5, "auto": False}
        prov = next(p for p in app.cfg.providers if p.name.endswith("#" + sid))
        assert prov.resource == ModelResource(f"engine:{sid}", 5)
        await app.rpc_call("models.prefs.set", {"id": sid, "concurrency": 6})
        item = next(x for x in app.model_sources._load()["items"] if x["id"] == sid)
        assert (item["max_inflight"], item["resource_auto"], item["concurrency"]) == (5, False, 6)
        prov = next(p for p in app.cfg.providers if p.name.endswith("#" + sid))
        assert prov.resource == ModelResource(f"engine:{sid}", 5)

        # 自定义 resource_id 也持久化（同一物理引擎多个别名共用）
        r4 = await _add(app, server, "b", resource_id="engine:gpu0", max_inflight=3)
        assert r4["saved"] is True
        sid_b = r4["id"]
        row_b = next(s for s in r4["sources"] if s["id"] == sid_b)
        assert row_b["resource"] == {"resource_id": "engine:gpu0", "max_inflight": 3, "auto": False}
        prov_b = next(p for p in app.cfg.providers if p.name.endswith("#" + sid_b))
        assert prov_b.resource == ModelResource("engine:gpu0", 3)

        # 非法物理上限被拒
        with pytest.raises(RpcError) as e0:
            await app.rpc_call("models.prefs.set", {"id": sid, "max_inflight": 0})
        assert e0.value.code == "bad_request"
        with pytest.raises(RpcError) as e4097:
            await app.rpc_call("models.set", {"id": sid, "max_inflight": 4097})
        assert e4097.value.code == "bad_request"
    finally:
        await close_app(app)

    # 重启（重新加载配置 / kv）：资源绑定保持不变
    app2 = make_app(data_dir)
    try:
        provA = next(p for p in app2.cfg.providers if p.name.endswith("#" + sid))
        provB = next(p for p in app2.cfg.providers if p.name.endswith("#" + sid_b))
        assert provA.resource == ModelResource(f"engine:{sid}", 5)
        assert provB.resource == ModelResource("engine:gpu0", 3)
        v = app2.model_sources.view(refresh=False)
        rowA = next(s for s in v["sources"] if s["id"] == sid)
        assert rowA["resource"] == {"resource_id": f"engine:{sid}", "max_inflight": 5, "auto": False}
    finally:
        await close_app(app2)


async def test_resource_auto_tracks_concurrency_and_explicit_pin(tmp_path, server):
    app = make_app(tmp_path / "pam")
    try:
        r = await _add(app, server, "a")
        sid = r["id"]
        # 新来源（auto=True）跟着 concurrency 走
        v = await app.rpc_call("models.prefs.set", {"id": sid, "concurrency": 4})
        row = next(s for s in v["sources"] if s["id"] == sid)
        assert row["resource"] == {"resource_id": f"engine:{sid}", "max_inflight": 4, "auto": True}
        prov = next(p for p in app.cfg.providers if p.name.endswith("#" + sid))
        assert prov.resource.max_inflight == 4

        # 显式设 max_inflight：钉住
        v = await app.rpc_call("models.prefs.set", {"id": sid, "max_inflight": 7})
        row = next(s for s in v["sources"] if s["id"] == sid)
        assert row["resource"] == {"resource_id": f"engine:{sid}", "max_inflight": 7, "auto": False}
        v = await app.rpc_call("models.prefs.set", {"id": sid, "concurrency": 3})
        row = next(s for s in v["sources"] if s["id"] == sid)
        assert row["resource"]["max_inflight"] == 7 and row["resource"]["auto"] is False

        # null 回到自动：跟当前 concurrency 同步
        v = await app.rpc_call("models.prefs.set", {"id": sid, "max_inflight": None})
        row = next(s for s in v["sources"] if s["id"] == sid)
        assert row["resource"] == {"resource_id": f"engine:{sid}", "max_inflight": 3, "auto": True}
        prov = next(p for p in app.cfg.providers if p.name.endswith("#" + sid))
        assert prov.resource.max_inflight == 3

        # 自动（resource_auto=True）来源更新时按最新 concurrency / slots / 默认重新计算，不保留旧 max_inflight
        d = app.model_sources._load()
        it = next(x for x in d["items"] if x["id"] == sid)
        it.pop("concurrency", None)
        it["slots"] = 8
        it["max_inflight"] = 2
        it["resource_auto"] = True
        app.db.kv_set("models.sources", json.dumps(d))
        app.model_sources.sync(force=True)
        r_edit = await app.rpc_call("models.set", {"id": sid, "name": "重新保存"})
        assert r_edit["saved"] is True
        row = next(s for s in r_edit["sources"] if s["id"] == sid)
        assert row["resource"] == {"resource_id": f"engine:{sid}", "max_inflight": 8, "auto": True}

        # 显式钉住（resource_auto=False）在来源更新时保留旧上限
        v = await app.rpc_call("models.prefs.set", {"id": sid, "max_inflight": 9})
        assert next(s for s in v["sources"] if s["id"] == sid)["resource"]["auto"] is False
        r_edit2 = await app.rpc_call("models.set", {"id": sid, "name": "再改个名"})
        row = next(s for s in r_edit2["sources"] if s["id"] == sid)
        assert row["resource"] == {"resource_id": f"engine:{sid}", "max_inflight": 9, "auto": False}

        # models.set 显式 max_inflight=None 把钉住的来源重置回 resource_auto=True，并按最新并发重算
        v = await app.rpc_call("models.prefs.set", {"id": sid, "concurrency": 5})
        row = next(s for s in v["sources"] if s["id"] == sid)
        assert row["resource"]["max_inflight"] == 9 and row["resource"]["auto"] is False
        r_reset = await app.rpc_call("models.set", {"id": sid, "max_inflight": None})
        assert r_reset["saved"] is True
        row = next(s for s in r_reset["sources"] if s["id"] == sid)
        assert row["resource"] == {"resource_id": f"engine:{sid}", "max_inflight": 5, "auto": True}
        prov = next(p for p in app.cfg.providers if p.name.endswith("#" + sid))
        assert prov.resource == ModelResource(f"engine:{sid}", 5)
    finally:
        await close_app(app)


async def test_quota_snapshot_per_source_shared_resource_effective_and_share_unknown(tmp_path, server):
    from pam.model import model_gate as mg

    app = make_app(tmp_path / "pam")
    try:
        sid_a = (await _add(app, server, "a", resource_id="engine:gpu0", max_inflight=4))["id"]
        sid_b = (await _add(app, server, "b", resource_id="engine:gpu0", max_inflight=4))["id"]
        sid_c = (await _add(app, server, "c"))["id"]
        ms = app.model_sources
        for sid in (sid_a, sid_b, sid_c):
            ms._mark_source_healthy(sid, model=SRC_PREFIX + sid)
        for sid in (sid_a, sid_b):
            await app.rpc_call("models.prefs.set", {"id": sid, "concurrency": 4})
        pa = next(p for p in app.cfg.providers if p.name.endswith("#" + sid_a))
        pb = next(p for p in app.cfg.providers if p.name.endswith("#" + sid_b))
        pc = next(p for p in app.cfg.providers if p.name.endswith("#" + sid_c))
        gate = app.llm.gate
        la, lb, lc = gate.lane(pa), gate.lane(pb), gate.lane(pc)
        la.inflight.append(mg.Entry(prio=mg.USER, lane=la))
        lc.inflight.append(mg.Entry(prio=mg.USER, lane=lc))
        q = {x["source_id"]: x for x in ms.quota_snapshot()}
        # 同一 resource_id 的两个别名都按共享资源的活跃数算，而不是各拷一份全局合计；无关来源独立
        assert q[sid_a]["active"] == 1 and q[sid_b]["active"] == 1 and q[sid_c]["active"] == 1
        assert q[sid_a]["max_concurrency"] == 4 and q[sid_a]["available"] == 3
        assert q[sid_b]["max_concurrency"] == 4 and q[sid_b]["available"] == 3
        assert q[sid_c]["max_concurrency"] == 2 and q[sid_c]["available"] == 1
        # 朋友的活跃请求也算进共享物理资源的活跃数
        la.inflight.append(mg.Entry(prio=mg.IDLE, friend=True, lane=la))
        q = {x["source_id"]: x for x in ms.quota_snapshot()}
        assert q[sid_a]["active"] == 2 and q[sid_b]["active"] == 2 and q[sid_c]["active"] == 1
        # 降档后的有效并发（now）优先于静态 set
        lc.n, lc.why, lc.down_at = 1, "error", gate.clock()
        q = {x["source_id"]: x for x in ms.quota_snapshot()}
        assert q[sid_c]["max_concurrency"] == 1 and q[sid_c]["available"] == 0
    finally:
        await close_app(app)


async def test_quota_snapshot_unlimited_healthy_cooling_limited(tmp_path, server):
    app = make_app(tmp_path / "pam")
    try:
        r = await _add(app, server, "a")
        sid = r["id"]
        ms = app.model_sources
        prov = next(p for p in app.cfg.providers if p.name.endswith("#" + sid))
        pname = prov.name

        # 可信本地免费来源：健康时是 unlimited，不是普通 ok，也没有额度百分比
        ms._mark_source_healthy(sid, model=SRC_PREFIX + sid)
        snap = ms.quota_snapshot()
        q = next(x for x in snap if x["source_id"] == sid)
        assert q["id"] == SRC_PREFIX + sid and q["kind"] == "model"
        assert q["subject_kind"] == "model" and q["subject_id"] == SRC_PREFIX + sid
        assert q["state"] == "unlimited" and q["unlimited_eligible"] is True
        assert q["cost_class"] == "trusted_local_free"
        assert q["remaining_pct"] is None and q["resets_at"] is None and q["windows"] == []
        assert q["resource_id"] == f"engine:{sid}" and q["max_concurrency"] == 2 and q["available"] == 2

        # 限流冷却：cooling + cooldown_until / cooldown_reason
        app.llm.cool(pname, "rate", 60)
        q = next(x for x in ms.quota_snapshot() if x["source_id"] == sid)
        assert q["state"] == "cooling" and q["cooldown_reason"] == "rate"
        assert isinstance(q["cooldown_until"], int) and q["cooldown_until"] > int(time.time() * 1000) - 1000
        assert q["cooling_until"] == q["cooldown_until"]
        app.llm.uncool(pname)

        # 额度用完：limited（同样带冷却恢复时间）
        app.llm.cool(pname, "quota", 3600)
        q = next(x for x in ms.quota_snapshot() if x["source_id"] == sid)
        assert q["state"] == "limited" and q["cooldown_reason"] == "quota"
        app.llm.uncool(pname)

        # 顶层 models.list 也带 quota 列表
        ms._mark_source_healthy(sid, model=SRC_PREFIX + sid)
        lst = await app.rpc_call("models.list", {})
        assert any(x["id"] == SRC_PREFIX + sid and x["state"] == "unlimited" for x in lst["quota"])
    finally:
        await close_app(app)


async def test_quota_snapshot_share_windows_healthy_then_exhausted(tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        ms = app.model_sources
        sealed = ms._seal("sh", "share-token")
        now_wall = int(time.time())
        item = {"id": "sh", "type": "share", "name": "老王", "relay": "https://relay.test", "share_id": "sh_123",
                "model": "shared-model", "key": sealed, "redeemed_at": int(time.time() * 1000),
                "quota": {"limits": {"daily_tokens": 1000, "total_tokens": 5000},
                          "usage": {"today": 250, "total": 1000}, "device_usage": {"today": 0},
                          "owner_online": True, "at": now_wall}}
        app.db.kv_set("models.sources", json.dumps({"items": [item], "order": ["sh", PLATFORM], "disabled": [PLATFORM]}))
        ms.sync(force=True)
        ms._quota_at["sh"] = time.time()
        ms._mark_source_healthy("sh", model=SRC_PREFIX + "sh")
        q = next(x for x in ms.quota_snapshot() if x["source_id"] == "sh")
        assert q["state"] == "ok" and q["unlimited_eligible"] is True and q["cost_class"] == "friend_share"
        # 分享来源的并发占用在分享方 / relay 那边，本地看不到完整占用：active / available 必须是 None，不能伪造 0
        assert q["active"] is None and q["available"] is None
        assert q["remaining_pct"] == pytest.approx(75.0)
        assert q["limit_tokens"] == 1000 and q["used_tokens"] == 250
        assert isinstance(q["resets_at"], int) and q["resets_at"] > int(time.time() * 1000)
        assert [w["kind"] for w in q["windows"]] == ["daily", "total"]
        assert q["windows"][0]["remaining_pct"] == pytest.approx(75.0)
        assert q["windows"][1]["remaining_pct"] == pytest.approx(80.0)

        # 额度用尽：limited，0% 剩余，窗口和恢复时间仍准确
        d = ms._load()
        it = next(x for x in d["items"] if x["id"] == "sh")
        it["quota"]["usage"]["today"] = 1000
        ms.db.kv_set("models.sources", json.dumps(d))
        ms._raw = ms.db.kv_get("models.sources")
        ms._set_share_state("sh", "daily_limit", "今天的额度用完了", "daily_limit",
                            expected_identity=model_sources._share_session_identity(it))
        ms._quota_at["sh"] = time.time()
        q = next(x for x in ms.quota_snapshot() if x["source_id"] == "sh")
        assert q["state"] == "limited" and q["remaining_pct"] == 0.0
        assert q["limit_tokens"] == 1000 and q["used_tokens"] == 1000
        assert q["cooldown_reason"] == "daily_limit"
        lst = await app.rpc_call("models.list", {})
        assert any(x["id"] == SRC_PREFIX + "sh" and x["state"] == "limited" for x in lst["quota"])
    finally:
        await close_app(app)
