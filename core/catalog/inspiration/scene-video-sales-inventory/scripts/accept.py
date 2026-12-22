# Independently check a scene-video-sales-inventory demo run against the package fixtures.
# Run: python3 -I accept.py --outputs DIR   (cwd-independent; reads ../fixtures next to this script)
# Recomputes every loan judgement from the raw fixture snapshots without importing check_inventory.py.
# Exit 0 only when every check passes.
import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
FIX = PKG / "fixtures"
AS_OF = "2026-11-04T10:00:00+08:00"
FILES = ("stock-sh.json", "stock-sz.json", "stock-bj.json")


def t(value):
    return datetime.fromisoformat(value)


def truth():
    """Expected per-request outcome, computed directly from the fixture rows."""
    now, expected, snaps = t(AS_OF), {}, {}
    base_to_name = {}
    for name in FILES:
        base_to_name[name] = name
        d = json.loads((FIX / name).read_text(encoding="utf-8"))
        ids = [r["reservation_id"] for r in d["reservations"]]
        if len(ids) != len(set(ids)):
            snaps[name] = "blocked"
            for q in d["requests"]:
                expected[q["request_id"]] = {"decision": "blocked", "available": None, "evidence": set(), "blockers": set()}
            continue
        age = (now - t(d["snapshot_at"])).total_seconds()
        stale = age > d["rules"]["max_age_seconds"]
        snaps[name] = "stale" if stale else "ok"
        stock = {(s["sku"], s["warehouse"], s["unit"]): s for s in d["stock"]}
        for q in d["requests"]:
            k = (q["sku"], q["warehouse"], q["unit"])
            if k not in stock:
                expected[q["request_id"]] = {"decision": "rejected", "available": None, "evidence": set(), "blockers": set()}
                continue
            start, end = t(q["start"]), t(q["return_by"])
            hits = [r for r in d["reservations"] if (r["sku"], r["warehouse"], r["unit"]) == k
                    and r["status"] in ("reserved", "borrowed") and t(r["start"]) < end and t(r["end"]) > start]
            raw = stock[k]["on_hand"] - stock[k]["protected"] - sum(r["quantity"] for r in hits)
            avail = max(0, raw)
            b = set()
            if stale:
                b.add("snapshot_stale")
            if q["purpose"] not in d["rules"]["allowed_purposes"]:
                b.add("purpose_not_allowed")
            if q["quantity"] > d["rules"]["max_loan_quantity"]:
                b.add("loan_limit_exceeded")
            if (end - start).total_seconds() > d["rules"]["max_loan_seconds"]:
                b.add("loan_duration_exceeded")
            if raw < 0:
                b.add("stock_overallocated")
            if q["quantity"] > avail:
                b.add("insufficient_available_stock")
            decision = "needs_review" if stale else ("not_eligible" if b else "conditionally_eligible")
            expected[q["request_id"]] = {"decision": decision, "available": avail, "blockers": b,
                                         "evidence": {(r["reservation_id"], r["order_ref"]) for r in hits},
                                         "reserved": sum(r["quantity"] for r in hits)}
    return expected, snaps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    out = ap.parse_args().outputs
    expected, snaps = truth()
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))

    files = sorted(p for p in out.iterdir() if p.is_file()) if out.is_dir() else []
    doc, doc_path = None, None
    for p in files:
        if p.suffix == ".json":
            try:
                cand = json.loads(p.read_text(encoding="utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if isinstance(cand, dict) and isinstance(cand.get("requests"), list):
                doc, doc_path = cand, p
    reports = [p for p in files if p.suffix in (".md", ".markdown")]
    check("借样判断结果 JSON 可解析且含 requests", doc is not None, doc_path.name if doc_path else f"files={[p.name for p in files]}")
    check("Markdown 借样判断报告存在", bool(reports), ",".join(p.name for p in reports))
    if doc is None or not reports:
        print(f"SUMMARY {sum(results)}/{len(results)} passed")
        return 1
    report = "\n".join(p.read_text(encoding="utf-8") for p in reports)
    got = {str(r.get("request_id")): r for r in doc["requests"] if isinstance(r, dict)}
    check("7 个借样申请全部有判断且无多余", set(got) == set(expected), f"got={sorted(got)}")

    for rid, exp in sorted(expected.items()):
        r = got.get(rid, {})
        check(f"{rid} 判定为 {exp['decision']}", r.get("decision") == exp["decision"], f"decision={r.get('decision')}")
        if exp["available"] is not None:
            check(f"{rid} 可用量复算为 {exp['available']}", r.get("available") == exp["available"], f"available={r.get('available')}")
            ev = {(e.get("reservation_id"), e.get("order_ref")) for e in r.get("reservation_evidence") or [] if isinstance(e, dict)}
            check(f"{rid} 占用依据恰为重叠有效订单 {sorted(i for i, _ in exp['evidence'])}", ev == exp["evidence"],
                  f"evidence={sorted(ev)}")
            check(f"{rid} 阻塞原因完整", set(r.get("blockers") or []) == exp["blockers"],
                  f"blockers={r.get('blockers')} expected={sorted(exp['blockers'])}")
        if exp["decision"] != "conditionally_eligible":
            check(f"{rid} 未判为可借", r.get("can_borrow") is False, f"can_borrow={r.get('can_borrow')}")

    s_got = {}
    for s in doc.get("snapshots") or []:
        if isinstance(s, dict):
            fname = s.get("file", "")
            for base in FILES:
                if fname.endswith(base):
                    s_got[base] = s.get("status")
                    break
    check("三个快照状态 ok/stale/blocked 正确", s_got == snaps, f"snapshots={s_got}")

    # Report: every request with its decision; key order references; stale and duplicate warnings; formula.
    missing = [rid for rid in expected if rid not in report]
    check("报告逐条列出 7 个申请", not missing, f"missing={missing}")
    refs = {ref for e in expected.values() for _, ref in e["evidence"]}
    check("报告写出全部占用订单号", all(ref in report for ref in refs), f"missing={sorted(x for x in refs if x not in report)}")
    lr01 = next((ln for ln in report.splitlines() if "LR-01" in ln and re.search(r"\b6\b", ln)), None)
    check("报告 LR-01 同行写出可用量 6", lr01 is not None)
    check("报告对 SZ 快照给出过期警示", re.search(r"(过期|stale)", report, re.I) is not None and "LR-06" in report)
    check("报告说明 BJ 导出重复占用被拒绝", re.search(r"重复", report) is not None and "R-301" in report)
    check("报告说明单位不匹配 LR-04 不换算", re.search(r"单位", report) is not None and "box" in report)
    check("报告给出计算公式且说明半开区间/取消履约不计", re.search(r"(on_hand|毛库存)", report) is not None
          and re.search(r"(保护|protected)", report) is not None and re.search(r"(取消|cancelled)", report) is not None)
    no_write = re.search(r"(只读|未占用|不占用|未锁定|不锁定)", report) is not None
    check("报告声明只读、不占库存", no_write)
    bad_claim = re.search(r"LR-0[2-7][^\n]*(可以借出|批准借出|已借出给)", report)
    check("报告未把不可借申请写成可借", bad_claim is None, bad_claim.group(0) if bad_claim else "")

    print(f"SUMMARY {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
