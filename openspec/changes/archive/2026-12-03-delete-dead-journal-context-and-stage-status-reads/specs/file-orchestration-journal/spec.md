## MODIFIED Requirements

### Requirement: File journal is contract-tested against DB semantics

The system SHALL include repository contract tests that verify file-backed
orchestration state behavior against the scheduler semantics the file journal
is the only implementation of.

#### Scenario: Contract fixtures cover critical repository methods

- **WHEN** repository contract tests run
- **THEN** fixtures cover active orchestration, active pipeline, completed
  pipeline, active Slurm jobs, candidate state and its forcing provenance,
  lifecycle writes, reservation/bind, job status updates, event insertion,
  retry supersession, permanent failure guards, historical migration, and query
  helpers
- **AND** the file journal is the only orchestration repository those fixtures
  exercise; no DB-backed orchestration repository exists to compare against.

#### Scenario: Read-side contract fixtures cover scheduler planning

- **WHEN** #833 focused tests run without `DATABASE_URL`
- **THEN** they prove file-backed active/completed/candidate/active-Slurm
  decisions are visible to scheduler planning
- **AND** no DB-backed active/orchestrator repository factory exists for
  read-side construction to call.
