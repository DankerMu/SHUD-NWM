# Tasks — the stall probe's frontier bypass is for job subjects (#3596)

Issue body: `.workplans/3596/issue.md` (its proposed direction was reversed by the owner on 2026-12-08: the spec follows the code).

## 1. Implementation (`scripts/node22_scheduler_stall_health.py`) — comments and docstrings only

- [x] 1.1 `subject_on_frontier` docstring: the candidate example is a real id (`gfs:2026-09-23T00:00:00Z:<model>:<scenario>`); it says the candidate form is deliberately not read and why (a candidate entry exists only while the candidate is blocked in the pass the frontier is built from, so reading it would lift every suppression of a candidate reason). The comment above `DEFAULT_SUPPRESSED_REASONS`: one sentence on what suppressing a `blocked:*` reason does. Wording caution: test d1 scans the whole probe source, comments and docstrings included, for the words start / stop / enable / disable / restart / reload / daemon-reload (case-insensitive, word-bounded) — do not use them (e.g. write "no longer silences", not "stops silencing").
- [x] 1.2 No executable line changes: `git diff` of the script shows only comment / docstring lines. Not `partition_tracker_entries`, `grade`, `build_receipt`.
- [x] 1.3 Boundaries: no run of the probe against real evidence or tracker paths (tests use the file's `tmp_path` fixtures only), no real mail, no systemd action, no ssh.

## 2. Tests (`tests/test_node22_scheduler_stall_health.py`) — all green before and after (pins of current behaviour)

- [x] 2.1 i8: the fake row `("gfs:2026-09-25T00:00:00+00:00", {"gfs_2026092500"}, False)` is replaced by rows in forms the scheduler writes, each `False`: `gfs:2026-09-25T00:00:00Z:<model>:<scenario>` with `{"gfs_2026092500"}`; the same with `…:canonical_readiness`; `IFS:2026-09-25T00:00:00Z:m:s` with `{"ifs_2026092500"}`; the `+00:00` spelling in the full four-field form. The job rows of i8 stay unedited.
- [x] 2.2 A candidate id built by the scheduler's own code (not a hand-written string; the smallest import that builds one — the file already imports `services.orchestrator` inside its e1–e3 tests, and the stdlib-only guards d3/d4 scan the probe script, not this file) is not on the frontier of its own cycle key.
- [x] 2.3 End to end through `main` with the file's fixtures: a tracker entry of candidate form at the circuit threshold, reason on the suppression list, its cycle on the frontier (built with the file's helpers: `_write_pass` / `_pass_payload` with `_skip_row` as in i7, `_write_tracker` / `_tracker_entry` with an EXPLICIT real four-field `Z` id — the helper's default `subject_id` is the same made-up `+00:00` two-field form and is left alone — and `_run(config={probe.ENV_SUPPRESSED_REASONS: …})`) → stays in `suppressed[]`, not in `open[]`, `circuit_bypassed_frontier_entries` 0, verdict `ok`; the same entry with its reason NOT suppressed → `no_progress_circuit_open` (control); a job entry with the suppressed reason on the same frontier → bypassed (existing behaviour, control — reuse the existing test if it already proves it and name it).
- [x] 2.4 Mutation, red and restored: `subject_on_frontier` made to read the candidate form (cycle from `<source>:<time>` → `<source lower>_<YYYYMMDDHH>`) — 2.1, 2.2 and 2.3 turn red. That is the only mutation: there is no new behaviour.
- [x] 2.5 Every other test of the file passes unedited (list any that needed an edit — a finding).

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate stall-probe-frontier-bypass-is-for-job-subjects --strict --no-interactive`; `openspec validate --specs --strict --no-interactive` after archive.
- [x] 3.2 Local: `tests/test_node22_scheduler_stall_health.py`, `tests/test_node22_entrypoint_invariant.py`, `tests/test_node22_entrypoint_invariant_python_scan.py`, the tests that name `stuck-detection.md`, scanner guards, entropy-audit tests.
- [ ] 3.3 node-27, temporary worktree: `tests/test_node22_scheduler_stall_health.py`. Receipt on the PR and on #3596.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [x] 3.5 Docs (orchestrator): `docs/runbooks/production-ops/stuck-detection.md` §6.2.4 and the mention at ~:626 (proposal item 4, including the sentence that neither verdict reports muted candidates while the lane keeps submitting); check — do not edit, it is already updated and may be archived by then — that the residual line of `stall-probe-names-stuck-cycles` on #3596 says the rule is intended; spec delta; archive in the last push; markdownlint.
