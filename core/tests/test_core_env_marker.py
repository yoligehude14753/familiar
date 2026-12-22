# C07-19：requirements 行尾的环境标记不再 eval——只认白名单写法，其余当「要装」且不执行任何代码
import sys

from pam import core_env


def test_ordinary_markers_still_evaluate():
    assert core_env._marker_true("sys_platform == 'win32'") is (sys.platform == "win32")
    assert core_env._marker_true("sys_platform != 'win32'") is (sys.platform != "win32")
    assert core_env._marker_true("python_version >= '3.8' and implementation_name == 'cpython'") is True
    assert core_env._marker_true("python_version < '3.9'") is False  # 3.12 不小于 3.9（按数字比，不是按字符串比）
    assert core_env._marker_true("not (sys_platform == 'nope') or extra == 'x'") is True


def test_markers_with_code_are_not_executed():
    assert core_env._marker_true("().__class__ is None") is True  # 原来 eval 得 False；现在不认的写法一律当「要装」
    marker = "[x for x in ().__class__.__mro__ if x.__name__ == 'object'][0].__name__ == 'zzz'"
    assert core_env._marker_true(marker) is True


def test_no_eval_left_in_core_env():
    import ast
    from pathlib import Path

    module_tree = ast.parse(Path(core_env.__file__).read_text(encoding="utf-8"))
    builtin_eval_calls = [
        node.lineno
        for node in ast.walk(module_tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}
    ]
    assert builtin_eval_calls == [], f"core_env.py 第 {builtin_eval_calls} 行还在调用 eval/exec"
