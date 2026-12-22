# Acceptance

A rerun is accepted only when solver-native evidence shows the corrected model and parameter revision, every affected run is linked to the change, unaffected runs were not rerun, outputs are compared with the previous valid results, and a failed run did not replace a valid output. Verify the actual model and result files with the named solver's own validation path.

The package selector is not an acceptance test for any simulator. It can only confirm that explicit IDs map to candidate run IDs. A real solver execution, technical result comparison, and Familiar run remain separate and unverified.
