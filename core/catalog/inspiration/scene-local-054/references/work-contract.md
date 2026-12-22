# Work Contract and Input Format

This package accepts a caller-supplied evidence bundle. It does not collect project files, invoke providers, authenticate an origin, or authorize publication. JSON uses UTF-8. Every `path` is relative to the bundle directory; absolute paths, traversal, symlinks, missing files, and hash mismatches are rejected. Hashes are lowercase SHA-256 of raw referenced file bytes. The input bundle itself is a record, not a signed assertion.

## Frozen package

```json
{
  "version": "video-node-route-audit@1",
  "frozen": {
    "node": "node-id",
    "promptVersion": "prompt@revision",
    "schemaVersion": "schema@revision",
    "evaluatorVersion": "video-node-route-audit@1",
    "targetDuration": 12,
    "input": {"path": "input-snapshot.json", "sha256": "..."},
    "prompt": {"path": "prompt.txt", "sha256": "..."},
    "nodeSchema": {"path": "node-schema.json", "sha256": "..."},
    "checks": {"path": "checks.json", "sha256": "..."}
  },
  "arms": []
}
```

The runner requires at least two arms. Each arm supplies a unique `id`, `requestedModel`, object `params`, `allowFallback` boolean, `fallbackRequestedModels` array, a hashed `catalog` file containing model ID strings, and a nonempty `attempts` list. List fallback targets only when fallback is enabled. Attempts are chronological and numbered from 1; an attempt's requested model must match the arm or an explicitly permitted fallback request.

An attempt supplies `attempt`, `requestedModel`, `resolvedModel`, `context`, `paramsHash`, `status` (`success`, `failed`, or `cancelled`), `cache` (`hit`, `miss`, or `unknown`), integer `httpStatus`, nullable string `finishReason` and `errorCode`, `tokens` with nullable nonnegative integer `prompt`, `completion`, `total`, nonnegative `latencyMs`, nullable nonnegative integer `costMicros`, and hashed `routeEvidence`. A returned output is supplied as a hashed JSON file in `output`; omit or set null when unavailable.

`context` must exactly identify the shared frozen node, prompt and schema versions, target duration, evaluator version and hashes for input, prompt, schema and checks. `paramsHash` is SHA-256 over the arm params encoded as sorted-key compact UTF-8 JSON with non-ASCII preserved. Token totals must equal prompt plus completion when all are present.

Route evidence is a referenced JSON object with exact `requestedModel` and `resolvedModel`, nonempty `reason` and `recordedAt`, and `catalogHash` equal to the arm catalog file hash. The resolved ID must appear in that catalog. These local consistency fields do not authenticate provider-side execution. Retain original trace/source paths privately; do not copy private source data into this bundle without permission.

## Supported output schema

The runner intentionally implements a restricted JSON Schema-like subset: `type` (object, array, string, number, integer, boolean, null), `properties`, `required`, `additionalProperties` (boolean), `items`, `enum`, `minItems`, `minimum`, `maximum`. Every schema node requires a supported `type`; array nodes require `items`. Unsupported keywords reject the bundle rather than being ignored. `checks` is an independently authored nonempty array of unique `{id, pointer, equals}` checks. Pointer uses JSON Pointer escaping (`~1` and `~0`). A missing path is a failed check.

## Reporting rules

Four states are derived, not trusted from imported data: non-2xx transport remains `CATALOG_ONLY`; 2xx becomes `TRANSPORT_OK`; schema-valid JSON becomes `STRUCTURED_OK`; only successful attempts passing every independent check become `NODE_QUALIFIED`. An HTTP 2xx with failed/cancelled status never qualifies. A cache hit may show the computed state but is excluded from model comparison eligibility. Failures, cache states, attempts, requested and resolved models stay visible per attempt.

The report never ranks models. It permits a model-only comparison only for identical params, one eligible uncached qualified attempt per arm, and distinct resolved model IDs. Otherwise it reports the parameter keys that differ and keeps the arms separate. Imported evidence hashes establish byte integrity only, not truth or authorship.

## Current evidence boundary

No public fixed video-node input, versioned expected-output checklist, or authorized response fixture was found. The historical Yunwu document and canary reference materials have unverified redistribution rights and are not copied here. The test suite uses ephemeral, synthetic boundary values solely to test the algorithm; they are not a skill demo or valid model-evaluation fixture. The standalone runner is not integrated into a Familiar runtime. Therefore `run_id` remains null, `publish_state` is blocked, Run and Show demo are disabled, and no GIF is supplied.
