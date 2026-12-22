# Work contract

The declared job is to correct simulation parameters and rerun only impacted run records, with before and after results tied to model and parameter revisions. Required facts include solver-native run identity, model revision, parameter identity, dependency mapping, and an approved solver interface. None of those are supplied by the source material inspected for this package.

The only exact source supplied for this scene item is `~/Downloads/场景演示视频/工程师.mp4`. It is a narrative video, not a solver run database, model, parameter deck, waveform, or reproducible engineering fixture. Its reuse rights are unverified. No simulation engine, rule set, adapter, EDA data, or actual run record was confirmed. Do not infer an EDA tool from the scene or from a format invented for the selector.

`scripts/select_affected_runs.py` accepts a caller-provided JSON mapping of parameter IDs to existing run IDs. It only selects candidate IDs and explicitly labels the result as a proposal. It is not a solver adapter and does not validate simulation behavior.
