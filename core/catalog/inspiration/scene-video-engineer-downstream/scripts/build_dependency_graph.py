#!/usr/bin/env python3
"""Extract a dependency graph from Verilog sources and a Makefile, then trace a real change.

Run: python3 -I scripts/build_dependency_graph.py --change fixtures/change-de92ce54.json --out-dir DIR
Steps:
1. Parse module definitions and instantiations from fixtures/*.v (comments stripped, macro
   instantiations resolved through `define defaults and reported as unknown alternatives).
2. Parse file-level build rules from fixtures/picosoc-Makefile.
3. Map the change hunks to the enclosing module of the post-change picorv32.v.
4. Cross-check module edges with the instance tree Icarus Verilog elaborates for each top that
   elaborates without vendor primitives.
5. Trace downstream candidates with trace_dependencies.trace.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
FIXTURES = PACKAGE / "fixtures"
SOURCES = ("picorv32.v", "picosoc.v", "simpleuart.v", "spimemio.v", "hx8kdemo.v", "icebreaker.v")
RTL_SHA256 = "0836050971b3c6cdd28ac3b1e5719a67fb645161912bef1e472e63995ceb0622"
KEYWORDS = {"module", "endmodule", "input", "output", "inout", "wire", "reg", "integer", "assign", "always",
            "initial", "if", "else", "for", "case", "begin", "end", "function", "task", "generate", "localparam",
            "parameter", "genvar", "while", "repeat", "return",
            "assert", "assume", "restrict", "cover"}
_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
_MODULE = re.compile(r"^\s*module\s+([A-Za-z_]\w*)", re.M)
_END = re.compile(r"^\s*endmodule\b", re.M)
_INST = re.compile(r"^[ \t]*(`?[A-Za-z_]\w*)(?:[ \t]*#[ \t]*\(|[ \t]+([A-Za-z_]\w*)[ \t]*\()", re.M)
_DEFINE = re.compile(r"^\s*`define\s+([A-Za-z_]\w*)\s+([A-Za-z_]\w*)\s*$", re.M)
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.M)


def _tracer():
    spec = importlib.util.spec_from_file_location("trace_dependencies", PACKAGE / "scripts/trace_dependencies.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _blank_comments(text: str) -> str:
    """Remove comments but keep line numbers stable."""
    return _COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def parse_modules(paths: list[Path]) -> tuple[dict, list[dict], list[dict]]:
    """Return {module: {file, start, end}}, instantiation edges and macro instantiations."""
    modules: dict[str, dict] = {}
    raw_instances = []
    defines: dict[str, list[tuple[str, str]]] = {}
    for path in paths:
        text = _blank_comments(path.read_text(encoding="utf-8"))
        for match in _DEFINE.finditer(text):
            defines.setdefault(match.group(1), []).append((path.name, match.group(2)))
        starts = [(m.start(), m.group(1)) for m in _MODULE.finditer(text)]
        ends = [m.start() for m in _END.finditer(text)]
        if len(starts) != len(ends):
            raise ValueError(f"{path.name}: unbalanced module/endmodule")
        for (start, name), end in zip(starts, ends):
            if name in modules:
                raise ValueError(f"module {name} defined twice")
            modules[name] = {"file": path.name, "start_line": text.count("\n", 0, start) + 1,
                             "end_line": text.count("\n", 0, end) + 1}
            body = text[start:end]
            for inst in _INST.finditer(body, pos=len(name) + 7):
                kind = inst.group(1)
                if kind in KEYWORDS:
                    continue
                raw_instances.append({"parent": name, "child": kind, "file": path.name,
                                      "line": text.count("\n", 0, start + inst.start(1)) + 1})
    edges, macros = [], []
    for inst in raw_instances:
        child = inst["child"]
        if child.startswith("`"):
            options = sorted({value for _, value in defines.get(child[1:], [])})
            if not options:
                raise ValueError(f"macro {child} has no `define")
            macros.append({**inst, "macro": child[1:], "definitions": [
                {"file": file, "value": value} for file, value in defines[child[1:]]]})
            for value in options:
                edges.append({**inst, "child": value, "via_macro": child[1:]})
        else:
            edges.append(inst)
    return modules, edges, macros


def parse_makefile(path: Path) -> list[dict]:
    rules = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line or line[0] in "\t #" or "=" in line.split(":", 1)[0]:
            continue
        match = re.match(r"^([^:\s]+)\s*:(?!=)\s*(.*)$", line)
        if not match or match.group(1).startswith("."):
            continue
        prereqs = [Path(item).name for item in match.group(2).split()]
        rules.append({"target": match.group(1), "prereqs": prereqs, "line": number})
    return rules


def changed_modules(change: dict, modules: dict) -> list[dict]:
    hits = []
    for item in change["files"]:
        for match in _HUNK.finditer(item["patch"]):
            start, length = int(match.group(1)), int(match.group(2) or 1)
            owners = sorted(name for name, info in modules.items() if info["file"] == Path(item["filename"]).name
                            and info["start_line"] <= start and start + length - 1 <= info["end_line"])
            if len(owners) != 1:
                raise ValueError(f"hunk +{start},{length} in {item['filename']} is not inside exactly one module")
            hits.append({"file": Path(item["filename"]).name, "new_start": start, "new_length": length, "module": owners[0]})
    return hits


def elaborated_edges(top: str, files: list[str], work: Path) -> dict:
    binary = work / f"{top}.vvp"
    result = subprocess.run(["iverilog", "-g2005", "-s", top, "-o", str(binary), *[f"fixtures/{f}" for f in files]],
                            capture_output=True, text=True, check=False, cwd=PACKAGE, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        missing = sorted(set(re.findall(r"Unknown module type: (\w+)", result.stderr)))
        return {"top": top, "status": "not_elaborated", "missing_modules": missing}
    scopes = {}
    for line in binary.read_text(encoding="utf-8", errors="replace").splitlines():
        match = re.match(r'^(S_0x[0-9a-f]+) \.scope (module|generate|task|function|begin|fork), "[^"]*" "([^"]*)".*?(?:, (S_0x[0-9a-f]+))?;$', line)
        if match:
            scopes[match.group(1)] = {"kind": match.group(2), "type": match.group(3), "parent": match.group(4)}

    def module_parent(sid):
        parent = scopes[sid]["parent"]
        while parent and scopes[parent]["kind"] != "module":
            parent = scopes[parent]["parent"]
        return scopes[parent]["type"] if parent else None

    edges = sorted({(module_parent(sid), info["type"]) for sid, info in scopes.items()
                    if info["kind"] == "module" and module_parent(sid)})
    return {"top": top, "status": "elaborated", "edges": [list(edge) for edge in edges]}


def build(change_path: Path, out_dir: Path) -> dict:
    if not shutil.which("iverilog"):
        raise RuntimeError("iverilog not found on PATH")
    if sha256(FIXTURES / "picorv32.v") != RTL_SHA256:
        raise RuntimeError("fixtures/picorv32.v does not match the pinned upstream hash")
    change = json.loads(change_path.read_text(encoding="utf-8"))
    modules, module_edges, macros = parse_modules([FIXTURES / name for name in SOURCES])
    rules = parse_makefile(FIXTURES / "picosoc-Makefile.txt")
    hits = changed_modules(change, modules)
    defined = set(modules)
    unknown = sorted({edge["child"] for edge in module_edges if edge["child"] not in defined})
    soc = ["spimemio.v", "simpleuart.v", "picosoc.v", "picorv32.v"]
    with tempfile.TemporaryDirectory(prefix="pv32-graph-") as tmp:
        checks = [elaborated_edges("picosoc", soc, Path(tmp)),
                  elaborated_edges("picorv32_axi", ["picorv32.v"], Path(tmp)),
                  elaborated_edges("picorv32_wb", ["picorv32.v"], Path(tmp)),
                  elaborated_edges("hx8kdemo", ["hx8kdemo.v", *soc], Path(tmp)),
                  elaborated_edges("icebreaker", ["icebreaker.v", *soc], Path(tmp))]
    static = {(edge["parent"], edge["child"]) for edge in module_edges}
    mismatches = []
    for check in checks:
        if check["status"] == "elaborated":
            for parent, child in check["edges"]:
                if (parent, child) not in static:
                    mismatches.append({"top": check["top"], "edge": [parent, child]})
    if mismatches:
        raise RuntimeError(f"static instance edges disagree with iverilog elaboration: {mismatches}")
    edges = [{"upstream": f"module:{e['child']}", "downstream": f"module:{e['parent']}"} for e in module_edges]
    edges += [{"upstream": f"file:{prereq}" if prereq.endswith(".v") and prereq in SOURCES else f"target:{prereq}",
               "downstream": f"target:{rule['target']}"} for rule in rules for prereq in rule["prereqs"]]
    changed_ids = sorted({f"module:{hit['module']}" for hit in hits} | {f"file:{hit['file']}" for hit in hits})
    graph = {"changed_ids": changed_ids, "edges": edges,
             "unknown_dependency_ids": [f"module:{name}" for name in unknown]}
    traced = _tracer().trace(graph)
    module_impact = [node for node in traced["candidate_downstream_ids"] if node.startswith("module:")]
    target_impact = [node for node in traced["candidate_downstream_ids"] if node.startswith("target:")]
    unaffected = sorted(f"module:{name}" for name in defined if f"module:{name}" not in module_impact
                        and f"module:{name}" not in changed_ids)
    out_dir.mkdir(parents=True, exist_ok=True)
    extracted = {"schema_version": 1, "change": {"sha": change["sha"], "html_url": change["html_url"], "hunks": hits},
                 "modules": modules, "instantiations": module_edges, "macro_instantiations": macros,
                 "make_rules": rules, "elaboration_checks": checks, "graph": graph}
    (out_dir / "dependency-graph.json").write_text(json.dumps(extracted, indent=2) + "\n", encoding="utf-8")
    report = {**traced, "module_impact": module_impact, "build_target_impact": target_impact,
              "unaffected_modules": unaffected, "change_sha": change["sha"],
              "coverage_note": "Graph covers the six fixture sources and the picosoc Makefile only. Vendor primitives are listed as unknown."}
    (out_dir / "impact-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return {"status": "traced", "changed_ids": changed_ids, "module_impact": module_impact,
            "build_target_impact": target_impact, "unknown_dependency_ids": graph["unknown_dependency_ids"],
            "elaboration": {c["top"]: c["status"] for c in checks},
            "outputs": {name: sha256(out_dir / name) for name in ("dependency-graph.json", "impact-report.json")}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--change", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        summary = build(args.change, args.out_dir)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
