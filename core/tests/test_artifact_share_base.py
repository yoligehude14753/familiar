# 没有对外地址时不给裸链接（本轮 access.open_base 跳过 kind == "local" 之后）：纯本机核（mac-solo，名册里只有
# http://127.0.0.1:18820）拿不到地址前缀，artifacts.share 以前会拼出 /#/artifacts?a=… 和 /v1/shared/<tok> 这种裸路径，
# 还会把 shared 置真、UI 显示「已分享」，用户复制出去连本机都打不开。现在按 projects.py 的写法：base 为空就不拼，
# 回 no_public_base 让人去 设置 › 设备 打开通道；有地址时行为不变。
# 跑：uv run pytest tests/test_artifact_share_base.py
import json

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc

LAN = "http://192.168.1.20:"


def rpc(app):
    return Rpc(app, background=lambda c: None)


def local_only(app):
    """纯本机核：名册里只有回环地址（kind=local），没有局域网 / 公网入口 → access.open_base 回空串。"""
    app.cfg.gw_hosts, app.cfg.internet_url, app.cfg.public_url = ["127.0.0.1"], "", ""


async def test_share_without_base_gives_no_links_and_no_shared_state(app):
    local_only(app)
    assert app.access.open_base() == "" and app.artifacts.share_base() == ""  # 前提：真没有地址
    aid = app.artifacts.create("周报", "# 周报", "markdown")["artifact_id"]

    out = app.artifacts.share(aid)  # 复制链接
    assert out["ok"] is False and out["error"] == "no_public_base" and out["shared"] is False
    assert out["artifact_id"] == aid
    assert "还没有对外地址" in out["message"] and "设置 › 设备" in out["message"] and "在外面也能连回电脑" in out["message"]
    assert "url" not in out and "path" not in out  # 不拼 /#/artifacts?a=…

    fw = app.artifacts.share(aid, link=True)  # 转发：也不建 token，不置 shared
    assert fw["error"] == "no_public_base" and "share_url" not in fw and "share_path" not in fw
    assert fw["shared"] is False
    assert app.artifacts.is_shared(aid) is False and app.artifacts._share_tokens() == {}
    item = next(x for x in app.artifacts.list_items() if x["artifact_id"] == aid)
    assert item["shared"] is False and "share_url" not in item
    assert app.artifacts.shares() == []
    app.cfg.language = "en"
    for link in (False, True):
        en = app.artifacts.share(aid, link=link)
        assert en["error"] == "no_public_base" and "Settings › Devices" in en["message"]
        assert "Reach this computer when you're away" in en["message"] and "设置" not in en["message"]
    assert not app.artifacts.is_shared(aid)


async def test_share_rpc_surfaces_no_public_base(app):
    local_only(app)
    aid = app.artifacts.create("周报", "# 周报", "markdown")["artifact_id"]
    for params in ({"artifact_id": aid}, {"artifact_id": aid, "link": True}):
        with pytest.raises(RpcError) as e:
            await rpc(app).call("artifacts.share", params)
        assert e.value.code == "no_public_base" and "设置 › 设备" in str(e.value) and "在外面也能连回电脑" in str(e.value)


async def test_share_with_base_uses_the_public_entry(app):
    """有对外地址（https 公网入口）时行为不变：url / share_url 都走它，局域网地址不参与。"""
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]  # 同一张 Wi-Fi 的局域网地址：分享链接里不该出现
    app.cfg.internet_url = "https://familiar.example.org"
    aid = app.artifacts.create("周报", "# 周报", "markdown")["artifact_id"]
    plain = app.artifacts.share(aid)
    assert plain["shared"] is False and "share_url" not in plain
    assert plain["path"] == f"/#/artifacts?a={aid}"
    assert plain["url"] == f"https://familiar.example.org/#/artifacts?a={aid}"

    fw = app.artifacts.share(aid, link=True)
    assert fw["shared"] is True and fw["share_path"].startswith("/v1/shared/")
    assert fw["share_url"] == f"https://familiar.example.org{fw['share_path']}"
    assert app.artifacts.share_url(fw["share_path"].rsplit("/", 1)[1]) == fw["share_url"]
    item = next(x for x in app.artifacts.list_items() if x["artifact_id"] == aid)
    assert item["shared"] is True and item["share_url"] == fw["share_url"]
    assert [s["share_url"] for s in app.artifacts.shares()] == [fw["share_url"]]
    assert not any(LAN in x for x in (plain["url"], fw["share_url"], item["share_url"]))  # 局域网地址绝不进分享地址


async def test_share_never_treats_the_lan_address_as_an_outside_address(app):
    """名册里只有局域网（lan_auto 探测到的内网地址）+ 回环：分享链接不给 http://192.168.x.x——只有同一张 Wi-Fi 的人打得开。
    「给本机手机直接打开」的那条路（open_base(allow_lan=True)）照旧给局域网地址。"""
    app.cfg.gw_hosts, app.cfg.internet_url, app.cfg.public_url = ["127.0.0.1", "192.168.1.20"], "", ""
    assert app.access.open_base() == "" and app.artifacts.share_base() == ""
    assert app.access.open_base(allow_lan=True) == f"http://192.168.1.20:{app.cfg.gw_port}"
    aid = app.artifacts.create("周报", "# 周报", "markdown")["artifact_id"]
    out = app.artifacts.share(aid, link=True)
    assert out["ok"] is False and out["error"] == "no_public_base"
    assert "http://192.168" not in json.dumps(out, ensure_ascii=False)  # share_url 绝不拼出 http://192.168.x.x
    assert app.artifacts.is_shared(aid) is False
    assert app.artifacts.share_url("sometoken") is None  # 没有对外地址时连裸路径都不给


async def test_shared_row_survives_losing_the_address_but_drops_bare_paths(app):
    """先有地址分享出去、之后名册只剩回环：列表 / 预览 / 「分享出去的链接」都不给 /v1/shared/<tok> 裸路径，记录还在（还能停止分享）。"""
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = "https://familiar.example.org"
    aid = app.artifacts.create("周报", "# 周报", "markdown")["artifact_id"]
    fw = await rpc(app).call("artifacts.share", {"artifact_id": aid, "link": True})
    tok = fw["share_path"].rsplit("/", 1)[1]

    local_only(app)  # 地址没了（用户关掉通道 / 只剩纯本机核）
    assert app.artifacts.shared(tok)["artifact_id"] == aid and app.artifacts.is_shared(aid) is True
    item = next(x for x in app.artifacts.list_items() if x["artifact_id"] == aid)
    assert item["shared"] is True and "share_url" not in item
    shares = app.artifacts.shares()
    assert [(s["artifact_id"], s.get("share_url"), s.get("unavailable")) for s in shares] == [(aid, None, "no_public_base")]
    got = await rpc(app).call("artifacts.get", {"artifact_id": aid})
    assert got["shared"] is True and "share_url" not in got and tok not in str(got)
