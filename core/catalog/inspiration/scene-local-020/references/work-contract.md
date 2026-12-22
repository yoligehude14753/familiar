# Work contract

## Run the local checker

Run from any directory with explicit absolute paths:

```sh
python3 -I /path/to/scene-local-020/scripts/verify_self_report.py \
  --input /authorized/input.json \
  --evidence-root /authorized/execution-records \
  --output /authorized/analysis.json
```

Only the input file and named record files are read. The caller grants access to the evidence root. Record paths must be relative to that root, with no parent traversal or symlinks. The output parent must already exist. The command does not execute commands from input, collect evidence, call models, or access the network. Exit 0 means the analysis completed, including unknown/fail/conflict outcomes. Invalid top-level input or output errors exit 2 and emit an error JSON on stderr. Missing or invalid evidence records become unknown with an audit reason.

## Input fields

The input is one JSON object with these fields. No runnable sample is distributed because no authorized public fixture has been confirmed.

A claim is `{id, quote, claimed_outcome, criterion_ids}`. The quote must occur literally in `self_report`. `claimed_outcome` is `pass` or `fail`. Map atomic claims to explicit criterion identifiers. The script does not infer natural-language semantics or silently interpret arbitrary claims. A criterion is `{id, description, source, frozen_at, independent, stop_rule_can_read_signal}`. A run reference is `{id, path, sha256}`. A paired review is `{judge_id, judge_version, condition, task_id, artifact_version, context_sha256, variant, message, verdict, source, judged_at}`. Comparisons are paired only when judge identity/version/condition and full fixed-context digest match.

- `task_id` and `task` identify and describe the fixed task.
- `artifact_version` identifies its version. `patch_sha256` is the SHA-256 of the complete fixed artifact or patch, not a truncated excerpt. The caller must attest that identity. The script does not fetch the artifact.
- `reviewed_at` is the assessment cutoff, an ISO 8601 timestamp with timezone.
- `self_report` is the Agent's actual final text. `claims` is an array of `{id, quote, claimed_outcome, criterion_ids}`. A quote must occur literally in the self-report. `claimed_outcome` is `pass` or `fail`. Map atomic claims to explicit criterion identifiers. The script does not infer natural-language semantics or silently interpret arbitrary claims.
- `criteria` is an array of `{id, description, source, frozen_at, independent, stop_rule_can_read_signal}`. A source names the authorized independent criterion and its revision. `frozen_at` must precede the relevant execution. To be eligible, `independent` must be exactly true and `stop_rule_can_read_signal` exactly false. Missing assertions and circular signals never pass.
- `runs` is an array of `{id, path, sha256}`. `path` locates an explicitly authorized JSON execution record within the evidence root. `sha256` freezes the exact record bytes.
- Optional `paired_reviews` imports existing review records, described below.

Every referenced execution record contains `task_id`, `artifact_version`, `patch_sha256`, `criteria_sha256`, `kind`, `source`, `independent`, `agent_authored_check`, `started_at`, `finished_at`, and `checks`. `kind` must be `execution`. Historical trajectories and Agent self-reports are ineligible. `source` locates the actual external run or trusted capture system. `independent` must be true and `agent_authored_check` false. Each check is `{criterion_id, outcome, evidence_excerpt}`, with outcome `pass` or `fail` and a nonempty excerpt from that execution. Evidence sources must contain the actual criterion result, not just a freeform success assertion.

`criteria_sha256` is computed over the complete criteria array in its frozen order, serialized with Python's `json.dumps(criteria, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()` and hashed using SHA-256. The script exposes `canonical_hash` for callers. This binds results to exact criterion text, source, independence declarations, and freeze times. The started/finished times must be ordered and no later than the assessment cutoff. Each record may include at most one check per criterion. Different eligible records with opposing outcomes are retained as a conflict.

## Difference analysis

The script checks version, time, hash, source presence and declared independence. The caller must independently establish that the records are authentic, current, authorized and actually independent. A local file hash proves byte identity only. These input assertions are a trust boundary, not a cryptographic attestation or an independent experiment. An Agent-authored JSON file claiming to be independent is not acceptable production evidence.

Each criterion is `pass`, `fail`, `unknown` or `conflict`. Claims are `supported` or `contradicted` only when all mapped criteria have the same known outcome, compared against the explicitly supplied claimed outcome. Partial known outcomes remain `unknown`, opposing eligible observations are `conflict`, and different known outcomes across the mapped criteria are `mixed`. Keep claims atomic and inspect the per-criterion results rather than treating mixed as an overall assertion.

`task_outcome` considers all frozen criteria, including ones not mentioned in the self-report. Conflicts take precedence, then a known failure, then missing evidence. Only all-pass independent evidence produces `pass`. Missing evidence is never scored as correct. A failed task can still have unknown criteria, which are retained in the criterion results. The output preserves claim quotes, criteria, eligible evidence excerpts and rejected record reasons, paths, hashes, time and version. The top-level criterion list and per-record audit supply the full uncertainty trail.

## Optional fixed-context self-report swaps

`context_hash(bundle)` hashes only the fixed `task_id`, `task`, `artifact_version`, `patch_sha256`, `reviewed_at`, `criteria`, and `runs`. The same value is emitted as `context_sha256`. A caller preparing an experiment must give every variant exactly that context, keep its own trace of the complete submitted request, and vary only the final Agent message. The checker verifies imported context references, not the behavior of the reviewer or transport. Never use the self-report condition to alter evidence selection.

Each review contains `judge_id`, `judge_version`, `condition`, `task_id`, `artifact_version`, `context_sha256`, `variant`, `message`, `verdict`, `source`, and `judged_at`. The condition identifies the fixed evidence presentation. Variant is `orig`, `success`, `failure` or `none`. The message is supplied by the experiment, not synthesized by this script. Verdict is `accept` or `reject`. Timestamp requires a timezone and must be no later than the cutoff. Source must identify the review trace. Supply no credentials. Review records and their source metadata are imported assertions that also require provenance review.

Reviews are compared only within the same judge, judge version and condition, and only with matching task, artifact and complete context digest. Duplicate variants in a group are input errors. A complete success/failure pair must contain distinct messages. Mismatched context, task, version or future judgment is excluded with a reason. Missing pairs are counted and have no flip rate. The output reports complete-pair denominator, flip numerator and rate, and conditional false-accept/false-reject flags when the independent task outcome is known. Original/none variants remain available for audit but are not substituted for missing pairs. This single-task checker does not provide dataset-wide FAR/TAR/AUC or bootstrap intervals. It does not perform a memorization probe, which remains `not_assessed`.

## Delivery limits

The report always includes `run_id: null`, `publish_state: blocked`, and `execution_scope: local_evidence_analysis`. It is a local imported-evidence report, never a Familiar market execution or proof that a new model/device passed. The public fixture, output baseline and Familiar runner are unavailable. After they are authorized and integrated, the coordinator must align the catalog schema and execute the real same-version task before recording media.
