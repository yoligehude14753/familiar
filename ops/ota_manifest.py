#!/usr/bin/env python3
"""干什么：OTA 清单的「先装好再切换、能一键退回」（docs/design/release-switch.md，T-139）。服务器 dist/ 上跑，不碰 Core 进程。
  check-build NEW LIVE        NEW 里每个包的 build 都要大于 LIVE（线上清单，文件或 http(s) 地址）里同名包的，否则退出码 1（客户端不降级，号小了收不到）
  version-names DIR           把 DIR/<key>.<ext> 改名成 <key>-b<build>.<ext>，清单 file 跟着改（上一版的包不再被同名覆盖）
  switch DIST NEW [--apply]   NEW 列的每个包都在 DIST、大小和 sha256 对得上才换；换之前把现在的清单留成 ota-manifest.prev.json
  rollback DIST [--apply]     ota-manifest.prev.json 和现在的清单对调（一键切回上一版；客户端已装上新版的不会降级，只是不再往新版升）
  prune DIST [--apply]        删掉现在和上一版清单都没列的安装包（固定名 app-cn-debug.apk 留着）
不带 --apply 只打印要做什么。依赖：python3 标准库。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

CUR, PREV = "ota-manifest.json", "ota-manifest.prev.json"
PKG = re.compile(r"^[A-Za-z0-9._-]+\.(apk|zip|exe)$")
KEEP = {"app-cn-debug.apk"}


def load(src: str) -> dict:
    if src.startswith(("http://", "https://")):
        with urllib.request.urlopen(src, timeout=30) as r:  # noqa: S310  发版机自己给的地址
            return json.load(r)
    p = Path(src)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def problems(dist: Path, m: dict) -> list[str]:
    bad = []
    for key, e in m.items():
        f = dist / str(e.get("file", ""))
        if not PKG.match(f.name):
            bad.append(f"{key}：文件名不对 {e.get('file')!r}")
        elif not f.is_file():
            bad.append(f"{key}：{f.name} 不在")
        elif f.stat().st_size != e.get("size"):
            bad.append(f"{key}：{f.name} 大小 {f.stat().st_size} ≠ {e.get('size')}")
        elif sha256(f) != e.get("sha256"):
            bad.append(f"{key}：{f.name} sha256 对不上")
    return bad


def write(p: Path, m: dict) -> None:
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def check_build(new: str, live: str) -> int:
    n, lv = load(new), load(live)
    low = [f"{k}：新 {e.get('build')} ≤ 线上 {lv[k].get('build')}" for k, e in n.items() if k in lv and int(e.get("build", 0)) <= int(lv[k].get("build", 0))]
    for x in low:
        print(x, file=sys.stderr)
    print("构建号都比线上大" if not low else "有包的构建号不比线上大，停止发版")
    return 1 if low else 0


def version_names(d: Path) -> int:
    m = load(str(d / CUR))
    for key, e in m.items():
        f = d / e["file"]
        name = f"{key}-b{e['build']}{f.suffix}"
        if f.name != name:
            f.rename(d / name)
            e["file"] = name
            print(f"{f.name} → {name}")
    write(d / CUR, m)
    return 0


def switch(dist: Path, new: str, apply: bool) -> int:
    m = load(new)
    if not m:
        print(f"{new} 是空的", file=sys.stderr)
        return 2
    if bad := problems(dist, m):
        print("不换清单：" + "；".join(bad), file=sys.stderr)
        return 1
    cur = load(str(dist / CUR))
    keep = cur and cur != m
    head = f"留上一版清单 → {PREV}；" if keep else ""
    print(head + "换上新清单：" + "，".join(f"{k} b{e.get('build')}" for k, e in m.items()))
    if apply:
        if keep:
            write(dist / PREV, cur)
        write(dist / CUR, m)
    return 0


def rollback(dist: Path, apply: bool) -> int:
    prev, cur = load(str(dist / PREV)), load(str(dist / CUR))
    if not prev:
        print(f"没有 {PREV}，退不回去", file=sys.stderr)
        return 2
    if bad := problems(dist, prev):
        print("上一版的包不全，不切：" + "；".join(bad), file=sys.stderr)
        return 1
    print("切回上一版清单：" + "，".join(f"{k} b{e.get('build')}" for k, e in prev.items()))
    if apply:
        write(dist / CUR, prev)
        if cur:
            write(dist / PREV, cur)
    return 0


def prune(dist: Path, apply: bool) -> int:
    used = {str(e.get("file")) for m in (load(str(dist / CUR)), load(str(dist / PREV))) for e in m.values()} | KEEP
    for f in sorted(dist.iterdir()):
        if f.is_file() and PKG.match(f.name) and f.name not in used:
            print(f"删 {f.name}")
            if apply:
                f.unlink()
    return 0


def main(argv: list[str]) -> int:
    apply = "--apply" in argv
    a = [x for x in argv if x != "--apply"]
    cmd = a[0] if a else ""
    if cmd == "check-build" and len(a) == 3:
        return check_build(a[1], a[2])
    if cmd == "version-names" and len(a) == 2:
        return version_names(Path(a[1]))
    if cmd == "switch" and len(a) == 3:
        return switch(Path(a[1]), a[2], apply)
    if cmd == "rollback" and len(a) == 2:
        return rollback(Path(a[1]), apply)
    if cmd == "prune" and len(a) == 2:
        return prune(Path(a[1]), apply)
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
