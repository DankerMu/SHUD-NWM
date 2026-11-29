# Design

## D1. Where the Slurm-wait intervals go

The submit interval is added at the gateway call itself; the poll interval around the poll call:

- `submit_and_wait_cycle_stage`: the `orchestrator.slurm_client.submit_job(...)` call;
- `submit_array_stage`: the `submit_job_array(...)` call;
- `submit_and_wait_cycle_stage` and `resume_cycle_stage`: the call to `poll_cycle_stage_until_terminal` (made
  through the orchestrator helper `_poll_cycle_stage_until_terminal`).

The poll is wrapped whole, as `_submit_and_wait` wraps `_poll_until_terminal`: it is sleeps and status calls, and
the bookkeeping inside it (status and event writes of the polled job, log publication) is small against the
wait. The spec says so in those words; it no longer says "and NO other work". Each wrap is `try` / `finally`, so
a call that raises still attributes the wall it consumed.

The collector and the stage span come from the `ContextVar` slots (`current_scheduler_pass_timing`,
`current_stage_span`) that `execute_candidate_cohort` and `_run_cycle_chain_stages` already bind. With either
slot empty the wrap does nothing. `scheduler_timing.py` owns the helper; callers do not reach for
`collector._ms_from_pass_entry`.

## D2. Candidate records on the cycle path

The cycle path makes one submission per stage for the whole cohort, so there is no per-model call to wrap. One
candidate record is written per basin that entered the stage, keyed `(model_id, basin, source_id, stage_name)`:

- `build_stage_manifest_ms`: the `_build_cycle_stage_manifest` calls;
- `submit_sbatch_ms`, `poll_until_terminal_ms`: the same spans as D1;
- `post_stage_hook_ms`: the `_after_cycle_stage_terminal` calls.

Each is measured once at cohort scope, accumulated over the stage (retries inside the stage add up), and
attributed as an equal share: cohort value divided by the number of entering basins. `total_wall_ms` is the same
equal share of the stage wall; `candidate_started_ms_from_pass_entry` and
`candidate_finished_ms_from_pass_entry` are the stage's bounds.

The identities come from the basin entries of the cohort as the stage is entered: `model_id := entry["model_id"]`,
`basin := entry["basin_id"]`, `source_id := entry["source_id"]` (not `context.source_id`), which is what
`_fan_out_per_basin_ms` matches on (`candidate.basin_id`, `candidate.source_id`). They are handed to the stage
span next to `set_basin_count`, and the records are appended where the span finalises its own record
(`SchedulerPassTiming.stage_span`'s `finally`), so they exist on every exit path, including an error that
escapes the stage loop, and `attribute_per_basin_fields` (called after `orchestrate_cycle` returns) finds them.
A stage that no basin entered writes no record (no division by zero).

Each record also carries the stage's `cycle_id`, and `attribute_per_basin_fields` matches on it when the caller
gives one. Without it, a pass that dispatches two cycles of one source (`max_cycles_per_source > 1`, not the
default) would let the later cohort's fan-out overwrite the earlier cycle's per-basin fields (review round 1).

A sub-phase that did not run in the stage (no poll because the job was terminal at submit; no hook because the
stage returned before one) is `0.0`, not absent.

## D3. What "Slurm wait" means on this path

Wall-clock spent inside the gateway submit call and inside the terminal poll call. A pass that does not poll (an
ambiguous submit that returns early, a reservation that was not won) records the submit span only; a stage that
makes no gateway call records `0`. Nothing is inferred by subtraction.

Counted: `slurm_client.submit_job`, `submit_job_array`, and the whole `poll_cycle_stage_until_terminal` call.

Not counted, and left in `python_time_ms` on purpose (each is short against the poll, and wrapping them is a
separate decision):

- array task accounting (`chain_array_accounting.py`: `get_array_task_results`, `get_array_sacct_output`);
- a log fetch outside the poll (`_try_publish_log_for_advertise`);
- the `sacct` call of `_immediate_forcing_submit_reconcile`;
- anything inside the post-stage hook, which is why `post_stage_hook_ms` can contain a log fetch.

## D3a. The pass-level union

`pass.slurm_wait_ms` is, and is checked as, the union of the recorded intervals
(`scheduler_timing.py::_check_invariants` compares `_union_ms(self._slurm_wait_intervals)` with the pass value).
The spec's formula reconstructed the intervals as `(stage_started + dispatch_ms, stage_finished)`, which puts
each stage's wait at the end of the stage. That was only harmless while every stage wait was `0`. With real
waits in the middle of a stage and cohorts overlapping under `NHMS_SCHEDULER_CONCURRENT_SUBMIT_BOUND > 1`, the
reconstruction is wrong, so the spec now states the invariant on the recorded intervals. No code change.

## D4. What is left alone

`_submit_and_wait` keeps its own wraps. No collector is bound on the `run_chain` path, so they stay inert; the
spec says so instead of presenting that function as the measured one.

## Alternatives rejected

- Narrow the spec to "stage `slurm_wait_ms` is not measured on scheduler passes". It makes the spec true and the
  evidence useless: the split between python and Slurm is the reason the stage layer exists.
- Wrap `submit_and_wait_cycle_stage` whole. It would book manifest building, journal writes and the terminal hook
  as Slurm wait, which is the opposite error.
- One cohort-level candidate record. It breaks the documented key and leaves `attribute_per_basin_fields` with
  nothing to match on `(basin, source_id)`.
