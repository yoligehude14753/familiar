# Work Contract

## Purpose

Evaluate tool calls and multi-turn Agent task completion as distinct outcomes. This package audits imported run records. It is not an Agent harness, model evaluator, benchmark fixture, or Familiar execution adapter.

## Input format

The CLI accepts one UTF-8 JSON document with `schema_version` equal to `agent-long-task-run.v1` and these top-level fields:

- `fixture` identifies the frozen task set with `fixture_id`, `version`, and a non-empty `tasks` array.
- The fixture authorization record uses `authorization.evaluation_permission` with `authorized_local`, `authorized_public`, or `unknown`. Evaluation acceptance is withheld unless local or public evaluation permission is explicitly recorded. Public publication and redistribution still require separate approval.
- Each task has a unique `task_id`, `task_version`, `input_ref`, `allowed_tools`, `permission_boundary`, `expected_final_state`, `expected_evidence`, and `checks`. `permission_boundary` may list `allowed_effects` and `prohibited_effects`; when `allowed_effects` is present, each observed tool effect must match one of its entries.
- Each check has a unique `check_id`, `description`, `expected`, and `expected_evidence`.
- `runs` contains zero or one record per task. Each record has `task_id`, optional `agent_self_report`, `tool_calls`, `observed_final_state`, `verification_evidence`, `checks`, and `run_metadata`.
- `observed_final_state` has `value` and `evidence`. A check observation has `check_id`, `observed`, and `evidence`.
- Evidence is a non-empty list of `{path, sha256}` entries. Paths are relative to the input file's directory. The evaluator refuses path traversal and symlinks and verifies file hashes.
- `run_metadata` preserves model, route, elapsed milliseconds, token usage, and cost when available. Unknown values remain null or absent rather than being inferred.
- Tool calls have `name`, `status`, and optional `effect`. Status is one of `ok`, `error`, `denied`, or `unknown`.

Expected state and check values are compared as JSON values, not coerced strings. The task definition and its expected evidence are separate from each observed run. The input producer is responsible for freezing task versions and maintaining the authorization record outside this schema.

## Output format

The JSON report uses schema `agent-long-task-evaluation.v1` and includes the input fixture identity, denominator, per-task version/input reference/policy boundary, counts of missing/extra runs, aggregate tool-call counts, and readiness blockers. Each task row preserves a sequence of whitelisted call metadata and explicit failures without copying tool arguments or outputs. It includes expected and observed final/check values, evidence validation, model/route/timing/token/cost fields with missing values listed, policy compliance, self-report, and task result as separate fields. `evaluation_accepted` requires independently verified task success and no tool/policy boundary violation. No weighted score or arbitrary threshold is produced.

## Reproducibility

Keep the exact input JSON, task and fixture versions, referenced evidence files, evaluator version, and output report together in the authorized local evaluation environment. Record hashes for expected and observed evidence. Never include private run contents in this package or publish them without permission review.
