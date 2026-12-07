# Design

## The rule

`redact_text` today: surrogates → full URLs (`URL_RE`, query dropped by `_redact_url`) → authorization schemes → sensitive assignments. The new step is the **last** step, after the assignment scan:

- **Start.** A request target starts with `/` where the previous character is not one of `[A-Za-z0-9/._-]` (start of text counts as allowed). So the path part of `host/path` and of a relative `a/b` is not a start (what `_redact_url` returned has no `?` left, so it cannot be changed either way); `url: /p`, `'/p`, `(/p`, `=/p`, `;/p`, `\/p` are.
- **End.** The token runs to the next whitespace or one of `"'<>` — the stop set of `URL_RE`. Trailing `)`, `,`, `]` belong to the token, as they do for a full URL. A token is consumed whole: a `/` inside a token is not a new start.
- **Query.** The query starts at the first `?` of the token and runs to its end (fragment included). Parameters are separated by `?`, `&` and `;` — a later `?` separates too, so the key of a request target nested in a value (`/a?x=1,/b?sig=…`, `/login?next=/b?sig=…`) is seen. A parameter's key is the text before its first `=` (a parameter without `=` has the whole text as key).
- **Condition.** The query is dropped only when at least one key is `sig` (compared case-insensitively, whole key) or matches the module's `SENSITIVE_KEY_RE`. Otherwise the token is left exactly as it is.
- **Output.** Everything before the first `?` is kept; the rest of the token is dropped.

Why last: the assignment scan knows how to redact a sensitive key's value that starts with a quote, `<` or a space; a request-target token ends at exactly those characters. Run before the scan, the step would cut `/p?token=` off and leave the value `'abc'` behind with no key in front of it — visible where it used to be redacted. Run after it, the value is already `[redacted]` (which has no stop character), and the step then removes the whole query: `/p?token='abc'` → `/p`, `/p?password= abc` → `/p [redacted]`. For `sig`, which the assignment scan does not know, a value that starts with a stop character (`/p?sig='abc'`) stays visible after the step as it is today — the same limit the full-URL rule has; real signatures are percent-encoded and contain no such character.

Why `SENSITIVE_KEY_RE` and not `is_sensitive_key`: `is_sensitive_key` decodes escape layers and is quadratic on a long run of backslashes; a query key is not JSON-escaped, and keys hidden behind escape layers have had their values redacted by the assignment scan already. The pattern search is linear.

Why conditional and not "drop every query": the repository's own evidence carries request targets whose query is the information. `services/production_closure/readonly_db_route_smoke.py` records paths such as `/api/v1/…?source=GFS&cycle_time=…`; they pass `redact_payload` in `readonly_db_validation.py` and `readonly_db_merge.py`, `tests/test_readonly_db_discovery_and_lane_statuses.py` asserts `"source=GFS" in latest["path"]`, and `readonly_db_merge.py::_source_from_route_path` reads the source back out of the path. None of their keys (`source`, `cycle_time`, `run_id`, `model_id`, `job_id`, `basin_id`, `limit`, `active`) is sensitive.

Why drop the whole query once one key is sensitive, and not only that value: the neighbours of a signature (`se`, `sp`, `sv`, `st`, `skoid`, …) describe the same grant, and the full-URL rule drops them too.

Why `sig` by whole-key comparison here and not in `SENSITIVE_KEY_RE`: that pattern is searched unanchored, so `sig` there would also hit `design=`, `signal:`, `assigned=` everywhere (the `token` / `cycle_token` trap recorded in `openspec/specs/canonical-precip-copyback/spec.md`).

Change of output that is intended: a scheme-less `/x?X-Amz-Signature=abc&part=1` used to keep the keys with one redacted value and now loses its whole query. No test asserts that form (the implementer's trace found none).

## Implementation shape

One pass over the text for this step: find a start, find the token end, look for the first `?`, inspect the keys, emit, continue after the token. No pattern with nested or overlapping quantifiers; each character is looked at a bounded number of times by this step. Test 2.5 bounds the step's own time on inputs with many starts and on a long backslash run.

The statement is about the new step only. `URL_RE` itself is quadratic on a long alphanumeric run (`redact_text("/?" + "a" * 200000)` takes about a minute and a half today) — an existing property of the module, outside this change, reported to the owner; the tests here avoid long alphanumeric runs for that reason.

## Where unredacted text is written by the IFS adapter

- `_record_download_failure` redacts by itself (`redact_payload` on the message before `update_forecast_cycle`), so the failure record is covered once the helper is fixed.
- The adapter-error branch of `download_plan` and the messages built in `_download_url` / `_download_with_retries` go through `_safe_text`.
- One place is raw: the `except Exception` branch of `download_plan` puts `str(error)` into `DownloadFileResult.error_message`. That is task 1.2.
- Three messages built from local IO errors (`{error}` of an object-store or manifest failure) are raw too; they carry no upstream URL and stay as they are.

The runner (`scripts/node27_download_cycles.py`) passes `stdout_tail` / `stderr_tail`, the parsed result and its summary through the helper; it needs a test, not a change.

## Review focus

- Any evidence, log or API message in the repository of the form `/…?key=…` whose query must stay: is a key of it `sig` or matched by `SENSITIVE_KEY_RE` (then it would now lose its query)? The implementer lists every such literal that reaches a redaction call.
- Is the step unable to touch what `_redact_url` returned?
- Time of the step on inputs with many starts.
- Does `redact_payload` reach the new step for nested strings the same way it reaches the URL step?
