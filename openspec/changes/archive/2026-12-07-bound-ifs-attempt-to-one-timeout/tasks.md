# Tasks

Rules 1–8 are in design.md.

Risk packs:
- Error handling / partial outputs — selected: what a failing HEAD, one answered with an error status and one answered normally lead to (2.1–2.4).
- Resource limits — selected: the bound itself, measured on the real path (2.1, 2.2, 2.7). Non-goal: no deadline per attempt; `request_timeout_seconds` and the runner limit unchanged.
- Auth / permissions / secrets — selected: the HEAD goes to the SAS-carrying URL (2.11); its error text is redacted (2.6).
- Legacy compatibility — selected: the pinned request sequences and downloader classes of the healthy paths; the fakes of existing tests (2.5, 2.8, 2.12).
- Release / dependency compatibility — selected: `fake_headers` belongs to a transitive dependency; a test fails if the library sends a HEAD of its own (2.2, 2.3). No change to `pyproject.toml` or `uv.lock`.
- Documentation — selected: two spec requirements reworded.
- Public API / CLI, Config, Schema, File IO, Concurrency — not selected: no entrypoint, knob, field or file changes; no shared state.

## 1. Implementation (implementer)

- [x] 1.1 Rules 1–7 in `_retrieve_with_adapter_retry_policy`. The docstring or a comment names #3562 and says why the adapter sends the HEAD.

## 2. Tests (implementer)

`tests/test_ifs_adapter_read_timeout.py` holds the real-path harness (`Mirror`, request log, `TIMEOUT`). Its `Mirror` answers every HEAD on a data object with 200 and `Accept-Ranges`, and answers a data GET without a `Range` header with 404. It gains three switches, all off by default so that existing tests see the same mirror: keep the HEAD silent for chosen paths; answer the HEAD with a chosen status; answer a range-less data GET with 200 and the whole object. New tests go into that file unless they need the mirror-order harness or a fake client.

New behaviour — each shown red against the unmodified adapter first:

- [x] 2.1 `.index` answers, HEAD and GET of the data object silent: `_download_url` raises `NetworkDownloadError` in less than `2.5 × TIMEOUT` (the unmodified path takes `3 ×`; the request sequence is the discriminating assertion); the mirror received exactly one HEAD and no GET for the data object. (Unmodified: about `3 × TIMEOUT`, two HEADs and one range-less GET.)
- [x] 2.2 HEAD answers, the data GET is silent, single range: one timeout; the data object received exactly one HEAD and one ranged GET. (Unmodified: two HEADs.)
- [x] 2.3 Healthy mirror, single range: exactly one HEAD on the data object, the stored bytes are the requested range. (Unmodified: two HEADs.)
- [x] 2.7 Listed mirror on the real path. Two local mirrors: `srv-a` answers the index only (HEAD and GET of data objects silent); the healthy one is routed under the source name `ecmwf`, which is always walked last, so the listed `srv-a` is asked once for every later file. `max_retries=1`, three forecast hours. Expected: all three files `downloaded` from `ecmwf`; on each later file `srv-a` received one `.index` GET, exactly one HEAD and no data GET; the injected sleeper recorded `[1.0]`. (Unmodified, per later file: one `.index` GET, two HEADs, one range-less GET.)
- [x] 2.11 The HEAD goes to the URL that will be downloaded, with a fake client (`use_sas_token=True`, `_apply_sas_to_urls` appending a marker to each URL, `_get_urls` returning one URL, `session.head` recording the URL it is called with, `multiurl.download` patched): the recorded URL equals the SAS-applied URL of `result.urls[0]`. One case with a plain-string entry and one with a `(url, parts)` tuple entry.

Must-preserve controls (green before and after):

- [x] 2.4 HEAD answered with an error status, GET healthy (the range-less GET switch on), one case each for 405, 403, 404 and 503: the file is delivered through the whole-file GET, nothing is classified from the HEAD (no cooldown entry after the 503 case, no `ForbiddenSourceError` after the 403 case), and the data object received exactly one HEAD — this one assertion is red before the change (unmodified: two HEADs, then the range-less GET); everything else in 2.4 is green before and after. HEAD answered 404 with the GET answered 404: `FileUnavailableError`, as today.
- [x] 2.5 The existing tests of `tests/test_ifs_adapter_read_timeout.py` pass with their assertions unchanged, including the ones that pin `data_gets()` and the downloader class per case (the fixture review found no existing assertion that counts HEADs; if one turns up, STOP and report it instead of editing it).
- [x] 2.12 Healthy mirror, two non-adjacent ranges with `Server: AmazonS3`: exactly one HEAD and the same GETs and downloader class as today (the unmodified adapter also sends one HEAD here, so this is a control, not a red-first test).
- [x] 2.6 Redaction: a HEAD that raises `requests.ConnectionError` whose text contains a signed URL (the fixture text `tests/test_ifs_adapter.py` already uses for the GET case) → the `NetworkDownloadError` message carries no query string, exactly as the existing GET-case test asserts for the message. (Red before the change: the unmodified adapter sends no HEAD through the fake. The `download_plan` / cycle-row half of the GET-case test is not repeated: the HEAD raises inside the same `try` of `_download_url` and goes through the same error builder.)
- [x] 2.8 Existing fakes: the fake clients in `tests/test_ifs_adapter.py` that set `session = object()` and patch `multiurl.download` get a session whose `head` returns a response with `ok` true, empty `headers` and a `close()`; their assertions stay as they are, plus one new assertion in the retry-cap test that `fake_headers` was passed. `tests/test_ifs_adapter_http_status.py`, `tests/test_ifs_adapter_mirror_order.py`, `tests/test_ifs_adapter_resume.py`, `tests/test_ifs_adapter_delivery_record.py`, `tests/test_e2e_ifs.py`, `tests/test_download_bbox_clip.py` pass; a fake there that needs the same session change gets it and is listed in the report; no assertion changes.
- [x] 2.9 More than one URL (rule 7), with a fake client whose `_get_urls` returns two URLs and a patched `multiurl.download`: no HEAD is sent and `fake_headers` is not among the arguments.
- [x] 2.10 Mutations, each shown red and reverted (sha checked): swallow a HEAD exception and continue with `fake_headers={}` (2.1 fails); pass no `fake_headers` (2.2 and 2.3 fail — the library's HEADs reach the mirror; 2.1 stays green because the adapter's own HEAD raises first); pass the headers without lower-casing (2.12 or an existing downloader-class test fails); call `raise_for_status()` on the HEAD (2.4 fails); classify from the HEAD status (2.4's 503 / 403 cases fail); send the HEAD to the URL before the SAS step (2.11 fails); unpack every entry as a tuple, or index a plain string (2.11's other case or 2.8 fails); send the HEAD when there are two URLs (2.9 fails); do not close the HEAD response (2.11 asserts that the response is closed by the time the download is called; the shared fake session records it).

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate (`scripts/governance/audit_repo_entropy.py --mode hard-gate`) failing 0; `openspec validate bound-ifs-attempt-to-one-timeout --strict --no-interactive` before archive and `openspec validate --specs --strict --no-interactive` after it.
- [x] 3.2 Local: `tests/test_ifs_adapter.py`, `tests/test_ifs_adapter_read_timeout.py`, `tests/test_ifs_adapter_http_status.py`, `tests/test_ifs_adapter_mirror_order.py`, `tests/test_ifs_adapter_resume.py`, `tests/test_ifs_adapter_delivery_record.py`, `tests/test_e2e_ifs.py`, `tests/test_download_bbox_clip.py`, `tests/test_node27_download_cycles.py`, `tests/test_orchestration_chain.py`, the scanner guards (`tests/test_status_literal_scan.py`, `tests/test_status_vocab_parity.py`, `tests/test_import_layering_guard.py`, `tests/test_role_boundary_static.py`, `tests/test_any_ratchet.py`, `tests/test_facade_name_resolution.py`, `tests/test_resolve_surface_guard.py`, `tests/test_path_canonicalization_family_guard.py`, `tests/test_retry_accounting_ast_guard.py`, `tests/test_time_helper_consolidation.py`, `tests/test_source_scoped_dispatch.py`, `tests/test_ci_shard_tests.py`, all `tests/test_entropy_audit_*.py`), green; mutations shown red.
- [ ] 3.3 node-27: the same IFS test files in a temporary worktree, green, plus the grib-marked IFS e2e; receipt on the PR.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [ ] 3.5 Deployment to node-27 needs the owner's go-ahead and is not part of this PR.
