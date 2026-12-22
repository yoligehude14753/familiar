# T-105 参数化版本库（Group §2.2 抽象 2）：一个根一个 VersionedRoot，git 目录旁挂，后台串行提交、只提交给出的路径、
# 跳过 tmp/ 附件与超大文件、提交信息末尾带 it_id；没装 git 时只写文件不记版本。
# 顺带回归 store/workspace.py 的 Workspace（它现在只是 VersionedRoot 的默认实例包装）：init / read / write / commit 行为不变。
# 跑：cd core && .venv/bin/python -m pytest tests/group/test_versioned_root.py -q
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from pam.store.versioned_root import BULK_BYTES, VersionedRoot, commit_message
from pam.store.workspace import Workspace

needs_git = pytest.mark.skipif(not shutil.which("git"), reason="没有 git")


def _root(tmp_path: Path, name: str, **kw) -> VersionedRoot:
    vr = VersionedRoot(tmp_path / name, **kw)
    vr.init()
    vr.flush()
    return vr


@needs_git
def test_two_roots_do_not_pollute_each_other(tmp_path):
    first, second = _root(tmp_path, "proj-a"), _root(tmp_path, "proj-b")
    assert first.git_dir == (tmp_path / "proj-a.git") and second.git_dir == (tmp_path / "proj-b.git")  # 各自旁挂，互不共用
    assert not (first.root / ".git").exists() and not (second.root / ".git").exists()

    (first.root / "交付物.md").write_text("A 的一份\n", encoding="utf-8")
    (second.root / "交付物.md").write_text("B 的一份\n", encoding="utf-8")
    (second.root / "只有B.md").write_text("只属于 B\n", encoding="utf-8")
    assert first.commit_files(["交付物.md"], "A 改写").result() is None
    assert second.commit_files(["交付物.md", "只有B.md"], "B 改写").result() is None
    first.flush()
    second.flush()

    assert first.last_error is None and second.last_error is None
    assert [h["message"] for h in first.versions("交付物.md")][:1] == ["A 改写"]
    assert [h["message"] for h in second.versions("交付物.md")][:1] == ["B 改写"]
    assert first.versions("只有B.md") == []  # A 的历史里没有 B 的文件
    assert first.show("HEAD", "交付物.md") == b"A \xe7\x9a\x84\xe4\xb8\x80\xe4\xbb\xbd\n"
    assert second.show("HEAD", "交付物.md") == b"B \xe7\x9a\x84\xe4\xb8\x80\xe4\xbb\xbd\n"
    first.close()
    second.close()


@needs_git
def test_bulk_file_is_skipped_without_raising(tmp_path):
    vr = _root(tmp_path, "proj", bulk_bytes=1000)
    big = vr.root / "outputs" / "大.wav"
    big.parent.mkdir(parents=True, exist_ok=True)
    big.write_bytes(b"a" * 2000)  # 长过 bulk_bytes
    (vr.root / "小.md").write_text("小文件照常记\n", encoding="utf-8")
    assert vr.bulk("outputs/大.wav") is True

    assert vr.commit_files(["outputs/大.wav", "小.md"], "带大文件的一版").result() is None  # 不报错
    vr.flush()
    assert vr.last_error is None
    assert vr.versions("outputs/大.wav") == [] and vr.versions("小.md")  # 大文件不进历史，小文件照记
    assert vr._git("ls-files", "-z", "--", "outputs/大.wav", check=False).stdout == ""
    assert "/outputs/大.wav" in (vr.git_dir / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert big.exists()  # 文件本身留在盘上
    vr.close()


@needs_git
def test_tmp_and_attachments_stay_out_of_history(tmp_path):
    vr = _root(tmp_path, "proj")
    (vr.root / "tmp").mkdir()
    (vr.root / "tmp" / "中间物.txt").write_text("临时\n", encoding="utf-8")
    (vr.root / "notes.md").write_text("正文\n", encoding="utf-8")
    assert vr.commit_files(["tmp/中间物.txt", "notes.md"], "整理").result() is None
    vr.flush()
    assert vr.versions("tmp/中间物.txt") == [] and vr.versions("notes.md")
    vr.close()


@needs_git
def test_it_id_lands_at_the_end_of_the_commit_message(tmp_path):
    vr = _root(tmp_path, "proj")
    (vr.root / "a.md").write_text("第一版\n", encoding="utf-8")
    assert vr.commit_files(["a.md"], "改写第一段", it_id="it_7").result() is None
    vr.flush()
    body = vr._git("log", "-1", "--format=%B", check=False).stdout
    assert "it_7" in body and body.strip().splitlines()[-1].endswith("it_7")  # 末尾
    assert [h["message"] for h in vr.versions("a.md")][:1] == ["改写第一段"]  # 标题（%s）不变
    assert commit_message("只给正文") == "只给正文" and "it_id" in commit_message("正文", "it_1")
    vr.close()


def test_without_git_files_are_written_and_nothing_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "")  # PATH 里没有 git
    vr = VersionedRoot(tmp_path / "proj")
    vr.init()
    vr.flush()
    assert not vr.has_git() and vr.last_error is None  # 没建库，也不报错
    (vr.root / "a.md").write_text("只写文件\n", encoding="utf-8")
    assert vr.commit_files(["a.md"], "记不上").result() is None
    assert vr.versions("a.md") == [] and vr.log(3) == [] and vr.show("HEAD", "a.md") is None
    assert (vr.root / "a.md").read_text(encoding="utf-8") == "只写文件\n"
    vr.close()


@needs_git
def test_large_bulk_default_is_the_documented_one(tmp_path):
    assert VersionedRoot(tmp_path / "proj").bulk_bytes == BULK_BYTES == 20 << 20


@needs_git
def test_workspace_still_works_as_the_default_instance(tmp_path):
    """Workspace 现在持有 VersionedRoot（公开 API 与行为不变）：init / read / write / commit 照旧。"""
    ws = Workspace(tmp_path / "ws")
    assert ws._vroot.root == ws.root and ws.git_dir == (tmp_path / "ws.git")
    ws.init()
    ws.flush()
    assert ws.has_git() and (ws.root / "USER.md").exists() and ws.read("USER.md").strip()
    assert ws.read("没有这个文件.md") == ""  # 缺文件返回空串，不抛

    ws.write("notes/a.md", "第一版\n", commit_msg="写笔记")
    ws.flush()
    assert ws.read("notes/a.md") == "第一版\n" and ws.last_error is None
    assert ws.show("HEAD", "notes/a.md") == b"\xe7\xac\xac\xe4\xb8\x80\xe7\x89\x88\n"
    assert [h["message"] for h in ws.history("notes/a.md")][:1] == ["写笔记"]
    assert ws.log(3)

    assert ws.commit("第二版", paths=["notes/a.md"]).result() is None  # 没有改动 -> None
    ws.write("notes/a.md", "第二版\n", commit_msg="改笔记")
    ws.flush()
    assert [h["message"] for h in ws.history("notes/a.md")][:1] == ["改笔记"]
    assert ws.path("notes/a.md") == (ws.root / "notes" / "a.md").resolve()
    with pytest.raises(ValueError):
        ws.path("../../越界.md")
    ws.close()
