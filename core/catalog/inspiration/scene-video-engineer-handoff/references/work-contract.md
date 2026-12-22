# Work contract

The declared task is to coordinate a design verification report and defect evidence using the same issue identifier. Required material includes report revision, failing test-case IDs, evidence references, root-cause hypotheses clearly separated from facts, and a real handoff system whose state can be read back.

The only exact scene-specific source supplied is `~/Downloads/场景演示视频/工程师.mp4`. It is a narrative video and does not provide an actual design verification report, test case, waveform, simulation output, issue tracker, or reproducible fixture. Its rights are unverified. No verification-engine integration or issue-tracker protocol was confirmed.

`scripts/build_handoff_index.py` validates a caller-provided mapping and emits a local draft index. The mapping format is only an adapter input contract. Validation of that structure does not establish report correctness, root cause, tracker delivery, or engineering verification.
