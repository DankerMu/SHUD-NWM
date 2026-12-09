## ADDED Requirements

### Requirement: The backfill leg SHALL run only the earliest selected cycle time across sources, and a cycle held only by the permanent-failure guard SHALL NOT hold the other sources

On the backfill leg each source selects at most one cycle, its oldest available incomplete cycle. Across sources the scheduler SHALL keep selected the cycles at or before the **anchor** and SHALL record every selected cycle after the anchor as deferred with reason `backfill_deferred_waiting_for_global_prior_cycle`.

A selected cycle is **guard-held** when its completion scope holds at least one model and, for every model in that scope, the candidate state decision — computed with the state provider and the decision function candidate construction uses — is `blocked` with reason `permanent_failure_guard` — the reason the permanent-failure rung gives to a row with status `permanently_failed`, whatever its error code, and to a row still `failed` whose failure is not retryable, unless that row is `policy_blocked` or `retry_limit_exhausted` (named below); an earlier rung of the decision may answer first. What is compared is that state decision, not the reason a candidate is finally listed under. Any other outcome for any model makes the cycle not guard-held: no state provider, no decision, a retry, a requested manual retry, a dispatch, a terminal success, `retry_limit_exhausted` (a row still `failed` with a transient error code at its retry limit) or `policy_blocked`, a cancelled row that requires a manual retry, an unprovable cohort membership, an identity mismatch.

A selected cycle time **passes the turn on** when a later selected cycle exists and every selected cycle at that time is guard-held. The anchor SHALL be the earliest selected cycle time that does not pass the turn on. The scheduler SHALL NOT evaluate the guard-held condition for the newest selected cycle time.

A cycle that passed the turn on SHALL stay selected: its candidates are built and listed in `blocked_candidates` as they are when it is the anchor. The condition SHALL be recomputed in every pass from the journal state; nothing SHALL be persisted for it.

The selection within one source SHALL NOT change: a later cycle of the guard-held cycle's own source stays deferred with reason `backfill_deferred_waiting_for_prior_cycle`, because it needs that cycle's state as its warm-start predecessor.

For each cycle that passed the turn on the pass evidence's `source_cycles` SHALL hold one entry of type `backfill_global_deferral_lifted` naming the source, the cycle id and the cycle time, with reason `permanent_failure_global_deferral_lifted` and the number of models in scope; the entry SHALL carry neither `status` nor `selection_status`. On a pass that ran the backfill leg `backfill.global_deferral_lifted_count` SHALL equal the number of those entries, `0` included, in the pass evidence as assembled; the size-fallback artifact carries neither the entries nor `backfill`. A pass that ran the legacy leg SHALL NOT carry the count.

#### Scenario: A guard-held cycle does not hold the other source

- **GIVEN** backfill is on, source A's selected cycle is earlier than source B's selected cycle, and every in-scope model of A's cycle is blocked by the permanent-failure guard
- **WHEN** a pass runs
- **THEN** B's cycle is selected and its candidates are dispatched in that pass
- **AND** A's cycle is selected and every one of its candidates is listed in `blocked_candidates`
- **AND** `source_cycles` holds one `backfill_global_deferral_lifted` entry naming A's cycle and `backfill.global_deferral_lifted_count` is `1`
- **AND** no entry defers B's cycle with `backfill_deferred_waiting_for_global_prior_cycle`

#### Scenario: A cycle with other work still holds the other source

- **GIVEN** the same two sources, and one in-scope model of A's cycle has any decision other than the guard block
- **WHEN** a pass runs
- **THEN** B's cycle is deferred with reason `backfill_deferred_waiting_for_global_prior_cycle`
- **AND** `backfill.global_deferral_lifted_count` is `0`

#### Scenario: An ordinary incomplete cycle holds the other source as before

- **GIVEN** source A's selected cycle is earlier than source B's and has not been run
- **WHEN** a pass runs
- **THEN** A's cycle is dispatched and B's cycle is deferred with reason `backfill_deferred_waiting_for_global_prior_cycle`

#### Scenario: The same source stays behind its guard-held cycle

- **GIVEN** source A's guard-held cycle and a later incomplete cycle of source A
- **WHEN** a pass runs
- **THEN** the later cycle of A is deferred with reason `backfill_deferred_waiting_for_prior_cycle` and nothing is dispatched for it

#### Scenario: A requested manual retry ends the exception

- **GIVEN** A's guard-held cycle passed the turn on in the previous pass
- **WHEN** an operator marks the failed run for a manual retry and the next pass runs
- **THEN** A's cycle is the anchor again and its candidates are dispatched with their retry attempt
- **AND** B's later cycle is deferred with reason `backfill_deferred_waiting_for_global_prior_cycle`
- **AND** no file other than the journal's own records was written for the exception at any point

#### Scenario: Two sources at one cycle time, one guard-held

- **GIVEN** sources A and B select the same cycle time, A's cycle is guard-held and B's is not, and a third source selects a later cycle
- **WHEN** a pass runs
- **THEN** A's and B's cycles stay selected, the third source's cycle is deferred with reason `backfill_deferred_waiting_for_global_prior_cycle`, and `backfill.global_deferral_lifted_count` is `0`

#### Scenario: Consecutive guard-held cycle times each pass the turn on

- **GIVEN** three sources whose selected cycles are at three ascending cycle times and the two earlier ones are guard-held
- **WHEN** a pass runs
- **THEN** all three cycles are selected, the third one is dispatched, and `backfill.global_deferral_lifted_count` is `2`
