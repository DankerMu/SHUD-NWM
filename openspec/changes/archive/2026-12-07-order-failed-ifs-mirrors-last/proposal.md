# Move a mirror that exhausted its retries to the end of the order for the rest of the command

Issue #3535 (follow-up of #3531). Owner decision 2026-12-07: after a mirror has exhausted its retries on one file, the remaining files of this command try it last — it is still tried when every other mirror fails, so nothing is excluded. No timer, nothing shared with the rate-limit cooldown; the next command starts from the default order.

## Why

Only rate limiting leaves state between files. A mirror that fails with network errors is asked again first for every file: `1 + max_retries` attempts, each up to the read timeout, before the next mirror gets its turn. With a silent first mirror and healthy others, a 53-file cycle spends about 3.5 hours on the dead mirror; with a mirror that answers the index but not the data, the command does not finish inside the runner's six hours.

## What changes

- `IFSAdapter` keeps, per instance (one download command is one process and one instance), the ordered list of mirrors that ended a file in a network error after exhausting their retries. `_download_entry` tries the mirrors that are not on the list first, in the configured order, and then the listed ones in the order they were listed. Nothing is skipped.
- A mirror is put on the list by exactly one outcome: `_download_with_retries` ending in `NetworkDownloadError` for it. That class is the catch-all for "this mirror could not deliver for a reason that is not a status we classify" — timeouts, connection errors, DNS, any HTTP status other than 404 / 403 / 429 / 503, a token-endpoint error, an index without the requested fields or one that does not parse, a missing download library, a URL the adapter cannot parse. 404, 403, rate limiting, a `cdo` error, checksum mismatch, an oversize file and store errors do not list it.
- A mirror stays on the list until the process ends. There is no timer and no re-admission inside the command; a listed mirror that delivers when its turn comes stays listed.
- One WARNING when a mirror is listed, with a fixed phrase. The wording does not contain "rate limit" or "cooldown". The existing per-failure WARNING stays.
- The directly served `ecmwf` source is pinned to the end of the configured order (`IFSAdapterConfig.sources()`; production configures it: aws, azure, google, ecmwf). The pin is part of the configured order only: an unlisted `ecmwf` is tried before listed mirrors, so when all three cloud mirrors have failed, the rest of the command asks `ecmwf` first. This is the literal reading of the owner's decision ("the failed mirror goes last") and is stated here because it is the one place where the new order moves `ecmwf` forward.
- Discovery is not changed and does not write the list.
- Spec `ifs-data-adapter`: one requirement added. In「IFS GRIB2 下载」two scenarios keep their titles and get a corrected body, both wrong since before this change:「镜像源切换」takes the real mirror order (aws, azure, google, then ecmwf last; it said ecmwf first), and「下载重试」says that exhausted retries on one mirror move on to the next mirror and that the file fails only when no mirror delivered (it said the file fails after the retries).

## Deviations from the issue text

- The issue's acceptance list asks for a re-admission rule and a test that a recovered mirror is "put back in its position". The owner decided against a timer: the mirror stays last for the rest of the command and is back in its configured place in the next command (a new process). The acceptance bullet is covered by two tests instead: a listed mirror is still tried, and delivers, when the others fail; and a new adapter instance starts from the configured order.
- The issue asks for one log line for the demotion and one for the recovery. Without re-admission there is no recovery inside a command, so there is one log line, for the listing.
- The issue's 3-versus-6-files comparison runs on the injected downloader and on the real path with the local `Mirror`.
- Design point 6 of the issue (404 polling rounds) no longer exists: #3536 removed the in-command wait.

## Must preserve

- The rate-limit cooldown: its table, its duration, `Retry-After`, the skip of a cooling mirror. A network failure writes nothing to the cooldown table; a listed mirror is not counted as rate limited; a mirror that is both cooling and listed is skipped while it cools and tried last afterwards.
- `config.sources()`, the manifest's `source_policy` and its digest: the list changes the order of attempts only.
- The final-error table of #3536, the per-mirror retry policy, the progress file of #3533.
- Discovery: order, attempts, evidence.

## Out of scope

- GFS (its own mirror cooldown and circuit breaker exist); the runner's command timeout; the values of `request_timeout_seconds`, `max_retries`, the backoff.
- Writing the list into the CLI's result JSON.
- Deploying to node-27.

`design.md` carries the rules and the review focus.

## Triage

```text
Issue type: bug (performance of the failure path)
Fixture level: expanded
Upstream suggested level: expanded
Blast radius: a healthy mirror is no longer asked (exclusion instead of reordering); the list leaks into the rate-limit path or the cooldown table; the list survives into another command or another cycle's identity; a file fails although a listed mirror could have delivered it.
Selected risk packs: Error handling / partial outputs; Concurrency / shared state; Legacy compatibility; Documentation (reasons in tasks.md)
Evidence floor: tasks.md section 3
```
