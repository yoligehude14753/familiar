#!/usr/bin/env python3
"""X17 一键改写：在任何新 tip 上重跑，得到同样的结果；冲突时不手解，丢掉半成品重跑。

它不自己改 import：import / 字符串模块路径 / 写死的文件路径 / 登记表的改写全部由搬家引擎 ops/ci/move_all.py 做（ast 定位，不全文替换；
日志名、工具名、pam.db 文件名不碰）。本脚本只做引擎之外的四件事，每件都幂等：
  1. 把 ops/ci/x17/U25.toml（入口外壳 → pam/entry/，含 X39/X40 将新增的 lifecycle、base_services、app_wiring）装进 ops/ci/move_map/
  2. 在 core/UNITS.toml 写 [top_level] 保留清单；在 core/tests/test_units_registry.py 加「顶层只许保留清单」断言
  3. 入口监控脚本（ops/entry_monitor.sh、ops/install_entry_monitor.sh）判断 core 目录的标记文件换成 core_env.py（它不搬）
  4. 跑验收：move_all --check（零改动）、旧路径检查、清点报告

用法（在仓库根目录；默认只打印，不改文件）：
  python3 ops/ci/x17/rewrite_imports.py              只打印计划和清点
  python3 ops/ci/x17/rewrite_imports.py --apply      执行
  python3 ops/ci/x17/rewrite_imports.py --check      已经改完吗？有任何待改动退出码 1
  --report FILE   把清点报告也写到文件
退出码：0 成功；1 有待改动或验收失败；2 拒绝（工作区不干净等，没改任何文件）。
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
CI = REPO / "ops/ci"

TOP_FIXED = ["__init__", "app", "cli", "cli_local", "cli_muse", "cli_setup", "core_env"]
TOP_DEFERRED = [
    ("comm", "会话协作单元暂缓，原地不动（BRIEF 11-17 15:24 ⑥）"),
    ("session_tools", "会话协作单元暂缓，原地不动（BRIEF 11-17 15:24 ⑥）"),
    ("mcp_tools", "工具框架文件随 X35，本轮不搬（BRIEF 11-17 15:24 ⑥、15:51 ③）"),
    ("misc_tools", "里面还登记 comm 工具，随 X35 处理（X35 第 4 节第 6 项）"),
]
UNITS_BLOCK = (
    "# 顶层 .py 保留清单（X17）：core/src/pam/ 顶层只许有这些文件，其余都在各单元目录里；tests/test_units_registry.py 硬断言。\n"
    "[top_level]\n"
    "fixed = [" + ", ".join(f'"{m}"' for m in TOP_FIXED) + "]\n"
    "# 暂缓原地：会话协作单元与工具框架里不搬的文件。\n"
    "deferred = [\n" + "".join(f'    {{ module = "{m}", reason = "{r}" }},\n' for m, r in TOP_DEFERRED) + "]\n\n"
)
UNITS_ANCHOR = "# 待删清单：不登记进任何单元"
TEST_MARK = "def test_top_level_py_only_reserved"
TEST_BLOCK = '''def test_top_level_py_only_reserved():
    top = DOC["top_level"]
    allowed = set(top["fixed"]) | {d["module"] for d in top["deferred"]}
    assert all(d["reason"] for d in top["deferred"])
    actual = {p.stem for p in PAM.glob("*.py")}
    assert actual <= allowed, f"顶层多出不在保留清单里的文件：{sorted(actual - allowed)}（搬进单元目录，或在 UNITS.toml [top_level] 登记并写原因）"
    assert allowed - actual == set(), f"保留清单里的文件不存在：{sorted(allowed - actual)}"


'''
TEST_ANCHOR = "# ---------- 垫片"
MARKER_FILES = ["ops/entry_monitor.sh", "ops/install_entry_monitor.sh"]
MARKER_OLD = "src/pam/identity/noise.py"
MARKER_NEW = "src/pam/core_env.py"


def sh(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=REPO, text=True, capture_output=True, **kw)


def read(p: str) -> str:
    return (REPO / p).read_text(encoding="utf-8")


def write(p: str, t: str) -> None:
    (REPO / p).write_text(t, encoding="utf-8")


def ensure_map(apply: bool) -> bool:
    src, dst = HERE / "U25.toml", CI / "move_map/U25.toml"
    if dst.is_file() and dst.read_bytes() == src.read_bytes():
        return False
    if apply:
        shutil.copyfile(src, dst)
    return True


def ensure_units(apply: bool) -> bool:
    t = read("core/UNITS.toml")
    if "[top_level]" in t:
        m = re.search(r"# 顶层 \.py 保留清单（X17）.*?\n\]\n\n", t, re.S)
        if m and m.group(0) == UNITS_BLOCK:
            return False
        if apply and m:
            write("core/UNITS.toml", t.replace(m.group(0), UNITS_BLOCK))
        return True
    assert UNITS_ANCHOR in t, "UNITS.toml 里找不到「待删清单」锚点"
    if apply:
        write("core/UNITS.toml", t.replace(UNITS_ANCHOR, UNITS_BLOCK + UNITS_ANCHOR, 1))
    return True


def ensure_test(apply: bool) -> bool:
    p = "core/tests/test_units_registry.py"
    t = read(p)
    if TEST_MARK in t:
        return False
    assert TEST_ANCHOR in t, "test_units_registry.py 里找不到「垫片」锚点"
    if apply:
        write(p, t.replace(TEST_ANCHOR, TEST_BLOCK + TEST_ANCHOR, 1))
    return True


def ensure_markers(apply: bool) -> list[str]:
    changed = []
    for p in MARKER_FILES:
        if (REPO / p).is_file() and MARKER_OLD in read(p):
            changed.append(p)
            if apply:
                write(p, read(p).replace(MARKER_OLD, MARKER_NEW))
    return changed


def engine(mode: str) -> subprocess.CompletedProcess:
    args = [sys.executable, str(CI / "move_all.py")] + ({"apply": ["--apply"], "check": ["--check"], "plan": []}[mode])
    return sh(args)


def clean_engine_output(out: str) -> str:
    return "\n".join(l for l in out.splitlines() if "patch 没命中" not in l)


def inventory() -> dict[str, int]:
    st = sh(["git", "status", "--porcelain", "-uall"]).stdout.splitlines()
    files = [l[3:].split(" -> ")[-1] for l in st]
    cat: dict[str, int] = {}

    def add(k: str, n: int = 1) -> None:
        cat[k] = cat.get(k, 0) + n

    for f in files:
        if f.startswith("core/src/pam/"):
            add("core/src/pam")
        elif f.startswith("core/tests/"):
            add("core/tests")
        elif f.startswith("core/"):
            add("core/ 其它（scripts、UNITS…）")
        elif f.endswith(".py"):
            add("core/ 以外的 Python 脚本")
        elif f.endswith(".md"):
            add("文档 .md")
        else:
            add("shell/yml/ts/mjs/json 等")
    return cat


def outside_core_scripts() -> tuple[int, int]:
    """core/ 以外 import pam.* 的 Python 脚本数、文档里写 src/pam/xxx.py 的 .md 文件数和处数（改写前数）。"""
    r = sh(["git", "ls-files", "-z"]).stdout.split("\0")
    imp = re.compile(r"^\s*(from pam[. ]|import pam\b)", re.M)
    n_py = 0
    for f in r:
        if f.endswith(".py") and not f.startswith(("core/", "plan/", "tmp/", "third_party/")):
            try:
                if imp.search((REPO / f).read_text(encoding="utf-8")):
                    n_py += 1
            except (UnicodeDecodeError, FileNotFoundError):
                pass
    sys.path.insert(0, str(CI))
    import check_old_paths as cop  # noqa: E402

    old = cop.load_old(REPO)
    old.update(tomllib.loads((HERE / "U25.toml").read_text(encoding="utf-8")).get("map", {}))
    rx = re.compile(r"(?<![\w/.-])pam/(" + "|".join(re.escape(k.replace(".", "/")) for k in sorted(old, key=len, reverse=True)) + r")\.py\b")
    files = hits = 0
    for f in r:
        if f.endswith(".md") and not f.startswith(tuple(cop.excluded(REPO))):
            try:
                n = len(rx.findall((REPO / f).read_text(encoding="utf-8")))
            except (UnicodeDecodeError, FileNotFoundError):
                continue
            files += bool(n)
            hits += n
    return n_py, files * 1000000 + hits


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--report", type=Path)
    a = ap.parse_args()
    lines: list[str] = []

    def out(s: str = "") -> None:
        print(s)
        lines.append(s)

    head = sh(["git", "rev-parse", "--short", "HEAD"]).stdout.strip()
    br = sh(["git", "branch", "--show-current"]).stdout.strip()
    out(f"基线：{br} @ {head}")
    dirty = [l for l in sh(["git", "status", "--porcelain", "-uall"]).stdout.splitlines() if "ops/ci/x17/" not in l]
    if a.apply and dirty:
        out("拒绝：工作区有未提交改动（除 ops/ci/x17/ 外），先提交或丢弃，保证结果只取决于 tip + 映射表：")
        out("\n".join(dirty[:10]))
        return 2

    if not a.apply:
        n_py, packed = outside_core_scripts()
        out(f"改写前清点：core/ 以外 import pam.* 的 Python 脚本 {n_py} 个；文档里写死 pam/<旧名>.py 的 {packed // 1000000} 个 .md 文件 {packed % 1000000} 处（仅含这次入口搬家要改的旧名）")

    need = False
    if ensure_map(a.apply):
        out("· U25.toml 装进 move_map/" + ("" if a.apply else "（待做）"))
        need = True
    if not a.apply and need:
        out("映射表还没装进去，引擎计划要装完才算得准；加 --apply 执行。")
        return 1 if a.check else 0

    r = engine("apply" if a.apply else "check" if a.check else "plan")
    out(clean_engine_output(r.stdout + r.stderr).strip())
    if r.returncode == 2:
        out("引擎拒绝（上面是原因），没有改任何文件。")
        return 2
    if r.returncode == 1:
        need = True
    if a.apply:
        for i in range(3):
            r2 = engine("check")
            if r2.returncode == 0:
                break
            out(f"· 引擎第 {i + 2} 轮收敛")
            engine("apply")
        else:
            out("引擎 3 轮仍未收敛：停下来报告，不手解。")
            return 1

    for name, fn in (("UNITS.toml [top_level]", ensure_units), ("test_units_registry 顶层断言", ensure_test)):
        if fn(a.apply):
            out(f"· {name}" + ("" if a.apply else "（待做）"))
            need = True
    mk = ensure_markers(a.apply)
    if mk:
        out(f"· 入口监控标记改查 core_env.py：{', '.join(mk)}" + ("" if a.apply else "（待做）"))
        need = True

    if a.apply:
        for title, cmd in (
            ("旧路径检查", [sys.executable, str(CI / "check_old_paths.py")]),
        ):
            p = sh(cmd)
            out(f"【{title}】rc={p.returncode} " + (p.stdout.strip().splitlines() or [""])[-1])
            if p.returncode:
                out(p.stdout[-2000:])
                return 1
        out("【清点：改了多少文件】")
        for k, v in sorted(inventory().items()):
            out(f"  {k}：{v}")
        e = sh(["git", "diff", "--stat", "HEAD"]).stdout.strip().splitlines()
        out("  合计：" + (e[-1].strip() if e else "无改动") + "（git diff --stat，未含新建的 entry/__init__.py）")
    if a.report:
        a.report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if (a.check and need) else 0


if __name__ == "__main__":
    sys.exit(main())
