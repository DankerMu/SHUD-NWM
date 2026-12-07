# An interrupted GFS download pass keeps the files it has already stored

Issue #3550 (follow-up of #3533, which did this for IFS). Part of epic #3217.

## Why

A GFS download command that is killed, times out or fails after storing k of a cycle's files starts the next pass from f000: `download_plan` trusts files on disk only for a `raw_complete` cycle, and for an unfinished cycle nothing records which files this adapter stored. Every stored file is fetched again and overwritten. The spec already promises otherwise (`gfs-data-acquisition`, "Error handling", scenario "Partial download due to network interruption": "a subsequent `download_plan()` call re-attempts only the incomplete files"). IFS got the missing evidence in #3533: a `download-progress.json` written by the write path. GFS has no simpler source of trust (no remote checksum; the stored bytes are a local cdo clip; the manifest is a snapshot of the disk), so it gets the same.

## What changes

- New module `workers/data_adapters/download_progress.py`: the six progress helpers of `ifs_adapter.py` (header, read, usable records, already-done result, write, delete) and their three shared constants (file name, read limit, statuses), moved, parameterised by schema id, source label for the log text, logger, and the adapter's digest function. IFS calls them with its own schema id, label and logger: its file format, log records (logger name, level, text) and behaviour are unchanged, and no IFS test changes.
- `workers/data_adapters/gfs_adapter.py`, `download_plan`: reads the progress file at the start of a pass on an unfinished cycle, records each file after it is stored, deletes the file when every file is in place, before `verify_manifest` — rules 1–8 of #3533's design, restated for GFS in `design.md`.
- GFS only: a record also carries the idx selector metadata the fetch produced for that bundle, and a pass that trusts a record puts it back into the manifest entry — so the manifest a resumed cycle ends with says about every bundle what an uninterrupted pass would have said (`design.md`, rule 9). This changes no converter output today (nothing reads the multi-variable `idx_selectors` yet, #3567); it keeps resume from introducing a difference between manifests.
- Spec `gfs-data-acquisition`: one requirement added (the GFS counterpart of the IFS one), and the "Partial download" scenario of "Error handling" rewritten to what is true.
- Docs: `docs/runbooks/production-ops/download-health-alert.md` (the passage that says only IFS has `download-progress.json`); the comment above `CYCLE_DOWNLOAD_UNFINISHED_STATUSES` in `packages/common/status_vocab.py` (says IFS only).

## Behaviour that changes on purpose

- A GFS pass on a cycle whose row is absent, `discovered`, `downloading` or `failed_download`: files a previous pass stored and recorded under the same source policy, and whose size and sha256 still equal the record, are `already_done`; only the others are fetched. Today every file is fetched.
- Such a cycle's raw directory holds `download-progress.json` while the cycle is unfinished.

## Must preserve

- A pass that starts on `raw_complete` or any later status: byte for byte as today — the progress file is neither read nor written; `test_download_plan_raw_complete_idempotency_does_not_modify_cycle`, `test_raw_complete_untrusted_existing_object_is_redownloaded_not_already_done`, `test_raw_complete_trusted_existing_object_reuses_already_done`, `test_selector_policy_change_invalidates_prior_raw_complete_manifest` (`tests/test_gfs_adapter.py`) and every test of `tests/test_gfs_adapter_manifest_persistence.py` unchanged.
- A file is never trusted on its own evidence: no record, or a record that does not match, means fetched again and overwritten.
- A progress-file problem of any kind (unreadable, foreign, write error, delete error) never fails a download, never deletes a stored raw file, never raises out of `download_plan`.
- The results, statuses, retry counts and manifest of an uninterrupted pass; the per-file manifest write; `verify_manifest`; the CLI's JSON.
- IFS: everything. `nhms.ifs.download_progress.v1` stays that text (a cycle interrupted at deployment time must still resume); every assertion of `tests/test_ifs_adapter_resume.py`, `tests/test_ifs_adapter_http_status.py`, `tests/test_ifs_adapter_delivery_record.py` unchanged.
- `ifs_module._stable_digest` / `gfs_module._stable_digest` stay where they are (tests call them).

## Out of scope

- GFS remembering, within a command, a mirror whose network retries were exhausted (IFS: #3535).
- ERA5 (trusts any existing file when it has no expected checksum — the opposite policy; its own question).
- Runner timeout, `max_wait_seconds`, the 404 polling, cycle selection.
- Detecting an upstream re-publication within a cycle (not weaker than today's `raw_complete` path, not stronger).
- Cleaning orphan `.part` temp files.
- How the converter uses GFS selector metadata (#3567). Rule 9 only keeps a resumed cycle's manifest equal to an uninterrupted one's; the `raw_complete` partial re-download case named in #3570 is unchanged and stays with #3567.
- Deploying to node-27 (second rollout batch).

## Triage

```text
Issue type: feature parity (resume) + behaviour-preserving move of shared helpers
Fixture level: expanded
Upstream suggested level: expanded (agree)
Blast radius: a file trusted that this adapter did not store, or stored under another policy (wrong raw data converted silently); a raw_complete cycle's behaviour changed; IFS resume broken by the move (a cycle interrupted across the deployment fetched again, or a log-count test red); the progress file mistaken for a raw file by a reader of the directory; a resumed cycle's manifest missing metadata an uninterrupted one has.
Selected risk packs: State / idempotency; File IO / storage; Error handling / partial outputs; Legacy compatibility (IFS move, schema id); Schema / identity (policy digest); Documentation
Evidence floor: tasks.md section 4
```
