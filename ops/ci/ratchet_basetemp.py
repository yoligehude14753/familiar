#!/usr/bin/env python3
"""daheng 上跑 pytest 的入口必须自己指定 --basetemp 并在退出时清掉（基线 0）。
背景：11-20 盘点，daheng 根分区每天净增约 95 GB，几乎全是 pytest 默认 basetemp（/tmp/pytest-of-ai）和手工 --basetemp 的残留，每跑一次全量 15–17 GB 没人清。
规则：ops/release/ 下凡是出现 `-m pytest` 的脚本（会被同步到 daheng 或在 daheng 上执行的测试入口），必须同时有
  1. `--basetemp`（落在 /tmp/pamt-* 或 /tmp/pt-* 白名单前缀下）；
  2. `trap 'pamt_finish …' EXIT`（规范副本 ops/lib/basetemp_guard.sh，内联进脚本）。
新增 daheng 测试入口要么照做，要么不要用 `-m pytest`。用法：ratchet_basetemp.py [--root DIR]；有违规非零退出。"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SKIP = re.compile(r"\.bak|/backup/|/node_modules/")


def violations(root: Path) -> list[str]:
    out = []
    for f in sorted((root / "ops" / "release").rglob("*.sh")):
        if SKIP.search(str(f)):
            continue
        text = f.read_text("utf-8", "replace")
        code = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
        if not any("-m pytest" in ln for ln in code):
            continue
        rel = f.relative_to(root)
        if not any("--basetemp" in ln for ln in code):
            out.append(f"{rel}: 跑 pytest 没指定 --basetemp（会在 /tmp/pytest-of-<user> 留 15–17 GB）")
        if not re.search(r"trap 'pamt_finish [^']*' EXIT", text):
            out.append(f"{rel}: 没有 trap 'pamt_finish …' EXIT（跑完不清 basetemp）")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    bad = violations(Path(ap.parse_args().root))
    for b in bad:
        print(b, file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
