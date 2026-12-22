#!/usr/bin/env python3
"""原生文案门禁：macos/Sources/PamMac 里的 L("…") 字面量，每一个都得在 en.lproj/Localizable.strings 里有英文。

背景：key 就是中文原文（Sources/PamMac/L.swift），en 包里缺一条就整句英文包里冒出中文；
更糟的是「key 有、值是中文回填」（复制粘贴时把 value 又写成了中文），肉眼扫不出来。
这个脚本离线跑，只用标准库。

检查项
  1. 缺失：Swift 里 L("…") 用到的 key 不在 en.lproj。
  2. 回填：key 在，值里还有汉字（等于没译）。
  3. 占位符：key 与值的 %@ / %d / %1$@ 个数对不上（英文版 string format 会直接崩或吃掉一个参数）。

L.swift 本身跳过：它文件头注释里就写着 L("登录已失效，请重新登录") 这种用法示例，不是真的文案。

跑法：python3 macos/scripts/check_l10n.py        （--src / --strings 可换路径，给别的包用）
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # macos/
PAIR = re.compile(r'^"((?:[^"\\]|\\.)*)"\s*=\s*"((?:[^"\\]|\\.)*)"\s*;', re.M)
CALL = re.compile(r'\bL\(\s*"((?:[^"\\]|\\.)*)"')
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
# L.swift 的注释里有用法示例，不当作真的文案
SKIP_FILES = {"L.swift", "L10n.swift"}


def swift_unescape(s: str) -> str:
    """Swift 字符串字面量 → 文字（只处理 L() 里会出现的几种转义）。"""
    out, i = [], 0
    table = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "'": "'", "0": "\0"}
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            n = s[i + 1]
            if n == "u" and i + 2 < len(s) and s[i + 2] == "{":
                j = s.index("}", i + 3)
                out.append(chr(int(s[i + 3:j], 16)))
                i = j + 1
                continue
            out.append(table.get(n, n))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def placeholders(text: str) -> list[str]:
    return sorted(re.findall(r"%(?:\d+\$)?[@dDuUxXofFeEgGsc]", text))


def read_strings(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return {k: v for k, v in PAIR.findall(text)}


def strip_comments(text: str) -> str:
    """去掉 // 与 /* */ 注释，但不动字符串字面量里的内容（文案本身常带 https://… 这种双斜杠）。"""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == "\"":
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "\"":
                    j += 1
                    break
                j += 1
            out.append(text[i:j])
            i = j
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
            continue
        out.append(c)
        i += 1
    return "".join(out)


def literals(src: Path) -> dict[str, set[str]]:
    """Swift 里所有 L("…") 的 key → 用到它的文件（只说文件名，报错好定位）。"""
    used: dict[str, set[str]] = {}
    for f in sorted(src.glob("*.swift")):
        if f.name in SKIP_FILES:
            continue
        stripped = strip_comments(f.read_text(encoding="utf-8"))
        for m in CALL.finditer(stripped):
            used.setdefault(swift_unescape(m.group(1)), set()).add(f.name)
    return used


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(ROOT / "Sources" / "PamMac"))
    ap.add_argument("--strings", default=str(ROOT / "Resources" / "en.lproj" / "Localizable.strings"))
    ap.add_argument("--strict", action="store_true", help="占位符个数对不上也让退出码非 0（存量里还有一条历史问题，默认只警告）")
    a = ap.parse_args()
    src, strings = Path(a.src), Path(a.strings)
    if not src.is_dir():
        print(f"找不到 Swift 源码目录：{src}", file=sys.stderr)
        return 2
    if not strings.is_file():
        print(f"找不到英文文案表：{strings}", file=sys.stderr)
        return 2

    have = read_strings(strings)
    used = literals(src)
    missing = sorted(k for k in used if k not in have)
    backfilled = sorted(k for k in used if k in have and CJK.search(have[k]))
    mismatched = sorted(
        k for k in used
        if k in have and placeholders(k) != placeholders(have[k])
    )

    for label, keys, fatal in (("缺英文（key 不在 en.lproj）", missing, True),
                               ("英文值回填成了中文", backfilled, True),
                               ("占位符对不上（%@ / %d 个数不同，警告）", mismatched, bool(a.strict))):
        if not keys:
            continue
        print(f"{label}：{len(keys)} 条", file=sys.stderr)
        for k in keys:
            where = "、".join(sorted(used.get(k, []))) or "?"
            print(f"  · {k}  ← {where}", file=sys.stderr)

    print(f"L() 文案 {len(used)} 条，en.lproj {len(have)} 条：缺 {len(missing)}、回填 {len(backfilled)}、占位符 {len(mismatched)}")
    bad = bool(missing or backfilled or (a.strict and mismatched))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
