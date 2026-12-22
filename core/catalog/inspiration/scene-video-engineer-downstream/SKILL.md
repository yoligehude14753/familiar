# 工程变更追踪器

Use this skill to identify downstream impact candidates from an explicit, reviewed dependency export. For Verilog projects the package extracts module instantiations and Makefile rules itself and cross-checks them with the instance tree Icarus Verilog elaborates. The result covers only the supplied files and does not prove the project is complete.

## Identify the change

Read `references/adapter.md` for graph semantics and unknown dependencies, plus `references/feasibility.md` and `references/acceptance.md` for the native-tool verification gate.

Record the change ID, source artifact and revision, changed component IDs, and approval state. Keep the source system and export timestamp. Do not proceed on an unapproved or unidentified change.

## Trace declared dependencies

- When running the demo inside Familiar, first restore the attachments under `skills/<this skill>/` into the `fixtures/` layout given by the fixture paths in catalog.json, including any subfolders, then run the packaged script from that skill folder. If it fails, fix the inputs or arguments instead of writing a replacement script.
For Verilog sources run `python3 -I scripts/build_dependency_graph.py --change <commit.json> --out-dir <dir>`. It maps each patch hunk to its enclosing module, builds module and build-target edges, fails if a static edge disagrees with `iverilog` elaboration, and lists modules defined outside the files as unknown dependencies.

Run `scripts/trace_dependencies.py` on the documented graph manifest. Review the returned reachable component IDs and unknown dependencies against the engineering tool's native report. The adapter reports only paths encoded in the supplied edges. It labels uncovered components and does not claim completeness.

## Track delivery state

- When running inside Familiar, point `--out` at the workspace `outputs/<task>/` folder and keep the final report, waveforms, models or renders under `outputs/`, because Familiar registers only files in `outputs/` as the run's deliverables.
Use the approved engineering change system to assign owners, request downstream updates, and read back acknowledgments. Do not mark a dependent deliverable synchronized until its owner or system confirms receipt and the matching revision. Keep unresolved edges visible.

## Available connectors

The Verilog path needs `iverilog` on PATH. No engineering data export or change-management connector is installed by this package. Configure a project-approved connector before writing or synchronizing records.

## Websites

Do not publish internal model identifiers, dependency graphs, or change records through public web endpoints. Share only through an approved project access boundary.

## Alternatives for better results

Provide a current tool-native dependency export and a known change with independently reviewed affected modules. If coverage or ownership is unknown, return candidate paths and unresolved dependencies without claiming a complete impact analysis.
