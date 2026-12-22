"""daheng 测试入口 basetemp 棘轮（ops/ci/ratchet_basetemp.py）：仓库当前 0 违规；缺 --basetemp 或缺 trap 清理都能抓到。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
# daheng 测试入口的 basetemp 棘轮（ops/ci/ratchet_basetemp.py）不进开源仓：被测对象缺席时整模块跳过。
if not (REPO / "ops" / "ci" / "ratchet_basetemp.py").is_file():
    pytest.skip("ops/ci basetemp 棘轮不在开源仓（私有覆盖层注入）", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("ratchet_basetemp", REPO / "ops" / "ci" / "ratchet_basetemp.py")
rb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rb)


def _put(root: Path, name: str, text: str) -> None:
    p = root / "ops" / "release" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_repo_is_clean():
    assert rb.violations(REPO) == []


def test_missing_basetemp_and_missing_trap_are_caught(tmp_path):
    _put(tmp_path, "a.sh", "python -m pytest -q\n")
    _put(tmp_path, "b.sh", "python -m pytest --basetemp=/tmp/pt-1\n")
    _put(tmp_path, "c.sh", "python -m pytest --basetemp=/tmp/pt-1\ntrap 'pamt_finish \"$BT\" \"$PT_RC\"' EXIT\n")
    _put(tmp_path, "d.sh", "# python -m pytest 只是注释\necho hi\n")
    _put(tmp_path, "e.sh.bak-1", "python -m pytest\n")
    got = rb.violations(tmp_path)
    assert sum("a.sh" in v for v in got) == 2 and sum("b.sh" in v for v in got) == 1
    assert not any(x in v for v in got for x in ("c.sh", "d.sh", "e.sh"))
