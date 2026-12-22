# Acceptance Checks

A report is eligible to describe a model-only difference only when every check below holds:

- Both arms refer to byte-identical input, Prompt, node Schema and independent checks, with identical named versions and target duration.
- Each route-evidence record identifies the requested and resolved model, a reason, timestamp and matching catalog hash; the resolved ID is in that catalog. This is trace consistency, not external authentication.
- Parameter hashes match the supplied parameter objects. Any arm parameter difference blocks model-only comparison and names the affected key.
- Every attempt is retained in order. A fallback attempt requires the explicit fallback allow-list; the result is attributed to its resolved model.
- Transport, structured-output and node-check states are derived independently. A status failure, HTTP failure, schema failure or failed independent check cannot qualify a node.
- Cache hits and unknown cache status remain separate from uncached eligible attempts. Failed and cancelled attempts remain in counts and are never converted to zero-cost success.
- Missing token or cost values remain null. Reported token arithmetic and raw file hashes validate.
- Bundle artifact paths remain local, regular files within the bundle root; symlinks, traversal and byte tampering are rejected.
- Imported evidence and synthetic unit-test values are not represented as provider-authenticated runs, authorized public fixtures, final video quality, or Familiar runs.

The deterministic check pass fraction is a mechanical acceptance aid for the exact supplied checks. It is not a weighted aesthetic score or a ranking. Human inspection of rendered timeline, QC and final video is still required for any final-quality conclusion.
