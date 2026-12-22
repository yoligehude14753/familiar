# 项目根自带业务 .git 时版本库不能静默失效、更不能把业务 .git 搬走（等价性核验同批报告，wave3/w12 任务 1）。
#
# 坏在哪：`VersionedRoot._move_old_repo()` 无条件把 `<root>/.git` 当成「旧版放在工作根里的版本库」往 `git_dir` 搬：
#   - 自定义 `git_dir`（共享项目的元数据目录 `<meta>/projects/<pid>/.git`）的父目录还不存在 → `os.rename` 抛
#     FileNotFoundError（errno 是 ENOENT，不是跨盘的 EXDEV）→ 被 `setup()` 的 `except OSError` 吞掉 →
#     元数据版本库永远不会被建出来，`versions()` 一直是空的，版本记录静默失效；
#   - 父目录刚好存在 → rename 真把项目根里的业务 `.git` 搬走，业务仓库当场损坏（历史还在，但位置没了）。
#
# 口径：只有 `git_dir` 等于默认 sibling（`<root>.git`，即个人工作区的约定）时才把 `<root>/.git` 搬过去；
# 给了自定义 `git_dir` 时不动业务 `.git`，只把元数据库建在自己的位置（缺的上级目录自己补）。
#
# 不 skip：这两条语义就依赖系统 git 和一个写得进去的工作根（同 test_workspace_equivalence.py）。
# 跑：cd core && PYTHONPATH=src ../.venv/bin/python -m pytest tests/group/test_versioned_root_git_conflict.py -q
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

from pam.store.versioned_root import GIT_ID, VersionedRoot

BUSINESS_MESSAGE = "业务仓库：元数据库里不该有这条历史"


def _clean_env() -> dict[str, str]:
    """不带 GIT_* 的环境（同 versioned_root._env()：不让外面的 GIT_DIR 把命令指到别的库）。"""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *GIT_ID, *args], cwd=root, capture_output=True, text=True, env=_clean_env(), check=True)


def _business_repo(root: Path, message: str = BUSINESS_MESSAGE) -> None:
    """在项目根里建一个货真价实的业务仓库（自带 .git + 一次提交）：这就是「项目根自带 .git」那个场景。"""
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    (root / "业务.md").write_text("业务仓库自己的内容\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    assert (root / ".git" / "HEAD").is_file()


def _business_state(root: Path) -> tuple[dict[str, str], str]:
    """业务仓库的指纹：.git 下每个文件的相对路径 → 内容哈希，加上 HEAD 指向的提交（位置和内容都不许变）。"""
    gitdir = root / ".git"
    assert gitdir.is_dir(), "项目根的业务 .git 不见了"
    files = {p.relative_to(gitdir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(gitdir.rglob("*")) if p.is_file()}
    return files, _git(root, "rev-parse", "HEAD").stdout.strip()


def _meta_messages(vr: VersionedRoot) -> list[str]:
    return [line.split(" ", 2)[-1] for line in vr.log(20)]


def test_custom_git_dir_with_missing_parent_builds_meta_repo(tmp_path):
    """自定义 git_dir 的上级目录还不存在：元数据库要在自己位置上建出来，业务 .git 一字节不动。

    修前：rename 抛 FileNotFoundError（ENOENT 不是跨盘的 EXDEV）→ setup 吞掉 → has_git() 为假、版本记录静默失效。"""
    root = tmp_path / "proj"
    _business_repo(root)
    before = _business_state(root)
    meta = tmp_path / "meta" / "projects" / "prj_1" / ".git"  # 上级目录 meta/projects/prj_1 全都不存在
    assert not meta.parent.exists()

    vr = VersionedRoot(root, git_dir=meta)
    try:
        vr.init()
        vr.flush()
        assert vr.has_git(), "元数据版本库没建出来（搬旧库时的 FileNotFoundError 被 setup 吞掉了）"
        assert (meta / "HEAD").is_file(), "元数据版本库没建在自己的位置上"
        assert vr.last_error is None, vr.last_error

        (root / "交付物.md").write_text("第一版交付物\n", encoding="utf-8")
        assert vr.commit_files(["交付物.md"], "第一版").result() is None
        vr.flush()
        assert [h["message"] for h in vr.versions("交付物.md")][:1] == ["第一版"]
        assert vr.show("HEAD", "交付物.md") == "第一版交付物\n".encode()
        messages = _meta_messages(vr)
    finally:
        vr.close()

    assert business_message_absent(messages), f"元数据库里混进了业务仓库的历史：{messages}"
    assert _business_state(root) == before, "项目根的业务 .git 被动了（给了自定义 git_dir 时不许搬）"


def test_custom_git_dir_does_not_steal_business_git_even_when_parent_exists(tmp_path):
    """自定义 git_dir 的上级目录已经存在：修前 rename 会真的成功，业务 .git 被搬到元数据目录里（数据损坏）。

    修后：业务 .git 原地不动，元数据库是另一个干净的库（里面没有业务仓库的历史）。"""
    root = tmp_path / "proj"
    _business_repo(root)
    before = _business_state(root)
    meta = tmp_path / "meta" / "projects" / "prj_1" / ".git"
    meta.parent.mkdir(parents=True)  # 父目录存在 —— 修前就是这条路把业务 .git rename 走

    vr = VersionedRoot(root, git_dir=meta)
    try:
        vr.init()
        vr.flush()
        assert (root / ".git").is_dir(), "业务 .git 被搬到元数据目录去了"
        assert _business_state(root) == before, "项目根的业务 .git 被改了"
        assert vr.has_git() and (meta / "HEAD").is_file(), "元数据版本库没建在自己的位置上"

        (root / "交付物.md").write_text("第一版交付物\n", encoding="utf-8")
        assert vr.commit_files(["交付物.md"], "第一版").result() is None
        vr.flush()
        assert [h["message"] for h in vr.versions("交付物.md")][:1] == ["第一版"]
        messages = _meta_messages(vr)
    finally:
        vr.close()

    assert business_message_absent(messages), f"元数据库里混进了业务仓库的历史：{messages}"
    assert _business_state(root) == before
    # 业务仓库自己照旧能用：HEAD 还是它原来那一版，历史里只有它自己
    assert _git(root, "log", "--format=%s").stdout.strip() == BUSINESS_MESSAGE


def business_message_absent(messages: list[str]) -> bool:
    return BUSINESS_MESSAGE not in messages
