# Work contract

Inputs: use, measured dimensions, structure and clearance constraints, material, target machine and tolerances. Outputs: editable parameter source, printable model, sliced 3MF project and dimension/manufacturing notes.

`scripts/headphone_hook.py` is a byte-identical copy of the self-made historical desk-clamp headphone-hook generator (user licence grant 2026-11-04, see references/provenance.json). It exposes `--desk`, `--fit`, `--out`, and `build({desk_thickness, clamp_fit})`. `scripts/measure_hook.py` reads an STL back and measures it with rays. `scripts/slice_hook.py` builds, measures and slices with BambuStudio system presets into one output directory. It does not implement a general CAD solver, does not render animation and never contacts a printer.
