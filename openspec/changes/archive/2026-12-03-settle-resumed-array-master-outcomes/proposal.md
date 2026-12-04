# A resumed array stage settles a failed or cancelled master in the pass that observes it

Issue #3507 (Epic #3217). Owner ruling 2026-12-03 on the one open point: a `cancelled` master stays `cancelled` and is not retried automatically.

## Why

When a scheduler pass resumes an array stage from a row that is already bound to a Slurm job (`resume_cycle_stage`), a `failed` or `cancelled` master is treated differently from the pass that submitted it. For every array stage except the forecast cohort stage, the resume path skips the per-task aggregation and the status override:

- The gateway reports an array master `failed` once every task has ended and at least one of them failed. Without the aggregation the resume path cannot tell a partial failure from a total one: the stage result is `failed`, there is no `partially_failed`, the stage loop's partial retry (which needs the aggregation) cannot run and the per-task outcomes are not recorded. After a fresh submission the same Slurm outcome retries only the basins that failed.
- When the terminal state is reached by polling during the resume, nothing writes the row: the poll loop leaves array rows to the aggregation, and the aggregation is skipped. The gateway's status, error code, exit code, finish time and log reference are lost for that pass. On the production repository the retry decision then reads a row with no error code, classifies it as an unknown failure and marks the job permanently failed, even when Slurm reported a transient failure such as a node failure. A cancelled master leaves its row `running` until the next pass's restart reconcile.

The cycle does not hang (restart reconcile settles the row on the next pass); what is wrong is the accounting and the input to the retry decision.

Where this is reached in production. Admission rejects a second orchestration of a cycle whose row is bound and still running, so a pass normally meets a bound array row only after restart reconcile has made it terminal. Two entries remain:

- Forcing: when a submission's outcome is ambiguous, the immediate submit reconcile binds the row to its Slurm job and the same pass resumes it, polling the master to its terminal state. This is the one production entry to the polled branches.
- Forcing, parse and state_save_qc: a row restart reconcile already wrote `failed` or `cancelled`. Restart reconcile cannot tell a partial failure from a total one either.

## What changes

In `resume_cycle_stage`, for an array stage other than the forecast cohort stage:

- A `failed` master is aggregated and its status override recorded, as after a fresh submission. The result returned to the stage loop carries the recorded status, error code and message and the per-task results, so the partial path and the retry decision see what the pass that submitted the job would have seen.
- Before that aggregation the current basins are put in the task order the row recorded (its cohort members). Task ids are positions in the submitting pass's basin list, and nothing guarantees the resuming pass lists the basins in the same order; forcing already restores the order for a non-terminal row, the other array stages never did. The same reorder now applies to a row that is already `partially_failed`. When a failed master's row records no members or they are not the current basins, it is not aggregated: a row polled to the terminal state in this pass is written with the master's status and the gateway's evidence, a row already terminal is left as its writer recorded it, and the stage fails as a whole. A forcing row that is not terminal and whose member identity does not match keeps its existing outcome (`reconcile_unverified` with `FORCING_RESUME_IDENTITY_MISMATCH`, not polled).
- A `cancelled` master reached by polling is written `cancelled` in that pass with the gateway's terminal evidence. It is not aggregated and not retried, even when some of its tasks succeeded (the gateway reports a master `cancelled` when no task failed and at least one was cancelled): those basins wait for an operator's retry of the stage.
- Anything carrying `SLURM_JOB_TIMEOUT` is not aggregated: this pass's poll timeout (as after a fresh submission) and a `failed` row an earlier pass's timeout handling wrote — the Slurm job may still be running, and its running tasks would count as failed. `submission_failed`, `permanently_failed` and `reconcile_unverified` rows stay excluded.
- A row that was already terminal before the pass is aggregated when it is `failed`; it is rewritten only if the aggregation says `partially_failed`, and no status write or additional status-change event is made for a row whose status does not change.

Spec: `partial-success-handling` gains the requirement "A resumed array stage SHALL settle a failed or cancelled master in the pass that observes it". It narrows "Array job result aggregation" for a cancelled master resumed from its bound row, and says so.

## Must preserve

- `submit_and_wait_cycle_stage` (the fresh-submit path), including what it does with a cancelled master: unchanged.
- The forecast cohort stage on resume: the accepted-submit projection, the settled-master rule (#1410) and the log publication.
- The resume path for a master that succeeded, and for non-array stages.
- The forcing resume identity check and its `reconcile_unverified` outcome.
- `_aggregate_array_stage` and the error code it derives, including its fallback when no task carries a code.
- Restart reconcile and the journal's terminal-status guard.
- Poll-timeout handling: the row and its `SLURM_JOB_TIMEOUT` code.

## Out of scope

- The fresh-submit path aggregates a cancelled master (no task succeeded → `failed` → retried). After this change the two paths differ on a cancelled master by the owner's ruling for the resume path; aligning the fresh-submit path is a separate decision. Reported.
- The aggregation's fallback error code (`NODE_FAILURE` when a failed task carries no code), which makes a codeless failure retriable on both paths. The gateway's task results carry no task-level error code, so in production this fallback is what a failed array gets. Reported.
- `submission_failed` / `permanently_failed` rows on resume.
- A row already `failed` keeps the error code its writer recorded. Restart reconcile writes the code of the Slurm state (a plain non-zero exit maps to a non-transient code), while the aggregation on the pass that polls the job gives the per-task code, with a transient fallback. The same Slurm outcome can therefore be retried when the scheduler polled it and permanently failed when restart reconcile settled it first. The journal's terminal guard keeps the recorded code; this change does not alter it. Reported.
- A cancelled master whose other tasks succeeded: by the owner's ruling it stays `cancelled`, so those basins wait for a manual retry. Aggregating it instead would let them advance but would also put the cancelled tasks through the automatic partial retry. Reported for the owner to revisit if wanted.
- Rows that record no cohort members are never aggregated on resume when their master failed: a single-basin downstream row that carries a model id records none, and so does a repository that does not record members. A member list longer than the journal's cap (256) is not recorded in full and never matches. Reported.
- A row already `partially_failed` whose recorded members are absent or differ from the current basins is still mapped in the order of the resuming pass, as before this change. Follow-up: #3522.

Fixture level: standard. Risk packs: `retry-accounting`, `state-machine-transition`, `resume-path-parity`.
