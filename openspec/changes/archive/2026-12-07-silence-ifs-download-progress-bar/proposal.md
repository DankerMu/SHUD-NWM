# The IFS download writes no progress bar to stderr

Issue #3565 (found while verifying a review observation of #3562). `multiurl`'s default progress bar is a `tqdm` bar written to stderr whether or not it is a terminal; its description is the basename of the URL, and for the azure mirror the URL carries the SAS query. The line starts with the file name, so the runner's redaction (`packages/common/redaction.py`: URLs with a scheme or `//`, request targets starting with `/`) does not recognise it. A successful download is enough; no error is needed.

Confirmed on node-27 on 2026-12-07 (read-only, counts only): 1 line containing `sig=` in `download-ifs.log`, 29 in the older `download.log`, 0 in the three summary files.

## What changes

- `workers/data_adapters/ifs_adapter.py`, `_retrieve_with_adapter_retry_policy`: `multiurl.download(...)` is called with `progress_bar=_SilentProgressBar`, a module-private class with the interface of `multiurl.base.NoBar` (constructor taking anything, context manager, `update`, `close`) that writes nothing. The keyword is passed on both shapes of the call (one URL, several URLs), but only the one-URL shape — the only one production reaches: one data URL per date / time / step (`ecmwf/opendata/client.py:275-298`) — becomes silent: for several URLs the library wraps the downloaders in an outer `MultiDownloader` built without the keyword arguments (`multiurl/downloader.py:104-108`), whose default bar writes one line described `<multiple>`, with no URL in it.
- Spec `ifs-data-adapter`: one ADDED requirement. (Deviation from the issue text, which expected no spec change: the behaviour "nothing is written to stderr during a transfer" is stated nowhere, and the next person to touch the call needs it stated.)

## Rules

1. Every `multiurl.download` call of the adapter passes `progress_bar=_SilentProgressBar`. The class is defined in `ifs_adapter.py`; `multiurl.base.NoBar` is not imported (a private name of a transitive dependency).
2. Nothing else changes: the headers handed on by #3562, `maximum_retries`, `retry_after`, `timeout`, the request sequence, the bytes written, stdout, the exceptions.
3. No change to `packages/common/redaction.py`, the runner, the CLI, logging.

## Must preserve

- Every existing test of `tests/test_ifs_adapter.py`, `tests/test_ifs_adapter_read_timeout.py`, `tests/test_ifs_adapter_mirror_order.py`, `tests/test_ifs_adapter_http_status.py`, `tests/test_ifs_adapter_resume.py`, `tests/test_ifs_adapter_delivery_record.py` with its assertions unchanged (the fakes that patch `multiurl.download` take keyword arguments by name; if one compares the whole keyword mapping, STOP and report).
- The request sequences pinned by #3562 (one HEAD per attempt) and the downloader classes pinned by #3531.

## Out of scope

- The `exc_info` tracebacks and a redacting formatter (#3547); the library's own `LOG.error("URL %s: %s", …)` on a non-404 GET (`multiurl/http.py:245`, `multipart.py:49`), which reaches stderr through the last-resort handler with the full URL — it starts with a scheme, so the runner's redaction removes it, and the direct-CLI case is #3547's; the first-4096-characters rule of `stderr_tail`; the matching rules of the redaction library; the library's `LOG.warning("Server for %s does not support byte ranges")` (`multiurl/http.py:378-383`, same class as the previous item); GFS (unsigned URLs); ERA5 (`cdsapi` draws the same default bar for its own download URL — whether that URL carries a signed query is not checked here; reported separately); the lines already in the node-27 logs (owner decision 2026-12-07: cleaned by the operator session after this fix is deployed — not part of this PR).

## Triage

```text
Issue type: bugfix (credential-shaped value in process output)
Fixture level: compact
Upstream suggested level: compact (agree)
Blast radius: a download breaks because the silent bar lacks a method the library calls; the keyword is dropped from the call later and nothing notices.
Selected risk packs: Auth / secrets; Release / dependency compatibility; Legacy compatibility (reasons in tasks.md)
Evidence floor: tasks.md section 3
```
