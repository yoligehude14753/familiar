# Check a 文件归档管家 demo run against the confirmation reply in fixtures/demo/确认回复.md.
# Run: python3 -I scripts/accept.py --outputs <dir with archive-report.md, plan.json, receipt.json, undo-check.json>
# Needs Python 3.11+ only; reads fixtures/expected/expected-moves.json next to this package.
import argparse
import hashlib
import json
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--outputs", type=Path, required=True)
    out = p.parse_args().outputs
    expected = json.loads((PACKAGE / "fixtures/expected/expected-moves.json").read_text(encoding="utf-8"))
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print(("PASS " if ok else "FAIL ") + name + (f" | {detail}" if detail else ""))

    def find(name):
        hits = sorted(out.rglob(f"*{name}"))
        return hits[0] if hits else None

    files = {n: find(n) for n in ("archive-report.md", "plan.json", "receipt.json", "undo-check.json")}
    check("产物含核对清单、计划、回执、撤销验证四个文件", all(files.values()),
          ", ".join(n for n, f in files.items() if not f) or "4/4")
    if not all(files.values()):
        print(f"SUMMARY {sum(results)}/{len(results)} passed")
        return 1
    plan = json.loads(files["plan.json"].read_text(encoding="utf-8"))
    receipt = json.loads(files["receipt.json"].read_text(encoding="utf-8"))
    undo = json.loads(files["undo-check.json"].read_text(encoding="utf-8"))
    report = files["archive-report.md"].read_text(encoding="utf-8")
    plan_sha = hashlib.sha256(files["plan.json"].read_bytes()).hexdigest()
    check("回执里的确认 SHA256 等于交付的 plan.json", receipt.get("plan_sha256") == plan_sha, plan_sha[:12])
    moves = {m["source"]: m for m in plan.get("moves", [])}
    check("计划逐文件覆盖全部 11 个文件", set(moves) == set(expected["files"]), f"{len(moves)} 个")
    want_hash = {n: v["sha256"] for n, v in expected["files"].items()}
    check("计划里每个文件的哈希与原件一致", all(moves.get(n, {}).get("sha256") == h for n, h in want_hash.items()))
    wrong = [n for n, v in expected["files"].items() if moves.get(n, {}).get("destination") != v["destination"]]
    check("每个文件的去向符合确认回复", not wrong, "；".join(f"{n}→{moves.get(n, {}).get('destination')}" for n in wrong))
    check("每个文件都写了理由", all(str(m.get("reason", "")).strip() and "unclassified" not in m["reason"] for m in moves.values()))
    check("notes.txt 与空的 新建文本文档.txt 留在原地", all(moves.get(n, {}).get("destination") == n for n in expected["kept"]))
    before, after = receipt.get("manifest_before", {}), receipt.get("manifest_after", {})
    check("整理前后都是 11 个文件，没有删除", len(before) == len(after) == 11, f"{len(before)}→{len(after)}")
    check("内容哈希守恒（同一组哈希）", sorted(before.values()) == sorted(after.values()) == sorted(want_hash.values()))
    check("整理后路径与确认回复一致", after == {v["destination"]: v["sha256"] for v in expected["files"].values()})
    check(f"移动日志恰好 {expected['moved']} 条", len(receipt.get("moves", [])) == expected["moved"], str(len(receipt.get("moves", []))))
    check("两份合同终版都保留，没有合并或改名",
          after.get("合同协议/合同终版.docx") == want_hash["合同终版.docx"] and after.get("合同协议/合同终版(2).docx") == want_hash["合同终版(2).docx"])
    check("撤销在副本上验证：路径和哈希全部还原", undo.get("paths_and_hashes_restored") is True and undo.get("restored_files") == 11)
    check("撤销验证没有动整理结果", undo.get("organized_directory_untouched") is True)
    check("核对清单写出确认 SHA256 和整理后目录", plan_sha in report and "合同协议/合同终版(2).docx" in report)
    print(f"SUMMARY {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
