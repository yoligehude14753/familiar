# T-104 路径级沙箱（Group §2.2 抽象 4）：挂载清单 + 路径闸门（realpath 防 ../ 与符号链接逃逸）+ 工具黑白名单（deny 优先）。
# 这里只测拦截器本身：越界与符号链接逃逸抛 mount_violation、只读挂载拒写、allow 里误含被 deny 的工具仍拒、
# 检视者的硬编码 deny 集合对。工具调度层的接入见 pam/tools/__init__.py:authorize（本批不动）。
# 跑：cd core && .venv/bin/python -m pytest tests/group/test_sandbox.py -q
from __future__ import annotations

import os
from pathlib import Path

import pytest

from pam.group_core.errors import GroupError
from pam.tools.sandbox import REVIEWER_ALLOW, REVIEWER_DENY, ExecutionSandbox, MountSpec, reviewer_sandbox


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """一个项目目录：docs/a.md 可读，link_out 是指向项目外的软链。"""
    root = tmp_path / "project"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.md").write_text("交付物\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("外面的东西\n", encoding="utf-8")
    os.symlink(str(outside / "secret.md"), str(root / "link_out"))
    return root


def _sandbox(root: Path, mode: str = "rw", allow: set[str] | None = None, deny: set[str] | None = None) -> ExecutionSandbox:
    return ExecutionSandbox(mounts=(MountSpec(root, mode),), allow_tools=frozenset(allow or ()), deny_tools=frozenset(deny or ()))


def _violated(fn, *a, **kw) -> str:
    """跑一段，断言抛 GroupError("mount_violation")，返回 detail 便于看原因。"""
    with pytest.raises(GroupError) as caught:
        fn(*a, **kw)
    assert caught.value.code == "mount_violation"
    return caught.value.detail


def test_read_inside_the_mount_is_allowed(project):
    sb = _sandbox(project)
    got = sb.resolve_and_check("docs/a.md")
    assert got == (project / "docs" / "a.md").resolve() and got.read_text(encoding="utf-8") == "交付物\n"
    assert sb.resolve_and_check(project / "docs" / "a.md") == got  # 绝对路径一样过
    assert sb.resolve_and_check("docs/../docs/a.md") == got  # 项目内的 .. 是合法的


def test_parent_escape_is_a_mount_violation(project):
    detail = _violated(_sandbox(project).resolve_and_check, "../../etc/passwd")
    assert "不在挂载的目录里" in detail
    assert _violated(_sandbox(project).resolve_and_check, "/etc/passwd", "read")


def test_symlink_pointing_outside_is_a_mount_violation(project):
    assert _violated(_sandbox(project).resolve_and_check, "link_out", "read")
    # 写也不放行：软链本身在项目里，解开之后落在外面
    assert _violated(_sandbox(project).resolve_and_check, "link_out", "write")


def test_read_only_mount_refuses_writes(project):
    sb = _sandbox(project, "ro")
    assert sb.resolve_and_check("docs/a.md", "read") == (project / "docs" / "a.md").resolve()
    assert "只读挂载" in _violated(sb.resolve_and_check, "docs/a.md", "write")
    assert "只读挂载" in _violated(sb.resolve_and_check, "docs/新.md", "write")
    rw = _sandbox(project, "rw")
    assert rw.resolve_and_check("docs/新.md", "write") == (project / "docs" / "新.md").resolve()  # 还不存在的文件也算在挂载里


def test_deny_wins_over_allow(project):
    sb = _sandbox(project, allow={"file.read", "exec.run", "file"}, deny={"exec.run", "file.write"})
    assert sb.allows_tool("exec.run") is False  # allow 里误含了被 deny 的，照样拒
    assert sb.allows_tool("file.write") is False  # 组名 file 在 allow 里，但具体动作被 deny 挡住
    assert sb.allows_tool("file.read") is True
    assert sb.check_tool("file.read") is None
    assert "不能用 exec.run" in _violated(sb.check_tool, "exec.run")


def test_empty_allow_only_applies_deny(project):
    sb = _sandbox(project, allow=set(), deny={"file.write"})
    assert sb.allows_tool("file.read") is True and sb.allows_tool("file.write") is False
    assert _sandbox(project, "ro", allow={"file"}, deny=set()).allows_tool("file.delete") is True  # 组名放整组


def test_reviewer_sandbox_denies_the_five_actions(project):
    sb = reviewer_sandbox(project)
    assert sb.deny_tools == REVIEWER_DENY == frozenset({"file.write", "file.delete", "exec.run", "comm.send", "subagent.spawn"})
    assert sb.allow_tools == REVIEWER_ALLOW
    for name in sorted(REVIEWER_DENY):
        assert sb.allows_tool(name) is False
    assert sb.allows_tool("file.read") is True
    assert sb.mounts[0].mode == "ro" and sb.mounts[0].root == project  # 检视只看，不改
    assert sb.resolve_and_check("docs/a.md") == (project / "docs" / "a.md").resolve()
    assert _violated(sb.resolve_and_check, "docs/a.md", "write")


def test_depth_budget_is_carried(project):
    sb = _sandbox(project)
    assert (sb.max_depth, sb.timeout_s, sb.token_budget) == (1, 120, 120_000)
    assert sb.depth_ok(0) is True and sb.depth_ok(1) is False
    assert reviewer_sandbox(project, max_depth=2).depth_ok(1) is True


def test_bad_mount_mode_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        MountSpec(tmp_path, "rwx")  # type: ignore[arg-type]
