# 覆盖目录（<data_dir>/design）只许经 design.write_override / write_policy 写：它们写完当场让 1 秒 stat 缓存失效。
# 直接 open / write_text / os.replace 写进去，同进程马上读到的是写之前的值（2e164d8 修的那一类）。
# 这里扫 core/src/pam 的源码：一个函数里既拿了覆盖目录（design_dir() / override_path() / 字面量 "design"）又有写文件的调用，
# 就必须在 ALLOWED 里登记理由。ALLOWED 只许变小：登记了却已经扫不到的条目也算失败，提醒顺手删掉。
from __future__ import annotations

import ast
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "src" / "pam"
DESIGN_MODULE = "base/design.py"
DIRECTORY_GETTERS = {"design_dir", "override_path", "_override_path"}
WRITE_METHODS = {"write_text", "write_bytes", "write_atomic", "replace", "rename", "copy", "copy2", "copyfile", "move", "unlink", "rmtree"}
WRITE_FUNCTIONS = {"open", "write_file", "write_atomic"}

ALLOWED = {
    # 首次启动种参数：在 design.configure 之前跑，缓存里还没有这些路径；目标文件已存在就不动
    ("conf/profile_seed.py", "write_policy_seed", "write_file"),
    # 改设置前把覆盖文件备份成 .bak：.bak 不会被 design 读，写它不影响缓存；真正的覆盖文件经 write_override 写
    ("initiative/proactive_settings.py", "update", "copyfile"),
    ("initiative/push.py", "update", "copyfile"),
    ("model/concurrency.py", "set_override", "copyfile"),
    # 同一个函数里另写 config.toml（不在覆盖目录，写完直接改 app.cfg）；覆盖目录那一份经 write_override 写
    ("tools/setup/__init__.py", "_tune", "write_text"),
    # 只读 design/policies/deps.toml；删的是装坏的浏览器目录，不在覆盖目录里
    ("browser/install.py", "_install", "rmtree"),
}


def _called_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return None


def _touches_design_directory(function_node: ast.AST) -> bool:
    for node in ast.walk(function_node):
        if isinstance(node, ast.Call) and _called_name(node) in DIRECTORY_GETTERS:
            return True
        if isinstance(node, ast.Constant) and node.value == "design":
            return True
    return False


def _write_calls(function_node: ast.AST) -> set[str]:
    found = set()
    for node in ast.walk(function_node):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and node.func.attr in WRITE_METHODS:
            found.add(node.func.attr)
        elif isinstance(node.func, ast.Name) and node.func.id in WRITE_FUNCTIONS:
            found.add(node.func.id)
    return found


def scan_direct_design_writes(package_root: Path = PACKAGE_ROOT) -> set[tuple[str, str, str]]:
    hits = set()
    for source_path in sorted(package_root.rglob("*.py")):
        relative_path = source_path.relative_to(package_root).as_posix()
        if relative_path == DESIGN_MODULE:
            continue
        tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _touches_design_directory(node):
                hits.update((relative_path, node.name, call_name) for call_name in _write_calls(node))
    return hits


def test_design_directory_is_written_only_through_write_override():
    unexpected = scan_direct_design_writes() - ALLOWED
    assert not unexpected, (
        "这些函数拿了覆盖目录又直接写文件，同进程 1 秒内会读到旧值；改用 design.write_override / write_policy，"
        f"确实不写覆盖文件本身的在 ALLOWED 里写明理由：{sorted(unexpected)}")


def test_allow_list_only_shrinks():
    stale = ALLOWED - scan_direct_design_writes()
    assert not stale, f"ALLOWED 里这些条目已经扫不到了，删掉：{sorted(stale)}"


def test_scanner_catches_a_direct_write(tmp_path):
    module = tmp_path / "pkg" / "bad.py"
    module.parent.mkdir(parents=True)
    module.write_text(
        "from ..base import design\n"
        "def save(text):\n"
        "    (design.design_dir() / 'policies' / 'x.toml').write_text(text)\n",
        encoding="utf-8")
    assert scan_direct_design_writes(tmp_path / "pkg") == {("bad.py", "save", "write_text")}
