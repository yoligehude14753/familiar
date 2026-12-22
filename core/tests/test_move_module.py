"""搬家引擎（ops/ci/move_module.py、ops/ci/move_all.py）：在临时目录里的假仓库上跑，不碰真仓库。
覆盖：垫片模式新旧路径同一个对象且字符串补丁互通；相对 import 按新深度改对；拒绝条件不留半截改动；-m 入口；UNITS / 垫片清单更新；
幂等（再跑零改动）；--reverse 能把搬家完全撤销；getLogger(__name__) 自动写成原名。"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "ops/ci/move_module.py"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]

UNITS = '''# 假登记表
[[unit]]
id = "U1"
name = "底"
layer = 0
modules = [
    "__init__", "b", "c",
]

[[unit]]
id = "U2"
name = "上"
layer = 1
modules = [
    "a", "d",
]
'''


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    write(r, "core/src/pam/__init__.py", "")
    write(r, "core/src/pam/a.py", '''
        import logging
        from . import c
        from .b import B
        from .d import D

        log = logging.getLogger("pam.a")


        def f():
            return "a", B, D, c
    ''')
    write(r, "core/src/pam/b.py", '''
        class B:
            pass


        def g():
            from . import a
            from .a import f
            return a.f(), f()
    ''')
    write(r, "core/src/pam/c.py", "X = 1\n")
    write(r, "core/src/pam/d.py", "class D:\n    pass\n")
    write(r, "core/tests/test_a.py", '''
        import pam.a as aa
        from pam import a
        from pam import c
        from pam.a import f


        def test_x(monkeypatch):
            monkeypatch.setattr("pam.a.f", lambda: 1)
            assert "pam.a" == "pam.a"  # 普通字符串不改
            return aa, a, c, f
    ''')
    write(r, "core/UNITS.toml", UNITS)
    write(r, "docs/x.md", "见 core/src/pam/a.py 和 `src/pam/a.py`，不是 core/src/pam/ab.py。\n")
    write(r, "proto/events.json", '[\n  {"name": "e", "const": null, "files": ["core/src/pam/a.py", "core/src/pam/b.py"], "push": true},\n]\n')
    subprocess.run(["git", "init", "-q"], cwd=r, check=True)
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    subprocess.run([*GIT, "commit", "-qm", "init"], cwd=r, check=True)
    return r


def run(repo: Path, *args: str, tool: Path = TOOL) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(tool), *args, "--root", str(repo)], capture_output=True, text=True)


def tree(repo: Path) -> dict[str, str]:
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=repo, capture_output=True, check=True).stdout
    return {p: (repo / p).read_text(encoding="utf-8") for p in out.decode().split("\0") if p and (repo / p).is_file()}


def test_shim_mode_same_object_and_old_string_patch(repo: Path):
    r = run(repo, "pam.a", "pam.sub.a", "--shim", "--apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (repo / "core/src/pam/sub/a.py").is_file() and (repo / "core/src/pam/sub/__init__.py").is_file()
    shim = (repo / "core/src/pam/a.py").read_text(encoding="utf-8")
    assert [ln for ln in shim.splitlines() if ln and not ln.startswith("#")] == ["import importlib, sys", 'sys.modules[__name__] = importlib.import_module("pam.sub.a")']
    assert (repo / "ops/ci/shims.txt").read_text(encoding="utf-8") == "a sub.a\n"
    probe = ("import pam.a, pam.sub.a\nfrom unittest import mock\nfrom pam import a\n"
             "assert pam.a is pam.sub.a and a is pam.sub.a\n"
             "with mock.patch('pam.a.f', lambda: 42):\n    assert pam.sub.a.f() == 42\nprint('ok')")
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, env={"PYTHONPATH": str(repo / "core/src"), "PATH": "/usr/bin:/bin"})
    assert out.stdout.strip() == "ok", out.stdout + out.stderr
    # 垫片模式不改别的文件
    assert "pam.a" in (repo / "core/tests/test_a.py").read_text(encoding="utf-8")
    assert "core/src/pam/a.py" in (repo / "docs/x.md").read_text(encoding="utf-8")


def test_relative_imports_follow_new_depth(repo: Path):
    assert run(repo, "a", "sub.a", "--apply").returncode == 0
    moved = (repo / "core/src/pam/sub/a.py").read_text(encoding="utf-8")
    assert "from .. import c" in moved and "from ..b import B" in moved and "from ..d import D" in moved
    b = (repo / "core/src/pam/b.py").read_text(encoding="utf-8")
    assert "from .sub import a" in b and "from .sub.a import f" in b and "    from .sub" in b
    assert not (repo / "core/src/pam/a.py").exists()                        # 默认不留垫片
    t = (repo / "core/tests/test_a.py").read_text(encoding="utf-8")
    assert "import pam.sub.a as aa" in t and "from pam.sub import a" in t and "from pam import c" in t and "from pam.sub.a import f" in t
    assert 'monkeypatch.setattr("pam.sub.a.f"' in t and '"pam.a" == "pam.a"' in t


def test_paths_registry_and_events(repo: Path):
    common = repo / "common.toml"
    common.write_text('json_sorted = ["proto/events.json"]\n', encoding="utf-8")
    assert run(repo, "a", "sub.a", "--apply", "--common", str(common)).returncode == 0
    md = (repo / "docs/x.md").read_text(encoding="utf-8")
    assert "core/src/pam/sub/a.py" in md and "`src/pam/sub/a.py`" in md and "core/src/pam/ab.py" in md
    units = (repo / "core/UNITS.toml").read_text(encoding="utf-8")
    assert '"sub", "sub.a", "d"' in units                                    # 新包 sub 和 sub.a 登记在 a 原来的单元里
    ev = json.loads((repo / "proto/events.json").read_text(encoding="utf-8").replace("},\n]", "}\n]"))
    assert ev[0]["files"] == sorted(ev[0]["files"]) == ["core/src/pam/b.py", "core/src/pam/sub/a.py"]


def test_idempotent_and_reverse_restores_everything(repo: Path):
    before = tree(repo)
    assert run(repo, "a", "sub.a", "--apply").returncode == 0
    moved = tree(repo)
    assert moved != before
    again = run(repo, "a", "sub.a", "--check")
    assert again.returncode == 0, again.stdout          # 再跑零改动
    assert run(repo, "a", "sub.a", "--apply").returncode == 0 and tree(repo) == moved
    # 反向：映射表反过来用，工作区回到搬家之前
    assert run(repo, "sub.a", "a", "--apply").returncode == 0
    assert tree(repo) == before


def test_stale_old_import_from_late_branch_is_fixed_on_rerun(repo: Path):
    assert run(repo, "a", "sub.a", "--apply").returncode == 0
    write(repo, "core/src/pam/late.py", "from .a import f\nfrom pam.a import f as g\nimport pam.a as aa\n")   # 在途分支晚到的旧写法
    assert run(repo, "a", "sub.a", "--check").returncode == 1
    assert run(repo, "a", "sub.a", "--apply").returncode == 0
    assert (repo / "core/src/pam/late.py").read_text(encoding="utf-8") == "from .sub.a import f\nfrom pam.sub.a import f as g\nimport pam.sub.a as aa\n"
    assert run(repo, "a", "sub.a", "--check").returncode == 0


def test_refuses_file_path_usage_and_leaves_nothing_changed(repo: Path):
    write(repo, "core/src/pam/a.py", "from pathlib import Path\nP = Path(__file__).parent / 'x'\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    before = tree(repo)
    r = run(repo, "a", "sub.a", "--apply")
    assert r.returncode == 2 and "__file__" in r.stdout
    assert tree(repo) == before and not (repo / "core/src/pam/sub").exists()


def test_refuses_existing_target_and_plain_import(repo: Path):
    write(repo, "core/src/pam/sub/a.py", "Y = 2\n")
    write(repo, "core/src/pam/sub/__init__.py", "")
    before = tree(repo)
    r = run(repo, "a", "sub.a", "--apply")
    assert r.returncode == 2 and "同时存在" in r.stdout and tree(repo) == before
    (repo / "core/src/pam/sub/a.py").unlink()
    write(repo, "core/tests/test_plain.py", "import pam.a\nprint(pam.a.f)\n")        # 没有 as：搬了以后 pam.a.f 会断
    r = run(repo, "a", "sub.a", "--apply")
    assert r.returncode == 2 and "没有 as" in r.stdout


def test_two_old_modules_to_one_new_is_refused(repo: Path):
    r = run(repo, "a", "sub.x", "c", "sub.x", "--apply")
    assert r.returncode == 2 and "都映射到" in r.stdout


def test_m_entrypoint_needs_no_shim_and_all_references_change(repo: Path):
    write(repo, "core/src/pam/m1.py", "def main():\n    pass\n\n\nif __name__ == '__main__':\n    main()\n")
    write(repo, "ops/run.sh", "python -m pam.m1 --help\npython -m pam.m10 x\n")
    write(repo, "core/src/pam/spawn.py", "ARGS = ['python', '-m', 'pam.m1']\nTXT = 'run: python -m pam.m1'\n")
    write(repo, "docs/howto.md", "`python3 -m pam.m1`\n")
    write(repo, "ops/ci/m_entrypoints.txt", "pam.m1 → pam.sub.m1 → X99\npam.cli → pam.cli（不搬） → X17\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    r = run(repo, "m1", "sub.m1", "--shim", "--apply")
    assert r.returncode == 2 and "-m" in r.stdout and not (repo / "core/src/pam/sub").exists()      # 带 --shim 拒绝
    r = run(repo, "m1", "sub.m1", "--apply")
    assert r.returncode == 0, r.stdout
    assert not (repo / "core/src/pam/m1.py").exists()                                              # 旧位置不留文件
    assert (repo / "ops/run.sh").read_text(encoding="utf-8") == "python -m pam.sub.m1 --help\npython -m pam.m10 x\n"
    spawn = (repo / "core/src/pam/spawn.py").read_text(encoding="utf-8")
    assert "'-m', 'pam.sub.m1'" in spawn and "python -m pam.sub.m1'" in spawn
    assert "`python3 -m pam.sub.m1`" in (repo / "docs/howto.md").read_text(encoding="utf-8")


def test_main_block_module_also_refused_with_shim(repo: Path):
    write(repo, "core/src/pam/m2.py", "if __name__ == '__main__':\n    print(1)\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    r = run(repo, "m2", "sub.m2", "--shim", "--apply")
    assert r.returncode == 2 and "__main__" in r.stdout


def test_get_logger_name_is_pinned_when_moving(repo: Path):
    write(repo, "core/src/pam/d.py", "import logging\n\nlog = logging.getLogger(__name__)\n")
    assert run(repo, "d", "sub.d", "--apply").returncode == 0
    result = subprocess.run([sys.executable, "-c", "from pam.sub.d import log; assert log.name == 'pam.d'"],
                            cwd=repo / "core/src", capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_mixed_from_import_is_split_by_target(repo: Path):
    write(repo, "core/tests/test_mix.py", "from pam import a, c\nfrom pam import (\n    a as aa2,\n    c as cc,\n)\n")
    assert run(repo, "a", "sub.a", "--apply").returncode == 0
    assert (repo / "core/tests/test_mix.py").read_text(encoding="utf-8") == "from pam.sub import a\nfrom pam import c\nfrom pam.sub import a as aa2\nfrom pam import c as cc\n"


def test_bare_file_tables_only_in_listed_files(repo: Path):
    write(repo, "core/tests/test_tbl.py", 'FILES = {"a.py": "x", "b.py": "y"}\n')
    write(repo, "core/tests/test_sample.py", 'SAMPLE = "app/a.py"\n')
    common = repo / "common.toml"
    common.write_text('bare_files = ["core/tests/test_tbl.py"]\nbare_ignore = ["core/tests/test_sample.py"]\n', encoding="utf-8")
    r = run(repo, "a", "sub.a", "--apply", "--common", str(common))
    assert r.returncode == 0, r.stdout
    assert (repo / "core/tests/test_tbl.py").read_text(encoding="utf-8") == 'FILES = {"sub/a.py": "x", "b.py": "y"}\n'
    assert (repo / "core/tests/test_sample.py").read_text(encoding="utf-8") == 'SAMPLE = "app/a.py"\n'
    assert run(repo, "a", "sub.a", "--check", "--common", str(common)).returncode == 0       # 重跑不会再改成 sub/sub/a.py


def test_unlisted_bare_reference_is_reported(repo: Path):
    write(repo, "core/tests/test_tbl.py", 'FILES = {"a.py": "x"}\n')
    r = run(repo, "a", "sub.a")
    assert "疑似按文件名引用 a.py" in r.stdout


def test_move_all_uses_map_dir_and_reverse(repo: Path):
    write(repo, "ops/ci/move_map/U9.toml", '[map]\na = "sub.a"\n')
    all_py = ROOT / "ops/ci/move_all.py"
    before = tree(repo)
    r = subprocess.run([sys.executable, str(all_py), "--apply", "--root", str(repo)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (repo / "core/src/pam/sub/a.py").is_file()
    assert subprocess.run([sys.executable, str(all_py), "--check", "--root", str(repo)], capture_output=True).returncode == 0
    r = subprocess.run([sys.executable, str(all_py), "--reverse", "--apply", "--root", str(repo)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    after = tree(repo)
    after.pop("ops/ci/move_map/U9.toml", None)
    before.pop("ops/ci/move_map/U9.toml", None)
    assert after == before and not (repo / "core/src/pam/sub").exists()


def test_run_artifacts_with_old_paths_are_not_rewritten_and_do_not_break_convergence(repo: Path):
    (repo / "ops/ci/move_map").mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "ops/ci/move_map/_common.toml", repo / "ops/ci/move_map/_common.toml")
    log = '{"trace": "File core/src/pam/a.py line 3, import pam.a"}\n'
    write(repo, "e2e/lab/out/fail-X-0.log.json", log)
    write(repo, "ops/ci/move_map/U9.toml", '[map]\na = "sub.a"\n')
    all_py = ROOT / "ops/ci/move_all.py"
    r = subprocess.run([sys.executable, str(all_py), "--apply", "--root", str(repo)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (repo / "core/src/pam/sub/a.py").is_file() and (repo / "docs/x.md").read_text(encoding="utf-8").count("sub/a.py") >= 1
    assert (repo / "e2e/lab/out/fail-X-0.log.json").read_text(encoding="utf-8") == log
    write(repo, "e2e/lab/out/fail-X-1.log.json", log)                       # 搬完之后又新增一份带旧路径的运行日志
    assert subprocess.run([sys.executable, str(all_py), "--check", "--root", str(repo)], capture_output=True).returncode == 0


def test_name_table_rewrites_importlib_names_and_is_idempotent():
    """rpc.py 的 DOMAINS 这种按模块名装载的表：旧名改新名，重跑不再改。"""
    sys.path.insert(0, str(ROOT / "ops/ci"))
    try:
        import move_module as mm
    finally:
        sys.path.pop(0)
    r = mm.Rules({"passphrase": "identity.passphrase", "browser.rpc": "web.rpc"})
    src = '("a", ""), ("passphrase", ""), ("browser.rpc", "bg"), ("passphrase2", "")'
    out = mm.name_table(src, r)
    assert out == '("a", ""), ("identity.passphrase", ""), ("web.rpc", "bg"), ("passphrase2", "")'
    assert mm.name_table(out, r) == out
