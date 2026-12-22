#!/usr/bin/env python3
# 用法：cl0393.py <CHANGELOG.md> <条目文字>：追加到首个 [Unreleased] 节末尾（[0.3.9.2] 节之前）
import sys
p, line = sys.argv[1], sys.argv[2].strip()
s = open(p, encoding="utf-8").read()
mark = "\n## [0.3.9.2] - 2026-11-10\n"
i = s.index(mark)
head = s[:i].rstrip("\n") + "\n"
open(p, "w", encoding="utf-8").write(head + "- " + line.removeprefix("- ") + "\n" + s[i:])
