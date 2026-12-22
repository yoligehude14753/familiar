"""jsonx.loads_obj：字符串 / 已是对象 / 空串 / 坏 JSON / 类型与默认值不同。"""
import ast
from pathlib import Path

from pam.base import jsonx


def test_string():
    assert jsonx.loads_obj('{"a": 1}', {}) == {"a": 1}
    assert jsonx.loads_obj("[1, 2]", []) == [1, 2]


def test_already_object():
    assert jsonx.loads_obj({"a": 1}, {}) == {"a": 1}
    assert jsonx.loads_obj([3], []) == [3]


def test_empty_string_gives_default():
    d = {"k": 0}
    assert jsonx.loads_obj("", d) is d
    assert jsonx.loads_obj(None, []) == []


def test_bad_json_gives_default():
    d = {}
    assert jsonx.loads_obj("{oops", d) is d


def test_type_mismatch_gives_default():
    d = []
    assert jsonx.loads_obj('{"a": 1}', d) is d
    assert jsonx.loads_obj("3", {}) == {}


def test_imports_no_pam():
    tree = ast.parse((Path(jsonx.__file__)).read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            assert n.level == 0 and not (n.module or "").startswith("pam")
        elif isinstance(n, ast.Import):
            assert not any(a.name.startswith("pam") for a in n.names)
