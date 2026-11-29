## MODIFIED Requirements

### Requirement: Active runbooks and specs SHALL mark legacy-store text as historical
`docs/runbooks/tier-node27-timeseries-storage.md`, `docs/runbooks/production-ops/service-bringup.md`, `docs/adr/0002-node27-timeseries-hot-cold-tiering.md` and `openspec/specs/{node27-window-admission,autopipe-parse-failure-residency,hypertable-compression,node27-river-narrow-reparse-backfill,forecast-api}/spec.md` SHALL either rewrite legacy-store and routing-column sentences to past tense with a pointer to the glossary entries, or wrap them in a complete DOC_STATUS section marker.

#### Scenario: Governance gate accepts the markers
- **WHEN** `uv run pytest -q tests/test_entropy_audit_report_contract.py` and `openspec validate --specs --strict --no-interactive` run
- **THEN** both pass and no active runbook instructs an operator to read the river routing column `hydro.hydro_run.timeseries_store` or the dropped `hydro.river_timeseries_legacy` table; migration `000066` (`db/migrations/000066_forcing_timeseries_contract.sql`) is applied and dropped the forcing column `met.forcing_version.timeseries_store`, so the steps of the tier runbook §4.12 that read that column are the record of the executed migration and not instructions
