# 官方免费算力入口（MVP A1）：开关关时（默认）完全不展示、开时一点即用，且与口令兑换同一条路（官方口令在官方中继兑换成一条 official 的共享来源）；
# 不要账号；口令不下发给客户端；不跟「用别人的共享算力」模块走。
from __future__ import annotations

import json

from test_paid_fallback import use_real_llm
from test_share_receive import CODE, relay  # noqa: F401  （relay 是夹具）

from pam.conf import familiar_env
from pam.entry.rpc import Rpc


def write_switch(app, relay_url: str, enabled: bool) -> None:
    f = app.cfg.data_dir / "config.toml"
    text = f.read_text() if f.exists() else ""
    text = text.split("\n[free_compute]")[0]
    f.write_text(text + f'\n[free_compute]\nenabled = {"true" if enabled else "false"}\ncode = "{CODE}"\n')
    familiar_env.update(app.cfg.data_dir, {"PAM_FREE_COMPUTE_RELAY_URL": relay_url or None})  # 通道地址在 familiar.env（配置表），开关和口令在 config.toml


async def test_switch_off_hides_entry_and_changes_nothing(app, relay):
    # 用户 11-10 21:27 定：本阶段不开放、不展示——关着时 models.list 不带 free_compute（客户端据此整行不画），get 只回 off、不给名字
    rpc = Rpc(app, background=lambda c: None)
    assert await rpc.call("models.free_compute.get", {}) == {"state": "off"}  # 没配：默认关
    assert "free_compute" not in await rpc.call("models.list", {})
    write_switch(app, relay.url, False)
    assert await rpc.call("models.free_compute.get", {}) == {"state": "off"}
    r = await rpc.call("models.free_compute.use", {})
    assert r["ok"] is False and r["code"] == "off"
    assert relay.redeems == []  # 关着不去中继
    v = await rpc.call("models.list", {})
    assert "free_compute" not in v and not [s for s in v["sources"] if s["kind"] == "share"]
    assert "官方免费算力" not in json.dumps(v, ensure_ascii=False)


async def test_switch_on_one_tap_uses_same_path_as_code(app, relay):
    llm = use_real_llm(app)
    app.modules.set("share_receive", False)  # 官方免费算力不靠「用别人的共享算力」这个开关
    write_switch(app, relay.url, True)
    rpc = Rpc(app, background=lambda c: None)
    st = await rpc.call("models.free_compute.get", {})
    assert st["state"] == "on" and st["id"] is None
    r = await rpc.call("models.free_compute.use", {})  # 一点即用
    assert r["ok"] and r["added"] and r["id"]
    assert relay.redeems[0]["code"] == CODE and "/share/redeem" in relay.sig_paths  # 与口令兑换同一条路：同一个中继接口、同样带设备签名
    v = await rpc.call("models.list", {})
    row = v["sources"][0]
    assert row["id"] == r["id"] and row["kind"] == "share" and row["official"] and row["name"] == "官方免费算力" and row["in_use"]
    assert v["free_compute"] == {"state": "on", "name": "官方免费算力", "id": r["id"], "in_order": True}
    for blob in (json.dumps(v), json.dumps(st), json.dumps(r)):
        assert CODE not in blob  # 官方口令不下发
    res = await llm.chat([{"role": "user", "content": "hi"}])
    assert res.text == "来自老王" and app.model_sources.source_of(res.provider)["official"] is True
    # 额度刷新不会把名字改成中继给的 label
    assert (await app.model_sources.share_quota(r["id"]))["name"] == "官方免费算力"
    # 再点一次：同一个分享原位替换，不多出一条
    await rpc.call("models.free_compute.use", {})
    assert len([s for s in (await rpc.call("models.list", {}))["sources"] if s["kind"] == "share"]) == 1
    await llm.aclose()


async def test_env_switch_overrides_config(app, relay, monkeypatch):
    write_switch(app, relay.url, True)
    monkeypatch.setenv("PAM_FREE_COMPUTE", "0")
    rpc = Rpc(app, background=lambda c: None)
    assert (await rpc.call("models.free_compute.get", {}))["state"] == "off"
    assert (await rpc.call("models.free_compute.use", {}))["code"] == "off"
    assert "free_compute" not in await rpc.call("models.list", {})
    monkeypatch.setenv("PAM_FREE_COMPUTE", "1")
    assert (await rpc.call("models.free_compute.get", {}))["state"] == "on"
    assert (await rpc.call("models.list", {}))["free_compute"]["state"] == "on"
