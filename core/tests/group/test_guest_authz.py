# FIX-01 + FIX-04 的安全侧验收（Review §2.1 / §2.4 / §4.1）。
#
# 这一份管四件事：
#   1) 单一可见性裁决器 `group_core.visibility.VisibilityResolver`：两个来源、fail-closed、redacted 不算私有；
#   2) 建链前的项目闸：restricted 项目 `shares.create` → `project_restricted`，且 `share_links` **不新增行**；
#   3) 项目从 team 改成 restricted 之后：`/`、`/timeline`、`/f/<path>` 全部 404（链接本身还活着，是政策拒的）；
#   4) 访客判定矩阵：六个 target_kind × (合法 / 私有 / 越界)，全部按 `ProjectPolicyEngine.authorize_guest` 的规则。
#
# 数据都是真的：真建项目、真写账本、真起 aiohttp 路由；不 mock 结论。
# 跑：cd core && PYTHONPATH=$PWD/src ../.venv/bin/python -m pytest tests/group/test_guest_authz.py -q
from __future__ import annotations

from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.base.rpc_base import RpcError
from pam.entry import files_http
from pam.entry.rpc import Rpc
from pam.identity.principal import Principal
from pam.group_core.visibility import VisibilityResolver
from pam.iteration import ledger
from pam.project import service as project_service
from pam.project.policy import (
    GUEST_TARGET_KINDS,
    PROJECT_RESTRICTED,
    SHARE_NOT_FOUND,
    ProjectPolicyEngine,
)
from pam.project.rpc import project_row, write_meta
from pam.share_sync import links
from pam.team import store as team_store

GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")
PID = "prj_1"


# ---------------------------------------------------------------- 夹具与帮手


def on(app, *mids: str) -> None:
    """打开模块并建好域模块要用的表（建表属主是 team.store；Core 启动时也走这一处）。"""
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)
    links.ensure_schema(app.db)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def make_project(app, where: Path, name: str = "某项目", *, visibility: str = "team") -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, where, name=name, kind="finance", owner_member="mem_owner",
                                        visibility=visibility, team_id="tm_local")
    return where, pid


def add_ledger_row(root: Path, pid: str, it_id: str = "it_0001") -> dict:
    """往账本追加一条合法的 add 行（走属主的 append_events_sync，行要过 group_core 校验器）。"""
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


def link_rows(app) -> int:
    return int((app.db.one("SELECT COUNT(*) AS n FROM share_links") or {}).get("n") or 0)


async def guest_project(app, tmp_path, name: str = "只读项目", *, visibility: str = "team"):
    """一个可访客访问的项目：一条账本行、一份交付物、一条项目级只读链接。"""
    on(app, *GROUP_MODULES)
    root, pid = make_project(app, tmp_path / name, name, visibility=visibility)
    add_ledger_row(root, pid)
    (root / "交付物").mkdir(exist_ok=True)
    (root / "交付物" / "回复.md").write_text("# 回复\n", encoding="utf-8")
    link = links.create_link(app.db, pid, scope="project", created_by="mem_owner")
    return root, pid, link["tok"]


# ---------------------------------------------------------------- 1. 单一裁决器：fail-closed


def test_visibility_resolver_has_no_private_plane() -> None:
    """WP-02（REV-03）：私有平面已下线 —— 没有 is_private；`private` 只作为**迁移读取**值存在（读成 team + 日志）。"""
    from pam.group_core.visibility import note_legacy_private, reset_legacy_log

    R = VisibilityResolver
    reset_legacy_log()
    assert not hasattr(R, "is_private")
    assert "private" not in R.LEGAL
    # 老数据写着 private：读成 team（全共享），不抛
    assert R.effective({"visibility": "private"}, None) == "team"
    assert R.effective(None, {"visibility": "private"}) == "team"
    assert R.effective({"visibility": "PRIVATE"}, None) == "team"
    # 幂等：同一个来源只记一次
    note_legacy_private("visibility.effective")
    assert "visibility.effective" in {k for k in __import__("pam.group_core.visibility", fromlist=["x"])._LOGGED}
    # 合法全共享 / 脱敏
    assert R.effective({"visibility": "TEAM"}, {"visibility": " team "}) == "team"
    assert R.effective({"visibility": "redacted"}, None) == "redacted"
    assert R.is_redacted({"visibility": "redacted"}, None) is True
    assert R.masks_body(None, {"visibility": "redacted"}) is True
    assert R.masks_body({"visibility": "team"}, None) is False
    # 没有声明 = 全共享（没有私有平面可以兜底；这是 REV-03 的显式口径）
    assert R.effective(None, None) == "team"
    assert R.effective({}, {}) == "team"
    # 脏值：按全共享处理并记日志（不许抛，也不许假装私有）
    assert R.effective({"visibility": "public"}, None) == "team"
    assert R.is_legacy_private_marker("private") is True
    assert R.is_legacy_private_marker("public") is False


def test_matrix_default_deny() -> None:
    """矩阵白名单之外一律拒：不认识的档位 / 不认识的动作都不放行（default-deny，两档替代了 6 角色）。"""
    from pam.group_core.principal import ACTION_TIER, Action, ProjectRole, tier_covers, tier_of

    assert tier_of("write") is ProjectRole.WRITE and tier_of("read") is ProjectRole.READ
    assert tier_of("no-such-role") is None and tier_of(None) is None
    assert tier_covers(ProjectRole.WRITE, ProjectRole.READ) is True
    assert tier_covers(ProjectRole.READ, ProjectRole.WRITE) is False
    assert tier_covers(None, ProjectRole.READ) is False
    assert ACTION_TIER[Action.PROJECT_ADMIN] is None  # owner 专属
    assert ACTION_TIER[Action.PROJECT_WRITE] is ProjectRole.WRITE
    eng = ProjectPolicyEngine()
    d = eng.authorize(Principal.local_owner(), "project.explode", project_id=PID)
    assert d.allowed is False and d.code == "role_insufficient"  # 认不出的动作：default-deny（不是 fence 越界）


# ---------------------------------------------------------------- 2. 建链前的项目闸


async def test_restricted_project_cannot_create_guest_link(app, tmp_path):
    """restricted 项目：`shares.create` → project_restricted，且 share_links 一条新行都没有。"""
    on(app, "share_sync", "project", "team")
    root, pid = make_project(app, tmp_path / "受限项目", "受限项目", visibility="restricted")
    assert (app.db.one("SELECT visibility FROM projects WHERE project_id=?", (pid,)) or {}).get("visibility") == "restricted"
    assert link_rows(app) == 0

    with pytest.raises(RpcError) as caught:
        await rpc(app).call("shares.create", {"project_id": pid})
    assert caught.value.code == PROJECT_RESTRICTED == "project_restricted"
    assert link_rows(app) == 0, "restricted 项目建链被拒之后，share_links 不得新增行"

    # rotate 是另一条建链路径：不能靠「换地址」绕过去（rotate 会 revoke 再 create）
    with pytest.raises(RpcError) as rotate:
        await rpc(app).call("shares.create", {"project_id": pid, "rotate": True})
    assert rotate.value.code == "project_restricted"
    assert link_rows(app) == 0
    assert links.list_links(app.db, pid, live_only=False) == []

    # 改成 team 之后照常能建（闸不是把建链焊死）
    meta = project_service.load_project(root)
    write_meta(app, project_row(app, pid), {**meta, "visibility": "team"})
    made = await rpc(app).call("shares.create", {"project_id": pid})
    assert made["tok"] and link_rows(app) == 1

    # 可见性没有合法声明（fail-closed）同样不许建链
    write_meta(app, project_row(app, pid), {**meta, "visibility": "public"})
    with pytest.raises(RpcError) as undeclared:
        await rpc(app).call("shares.create", {"project_id": pid})
    assert undeclared.value.code == "project_restricted"
    assert link_rows(app) == 1


async def test_project_switched_to_restricted_revokes_guest_access(app, tmp_path, shared_client):
    """team 项目建链 → 200；改成 restricted → /、/timeline、/f/<path> 全部 404（链接还在，是政策拒）。"""
    root, pid, tok = await guest_project(app, tmp_path, "改受限项目")
    for path in ("/", "/timeline", "/f/交付物/回复.md"):
        assert (await shared_client.get(f"/v1/shared/{tok}{path}")).status == 200, path

    # 切成 restricted（走属主的 write_meta：project.json + projects 投影一起刷）
    meta = project_service.load_project(root)
    write_meta(app, project_row(app, pid), {**meta, "visibility": "restricted"})
    assert (app.db.one("SELECT visibility FROM projects WHERE project_id=?", (pid,)) or {})["visibility"] == "restricted"

    for path in ("/", "/timeline", "/i/it_0001", "/f/交付物/回复.md"):
        assert (await shared_client.get(f"/v1/shared/{tok}{path}")).status == 404, path
    # 链接本身没被撤回：是政策判定拦下的（撤回与受限是两条路，别混成一条）
    assert links.resolve(app.db, tok) is not None

    # 切回 team：同一批地址又能打开（不是一次性焊死）
    write_meta(app, project_row(app, pid), {**meta, "visibility": "team"})
    assert (await shared_client.get(f"/v1/shared/{tok}/")).status == 200


# ---------------------------------------------------------------- 3. 访客判定矩阵


TEAM_PROJECT = {"project_id": PID, "visibility": "team"}
RESTRICTED_PROJECT = {"project_id": PID, "visibility": "restricted"}
LIVE_LINK = {"link_id": "lnk_1", "project_id": PID, "scope": {"kind": "project"},
             "revoked_at": None, "expires_at": None}
REVOKED_LINK = {"link_id": "lnk_2", "project_id": PID, "revoked_at": "2026-12-11T00:00:00+00:00"}
EXPIRED_LINK = {"link_id": "lnk_3", "project_id": PID, "expires_at": "2000-01-01T00:00:00+00:00"}
FOREIGN_LINK = {"link_id": "lnk_4", "project_id": "prj_other", "revoked_at": None, "expires_at": None}

# 六个 target_kind × (合法 / 老私有参数 / 越界)。期望值独立手写，不从实现推导：
#   WP-02 之后**没有「私有目标」这个概念**（单会话 Private 已下线）→ `is_target_private=True` 一律按公开目标判，
#   只为老调用点不炸（会记一条迁移日志）；
#   file 的越界 = 路径穿越 / 落在 .familiar/private；非 file 目标的越界一律落在项目维度（项目受限）；
#   unknown 三种都是 404（fail-closed）。
MATRIX_CASES = [
    # kind,       scenario,                     overrides,                       allowed, code
    ("project", "ok", {}, True, None),
    ("project", "private-target", {"is_target_private": True}, True, None),
    ("project", "restricted-project", {"project": RESTRICTED_PROJECT}, False, PROJECT_RESTRICTED),
    ("timeline", "ok", {}, True, None),
    ("timeline", "private-target", {"is_target_private": True}, True, None),
    ("timeline", "restricted-project", {"project": RESTRICTED_PROJECT}, False, PROJECT_RESTRICTED),
    ("iteration", "ok", {}, True, None),
    ("iteration", "private-target", {"is_target_private": True}, True, None),
    ("iteration", "restricted-project", {"project": RESTRICTED_PROJECT}, False, PROJECT_RESTRICTED),
    ("session", "ok", {}, True, None),
    ("session", "legacy-private-target", {"is_target_private": True}, True, None),
    ("session", "restricted-project", {"project": RESTRICTED_PROJECT}, False, PROJECT_RESTRICTED),
    ("file", "ok", {"rel_path": "交付物/回复.md"}, True, None),
    ("file", "legacy-private-target", {"is_target_private": True, "rel_path": ".familiar/sessions/sess_a.jsonl"},
     True, None),
    ("file", "legacy-private-dir", {"is_target_private": True, "rel_path": ".familiar/private/x.md"},
     False, "not_found"),
    ("file", "escape", {"rel_path": "../../etc/passwd"}, False, "not_found"),
    ("unknown", "ok", {}, False, "not_found"),
    ("unknown", "legacy-private-target", {"is_target_private": True}, False, "not_found"),
    ("unknown", "restricted-project", {"project": RESTRICTED_PROJECT}, False, PROJECT_RESTRICTED),
]


@pytest.mark.parametrize("kind,scenario,overrides,allowed,code", MATRIX_CASES,
                         ids=[f"{k}-{s}" for k, s, *_ in MATRIX_CASES])
def test_guest_matrix_fail_closed(kind, scenario, overrides, allowed, code) -> None:
    """矩阵逐格：六个 target_kind × (合法 / 私有 / 越界)，期望值与 `authorize_guest` 的规则逐条对齐。"""
    eng = ProjectPolicyEngine()
    project = overrides.get("project", TEAM_PROJECT)
    decision = eng.authorize_guest(LIVE_LINK, project, kind,
                                   is_target_private=bool(overrides.get("is_target_private")),
                                   rel_path=overrides.get("rel_path"))
    assert decision.allowed is allowed, f"{kind} × {scenario}：{decision}"
    if allowed:
        assert decision.code is None
    else:
        assert decision.code == code


@pytest.mark.parametrize("kind", GUEST_TARGET_KINDS)
@pytest.mark.parametrize("link,broken", [(REVOKED_LINK, "revoked"), (EXPIRED_LINK, "expired"),
                                         (None, "missing"), (FOREIGN_LINK, "foreign")],
                         ids=["revoked", "expired", "missing", "foreign"])
def test_guest_matrix_bad_link_is_share_not_found(kind, link, broken) -> None:
    """任何目标类型：链接不存在 / 已撤销 / 已过期 / 属于别的项目 → share_not_found（404），先于一切判定。"""
    decision = ProjectPolicyEngine().authorize_guest(
        link, TEAM_PROJECT, kind, is_target_private=True, rel_path="../../etc/passwd")
    assert decision.allowed is False and decision.code == SHARE_NOT_FOUND, broken


@pytest.mark.parametrize("kind", GUEST_TARGET_KINDS)
def test_guest_matrix_undeclared_project_visibility_is_fail_closed(kind) -> None:
    """项目可见性没有合法声明（脏值 / 缺列）→ 按 restricted 拒，不能因为「没配」就放行访客。"""
    for project in ({"project_id": PID}, {"project_id": PID, "visibility": "public"}, None):
        decision = ProjectPolicyEngine().authorize_guest(LIVE_LINK, project, kind,
                                                         is_target_private=True, rel_path="../../etc/passwd")
        assert decision.allowed is False
        assert decision.code in (PROJECT_RESTRICTED, "project_not_found")


@pytest.mark.parametrize("rel_path", ["../../etc/passwd", "/etc/passwd", "C:/Windows/win.ini",
                                      "a/../../b", ".familiar/private/secret.md",
                                      ".familiar/private", "交付物/../../x", "", None])
def test_guest_file_paths_are_fail_closed(rel_path) -> None:
    """file 目标的路径：穿越 / 绝对路径 / 盘符 / .familiar/private 全部 404。"""
    decision = ProjectPolicyEngine().authorize_guest(LIVE_LINK, TEAM_PROJECT, "file", rel_path=rel_path)
    assert decision.allowed is False and decision.code == "not_found"
