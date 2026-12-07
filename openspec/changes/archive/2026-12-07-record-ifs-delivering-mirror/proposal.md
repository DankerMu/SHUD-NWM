# Record which mirror delivered each IFS raw file

Issue #3553 (follow-up of #3535). After mirror fallback (#3536), the walk order of #3535 and #3554, the mirror that delivers a file is no longer predictable, and nothing records it: the manifest and its identity carry the configured candidates, the download result has no source field, the success path logs nothing, and the progress file of #3533 is deleted when the cycle completes.

## Why

File content is fixed by its sha256, so product correctness does not depend on the mirror. What is missing is provenance: when one mirror serves bad or inconsistent data there is no way to tell afterwards which files came from it.

## What changes

- `DownloadFileResult` gains an optional `source` (default `None`). The IFS adapter sets it to the mirror label on a `downloaded` result.
- A sidecar file `raw/IFS/<cycle>/delivery.json` records, per `local_key`, `{source, checksum, size_bytes}` for every file this system downloaded. It is merged and written after each downloaded file, kept when the cycle completes, never read for any trust or readiness decision, and not part of `source_policy` / `source_object_identity`. A write failure is one WARNING and stops the recording for that pass; it never fails the download and never deletes a raw file.
- The CLI's IFS success JSON gains one key, `delivered_by`: the number of distinct files fetched in this pass per mirror label (for example `{"aws": 50, "google": 3}`; `{}` when nothing was fetched). The other keys are unchanged — including `files`, which counts manifest entries (one per variable), not files.
- Spec `ifs-data-adapter`: one requirement added.

`design.md` carries the rules and the review focus.

## Deviations from the issue text

- **No INFO log line.** The issue asks for `IFS file <local_key> delivered by <source>` at INFO. Nothing configures logging in the download CLI, so an INFO record is not emitted in production (only WARNING and above reach stderr), and if it were, 53 lines per cycle would fill the runner's bounded stderr capture — it keeps the first 4096 characters — and push the failure warnings that follow out of it. The sidecar and the CLI count are the record.
- **Fixture level expanded, not compact** as the issue suggests: the change adds a persisted file with a format, a field on a shared result type and a key in the CLI's JSON.
- **Acceptance bullet 6 holds for equal bytes only.** The issue asks that `source_object_identity` be unchanged across "a download delivered by a different mirror". The identity embeds the observed checksum of each file on disk, so it is unchanged exactly when the delivered bytes are the same — which is what the mirrors publish, and what the tests arrange. If a mirror delivered different bytes the identity would differ, before this change as after it; that is the identity doing its job.
- **The azure SAS flow is not exercised by a test.** No existing test downloads through a SAS URL, and the record is made where the adapter holds only the label (design rule 8). The tests assert that each record's `source` and the keys of `delivered_by` are exactly the configured labels, on the real path with local mirrors.
- The issue's acceptance says a file carried over by #3533's resume "keeps its record". That holds because the sidecar is written after each file and merged, not rewritten, on the next pass. A file that was downloaded before this change is deployed has no record and gets none until it is downloaded again; the sidecar does not claim otherwise.

## Must preserve

- `source_policy_identity`, `source_object_identity`, `manifest_digest`: byte-identical for the same configuration. The pinned literals `SOURCE_POLICY_DIGEST` / `MANIFEST_DIGEST` in `tests/test_ifs_adapter_http_status.py` keep passing without an edit.
- `manifest.json`: no new key, no changed value; `entries[].remote_url` and `metadata.source` stay what they are (a URL template and the configured label).
- The progress file of #3533: its name, shape, when it is written and deleted (rule 8), and what it trusts.
- Download outcomes: statuses, error codes, `retry_count`, the walk order and attempt rules of #3535 / #3554, the cooldown.
- Readiness and verification (`nfs_raw_manifest_readiness`, `verify_manifest`, the runner's `_raw_manifest_exists`) go by manifest entries and are not affected by one more file in the directory; raw retention removes the cycle directory as a whole.
- Every other constructor of `DownloadFileResult` (GFS, ERA5 adapters) compiles and behaves as before: the new field has a default.
- The existing keys of the CLI's success JSON and the whole unavailable-path JSON.

## Out of scope

- GFS and ERA5 (GFS has the same gap; a separate issue).
- Changing `remote_identity` / `remote_identity_fallbacks` or anything in the manifest.
- Reading the sidecar anywhere (no consumer is added; it is a record for people and later tools).
- Back-filling records for cycles already on disk.
- Deploying to node-27.

## Triage

```text
Issue type: feature (provenance record)
Fixture level: expanded
Upstream suggested level: compact (override: new persisted file format, a field on a shared result type, a key in the CLI's JSON)
Blast radius: the identity digest of a complete cycle changes (canonical / forcing stop matching); a sidecar failure fails a download or deletes raw files; a credential-bearing URL is written to disk or stdout; records of earlier passes are lost; another adapter breaks on the new field.
Selected risk packs: Public API / CLI; File IO / overwrite; Schema / field names; Auth / secrets; Error handling / partial outputs; Legacy compatibility; Documentation (reasons in tasks.md)
Evidence floor: tasks.md section 3
```
