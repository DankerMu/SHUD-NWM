# Design

All names are symbols in `workers/data_adapters/ifs_adapter.py` unless a path is given. Library references are to `multiurl` 0.3.7 as pinned in `uv.lock` (a transitive dependency of `ecmwf-opendata`), files under `.venv/lib/python3.11/site-packages/multiurl/`.

Change surface: `_retrieve_with_adapter_retry_policy`, between the URL construction (`client._get_urls`, the SAS step) and the `multiurl.download(...)` call. Nothing else.

## Rules

1. **One HEAD by the adapter.** When `result.urls` holds exactly one entry, the adapter takes its URL — the entry's first element if the entry is a tuple (the real client returns `(url, parts)`), else the entry itself (test fakes return plain strings); the same rule `_apply_sas_to_urls` of the client applies — and sends `client.session.head(url, verify=client.verify, timeout=self.config.request_timeout_seconds, allow_redirects=True)` — the arguments the library's own `HTTPDownloaderBase.headers()` passes, for the `http_headers` and `auth` the adapter never sets — to the URL as it will be downloaded (after the SAS step).

2. **A HEAD that raises ends the attempt.** Any exception out of the HEAD propagates unchanged out of `_retrieve_with_adapter_retry_policy`. `_download_url` already turns such an exception into `NetworkDownloadError` with the redacted message it builds for every other request of the attempt; `_download_with_retries` retries or moves on as for any network error. No second HEAD, no GET.

3. **A HEAD answered with an error status** (`response.ok` false, i.e. 400 and above — the test the library's `raise_for_status` applies) does not raise and classifies nothing: the library gets `fake_headers={}`. That is what the library's own `headers()` yields for a failed HEAD, so the transfer becomes the whole-file GET of today and the GET's status decides (404 → unavailable, 403 → forbidden, 429 / 503 → rate limited).

4. **A HEAD answered without an error status** (`response.ok` true): the library gets `fake_headers={name.lower(): value for name, value in response.headers.items()}` — exactly the mapping its own `headers()` builds — so `server_capabilities` decides as today.

5. **The response of the HEAD is closed** before the download starts.

6. **`multiurl.download` gets `fake_headers=`** in addition to today's arguments (`verify`, `session`, `maximum_retries=1`, `retry_after=0`, `timeout`). With `fake_headers` not None the library sends no HEAD (`http.py` `headers()`), also not from the downloader object `mutate()` creates, which inherits the same keyword arguments.

7. **More than one URL.** `multiurl.download` shares its keyword arguments across all URLs, and headers belong to one URL. IFS requests ask for one date, time and step and get one URL. If `result.urls` holds anything but exactly one URL, the adapter sends no HEAD and calls `download` exactly as today (no `fake_headers`).

8. **Nothing else changes**: `_get_ifs_parts_once`, the `.index` request, `_download_url`'s classification and messages, `_classify_http_error`, the `client.retrieve` branch for clients without `_get_urls`.

Must preserve: see proposal.md. Governing invariant: **an attempt on one mirror ends at the first request that does not answer; on a mirror that answers, the bytes requested and the bytes stored are the ones of today.**

Sibling surfaces: discovery's `_url_exists` (same `_download_url`: it gets the same bound, and a mirror whose HEAD is silent while its GET would answer now probes as a network error there too); `_get_ifs_parts_once`; the azure SAS step; the redaction in `_download_url` (#3537) for an error raised by the new request; test fakes that set `session = object()` and patch `multiurl.download` (`tests/test_ifs_adapter.py`: three fake clients) — they need a session whose `head` returns a response with `ok`, `headers` and `close()`, their assertions stay. On the real azure client `session.head` is the client's own SAS-adding wrapper, and the `Mirror` helper drops query strings before recording, so the SAS step is visible only in a fake-client test.

Seams under test: `_download_url` on the real path against local `Mirror` servers (`tests/test_ifs_adapter_read_timeout.py`), which records every request; `download_plan` on the real path for the listed-mirror case (`tests/test_ifs_adapter_mirror_order.py`'s real-path test shows how).

Non-goals: the cases where the HEAD answers and a later read stalls already cost one timeout and are not changed; no deadline per attempt.

## Review focus

- Any healthy path on which the number or shape of the data GETs differs from today (single range, multiple non-adjacent ranges, `Server: AmazonS3`, a server without range support).
- A status taken from the HEAD: 404 / 403 / 429 / 503 on the HEAD must not classify.
- The signed-URL redaction for an exception raised by the HEAD.
- The dependency: `fake_headers` is a constructor parameter of a transitive dependency. A test must fail if a future `multiurl` stops honouring it (a HEAD reaching the mirror from the library).
- Fakes changed in existing tests: only the session object, no assertion.
