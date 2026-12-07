# Tasks

Rules 1–3 are in proposal.md.

Risk packs:
- Auth / permissions / secrets — selected: the value kept out of stderr is a SAS query (2.1–2.3). Tests use a fake token; no test prints or asserts on a real one.
- Release / dependency compatibility — selected: `progress_bar` is a keyword of a transitive dependency; a real transfer through the library proves the silent bar has what the library calls (2.1, 2.4).
- Legacy compatibility — selected: existing fakes and pinned request sequences (2.5).
- Error handling, Resource limits, Config, Schema, File IO, Concurrency, Public API / CLI — not selected: no path, limit, knob, field or entrypoint changes; stdout is unchanged.

## 1. Implementation (implementer)

- [x] 1.1 Rule 1 in `workers/data_adapters/ifs_adapter.py`. A comment at the class names #3565 and says what the default bar writes.

## 2. Tests (implementer)

Real path = `_download_url` → real `multiurl.download` against the 127.0.0.1 `Mirror` of `tests/test_ifs_adapter_read_timeout.py`. The SAS shape is produced by a client with `use_sas_token = True` whose `_apply_sas_to_urls` appends a fake query (`?sv=2021&sr=c&sig=FAKE-SIG-3565`) to each URL (the adapter applies it only when `use_sas_token` is true); the mirror already drops the query when it routes (`tests/test_ifs_adapter_read_timeout.py:166`). If the harness cannot carry a query string to a real transfer without changing an existing test's mirror behaviour, STOP and report.

- [x] 2.1 Successful real-path download of a SAS-shaped URL: stderr captured with `capfd` contains neither the fake signature, nor `sig=`, `sv=2021` or `sr=c`, nor a progress line (`%|`); stdout is empty; the stored bytes are the requested range. Red before the change (the bar line carries the fake signature).
- [x] 2.2 Runner pin: the stderr captured in 2.1, passed through `scripts/node27_download_cycles.py`'s `_bounded_text` and a `SourceDownloadResult(...).as_dict()` serialised to JSON, does not contain the fake signature. Red before the change. The same test, fed a literal line of the default bar's shape (`f.grib2?sv=2021&sr=c&sig=FAKE-SIG-3565:   0%|          | 0.00/100 [00:00<?, ?B/s]`), documents that the runner's redaction does not remove it — written as an explicit `assert fake in rendered` with a comment naming #3565, so that a later change to the redaction library that starts catching it fails loudly and gets the comment updated.
- [x] 2.3 Failure paths, SAS-shaped URL, stderr contains no progress line in either: (a) HEAD answers 200 and the data GET answers 503 — red before the change (the library creates the bar before the transfer); the call raises `RateLimitedError`, and `_download_url` writes no cooldown (the harness's autouse fixture resets the table anyway); (b) `_url_exists` against a mirror that refuses the connection — a control, green before and after (since #3562 the `.index` GET or the HEAD raises before the library is called). Tracebacks and the library's own error log line are #3547 and are not asserted on.
- [x] 2.4 Keyword pin, `multiurl.download` patched: `progress_bar` is among the keyword arguments and is `_SilentProgressBar` on the one-URL call and on the several-URLs call (new fakes of the same two URL shapes as the retry-cap test and #3562's test 2.9; the existing fakes are defined inside their tests and stay untouched). The several-URLs case pins that the keyword is passed; it does not show silence (the library's outer bar still writes a `<multiple>` line there, which no test asserts on).
- [x] 2.5 The existing tests of the six IFS adapter test files pass with their assertions unchanged.
- [x] 2.6 Mutations, each shown red and reverted (sha checked): no `progress_bar` keyword (2.1, 2.2, 2.4 fail); the keyword on the one-URL shape only, by building it into `known_headers` (2.4's several-URLs case fails); a silent bar without `update` (2.1 fails: the transfer ends in the adapter's network error); a bar that writes its `desc` to stderr (2.1 fails).

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate silence-ifs-download-progress-bar --strict --no-interactive` before archive and `openspec validate --specs --strict --no-interactive` after it.
- [x] 3.2 Local: the six IFS adapter test files, `tests/test_e2e_ifs.py`, `tests/test_download_bbox_clip.py`, `tests/test_node27_download_cycles.py`, `tests/test_orchestration_chain.py`, the scanner guards and every `tests/test_entropy_audit_*.py`.
- [ ] 3.3 node-27: the same IFS test files in a temporary worktree, green, plus the grib-marked IFS e2e; receipt on the PR.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [ ] 3.5 After deployment (authorised by the owner on 2026-12-07 as part of the IFS download batch): one read-only check on node-27, counts only. The issue names `last-summary.json`; the per-source files are what production writes, and the log is where the 30 existing lines are, so both are counted: the number of lines containing `sig=` in `download-ifs.log` at deployment time is the baseline, and after the next cycle that IFS downloads it has not grown; `last-summary-ifs.json` has none. (The 30 existing lines are cleaned separately by the operator session; after that the expected count is 0.)
