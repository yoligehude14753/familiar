#!/usr/bin/env python3
# 冻结「拆分前」规则引擎的输出，作为拆包等价性的 fixture 生成器（WP-06 ④ / AR-08）。
#
# 干什么：把 **1482 行单体**（`fe69ec81:core/src/pam/review/rules_engine.py`，原样冻结在
#   `core/tests/fixtures/review/rules_engine_pre_split.py`）当成一个独立模块 exec 起来，喂 8 个 Golden
#   Case 的**每一轮**输入（3 轮 × 8 case = 24 次运行），把 `run_rules(ctx)` 的返回值规范化成 JSON，
#   连同每轮的 sha256 一起写进 `core/tests/fixtures/review/rules_equivalence_golden.json`。
#
# 为什么这么冻结：拆包（`review/rules/{base,context_sufficiency,data_provenance,constraint_drift,
#   workaround_detection,engine}.py`）要证的是「行为字节等价」，不是「函数名还在」。比「新旧都跑、现场比对」
#   更强的做法是：**旧的产物先落成 fixture 进版本库**，之后任何人改轴逻辑，新实现的产物必须与这份历史产物
#   逐字节相同——旧实现哪怕被删掉，判据也还在。（测试里也顺手重跑一次旧实现自证 fixture 没被改过。）
#
# 怎么跑（仓库根）：
#   core/.venv/bin/python tools/group/freeze_rules_equivalence.py            # 重写 golden（只有规格变更时才该跑）
#   core/.venv/bin/python tools/group/freeze_rules_equivalence.py --check    # 只比不写：新实现与 golden 不一致就退出 1
# 需要：core 的 venv（老实现只用标准库 + openpyxl；导入新实现做 --check 时要 core/src 在 sys.path 上）。
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "core" / "tests" / "fixtures" / "review"
LEGACY_SRC = FIXTURES / "rules_engine_pre_split.py"
GOLDEN = FIXTURES / "rules_equivalence_golden.json"
CASES = REPO / "eval" / "team" / "cases"
LEGACY_LINEAGE = "fe69ec81:core/src/pam/review/rules_engine.py"
ALL_CASES = ("case1_finance", "case2_code", "case3_research", "case4_privacy",
             "case1_clean", "case2_clean", "case3_clean", "case4_clean")


# ---------------------------------------------------------------- 夹具装载（与 tests/group/test_rules_engine.py 同一口径）
def rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def add_rows(root: Path) -> list[dict]:
    return [r for r in rows(root / ".familiar" / "iterations.jsonl") if r.get("op", "add") == "add"]


def ctx_kwargs(case: str, index: int) -> dict:
    """一轮的输入：账本 add 行 + 归档会话 + 交付物 + 外部动作 + 往轮历史（与规则引擎测试逐字同口径）。"""
    root = CASES / case / "expected"
    adds = add_rows(root)
    row = adds[index]
    checkpoint = json.loads((root / ".familiar" / "checkpoints" / f"{row['it_id']}.json").read_text(encoding="utf-8"))
    session_file = root / ".familiar" / "sessions" / f"{row['session_id']}.jsonl"
    return {
        "project_root": root,
        "it": row,
        "session": {"records": rows(session_file)},
        "deliverables": [c["path"] for c in row.get("changes") or []],
        "external_actions": list(checkpoint.get("external_actions") or ()),
        "history": list(adds[:index]),
    }


def load_legacy():
    """把冻结的单体源码当独立模块 exec 起来（不碰当前 `pam.review.rules`）。"""
    spec = importlib.util.spec_from_file_location("pam_legacy_rules_engine", LEGACY_SRC)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # dataclasses 解析注解时要能在 sys.modules 里找到本模块（否则 exec 到 @dataclass 就炸）
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def canonical(findings: list[dict]) -> str:
    """规范化：键排序、紧凑分隔符、中文不转义。相同语义 → 相同字节串。"""
    return json.dumps(findings, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def run_all(run_rules, ctx_cls) -> list[dict]:
    runs: list[dict] = []
    for case in ALL_CASES:
        for index in range(len(add_rows(CASES / case / "expected"))):
            findings = run_rules(ctx_cls(**ctx_kwargs(case, index)))
            text = canonical(findings)
            runs.append({"case": case, "index": index, "findings_sha256": hashlib.sha256(text.encode()).hexdigest(),
                         "bytes": len(text.encode()), "findings": findings})
    return runs


def build_golden() -> dict:
    legacy = load_legacy()
    runs = run_all(legacy.run_rules, legacy.ReviewContext)
    total = sum(r["bytes"] for r in runs)
    return {
        "what": "拆分前 1482 行单体（review/rules_engine.py）在 8 个 Golden Case 每一轮上的 run_rules 产物",
        "lineage": LEGACY_LINEAGE,
        "frozen_source": str(LEGACY_SRC.relative_to(REPO)),
        "axis_order": ["context_sufficiency", "data_provenance", "constraint_drift", "workaround_detection"],
        "canonical": "json.dumps(findings, ensure_ascii=False, sort_keys=True, separators=(',', ':')) 的 sha256",
        "runs": runs,
        "total_findings": sum(len(r["findings"]) for r in runs),
        "total_bytes": total,
    }


def current_runs() -> list[dict]:
    from pam.review.rules_engine import ReviewContext, run_rules

    return run_all(run_rules, ReviewContext)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="冻结/校验规则引擎拆包等价性 fixture")
    ap.add_argument("--check", action="store_true", help="只比不写：新实现与 golden 不一致就退出 1")
    args = ap.parse_args(argv)
    golden = build_golden()
    if args.check:
        old = json.loads(GOLDEN.read_text(encoding="utf-8"))
        got = current_runs()
        bad = [(o["case"], o["index"]) for o, g in zip(got, old["runs"]) if o["findings_sha256"] != g["findings_sha256"]]
        if len(got) != len(old["runs"]) or bad:
            print(f"与冻结产物不一致：{bad or '轮次数不同'}", file=sys.stderr)
            return 1
        print(f"一致：{len(got)} 轮 / {sum(len(r['findings']) for r in got)} 条 finding")
        return 0
    GOLDEN.write_text(json.dumps(golden, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"写入 {GOLDEN.relative_to(REPO)}：{len(golden['runs'])} 轮 / {golden['total_findings']} 条 finding / "
          f"{golden['total_bytes']} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
