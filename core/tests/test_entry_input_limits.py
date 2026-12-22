# 补扫 核心3c（chat / entry）：入参上限与坏路径
import asyncio
import os
import time

import pytest

import pam.ingest.uploads as up
from conftest import tool_call
from pam.base.rpc_base import RpcError
from pam.conf import familiar_env
from pam.chat import user_input
from pam.entry.rpc import Rpc
from test_gateway import client, login  # noqa: F401  （client 是夹具）

# 分享链接是发给别人的：access.open_base 默认不给局域网 / tailnet 地址（http://192.168.x.x 只有同一张 Wi-Fi 里打得开），
# 所以要有一个对外入口（https 公网）；局域网地址照旧配着，用来证明它不会被拼进分享链接。
# 没有对外入口时按契约回 no_public_base、不给 /#/artifacts?a=… 和 /v1/shared/<tok> 这种裸路径。
@pytest.fixture(autouse=True)
def _lan_base(app):
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = "https://familiar.example.org"  # 分享链接要一个对外入口：局域网地址不再当作分享地址（open_base 默认跳过 lan）


def rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


# ---------- 组 3：入参上限与坏路径 ----------
async def test_chat_history_limit_is_clamped(app):
    for i in range(3):
        app.session_store.add_message("main", "user", f"第{i}句")
    r = rpc(app)
    neg = await r.call("chat.history", {"session_id": "main", "limit": -5})
    assert len(neg["messages"]) == 1  # 负数原来在 SQL 里是「不限」，整库倒出来
    assert len((await r.call("chat.history", {"session_id": "main", "limit": 10**9}))["messages"]) == 3
    assert len((await r.call("chat.history", {"session_id": "main", "limit": 2}))["messages"]) == 2


async def test_history_limit_cap_value():
    from pam.entry.chat_rpc import HISTORY_LIMIT_MAX
    assert 50 < HISTORY_LIMIT_MAX <= 1000


async def test_artifact_with_unsafe_path_is_404_not_500(client, app):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    with app.db.write() as c:
        c.execute("INSERT INTO artifacts(artifact_id,title,kind,path,created_at) VALUES('art_bad','坏','markdown','../../etc/passwd',1)")
    assert (await client.get("/v1/artifacts/art_bad/raw", headers=h)).status == 404
    assert (await client.get("/v1/artifacts/art_bad/file", headers=h)).status == 404


@pytest.mark.parametrize(("lang", "label"), [("zh", "下载 Familiar"), ("en", "Download Familiar")])
async def test_direct_annual_share_includes_language_download_entry(client, app, lang, label):  # noqa: F811
    familiar_env.update(app.cfg.data_dir, {"PAM_SITE_URL": "https://familiar.example.org"})
    html = f'<html lang="{lang}"><head><title>Annual</title></head><body><main>five screens</main></body></html>'
    row = app.artifacts.create_for_delivery("AI 年报", html, "html", session_id=None, delivery_owner="annual_report")
    aid = row["artifact_id"]
    share = app.artifacts.share(aid, link=True)
    token = share["share_url"].rsplit("/", 1)[-1]

    response = await client.get(f"/v1/shared/{token}")
    body = await response.text()
    assert response.status == 200
    assert label in body
    assert f"https://familiar.example.org/download?lang={lang}" in body
    assert token not in body
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "sandbox allow-scripts" in response.headers["Content-Security-Policy"]

    raw = await (await client.get(f"/v1/shared/{token}?download=1")).text()
    assert label not in raw


async def test_share_with_unsafe_path_is_404_not_500(client, app):  # noqa: F811
    with app.db.write() as c:
        c.execute("INSERT INTO artifacts(artifact_id,title,kind,path,created_at) VALUES('art_bad2','坏','markdown','../../x.docx',1)")
    tok = app.artifacts.share("art_bad2", link=True)["share_url"].rsplit("/", 1)[-1]
    assert (await client.get(f"/v1/shared/{tok}")).status == 404
