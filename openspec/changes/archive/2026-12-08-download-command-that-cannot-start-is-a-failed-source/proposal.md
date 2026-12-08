# A download command that cannot be started is a failed source, not an aborted pass (#3583)

## Why

`run_source_download` (`scripts/node27_download_cycles.py`) catches only `subprocess.TimeoutExpired`. When the command cannot be started — the console script is missing (`FileNotFoundError`; `_download_command` falls back to the bare name `nhms-ifs` / `nhms-gfs` on `PATH`, and the toolchain preflight checks only `cdo`), it is not executable (`PermissionError`), or the fork fails (`OSError`) — the exception leaves `main`: the pass ends with a traceback and exit code 1, **no summary is written** (the previous pass's summary file stays and misleads), and the remaining sources of the pass are not attempted. The capability spec already says that a pass writes a bounded summary whether it succeeds or fails; this brings the implementation back to it. Found in the review of #3548.

## What changes

`scripts/node27_download_cycles.py::run_source_download`:

1. An `OSError` raised by starting the command (the `subprocess.run` call) is caught and turned into a `SourceDownloadResult`: `status="failed"`, `return_code=127` (the shell's "command not found" convention; distinct from 124 = timeout and 126 = temporary directory unavailable; the `error_code` is the discriminator, 127 is a convention), `command` = the command as built, `result={"error_code": "DOWNLOAD_COMMAND_NOT_STARTED", "reason": "<the exception's class name>"}`, `stdout_tail=""`, `stderr_tail = _bounded_text(str(error))` (bounded and redacted there; the result's `as_dict` redacts again). `reason` is an open set of exception class names (`FileNotFoundError` — also for a script whose interpreter line names a missing interpreter —, `PermissionError`, `OSError`, `BlockingIOError`, …). An `OSError` that reaches this handler after the child was started (a pipe error while collecting output; `subprocess.run` kills the child first) gets the same label — rare, and told apart by `reason` and the text; a code comment says so.
2. Nothing else changes: the per-source loop of `main` treats it as any failed source — the pass goes on to the next source, the summary is written, the pass ends `completed_with_failures` with return code 1. The temporary directory of #3548 is prepared before and emptied in the existing `finally` afterwards, as for a command that started.

## Must preserve

- `DOWNLOAD_TIMEOUT` / 124 and everything about a command that did start (parsing of its last JSON line, tails, status).
- The temporary-directory rule of #3548 (prepared before, emptied after; 126 when it cannot be prepared).
- Exceptions that are not `OSError` (a programming error) still propagate.
- The signature of `run_source_download`; the summary's fields; the wrapper; the units; the health probe.

## Consequences and residuals to state in the PR

- The unit still ends `failed` (exit code 1) on such a pass — as for any failed download; the health probe's check (A) treats that as the runner's normal retry path and (B) reports the cycle after its deadline. What changes for the operator is that the summary and the log now say why (`DOWNLOAD_COMMAND_NOT_STARTED`, the exception class and text) instead of a stale summary and a traceback.
- Deviation from the issue's fourth acceptance bullet: the real-child test hands the runner a program path that does not exist instead of removing the console script from beside the interpreter and from `PATH` (under `uv run` the real `nhms-gfs` sits beside the interpreter; the test must not be able to start a download). The bare-name-on-`PATH` branch of `_download_command` is therefore not exercised by a real child.
- Not covered (named in the issue as out of scope): a preflight for the console scripts; a non-integer `NODE27_DOWNLOAD_COMMAND_TIMEOUT_SECONDS` (a `ValueError` before the `try`, same consequence — a preflight-shaped fix, not done here).
- Goes live with the next pull of the production checkout; no unit or env change.

## Out of scope

Preflight changes; the health probe; the wrapper; the adapters.

## Triage

Fixture level: compact (the issue's suggestion). Risk packs: Error handling; Legacy compatibility (summary shape, exit codes). Not selected: Data correctness, Concurrency, Secrets (the exception text goes through the existing redaction; a test pins it), Public API.
