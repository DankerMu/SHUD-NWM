## MODIFIED Requirements

### Requirement: The backfill leg SHALL run only the earliest selected cycle time across sources, and a cycle held only by the permanent-failure guard SHALL NOT hold the other sources

On the backfill leg each source selects at most one cycle, its oldest available incomplete cycle. Across sources the scheduler SHALL keep selected the cycles at or before the **anchor** and SHALL record every selected cycle after the anchor as deferred with reason `backfill_deferred_waiting_for_global_prior_cycle`.

A selected cycle is **guard-held** when its completion scope holds at least one model, at least one model in that scope is **guard-blocked**, and every other model in that scope is a **terminal model that candidate construction skips**. A model is guard-blocked when its candidate state decision — computed with the state provider and the decision function candidate construction uses — is `blocked` with reason `permanent_failure_guard` — the reason the permanent-failure rung gives to a row with status `permanently_failed`, whatever its error code, and to a row still `failed` whose failure is not retryable, unless that row is `policy_blocked` or `retry_limit_exhausted` (named below); an earlier rung of the decision may answer first. What is compared is that state decision, not the reason a candidate is finally listed under.

A model is a terminal model that candidate construction skips when its state decision is `skip` with reason `terminal_hydro_success` or `terminal_pipeline_success` and candidate construction, given that decision and the strict warm-start and successor evidence it reads for the candidate, lists the candidate as skipped under that reason. In the same pass, every model counted as a terminal model that candidate construction skips SHALL be listed by candidate construction in `skipped_candidates` under its terminal-success reason, and a terminal-success model that candidate construction lists anywhere else — re-routed to a retry or to a block — SHALL NOT be counted: the cycle is then not guard-held.

Any other outcome for any model makes the cycle not guard-held: no state provider, no decision, a retry, a requested manual retry, a dispatch, `terminal_completed_cycle`, `retry_limit_exhausted` (a row still `failed` with a transient error code at its retry limit) or `policy_blocked`, a cancelled row that requires a manual retry, an unprovable cohort membership, an identity mismatch. A selected cycle whose models are all terminal models, none guard-blocked, is not guard-held.

A selected cycle time **passes the turn on** when a later selected cycle exists and every selected cycle at that time is guard-held. The anchor SHALL be the earliest selected cycle time that does not pass the turn on. The scheduler SHALL NOT evaluate the guard-held condition for the newest selected cycle time.

A cycle that passed the turn on SHALL stay selected: its candidates are built and listed as they are when it is the anchor (guard-blocked ones in `blocked_candidates`, terminal ones in `skipped_candidates`); none of them SHALL be submitted. The condition SHALL be recomputed in every pass from the journal state; nothing SHALL be persisted for it.

The selection within one source SHALL NOT change: a later cycle of the guard-held cycle's own source stays deferred with reason `backfill_deferred_waiting_for_prior_cycle`, because it needs that cycle's state as its warm-start predecessor.

For each cycle that passed the turn on the pass evidence's `source_cycles` SHALL hold one entry of type `backfill_global_deferral_lifted` naming the source, the cycle id and the cycle time, with reason `permanent_failure_global_deferral_lifted`, `guard_held_model_count` — the number of guard-blocked models — and `terminal_model_count` — the number of terminal models that candidate construction skips, `0` included; the two SHALL add up to the number of models in scope. The entry SHALL carry neither `status` nor `selection_status`. On a pass that ran the backfill leg `backfill.global_deferral_lifted_count` SHALL equal the number of those entries, `0` included, in the pass evidence as assembled; the size-fallback artifact carries neither the entries nor `backfill`. A pass that ran the legacy leg SHALL NOT carry the count.

#### Scenario: A guard-held cycle does not hold the other source

- **GIVEN** backfill is on, source A's selected cycle is earlier than source B's selected cycle, and every in-scope model of A's cycle is blocked by the permanent-failure guard
- **WHEN** a pass runs
- **THEN** B's cycle is selected and its candidates are dispatched in that pass
- **AND** A's cycle is selected and every one of its candidates is listed in `blocked_candidates`
- **AND** `source_cycles` holds one `backfill_global_deferral_lifted` entry naming A's cycle and `backfill.global_deferral_lifted_count` is `1`
- **AND** no entry defers B's cycle with `backfill_deferred_waiting_for_global_prior_cycle`

#### Scenario: A cycle with other work still holds the other source

- **GIVEN** the same two sources, and one in-scope model of A's cycle is neither guard-blocked nor a terminal model that candidate construction skips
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

#### Scenario: A cycle with one cohort failed and another finished does not hold the other source

- **GIVEN** backfill is on, source A's selected cycle is earlier than source B's, two in-scope models of A's cycle are blocked by the permanent-failure guard and the third is at terminal success and is skipped by candidate construction
- **WHEN** a pass runs
- **THEN** B's cycle is selected and its candidates are dispatched in that pass
- **AND** A's cycle stays selected, its two guard-blocked candidates are listed in `blocked_candidates` and the third in `skipped_candidates`
- **AND** the `backfill_global_deferral_lifted` entry for A's cycle carries `guard_held_model_count` `2` and `terminal_model_count` `1`

#### Scenario: A terminal model that candidate construction re-routes still holds the other source

- **GIVEN** the same two sources, one in-scope model of A's cycle is guard-blocked and another has a terminal-success decision that candidate construction re-routes to a retry or a block
- **WHEN** a pass runs
- **THEN** B's cycle is deferred with reason `backfill_deferred_waiting_for_global_prior_cycle`
- **AND** `backfill.global_deferral_lifted_count` is `0`

#### Scenario: A selected cycle whose models are all terminal holds the other source

- **GIVEN** source A's selected cycle is earlier than source B's, every in-scope model of A's cycle has a terminal-success decision that candidate construction skips, and none is guard-blocked
- **WHEN** a pass runs
- **THEN** B's cycle is deferred with reason `backfill_deferred_waiting_for_global_prior_cycle`
- **AND** `source_cycles` holds no `backfill_global_deferral_lifted` entry
