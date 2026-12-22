# Adapter configuration and specialized workflow

Run `python3 -I scripts/select_affected_runs.py MANIFEST.json`. The narrow local input contract is a JSON object containing nonempty `changed_parameter_ids` and `runs`, with each run containing a unique `run_id`, `model_revision`, and `parameter_ids`. Unknown parameter dependencies must be `null` or omitted. The output has `selection`, `unresolved_run_ids`, and `unmatched_parameter_ids`. It never invokes a solver or modifies prior results. These fields normalize the declared task only and do not claim to be a solver-native format.

For a real SystemC or selected simulator workflow, first distinguish compile-time changes from runtime parameter changes. Identify the SystemC module hierarchy, configuration source, baseline build/compiler and simulator versions, testbench, seeds, scenario inputs, parameter names and units. Map changed parameter reads to modules and testbench runs using actual source/configuration and run provenance. A renamed parameter, missing mapping, or unknown downstream read must remain unresolved rather than silently omitted.

Confirm the approved correction with the engineering owner. Keep immutable baseline model, build, parameter set, solver logs, and last valid outputs. Prepare the affected run queue with explicit prior IDs and new revisions. A compile-time correction may require a new executable before any rerun. Do not invent a generic SystemC CLI: the build and execution command is specific to the model project and remains missing here.

When a real solver integration is supplied, execute only the reviewed queue in the approved environment, preserve failures separately, compare tool-native assertions and waveforms at the relevant timebase, and attach logs and output hashes to each run. A plausible candidate list cannot prove parameter correction or a passing simulation.

No real model, testbench, parameter deck, run export, or known-answer baseline was supplied. Unit tests are control-flow checks only, not synthetic substitutes for an engineering fixture. Keep capability and publication blocked.
