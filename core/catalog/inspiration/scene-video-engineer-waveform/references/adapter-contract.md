# Runtime and provenance

The adapter uses the `VCDVCD` API from `vcdvcd==2.6.0`: `VCDVCD(vcd_path=..., signals=..., store_tvs=True)`, `references_to_ids`, signal `size`/`tv`, `timescale`, and `endtime` were inspected from the 2.6.0 wheel. The license file states Perl_5 dual licensing with Artistic 1.0/GPL-1; the dependency is not bundled or copied. Install the exact package only in an approved runtime and review license obligations before redistribution.

Comparison is exact scalar transition-time comparison, requires identical timescales and observation end ticks, and treats x/z literally. It does not interpolate, tolerate clock skew, or compare vectors. JSON/API unit tests exercise only comparison helper behavior, not a real VCD simulation.
