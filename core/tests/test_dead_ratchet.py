# 死代码与过渡标记棘轮（ops/ci/check_dead.py，基线 ops/ci/dead_baseline.json）：
# 五项检查（零引用定义 / 零引用提示词 / 死表 / 死环境变量 / 过渡标记）只许变少；豁免必须带类别和理由；
# 最后一条对真实代码树跑一遍，让检查在 pytest 流程里就生效。
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# 棘轮本体（ops/ci/check_dead.py + 基线）不进开源仓；这里的每条用例都在施加到它身上，缺席即整模块跳过。
if not (ROOT / "ops" / "ci" / "check_dead.py").is_file():
    pytest.skip("ops/ci 死代码棘轮不在开源仓（私有覆盖层注入）", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("check_dead", ROOT / "ops/ci/check_dead.py")
check_dead = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_dead)


def make_tree(tmp_path: Path, mod_src: str = "def used():\n    return 1\n") -> Path:
    pkg = tmp_path / "core/src/pam"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "mod.py").write_text(mod_src)
    tests = tmp_path / "core/tests"
    tests.mkdir(parents=True)
    (tests / "test_mod.py").write_text("from pam.mod import used\n\n\ndef test_x():\n    assert used() == 1\n")
    return tmp_path


def run(root: Path, capsys, *args: str) -> tuple[int, str]:
    capsys.readouterr()
    code = check_dead.main(["--root", str(root), "--baseline", str(root / "baseline.json"), *args])
    return code, capsys.readouterr().out


def baseline(root: Path) -> dict:
    return json.loads((root / "baseline.json").read_text(encoding="utf-8"))


def set_baseline(root: Path, **over) -> None:
    base = {"defs": [], "prompts": [], "tables": [], "env": [], "legacy": {"count": 0, "per_file": {}},
            "pending_m60": {"count": 0, "per_file": {}}, "allow": []}
    base.update(over)
    (root / "baseline.json").write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")


def test_zero_ref_function_is_reported(tmp_path, capsys):
    root = make_tree(tmp_path)
    assert run(root, capsys, "--update")[0] == 0
    assert run(root, capsys)[0] == 0
    (root / "core/src/pam/mod.py").write_text("def used():\n    return 1\n\n\ndef orphan_helper():\n    return 2\n")
    code, out = run(root, capsys)
    assert code == 1
    assert "pam.mod:orphan_helper" in out


def test_reference_from_ops_script_keeps_definition_alive(tmp_path, capsys):
    root = make_tree(tmp_path, "def used():\n    return 1\n\n\ndef only_for_ops():\n    return 2\n")
    assert run(root, capsys, "--update")[0] == 0
    assert "pam.mod:only_for_ops" in baseline(root)["defs"]
    (root / "ops").mkdir()
    (root / "ops/tool.py").write_text("from pam.mod import only_for_ops\nonly_for_ops()\n")
    code, _ = run(root, capsys, "--update")
    assert code == 0
    assert "pam.mod:only_for_ops" not in baseline(root)["defs"]


def test_getattr_dispatched_function_needs_allow_with_reason(tmp_path, capsys):
    src = "def used():\n    return getattr(object(), 't_' + 'x', 1)\n\n\ndef t_dispatch():\n    return 2\n"
    root = make_tree(tmp_path, src)
    set_baseline(root)
    assert run(root, capsys)[0] == 1  # 没豁免：报 t_dispatch
    entry = {"check": "defs", "name": "pam.mod:t_dispatch", "category": "dynamic", "reason": "mod.py 经 getattr 按 t_ 前缀分发"}
    set_baseline(root, allow=[entry])
    assert run(root, capsys)[0] == 0
    for bad in ({**entry, "reason": ""}, {**entry, "reason": "  "}, {k: v for k, v in entry.items() if k != "reason"},
                {k: v for k, v in entry.items() if k != "category"}, {**entry, "category": "misc"}):
        set_baseline(root, allow=[bad])
        code, out = run(root, capsys)
        assert code == 2, out
        assert "allow" in out


def test_update_refreshes_when_fewer_and_refuses_when_more(tmp_path, capsys):
    root = make_tree(tmp_path)
    set_baseline(root, defs=["pam.mod:already_deleted"], env=["PAM_GONE"])
    code, _ = run(root, capsys, "--update")
    assert code == 0
    assert baseline(root)["defs"] == [] and baseline(root)["env"] == []
    before = (root / "baseline.json").read_text(encoding="utf-8")
    (root / "core/src/pam/mod.py").write_text("def used():\n    return 1\n\n\ndef orphan_helper():\n    return 2\n")
    code, out = run(root, capsys, "--update")
    assert code == 1
    assert "拒绝" in out
    assert (root / "baseline.json").read_text(encoding="utf-8") == before


def test_new_transition_marker_fails_and_oscompat_is_not_counted(tmp_path, capsys):
    root = make_tree(tmp_path, "from pam import oscompat  # oscompat\n\n\ndef used():\n    return 1\n")
    assert run(root, capsys, "--update")[0] == 0
    assert baseline(root)["legacy"]["count"] == 0
    (root / "core/src/pam/mod.py").write_text("def used():\n    return 1  # 兼容旧版本的写法\n")
    code, out = run(root, capsys)
    assert code == 1
    assert "mod.py:2" in out
    assert run(root, capsys, "--update")[0] == 1
    # 减少是允许的，--update 把基线降下来
    set_baseline(root, legacy={"count": 5, "per_file": {"core/src/pam/mod.py": 5}})
    assert run(root, capsys)[0] == 0
    assert run(root, capsys, "--update")[0] == 0
    assert baseline(root)["legacy"]["count"] == 1


def test_m60_marker_is_counted_separately(tmp_path, capsys):
    root = make_tree(tmp_path)
    set_baseline(root)
    (root / "core/src/pam/mod.py").write_text("def used():\n    return 1  # 旧判断，待删(M60)\n")
    code, out = run(root, capsys)
    assert code == 1 and "待删(M60)" in out
    set_baseline(root, pending_m60={"count": 1, "per_file": {"core/src/pam/mod.py": 1}})
    code, out = run(root, capsys)
    assert code == 0, out
    # 固定写法不进普通计数
    assert check_dead.count(check_dead.scan_legacy(check_dead.Repo(root))[0]) == 0


def test_prompts_tables_env_checks(tmp_path, capsys):
    root = make_tree(tmp_path, 'import os\n\n\ndef used():\n    return os.environ.get("PAM_READ_ME")\n')
    pkg = root / "core/src/pam"
    (pkg / "prompts/blocks").mkdir(parents=True)
    (pkg / "prompts/blocks/a.md").write_text("x")
    (pkg / "prompts/blocks/b.md").write_text("y")
    (pkg / "prompts/REGISTRY.toml").write_text(
        '[[unit]]\nid = "t.a"\nkind = "prompt_block"\npath = "blocks/a.md"\n\n'
        '[[unit]]\nid = "t.b"\nkind = "prompt_block"\npath = "blocks/b.md"\n'
    )
    (pkg / "usage.py").write_text('from pam import prompts\n\n\ndef go():\n    return prompts.load("blocks/a")\n')
    (pkg / "data").mkdir()
    (pkg / "data/config_table.json").write_text(json.dumps({
        "groups": [{"id": "g", "vars": [{"name": "PAM_READ_ME"}, {"name": "PAM_NOBODY_READS"}]}],
        "internal": [{"id": "i", "names": ["PAM_ALSO_UNREAD"]}],
    }))
    (pkg / "store").mkdir()
    (pkg / "store/db.py").write_text(
        'SCHEMA = """\nCREATE TABLE IF NOT EXISTS live_t (id INTEGER);\nCREATE TABLE IF NOT EXISTS dead_t (id INTEGER);\n"""\n'
        'MIGRATIONS = {"dead_t": {"c": "TEXT"}}\n\n\ndef q(c):\n    return c.execute("SELECT id FROM live_t")\n'
    )
    cur = check_dead.scan_all(check_dead.Repo(root))
    assert set(cur["prompts"]) == {"t.b"}
    assert set(cur["tables"]) == {"dead_t"}
    assert set(cur["env"]) == {"PAM_NOBODY_READS", "PAM_ALSO_UNREAD"}
    assert run(root, capsys, "--update")[0] == 0
    (pkg / "prompts/blocks/gamma_block.md").write_text("z")
    with (pkg / "prompts/REGISTRY.toml").open("a") as f:
        f.write('\n[[unit]]\nid = "t.c"\nkind = "pipeline_prompt"\npath = "blocks/gamma_block.md"\n')
    code, out = run(root, capsys)
    assert code == 1 and "t.c" in out


def test_real_tree_passes_against_baseline(capsys):
    code = check_dead.main([])
    out = capsys.readouterr().out
    assert code == 0, out
