# governance-entropy-baseline Specification

## Purpose
Define the entropy baseline snapshot: it is written only by an explicit maintainer command that archives the previous
snapshot, audit commands stay report-only, and the stored fields support trend comparison between snapshots. Keep the
baseline tests free of literal counts and threshold-derived orderings that drift with the live repository, and require
governance review-fix loops to clear every P0 and P1 finding before closure.

## Requirements

### Requirement: Explicit entropy baseline snapshot

The repository SHALL store the current entropy baseline only when explicitly
requested by a maintainer.

#### Scenario: maintainer requests baseline write
- **WHEN** the maintainer asks to write the current project state to
  `.entropy-baseline/latest.json` through the maintainer-only
  `scripts/governance/write_entropy_baseline.py` helper
- **THEN** the baseline file is created from the current report and includes
  timestamp, branch, commit, summary metrics, module scores, high-spread
  patterns, and cleanup priorities

#### Scenario: previous baseline exists
- **WHEN** `.entropy-baseline/latest.json` already exists before the
  maintainer-only baseline helper writes a new explicit snapshot
- **THEN** the previous file is archived under `.entropy-baseline/<timestamp>.json`
  before the new latest baseline is written

### Requirement: Audit commands remain report-only

Normal entropy audit report generation SHALL NOT create or update the entropy
baseline.

#### Scenario: JSON report is generated
- **WHEN** `uv run --no-sync python scripts/governance/audit_repo_entropy.py --format json` runs
- **THEN** `metadata.baseline_written` remains false and
  `.entropy-baseline/latest.json` is not modified by the report command

#### Scenario: Markdown report is generated
- **WHEN** `uv run --no-sync python scripts/governance/audit_repo_entropy.py --format markdown` runs
- **THEN** `.entropy-baseline/latest.json` is not created, replaced, archived,
  or modified by the report command

#### Scenario: hard-gate report is generated
- **WHEN** explicit hard-gate mode is run locally
- **THEN** stdout remains parseable and the baseline file is not written or
  modified by the command

### Requirement: Baseline supports trend comparison

The baseline SHALL preserve enough machine-readable information to compare later
entropy snapshots.

#### Scenario: future audit compares snapshots
- **WHEN** a later audit reads `.entropy-baseline/latest.json`
- **THEN** it can compare total findings, budget-counted findings,
  gate-eligible findings, module scores, high-spread patterns, and cleanup
  priority status against the current snapshot

### Requirement: Governance change review-fix loop blocks closure on P0/P1

Governance-6 work SHALL continue review-fix cycles until the OpenSpec change,
sub-issues, and epic closure evidence have no remaining P0 or P1 findings.

#### Scenario: OpenSpec review reports blocking findings
- **WHEN** a review of the OpenSpec change reports any P0 or P1 finding
- **THEN** the finding is fixed or explicitly descoped in the change artifacts
  and the same review perspective runs again before Stage 5 issue creation

#### Scenario: epic closure review reports blocking findings
- **WHEN** final epic closure review reports any P0 or P1 finding against the
  implemented sub-issues, evidence, or issue closure state
- **THEN** fixes and re-review continue until the final review evidence states
  that no P0 or P1 findings remain

#### Scenario: epic closure evidence is assembled
- **WHEN** final epic closure evidence is assembled for Governance-6
- **THEN** strict OpenSpec validation passes, the broader affected scheduler /
  chain / retry suite passes, baseline report-only commands leave
  `.entropy-baseline/latest.json` unchanged, frontend evidence gates are
  recorded, every in-scope addendum task is closed or explicitly descoped, and
  the final cross-review states that no P0 or P1 findings remain

### Requirement: The current-repo cleanup-priorities test SHALL NOT pin a threshold-derived impact or ordering as a literal

The test that asserts the entropy baseline writer's cleanup priorities for the current repository SHALL pin the entries and fields that are stable by construction, and SHALL NOT pin as a literal a cleanup-priority impact or ordering that flips with the live findings; the threshold and the ordering rule SHALL be pinned by a test over synthetic findings.

#### Scenario: A finding count crosses the impact threshold

- **WHEN** the number of broad-API-mock findings in the repository moves from below the impact threshold to at or above it
- **THEN** the current-repo cleanup-priorities test still passes, and the synthetic-findings test shows the impact and the ordering changing at the threshold

### Requirement: The baseline pin test SHALL NOT pin tracked counts as literals
`tests/test_entropy_audit_baseline_writer_summary.py` SHALL drop the literal assertions on `total_test_files` and `total_instruction_files` read from the tracked `.entropy-baseline/latest.json`, SHALL assert only that those tracked values are positive integers and that `total_modules == len(modules)` in the tracked file (the per-module records carry no test or instruction counts to aggregate), and SHALL keep its existing comparison of a freshly computed baseline against the HEAD inventory (`v1_summary_* == summary`). Refreshing the baseline with `scripts/governance/write_entropy_baseline.py` SHALL then require no test edit, and adding or removing a test or instruction file afterwards SHALL not fail the test.

#### Scenario: Refresh without test edit
- **WHEN** `uv run python scripts/governance/write_entropy_baseline.py` rewrites `latest.json` and archives the previous snapshot
- **THEN** `uv run pytest -q tests/test_entropy_audit_baseline_writer_summary.py` passes unchanged and the CI step "Verify entropy baseline was not written" still passes on a PR that does not touch the baseline

#### Scenario: New test file after refresh
- **WHEN** a new `tests/test_*.py` file is added after the refresh
- **THEN** the pin test still passes
