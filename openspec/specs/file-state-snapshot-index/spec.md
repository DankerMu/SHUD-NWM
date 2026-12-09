# file-state-snapshot-index Specification

## Purpose
Govern the private file-backed state-snapshot index of the compute role: which warm-start candidates it may admit,
how copyback merges and replays commit or are classified uncertain, and what it persists, so state lineage
stays verifiable without a database.

## Requirements

### Requirement: The warm-start env override SHALL NOT admit candidates blocked by state-lineage invariants

With `NHMS_REQUIRE_FORECAST_WARM_START=false` and a valid in-window cutover declaration, the §8 gate SHALL still block a candidate for which no checkpoint sits at the expected predecessor identity key, the index holds no usable entry at the candidate's `valid_time`, and the transition decision is `BLOCK_PREDECESSOR_PENDING` — whether the usable state-index history sits strictly earlier than or strictly later than the candidate cycle (typed reason `state_snapshot_index_prior_checkpoint_missing_after_history`) — and a candidate for which current-generation history exists and the checkpoint at the expected predecessor identity key — `valid_time` equal to the candidate cycle, producing `cycle_id` of cycle minus the source cadence, matching `lead_hours` — carries a different generation token (typed reason `state_snapshot_index_generation_mismatch`, transition decision `BLOCK_WRONG_GENERATION`); within these preconditions the env override never bypasses state-lineage blocks.

#### Scenario: Env override does not admit a missing predecessor

- **WHEN** `NHMS_REQUIRE_FORECAST_WARM_START=false`, the cutover
  declaration is valid, in-window, and its `effective_cycle_utc` is
  strictly earlier than the candidate cycle, and usable state-index
  history exists strictly earlier than the candidate cycle (the gate's
  history signal is generation-agnostic) but holds no checkpoint at the
  expected predecessor identity key (a candidate at the declaration's
  effective cycle with old-generation-only history is instead admitted
  as declared cold start — see the sibling scenario "Old-generation
  checkpoints do not block declared cold start")
- **THEN** the candidate is blocked with typed reason
  `state_snapshot_index_prior_checkpoint_missing_after_history`
- **AND** the recorded transition decision is `BLOCK_PREDECESSOR_PENDING`
- **AND** no candidate is admitted

#### Scenario: Env override does not admit a missing predecessor when no earlier usable history exists

- **WHEN** `NHMS_REQUIRE_FORECAST_WARM_START=false`, the cutover
  declaration is valid, in-window, and its `effective_cycle_utc` is
  strictly earlier than the candidate cycle, current-generation usable
  state-index entries exist only at `valid_time` strictly later than the
  candidate cycle (so the gate's strictly-earlier history probe reports
  no history while the generation-scoped transition signal still sees
  current-generation history), and no checkpoint sits at the expected
  predecessor identity key
- **THEN** the candidate is blocked with typed reason
  `state_snapshot_index_prior_checkpoint_missing_after_history`
- **AND** the recorded transition decision is `BLOCK_PREDECESSOR_PENDING`
- **AND** the blocked evidence records `state_history.history_exists = false`
- **AND** no candidate is admitted

#### Scenario: Env override does not admit a wrong-generation checkpoint

- **WHEN** `NHMS_REQUIRE_FORECAST_WARM_START=false`, the cutover
  declaration is valid and in-window, current-generation history exists,
  and the checkpoint at the expected predecessor identity key carries a
  generation token different from the candidate's (a wrong-generation
  checkpoint with NO current-generation history at a declaration's
  effective cycle is instead admitted as declared cold start — see the
  sibling scenario "Old-generation checkpoints do not block declared
  cold start")
- **THEN** the candidate is blocked with typed reason
  `state_snapshot_index_generation_mismatch`
- **AND** the recorded transition decision is `BLOCK_WRONG_GENERATION`
- **AND** no candidate is admitted

### Requirement: Completed-cycle skips SHALL be gated by journal-recorded predecessor identity

When readiness scoring would skip cycle T as already completed, the scheduler SHALL read the journal-recorded predecessor identity through one completed-pipeline identity authority: a completed matching hydro-run identity takes precedence; when it records no identity (including the state-save-QC cohort shape whose hydro row is absent or a non-completed placeholder), the authority SHALL fall back to the latest canonical-truth-order row for that candidate among explicit current-contract accepted-submit per-model candidate rows, then accept that row only when it is terminal-success and carries exactly one normalized identity entry bound to its own `array_task_id` and `model_id`. Selection SHALL be latest-first before qualification, so an older succeeded row cannot hide a newer failed, empty, or malformed row. Cohort master maps, marker-free historical jobs, other-model rows, run-manifest-backfilled identity, and public redaction projections SHALL provide no accessor identity. A completed hydro row's bare `state_id` alias MAY remain visible in the full mapping so the completion verdict preserves its legacy comparison semantics, but it SHALL NOT be promoted to `init_state_id` / `initial_state_id`; therefore the delegated legacy string accessor yields no token and both §8.7 predecessor wirings make no judgement from that alias alone. The legacy string accessor SHALL otherwise delegate to this same full mapping and expose only its historical `init_state_id` / `initial_state_id` aliases, so discovery-side predecessor scoring and candidate-side quarantine consume one token source while completion verdict may compare all recorded identity fields. When the token shares the expected base key (same source, model, and valid time) but carries a different lineage suffix, the scheduler SHALL treat T as not-canonical-ready without suppressing backfill selection (except as narrowed by the quarantine breaker requirement) and without mutating or deleting the journal entry; a matching token, absent or suffix-less identity, different base key (including earlier-valid-time fallback), no optional accessor, or unreadable/malformed current evidence SHALL preserve the existing no-judgement behavior. The authority SHALL read internal untruncated journal rows and SHALL NOT add `init_state_identities` to bounded candidate evidence or cycle-scope projection.

#### Scenario: Cohort per-model terminal identity activates both predecessor gates

- **WHEN** a state-save-QC completed cohort has no completed hydro identity and its latest current-contract per-model accepted-submit candidate row is terminal-success with exactly one normalized `init_state_identities` entry for that model
- **THEN** the full identity accessor returns that entry, the legacy string accessor returns its `init_state_id`, and discovery-side predecessor scoring and candidate-side quarantine judge the same token
- **AND** a same-base wrong-suffix token is a positive mismatch on both wirings, while a match, absent identity, suffix-less legacy token, different base key, missing accessor, or missing record remains no judgement
- **AND** if a newer candidate row is failed, empty, malformed, or belongs to another model, an older succeeded row cannot be selected in its place
- **AND** the scan is read-only, bypasses bounded candidate-state truncation/public redaction, and leaves the cohort master map outside every replicated candidate projection

#### Scenario: Positive identity mismatch quarantines the completed entry

- **WHEN** the journal holds a completed cycle-T entry whose non-empty
  recorded `init_state_id` shares the expected predecessor token's base key
  (same source, model, and valid time T) but carries a different lineage
  suffix (wrong predecessor cycle or lead)
- **THEN** T is not reported as complete by readiness scoring
- **AND** T remains eligible for backfill selection (unless the quarantine
  breaker is engaged for T)
- **AND** the journal entry's on-disk content is byte-identical after the
  scoring pass (immutable audit entry)

#### Scenario: Matching identity preserves the completed skip

- **WHEN** the completed cycle-T entry's recorded `init_state_id` equals the
  expected predecessor identity token
- **THEN** T is skipped as completed exactly as before this change

#### Scenario: Absent or suffix-less recorded identity preserves legacy behavior

- **WHEN** the completed cycle-T entry records no `init_state_id`, or records
  a suffix-less legacy identity equal to the expected token's base key
- **THEN** no quarantine judgement is made and T is skipped as completed
  exactly as before this change

#### Scenario: Superseded placeholder hydro-run row is not judged

- **WHEN** the completed cycle-T entry's completion is decided by a pipeline
  terminal while its hydro-run row is a non-completed placeholder
  (`created`/`staged`/`submitted`) carrying a recorded `init_state_id` —
  such as under the `forecast_state_save_qc` terminal mode
- **THEN** no quarantine judgement is made and T is skipped as completed
  exactly as before this change

#### Scenario: Fallback warm start with a different base key is not quarantined

- **WHEN** the completed cycle-T entry's recorded `init_state_id` carries a
  different base key than the expected token — such as an earlier-valid-time
  fallback warm-start state legally selected under
  `NHMS_REQUIRE_FORECAST_WARM_START=false`
- **THEN** no quarantine judgement is made and T is skipped as completed
  exactly as before this change

#### Scenario: Run-manifest-backfilled identity yields no judgement on both wirings

- **WHEN** the completed cycle-T journal row records no `init_state_id`
  while the run manifest carries a wrong-suffix state id for the same run
  (a row the candidate-state assembly backfills from the manifest)
- **THEN** the candidate-side quarantine filter makes no judgement (the
  completed skip stands) and the discovery-side identity accessor returns
  no identity — the two wirings agree

#### Scenario: Bare state_id alias yields no judgement on both wirings

- **WHEN** the completed cycle-T journal row records a wrong-suffix identity
  only under the bare `state_id` key (neither `init_state_id` nor
  `initial_state_id`)
- **THEN** no quarantine judgement is made on either wiring and T is skipped
  as completed exactly as before this change

#### Scenario: terminal_completed_cycle skip is quarantined on positive mismatch

- **WHEN** a candidate skip with reason `terminal_completed_cycle` carries a
  durable-success hydro-run row whose journal-recorded `init_state_id` is a
  positive mismatch (same base key, wrong lineage suffix)
- **THEN** the quarantine filter declines the skip and produces the
  `retry_journal_predecessor_identity_mismatch` decision, exactly as for the
  `terminal_hydro_success` shape

### Requirement: Copyback merge SHALL scope destination-side object verification and checkpoint copying to the winning merged source entries

The state-snapshot-index copyback merge SHALL keep today's source-side validation unchanged: the full source index (before `authoritative_run_ids` filtering) is validated with object verification against the private reference root, failing closed on any missing or checksum-divergent source object. Destination-index reading SHALL retain structural validation (unreadable or non-object payloads fail closed; schema, payload checksum, entry limits, required fields, URI safety, and identity/state-id uniqueness checks preserved) but SHALL NOT require destination-side object existence for pre-existing entries. Checkpoint copying SHALL iterate only the source entries that won the merge for their identity key — a source entry that loses the merge collision to a later destination entry SHALL NOT have its object copied, and a pre-existing destination entry whose object has been archived from the shared root SHALL be carried through the merge unchanged with its object NOT re-copied (no resurrection against the archive contract). The published index SHALL remain the full merged entry set (pre-existing destination entries plus winning source entries) — scoping applies to verification and copying only, never to the published set. The merge-internal index publish SHALL NOT re-run full-index object verification; integrity of newly published entries is guaranteed by the per-entry source checksum verification and post-write read-back comparison, which SHALL remain unchanged. Merge collision semantics, locking, and compare-and-swap preimage semantics SHALL remain byte-identical. Other callers of the index publish function SHALL keep their existing verification behavior, and the publish function's defaults SHALL NOT change.

#### Scenario: Archived destination objects no longer block new entries

- **WHEN** the destination index contains historical entries whose objects have been archived from the shared root and a copyback merges new authoritative source entries whose objects verify against the private reference root
- **THEN** the merge succeeds, the new entries and their objects are published, and the historical entries are preserved unchanged in the published index

#### Scenario: Archived objects are not resurrected

- **WHEN** a copyback merge completes against a destination index holding entries whose shared-root objects were archived
- **THEN** those objects are not re-copied to the shared root by the merge

#### Scenario: Losing source entries do not overwrite shared objects

- **WHEN** a merged source entry loses its identity-key collision to a destination entry with a later created_at
- **THEN** the destination entry is published for that key and the losing source entry's object is not copied to the shared root

#### Scenario: The published set is never narrowed

- **WHEN** a copyback merge publishes the destination index
- **THEN** the published entry count equals the pre-existing destination entries plus the net-new winning source entries

#### Scenario: Source-side integrity is not weakened

- **WHEN** a source entry has a missing or checksum-divergent object under the private reference root
- **THEN** the merge fails closed exactly as today

#### Scenario: Corrupt destination index still fails closed

- **WHEN** the destination index is unreadable or not a JSON object
- **THEN** the merge fails closed exactly as today

### Requirement: A receipted idempotent copyback replay SHALL exist for failed state-index copybacks

An operator-invoked replay tool SHALL re-run the state-index copyback for an explicit run-id set or for the runs of one or more explicit cycles, resolved from the source index by matching each entry's flat optional `cycle_id` field after normalizing the requested cycle identifier to the production lowercase-source form. It SHALL expose exactly two object-store roots (private reference and shared destination, defaulting to the production environment variables) with the index paths derived from them, and SHALL refuse equal or overlapping roots. It SHALL default to dry-run — a read-only preview that does not invoke the merge, changes no index content, and copies no objects — and require an explicit enforce flag to invoke the real merge code path used by production copyback. An empty run-id resolution SHALL exit non-zero with a structured reason and SHALL NOT invoke the merge. An enforce run SHALL refuse to proceed — exiting non-zero before any merge invocation, index write, or object copy — when the derived destination index file does not exist, unless bootstrap is explicitly allowed by a dedicated flag. Enforce runs SHALL be idempotent (a repeated enforce run publishes no new entries and copies no objects) and SHALL write a JSON receipt (schema-versioned, recording mode, resolved run ids, entry counts before and after, and per-checkpoint outcomes) under the receipt root named by its environment variable. Refusal semantics SHALL be limited to failures that provably left the destination index uncommitted: a merge-raised error may be reported as a refusal only when its reason is on an explicit pre-commit allowlist (preimage-changed, validation, and collision classes whose raise point precedes the destination compare-and-swap); any merge-raised error not on that allowlist SHALL be classified as commit-uncertain and SHALL be reported with a distinct non-refusal reason, so that unknown future failure modes fail safe as uncertain rather than as refusals. Every committed or commit-uncertain outcome — including a post-merge destination read-back failure or a receipt failure — SHALL exit non-zero with a distinct post-merge failure reason that does not claim refusal, SHALL run the post-merge evidence chain (destination read-back, entry-preservation verification, and receipt write) as far as the failure allows, and SHALL emit the merge summary, as far as known, on stdout. An enforce run SHALL verify after the merge that the published destination index contains every entry identity the pre-merge destination read observed, and SHALL report a loss as a distinct post-merge failure rather than success; when a loss verdict and a receipt failure occur in the same run, the loss reason SHALL take precedence in the reported failure with the receipt failure recorded in its details. The tool SHALL NOT touch the orchestration journal, the registry, or canonical-readiness providers.

#### Scenario: Backlogged entries are recovered idempotently

- **WHEN** the replay tool is enforced for a cycle whose earlier copyback failed closed
- **THEN** the missing entries enter the destination index with their objects copied, a receipt records the before/after counts, and a second enforce run reports zero new entries and copies no objects

#### Scenario: Dry-run changes nothing

- **WHEN** the replay tool runs without the enforce flag
- **THEN** no index content change and no object copy occurs, and the receipt/preview reports the resolved run ids and would-be new entry count

#### Scenario: Empty resolution fails closed

- **WHEN** the requested cycles or run ids resolve to no source-index entries
- **THEN** the tool exits non-zero with a structured reason and the destination index is not written

#### Scenario: Missing destination index refuses enforce

- **WHEN** the replay tool is enforced against a destination root whose derived index file does not exist and bootstrap has not been explicitly allowed
- **THEN** the tool exits non-zero with a structured reason before any merge invocation, and no index or object is written under the destination root

#### Scenario: Receipt failure after a successful merge is reported distinctly

- **WHEN** the merge succeeds but the receipt cannot be written
- **THEN** the tool exits non-zero with a post-merge failure reason that does not claim refusal and the merge summary is emitted on stdout

#### Scenario: Post-merge read-back failure is reported distinctly

- **WHEN** the merge succeeds but the post-merge destination read-back fails
- **THEN** the tool exits non-zero with a post-merge failure reason that does not claim refusal, and the merge summary as far as known is emitted on stdout

#### Scenario: Destination entries lost across the merge are reported as failure

- **WHEN** the destination index observed before the merge vanishes or loses entries before the merge commits, so the published index no longer contains every previously observed entry identity
- **THEN** the enforce run exits non-zero with a distinct post-merge failure reason instead of reporting success

#### Scenario: Untyped merge exceptions are commit-uncertain

- **WHEN** the merge call raises an exception that is not one of the known typed error classes carrying a reason, such as a bare OSError raised from inside the merge internals without a classifying wrapper (lock-teardown failures are no longer an example: they now arrive typed with release-uncertain semantics and take the commit-uncertain path with a real reason)
- **THEN** the tool classifies the outcome as commit-uncertain, runs the post-merge evidence chain, writes the receipt, and exits with the distinct non-refusal reason carrying a synthetic error identifier instead of crashing with an unclassified traceback

#### Scenario: Commit-uncertain merge failures do not claim refusal

- **WHEN** the merge raises an error whose reason is not on the pre-commit allowlist, such as a durable-replace or post-read uncertainty where the destination index may already hold the new content
- **THEN** the tool exits non-zero with a distinct non-refusal reason, runs the post-merge evidence chain as far as the failure allows, and does not report the run as refused

#### Scenario: Loss verdict outranks receipt failure

- **WHEN** an enforce run detects lost destination entries and the receipt also cannot be written
- **THEN** the reported failure reason is the entry-loss reason, with the receipt failure recorded in its details

### Requirement: Provider lock-release failure after the destination commit MUST be classified as commit-uncertain

A provider destination-lock release failure SHALL be raised as a classified
error carrying a phase that identifies writes inside the lock scope as
already completed (release-uncertain semantics), never as an unclassified
OS-level exception, and a release failure SHALL NOT mask an exception
already propagating from the lock body. The state-index copyback merge's
callers SHALL treat that classification as committed-or-uncertain, never as
a provable refusal: the operator replay tool SHALL report it through its
existing commit-uncertain path (non-refusal exit code, merge summary on
stdout, receipt recording the uncertain commit state and the release-failure
reason), and the natural orchestration copyback path SHALL surface it as a
structured copyback error whose code is distinct from the fail-closed
merge-failure code, reaching the copyback pipeline event with that distinct
code rather than escaping as a bare exception with no event. Sibling users
of the same provider lock keep their existing exception contracts, with the
release failure now arriving classified instead of bare. This requirement
governs release-period error classification only: lock acquisition
semantics, blocking behavior, merge collision semantics, and
compare-and-swap preimage semantics remain unchanged (the byte-identical
locking clause of the copyback-scope requirement is to be read as covering
acquisition and CAS preimage semantics, which this requirement does not
touch), and a release failure never leaks the lock or parent file
descriptors — a subsequent same-process lock acquisition on the same path
succeeds.

#### Scenario: merge caller can prove the commit happened despite the release failure

- **WHEN** the destination compare-and-swap has published the merged index
  and the subsequent lock release fails with an OS-level error
- **THEN** the merge raises a classified provider error with
  release-uncertain semantics and the destination index bytes are the merged
  content, so a caller can assert the commit as a fact rather than infer
  from the exception type

#### Scenario: replay reports commit-uncertain, not a refusal and not a bare crash

- **WHEN** the operator replay tool runs enforce and the merge fails only in
  the lock-release period after the commit
- **THEN** the tool exits with its committed/uncertain exit code and status,
  emits the known merge summary on stdout, writes the receipt with the
  uncertain commit state naming the release-failure reason, and never exits
  with an unclassified traceback, an empty stdout, or a refusal status

#### Scenario: natural copyback path emits an event with a distinct code

- **WHEN** the orchestration copyback stage hits the same release-period
  failure
- **THEN** the copyback raises a structured error whose code differs from
  the fail-closed merge-failure code and the stage writes the copyback
  pipeline event carrying that code, instead of a bare exception with no
  event

#### Scenario: release failure never masks the in-flight body error

- **WHEN** the lock body raises a pre-commit classified error and the lock
  release also fails during unwinding
- **THEN** the propagated exception is the body's pre-commit error, with the
  release failure suppressed rather than replacing it

### Requirement: Destination-CAS uncertain and postcommit merge failures SHALL be classified commit-uncertain on the natural copyback path

The natural orchestration copyback path SHALL classify a state-index merge failure by the error's self-described phase, regardless of carrier: a bare classified provider error carrying a phase, or a state-manager error wrapping one with the phase preserved in its evidence. A failure whose phase places it at or past the destination compare-and-swap — release-uncertain, replace-uncertain, or postcommit — SHALL surface as the distinct commit-uncertain copyback error code, never as the fail-closed merge-failure code; only a failure with no self-described phase or with a pre-commit phase keeps the fail-closed code. This mirrors the operator replay tool's refusal contract (only audited pre-commit raise points prove the destination index unchanged), so the two operator surfaces give the same verdict for the same failure and future uncertain phases fail safe as uncertain. A postcommit restored-previous failure — where the provider verifiably rolled the destination back to its prior bytes — SHALL still classify as commit-uncertain, matching the replay tool's exclusion of it from the pre-commit allowlist: the merged bytes were transiently visible and "nothing happened" is not provable to the caller. Both the commit-uncertain and the fail-closed copyback errors SHALL carry the underlying failure reason in their details alongside the existing error text, so runbook triage can key on the reason under either code. The #1193 release-uncertain classification requirement is unchanged; this requirement widens the same distinct code to the remaining post-CAS family.

#### Scenario: rewrapped replace-uncertain failure surfaces as commit-uncertain with the committed fact assertable

- **WHEN** the destination compare-and-swap's atomic replace has executed but its durability or identity confirmation fails, and the provider error is rewrapped by the state manager with reason `provider_replace_uncertain` and phase `replace_uncertain` in its evidence
- **THEN** the natural copyback path raises the commit-uncertain copyback code (not the fail-closed code) with `error_reason` `provider_replace_uncertain` in details, and the destination index bytes hold the merged entries, so a caller or test can assert the commit as a fact

#### Scenario: post-CAS read-back failure surfaces as commit-uncertain

- **WHEN** the post-CAS read-back verification fails and no verified rollback succeeds, rewrapped with reason `provider_postread_failed`
- **THEN** the natural copyback path raises the commit-uncertain copyback code with that reason in details

#### Scenario: verified rollback still classifies commit-uncertain

- **WHEN** the post-CAS read-back fails but the provider restores the previous destination bytes and verifies the restoration (reason `provider_restored_previous`, phase postcommit)
- **THEN** the natural copyback path raises the commit-uncertain copyback code with that reason in details, the destination index bytes are the previous content, and the classification matches the replay tool's non-refusal verdict for the same reason

#### Scenario: pre-commit failures keep the fail-closed code

- **WHEN** the merge fails with a pre-commit phase (for example a preimage change) or with a state-manager index-validation reason that carries no phase
- **THEN** the copyback raises the fail-closed merge-failure code exactly as before, with the underlying reason now present in details

#### Scenario: runbook triage keys on one coherent verdict table

- **WHEN** an operator triages a copyback failure event per the production runbook
- **THEN** the fail-closed code means provably pre-commit (no unresolved uncertain family rides under it), and the commit-uncertain code enumerates the release-uncertain, replace-uncertain, and postcommit reasons with the entry-count check as the common next step

### Requirement: Predecessor-pending blocked evidence SHALL carry an operator self-heal signal

Blocked evidence for typed reason `state_snapshot_index_prior_checkpoint_missing_after_history` emitted by the §8 gate path (`registry_cutover_transition`-carrying emission in `scheduler_generation_gate.strict_warm_start_evidence`) SHALL carry `self_heal_expected` — true if and only if the emitted §8.6 predecessor's own exact warm-start verification succeeds, computed by the same provider verification the predecessor's own gate would run (`strict_warm_start_evidence` at `valid_time = required_prior_cycle_time` with the candidate's package checksum and lead hours, requiring `ready=True`) so that identity, generation/lineage, `usable_flag`, and state-object availability/content are all covered — and `operator_action_required` (its negation). Any verification shortfall — wrong-generation entry at the slot, missing/corrupt state object, absent entry, malformed evidence — SHALL resolve to `operator_action_required=True` (fail toward escalation, never toward false reassurance). The signal is single-level by definition: it answers "will the single-level §8.6 backfill close THIS candidate's gap", and operator triage reads the discovered successor's record; a deeper chain stall is signaled by the successor's `operator_action_required=True`, not by fields on emitted-predecessor records. The evidence SHALL also carry a compact `self_heal_probe` sub-object recording the probe's `ready` and typed `reason` so operators can see why self-heal was ruled out.
When `operator_action_required` is true the evidence SHALL name the operator
action (`backfill_predecessor_state`) and the runbook path
`docs/runbooks/scheduler-dbfree-typed-reasons.md`. The `failure` block
(`retryable=True`, `permanent=False`) and the gate decision itself SHALL remain
unchanged. The legacy (pre-§8, checksum-less/no-declaration or untrusted-index)
emission site is out of scope: it returns passthrough `None` for the
no-earlier-history geometry; on the `history_exists=True` geometry it emits the
typed reason WITHOUT the signal fields, and operators fall back to the manual
criteria documented in the runbook (field absence is not a self-heal guarantee).
`operator_action_required` SHALL survive the bounded-evidence summarization
tier (retained in `_BOUNDED_CANDIDATE_STATE_EVIDENCE_KEYS`) so the runbook's
single-boolean triage remains executable on summarized passes.
The signal is CONSERVATIVE at the declared-cutover boundary: when the
predecessor slot coincides with a declaration's effective cycle
(`T == effective_cycle + lead_hours`), the emitted predecessor is admitted by
the transition matrix via `cold_declared_cutover` while the warm-start probe
still reads not-ready — `operator_action_required=True` is then a false
positive in the safe direction; operator triage SHALL confirm the emission
record (`records[].status == "emitted"`) before manually scheduling the
predecessor cycle.

#### Scenario: declared-cutover boundary reads operator-action but the predecessor is already admitted

- **GIVEN** an in-window declaration with `effective_cycle_utc == T − required_lead_hours`,
  old-generation-only history, and `NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST=true`
- **WHEN** the successor at `T` blocks with the typed reason and
  `emit_predecessor_candidates` runs against the real §8 gate
- **THEN** the successor's evidence carries `operator_action_required=True`
  (conservative false positive) while the emission record carries
  `status="emitted"` — the two-step triage (boolean, then emission record)
  resolves it without manual scheduling

#### Scenario: no-earlier-history geometry flags operator action

- **GIVEN** a candidate whose state index holds only entries strictly later
  than the candidate cycle (`state_history.history_exists=False`)
- **WHEN** the §8 gate emits
  `state_snapshot_index_prior_checkpoint_missing_after_history` blocked
  evidence
- **THEN** the evidence carries `operator_action_required=True`,
  `self_heal_expected=False`, `operator_action="backfill_predecessor_state"`
  and a runbook path, while `failure.retryable` stays `True`

#### Scenario: exact-predecessor-state geometry stays self-heal

- **GIVEN** a candidate whose state index holds a usable current-generation
  state exactly at `T − required_lead_hours` (the emitted predecessor's own
  warm-start state)
- **WHEN** the same typed reason is emitted
- **THEN** the evidence carries `self_heal_expected=True` and
  `operator_action_required=False`

#### Scenario: multi-cycle gap geometry flags operator action despite earlier history

- **GIVEN** a candidate whose only usable strictly-earlier state sits at
  `T − 2·required_lead_hours` or earlier (`state_history.history_exists=True`
  but `latest_usable_state.valid_time != required_prior_cycle_time`)
- **WHEN** the same typed reason is emitted
- **THEN** the evidence carries `operator_action_required=True` and
  `self_heal_expected=False` — a ≥2-cycle outage does not self-heal under
  single-level §8.6 backfill and must not be labeled as converging

#### Scenario: wrong-generation entry at the predecessor slot flags operator action

- **GIVEN** a candidate whose state index holds an old-generation `usable_flag=true`
  entry exactly at `T − required_lead_hours` (current-generation history sits
  elsewhere or nowhere)
- **WHEN** the same typed reason is emitted
- **THEN** the evidence carries `operator_action_required=True` and
  `self_heal_expected=False` — the emitted predecessor would block on
  `state_snapshot_index_generation_mismatch` and never run, and a
  wrong-generation entry at the slot never diverts the successor's own typed
  reason

#### Scenario: missing state object at the predecessor slot flags operator action

- **GIVEN** a candidate whose state index holds a current-generation
  `usable_flag=true` entry exactly at `T − required_lead_hours` whose state
  object is absent from the object store
- **WHEN** the same typed reason is emitted
- **THEN** the evidence carries `operator_action_required=True`,
  `self_heal_expected=False`, and a `self_heal_probe.reason` of
  `state_snapshot_index_object_missing`

#### Scenario: emitted predecessor reproduces the blocked shape under a real §8 gate

- **GIVEN** `NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST=true` and a successor
  blocked with `block_predecessor_pending` in the no-earlier-history geometry
- **WHEN** `emit_predecessor_candidates` runs against the real §8 gate
- **THEN** the emitted predecessor is itself blocked with the same typed
  reason and `operator_action_required=True`, demonstrating the gap does not
  self-heal without operator backfill

#### Scenario: emitted predecessor is admitted under a real §8 gate in the self-heal geometry

- **GIVEN** `NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST=true` and a successor
  blocked with the same typed reason whose state index holds the emitted
  predecessor's own verified warm-start state (`self_heal_expected=True`,
  `self_heal_probe.ready=True`)
- **WHEN** `emit_predecessor_candidates` runs against the real §8 gate
- **THEN** the emitted predecessor is ADMITTED (present in the candidate
  list, absent from blocked) and the successor's emission record carries
  `status="emitted"` — the "stand down" half of the signal is backed by the
  machinery, not only by field values

### Requirement: Quarantine reruns SHALL be real forced resubmissions

The `retry_journal_predecessor_identity_mismatch` decision SHALL be a member of both forced-resubmit whitelists (`_FORCE_TERMINAL_RESUBMIT_DECISIONS` in `chain_forecast_orchestrator_cycle.py` and `force_replacement_decisions` in `chain_runtime_utils.py`), so that a repeated quarantine of the same cycle and model produces a replacement forecast submission with a new run identity instead of an idle resume that reuses the already-succeeded forecast job; the quarantine-breaker blocked decision SHALL NOT be a member of either whitelist.

#### Scenario: Second quarantine triggers a replacement submission

- **WHEN** cycle T for a model is quarantined a second time after its first
  quarantine rerun completed and re-recorded a stale identity
- **THEN** the orchestrator submits a replacement forecast run with a new
  run identity rather than resuming the previously succeeded forecast job

#### Scenario: Breaker-blocked decision cannot be revived by the whitelists

- **WHEN** the quarantine breaker has demoted a candidate to its blocked
  decision
- **THEN** neither whitelist matches that decision string and no replacement
  submission is produced for it

### Requirement: Quarantine reruns SHALL prefer the expected predecessor lineage when selecting the exact warm-start state

When `NHMS_REQUIRE_FORECAST_WARM_START` is not true and a basin carries quarantine evidence (`journal_predecessor_identity`), the exact warm-start lookup at `before_time == cycle_time` SHALL first query the state-snapshot provider with the expected predecessor lineage — `cycle_id` derived from the candidate cycle time minus the evidence's `required_lead_hours`, and `lead_hours` equal to that value — and select the lineage-matching entry when a usable one exists; the lineage SHALL be a preference, not a filter: whenever the lineage-preferred lookup does not yield a USABLE snapshot (no lineage-matching entry, or a matching entry whose `usable_flag` is false), and equally whenever the lineage-preferred snapshot is subsequently rejected by downstream lineage validation or QC, the selection SHALL retry today's unfiltered exact lookup at the cycle time exactly once (a one-shot preference reset that does not advance the selection cursor past the cycle time) so the rerun lands on today's selection byte-identically (never degrading to a zeroed cold start, since the file-index state manager offers no earlier-valid-time fallback), leaving non-convergent shapes to the quarantine breaker. Selection paths without quarantine evidence SHALL pass no lineage arguments and behave byte-identically to before this change, and the PostgreSQL provider SHALL keep ignoring the lineage arguments (the §8.7 quarantine loop exists only in file-journal mode).

#### Scenario: One rerun converges when the expected-lineage entry exists

- **WHEN** a multi-interval cadence (`0,6,12`) fixture holds both a
  wrong-lineage and the expected-lineage state entry at valid time T, the
  wrong-lineage entry's `state_id` sorts strictly before the expected one
  under plain string ordering, and the quarantine rerun's basin carries
  `journal_predecessor_identity` evidence
- **THEN** the rerun selects the expected-lineage entry, records the expected
  token, and the next scoring pass makes no quarantine judgement

#### Scenario: Lineage miss falls back to today's selection, converging via the breaker

- **WHEN** the quarantine rerun's expected-lineage entry does not exist at
  valid time T, or exists only with `usable_flag` false
- **THEN** the lookup repeats the unfiltered exact selection and picks the
  same wrong-lineage entry as before this change (no cold start), the rerun
  re-records the stale token, and the non-convergent shape is terminated by
  the quarantine breaker requirement

#### Scenario: Downstream rejection of the preferred entry resets to today's selection

- **WHEN** the lineage-preferred snapshot at valid time T is usable but is
  then rejected by downstream lineage validation (for example a
  model-package version mismatch after a registry upgrade) or by the QC
  hook
- **THEN** the selection performs the one-shot preference reset, repeats
  the unfiltered exact lookup at the cycle time, and selects the same
  wrong-lineage usable entry as before this change — never a zeroed cold
  start

#### Scenario: Non-quarantine selection is unchanged

- **WHEN** a basin without quarantine evidence selects its warm-start state
  under `NHMS_REQUIRE_FORECAST_WARM_START` not true
- **THEN** the provider receives no lineage arguments and the selection is
  byte-identical to before this change

### Requirement: A non-convergent quarantine SHALL be broken once a quarantine rerun re-records the stale identity

A forecast cohort reservation whose basin carries the `retry_journal_predecessor_identity_mismatch` decision SHALL stamp quarantine-rerun provenance onto the cohort MASTER row (the affected model ids, written by the reservation writer — the §8.7 scoring and filtering surfaces themselves remain strictly read-only). When the stale recorded `init_state_id` for one cycle and model has been re-recorded by at least one qualifying cohort MASTER row carrying that provenance for that model — counted read-only from the journal, never from the bounded candidate-state payload — the scheduler SHALL treat that row as a completed convergence attempt when either the master has aggregate terminal-success status or the master has `partially_failed` status and its bounded `candidate_projections` contains the exact model with `array_task_outcome="succeeded"`. An aggregate terminal-success master SHALL remain countable without `candidate_projections`; a `partially_failed` master whose exact model projection is failed, missing, malformed, or unavailable after the 256-entry bound SHALL NOT count. Per-model terminal rows that reconcile copies the identity onto are excluded, so one submission's master row plus its per-model terminal row count as one. Masters minted by non-quarantine replacements (for example a missing-run-manifest or missing-forecast-output resubmission) carry no such provenance and SHALL NOT arm the breaker; journals written before this change carry no provenance field and SHALL leave the breaker disengaged. Once the count reaches the existing threshold, the scheduler SHALL stop producing the quarantine retry: the candidate-side filter SHALL demote the decision to a blocked decision carrying a typed reason, the recorded and expected identity tokens, the occurrence count, and a manual-retry-required retry policy; the discovery-side backfill selection SHALL exclude a cycle from the single oldest-first execution slot only when every model keeping that cycle a gap is breaker-engaged (a cycle with any genuinely incomplete model SHALL keep taking the slot), while still reporting the excluded cycle as a gap (never as complete) and emitting a not-selected evidence entry that carries both identity tokens. No journal row SHALL be written or deleted, and an unavailable or failed occurrence count SHALL leave the breaker disengaged and the quarantine retry decision unchanged (fail toward liveness). A breaker-engaged model for which a pinned operator re-entry confirmation matches the model's current count of provenance-stamped quarantine rerun masters (as defined by the operator re-entry requirement of `production-scheduler-orchestration`) SHALL NOT be demoted: the candidate-side filter SHALL emit the quarantine retry once, and the discovery-side selection SHALL treat that model as having real work, so its cycle keeps the execution slot. Reading confirmations SHALL NOT write the journal.

#### Scenario: Breaker demotes the quarantine to blocked after a provenance-stamped rerun re-records the token

- **WHEN** a completed quarantine rerun (its master row stamped with quarantine-rerun provenance for the model) has re-recorded the same stale `init_state_id` that the current positive mismatch observes
- **THEN** the candidate-side decision is the blocked decision with the recorded token, the expected token, the provenance-stamped occurrence count, and `manual_retry_required` true — while before any stamped rerun completes the decision stays the quarantine retry

#### Scenario: Partially failed cohort counts the quarantined model that succeeded

- **WHEN** a provenance-stamped master is `partially_failed`, records the stale token for the target model, and its bounded projection for that exact model has `array_task_outcome="succeeded"`
- **THEN** the occurrence count includes that master exactly once, regardless of another cohort member's failed task

#### Scenario: Partially failed cohort does not count a failed or unavailable target model

- **WHEN** a provenance-stamped master is `partially_failed` but the target model's projection says `failed`, is absent, is malformed, or is unavailable after bounded projection truncation
- **THEN** the master contributes zero occurrences for that model and the breaker remains fail-toward-liveness

#### Scenario: Aggregate-success legacy shape remains countable without projections

- **WHEN** a provenance-stamped aggregate terminal-success master records the stale token but has no `candidate_projections` field
- **THEN** it contributes one occurrence exactly as before this change

#### Scenario: Non-quarantine replacements do not pre-arm the breaker

- **WHEN** the journal holds two or more qualifying masters recording the same stale token but none carries quarantine-rerun provenance for the model (for example the second master came from a missing-run-manifest or missing-forecast-output replacement)
- **THEN** the first quarantine judgement is the ordinary quarantine retry, and the convergence layer gets its rerun before any fail-stop

#### Scenario: Pre-change journals leave the breaker disengaged

- **WHEN** the cycle's journal rows were written before this change and carry no provenance field
- **THEN** the breaker stays disengaged and the quarantine retry behavior is unchanged

#### Scenario: Breaker-engaged gap releases the backfill execution slot

- **WHEN** the oldest available incomplete cycle is breaker-engaged and a later available gap exists for the same source
- **THEN** the later gap is selected for execution, the breaker-engaged cycle appears as a not-selected evidence entry carrying both identity tokens, and its completion status remains gap

#### Scenario: One submission's master and terminal rows count as one

- **WHEN** a single qualifying provenance-stamped quarantine rerun has written the stale token onto its cohort master row and reconcile has copied the identity onto the model's per-model terminal row
- **THEN** the provenance-stamped occurrence count for that token is exactly 1 — the reconcile copy is never double-counted — and, that count witnessing one failed convergence attempt, the breaker engages; the same two rows without the provenance stamp count 0 and leave the quarantine retry unchanged

#### Scenario: Mixed cycle with a genuinely incomplete model keeps the slot

- **WHEN** one model of cycle T is breaker-engaged while another model of the same cycle still has work the scheduler could progress — whether it has no completed pipeline at all, or has its own positive identity mismatch whose provenance-stamped count has not engaged the breaker
- **THEN** cycle T still takes the backfill execution slot and executes normally for the model that is not breaker-engaged

#### Scenario: Unavailable occurrence count leaves the breaker disengaged

- **WHEN** the journal occurrence count cannot be read (no accessor on the repository, no rows, or unreadable rows)
- **THEN** the breaker stays disengaged and the candidate-side decision remains `retry_journal_predecessor_identity_mismatch`

#### Scenario: Journal remains untouched by the breaker

- **WHEN** the breaker engages for cycle T
- **THEN** the journal's on-disk content is byte-identical after the pass

#### Scenario: Matching operator confirmation keeps the slot and re-emits the quarantine retry once

- **WHEN** every model keeping the oldest gap a gap is breaker-engaged, and one of them has an operator re-entry confirmation whose pin equals the model's live quarantine rerun count
- **THEN** that cycle keeps the backfill execution slot, the confirmed model's candidate-side decision is `retry_journal_predecessor_identity_mismatch` carrying the confirmation block, and the other breaker-engaged models of the cycle remain blocked

### Requirement: Copyback root sameness SHALL be decided by filesystem identity rather than resolved-path string equality

The state-index copyback replay tool and the natural run-tree copyback path SHALL decide "reference root and destination root are the same storage location" by comparing the `(st_dev, st_ino)` identity of the two directories, obtained through a single shared no-follow descriptor probe, instead of comparing their resolved path strings.

Both sites SHALL keep their existing structured outcome for the same-root case — the replay tool raises `roots_identical` and the run-tree path returns its `copyback_root_matches_object_store_root` skip — and SHALL NOT introduce a new error code or change the payload fields.

Overlap (parent/child containment) detection SHALL remain resolved-path string comparison, because inode identity cannot express containment; consequently an aliased parent/child overlap remains undetectable, which is an accepted limit of this change.

The identity comparison SHALL be evaluated before the overlap comparison at both sites, preserving today's ordering, and a failure of the identity probe SHALL surface through each site's existing root-unavailability error rather than being swallowed or degraded into a permissive pass.

#### Scenario: Same-inode alias roots are refused by the replay tool instead of deadlocking

- **GIVEN** the replay tool is invoked with a reference root and a destination root whose resolved path strings differ
- **AND** both directories report the same `(st_dev, st_ino)` filesystem identity
- **WHEN** the root-conflict guard runs
- **THEN** the tool fails closed with the structured reason `roots_identical` and a non-zero exit
- **AND** no state index is written at the destination and no partial receipt is produced
- **AND** the call returns within a bounded timeout rather than blocking on the provider destination lock

#### Scenario: Same-inode alias roots take the run-tree copyback skip branch

- **GIVEN** `copyback_run_trees` is called with an object-store root and a copyback root whose resolved path strings differ, and with the state-index object key among its extra object keys
- **AND** both directories report the same `(st_dev, st_ino)` filesystem identity
- **WHEN** the same-root guard runs
- **THEN** the call returns the existing skip result with reason `copyback_root_matches_object_store_root`
- **AND** `merge_state_snapshot_index_copyback` is never reached
- **AND** the call returns within a bounded timeout rather than blocking on the provider destination lock

#### Scenario: Genuinely distinct roots and symlink aliases keep their current behavior

- **GIVEN** a reference root and a destination root that are two distinct directories with distinct filesystem identities
- **WHEN** the root-conflict guard runs
- **THEN** the copyback proceeds exactly as before the change, provided every ancestor directory of both roots is readable
- **AND** when the destination root is instead a symlink alias of the reference root, resolution still collapses it and it is still refused as the same root
- **AND** when one root is a strict subdirectory of the other, the existing `roots_overlap` refusal still fires

### Requirement: A single shared no-follow directory-identity probe SHALL be the only source of root identity for the guards this change touches

A helper `directory_identity_no_follow` SHALL exist in the shared safe-filesystem module, returning the `(st_dev, st_ino)` pair of an existing directory opened through the module's existing per-component `O_NOFOLLOW` descriptor walk followed by `os.fstat`, and each copyback same-root guard changed by this change SHALL obtain root identity only through that helper.

The guards in question are exactly: the state-index copyback replay root-conflict guard, the run-tree copyback same-root branch, the tile-publisher run-product and q_down copyback same-root branches, and the forcing-copyback backfill same-root rejection. No claim is made about guards outside this enumeration.

The helper SHALL NOT introduce any path-following stat call, and SHALL close the descriptor it opens on every exit path. Because the descriptor walk rejects every symlink component including the final one, the helper SHALL be called only on already-resolved paths.

The identity claim carried by this helper is limited to aliases that share a filesystem superblock; aliases that present the same object under different `st_dev` values are outside what this comparison can detect.

#### Scenario: The probe reports identity, not the input string

- **GIVEN** one directory addressed through two different input strings that expand to the same resolved path
- **WHEN** the probe is called on each string
- **THEN** both calls return the same `(st_dev, st_ino)` pair
- **AND** the probe called on a second, genuinely distinct directory returns a different pair

#### Scenario: The probe refuses symlink components instead of following them

- **GIVEN** a path whose final component is a symlink pointing at a directory
- **WHEN** the probe is called on it
- **THEN** the call raises rather than returning the identity of the link target

### Requirement: The state-index copyback merge SHALL refuse before acquiring any lock when both provider lockfiles are one file

The copyback merge SHALL determine, before acquiring the source provider destination lock, whether the source and destination provider lockfiles denote the same file, and SHALL fail closed with a structured state-manager error when they do, rather than blocking forever on a non-reentrant lock it already holds.

Sameness SHALL be decided by two complementary tests, either of which is sufficient. The first compares the `(st_dev, st_ino)` identity of the two index files' parent directories together with the two lockfile basenames, and therefore holds whether or not the lockfiles have been created yet. The second compares the `(st_dev, st_ino)` identity of the lockfiles themselves and applies only when both already exist, catching hardlinked lockfiles in genuinely distinct directories that the first test cannot see.

A path that does not exist SHALL make its test inapplicable rather than raise, on either side and for either test, because a nonexistent directory or lockfile has no inode and cannot alias an existing one. This explicitly covers the bootstrap copyback, where the destination index's parent directory is created by the lock acquisition itself and therefore does not exist when the guard runs; that merge SHALL continue to succeed exactly as it does today. Every other probe failure SHALL fail closed with the same structured error rather than being swallowed or degraded into a permissive pass.

#### Scenario: Hardlinked lockfiles in distinct directories are refused instead of self-deadlocking

- **GIVEN** a source index and a destination index in two genuinely distinct directories
- **AND** their two provider lockfiles are hardlinked to one inode
- **WHEN** the copyback merge is invoked
- **THEN** it fails closed with a structured state-manager error naming the lockfile collision
- **AND** it returns within a bounded timeout instead of blocking on the second lock acquisition
- **AND** no provider lock is acquired and neither index is modified

#### Scenario: Aliased parent directories are refused before the lockfiles exist

- **GIVEN** a source index and a destination index whose parent directories report the same `(st_dev, st_ino)` identity
- **AND** neither provider lockfile has been created yet
- **WHEN** the copyback merge is invoked
- **THEN** it fails closed with the same structured error
- **AND** the refusal happens before any lock acquisition

#### Scenario: The bootstrap copyback is not refused

- **GIVEN** a destination index whose parent directory does not exist yet, as on the first copyback into a fresh copyback root
- **WHEN** the copyback merge is invoked
- **THEN** the guard treats the absent path as an inapplicable test rather than a probe failure
- **AND** the merge proceeds and creates the destination index exactly as it does today

#### Scenario: Genuinely distinct lockfiles keep today's behavior

- **GIVEN** a source index and a destination index whose parent directories have distinct identities and whose lockfiles, if present, are distinct inodes
- **WHEN** the copyback merge is invoked
- **THEN** the merge proceeds exactly as before this change
- **AND** the outer lock is still acquired with its existing blocking semantics

### Requirement: Both copyback callers SHALL classify the pre-lock refusal as failed-closed rather than commit-uncertain

The refusal and any probe-failure wrap SHALL be raised as structured state-index errors carrying a named reason and carrying no commit phase, and both production copyback callers SHALL report them as pre-commit failures, because nothing has been read, written, or locked when the guard fires.

The run-tree copyback caller classifies by phase, so a phase-free error already lands in its failed-closed bucket. The replay tool classifies by a reason allowlist instead, so every reason this guard can raise SHALL be added to that allowlist; otherwise the replay tool would report an untouched shared index as possibly committed, run its committed-tail verification, and write an uncertain receipt.

The evidence carried by these errors SHALL use the module's existing state-index evidence treatment for local paths rather than embedding raw absolute paths in the error message.

#### Scenario: A pre-lock refusal is classified failed-closed by the run-tree caller

- **GIVEN** the lockfile-identity guard refuses a merge
- **WHEN** the run-tree copyback caller classifies the raised error
- **THEN** it reports the failed-closed state-index code
- **AND** it does not report the commit-uncertain code

#### Scenario: A pre-lock refusal is classified as a refusal by the replay tool

- **GIVEN** the lockfile-identity guard refuses a merge invoked through the replay tool
- **WHEN** the replay tool classifies the raised error
- **THEN** it reports a refusal rather than an uncertain commit state
- **AND** it does not run the committed-destination verification
- **AND** it does not write a receipt claiming an uncertain commit state

### Requirement: State snapshot index repair SHALL be exact, archive-first, and production-validated

The system SHALL provide an operator repair entrypoint with `remove-entry` and `recompute-checksum` operations over the production two-lane topology: a private/reference root (default `OBJECT_STORE_ROOT`) and shared/destination root (default `NHMS_OBJECT_STORE_COPYBACK_ROOT`), with each index path fixed at `scheduler/state-index/index-last.json`. It SHALL refuse roots that are equal, overlap, or alias the same filesystem identity. It SHALL default to a read-only dry-run and SHALL require an explicit enforce flag for mutation. Both operations SHALL read bounded stable provider snapshots and apply every production state-index structural, schema, entry, URI-safety, uniqueness, size, and complexity rule; the helper MAY rebuild the expected top-level checksum solely to permit validation of an otherwise intact checksum-mismatched payload, but SHALL NOT accept malformed JSON or any other invalid contract. Historical state-object existence and freshness SHALL NOT be required because repair does not change state object references and historical shared objects may be archived.

The two indexes SHALL NOT be treated as whole-file mirrors or copied over one another; each lane SHALL preserve its own unrelated entry mappings and order. `remove-entry` SHALL accept exactly one selector family — exact `state_id`, exact `run_id`, or the complete `(model_id, source_id, valid_time)` tuple — resolve it independently in both lanes, require exactly one matching logical identity in both by default, and require matching production identity key plus `state_id` across the two matches. An explicit missing-lane flag MAY authorize a dry-run-proven one-lane absence, but zero/multiple/different matches without that exact disposition SHALL refuse before either index write. Enforce SHALL acquire reference then destination locks in the same order as production copyback, re-read and bind both pre-images under lock, archive both exact pre-images before the first CAS, remove the reference match first, then remove the destination match. Each replacement SHALL use the production checksum/canonical publication path and production read-back validator. This source-first order SHALL ensure that a destination failure cannot leave a stale reference entry able to re-enter shared through copyback.

`recompute-checksum` SHALL require an explicit `reference` or `destination` lane, mutate only that lane, preserve its raw `entries` list semantically, validate the other topology lane read-only, and record why the other lane was untouched. It SHALL archive the target lane's exact pre-image before its CAS.

The entrypoint SHALL write a bounded schema-versioned per-lane receipt after all reachable enforce read-backs. It SHALL distinguish success, provably zero-index-write refusal, and partial/committed/commit-uncertain incomplete outcomes with stable statuses and exit codes. Archive failure before the first CAS and provider errors proven to precede the first CAS SHALL be refusals. Once either lane may have been replaced, any later lane failure, lock release, post-write read-back, or receipt publication failure SHALL never claim both indexes were unchanged. Dry-run SHALL create no locks, archive/receipt directories, archive/receipt files, or index writes.

#### Scenario: Checksum-only repair preserves the selected lane and leaves its sibling untouched

- **WHEN** an otherwise production-valid destination payload has a missing or mismatched top-level checksum and an operator first previews and then enforces `recompute-checksum --lane destination` with valid private archive and receipt roots
- **THEN** dry-run changes no filesystem bytes, enforce archives the exact destination pre-image before CAS, the committed destination passes the production validator with a semantically identical and identically ordered raw `entries` list, the reference bytes are unchanged, and the receipt records the reference lane as validated but intentionally untouched

#### Scenario: One exact logical entry is removed from both lanes

- **WHEN** `remove-entry` is enforced with one selector family that resolves uniquely in reference and destination to the same production identity key and `state_id`
- **THEN** both exact pre-images are archived before the first write, the entry is removed from reference before destination, it is absent from both production-valid read-backs, each lane preserves every unrelated raw entry mapping and order, and the receipt binds both operations to per-lane pre-image and post-image digests

#### Scenario: Ambiguous, absent, or cross-lane-divergent selector refuses without index mutation

- **WHEN** a removal selector resolves to zero entries or more than one entry in a required lane, including a non-unique `(model_id, source_id, valid_time)` base tuple, or the two lane matches disagree on production identity or `state_id`
- **THEN** the entrypoint returns a stable zero-index-write refusal and writes no archive, index replacement, or receipt

#### Scenario: Explicit one-lane absence is recorded

- **WHEN** dry-run proves the selected logical entry is absent from exactly one lane and the operator repeats enforce with the corresponding explicit missing-lane flag
- **THEN** the present lane alone is archived and repaired, the absent lane stays byte-identical, and the receipt records the exceptional topology disposition instead of silently treating absence as success

#### Scenario: Structural corruption is not blessed by checksum repair

- **WHEN** the payload is malformed JSON, has an unsupported schema, invalid or unsafe entries, duplicate identity/state IDs, or exceeds byte/entry/JSON complexity limits
- **THEN** both operations refuse before archive or index mutation rather than merely recalculating a checksum

#### Scenario: Archive failure before the first CAS is a refusal

- **WHEN** enforce cannot durably write and read back every required exact pre-image archive before the first lane CAS
- **THEN** both indexes remain unchanged and the entrypoint reports a zero-index-write refusal

#### Scenario: Destination failure after reference removal is partial, not refusal

- **WHEN** reference removal commits and the destination CAS or read-back then fails
- **THEN** the entrypoint reports a partial or commit-uncertain incomplete outcome with a non-refusal exit code, records each lane's actual/uncertain state, and never repopulates reference from destination; the stale destination remains conservative while reference can no longer resurrect the entry through copyback

#### Scenario: Post-replace uncertainty never claims refusal

- **WHEN** either lane replacement may have occurred and a later lock release, provider verification, production read-back, or receipt write fails
- **THEN** the entrypoint reports a partial/committed/commit-uncertain incomplete outcome with a non-refusal exit code and emits the known bounded per-lane repair summary for operator reconciliation

#### Scenario: Repair and copyback share one lock order

- **WHEN** a repair and production copyback contend for the same reference and destination indexes
- **THEN** both acquire reference before destination, no lock-order deadlock is introduced, and per-lane pre-image checks prevent stale publication

#### Scenario: Normal publishers and copyback remain compatible

- **WHEN** existing state-index publish, refresh, strict lookup, or copyback replay paths run without invoking the repair entrypoint
- **THEN** their validation defaults, object checks, locking, CAS, payload format, and behavior remain unchanged

### Requirement: Blocked-transition predecessor evidence SHALL carry the matcher's state-index identity

The `selected_predecessor` evidence SHALL carry, when a strict warm-start transition
blocks as `block_predecessor_pending` or `block_wrong_generation`, the same identity the exact-predecessor state-index lookup uses for that candidate:
`source_id`, `valid_time` equal to the candidate cycle time, `cycle_id` naming the
producing cycle at candidate cycle time minus `lead_hours`, and `lead_hours`. Any
consumer that needs the predecessor cycle time SHALL derive it from that identity and
SHALL treat evidence whose `cycle_id` disagrees with `valid_time - lead_hours` as
malformed.

#### Scenario: Pending block reports the looked-up key

- **GIVEN** a gfs candidate at 2026-07-06T12:00Z with required lead 12 h whose exact new-generation predecessor is absent
- **WHEN** the transition evaluates to `block_predecessor_pending`
- **THEN** `selected_predecessor.valid_time` is 2026-07-06T12:00:00Z and `selected_predecessor.cycle_id` is `gfs_2026070600`
- **AND** the same values are the ones the state-index exact-predecessor key is built from

#### Scenario: Wrong-generation block reports the looked-up key

- **GIVEN** an entry at the exact predecessor key carrying an old package checksum
- **WHEN** the transition evaluates to `block_wrong_generation`
- **THEN** `selected_predecessor` carries the identical `valid_time`, `cycle_id`, and `lead_hours` as the pending case

#### Scenario: Predecessor backfill emits the producing cycle

- **GIVEN** a blocked successor whose `selected_predecessor` has `valid_time` 2026-07-06T12:00Z, `lead_hours` 12, `cycle_id` `gfs_2026070600`
- **WHEN** predecessor backfill emission runs
- **THEN** the emitted predecessor candidate is for cycle 2026-07-06T00:00Z with cycle id `gfs_2026070600`

#### Scenario: Inconsistent predecessor evidence is not emitted

- **GIVEN** a blocked successor whose `selected_predecessor.cycle_id` disagrees with `valid_time - lead_hours`
- **WHEN** predecessor backfill emission runs
- **THEN** no predecessor candidate is emitted for that record

#### Scenario: Predecessor evidence without cycle id is derived

- **GIVEN** a blocked successor whose `selected_predecessor` has `valid_time` 2026-07-06T12:00Z and `lead_hours` 12 but no `cycle_id`
- **WHEN** predecessor backfill emission runs
- **THEN** the emitted predecessor candidate is for cycle 2026-07-06T00:00Z

### Requirement: Blocked successors SHALL carry a §8.6 predecessor emission feasibility flag

When the §8.6 predecessor emitter produces records for a blocked successor, the successor's `state_evidence` SHALL carry the top-level boolean `predecessor_emission_blocked`. The flag SHALL be true when any of the successor's own skipped or truncated records carries a reason outside a closed transient allowlist, and false when all of its records are emitted or transient. The transient allowlist SHALL be exactly `predecessor_already_present`, `predecessor_backfill_active_pipeline`, `predecessor_raw_manifest_env_unwired`, and the lineage scoped-out reason only when the successor's cycle time precedes the recorded cutover valid time. Every other skip reason — including `predecessor_raw_manifest_not_ready`, `predecessor_model_not_available`, `predecessor_emission_cap_reached`, `predecessor_candidate_construction_failed`, and `predecessor_gate_failed` — SHALL set it true. The emission-cap truncation record SHALL name the successors it cut off in `successor_candidate_ids`, so those successors are flagged. The flag SHALL be orthogonal to `operator_action_required`: the gate's computation of that signal SHALL be unchanged. `predecessor_emission_blocked` SHALL survive the bounded-evidence summarization tier, including false values. Operator triage SHALL read both booleans.

#### Scenario: Missing predecessor manifest is not reported as self-healing
- **GIVEN** a blocked successor whose predecessor slot verifies ready, so `operator_action_required` is false
- **WHEN** the emitter skips its predecessor with `predecessor_raw_manifest_not_ready`
- **THEN** the successor evidence SHALL carry `predecessor_emission_blocked: true`
- **AND** the flag SHALL remain present after bounded summarization

#### Scenario: Cap truncation flags the cut-off successors
- **WHEN** the emitter reaches its emission cap before iterating a successor's pending record
- **THEN** the truncation record SHALL list that successor in `successor_candidate_ids`
- **AND** that successor's evidence SHALL carry `predecessor_emission_blocked: true`

#### Scenario: Deterministic gate failure is flagged
- **WHEN** a successor's predecessor skip reason is `predecessor_gate_failed`
- **THEN** the successor evidence SHALL carry `predecessor_emission_blocked: true`

#### Scenario: Transient skip is not flagged
- **WHEN** a successor's only record is a `predecessor_backfill_active_pipeline` skip
- **THEN** the successor evidence SHALL carry `predecessor_emission_blocked: false`

### Requirement: State snapshot index retention pruning SHALL preserve every reader decision it can affect

The state-index repair entrypoint SHALL provide a `prune-retention` operation. It SHALL use the same two-lane topology, defaults, locks, archive-before-CAS, production publisher, read-back, receipt, and exit-code contract as the other repair operations.

It SHALL accept `retention_days` (default 21) and a scheduler `cycle_lag_hours`. It SHALL refuse with a zero-index-write refusal when `cycle_lag_hours` is not provided. It SHALL also refuse with a zero-index-write refusal when `retention_days × 24` does not exceed the scheduler's maximum lookback hours plus `cycle_lag_hours` plus 48.

Each lane SHALL be planned from its own validated entries. Entries SHALL be grouped by the validated identity key's `(model_id, normalized source_id)` prefix. Generations SHALL be the reader-normalized `model_package_checksum` (absent = empty string), ordered by `(valid_time, state_id)`. Within a group, an entry SHALL be retained when any of these holds:

- its `valid_time` is at or after the group's newest `valid_time` minus `retention_days`;
- it is its generation's earliest usable entry, latest usable entry, or latest usable entry before that window start;
- it is the first entry of a maximal run of consecutive usable entries (the usable subsequence, unusable entries skipped) sharing one generation;
- it carries `cloned_from_model_id`;
- its `state_id` is named by a retained entry's `cloned_from_state_id`.

All other entries SHALL be removed from the index only, and referenced state objects SHALL NOT be deleted. Retained entries SHALL be republished as their raw mappings (excluding only the read-time injected `index_generated_at` and `object_evidence` fields, as every repair operation does) in their original relative order. Pruning an already-pruned lane with the same window and newest entries SHALL remove nothing. The reference lane SHALL be written before the destination lane. A lane with nothing to remove SHALL be left untouched and recorded as such.

For every group and every cutoff instant, pruning SHALL leave these unchanged:

- `usable_state_history_evidence.history_exists`;
- `generation_scoped_history_signal.history_exists_any_generation`, `history_exists_current_generation`, and the latest any-generation checkpoint's package checksum;
- `clone_lineage_signal` `has_lineage`, `predecessor_model_id`, and `cutover_valid_time`.

The scheduler's generation transition decision SHALL obey these rules:

- At every cutoff, it SHALL never move from a block to an admit, and never between warm-admit and cold-admit.
- At cutoffs at or after the window start, it SHALL be identical.
- Before the window start, the only permitted changes SHALL be from an admit to a block or from one block reason to another block reason.

For cutoffs at or after the window start, every generation-scoped signal field and every strict warm-start answer SHALL also be unchanged. The only exception is the evidence-only history entry counts and the nested index evidence block (checksum, counts, capacity), which no decision reads.

The preview and receipt SHALL report per lane:

- entry, JSON-node, and byte counts before and after;
- the removed count;
- a per-group removal summary;
- a digest of the removed `state_id` list.

The enforce receipt SHALL stay within the receipt size limit.

#### Scenario: History, generation, and lineage answers survive a prune

- **WHEN** an index is pruned whose groups include interleaved and rolled-back package generations, an empty-checksum generation, clone-provenance rows, a dormant group, runs of unusable rows straddling the window start, and mixed source-id spelling
- **THEN** at every cutoff one second before, at, and one second after each distinct `valid_time`, the history-existence, latest-generation-checksum, and lineage answers are identical before and after, the transition decision is identical, and in-window cutoffs return identical signal and strict warm-start answers

#### Scenario: A pruned old checkpoint fails closed instead of admitting

- **WHEN** a manual retry asks for the exact warm-start checkpoint of a cycle older than the retention window whose entry was pruned
- **THEN** strict warm start reports `state_snapshot_index_exact_checkpoint_missing` while history existence stays true, and the transition decision is a block, never a warm or cold admit

#### Scenario: Window boundary and floor

- **WHEN** one entry sits exactly at the group's newest `valid_time` minus `retention_days` and another non-anchor entry sits one second earlier
- **THEN** the first is retained and the second is removed
- **WHEN** a request's window does not exceed the maximum lookback plus cycle lag plus 48 hours, or omits the cycle lag
- **THEN** it is refused before any lock, archive, or index write

#### Scenario: Dry-run is mutation-free and enforce is archive-first

- **WHEN** an operator previews and then enforces `prune-retention`
- **THEN** the preview changes no filesystem bytes and lists every removed `state_id`, and enforce archives both exact pre-images before the first CAS, prunes reference before destination, and reads back exactly the planned raw entries

#### Scenario: Destination failure after reference prune is partial

- **WHEN** the reference prune commits and the destination CAS then fails
- **THEN** the entrypoint reports a partial incomplete outcome with the non-refusal exit code, the reference lane is pruned, and the destination lane is byte-identical

### Requirement: State snapshot index evidence SHALL expose capacity against its hard limits

`state_index_evidence()`, the renewal evidence, and every publish result SHALL carry a `capacity` object, and each `prune-retention` preview/receipt lane's `retention` block SHALL carry `capacity_before` and `capacity_after`; per-reader nested evidence blocks embedded into scheduler pass evidence SHALL NOT, to keep the pass evidence byte budget. The object SHALL contain the entry count, the JSON-node count, and the byte size, together with the corresponding hard limits. It SHALL also contain the highest utilization ratio, the `0.70` warning threshold, and a boolean `warning`. A logger warning SHALL be emitted when `warning` is true. Capacity reporting SHALL NOT make any reader or publisher fail earlier than the existing hard limits.

#### Scenario: Capacity warning at 70 percent

- **WHEN** an index's highest utilization ratio across entries, JSON nodes, and bytes is at or above 0.70
- **THEN** the evidence reports `warning: true` with the ratio, a warning is logged, and reads and publishes still succeed; below 0.70 `warning` is false

### Requirement: State snapshot index capacity SHALL be watched daily with a failing unit as the alert

The compute control host SHALL run a daily user-level oneshot unit that performs the `prune-retention` dry-run of both state index lanes. The run SHALL never pass `enforce`, and SHALL never write either index, the repair archive root or the repair receipt root. It SHALL write a bounded, owner-private receipt that records, for each lane:

- `checksum_valid`
- `entry_count_before`
- `removed_count`
- `removed_state_ids_sha256`
- the full `capacity_before` and `capacity_after` objects

The receipt SHALL exclude the removed id list and the group summaries.

The unit SHALL fail (exit non-zero) when any of the following holds:

- either lane reports `capacity.warning=true`;
- either lane reports `checksum_valid=false`;
- either lane would still carry a capacity warning after pruning;
- either lane reports zero entries;
- a lane summary is missing;
- the dry-run refuses or reports an incomplete result;
- the receipt cannot be written;
- the watch itself fails unexpectedly.

Otherwise the unit SHALL exit 0. The watch itself SHALL stay dry-run only. Since #3121 the enforce step SHALL be performed by the daily auto-prune unit (see "State index prune-retention SHALL be enforced automatically at the scheduler pass boundary"), and the manual runbook flow SHALL remain the fallback.

#### Scenario: A healthy index passes and leaves a receipt

- **WHEN** both lanes have a valid checksum, a non-zero entry count and no capacity warning
- **THEN** the unit exits 0
- **AND** the receipt carries both lanes' capacity and removal digest
- **AND** both index files are byte-identical before and after the run

#### Scenario: Capacity crossing the warning threshold fails the unit

- **WHEN** either lane's `capacity_before.warning` is true
- **THEN** the unit exits non-zero
- **AND** the receipt lists a `capacity_warning` alert for that lane

#### Scenario: A missing cycle lag fails closed

- **WHEN** `NHMS_SCHEDULER_CYCLE_LAG_HOURS` is not set
- **THEN** the unit exits non-zero with the `repair_cycle_lag_unset` refusal
- **AND** no index file is opened, and nothing is written outside the watch's own `refused` receipt

#### Scenario: An invalid checksum fails the unit

- **WHEN** either lane reports `checksum_valid=false`
- **THEN** the unit exits non-zero
- **AND** the receipt lists a `checksum_invalid` alert for that lane

#### Scenario: The watch is dry-run only

- **WHEN** the unit runs with the repair archive and repair receipt environment variables set
- **THEN** it never requests enforce
- **AND** no file appears under the archive root or the repair receipt root
- **AND** both index files are byte-identical before and after

#### Scenario: A warning that pruning cannot clear is reported distinctly

- **WHEN** either lane's `capacity_after.warning` is true
- **THEN** the unit exits non-zero
- **AND** the receipt lists `capacity_warning_unprunable` for that lane

### Requirement: The capacity watch SHALL derive its prune window from the scheduler cycle lag

The daily capacity watch SHALL compute the retention window it passes to the `prune-retention` dry-run as `max(DEFAULT_STATE_INDEX_RETENTION_DAYS, minimum_days)`. `minimum_days` is `floor_hours // 24 + 1`, the smallest whole number of days whose hours strictly exceed the prune floor (`MAX_LOOKBACK_HOURS + cycle_lag_hours + STATE_INDEX_RETENTION_STEP_BACK_HOURS`). The floor SHALL come from the same single helper that the repair's window check uses.

The cycle lag SHALL be read from `NHMS_SCHEDULER_CYCLE_LAG_HOURS`. When it is missing, not an integer, or negative, the watch SHALL use the default window, SHALL pass no lag of its own to the repair, and SHALL surface the repair's existing `repair_cycle_lag_unset` refusal (exit 2) unchanged.

Every receipt SHALL carry a top-level `retention_days_source` key. It SHALL be `default` or `derived_from_cycle_lag` on every receipt produced after the window is derived, and `null` only on a refusal that occurs before the repair module could be imported. The receipt `schema_version` SHALL stay unchanged.

#### Scenario: Normal lag keeps the default window

- **WHEN** `NHMS_SCHEDULER_CYCLE_LAG_HOURS` is 16 or 119
- **THEN** the watch uses 21 days with `retention_days_source=default`

#### Scenario: Lag at the boundary widens by one day

- **WHEN** `NHMS_SCHEDULER_CYCLE_LAG_HOURS=120` (floor 504 h, equal to 21 days)
- **THEN** the watch uses 22 days with `retention_days_source=derived_from_cycle_lag`

#### Scenario: Catch-up lag widens the window instead of refusing

- **WHEN** `NHMS_SCHEDULER_CYCLE_LAG_HOURS=294` (floor 678 h)
- **THEN** the watch uses 29 days with `retention_days_source=derived_from_cycle_lag`
- **AND** the receipt is evaluated rather than refused with `repair_retention_window_too_short`

#### Scenario: Invalid lag still refuses with the existing error

- **WHEN** `NHMS_SCHEDULER_CYCLE_LAG_HOURS` is unset, not an integer, or negative
- **THEN** the watch exits 2 with `repair_cycle_lag_unset`
- **AND** it does not exit 4

### Requirement: The capacity warning log line SHALL distinguish indexes without exposing paths

When capacity `warning` is true, the logged warning SHALL carry, in addition to the existing redacted index label, a short non-reversible fingerprint computed as a pure string hash of the index uri as received by the call site. It SHALL NOT touch the filesystem and SHALL NOT raise. It SHALL be computed only when `warning` is true. Two different indexes therefore produce different fingerprints, and a public helper SHALL return the same label so operators can map a fingerprint to an index. The line SHALL NOT contain any filesystem path or URI, and SHALL keep the `run the prune-retention repair (known-issues-state-index 8.12)` guidance. The `index` value and the `capacity` object in evidence and publish results SHALL remain unchanged. Exactly one warning SHALL still be logged per publish and per uncached load.

#### Scenario: Two indexes over threshold are distinguishable in the log

- **WHEN** both the private and the destination index are at or above the 0.70 threshold
- **THEN** their warning lines carry different `index_fp` values
- **AND** neither line contains a path
- **AND** the evidence `index` values are the same redacted labels as before

### Requirement: State index prune-retention SHALL be enforced automatically at the scheduler pass boundary

The compute control host SHALL run a daily user-level oneshot unit that performs a `prune-retention` dry-run. When either lane's `capacity_before.warning` is true, it SHALL enforce the prune. The window SHALL be `max(DEFAULT_STATE_INDEX_RETENTION_DAYS, minimum_days)`, computed from the scheduler cycle lag through the same floor helper the repair uses.

Before enforcing, the unit SHALL do all of the following:

- Refuse to touch any timer when a `node22-run-cycle-once.sh` wrapper is running.
- Stop `nhms-compute-scheduler.timer` and `nhms-scheduler-file-provider-refresh.timer`, but only those that were active.
- Wait, with a bounded wait, until both services are idle.
- Re-check the wrapper and both services.
- Require a final dry-run in which both lanes have a valid checksum and a non-zero entry count, and every lane over the warning threshold has a non-zero removal count. The same gate SHALL first be evaluated on the initial dry-run, before any timer is touched.

Every timer the unit stopped SHALL be started again exactly once before exit, whether the outcome is success, refusal, timeout, an error, or SIGTERM/SIGINT/SIGHUP. A timer the unit did not stop SHALL NOT be started.

The unit SHALL exit non-zero, without retrying, when any of the following holds:

- a wrapper is running;
- the gate fails;
- the wait times out;
- a service state cannot be determined;
- the enforce is incomplete;
- capacity is still at or above the warning threshold after pruning;
- any timer cannot be restored.

#### Scenario: Below threshold does nothing

- **WHEN** neither lane has `capacity_before.warning`
- **THEN** no timer is stopped, no enforce runs, and the unit exits 0 with `action=skip`

#### Scenario: Over threshold prunes at the pass boundary and restores the timers

- **WHEN** a lane is over the threshold, no wrapper is running, and the scheduler pass then finishes
- **THEN** the timers are stopped, the services are idle, the gate passes and the enforce runs
- **AND** both timers are active again when the unit exits 0 with `action=enforced`

#### Scenario: Any failure after freezing still restores the timers

- **WHEN** the wait times out, the gate fails, the enforce is incomplete or errors, or the unit receives SIGTERM
- **THEN** every timer the unit stopped is started again
- **AND** the unit exits non-zero

### Requirement: Strict warm-start can use a file-backed state snapshot index

The system SHALL support strict forecast warm-start state lookup without
`PsycopgStateSnapshotRepository`.

#### Scenario: Exact successor checkpoint is found

- **WHEN** strict forecast warm-start requires a checkpoint for
  `model_id + source_id + valid_time + expected cycle_id + required lead_hours`
- **THEN** the file-backed state index returns only an exact matching usable
  state snapshot
- **AND** returned evidence includes state URI, checksum, source identity,
  producing cycle, lead hours, valid time, model package lineage, and index
  schema version.

#### Scenario: Missing checkpoint fails closed

- **WHEN** the exact successor checkpoint is missing, unusable, has a checksum
  mismatch, has missing or wrong expected cycle/lead lineage, or belongs to a
  different model/source/time
- **THEN** scheduler blocks the candidate with strict warm-start evidence
- **AND** it does not fall back to latest usable state in DB-free mode.

#### Scenario: Overlapping valid-time checkpoints remain distinct

- **WHEN** two state-save outputs share `model_id + source_id + valid_time` but
  were produced by different cycles or lead hours
- **THEN** their state IDs, object keys, and file-index identities remain
  distinct
- **AND** strict warm-start selects the checkpoint matching the requested lead
  and expected producer cycle.

#### Scenario: State index writes are manifest-last

- **WHEN** state snapshot index data is produced or refreshed for scheduler use
- **THEN** referenced state objects exist before the index is published
- **AND** the index manifest is written last with checksum/generation evidence.

### Requirement: Downstream state save remains compatible

The system SHALL keep downstream state-save outputs compatible with the
file-backed index without requiring compute nodes to write to PostgreSQL.

#### Scenario: State-save output can refresh the file index

- **WHEN** a downstream `state_save_qc` stage produces a usable checkpoint
- **THEN** the DB-free pipeline can update or stage a file-index record for that
  checkpoint
- **AND** subsequent scheduler passes can discover it without `DATABASE_URL`.

#### Scenario: Same-checksum state-save rerun repairs lineage metadata

- **WHEN** a DB-free state-save rerun sees an existing state object with the
  same checksum but missing or stale source/cycle/lead/package metadata
- **THEN** it updates the file-index metadata without rewriting the state object
- **AND** the repaired record must pass QC before strict warm-start can use it.

#### Scenario: State-save command runs without PostgreSQL

- **WHEN** `state_save_qc` runs under DB-free scheduler mode
- **THEN** it does not require `DATABASE_URL` or
  `PsycopgStateSnapshotRepository`
- **AND** it writes a file-index record or staged index update with checksum,
  validity, source/cycle/lead identity, package lineage, and bounded evidence.

### Requirement: State-index history is generation-scoped

The system SHALL scope forecast state-index continuity checks to the current
model generation so that old-generation checkpoints do not count as
current-generation warm-start history, while remaining readable for audit
and rollback.

#### Scenario: Same-generation exact predecessor admits warm continuation

- **WHEN** the candidate's model generation equals the current
  registry-canonical generation AND an exact state checkpoint of the same
  generation exists at the expected predecessor cycle / lead
- **THEN** scheduler selects `warm_continue` and admits submission
- **AND** evidence records `generation`, `transition_decision=warm_continue`,
  and the `selected_predecessor` identity.

#### Scenario: Old-generation checkpoints do not block declared cold start

- **WHEN** scheduler executes a `cold_declared_cutover` at
  `effective_cycle_utc`
- **THEN** old-generation state entries for the same `model_id` remain
  readable for audit and rollback
- **AND** they do NOT satisfy exact-predecessor warm-start
- **AND** the cold-start decision succeeds without touching old-generation
  objects.

#### Scenario: Wrong-generation checkpoint never satisfies strict warm-start

- **WHEN** strict warm-start searches for a predecessor and finds a checkpoint
  whose generation differs from the candidate's
- **THEN** the checkpoint is treated as unusable
- **AND** scheduler blocks with a `block_wrong_generation` reason
- **AND** does not fall back to latest usable state across generations.

### Requirement: Cold start for truly new model

The system SHALL admit cold start exactly once for a `model_id` that has no
prior state-index history across ANY generation; subsequent cycles of the
same generation require an exact predecessor and fail closed if absent.

#### Scenario: New model cold-starts once at earliest selected cycle

- **WHEN** a `model_id` has no state-index entries in any generation
- **THEN** scheduler admits `cold_new_model` at the earliest selected source
  cycle
- **AND** evidence records `transition_decision=cold_new_model`,
  `cold_start_reason=no_prior_history`, and `selected_predecessor=null`.

#### Scenario: Subsequent cycles of a new model require exact predecessor

- **WHEN** after a `cold_new_model` at cycle T0, scheduler evaluates cycle
  T1 = T0 + source cadence for the same `model_id` in the same generation
- **THEN** it requires an exact predecessor checkpoint at T0 with the same
  generation
- **AND** blocks with `block_predecessor_pending` (typed reason
  `state_snapshot_index_prior_checkpoint_missing_after_history`) if the
  predecessor is absent, identifying the required predecessor identity in
  evidence
- **AND** does NOT cold-start again on the missing predecessor.

### Requirement: Predecessor-aware backfill selection

The system SHALL make backfill cycle selection predecessor-aware: a
successor cycle is not attempted while its required predecessor is missing
and the raw manifest for the predecessor exists.

#### Scenario: Predecessor selected before successor

- **WHEN** cycle T is blocked because the required predecessor
  (T minus source cadence — 12h for 00/12 sources) checkpoint or journal is
  missing AND the raw manifest for the predecessor exists
- **THEN** scheduler emits a predecessor-select candidate for the predecessor
  and defers T with a `block_predecessor_pending` reason
- **AND** T is neither submitted nor permanently failed while the predecessor
  is pending.

#### Scenario: Backfill respects generation identity

- **WHEN** scheduler selects a backfill predecessor for cycle T of generation
  G
- **THEN** the predecessor must be of the same generation G
- **AND** a candidate predecessor from a different generation is refused with
  a `generation_mismatch` reason.

### Requirement: Stale-lineage journal entries do not suppress backfill

The system SHALL quarantine completed / failed journal entries whose recorded
predecessor identity does not match the required predecessor of the current
generation from canonical readiness scoring, while preserving them as
immutable audit entries.

#### Scenario: Stale-lineage entries are quarantined

- **WHEN** the journal contains a completed cycle-T entry whose recorded
  predecessor identity does not match the required predecessor for T of the
  current generation
- **THEN** scheduler treats T as not-canonical-ready
- **AND** the correct backfill selection is not suppressed
- **AND** the stale entry remains readable as an immutable audit entry.

#### Scenario: Broad env override does not loosen generation semantics

- **WHEN** `NHMS_REQUIRE_FORECAST_WARM_START=false` is set
- **THEN** scheduler still requires a valid declaration for a
  `package_changed` transition, an exact predecessor within one generation,
  and refuses a wrong-generation checkpoint as usable
- **AND** the env only affects optional warm-start hints, not the transition
  contract.

### Requirement: Every state-index publish SHALL NOT persist read-time injected fields

Every state snapshot index publish SHALL NOT persist the `index_generated_at` and `object_evidence` fields that
validation injects in memory on read. This covers both lanes, private and shared, and every publish path: snapshot
upsert, usable-flag update, scheduler file-provider refresh renewal, copyback, repair and retention prune. Readers
that compare a persisted index against a planned one (copyback merge, repair read-back) SHALL keep stripping these
fields on read, because legacy files may still carry them. Reads SHALL keep
injecting both fields in memory, so read-side consumers are unchanged. An index that already persists either field
SHALL still validate, and SHALL be written without them on its next publish.

#### Scenario: A usable-flag update does not re-persist read-time fields

- **WHEN** an operator or the scheduler sets the usable flag on an entry of an index that was loaded with the fields injected
- **THEN** the published index entries carry neither `index_generated_at` nor `object_evidence`
- **AND** for entries that carry every normalized key, the index's json node count equals that of the same entries published by copyback

#### Scenario: A legacy index carrying the fields is cleaned on its next publish

- **WHEN** a persisted index whose entries carry `index_generated_at` and `object_evidence` is read and then republished by any publish path
- **THEN** the read succeeds with both fields present in memory
- **AND** the republished entries no longer persist either field

### Requirement: The predecessor emitter SHALL NOT emit a predecessor that its state decision blocks

Before admitting a predecessor candidate — after its strict gate has passed — the predecessor emitter SHALL obtain the predecessor's state decision from the same state read and state decider the main candidate loop uses. When that decision's action is `blocked`, the predecessor SHALL NOT be emitted: it SHALL be added to the pass's blocked candidates with the decision's reason and evidence and the predecessor-backfill marker, and the emission record SHALL be `status` `blocked` with the decision's reason and `blocked_by` `state_decision`. Such a record SHALL NOT set `predecessor_emission_blocked` on the successor row.

When the decision is a manual-retry request (action `retry`, reason `manual_retry_requested`), the predecessor SHALL NOT be emitted and the record SHALL be `skipped` with reason `predecessor_manual_retry_not_emittable`, which is not a transient skip reason. An absent decision, and every decision whose action is neither `blocked` nor a manual-retry request, SHALL leave the emission unchanged. The checks that precede admission (lineage scope, duplicate, active pipeline, raw manifest, the strict gate) SHALL keep their precedence and their records. When the state decision cannot be obtained because the read raises, the predecessor SHALL NOT be emitted and the record SHALL be `skipped` with reason `predecessor_state_decision_failed`, which is not a transient skip reason. When no state provider is available the emitter SHALL behave as without this requirement.

#### Scenario: A permanently failed predecessor outside the window is not re-run

- **WHEN** a selected cycle is held for its missing exact predecessor checkpoint, the predecessor cycle has left the scheduler's window, its raw manifest is present, and its convert row is `permanently_failed`
- **THEN** no candidate of the predecessor cycle is emitted and no job is submitted for it in any pass
- **AND** each of its members is a blocked candidate with reason `permanent_failure_guard` and decision `permanent_failure`, and the emission record is `blocked` / `permanent_failure_guard` with `blocked_by` `state_decision`

#### Scenario: The operator surfaces name the failed predecessor

- **WHEN** passes of that shape are read by the no-progress tracker, the stall probe and `list-operator-actions`
- **THEN** the tracker counts `blocked:permanent_failure_guard` for the predecessor's members, the probe's verdict is `submission_stalled` with a stuck line for the predecessor cycle, and the listing lists the predecessor's `permanent_failure` rows

#### Scenario: Earlier checks keep their precedence

- **WHEN** the predecessor's raw manifest is not ready, or its strict gate is not ready, or it has an active pipeline
- **THEN** the record is the one that check writes today and the state decision is not read

#### Scenario: A predecessor that is not blocked is emitted as before

- **WHEN** the predecessor's state decision is absent, an automatic retry, a skip, or a terminal decision whose state entry has not landed
- **THEN** the predecessor is emitted exactly as without this requirement

#### Scenario: A marked predecessor outside the window is not emitted

- **WHEN** the operator has marked the failed predecessor for a manual retry after it left the window, so that its state decision is a manual-retry request
- **THEN** the predecessor is not emitted, the record is `skipped` / `predecessor_manual_retry_not_emittable`, and the successor row's `predecessor_emission_blocked` is true

#### Scenario: A failing state read does not emit

- **WHEN** reading the predecessor's state decision raises
- **THEN** the predecessor is not emitted, the record is `skipped` / `predecessor_state_decision_failed`, and the successor row's `predecessor_emission_blocked` is true
