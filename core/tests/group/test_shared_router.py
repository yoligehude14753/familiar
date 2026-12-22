# FIX-04 的路由侧验收（Review §2.3 / §4.1）：`/v1/shared/` 只有一个分发器。
#
# 这一份管四件事：
#   1) 三个 pattern 各注册一次（再没有两条同 pattern 的 add_get 互相遮蔽）；
#   2) `shares.create` 的 url 带尾斜杠；`/v1/shared/<tok>` 与 `/v1/shared/<tok>/` 都 200 且返回体一致；
#   3) 项目级 token 与 0.6.1 产物级 token 同时存在：各自返回正确内容、互不干扰，不存在的 token 404；
#   4) 分发只看 token 在 `share_links` 里的状态（撤销 / 过期 / 模块关闭都回落到 0.6.1 那条路 → 404）。
#
# 跑：cd core && PYTHONPATH=$PWD/src ../.venv/bin/python -m pytest tests/group/test_shared_router.py -q
from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.entry import files_http
from pam.entry.rpc import Rpc
from pam.entry.shared_router import SHARED_PATHS, is_group_link
from pam.iteration import ledger
from pam.project import service as project_service
from pam.share_sync import links
from pam.team import store as team_store

GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")


def on(app, *mids: str) -> None:
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)
    links.ensure_schema(app.db)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def make_project(app, where: Path, name: str = "某项目") -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, where, name=name, kind="finance", owner_member="mem_owner",
                                        team_id="tm_local")
    return where, pid


def add_ledger_row(root: Path, pid: str, it_id: str = "it_0001") -> dict:
    row = {"op": "add", "it_id": it_id, "project_id": pid, "version": "v1", "parent": None,
           "at": "2026-12-11T10:00:00+08:00", "by": "mem_owner", "session_id": "sess_a",
           "checkpoint": {}, "changes": [], "summary": "第一版：把底稿整理成交付物", "flags": [],
           "visibility": "team"}
    ledger.append_events_sync(project_service.ledger_path(str(root)), [row])
    return row


@pytest.fixture()
async def shared_client(app):
    """只挂 HTTP 路由（不经网关中间件）：访客端点不需要登录，这正是它要验的。"""
    web_app = web.Application()
    files_http.add_routes(web_app.router, app)
    client = TestClient(TestServer(web_app))
    await client.start_server()
    yield client
    await client.close()


async def guest_project(app, tmp_path, name: str = "只读项目"):
    on(app, *GROUP_MODULES)
    root, pid = make_project(app, tmp_path / name, name)
    add_ledger_row(root, pid)
    (root / "交付物").mkdir(exist_ok=True)
    (root / "交付物" / "回复.md").write_text("# 回复\n", encoding="utf-8")
    link = links.create_link(app.db, pid, scope="project", created_by="mem_owner")
    return root, pid, link


# ---------------------------------------------------------------- 1. 只有一处注册


def test_shared_prefix_has_one_registration_per_pattern(app):
    """/v1/shared/ 前缀下只有三个 resource、三条 GET，与 SHARED_PATHS 一一对应（没有重复 pattern 互相遮蔽）。"""
    on(app, "share_sync", "project", "team")
    web_app = web.Application()
    files_http.add_routes(web_app.router, app)
    shared = [r for r in web_app.router.resources() if str(r.canonical).startswith("/v1/shared")]
    # aiohttp 的 canonical 会把 `{tail:.*}` 归一成 `{tail}`（正则仍生效），这里按归一后的写法比
    assert sorted(str(r.canonical) for r in shared) == sorted(
        ["/v1/shared/{token}", "/v1/shared/{token}/", "/v1/shared/{token}/{tail}"])
    # aiohttp 给每条 GET 自动补一条 HEAD，所以按 method 数 GET：三条 GET 对应三个 pattern
    assert sum(1 for r in shared for rt in r if rt.method == "GET") == len(SHARED_PATHS) == 3


# ---------------------------------------------------------------- 2. 尾斜杠


async def test_shared_router_trailing_and_no_trailing_slash(app, tmp_path, shared_client):
    """url 统一带尾斜杠；不带斜杠的地址同样 200，且两个地址的返回体逐字节一致。"""
    _root, pid, _link = await guest_project(app, tmp_path, "尾斜杠项目")
    made = await rpc(app).call("shares.create", {"project_id": pid})
    tok = made["tok"]
    assert made["url"] == f"/v1/shared/{tok}/", made["url"]
    assert made["url"].endswith("/")

    without = await shared_client.get(f"/v1/shared/{tok}")
    with_slash = await shared_client.get(f"/v1/shared/{tok}/")
    assert without.status == 200 and with_slash.status == 200
    a, b = await without.json(), await with_slash.json()
    assert a == b, "带斜杠与不带斜杠必须是同一个回包"
    assert a["project"]["project_id"] == pid and a["read_only"] is True

    # 子路径也照旧（尾斜杠写法不把 tail 吃掉）
    assert (await shared_client.get(f"/v1/shared/{tok}/timeline")).status == 200
    assert (await shared_client.get(f"/v1/shared/{tok}/i/it_0001")).status == 200
    assert (await shared_client.get(f"/v1/shared/{tok}/f/交付物/回复.md")).status == 200


# ---------------------------------------------------------------- 3. 与 0.6.1 产物分享共存


async def test_shared_router_coexists_with_legacy_artifact_share(app, tmp_path, shared_client):
    """项目级 token 与 0.6.1 产物级 token 同时存在：各回各的内容，互不干扰；不存在的 token 404。"""
    _root, pid, group_link = await guest_project(app, tmp_path, "共存项目")
    group_tok = group_link["tok"]

    # 0.6.1 的产物分享：kv 里的 token，与 share_links 完全无关。
    # 发行线起 artifacts.share 在「没有对外地址」时按契约回 no_public_base、不拼裸链接（见 test_artifact_share_base.py），
    # 所以这里先给这台测试机一条对外地址，测的才是分享本身。
    # 注意：不能只给局域网地址 —— 登录重写轮起 access.open_base 默认 allow_lan=False（分享链接是发给外人的，
    # http://192.168.x.x 只有同一张 Wi-Fi 打得开，见 test_artifact_share_base.py:test_share_never_treats_the_lan_address...），
    # 只给 192.168.1.20 会走 no_public_base 分支、拿不到 share_path。
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = "https://familiar.example.org"
    aid = app.artifacts.create("周报", "# 周报正文\n\n放在这里的东西", "markdown")["artifact_id"]
    legacy_path = app.artifacts.share(aid, link=True)["share_path"]
    assert legacy_path.startswith("/v1/shared/")
    legacy_tok = legacy_path.rsplit("/", 1)[1]
    assert legacy_tok != group_tok

    # 项目级 token → 访客端点（项目头 JSON）
    head = await shared_client.get(f"/v1/shared/{group_tok}/")
    assert head.status == 200
    body = await head.json()
    assert body["project"]["project_id"] == pid and body["iterations"]["total"] == 1

    # 产物级 token → 0.6.1 的产物分享（原文）
    page = await shared_client.get(legacy_path)
    assert page.status == 200 and "周报正文" in (await page.text())

    # 两条 token 各在各的账本里：互不越界
    assert app.artifacts.shared(group_tok) is None
    assert links.resolve(app.db, legacy_tok) is None

    # 不存在的 token：两条路都 404（带不带斜杠都一样）
    for path in ("/v1/shared/nope_never_existed", "/v1/shared/nope_never_existed/",
                 "/v1/shared/nope_never_existed/timeline"):
        assert (await shared_client.get(path)).status == 404, path


# ---------------------------------------------------------------- 4. 分发只看数据


async def test_dispatcher_routes_by_token_state(app, tmp_path):
    """撤销 / 过期 / 模块关闭 → 不再归访客端点管（回落到 0.6.1 那条路 → 404），与注册顺序无关。"""
    on(app, *GROUP_MODULES)
    _root, pid = make_project(app, tmp_path / "分发判定项目", "分发判定项目")

    live = links.create_link(app.db, pid, scope="project", created_by="mem_owner")
    assert is_group_link(app, live["tok"]) is True

    revoked = links.create_link(app.db, pid, scope="project", created_by="mem_owner")
    links.revoke(app.db, revoked["tok"])
    assert is_group_link(app, revoked["tok"]) is False

    expired = links.create_link(app.db, pid, scope="project", ttl_s=0, created_by="mem_owner")
    assert is_group_link(app, expired["tok"]) is False

    assert is_group_link(app, "") is False
    assert is_group_link(app, "nope_never_existed") is False

    # 模块关着：这条链接等于不存在（产物分享不受影响，见 files_http 的注册注释）
    app.modules.set("share_sync", False)
    assert is_group_link(app, live["tok"]) is False
