#!/usr/bin/env python3
"""干什么：手册（docs/USER_MANUAL.md）里写死的版本号必须和根目录 VERSION 一致，别再出现「手册停在 0.5.1、VERSION 已经是 0.6.1」。

为什么需要这道闸：手册的版本号是手抄的，改版时没人读它、也没有生成物，于是它落后了整两个小版本还在给用户看。
这里的口径只有一条——手册说它是哪一版，就得是仓库这一版：
  # Familiar 使用手册（<VERSION>）       文档标题
  适用版本：Familiar <VERSION>（…）       首段适用版本
  ## 19. <VERSION> 更新了什么             本次更新那一节（目录里那条也跟着）
VERSION 是纯数字点分（发版规范，测试版号 -beta.N 只出现在产物名里），所以这里不接受 0.6.1-beta.6 这种写法。

怎么跑：python3 ops/ci/check_docs_version.py            不一致退出码 1（打印每一处实际值与期望值）
        python3 ops/ci/check_docs_version.py --write    按 VERSION 改这三处（只改版本号，不动正文）
放在哪：ops/beta_build.sh 的门禁、ops/verify_build.sh、daheng 全量 pytest（core/tests/test_docs_version.py 调它）都会跑。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANUAL = ROOT / "docs/USER_MANUAL.md"
VERSION = ROOT / "VERSION"


def version() -> str:
    v = VERSION.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+(\.\d+)+", v):
        raise SystemExit(f"VERSION 必须是纯数字点分（当前：{v}）")
    return v


def spots(text: str) -> list[tuple[str, re.Pattern, str]]:
    """(说明, 匹配, 期望的整行)：三处版本号的字面位置。"""
    return [
        ("标题", re.compile(r"^# Familiar 使用手册（([^）]*)）$", re.M), "# Familiar 使用手册（{v}）"),
        ("适用版本", re.compile(r"^> 适用版本：Familiar ([0-9][^（\s]*)（", re.M), "> 适用版本：Familiar {v}（"),
        ("更新那一节", re.compile(r"^## 19\. ([0-9][^\s]*) 更新了什么$", re.M), "## 19. {v} 更新了什么"),
        ("目录里那条", re.compile(r"^19\. \[([0-9][^\]]*) 更新了什么\]", re.M), "19. [{v} 更新了什么]"),
    ]


def check(text: str, want: str) -> list[str]:
    bad = []
    for name, pat, expect in spots(text):
        m = pat.search(text)
        if not m:
            bad.append(f"{name}：手册里找不到这一行（应为「{expect.format(v=want)}」）")
        elif m.group(1) != want:
            bad.append(f"{name}：写的是 {m.group(1)}，VERSION 是 {want}")
    return bad


def write(text: str, want: str) -> str:
    for _, pat, expect in spots(text):
        m = pat.search(text)
        if not m:
            continue
        line = m.group(0).replace(m.group(1), want, 1)
        text = text[:m.start()] + line + text[m.end():]
    return text


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--write", action="store_true", help="按 VERSION 改手册里的版本号")
    args = ap.parse_args()
    want = version()
    text = MANUAL.read_text(encoding="utf-8")
    bad = check(text, want)
    if args.write and bad:
        MANUAL.write_text(write(text, want), encoding="utf-8")
        bad = check(MANUAL.read_text(encoding="utf-8"), want)
        print(f"手册版本号改成 {want}：{'还有 ' + str(len(bad)) + ' 处不对' if bad else '四处都对上了'}")
    for b in bad:
        print(f"✗ {b}", file=sys.stderr)
    if bad:
        print("手册的版本号和 VERSION 不一致：改这三处（或跑 --write），再发版", file=sys.stderr)
        return 1
    print(f"手册版本号 {want}：标题 / 适用版本 / 更新那一节 / 目录都对上了")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
