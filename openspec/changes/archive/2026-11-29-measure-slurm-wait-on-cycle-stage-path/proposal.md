# Measure the Slurm wait on the cycle-stage path

## Why

Issue #3498. A scheduler pass submits each stage through `orchestrate_cycle` →
`chain_stage_execution.py::submit_and_wait_cycle_stage`. The Slurm-wait intervals and the candidate span are
opened only in `chain_forecast_execution.py::_submit_and_wait`, which `run_chain` calls and on which no timing
collector is ever bound. On every scheduler pass, therefore:

- each `timing.stages[].slurm_wait_ms` is `0`, and all gateway submit and poll time (including the wait for SHUD
  to finish) is booked as `python_time_ms` / `dispatch_ms`;
- `pass.slurm_wait_ms` is the restart-reconcile `sacct` wait only;
- `timing.candidates` is empty at level `candidate`, so the seven per-basin and per-cohort fields that
  `scheduler_execution.py::_fan_out_per_basin_ms` attaches are dropped too.

The invariants cannot see it: `python_time_ms` is computed as `total_wall_ms - slurm_wait_ms`. A local probe
(18 gateway calls of 50 ms each under `orchestrate_cycle`) reproduced `slurm_wait_ms` `0.0` on all five stages
and zero candidate records. The numbers are read by people when deciding where a pass is slow; they point at
python every time.

## What Changes

- The gateway submit call (`submit_job`, `submit_job_array`) and the terminal poll
  (`_poll_cycle_stage_until_terminal`) on the cycle-stage path, including the resume leg, add a slurm-wait
  interval to the current stage span.
- At level `candidate` the cycle-stage path writes one candidate record per basin that entered the stage. The
  four chain sub-phases (`build_stage_manifest_ms`, `submit_sbatch_ms`, `poll_until_terminal_ms`,
  `post_stage_hook_ms`) are measured once for the cohort and attributed as an equal share, the convention the
  capability already uses for `stage_raw_input_ms` and `orchestrator_dispatch_ms`.
- The capability spec drops the "Known gap" paragraph and names the functions that carry the spans.

Timing only. No change to what is submitted, polled, written to the journal, or returned; no change to how an
exception propagates. Timing schema version unchanged: the fields already exist in the schema, they were always
`0` or absent.

## Fixture

- Fixture level: `standard`
- Risk packs: `observability-on-hot-path` (the wrapped calls are the production submit and poll),
  `concurrency` (stage spans are bound per worker thread through `ContextVar`)
- Must preserve:
  - stage results, cycle result, gateway call sequence and journal writes are identical with a collector bound,
    with none bound, and at every level;
  - a wrapped call that raises is handled exactly as today (a submit error still becomes the same stage result
    and error code; an error that escapes the poll still escapes `orchestrate_cycle` unchanged), and the wall it
    consumed is still attributed;
  - the `dispatch_ms` backfill after the span closes, `basin_count`, and the stage stdout lines are unchanged;
  - the timing code never raises into the chain;
  - `invariant_violations` stays empty on a clean pass;
  - `publish` and any stage outside the timing domain opens no span and the wraps are no-ops there;
  - nothing is written to stdout for candidates.
- Required evidence: see `tasks.md` Evidence Floor.

## Impact

- Affected spec: `scheduler-pass-timing-instrumentation`
- Affected code: `services/orchestrator/chain_stage_execution.py`, `chain_forecast_execution.py`
  (`_run_cycle_chain_stages`), `scheduler_timing.py`; comments in `scheduler_execution.py`
- Deployment: takes effect on the compute role only after the production checkout is updated (a production
  action that needs its own go-ahead). Until then the receipts keep the old shape. The before-fix reading of
  real pass evidence is on the issue (six submitting passes, 16 stage records each, every `slurm_wait_ms` `0`).
- Not in scope: `_submit_and_wait` and `run_chain` keep their instrumentation untouched (whether that entry point
  stays is an open ruling under #3495); the 2026-07-06 live receipt for #869 gets an erratum note, not a rerun.
