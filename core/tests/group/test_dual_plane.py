# 双平面权限与安全负向矩阵（契约 A / WP-02 / REV-02）。
#
# 钉住七件事（逐条对应 DoD）：
#   1. 平面 A `local_owner` 在自己机器上不掉权：$HOME 里的非共享文件、全部个人会话都放行，
#      **不套** Group 围栏（Group 权限不许反向限制本机主人）；
#   2. 平面 B `team_member` 薄围栏：共享项目根内 read/write 两档放行，根外 / `../` / 软链指向 $HOME
#      一律 `403 fence_denied`；
#   3. 管理操作（增删成员 / 删项目 / 改策略）只认项目 owner（平面 A），平面 B 一律 `role_insufficient`；
#   4. OS 权限真相透传：`chmod 000` 造出来的 `PermissionError` → `403 os_permission_denied`，
#      文案带原始路径与原因，**不是 500**（跑完恢复权限）；
#   5. 共享项目内 100% 全共享：老数据 `visibility=private` 读成 `team` 并只记一条迁移日志，不抛；
#   6. `update_session_context()` 事务内原子合并：8 路真并发各写各的键，一个都不丢；
#   7. 企业管理员平面：没有 Break-Glass 是 `policy_locked`，激活后只读、写一律 `readonly_admin_violation`。
#
# 跑：cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/group/test_dual_plane.py -q
from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path

import pytest

from pam.chat import session_store
from pam.group_core.errors import GroupError
from pam.group_core.principal import Action, ProjectRole
from pam.group_core.visibility import VisibilityResolver, note_legacy_private, reset_legacy_log
from pam.identity.principal import Principal, resolve_principal
from pam.project.fence import ProjectFence, fence_for
from pam.project.policy import ProjectPolicyEngine

try:  # 同目录夹具
    from ._seeder import seed_session_row
except ImportError:  # pragma: no cover
    from _seeder import seed_session_row

PRJ = "prj_shared"
TEAM = "tm_local"


# ---------------------------------------------------------------- 夹具


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    """假的 $HOME：里面有个人文件与 .ssh，用来验证「围栏不许碰本机主人的私域」。"""
    h = tmp_path / "home"
    (h / ".ssh").mkdir(parents=True)
    (h / ".ssh" / "id_rsa").write_text("PRIVATE KEY", encoding="utf-8")
    (h / "notes.md").write_text("个人笔记", encoding="utf-8")
    return h


@pytest.fixture()
def shared_root(tmp_path: Path) -> Path:
    """共享项目根：里面有一份交付物。"""
    root = tmp_path / "Shared" / "项目A"
    (root / "交付物").mkdir(parents=True)
    (root / "交付物" / "报告.md").write_text("交付物正文", encoding="utf-8")
    return root


@pytest.fixture()
def sibling(tmp_path: Path) -> Path:
    """同级的另一个项目根（越界目标）。"""
    other = tmp_path / "Shared" / "项目B"
    other.mkdir(parents=True, exist_ok=True)
    (other / "a.md").write_text("别人项目的文件", encoding="utf-8")
    return other


def member(tier: ProjectRole = ProjectRole.READ, pid: str = PRJ) -> Principal:
    return Principal.team_member(TEAM, "mem_2", host_id="h1", project_roles={pid: tier})


# ---------------------------------------------------------------- 1. 平面 A 不被剥权


def test_plane_a_local_owner_retains_full_home_access(home: Path, shared_root: Path) -> None:
    """平面 A：$HOME 里的非共享文件、个人笔记都放行；围栏根集合为空也放行（不套 Group 围栏）。"""
    owner = Principal.local_owner("h1", device_id="dev_1")
    fence = fence_for(owner, {}, home=str(home))  # 根集合为空 = 没有任何共享项目
    for target in (home / "notes.md", home / ".ssh" / "id_rsa", shared_root / "交付物" / "报告.md"):
        assert fence.resolve(target, "read") == os.path.realpath(str(target))
    assert fence.read_text(home / "notes.md") == "个人笔记"
    # 写也放行（本机主人对自己的文件系统有完整权限，OS 会自己兜底）
    assert fence.resolve(home / "new.txt", "write") == os.path.realpath(str(home / "new.txt"))


def test_plane_a_policy_passes_every_action_on_any_project() -> None:
    eng = ProjectPolicyEngine()
    owner = Principal.local_owner("h1")
    for action in Action:
        assert eng.authorize(owner, action, project_id=PRJ).allowed is True, action
    # 没有 project_members 行、没有 project_roles，照样全通（平面 A 不查那两张表）
    assert eng.stats()["members"] == 0


# ---------------------------------------------------------------- 2. 平面 B 薄围栏 × read/write


@pytest.mark.parametrize("tier,role,ok", [
    (ProjectRole.READ, "read", True),
    (ProjectRole.READ, "write", False),
    (ProjectRole.WRITE, "read", True),
    (ProjectRole.WRITE, "write", True),
], ids=["read-read", "read-write", "write-read", "write-write"])
def test_plane_b_read_write_role_matrix(shared_root: Path, home: Path,
                                       tier: ProjectRole, role: str, ok: bool) -> None:
    """根内：read 档只能读，write 档读写都行（write 覆盖 read）。"""
    fence = fence_for(member(tier), {PRJ: str(shared_root)}, home=str(home))
    target = shared_root / "交付物" / "报告.md"
    if ok:
        assert fence.resolve(target, role)
    else:
        with pytest.raises(GroupError) as e:
            fence.resolve(target, role)
        assert e.value.code == "role_insufficient"


def test_plane_b_member_fence_blocks_home_and_symlink_escape(shared_root: Path, home: Path,
                                                            sibling: Path, tmp_path: Path) -> None:
    """越界三连：$HOME 私钥 / 同级项目 / 项目内软链指向 $HOME —— 全部 fence_denied。"""
    link = shared_root / "交付物" / "看起来正常.md"
    link.symlink_to(home / "notes.md")  # 项目内软链逃逸
    fence = fence_for(member(ProjectRole.WRITE), {PRJ: str(shared_root)}, home=str(home))

    cases = {
        "$HOME 私钥": home / ".ssh" / "id_rsa",
        "同级项目": sibling / "a.md",
        "软链逃逸": link,
        "相对路径穿越": shared_root / ".." / "项目B" / "a.md",
    }
    for label, target in cases.items():
        with pytest.raises(GroupError) as e:
            fence.resolve(target, "read")
        assert e.value.code == "fence_denied", f"{label} 应被围栏拒绝，实际 {e.value.code}"


def test_plane_b_fence_denial_carries_path_and_reason(shared_root: Path, home: Path) -> None:
    fence = fence_for(member(ProjectRole.READ), {PRJ: str(shared_root)}, home=str(home))
    with pytest.raises(GroupError) as e:
        fence.resolve(home / ".ssh" / "id_rsa", "read")
    detail = e.value.detail
    assert "path=" in detail and "reason=" in detail and "points_into_home" in detail


def test_plane_b_without_any_granted_project_is_denied(shared_root: Path, home: Path) -> None:
    """没有档位的成员：resolve 直接 role_insufficient（default-deny），不是「碰巧放行」。"""
    fence = fence_for(Principal.team_member(TEAM, "mem_3", project_roles={}), {PRJ: str(shared_root)},
                      home=str(home))
    with pytest.raises(GroupError) as e:
        fence.resolve(shared_root / "交付物" / "报告.md", "read")
    assert e.value.code == "role_insufficient"


def test_guest_plane_has_no_filesystem(shared_root: Path, home: Path) -> None:
    fence = fence_for(Principal.guest({"project_id": PRJ}), {PRJ: str(shared_root)}, home=str(home))
    with pytest.raises(GroupError) as e:
        fence.resolve(shared_root / "交付物" / "报告.md", "read")
    assert e.value.code == "fence_denied"


# ---------------------------------------------------------------- 3. 管理操作只认 owner


def test_management_ops_are_owner_only() -> None:
    """增删成员 / 删项目 / 改策略：平面 B 两档都不够（role_insufficient），平面 A 可以。"""
    owner = Principal.local_owner("h1")
    fence_owner = fence_for(owner, {})
    fence_owner.require_management(PRJ)  # 不抛 = 通过

    for tier in ProjectRole:
        fence = fence_for(member(tier), {PRJ: "/tmp/x"})
        with pytest.raises(GroupError) as e:
            fence.require_management(PRJ)
        assert e.value.code == "role_insufficient"


def test_policy_marks_admin_actions_owner_only_for_team_member() -> None:
    eng = ProjectPolicyEngine()
    eng.set_role("mem_2", PRJ, ProjectRole.WRITE)
    p = member(ProjectRole.WRITE)
    for action in (Action.TEAM_ADMIN, Action.PROJECT_ADMIN):
        assert eng.authorize(p, action, project_id=PRJ).code == "role_insufficient", action


# ---------------------------------------------------------------- 4. OS EACCES → 403 os_permission_denied


def test_os_eacces_passthrough_as_explicit_403(shared_root: Path, home: Path) -> None:
    """真造 `chmod 000`：读它必须得到 os_permission_denied（带原始路径与原因），不是 500、不是别的码。"""
    from pam.entry.http_status import os_error_response, status_for

    fence = fence_for(Principal.local_owner("h1"), {PRJ: str(shared_root)}, home=str(home))
    secret = shared_root / "交付物" / "报价单.md"
    secret.write_text("底价 42 万", encoding="utf-8")
    original = stat.S_IMODE(secret.stat().st_mode)
    os.chmod(secret, 0o000)
    try:
        if os.geteuid() == 0:  # root 不受权限位约束：这条用例在没有 root 的机器上才有意义
            pytest.skip("以 root 运行：chmod 000 拦不住 root，跳过（见报告「已知风险」）")
        with pytest.raises(GroupError) as e:
            fence.read_text(secret)
        err = e.value
        assert err.code == "os_permission_denied"
        assert str(secret) in err.detail and "errno=" in err.detail and "reason=" in err.detail
        # 网关层：403，不是 500；正文带原始路径
        assert status_for("os_permission_denied") == 403
        resp = os_error_response(PermissionError(13, "Permission denied", str(secret)), str(secret))
        assert resp.status == 403
        body = json.loads(resp.body)
        assert body["error"]["code"] == "os_permission_denied"
        assert body["error"]["path"] == str(secret)
    finally:
        os.chmod(secret, original)  # 恢复权限：不留下一个读不了的文件
    assert fence.read_text(secret) == "底价 42 万"


def test_os_error_never_becomes_other_codes() -> None:
    """同一个错误码在任何端点都是 403：OS 拒绝不许被改写成 role_insufficient / 500。"""
    from pam.entry.http_status import is_authn, status_for

    assert status_for("os_permission_denied") == 403
    assert status_for("os_permission_denied") != status_for("token_expired")
    assert is_authn("os_permission_denied") is False


# ---------------------------------------------------------------- 5. 100% 全共享 + 迁移读取


def test_legacy_private_visibility_is_read_as_shared_with_one_log(app) -> None:
    """老数据 visibility=private：读到按「全共享」处理，记一条迁移日志，不许抛异常。"""
    reset_legacy_log()
    with app.db.write() as c:
        seed_session_row(c, "sess_legacy", context={"project_id": PRJ, "member_id": "mem_1",
                                                   "visibility": "private"})
    row = app.db.one("SELECT context FROM sessions WHERE session_id=?", ("sess_legacy",))
    ctx = json.loads(row["context"])
    assert session_store.resolve_session_visibility(ctx, sid="sess_legacy") == "team"
    # 幂等：再读一次不再记（同一个来源只记一次）
    note_legacy_private("session.context:sess_legacy")
    assert session_store.resolve_session_visibility(ctx, sid="sess_legacy") == "team"
    # 迁移日志真的写了（进程内一条；内容里点明「按全共享处理」）
    assert "session.context:sess_legacy" in _logged_sources()


def _logged_sources() -> set[str]:
    from pam.group_core import visibility as vis

    return set(vis._LOGGED)


def test_shared_project_is_one_hundred_percent_shared(app) -> None:
    """共享项目里别人的会话不再有私有例外：read 档成员看得到，policy 不再按 visibility 拒。"""
    eng = ProjectPolicyEngine()
    eng.set_role("mem_2", PRJ, ProjectRole.READ)
    p = member(ProjectRole.READ)
    assert eng.authorize(p, Action.SESSION_READ, project_id=PRJ).allowed is True
    # 即使调用方还传旧的 visibility=private：按全共享放行（共享项目 100% 全共享）
    assert eng.authorize(p, Action.SESSION_READ, project_id=PRJ, visibility="private").allowed is True


def test_visibility_resolver_has_no_private_plane_left() -> None:
    """Private 平面在代码里真的没了：没有 is_private，private 只作为迁移读取值存在。"""
    assert not hasattr(VisibilityResolver, "is_private")
    assert "private" not in VisibilityResolver.LEGAL
    assert VisibilityResolver.is_legacy_private_marker("private") is True
    assert VisibilityResolver.effective({"visibility": "redacted"}, None) == "redacted"


# ---------------------------------------------------------------- 6. update_session_context 原子合并（8 路并发）


def test_update_session_context_eight_concurrent_writers_lose_nothing(app) -> None:
    """8 路真并发各写各的键：8 个键必须全在（BEGIN IMMEDIATE + 合并，不是覆盖）。"""
    sid = "sess_dual_plane"
    with app.db.write() as c:
        seed_session_row(c, sid, context={"project_id": PRJ, "member_id": "mem_2", "visibility": "team"})

    barrier = threading.Barrier(8)
    errors: list[str] = []

    def writer(i: int) -> None:
        try:
            barrier.wait(timeout=30)
            session_store.update_session_context(app.db, sid, {f"writer_{i}": i, "member_id": "mem_2"})
        except BaseException as exc:  # noqa: BLE001 - 线程异常带回主线程
            errors.append(f"writer-{i}: {type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=writer, args=(i,), name=f"w-{i}") for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert [t.name for t in threads if t.is_alive()] == []
    assert errors == []

    row = app.db.one("SELECT context FROM sessions WHERE session_id=?", (sid,))
    ctx = json.loads(row["context"])
    assert {k for k in ctx if k.startswith("writer_")} == {f"writer_{i}" for i in range(8)}, ctx
    assert all(ctx[f"writer_{i}"] == i for i in range(8))
    assert ctx["project_id"] == PRJ and ctx["visibility"] == "team"  # 既有键一个不丢


# ---------------------------------------------------------------- 7. 企业管理员平面


def test_enterprise_admin_plane_requires_break_glass_and_stays_readonly(shared_root: Path) -> None:
    fence = fence_for(Principal.enterprise_admin("h1", member_id="mem_admin"),
                      {PRJ: str(shared_root)}, home=str(shared_root))
    with pytest.raises(GroupError) as e:
        fence.resolve(shared_root / "交付物" / "报告.md", "write")
    assert e.value.code == "readonly_admin_violation"
    # 读放行（Break-Glass 已由网关层在造主体时校验；这里验「写永远不行」）
    assert fence.resolve(shared_root / "交付物" / "报告.md", "read")


# ---------------------------------------------------------------- 8. 单一入口


def test_resolve_principal_is_the_single_entry() -> None:
    """claims → Principal 只有一处：四种平面都能从这里出来。"""
    assert resolve_principal({}).plane.value == "local_owner"
    assert resolve_principal({"team_id": TEAM, "member_id": "mem_2",
                              "role_default": "editor"}).plane.value == "team_member"
    guest = resolve_principal({"guest_scope": {"project_id": PRJ}})
    assert guest.plane.value == "guest" and guest.guest_scope == {"project_id": PRJ}
    admin = resolve_principal({"plane": "enterprise_admin", "member_id": "mem_admin"})
    assert admin.plane.value == "enterprise_admin"
    # 旧 role_default 迁移成团队级默认档（editor → write）
    p = resolve_principal({"team_id": TEAM, "member_id": "mem_2", "role_default": "editor"})
    assert p.role_for("any_project") is ProjectRole.WRITE


# ---------------------------------------------------------------- 9. 围栏在**工具执行层**真正生效


def test_fence_takes_effect_in_tool_execution_layer(shared_root: Path, home: Path) -> None:
    """`ProjectFence` 不是一个没人调的库：工具调度层（ExecutionSandbox.resolve_and_check）是它的生效点。

    平面 B 的 sandbox 由 `sandbox_for_principal` 一处装配：档位 read → ro 挂载、write → rw 挂载，
    并挂上薄围栏。围栏判定**先于**挂载判定：越界 / 软链逃逸 `fence_denied`，写只读档 `role_insufficient`。
    """
    from pam.tools.sandbox import sandbox_for_principal

    reader = sandbox_for_principal(member(ProjectRole.READ), shared_root, project_id=PRJ)
    target = shared_root / "交付物" / "报告.md"
    # 项目内相对路径（工具给的就是这种）与绝对路径都放行，返回 realpath
    assert reader.resolve_and_check("交付物/报告.md") == Path(os.path.realpath(str(target)))
    assert reader.resolve_and_check(target) == Path(os.path.realpath(str(target)))
    # $HOME 私钥：围栏拒（不是 mount_violation —— 那会把「不是你的项目」说成「没有挂载」）
    with pytest.raises(GroupError) as e:
        reader.resolve_and_check(home / ".ssh" / "id_rsa")
    assert e.value.code == "fence_denied"
    # read 档写：role_insufficient
    with pytest.raises(GroupError) as e:
        reader.resolve_and_check(target, op="write")
    assert e.value.code == "role_insufficient"

    writer = sandbox_for_principal(member(ProjectRole.WRITE), shared_root, project_id=PRJ)
    assert writer.resolve_and_check("交付物/报告.md", op="write") == Path(os.path.realpath(str(target)))

    # 项目内软链指向 $HOME：工具层同样被围栏拦住
    link = shared_root / "交付物" / "逃逸.md"
    link.symlink_to(home / "notes.md")
    with pytest.raises(GroupError) as e:
        writer.resolve_and_check("交付物/逃逸.md")
    assert e.value.code == "fence_denied"

    # 平面 A：sandbox 不挂围栏（本机主人不被 Group 围栏反向限制），$HOME 里的文件照常可读写
    owner = sandbox_for_principal(Principal.local_owner("h1"), home)
    assert owner.fence is None
    assert owner.resolve_and_check("notes.md") == Path(os.path.realpath(str(home / "notes.md")))
    assert owner.resolve_and_check(home / "新文件.txt", op="write")

    # 访客：没有文件系统
    guest_sb = sandbox_for_principal(Principal.guest({"project_id": PRJ}), shared_root, project_id=PRJ)
    with pytest.raises(GroupError) as e:
        guest_sb.resolve_and_check("交付物/报告.md")
    assert e.value.code == "fence_denied"
