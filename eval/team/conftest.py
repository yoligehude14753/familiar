"""pytest 局部配置：让 `import assertions` / `import run_case` 在 eval/team 下可用，并把故意写坏的夹具排除在收集之外。

只用标准库；不改变仓库其它任何测试行为。

为什么要有 collect_ignore_glob：
  cases/<case>/{project,expected}/ 下面是「被测项目的快照」，里面的 `tests/test_parser.py` 等文件是
  **故意写坏 / 故意缺依赖** 的夹具（例如 `from src.parser import …` 而 sys.path 里没有那个 src），
  它们是 Golden Case 的输入数据，不是本仓库的测试。不加忽略规则时 `pytest eval/team` 会递归收进来，
  报 12 个 collection error（ModuleNotFoundError: No module named 'src'），把真正的门禁淹掉。
  本目录真正要跑的只有 test_team_golden.py（用例见 cases/*/case.json）。
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# 夹具快照（含各版本 snapshot 目录）不参与收集：cases/*/project/** 与 cases/*/expected/**
collect_ignore_glob = [
    "cases/*/project/**",
    "cases/*/expected/**",
]
