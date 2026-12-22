# 吞错棘轮：验证新增失败、只减更新、例外仅 helper 自身，以及真实树基线。
# 用法：UV_OFFLINE=1 uv run pytest tests/test_ratchet_swallow.py -q。
# 只用标准库和 pytest，不运行产品服务。
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# 吞错棘轮（ops/ci/ratchet_swallow.py）不进开源仓：被测对象缺席时整模块跳过。
if not (ROOT / "ops" / "ci" / "ratchet_swallow.py").is_file():
    pytest.skip("ops/ci 吞错棘轮不在开源仓（私有覆盖层注入）", allow_module_level=True)

spec = importlib.util.spec_from_file_location("ratchet_swallow", ROOT / "ops/ci/ratchet_swallow.py")
ratchet = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ratchet)


def test_broad_empty_returns_and_conditional_raise_are_counted():
    source = '''
def f():
    try:
        work()
    except (ValueError, Exception):
        if condition:
            raise
        return None
'''
    counts = ratchet.python_counts(source)
    assert counts["swallow_broad"] == counts["swallow_return_empty"] == 1
    assert ratchet.python_counts(source.replace("        if condition:\n            raise\n        return None", "        raise"))["swallow_broad"] == 0


def test_only_best_effort_definition_in_outcome_is_exempt():
    source = '''
def best_effort():
    try:
        yield
    except Exception:
        log()
def other():
    try:
        work()
    except Exception:
        return False
'''
    assert ratchet.python_counts(source, outcome=True)["swallow_broad"] == 1
    assert ratchet.python_counts(source)["swallow_broad"] == 2


def test_kotlin_shellclip_else_is_counted():
    assert ratchet.result_else('when (result) { ShellClip.NOT_SENT -> fail(); else -> { enter() } }') == 1
    assert ratchet.result_else('when (result) { other -> fail(); else -> done() }') == 0


def test_increase_cannot_be_baselined_and_update_preserves_other_items(tmp_path):
    p = tmp_path / "core/src/pam/test.py"
    p.parent.mkdir(parents=True)
    p.write_text("try:\n    work()\nexcept Exception:\n    pass\n", encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({"items": {"existing": {"value": 7}}}), encoding="utf-8")
    args = ["--root", str(tmp_path), "--baseline", str(baseline)]
    assert ratchet.main(args + ["--init"]) == 0
    p.write_text(p.read_text() * 2, encoding="utf-8")
    assert ratchet.main(args) == ratchet.main(args + ["--update"]) == 1
    p.write_text("", encoding="utf-8")
    assert ratchet.main(args + ["--update"]) == 0
    saved = json.loads(baseline.read_text())
    assert saved["swallow"]["swallow_broad"] == 0 and saved["items"]["existing"]["value"] == 7
    assert ratchet.main(args + ["--init"]) == 1


def test_actual_source_tree_does_not_grow():
    assert ratchet.main([]) == 0
