# One IFS download attempt waits one read timeout, not three

Issue #3562 (found in the review of #3554). A mirror that answers the `.index` but not the data object costs three read timeouts per attempt: the download library (`multiurl` 0.3.7) sends a HEAD and swallows its timeout, builds a second downloader object that sends the HEAD again, and only then sends the GET — a whole-file GET without a range — which times out too.

## Why

#3554 gives a mirror that already failed one attempt per later file, on the understanding that an attempt on a dead mirror costs one timeout. With three, the case "every cloud mirror answers the index and nothing else, only `ecmwf` delivers" takes about 9 minutes per file and about 8.4 hours for a 53-file cycle, beyond the runner's 21600 s command limit; with one it is about 3 minutes per file and 2.8 hours. Discovery probes go through the same path and pay the same two extra timeouts.

## What changes

- `_retrieve_with_adapter_retry_policy` sends the HEAD itself — once, with the adapter's timeout — and hands the response headers to `multiurl.download` as `fake_headers`, so the library sends no HEAD of its own.
  - A HEAD that raises (timeout, connection error) ends the attempt as a network error: one timeout, no second HEAD, no GET.
  - A HEAD answered with an error status (400 and above) gives the library empty headers — what the library does today when its own HEAD fails — so the transfer falls back to the whole-file GET and that GET's status is classified as today (404, 403, 429 / 503).
  - A HEAD answered without an error status gives the library the same lower-cased headers its own HEAD would have produced, so the range capability decision (`accept-ranges`, the `AmazonS3` / `Windows-Azure-Blob` cases) is unchanged.
- Spec `ifs-data-adapter`:「IFS 下载的网络读 SHALL 有超时」says a HEAD timeout is a network error (it said the library falls back to a whole-file GET) and gains a scenario; the cost paragraph of「网络重试耗尽的镜像源 SHALL 在本次命令的后续文件中排到最后」says an attempt on a mirror that does not respond waits one read timeout.

`design.md` carries the rules and the review focus.

## Behaviour that changes on purpose

- A mirror whose HEAD does not answer but whose GET would: today the file is delivered by a whole-file GET after two swallowed HEAD timeouts (the library downloads the whole global object and picks the ranges locally). After this change the attempt fails as a network error and the next mirror delivers; discovery, which uses the same path, reports such a mirror as a failed probe. Whether a production mirror is ever in that state is **not measured**: #3544 saw each mirror answer one HEAD on a missing `.index` (404) at one moment (`docs/runbooks/receipts/2026-12-07-issue-3544-ifs-mirror-missing-object-status.md`); HEAD on existing `.grib2` objects and its latency were not measured, and the library hides HEAD failures today, so production logs cannot show them. Accepted because the next mirror delivers, and because the fallback this removes downloads the whole global object to pick a few ranges out of it.
- A healthy single-range file is fetched with one HEAD instead of two.

## Must preserve

- The request sequence and downloader class on the healthy paths pinned by `tests/test_ifs_adapter_read_timeout.py` (single range, multiple ranges with `Server: AmazonS3`, the stall cases) — except the number of HEADs.
- Status classification of #3536: 404 / 403 / 429 / 503 on the `.index` and on the data GET; a HEAD's error status never classifies anything by itself.
- The per-read timeout on every request (the HEAD included); `maximum_retries=1`, `retry_after=0`.
- The azure SAS flow: the HEAD is sent to the same SAS-carrying URL the library would have used; no URL with a query string reaches a log or an error message (the redaction of #3537).
- Mirror order, attempt counts, cooldown, the progress file, the delivery record, `source_policy_identity`.
- The `client.retrieve` path for clients without `_get_urls` (no HEAD is sent there).

## Out of scope

- Replacing `multiurl`, vendoring or patching it; a wall-clock deadline per attempt; `request_timeout_seconds`, `max_retries`, the backoff, the runner's limit; GFS; deploying to node-27.

## Triage

```text
Issue type: bugfix (failure-path latency)
Fixture level: expanded
Upstream suggested level: expanded (agree)
Blast radius: a healthy mirror stops delivering (HEAD handling wrong); the range capability decision changes and a multi-range request is sent to a server that cannot answer it; a status is classified from the HEAD; a signed URL leaks through the new request's error; fakes in existing tests break.
Selected risk packs: Error handling / partial outputs; Resource limits; Auth / secrets; Legacy compatibility; Release / dependency compatibility; Documentation (reasons in tasks.md)
Evidence floor: tasks.md section 3
```
