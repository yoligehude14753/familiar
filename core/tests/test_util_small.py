# X32 合并重复函数后的小公共函数：textsim.overlap、textnorm.dquote / key、jsonx.loads_obj（取值取自合并前三份 _j 与 norm / _k / _q 的实际输出）。
from pam.base import textnorm, textsim
from pam.base.jsonx import loads_obj


def test_overlap_values():
    assert textsim.overlap("abcdef", "abcdef") == 1.0
    assert textsim.overlap("abcd", "abcdef") == 1.0  # 按短的那句算：短的全落在长的里
    assert textsim.overlap("abcdef", "abcxyz") == 0.25
    assert textsim.overlap("abc", "xyz") == 0.0
    assert textsim.overlap("", "abc") == 0.0 and textsim.overlap("abc", "") == 0.0
    assert textsim.overlap("ab, cd", "ABCD") == textsim.overlap("abcd", "abcd")  # 标点、空白、大小写不影响


def test_dquote_values():
    assert textnorm.dquote("abc") == '"abc"'
    assert textnorm.dquote('a"b') == '"a\\"b"'
    assert textnorm.dquote("a\\b") == '"a\\\\b"'
    assert textnorm.dquote("") == '""'


def test_key_values():
    assert textnorm.key("Hello, World_1") == "helloworld1"
    assert textnorm.key("  A b\tC ") == "abc"
    assert textnorm.key("蓝牙 耳机（黑）") == "蓝牙耳机黑"
    assert textnorm.key(None) == "" and textnorm.key("") == ""
    assert textnorm.key(12.5) == "125"


def test_loads_obj_same_as_old_three_j():
    # 以下期望值是 proactive_dont / proactive_events / proactive_exits 三份 _j 合并前对同样输入的实际输出
    assert loads_obj('{"a":1}', {}) == {"a": 1}
    assert loads_obj("[1,2]", []) == [1, 2]
    assert loads_obj("[1,2]", {}) == {}  # 类型和默认值不同：回默认值
    assert loads_obj("", {}) == {}
    assert loads_obj(None, []) == []
    assert loads_obj("坏的{", {}) == {}
    assert loads_obj({"x": 1}, {}) == {"x": 1}  # 已经是对象：直接按类型判断
    assert loads_obj([1], {}) == {}
    assert loads_obj("null", []) == []
    assert loads_obj('{"a":', {"k": 1}) == {"k": 1}
