# 成员显示名实时水合（Review §2.3 第 2、3 条 / FIX-05 P1）：`team.directory` 的四条硬要求。
#
# 这里钉的是「用户到底看见什么」，不是内部函数怎么调：
#   ① 账本里只有 `by: "mem_zs"`，但时间线 / 访客首页 / 成员列表到端上必须是**名字**（裸 mem_ 编号不算展示）；
#   ② 改名立刻生效（`member.updated` 即时失效，不是等 TTL、不是等重启）；
#   ③ 离职显示「张三丰（已离开）」，历史版本照样署他的名；
#   ④ `project.json::members[].display_name` 是**写的那一刻**的快照：改名不回写历史，只在目录查不到人时兜底。
#
# 数据全走真库真账本真端点（成员表、.familiar/iterations.jsonl、/v1/shared/<tok>/…），不 mock 结论。
# 跑：cd core && .venv/bin/python -m pytest tests/group/test_member_directory.py -q
from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.entry import files_http
from pam.entry.rpc import Rpc
from pam.iteration import ledger
from pam.project import service as project_service
from pam.share_sync import links
from pam.team import store as team_store
from pam.team.directory import LEFT_SUFFIX, MEMBER_UPDATED, MemberDirectory, directory_of

GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")
ZS, LS = "mem_zs", "mem_ls"          # 张三（项目属主）/ 李四（团队管理员，用来把张三移出团队）
ZHANG, ZHANG_NEW, LI = "张三", "张三丰", "李四"

ZS_WHO = {"host_id": "h1", "member_id": ZS, "team_id": "tm_local", "role_default": "owner"}
LS_WHO = {"host_id": "h1", "member_id": LS, "team_id": "tm_local", "role_default": "owner"}
# WP-02（REV-02）：增删成员是**管理操作**，只允许团队 owner（平面 A 的 local_owner）——
# 两个成员（owner/editor 旧角色都归一成 write 档）互相移出团队这件事已经不成立。
# 这台机器的本机主人令牌（claims 里不带 member_id/team_id → 平面 local_owner）。
OWNER_WHO = {"host_id": "h1"}


class Conn:
    """网关那条连接的替身：who 就是登录令牌里的 claims（identity.principal 从这里解析 Principal）。"""

    def __init__(self, **who):
        self.who = who or None
        self.public = False


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def modules_on(app) -> None:
    for mid in GROUP_MODULES:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)
    links.ensure_schema(app.db)


def ledger_row(pid: str, *, by: str = ZS, it_id: str = "it_0001") -> dict:
    return {"op": "add", "it_id": it_id, "project_id": pid, "version": "v0.1", "parent": None,
            "at": "2026-12-11T19:41:55+08:00", "by": by, "session_id": "sess_a",
            "checkpoint": {}, "changes": [], "summary": "第一版：把底稿整理成交付物",
            "flags": [], "visibility": "team"}


@pytest.fixture()
async def stage(app, tmp_path):
    """一个真项目：成员张三（属主）+ 李四（管理员）、一条账本行、一条访客只读链接、起好的 HTTP 端点。"""
    modules_on(app)
    team_store.upsert_member(app.db, member_id=ZS, team_id="tm_local", display_name=ZHANG, role="owner")
    team_store.upsert_member(app.db, member_id=LS, team_id="tm_local", display_name=LI, role="owner")
    root = tmp_path / "张三的项目"
    root.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, root, name="张三的项目", kind="finance", owner_member=ZS,
                                         members=[{"member_id": ZS, "role": "owner"},
                                                  {"member_id": LS, "role": "admin"}],
                                         team_id="tm_local")
    ledger.append_events_sync(project_service.ledger_path(str(root)), [ledger_row(pid)])
    tok = links.create_link(app.db, pid, scope="project", created_by=ZS)["tok"]

    web_app = web.Application()
    files_http.add_routes(web_app.router, app)
    client = TestClient(TestServer(web_app))
    await client.start_server()
    yield app, root, pid, tok, client
    await client.close()


async def timeline_item(client, tok: str) -> dict:
    body = await (await client.get(f"/v1/shared/{tok}/timeline?limit=20")).json()
    return body["iterations"][0]


async def head_members(client, tok: str) -> list[dict]:
    body = await (await client.get(f"/v1/shared/{tok}/")).json()
    return body["project"]["members"]


def snapshot_of(root: Path, member_id: str) -> str:
    """`project.json::members[]` 里那一位的 display_name（离线兜底快照）。"""
    meta = project_service.load_project(root)
    assert meta is not None
    row = next(m for m in meta["members"] if m["member_id"] == member_id)
    return str(row.get("display_name") or "")


# ---------------------------------------------------------------- ① 水合 + 改名即时生效 + 离职后缀


async def test_member_display_name_hydration_and_rename_sync(stage):
    app, _root, _pid, tok, client = stage
    r = rpc(app)

    # 建库这一刻：账本只有编号，端上必须是名字
    item = await timeline_item(client, tok)
    assert item["by"] == ZS, "账本里的记录人就是成员编号（真相不变）"
    assert item["by_display_name"] == ZHANG, "时间线要实时水合出名字（Review §2.3）"
    assert item["display_name"] == ZHANG, "访客页按 display_name 读记录人，两个键并列给出"
    assert not item["by_display_name"].startswith("mem_"), "裸成员编号不许当展示名"

    members = await head_members(client, tok)
    assert [m["member_id"] for m in members] == [ZS, LS]
    assert [m["display_name"] for m in members] == [ZHANG, LI], "访客首页的成员名单要带名字"

    listed = await r.call("member.list", {}, Conn(**ZS_WHO))
    assert {m["member_id"]: m["display_name"] for m in listed["members"]["items"]}[ZS] == ZHANG

    # 改名：member.rename_self 之后**下一次读**就是新名（不是等 TTL）
    renamed = await r.call("member.rename_self", {"display_name": ZHANG_NEW}, Conn(**ZS_WHO))
    assert renamed["me"]["display_name"] == ZHANG_NEW
    assert (await timeline_item(client, tok))["by_display_name"] == ZHANG_NEW
    assert (await timeline_item(client, tok))["display_name"] == ZHANG_NEW
    assert [m["display_name"] for m in await head_members(client, tok)] == [ZHANG_NEW, LI]

    # 离职：数据不删、署名还在，但显示「张三丰（已离开）」（本机主人把张三移出团队，不能移自己）
    await r.call("member.remove", {"member_id": ZS}, Conn(**OWNER_WHO))
    item = await timeline_item(client, tok)
    assert item["by"] == ZS and item["by_display_name"] == f"{ZHANG_NEW}{LEFT_SUFFIX}"
    assert item["display_name"] == f"{ZHANG_NEW}{LEFT_SUFFIX}"
    members = await head_members(client, tok)
    assert [m["display_name"] for m in members] == [f"{ZHANG_NEW}{LEFT_SUFFIX}", LI]
    project_members = await r.call("projects.members.list", {"project_id": _pid}, Conn(**LS_WHO))
    assert [m["display_name"] for m in project_members["members"]["items"]] == [f"{ZHANG_NEW}{LEFT_SUFFIX}", LI]


# ---------------------------------------------------------------- ② 快照不追溯，接口实时优先


async def test_project_members_snapshot_survives_member_rename(stage):
    app, root, pid, tok, client = stage
    r = rpc(app)
    assert snapshot_of(root, ZS) == ZHANG, "建项目时把当时的显示名拍进快照"

    await r.call("member.rename_self", {"display_name": ZHANG_NEW}, Conn(**ZS_WHO))

    # 快照不动（离线兜底读的是「那一天的名字」，历史不重写）
    assert snapshot_of(root, ZS) == ZHANG, "改名不许回写 project.json 的历史快照"
    # 但接口给的是实时水合出来的新名（活名字优先于快照）
    listed = await r.call("projects.members.list", {"project_id": pid}, Conn(**LS_WHO))
    assert [m["display_name"] for m in listed["members"]["items"]] == [ZHANG_NEW, LI]
    assert [m["display_name"] for m in (await head_members(client, tok))] == [ZHANG_NEW, LI]
    project = await r.call("projects.get", {"project_id": pid}, Conn(**LS_WHO))
    assert {m["member_id"]: m["display_name"] for m in project["project"]["members"]}[ZS] == ZHANG_NEW

    # 目录查不到这个人（离线 / 跨核项目：库读不到这一行）时退快照：旧名字仍然兜得住
    offline = MemberDirectory(None)
    assert offline.display_name(ZS, snapshot=ZHANG) == ZHANG
    assert offline.display_name(ZS) == "", "连快照都没有时留空，绝不给裸 mem_ 编号"


# ---------------------------------------------------------------- ③ 缓存失效靠事件、命中不查库


async def test_directory_cache_invalidates_on_member_updated(stage):
    app, _root, _pid, _tok, _client = stage
    directory = directory_of(app)
    directory.invalidate()                       # 从干净状态开始（前面的用例可能已经建过表）

    reads0 = directory.reads
    assert directory.display_name(ZS) == ZHANG
    assert directory.reads == reads0 + 1, "第一次用：一次查询建整张表"
    for _ in range(5):
        assert directory.display_name(ZS) == ZHANG
    assert directory.reads == reads0 + 1, "命中不查库（O(1)）"

    # 直接改库、不发事件：缓存还是旧名 → 证明不是「每次都查」也不是 TTL
    team_store.upsert_member(app.db, member_id=ZS, display_name="王五")
    assert directory.display_name(ZS) == ZHANG

    # member.updated 一到，立刻失效那一条（一次回查，不是整份重建）
    app.bus.emit(MEMBER_UPDATED, {"member_id": ZS, "change": "renamed"})
    assert directory.display_name(ZS) == "王五", "改名后缓存必须当场失效（Review §2.3）"
    assert directory.reads == reads0 + 2, "单条失效只回查一条"

    # 离职也是同一条事件路：状态变了，后缀就跟上
    team_store.set_status(app.db, ZS, "left")
    app.bus.emit(MEMBER_UPDATED, {"member_id": ZS, "change": "left"})
    assert directory.display_name(ZS) == f"王五{LEFT_SUFFIX}"

    # 整份失效（invalidate()）后重建：再查一次库
    reads1 = directory.reads
    directory.invalidate()
    assert directory.profiles()[ZS].status == "left"
    assert directory.reads == reads1 + 1

    # 没库的目录（离线 / 单用户核还没建团队表）不炸：直接退快照
    offline = MemberDirectory(None)
    assert offline.display_name(ZS, snapshot=ZHANG) == ZHANG
    assert offline.profiles() == {}


async def test_visitor_timeline_pages_by_cursor(stage):
    """访客时间线也能按游标翻页：`next_cursor` 回传给 `?cursor=` 就是下一页（`next_offset` 照旧可用）。"""
    _app, root, pid, tok, client = stage
    ledger.append_events_sync(project_service.ledger_path(str(root)),
                              [ledger_row(pid, it_id="it_0002")])
    first = await (await client.get(f"/v1/shared/{tok}/timeline?limit=1")).json()
    assert first["total"] == 2 and len(first["iterations"]) == 1
    assert first["next_cursor"] and first["next_offset"] == 1, "老键 next_offset 与游标并列给"
    nxt = await (await client.get(f"/v1/shared/{tok}/timeline?limit=1&cursor={first['next_cursor']}")).json()
    assert len(nxt["iterations"]) == 1
    assert nxt["iterations"][0]["it_id"] != first["iterations"][0]["it_id"], "第二页给的是另一条"
    assert nxt["next_cursor"] is None and nxt["next_offset"] is None, "翻到底：游标与老键都说没有下一页"


def test_directory_never_returns_bare_member_id(tmp_path):
    """纯内存口径：库里名字为空、快照也没有 → 空串；快照给的是编号 → 也不当名字。"""
    directory = MemberDirectory(None)
    assert directory.display_name("mem_x") == ""
    assert directory.display_name("mem_x", snapshot="mem_x") == ""
    directory.resign("mem_x", display_name="赵六")
    assert directory.display_name("mem_x") == "赵六"
    assert json.dumps(directory.hydrate("mem_x"), ensure_ascii=False) == '{"display_name": "赵六", "handle": "mem_x"}'


# ---------------------------------------------------------------- ⑤ 一次请求内批量水合（不许 N+1）


async def test_timeline_hydration_is_one_query_not_n_plus_one(stage):
    """20 条时间线 + 20 个成员：水合**不许**按行回查（那是 N+1）。

    目录的读计数 `reads` 就是证据：整表一次装载之后，20 行水合的读次数必须还是 1（不是 20，也不是 21）。
    改名 / 新成员才会走到单条回查——这条用例里没有改名，所以一次都不该多。
    """
    app, root, pid, tok, client = stage
    for i in range(18):  # 加上原有的张三 / 李四，一共 20 个成员
        team_store.upsert_member(app.db, member_id=f"mem_n{i:02d}", team_id="tm_local",
                                 display_name=f"成员{i:02d}", role="editor")
    rows = [ledger_row(pid, it_id=f"it_{i:04d}", by=f"mem_n{i:02d}" if i < 18 else (ZS if i == 18 else LS))
            for i in range(20)]
    ledger.append_events_sync(project_service.ledger_path(str(root)), rows)
    directory = directory_of(app)
    directory.invalidate()  # 从干净状态开始数
    body = await (await client.get(f"/v1/shared/{tok}/timeline?limit=20")).json()
    items = body["iterations"]
    assert len(items) == 20
    # `by` 仍是账本里的编号（契约不变），名字并列出在 display_name / by_display_name 上
    assert all(str(it["by"]).startswith("mem_") for it in items), "编号键保留原样（不改造账本语义）"
    names = [it.get("display_name") or it.get("by_display_name") for it in items]
    assert all(n and not str(n).startswith("mem_") for n in names), f"到端上必须是名字：{names}"
    assert {ZHANG, LI} & set(names), "张三 / 李四的名字也要水合出来"
    assert directory.reads == 1, f"20 行水合查了 {directory.reads} 次库：按行回查就是 N+1"
