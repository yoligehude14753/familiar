"""Codex 第一轮复审 R03/R05/R06 的最小定向回归。"""
from __future__ import annotations

import asyncio
import json

import pytest

from pam.app import App
from pam.model.llm import LLMError
from test_model_sources import KEY_A, KEY_B, add, make_app, server  # noqa: F401


@pytest.fixture(autouse=True)
def _rpc(monkeypatch):
    async def rpc_call(self, method, params):
        from pam.entry.rpc import Rpc
        if not hasattr(self, "_test_rpc"):
            self._test_rpc = Rpc(self, background=lambda c: None)
        return await self._test_rpc.call(method, params)
    monkeypatch.setattr(App, "rpc_call", rpc_call, raising=False)


async def test_platform_preference_stays_inside_platform_group(server, tmp_path):
    (tmp_path / "config.toml").write_text(
        f'[models]\nchat = "m-chat"\n'
        f'[[providers]]\nname = "p1"\nbase_url = "{server.url}/p1/v1"\nmodels = ["*"]\n'
        f'[[providers]]\nname = "p2"\nbase_url = "{server.url}/p2/v1"\nmodels = ["*"]\n')
    app = make_app(tmp_path)
    try:
        l = (await add(app, server, "l", KEY_A))["id"]
        await app.rpc_call("models.order", {"order": [l, "platform"], "disabled": []})
        p2 = next(p for p in app.cfg.providers if p.name == "p2")
        alias = app.cfg.base_model_for("chat")
        pref = {"provider_name": "p2", "endpoint": p2.base_url, "alias": alias, "wire_model": p2.upstream_model(alias)}
        assert app.model_sources.platform_chat_target(pref) is not None
        assert app.model_sources.platform_chat_target()["provider_name"] == "p2"

        server.mode.pop("l", None)
        server.calls.clear()
        await app.llm.chat([{"role": "user", "content": "hi"}], role="chat")
        assert [p for p, _ in server.calls] == ["l"]  # 用户来源在前：平台组偏好不能抢到全局最前

        server.mode["l"] = "down"
        server.calls.clear()
        await app.llm.chat([{"role": "user", "content": "hi"}], role="chat")
        assert [p for p, _ in server.calls] == ["l", "p2"]  # L 失败后才进入平台组，并命中所选 Provider

        await app.rpc_call("models.order", {"order": ["platform", l], "disabled": []})
        server.mode["l"] = "ok"
        server.calls.clear()
        await app.llm.chat([{"role": "user", "content": "hi"}], role="chat")
        assert [p for p, _ in server.calls] == ["p2"]

        # 停用再启用平台组到末尾：仍服从实际来源顺序
        await app.rpc_call("models.order", {"order": [l, "platform"], "disabled": ["platform"]})
        await app.rpc_call("models.order", {"order": [l, "platform"], "disabled": []})
        prov_l = next(p for p in app.cfg.providers if p.name.endswith("#" + l))
        app.llm.uncool(prov_l.name)
        server.calls.clear()
        await app.llm.chat([{"role": "user", "content": "hi"}], role="chat")
        assert [p for p, _ in server.calls] == ["l"]
    finally:
        await app.llm.aclose()
        await app.close()


async def test_superseded_probe_lease_cannot_rewrite_later_health(server, tmp_path):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        b = (await add(app, server, "b", KEY_B))["id"]
        prov_a = next(p for p in app.cfg.providers if p.name.endswith("#" + a))
        prov_b = next(p for p in app.cfg.providers if p.name.endswith("#" + b))
        keys_a = app.llm._route_keys(prov_a, "src:" + a)
        keys_b = app.llm._route_keys(prov_b, "src:" + b)

        # A 租约过期 → B 接管 → B 成功清掉租约字段 → A 迟到失败不得再写冷却
        old_a = app.llm.health.acquire_probes(keys_a, app.llm._generation, "owner-a", ttl=0.01)
        assert old_a
        await asyncio.sleep(0.03)
        new_a = app.llm.health.acquire_probes(keys_a, app.llm._generation, "owner-b", ttl=5.0)
        assert new_a
        app.llm.health.success(keys_a, generation=app.llm._generation)
        assert app.llm.health.state(keys_a, generation=app.llm._generation)["state"] == "healthy"
        app.llm.cool_route(prov_a, "src:" + a, "upstream", 60.0, scope="backend", leases=old_a)
        assert app.llm.down_until(prov_a.name) == 0.0
        assert app.llm.health.state(keys_a, generation=app.llm._generation)["state"] == "healthy"

        # A 租约过期 → B 接管 → B 失败 → A 迟到成功不得把新冷却冲掉
        old_b = app.llm.health.acquire_probes(keys_b, app.llm._generation, "owner-a", ttl=0.01)
        assert old_b
        await asyncio.sleep(0.03)
        new_b = app.llm.health.acquire_probes(keys_b, app.llm._generation, "owner-b", ttl=5.0)
        assert new_b
        app.llm.health.cool(keys_b, "upstream", 60.0, generation=app.llm._generation)
        assert app.llm.down_until(prov_b.name) > 0.0
        assert app.llm._mark_success(prov_b, "src:" + b, "chat", leases=old_b) is False
        assert app.llm.down_until(prov_b.name) > 0.0
        assert app.llm.health.state(keys_b, generation=app.llm._generation)["state"] == "cooling"
    finally:
        await app.llm.aclose()
        await app.close()


async def test_sent_call_key_change_cannot_rebind_result(server, tmp_path, monkeypatch):
    app = make_app(tmp_path / "pam")
    try:
        a = (await add(app, server, "a", KEY_A))["id"]
        await app.rpc_call("models.order", {"order": [a, "platform"], "disabled": ["platform"]})
        prov = next(p for p in app.cfg.providers if p.name.endswith("#" + a))
        mdl = "src:" + a
        orig_once = app.llm._once
        entered = asyncio.Event()
        release = asyncio.Event()

        async def blocked_once(*args, **kwargs):
            entered.set()
            await release.wait()
            return await orig_once(*args, **kwargs)

        monkeypatch.setattr(app.llm, "_once", blocked_once)

        def change_key(key: str) -> None:
            d = app.model_sources._load()
            it = next(x for x in d["items"] if x["id"] == a)
            it["key"] = app.model_sources._seal(a, key)
            it["key_hint"] = key[-4:]
            it["rev"] = int(it.get("rev") or 0) + 1
            app.db.kv_set("models.sources", json.dumps(d))
            app.model_sources.sync(force=True)

        # 旧 key 已发出且上游成功；发送后用户换成新 key：旧成功不能把新凭据标成 healthy
        app.llm.health.invalidate({prov.name})
        entered.clear()
        release.clear()
        task = asyncio.create_task(app.llm.chat([{"role": "user", "content": "hi"}], role="chat"))
        await asyncio.wait_for(entered.wait(), 3)
        change_key(KEY_B)
        release.set()
        res = await asyncio.wait_for(task, 5)
        assert res.text == "42"
        assert app.llm.provider_health(prov.name, mdl)["state"] != "healthy"
        assert app.llm.served.get("chat") is None

        # 旧 key 已发出且上游 401；发送后用户换成正确新 key：旧失败不能冷却新凭据
        app.llm.health.invalidate({prov.name})
        entered.clear()
        release.clear()
        change_key(KEY_A)  # 当前来源先存的是会 401 的旧 key
        server.keys["a"] = KEY_B  # 上游只接受新 key
        task = asyncio.create_task(app.llm.chat([{"role": "user", "content": "hi"}], role="chat"))
        await asyncio.wait_for(entered.wait(), 3)
        change_key(KEY_B)  # 请求已发出后用户才换 key
        release.set()
        with pytest.raises((LLMError, Exception)):
            await asyncio.wait_for(task, 5)
        assert app.llm.down_until(prov.name) == 0.0
        assert app.llm.health.state([prov.name, f"{prov.name}|{mdl}"])["state"] != "cooling"
    finally:
        await app.llm.aclose()
        await app.close()
