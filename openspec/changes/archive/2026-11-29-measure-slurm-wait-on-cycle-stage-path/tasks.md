# Tasks

## 1. Stage layer

- [x] 1.1 Helper in `scheduler_timing.py` that adds a slurm-wait interval to the current stage span around a
      block (`try` / `finally`; no-op with no collector or no span bound)
- [x] 1.2 Wrap the gateway submit call in `submit_and_wait_cycle_stage` and in `submit_array_stage`
- [x] 1.3 Wrap the call to `poll_cycle_stage_until_terminal` in `submit_and_wait_cycle_stage` and in
      `resume_cycle_stage`

## 2. Candidate layer

- [x] 2.1 Accumulate the four cohort sub-phases on the stage span (`build_stage_manifest_ms`,
      `submit_sbatch_ms`, `poll_until_terminal_ms`, `post_stage_hook_ms`)
- [x] 2.2 When the stage span closes, at level `candidate`, append one record per entering basin with the
      equal shares (design D2), on every exit path; identities from the basin entries (`model_id`, `basin_id`,
      `source_id`); no record for a stage no basin entered
- [x] 2.3 Correct the comments and docstrings that say `_submit_and_wait` creates the records under
      `orchestrate_cycle` (`scheduler_execution.py`, `scheduler_timing.py`, `chain_forecast_execution.py`)

## 3. Tests

Driven through `orchestrate_cycle` (not by calling the collector by hand), with `poll_interval_seconds=0` so the
only wait is the injected one. 3.1–3.6 must be red before the change and green after; 3.7–3.9 pass today and are
regression guards.

- [x] 3.1 Level `stage`, gateway submit and status calls with a known delay, and a known delay injected into
      the post-stage hook (`_after_cycle_stage_terminal`): every canonical stage record has `slurm_wait_ms` at
      least 0.9 × the injected gateway time; the hook delay is in `python_time_ms` (at least 0.9 × it) and not
      in `slurm_wait_ms` (`slurm_wait_ms` ≤ stage wall − 0.9 × hook delay); `pass.slurm_wait_ms` covers the
      stage waits; `invariant_violations` empty
- [x] 3.2 Job terminal at submit: the wait is on the submit span, the stage record has it, and the poll makes no
      status call
- [x] 3.3 Resume leg: an already-submitted, non-terminal job polled to terminal records its poll
- [x] 3.4a A submit call that raises: the stage result (status, error code) is the same with and without a
      collector, and the wall it consumed is in `slurm_wait_ms`
- [x] 3.4b An error that escapes the poll (a governed `ACCEPTED_SUBMIT_RUNTIME_TRANSITION_*` error, or any
      error the poll re-raises): the same error leaves `orchestrate_cycle`, the stage record's `slurm_wait_ms`
      covers the poll, and at level `candidate` the stage's N candidate records exist
- [x] 3.5 Level `candidate`: N records per stage for N entering basins, keyed by the entries' `model_id`,
      `basin_id`, `source_id`; four sub-phase fields each; the N shares of `submit_sbatch_ms` and of
      `poll_until_terminal_ms` add up to the cohort measurement; `0.0` for a sub-phase that did not run; no
      record for a stage no basin entered
- [x] 3.6 Through `execute_candidate_cohort`: the five per-basin and two per-cohort fields land on the records
      of every stage the basin entered
- [x] 3.7 (guard) Levels `stage` and `pass`: `timing.candidates` empty; no stdout line for candidates at any
      level
- [x] 3.8 (guard) The same cycle run with a collector at `candidate`, at `stage`, and with none gives identical
      stage results, gateway call sequence and journal rows
- [x] 3.9 (guard) `publish` (outside the timing domain) and a retry inside a stage: no error; retries
      accumulate into the one stage record
- [x] 3.10 Mutation check: removing any one wrap (submit, array submit, poll, resume poll) turns at least one of
      3.1–3.5 red; wrapping the whole of `submit_and_wait_cycle_stage` instead turns 3.1 red (state which test
      catches which mutation)

## 3a. Review round 1 (after the first commit)

- [x] 3a.1 Wrap the closing `_after_cycle_stage_terminal` call of `_retry_partial_array_stage` (it runs inside
      the stage span on the retry path); test with a `retry_service` and a delay in that hook
- [x] 3a.2 `cycle_id` on the cycle-path candidate records; `attribute_per_basin_fields` matches on it; test with
      two cycles of one basin and source in one collector
- [x] 3a.3 Guard 3.8 widened: happy path, partial failure with the nested retry, a raising submit, an error
      escaping the poll; levels `candidate`, `stage`, `pass` and no collector; non-empty sequences asserted
- [x] 3a.4 3.6 asserts the values each basin's records carry, not only that the fields exist
- [x] 3a.5 The two scenarios of "python-time and slurm-wait attribution…" state what the tests through
      `orchestrate_cycle` pin (edited in the main spec after archive); erratum wording corrected

## 4. Docs and spec

- [x] 4.1 `docs/runbooks/receipts/issue-869-node22-sub11-live-audit-2026-07-06.md`: erratum note — the stage
      `slurm_wait_ms` values it reads were `0` by construction (#3498), so "Slurm is not the bottleneck" does
      not follow from them
- [x] 4.2 Archive this change; `openspec validate --specs --strict --no-interactive`

## Evidence Floor

- `openspec validate measure-slurm-wait-on-cycle-stage-path --strict --no-interactive`
- `uv run ruff check --no-cache .`
- pytest: the new tests, `tests/test_scheduler_timing.py`, `tests/test_chain_stage_poll_isolation.py`,
  `tests/test_orchestration_chain.py`, `tests/test_production_scheduler.py`, and every test file that imports
  `chain_stage_execution` or `scheduler_timing`
- red/green for section 3 and the mutation check of 3.10, with the commands
- hard gate finding count unchanged (213 / 0 failing)
- node-27: the touched-module test files on the real-DB oracle host
- CI: full sharded suite green
- Live, before the fix (done, read-only, on the issue): six real submitting passes on the compute control host,
  16 stage records each, every stage `slurm_wait_ms` `0`, `pass.slurm_wait_ms` equal to the restart-reconcile
  value
- Not claimed: the same reading after the fix. It needs the production checkout updated, which is a production
  action with its own go-ahead; it is recorded on the issue when it happens.
