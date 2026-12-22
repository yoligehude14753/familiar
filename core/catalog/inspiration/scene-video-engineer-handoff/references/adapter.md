# Adapter configuration and specialized workflow

Run `python3 -I scripts/build_handoff_index.py HANDOFF.json`. Required keys are `report_id`, `report_revision`, and a nonempty `issues` list. Each issue has unique `issue_id`, `test_case_id`, and `evidence_ref`. `root_cause_status` is `unknown`, `hypothesis`, or `evidence_backed`. The last value requires `root_cause_evidence_ref`. Output always labels the index `local_draft`, `tracker_written:false`, and each receipt `not_sent`. This is a local interchange contract, not an assumed tracker API.

For real design verification, bind the report to design and testbench revisions, simulator/test-executor version, configuration and seed. Preserve test name, failure or assertion ID, log position, waveform signal hierarchy, timestamp and time unit. Confirm evidence actually corresponds to that exact failing run. The index only preserves the caller's references and does not parse proprietary waveform formats or validate the design.

Separate observable signal transitions and assertion failures from root-cause hypotheses. A report sent to a colleague must keep the same issue ID and report revision, and link the permitted evidence bundle. Inspect the actual report-store and role-collaboration interface before implementing transfer. Record the sender response, then independently read recipient state and matching revision before declaring receipt.

No real report, testcase, waveform, issue system API, authentication interface, or readable receipt was supplied. The source video is a scenario, not verification output. Unit-test identifiers exercise local index logic only and must not be mounted as a demo fixture or described as a verification run.
