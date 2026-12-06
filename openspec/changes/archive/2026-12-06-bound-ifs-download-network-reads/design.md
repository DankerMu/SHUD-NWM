# Design

## Call map of one `_download_url` (facts, installed versions: ecmwf-opendata 0.3.29, multiurl 0.3.7)

| # | Call | Where | Timeout today |
|---|---|---|---|
| 1 | `Client(source=...)`; for `azure` the constructor runs `_get_azure_sas_token` → `requests.get(url)` | `ifs_adapter.py::_client_for_source`; `ecmwf/opendata/client.py` | none |
| 2 | `client._get_urls(...)` | builds URLs, calls `client.get_parts`, which the adapter replaces | no network of its own |
| 3 | `.index` GET | `ifs_adapter.py::_get_ifs_parts_once` | `request_timeout_seconds` |
| 4 | `multiurl.download(...)`: HEAD (`multiurl/http.py::headers`), GET (`issue_request`), streamed body, per-part `requests.get` (`multiurl/multipart.py::S3Streamer`) | `ifs_adapter.py::_retrieve_with_adapter_retry_policy` | none |
| 5 | `cdo` clip | subprocess | `CDO_CLIP_TIMEOUT_SECONDS` |

`client.latest` (a HEAD without timeout) is not reached: the request always carries a date. The availability probe (`_url_exists`) is `_download_url(clip=False)`: the same calls.

Which multiurl downloader runs: a production request is a bundle of eight variables, so the index gives several byte ranges that are not adjacent. With a server that announces `Server: AmazonS3` (or Azure blob) that is `PartHTTPDownloader` → `DecodeMultipart` → `S3Streamer`: the first range is read from the session's GET, every later range from a module-level `requests.get(**kwargs)` that does not go through the session. A request that collapses to one range runs `SinglePartHTTPDownloader`. Both receive the timeout from the one `timeout=` argument; the tests exercise both.

## Decisions

1. **Row 4: pass `timeout=` at the call site.** multiurl forwards it to all four reads. Measured with a local server that sends the headers and part of the body and then goes silent: `timeout=2.0`, one range → `requests.exceptions.ConnectionError("… Read timed out.")` after 2.0 s, raised from `transfer()` (outside multiurl's `robust`, which with `maximum_retries=1` retries nothing anyway). The several-range path was read in the source, not measured; test 2.2 measures it.
2. **Row 1: an adapter-local subclass of `Client` that overrides `_get_azure_sas_token`.** The library method takes no timeout and calls the module-level `requests.get`, so the override makes the request itself: the library's URL resolution (`known_key` in its table, else `custom_url`, else `ValueError`), `requests.get(url, timeout=…)`, `raise_for_status()`, `json()["token"]`.
   - The constructor fetches the token, so the subclass stores the timeout before it calls `super().__init__`.
   - `ecmwf.opendata` is imported inside `_client_for_source`; the subclass is therefore defined lazily too (built once, not per call).
   - This copies a few lines of a library that only `uv.lock` pins (`pyproject.toml` says `ecmwf-opendata>=0.3.19`). Test 2.5 ties the copy to the library: for the default arguments both must request the same URL.
   - Rejected: a session with a default timeout (the token fetch does not use the session; it would be a second mechanism for row 4); patching `requests.get` around the constructor (a process-wide patch in production code).
3. **Value: `request_timeout_seconds` (60 s), no new key.** `requests` applies it to the connect and to each socket read, not to the transfer as a whole, so a healthy large file is not cut off.
4. **Classification is already right and gets pinned.** `requests`' `ConnectionError`, `ReadTimeout`, `ConnectTimeout` and `ChunkedEncodingError` are `OSError`s → the `except (URLError, TimeoutError, OSError)` clause of `_download_url` → `NetworkDownloadError`. `_download_with_retries` then tests the message with `_is_slow_down`; "Read timed out" does not match. `NetworkDownloadError` never sets the per-source cooldown.
5. **A HEAD that times out is not an error — library behaviour, kept.** multiurl's `headers()` swallows every exception of its HEAD; the downloader then concludes that the server has no range support and fetches the whole file with a GET, filtering the ranges on the client. That GET and its body read carry the same timeout. A second HEAD follows (the replacement downloader asks for the headers again), so a mirror whose HEAD is silent costs up to about three timeouts per attempt.

## Worst case — stated as it is

Per attempt, each read that goes silent costs one timeout (60 s): token fetch (Azure only), index, HEAD (up to twice), GET, body. `_download_with_retries` makes `1 + max_retries` = 4 attempts per source with 1 + 2 + 4 s backoff, then the next mirror is tried. A network failure leaves no memory between files: the next file starts with the first mirror again (only rate limiting sets a cooldown). `download_plan` ends at the first file that fails on every mirror.

A command that is ended before the cycle is complete keeps nothing: a stored file counts as done only against a prior `raw_complete` manifest (`_trusted_prior_source_object_identity`; the manifest entries carry no expected checksum), so the next pass fetches the cycle from its first file again. Production showed exactly that after the restart on 2026-12-06.

| Situation | Today | With this change |
|---|---|---|
| One read goes silent, the mirror is otherwise healthy (the 2026-12-06 event) | the command waits until the runner ends it (6 h), then the cycle starts over | one timeout, the retry succeeds: about a minute |
| The first mirror is silent on everything, index included, for the whole cycle; the others are healthy | the index read is already bounded: 4 × 60 s per file before the second mirror serves it, × 53 files ≈ 3.5 h | the same ≈ 3.5 h |
| The first mirror answers the index but every read of the data object is silent, for hours | the first file waits until the runner ends the command; the next pass starts over; the cycle does not complete while this lasts | up to about 4 × 180 s per file, × 53 files ≈ 10.6 h — more than the runner's 6 h; the command is ended at roughly 30 of 53 files and the next pass starts over; the cycle does not complete while this lasts either |

So the change turns the observed failure into a one-minute delay and makes nothing worse, but it does not make the third row work, and the issue's wording "worst case far below the runner's bound" is true only for the first row. Two things would address the rest, both outside this change and reported to the owner: remembering within one command that a mirror has just exhausted its network retries (a change to the mirror-switch rules: for how long, per file or per command, how it meets the rate-limit cooldown), and letting a pass keep the files an interrupted pass already stored.

## Notes on what is not changed

- The SAS token is a query parameter of the Azure URLs; a `requests` error text can contain the URL. That is as before (the token is the public anonymous one of the Planetary Computer). The override adds no logging of its own and builds no message from the token response.
- The spec's "镜像源切换" names ecmwf as the primary and the code orders `aws, azure, google, ecmwf`; old drift, not touched here.
- "Classification unchanged" means: whatever `_download_url` does today for a 404 / 403 / 429 / 503 stays byte for byte. Whether the real `requests` path reaches the 404 branch at all (`requests.HTTPError` is an `OSError`) is an existing question outside this change, reported to the owner.

## Sibling surfaces checked

- `gfs_adapter.py`: every `urlopen` passes `timeout=self.config.request_timeout_seconds`. No change.
- `ifs_adapter.py` has no other network call (no `urlopen`, no `requests` import).
- `scripts/node27_download_cycles.py`, the unit and the timer: unchanged.

## Review focus

- Is the timeout really per read? Test 2.3.
- Do the stall tests fail — within their own hard cap, not by hanging — when the `timeout=` argument is removed?
- Does anything turn the timeout into `RateLimitedError`?
- Does the Azure path still attach the token (`session.get` / `session.head` replaced by the `_with_sas` wrappers, `_apply_sas_to_urls`) with the subclass in place?
- Does any test reach the real network?
