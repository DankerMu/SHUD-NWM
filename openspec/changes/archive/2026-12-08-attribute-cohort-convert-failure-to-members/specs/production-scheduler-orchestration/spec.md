## MODIFIED Requirements

### Requirement: A model-less cohort row SHALL be attributed by recorded cohort membership

Each model-less cycle-scope cohort row visible to a candidate SHALL be classified from the `cohort_members` that row itself records, using the same completeness rule as active-pipeline detection. The classification SHALL be made before the candidate state is compacted. A row SHALL NOT borrow another row's list or the run's union: a pre-change downstream row of a run whose forcing or forecast row records members stays `unwitnessed`, because those lists do not describe which members that downstream row ran for. It SHALL have four values:

- `member`: the row's complete recorded membership contains the candidate.
- `non_member`: the row's complete recorded membership does not contain the candidate.
- `incomplete`: the row's recorded membership is truncated or invalid.
- `unwitnessed`: the row records no membership.

`member` rows of the `convert`, `forcing`, `parse`, `state_save_qc` and `publish` stages SHALL count as the candidate's own on both sides. A `member` convert row SHALL NOT complete a candidate: only the stages that complete a pipeline do. A forecast array master is not attributed this way; its per-member truth is the per-model task projection rows. The two sides are:

- the failure side: latest failure, permanence, retry count, identity filtering, attempt floor, and decision authority;
- the success side.

`non_member` rows SHALL affect neither side. A permanently failed `incomplete` row SHALL block the candidates it is visible to with `cohort_membership_unprovable`. `unwitnessed` rows SHALL keep their existing semantics. A candidate with its own terminal success for the cycle SHALL NOT be blocked by `cohort_membership_unprovable`, and a manual-retry marker SHALL clear that block as it clears the permanent-failure guard. The downstream-stage member record SHALL add only `cohort_members`, SHALL NOT add any accepted-submit master marker, and SHALL be limited to repositories supporting accepted-submit reconcile.

Every model-less cohort master row of a stage downstream of forecast SHALL record its members at creation.

When a `member` array row ended with only some of its tasks failed (`partially_failed`, or `permanently_failed` reached from a partial failure), the failure side SHALL attribute the row only to the members whose own task failed, was cancelled, or is unverified. A member whose own task succeeded SHALL NOT receive that row's failure. When the per-member task outcomes of such a row cannot be determined, the row SHALL NOT be attributed as a failure to any member.

#### Scenario: Multi-member cohort permanent state_save_qc failure blocks members

- **WHEN** a three-member cohort's `state_save_qc` exhausts its retries and is marked `permanently_failed`
- **THEN** each member candidate decision is `blocked` by `permanent_failure_guard` with `failure.stage=state_save_qc` and `automatic_retry_allowed=false`

#### Scenario: Transient cohort failures consume the retry budget across passes

- **WHEN** the same cohort's `state_save_qc` fails transiently, across two or more passes
- **THEN** each member's attempt equals the cohort row's `retry_count` and is never stuck at 0, and within a pass automatic retry stops when the aligned budget is exhausted (the restart-cohort run id resetting its retry suffix across passes is pre-existing behavior shared with single-model cohorts, and is out of scope)

#### Scenario: A strict-subset restart cohort is witnessed by its own rows

- **WHEN** a `state_save_qc` restart cohort containing only some of the original members is created, and it later succeeds or fails permanently
- **THEN** its rows record their members, its success is credited to exactly those members without resubmission, and its permanent failure blocks exactly those members

#### Scenario: Siblings, incomplete and unwitnessed rows

- **WHEN** a sibling cohort of the same cycle without the candidate fails or succeeds
- **THEN** that cohort's rows do not change the candidate's decision
- **WHEN** a permanently failed cohort row's recorded membership is incomplete
- **THEN** the candidates it is visible to are blocked with `cohort_membership_unprovable`
- **WHEN** a historical cohort run records no membership at all
- **THEN** decisions are identical to the pre-change behavior
- **WHEN** a pre-change downstream row without its own `cohort_members` succeeded in a run whose forecast row records members, and one of those members' forecast task failed
- **THEN** that member's decision is identical to the pre-change behavior (the downstream success is not credited to it)

#### Scenario: A partially failed array row blocks only the members whose task failed

- **WHEN** a three-member cohort's `state_save_qc` array ends with two tasks succeeded and one failed with a non-transient error
- **THEN** only the member whose task failed carries the failure; the two members whose tasks succeeded are not blocked by `permanent_failure_guard` and are not resubmitted

#### Scenario: A shared cohort's permanently failed convert blocks every member

- **WHEN** the convert row of a three-member model-less cohort is `permanently_failed` (`SLURM_JOB_FAILED` or `CONVERT_FAILED`) and records its three members
- **THEN** on every later pass each member candidate's decision is `blocked` by `permanent_failure_guard` with `failure.stage=convert` and `automatic_retry_allowed=false`, no member is dispatched, and no Slurm job is submitted for that cycle

#### Scenario: Override and shared cohorts of one cycle block alike

- **WHEN** a cycle has one override model (its own cohort, its convert row names it) and two models in the shared cohort, and both convert rows are `permanently_failed`
- **THEN** all three candidates are `blocked` by `permanent_failure_guard`, each by its own cohort's row

#### Scenario: A manual-retry marker releases the shared cohort

- **WHEN** the operator marks the permanently failed convert row's run for a manual retry
- **THEN** each member's decision is `retry` with `manual_retry_requested`, the next pass dispatches the cohort with its retry attempt, the convert job is submitted again — as the retry successor of the failed row when the cohort is dispatched under that row's own run, as a first row when it is dispatched under another run (the full-chain run used once the cycle's canonical product is ready) — and after that job succeeds the members proceed to forcing
- **WHEN** the re-submitted convert job fails permanently again
- **THEN** the members are blocked again and their evidence names the row and run of that latest failure

#### Scenario: An in-flight shared-cohort convert row keeps its members skipped

- **WHEN** the model-less cohort convert row of a cycle is submitted or running
- **THEN** its member candidates are skipped with reason `active_slurm_job` and are not dispatched, as before this requirement named `convert`

#### Scenario: A shared cohort's convert that used up its retries blocks every member

- **WHEN** the convert row of a model-less cohort failed with a transient error and the retry service used up its budget and marked it `permanently_failed`
- **THEN** each member candidate is `blocked` by `permanent_failure_guard` with `failure.reason_code` equal to that transient code

#### Scenario: A shared cohort's convert row still failed at the retry limit blocks every member

- **WHEN** the latest convert row of a model-less cohort is still `failed` with a transient error and its attempt has reached the retry limit
- **THEN** each member candidate is `blocked` with `decision=permanent_failure` and reason `retry_limit_exhausted`

#### Scenario: A succeeded convert row does not complete its members

- **WHEN** the model-less cohort convert row succeeded, no later stage row exists and the member's state holds no failure of another stage
- **THEN** each member candidate continues at forcing and is not treated as complete

## ADDED Requirements

### Requirement: A permanent-failure decision's evidence SHALL name the failed job row

Every candidate decision built by the permanent-failure rung (`decision=permanent_failure`, whichever of its reasons) SHALL carry, as top-level evidence keys next to `failure`, `pipeline_job_id` — the job id of the latest failed row the failure was read from — and, whenever that row's run is a cycle-scope cohort run (a one-model override cohort included), `cohort_run_id` — that row's run id. A decision whose candidate state holds no failed job row of the failed stage SHALL carry neither key, and a row of a run that is not a cycle-scope cohort run SHALL give no `cohort_run_id`. The keys are additions; no existing key changes. Bounded evidence summarization SHALL keep both keys.

#### Scenario: The operator can read the run to retry from the blocked row

- **WHEN** a member of a model-less cohort is blocked by `permanent_failure_guard` because the cohort's convert row is `permanently_failed`
- **THEN** the blocked row's evidence names that row's `pipeline_job_id` and `cohort_run_id`, and the manual-retry tool accepts that `cohort_run_id` as the run to mark

#### Scenario: The latest failed row is the one named

- **WHEN** a cohort's convert row failed, its retry successor failed too, and the members are blocked
- **THEN** the evidence names the successor row's `pipeline_job_id`

#### Scenario: The keys survive a summarized pass

- **WHEN** a pass blocks every member of a 132-member cohort and its evidence is summarized to stay within its size bound
- **THEN** each blocked row still carries `pipeline_job_id` and `cohort_run_id`
