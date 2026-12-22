"""C07-06：后台命令守卫的已知绕过写法。"""
from __future__ import annotations

import pytest

from pam.tasking import bg_guard as g


@pytest.mark.parametrize("cmd", [
    "cat <(rm -rf x)",
    "diff <(rm a) b",
    "rg --pre ./evil.sh foo",
    "rg --pre=./evil.sh foo",
    "npm run build",
    "npm exec evil",
    "sort --compress-program=./evil a",
    "tree -o out.txt",
])
def test_not_read_only(cmd):
    assert not g.read_only_command(cmd)


@pytest.mark.parametrize("cmd", ["ls -la", "rg foo src", "sort a | uniq", "tree -L 2", "cat a.txt | head"])
def test_still_read_only(cmd):
    assert g.read_only_command(cmd)


@pytest.mark.parametrize("cmd", ["cat x > ./../y", "rm a/../../b", "cp x $HOME/y", "cd ./../..", "echo a > ${HOME}/b"])
def test_escapes_detected(cmd):
    assert g._escapes(cmd)


def test_inside_ok():
    assert not g._escapes("cp a/b ./y")
