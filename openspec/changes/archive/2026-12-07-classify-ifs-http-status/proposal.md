# Classify IFS download errors by HTTP status and fail fast

Issue #3536 (follow-up of #3531). Owner decision 2026-12-07: fix the classification by status code; when no mirror has the file the command fails at once and the 30-minute timer retries; the spec takes that meaning and the in-command wait of up to four hours is removed; 429 / 503 cool the mirror and switch; 403 keeps switching mirrors and is not a hard failure.

## Why

The real download path raises `requests.HTTPError` for every HTTP status. That class is an `OSError`, and `_download_url` handles `OSError` before it looks at the status, so 404, 403 and 429 all become a network error: retried four times per mirror, no cooldown, `Retry-After` dropped, and an unpublished cycle is reported by discovery as `probe_failed` instead of `unavailable`. 503 is rate limiting only when the reason phrase happens to contain "slow down" or "service unavailable", because a second site matches the error's message text. The polling wait the spec describes for a 404 has never run in production.

Classifying correctly without changing anything else would switch on behaviour production has never had: a command that sleeps for up to four hours per file, and a 403 that aborts the file without trying the other mirrors. The owner decided against both.

## What changes

- One classification by HTTP status, used by both sites (`_download_url`, `_download_with_retries`) and for both error families (`requests`, `urllib`): 404 → not available, 403 → forbidden, 429 and every 503 → rate limited with `Retry-After`, anything else → network error. Reason phrases and message text are no longer consulted.
- An error of the Azure SAS-token request is a network error of that mirror whatever its status; it never reads as "file missing", "file forbidden" or "rate limited".
- `_download_entry` asks each mirror once and does not sleep. 404, 403, rate limiting and network errors all move on to the next mirror. When no mirror delivered, the file fails at once with one of `NETWORK_ERROR`, `RATE_LIMITED`, `HTTP_404`, `HTTP_403` (precedence in design.md), the cycle goes to `failed_download`, the command exits 1, and the next timer run continues from the files already stored (#3533).
- Discovery: a 404 is `unavailable` (was `probe_failed`); a forbidden mirror no longer ends the probe — only "every mirror forbidden" gives `forbidden` / `retryable=false`.
- Removed: the in-command wait (`_bounded_wait`), `PollingTimeoutError` / `POLL_TIMEOUT`, and the config fields `poll_interval_seconds` and `max_wait_seconds` (also from `as_data_source_config`). The manifest's policy identity is NOT changed: it keeps its `max_wait_seconds` entry at the value production has always written, because the runner rewrites the manifest of the latest complete cycle on every tick and a changed identity would make that cycle's canonical products stop matching (design.md).
- Specs: `ifs-data-adapter`「IFS GRIB2 下载」and「ECMWF 限流处理」modified, one requirement added; `ifs-network-probe-classification` "IFS probe failure classification" modified.

## Scenario titles retitled by hand after archive

`openspec validate` and `openspec archive` refuse a MODIFIED block that omits a scenario name the main spec still has, and a renamed scenario counts as omitted (precedent and reasoning: `openspec/changes/archive/2026-11-29-align-api-model-ifs-governance-specs-with-code/proposal.md`). So four scenarios carry their new body under the old title in this change's deltas, and the orchestrator retitles them in the main specs in the archive push:

| spec | title in the delta (old) | title after archive |
|---|---|---|
| `ifs-data-adapter` | 文件暂时不可用（轮询等待） | 文件在所有镜像源上都不存在（快速失败） |
| `ifs-data-adapter` | HTTP 429 响应 | HTTP 429 或 503 响应 |
| `ifs-data-adapter` | 持续限流 | 所有镜像源都被限流 |
| `ifs-network-probe-classification` | Forbidden source remains non-retryable | Every mirror forbidden |

## Must preserve

- A read or connect timeout, a refused or reset connection and a DNS failure stay network errors: retried `1 + max_retries` times per mirror with the configured backoff, then the next mirror, no cooldown (#3531 tests stay green unchanged except for the removed config arguments).
- The cooldown table: a rate-limited mirror is skipped for `max(rate_limit_cooldown_seconds, Retry-After)` inside this process; it is not persisted.
- Checksum mismatch, oversize file, `cdo` errors and object-store errors: handled as today.
- `download_plan`: returns at the first failed file, records `failed_download` with the error's code and a redacted message, and keeps the progress file of #3533.
- Discovery's evidence shape (bounded, redacted `attempted_sources`), the status names, and the order "probe failed, then rate limited, then unavailable".
- Every message that carries a URL or an upstream error text goes through `_safe_text`.
- `source_policy` and `source_object_identity.manifest_digest` of the raw manifest a default-config adapter writes for a cycle are the same before and after this change.

## Out of scope

- GFS and ERA5 adapters (the GFS adapter has its own `POLL_TIMEOUT` and wait fields; not touched, reported).
- Cooldown that survives the process.
- Remembering a mirror that exhausted its network retries (#3535); the mirror order named by the spec's「镜像源切换」scenario (#3535).
- Alerting on a long-running download unit (#3534).
- Deploying to node-27.

`design.md` carries the rules, the identity analysis, what production sees after deployment, and the review focus.

## Triage

```text
Issue type: bug
Fixture level: expanded
Upstream suggested level: expanded
Blast radius: a status is put in the wrong class (a missing file retried as a network error again, or a transient error read as "not published"); a token-endpoint error poisons a mirror's file-level state; a mirror that would have delivered is no longer asked; the manifest identity changes and a complete cycle's canonical products stop matching; a test or caller still passes a removed config field.
Selected risk packs: Error handling / partial outputs; Config / public API; Legacy compatibility; Schema / field names; Concurrency / shared state; Auth / secrets; Documentation (reasons in tasks.md)
Evidence floor: tasks.md section 3
```
