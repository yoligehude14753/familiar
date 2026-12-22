#!/usr/bin/env python3
"""scene-video-sales-bom 验收脚本：独立检查一次运行的产物。
Run: python3 -I scripts/accept.py --outputs <产物目录>
从 fixture 复算预期，机械检查 bom-result.json 和 bom-report.md，全部通过 exit 0 否则 exit 1。
"""
import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
FIXTURE = PKG / "fixtures/demo/bom-candidates.json"
results: list[tuple[bool, str]] = []


def check(ok: bool, label: str, detail: str = "") -> bool:
    results.append((bool(ok), label))
    print(("PASS " if ok else "FAIL ") + label + (f" | {detail}" if detail else ""))
    return bool(ok)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    out = ap.parse_args().outputs

    # 从 fixture 复算预期
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    expected_baseline = Decimal(0)
    expected_lines = {}
    for line in fixture["lines"]:
        qty = line["quantity"]
        amt = Decimal(line["original"]["price"]["amount"])
        expected_baseline += qty * amt
        expected_lines[line["line_id"]] = {
            "quantity": qty,
            "original_part": line["original"]["part"],
            "original_amount": amt,
            "candidate_count": len(line["candidates"])
        }

    print(f"INFO 从fixture复算: baseline={expected_baseline} lines={len(expected_lines)}")

    # 检查产物文件存在
    result_json = out / "bom-result.json"
    report_md = out / "bom-report.md"
    if not check(result_json.is_file(), "产物目录有 bom-result.json"):
        return 1
    if not check(report_md.is_file(), "产物目录有 bom-report.md"):
        return 1

    # 检查 result JSON
    try:
        result = json.loads(result_json.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        check(False, "bom-result.json 是有效 JSON", str(exc))
        return 1

    check("baseline_total" in result, "result 有 baseline_total 字段")
    check("proposed_total" in result, "result 有 proposed_total 字段")
    check("saving" in result, "result 有 saving 字段")
    check("lines" in result and isinstance(result["lines"], list), "result 有 lines 数组")

    # 检查 as_of 与 currency
    check(result.get("as_of") == fixture["as_of"], f"as_of 匹配 fixture", f"{result.get('as_of')}")
    check(result.get("currency") == "CNY", "currency 是 CNY")
    check(result.get("tax_basis") == "tax_included", "tax_basis 是 tax_included")

    # 检查行数
    if not check(len(result["lines"]) == len(expected_lines), f"lines 行数", f"{len(result['lines'])} vs {len(expected_lines)}"):
        return 1

    # 逐行检查
    result_baseline = Decimal(0)
    result_proposed = Decimal(0)
    for rline in result["lines"]:
        lid = rline["line_id"]
        if lid not in expected_lines:
            check(False, f"line_id {lid} 不在 fixture 里")
            continue
        exp = expected_lines[lid]

        check(rline["quantity"] == exp["quantity"], f"{lid} quantity", f"{rline['quantity']}")
        check(rline["original"]["part"] == exp["original_part"], f"{lid} original part")
        check(len(rline["candidates"]) == exp["candidate_count"], f"{lid} candidates 数量", f"{len(rline['candidates'])}")

        # 复算 baseline_cost
        baseline_cost = exp["quantity"] * exp["original_amount"]
        check(Decimal(rline["baseline_cost"]) == baseline_cost, f"{lid} baseline_cost", f"{rline['baseline_cost']} == {baseline_cost}")
        result_baseline += Decimal(rline["baseline_cost"])
        result_proposed += Decimal(rline["proposed_cost"])

        # 检查 substitution_proposed 和 eligible 逻辑
        has_eligible = any(c["eligible_on_supplied_evidence"] for c in rline["candidates"])
        if rline["substitution_proposed"]:
            check(has_eligible, f"{lid} substitution_proposed=True 但无 eligible 候选")

        # 检查候选 blocker 逻辑：任何 fail status 必须有 blocker
        for cidx, cand in enumerate(rline["candidates"]):
            for chk in cand["checks"]:
                if chk["status"] == "fail":
                    check("hard_constraint_failed" in cand["blockers"],
                          f"{lid} cand{cidx} {cand['part'][:20]} fail status 需有 hard_constraint_failed blocker")
            if cand["compatibility"]["status"] == "failed":
                check("compatibility_failed" in str(cand["blockers"]),
                      f"{lid} cand{cidx} {cand['part'][:20]} compatibility failed 需有 blocker")
            if cand["compatibility"]["status"] != "verified":
                check(not cand["eligible_on_supplied_evidence"],
                      f"{lid} cand{cidx} {cand['part'][:20]} compatibility 非 verified 不能 eligible")

    # 检查总计
    check(Decimal(result["baseline_total"]) == expected_baseline, "baseline_total 复算一致",
          f"{result['baseline_total']} == {expected_baseline}")
    check(Decimal(result["baseline_total"]) == result_baseline, "baseline_total 与逐行累计一致")
    check(Decimal(result["proposed_total"]) == result_proposed, "proposed_total 与逐行累计一致")

    saving = Decimal(result["baseline_total"]) - Decimal(result["proposed_total"])
    check(Decimal(result["saving"]) == saving, "saving 计算正确", f"{result['saving']} == {saving}")

    # 检查 report markdown
    report = report_md.read_text(encoding="utf-8")
    check("35708" in report or "35,708" in report, "report 含 baseline 总额 35708")
    check("L1-GPU" in report, "report 含 L1-GPU")
    check("4090" in report, "report 含候选 4090")
    check("5080" in report, "report 含候选 5080")
    check("5090" in report, "report 含候选 5090")
    check("待测" in report or "pending" in report or "unknown" in report, "report 含待测/pending状态")
    check(len(report) >= 500, "report 长度合理", f"{len(report)} chars")

    # 最终汇总
    passed = sum(1 for ok, _ in results if ok)
    total = len(results)
    print(f"\nSUMMARY {passed}/{total} passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
