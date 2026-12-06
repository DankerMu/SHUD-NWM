# Tasks

Risk packs:
- Public API / CLI / script entry — selected: `nhms-ifs download` is the production entry; its behaviour on a silent peer changes from waiting to failing over (tests 2.1, 2.2, 2.4).
- Resource limits / large input / discovery — selected: the timeout must be per read so that large healthy transfers survive (test 2.3); the worst case for one command is stated in design.md, including the case that exceeds the runner's bound.
- Error handling / rollback / partial outputs — selected: a timeout must take the network-error path, not the rate-limit path (tests 2.1, 2.2, 2.4).
- Release / packaging / dependency compatibility — selected: the fix leans on multiurl forwarding `timeout` and on the shape of a private method of `ecmwf-opendata` (tests 2.1–2.3 run against the installed libraries, 2.5 ties the override to the library method; no version change, `uv.lock` untouched).
- Legacy compatibility / examples — selected: a healthy download and the existing classifications are unchanged (2.7).
- Config / project setup — not selected: no new key; `request_timeout_seconds` keeps its value.
- File IO / path safety, Schema, Auth / permissions / secrets, Concurrency — not selected: the temporary target file and the object-store writes are unchanged; the token is handled as before (design.md, notes).
- Documentation / migration notes — not selected: no runbook describes IFS request timeouts; deployment is an explicit non-goal (3.5).

## 1. Implementation (implementer)

- [x] 1.1 `workers/data_adapters/ifs_adapter.py::_retrieve_with_adapter_retry_policy`: pass `timeout=self.config.request_timeout_seconds` to `multiurl.download(...)`; everything else in the call unchanged.
- [x] 1.2 `_client_for_source`: return an instance of an adapter-local subclass of `ecmwf.opendata.Client` (design.md decision 2):
  - defined lazily, next to the existing in-function import, and built once;
  - takes the timeout as a keyword argument and stores it before `super().__init__` runs (the library constructor fetches the token);
  - `_get_azure_sas_token(known_key="ecmwf", custom_url=None)` resolves the URL as the library does and requests it with `timeout=`, calling `requests.get` as an attribute of the module at call time (not `from requests import get`); no logging, no message built from the response;
  - every other constructor argument (`sas_known_key`, `sas_custom_url`, `use_sas_token`, …) is passed through to the library unchanged.
- [x] 1.3 No other behaviour change: no new config key, `maximum_retries=1` / `retry_after=0` stay, the exception clauses of `_download_url` stay as they are unless a test in section 2 shows a timeout taking the wrong path (then stop and report before changing them).

## 2. Tests (implementer)

No test may reach the real network.

Mirror: a TCP server on `127.0.0.1` (ephemeral port) written in the test module. Contract, so that the adapter's real path (`_get_ifs_parts_once` → real `multiurl` → real `requests`) reaches the read under test:

- `.index` GET → 200, one JSON line per variable carrying `_offset`, `_length` and the keys the adapter matches on as strings: `param` (one of the requested variables), `type` (`"fc"`), `step` (`"<n>"`). A line that does not match makes the adapter fail before any data request — which would look like a pass in 2.1 — so every stall test also asserts that the server received the ranged data GET. Ranges must not be adjacent when several are wanted (multiurl merges adjacent ranges into one).
- HEAD of the data URL → 200 with `Server: AmazonS3`, `Accept-Ranges: bytes`, `Content-Length`.
- GET with `Range: bytes=a-b` → 206, exact `Content-Range: bytes a-b/total`, a non-multipart `Content-Type`, exactly `b − a + 1` bytes in the healthy case (multiurl asserts the size).
- A stalling handler waits on a `threading.Event`; teardown sets the event and closes the accepted connections and the listening socket.

Client seam: the adapter under test gets `_client_for_source` replaced by one that maps a source name to the adapter's client class built with `source="http://127.0.0.1:<port>"` (the library accepts a URL as source), so two source names can point at two local servers. `sleeper` is injected, so no test waits out a backoff; `max_retries=1` where the count is not the point. The payload is not GRIB: tests call `_download_url(..., clip=False)`, and those that go through `_download_entry` stub `_clip_grib_to_bbox` or inject a downloader with `clip=False` — and say which. Proxy variables (`http_proxy`, `https_proxy`, `all_proxy` in both cases) are removed with `monkeypatch` so that a request to `127.0.0.1` cannot be sent to a proxy (multiurl's later ranges use the module-level `requests.get`, which reads the environment).

Hard cap: the call under test runs in a `threading.Thread(daemon=True)`; the test `join`s with a cap of a few seconds and fails if the thread is still alive. Not a `ThreadPoolExecutor` `with` block (its exit joins the blocked thread). Timeouts: `IFSConfig(request_timeout_seconds=0.5)` unless stated.

New behaviour — shown red against the unmodified code first (2.1, 2.2, 2.4, the recorder and silent-endpoint parts of 2.5, 2.6). 2.3 and the library tie in 2.5 are guards: green before the change by construction, red only under their own mutation (a total deadline; the override requesting another URL):

- [x] 2.1 One range (`SinglePartHTTPDownloader`), stall after part of the body: `_download_url` raises `NetworkDownloadError` within the cap. Mutation: remove the `timeout=` argument → fails at the cap.
- [x] 2.2 Several ranges (`S3Streamer`), the first range served in full, stall in the body of the second: `NetworkDownloadError` within the cap. Same mutation. The test asserts that the server saw the second ranged GET (so the module-level `requests.get` path was the one that stalled).
- [x] 2.3 Per read, not total: the body arrives in pieces, each flushed, spaced at most a quarter of the timeout apart, lasting at least twice the timeout in total (for example timeout 0.5 s, 0.1 s apart, 1.2 s in total): the download succeeds with the exact bytes. Mutation: enforce the value as a total deadline → fails.
- [x] 2.4 Fail over: the same stall as 2.1 through `_download_entry` with two sources, the second healthy: the file comes from the second source; the first source is not in `_IFS_SOURCE_COOLDOWN_UNTIL`; the first server saw `1 + max_retries` data requests. Mutation: classify the timeout as `RateLimitedError` → fails on the cooldown assertion.
- [x] 2.5 Azure token fetch:
  - `_client_for_source("azure")`, with the token request answered by a test-scoped `monkeypatch` of `requests.get` (a recorder returning a canned response): the result is an instance of the subclass, the recorded call carries `timeout == config.request_timeout_seconds`, `session.get` / `session.head` are the `_with_sas` wrappers and `sas_token` is the canned one. Mutation: the factory returns a plain `Client` → fails.
  - Tie to the library, with the same recorder: the URL requested by the library's own `Client._get_azure_sas_token` for the default arguments equals the one the override requests.
  - Silent token endpoint, real `requests`: the subclass built with `source="azure"` (the library fetches a token only then, or with `use_sas_token=True`), a `sas_known_key` that is not in the library's table and `sas_custom_url` pointing at a local server that never answers raises a `requests` error within the cap; and the same failure raised inside `_download_url` (factory replaced by one that builds the subclass that way) surfaces as `NetworkDownloadError`.
- [x] 2.6 The existing fake-client test of `_retrieve_with_adapter_retry_policy` (`tests/test_ifs_adapter.py`, the one asserting `maximum_retries == 1` and `retry_after == 0`) also asserts `timeout == config.request_timeout_seconds`.

Must-preserve controls — green before and after:

- [x] 2.7 The existing `tests/test_ifs_adapter.py`, `tests/test_e2e_ifs.py`, `tests/test_download_bbox_clip.py` unchanged apart from 2.6. A healthy several-range download through the local server (the green twin of 2.2) returns the exact bytes.

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.2 Local: `tests/test_ifs_adapter.py`, the new test file if one is added, `tests/test_e2e_ifs.py`, `tests/test_download_bbox_clip.py`, `tests/test_node27_download_cycles.py`, green; the mutations of 2.1–2.5 shown red; each new test's wall time listed (none above a few seconds).
- [ ] 3.3 node-27: the same test files in a temporary worktree, green; receipt posted on the PR.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [ ] 3.5 Deployment to node-27 (ff-only pull of the production checkout) needs the owner's go-ahead and is not part of this PR; until then a silent connection still stops the source for up to the runner's command bound.
