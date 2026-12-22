# Archive an explicitly selected copy with a content-backed plan and reversible moves.
# Run: python3 -I archive.py scan|apply|undo --help
# Needs Python 3.11+, existing source files and explicit plan confirmation, no external services.
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import zipfile
import xml.etree.ElementTree as ET


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def inventory(root):
    result = {}
    for p in sorted(root.rglob("*")):
        if p.is_symlink():
            raise ValueError("symbolic links are outside the supported archive contract")
        if p.is_file():
            result[p.relative_to(root).as_posix()] = digest(p)
    return result


def inside(root, rel):
    p = Path(rel)
    if p.is_absolute() or not p.parts or any(x in ("..", ".") for x in p.parts):
        raise ValueError("plan paths must stay inside work copy")
    target = root / p
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("path escapes work copy")
    # Only components inside the work copy matter; system prefixes such as macOS /tmp -> /private/tmp are not plan content.
    if any((root / Path(*p.parts[:i])).is_symlink() for i in range(1, len(p.parts) + 1)):
        raise ValueError("symlink in plan")
    return target


def content(path):
    if path.suffix.lower() in (".txt", ".md", ".csv", ".py"):
        return path.read_text(errors="replace", encoding="utf-8")[:20000]
    if path.suffix.lower() in (".docx", ".xlsx"):
        with zipfile.ZipFile(path) as z:
            members = [n for n in z.namelist() if n == "word/document.xml" or n == "xl/sharedStrings.xml" or n.startswith("xl/worksheets/sheet")]
            if sum(z.getinfo(n).file_size for n in members) > 10_000_000:
                raise ValueError("office extraction size exceeds contract")
            return "\n".join(" ".join(ET.fromstring(z.read(n)).itertext()) for n in members)[:20000]
    return ""


def scan(source, out):
    source, out = source.resolve(), out.resolve()
    if out == source or out.is_relative_to(source) or source.is_relative_to(out):
        raise ValueError("output and source must be disjoint")
    before = inventory(source)
    out.mkdir(parents=True, exist_ok=False)
    shutil.copytree(source, out / "work")
    rows = []
    for rel, sha in before.items():
        p = out / "work" / rel
        rows.append({"source": rel, "sha256": sha, "size": p.stat().st_size,
                     "content_excerpt": content(p), "duplicate_paths": [n for n, h in before.items() if h == sha and n != rel],
                     "destination": rel, "reason": "unclassified, retained until reviewed"})
    plan = {"scope": "work copy only", "source_manifest": before, "moves": rows}
    dump(out / "plan.json", plan)
    dump(out / "source.json", {"path": str(source), "manifest": before})
    print(json.dumps({"files": len(before), "plan": str(out / "plan.json"), "plan_sha256": digest(out / "plan.json")}, ensure_ascii=False))


def apply(run, plan_path, confirmation):
    if digest(plan_path) != confirmation:
        raise ValueError("confirmation must match reviewed plan SHA256")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    work = run / "work"
    before = inventory(work)
    if before != plan["source_manifest"]:
        raise ValueError("work copy changed after scan")
    moves = plan["moves"]
    if len(moves) != len(before) or {m["source"] for m in moves} != set(before):
        raise ValueError("plan must account for every file exactly once")
    targets = set()
    for m in moves:
        src, dst = inside(work, m["source"]), inside(work, m["destination"])
        if m["sha256"] != before[m["source"]] or not m.get("reason"):
            raise ValueError("missing evidence or content hash")
        if str(dst) in targets or (dst != src and dst.exists()):
            raise FileExistsError("destination conflict, nothing moved")
        targets.add(str(dst))
    log_path = run / "moves.json"
    if log_path.exists():
        raise FileExistsError("run already has a movement log")
    log = []
    dump(log_path, log)
    for m in moves:
        src, dst = inside(work, m["source"]), inside(work, m["destination"])
        if src != dst:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.link(src, dst)  # atomic no-clobber creation, same filesystem copy
            src.unlink()
            log.append({"source": m["source"], "destination": m["destination"], "sha256": m["sha256"]})
            dump(log_path, log)
    after = inventory(work)
    if sorted(before.values()) != sorted(after.values()):
        raise ValueError("post-move content conservation failed")
    source = json.loads((run / "source.json").read_text(encoding="utf-8"))
    if inventory(Path(source["path"])) != source["manifest"]:
        raise ValueError("source changed outside adapter")
    dump(run / "receipt.json", {"mode": "local_adapter", "run_id": None, "plan_sha256": confirmation,
         "manifest_before": before, "manifest_after": after, "moves": log,
         "passed_checks": ["scope", "no_overwrite", "count_and_hash_conservation", "source_unchanged"], "undo": "python3 -I scripts/archive.py undo --run " + str(run)})
    print(json.dumps({"moved": len(log), "files": len(after), "receipt": str(run / "receipt.json")}, ensure_ascii=False))


def undo(run):
    work = run / "work"
    log = json.loads((run / "moves.json").read_text(encoding="utf-8"))
    for m in log:
        src, dst = inside(work, m["source"]), inside(work, m["destination"])
        if not dst.is_file() or digest(dst) != m["sha256"] or src.exists():
            raise ValueError("undo conflict or edited content, no automatic overwrite")
    for m in reversed(log):
        src, dst = inside(work, m["source"]), inside(work, m["destination"])
        src.parent.mkdir(parents=True, exist_ok=True)
        os.link(dst, src)
        dst.unlink()
    source = json.loads((run / "source.json").read_text(encoding="utf-8"))
    assert inventory(work) == source["manifest"]
    dump(run / "undo-receipt.json", {"mode": "local_adapter", "run_id": None, "restored_files": len(source["manifest"]), "passed_checks": ["original_paths_and_hashes_restored"]})
    print("original paths and hashes restored")


def unpack(archive, out):
    # Extract a user-supplied zip into a fresh directory; refuses absolute, parent and symlink members.
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("symlink member in archive: " + info.filename)
            target = (out / info.filename).resolve()
            if not target.is_relative_to(out):
                raise ValueError("archive member escapes output: " + info.filename)
        z.extractall(out)
    roots = [p for p in out.iterdir()]
    root = roots[0] if len(roots) == 1 and roots[0].is_dir() else out
    print(json.dumps({"source": str(root), "files": len(inventory(root))}, ensure_ascii=False))


def decide(run, decisions_path):
    # Merge reviewed per-file decisions into plan.json; every file needs a destination and reason, then print the SHA to confirm.
    plan_path = run / "plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    decisions = {d["source"]: d for d in json.loads(decisions_path.read_text(encoding="utf-8"))}
    missing = [m["source"] for m in plan["moves"] if m["source"] not in decisions]
    extra = sorted(set(decisions) - {m["source"] for m in plan["moves"]})
    if missing or extra:
        raise ValueError(f"decisions must cover every scanned file exactly once; missing={missing} unknown={extra}")
    for m in plan["moves"]:
        d = decisions[m["source"]]
        if not str(d.get("destination", "")).strip() or not str(d.get("reason", "")).strip():
            raise ValueError("destination and reason are required for " + m["source"])
        inside(run / "work", d["destination"])
        m["destination"], m["reason"] = d["destination"], d["reason"]
    dump(plan_path, plan)
    moved = [m for m in plan["moves"] if m["destination"] != m["source"]]
    print(json.dumps({"plan": str(plan_path), "plan_sha256": digest(plan_path), "moves": len(moved),
                      "kept": [m["source"] for m in plan["moves"] if m["destination"] == m["source"]]}, ensure_ascii=False))


def report(run, out):
    # Write the deliverables; prove undo on a scratch copy so the organized directory stays as delivered.
    receipt = json.loads((run / "receipt.json").read_text(encoding="utf-8"))
    plan = json.loads((run / "plan.json").read_text(encoding="utf-8"))
    if digest(run / "plan.json") != receipt["plan_sha256"]:
        raise ValueError("plan.json changed after confirmation")
    if inventory(run / "work") != receipt["manifest_after"]:
        raise ValueError("organized directory differs from receipt")
    import tempfile
    with tempfile.TemporaryDirectory(prefix="archive-undo-check-") as tmp:
        scratch = Path(tmp) / "run"
        shutil.copytree(run, scratch)
        undo(scratch)
        undo_receipt = json.loads((scratch / "undo-receipt.json").read_text(encoding="utf-8"))
        restored = inventory(scratch / "work") == plan["source_manifest"]
    out.mkdir(parents=True, exist_ok=True)
    tree = sorted(receipt["manifest_after"])
    undo_check = {"mode": "scratch_copy", "restored_files": undo_receipt["restored_files"],
                  "paths_and_hashes_restored": restored, "organized_directory_untouched": inventory(run / "work") == receipt["manifest_after"]}
    lines = ["# 归档核对清单", "", f"- 确认的计划 SHA256：`{receipt['plan_sha256']}`",
             f"- 文件数：整理前 {len(receipt['manifest_before'])}，整理后 {len(receipt['manifest_after'])}，移动 {len(receipt['moves'])}",
             f"- 内容哈希守恒：{'是' if sorted(receipt['manifest_before'].values()) == sorted(receipt['manifest_after'].values()) else '否'}",
             f"- 撤销验证（在副本上执行，整理结果未动）：恢复 {undo_check['restored_files']} 个文件，路径和哈希{'全部一致' if restored else '不一致'}",
             "", "| 原位置 | 新位置 | 理由 | SHA256 前 12 位 |", "|---|---|---|---|"]
    for m in plan["moves"]:
        lines.append(f"| {m['source']} | {m['destination'] if m['destination'] != m['source'] else '留在原地'} | {m['reason']} | {m['sha256'][:12]} |")
    lines += ["", "## 整理后目录", "", "```", *tree, "```", "",
              "撤销命令：`python3 -I scripts/archive.py undo --run <本次运行目录>`（按 moves.json 逆序还原，目标被改动时拒绝覆盖）。"]
    (out / "archive-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    shutil.copy2(run / "plan.json", out / "plan.json")
    shutil.copy2(run / "receipt.json", out / "receipt.json")
    dump(out / "undo-check.json", undo_check)
    print(json.dumps({"outputs": [str(out / n) for n in ("archive-report.md", "plan.json", "receipt.json", "undo-check.json")],
                      **undo_check}, ensure_ascii=False))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["unpack", "scan", "decide", "apply", "report", "undo"])
    p.add_argument("--archive", type=Path)
    p.add_argument("--source", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--run", type=Path)
    p.add_argument("--plan", type=Path)
    p.add_argument("--decisions", type=Path)
    p.add_argument("--confirmation-sha256")
    a = p.parse_args()
    if a.action == "unpack":
        unpack(a.archive, a.out)
    elif a.action == "scan":
        scan(a.source, a.out)
    elif a.action == "decide":
        decide(a.run, a.decisions)
    elif a.action == "apply":
        apply(a.run, a.plan, a.confirmation_sha256)
    elif a.action == "report":
        report(a.run, a.out)
    else:
        undo(a.run)


if __name__ == "__main__":
    main()
