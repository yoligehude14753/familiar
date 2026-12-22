# Execution contract

The adapter input is JSON with a `nodes` array of `{ "id": string, "label": string }`, an `edges` array of `{ "from": string, "to": string, "label"?: string }`, and an optional `direction` of `TD`, `TB`, `BT`, `LR`, or `RL`. The graph and each relationship must already have been reviewed by the user.

Run from the package directory with Python 3:

```text
python3 scripts/reviewed_graph_to_mermaid.py reviewed-graph.json -o diagram.mmd
```

The script validates IDs, uniqueness, edge endpoints, direction, and label control characters; it escapes Mermaid label delimiters. It emits source only. It does not read source documents, infer graph meaning, call a model, invoke `mmdc`, render, or access Familiar. Do not run it on untrusted downloaded code or treat successful serialization as semantic or visual acceptance.
