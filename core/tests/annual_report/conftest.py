"""让 `core/tests/annual_report` 里的 `tests.annual_report.*` 绝对导入在仓库根目录直接 pytest 时可用。"""
from __future__ import annotations

import sys
from pathlib import Path

CORE_DIR = str(Path(__file__).resolve().parents[2])
if CORE_DIR not in sys.path:
    sys.path.insert(0, CORE_DIR)
