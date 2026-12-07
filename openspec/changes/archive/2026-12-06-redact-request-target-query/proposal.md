# Redact the query of a request target that has no scheme

Issue #3537 (follow-up of #3531). Owner decision 2026-12-06: file and fix.

## Why

`packages/common/redaction.py` drops the query of a full URL and redacts the value of keys such as `signature` or `token`. A request target without scheme — `/path?a=1&sig=…`, the form urllib3 puts into `Max retries exceeded with url: /path?…` — is neither: `URL_RE` needs `scheme://` or `//`, and `sig` is not a sensitive key (adding it unanchored would also hit `design=`, `signal:`, `assigned=`). So the Azure SAS signature of the IFS mirror goes unredacted into `NetworkDownloadError` messages, `met.forecast_cycle.error_message`, discovery evidence, CLI output and the runner's tails. The token is the public anonymous one of the Planetary Computer, so this is hygiene, but the spec already says "signed URL query values MUST be redacted" (`ifs-network-probe-classification`, scenario Evidence redaction).

One place in the IFS adapter also bypasses the helper altogether: the `except Exception` branch of `download_plan` puts `str(error)` into `DownloadFileResult.error_message` (and hands `str(error)` to `_record_download_failure`).

## What changes

- `redact_text` (and so `redact_payload` for strings): in a request target without scheme whose query carries `sig` or a key the module already treats as sensitive, the query and fragment are dropped, as `_redact_url` does for a full URL. The path stays; a query without such a key stays. The step runs last, after the assignment scan, so a sensitive value that the scan redacts today is never left behind unredacted.
- `workers/data_adapters/ifs_adapter.py`: the `except Exception` branch of `download_plan` passes the error text through `_safe_text` for the per-file result (the failure record already redacts by itself).
- Spec `ifs-network-probe-classification`: one requirement added that names the scheme-less form.

## Must preserve

- Every existing assertion of `tests/test_redaction.py` and of the consumers that assert redacted output.
- Request targets whose query is information and has no sensitive key — the production-closure route-smoke paths (`/api/v1/…?source=GFS&cycle_time=…`), which pass through the helper and are read back and asserted.
- Text that merely contains `/` and `?`: a question (`is /tmp/x ready? yes`), a glob (`/data/gfs.t??z.pgrb2`, `/a/b?.txt`), `/path/only`, `a=1 b=2`, `design=x`, `signal: y`, `assigned=z` — unchanged.
- Full URLs: unchanged output (they are handled before the new step).
- The new step is one pass and adds no super-linear behaviour of its own.

## Out of scope

- Third-party loggers (`multiurl`, `ecmwf.opendata`) and tracebacks written to the stderr of a CLI run by hand: the production runner passes stderr through the helper, which this change fixes; a logging formatter for the CLI is not added.
- Text already stored in the database, logs or summaries.
- The existing quadratic behaviour of `URL_RE` on long alphanumeric runs (reported to the owner).
- `packages/common/slurm_env.py::SECRET_URL_QUERY_KEY_RE`, the frontend sanitiser, GFS / ERA5 adapters.
- The runner (`scripts/node27_download_cycles.py`): no code change, one regression test.

`design.md` carries the rule, the false-positive analysis and the review focus.

## Triage

```text
Issue type: bug
Fixture level: expanded
Upstream suggested level: expanded
Blast radius: the one redaction helper every evidence writer, API error path and runner summary uses — a too-greedy rule eats ordinary text (route-smoke paths that are read back, globs, questions) in operator evidence across the repository; a rule with a backtracking pattern turns a long error text into a CPU stall; a too-narrow rule leaves the signature in.
Selected risk packs: Auth / secrets; Legacy compatibility; Resource limits; Error handling; Schema / field names (reasons in tasks.md)
Evidence floor: tasks.md section 3
```
