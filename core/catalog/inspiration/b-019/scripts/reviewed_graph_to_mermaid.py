"""Serialize user-reviewed graph JSON as Mermaid flowchart source, render it and check the render.

Run: python3 -I scripts/reviewed_graph_to_mermaid.py source GRAPH.json -o OUT.mmd
     python3 -I scripts/reviewed_graph_to_mermaid.py render GRAPH.json --out-dir DIR [--chrome PATH]
     python3 -I scripts/reviewed_graph_to_mermaid.py check DIR/NAME.svg GRAPH.json --expected EXPECTED.json --key NAME
The adapter does not extract relationships from prose. Rendering uses the vendored MIT Mermaid 11.17.2
inside headless Google Chrome, located by --chrome, $CHROME or the standard macOS install path.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any


_NODE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_DIRECTIONS = {"TD", "TB", "BT", "LR", "RL"}
_SHAPES = {"rect": ('["', '"]'), "diamond": ('{"', '"}'), "round": ('(["', '"])')}
VENDOR = Path(__file__).resolve().parent / "vendor" / "mermaid-11.17.2.min.js.gz"
MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def _label(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"{field} must not contain control characters")
    return value.replace("&", "#amp;").replace('"', "#quot;").replace("|", "#124;")


def render_graph(document: dict[str, Any]) -> str:
    """Return Mermaid source for a reviewed graph; fail closed on bad references."""
    if not isinstance(document, dict):
        raise ValueError("graph document must be an object")
    direction = document.get("direction", "TD")
    if not isinstance(direction, str) or direction not in _DIRECTIONS:
        raise ValueError(f"direction must be one of {', '.join(sorted(_DIRECTIONS))}")
    nodes = document.get("nodes")
    edges = document.get("edges")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("nodes must be a non-empty array")
    if not isinstance(edges, list):
        raise ValueError("edges must be an array")

    ids: set[str] = set()
    pending: list[str] = []
    lines = [f"flowchart {direction}"]
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            raise ValueError(f"nodes[{index}] must be an object")
        node_id = node.get("id")
        if not isinstance(node_id, str) or not _NODE_ID.fullmatch(node_id):
            raise ValueError(f"nodes[{index}].id must be a Mermaid-safe identifier")
        if node_id in ids:
            raise ValueError(f"duplicate node id: {node_id}")
        ids.add(node_id)
        shape = node.get("shape", "rect")
        if shape not in _SHAPES:
            raise ValueError(f"nodes[{index}].shape must be one of {', '.join(sorted(_SHAPES))}")
        if node.get("pending") is True:
            pending.append(node_id)
        left, right = _SHAPES[shape]
        lines.append(f"    {node_id}{left}{_label(node.get('label'), f'nodes[{index}].label')}{right}")

    for index, edge in enumerate(edges):
        if not isinstance(edge, dict):
            raise ValueError(f"edges[{index}] must be an object")
        source, target = edge.get("from"), edge.get("to")
        if not isinstance(source, str) or not isinstance(target, str) or source not in ids or target not in ids:
            raise ValueError(f"edges[{index}] references an unknown node")
        style = edge.get("style", "solid")
        if style not in ("solid", "dashed"):
            raise ValueError(f"edges[{index}].style must be solid or dashed")
        arrow = "-.->" if style == "dashed" else "-->"
        label = edge.get("label")
        if label is None or label == "":
            lines.append(f"    {source} {arrow} {target}")
        else:
            lines.append(f"    {source} {arrow}|{_label(label, f'edges[{index}].label')}| {target}")
    if pending:
        lines.append("    classDef pending fill:#ffffff,stroke:#f08c00,stroke-width:3px")
        lines.append(f"    class {','.join(pending)} pending")
    return "\n".join(lines) + "\n"


def find_chrome(explicit: str | None = None) -> str:
    for candidate in (explicit, os.environ.get("CHROME"), MAC_CHROME, shutil.which("google-chrome"), shutil.which("chromium")):
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise FileNotFoundError("Google Chrome or Chromium not found; pass --chrome or set CHROME")


def render_svg(source: str, chrome: str, timeout: int = 120) -> str:
    """Render Mermaid source to SVG markup with headless Chrome and the vendored library."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "mermaid.min.js").write_bytes(gzip.decompress(VENDOR.read_bytes()))
        escaped = source.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        (work / "page.html").write_text(
            '<!doctype html><html><head><meta charset="utf-8"></head><body>'
            f'<pre class="mermaid">{escaped}</pre><script src="mermaid.min.js"></script>'
            '<script>mermaid.initialize({startOnLoad:false,securityLevel:"strict"});'
            'mermaid.run().then(()=>document.body.setAttribute("data-done","1"))'
            '.catch(e=>document.body.setAttribute("data-error",String(e)));</script></body></html>', encoding="utf-8")
        proc = subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                               f"--user-data-dir={work / 'profile'}", "--allow-file-access-from-files",
                               "--virtual-time-budget=15000", "--dump-dom", (work / "page.html").as_uri()],
                              capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        dom = proc.stdout
    if 'data-done="1"' not in dom:
        error = re.search(r'data-error="([^"]*)"', dom)
        raise RuntimeError("Mermaid render failed: " + (error.group(1) if error else f"chrome exit {proc.returncode}"))
    match = re.search(r"<svg\b.*?</svg>", dom, re.S)
    if not match:
        raise RuntimeError("Mermaid render produced no SVG")
    return match.group(0)


def check_svg(svg: str, graph: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any]:
    """Compare the rendered SVG against independently derived expectations."""
    nodes = sorted(set(re.findall(r'id="[^"]*?flowchart-([A-Za-z][A-Za-z0-9_]*)-\d+"', svg)))
    edges = set()
    dashed = set()
    for attrs in re.findall(r"<path\b([^>]*)>", svg):
        found = re.search(r'id="[^"]*?L_([A-Za-z][A-Za-z0-9]*)_([A-Za-z][A-Za-z0-9]*)_\d+"', attrs)
        if found:
            pair = (found.group(1), found.group(2))
            edges.add(pair)
            if "edge-pattern-dotted" in attrs or "edge-pattern-dashed" in attrs:
                dashed.add(pair)
    diamonds = sorted(set(re.findall(r'<g\b[^>]*class="node[^"]*"[^>]*id="[^"]*?flowchart-([A-Za-z0-9_]+)-\d+"[^>]*>\s*<polygon', svg)))
    pending = sorted(set(re.findall(r'<g\b[^>]*class="node[^"]*\bpending\b[^"]*"[^>]*id="[^"]*?flowchart-([A-Za-z0-9_]+)-\d+"', svg)))
    text = re.sub(r"<[^>]+>", " ", svg)
    checks = {
        "nodes": nodes == sorted(expected["nodes"]),
        "edges": edges == {tuple(e) for e in expected["edges"]},
        "dashed_reject_edges": dashed == {tuple(e) for e in expected["dashed"]},
        "diamonds": diamonds == sorted(expected["diamonds"]),
        "pending_marked": pending == sorted(expected["pending"]),
        "required_text": all(t in text for t in expected["required_text"]),
        "forbidden_text_absent": not any(t in text for t in expected["forbidden_text"]),
        "graph_matches_expected_nodes": sorted(n["id"] for n in graph["nodes"]) == sorted(expected["nodes"]),
    }
    return {"nodes": nodes, "edges": sorted(edges), "dashed": sorted(dashed), "diamonds": diamonds, "pending": pending,
            "checks": checks, "pass": all(checks.values()),
            "visual_review": "label legibility and layout still need human review of the PNG"}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    src = sub.add_parser("source")
    src.add_argument("input", type=Path)
    src.add_argument("-o", "--output", type=Path)
    ren = sub.add_parser("render")
    ren.add_argument("input", type=Path)
    ren.add_argument("--out-dir", type=Path, required=True)
    ren.add_argument("--chrome")
    chk = sub.add_parser("check")
    chk.add_argument("svg", type=Path)
    chk.add_argument("input", type=Path)
    chk.add_argument("--expected", type=Path, required=True)
    chk.add_argument("--key", required=True)
    args = parser.parse_args()
    try:
        document = json.loads(args.input.read_text(encoding="utf-8"))
        if args.command == "source":
            result = render_graph(document)
            if args.output:
                args.output.write_text(result, encoding="utf-8")
            else:
                print(result, end="")
            return 0
        if args.command == "render":
            source = render_graph(document)
            name = args.input.name.removesuffix(".graph.json").removesuffix(".json")
            args.out_dir.mkdir(parents=True, exist_ok=True)
            mmd, svg = args.out_dir / f"{name}.mmd", args.out_dir / f"{name}.svg"
            mmd.write_text(source, encoding="utf-8")
            svg.write_text(render_svg(source, find_chrome(args.chrome)), encoding="utf-8")
            print(json.dumps({"mmd": mmd.name, "svg": svg.name, "sha256": {mmd.name: _sha(mmd), svg.name: _sha(svg)},
                              "renderer": "mermaid 11.17.2 in headless Chrome"}, ensure_ascii=False, indent=2))
            return 0
        expected = json.loads(args.expected.read_text(encoding="utf-8"))[args.key]
        result = check_svg(args.svg.read_text(encoding="utf-8"), document, expected)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["pass"] else 1
    except (OSError, json.JSONDecodeError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"command": args.command, "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
