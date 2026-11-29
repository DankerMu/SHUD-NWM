## MODIFIED Requirements

### Requirement: Active runbooks and specs SHALL mark legacy-store text as historical
`docs/runbooks/tier-node27-timeseries-storage.md`, `docs/runbooks/production-ops/service-bringup.md`, `docs/adr/0002-node27-timeseries-hot-cold-tiering.md` and `openspec/specs/{node27-window-admission,autopipe-parse-failure-residency,hypertable-compression,node27-river-narrow-reparse-backfill,forecast-api}/spec.md` SHALL either rewrite legacy-store and routing-column sentences to past tense with a pointer to the glossary entries, or wrap them in a complete DOC_STATUS section marker.

#### Scenario: Governance gate accepts the markers
- **WHEN** `uv run pytest -q tests/test_entropy_audit_report_contract.py` and `openspec validate --specs --strict --no-interactive` run
- **THEN** both pass and no active runbook instructs an operator to read the river routing column `hydro.hydro_run.timeseries_store` or the dropped `hydro.river_timeseries_legacy` table; the tier runbook §4.12 and ADR 0002's Amendment (2026-10-11), which still read the forcing column `met.forcing_version.timeseries_store`, stay unchanged until migration `000066` is applied
