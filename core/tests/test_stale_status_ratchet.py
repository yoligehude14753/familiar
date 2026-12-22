# 旧状态词静默失效棘轮（ops/ci/ratchet_stale_status.py）的用例：真实代码树命中数为 0；每条规则在小样本里能抓到、该放过的放过。
# 起因：M44 把状态词收敛成 13 个后，stop_report.py 还在拿 pending_approval 判断，判断永远不成立却不报错（M59 发现）。
from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ops/ci/ratchet_stale_status.py"


def _load():
    spec = importlib.util.spec_from_file_location("ratchet_stale_status", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# 旧状态词棘轮（ops/ci/ratchet_stale_status.py）不进开源仓：被测对象缺席时整模块跳过。
if not SCRIPT.is_file():
    pytest.skip("ops/ci 旧状态词棘轮不在开源仓（私有覆盖层注入）", allow_module_level=True)

rs = _load()


@pytest.fixture
def tree(tmp_path):
    """最小仓库：真实的 jobs/vocab.py + 空的 core/src/pam。"""
    d = tmp_path / "core/src/pam/jobs"
    d.mkdir(parents=True)
    shutil.copy(ROOT / "core/src/pam/jobs/vocab.py", d / "vocab.py")
    return tmp_path


def put(root: Path, rel: str, text: str) -> None:
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")


def hits(root: Path) -> list[tuple[str, int, str]]:
    return rs.scan(root)


def test_real_tree_has_no_stale_status_comparisons():
    found = rs.scan(ROOT)
    assert not found, "还有拿旧状态词比较的地方（改成统一词 + reason_code；确属转换前的内部结局词才写 stale-status-ok: 原因）：\n" + "\n".join(
        f"{f}:{ln} {why}" for f, ln, why in found)


def test_baseline_is_zero():
    import json

    assert json.loads((ROOT / "ops/ci/stale_status_baseline.json").read_text(encoding="utf-8"))["total"] == 0


def test_p1_flags_old_word_on_value_read_from_status_table(tree):
    put(tree, "core/src/pam/a.py", '''
def f(db):
    r = db.one("SELECT status FROM task_runs WHERE job_id=?", (1,))
    if r["status"] == "timeout":
        return 1
    for x in db.all("SELECT status FROM subagents"):
        if x.get("status") in ("lost", "failed"):
            return 2
    st = r["status"]
    return st != "nothing_to_do"
''')
    found = hits(tree)
    assert sorted(ln for _, ln, _ in found) == [4, 7, 10], found


def test_p1_old_words_are_per_table(tree):
    """timeout 是 task_runs 的旧词，不是 wf_runs 的：同一个词在别的表上不算。"""
    put(tree, "core/src/pam/a.py", '''
def f(db):
    r = db.one("SELECT status FROM wf_runs WHERE run_id=?", (1,))
    return r["status"] == "timeout"
''')
    assert hits(tree) == []


def test_p1_new_words_and_other_tables_are_fine(tree):
    put(tree, "core/src/pam/a.py", '''
def f(db):
    r = db.one("SELECT status, reason_code FROM task_runs WHERE job_id=?", (1,))
    ok = r["status"] == "failed" and r["reason_code"] == "timeout"
    a = db.one("SELECT status FROM approvals WHERE approval_id=?", (1,))
    return ok or a["status"] == "pending"  # approvals 不是运行状态表，pending 是它自己的词
''')
    assert hits(tree) == []


def test_p1_column_value_is_not_a_row(tree):
    """从运行行里取出来的别的列（如 approval_id）再去查别的表，不把污点带过去。"""
    put(tree, "core/src/pam/a.py", '''
def f(db):
    row = db.one("SELECT * FROM wf_runs WHERE run_id=?", (1,))
    a = db.one("SELECT status FROM approvals WHERE approval_id=?", (row["approval_id"],))
    return a["status"] == "pending"
''')
    assert hits(tree) == []


def test_internal_outcome_word_before_convert_is_not_a_row_value(tree):
    """落库前的内部结局词（tasks._finish 的 status 参数）不是从表里读出来的，不算。"""
    put(tree, "core/src/pam/a.py", '''
def finish(status):
    return status == "timeout"
''')
    assert hits(tree) == []


def test_marker_exempts_with_reason(tree):
    put(tree, "core/src/pam/a.py", '''
def f(db):
    r = db.one("SELECT status FROM task_runs WHERE job_id=?", (1,))
    return r["status"] == "timeout"  # stale-status-ok: 对端旧版本还会回这个词
def g(db):
    r = db.one("SELECT status FROM task_runs WHERE job_id=?", (1,))
    # stale-status-ok: 迁移前读一次
    return r["status"] == "timeout"
''')
    assert hits(tree) == []


def test_migration_vocab_and_deferred_modules_are_skipped(tree):
    bad = '''
def _migrate(db):
    r = db.one("SELECT status FROM task_runs")
    return r["status"] == "timeout"
'''
    put(tree, "core/src/pam/a.py", bad)
    put(tree, "core/src/pam/bots/b.py", bad.replace("_migrate", "g"))
    put(tree, "core/src/pam/comm.py", bad.replace("_migrate", "g"))
    put(tree, "core/src/pam/store/db.py", bad.replace("_migrate", "g"))
    assert hits(tree) == []


def test_p2_retired_literal_anywhere(tree):
    put(tree, "core/src/pam/a.py", '''
"""pending_approval 出现在文档里不算（整串等于才算）。"""
def f(res):
    if res.get("status") == "pending_approval":
        return {"pending_approval": 1}
    return "workflow says pending_approval later"
''')
    found = hits(tree)
    assert sorted(ln for _, ln, _ in found) == [4, 5], found


def test_p3_client_compares(tree):
    put(tree, "web/src/lib/a.ts", "if (run.status === 'lost') return 1\nif (r.reason === 'timeout') return 2\nif (x.status === 'failed' && r.reason_code === 'timeout') return 3\n")
    put(tree, "android/app/src/main/java/dev/yoli/pam/A.kt", 'val a = if (s.status == "nothing_to_do") 1 else 0\nval b = s == "failed" && reason == "timeout"\nval c = state in setOf("quiet", "x")\n')
    put(tree, "macos/Sources/PamMac/A.swift", 'if row.state == "killed" { }\nif status == "pending_approval" { }\n')
    found = sorted((f, ln) for f, ln, _ in hits(tree))
    assert found == [("android/app/src/main/java/dev/yoli/pam/A.kt", 1), ("android/app/src/main/java/dev/yoli/pam/A.kt", 3),
                     ("macos/Sources/PamMac/A.swift", 1), ("macos/Sources/PamMac/A.swift", 2), ("web/src/lib/a.ts", 1)], found


def test_cli_exit_code_follows_baseline(tree, capsys):
    put(tree, "core/src/pam/a.py", 'def f(r):\n    return r.get("status") == "pending_approval"\n')
    base = tree / "b.json"
    base.write_text('{"total": 0}', encoding="utf-8")
    assert rs.main(["--root", str(tree), "--baseline", str(base)]) == 1
    base.write_text('{"total": 1}', encoding="utf-8")
    assert rs.main(["--root", str(tree), "--baseline", str(base)]) == 0


def test_vocab_extras_name_known_words():
    from pam.jobs import vocab

    assert set(vocab.RETIRED_ANYWHERE.values()) <= vocab.WORDS
    assert set(vocab.CLIENT_OLD) <= {w for _, w in vocab.OLD_TO_NEW}
    for table, words in vocab.OLD_EXTRA.items():
        assert table in vocab.TABLES and not (words & vocab.WORDS)
