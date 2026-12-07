# Tasks

Risk packs:
- Auth / permissions / secrets — selected: a signature in a query must not survive redaction (tests 2.1, 2.3, 2.4); all examples use obviously fake values.
- Legacy compatibility / examples — selected: the helper is shared by every evidence writer; existing redaction output must not move except for the intended case (tests 2.2, 2.6; the intended change is pinned by 2.7).
- Resource limits / large input — selected: the module is built from linear scans; the new step must be one too (test 2.5).
- Error handling / rollback / partial outputs — selected: the one adapter branch that bypasses the helper (task 1.2, test 2.3).
- Schema / columns / units / field names — selected: `error_message` fields keep their type and stay non-empty after redaction (test 2.3).
- Public API / CLI, Config, File IO, Concurrency, Release / packaging, Documentation — not selected: no interface, key, file or dependency changes; no runbook describes the redaction rules.

## 1. Implementation (implementer)

- [x] 1.1 `packages/common/redaction.py`: the request-target step in `redact_text` exactly as design.md "The rule" specifies (position; start, end, query, condition, output; one pass).
- [x] 1.2 `workers/data_adapters/ifs_adapter.py`, `except Exception` branch of `download_plan`: `DownloadFileResult.error_message` goes through `_safe_text`. Nothing else in the adapter changes (`_record_download_failure` already redacts).
- [x] 1.3 List in the report: every test assertion in the repository on a redaction output of a scheme-less `/…?…` text; every literal or formatted string of the form `/…?key=` in `services apps packages workers scripts` that reaches a redaction call, with its keys and whether any is sensitive (expected: the production-closure route-smoke paths, none sensitive).

## 2. Tests (implementer)

All example values are obviously fake. No long alphanumeric runs in any input (design.md, implementation shape).

New behaviour — each shown red against the unmodified code first:

- [x] 2.1 `tests/test_redaction.py`, `redact_text` and `redact_payload` (string, mapping value, list item):
  - `Max retries exceeded with url: /ecmwf/x.grib2?a=1&sig=FAKESIG0000&se=2099-01-01 (Caused by ConnectTimeoutError())` → no `FAKESIG0000`, no `se=`, `/ecmwf/x.grib2` kept, ` (Caused by ConnectTimeoutError())` kept;
  - `HTTPSConnectionPool(host='h', port=443): Max retries exceeded with url: /c/f.grib2?a=1&sig=FAKESIG0000 (Caused by X)`;
  - the target at the very start of the text; ending the text; inside single quotes; in brackets, with the exact output asserted — `x (/p?sig=FAKESIG0000) y` → `x (/p y` and `x [/p?sig=FAKESIG0000], y` → `x [/p y` (closing bracket and comma belong to the token, as for a full URL); after `url=`; JSON-escaped `\/p?sig=FAKESIG0000`;
  - several targets in one text, one with and one without a sensitive key: only the first loses its query;
  - `/?sig=FAKESIG0000`; `/p?sig=` (empty value); `/p?a&sig=FAKESIG0000` (first parameter without value); `/p?SIG=FAKESIG0000`; `/p?a=1;sig=FAKESIG0000`; `/p?a=1&sig=FAKESIG0000#frag`;
  - a key the module already treats as sensitive: `/p?part=1&X-Amz-Signature=FAKESIG0000` → whole query gone.
  - nested request target: `/a?x=1,/b?sig=FAKESIG0000` → `/a`; `/login?next=/b?sig=FAKESIG0000` → `/login`.
- [x] 2.3 IFS adapter (`tests/test_ifs_adapter.py`), each path through its own seam, with an error text carrying `/c/f.grib2?a=1&sig=FAKESIG0000&se=2099-01-01`:
  - the two `_download_url` clauses: `adapter.downloader = adapter._download_url`, `_client_for_source` replaced by a fake client (the pattern of the existing fake-client tests), `multiurl.download` monkeypatched to raise once a `requests.ConnectionError` (the `OSError` clause) and once a plain `Exception` (the generic clause) (with `sleeper` stubbed and `max_retries=0` or 1, since `_download_with_retries` wraps and retries) → the `NetworkDownloadError` message, the `DownloadFileResult.error_message` and the `error_message` the fake repository receives from `_record_download_failure` contain no `FAKESIG0000` and are not empty;
  - the `except Exception` branch of `download_plan`: `adapter._download_entry` replaced by a function raising `RuntimeError` with that text → `DownloadFileResult.error_message` has no `FAKESIG0000` (this is the assertion task 1.2 turns green);
  - discovery evidence: an `availability_checker` raising with that text → the probe attempt's `error_message` has no `FAKESIG0000`.
- [x] 2.4 Runner (`tests/test_node27_download_cycles.py`): `subprocess.run` of the runner module monkeypatched (the pattern of the existing command-timeout test) to return a `CompletedProcess` whose stderr carries the text and whose stdout ends in a JSON line carrying it → `run_source_download(...).as_dict()` and the summary JSON contain no `FAKESIG0000`. `run_source_download` itself is not stubbed.

Must-preserve controls — green before and after; each shown to fail under the named mutation of the new code:

- [x] 2.2 Unchanged text:
  - route-smoke paths: `/api/v1/runs?source=GFS&cycle_time=2026-12-06T00:00:00Z&limit=1`, and the same inside a mapping under the key `path` through `redact_payload`;
  - `/data/gfs.t??z.pgrb2`, `/a/b?.txt`, `is /tmp/x ready? yes`, `/path/only`, `plain text a=1 b=2`, `design=x`, `signal: y`, `assigned=z`, `/p?design=1&signal=2&assigned=3`;
  - not a start: `ratio a/b?sig=1`, `host.example/path?sig=1` (the `/` follows a letter).
  - Mutations: drop every query → the route-smoke cases fail; match `sig` as a substring of a key → the `design` / `signal` / `assigned` case fails; accept `/` after a letter → the last two fail.
- [x] 2.7 Values that start with a stop character stay hidden (outputs asserted exactly; before this change they were `/p?token=[redacted]` / `/p?password= [redacted]`, so these four are red before and green after — the intended change of output for a module-sensitive key): `/p?token='FAKEVALUE'` → `/p`; `/p?token="FAKEVALUE"` → `/p`; `/p?token=<FAKEVALUE>` → `/p`; `/p?password= FAKEVALUE` → `/p [redacted]`; none contains `FAKEVALUE`. Mutation: run the step before the assignment scan → these fail with `FAKEVALUE` visible.
- [x] 2.5 Time of the new step on a long backslash run: `"/p?" + "\\" * 100000` (100000 backslashes) is redacted within 2 s and its 4n / n ratio (n = 25000) is below 8. Mutation: use `is_sensitive_key` for the keys → fails. And on many starts: `"(/" * 100000` and `"(/a?" * 50000` are redacted within 2 s each; and for each shape the best of three timings at 4n repetitions is less than 8× the best of three at n (n = 25000 and 12500; state the measured times). A scan that restarts at every `/` and runs to the token end fails this.
- [x] 2.6 Full URLs: `https://h/p?sig=FAKESIG0000` and `//h/p?sig=FAKESIG0000` give the same output as before the change (assert the literal the unmodified code produces). The whole of `tests/test_redaction.py` stays green without edits to existing assertions; `tests/test_readonly_db_discovery_and_lane_statuses.py` stays green.

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.2 Local: `tests/test_redaction.py tests/test_ifs_adapter.py tests/test_ifs_adapter_read_timeout.py tests/test_node27_download_cycles.py` and the consumer tests that assert redacted output (`tests/test_monitoring_api.py tests/test_forcing_copyback_backfill.py tests/test_model_registration.py`, `tests/test_readonly_db_discovery_and_lane_statuses.py` and the other `tests/test_readonly_db_*` files, plus any other file the implementer finds by grepping tests for `redact_`), green; the mutations named in 2.2, 2.5 and 2.7 shown red.
- [ ] 3.3 node-27: the same test files in a temporary worktree, green; the one-line probe of the issue's Verification prints no `FAKESIG0000`; receipt on the PR.
- [ ] 3.4 CI: every shard of Unit Tests (full) green (the helper is shared; the full suite is the completeness gate).
- [ ] 3.5 Deployment to node-27 / the compute hosts is not part of this PR.
