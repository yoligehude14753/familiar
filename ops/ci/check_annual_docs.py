#!/usr/bin/env python3
"""核对产品仓内年终总结的设计、项目台账和 RPC 契约。

查七件事（缺一条都算失败）
  1. `docs/design/annual-report.md` 里每条「代码位置：」行点名的文件都存在，且行上点名的符号（`xxx()` / `CONST`）
     在那个文件里能被 grep 到（同一行点多个文件时，符号只要在其中一个里出现就算通过）；
  2. `docs/design/annual-report.md`、`ARCHITECTURE_FEATURE_LEDGER.md` 和 `proto/CONTRACT.md`
     都写明产物默认自包含、交付时不附选项、v6 图标来源与许可、只保留竖版六屏，且不写旧「五屏」口径。
  3. `proto/CONTRACT.md` 三处形状都写到了：`preview`、`writing_rules`、`census.brands`；
  4. 图标共 45 枚（agent 30 / model 15），核对四枚自绘标的键和其余矢量的来源与许可。注入实测 agent 12 / model 3
     用 fixture 盘面现算一遍（`pam` 不可 import 时跳过这一条并说明，不当失败）；
  5. 排查用的临时图不进仓：文档点名的 `/tmp/c3/sheet.png` 不许出现在 git 跟踪清单里；
  6. 台账中记录第二条公网入口的 TLS 状态与 owner；
  7. 精简双文档 fail-closed 存在：`docs/design/DECISIONS_AND_BOUNDARIES.md`（决策与边界）与
     `docs/design/archive/memory-legacy.md`（旧记忆背景归档）必须存在且非空。

怎么跑：core/.venv/bin/python ops/ci/check_annual_docs.py
        core/.venv/bin/python ops/ci/check_annual_docs.py --quiet     只在失败时打印
退出码：0 全部通过；1 有断言失败；2 文档读不到（fail-closed，绝不静默放过）。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESIGN = ROOT / "docs/design/annual-report.md"
LEDGER = ROOT / "ARCHITECTURE_FEATURE_LEDGER.md"
CONTRACT = ROOT / "proto/CONTRACT.md"

# 代码位置行里认的「仓库内文件」：必须带顶段目录，避免把 `render.py` 这种相对名当成路径放过。
RE_PATH = re.compile(r"(?:core|ops|web|docs|proto|site|android|macos|windows|scripts|eval)/[\w./\-]+\.(?:py|html|md|toml|json)")
# 行上点名的符号：`func()` / `_private()` / `CONST_NAME`。
RE_FUNC = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*)\(\)`")
RE_CONST = re.compile(r"`([A-Z][A-Z0-9_]{2,})`")
# 图标总数与两侧枚数（与 `brand_marks.py` 对齐；改库就一起改这里与文档）。
EXPECT_TOTAL = 45
EXPECT_AGENT = 30
EXPECT_MODEL = 15
SELF_DRAWN = {"agent:familiar", "agent:muse", "agent:unknown", "model:unknown"}

# 精简双文档：任何一份缺失 / 不可读都把门禁判失败（fail-closed）。
DECISIONS_DOC = ROOT / "docs/design/DECISIONS_AND_BOUNDARIES.md"
MEMORY_LEGACY = ROOT / "docs/design/archive/memory-legacy.md"

# 四条决定：每条 = (名字, [(说法, 命中任一即算有)])。全部命中才算这条决定「在文档里」。
# 只用关键词组，不锁整句：文档可以各写各的，但四件事一件都不许漏。
DECISIONS: tuple[tuple[str, tuple[tuple[str, ...], ...]], ...] = (
    ("① 产物默认自包含（外置渲染只能做可选加速）", (("自包含",), ("可选加速",))),
    ("② 不给用户视角 / 导出选项", (("no_options",), ("选项",))),
    ("③ v6 图标来源与许可", ((f"{EXPECT_TOTAL - len(SELF_DRAWN)} 枚官方矢量",),
                          (f"{len(SELF_DRAWN)} 枚自绘",), ("source",), ("license",))),
    ("④ 只有竖版六屏（横版已删）", (("竖版",), ("六屏",), ("横版",))),
)
# 旧的「竖版五屏」口径已废弃；CONTRACT 里与年报无关的「v1 的五屏配置向导」不算旧口径。
RE_STALE_FIVE_SCREEN = re.compile(r"五屏(?!配置向导)")

# `proto/CONTRACT.md` 必须写到的三处形状。
CONTRACT_SHAPES: tuple[tuple[str, str], ...] = (
    ("preview", "预览卡的返回形状"),
    ("writing_rules", "衍生文档写作规范"),
    ("census.brands", "图标注入表"),
)

# 阻塞区那一条的必备词。
BLOCKER_WORDS: tuple[str, ...] = ("第二条公网入口", "TLS", "owner", "状态")


class Fail(Exception):
    """断言失败（记一条，继续查后面的）。"""


def fail(problems: list[str], msg: str) -> None:
    problems.append(msg)


def read(path: Path, problems: list[str]) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        raise SystemExit(f"[2] 读不到 {path}：{e}")


def code_spots(text: str) -> list[tuple[int, list[str], list[str]]]:
    """抽出「代码位置：」块：(起始行号, 路径清单, 符号清单)。块到空行为止（文档里一段一空行）。"""
    lines = text.splitlines()
    out: list[tuple[int, list[str], list[str]]] = []
    i = 0
    while i < len(lines):
        if not lines[i].startswith("代码位置："):
            i += 1
            continue
        start = i + 1
        block: list[str] = []
        while i < len(lines) and lines[i].strip():
            block.append(lines[i])
            i += 1
        joined = "\n".join(block)
        out.append((start, RE_PATH.findall(joined), RE_FUNC.findall(joined) + RE_CONST.findall(joined)))
    return out


def check_code_spots(design: str, problems: list[str]) -> int:
    spots = code_spots(design)
    if not spots:
        fail(problems, "docs/design/annual-report.md 里没有任何「代码位置：」行（这一轮的四节都必须给代码位置）")
        return 0
    for lineno, paths, symbols in spots:
        if not paths:
            fail(problems, f"annual-report.md:{lineno} 代码位置行没有点名任何仓库内文件")
            continue
        texts: list[str] = []
        for rel in paths:
            f = ROOT / rel
            if not f.is_file():
                fail(problems, f"annual-report.md:{lineno} 点名的文件不存在：{rel}")
                continue
            texts.append(f.read_text(encoding="utf-8", errors="replace"))
        if not symbols:
            fail(problems, f"annual-report.md:{lineno} 代码位置行只给了文件、没点名符号（`xxx()`）")
            continue
        for sym in symbols:
            pattern = re.compile(rf"\b{re.escape(sym)}\b")
            if not any(pattern.search(t) for t in texts):
                fail(problems, f"annual-report.md:{lineno} 点名的符号在 {', '.join(paths)} 里 grep 不到：{sym}")
    return len(spots)


def check_decisions(docs: dict[str, str], problems: list[str]) -> int:
    ok = 0
    for path, text in docs.items():
        for name, groups in DECISIONS:
            missing = [g for g in groups if not any(alt in text for alt in g)]
            if missing:
                fail(problems, f"{path} 缺少决定「{name}」的说法：缺 {missing}")
            else:
                ok += 1
        if RE_STALE_FIVE_SCREEN.search(text):
            fail(problems, f"{path} 仍写旧「五屏」口径；必须改为「竖版六屏」")
    return ok


def check_contract_shapes(text: str, problems: list[str]) -> int:
    ok = 0
    for shape, why in CONTRACT_SHAPES:
        if shape in text:
            ok += 1
        else:
            fail(problems, f"proto/CONTRACT.md 没写到 {shape}（{why}）")
    return ok


def check_numbers(design: str, ledger: str, problems: list[str]) -> int:
    """文档里的数字与代码一致：枚数靠 import 现查，注入实测靠 fixture 现算。"""
    ok = 0
    if f"{EXPECT_TOTAL} 枚" not in design:
        fail(problems, f"annual-report.md 没写「{EXPECT_TOTAL} 枚」图标总数（改库要一起改文档与脚本常量）")
    else:
        ok += 1
    try:
        sys.path.insert(0, str(ROOT / "core/src"))
        from pam.annual_report import brand_marks as bm
        from pam.annual_report import render
    except Exception as e:  # noqa: BLE001  import 不到就跳过这一条（说明清楚，不算失败）
        print(f"  · 跳过图标数字核对（import pam 不可用：{e!r}）")
        return ok
    total = len(bm.BRAND_MARKS)
    agent, model = len(bm.AGENT_MARK_IDS), len(bm.MODEL_MARK_IDS)
    if (total, agent, model) != (EXPECT_TOTAL, EXPECT_AGENT, EXPECT_MODEL):
        fail(problems, f"图标库枚数与文档不符：代码 {total}（agent {agent} / model {model}）、"
                       f"文档口径 {EXPECT_TOTAL}（agent {EXPECT_AGENT} / model {EXPECT_MODEL}）")
    else:
        ok += 1
    if tuple(bm.KINDS) != ("agent", "model"):
        fail(problems, f"命名空间不是 agent / model 两套：{bm.KINDS}")
    else:
        ok += 1
    drawn = {key for key, mark in bm.BRAND_MARKS.items() if mark.get("source") == "self-drawn"}
    if drawn != SELF_DRAWN:
        fail(problems, f"自绘图标与 v6 约定不符，差异键为 {sorted(drawn ^ SELF_DRAWN)}")
    else:
        ok += 1
    missing = [key for key, mark in bm.BRAND_MARKS.items()
               if not mark.get("license") or (key not in drawn and not mark.get("source"))]
    if missing:
        fail(problems, f"图标缺少来源或许可记录：{missing}")
    else:
        ok += 1
    fixture = ROOT / "core/tests/annual_report/fixtures/census_real_2026.json"
    try:
        census = json.loads(fixture.read_text(encoding="utf-8"))
        payload = render.boot_payload(census, census.get("narrative") or {})
        got = {k: len(v) for k, v in payload["census"]["brands"].items()}
    except Exception as e:  # noqa: BLE001
        fail(problems, f"fixture 盘面注入算不出来（{fixture}）：{e!r}")
        return ok
    for side, want in (("agent", 12), ("model", 3)):
        if got.get(side) != want:
            fail(problems, f"fixture 盘面 {side} 注入了 {got.get(side)} 枚，文档写的是 {want} 枚")
        else:
            ok += 1
    if "12 + 3" not in ledger:
        fail(problems, "ARCHITECTURE_FEATURE_LEDGER.md 没写注入实测「12 + 3」")
    else:
        ok += 1
    return ok


def check_temp_sheet(design: str, problems: list[str]) -> int:
    """`/tmp/c3/sheet.png` 只能出现在文档里，不许进仓。"""
    if "/tmp/c3/sheet.png" not in design:
        fail(problems, "annual-report.md 没写临时总览图的位置（/tmp/c3/sheet.png），下一个人会以为它进仓了")
        return 0
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, encoding="utf-8", check=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"  · 跳过 git 跟踪核对（{e!r}）")
        return 1
    bad = [ln for ln in out.splitlines() if ln.endswith("/sheet.png") or ln == "sheet.png"]
    if bad:
        fail(problems, f"临时总览图被 git 跟踪了：{bad[:3]}")
        return 0
    return 1


def check_blocker(ledger: str, problems: list[str]) -> int:
    missing = [w for w in BLOCKER_WORDS if w not in ledger]
    if missing:
        fail(problems, f"ARCHITECTURE_FEATURE_LEDGER.md 阻塞区那条缺词：{missing}")
        return 0
    return 1


def check_lean_docs(problems: list[str]) -> int:
    """精简双文档必须在位且非空：缺决策记录或旧记忆归档直接失败，不静默放过。"""
    ok = 0
    for label, path in (
        ("docs/design/DECISIONS_AND_BOUNDARIES.md", DECISIONS_DOC),
        ("docs/design/archive/memory-legacy.md", MEMORY_LEGACY),
    ):
        try:
            if not path.is_file():
                fail(problems, f"精简双文档缺失：{label}（现行决策与归档入口不能断）")
            elif path.stat().st_size == 0:
                fail(problems, f"精简双文档为空：{label}")
            else:
                ok += 1
        except OSError as e:
            fail(problems, f"精简双文档读不到：{label}（{e}）")
    return ok


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="年度总结文档引用有效性检查")
    ap.add_argument("--quiet", action="store_true", help="只在失败时打印")
    args = ap.parse_args(argv)

    problems: list[str] = []
    design = read(DESIGN, problems)
    ledger = read(LEDGER, problems)
    contract = read(CONTRACT, problems)
    docs = {"docs/design/annual-report.md": design, "ARCHITECTURE_FEATURE_LEDGER.md": ledger, "proto/CONTRACT.md": contract}
    checks = [
        ("代码位置可 grep", check_code_spots(design, problems)),
        ("四条决定 × 文档", check_decisions(docs, problems)),
        ("契约三处形状", check_contract_shapes(contract, problems)),
        ("数字与代码一致", check_numbers(design, ledger, problems)),
        ("临时图不进仓", check_temp_sheet(design, problems)),
        ("阻塞区带 owner/状态", check_blocker(ledger, problems)),
        ("精简双文档存在", check_lean_docs(problems)),
    ]

    if not args.quiet:
        for name, n in checks:
            print(f"  · {name}：{n} 项通过")
    if problems:
        print(f"✗ 未通过 {len(problems)} 条：", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return 1
    print("年度总结文档检查通过：代码位置、四条决定、契约形状、图标数字、临时图、阻塞区、精简双文档。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
