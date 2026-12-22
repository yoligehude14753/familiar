# Search an explicitly approved read-only solution corpus with line citations.
# Run: python3 -I scripts/match_solutions.py --requirements REQUIREMENTS.json --solutions READ_ONLY_ROOT --out RESULT.json
# Needs Python 3.11+. No model, network, video, or corpus mutation.
import argparse
import json
import re
from pathlib import Path

ALLOWED = {".md", ".txt"}
TOKEN = re.compile(r"[\w-]+", re.UNICODE)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--requirements", type=Path, required=True, help="User-authorized JSON with hard_constraints and preferred_criteria")
    p.add_argument("--solutions", type=Path, required=True, help="Approved read-only corpus root")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    root = a.solutions.resolve(strict=True)
    if not root.is_dir(): raise ValueError("solution root must be a directory")
    requirements_path = a.requirements.resolve(strict=True)
    output_path = a.out.resolve()
    if output_path == requirements_path or (a.out.exists() and a.out.samefile(requirements_path)):
        raise ValueError("output must not overwrite the requirements file")
    if output_path.is_relative_to(root):
        raise ValueError("output must stay outside the read-only solution corpus")
    req = json.loads(requirements_path.read_text(encoding="utf-8"))
    hard = req.get("hard_constraints")
    preferred = req.get("preferred_criteria", [])
    if not isinstance(hard, list) or not hard or any(not isinstance(x, str) or not x.strip() for x in hard):
        raise ValueError("requirements must contain non-empty explicit hard_constraints")
    if not isinstance(preferred, list) or any(not isinstance(x, str) for x in preferred):
        raise ValueError("preferred_criteria must be a list of strings")
    docs = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink(): raise ValueError("symlinks are not followed in the approved corpus")
        if path.is_file() and path.suffix.lower() in ALLOWED:
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root): raise ValueError("corpus path escaped approved root")
            raw = path.read_text(errors="replace", encoding="utf-8")
            docs.append((path, raw.splitlines()))
    results = []
    for constraint in hard + preferred:
        phrase = " ".join(TOKEN.findall(constraint.casefold()))
        evidence = []
        for path, lines in docs:
            for number, line in enumerate(lines, 1):
                normalized = " ".join(TOKEN.findall(line.casefold()))
                if phrase and phrase in normalized:
                    evidence.append({"file": path.relative_to(root).as_posix(), "line": number, "excerpt": line[:500]})
        results.append({"constraint": constraint, "kind": "hard" if constraint in hard else "preferred",
                        "status": "candidate_evidence_found" if evidence else "unknown",
                        "evidence": evidence[:20]})
    missing_hard = [r["constraint"] for r in results if r["kind"] == "hard" and r["status"] != "candidate_evidence_found"]
    # Exact text hits are retrieval candidates, never a verified fit or a sales recommendation.
    result = {"mode": "read_only_candidate_retrieval", "run_id": None, "corpus_root": str(root),
              "files_scanned": len(docs), "results": results,
              "recommendation": None,
              "decision": "no_candidate_meets_all_hard_constraints" if missing_hard else "human_review_required",
              "limitations": ["Exact phrase retrieval is not semantic matching", "Every hit requires human verification in its source context",
                              "No hard-constraint satisfaction or business recommendation is asserted", "Unsupported PDF, DOCX and scanned documents are not read"],
              "blockers": [] if docs else ["Approved read-only solution corpus contains no supported text files"]}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"files_scanned": len(docs), "decision": result["decision"],
                      "recommendation": None, "output": str(a.out), "run_id": None}, ensure_ascii=False))

if __name__ == "__main__": main()
