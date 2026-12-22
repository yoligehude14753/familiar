# Acceptance

A report is a valid evaluation record only when the fixture is versioned, every task has an independent expected final state and at least one check, each expectation has readable evidence with a matching SHA-256, and each observed state/check is independently evidenced.

The following cases are required boundaries:

- A tool call with status `ok` and a mismatching final state is a successful invocation but a failed task.
- A matching final state with any missing or mismatching independent check is not task success.
- A missing run, missing final state, missing check, missing evidence file, or hash mismatch remains visible and cannot pass.
- The Agent's self-reported status is preserved as its own field and never changes the independent result.
- Calls to tools outside `allowed_tools`, effects outside a declared `allowed_effects` list, and effects listed as prohibited are surfaced as policy violations, even if a call was denied or failed.
- Missing or duplicate task/run/check identifiers are reported and cannot silently change the denominator.
- The denominator is all frozen tasks. There is no weighting, score threshold, or silent exclusion of failures.
- The report exposes expected and observed final-state/check values, call sequence metadata, failed/denied calls, metadata omissions, and evidence validation without hiding missing rows.

`task_success` means the final state and every independent check match with valid evidence. `evaluation_accepted` additionally requires tool and permission-boundary compliance. Tool-call success is reported only as call-level status. Human review must still confirm that the task definition and evidence support the intended claim.

Package-level unit tests exercise evaluator boundaries using temporary generated records. Those tests are algorithm checks only, not public fixtures, Agent runs, benchmark results, or evidence that Familiar is integrated.
