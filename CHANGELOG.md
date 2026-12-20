# Changelog

## Unreleased

- Package scaffold and CI.
- Producer-owned open-data-store contracts `macro_series`, `macro_observations`,
  `macro_releases`, `macro_surprises`, `macro_fetch_log` (1.0.0) and source declarations.
- Release-time rules and conservative `known_at`; immutable raw archive; series catalogue with
  dated provider segments; FRED/ALFRED and FRED-MD/QD adapters.
- Deterministic vintage build, pipeline and `macro-data` CLI; point-in-time read API
  (`docs/PUBLIC_API.md`).
- Contracts partitioned by `source_code`, like every open-data-store standard contract;
  `macro_surprises` carries the release `round` in its key.
