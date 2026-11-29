# Proposal: the pass-timing lines are read from the unit's stdout file (#3473)

## Why

`scheduler-pass-timing-instrumentation`, requirement "Stdout emission uses one JSON line per event, versioned",
has a scenario titled "journald captures live stage transitions": an operator who runs
`journalctl --user -u nhms-compute-scheduler.service -f` during a pass sees each stage entry as a JSON line.

That cannot hold. The compute role's scheduler unit (`infra/systemd/node22/nhms-compute-scheduler.service`,
tracked byte for byte against the deployed unit by `infra/systemd/node22/MANIFEST.json` and the drift probe)
sets `StandardOutput=append:…/scheduler/logs/nhms-compute-scheduler.log`. The scheduler's stdout goes to that
file and never reaches the journal. Read on the compute control host on 2026-11-29
(`docs/runbooks/receipts/2026-11-29-issue-3443-no-progress-token-location.md`): the unit's journal holds only the
service manager's start, finish and resource lines; the timing lines are in the `.log` file. The routing has been
in place since #868 (2026-07-05).

The requirement itself is true: the scheduler writes one flushed JSON line per event to stdout. Only the place
where the scenario tells an operator to read them is wrong. #3443 fixed the same mistake in the stuck-detection
runbook for stderr.

Owner decision of 2026-11-29 on #3473: change the scenario so that it names the file; do not change the unit.

## What changes

- The spec tooling matches a scenario by its title and refuses a MODIFIED block that drops one, so the
  requirement is removed and added again under the name "Stdout emission uses one flushed JSON line per event,
  versioned". Its first two paragraphs and the scenario "No multi-line output" are carried over byte for byte.
- The new requirement gains one paragraph: the scheduler flushes each line when it writes it (what the code
  does today, `services/orchestrator/scheduler_timing.py`, and what "visible within one flush interval" needs
  when stdout is a file); where the lines can be read is decided by the unit that runs the scheduler; for the
  compute role that is the file named by the unit's `StandardOutput=append:` setting, and the lines are not in
  the unit's journal.
- The scenario "journald captures live stage transitions" is replaced by "The unit's stdout file shows live
  stage transitions" (same THEN, the WHEN names the file) and a second scenario, "The journal of the unit
  carries no timing line", says what `journalctl` does show.
- Tests bind it: the tracked unit routes stdout with `append:` to an absolute path; the spec scenario names that
  setting and no scenario of the capability sends an operator to `journalctl` for timing lines; a line emitted by
  the timing collector is visible in a file-backed stdout while the emitting process is still running.

## What does not change

- No file under `infra/`, `scripts/`, `docs/` changes. The unit is not touched; nothing is deployed. Under
  `services/` only three docstrings and one comment of `services/orchestrator/scheduler_timing.py` change (the
  module docstring, `candidate_span` and `_emit_stdout` said journald reads stdout); no code token changes.
- The other requirements and scenarios of the capability keep their text. No behaviour of the scheduler
  changes: the flush clause states what the collector already does.

## Impact

- Spec: `openspec/specs/scheduler-pass-timing-instrumentation/spec.md` (one requirement).
- Tests: one new test file.
- Code comments: `services/orchestrator/scheduler_timing.py`, docstrings and one comment only.
- Fixture level: `core`. Risk packs: none (documentation truth of a spec scenario plus static and one small
  behavioural test; no runtime change).
