# 项目鉴权平面单测（WP-02 / 契约 A：两档 read | write + 管理动作只认 owner）。
# 三层断言：
#   1. 2×9 矩阵（两档 × 九个动作）逐格参数化 —— 期望值在 EXPECTED 里手写一遍，不从实现里推导，
#      实现改了矩阵必须同步改这里，改不动就说明矩阵漂了；
#   2. 档位来源：项目级条目 > 团队级默认（`*`）；旧 6 角色按迁移表归一（owner/admin/editor→write，
#      reviewer/viewer/guest→read）；管理动作（team.admin / project.admin）两档都不够，只认项目 owner；
#   3. 缓存与迁移：load_from_db / invalidate 精确失效 / reload / 脏值不炸 / 冻结位照旧拦写。
# 库表在 tmp_path 里用 sqlite3 现建（store/tables.py 由属主登记，这里不依赖它）。
# 6 角色矩阵与 project_acl 的旧用例已在 WP-02 删除（迁移读取由 test_dual_plane.py 的数组覆盖）。
from __future__ import annotations

from dataclasses import replace

import pytest

from pam.group_core.principal import Action, ProjectRole
from pam.identity.principal import Principal
from pam.project.policy import ProjectPolicyEngine
from pam.store.db import DB

# ---- 两档 × 九动作的期望矩阵（手写，不从实现推导） ----
READ_ONLY = {Action.PROJECT_READ, Action.SESSION_READ, Action.AUDIT_READ, Action.PROJECT_EXPORT}
WRITABLE = READ_ONLY | {Action.PROJECT_WRITE, Action.PROJECT_SHARE, Action.PROJECT_REVIEW}
OWNER_ONLY = {Action.TEAM_ADMIN, Action.PROJECT_ADMIN}

EXPECTED: dict[ProjectRole, set[Action]] = {
    ProjectRole.READ: READ_ONLY,
    ProjectRole.WRITE: WRITABLE,
}

PRJ = "prj_1"
TEAM = "tm_1"

MINIMAL_DDL = """
CREATE TABLE IF NOT EXISTS project_members (
  project_id TEXT NOT NULL, member_id TEXT NOT NULL, role TEXT NOT NULL,
  PRIMARY KEY (project_id, member_id));
"""


def _engine_with(tier: ProjectRole) -> tuple[ProjectPolicyEngine, Principal]:
    """造一个「档位就是 tier」的团队成员：项目级条目与团队级默认都给 tier。"""
    eng = ProjectPolicyEngine()
    eng.set_role("mem_1", PRJ, tier)
    return eng, Principal.team_member(TEAM, "mem_1", project_roles={"*": tier})


def _new_db(tmp_path) -> DB:
    db = DB(tmp_path / "pam.db")
    db.ensure(MINIMAL_DDL)
    return db


# ---------------------------------------------------------------- 1. 2×9 矩阵

def test_matrix_shape_is_2_by_9() -> None:
    assert len(ProjectRole) == 2 and len(Action) == 9
    assert sum(len(v) for v in EXPECTED.values()) == 11  # 放行格数（4 + 7）；18 是格子总数
    assert len(ProjectRole) * len(Action) == 18
    # 管理动作不在任何一档里（owner 专属）
    assert not (OWNER_ONLY & WRITABLE)


@pytest.mark.parametrize("tier,action", [(t, a) for t in ProjectRole for a in Action],
                         ids=[f"{t.value}-{a.value}" for t in ProjectRole for a in Action])
def test_matrix_cell(tier: ProjectRole, action: Action) -> None:
    eng, principal = _engine_with(tier)
    decision = eng.authorize(principal, action, project_id=PRJ)
    want = action in EXPECTED[tier]
    assert decision.allowed is want, f"{tier.value} × {action.value} 应为 {want}"
    if want:
        assert decision.code is None
        assert decision.tier is tier
    else:
        # 拒绝必须带错误码，不许裸 False：档位不够 / 管理动作都是 role_insufficient（403）
        assert decision.code == "role_insufficient"


# ---------------------------------------------------------------- 2. 平面 A / 企业平面 / 访客

def test_local_owner_plane_passes_every_action_without_any_role_row() -> None:
    """平面 A 在本机就是 owner：不查 project_members，九个动作全放行（不掉权，REV-02 坑①）。"""
    eng = ProjectPolicyEngine()
    owner = Principal.local_owner("h1", device_id="dev_1")
    for action in Action:
        assert eng.authorize(owner, action, project_id=PRJ).allowed is True, action


def test_enterprise_admin_is_readonly_without_break_glass() -> None:
    eng = ProjectPolicyEngine()
    admin = Principal.enterprise_admin("h1", member_id="mem_admin")
    assert eng.authorize(admin, Action.PROJECT_READ, project_id=PRJ).code == "policy_locked"
    assert eng.authorize(admin, Action.PROJECT_WRITE, project_id=PRJ).code == "policy_locked"


def test_enterprise_admin_with_break_glass_reads_but_never_writes() -> None:
    eng = ProjectPolicyEngine()
    admin = Principal.enterprise_admin("h1", member_id="mem_admin", break_glass_session=object())
    assert eng.authorize(admin, Action.PROJECT_READ, project_id=PRJ).allowed is True
    assert eng.authorize(admin, Action.PROJECT_WRITE, project_id=PRJ).code == "readonly_admin_violation"


# ---------------------------------------------------------------- 3. Guest scope

def test_guest_scope_project_mismatch_denied() -> None:
    p = Principal.guest({"project_id": PRJ})
    eng = ProjectPolicyEngine()
    assert eng.authorize(p, Action.PROJECT_READ, project_id=PRJ).allowed is True
    assert eng.authorize(p, Action.PROJECT_READ, project_id="prj_other").allowed is False
    assert eng.authorize(p, Action.PROJECT_READ, project_id=None).allowed is False


def test_guest_scope_paths_and_its() -> None:
    p = Principal.guest({"project_id": PRJ, "paths": ["交付物"], "it_ids": ["it_0003"]})
    eng = ProjectPolicyEngine()
    assert eng.authorize(p, Action.PROJECT_READ, project_id=PRJ, rel_path="交付物/报告.md").allowed is True
    assert eng.authorize(p, Action.PROJECT_READ, project_id=PRJ, rel_path="底稿/成本.csv").allowed is False
    # 迭代级 scope：meta 里带了 it_id 就必须在名单里
    tagged = replace(Principal.guest({"project_id": PRJ, "it_ids": ["it_0003"]}),
                     meta={"it_id": "it_0009"})
    assert eng.authorize(tagged, Action.PROJECT_READ, project_id=PRJ).allowed is False
    inside = replace(tagged, meta={"it_id": "it_0003"})
    assert eng.authorize(inside, Action.PROJECT_READ, project_id=PRJ).allowed is True


def test_guest_never_gets_write_or_export() -> None:
    p = Principal.guest({"project_id": PRJ, "paths": ["交付物"]})
    eng = ProjectPolicyEngine()
    for action in (Action.PROJECT_WRITE, Action.PROJECT_SHARE, Action.PROJECT_REVIEW,
                   Action.PROJECT_EXPORT, Action.SESSION_READ, Action.AUDIT_READ,
                   Action.TEAM_ADMIN, Action.PROJECT_ADMIN):
        d = eng.authorize(p, action, project_id=PRJ, rel_path="交付物/报告.md")
        assert d.allowed is False and d.code == "fence_denied"


def test_guest_with_empty_scope_is_denied() -> None:
    eng = ProjectPolicyEngine()
    assert eng.authorize(Principal.guest({}), Action.PROJECT_READ, project_id=PRJ).allowed is False


# ---------------------------------------------------------------- 4. 档位来源与迁移读取

def test_project_row_beats_team_default() -> None:
    eng = ProjectPolicyEngine()
    eng.set_role("mem_1", PRJ, ProjectRole.READ)
    p = Principal.team_member(TEAM, "mem_1", project_roles={"*": ProjectRole.WRITE})
    assert eng.role_for(p, PRJ) is ProjectRole.READ  # 项目级条目收窄团队默认
    assert eng.authorize(p, Action.PROJECT_WRITE, project_id=PRJ).allowed is False
    assert eng.authorize(p, Action.PROJECT_READ, project_id=PRJ).allowed is True


def test_legacy_six_roles_are_read_as_two_tiers() -> None:
    """旧 6 角色的迁移读取：owner/admin/editor → write，reviewer/viewer/guest → read。"""
    from pam.group_core.principal import tier_of

    assert tier_of("owner") is ProjectRole.WRITE
    assert tier_of("admin") is ProjectRole.WRITE
    assert tier_of("editor") is ProjectRole.WRITE
    assert tier_of("reviewer") is ProjectRole.READ
    assert tier_of("viewer") is ProjectRole.READ
    assert tier_of("guest") is ProjectRole.READ
    assert tier_of("superadmin") is None


def test_load_from_db_reads_members_and_migrates_legacy_roles(tmp_path) -> None:
    db = _new_db(tmp_path)
    with db.write() as c:
        c.execute("INSERT INTO project_members (project_id, member_id, role) VALUES (?,?,?)",
                  (PRJ, "mem_1", "editor"))
    eng = ProjectPolicyEngine().load_from_db(db)
    p = Principal.team_member(TEAM, "mem_1", project_roles={"*": ProjectRole.READ})
    assert eng.role_for(p, PRJ) is ProjectRole.WRITE
    assert eng.authorize(p, Action.PROJECT_WRITE, project_id=PRJ).allowed is True
    assert eng.stats() == {"members": 1, "role_cells": 1}


def test_load_from_db_tolerates_missing_tables(tmp_path) -> None:
    db = DB(tmp_path / "bare.db")  # 没建 project_* 表：装载当空表，不炸
    eng = ProjectPolicyEngine().load_from_db(db)
    assert eng.stats() == {"members": 0, "role_cells": 0}
    p = Principal.team_member(TEAM, "mem_1", project_roles={"*": ProjectRole.READ})
    assert eng.authorize(p, Action.PROJECT_WRITE, project_id=PRJ).allowed is False
    assert eng.authorize(p, Action.PROJECT_READ, project_id=PRJ).allowed is True


def test_invalidate_is_precise_and_changes_verdict() -> None:
    eng = ProjectPolicyEngine()
    mem1_r = Principal.team_member(TEAM, "mem_1", project_roles={"*": ProjectRole.READ})
    mem2_w = Principal.team_member(TEAM, "mem_2", project_roles={"*": ProjectRole.WRITE})
    eng.set_role("mem_1", PRJ, ProjectRole.WRITE)
    eng.set_role("mem_1", "prj_2", ProjectRole.WRITE)
    eng.set_role("mem_2", PRJ, ProjectRole.READ)
    assert eng.authorize(mem1_r, Action.PROJECT_WRITE, project_id=PRJ).allowed is True

    # 只失效 mem_1 × prj_1：这一格回到团队级默认，其它两格不动
    eng.invalidate(member_id="mem_1", project_id=PRJ)
    assert eng.role_for(mem1_r, PRJ) is ProjectRole.READ
    assert eng.authorize(mem1_r, Action.PROJECT_WRITE, project_id=PRJ).allowed is False
    assert eng.role_for(mem1_r, "prj_2") is ProjectRole.WRITE
    assert eng.role_for(mem2_w, PRJ) is ProjectRole.READ

    # 事件回来时增量写回：判定立刻恢复
    eng.set_role("mem_1", PRJ, ProjectRole.WRITE)
    assert eng.authorize(mem1_r, Action.PROJECT_WRITE, project_id=PRJ).allowed is True

    # 按 project_id 失效：该项目所有成员的格子一起清
    eng.invalidate(project_id=PRJ)
    assert eng.role_for(mem2_w, PRJ) is ProjectRole.WRITE  # 回到团队级默认
    assert eng.role_for(mem1_r, "prj_2") is ProjectRole.WRITE


def test_reload_picks_up_db_change(tmp_path) -> None:
    db = _new_db(tmp_path)
    with db.write() as c:
        c.execute("INSERT INTO project_members (project_id, member_id, role) VALUES (?,?,?)",
                  (PRJ, "mem_1", "read"))
    eng = ProjectPolicyEngine().load_from_db(db)
    p = Principal.team_member(TEAM, "mem_1", project_roles={"*": ProjectRole.READ})
    assert eng.authorize(p, Action.PROJECT_WRITE, project_id=PRJ).allowed is False
    with db.write() as c:
        c.execute("UPDATE project_members SET role='write' WHERE project_id=? AND member_id=?", (PRJ, "mem_1"))
    eng.reload()
    assert eng.authorize(p, Action.PROJECT_WRITE, project_id=PRJ).allowed is True


def test_unknown_action_and_role_values_are_not_crash_vectors() -> None:
    eng, principal = _engine_with(ProjectRole.WRITE)
    d = eng.authorize(principal, "project.nuke", project_id=PRJ)
    # 认不出来的动作名 = 调用方写错了：default-deny 用 role_insufficient（不是 fence_denied ——
    # 那是「路径越界」的码，用它会把程序员的错挂到用户头上；与 identity.principal.authorize 的兜底同码）。
    assert d.allowed is False and d.code == "role_insufficient"
    with pytest.raises(ValueError):
        eng.set_role("mem_1", PRJ, "superadmin")


def test_frozen_project_blocks_writes_even_for_write_tier() -> None:
    eng, principal = _engine_with(ProjectRole.WRITE)
    eng.mark_frozen(PRJ, reason="forked", forked_to="prj_2")
    d = eng.authorize(principal, Action.PROJECT_WRITE, project_id=PRJ)
    assert d.allowed is False and d.code == "project_frozen"
    # 读与导出照常（冻结不是删除，两线对比要读它的历史）
    assert eng.authorize(principal, Action.PROJECT_READ, project_id=PRJ).allowed is True
    assert eng.authorize(principal, Action.PROJECT_EXPORT, project_id=PRJ).allowed is True
    # 正当出口：fork 自己可以带 allow_frozen 读它的历史
    assert eng.authorize(principal, Action.PROJECT_WRITE, project_id=PRJ, allow_frozen=True).allowed is True


def test_legacy_visibility_and_resource_owner_kwargs_are_ignored_not_crashing() -> None:
    """老调用点还传 visibility= / resource_owner=：忽略（不改变判定），只记一条迁移日志。"""
    eng, principal = _engine_with(ProjectRole.WRITE)
    d = eng.authorize(principal, Action.SESSION_READ, project_id=PRJ,
                      resource_owner="mem_2", visibility="private")
    assert d.allowed is True  # 共享项目 100% 全共享：没有「别人的私有会话」这回事了
