# Proposal: the output-absence recompute has a cap of its own, two per candidate and cycle (#3478, question 1)

## Why

The output-absence recompute channel restarts a candidate from `forecast` when a downstream stage failed and the state
shows no durable forecast output. It reads no retry budget (#1161), emits no retry-attempt floor, and nothing else
bounds how often it fires for one candidate. The paths that stop it are all exits from its geometry: durable output
shows up, the failure moves to the forecast stage, a pipeline goes active, or the forcing guard blocks.

One loop has no exit. The forecast rerun ends succeeded, the state still shows no durable output, and the downstream
stage fails again with an approved code. Every round costs a full forecast plus the downstream stages. The
no-progress circuit never sees it, because a retry decision is not a blocked row. The loop was not observed in
production; it is what the code allows.

Owner ruling of 2026-11-29 on #3478, question 1: a cap of the channel's own, N = 2 per candidate per cycle; past the
cap the candidate is `blocked` with reason `missing_forecast_output_recompute_exhausted`; the #1161 budget exemption
stays.

## What changes

- **A provenance stamp.** When a forecast cohort submission is reserved, the cohort master records which of its
  models the scheduler restarted through the recompute channel (`missing_output_recompute_model_ids`), the same way
  it already records quarantine reruns and budget re-entries. Nothing durable distinguished a recompute-minted
  forecast row before: the attempt suffix is shared with ordinary retries, manual retries and quarantine reruns.
  One scheduler decision stamps one master: a forecast the chain retries inside the same invocation is not stamped
  again, so a node failure on the recompute's own forecast does not spend the second recompute.
- **A count.** The file journal counts, for a source, cycle and model, the cohort masters whose stamp names the
  model, whatever their status.
- **The cap.** In candidate evaluation, after the decision ladder and its rewrites, a decision that is still the
  recompute (`retry_missing_forecast_output`) is turned into `blocked` /
  `missing_forecast_output_recompute_exhausted` when the count is two or more. The decision ladder itself, the
  channel, its approved code set and the forcing-package guard are untouched; the retry budget is still not read.
- **Operator surface.** The new blocked decision joins the operator-action listing. The exit is the existing
  manual-retry marker, whose lane runs before the channel.
- **Spec.** `job-retry-mechanism`: one ADDED requirement; the two requirements that describe the channel say where
  the cap applies. Runbooks name the reason and its disposal.

## Out of scope

- A reset of the count (the ruling is per candidate per cycle), an env key for N, a cap on any other channel.
- The no-progress circuit's observe-only contract: the blocked row is observed like any other blocked row.
- Database-backed repositories: the count is an accessor of the file journal, the repository of the compute role.
  A repository without the accessor has no cap, as with the quarantine breaker.

## Impact

- Code: `services/orchestrator/accepted_submit_identity.py`, `chain_types.py`,
  `chain_forecast_orchestrator_cycle.py`, `file_orchestration_journal.py`, `scheduler_candidates.py`,
  `operator_action_listing.py`.
- Tests: `tests/test_production_scheduler.py`, `tests/test_file_orchestration_journal.py`,
  `tests/test_warm_start_chaining.py` or its sibling for the frozen field, `tests/test_operator_action_listing.py`,
  the journal cluster-map fixture.
- Spec: `job-retry-mechanism` (one ADDED, two MODIFIED requirements).
- Docs: `docs/runbooks/scheduler-dbfree-typed-reasons.md`, `docs/runbooks/failed-basin-retry.md`.
- Deployment: the scheduler runs from the production checkout of the compute role; the change takes effect there
  only after that checkout is fast-forwarded at a pass boundary, a separate production action. Rows written before
  the deploy carry no stamp and count as zero.
