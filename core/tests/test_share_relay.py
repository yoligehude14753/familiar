# 共享算力中继地址（share_relay.py，CONTRACT「共享算力 v1」中继地址）：地址只在 <数据目录>/familiar.env 的 PAM_SHARE_RELAY_URL（没有优先级叠加）；
# 没写这一行时分享方和兑换方都默认用默认通道（不用采用、没确认框）；「恢复默认」= 删掉这一行；地址校验；写成空 = 明确不用通道，兑换回 no_relay 并给出去哪填的提示。
from __future__ import annotations

import pytest

from pam.conf import config_table, familiar_env
from pam.model import share_relay
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

DEFAULT = config_table.default("PAM_SHARE_RELAY_URL")


def rpc(app):
    return Rpc(app, background=lambda c: None)


async def test_blank_line_means_no_channel(app):
    familiar_env.update(app.cfg.data_dir, {"PAM_SHARE_RELAY_URL": ""})  # 自建构建不带默认通道：文件里明确写成空
    v = await rpc(app).call("share.relay.get", {})
    assert v["current"] == "" and v["source"] == "file" and v["disabled"] is True and app.compute_share.relay_url() == ""
    assert (await rpc(app).call("share.list", {}))["status"]["state"] == "no_relay"


async def test_default_can_be_set_explicitly(app):
    r = rpc(app)
    v = await r.call("share.relay.set", {"url": DEFAULT + "/"})
    assert v["current"] == DEFAULT and v["source"] == "file" and v["user"] == DEFAULT
    assert familiar_env.explicit("PAM_SHARE_RELAY_URL", app.cfg.data_dir) == DEFAULT  # 写了就是写了，之后默认值再变它也不跟着变
    assert app.compute_share.relay_url() == DEFAULT and app.model_sources.share.relay_url() == DEFAULT


async def test_default_is_official_channel_without_adopting(app):
    r = rpc(app)
    v = await r.call("share.relay.get", {})
    # 什么都没写：分享方和兑换方都默认用默认通道，不用先「采用」
    assert v["current"] == DEFAULT == "https://share.yoliyoli.uk" and v["source"] == "default" and v["user"] == "" and "editable" not in v
    assert v["recommended"]["url"] == DEFAULT and v["recommended"]["name"] in ("默认通道", "Default channel")  # 没有「官方云」：显示名不叫「官方通道」（backlog U-06）
    assert app.compute_share.relay_url() == DEFAULT and app.model_sources.share.relay_url() == DEFAULT
    assert (await r.call("share.list", {}))["relay"]["configured"] is True
    assert (await r.call("share.list", {}))["status"]["state"] == "idle"  # 没有进行中的分享：idle，不是 no_relay
    v = await r.call("share.relay.set", {"url": "https://mine.example/"})  # 用户可以改成自己的：写进 familiar.env
    assert v["current"] == "https://mine.example" and v["source"] == "file"
    assert familiar_env.explicit("PAM_SHARE_RELAY_URL", app.cfg.data_dir) == "https://mine.example"
    assert app.compute_share.relay_url() == "https://mine.example" and app.model_sources.share.relay_url() == "https://mine.example"
    v = await r.call("share.relay.set", {"url": ""})  # 恢复默认 = 删掉这一行
    assert v["current"] == DEFAULT and v["source"] == "default" and familiar_env.explicit("PAM_SHARE_RELAY_URL", app.cfg.data_dir) is None
    assert app.compute_share.relay_url() == DEFAULT
    app.modules.set("compute_share", True)
    assert (await r.call("share.list", {}))["relay"]["configured"] is True


async def test_only_the_file_is_a_source(app, monkeypatch):
    r = rpc(app)
    monkeypatch.setenv("PAM_SHARE_RELAY_URL", "https://env.example")  # 进程环境变量、旧名都不是来源
    monkeypatch.setenv("PAM_SHARE_RELAY", "https://old-env.example")
    monkeypatch.setenv("HA_SHARE_RELAY_URL", "https://ha.example")
    p = app.cfg.data_dir / "config.toml"
    p.write_text(p.read_text() + '\n[compute_share]\nrelay_url = "https://cfg.example"\n')  # 旧版 config.toml 的写法：运行时不再读
    assert (await r.call("share.relay.get", {}))["current"] == DEFAULT  # 这些都不是来源：没写就是默认
    await r.call("share.relay.set", {"url": "https://a.example https://b.example"})
    v = await r.call("share.relay.get", {})
    assert v["source"] == "file" and v["relays"] == ["https://a.example", "https://b.example"]
    assert app.compute_share.relay_url() == "https://a.example"
    v = await r.call("share.relay.set", {"url": ""})  # 恢复默认 = 删掉这一行
    assert v["source"] == "default" and v["current"] == DEFAULT and v["user"] == ""
    assert familiar_env.explicit("PAM_SHARE_RELAY_URL", app.cfg.data_dir) is None and app.compute_share.relay_url() == DEFAULT


async def test_editing_the_file_by_hand_takes_effect(app):
    familiar_env.update(app.cfg.data_dir, {"PAM_SHARE_RELAY_URL": "https://mine.example"})
    assert (await rpc(app).call("share.relay.get", {}))["current"] == "https://mine.example"
    assert app.compute_share.relay_url() == "https://mine.example"


@pytest.mark.parametrize("bad", ["share.yoliyoli.uk", "ftp://x.example", "https://", "https://x.example/?a=1",
                                 "https://x.example/#FAMILIAR-7KQ2-M9XD-4HTP-R3WB",
                                 "https://x.example/s#FAMILIAR-7KQ2-M9XD-4HTP-R3WB"])
async def test_set_rejects_bad_url(app, bad):
    with pytest.raises(RpcError) as e:
        await rpc(app).call("share.relay.set", {"url": bad})
    assert e.value.code == "bad_request"
    assert (await rpc(app).call("share.relay.get", {}))["source"] == "default"  # 填错的不保存，仍是默认


@pytest.mark.parametrize("bad, why", [
    ("share.yoliyoli.uk", "通道地址要以 https:// 开头"),  # 没写协议
    ("ftp://x.example", "通道地址要以 https:// 开头"),  # 协议不对
    ("https://", "通道地址要以 https:// 开头"),  # 没有主机
    ("https://x.example/?a=1", "通道地址不能带 ? 或 #"),  # 带 query
    ("https://x.example/#FAMILIAR-7KQ2-M9XD-4HTP-R3WB", "通道地址不能带 ? 或 #"),  # 口令粘进了这个框
    ("https://x.example/s#FAMILIAR-7KQ2-M9XD-4HTP-R3WB", "通道地址不能带 ? 或 #"),  # 整条邀请链接
])
async def test_set_says_which_kind_of_wrong(app, bad, why):
    """两类错分开说：协议 / 主机不对，和「带了 ? 或 #」（BUG-05：把算力链接粘进通道地址框时说不清哪错了）。"""
    with pytest.raises(RpcError) as e:
        await rpc(app).call("share.relay.set", {"url": bad})
    assert e.value.code == "bad_request"  # 只改文案，行为不变：照旧全拒、照旧 bad_request
    msg = str(e.value)
    assert msg.startswith(why)
    assert bad.rstrip("/") in msg  # 报错里带上用户填的那一段，好对上号（https:// 会被 _split 去掉末尾的 /）


async def test_set_requires_string(app):
    with pytest.raises(RpcError) as e:
        await rpc(app).call("share.relay.set", {})
    assert e.value.code == "bad_request"


async def test_redeem_without_relay_says_where_to_set(app):
    assert app.modules.enabled("share_receive")  # MVP V0.1 默认开
    familiar_env.update(app.cfg.data_dir, {"PAM_SHARE_RELAY_URL": ""})  # 明确不用通道（自建的不带通道）
    r = await rpc(app).call("models.share_redeem", {"code": "FAMILIAR-7KQ2-M9XD-4HTP-R3WB"})
    assert r["ok"] is False and r["code"] == "no_relay" and "共享算力" in r["error"]
