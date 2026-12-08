# Design

## Rules

1. **The check.** After the last source's checks, on every pass and whatever `NHMS_DOWNLOAD_HEALTH_SOURCES` says, the probe evaluates the unit `nhms-node27-autopipe.service` (a constant) exactly as check (A) evaluates a download unit: one `systemctl --user show` with the same four properties; `LoadState != loaded`, a failed / timed-out / undecodable `show`, an unknown `ActiveState`, a missing or unusable `InactiveExitTimestampMonotonic` in a running state → `ProbeError(CODE_SYSTEMCTL, unit=nhms-node27-autopipe.service, reason=…)` with the reasons (A) already uses; `inactive` / `failed` → ok; a running state with run time `>=` the maximum → breach `run_too_long:autopipe`.

2. **One implementation.** The body of `check_run` becomes the shared core, parameterised by what differs: the unit name, the breach key, the maximum, and how the line labels the check. `check_run(plan, systemctl, monotonic)` keeps its signature (an existing test calls it with a `SourcePlan`) and its output for a source, byte for byte.

3. **The knob.** `NHMS_DOWNLOAD_HEALTH_AUTOPIPE_RUN_MAX_MINUTES`, default `180.0`, validated like the other run maxima (`_knob_number`, `low=0.0`, closed, `high=MAX_RUN_MAX_MINUTES`): empty, not a number, not finite, negative or above 4320 → exit 2 `code=CONFIG key=<key> reason=<the existing reason for that case>`, before anything is observed. `0` = any running tick is a breach (manual receipts only).

4. **The line.** `download-health: unit=autopipe check=run <detail> result=<ok|BREACH|ERROR>` — the label is `unit=autopipe`, not `source=…`; `<detail>` is what (A) prints (`state=…`, and in a running state `run_minutes=… max_minutes=…`, or `reason=…` on an error). It forms a group of its own for the existing ordering: groups in trouble first (sources in configuration order, then autopipe), then the others in the same order. With nothing in trouble it is the last check line, directly before the `VERDICT` block.

5. **Keys.** In `breaching=`, `due=`, `suppressed=` and the error path's `breaching=`, `run_too_long:autopipe` comes first, then the sources' keys in their existing order. (The lists name 8 keys; the one source-less key must not be among the counted rest.) The breaches are collected in check order today, which would put the autopipe key last: the reordering is done once, on the collected list, before `dedup` and before any line is formatted — not in the formatting of one line. `dedup` is unchanged and does not depend on the order; the state file is written with sorted keys as today.

6. **Order of calls.** The autopipe `show` is the last `systemctl` call of a pass. An error of any check does not stop the others: every check is evaluated and listed, every error has its `VERDICT: ERROR` line in check order (existing behaviour, now with up to one more line — the autopipe unit's is the last of them).

7. **Bounds.** The true worst case is 16 lines: 7 check lines (three per source, one for autopipe), 7 `VERDICT: ERROR` lines (every check in error — a backlog check can carry an error and breaches at once), one `VERDICT: breaching=` line, one runbook line → within `MAX_REPORT_LINES = 24`, nothing truncated. (`_emit` prints the last 24 lines, so a test of the bound asserts the exact count and that the first line is a check line, not `<= 24`.) Time: three `show` calls of at most `SYSTEMCTL_TIMEOUT_SECONDS = 30` each, plus the readiness reads (under a second for the production window, measured for #3545) → inside the unit's `TimeoutStartSec=120`.

## Existing test functions whose expectations change — the complete list

Ten functions fail after the implementation until their expectation is changed as listed (compared per function, not per parametrised case — in the `== 4` function only the case without older cycles reaches that assertion). Everything else in `tests/test_node27_download_health_alert.py` passes unedited. `FakeSystemctl` already answers an unconfigured unit with `_idle()` (loaded, inactive), so tests that use the fake see one more ok line and nothing else.

| Test | Change |
|---|---|
| `test_the_2026_12_06_geometry_names_ifs_its_run_time_and_the_maximum` | the expected report gains `download-health: unit=autopipe check=run state=inactive result=ok` before the `VERDICT` block |
| `test_an_older_cycle_still_incomplete_after_it_stopped_being_due_is_a_breach` | same line added to the expected report |
| `test_readiness_raising_on_an_older_cycle_is_exit_2_and_stops_that_sources_backlog` (both cases) | same |
| `test_a_source_whose_only_trouble_is_its_backlog_is_reported_first` | same |
| `test_the_due_cycle_raising_while_the_window_is_open_is_exit_2_and_the_backlog_still_runs` | same |
| the three tests that assert a number of report lines (today `== 6`, `== 4`, `== 8`) | each count + 1 |
| `test_the_only_systemctl_invocations_are_user_show_of_the_download_units` | the stand-in executable answers for the autopipe unit too; the logged invocations are three, the third the autopipe unit with the same arguments |
| `test_undecodable_systemctl_output_is_exit_2_systemctl` | the expected error lines gain the autopipe unit's `code=SYSTEMCTL … reason=undecodable_output` |

If the implementer finds another existing test that fails, that is a finding to report, not an edit to make.

One existing test is strengthened without going red first: `test_the_env_example_documents_every_knob_commented` — its literal key list gains the new knob (the template's new commented line would pass the old list too).

Helpers may change, tests through them may not: `UNIT` gains an `autopipe` entry (nothing iterates over `UNIT`), so `FakeSystemctl(autopipe=…)` can script the autopipe unit's answer like a source's; the stand-in writer `_write_shim` may learn to answer for the autopipe unit (idle by default) — the other tests that use it assert on the first error line and keep passing either way.

## Facts the tests must respect

- The source scans: no whole word `start`, `stop`, `enable`, `disable`, `restart`, `reload`, `daemon-reload` anywhere in the script (comments and strings included) — say "tick", "run", "began"; the pinned `subprocess.run` arguments; no database or mail path; no runner import.
- `tests/test_node27_parse_failure_residency_alert.py::test_the_autopipe_unit_still_has_no_on_failure` pins the absence of `OnFailure=` on the autopipe unit; that the unit file is byte-identical is the `git diff --exit-code` row of task 1.7.
- The probe's unit test pins directives only; comment edits there are free.
- An existing test pins one line of the script's module docstring verbatim (the `DATABASE_URL` sentence): editing the docstring must leave that line as it is.
- A real hang cannot be produced in a test; the fake's answer (`ActiveState=activating`, an `InactiveExitTimestampMonotonic` far enough back, the injected monotonic clock) is the scenario, as for the download units.

## Rollout

Live with the second rollout pull (the probe runs from the production checkout); no unit is installed or changed. Before it, the node-27 receipt runs the new probe once by hand with a temporary state path: the autopipe line shows the real unit's state.
