# Acceptance

Accept a requirement comparison only when each changed item is traceable to the exact source statement and baseline/change revision. Review additions, removals, and edits against the named baseline rather than relying on a summary alone.

An unresolved conflict must remain explicitly unresolved and must not become a hard constraint. A metric is eligible for comparison only when its unit, applicable architecture version, scope, and stated conditions are clear. Preserve unknowns and assumptions separately from confirmed requirements.

A constraint-check result is accepted only when the owner-named checker actually ran against the identified inputs and its output is available for review. For the demo, the checker is `scripts/diff_requirements.py`, the inputs are the pinned PicoRV32 README revisions, and the expected result is `fixtures/expected-result.json`. There is still no Familiar run. Textual package checks do not establish engineering correctness for any other project.
