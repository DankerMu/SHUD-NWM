## ADDED Requirements

### Requirement: Initial governance CI is non-blocking

The first governance automation workflow SHALL report entropy findings without failing PRs for known existing issues.

#### Scenario: known legacy token exists during initial rollout
- **WHEN** the governance workflow detects an existing legacy token
- **THEN** it records the finding in the report but does not fail CI during non-blocking rollout

### Requirement: Stable role-boundary violations can become hard gates

After baseline cleanup, selected stable invariants SHALL be eligible for hard-fail enforcement.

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
- **THEN** the hard-gate mode fails or delegates to the existing contract drift gate and reports the failure under `shared_contract`

#### Scenario: paused CI job uses hidden false condition
- **WHEN** a workflow job is disabled by `&& false`
- **THEN** the hard-gate mode fails after the non-blocking rollout period

#### Scenario: Makefile command discipline regresses
- **WHEN** Makefile Python/lint targets invoke system `python`, `pytest`, or `ruff` instead of `uv run`
- **THEN** the hard-gate mode fails after Governance-0 has landed

#### Scenario: tracked agent or frontend artifact ownership drifts
- **WHEN** `.agents`, `.codex`, or frontend artifact paths conflict with the documented ownership policy
- **THEN** the hard-gate mode fails after Governance-3 has landed
