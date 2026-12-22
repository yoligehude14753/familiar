# Work contract

## Job

Turn user-authorized text or supplied structured facts into a reviewable node-and-edge diagram source while preserving the stated relationship direction and conditions.

## Input

- A source document and its version or provenance.
- A requested diagram purpose, audience, scope, granularity, and target format.
- A user-reviewed list of nodes and relationships before any relationship is treated as fact.

## Output

- A Mermaid flowchart source when that format is acceptable.
- A source-to-node/edge mapping, unresolved questions, and any confirmed conditions.
- A rendered view only when a Mermaid-compatible renderer is available and its output has been checked.

## Stops

Pause for clarification when ambiguity could change a node, edge, arrow direction, condition, exception, or ownership boundary. Stop before rendering when the runtime is absent. Do not substitute an unrelated architecture pipeline or claim that source text is a rendered diagram.
