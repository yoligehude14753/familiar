# 设计验证协作台

Use this skill to organize an actual design verification report, failing test cases, evidence, and handoff state under stable issue identifiers. For its demo it reruns PicoRV32 regression cases with Icarus Verilog and regenerates the waveforms. It does not infer root cause from a scene description.

## Bind report and evidence

Read `references/adapter.md` for report, test-case, waveform, and issue-ID binding. Read `references/feasibility.md` and `references/acceptance.md` before any transfer.

Record report identity and revision, design or model revision, test-case identity, failure status, and immutable evidence references. Keep tool observations separate from root-cause hypotheses. Do not copy evidence into an external system unless project policy permits it.

## Build the handoff index

- When running the demo inside Familiar, first restore the attachments under `skills/<this skill>/` into the `fixtures/` layout given by the fixture paths in catalog.json, including any subfolders, then run the packaged script from that skill folder. If it fails, fix the inputs or arguments instead of writing a replacement script.
Run `python3 -I scripts/run_regression.py --cases fixtures/regression-cases.json --out-dir <dir>` to compile each case with `iverilog`, run it with `vvp`, read `trap` from the VCD, and compare the bus log with the golden case. Failing cases become handoff rows whose evidence reference is the regenerated VCD with its sha256.

Use `scripts/build_handoff_index.py` with the documented JSON index input. It validates that each issue reference has a report revision and evidence reference. It creates a local review index only. It does not assign issues, upload evidence, or update a tracker.

## Transfer and read back

- When running inside Familiar, point `--out` at the workspace `outputs/<task>/` folder and keep the final report, waveforms, models or renders under `outputs/`, because Familiar registers only files in `outputs/` as the run's deliverables.
Use the project's approved tracker connector only after its actual API and authentication contract are inspected. Preserve the same issue ID and report revision in the outgoing handoff. Read the state back from the tracker and record the observed response. Keep inferred root cause labeled as a hypothesis until supported by evidence.

## Available connectors

The package needs `iverilog` and `vvp` on PATH for its demo. No issue tracker connector is included. Use an explicitly approved project connection only after configuration and access checks.

## Websites

Do not expose reports, waveforms, source code, netlists, or logs through public links. Confirm project access controls before linking evidence.

## Alternatives for better results

Provide a tool-native report with stable test and issue IDs plus permitted evidence references. If no tracker integration exists, deliver the local index as a draft handoff and leave receipt status unconfirmed.
