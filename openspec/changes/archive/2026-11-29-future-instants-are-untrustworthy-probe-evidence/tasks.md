# Tasks: an instant ahead of the probe's clock is untrustworthy evidence (#3484)

Fixture level: `core`. Risk packs: alerting (a wrong rule sends mail on every probe tick).

## Must preserve

- No verdict is added, removed, renamed or reordered in either probe; the exit-status mapping is unchanged.
- No existing test changes its assertions, with one exception: a test that pins the closed set of receipt keys
  (`tests/test_node22_refresh_timer_health_thresholds_and_receipt.py`, the r14 key set, and any equivalent pin of
  the stall probe) gains the added keys; no key is removed or renamed. In particular the z-series of #3480
  (`tests/test_node22_scheduler_stall_health.py`) and the r8c tests of the refresh probe stay green unchanged, and
  `test_i16…` (a trigger two minutes after `NOW` graded at `NOW + 175 min`) is untouched.
- No threshold default, env key, unit file, installer or CLI flag changes. The probes stay read-only and
  database-free; neither imports the other.
- The refresh probe's next-elapse check is untouched.
- The untracked `openspec/config.yaml` is not committed.

## 1. Stall probe (`scripts/node22_scheduler_stall_health.py`)

- [x] 1.1 A module constant for the tolerance (five minutes). A last trigger more than the tolerance after `now` is
      recorded as an evidence error, so the tick is `probe_failed` at precedence 1, whether or not the service is
      running.
- [x] 1.2 The same for the recorded start time of the newest pass artifact in the graded window.
- [x] 1.3 The receipt names the instant, the minutes ahead and the tolerance (the existing evidence-error text and
      the existing age fields may carry it; the tolerance is a field, so the verdict can be re-derived).
- [x] 1.4 Tests, one per scenario of the delta: trigger 238 min ahead with healthy units and passes; trigger 30 min
      ahead while the service is running; newest pass start more than the tolerance ahead, both with the service
      idle and with it running; trigger and pass start ahead by less than the tolerance graded `ok`; exactly at
      the tolerance graded `ok`. The comparison is on the time difference, not on the rounded age.
- [x] 1.5 The issue's reproduction is pinned: a healthy lane whose last-trigger string is read about 238 minutes
      into the future (a zone token misread under `TZ=America/New_York`, or the equivalent literal instant) is
      `probe_failed`, exit non-zero.

## 2. Refresh timer-health probe (`scripts/node22_refresh_timer_health.py`)

- [x] 2.1 A module constant for the tolerance (five minutes). A not-active timer whose inactive-enter time is more
      than the tolerance after `now`: `probe_failed`, before every other verdict.
- [x] 2.2 A manifest instant more than the tolerance after `now` (whichever source resolved the age: the latest
      receipt or the history fallback): `probe_failed`.
- [x] 2.3 The receipt carries the tolerance (`future_tolerance_minutes`) beside the inactive-enter timestamp, the
      manifest age and `generated_at`, from which the verdict can be re-derived.
- [x] 2.4 Tests, one per added scenario of the delta: inactive-enter time two hours ahead; future manifest with
      healthy timer signals; future manifest with a timer idle past the dwell (`probe_failed`, not
      `timer_stopped`); the latest receipt without a usable time and a future-dated history receipt; inside the
      tolerance and exactly at it graded healthy. A future-dated latest receipt does not fall through to the
      history.

## 3. Mutations (each applied, shown red, reverted)

- [x] 3.1 Stall: the trigger check removed (1.4 first two cases red); the pass-start check removed; either check
      moved behind the "service is running" gate (its running case red); the comparison made `>=` (the boundary
      case red); the tolerance set to 300 minutes (the 238-minute case red).
- [x] 3.2 Refresh: the inactive-enter check removed; the manifest check removed; the manifest check moved below
      the stopped-timer step (the "outranks a stopped timer" case red); the comparison made `>=`; the tolerance
      set to 300 minutes.

## 4. Runbooks

- [x] 4.1 `docs/runbooks/production-ops/stuck-detection.md`: the `probe_failed` disposal of the stall probe names
      the new cause and what to read (the receipt's instant and minutes ahead; `timedatectl`, the host zone).
- [x] 4.2 `docs/runbooks/production-ops/file-provider-refresh.md`: the same for the refresh timer-health probe.

## 5. Archive

- [x] 5.1 `openspec archive future-instants-are-untrustworthy-probe-evidence --yes` in the final push.

## 6. Issue

- [x] 6.1 Post on #3484 that the refresh probe's next-elapse check is not covered, with the reason, for the owner.

## Evidence Floor

- `uv run pytest -q` on every test file that imports either probe or reads either runbook page, green locally and on
  node-27 (also once with `TZ=America/New_York` in the process environment).
- The mutation table of section 3 with one red line each.
- `uv run ruff check --no-cache .`; `openspec validate future-instants-are-untrustworthy-probe-evidence --strict
  --no-interactive`; markdownlint on the edited pages; the hard gate's finding and failing counts before and after.
- A dry read on the compute control host is NOT part of this change: the probes there run the deployed checkout.
