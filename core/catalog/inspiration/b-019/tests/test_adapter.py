from pathlib import Path
import sys

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from reviewed_graph_to_mermaid import render_graph


def test_serializes_confirmed_direction_and_edge_label():
    graph = {
        "direction": "LR",
        "nodes": [{"id": "request", "label": "提交申请"}, {"id": "review", "label": "审批"}],
        "edges": [{"from": "request", "to": "review", "label": "金额 > 100"}],
    }
    assert render_graph(graph) == (
        'flowchart LR\n'
        '    request["提交申请"]\n'
        '    review["审批"]\n'
        '    request -->|金额 > 100| review\n'
    )


def test_escapes_mermaid_label_delimiters():
    graph = {
        "nodes": [{"id": "a", "label": 'say "yes" & keep | going'}, {"id": "b", "label": "end"}],
        "edges": [{"from": "a", "to": "b", "label": "then | now"}],
    }
    source = render_graph(graph)
    assert 'a["say #quot;yes#quot; #amp; keep #124; going"]' in source
    assert "a -->|then #124; now| b" in source


@pytest.mark.parametrize(
    "graph, message",
    [
        ({"nodes": [], "edges": []}, "nodes must be a non-empty array"),
        ({"nodes": [{"id": "a-b", "label": "A"}], "edges": []}, "Mermaid-safe identifier"),
        ({"nodes": [{"id": "a", "label": "A"}, {"id": "a", "label": "Again"}], "edges": []}, "duplicate node id"),
        ({"nodes": [{"id": "a", "label": "A"}], "edges": [{"from": "a", "to": "missing"}]}, "unknown node"),
        ({"direction": ["LR"], "nodes": [{"id": "a", "label": "A"}], "edges": []}, "direction must be one of"),
        ({"nodes": [{"id": "a", "label": "A"}], "edges": [{"from": [], "to": "a"}]}, "unknown node"),
        ({"nodes": [{"id": "a", "label": "A\nB"}], "edges": []}, "control characters"),
    ],
)
def test_rejects_unreviewable_or_unsafe_graph(graph, message):
    with pytest.raises(ValueError, match=message):
        render_graph(graph)


import json
import os
import shutil

from reviewed_graph_to_mermaid import check_svg, find_chrome, render_svg

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = json.loads((ROOT / "fixtures/expected.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("key", ["procurement", "reimbursement"])
def test_recorded_render_matches_independent_expectation(key):
    graph = json.loads((ROOT / f"fixtures/{key}.graph.json").read_text(encoding="utf-8"))
    result = check_svg((ROOT / f"references/local-run/{key}.svg").read_text(encoding="utf-8"), graph, EXPECTED[key])
    assert result["pass"], result["checks"]
    assert (ROOT / f"references/local-run/{key}.mmd").read_text(encoding="utf-8") == render_graph(graph)


def test_check_detects_wrong_reject_target():
    graph = json.loads((ROOT / "fixtures/reimbursement.graph.json").read_text(encoding="utf-8"))
    expected = dict(EXPECTED["reimbursement"], edges=[["R1", "R2"], ["R2", "R3"], ["R3", "R4"], ["R4", "R5"], ["R2", "R1"], ["R3", "R2"]])
    result = check_svg((ROOT / "references/local-run/reimbursement.svg").read_text(encoding="utf-8"), graph, expected)
    assert not result["checks"]["edges"]


def test_pending_and_shape_serialization():
    source = render_graph(json.loads((ROOT / "fixtures/procurement.graph.json").read_text(encoding="utf-8")))
    assert 'P2{"' in source and "P2 -.->|驳回| P1" in source and "class P6 pending" in source


def test_live_render_when_chrome_available():
    try:
        chrome = find_chrome()
    except FileNotFoundError:
        pytest.skip("Chrome unavailable")
    graph = json.loads((ROOT / "fixtures/procurement.graph.json").read_text(encoding="utf-8"))
    result = check_svg(render_svg(render_graph(graph), chrome), graph, EXPECTED["procurement"])
    assert result["pass"], result["checks"]


def test_render_rejects_invalid_mermaid():
    try:
        chrome = find_chrome()
    except FileNotFoundError:
        pytest.skip("Chrome unavailable")
    with pytest.raises(RuntimeError, match="render failed"):
        render_svg("flowchart TD\n    A[[[ --> \n", chrome)
