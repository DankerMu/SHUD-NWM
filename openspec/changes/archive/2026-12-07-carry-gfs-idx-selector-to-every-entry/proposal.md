# The index record selected for a GFS variable reaches that variable's manifest entry (#3567)

## Why

For each file fetched from a cloud mirror the GFS adapter selects one `.idx` record per variable. For APCP the choice matters downstream: the record is either the accumulation since the cycle start (`cumulative_since_cycle`) or, when NOAA publishes no such record for the hour, a single interval bucket (`interval_bucket`) — and the canonical converter must de-accumulate the first and must not de-accumulate the second.

The choice never reaches the converter:

1. A file holds seven variables and the manifest has one entry per variable, all with the same storage key. The adapter fetches the file once, for the first entry (`tmp2m`), and writes the selections there as `idx_selectors` (keyed by variable). The converter reads the singular `idx_selector` on the entry it is converting — the APCP entry — and finds nothing, so every APCP record is treated as cumulative. An interval bucket would be differenced against the previous hour's accumulation: a wrong (possibly negative) value for that hour and a wrong one for the next.
2. When a completed cycle fetches one file again, the manifest written back holds selections only for the files fetched in that pass; those of the files left in place are lost.

No interval bucket is known to have occurred in production; the defect is silent until one does.

## What changes

`workers/data_adapters/gfs_adapter.py`, in `download_plan` (the converter is not changed):

1. **Distribution.** Whenever a file's first entry holds `idx_selectors`, every entry of that file gets its own variable's selection as `idx_selector` (a copy of `idx_selectors[entry.variable]`; an entry whose variable has no selection gets nothing). `idx_selectors` stays on the first entry. One helper does this, on each of the three ways a file becomes done:
   - fetched in this pass — in the download loop after the progress-file block and the delivery-record block and before `_persist_manifest_metadata`, unconditionally (a `raw_complete` cycle that fetches a file again uses no progress file). The progress record is therefore built before the distribution and the progress file's content does not change;
   - kept from an interrupted pass (#3550) — after the trusted progress record restored `idx_selectors` on the first entry;
   - already in place in a `raw_complete` cycle — after rule 2.
2. **Inheritance.** A file judged already done through the stored manifest's identity takes `idx_selectors` (and `idx_selector`, where the stored first entry has one) from the stored manifest's entries for the same storage key. The stored manifest is the one the trust check already loads (`_trusted_prior_manifest`, of which `_trusted_prior_source_object_identity` is now a wrapper), under its existing conditions (cycle `raw_complete`, stored manifest readable, same source policy digest, same source and cycle): no trust, no inheritance. This is done in memory, in the loop that decides what is already done; it causes no write by itself. A stored manifest written before this change has `idx_selectors` on first entries only — rule 1 then derives the siblings' `idx_selector` from it.
3. **Never carried over wrongly.** A file fetched in this pass gets only what this fetch selected (nothing for NOMADS, which selects on the server). A selection is never taken from a stored manifest of another policy, from an untrusted progress record, or for a file that is not already done.

Nothing else: `build_manifest` still returns entries without selections and still does not rewrite a `raw_complete` cycle's stored manifest (#3551); a `raw_complete` cycle re-run with nothing to fetch still writes nothing; the progress file's schema and content, `delivery.json`, every identity digest and every trust decision are unchanged (no digest reads entry metadata).

## Consequences to state in the PR

- For cycles downloaded after deployment the APCP entries carry `idx_selector`; `conversion_params.raw_metadata` in the canonical lineage therefore contains it, and `conversion_params` gains the selection's `step_range`. Only the precipitation path of the converter reads the key; the other six variables are converted as before, values and lineage. Values converted from cumulative records are numerically the same as today (cumulative is what the converter assumed).
- A cycle already converted that is converted again from a manifest whose APCP entries gained `idx_selector` gets APCP canonical files with different bytes (the lineage is embedded), hence a different canonical checksum and forcing input signature. That needs its stored manifest to be rewritten first, which happens (a) when a file of the cycle is fetched again, or (b) when a `raw_complete` cycle with nothing to fetch has a changed `source_object_identity` (e.g. a changed NOMADS base URL, `GFSAdapterConfig.base_url`, which is in the identity but not in the policy; the mirror base URLs are in the policy, and changing them makes every file be fetched again instead): `_refresh_manifest_source_object_identity` then writes the in-memory manifest — with the inherited selections, where today it would write one without any. Deployment alone rewrites nothing: an unchanged cycle converted again gives the same bytes.
- What the pipeline does after a failed conversion is not changed by this PR. Traced read-only: the convert job fails, the failure is not retried automatically and the cycle's forcing and forecast are not submitted; no proactive operator signal was found for it. The open questions are tracked in a follow-up issue named in the PR.
- Once `interval_bucket` reaches the converter, its existing guard applies: a cumulative APCP record after an interval bucket raises `CanonicalConversionError` and the cycle's canonical conversion fails. That policy is already in the code; it may fire in production for the first time.

## Must preserve

- `source_policy_identity()`, `source_object_identity`, `manifest_digest`, the progress header digest, `_trusted_prior_source_object_identity`'s decision: byte-identical; the literal digest pins of `tests/test_gfs_adapter_fails_fast.py` pass unedited.
- The progress file: same records as today (`idx_selectors`, plus `idx_selector` only for one-variable bundles).
- No manifest write on a `raw_complete` cycle with nothing to fetch (the byte snapshots of `tests/test_gfs_adapter_manifest_persistence.py`); `build_manifest`'s return value.
- A manifest finished over several passes equals the manifest of a single pass (the equalities of `tests/test_gfs_adapter_resume.py`).
- One-variable bundles: `idx_selector` as today. NOMADS-delivered files: no selection, converter behaviour as today.
- Every existing assertion of `tests/test_gfs_adapter*.py`, `tests/test_canonical_converter.py`, `tests/test_e2e.py` — except the two in `tests/test_gfs_adapter_resume.py` that pin the shape this change alters on purpose (the first entry of a several-variable file had no `idx_selector`); tasks.md 2.10a names them and their new expectations.

## Out of scope

- The APCP selection policy and the de-accumulation arithmetic; what the converter does when no selection is present (unchanged: cumulative); making "cumulative after a bucket" convertible.
- Back-filling stored manifests or canonical products; IFS (it writes no selections).
- Deploying to node-27 (second rollout batch).

## Triage

Fixture level: compact (issue's suggestion) — one function's bookkeeping in one file, no schema, no identity change; the rules above are the design.
Risk packs: Legacy compatibility (stored manifests of both shapes, progress files, digests); Data correctness (the selection must be the file's own, never another file's or another policy's); Documentation (spec requirement). Not selected: Public API, Secrets, Concurrency, Config.
