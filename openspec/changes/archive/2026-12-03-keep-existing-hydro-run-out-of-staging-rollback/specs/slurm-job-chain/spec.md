## MODIFIED Requirements

### Requirement: Hydro run status on the cycle path

On the `orchestrate_cycle` path — staging, submission and terminal handling of the forecast stage — the orchestrator SHALL write a basin's hydro run status at these points and no others:

- **Creation.** Staging the forecast runtime manifests creates one hydro run per active basin with status `created`, after every manifest of the stage has been written and validated. If a run with that id already exists and its status is neither `failed` nor `cancelled`, creation SHALL leave the stored status unchanged and return the existing row; a `failed` or `cancelled` row is replaced by a new `created` row. Creation SHALL tell its caller whether it wrote a `created` row or returned the existing row without writing it, decided under the same journal lock as the write. What a rerun under the same run id carries onto the durable row is stated in `production-scheduler-orchestration` ("A same-run_id forecast rerun SHALL carry the current submission attempt onto the durable hydro_run row").
- **Staging failure.** If creating a run, or attaching the manifest path, assembly payload and output URIs to its basin, raises, every run this staging call has created SHALL be set to `failed` with the error's `error_code`, or `RUNTIME_MANIFEST_STAGING_FAILED` when it has none. A run that already existed and that creation returned unchanged is not one this call created: staging failure SHALL NOT write it. A failure of one of these updates SHALL NOT stop the rest. The error is then re-raised to the stage submission, which handles it as a failed forecast submission (next item).
- **Failed forecast submission.** With a repository that supports accepted-submit reconcile (the file journal, the only repository implementation), a forecast submit failure that is not ambiguous — any error raised inside the submit attempt before the gateway call (runtime-manifest staging, the forecast stage-manifest rebuild after staging, the manifest index write) or a gateway error with a proven `rejected` disposition — SHALL be committed as one rejection batch. That batch sets to `failed`, with the error's code or `SBATCH_SUBMISSION_FAILED`, each run named in the master's `cohort_members` whose `submission_attempt` equals the rejected attempt and whose status is active. When the rejection is not committed, `ACCEPTED_SUBMIT_TRANSITION_CONFLICT` is raised and no hydro run status is written. An ambiguous failure (the gateway call was entered and the error carries no `rejected` disposition, e.g. `SLURM_GATEWAY_UNAVAILABLE` or an invalid submit response) writes no hydro run status. Without that capability, a forecast submit failure sets every active basin's run to `failed` with the recorded error code, or `SBATCH_SUBMISSION_FAILED` when there is none.
- **Terminal forecast array.** With a repository that supports accepted-submit reconcile, the terminal projection — applied only when the accounting gives every cohort task a terminal outcome and the master Slurm job id matches; otherwise it defers and writes no hydro run status — sets each newly projected task's run: `succeeded` for a succeeded task, clearing the error code and message; `failed` for a failed or cancelled task (both are projected as failed), with the task's error code or `SLURM_JOB_FAILED`. Both writes carry the task's Slurm job id and apply only to a run whose error code is empty, `SLURM_GATEWAY_UNAVAILABLE` or `SLURM_RESERVATION_LOST`, and whose status is active or is `failed` with one of those two codes. A task already projected to a terminal outcome is not projected again. Without that capability the stage's terminal hook writes instead: `succeeded` for a succeeded task, `failed` for a failed or cancelled task with the task's error code, or `FORECAST_TASK_FAILED` / `FORECAST_TASK_CANCELLED` when it has none. A stage result of `reconcile_unverified` writes no hydro run status from the hook.

The orchestrator SHALL write no hydro run status other than `created`, `failed` and `succeeded` at these points; in particular it SHALL NOT write `staged`, `pending`, `submitted`, `running` or `parsed`. Those statuses stay in the shared vocabulary: the SHUD runtime writes `staged` and `running` and the output parser writes `parsed` when they run with a database repository, and the scheduler's decision code and the journal's completed-pipeline probes read the status sets. How retry permission, operator-verified demotion and the restart-reconcile cohort projection treat an active row is stated in `production-scheduler-orchestration` ("Hydro run status sets have one definition shared by chain and the file journal").

#### Scenario: Staging creates the runs
- **WHEN** the forecast stage of a cycle stages runtime manifests for three active basins, all three manifests validate, and no hydro run with those ids exists
- **THEN** three hydro runs exist with status `created`, one per basin, each carrying the manifest's `submission_attempt`

#### Scenario: A failure part-way through staging fails the runs already created
- **WHEN** creating the second basin's hydro run raises an error that has no error code
- **THEN** the first basin's run, created by this call, is `failed` with `RUNTIME_MANIFEST_STAGING_FAILED`
- **AND** the error propagates out of staging and the forecast stage records it as a failed submission

#### Scenario: A failure part-way through staging leaves a run that already existed unchanged
- **WHEN** on the file journal a rerun under the same run ids stages the forecast stage, the first basin's run already exists as `succeeded` and creation returns it unchanged, and creating the second basin's run raises
- **THEN** the first basin's run is still `succeeded`, with the error code and error message it had before the rerun
- **AND** the error propagates out of staging and the forecast stage records it as a failed submission, which does not write that run either

#### Scenario: A proven rejection fails the cohort's runs in one batch
- **WHEN** the gateway rejects the forecast array submission with a proven rejection, on the file journal
- **THEN** in one batch every cohort member's run at the rejected attempt and in an active status is `failed` with the rejection's error code
- **AND** the per-basin failure write that otherwise follows a failed submission is skipped

#### Scenario: An ambiguous submit failure leaves the runs as they are
- **WHEN** the gateway is unavailable during the forecast array submission
- **THEN** no hydro run status is written

#### Scenario: Terminal tasks set each run through the projection
- **WHEN** the forecast array of a cycle run against the file journal ends with task 0 succeeded and task 1 failed, every task has a terminal outcome and the master Slurm job id matches
- **THEN** the terminal projection sets task 0's run to `succeeded` with no error code and task 1's run to `failed` with the task's error code, or `SLURM_JOB_FAILED` when there is none
- **AND** the stage's terminal hook writes no hydro run status

#### Scenario: Statuses the cycle path never writes
- **WHEN** a cycle runs from staging to a terminal forecast array
- **THEN** every hydro run status written by the orchestrator is `created`, `failed` or `succeeded`
