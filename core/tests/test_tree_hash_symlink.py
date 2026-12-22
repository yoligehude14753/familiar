"""C12-09：tree_hash 不跟符号链接读目录外的文件；链接指向变了哈希变，目标文件内容变了哈希不变。"""
import os

import pytest

from pam.base.seeding import tree_hash


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlink")
def test_symlink_target_content_not_read(tmp_path):
    out = tmp_path / "secret.txt"
    out.write_text("a")
    d = tmp_path / "t"
    d.mkdir()
    (d / "x").write_text("x")
    (d / "link").symlink_to(out)
    h1 = tree_hash(d)
    out.write_text("b")  # 目录外文件变了
    assert tree_hash(d) == h1
    (d / "link").unlink()
    (d / "link").symlink_to(tmp_path / "other")  # 指向变了
    assert tree_hash(d) != h1


def test_plain_files_unchanged(tmp_path):
    (tmp_path / "a").write_text("1")
    h = tree_hash(tmp_path)
    (tmp_path / "a").write_text("2")
    assert tree_hash(tmp_path) != h
