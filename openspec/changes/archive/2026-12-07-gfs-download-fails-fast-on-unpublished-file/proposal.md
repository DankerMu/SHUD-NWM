# GFS download fails at once when a file is not published

Issue #3555 (follow-up of #3534 / #3536). Owner decision 2026-12-07: "GFS 也改成立即失败" — like IFS since #3536: a file no source can deliver fails the command at once; the 30-minute timer retries; late upstream publication is the business of the download health probe's deadline (GFS: cycle + 10 h). The wait entry of the source policy identity is handled as #3536 did: the manifest digest of completed cycles must not change. Part of epic #3217.

## Why

`GFSAdapter._download_entry` polls inside the command when every reachable source answers 404 for a file: it sleeps `poll_interval_seconds` (300 s, hard-coded) and tries again until `max_wait_seconds` (21600 s, hard-coded) have passed — per file, so the real bound is the runner's 6 h command timeout. During that wait nothing is logged and no file appears, so a legitimate wait cannot be told from a hang, and the health probe's run-time limit fires on it. The spec contradicts itself ("Raw download" demands the polling; "HTTP 404 for expected file" demands `failed_download` / `HTTP_404`). With #3550 a retry costs only the missing files.

## What changes

- `workers/data_adapters/gfs_adapter.py`:
  - `_download_entry` makes one fetch attempt per file. A `FileUnavailableError` (every reachable source answered 404 / had no idx record, none skipped, none circuit-broken) leaves it unchanged: `download_plan`'s existing `except GFSAdapterError` records the file as `failed` and the cycle as `failed_download` with `error_code="HTTP_404"`. No sleep, no deadline.
  - Removed: `PollingTimeoutError` (`POLL_TIMEOUT`), the config fields `poll_interval_seconds` and `max_wait_seconds` with their `as_data_source_config` entries, the adapter's `clock` constructor parameter and attribute (its only use was the poll deadline). `sleeper` stays (NOMADS throttle, retry backoff); `wall_clock` stays (breaker, cooldown).
  - `source_policy_identity` keeps `"max_wait_seconds": 21600.0` from a module constant `GFS_SOURCE_POLICY_MAX_WAIT_SECONDS`, so the policy digest and the manifest digest of every cycle are what they were.
  - Docstring / comments that say "so the caller can poll" follow.
- `config/dev.yaml`: the two keys removed (nothing reads the file's GFS block; it documents defaults).
- Tests: `tests/test_gfs_adapter.py` (the polling-timeout test rewritten; builder arguments dropped), `tests/test_gfs_adapter_resume.py`, `tests/test_gfs_adapter_manifest_persistence.py`, `tests/test_e2e.py` (builder arguments dropped), `tests/test_orchestration_chain.py` (`test_sibling_poll_interval_configs_are_untouched_by_the_orchestrator_floor` deleted: its subject was the same-named field on the adapter config, which no adapter has any more). New tests record the sleeps that must stay (retry backoff, NOMADS throttle) and the mirror cooldown on 503 — nothing recorded a positive sleep before.
- Spec `gfs-data-acquisition`: "Raw download" no longer demands polling (the polling scenario is replaced); "Error handling" → "HTTP 404 for expected file" says what the code does.
- Docs: `docs/runbooks/production-ops/download-health-alert.md` (the "GFS 在等上游" bullet), `docs/modules/01_data_source_adapter_spec.md` and `docs/research/数据下载账号与稳定性策略.md` (the GFS block's `poll_interval_minutes` / `max_wait_minutes`, a note on what the GFS download does now, the polling paragraph that named IFS as the exception), the spec's Purpose line ("latency-aware").

## Behaviour that changes on purpose

- A GFS file that no source has yet: the command ends at once, exit 1, stderr `Download failed for gfs <cycle>: HTTP_404 GFS file not yet published across sources … for <local_key>`; the cycle row is `failed_download` / `HTTP_404`. Before: up to 6 h of silent polling per file, ended by `POLL_TIMEOUT` or, more likely in production, by the runner's command timeout.
- The error code `POLL_TIMEOUT` no longer exists for GFS.
- What a late GFS cycle looks like from now on — the same as a late IFS cycle since #3536: every 30-minute tick the command exits 1 within seconds; the runner summary is `completed_with_failures` with the GFS detail `failed`; the download unit ends `failed` (the timer keeps firing; the unit template has no `OnFailure=`); the cycle row alternates between `downloading` and `failed_download`. No mail from this: the health probe's run-time check treats a failed pass as finished, and its deadline check (GFS: cycle + 10 h, re-alert every 6 h) is what reports a cycle that stays incomplete.
- `met.data_source.config_json` for GFS loses `poll_interval_seconds` and `max_wait_seconds` at the next upsert.
- `GFSAdapterConfig(poll_interval_seconds=…)` / `(max_wait_seconds=…)` and `GFSAdapter(clock=…)` raise `TypeError`.
- `scripts/run_qhh_cycle.sh` / `scripts/run_qhh_backend_smoke.sh` (diagnostic only) now stop on the first unpublished file instead of waiting; not changed.

## Must preserve

- `source_policy_identity()` output, its digest and the manifest digest: byte for byte (pinned by a test with literals computed before the code change).
- A `raw_complete` cycle stays trusted across the change (`_trusted_prior_source_object_identity` compares policy digests).
- Everything that is not the 404 wait: `AllSourcesUnavailableError` precedence when a source was skipped or circuit-broken, the NOMADS 403 breaker, mirror cooldowns, network retries and backoff, the NOMADS throttle, checksum / size / cdo errors with `_delete_partial`, the results and statuses of a successful pass, #3550's progress file (files stored before the 404 stay recorded; the next pass fetches only the missing ones).
- IFS, ERA5, the orchestrator's own `poll_interval_seconds`, the slurm gateway's — untouched.

## Out of scope

- NOMADS 429 / 503 recorded as `NETWORK_ERROR` with `Retry-After` dropped (no spec; its own issue if wanted).
- The health probe's limits and semantics (#3534 / #3543 / #3545); `max_retries`, backoff and timeout values.
- Removing `max_wait_seconds` from the identity (needs its own rollout, as for IFS).
- A retry loop for the diagnostic scripts.
- Deploying to node-27 (second rollout batch).

## Triage

```text
Issue type: behaviour change by deletion (owner-decided), spec contradiction removed
Fixture level: compact
Upstream suggested level: compact (agree)
Blast radius: the policy / manifest digest changes (every completed cycle loses trust and is re-fetched on an explicit run; in-flight progress files are dropped); an error other than "not published" is turned into a fast HTTP_404 or the reverse; a retry / cooldown sleep is removed with the poll sleep; a test builder still passes a removed field.
Selected risk packs: Schema / identity (policy digest pin); Error handling (which error reaches the row); Legacy compatibility (removed config fields / error code / constructor parameter); Documentation
Evidence floor: tasks.md section 3
```
