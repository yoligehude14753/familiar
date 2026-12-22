# Analyze an authorized JavaScript source tree and cite evidence, without executing it.
# Run: python3 -I analyze_js.py --root SOURCE --entry RELATIVE_ENTRY --question TEXT --out EMPTY_DIR
# Requires Python 3 standard library. Never run untrusted target code.
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

IMPORT = re.compile(r"(?:import\s+(?:[^'\"]*?\s+from\s+)?|export\s+[^'\"]*?\s+from\s+)[\"']([^\"']+)[\"']|import\(\s*[\"']([^\"']+)[\"']\s*\)")
EXPORT = re.compile(r"\bexport\s+(?:async\s+)?(?:function|class|const|let|var)\s+(\w+)")
CALL = re.compile(r"\b([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*\(")


def analyze(root: Path, entry: Path):
    root = root.resolve(strict=True)
    entry_path = (root / entry).resolve(strict=True)
    if not entry_path.is_relative_to(root) or not entry_path.is_file():
        raise ValueError("entry must resolve to a file under root")
    files = sorted(root.rglob("*.mjs"))
    if not files:
        raise ValueError("no .mjs source files found")
    records, graph = {}, []
    for path in files:
        if not path.resolve().is_relative_to(root):
            continue
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(root).as_posix()
        records[rel] = text
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        imports = []
        for m in IMPORT.finditer(text):
            specifier = m.group(1) or m.group(2)
            if specifier.startswith("."):
                dest = (path.parent / specifier).resolve()
                if dest.is_relative_to(root):
                    imports.append({"specifier": specifier, "target": dest.relative_to(root).as_posix(),
                                    "line": text.count("\n", 0, m.start()) + 1})
        graph.append({"file": rel, "sha256": digest, "imports": imports,
                      "exports": [{"symbol": m.group(1), "line": text.count("\n", 0, m.start()) + 1}
                                  for m in EXPORT.finditer(text)]})
    entry_rel = entry_path.relative_to(root).as_posix()
    reachable, queue = set(), [entry_rel]
    while queue:
        current = queue.pop(0)
        if current in reachable or current not in records:
            continue
        reachable.add(current)
        node = next(g for g in graph if g["file"] == current)
        queue.extend(i["target"] for i in node["imports"])
    evidence = []
    for rel in sorted(reachable):
        text = records[rel]
        for line_no, line in enumerate(text.splitlines(), 1):
            call_names = [m.group(1) for m in CALL.finditer(line)]
            if call_names or IMPORT.search(line) or EXPORT.search(line):
                evidence.append({"file": rel, "line": line_no, "text": line.strip(), "calls": call_names})
    return {"entry": entry_rel, "file_graph": [g for g in graph if g["file"] in reachable],
            "evidence": evidence, "analysis_mode": "static_source_text_only",
            "runtime_observed": False, "target_executed": False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--entry", type=Path, required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    try:
        result = analyze(a.root, a.entry)
        result.update({"status": "static_source_analysis_completed", "run_id": None,
                       "question": a.question, "source_root": str(a.root.resolve()),
                       "limitations": ["Source is not a compiled target", "No runtime observation", "No binary behavior claimed"]})
        lines = ["# Static source analysis", "", f"Question: {a.question}", "",
                 "This report describes source text only. It does not establish runtime behavior.", "", "## Reachable files"]
        for f in result["file_graph"]:
            lines.append(f"- `{f['file']}` sha256 `{f['sha256']}`")
            for edge in f["imports"]: lines.append(f"  - line {edge['line']}: imports `{edge['specifier']}` -> `{edge['target']}`")
        lines.extend(["", "## Evidence", ""])
        for item in result["evidence"]:
            lines.append(f"- `{item['file']}:{item['line']}` `{item['text']}`")
        lines.extend(["", "## Limits", "", *[f"- {x}" for x in result["limitations"]], ""])
        (a.out / "analysis.md").write_text("\n".join(lines), encoding="utf-8")
        code = 0
    except (OSError, ValueError) as exc:
        result, code = {"status": "blocked", "run_id": None, "blockers": [str(exc)],
                        "analysis_mode": "static_source_text_only", "runtime_observed": False}, 2
    (a.out / "receipt.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
