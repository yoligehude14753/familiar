# Check source-grounded graph replay against independent retention requirements.
# Run: python3 -I check_replay.py --input /absolute/input.json
# Requires Python 3.10+ standard library and caller-authorized JSON, no model service.
"""Exact evidence checking, not natural-language entailment or a graph compressor."""
import argparse
import hashlib
import json
from pathlib import Path
import sys


class InvalidInput(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise InvalidInput(message)


def rows(value, label):
    require(isinstance(value, list), f"{label} must be a list")
    result = {}
    for item in value:
        require(isinstance(item, dict), f"{label} item must be an object")
        key = item.get("id")
        require(isinstance(key, str) and bool(key.strip()), f"{label} id required")
        require(key not in result, f"duplicate {label} id: {key}")
        result[key] = item
    return result


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def check(document):
    require(isinstance(document, dict), "input must be an object")
    require(document.get("schema_version") == 1, "schema_version must be 1")
    sources = rows(document.get("sources"), "sources")
    require(bool(sources), "sources cannot be empty")
    for source in sources.values():
        require(isinstance(source.get("text"), str) and bool(source["text"]), "source text required")
        require(isinstance(source.get("at"), str) and bool(source["at"].strip()), "source at required")
    original, replay = document.get("original"), document.get("replay")
    requirements = document.get("requirements")
    require(isinstance(original, dict) and isinstance(replay, dict), "original and replay objects required")
    require(isinstance(requirements, dict), "independent requirements required")
    for graph in (original, replay):
        require(isinstance(graph.get("checkpoint"), str) and bool(graph["checkpoint"].strip()), "checkpoint required")
    original_facts = rows(original.get("facts"), "original facts")
    original_edges = rows(original.get("edges"), "original edges")
    replay_facts = rows(replay.get("facts"), "replay facts")
    replay_edges = rows(replay.get("edges"), "replay edges")
    require(bool(original_facts), "original facts cannot be empty")

    def citation_errors(item, fact=False):
        errors = []
        text, refs = item.get("text"), item.get("refs")
        if not isinstance(text, str) or not text.strip():
            errors.append("text_required")
        if not isinstance(refs, list) or not refs:
            return errors + ["references_required"]
        matched = False
        for ref in refs:
            if not isinstance(ref, dict):
                errors.append("invalid_reference")
                continue
            source = sources.get(ref.get("source_id")) if isinstance(ref.get("source_id"), str) else None
            start, end, quote = ref.get("start"), ref.get("end"), ref.get("quote")
            valid = (source is not None and type(start) is int and type(end) is int
                     and 0 <= start < end <= len(source["text"]) and isinstance(quote, str)
                     and source["text"][start:end] == quote)
            if not valid:
                errors.append("quote_mismatch")
                continue
            matched = matched or quote == text
            if fact and item.get("at") != source["at"]:
                errors.append("time_mismatch")
        if not matched:
            errors.append("text_not_exact_quote")
        return errors

    for fact in original_facts.values():
        require(not citation_errors(fact, True), f"invalid original fact: {fact['id']}")
    for edge in original_edges.values():
        require(not citation_errors(edge), f"invalid original edge evidence: {edge['id']}")
        require(isinstance(edge.get("relation"), str) and bool(edge["relation"].strip()), "original edge relation required")
        require(isinstance(edge.get("from"), str) and edge["from"] in original_facts
                and isinstance(edge.get("to"), str) and edge["to"] in original_facts,
                f"invalid original edge endpoints: {edge['id']}")

    wanted = {}
    for kind, known in (("facts", original_facts), ("edges", original_edges)):
        ids = requirements.get(kind)
        require(isinstance(ids, list) and all(isinstance(i, str) for i in ids), f"requirements.{kind} must be ID list")
        require(len(ids) == len(set(ids)), f"duplicate requirements.{kind}")
        require(set(ids) <= known.keys(), f"unknown requirements.{kind}")
        wanted[kind] = set(ids)
    require(bool(wanted["facts"] or wanted["edges"]), "retention requirements cannot be empty")
    # Requiring an edge also requires both endpoints, even if omitted from facts list.
    for key in wanted["edges"]:
        wanted["facts"].update((original_edges[key]["from"], original_edges[key]["to"]))

    failures = []
    traces = []
    def fail(code, kind, key):
        failures.append({"code": code, "kind": kind, "id": key})
    if replay["checkpoint"] != original["checkpoint"]:
        fail("checkpoint_mismatch", "graph", replay["checkpoint"])
    for kind, current, baseline in (("facts", replay_facts, original_facts), ("edges", replay_edges, original_edges)):
        for key in sorted(wanted[kind] - current.keys()):
            fail("missing_required_" + kind[:-1], kind, key)
        for key, item in current.items():
            errors = citation_errors(item, kind == "facts")
            if key not in baseline:
                errors.append("unsupported_id")
            elif item != baseline[key]:
                errors.append("changed_original_record")
            if kind == "edges":
                for endpoint in (item.get("from"), item.get("to")):
                    if not isinstance(endpoint, str) or endpoint not in replay_facts:
                        errors.append("dangling_endpoint")
            for error in sorted(set(errors)):
                fail(error, kind, key)
            traces.append({"kind": kind, "id": key, "traceable": not errors,
                           "refs": item.get("refs"), "at": item.get("at")})

    # Measure complete evidence-bearing request representations with the same encoding.
    # Requirements are the checker oracle and are excluded from both request sizes.
    original_bytes = len(encoded({"sources": list(sources.values()), "graph": original}))
    replay_bytes = len(encoded(replay))
    return {
        "schema_version": 1,
        "scope": "local_algorithm_only",
        "input_sha256": hashlib.sha256(encoded(document)).hexdigest(),
        "requirements_sha256": hashlib.sha256(encoded(requirements)).hexdigest(),
        "consistency": {"passed": not failures, "failures": failures, "traces": traces},
        "retention": {kind: {"required": len(wanted[kind]),
                               "present": len(wanted[kind] & current.keys())}
                      for kind, current in (("facts", replay_facts), ("edges", replay_edges))},
        "size": {"unit": "utf8_bytes_canonical_json", "original_bytes": original_bytes,
                 "replay_bytes": replay_bytes, "reduction_fraction": 1 - replay_bytes / original_bytes,
                 "used_for_consistency": False},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = check(json.loads(args.input.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"status": "invalid_input", "error": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["consistency"]["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
