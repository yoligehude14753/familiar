# Acceptance

A candidate is ready for semantic review only when:

- Each node is supported by the supplied source or explicitly marked as a user-approved abstraction.
- Each edge has the correct direction, sequence, condition, and exception according to the source.
- Unresolved relationships are visible as questions and are not silently drawn as facts.
- Every generated node ID is unique, each edge endpoint exists, and labels cannot break Mermaid syntax.
- The source can be re-opened and, when an available renderer is wired in, successfully rendered.
- The rendered image is inspected for missing text, ambiguous routes, clipped labels, and misleading crossings.

Passing the adapter's structural checks proves only that reviewed graph data was serialized. It does not verify source truth, Mermaid parser acceptance, rendering, or visual quality. Those latter checks remain blocked until a renderer is integrated.
