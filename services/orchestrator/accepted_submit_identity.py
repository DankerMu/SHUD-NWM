from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from packages.common import status_vocab as _vocab

from .accepted_submit_cohort import (
    _MEMBER_FIELDS as _MEMBER_FIELDS,
)
from .accepted_submit_cohort import (
    FORECAST_COHORT_STAGE_ALIASES,
    MAX_FORECAST_COHORT_MEMBERS,
    canonical_forecast_cohort_members,
    canonical_forecast_stage,
    forecast_cohort_digest,
    forecast_cohort_identity_is_valid,
    is_forecast_cohort_stage_name,
    ordered_cohort_members,
)
from .retry_identity import RETRY_ATTEMPT_FLOORS_FIELD, normalize_retry_attempt_floors

MAX_ACCEPTED_SUBMIT_TEXT_LENGTH = 256
ACCEPTED_SUBMIT_CONTRACT_VERSION = "nhms.accepted_submit.v1"
ACCEPTED_SUBMIT_CONTRACT_VERSION_FIELD = "accepted_submit_contract_version"

#: Attempt-scoped immutable binding provenance (#1850 round 2 / Fix A). Every
#: successful typed accepted-submit bind records exactly one legal source and,
#: for accounting-evidenced binds, a strict aware-UTC canonical sacct ``Submit``.
#: These are immutable for ONE bound attempt but are NOT cross-attempt identity:
#: a clean reservation and a reclaim/new attempt clear both, and they are never
#: cross-submission equality identity.
SLURM_BINDING_SOURCE_FIELD = "slurm_binding_source"
SLURM_ACCOUNTING_SUBMITTED_AT_FIELD = "slurm_accounting_submitted_at"
SLURM_BINDING_SOURCES = frozenset(
    {
        "gateway_submit",
        "slurm_exact_comment",
        "slurm_name_window_unique",
    }
)
#: The current accepted-submit reconciliation source that a later
#: ``matched_bound`` transition must derive from immutable binding provenance
#: instead of a factory default. The name-window fallback is the only lane that
#: restores ``slurm_name_window_unique``; every other bind lane (ordinary
#: gateway submit, exact-comment recovery, and pre-change rows that carry no
#: binding provenance) keeps the exact-comment current source.
SLURM_BINDING_SOURCE_TO_CURRENT_SOURCE = {
    "gateway_submit": "slurm_exact_comment",
    "slurm_exact_comment": "slurm_exact_comment",
    "slurm_name_window_unique": "slurm_name_window_unique",
}


def matched_bound_reconciliation_source(binding_source: str | None) -> str:
    """Map immutable binding provenance to the legal current ``matched_bound`` source.

    Centralized (Fix B) so the real terminal projection, the defer/restore
    path, and every ``AcceptedSubmitTransition.accounting("matched_bound", ...)``
    producer derive the current source from the SAME mapping. ``None`` /
    missing legacy provenance maps to exact-comment, matching the factory
    default for pre-change rows that never recorded binding provenance.
    """

    if binding_source in SLURM_BINDING_SOURCE_TO_CURRENT_SOURCE:
        return SLURM_BINDING_SOURCE_TO_CURRENT_SOURCE[binding_source]
    return "slurm_exact_comment"


def bind_replay_is_idempotent(
    durable_row: Mapping[str, Any],
    *,
    derived_binding_source: str,
    canonical_accounting_submit: str | None,
    same_lane: bool,
) -> bool:
    """Return whether a typed bind commit replay equals the durable bind.

    Centralized (round 4 / Fix C) so the commit's idempotent decision has ONE
    definition and never scatters compatibility special cases:

    - A NEW durable row carries both binding-provenance fields, so the replay
      is idempotent only when the derived binding source AND the canonical
      accounting Submit (for the fallback) match the durable values exactly, on
      top of the same reconciliation tuple lane.
    - A LEGACY v1 row missing BOTH additive fields stays read-compatible: an
      ordinary or exact-comment same-lane replay remains idempotent and
      zero-write, and is NEVER backfilled/minted with provenance by the replay.
      A name-window replay on a missing-fields row is never idempotent (the
      name-window source is this PR's addition; a missing-fields row cannot be
      a legal fallback bind), and any single-field/partial/contradictory
      provenance or canonical conflict is never idempotent.
    """

    if not same_lane:
        return False
    # Key-absence must be distinguished from an explicit ``None`` value: a
    # post-change bind ALWAYS carries BOTH keys (the canonical is None-valued
    # for the gateway/exact-comment lanes, never missing), while a pre-change
    # v1 row carries NEITHER key. A row with exactly one key present is a
    # partial/corrupt shape and is never idempotent.
    missing = object()
    expected_binding_source = durable_row.get(SLURM_BINDING_SOURCE_FIELD, missing)
    expected_canonical = durable_row.get(SLURM_ACCOUNTING_SUBMITTED_AT_FIELD, missing)
    if expected_binding_source is missing and expected_canonical is missing:
        # Pre-change v1 row: both additive fields absent. Read-compatible for
        # the two lanes that existed before this PR; a name-window replay can
        # never be idempotent on a missing-fields row (the name-window source
        # is this PR's addition and such a row cannot be a legal fallback bind).
        return derived_binding_source in {"gateway_submit", "slurm_exact_comment"}
    if expected_binding_source is missing or expected_canonical is missing:
        # Single-field-only partial shape: never idempotent.
        return False
    return (
        expected_binding_source == derived_binding_source
        and expected_canonical == canonical_accounting_submit
    )


def binding_source_for_transition(
    *,
    submit_outcome: str,
    reconciliation_decision: str | None,
    reconciliation_source: str,
) -> str | None:
    """Return the one legal attempt-scoped binding source for a typed bind shape.

    Centralized (Fix A, round 2): the typed commit derives binding provenance
    from the transition shape, never from caller-forgeable transition fields
    (which were removed). The lanes are:
      - ordinary accepted submit (decision ``None``) -> ``gateway_submit``;
      - exact-comment ``matched_bound`` -> ``slurm_exact_comment``;
      - name-window ``matched_bound`` -> ``slurm_name_window_unique``.
    Every other shape (pre-outcome, rejected, timeout, held/defer/release)
    yields ``None`` — such transitions never mint binding provenance.

    Returns ``None`` for shapes that must NOT mint provenance, so callers can
    distinguish "no provenance for this transition" from an invalid shape.
    """

    if submit_outcome == "accepted" and reconciliation_decision is None:
        return "gateway_submit"
    if submit_outcome == "accepted" and reconciliation_decision == "matched_bound":
        if reconciliation_source == "slurm_name_window_unique":
            return "slurm_name_window_unique"
        return "slurm_exact_comment"
    return None

ACCEPTED_SUBMIT_OUTCOMES = frozenset({"accepted", "submit_result_ambiguous", "rejected"})
ACCEPTED_RECONCILIATION_DECISIONS = frozenset(
    {
        "accounting_unavailable",
        "absence_deferred",
        "absence_retry_permitted",
        "identity_mismatch_blocked",
        # Convergence exit for a reserved-unbound row whose identity stayed
        # unverifiable for the configured number of consecutive reconcile
        # passes: the reservation is abandoned instead of wedging the cycle.
        "identity_mismatch_released",
        "matched_bound",
        "multiple_matches_blocked",
        # Operator-verified absence (#1564): a file-journal-only typed demotion
        # of the comment-unobservable held shape. Distinct from the automatic
        # decision; accepted as a reclaimable absence by the two reclaim doors.
        "operator_verified_absence",
    }
)
IDENTITY_MISMATCH_BLOCKED_DECISION = "identity_mismatch_blocked"
IDENTITY_MISMATCH_RELEASED_DECISION = "identity_mismatch_released"
OPERATOR_VERIFIED_ABSENCE_DECISION = "operator_verified_absence"
#: The only decisions allowed to carry a non-zero consecutive-blocked counter.
_IDENTITY_STREAK_DECISIONS = frozenset(
    {IDENTITY_MISMATCH_BLOCKED_DECISION, IDENTITY_MISMATCH_RELEASED_DECISION}
)
ACCEPTED_RECONCILIATION_REASON_CLASSES = frozenset(
    {
        "accounting_authority_unproven",
        "bounded_output_bytes_saturated",
        "bounded_output_rows_saturated",
        # The cluster's accounting does not store the sbatch comment, so no comment
        # query can ever prove absence (#1116).
        "comment_accounting_unproven",
        "coverage_incomplete",
        "process_unavailable",
    }
)
ACCEPTED_RESTART_STAGES = frozenset({"forecast", "state_save_qc"})
ACCEPTED_PROJECTION_OUTCOMES = frozenset({"succeeded", "failed", "unverified"})
ACCEPTED_SUBMIT_MASTER_STATUSES = (_vocab.PIPELINE_JOB_STATUSES - {"skipped"}) | _vocab.PIPELINE_JOB_INTERNAL_STATUSES
ACCEPTED_PROJECTION_FIELDS = frozenset(
    {
        "array_task_id",
        "array_task_outcome",
        "candidate_id",
        "model_id",
        "native_shud_resubmitted",
        "restart_stage",
        "run_id",
    }
)

INIT_STATE_IDENTITY_FIELD = "init_state_identities"
#: Models of this cohort whose submission is a §8.7 quarantine RERUN (#1157).
#: Written once at reservation from the basins' quarantine retry decision; it
#: is what lets the breaker tell "a convergence attempt already failed" apart
#: from "an unrelated whitelisted resubmit happened to re-record the token".
QUARANTINE_RERUN_PROVENANCE_FIELD = "journal_predecessor_quarantine_rerun_model_ids"
#: The candidate-state decision whose reruns carry the provenance stamp.
JOURNAL_PREDECESSOR_QUARANTINE_RETRY_DECISION = "retry_journal_predecessor_identity_mismatch"
#: ... and the §8.7 breaker's blocked decision, as a confirmation names it.
#: Parallel literal of ``scheduler_generation.OPERATOR_REENTRY_BREAKER_DECISION``
#: (this module is below the scheduler in the import order and must not import it),
#: exactly like ``STRICT_WARM_START_BUDGET_BLOCKED_DECISION`` below.
JOURNAL_PREDECESSOR_QUARANTINE_BLOCKED_DECISION = "blocked_journal_predecessor_identity_quarantine"
#: Models of this cohort the scheduler restarted through the output-absence
#: recompute channel (#3478).  Same capture-once reservation shape as the
#: quarantine provenance; it is what the channel's own per-candidate-cycle cap
#: counts, because nothing else on a forecast master tells a recompute apart
#: from an ordinary, manual or quarantine retry.
MISSING_OUTPUT_RECOMPUTE_PROVENANCE_FIELD = "missing_output_recompute_model_ids"
#: The candidate-state decision whose submissions carry that stamp, and the one
#: the cap is keyed on.  Parallel literal of the decision
#: ``scheduler_state_failure._missing_forecast_output_recompute_evidence`` emits
#: (this module is below the scheduler in the import order).
MISSING_FORECAST_OUTPUT_RECOMPUTE_DECISION = "retry_missing_forecast_output"
#: Models of this cohort whose submission RE-ENTERS a spent strict warm-start
#: retry budget on an operator confirmation (#1768, round 3 r3-02).  Same
#: capture-once reservation shape as the quarantine provenance; it is the pin a
#: budget confirmation is compared with, because the stage-scoped attempt does
#: not move when the re-entry mints under a different job-id prefix.
BUDGET_REENTRY_PROVENANCE_FIELD = "strict_warm_start_budget_reentry_model_ids"
#: The retry decision a confirmed budget re-entry is FIRST emitted as.  Named
#: for readers, but deliberately NOT the budget stamp's key: the scheduler may
#: reclassify the retry afterwards (r1 c-03), so the stamp keys on the surviving
#: confirmation block below instead.
STRICT_WARM_START_TERMINAL_RETRY_DECISION = "retry_strict_warm_start_terminal_init_state_mismatch"
#: ... and the blocked decision its ``operator_reentry_confirmation`` names.
STRICT_WARM_START_BUDGET_BLOCKED_DECISION = "blocked_strict_warm_start_init_state_mismatch"
INIT_STATE_IDENTITY_ENTRY_FIELDS = frozenset(
    {
        "array_task_id",
        "model_id",
        "init_state_id",
        "init_state_checksum",
        "init_state_uri",
        "init_state_valid_time",
    }
)
_INIT_STATE_IDENTITY_REQUIRED_FIELDS = ("model_id", "init_state_id")
_INIT_STATE_IDENTITY_OPTIONAL_FIELDS = (
    "init_state_checksum",
    "init_state_uri",
    "init_state_valid_time",
)

ACCEPTED_SUBMIT_MASTER_IMMUTABLE_FIELDS = (
    ACCEPTED_SUBMIT_CONTRACT_VERSION_FIELD,
    "job_id",
    "run_id",
    "cycle_id",
    "source_id",
    "cycle_time",
    "job_type",
    "stage",
    "model_id",
    "array_task_id",
    "candidate_id",
    "idempotency_key",
    "slurm_comment",
    "cohort_members",
    "cohort_digest",
    "restart_stage",
    "native_shud_resubmitted",
    "expected_slurm_user",
    "expected_slurm_account",
    "slurm_ownership_required",
    "submission_attempt",
    "submission_attempt_started_at",
)

ACCEPTED_SUBMIT_MASTER_ORDINARY_UPSERT_FIELDS = (
    *ACCEPTED_SUBMIT_MASTER_IMMUTABLE_FIELDS,
    "slurm_job_id",
    "status",
    "submitted_at",
    "started_at",
    "finished_at",
    "exit_code",
    "retry_count",
    "manual_retry_marker",
    "previous_job_id",
    "error_code",
    "error_message",
    "log_uri",
    "submit_outcome",
    "reconciliation_source",
    "reconciliation_decision",
    "reconciliation_reason_class",
    "matched_slurm_job_id",
    "candidate_projections",
    "cancellation_receipt_recorded",
    "identity_blocked_streak",
    # Attempt-scoped binding provenance (#1850 Fix A). Immutable for one bound
    # attempt but NOT cross-attempt identity, so they are deliberately NOT in
    # ``ACCEPTED_SUBMIT_MASTER_IMMUTABLE_FIELDS``; including them here lets the
    # ordinary upsert's frozen-state check refuse any mutation/drop on an
    # existing bound row, exactly like the rest of the closed master state.
    SLURM_BINDING_SOURCE_FIELD,
    SLURM_ACCOUNTING_SUBMITTED_AT_FIELD,
    # Captured once at reservation time and never rewritten afterwards
    # (#1183), so the frozen ordinary-upsert table owns it like the rest of
    # the master's durable authority state.
    INIT_STATE_IDENTITY_FIELD,
    # Same capture-once shape (#1157): the §8.7 quarantine-rerun provenance is
    # decided by the basins this reservation was built from and must never be
    # rewritten afterwards, or the breaker could be armed retroactively.
    QUARANTINE_RERUN_PROVENANCE_FIELD,
    # Same capture-once shape (r3-02): a rewritten budget re-entry stamp would
    # move the confirmation pin after the fact.
    BUDGET_REENTRY_PROVENANCE_FIELD,
    # Same capture-once shape (#3478): a rewritten recompute stamp would move the
    # recompute cap's count after the fact.  Not cross-attempt identity, so NOT in
    # ``ACCEPTED_SUBMIT_MASTER_IMMUTABLE_FIELDS``: a reclaim whose request carries
    # another decision must still match the master it reclaims.
    MISSING_OUTPUT_RECOMPUTE_PROVENANCE_FIELD,
    # Same capture-once shape (#2542): the per-member floors the reconcile
    # charges from; a rewritten list would re-bill members after the fact.
    RETRY_ATTEMPT_FLOORS_FIELD,
)

# The derived per-model row's own frozen evidence (#1187). Deliberately
# minimal: a candidate row owns no master authority state, only the single
# lineage entry copied out of the master map at projection time, and that entry
# is exactly as un-rewritable as the master's map it came from.
ACCEPTED_SUBMIT_CANDIDATE_IMMUTABLE_FIELDS = (INIT_STATE_IDENTITY_FIELD,)


class AcceptedSubmitEvidenceError(ValueError):
    """Typed canonical accepted-submit evidence validation failure."""

    def __init__(self, reason: str, *, field: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.field = field


@dataclass(frozen=True)
class AcceptedSubmitCommitResult:
    """Typed result for one attempt-scoped accepted-submit journal mutation."""

    outcome: str
    row: Mapping[str, Any] | None = None

    @property
    def committed(self) -> bool:
        return self.outcome in {"applied", "idempotent"}

    @property
    def wrote(self) -> bool:
        return self.outcome == "applied"


@dataclass(frozen=True)
class AcceptedSubmitTransition:
    """One complete accepted-submit evidence transition.

    Every transition replaces the accounting tuple as a unit. A ``None`` tuple
    therefore means CLEAR, never "leave the previous attempt unchanged".

    ``identity_blocked_streak`` rides the same atomic replacement: it defaults to
    zero so every non-blocked transition (bind, absence retry, a new reserved
    attempt) resets the consecutive-blocked counter without a scattered clear.
    """

    submit_outcome: str | None
    reconciliation_source: str | None = None
    reconciliation_decision: str | None = None
    matched_slurm_job_id: str | None = None
    reconciliation_reason_class: str | None = None
    status: str | None = None
    identity_blocked_streak: int = 0
    # NOTE (#1850 round 2): binding provenance is NOT a transition field. The
    # typed commit owns the attempt-scoped immutable binding provenance
    # (`slurm_binding_source` / `slurm_accounting_submitted_at` on the durable
    # row) and derives it centrally from the transition shape plus the single
    # canonical accounting Submit keyword. Keeping it out of the transition
    # eliminates the duplicate-authority hole where a forged transition could
    # contradict the commit's canonical input.

    def __post_init__(self) -> None:
        if type(self.identity_blocked_streak) is not int or self.identity_blocked_streak < 0:
            raise ValueError("identity blocked streak must be a non-negative integer")
        if self.submit_outcome is None:
            if (
                self.reconciliation_source is not None
                or self.reconciliation_decision is not None
                or self.matched_slurm_job_id is not None
                or self.reconciliation_reason_class is not None
                or self.status != "reserved"
                or self.identity_blocked_streak != 0
            ):
                raise ValueError("pre-outcome transition must begin one reserved attempt")
            return
        if self.submit_outcome not in ACCEPTED_SUBMIT_OUTCOMES:
            raise ValueError("invalid accepted-submit outcome transition")
        decision = self.reconciliation_decision
        if decision is None:
            if (
                self.reconciliation_source is not None
                or self.matched_slurm_job_id is not None
                or self.reconciliation_reason_class is not None
            ):
                raise ValueError("accounting tuple must be cleared together")
            return
        if decision not in ACCEPTED_RECONCILIATION_DECISIONS:
            raise ValueError("invalid accepted-submit accounting decision")
        if self.reconciliation_source == "slurm_name_window_unique":
            # The comment-less name-window fallback (#1565) is the only
            # producer of this source, and it may only ever bind: every other
            # accounting decision stays exact-comment sourced.
            if decision != "matched_bound":
                raise ValueError("name-window fallback source requires matched_bound")
        elif self.reconciliation_source != "slurm_exact_comment":
            raise ValueError("accounting transition requires exact-comment source")
        if decision == "matched_bound":
            if not isinstance(self.matched_slurm_job_id, str) or not self.matched_slurm_job_id.isdigit():
                raise ValueError("matched accounting transition requires a Slurm job id")
        elif self.matched_slurm_job_id is not None:
            raise ValueError("blocked accounting transition cannot carry a matched Slurm job id")
        if decision == IDENTITY_MISMATCH_RELEASED_DECISION and self.status != "reservation_lost":
            raise ValueError("identity released transition must abandon the reservation")
        if decision not in _IDENTITY_STREAK_DECISIONS and self.identity_blocked_streak != 0:
            raise ValueError("identity blocked streak belongs to identity-mismatch transitions")
        reason_class = self.reconciliation_reason_class
        if reason_class is not None:
            if decision != "accounting_unavailable":
                raise ValueError("accounting reason class requires accounting_unavailable")
            if reason_class not in ACCEPTED_RECONCILIATION_REASON_CLASSES:
                raise ValueError("invalid accepted-submit accounting reason class")

    @classmethod
    def begin_attempt(cls) -> AcceptedSubmitTransition:
        return cls(None, status="reserved")

    @classmethod
    def timeout(cls, *, status: str = "reserved") -> AcceptedSubmitTransition:
        return cls("submit_result_ambiguous", status=status)

    @classmethod
    def accepted(cls, *, status: str | None = None) -> AcceptedSubmitTransition:
        return cls("accepted", status=status)

    @classmethod
    def rejected(cls, *, status: str = "submission_failed") -> AcceptedSubmitTransition:
        return cls("rejected", status=status)

    @classmethod
    def accounting(
        cls,
        decision: str,
        *,
        submit_outcome: str,
        matched_slurm_job_id: str | None = None,
        reconciliation_reason_class: str | None = None,
        status: str | None = None,
        identity_blocked_streak: int = 0,
        reconciliation_source: str = "slurm_exact_comment",
    ) -> AcceptedSubmitTransition:
        return cls(
            submit_outcome=submit_outcome,
            reconciliation_source=reconciliation_source,
            reconciliation_decision=decision,
            matched_slurm_job_id=matched_slurm_job_id,
            reconciliation_reason_class=reconciliation_reason_class,
            status=status,
            identity_blocked_streak=identity_blocked_streak,
        )


def apply_accepted_submit_transition(
    row: Mapping[str, Any], transition: AcceptedSubmitTransition
) -> dict[str, Any]:
    """Apply a typed transition, replacing the accounting tuple atomically."""

    transitioned = dict(row)
    transitioned.update(
        {
            "submit_outcome": transition.submit_outcome,
            "reconciliation_source": transition.reconciliation_source,
            "reconciliation_decision": transition.reconciliation_decision,
            "matched_slurm_job_id": transition.matched_slurm_job_id,
            "reconciliation_reason_class": transition.reconciliation_reason_class,
            "identity_blocked_streak": transition.identity_blocked_streak,
        }
    )
    # #1850 Fix A/B: binding provenance is NOT a transition field, so every
    # accounting transition (submit-evidence, defer, runtime, terminal,
    # cancellation, demotion, projection) PRESERVES the prior attempt's
    # binding provenance by default. Only a clean reservation / reclaim (which
    # null the fields directly on the row) clears it; only the typed commit
    # mints it. A later transition that reasserts ``matched_bound`` restores
    # the legal current source from the centralized mapping at the caller.
    if transition.status is not None:
        transitioned["status"] = transition.status
    return transitioned


def accepted_submit_pipeline_job_model_id(
    *,
    supports_accepted_submit_reconcile: bool,
    stage: Any,
    job_type: Any,
    model_id: str | None,
) -> str | None:
    """Keep canonical forecast cohort masters model-less on every write path."""

    if supports_accepted_submit_reconcile and is_forecast_cohort_stage_name(stage, job_type):
        return None
    return model_id


def accepted_submit_row_kind(row: Mapping[str, Any]) -> str | None:
    """Classify legal forecast master evidence and candidate task rows."""

    if not is_forecast_cohort_stage_name(row.get("stage"), row.get("job_type")):
        return None
    return _accepted_submit_structural_row_kind(row)


def _accepted_submit_structural_row_kind(row: Mapping[str, Any]) -> str | None:
    """Classify durable authority shape independently of mutable stage fields.

    Legality is checked separately by :func:`normalize_accepted_submit_evidence`.
    Keeping classification structural prevents an invalid stage update from
    making a persisted master disappear from its authority contract.
    """

    master_markers = (
        "cohort_digest",
        "cohort_members",
        "expected_slurm_account",
        "expected_slurm_user",
        "matched_slurm_job_id",
        "reconciliation_decision",
        "reconciliation_source",
        "slurm_comment",
    )
    if any(row.get(key) not in (None, "", (), []) for key in master_markers):
        return "master"
    run_id = str(row.get("run_id") or "")
    job_id = str(row.get("job_id") or "")
    candidate_id = str(row.get("candidate_id") or "")
    if (
        run_id.startswith("cycle_")
        and job_id.startswith(f"job_{run_id}_forecast")
        and candidate_id == run_id
    ):
        return "master"
    if row.get("model_id") not in (None, "") and (
        type(row.get("array_task_id")) is int or row.get("candidate_id") not in (None, "")
    ):
        return "candidate"
    return None


def accepted_submit_master_identity_is_structural(row: Mapping[str, Any]) -> bool:
    """Return whether durable fields identify a master regardless of stage."""

    return _accepted_submit_structural_row_kind(row) == "master"


def accepted_submit_master_immutable_identity(row: Mapping[str, Any]) -> dict[str, Any]:
    """Return the canonical authority identity of one valid versioned master."""

    normalized = normalize_accepted_submit_evidence(row)
    if accepted_submit_row_kind(normalized) != "master":
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid",
            field="accepted_submit_row_kind",
        )
    return {
        field: normalized.get(field)
        for field in ACCEPTED_SUBMIT_MASTER_IMMUTABLE_FIELDS
    }


def accepted_submit_master_ordinary_upsert_state(row: Mapping[str, Any]) -> dict[str, Any]:
    """Return all master authority state forbidden to ordinary upsert transitions."""

    normalized = normalize_accepted_submit_evidence(row)
    if accepted_submit_row_kind(normalized) != "master":
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid",
            field="accepted_submit_row_kind",
        )
    return {
        field: normalized.get(field)
        for field in ACCEPTED_SUBMIT_MASTER_ORDINARY_UPSERT_FIELDS
    }


def accepted_submit_candidate_immutable_evidence(row: Mapping[str, Any]) -> dict[str, Any]:
    """Return the frozen evidence of one derived per-model accepted-submit row."""

    normalized = normalize_accepted_submit_evidence(row)
    if accepted_submit_row_kind(normalized) != "candidate":
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid",
            field="accepted_submit_row_kind",
        )
    return {
        field: normalized.get(field)
        for field in ACCEPTED_SUBMIT_CANDIDATE_IMMUTABLE_FIELDS
    }


def accepted_submit_contract_is_current(row: Mapping[str, Any]) -> bool:
    """Return whether a row explicitly opts into the current authority contract.

    Marker-free rows are historical compatibility data. An explicit but
    unknown/malformed marker is corruption and therefore fails closed.
    """

    if ACCEPTED_SUBMIT_CONTRACT_VERSION_FIELD not in row:
        return False
    value = row.get(ACCEPTED_SUBMIT_CONTRACT_VERSION_FIELD)
    if value != ACCEPTED_SUBMIT_CONTRACT_VERSION:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_enum_invalid",
            field=ACCEPTED_SUBMIT_CONTRACT_VERSION_FIELD,
        )
    return True


def normalize_accepted_submit_attempt_anchor(value: Any) -> str:
    """Return one canonical aware-UTC anchor for the current submission attempt."""

    parsed: datetime
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as error:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid",
                field="submission_attempt_started_at",
            ) from error
    else:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid",
            field="submission_attempt_started_at",
        )
    try:
        offset = parsed.utcoffset() if parsed.tzinfo is not None else None
    except (OverflowError, TypeError, ValueError) as error:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid",
            field="submission_attempt_started_at",
        ) from error
    if offset is None:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid",
            field="submission_attempt_started_at",
        )
    try:
        return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
    except (OverflowError, TypeError, ValueError) as error:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid",
            field="submission_attempt_started_at",
        ) from error


def normalize_slurm_accounting_submitted_at(value: Any) -> str | None:
    """Return one strict aware-UTC canonical accounting ``Submit`` string, or None.

    Canonical accounting provenance (#1850 Fix A) is populated ONLY from sacct
    ``Submit`` evidence. Accepts an aware ``datetime`` or an ISO-8601 string
    (the durable ``...Z`` shape) and returns the canonical UTC ``...Z`` form;
    ``None``/absent input yields ``None``; any naive/non-ISO/malformed value is
    not canonical and fails closed (returns ``None``), so it can never be
    mistaken for incarnation-proof evidence.
    """

    if value in (None, ""):
        return None
    parsed: datetime | None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError):
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return None
    try:
        offset = parsed.utcoffset()
    except (OverflowError, TypeError, ValueError):
        return None
    if offset is None:
        return None
    try:
        return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
    except (OverflowError, TypeError, ValueError):
        return None


def normalize_accepted_submit_evidence(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize and validate the one durable accepted-submit master contract.

    Candidate task rows are deliberately outside the cohort evidence contract:
    they may carry ``submit_outcome=accepted`` but never own the master member
    map or reconciliation proof.
    """

    normalized = dict(row)
    if not accepted_submit_contract_is_current(normalized):
        return normalized
    outcome = normalized.get("submit_outcome")
    if outcome is not None and outcome not in ACCEPTED_SUBMIT_OUTCOMES:
        raise AcceptedSubmitEvidenceError("file_journal_evidence_enum_invalid", field="submit_outcome")
    row_kind = _accepted_submit_structural_row_kind(normalized)
    if row_kind is None:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid", field="accepted_submit_row_kind"
        )
    if not is_forecast_cohort_stage_name(normalized.get("stage"), normalized.get("job_type")):
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid", field="stage"
        )
    restart_stage = normalized.get("restart_stage")
    if restart_stage not in ACCEPTED_RESTART_STAGES:
        raise AcceptedSubmitEvidenceError("file_journal_evidence_enum_invalid", field="restart_stage")
    native_resubmitted = normalized.get("native_shud_resubmitted")
    if native_resubmitted is not None and type(native_resubmitted) is not bool:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_type_invalid", field="native_shud_resubmitted"
        )
    if row_kind == "candidate":
        if normalized.get("slurm_ownership_required") not in (None, False):
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid",
                field="slurm_ownership_required",
            )
        if type(normalized.get("array_task_id")) is not int:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_type_invalid", field="array_task_id"
            )
        if not isinstance(normalized.get("model_id"), str) or not normalized["model_id"].strip():
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_required", field="model_id"
            )
        if not isinstance(normalized.get("candidate_id"), str) or not normalized[
            "candidate_id"
        ].strip():
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_required", field="candidate_id"
            )
        normalized[INIT_STATE_IDENTITY_FIELD] = normalize_init_state_identities(
            normalized.get(INIT_STATE_IDENTITY_FIELD),
            expected_array_task_id=normalized.get("array_task_id"),
            expected_model_id=normalized.get("model_id"),
        )
        return normalized
    if normalized.get("model_id") not in (None, ""):
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid", field="model_id"
        )
    if normalized.get("array_task_id") is not None:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid", field="array_task_id"
        )
    status = normalized.get("status")
    if type(status) is not str or status not in ACCEPTED_SUBMIT_MASTER_STATUSES:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_enum_invalid", field="status"
        )
    ownership_required = normalized.get("slurm_ownership_required")
    if type(ownership_required) is not bool:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_type_invalid", field="slurm_ownership_required"
        )
    cancellation_receipt_recorded = normalized.get("cancellation_receipt_recorded", False)
    if type(cancellation_receipt_recorded) is not bool:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_type_invalid", field="cancellation_receipt_recorded"
        )
    normalized["cancellation_receipt_recorded"] = cancellation_receipt_recorded
    identity_blocked_streak = normalized.get("identity_blocked_streak", 0)
    if type(identity_blocked_streak) is not int or identity_blocked_streak < 0:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_type_invalid", field="identity_blocked_streak"
        )
    normalized["identity_blocked_streak"] = identity_blocked_streak
    submission_attempt = normalized.get("submission_attempt")
    if type(submission_attempt) is not int or submission_attempt < 1:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_type_invalid", field="submission_attempt"
        )
    normalized["submission_attempt_started_at"] = normalize_accepted_submit_attempt_anchor(
        normalized.get("submission_attempt_started_at")
    )
    # #1850 Fix A: attempt-scoped binding provenance validation. A present
    # binding source must be one of the closed enum values; a present canonical
    # accounting Submit must normalize to a strict aware-UTC instant. A row
    # predating these additive fields (both absent) remains readable; missing
    # provenance never proves recycle.
    binding_source = normalized.get(SLURM_BINDING_SOURCE_FIELD)
    if binding_source is not None and binding_source not in SLURM_BINDING_SOURCES:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_enum_invalid", field=SLURM_BINDING_SOURCE_FIELD
        )
    accounting_submit = normalize_slurm_accounting_submitted_at(
        normalized.get(SLURM_ACCOUNTING_SUBMITTED_AT_FIELD)
    )
    if accounting_submit is None and normalized.get(SLURM_ACCOUNTING_SUBMITTED_AT_FIELD) not in (None, ""):
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid", field=SLURM_ACCOUNTING_SUBMITTED_AT_FIELD
        )
    normalized[SLURM_BINDING_SOURCE_FIELD] = binding_source
    normalized[SLURM_ACCOUNTING_SUBMITTED_AT_FIELD] = accounting_submit
    if binding_source is not None or accounting_submit is not None:
        # #1850 round 3/4: binding provenance is minted ONLY by a successful
        # typed BIND: submit_outcome=accepted AND a numeric Slurm id. Every
        # legal writer that clears the Slurm id or moves the row off accepted
        # (reclaim, reject, permit-retry, operator demotion, release, timeout)
        # also clears provenance -- reject/permit/demote/release only ever run
        # on unbound reserved rows that never had provenance, and reclaim nulls
        # the fields directly. A row with explicit provenance under any other
        # outcome (rejected, submit_result_ambiguous) or without a numeric
        # Slurm id is therefore a durable impossible shape that no legal
        # lifecycle produces; closing it cannot break cancellation, defer,
        # terminal projection (all keep the numeric id and accepted outcome) or
        # reclaim.
        slurm_job_id = normalized.get("slurm_job_id")
        if not isinstance(slurm_job_id, str) or not slurm_job_id.isdigit():
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid", field="slurm_job_id"
            )
        if normalized.get("submit_outcome") != "accepted":
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid", field="submit_outcome"
            )
    if accounting_submit is not None:
        # Only the name-window fallback lane records canonical accounting
        # Submit evidence (#1850 Fix A/C): a row carrying it under any other
        # binding provenance is an impossible combination.
        if binding_source != "slurm_name_window_unique":
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid", field=SLURM_BINDING_SOURCE_FIELD
            )
        if normalized.get("reconciliation_decision") is None:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid",
                field=SLURM_ACCOUNTING_SUBMITTED_AT_FIELD,
            )
    elif binding_source == "slurm_name_window_unique":
        # #1850 round 2 (issue 3): an EXPLICIT name-window binding source is
        # only legal with a strict canonical accounting Submit. A row that
        # predates the additive fields carries neither; a row that explicitly
        # claims name-window provenance without canonical evidence is not a
        # legal fallback bind and cannot be read as recycle-eligible either.
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid", field=SLURM_ACCOUNTING_SUBMITTED_AT_FIELD
        )

    normalized["candidate_projections"] = normalize_candidate_projections(
        normalized.get("candidate_projections"),
        cohort_members=normalized.get("cohort_members"),
    )
    normalized[INIT_STATE_IDENTITY_FIELD] = normalize_init_state_identities(
        normalized.get(INIT_STATE_IDENTITY_FIELD),
        cohort_members=normalized.get("cohort_members"),
    )
    normalized[QUARANTINE_RERUN_PROVENANCE_FIELD] = normalize_quarantine_rerun_model_ids(
        normalized.get(QUARANTINE_RERUN_PROVENANCE_FIELD)
    )
    normalized[BUDGET_REENTRY_PROVENANCE_FIELD] = normalize_quarantine_rerun_model_ids(
        normalized.get(BUDGET_REENTRY_PROVENANCE_FIELD)
    )
    normalized[MISSING_OUTPUT_RECOMPUTE_PROVENANCE_FIELD] = normalize_quarantine_rerun_model_ids(
        normalized.get(MISSING_OUTPUT_RECOMPUTE_PROVENANCE_FIELD)
    )
    normalized[RETRY_ATTEMPT_FLOORS_FIELD] = normalize_retry_attempt_floors(
        normalized.get(RETRY_ATTEMPT_FLOORS_FIELD)
    )
    decision = normalized.get("reconciliation_decision")
    source = normalized.get("reconciliation_source")
    matched_id = normalized.get("matched_slurm_job_id")
    reason_class = normalized.get("reconciliation_reason_class")
    if decision is None:
        if source is not None or matched_id is not None or reason_class is not None:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid", field="reconciliation_decision"
            )
        if identity_blocked_streak != 0:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid", field="identity_blocked_streak"
            )
    else:
        if outcome is None:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid", field="submit_outcome"
            )
        if decision not in ACCEPTED_RECONCILIATION_DECISIONS:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_enum_invalid", field="reconciliation_decision"
            )
        if source == "slurm_name_window_unique":
            # #1565: the comment-less name-window fallback binds with its own
            # source, legal only for the one decision it can produce.
            if decision != "matched_bound":
                raise AcceptedSubmitEvidenceError(
                    "file_journal_evidence_enum_invalid", field="reconciliation_source"
                )
        elif source != "slurm_exact_comment":
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_enum_invalid", field="reconciliation_source"
            )
        if decision == "matched_bound":
            if not isinstance(matched_id, str) or not matched_id.isdigit():
                raise AcceptedSubmitEvidenceError(
                    "file_journal_evidence_invariant_invalid", field="matched_slurm_job_id"
                )
            # #1850 round 4 (Fix B): a ``matched_bound`` row's matched Slurm id
            # must equal the bound numeric ``slurm_job_id`` -- a matched id that
            # contradicts the owned id is corrupt evidence. A matched-bound row
            # is always bound (the typed commit only mints matched_bound with a
            # numeric id), so this cannot break legal lifecycle.
            if matched_id != normalized.get("slurm_job_id"):
                raise AcceptedSubmitEvidenceError(
                    "file_journal_evidence_invariant_invalid", field="matched_slurm_job_id"
                )
            # #1850 design D3 (round 3 / Fix B): a ``matched_bound`` row's
            # current reconciliation source MUST be the legal restoration of
            # its immutable binding provenance (``matched_bound_reconciliation_source``),
            # never a contradictory pairing. A fallback-bound row reasserting
            # ``matched_bound`` must show current source ``slurm_name_window_unique``;
            # an exact-comment/gateway-bound row must show ``slurm_exact_comment``.
            # Legacy rows missing both additive fields map through the helper to
            # exact-comment, so a pre-change exact-comment matched row stays
            # readable. The converse is NOT closed here: an ``accounting_unavailable``
            # defer/held row on a fallback-bound attempt keeps current source
            # ``slurm_exact_comment`` with immutable binding source
            # ``slurm_name_window_unique`` (legal lifecycle), and only a later
            # ``matched_bound`` reassertion must restore name-window.
            legal_matched_source = matched_bound_reconciliation_source(
                normalized.get(SLURM_BINDING_SOURCE_FIELD)
            )
            if source != legal_matched_source:
                raise AcceptedSubmitEvidenceError(
                    "file_journal_evidence_invariant_invalid", field="reconciliation_source"
                )
        elif matched_id is not None:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid", field="matched_slurm_job_id"
            )
        if decision == IDENTITY_MISMATCH_RELEASED_DECISION and status != "reservation_lost":
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid", field="reconciliation_decision"
            )
        if decision not in _IDENTITY_STREAK_DECISIONS and identity_blocked_streak != 0:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid", field="identity_blocked_streak"
            )
        if reason_class is not None:
            if decision != "accounting_unavailable":
                raise AcceptedSubmitEvidenceError(
                    "file_journal_evidence_invariant_invalid",
                    field="reconciliation_reason_class",
                )
            if reason_class not in ACCEPTED_RECONCILIATION_REASON_CLASSES:
                raise AcceptedSubmitEvidenceError(
                    "file_journal_evidence_enum_invalid",
                    field="reconciliation_reason_class",
                )

    # The pre-Gateway durable reservation is the sole state allowed to omit an
    # outcome. It cannot already contain a decision or task projections.
    if outcome is None and (decision is not None or normalized["candidate_projections"]):
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid", field="submit_outcome"
        )
    if not forecast_cohort_identity_is_valid(normalized):
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid", field="cohort_digest"
        )
    return normalized


def normalize_candidate_projections(
    value: Any,
    *,
    cohort_members: Any,
) -> list[dict[str, Any]]:
    """Return the bounded public projection schema with exact member identity."""

    if value is None:
        return []
    if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_type_invalid", field="candidate_projections"
        )
    if len(value) > MAX_FORECAST_COHORT_MEMBERS:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_limit_exceeded", field="candidate_projections"
        )
    members = ordered_cohort_members(cohort_members)
    members_by_task = {member.get("array_task_id"): member for member in members}
    normalized: list[dict[str, Any]] = []
    seen_task_ids: set[int] = set()
    for item in value:
        if not isinstance(item, Mapping):
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_type_invalid", field="candidate_projections"
            )
        extras = set(item) - ACCEPTED_PROJECTION_FIELDS
        if extras:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_field_not_allowed",
                field=f"candidate_projections.{sorted(extras)[0]}",
            )
        task_id = item.get("array_task_id")
        if type(task_id) is not int:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_type_invalid", field="candidate_projections.array_task_id"
            )
        if task_id in seen_task_ids:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid", field="candidate_projections.array_task_id"
            )
        seen_task_ids.add(task_id)
        projection: dict[str, Any] = {}
        for field_name in ("candidate_id", "run_id", "model_id"):
            field_value = item.get(field_name)
            if not isinstance(field_value, str) or not field_value:
                raise AcceptedSubmitEvidenceError(
                    "file_journal_evidence_required", field=f"candidate_projections.{field_name}"
                )
            if len(field_value) > MAX_ACCEPTED_SUBMIT_TEXT_LENGTH:
                raise AcceptedSubmitEvidenceError(
                    "file_journal_evidence_limit_exceeded", field=f"candidate_projections.{field_name}"
                )
            projection[field_name] = field_value
        projection["array_task_id"] = task_id
        projection["array_task_outcome"] = item.get("array_task_outcome")
        projection["restart_stage"] = item.get("restart_stage")
        projection["native_shud_resubmitted"] = item.get("native_shud_resubmitted")
        if projection["array_task_outcome"] not in ACCEPTED_PROJECTION_OUTCOMES:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_enum_invalid", field="candidate_projections.array_task_outcome"
            )
        if projection["restart_stage"] not in ACCEPTED_RESTART_STAGES:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_enum_invalid", field="candidate_projections.restart_stage"
            )
        if type(projection["native_shud_resubmitted"]) is not bool:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_type_invalid",
                field="candidate_projections.native_shud_resubmitted",
            )
        member = members_by_task.get(task_id)
        if member is None or any(
            projection[field_name] != member.get(field_name)
            for field_name in ("candidate_id", "run_id", "model_id")
        ):
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid", field="candidate_projections.array_task_id"
            )
        normalized.append(projection)
    return normalized


def normalize_init_state_identities(
    value: Any,
    *,
    cohort_members: Any = None,
    expected_array_task_id: Any = None,
    expected_model_id: Any = None,
) -> list[dict[str, Any]]:
    """Return the bounded per-model init-state identity map (#1183).

    Forward-only accounting: every pre-change row records nothing, which is a
    legal empty map and never an error.  A row that DOES record an identity
    must record a complete, correctly keyed one — a partial or mis-keyed entry
    is corruption, not evidence, so it is rejected rather than persisted.

    ``cohort_members`` binds a master row's entries to its member map;
    ``expected_array_task_id``/``expected_model_id`` bind a per-model terminal
    row's single entry to the task it belongs to.
    """

    if value is None:
        return []
    if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_type_invalid", field=INIT_STATE_IDENTITY_FIELD
        )
    if len(value) > MAX_FORECAST_COHORT_MEMBERS:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_limit_exceeded", field=INIT_STATE_IDENTITY_FIELD
        )
    members_by_task: dict[Any, Mapping[str, Any]] | None = None
    if cohort_members is not None:
        members_by_task = {
            member.get("array_task_id"): member for member in ordered_cohort_members(cohort_members)
        }
    if expected_array_task_id is not None and len(value) > 1:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_invariant_invalid", field=INIT_STATE_IDENTITY_FIELD
        )
    normalized: list[dict[str, Any]] = []
    seen_task_ids: set[int] = set()
    for item in value:
        if not isinstance(item, Mapping):
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_type_invalid", field=INIT_STATE_IDENTITY_FIELD
            )
        extras = set(item) - INIT_STATE_IDENTITY_ENTRY_FIELDS
        if extras:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_field_not_allowed",
                field=f"{INIT_STATE_IDENTITY_FIELD}.{sorted(extras)[0]}",
            )
        task_id = item.get("array_task_id")
        if type(task_id) is not int:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_type_invalid",
                field=f"{INIT_STATE_IDENTITY_FIELD}.array_task_id",
            )
        if task_id in seen_task_ids:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid",
                field=f"{INIT_STATE_IDENTITY_FIELD}.array_task_id",
            )
        seen_task_ids.add(task_id)
        entry: dict[str, Any] = {"array_task_id": task_id}
        for field_name in _INIT_STATE_IDENTITY_REQUIRED_FIELDS:
            entry[field_name] = _init_state_identity_text(item.get(field_name), field_name)
        for field_name in _INIT_STATE_IDENTITY_OPTIONAL_FIELDS:
            field_value = item.get(field_name)
            if field_value is None:
                continue
            entry[field_name] = _init_state_identity_text(field_value, field_name)
        if members_by_task is not None:
            member = members_by_task.get(task_id)
            if member is None:
                raise AcceptedSubmitEvidenceError(
                    "file_journal_evidence_invariant_invalid",
                    field=f"{INIT_STATE_IDENTITY_FIELD}.array_task_id",
                )
            if str(member.get("model_id") or "") != entry["model_id"]:
                raise AcceptedSubmitEvidenceError(
                    "file_journal_evidence_invariant_invalid",
                    field=f"{INIT_STATE_IDENTITY_FIELD}.model_id",
                )
        if expected_array_task_id is not None and task_id != expected_array_task_id:
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid",
                field=f"{INIT_STATE_IDENTITY_FIELD}.array_task_id",
            )
        if expected_model_id is not None and entry["model_id"] != str(expected_model_id):
            raise AcceptedSubmitEvidenceError(
                "file_journal_evidence_invariant_invalid",
                field=f"{INIT_STATE_IDENTITY_FIELD}.model_id",
            )
        normalized.append(entry)
    return normalized


def _init_state_identity_text(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_required",
            field=f"{INIT_STATE_IDENTITY_FIELD}.{field_name}",
        )
    if len(value) > MAX_ACCEPTED_SUBMIT_TEXT_LENGTH:
        raise AcceptedSubmitEvidenceError(
            "file_journal_evidence_limit_exceeded",
            field=f"{INIT_STATE_IDENTITY_FIELD}.{field_name}",
        )
    return value


def canonical_forecast_cohort_init_state_identities(
    *, basins: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, Any], ...]:
    """Project the reservation-time warm-start selection onto the master row.

    One entry per basin that actually resolved a warm-start state; cold-seeded
    basins resolve none and are simply not recorded (absent, not empty-valued).
    Keying stays identical to :func:`canonical_forecast_cohort_members` so the
    terminal per-model row can find its own entry by ``array_task_id``.
    """

    identities: list[dict[str, Any]] = []
    for index, basin in enumerate(basins):
        init_state_id = basin.get("init_state_id")
        model_id = str(basin.get("model_id") or "")
        if init_state_id in (None, "") or not model_id:
            continue
        entry = {
            "array_task_id": int(basin.get("task_id", index)),
            "model_id": model_id,
            "init_state_id": str(init_state_id),
        }
        for field_name in _INIT_STATE_IDENTITY_OPTIONAL_FIELDS:
            value = basin.get(field_name)
            if value not in (None, ""):
                entry[field_name] = str(value)
        identities.append(entry)
    return tuple(identities)


def _confirmed_reentry_blocked_decision(state_evidence: Mapping[str, Any]) -> str | None:
    """The blocked decision a reserved basin's surviving confirmation block names.

    ``None`` when the basin carries no confirmation — the ordinary case, and the
    one where both stamps stay decision-literal driven.
    """

    confirmation = state_evidence.get("operator_reentry_confirmation")
    if not isinstance(confirmation, Mapping):
        return None
    decision = confirmation.get("decision")
    return decision if isinstance(decision, str) else None


def canonical_quarantine_rerun_model_ids(*, basins: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """Project which basins of this cohort are §8.7 quarantine RERUNS (#1157).

    Reservation is the last point that still holds the scheduler's decision for
    each basin, so the provenance is captured here alongside the warm-start
    identity map.  Listed are basins whose ``state_evidence.decision`` is the
    quarantine retry — the ordinary, UNCONFIRMED rerun, which is what the
    breaker count means — and basins carrying an ``operator_reentry_confirmation``
    naming the breaker's blocked decision whatever their final decision literal
    reads (r1 c-03: the scheduler may reclassify a confirmed retry, notably into
    ``retry_repair_missing_forcing``, and the count a confirmation is pinned to
    must still move).  Every other submission — including the whitelisted
    ``retry_terminal_run_manifest_missing`` / ``retry_missing_forecast_output``
    replacements that also re-record the token — yields an empty list and
    therefore cannot arm the breaker.
    """

    model_ids: list[str] = []
    for basin in basins:
        state_evidence = basin.get("state_evidence")
        if not isinstance(state_evidence, Mapping):
            continue
        if (
            state_evidence.get("decision") != JOURNAL_PREDECESSOR_QUARANTINE_RETRY_DECISION
            and _confirmed_reentry_blocked_decision(state_evidence)
            != JOURNAL_PREDECESSOR_QUARANTINE_BLOCKED_DECISION
        ):
            continue
        model_id = str(basin.get("model_id") or "")
        if model_id and model_id not in model_ids:
            model_ids.append(model_id)
    return tuple(model_ids)


def canonical_budget_reentry_model_ids(*, basins: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """Project which basins of this cohort re-enter a spent strict warm-start budget (r3-02).

    Listed is every basin carrying an ``operator_reentry_confirmation`` naming
    the budget's blocked decision, whatever its final ``decision`` literal reads.
    Keying on the surviving block rather than on
    ``STRICT_WARM_START_TERMINAL_RETRY_DECISION`` is r1 c-03: the confirmed retry
    restarts at ``forecast`` and is therefore consulted by the per-model forcing
    witness, and the exact-cycle repair policy could reclassify the resulting
    blocker into ``retry_repair_missing_forcing`` — a literal that IS whitelisted
    for terminal resubmission.  Keyed on the literal, that submission moved no
    count and the same signature authorized a second re-entry.

    The confirmed retry restarts at ``forecast`` — and so actually reaches this
    reservation — because that reclassification is now REFUSED for any candidate
    carrying a confirmation (r2-01: ``_apply_explicit_missing_forcing_repair_policy``
    rejects with ``operator_reentry_confirmation_present``).  It restarted at
    ``forcing`` before that refusal existed, which is how a confirmed submission
    could bypass this stamp site entirely.  The block-keyed projection stays as
    defense-in-depth for any rewrite that reappears.

    There is no literal-only trigger here, unlike the quarantine projection:
    an ordinary strict retry below the budget carries no confirmation and re-enters
    nothing, so it must not move the pin.  A confirmed §8.7 breaker re-entry names
    the breaker decision and lands in the quarantine list instead.  The list shape
    (and its normalizer) is the quarantine provenance's.
    """

    model_ids: list[str] = []
    for basin in basins:
        state_evidence = basin.get("state_evidence")
        if not isinstance(state_evidence, Mapping):
            continue
        if _confirmed_reentry_blocked_decision(state_evidence) != STRICT_WARM_START_BUDGET_BLOCKED_DECISION:
            continue
        model_id = str(basin.get("model_id") or "")
        if model_id and model_id not in model_ids:
            model_ids.append(model_id)
    return tuple(model_ids)


def canonical_missing_output_recompute_model_ids(*, basins: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """Project which basins of this cohort are output-absence recomputes (#3478).

    Listed, in basin order and without duplicates, are the basins whose
    ``state_evidence.decision`` is :data:`MISSING_FORECAST_OUTPUT_RECOMPUTE_DECISION`
    -- the same literal the recompute cap is keyed on, so "what is counted" and
    "what is capped" can not drift apart.  A cohort with none yields ``()``.
    Which of these a reservation actually records is the caller's: the chain
    stamps a model only on the first reservation of its invocation.
    """

    model_ids: list[str] = []
    for basin in basins:
        state_evidence = basin.get("state_evidence")
        if not isinstance(state_evidence, Mapping):
            continue
        if state_evidence.get("decision") != MISSING_FORECAST_OUTPUT_RECOMPUTE_DECISION:
            continue
        model_id = str(basin.get("model_id") or "")
        if model_id and model_id not in model_ids:
            model_ids.append(model_id)
    return tuple(model_ids)


def normalize_quarantine_rerun_model_ids(value: Any) -> list[str]:
    """Return the durable, de-duplicated §8.7 quarantine-rerun model list.

    Absent / malformed input normalizes to ``[]``, which reads as "no rerun
    provenance" — the deploy-safe direction, since journals written before
    #1157 carry no such field and must leave the breaker disengaged.
    """

    if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
        return []
    model_ids: list[str] = []
    for item in value[:MAX_FORECAST_COHORT_MEMBERS]:
        if not isinstance(item, str):
            continue
        model_id = item.strip()[:MAX_ACCEPTED_SUBMIT_TEXT_LENGTH]
        if model_id and model_id not in model_ids:
            model_ids.append(model_id)
    return model_ids


def init_state_identity_for_task(value: Any, array_task_id: Any) -> dict[str, Any] | None:
    """Return one task's recorded identity from a master row's map, if any."""

    if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
        return None
    for item in value:
        if isinstance(item, Mapping) and item.get("array_task_id") == array_task_id:
            return dict(item)
    return None

__all__ = (
    "ACCEPTED_SUBMIT_CANDIDATE_IMMUTABLE_FIELDS",
    "BUDGET_REENTRY_PROVENANCE_FIELD",
    "ACCEPTED_SUBMIT_CONTRACT_VERSION",
    "ACCEPTED_SUBMIT_CONTRACT_VERSION_FIELD",
    "ACCEPTED_SUBMIT_MASTER_IMMUTABLE_FIELDS",
    "ACCEPTED_SUBMIT_MASTER_ORDINARY_UPSERT_FIELDS",
    "ACCEPTED_SUBMIT_MASTER_STATUSES",
    "ACCEPTED_PROJECTION_FIELDS",
    "ACCEPTED_RECONCILIATION_DECISIONS",
    "ACCEPTED_SUBMIT_OUTCOMES",
    "AcceptedSubmitTransition",
    "AcceptedSubmitCommitResult",
    "AcceptedSubmitEvidenceError",
    "FORECAST_COHORT_STAGE_ALIASES",
    "IDENTITY_MISMATCH_BLOCKED_DECISION",
    "IDENTITY_MISMATCH_RELEASED_DECISION",
    "INIT_STATE_IDENTITY_ENTRY_FIELDS",
    "INIT_STATE_IDENTITY_FIELD",
    "JOURNAL_PREDECESSOR_QUARANTINE_BLOCKED_DECISION",
    "JOURNAL_PREDECESSOR_QUARANTINE_RETRY_DECISION",
    "MAX_FORECAST_COHORT_MEMBERS",
    "MISSING_FORECAST_OUTPUT_RECOMPUTE_DECISION",
    "MISSING_OUTPUT_RECOMPUTE_PROVENANCE_FIELD",
    "OPERATOR_VERIFIED_ABSENCE_DECISION",
    "QUARANTINE_RERUN_PROVENANCE_FIELD",
    "SLURM_ACCOUNTING_SUBMITTED_AT_FIELD",
    "SLURM_BINDING_SOURCE_FIELD",
    "SLURM_BINDING_SOURCES",
    "SLURM_BINDING_SOURCE_TO_CURRENT_SOURCE",
    "accepted_submit_pipeline_job_model_id",
    "binding_source_for_transition",
    "matched_bound_reconciliation_source",
    "accepted_submit_candidate_immutable_evidence",
    "accepted_submit_contract_is_current",
    "accepted_submit_master_identity_is_structural",
    "accepted_submit_master_immutable_identity",
    "accepted_submit_master_ordinary_upsert_state",
    "accepted_submit_row_kind",
    "apply_accepted_submit_transition",
    "canonical_forecast_cohort_init_state_identities",
    "canonical_forecast_cohort_members",
    "canonical_budget_reentry_model_ids",
    "canonical_forecast_stage",
    "canonical_missing_output_recompute_model_ids",
    "canonical_quarantine_rerun_model_ids",
    "forecast_cohort_digest",
    "forecast_cohort_identity_is_valid",
    "init_state_identity_for_task",
    "is_forecast_cohort_stage_name",
    "normalize_accepted_submit_attempt_anchor",
    "normalize_accepted_submit_evidence",
    "normalize_slurm_accounting_submitted_at",
    "normalize_candidate_projections",
    "normalize_init_state_identities",
    "normalize_quarantine_rerun_model_ids",
    "ordered_cohort_members",
)
