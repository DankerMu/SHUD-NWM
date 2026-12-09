## ADDED Requirements

### Requirement: A cancelled manual-retry decision's evidence SHALL name the cancelled job row

Every candidate decision `cancelled_manual_retry_required` SHALL carry, as top-level evidence keys, `pipeline_job_id` — the job id of the latest among the cancelled job rows in the candidate's state that no later row of their own canonical stage follows — and, whenever that row's run is a cycle-scope cohort run (a one-model override cohort included), `cohort_run_id` — that row's run id. A decision whose candidate state holds no such row — no cancelled job row, or only cancelled rows that a later row of their canonical stage superseded — SHALL carry neither key, and a row of a run that is not a cycle-scope cohort run SHALL give no `cohort_run_id`. The keys are additions; no existing key changes, and `identity.run_id` stays the candidate's own run id. Bounded evidence summarization SHALL keep both keys.

#### Scenario: The operator can read the run to mark from the blocked row

- **WHEN** a member of a model-less cohort is blocked as `cancelled_manual_retry_required` because the cohort's convert row is `cancelled`
- **THEN** the blocked row's evidence names that row's `pipeline_job_id` and `cohort_run_id`, and the manual-retry tool accepts that `cohort_run_id` as the run to mark

#### Scenario: A one-model cohort's cancelled row is named the same way

- **WHEN** the convert row of a one-model override cohort is `cancelled`
- **THEN** that model's blocked row names the row's `pipeline_job_id` and `cohort_run_id`

#### Scenario: No cancelled job row, no keys

- **WHEN** a candidate is blocked as `cancelled_manual_retry_required` and its state holds no cancelled job row
- **THEN** the evidence carries neither `pipeline_job_id` nor `cohort_run_id`

#### Scenario: A cancelled row that was re-run is not named

- **WHEN** a candidate is blocked as `cancelled_manual_retry_required` because its hydro run is cancelled, and its state holds a cancelled convert row followed by a later convert row of another run
- **THEN** the evidence carries neither `pipeline_job_id` nor `cohort_run_id`

#### Scenario: The keys survive a summarized pass

- **WHEN** a pass holds every member of a cohort behind a cancelled convert row and its evidence is summarized to stay within its size bound
- **THEN** each blocked row still carries `pipeline_job_id` and `cohort_run_id`
