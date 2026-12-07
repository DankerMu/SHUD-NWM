# Keep the files of an interrupted IFS download pass

Issue #3533 (follow-up of #3531). Owner decision 2026-12-07: record the evidence in a progress file inside the cycle's raw directory.

## Why

An IFS download pass that ends before the cycle is complete — the runner's command timeout, a restart, a crash, a file that fails on every mirror — keeps nothing. A stored file counts as done only against the manifest of a `raw_complete` cycle; an unfinished cycle has none, so the next pass fetches every file again. Production, 2026-12-06: ten stored files of cycle `2026120600` were all fetched again after the restart. With a slow mirror a pass that cannot finish inside the runner's bound never completes the cycle, because each pass starts over.

Raw files are written atomically (temporary file, `fsync`, `os.replace`), so a file under its final key is a complete write of some pass. What is missing is evidence of which pass wrote it and under which download policy.

## What changes

- While downloading a cycle that has no row yet or is `discovered`, `downloading` or `failed_download`, the adapter keeps a progress file `raw/IFS/<cycle>/download-progress.json`: after each raw file is stored it records that file's key, size and sha256 together with the cycle and the digest of the pass's `source_policy`, and rewrites the progress file atomically.
- A pass for a cycle that has no row yet or is `discovered`, `downloading` or `failed_download` reads the progress file first. A stored file is taken as done when the progress file belongs to this source, cycle and policy digest and records exactly the size and sha256 the file has now. Everything else is fetched as today.
- The progress file of a resumed pass starts with the records it has just verified, so a second interruption keeps the first pass's files too.
- Once every file of the cycle is in place the pass deletes the progress file before it verifies. A cycle that has been complete once therefore has none: a download run again after a later stage failed, or after a failed verification, fetches everything as it does today.
- Spec `ifs-data-adapter`: one requirement added. Deviation from the issue's acceptance list, which asks for the「幂等下载」scenario to be updated: that scenario (all files present and matching → `already_done`) still holds as written, so the resume behaviour is added as its own requirement instead of rewording it.

## Must preserve

- A `raw_complete` cycle (`already_done`, no download, manifest identity refreshed) and a cycle that is `canonical_ready` or later: the progress file is neither read nor written there; behaviour as today.
- A cycle whose conversion or a later stage failed and whose download is run again (`build_manifest` turns such a row into `discovered`): every file is fetched again, as today. Likewise after a failed verification.
- A file on a key that no trusted pass recorded (foreign or stale bytes), or whose size or sha256 differs from its record, is fetched again and overwritten.
- A changed `source_policy` invalidates everything an unfinished pass left.
- `verify_manifest`, the manifest's content and when it is rewritten, the meaning of `expected_checksum`, the status flow, the runner.
- Readiness on the compute side, the canonical converter and the runner read the manifest's keys only; raw retention removes the whole cycle directory. None of them is changed, and none sees the progress file as a raw file.

## Out of scope

- GFS (same pattern, small files; reported as a possible follow-up).
- Detecting that the upstream replaced an object within a cycle: not stronger than today's `raw_complete` reuse, not weaker.
- Remembering a failing mirror within a command (#3535); status-code classification (#3536).
- Cleaning orphaned `.….part` temporary files.
- The observation that in the production flow the `raw_complete` trust compares the manifest with itself (it is rewritten by the same pass before it is read): existing behaviour, reported to the owner.
- Deploying to node-27.

`design.md` carries the file format, the rules, the failure directions and the review focus.

## Triage

```text
Issue type: bug
Fixture level: expanded
Upstream suggested level: expanded
Blast radius: a file that should have been fetched again is trusted (stale or foreign bytes go to the forcing chain); a raw_complete cycle starts downloading again; a consumer of the raw directory trips over the extra file; a progress-file write error fails a download that would have succeeded.
Selected risk packs: File IO / path safety / overwrite; Error handling / partial outputs; Legacy compatibility; Concurrency / shared state; Schema / field names; Resource limits (reasons in tasks.md)
Evidence floor: tasks.md section 3
```
