# The stall probe names the stuck cycles (#3574)

## Why

When the compute lane stops making progress the stall probe (`scripts/node22_scheduler_stall_health.py`) fails with `submission_stalled` or `no_progress_circuit_open`, and the unit-failure alert mails the unit's last 30 journal lines. The probe's only line there is the verdict line: verdict, units, runbook anchor. It names no cycle, no candidate and no reason — the operator has to open the receipt or the pass evidence on the compute control host to learn which cycle is stuck (#3574: a permanently failed convert job; with the member attribution of `attribute-cohort-convert-failure-to-members` about 130 candidates of one cycle are blocked, and the mail still would not say which cycle).

Everything needed is already in memory when the verdict is printed: the no-progress tracker's entries (subject id, reason, consecutive passes) and the frontier pass's cycle keys.

## What changes

`scripts/node22_scheduler_stall_health.py`, `main` only prints more; grading, receipt, exit code and `--json` output are untouched.

1. **When.** Only for the verdicts `submission_stalled` and `no_progress_circuit_open`. The lines go to standard error **before** the verdict line (no evidence-error line can co-occur with these verdicts: `grade` step 1 returns `probe_failed` on any evidence error); the verdict line stays the probe's last line (apart from the existing receipt-failure line).
2. **Which subjects.** The tracker entries the existing partition (`partition_tracker_entries`, same suppressed reasons, same frontier bypass) calls open:
   - `no_progress_circuit_open`: threshold = the configured circuit threshold — exactly the entries that made the verdict;
   - `submission_stalled`: threshold = 1 — every unsuppressed tracker entry (and a suppressed one on the frontier), because that verdict fires on pass counts or time before any entry reaches the circuit threshold.
3. **Grouping.** One line per (cycle, reason):
   The cycle is read from the id's form, whatever the entry's `subject_kind`; the forms are tried in this order:
   - candidate form: an id matching `^([^:]+):(\d{4})-(\d{2})-(\d{2})T(\d{2}):\d{2}:\d{2}(Z|\+00:00):([^:]+)(:|$)` gives `<group 1 lower-cased>_<YYYYMMDDHH>`; its example token is group 7, the model. The scheduler writes the time with `Z` (`services/orchestrator/scheduler_state_common.py::_format_utc`; id built at `scheduler_candidate_manifest.py:106` and, with the suffix `:canonical_readiness`, at `scheduler_adapters.py:149`); `+00:00` is accepted as well;
   - job form: the first place in the id where one underscore-free segment `<name>` is immediately followed by `_` and exactly ten digits, with the start of the id or an underscore before `<name>` and an underscore or the end of the id after the digits (the form `cycle_key` writes, e.g. `job_cycle_ifs_2026091100_convert_…`), gives `<name lower-cased>_<10 digits>`; its example token is the whole id;
   - neither: cycle `unknown`, example token = the whole id.
4. **Line.** `<program>: stuck cycle=<cycle> reason=<reason> subjects=<count> passes=<min>..<max> e.g. <example>, <example>, <example>` — `count` is the number of entries in the group; `min` / `max` their `consecutive_passes`, always printed as `<min>..<max>` (`3..3` when equal); the examples are the three smallest **distinct** tokens of the group (compared by code point, after the replacement and cut of rule 6). Groups are keyed on the **printed** cycle and reason (after rule 6), so two raw reasons that print the same are one group.
5. **Order and bounds.** Groups ordered by the cycle's ten digits ascending (the earliest cycle is the one a backfill waits for), then the cycle's name, then the reason, each compared by code point; `unknown` last (its groups ordered by reason). The digits and the name used for ordering are those parsed from the id (not the cut text); the patterns use ASCII digits (`[0-9]`). At most **six** group lines; if there are more groups, one more line: `<program>: stuck not listed: groups=<n> subjects=<m>` — `n` = the number of groups after the sixth in that order, `m` = the sum of their counts (tracker entries). If no group line was printed at all (tracker absent, empty or everything suppressed) and the frontier names cycles — `frontier_cycle_keys(records, window=config.streak_window)`, the call `grade` makes — one line `<program>: stuck frontier_cycles=<key>,<key>,…` with at most six keys ascending (code point; each key under rule 6) and `,+<n>` for the rest; with no frontier cycle either, nothing is added. When a group line exists the frontier line is not printed. The frontier line is bounded like a group line: keys are appended whole while the line stays within 256 characters, and the keys not printed are counted in `,+<n>`. So the probe adds at most seven lines; with the verdict line and systemd's own lines that stays well inside the mail's 30.
6. **Text safety.** Subject ids and reasons come from files. In every printed field each character outside printable ASCII `0x21`–`0x7E` is replaced by `?` (no space, no newline, no control character can enter a line — a subject id cannot fake a verdict line); each example token, the cycle and the reason are cut to 64 characters (replacement is one character for one, so the order of replacing and cutting does not matter). The line is bounded by the script's existing 256-character signal bound without cutting a token: examples are tried in ascending order and appended whole while the line stays within 256 characters; the first one that does not fit ends the list (no later, shorter example is tried). Examples are joined by `, `; the examples part is ` e.g. <ex1>[, <ex2>[, <ex3>]]`, and when not even the first fits it is omitted and the line ends at `passes=<min>..<max>` with no trailing space; a line still longer than 256 without examples is cut at 256. Some scheduler reasons contain spaces; they print with `?`.
7. No new read, no new import (the script stays stdlib-only), no new configuration.

## Settled in implementation (each pinned by a test)

- Two raw cycles that print as one (rule 6: a replaced character or the 64-character cut) are one group, ordered by the earliest of their parsed cycles.
- The frontier line's `,+<n>` suffix counts towards the 256 characters.
- In the job form `<name>` is not empty: `job__2026091100` is cycle `unknown`.
- The frontier line's keys are ordered in their printed form and are not de-duplicated after printing.
- "No new import" is taken literally: the forms are parsed without `re`; the tests compare the parser with the pattern of rule 3 case by case.
- A candidate id without a model field (`<source>:<time>Z`, a form the scheduler does not write) is not candidate-form: cycle `unknown`.

## Must preserve

- Verdict, exit code, receipt content and schema, `--json` stdout, the verdict line's text — byte-identical for every verdict.
- For every other verdict (and `ok`) standard error is byte-identical to today.
- The probe stays read-only and database-free; it sends nothing itself.

## Residuals to state in the PR

- The lines name what the tracker holds. A stall the tracker does not see (for example candidates re-dispatched every pass and never blocked — the pre-attribution shape of #3574) gets only the frontier line.
- `submission_stalled` lists entries from one pass on (threshold 1): a subject blocked for the first time in the newest pass is listed beside the long-blocked ones; `passes=` tells them apart. Candidate entries leave the tracker when the candidate is no longer blocked; job (reconcile) entries are kept frozen while the restart reconcile has not completed (`services/orchestrator/scheduler_no_progress.py` ~:258-260), so that listing can include a frozen job entry — the tracker row the probe reads has no last-pass field to tell.
- The receipt's `open` list is not the same set: it uses the circuit threshold and is cut to 20 rows (`open_truncated`). Under `submission_stalled` the stuck lines can name subjects the receipt's `open` does not.
- Tests pinned in #3594 that the mail names no subject (`tests/test_scheduler_permanent_convert_failure.py`, the b1 cases) are rewritten: that is the behaviour this change reverses.
- Candidate-form subject ids never match the frontier bypass of the existing partition (`subject_on_frontier` matches `<source>_<YYYYMMDDHH>` between underscores; pinned by test i8), so a suppressed candidate entry is never listed, whatever its cycle. That is the intended rule (#3596: the bypass is for job subjects; the spec sentence is narrowed there), not changed here.
- A job id of a source whose name contains an underscore is labelled by the name's last segment (`job_cycle_ecmwf_aifs_2026092412_…` → `cycle=aifs_2026092412`): the job-form rule takes one underscore-free name. Production's sources (`gfs`, `ifs`) have none; the candidate form carries the whole source name.
- The mail reaches the operator only after w3 runs this code: deployment needs its own go-ahead.

## Out of scope

The unit-failure alert script and its 30-line bound; the receipt; `services/orchestrator/**`; the tracker's content; `scripts/node27_*`.

## Triage

Fixture level: compact. Risk packs: Observability / alert text (bounded, injection-safe); Legacy compatibility (journal consumers, existing substring tests). Not selected: Data correctness, Concurrency. Secrets: the lines print only what the receipt and the scheduler's own log line already carry (`subject_id`, `reason`); that no reason string carries a path, URL or environment value is not proven here — the 64-character cut and the character replacement bound what could ride along.
Suggested fixture level: compact. Minimal mergeable slice: atomic.
