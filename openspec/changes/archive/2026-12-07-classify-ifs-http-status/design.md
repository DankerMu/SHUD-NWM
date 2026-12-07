# Design

All names are symbols in `workers/data_adapters/ifs_adapter.py` unless a path is given.

## Rules

1. **One status reader.** `_http_status_code(error)` returns the HTTP status of an exception: `.code` of a urllib `HTTPError`, or `.response.status_code` of an exception that carries a response (`requests`). `None` otherwise. `_http_retry_after(error)` reads the `Retry-After` header the same way for both families and returns `None` when the error has no headers (a urllib `HTTPError` may carry `headers=None`); it is consulted for 429 / 503 only. Neither walks `__cause__`.

2. **One classification, used at both sites.** A helper takes the exception, the URL and the attempt number and returns an adapter error or nothing:

   | status | result | `attempts` |
   |---|---|---|
   | 404 | `FileUnavailableError` | attempt |
   | 403 | `ForbiddenSourceError` | attempt |
   | 429, 503 | `RateLimitedError`, `retry_after_seconds` from `Retry-After` (seconds form; anything else → `None`, as `_retry_after_seconds` does today) | attempt − 1 |
   | any other status, or no status | nothing — the caller treats it as a network error | |

   The reason phrase and the message text are never consulted. `_looks_like_slow_down_text` and `_is_slow_down` are deleted.

3. **`_download_url`.** Adapter errors raised inside the `try` pass through unchanged. Every other exception goes through rule 2 with attempt 1 before anything else. An unclassified one becomes `NetworkDownloadError` with exactly the message it has today for its exception family (`HTTP <code> while downloading …` for a urllib `HTTPError`, `Network error while downloading …` for the other `URLError` / `TimeoutError` / `OSError` errors — `requests` errors are in this family —, `Failed to retrieve IFS Open Data …` for the rest); `test_download_url_network_errors_drop_signed_request_target_query` pins two of these prefixes and stays as it is. Only the order changes: the status is looked at first.

4. **`_download_with_retries`.** The existing re-raise tuple stays. Any other exception goes through rule 2; classified → raised, no retry; unclassified → retried with the configured backoff and finally `NetworkDownloadError`, as today. A `NetworkDownloadError` coming out of `_download_url` carries no status, so it is retried and never reclassified from its text.

5. **Token endpoint.** The Azure SAS token is fetched by the client's constructor (`ecmwf/opendata/client.py`, `__init__` → `_get_azure_sas_token`), i.e. inside `_client_for_source`. `_download_url` builds the client outside the classified `try`: an `IFSAdapterError` from `_client_for_source` passes through; any other exception becomes `NetworkDownloadError` raised `from` it (message through `_safe_text`, without the token; the #3531 test checks `__cause__`). So a token-endpoint 403 / 404 / 429 / 503 is a network error of the Azure mirror: retried, then the next mirror, no cooldown entry.

6. **`_download_entry` is one round, no sleep.** Mirrors in `config.sources()` order:
   - cooling (`_IFS_SOURCE_COOLDOWN_UNTIL`) → skipped, counted as rate limited;
   - 404 → next mirror;
   - 403 → next mirror (was: delete the stored key and re-raise; that branch was never reached on the real path, where a 403 was retried as a network error and then the next mirror was tried). Nothing is deleted: this attempt wrote nothing. `total_retries` is counted as for a 404 (`max(0, attempts − 1)`);
   - 429 / 503 → cooldown `max(rate_limit_cooldown_seconds, Retry-After)`, next mirror;
   - network error → next mirror.

   When no mirror delivered, the first matching line decides the error:

   | condition | error | code |
   |---|---|---|
   | some mirror ended in a network error | `NetworkDownloadError` (message as today) | `NETWORK_ERROR` |
   | else some mirror was rate limited or cooling | `RateLimitedError`; the message contains "rate limited" and names the mirrors that were rate limited or cooling, in `config.sources()` order | `RATE_LIMITED` |
   | else some mirror answered 404 | `FileUnavailableError`, names the mirrors asked | `HTTP_404` |
   | else (every mirror answered 403) | `ForbiddenSourceError` | `HTTP_403` |

   Each of the four carries `attempts=total_retries`. Same order as discovery's end state, with forbidden appended. A mirror that was not asked (cooling) or did not answer keeps the result away from "not published".

   `_bounded_wait`, `PollingTimeoutError`, `IFSAdapterConfig.poll_interval_seconds` and `IFSAdapterConfig.max_wait_seconds` are deleted.

7. **Discovery (`_discover_cycle_availability`).** With rule 3, `_url_exists` returns `False` for a 404, so the attempt is `unavailable`. A forbidden mirror is recorded as a `forbidden` attempt and the probe goes on to the next mirror (was: return at once). End state, first match: a mirror confirmed the file → `discovered`; any `probe_failed` attempt → `probe_failed`; any `rate_limited` → `rate_limited`; any `unavailable` → `unavailable`; else (every mirror forbidden) → `forbidden`, `reason=source_cycle_forbidden`, `classifier=forbidden`, `retryable=false`, as today's forbidden result. Rate-limited and failed attempts are handled as today.

8. **Config; the identity does not change.** The two fields leave `IFSAdapterConfig` and `as_data_source_config`. Passing either to `IFSAdapterConfig` is a `TypeError`; the tests that do are updated (tasks.md 2.7). No env key, schema, runbook or script names them. `source_policy_identity` keeps its `max_wait_seconds` entry with the fixed value `14400.0` — what production writes (the field has no env key; checked in the manifest of cycle `2026120612` on node-27) — as a named module constant with a comment saying that no wait exists any more and why the entry stays (next section).

## Why the identity keeps a key for a wait that is gone

`source_policy_identity` is written to the raw manifest (`metadata.source_policy`) and is part of `source_object_identity.manifest_digest`. Nothing reads `max_wait_seconds` by name, but consumers compare the whole mapping, and dropping the key would change it for a cycle that is already complete:

- The node-27 runner runs the download command on every timer tick, also when every cycle in its window is ready: `scripts/node27_download_cycles.py::_select_automatic_cycle` then returns the latest allowed cycle, and nothing between selection and the command skips a ready cycle. The CLI calls `build_manifest`, which rewrites `raw/IFS/<cycle>/manifest.json` unconditionally. Today the rewrite carries the same `source_policy` and the same `manifest_digest` as what was there. With a key removed, the first tick after deployment would rewrite the manifest of the latest complete cycle with a different `source_policy` and `manifest_digest`.
- Canonical readiness compares the manifest's policy with the lineage stored on the canonical rows (`workers/canonical_converter/converter.py::evaluate_canonical_readiness`; mismatch → `canonical_identity_mismatch`, not ready), and forcing compares it with product lineage (`workers/forcing_producer/producer.py`; mismatch raises). So that cycle's canonical products would stop matching their manifest, and forcing for it would fail until it was converted again. What the scheduler then does on its own was not traced.

The compute side never builds the IFS identity from code (`services/orchestrator/scheduler_core.py::_source_readiness_context` reads the manifest; the fallback `NfsRawManifestCycleDiscoveryAdapter.source_policy_identity` reads the manifest or returns `{source, forecast_hours}`; `IFSAdapter` is imported only by `workers/data_adapters/cli.py`), so the hazard is exactly the rewrite on node-27. Keeping the entry at its production value keeps both unchanged, as today. The entry is a label inside an identity, read by nobody; removing it needs a rollout plan of its own and buys nothing here.

`met.data_source.config_json` (written by `ensure_data_source` from `as_data_source_config`) loses the two keys on the next upsert; nothing reads them and no identity is derived from them.

## What production sees after deployment

| event | today (measured in the issue) | after |
|---|---|---|
| 404 on a file while f000 is published | 4 requests per mirror with 1/2/4 s backoff, 4 mirrors, `NETWORK_ERROR` | 1 request per mirror, `HTTP_404`, exit 1 |
| 403 on one mirror | 4 requests with backoff, then the next mirror | 1 request, then the next mirror |
| 429 | 4 requests with backoff as a network error, no cooldown, `Retry-After` dropped | 1 request, mirror cooled for the rest of the command, next mirror |
| 503 | cooldown only for some reason phrases; when every mirror is cooling the command sleeps in 600 s steps for up to 4 h | every 503 cools the mirror; when every mirror is cooling the command fails at once with `RATE_LIMITED` |
| f000 not published (discovery) | `probe_failed`, stderr "probe failed" | `unavailable`, stderr "not yet available" |

In every failing case the command exits 1 as it does today, so the node-27 runner (it looks at the return code only) records one failed pass per timer tick, as today; the pass is shorter. The cooldown lives in the process: the next timer run asks every mirror again, once. With #3533 a failed pass keeps its stored files, which is what makes failing fast cheap.

Nothing in production acts on the probe's `retryable` or `classifier`: the runner looks at the return code only (no failure counter, backoff or give-up threshold; the timer is `OnUnitActiveSec=30min`), and the production scheduler discovers cycles from the raw manifest (`NfsRawManifestCycleDiscoveryAdapter`; `scheduler_candidates._source_blocked_evidence` reads `retryable`, but from that adapter's output, not from the IFS probe). `scripts/run_qhh_cycle.sh` (diagnostic runner) prints the probe state: a 404 now shows as `unavailable` instead of `probe_failed`, both exit 0 there; `forbidden` still takes its non-zero branch.

## Unknown, and why it does not matter here

Whether each mirror answers 403 or 404 for an object that does not exist was not measured (no outside requests were made). Rule 6 does not depend on it: both statuses move on to the next mirror, and a mix of the two ends as `HTTP_404`.

## Review focus

- Is there an exception on the real path (`ecmwf-opendata` → `multiurl` → `requests`) that carries an HTTP status but would miss rule 1's reader?
- Rule 5: is the constructor the only place the token is fetched (the library applies it later without fetching)?
- Rule 6's table against every combination of mirror outcomes, including "all cooling from an earlier file" (no mirror asked at all).
- Callers and tests that still pass the removed fields or import `PollingTimeoutError`.
- The identity section: with the entry kept, do `source_policy` and `source_object_identity.manifest_digest` of the manifest that `build_manifest` writes for a default-config adapter stay the same before and after the change?
