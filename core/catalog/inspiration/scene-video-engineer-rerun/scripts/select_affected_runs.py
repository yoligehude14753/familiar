"""Select runs associated with changed parameter IDs, without running a solver.
Run: python3 -I select_affected_runs.py MANIFEST.json
Input keys: changed_parameter_ids and runs[{run_id,parameter_ids,model_revision}].
"""
import json
import sys
from pathlib import Path


def select(data):
    if not isinstance(data, dict):
        raise ValueError("Input must be an object")
    ids = data["changed_parameter_ids"]
    rows = data["runs"]
    if not isinstance(ids, list) or not ids or any(not isinstance(x, str) or not x.strip() for x in ids):
        raise ValueError("changed_parameter_ids must be a nonempty array of string IDs")
    changed = set(ids)
    if not isinstance(rows, list) or not rows:
        raise ValueError("Provide a nonempty runs array")
    seen = set()
    selected = []
    unresolved = []
    all_refs = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Run rows must be objects")
        run_id = row.get("run_id")
        if not isinstance(run_id, str) or not run_id or run_id in seen or not isinstance(row.get("model_revision"), str) or not row["model_revision"]:
            raise ValueError("Each run needs a unique string run_id and model_revision")
        seen.add(run_id)
        refs_input = row.get("parameter_ids")
        if refs_input is None:
            unresolved.append(run_id)
            continue
        if not isinstance(refs_input, list) or any(not isinstance(x, str) or not x for x in refs_input):
            raise ValueError("parameter_ids must be an array of nonempty string IDs or null for unknown")
        refs = set(refs_input)
        all_refs.update(refs)
        overlap = sorted(changed & refs)
        if overlap:
            selected.append({"run_id": run_id, "model_revision": row["model_revision"], "matching_parameters": overlap})
    return {"selection": selected, "unresolved_run_ids": unresolved,
            "unmatched_parameter_ids": sorted(changed - all_refs),
            "status": "proposed_only", "solver_invoked": False,
            "warning": "Caller-supplied associations are not solver evidence. Verify against native run records."}


if __name__ == "__main__":
    try:
        print(json.dumps(select(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))), ensure_ascii=False, indent=2))
    except (IndexError, OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "input_rejected", "error": str(exc), "solver_invoked": False}, ensure_ascii=False))
        raise SystemExit(2)
