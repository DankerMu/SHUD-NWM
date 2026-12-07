# Tasks

Rules 1–9 are in design.md.

Risk packs:
- State / idempotency — selected: the skip is decided from a readiness judgement; a wrong or missing judgement must lead to a run, never to a skip (2.2–2.6, 2.11, 2.12).
- Error handling / partial outputs — selected: a failed source next to a skipped one; readiness errors (2.8, 2.11).
- Public API / CLI — selected: the summary document gains a count key and a detail status; the six other summaries are unchanged (2.1, 2.2, 2.9, 2.10).
- Legacy compatibility — selected: selection results, `cycle_time_selection_detail`, explicit runs, locks, the stub at `:798` (2.6, 2.7, 2.9, 2.10, 2.13).
- Documentation — selected: one spec requirement and four doc places.
- Config, Schema, File IO, Concurrency, Auth / secrets, Resource limits — not selected: no knob, table, file format or lock change; no new request, credential or limit.

## 1. Implementation (implementer)

- [x] 1.1 Rules 1–3 in `_select_automatic_cycle`; rules 4–8 in `main`; rule 6 in `_download_counts`. A comment at the skip names #3551 and says that a source is skipped only on a `ready` judgement made in this pass.
- [x] 1.2 Comment text only: the block above `NODE27_DOWNLOAD_CYCLE_TIME=` in `infra/env/node27-download.example` and the header of `scripts/node27_download_once.sh` say that a pass over a complete chain starts no download command, and that an explicit cycle time always runs it. No key, value or line of shell changes.

## 2. Tests (implementer) — `tests/test_node27_download_cycles.py`

Every pass-level test replaces `run_source_download` with a recorder and uses the real readiness rule on files under `tmp_path` unless it says otherwise. The helpers are in the file (`_prepare_selection_env`, `_write_complete_cycle`, `_write_complete_for_both`, `_write_older_cycle_not_ready_for_ifs_only`, `_pin_latest_allowed_cycle`, `_held_lock` / `_source_lock_file`); `_automatic_main_args` hard-codes both sources, so the one-source tests need a variant of it.

Three existing assertions change, and only these (2.1, 2.2, 2.12). Line numbers of the test file and the runner in this fixture are those of master `210aa386e`, before the change. If a fourth has to change, STOP and report it.

New behaviour — each shown red against the unmodified runner first:

- [x] 2.1 Complete chain, GFS + IFS (rewrites `test_pass_summary_of_complete_chain_lists_no_not_ready_cycle`, `:692-713`): the recorder is never called; return code 0; `status == "completed"`; the selected cycle and `cycle_time_selection_detail` as asserted today; `downloads` equals `{"downloaded": 0, "failed": 0, "skipped_ready": 2, "processed": 0, "details": [<GFS entry>, <IFS entry>]}` with both entries exactly as rule 5; the summary file says the same. The readiness rule is wrapped by a recorder (as the test at `:571` does) and was called exactly once per (cycle of the window, source) — rule 2. The assertion `processed == 2` becomes this — changed assertion 1 of 3.
- [x] 2.2 Selected cycle ready for GFS, not for IFS (`test_pass_summary_lists_not_ready_cycles_of_automatic_selection`, `:667-690`): the recorder saw `[("IFS", "2026-07-02T00:00:00Z")]`; `details` is the GFS skipped entry followed by the IFS command entry, in that order; `skipped_ready == 1`, `processed == 1`, `downloaded == 1`. The assertion on `downloaded` (GFS and IFS today) becomes this — changed assertion 2 of 3; its other assertions stay.
- [x] 2.3 One source per pass, the production shape (`--source IFS`): chain complete for IFS while a GFS file of the same cycle is missing → IFS skipped, recorder not called, `sources == ["IFS"]`. Same store with `--source GFS` → the GFS command runs for the cycle the selection returns.
- [x] 2.8 Selected cycle ready for GFS; the IFS command fails: `completed_with_failures`, return code 1, `failed == 1`, `skipped_ready == 1`, `processed == 1`, `downloaded == 0`; the recorder saw IFS only. (Unmodified: GFS runs too, `processed == 2`.)
- [x] 2.12 `_select_automatic_cycle` directly — `detail["selected_cycle_readiness"]` is: the latest cycle's mapping, all `ready`, on a complete chain; the latest cycle's mapping when the latest is not ready; the mapping of the oldest not-ready cycle when that one is returned (latest ready, and the two mappings differ); `None` with no raw seed; `None` with an empty `OBJECT_STORE_ROOT`; `None` with a continuity start later than the latest allowed cycle. The whole-tuple equality of `test_automatic_selection_complete_chain_selects_latest` (`:473`) gains `"selected_cycle_readiness": {"GFS": READY, "IFS": READY}` in its expected detail — changed assertion 3 of 3.

Must run / must not move — green before and after, except where a line says which assertion is new:

- [x] 2.4 No raw seed, real selection, empty object store, automatic: the recorder is called once per selected source for the latest allowed cycle; no skipped entry. (`skipped_ready == 0` is a new key: that one assertion is red before.)
- [x] 2.5 Continuity start later than the latest allowed cycle (`NODE27_DOWNLOAD_CONTINUITY_START_TIME`), the latest allowed cycle complete on disk for both sources: both commands run (the window is empty, the returned cycle was not judged).
- [x] 2.6 `test_missing_cycle_time_defaults_to_automatic_selection` (`:798-850`) is not edited and passes.
- [x] 2.7 Explicit `--cycle-time` on a cycle that is complete on disk for both sources: both commands run; no skipped entry; the summary has no `cycle_time_selection_detail`.
- [x] 2.9 Complete chain and the lock of one selected source held by another holder: `lock_blocked`, return code 2, recorder not called, `downloads` exactly as today (no `skipped_ready` key).
- [x] 2.10 `--preflight-only` over a complete chain: the summary is what it is today (`preflight_ready`, `downloads` without `skipped_ready`, no skipped entry, recorder not called).
- [x] 2.11 The readiness judgement of the selected cycle raises for one source (the monkeypatch of `test_automatic_selection_readiness_error_counts_as_not_ready`): that source's readiness is `error` and its command runs (green before and after); the other source, judged `ready`, is skipped (this half is new behaviour, red before).
- [x] 2.13 Every other existing test of the file passes with its assertions unchanged.
- [x] 2.14 (added after review round 1) Status and mapping coverage at pass level:
  - the latest allowed cycle has no manifest for GFS (`missing` / `manifest_not_found`), IFS complete: the GFS command runs, IFS is skipped; the same store with `--source GFS`: the command runs. No pass-level test had a `missing` source before, and each newly due cycle in production is exactly that.
  - two not-ready cycles with different sources (LATEST_MINUS_2 not ready for GFS only, LATEST_MINUS_1 for IFS only, LATEST complete): the oldest is returned, its own mapping is carried, only GFS runs; and the mirror case (LATEST not ready for IFS only, an older gap for GFS only): the latest is returned with its own mapping, only IFS runs.

- [x] 2.15 Mutations, each shown red and reverted (sha checked); name the failing assertion:
  - skip when `not_ready_cycles` is empty instead of on the carried readiness → 2.4, 2.5 and 2.6 fail;
  - carry the latest cycle's readiness instead of the returned cycle's → 2.12 fails, and 2.2 at pass level (the returned 00Z cycle is not ready for IFS, the latest is ready for both: IFS would be skipped);
  - judge readiness again in `main` under the lock → 2.1's call-count assertion fails;
  - skip on the explicit path too (judge readiness there) → 2.7 fails;
  - treat `error` as ready → 2.11 fails; treat `invalid` as ready → 2.2 fails;
  - count skipped entries in `processed` → 2.1 fails;
  - record a skipped source with `status="downloaded"` → 2.1 fails;
  - append the skipped entries after the command entries → 2.2 fails (order);
  - return `completed` / 0 when a source was skipped although a command failed → 2.8 fails;
  - decide the skip before taking the locks and return `completed` when everything is skipped → 2.9 fails;
  - add `skipped_ready` to the `preflight_ready` summary → 2.10 fails;
  - put `selected_cycle_readiness` into `cycle_time_selection_detail` → an existing exact-equality assertion on that key fails (name it).
  - (round 1) treat `missing` as ready — the skip written as a blacklist of `invalid` and `error` → 2.14 fails;
  - (round 1) carry the last not-ready cycle's mapping when the oldest is returned, or the first one's when the latest is returned → 2.14 fails;
  - (round 1) in `main`, read the mapping from `not_ready_cycles` instead of `selected_cycle_readiness` → name the failing test.

## 3. Docs and spec (orchestrator)

- [x] 3.1 Spec delta `specs/node27-download-orchestration/spec.md`.
- [x] 3.2 `docs/runbooks/production-ops/service-bringup.md` §3.1 and `infra/env/README.md` (the automatic-selection paragraph): a complete chain starts no command and the summary shows `skipped_ready`; an explicit cycle time always runs; that is how a ready cycle is re-run.
- [x] 3.3 Archive in the last push; `openspec validate --specs --strict --no-interactive`.

## 4. Evidence floor

- [x] 4.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate skip-ready-sources-in-node27-download-pass --strict --no-interactive` before archive and `openspec validate --specs --strict --no-interactive` after it.
- [x] 4.2 Local: `tests/test_node27_download_cycles.py`, `tests/test_node27_download_health_alert.py`, every other `tests/test_node27_*.py`, `tests/test_env_templates.py`, `tests/test_orchestration_chain.py`, `tests/test_role_boundary_static.py`, the scanner guards and every `tests/test_entropy_audit_*.py`.
- [ ] 4.3 node-27: `tests/test_node27_download_cycles.py` and `tests/test_node27_download_health_alert.py` in a temporary worktree, green; receipt on the PR.
- [ ] 4.4 CI: every shard of Unit Tests (full) green.
- [ ] 4.5 Deployment to node-27 needs the owner's go-ahead and is not part of this PR. After it: one tick per source shows `skipped_ready` in `last-summary-<source>.json` and the `manifest.json` of the latest complete cycle keeps its mtime across ticks.
