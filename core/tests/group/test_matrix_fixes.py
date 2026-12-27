# -*- coding: utf-8 -*-
"""接口矩阵三个洞的回归单测（F1 / F2 / F4）。

F1 会话可见性「唯一真相」：权威源是 `sessions.context.visibility`，`.familiar/sessions/index.json` 只是它的
   派生快照；翻可见性必须当场刷快照，并且访客只读端点即使遇到「快照还旧」也必须 fail-closed 404。
F2 `reviews.start` 对手动补记（没有归档会话）的迭代不再塞空串进 `scope.sessions`。
F4 `iteration` 模块的 `owns.rpc` 补上 `sessions.read`（44 条 group 方法一条都不能没人认领）。

跑：cd core && .venv/bin/python -m pytest tests/group/test_matrix_fixes.py -q
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from conftest import bg_tasks

from pam.base.rpc_base import RpcError
from pam.entry import files_http
from pam.entry.rpc import Rpc
from pam.iteration import archiver, ledger
from pam.modules import load_registry
from pam.project import service as project_service
from pam.review import job_store
from pam.share_sync import links
from pam.team import store as team_store

REPO = Path(__file__).resolve().parents[3]
GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")


# ---------------------------------------------------------------- 夹具（照 tests/group/test_rpc_wiring.py 的最小一套）


class Conn:
    """网关那条连接的替身：who 就是登录令牌里的 claims。"""

    def __init__(self, **who):
        self.who = who or None
        self.public = False


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def on(app, *mids: str) -> None:
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)
    if "share_sync" in mids:
        links.ensure_schema(app.db)


def make_project(app, where: Path, name: str = "某项目") -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, where, name=name, kind="finance", owner_member="mem_owner",
                                        team_id="tm_local")
    return where, pid


def add_ledger_row(root: Path, pid: str, it_id: str = "it_0001", *, session_id: str = "sess_a") -> dict:
    """往账本追加一条合法的 add 行（走属主的 append_events_sync，行要过 group_core 校验器）。"""
    row = {"op": "add", "it_id": it_id, "project_id": pid, "version": "v1", "parent": None,
           "at": "2026-12-11T10:00:00+08:00", "by": "mem_owner", "session_id": session_id,
           "checkpoint": {}, "changes": [], "summary": "第一版：把底稿整理成交付物", "flags": [],
           "visibility": "team"}
    ledger.append_events_sync(project_service.ledger_path(str(root)), [row])
    return row


def archive_fixture(root: Path, session_id: str, *, visibility: str = "team", it_id: str = "it_0001") -> Path:
    """手写一份会话归档 + 索引条目（归档器自己的写入口要真会话行，这里只验可见性判定）。"""
    sess_dir = archiver.sessions_dir(str(root))
    sess_dir.mkdir(parents=True, exist_ok=True)
    path = sess_dir / f"{archiver.file_stem(session_id)}.jsonl"
    path.write_text(json.dumps({"kind": "meta", "session_id": session_id, "it_id": it_id,
                                "visibility": visibility}, ensure_ascii=False) + "\n"
                    + json.dumps({"kind": "msg", "role": "user", "text": "报价单底价 42 万"},
                                 ensure_ascii=False) + "\n", encoding="utf-8")
    index = archiver.read_index(str(root))
    index["sessions"][session_id] = {"id": session_id, "it_id": it_id, "visibility": visibility,
                                     "summary": "示例会话", "bytes": path.stat().st_size,
                                     "parts": [path.name], "path": path.name,
                                     "archived_at": "2026-12-11T10:00:00+08:00"}
    archiver._write_index(str(root), index)
    return path


def add_session_row(app, session_id: str, *, project_id: str, member_id: str = "mem_owner",
                    visibility: str = "team") -> None:
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO sessions(session_id, kind, title, context, created_at, updated_at)"
                  " VALUES(?,?,?,?,?,?)",
                  (session_id, "main", "会话",
                   json.dumps({"project_id": project_id, "member_id": member_id, "visibility": visibility},
                              ensure_ascii=False), 1.0, 1.0))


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
    root, pid = make_project(app, tmp_path / name)
    add_ledger_row(root, pid)
    link = links.create_link(app.db, pid, scope="project", created_by="mem_owner")
    return root, pid, link["tok"]


# ---------------------------------------------------------------- F1 可见性：一份真相 + fail-closed


async def test_set_visibility_rpc_is_gone_and_guest_endpoints_stay_readable(app, tmp_path, shared_client):
    """WP-02（REV-03）：`sessions.context.set_visibility` 已下线；共享项目内会话对访客恒可读（没有 Private 可翻）。"""
    root, pid, tok = await guest_project(app, tmp_path, "可见性项目")
    add_session_row(app, "sess_a", project_id=pid)
    archive_fixture(root, "sess_a")
    assert (await shared_client.get(f"/v1/shared/{tok}/s/sess_a")).status == 200
    assert (await shared_client.get(f"/v1/shared/{tok}/f/.familiar/sessions/sess_a.jsonl")).status == 200

    with pytest.raises(RpcError) as e:
        await rpc(app).call("sessions.context.set_visibility",
                            {"session_id": "sess_a", "visibility": "private"})
    assert e.value.code == "unknown_method"
    # 会话可见性没被这个方法改过：上下文里还是灌进去的原值
    row = app.db.one("SELECT context FROM sessions WHERE session_id=?", ("sess_a",))
    assert json.loads(row["context"]).get("visibility") != "private"
    assert (await shared_client.get(f"/v1/shared/{tok}/s/sess_a")).status == 200


async def test_legacy_private_context_does_not_hide_session_from_guest(app, tmp_path, shared_client):
    """老数据 context 写着 private（索引还是 team）：按「全共享」读，访客照常拿到（迁移读取，不抛）。"""
    root, pid, tok = await guest_project(app, tmp_path, "旧私有项目")
    add_session_row(app, "sess_b", project_id=pid, visibility="private")
    archive_fixture(root, "sess_b", visibility="team")
    assert (await shared_client.get(f"/v1/shared/{tok}/s/sess_b")).status == 200
    assert (await shared_client.get(f"/v1/shared/{tok}/f/.familiar/sessions/sess_b.jsonl")).status == 200


def test_bundle_has_no_private_exclusion_anymore():
    """打包排除里不再有「私有会话」这一类：`_private_sessions` / `_exclude_reason(rel, private)` 都不在了。"""
    from pam.share_sync import bundle as bundle_mod

    assert not hasattr(bundle_mod, "_private_sessions")
    assert bundle_mod._exclude_reason(".familiar/sessions/sess_x.jsonl") == ""
    assert bundle_mod._exclude_reason("ITERATION.md") == "ignored"


def test_set_session_visibility_is_idempotent(tmp_path):
    """archiver.set_session_visibility：有新值才写盘；没归档的会话返回 False，不凭空造索引条目。"""
    root = tmp_path / "项目"
    (root / ".familiar" / "sessions").mkdir(parents=True)
    assert archiver.set_session_visibility(str(root), "sess_x", "private") is False  # 连索引都没有
    index = archiver.read_index(str(root))
    index["sessions"]["sess_x"] = {"id": "sess_x", "visibility": "team", "parts": []}
    archiver._write_index(str(root), index)
    assert archiver.set_session_visibility(str(root), "sess_x", "private") is True
    assert archiver.read_index(str(root))["sessions"]["sess_x"]["visibility"] == "private"
    before = archiver.index_path(str(root)).read_text(encoding="utf-8")
    assert archiver.set_session_visibility(str(root), "sess_x", "private") is True
    assert archiver.index_path(str(root)).read_text(encoding="utf-8") == before  # 幂等：值没变就不重写
    assert archiver.set_session_visibility(str(root), "sess_missing", "private") is False


# ---------------------------------------------------------------- F2 手动补记的迭代能检视


async def test_reviews_start_on_manual_iteration_keeps_scope_sessions_empty(app, tmp_path):
    """手动补记（session_id=None）：不发 sessions，也不把校验放宽成「空串合法」。"""
    on(app, "review", "iteration", "project")
    root, pid = make_project(app, tmp_path / "检视项目")
    manual = await rpc(app).call("iterations.record_manual", {"project_id": pid, "summary": "手动补记一条"})
    it_id = manual["iteration"]["it_id"]
    assert manual["iteration"]["session_id"] in (None, "")

    started = await rpc(app).call("reviews.start", {"project_id": pid, "iteration": it_id})
    await asyncio.gather(*bg_tasks(f"review.job:{started['review_id']}:"), return_exceptions=True)  # 异步任务落终态
    review = job_store.read_review(root, started["review_id"])
    assert review["iteration"] == it_id and review["scope"]["sessions"] == []
    # WP-03 起结论正文落在 `.familiar/reviews/<review_id>/review.json`（检视流与账本分离），
    # 不再按 it_id 建目录；读的人走 job_store.review_for_it / reviews.get。
    rid, on_disk = job_store.review_for_it(root, it_id)
    assert rid == started["review_id"] and on_disk is not None
    assert (root / ".familiar" / "reviews" / rid / "review.json").is_file()

    # 有会话的迭代照旧把会话号写进 scope（这条没被顺手改掉）
    add_ledger_row(root, pid, it_id="it_0002", session_id="sess_a")
    with_session = await rpc(app).call("reviews.start", {"project_id": pid, "iteration": "it_0002"})
    await asyncio.gather(*bg_tasks(f"review.job:{with_session['review_id']}:"), return_exceptions=True)
    assert job_store.read_review(root, with_session["review_id"])["scope"]["sessions"] == ["sess_a"]


def test_scope_sessions_still_rejects_empty_string():
    """schema 那道闸没放宽：空串照样拒（F2 修的是调用方，不是校验）。"""
    from pam.group_core.schemas.review import validate_review

    review = {"review_id": "rv_1", "project_id": "prj_1", "iteration": "it_1", "profile": "default_reviewer",
              "model": {"id": "inherit"}, "scope": {"mounts": [], "sessions": [""], "ledger_rows": 0},
              "verdict": "pass", "score": 1.0, "findings": [], "cost": {"tokens": 0, "wall_ms": 0},
              "limits": {"timeout": False, "truncated": []}}
    with pytest.raises(ValueError) as e:
        validate_review(review)
    assert "scope.sessions[0]" in str(e.value)
    review["scope"]["sessions"] = []  # 空数组是「没有归档会话」的合法写法
    assert validate_review(review)["scope"]["sessions"] == []


# ---------------------------------------------------------------- F4 owns.rpc 认领完整


def test_iteration_module_claims_sessions_read(app):
    specs = {s.id: s for s in load_registry()}
    assert "sessions.read" in specs["iteration"].owns["rpc"]
    on(app, "iteration")
    assert app.modules.owner_of_rpc("sessions.read") == "iteration"
    assert app.modules.owner_of_rpc("sessions.context.set_visibility") is None  # 已下线，没人认领


def test_every_group_method_is_claimed_by_a_module(app):
    """静态口径（与接口矩阵同一算法）：45 条 group 方法一条都不能没人认领（WP-02 下线三条、新增 self-service 的 member.join）。"""
    on(app, *GROUP_MODULES)
    specs = {s.id: s for s in load_registry()}
    group = {m["name"] for m in json.loads((REPO / "proto/methods.json").read_text(encoding="utf-8"))["methods"]
             if str(m.get("owner") or "").startswith("U26-group-")}
    # 44 → 45：`member.join`（`familiar://invite#<token>` 的兑换口，D-W12-002 的另一半）；
    # 45 → 47：`project.worker_nodes.get` / `project.worker_nodes.set`（0.6.4 Owner 本地项目 Agent Worker 授权）。
    assert len(group) == 47

    def owned(method: str) -> str | None:
        for mid, spec in specs.items():
            for prefix in spec.owns.get("rpc") or ():
                if (method.startswith(prefix) if prefix.endswith(".") else method == prefix):
                    return mid
        return None

    assert sorted(m for m in group if owned(m) is None) == []


# ---------------------------------------------------------------- 归档写入侧：可见性照 context 走


def test_sensitive_gate_no_longer_downgrades_sessions(app, tmp_path):
    """WP-02（REV-03）：敏感闸命中不再把会话降级成 private（状态机已删除），也不刷任何可见性快照。"""
    from pam.iteration import pipeline

    on(app, *GROUP_MODULES)
    root, pid = make_project(app, tmp_path / "降级项目")
    add_session_row(app, "sess_d", project_id=pid, visibility="team")
    archive_fixture(root, "sess_d", visibility="team")

    assert not hasattr(pipeline, "downgrade_private")
    # 归档索引没被动过，上下文也没被动过
    assert archiver.read_index(str(root))["sessions"]["sess_d"]["visibility"] == "team"
    assert json.loads(app.db.one("SELECT context FROM sessions WHERE session_id=?", ("sess_d",))["context"])["visibility"] == "team"


def test_pipeline_archive_visibility_follows_context():
    """归档那一步不许硬编码 team：可见性走唯一读取口径 `resolve_session_visibility`（旧 private 归一成全共享）。"""
    src = (REPO / "core/src/pam/iteration/pipeline.py").read_text(encoding="utf-8")
    call = src.split("archiver.archive_session(", 1)[1][:500]
    assert "resolve_session_visibility(row.get(\"context\")" in call
    assert 'visibility="team"' not in call
