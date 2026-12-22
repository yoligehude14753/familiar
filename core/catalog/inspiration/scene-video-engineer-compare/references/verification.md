# Verification boundary

Verified on this Mac (2026-11-04): `python3 -I scripts/run_picorv32_compare.py --out-dir <dir>` exits 0 on the public PicoRV32 fixture (ISC, commit ef203c2b), and a rerun into a fresh directory reproduces compare-input.json, simulation-runs.json and compare-result.json byte for byte (sha256 in references/local-run/run-record.json). Loop cycles 33, 30, 26 match the analytic derivation in fixtures/expected-result.json, large is infeasible at 2019 LUT against the 1000 LUT limit, and the Pareto front is small and regular.

Not verified here: area figures are transcribed from the upstream README (Vivado 2017.3), not re-synthesized, because no Vivado or yosys exists on this Mac. The cycle metric covers one five-instruction loop. No Familiar run has been made or recorded, so publish_state stays package_ready.
