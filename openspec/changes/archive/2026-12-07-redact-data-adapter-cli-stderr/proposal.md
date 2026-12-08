# The data-adapter download commands redact what they write to stderr (#3547)

## Why

`nhms-gfs` / `nhms-ifs` / `nhms-era5` (`workers/data_adapters/cli.py`) configure no logging and have no top-level exception handler. A WARNING or ERROR record therefore leaves through Python's last-resort handler, unformatted and unredacted, with the whole exception chain. For the Azure mirror the chained `requests` exception carries the signed URL (`…?sv=…&sig=…`): the adapters' `exc_info=True` records (discovery, download), `multiurl`'s own records (`URL %s: %s`, `Server for %s does not support byte ranges…`, `Recovering from connection error [%s]…`) and an uncaught traceback all print it as it is.

The production runner is not affected — it captures the child's stderr and redacts the tail before logging it. A person running the command in a terminal, and the diagnostic lane that inherits stderr (`scripts/run_qhh_continuous.py`), see the token. #3537 left this as a stated limitation; this change closes it.

## What changes

`workers/data_adapters/cli.py` only:

1. **A redacting formatter.** `format(record)` returns `redact_text(<the standard formatter's whole result>)` — message, exception text (with its `__cause__` / `__context__` chain) and stack text in one pass. The format is `%(message)s`, the shape the last-resort handler prints today.
2. **A stderr handler** at level WARNING (what the last-resort handler shows today) that resolves `sys.stderr` when it writes, not when it is built. Its `handleError` is overridden: the standard one prints the record's raw message and arguments when formatting or writing fails; ours writes one fixed line without them.
3. **Installed for the duration of a command, by the three public entries** (`main`, `era5_main`, `ifs_main` — the one place that covers the click and the argparse variants): put on the root logger if no handler of that class is there, and removed again on the way out by the call that put it there, however the command ends. The root logger's level and other handlers are not touched.
4. **A top-level `except Exception`** in the same place: one ERROR record with the traceback through that handler, return 1. `SystemExit` and `KeyboardInterrupt` pass through untouched (the existing exit paths and click's own handling are unchanged).
5. **The five existing `print(…, file=sys.stderr)` lines** pass their text through `redact_text` (their `error_message` part comes from adapter results; the lines existing tests pin are not changed by it — a message that quotes a full URL loses that URL's query, as it does in the runner's log).

Not changed: stdout (the runner parses its last JSON line), exit codes, the adapters' `raise … from` chains (kept for diagnosis), `packages/common/redaction.py`, the runner and its wrappers.

## Must preserve

- Exit codes: 0 on success, 1 on a download failure or an unhandled error (the interpreter's code today), 2 for usage errors (click / argparse).
- stdout byte for byte, including "nothing more on an unhandled error".
- The traceback stays readable: exception class names and the "direct cause" chain are still printed.
- Visibility: through this handler WARNING and above reach stderr, INFO and DEBUG do not (also from a logger whose own level is lower); a record that reaches stderr only through the root logger is printed once.
- The root logger's handlers and level are, after an entry returns or raises (a successful click command ends in `SystemExit(0)`), what they were before — other code and tests in the same process see the root configuration they had.
- Existing tests pass unedited, in particular the stderr assertions of `tests/test_ifs_adapter.py` (`_download_ifs` messages; `ifs_main` under `pytest.raises(SystemExit)` with exactly one stdout line) and `tests/test_gfs_adapter.py` (`Download failed for gfs…`, empty stdout).

## Consequences and residuals to state in the PR

- A terminal now shows what the runner's log already shows: URLs in log lines and tracebacks lose their query string and fragment (all of it, not only the signature — that is `redact_text`'s rule); punctuation glued to the end of a URL goes with it (`URL <url>: <body>` prints as `URL <url-without-query> <body>`); a traceback's source line that looks like a secret assignment (`token = …`) is rewritten too.
- Records of libraries that carry only a null handler (urllib3, boto3, botocore) were invisible and are now printed at WARNING and above, redacted.
- Not covered, by construction: text that does not go through `logging` or the five prints — Python `warnings`, click's own usage errors and the message of `SystemExit(<text>)` (neither holds a URL), a library that writes to stderr directly (the progress bar of #3565 was that case and is silenced there), a logger that does not propagate to root, a record logged by a background thread after the command has taken its handler off again (the ERA5 backends run their retrieval in a daemon thread that can outlive a timeout; the GCS backend reads public data and the CDS client prints through its own handler anyway), and **a library that puts its own stream handler on its own logger**: `cdsapi` and the `ecmwf.datastores` legacy client do, so with the CDS backend of `nhms-era5` (not the default backend; dormant in production) their WARNING records are printed twice — once raw by the library's handler, once redacted by ours. That raw line exists today; it belongs with #3569 (the CDS client's own output). A token written as a bare `name?…&sig=…` (no scheme, no leading `/`) is not recognised by `redact_text` (pinned by its tests); `requests` and `multiurl` do not write URLs that way.
- Cost: `redact_text` is quadratic on a very long run of URL-ish characters (#3556, queued); a traceback of a few KB costs milliseconds. A huge response body in a `multiurl` record could take seconds until #3556 lands.
- The runner keeps only a bounded tail of stderr; a longer traceback can push out the last `Download failed …` line. Unchanged by this PR and out of scope (the issue says so).

## Out of scope

Adapters, redaction rules, runner, wrappers; cleaning output already written; DEBUG / INFO visibility; a process-wide logging configuration for other workers.

## Triage

Fixture level: compact (the issue's suggestion). Risk packs: Secrets / redaction; Error handling; Legacy compatibility (exit codes, stdout, logging state of the process). Not selected: Data correctness, Concurrency, Config, Public API.
