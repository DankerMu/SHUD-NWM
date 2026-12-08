# The stall probe's frontier bypass is for job subjects (#3596)

## Why

`scheduler-stall-alerting` says a no-progress tracker entry with a suppressed reason stays suppressed only when its source and cycle are absent from the newest non-neutral pass; an entry on the frontier is graded as if unsuppressed. The code (`scripts/node22_scheduler_stall_health.py::subject_on_frontier`) reads the cycle only from job ids (`…_<source>_<YYYYMMDDHH>_…`); a candidate subject's id (`<source>:<UTC time ending in Z>:<model>:<scenario>`) never matches, so a candidate entry with a suppressed reason stays suppressed whatever its cycle. The runbook describes the code (`docs/runbooks/production-ops/stuck-detection.md` §6.2.4: the `<source>_<YYYYMMDDHH>` in the `subject_id`); the requirement's sentence is wider than both. The function's docstring and test i8 call the candidate case deliberate, but with an id (`gfs:2026-09-25T00:00:00+00:00`) in a form the scheduler does not write.

The first decision on #3596 was to make the code follow the requirement. Fixture review of that change found what it would do: the tracker keeps a candidate entry only while the candidate is blocked in a pass (`services/orchestrator/scheduler_no_progress.py` ~:159) and drops it when it is absent from a pass whose source is present (~:247), and the frontier keys are built from the same pass lists (`pass_cycle_keys`, probe ~:1109-1134). A candidate entry that exists is therefore, almost always, on the frontier, whatever the age of its cycle (the exceptions: no non-neutral pass in the window, or a tracker out of step with the frontier pass) — the bypass would make a suppressed `blocked:*` reason practically a no-op for candidates. The bypass exists for entries the lane has left behind next to entries of the cycle in work (#2662: reconcile job entries); a candidate entry is never left behind.

Owner decision (2026-12-08, replacing the first): the spec follows the code. The bypass is for job subjects; a suppressed reason mutes candidate subjects for the circuit verdict, as it does today.

## What changes

1. **Spec.** The requirement "Suppression does not apply to the current frontier" is rewritten to the rule the code applies (`subject_on_frontier`: the id is lower-cased and padded with `_`, and is on the frontier when any frontier key — itself lower-cased, source included — appears between the padding, so a key at the start or end of the id counts and a multi-underscore source such as `ecmwf_aifs` is matched whole); an entry whose id holds no frontier key — every candidate subject — stays suppressed while its reason is on the suppression list. One sentence says why.
2. **`scripts/node22_scheduler_stall_health.py`** — no behaviour change. `subject_on_frontier`'s docstring names a real candidate id (`gfs:2026-09-23T00:00:00Z:<model>:<scenario>`) and says why the candidate form is not read (the reason above, in two sentences). The comment above `DEFAULT_SUPPRESSED_REASONS` gets one sentence: suppressing a `blocked:*` reason mutes those candidates for the circuit verdict whatever their cycle.
3. **Tests** (`tests/test_node22_scheduler_stall_health.py`): i8's fake row is replaced by rows in forms the scheduler writes, all `False`; one id built by the scheduler's own code; one end-to-end pin that a suppressed candidate entry at the circuit threshold whose cycle is on the frontier stays in `suppressed[]` with verdict `ok`.
4. **Runbook** `docs/runbooks/production-ops/stuck-detection.md` §6.2.4 (~:758-772) and the mention at ~:626: say in so many words that candidate entries (`subject_kind` candidate, ids of the `<source>:<time>:<model>:<scenario>` form) are not covered by the bypass, and what that means for an operator who adds a `blocked:*` reason to `NHMS_SCHEDULER_STALL_SUPPRESSED_REASONS`: those candidates no longer open the circuit verdict, including the ones of the cycle in work; `submission_stalled` is not subject to suppression, but it fires only when the lane submits nothing for its pass-count or time threshold — while other cycles' work is still being submitted, NO verdict reports the muted candidates.

## Must preserve

- Every verdict, receipt, exit code and stderr line of the probe: byte-identical (no executable line changes).
- Every existing test of the file passes unedited except the one fake i8 row.
- The probe stays stdlib-only.

## Consequences and residuals to state in the PR

- Nothing changes in production: the compute control host runs the checked-in default list (`ambiguous_fallback_match:comment_accounting_unproven`, a job reason; read on 2026-12-08 — the key appears in no unit, drop-in or env file there).
- The suppression list stays a way to mute a known structural block of candidates for `no_progress_circuit_open` — and so can mute a real stall of those candidates for that verdict. That is the operator's explicit choice. `submission_stalled` (by pass count or by time) cannot be suppressed, but it is a backstop only for a lane that has stopped submitting altogether: a pass that submits anything is a progress pass and resets it. A cycle whose candidates sit in a suppressed `blocked:*` reason while the lane keeps submitting other cycles' work — the shape #3574 had — is reported by neither verdict. The runbook says so in these words.
- The `stall-probe-names-stuck-cycles` change lists what the partition calls open; a suppressed candidate entry is not listed (unchanged by this change).
- No deployment is needed for the behaviour (there is none); the docstring reaches the compute host with whatever deployment comes next.
- "Bounded by … the ends of the id" is what `subject_on_frontier` does, but no i8 row has a key at an end of the id (real ids never have one there). The docstring says "only" / "every" where the requirement says "almost always" / "practically every".

## Out of scope

Reading the cycle from candidate ids in the partition (rejected above); the summary lines; the scheduler and its tracker; which reasons are suppressed by default.

## Triage

Fixture level: compact. Risk packs: Alerting semantics (the spec sentence an operator relies on); Legacy compatibility (i8's pinned row). Not selected: Data correctness, Concurrency, Secrets.
Suggested fixture level: compact. Minimal mergeable slice: atomic. No dependency on `stall-probe-names-stuck-cycles` (both touch the probe file and its test file: implement one after the other).
