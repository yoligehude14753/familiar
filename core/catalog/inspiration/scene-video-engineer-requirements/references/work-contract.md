# Work contract

The assigned job is to maintain architecture requirement changes and computable constraints. The target inputs are an existing chip architecture baseline, a requirement change, and applicable performance thresholds. The expected deliverable is a requirement and candidate-constraint set suitable for architecture comparison, not a fabricated design or verification result.

For each change, retain a precise reference to the source statement, its baseline and change revision or date, and its applicability. Keep the source text distinct from interpretation. A candidate constraint should carry its metric, value or range, unit, applicable architecture version, stated conditions, and confirmation status. An unconfirmed conflict, missing unit, missing version, or unclear scope stays unresolved and must not be promoted to a hard constraint.

The research record does not define an input file format for real projects. For the public demo the package ships `scripts/diff_requirements.py`, which reads the evaluation tables of two PicoRV32 README revisions, a JSON threshold file and the synthesis top file. It is a document diff and threshold checker, not a synthesis or architecture solver. Other projects need their own validated table mapping before this contract becomes more than a review procedure.

The assigned narrative source is `~/Downloads/场景演示视频/工程师.mp4`. Research records describe it as a scenario reference only. Its on-screen figures are story content, not engineering requirements or acceptance values. Do not copy it into this package, use it as Run input, or present it as an actual execution recording.
