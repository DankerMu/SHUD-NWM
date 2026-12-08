# Design

## Rules

1. **Due cycle, unchanged.** `check_cycle` keeps its code path, its readiness call, its line and its breach key. It runs for every source on every pass, before rule 3, whatever the window start.

2. **Window start, per source `S`** — the runner's rule (`scripts/node27_download_cycles.py`: `_latest_allowed_cycle`, `_automatic_continuity_lookback`, `_existing_raw_manifest_cycles`, `_raw_manifest_exists`, `_automatic_continuity_start`, `_iter_allowed_cycles`) evaluated for the single source `S`:
   - `latest_allowed` = the newest allowed cycle `<= now - delay(S)`, searched as the probe's `due_cycle` searches (the reference day and the day before; the runner looks one day further back, which never changes the result because an allowed hour of the day before always qualifies). `delay(S)` is the probe's existing `cycle_delay_hours`.
   - `NODE27_DOWNLOAD_CONTINUITY_START_TIME` non-empty → the start is that instant, parsed by the runner's parser `packages.common.contracts.time_normalization.parse_cycle_time` (imported inside the function, only when the key is set). It is not aligned to the allowed hours, not bounded by the lookback and not compared with `latest_allowed`.
   - otherwise → `lookback_start = latest_allowed - lookback` (`NODE27_DOWNLOAD_CONTINUITY_LOOKBACK_DAYS`, empty = 14, a number with `0 < d <= 90`); the start is the oldest allowed cycle `c` with `lookback_start <= c <= latest_allowed` for which `<root>/raw/<dir>/<YYYYMMDDHH>/manifest.json` is a file, `<dir>` being `S`, `S.lower()` or `S.upper()`. No such cycle → no start.
   - An `OSError` while testing one path counts as "not a file" for that path. (`Path.is_file` swallows ENOENT / ENOTDIR / EBADF / ELOOP and raises for EACCES / ESTALE / EIO; the runner would raise there. The probe's due-cycle check still runs and its readiness rule reports an unreadable root as `invalid`, the breach of the existing scenario; the choice keeps that scenario's report and test as they are — a root with mode 000 would otherwise be a traceback.) Residual, stated in the runbook: a transient error on the oldest manifest's path makes the window begin later for one tick, the keys of the cycles before it leave the state file and alert again at once on the next tick. A persistent one makes the runner fail on the same path.

3. **Older cycles.** With a start, the older cycles of `S` are the allowed cycles `c` with `start <= c < due(S)`, oldest first (`due(S)` is rule 1's cycle; it is never later than `latest_allowed` because a deadline must exceed the delay). For each, the readiness rule is called with exactly the arguments of rule 1. `status != "ready"` → breach `cycle_incomplete:<S>:<YYYYMMDDHH>`. An exception → `ProbeError(CODE_READINESS, source=S, cycle=<id>, reason=<ExceptionName>)`, and the remaining older cycles of `S` are not evaluated in this pass (exit 2 follows anyway). Without a start, or when no allowed cycle lies in `[start, due)`: nothing is called and no line is printed for `S`.

4. **Keys and dedup.** Breach keys per source are ordered: `run_too_long`, the due cycle, the older cycles oldest first. `dedup` is not changed: one entry per key, keys absent from this pass's breaches disappear from the state file. So: a cycle that became ready, left the lookback, or lies before a start the operator moved → its key is removed, no mail.

5. **Report.**
   - Lines of rule 1 and of check (A): byte-identical to today.
   - One more line for `S`, after its cycle line, only when rule 3 evaluated at least one cycle: `download-health: source=<S> check=backlog from=<oldest evaluated cycle> cycles=<evaluated> not_ready=<k>` + (when `k > 0`) ` oldest=<id> newest=<id>` + ` result=<ok|BREACH>`. When rule 3 stopped on an exception: `… check=backlog from=<…> cycle=<failing id> reason=<ExceptionName> result=ERROR` (the counts are not printed: they would be partial).
   - A source with a breach or an error in its backlog line counts as troubled for the existing ordering.
   - `VERDICT` lists: `breaching=`, `due=` and `suppressed=` — the `breaching=` of the error path (`VERDICT: breaching=…` after `VERDICT: ERROR` lines) included — each name the first `MAX_VERDICT_KEYS = 8` keys in rule 4's order and then one more item `+<n>` (`n` = keys not named). Up to 8 keys the lists are as today. Reason: 29 keys make a line of about 1 kB, beyond the 998 characters a mail line may have; the state file holds every key and the backlog line gives the range.
   - The report stays within `MAX_REPORT_LINES = 24`: at most three lines per source, two sources.

6. **Configuration.** `NODE27_DOWNLOAD_CONTINUITY_START_TIME` and `NODE27_DOWNLOAD_CONTINUITY_LOOKBACK_DAYS` join `DOWNLOAD_ENV_KEYS`, so the plain-text reader applies its existing rules to them (whole-line `KEY=value`, value shape, assigned once; violations are `code=DOWNLOAD_ENV`). Both are optional. Validated in `download_settings`, before anything is observed:
   - start (when non-empty): the parser raises `ValueError` or `OverflowError` (`0001-01-01T00:00:00+01:00` passes the shape rule and overflows in the conversion to UTC) → `ProbeError(CODE_CONFIG, key=<key>, reason="not_a_cycle_time")`; the parser cannot be imported → `ProbeError(CODE_CONFIG, key=<key>, reason="parser:<ExceptionName>")`;
   - lookback: read and validated only when the start is empty — the runner does not read it otherwise, and a value it never reads must not turn every tick into exit 2. Not a number, not finite, `<= 0` or `> 90` → `ProbeError(CODE_CONFIG, key=<key>, reason="not_days_in_0_90")`.
   Neither prints the value.

## Why not import the runner

`scripts/node27_download_cycles.py` imports `psycopg2` and the orchestrator's readiness module at module level; the probe's source is scanned by a test for the absence of any database path, and the window functions are private names. The probe already re-implements two of the runner's parsers (allowed hours, delay) under parity tests that import the runner in the test file only; the window follows the same pattern. The cycle-time parser is the one piece taken from its shared home (`packages/common`), because its accepted formats are the kind of thing two copies drift on.

## Facts the tests must respect

- Existing tests build stores with a manifest for the due cycle at most, and no explicit start: rule 2 finds no start, or a start that is not older than the due cycle, so they see no extra readiness call and no extra line. One exception in kind: `test_the_shipped_download_template_is_accepted_as_it_is` runs with the template's root `/home/ghdc/nwm/object-store`, which exists on node-27 — there the window opens on real manifests and the fake readiness is called for older cycles too; its assertions (exit 0, one `(root, prefix)` pair over all calls) hold either way, and its first assertion is the one edit of tasks 2.10a. `FakeReadiness` records every call — tests that pin the call list are the control for "no extra call".
- A fake readiness answers by `source_id` today; tests of rule 3 need answers by `(source_id, cycle)` — a small test double of their own (the existing class is not edited), or real manifests through the runner test's `_write_complete_cycle` (see below for why not `_write_manifest`).
- Rule 2 looks at files, not at readiness: a window test that uses a fake readiness still has to create `manifest.json` files (empty files are enough for rule 2) to open the window, or set the explicit start.
- With hours `0,12`, a deadline of 12 h and `now = D 14:10Z`: `due = D 00Z`; with delay 8 h `latest_allowed = D 00Z` as well; with delay 1 h and `now = D 13:30Z`, `latest_allowed = D 12Z` while `due = D 00Z` — the case that shows `due != latest_allowed` (a manifest only at `D 12Z` opens no window; one at `D-1 12Z` opens it).
- Parity is asserted against the runner's functions called with `sources=[S]`, on the same directory tree, environment mapping and `now`.
- `_write_manifest` of the readiness test module writes a fixed `cycle_time` (2026-06-26T12): for any other cycle it yields `manifest_cycle_time_mismatch`. A ready older cycle on a real store is built with the runner test's `_write_complete_cycle(root, S, <id>, prefix="s3://nhms")` (its default prefix is empty and would mismatch the URI).
- macOS `tmp_path` is case-insensitive: a manifest under `raw/gfs/…` is also found as `raw/GFS/…`. The three directory spellings are therefore asserted through a recording patch of the path test (which paths were tried, in which order), not through files that only one spelling can find.
- `Check.breach` stays `str | None` (an existing test reads it); several keys of the backlog check live in a new field.
- The test module imports the runner at module level, so "the probe does not import the runner" is asserted on the probe's source text, not on `sys.modules`.
- No wall clock: every pass gets an injected `now`.

## Rollout

The probe runs from the production checkout: live with the second rollout pull, no unit change. Before that pull the new probe is run once by hand on node-27 from a temporary worktree against the production object store, with a temporary state path and the production download env file (read as text by the probe; nothing is printed from it but the report). Its report is the receipt: which cycles of the last 14 days are not ready, and how long the pass took. If it lists cycles, the operator decides before the rollout whether to move the window start or to let the alert fire.
