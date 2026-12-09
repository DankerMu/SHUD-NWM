# The predecessor emitter does not emit a predecessor the state decision blocks (#3620)

## Why

The §8.6 predecessor backfill emitter (`services/orchestrator/scheduler_backfill_predecessor.py`) emits the predecessor of a cycle that is held for its missing exact predecessor checkpoint. Before emitting it checks lineage, duplicates within the pass, an active pipeline, the predecessor's raw manifest and the predecessor's own strict gate. It never asks for the predecessor's **state decision** — the decision the main candidate loop takes first for every candidate — so a predecessor that the main loop would block is emitted anyway.

Measured on master (`tests/test_scheduler_same_source_strict_after_permanent_failure.py`: `test_m2b_with_its_raw_manifest_present_…`, `test_m3_…`, `test_m5_…`), one source, cycle grid 0/12, the 00Z convert `permanently_failed`:

1. While 00Z is in the scheduler's window the main loop blocks its members with `permanent_failure_guard` (as designed).
2. Once 00Z has left the window and 12Z is the selected cycle, the emitter emits 00Z **every pass** under a new run id `…_full_cohort_<digest>`. The first such pass submits one new convert: a permanently failed convert is re-run with no operator action. It fails again.
3. Every later pass resumes that failed row without submission; the cycle's journal grows by two events per pass; the pass evidence still reports submissions (the counting rule has its own issue).
4. The failed cycle has no blocked row: the no-progress tracker and the stall probe name only 12Z, and `list-operator-actions` lists nothing — the operator listing is empty while the source is held.

## What changes

1. **The emitter asks for the predecessor's state decision.** `emit_predecessor_candidates` gains one optional collaborator, `predecessor_state_decision(candidate) -> decision | None`, wired by `build_candidates` from the same state provider and state decider the main loop uses for a candidate (same call, same arguments). Not wired (`None`), or no state provider available → today's behaviour, unchanged.
2. **Where.** After the predecessor candidate is built and its strict gate has passed — the point at which it would be admitted. Everything before stays as it is and keeps its precedence: lineage scope-out, duplicate, unknown model, active pipeline, raw manifest, construction failure, strict gate. So a predecessor whose raw manifest is absent is still `skipped` / `predecessor_raw_manifest_not_ready`, and one whose strict gate is not ready is still blocked with the gate's reason.
3. **A `blocked` decision is not emitted.** When the decision's action is `blocked` (the permanent-failure guard, a cancelled row that needs a manual retry, the retry limit, a policy block, unprovable cohort membership, a missing upstream artifact, an identity mismatch — whatever the decider blocks), the predecessor is appended to the pass's blocked candidates through the same builder the main loop's blocked gate uses, with the decision's reason and evidence, plus the `predecessor_backfill_marker` the emitter already puts on its gate-blocked rows. The emission record is `status: "blocked"`, `reason: <the decision's reason>`, with a new key `blocked_by: "state_decision"`. `blocked_by` exists because the runbook reads a `status=blocked` record as "the predecessor's own gate ran and blocked with its typed reason" and takes that as self-heal evidence; a decision-blocked record is not that. `missing_upstream_artifact` and identity-mismatch blocks are held back too although `list-operator-actions` does not list them — accepted: it is the same in the window.
4. **A manual-retry decision is not emitted either.** When the decision is `retry` / `manual_retry_requested`, the predecessor is not emitted: record `skipped` / `predecessor_manual_retry_not_emittable` (not transient, so the successor's `predecessor_emission_blocked` is true). Carrying a manual retry through the emitter is #3612's design. Reason for deciding it here: once rule 3 stops the automatic dispatch, a marker placed after the window would make the emitter dispatch a stage-less candidate without the retry attempt — one real convert under a new `…_full_cohort_…` run; if that fails, a second marker lands on a run whose failed row is only resumed (no submission), and either the marker is silently superseded or the emitter re-emits every pass: the loop this issue removes would be back. Every other decision whose action is not `blocked` is emitted as today — no decision, an automatic retry, a skip, a terminal decision whose state-index entry has not landed yet. The emitted candidate is unchanged (it carries no decision evidence): making the emitter follow the main loop for those decisions (a terminal predecessor resumed at `state_save_qc`, an automatic retry carried with its evidence) needs the whole per-candidate body of the main loop and belongs to #3612's decision.
5. **The decision read fails closed.** If the collaborator raises, the predecessor is not emitted: record `skipped` / `predecessor_state_decision_failed` — not a transient reason, so the successor row's `predecessor_emission_blocked` is set.
6. **The successor row's flag is otherwise unchanged.** A `blocked` record never sets `predecessor_emission_blocked` (today's rule for gate-blocked predecessors); the operator signal for the failed predecessor is its own blocked row.

## Consequences (to be pinned by the measurement tests)

- The loop is gone: no new run for the failed predecessor, no convert submission, no journal growth per pass; such a pass submits nothing.
- The failed predecessor is a blocked candidate row again after it left the window: the tracker counts `blocked:permanent_failure_guard` for it, the stall probe's verdict for those passes is `submission_stalled` naming it, and `list-operator-actions` lists its `permanent_failure` rows.
- Measured during implementation: this holds while the failed cycle's immediate successor is the selected cycle. One rotation later nothing looks at the failed cycle any more (the emitter emits only the predecessor of a held cycle, and that predecessor is then blocked by its own strict gate), so the listing is empty again while the source is still held. Not changed here; it goes to #3612 with the rest of the after-window behaviour.
- A manual-retry marker placed after the window: the predecessor is not dispatched; the record is `skipped` / `predecessor_manual_retry_not_emittable` and the successor row's `predecessor_emission_blocked` is true. As on master, only the published state-index entry releases the successor. The exit after the window is #3612's design.

## Must preserve

- Every existing emitter test passes unedited (the collaborator is optional; direct callers pass keywords only).
- The predecessor's own gates and their precedence, the cap, the `max_candidates` projection, the emission summary on the successor row, `TRANSIENT_PREDECESSOR_SKIP_REASONS` (no reason added to it).
- The normal lag case (a finished predecessor whose state entry has not landed): emitted as today.
- In-window behaviour: the main loop decides in-window cycles; the emitter's duplicate check keeps it from touching them.

## Out of scope

- The submit over-count for resumed rows (own issue).
- A manual retry carried by the emitter as the failed run's `_retry_<n>` successor; what releases the same source after the window (#3612).
- A predecessor whose failure is still automatically retryable (`retry_failed_candidate`): emitted as today, i.e. resumed without submission — pre-existing, goes to #3612 with the rest of the non-blocked decisions.
- The manual-retry exit on warm cycles in the window (#3619).

## Deviations from the issue's acceptance

- An ADDED requirement, not a MODIFIED one: "Predecessor-aware backfill selection" is not contradicted, it lacked the predecessor's own state.
- The submit-count criteria moved to #3623.
- The `test_m4a_…` after-window tests flip although the issue does not list them; one of their parametrisations (the marker placed on the emitted run) can no longer be built, because that run no longer exists, and is removed.

## Risk

`db-free`, `compute`; the emitter's admission path. Fixture level **standard** with two review seats (correctness / integration; tests / spec). The dangerous direction is a predecessor wrongly held back (a cycle that would have self-healed is now blocked): bounded by rule 3 using the decider's own `blocked` and rule 4 holding back only the manual-retry request and leaving every other decision alone. Cost: one state read per would-be-admitted predecessor, at most the emission cap per pass.
