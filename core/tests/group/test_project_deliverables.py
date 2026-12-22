"""成员端交付物（D-03）：`projects.get` 的项目头必须带 `deliverables`，且与访客端**同形**。

缺陷原样：成员项目页的「交付物」区恒为空态——`projects.get` 的项目对象里根本没有 `deliverables` 这个字段，
而同一份清单在访客只读链接 `/v1/shared/<tok>/` 的项目头里是齐的。端上只能显示「这台 Familiar 还没返回交付物清单」。

修法（`pam/project/deliverables.py` 是唯一序列化处）：成员端与访客端吃同一个函数，
函数返回 `DeliverableItemDTO.to_dict()` 的列表；没有交付物时是**空数组**而不是缺字段。

本文件锁住三件事：
  ① 建项目 + 1 个交付物 → `projects.get` 的项目头里有它（路径 / 它来自哪一版 / 字节数）；
  ② 访客端与成员端**逐键相同**（同一份形状，不是「差不多」）；
  ③ 没有交付物时 `deliverables == []`（字段在、内容空，页面据此才分得清「空态」与「没给字段」）。

跑：cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/group/test_project_deliverables.py -q
"""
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

GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")
DELIVERABLE = "交付物/证监会反馈回复_v1.md"


# ---------------------------------------------------------------- 夹具


def _rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def _modules_on(app) -> None:
    for mid in GROUP_MODULES:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)
    links.ensure_schema(app.db)


def _row(pid: str, *, it_id: str = "it_0001", changes: list[dict] | None = None) -> dict:
    return {"op": "add", "it_id": it_id, "project_id": pid, "version": "v0.1", "parent": None,
            "at": "2026-12-11T19:41:55+08:00", "by": "mem_zs", "session_id": "sess_a", "checkpoint": {},
            "changes": changes if changes is not None else [
                {"path": DELIVERABLE, "op": "add", "bytes": 1382, "summary": "新增行业对比表"}],
            "summary": "补齐毛利率差异说明", "flags": [], "visibility": "team"}


def _make(app, where: Path, *, with_deliverable: bool) -> str:
    where.mkdir(parents=True, exist_ok=True)
    (where / "交付物").mkdir(exist_ok=True)
    (where / "交付物" / "证监会反馈回复_v1.md").write_text("# 回复\n", encoding="utf-8")
    pid = project_service.create_project(app.db, where, name="披露项目", kind="finance",
                                        owner_member="mem_zs", team_id="tm_local")
    ledger.append_events_sync(project_service.ledger_path(str(where)),
                              [_row(pid, changes=None if with_deliverable else [])])
    return pid


@pytest.fixture()
async def both(app, tmp_path: Path):
    """同一个项目：成员端走 RPC，访客端走 /v1/shared/<tok>/（同一条只读链接）。"""
    _modules_on(app)
    root = tmp_path / "项目"
    pid = _make(app, root, with_deliverable=True)
    empty_root = tmp_path / "空项目"
    empty_pid = _make(app, empty_root, with_deliverable=False)
    tok = links.create_link(app.db, pid, scope="project", created_by="mem_zs")["tok"]
    empty_tok = links.create_link(app.db, empty_pid, scope="project", created_by="mem_zs")["tok"]
    web_app = web.Application()
    files_http.add_routes(web_app.router, app)
    client = TestClient(TestServer(web_app))
    await client.start_server()
    yield {"root": root, "pid": pid, "tok": tok, "empty_pid": empty_pid, "empty_tok": empty_tok, "client": client}
    await client.close()


# ---------------------------------------------------------------- ① 成员端有清单


async def test_member_project_head_lists_deliverables(app, both) -> None:
    """建项目 + 1 个交付物 → projects.get 的项目头里有它（页面据此不再恒为空态）。"""
    got = await _rpc(app).call("projects.get", {"project_id": both["pid"]})
    project = got["project"]
    assert "deliverables" in project, "projects.get 的项目对象没有 deliverables（D-03 的原样）"
    assert [d["path"] for d in project["deliverables"]] == [DELIVERABLE]
    item = project["deliverables"][0]
    assert item["it_id"] == "it_0001" and item["version"] == "v0.1" and item["bytes"] == 1382


# ---------------------------------------------------------------- ② 两端同形


async def test_member_and_guest_see_the_same_shape(app, both) -> None:
    """访客端与成员端的 `deliverables[]` 逐键相同（同一个序列化函数，不许两份口径）。"""
    member = (await _rpc(app).call("projects.get", {"project_id": both["pid"]}))["project"]["deliverables"]
    head = await (await both["client"].get(f"/v1/shared/{both['tok']}/")).json()
    guest = head["project"]["deliverables"]
    assert member == guest, f"成员端与访客端不一致：\n成员 {member}\n访客 {guest}"
    assert set(member[0]) == set(guest[0]) == {"path", "it_id", "version", "bytes", "updated_at", "summary"}


# ---------------------------------------------------------------- ③ 空是空数组


async def test_no_deliverables_is_an_empty_array_not_a_missing_field(app, both) -> None:
    """没有交付物时字段仍在、值是 `[]`：页面据此分得清「真的没有」与「后端没给这个字段」。"""
    member = (await _rpc(app).call("projects.get", {"project_id": both["empty_pid"]}))["project"]
    assert "deliverables" in member and member["deliverables"] == []
    head = await (await both["client"].get(f"/v1/shared/{both['empty_tok']}/")).json()
    assert head["project"]["deliverables"] == []


# ---------------------------------------------------------------- 清单口径（与访客端同一条）


async def test_ledger_path_without_a_file_is_listed_by_neither_side(app, both) -> None:
    """账本里写了、磁盘上已经没有的路径，两边都不列（点下载只会 404，不如如实不列）。"""
    ledger.append_events_sync(project_service.ledger_path(str(both["root"])), [
        {**_row(both["pid"], it_id="it_0002", changes=[
            {"path": "交付物/证据清单.md", "op": "add", "bytes": 20}]), "version": "v0.2",
         "parent": "it_0001", "at": "2026-12-11T20:15:00+08:00"}])
    member = (await _rpc(app).call("projects.get", {"project_id": both["pid"]}))["project"]["deliverables"]
    head = await (await both["client"].get(f"/v1/shared/{both['tok']}/")).json()
    assert [d["path"] for d in member] == [DELIVERABLE]
    assert member == head["project"]["deliverables"], f"成员 {member} 与访客 {head['project']['deliverables']} 不一致"


__all__: list[str] = []
