"""Trace reachable dependents in an explicitly supplied directed graph.
Run: python3 -I trace_dependencies.py GRAPH.json
Input keys: changed_ids and edges[{upstream,downstream}].
"""
import json
import sys
from collections import defaultdict, deque
from pathlib import Path


def trace(data):
    if not isinstance(data, dict):
        raise ValueError("Input must be an object")
    ids = data["changed_ids"]
    edges = data["edges"]
    if not isinstance(ids, list) or not ids or any(not isinstance(x, str) or not x for x in ids):
        raise ValueError("changed_ids must be a nonempty array of string IDs")
    changed = set(ids)
    if not isinstance(edges, list):
        raise ValueError("Provide an edges array")
    unknown = data.get("unknown_dependency_ids", [])
    if not isinstance(unknown, list) or any(not isinstance(x, str) or not x for x in unknown):
        raise ValueError("unknown_dependency_ids must be an array of string IDs")
    graph = defaultdict(set)
    for edge in edges:
        if not isinstance(edge, dict) or any(not isinstance(edge.get(k), str) or not edge[k] for k in ("upstream", "downstream")):
            raise ValueError("Each dependency edge requires string upstream and downstream IDs")
        graph[edge["upstream"]].add(edge["downstream"])
    visited = set(changed)
    queue = deque(sorted(changed))
    paths = {node: [node] for node in changed}
    while queue:
        upstream = queue.popleft()
        for node in sorted(graph[upstream]):
            if node not in visited:
                visited.add(node)
                paths[node] = paths[upstream] + [node]
                queue.append(node)
    affected = sorted(visited - changed)
    return {"changed_ids": sorted(changed), "candidate_downstream_ids": affected,
            "candidate_paths": {node: paths[node] for node in affected},
            "unknown_dependency_ids": sorted(set(unknown)),
            "coverage_status": "unverified", "receipt_status": "unconfirmed",
            "status": "candidate_paths_only", "dependency_source_verified": False,
            "synchronization_status": "not_attempted",
            "warning": "Reachability covers only supplied edges. This does not prove graph completeness or engineering impact."}


if __name__ == "__main__":
    try:
        result = trace(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    except (IndexError, OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "input_rejected", "error": str(exc)}, ensure_ascii=False))
        raise SystemExit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
