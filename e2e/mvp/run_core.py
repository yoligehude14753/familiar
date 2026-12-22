#!/usr/bin/env python3
# 干什么：跑 MVP 核心集-甲（core_a.toml），按能力项汇总成「过 / 不过 / 未到位」，写 build/verify/mvp-core.md。
# 怎么跑：在仓库根目录  python3 e2e/mvp/run_core.py            # 本机用 uv 跑 pytest
#         python3 e2e/mvp/run_core.py --list                   # 只打印 pytest 节点（给 daheng_test.sh 的 DT_PYTEST 用）
#         python3 e2e/mvp/run_core.py --from-log <pytest 日志>  # 不跑，按 pytest -rA 的日志汇总（在 daheng 跑完拉回后用）
#         在 daheng 跑：DT_PYTEST="-rA $(python3 e2e/mvp/run_core.py --list)" ~/Documents/pam-muse-ref/tools/daheng_test.sh core
# 退出码：不过的项数。未到位的项只列出，不计入退出码。
from __future__ import annotations

import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
ITEMS = tomllib.loads((HERE / "core_a.toml").read_text(encoding="utf-8"))["item"]


def nodes() -> list[str]:
    seen: list[str] = []
    for it in ITEMS:
        for n in it.get("tests", []):
            if n not in seen:
                seen.append(n)
    return seen


def read_junit(path: Path) -> dict[str, str]:
    """节点 -> passed / failed / skipped。键同时登记「文件::函数」和「文件」两级，文件级取最差结果。"""
    out: dict[str, str] = {}
    rank = {"passed": 0, "skipped": 1, "failed": 2}
    for case in ET.parse(path).getroot().iter("testcase"):
        f = "tests/" + case.get("classname", "").split("tests.", 1)[-1].replace(".", "/") + ".py"
        st = "failed" if case.find("failure") is not None or case.find("error") is not None else "skipped" if case.find("skipped") is not None else "passed"
        for key in (f"{f}::{case.get('name', '').split('[')[0]}", f):
            if rank[st] >= rank.get(out.get(key, "passed"), 0):
                out[key] = st
    return out


def read_log(path: Path) -> dict[str, str]:
    """pytest -rA 的「PASSED tests/x.py::name」行 -> 同 read_junit 的结构。"""
    out: dict[str, str] = {}
    rank = {"passed": 0, "skipped": 1, "failed": 2}
    word = {"PASSED": "passed", "FAILED": "failed", "ERROR": "failed", "SKIPPED": "skipped", "XFAIL": "skipped", "XPASS": "passed"}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[0] not in word or not parts[1].startswith("tests/"):
            continue
        node = parts[1].split("[")[0]
        for key in (node, node.split("::")[0]):
            if rank[word[parts[0]]] >= rank.get(out.get(key, "passed"), 0):
                out[key] = word[parts[0]]
    return out


def main() -> int:
    if "--list" in sys.argv:
        print(" ".join(nodes()))
        return 0
    if "--from-log" in sys.argv:
        log = Path(sys.argv[sys.argv.index("--from-log") + 1])
        junit = ROOT / "build" / "verify" / "mvp-core.xml"
        junit.parent.mkdir(parents=True, exist_ok=True)
        res = read_log(log)
    else:
        junit = ROOT / "build" / "verify" / "mvp-core.xml"
        junit.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["uv", "run", "--frozen", "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={junit}", *nodes()], cwd=ROOT / "core")
        res = read_junit(junit) if junit.exists() else {}
    rows, bad = [], 0
    for it in ITEMS:
        if "missing" in it:
            rows.append((it, "未到位", it["missing"]))
            continue
        sts = [res.get(n, "没跑到") for n in it["tests"]]
        fails = [n for n, s in zip(it["tests"], sts) if s != "passed"]
        if fails:
            bad += 1
            rows.append((it, "不过", "；".join(f"{n.split('::')[-1]}（{res.get(n, '没跑到')}）" for n in fails)))
        else:
            rows.append((it, "过", f"{len(sts)} 个用例" + (f"；{it['note']}" if it.get("note") else "")))
    lines = ["# MVP 核心集-甲", "", "| 能力 | 检查项 | 结果 | 说明 |", "|---|---|---|---|"]
    lines += [f"| {it['cap']} | {it['title']} | {st} | {note} |" for it, st, note in rows]
    n_ok = sum(1 for _, st, _ in rows if st == "过")
    n_miss = sum(1 for _, st, _ in rows if st == "未到位")
    lines += ["", f"过 {n_ok}，不过 {bad}，未到位 {n_miss}，共 {len(rows)} 项。"]
    text = "\n".join(lines) + "\n"
    (junit.parent / "mvp-core.md").write_text(text, encoding="utf-8")
    print(text)
    return bad


if __name__ == "__main__":
    sys.exit(main())
