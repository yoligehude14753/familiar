# 仿真纠错工作台

Use this skill when a parameter sweep was run with a wrong value and only the affected runs should be rerun. The package runs real Icarus Verilog simulations of PicoRV32 for its demo and keeps unaffected results unchanged. It does not edit the model or approve the parameter change.

## Establish the run baseline

Read `references/adapter.md` for the solver boundary, `references/feasibility.md` for missing prerequisites, and `references/acceptance.md` for production evidence requirements.

Capture immutable run identifiers, source model revision, solver name and version, parameter identifiers, status, and the provenance of each record. Identify the exact parameter revision approved for correction. Stop if the records do not identify the model and solver context.

## Select affected runs

Use `scripts/select_affected_runs.py` with the documented JSON manifest. Review its proposed identifiers against the engineering change. The adapter is a read-only selector. A parameter association supplied by the caller is not proof that a solver consumed that value.

## Execute through the approved solver

- When running the demo inside Familiar, first restore the attachments under `skills/<this skill>/` into the `fixtures/` layout given by the fixture paths in catalog.json, including any subfolders, then run the packaged script from that skill folder. If it fails, fix the inputs or arguments instead of writing a replacement script.
Run `python3 -I scripts/run_sweep.py baseline` on the old parameter revision, then `python3 -I scripts/run_sweep.py rerun` with the old and new revisions and the baseline manifest. The rerun step diffs the revisions, calls the selector, simulates only selected runs with `iverilog` and `vvp`, and copies every other baseline record with its original log hash. For a solver other than Icarus Verilog, bind the selection to an inspected, existing solver adapter and its documented command or API. Preserve the last valid output. Run only approved affected cases, record solver-native exit status and logs, and stop on any mismatch of model revision or input hash. Never invent solver arguments or imply that selection ran the solver.

## Compare and report

- When running inside Familiar, point `--out` at the workspace `outputs/<task>/` folder and keep the final report, waveforms, models or renders under `outputs/`, because Familiar registers only files in `outputs/` as the run's deliverables.
Link each new solver result to the prior run, model revision, parameter set, and actual output hashes. Report failures without replacing prior valid results. The output is a reviewable rerun plan until a real solver integration and result exist.

## Available connectors

The package needs `iverilog` and `vvp` on PATH for its own demo. No engineering approval connector is installed, so the parameter fix must come from a reviewed revision file.

## Websites

Do not upload models, netlists, waveforms, logs, or run records to a website without explicit project authorization and data-handling approval.

## Alternatives for better results

Provide solver-native run exports with stable model and parameter identifiers plus the solver's supported rerun interface. If those artifacts are missing, return the selector output as a proposal and leave execution blocked.
