# Bound every network read of the IFS download

Issue #3531. Owner decision 2026-12-06: file the issue and fix it.

## Why

2026-12-06, node-27: the IFS download of cycle `2026120600` stopped after ten files and stayed stopped for 5 h 45 min. The process was idle with one established connection to `:443` on which nothing arrived. The scheduler deferred the cycle every pass (raw files missing), so nothing wrong was submitted, but the IFS forecast of that cycle is about six hours late.

The cause is inferred from the code and the process state (no stack was taken): `_retrieve_with_adapter_retry_policy` calls `multiurl.download(...)` without `timeout`; multiurl 0.3.7 defaults to `timeout=None` and hands that to `requests`, which then waits on a silent peer for ever. The only bound today is the runner's `NODE27_DOWNLOAD_COMMAND_TIMEOUT_SECONDS` (default 21600 s) on the whole command, and the timer cannot fire again while the unit is still starting — one silent connection stops the source for six hours.

The `.index` fetch in the same function already passes `timeout=self.config.request_timeout_seconds`.

## What changes

- `multiurl.download(...)` gets `timeout=self.config.request_timeout_seconds`. multiurl passes it to its HEAD, its GET, the streamed body read and the per-part `requests.get` of its S3 streamer, so every read of the GRIB transfer is bounded.
- The Azure mirror's SAS token fetch (`ecmwf.opendata.Client._get_azure_sas_token`, a bare `requests.get(url)` run by the client constructor) gets the same timeout.
- A read that times out surfaces as `NetworkDownloadError` — the existing retry (`max_retries`, backoff) and mirror switch — and never as rate limiting.

No new configuration key; the value is the existing `IFSConfig.request_timeout_seconds` (60 s).

Spec: `ifs-data-adapter` gains "IFS 下载的网络读 SHALL 有超时".

## Must preserve

- A healthy download: same requests, same bytes, same `maximum_retries=1` / `retry_after=0` (the adapter owns retries).
- What `_download_url` does today for a 404 / 403 / 429 / 503 SlowDown, the per-source cooldown, the 404 polling wait (`poll_interval_seconds`, `max_wait_seconds`): not touched (design.md, notes).
- The availability probe (`clip=False`) keeps making one attempt per source.
- The runner's command timeout and the unit file.

## Out of scope

- The runner's 6 h command bound and the unit's `TimeoutStartSec=0`: the 404 polling wait (up to `max_wait_seconds` = 4 h) runs inside one command, so that bound cannot be shortened without looking at it first.
- A peer that keeps sending a few bytes inside every timeout window: a read timeout does not bound total time. The runner's command bound stays the backstop.
- The `client.retrieve(...)` branch for a client without `_get_urls`: the installed `ecmwf-opendata` (0.3.29) always has it; that branch offers no timeout parameter.
- multiurl swallowing a failed HEAD and then fetching the whole file: library behaviour for any HEAD failure, unchanged; the GET it falls back to is bounded by the same timeout.
- A mirror that answers its index but stays silent on the data for hours: neither today's code nor this change completes the cycle while that lasts (table in design.md). Remembering a failing mirror within one command, and keeping the files of an interrupted pass, are separate changes.
- GFS (already passes a timeout to every `urlopen`), ERA5, an alert for a download unit that runs too long.
- Deploying to node-27 (needs the owner's go-ahead).

`design.md` carries the change surface, the call map and the review focus.

## Triage

```text
Issue type: bug
Fixture level: expanded
Upstream suggested level: expanded
Blast radius: a healthy large transfer is cut off by a timeout that is applied as a total instead of per read; a timeout is classified as rate limiting and puts a mirror in cooldown for 30 min; the Azure mirror stops working because the token fetch changed; a regression test that hangs a CI shard instead of failing.
Selected risk packs: Public API / CLI; Resource limits; Error handling; Release / dependency compatibility; Legacy compatibility (reasons in tasks.md)
Evidence floor: tasks.md section 3
```
