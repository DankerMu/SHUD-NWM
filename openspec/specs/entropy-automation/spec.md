# entropy-automation Specification

## Purpose
Define the repository entropy audit script: repeatable JSON and Markdown reports over a fixed set of check families, a
baseline file written only on explicit request, and the stable role-boundary invariants eligible for hard-gate
failure. Keep two checks precise: the `production-topology-node22-local-postgres` check reports database or rollback
signals, not file mirrors on the compute hosts, and the stale-display-route check skips archived changes.

## Requirements

### Requirement: Entropy audit produces repeatable reports

The repository SHALL provide a script that scans entropy signals and emits both machine-readable JSON and human-readable Markdown reports.

#### Scenario: maintainer runs JSON report
- **WHEN** `uv run python scripts/governance/audit_repo_entropy.py --format json` is run
- **THEN** the output includes module scores, role classification, high-spread patterns, and cleanup priorities

#### Scenario: maintainer runs Markdown report
- **WHEN** `uv run python scripts/governance/audit_repo_entropy.py --format markdown` is run
- **THEN** the output includes an entropy heatmap and prioritized cleanup targets

#### Scenario: report includes six-axis and governance-face schema
- **WHEN** either report format is generated
- **THEN** findings include structure/semantics/behavior/context/protocol/control scoring or axis attribution, `governance_face`, `role`, `evidence_path`, `severity`, `priority`, `owner_area`, and optional allowlist reason

#### Scenario: report covers required check families
- **WHEN** the audit script runs in non-blocking mode
- **THEN** it reports checks for role/env boundaries, diagnostic tokens, paused `&& false` workflow jobs, mocked-vs-live e2e broad mocks, stale route/doc tokens, placeholder paths, Makefile/toolchain discipline, OpenAPI/frontend type drift, standalone gateway business-route leakage, tracked agent/artifact ownership, and `apps.api.*` layer inversion outside API code

### Requirement: Entropy baseline writing is explicit

The audit tooling SHALL NOT create or update `.entropy-baseline/latest.json` unless explicitly requested by a maintainer.

#### Scenario: audit runs in report mode
- **WHEN** the audit script runs without a baseline write flag
- **THEN** it does not create or modify `.entropy-baseline/latest.json`

### Requirement: The compute-node topology check SHALL separate database mirrors from file mirrors

The `production-topology-node22-local-postgres` check SHALL report a line only
when that line carries a rollback signal or a database signal, never on the mere
co-occurrence of the compute node and the word "mirror". A non-database mirror —
the `NHMS_SLURM_SCHEDULER_STATE_INDEX` state-index file mirror on the compute
node's local `/scratch`, a worker mirror, or the ordinary verb "mirrored" —
SHALL NOT be reported by that check. An explicit assertion that a surface holds
no database SHALL NOT itself supply the database signal, and SHALL NOT suppress
a database token that appears elsewhere on the same line. Rollback wording SHALL
remain reportable regardless of any such assertion. The check's existing
detections — the archived port, local-PostgreSQL wording, and a DSN token paired
with a mirror — SHALL be unchanged.

#### Scenario: A state-index file mirror is not drift

- **WHEN** an active surface says the compute node reaches both the NFS
  canonical state index and its own local `/scratch` mirror, and states that the
  host is DB-free and takes no DB handle, with no rollback wording
- **THEN** `production-topology-node22-local-postgres` reports no finding for
  that line

#### Scenario: "mirrored" as an ordinary verb is not drift

- **WHEN** an active spec line uses "mirrored" to describe copying a value
  verbatim, separately names the compute node's private storage, and carries no
  database token and no rollback wording
- **THEN** `production-topology-node22-local-postgres` reports no finding for
  that line

#### Scenario: A real rollback database mirror is still drift

- **WHEN** an active surface names the archived port, or local-PostgreSQL
  wording, or a DSN token paired with a mirror, or rollback wording, without the
  required archived/stopped compatibility wording
- **THEN** `production-topology-node22-local-postgres` reports a finding for
  that line
- **AND** it still reports one when the same line additionally asserts that some
  surface holds no database, whether the trigger is the rollback wording or a
  database token that survives that assertion

### Requirement: The stale-display-route check SHALL skip archived changes
`_check_stale_route_tokens` SHALL not scan paths under `openspec/changes/archive/`; `_path_is_route_authority_expanded_scope` SHALL keep its treatment of `docs/archived/` and `docs/runbooks/`. The report's `skipped_path_families` list (a flat list of strings consumed by `write_entropy_baseline.py`) SHALL gain the entry `openspec/changes/archive (stale-display-route-token only)`.

#### Scenario: Archived change is not a finding
- **WHEN** an archived change under `openspec/changes/archive/` mentions a retired display route
- **THEN** the report contains no `stale-display-route-token` finding for that path

#### Scenario: Active change still is
- **WHEN** a non-archived change under `openspec/changes/` mentions a retired display route without an archive marker
- **THEN** the report contains a `stale-display-route-token` finding for it

### Requirement: Initial governance CI is non-blocking

The `entropy-audit` job of `.github/workflows/governance.yml` SHALL run the audit in report mode and SHALL NOT fail a PR on any finding. In that workflow only the `production-topology-hard-gate` job fails a PR, on the findings the next requirement names.

#### Scenario: known legacy token exists during initial rollout
- **WHEN** the `entropy-audit` job detects an existing legacy token
- **THEN** it records the finding in the report and does not fail CI

### Requirement: Stable role-boundary violations can become hard gates

Hard-gate mode (`--mode hard-gate`, run by the `production-topology-hard-gate` job) SHALL fail on a finding that carries no allowlist reason and whose check id is in `HARD_GATE_CHECK_IDS`.

#### Scenario: display env includes compute-only env
- **WHEN** a display env file contains compute-only env such as `WORKSPACE_ROOT`, `SHUD_EXECUTABLE`, or `SLURM_GATEWAY_URL`
- **THEN** the hard-gate mode fails the check

#### Scenario: live e2e uses broad API mock
- **WHEN** a live e2e spec contains `page.route('**/api/v1/**')`
- **THEN** the hard-gate mode fails the check

#### Scenario: production orchestration references diagnostic QHH scripts
- **WHEN** production scheduler/orchestrator code references QHH diagnostic script tokens
- **THEN** the hard-gate mode fails the check

#### Scenario: standalone gateway route leakage is detected
- **WHEN** the standalone Slurm gateway app registers forecast, model, pipeline, static, or frontend routes
- **THEN** the hard-gate mode fails the check

#### Scenario: OpenAPI and generated frontend types drift
- **WHEN** generated frontend types do not match `openapi/nhms.v1.yaml`
- **THEN** the hard-gate mode fails only when either file is missing (`openapi-frontend-types-presence`); a content mismatch is not detected by the audit, which records an allowlisted `openapi-frontend-types-delegated` finding under `shared_contract` pointing at `tests/test_openapi_drift.py` and `pnpm check:api-types`, the gates that fail CI on drift

#### Scenario: paused CI job uses hidden false condition
- **WHEN** a workflow job is disabled by `&& false`
- **THEN** the hard-gate mode fails the check (`paused-workflow-condition`)

#### Scenario: Makefile command discipline regresses
- **WHEN** Makefile Python/lint targets invoke system `python`, `pytest`, or `ruff` instead of `uv run`
- **THEN** the hard-gate mode fails the check (`makefile-toolchain-discipline`)

#### Scenario: tracked agent or frontend artifact ownership drifts
- **WHEN** `.agents`, `.codex`, or frontend artifact paths conflict with the documented ownership policy
- **THEN** the hard-gate mode fails the check (`agent-artifact-ownership-policy`)
