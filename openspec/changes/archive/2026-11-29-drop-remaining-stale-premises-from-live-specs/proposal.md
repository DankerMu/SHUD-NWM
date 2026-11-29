# Drop the remaining stale premises from live specs

## Why

Issue #3495 sections B and C left a second, smaller set of sentences that the code does not support (listed in the
issue comment of 2026-11-29). None of them needs an owner ruling: each was checked against the code and has one
true reading. Leaving them in place keeps specs that tell a reader the runtime only cold-starts, that an upload
is read back, that every stage failure marks the runs failed, and that a
screenshot generator still runs per pull request.

## What Changes

Spec text only. No code behaviour changes.

- `shud-runtime`: the config requirement states how `INIT_MODE` and `.cfg.ic` follow the run's initial state
  instead of "M1 cold-start"; the `.cfg.para` target directory names the SHUD project subdirectory;
  `error_code` is `SHUD_EXIT_<exit code>`; the upload requirement no longer claims a read-back verification;
  "NULL for M1" becomes "when the run has no initial state".
- `qhh-model-production-bootstrap`: a registry with no active model does not block the pass; it selects zero
  models and the operator listing reports it as `no_models_evaluated`. There is no "no-candidate blocker".
- `scheduler-pass-timing-instrumentation`: `file.py:<line>` and `L<line>` references become `file.py::symbol`;
  the stage-name domain cites the constant the timing code gates on and says what a terminal stage does to the
  record count; the slurm-wait requirement states a known gap (the spans are not on the `orchestrate_cycle`
  path) and points at its issue.
- `slurm-job-chain`: "Chain halts when a stage fails" puts the failure on the cycle record instead of on
  every `hydro.hydro_run`, and names the three pipeline events that can carry it.
- `map-layer-timeline-controls`: "Unimplemented meteorology layers are disabled" describes the one toggle that
  has that behaviour (precipitation) and says no temperature or other grid toggle exists.
- `state-and-accessibility-conformance`: the fixture scenario names the single-map page instead of three pages
  that are redirects.
- `visual-token-alignment`: the requirement "Deterministic visual evidence" is removed. It describes the M15
  screenshot generator, which no longer exists; same case as the two capabilities marked historical baseline.

## Impact

- Affected specs: the seven capabilities above.
- Affected code: none. Comment-only and doc-only edits ride in the same PR (see `tasks.md` section 2).
- Not in scope: #3495 section A (six owner rulings), and the `slurm-job-chain` M1-era requirements together
  with the `trigger_forecast` entry point, which need a ruling on whether that entry point stays.
