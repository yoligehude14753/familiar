# 不稳名单（ops/release/tools/known_flaky.txt）的闸门：名单是唯一来源，发版的整批检查允许「失败的用例都在名单里」，所以名单必须短、每条有交代、不留死条目。
# 这几条是确定性检查（不跑被列出的用例，只读文件和测试源码）：
#   1. 每条用例行的紧邻上方有一行注释，格式「# 原因：…；负责人：…」（已查明根因、还没修）或「# 现象：…；负责人：…」（查不出：什么情况下挂、查过什么、排除了什么）；
#   2. 每条 id 在测试树里真实存在（改名 / 删用例后不留死条目）；
#   3. 条数不超过文件头写着的上限，文件头的上限不超过本文件的 MAX_ENTRIES；修好一条删一行，同时把两处上限改小——只许改小，别的包「不许新增不稳条目」就靠这里拦。
# 跑：cd core && uv run pytest tests/test_known_flaky.py
from __future__ import annotations

import ast
import re
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
FLAKY = CORE.parent / "ops" / "release" / "tools" / "known_flaky.txt"
MAX_ENTRIES = 1  # 只许改小（本包合并时名单的条数）
NOTE = re.compile(r"^#\s*(原因|现象)[：:]\s*(?P<body>.+?)[；;]\s*负责人[：:]\s*(?P<owner>\S.*)$")
CAP = re.compile(r"^#\s*条数上限[：:]\s*(\d+)")


def _lines() -> list[str]:
    return FLAKY.read_text(encoding="utf-8").splitlines()


def _entries() -> list[tuple[int, str]]:
    """(行号 0 起, 用例 id)：非空且不以 # 开头的行就是一条用例（full_pytest.sh 就是这么读的）。"""
    return [(i, ln.strip()) for i, ln in enumerate(_lines()) if ln.strip() and not ln.startswith("#")]


def test_every_entry_has_a_reason_or_symptom_and_an_owner_right_above():
    lines, bad = _lines(), []
    for i, case in _entries():
        above = lines[i - 1] if i else ""
        m = NOTE.match(above)
        if not m or len(m.group("body").strip()) < 8:
            bad.append(f"{case}：紧邻上方要有「# 原因：…；负责人：…」或「# 现象：…；负责人：…」，现在是 {above!r}")
    assert not bad, "\n".join(bad)


def test_every_entry_is_a_real_test_in_the_tree():
    dead = []
    for _, case in _entries():
        path, _, name = case.partition("::")
        f = CORE / path
        if not f.is_file():
            dead.append(f"{case}：没有文件 {path}")
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        want = name.split("::")
        scope = tree.body
        for part in want:
            hit = next((n for n in scope if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == part), None)
            if hit is None:
                dead.append(f"{case}：{path} 里没有 {part}")
                break
            scope = hit.body
    assert not dead, "\n".join(dead)


def test_entry_count_is_within_the_cap_and_the_cap_only_shrinks():
    caps = [int(m.group(1)) for ln in _lines() if (m := CAP.match(ln))]
    assert len(caps) == 1, "文件头要写且只写一行「# 条数上限：N」"
    n = len(_entries())
    assert n <= caps[0] <= MAX_ENTRIES, f"名单 {n} 条，文件头上限 {caps[0]}，本文件 MAX_ENTRIES {MAX_ENTRIES}：只许改小，不许新增不稳条目"
    assert len({c for _, c in _entries()}) == n, "有重复的条目"
