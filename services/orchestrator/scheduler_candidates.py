from __future__ import annotations

import functools
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from packages.common import status_vocab as _vocab
from packages.common.contracts.direct_grid import DirectGridContractError, load_forcing_mapping_contract_from_manifest
from packages.common.contracts.time_normalization import cycle_id_for
from packages.common.source_identity import normalize_source_id
from services.orchestrator import scheduler_discovery as _scheduler_discovery
from services.orchestrator import scheduler_generation as _scheduler_generation
from services.orchestrator import scheduler_lineage as _scheduler_lineage
from services.orchestrator.accepted_submit_identity import (
    JOURNAL_PREDECESSOR_QUARANTINE_RETRY_DECISION,
    MISSING_FORECAST_OUTPUT_RECOMPUTE_DECISION,
)
from services.orchestrator.chain_source_cycle import (
    RAW_MANIFEST_READY_CYCLE_STATUSES,
    _raw_manifest_uri_matches_source_cycle,
)
from services.orchestrator.retry_identity import RETRY_ATTEMPT_FLOOR_FIELD
from services.orchestrator.scheduler_file_providers import _public_raw_manifest_evidence
from services.orchestrator.scheduler_init_state_match import (
    EVIDENCE_REDACTION_PLACEHOLDERS,
    TERMINAL_INIT_STATE_CONFLICT,
    TERMINAL_INIT_STATE_MATCH,
    init_state_field,
    terminal_init_state_match,
)
from services.orchestrator.scheduler_state import (
    CandidateStateDecision,
    _bounded_active_slurm_jobs,
    _call_active_slurm_jobs_provider,
    _call_candidate_state_provider,
    _candidate_authoritative_stage_retry_attempt_state,
    _candidate_canonical_product_id,
    _candidate_repaired_state_audit_evidence,
    _candidate_state_decision,
    _candidate_state_has_identity_mismatch,
    _candidate_state_is_candidate_scoped_retry,
    _canonical_downstream_stage,
    _ensure_utc,
    _evidence_safe,
    _format_utc,
    _state_retry_attempt,
    _state_retry_limit,
)
from services.orchestrator.scheduler_state_failure import (
    MANUAL_RETRY_FORCING_INPUT_FAILURE_FIELD,
    MANUAL_RETRY_PRE_FORECAST_FAILURE_FIELD,
    MANUAL_RETRY_RESTART_STAGE_ADDED_FIELD,
    PRE_FORECAST_CHAIN_STAGES,
    _drop_manual_retry_added_restart_stage,
    _missing_upstream_forecast_artifact_evidence,
)
from services.orchestrator.source_cycle_raw_manifest import (
    NFS_RAW_MANIFEST_READY_SOURCE,
    nfs_raw_manifest_readiness,
)
from workers.data_adapters.base import CycleDiscovery

# Source-scope fail-closed reason codes (Epic #961, §4.1). Inline sentinels — no
# module-level enum: the codes appear only at the two raise/append sites below
# and on the evidence keys under state_evidence.
_DIRECT_GRID_SOURCE_OUT_OF_SCOPE_REASON = "direct_grid_source_out_of_scope"
_DIRECT_GRID_CONTRACT_INVALID_REASON = "direct_grid_contract_invalid"
_DIRECT_GRID_SOURCE_SCOPE_ERROR_MESSAGE = "Direct-grid contract does not apply to the current source."

MAX_CANDIDATES = 10000
UNKNOWN_AFTER_ATTEMPT = "unknown_after_attempt"

CANDIDATE_CONSTRUCTION_TERMINAL_PIPELINE_STATUSES = set(_vocab.PIPELINE_JOB_TERMINAL_WITHOUT_RESERVATION)
_STRICT_WARM_START_TERMINAL_SKIP_REASONS = {"terminal_hydro_success", "terminal_pipeline_success"}
#: Restart stage the strict warm-start terminal mismatch retry would re-run, and
#: therefore the stage whose retry budget governs it (Issue #1173).
_STRICT_WARM_START_TERMINAL_RESTART_STAGE = "forecast"
#: The #2439 exemption: the one pre-forecast stage pair, shared with the #3619 manual-retry marker.
_STRICT_WARM_START_PRE_FORECAST_RESTART_STAGES = PRE_FORECAST_CHAIN_STAGES


#: Completed-type terminal skip reasons that the §8.7 journal predecessor
#: identity filter may quarantine (Issue #1107).  ``terminal_completed_cycle``
#: is included deliberately: it is the only completed-type skip reachable with
#: ``NHMS_REQUIRE_FORECAST_WARM_START=true`` that never had an identity gate.
#: ``active_duplicate_pipeline`` and every other non-completed reason are
#: EXCLUDED — quarantining an active pipeline would resubmit over a running
#: run.
_JOURNAL_IDENTITY_QUARANTINE_SKIP_REASONS = frozenset(
    {"terminal_hydro_success", "terminal_pipeline_success", "terminal_completed_cycle"}
)

#: Blocker reason -> stable classifier pairs the explicit single-cycle
#: missing-forcing repair authorization channel accepts (#874/#1160 + #1203).
#: ``missing_forcing_package_uri`` means "package determined absent";
#: ``forcing_version_row_absent`` means "no provenance tier could witness it".
#: Both are fail-closed and both are repaired by the SAME idempotent action
#: (re-produce forcing for the exact cycle), so the channel accepts both.
_MISSING_FORCING_BLOCKER_CLASSIFIER_BY_REASON = {
    "missing_forcing_package_uri": "FORCING_PACKAGE_URI_MISSING",
    "forcing_version_row_absent": "FORCING_VERSION_ROW_ABSENT",
}
_MISSING_FORCING_BLOCKER_REASONS = frozenset(_MISSING_FORCING_BLOCKER_CLASSIFIER_BY_REASON)
_MISSING_FORCING_BLOCKER_REASON_BY_CLASSIFIER = {
    classifier: reason for reason, classifier in _MISSING_FORCING_BLOCKER_CLASSIFIER_BY_REASON.items()
}
#: Decision token paired 1:1 with each blocker reason on the re-blocking echo path.
_MISSING_FORCING_BLOCKER_DECISION_TOKENS = {
    "missing_forcing_package_uri": "blocked_missing_forcing_package_uri",
    "forcing_version_row_absent": "blocked_forcing_version_row_absent",
}

SchedulerResourceLimitError = _scheduler_discovery.SchedulerResourceLimitError
_source_discovery_evidence_safe = _scheduler_discovery._source_discovery_evidence_safe
_source_secret_text_safe = _scheduler_discovery._source_secret_text_safe


class SchedulerCandidateLike(Protocol):
    candidate_id: str
    source_id: str
    cycle_id: str
    cycle_time_utc: datetime
    model_id: str
    basin_id: str
    basin_version_id: str | None
    river_network_version_id: str | None
    segment_count: int | None
    output_segment_count: int | None
    model_package_uri: str
    resource_profile: Mapping[str, Any]
    display_capabilities: Mapping[str, Any]
    horizon: Mapping[str, Any]
    scenario_id: str
    run_id: str
    forcing_version_id: str
    status: str
    reason: str | None
    state_evidence: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        raise NotImplementedError


class SchedulerModelLike(Protocol):
    model_id: str


class SchedulerConfigLike(Protocol):
    retry_limit: int
    candidate_state_job_limit: int
    candidate_state_event_limit: int
    cancel_active_slurm: bool
    dry_run: bool
    require_direct_grid: bool
    repair_missing_forcing: bool
    repair_missing_forcing_cycle_time: datetime | None
    nfs_raw_manifest_root: str | Path | None
    nfs_raw_manifest_prefix: str


class SchedulerSourceCycleLike(Protocol):
    discovery: CycleDiscovery
    horizon: Mapping[str, Any]


@dataclass(frozen=True)
class SchedulerCandidateConstructionContext:
    config: SchedulerConfigLike
    active_repository: Any | None
    canonical_readiness_for_candidate: Callable[
        [SchedulerCandidateLike, SchedulerSourceCycleLike],
        Mapping[str, Any] | None,
    ]
    strict_warm_start_for_candidate: Callable[
        [SchedulerCandidateLike, SchedulerSourceCycleLike],
        Mapping[str, Any] | None,
    ]
    orchestrator_for: Callable[[str], Any]
    candidate_factory: Callable[..., SchedulerCandidateLike]
    candidate_state_provider_caller: Callable[..., Any] = _call_candidate_state_provider
    active_slurm_jobs_provider_caller: Callable[..., Any] = _call_active_slurm_jobs_provider
    active_slurm_jobs_bounder: Callable[..., list[dict[str, Any]]] = _bounded_active_slurm_jobs
    candidate_state_decider: Callable[
        [SchedulerCandidateLike, Mapping[str, Any] | None],
        CandidateStateDecision | None,
    ] = _candidate_state_decision
    candidate_state_identity_mismatch_detector: Callable[[Mapping[str, Any]], bool] = (
        _candidate_state_has_identity_mismatch
    )
    candidate_state_scoped_retry_detector: Callable[[CandidateStateDecision | None], bool] = (
        _candidate_state_is_candidate_scoped_retry
    )
    repaired_state_audit_evidence_builder: Callable[
        [SchedulerCandidateLike, Mapping[str, Any] | None],
        dict[str, Any] | None,
    ] = _candidate_repaired_state_audit_evidence
    successor_state_for_candidate: Callable[
        [SchedulerCandidateLike, SchedulerSourceCycleLike],
        Mapping[str, Any] | None,
    ] | None = None
    # §8.7 (#1107): required warm-start lead hours for a candidate, used only
    # to compose the EXPECTED predecessor identity token.  Optional so
    # non-production contexts keep legacy behavior (None → no judgement).
    required_lead_hours_for_candidate: Callable[
        [SchedulerCandidateLike, SchedulerSourceCycleLike],
        int,
    ] | None = None
    # #1735: same resolver the completion scope uses, applied symmetrically at
    # cohort construction so a model is never submitted for a cycle that
    # predates its own state-lineage cutover.  Optional — ``None`` means no
    # lineage is resolvable here and every model is admitted as before.
    lineage_cutover_for_model_source: Callable[
        [str, str],
        _scheduler_lineage.LineageCutover | None,
    ] | None = None
    max_candidates: int = MAX_CANDIDATES


def build_candidates(
    context: SchedulerCandidateConstructionContext,
    *,
    models: Sequence[SchedulerModelLike],
    cycles: Sequence[SchedulerSourceCycleLike],
    allow_slurm_status_sync: bool = False,
) -> tuple[
    list[SchedulerCandidateLike],
    list[SchedulerCandidateLike],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    candidates: list[SchedulerCandidateLike] = []
    blocked: list[SchedulerCandidateLike] = []
    skipped: list[dict[str, Any]] = []
    duplicate_exclusions: list[dict[str, Any]] = []
    slurm_status_sync_evidence: list[dict[str, Any]] = []
    seen_candidate_ids: set[str] = set()
    active_orchestration_provider = (
        getattr(context.active_repository, "has_active_orchestration", None)
        if context.active_repository is not None
        else None
    )
    completed_provider = (
        getattr(context.active_repository, "has_completed_pipeline", None)
        if context.active_repository is not None
        else None
    )
    state_provider = (
        getattr(context.active_repository, "candidate_state", None)
        if context.active_repository is not None
        else None
    )
    active_slurm_jobs_provider = (
        getattr(context.active_repository, "active_slurm_jobs", None)
        if context.active_repository is not None
        else None
    )
    max_candidates = int(context.max_candidates)
    for cycle in cycles:
        discovery = cycle.discovery
        has_active_orchestration: bool | None = None
        for model in models:
            model_source_is_out_of_scope = _direct_grid_model_source_is_out_of_scope(
                model,
                discovery,
            )
            repair_target = _is_explicit_missing_forcing_repair_target(
                context.config,
                discovery.cycle_time,
            )
            if model_source_is_out_of_scope and not repair_target:
                continue
            if len(candidates) + len(blocked) + len(skipped) >= max_candidates:
                raise SchedulerResourceLimitError(
                    "candidate_limit_exceeded",
                    {
                        "max_candidates": max_candidates,
                        "source_cycle_count": len(cycles),
                        "selected_model_count": len(models),
                    },
                )
            candidate = context.candidate_factory(discovery=discovery, model=model, horizon=cycle.horizon)
            if candidate.candidate_id in seen_candidate_ids:
                exclusion = {
                    **candidate.to_dict(),
                    "status": "excluded",
                    "reason": "duplicate_candidate_identity",
                }
                skipped.append(exclusion)
                duplicate_exclusions.append({"type": "candidate", **exclusion})
                continue
            seen_candidate_ids.add(candidate.candidate_id)
            # #1735 §3.1: symmetric with the completion-scope filter — a model
            # whose own state-lineage cutover ``t*`` for this source is later
            # than the cycle time did not exist yet, so it must not be
            # submitted for that cycle.  Without this the pre-``t*`` candidate
            # lands on ``block_predecessor_pending`` (its clone row makes
            # ``exists_any_generation`` True at EVERY cycle) and §8.6 prepends
            # a predecessor at an even earlier cycle — the backward-recursion
            # dead chain.  Strict boundary: ``cycle_time == t*`` is admitted.
            lineage_cutover = _model_lineage_cutover(context, model, discovery)
            if lineage_cutover is not None and _scheduler_lineage.is_pre_cutover(
                lineage_cutover, discovery.cycle_time
            ):
                skipped.append(
                    {
                        **candidate.to_dict(),
                        "status": "excluded",
                        "reason": _scheduler_lineage.LINEAGE_SCOPED_OUT_REASON,
                        "state_evidence": _evidence_safe(
                            _scheduler_lineage.lineage_scoped_out_record(
                                lineage_cutover,
                                cycle_time=discovery.cycle_time,
                                cycle_id=discovery.cycle_id,
                            )
                        ),
                    }
                )
                continue
            raw_candidate_state: Mapping[str, Any] | None = None
            state_decision: CandidateStateDecision | None = None
            candidate_state_classified = False

            def classify_candidate_state() -> None:
                nonlocal raw_candidate_state, state_decision, candidate_state_classified
                if candidate_state_classified:
                    return
                raw_candidate_state = (
                    context.candidate_state_provider_caller(
                        state_provider,
                        source_id=discovery.source_id,
                        cycle_time=discovery.cycle_time,
                        model_id=model.model_id,
                        run_id=candidate.run_id,
                        forcing_version_id=candidate.forcing_version_id,
                        candidate_id=candidate.candidate_id,
                        retry_limit=context.config.retry_limit,
                        job_limit=context.config.candidate_state_job_limit,
                        event_limit=context.config.candidate_state_event_limit,
                    )
                    if callable(state_provider)
                    else None
                )
                state_decision = context.candidate_state_decider(candidate, raw_candidate_state)
                candidate_state_classified = True

            if model_source_is_out_of_scope:
                classify_candidate_state()
                direct_grid_scope_block = _direct_grid_source_scope_block(candidate, discovery)
                repair_blocker = _repair_precondition_blocker(
                    context.config,
                    candidate,
                    state_decision,
                    direct_grid_scope_block,
                    precondition="direct_grid_contract",
                )
                if repair_blocker is not None:
                    blocked.append(repair_blocker)
                continue
            if not discovery.available:
                if repair_target:
                    classify_candidate_state()
                discovery_block = _blocked_candidate(
                    candidate,
                    discovery.reason or "source_cycle_unavailable",
                    state_evidence=_source_blocked_evidence(candidate, discovery),
                )
                repair_blocker = _repair_precondition_blocker(
                    context.config,
                    candidate,
                    state_decision,
                    discovery_block,
                    precondition="source_discovery",
                )
                blocked.append(repair_blocker or discovery_block)
                continue
            direct_grid_scope_block = _direct_grid_source_scope_block(candidate, discovery)
            if direct_grid_scope_block is not None:
                if repair_target:
                    classify_candidate_state()
                repair_blocker = _repair_precondition_blocker(
                    context.config,
                    candidate,
                    state_decision,
                    direct_grid_scope_block,
                    precondition="direct_grid_contract",
                )
                blocked.append(repair_blocker or direct_grid_scope_block)
                continue
            if has_active_orchestration is None:
                has_active_orchestration = bool(
                    callable(active_orchestration_provider)
                    and active_orchestration_provider(
                        source_id=discovery.source_id,
                        cycle_time=discovery.cycle_time,
                    )
                )
            if (
                has_active_orchestration
                and not context.config.cancel_active_slurm
                and not callable(state_provider)
            ):
                skipped.append({**candidate.to_dict(), "reason": "active_duplicate_pipeline"})
                continue
            if (
                not context.config.cancel_active_slurm
                and not callable(state_provider)
                and context.active_repository is not None
                and context.active_repository.has_active_pipeline(
                    source_id=discovery.source_id,
                    cycle_time=discovery.cycle_time,
                    model_id=model.model_id,
                )
            ):
                skipped.append({**candidate.to_dict(), "reason": "active_duplicate_pipeline"})
                continue
            strict_warm_start = context.strict_warm_start_for_candidate(candidate, cycle)
            successor_state = (
                context.successor_state_for_candidate(candidate, cycle)
                if callable(context.successor_state_for_candidate)
                else None
            )
            if callable(completed_provider) and completed_provider(
                source_id=discovery.source_id,
                cycle_time=discovery.cycle_time,
                model_id=model.model_id,
            ) and strict_warm_start is None and not callable(state_provider) and _successor_state_terminal_can_skip(
                successor_state
            ):
                skipped.append({**candidate.to_dict(), "reason": "completed_duplicate_pipeline"})
                continue
            if (
                strict_warm_start is not None
                and not bool(strict_warm_start.get("ready"))
                and not bool(getattr(context.config, "repair_missing_forcing", False))
            ):
                # #1775 D4: same ordering defect as the completion verdict —
                # this branch's `continue` used to fire ahead of
                # `classify_candidate_state()`, so a candidate that had ALREADY
                # reached terminal success was re-blocked on the admission gate
                # for a run it never needed to start.  Classify first and take
                # the existing terminal skip exit for those; only non-terminal
                # candidates reach the warm-admission gate.
                classify_candidate_state()
                if _strict_not_ready_terminal_skips(state_decision, strict_warm_start, successor_state):
                    skipped.append(
                        {
                            **candidate.to_dict(),
                            "reason": state_decision.reason,
                            "state_evidence": _evidence_safe(state_decision.evidence),
                        }
                    )
                    continue
                state_decision, warm_admission_blocker = _candidate_warm_admission_decision(
                    context.config,
                    candidate,
                    raw_candidate_state,
                    state_decision,
                    strict_warm_start=strict_warm_start,
                )
                if warm_admission_blocker is not None:
                    blocked.append(warm_admission_blocker)
                    continue
            classify_candidate_state()
            state_decision, warm_admission_blocker = _candidate_warm_admission_decision(
                context.config,
                candidate,
                raw_candidate_state,
                state_decision,
                strict_warm_start=strict_warm_start,
            )
            if warm_admission_blocker is not None:
                blocked.append(warm_admission_blocker)
                continue
            if state_decision is not None and context.candidate_state_identity_mismatch_detector(
                state_decision.evidence,
            ):
                blocked.append(
                    _blocked_candidate(
                        candidate,
                        "production_identity_mismatch",
                        state_evidence=state_decision.evidence,
                    )
                )
                continue
            if state_decision is not None and state_decision.action == "blocked":
                blocked.append(
                    _blocked_candidate(
                        candidate,
                        state_decision.reason or "candidate_state_blocked",
                        state_evidence=state_decision.evidence,
                    )
                )
                continue
            if (
                state_decision is not None
                and state_decision.action == "skip"
                and state_decision.reason != "active_slurm_job"
            ):
                route, identity_quarantine = _terminal_skip_dispatch_route(
                    context,
                    candidate,
                    cycle,
                    state_decision,
                    strict_warm_start,
                    successor_state,
                )
                if route == _TERMINAL_SKIP_ROUTE_STRICT_RUN_MANIFEST_MISSING:
                    state_decision = CandidateStateDecision(
                        "retry",
                        "strict_warm_start_terminal_run_manifest_missing",
                        _strict_warm_start_run_manifest_retry_evidence(
                            state_decision.evidence,
                            strict_warm_start,
                        ),
                    )
                    # Emitting point for a ``forecast`` restart: consult
                    # the per-model forcing witness before it leaves (#1826).
                    state_decision = _strict_warm_start_forcing_witness_decision(
                        candidate,
                        raw_candidate_state,
                        state_decision,
                    )
                elif route == _TERMINAL_SKIP_ROUTE_STRICT_SUCCESSOR_CHECKPOINT_MISSING:
                    state_decision = CandidateStateDecision(
                        "retry",
                        "strict_warm_start_successor_checkpoint_missing",
                        _strict_warm_start_successor_retry_evidence(
                            state_decision.evidence,
                            successor_state,
                        ),
                    )
                elif route == _TERMINAL_SKIP_ROUTE_STRICT_SKIP:
                    skipped.append(
                        {
                            **candidate.to_dict(),
                            "reason": state_decision.reason,
                            "state_evidence": _evidence_safe(
                                _merge_state_evidence(state_decision.evidence, strict_warm_start)
                            ),
                        }
                    )
                    continue
                elif route == _TERMINAL_SKIP_ROUTE_STRICT_INIT_STATE_MISMATCH:
                    state_decision = _strict_warm_start_terminal_mismatch_decision(
                        state_decision.evidence,
                        strict_warm_start,
                        raw_candidate_state,
                        reentry_match=functools.partial(
                            _scheduler_generation.operator_reentry_confirmation_match,
                            context.active_repository,
                            source_id=candidate.source_id,
                            cycle_time=candidate.cycle_time_utc,
                            model_id=candidate.model_id,
                            decision=_scheduler_generation.OPERATOR_REENTRY_BUDGET_DECISION,
                        ),
                    )
                    # Same emitting point ruling as the run-manifest leg above
                    # (#1826).  The budget-exhausted ``blocked`` leg of this
                    # decision is left alone by the guard helper itself.
                    state_decision = _strict_warm_start_forcing_witness_decision(
                        candidate,
                        raw_candidate_state,
                        state_decision,
                    )
                elif route == _TERMINAL_SKIP_ROUTE_SUCCESSOR_CHECKPOINT_MISSING:
                    state_decision = CandidateStateDecision(
                        "retry",
                        "strict_warm_start_successor_checkpoint_missing",
                        _strict_warm_start_successor_retry_evidence(state_decision.evidence, successor_state),
                    )
                elif route == _TERMINAL_SKIP_ROUTE_RUN_MANIFEST_MISSING:
                    state_decision = (
                        identity_quarantine
                        if identity_quarantine is not None
                        else CandidateStateDecision(
                            "retry",
                            "terminal_run_manifest_missing",
                            _terminal_run_manifest_retry_evidence(state_decision.evidence),
                        )
                    )
                    # Emitting point for a ``forecast`` restart: consult the
                    # per-model forcing witness before it leaves (#2396, #1843).
                    # Unconditional because this leg is reachable only when
                    # ``strict_warm_start is None`` -- the strict legs of
                    # ``_terminal_skip_dispatch_route`` route every not-None x
                    # ``_STRICT_WARM_START_TERMINAL_SKIP_REASONS`` shape to a
                    # ``_TERMINAL_SKIP_ROUTE_STRICT_*`` route -- and no
                    # later consultation runs on that lane.
                    state_decision = _strict_warm_start_forcing_witness_decision(
                        candidate,
                        raw_candidate_state,
                        state_decision,
                    )
                elif route == _TERMINAL_SKIP_ROUTE_IDENTITY_QUARANTINE:
                    # REPLACE the skip decision (do not merely drop the
                    # append): the generic skip re-check further down
                    # would otherwise re-skip this candidate, and the
                    # retry evidence must reach the candidate.
                    state_decision = identity_quarantine
                    if strict_warm_start is None:
                        # The quarantine retry restarts at ``forecast``, so it must
                        # consult the per-model forcing witness before it leaves
                        # (#1844).  Lane-scoped: with strict warm-start evidence the
                        # consultation after the upgrade below already runs on it.
                        state_decision = _strict_warm_start_forcing_witness_decision(
                            candidate,
                            raw_candidate_state,
                            state_decision,
                        )
                elif route == _TERMINAL_SKIP_ROUTE_SKIP:
                    skipped.append(
                        {
                            **candidate.to_dict(),
                            "reason": state_decision.reason,
                            "state_evidence": _evidence_safe(state_decision.evidence),
                        }
                    )
                    continue
                else:
                    raise AssertionError(route)
            pre_upgrade_decision = state_decision
            state_decision = _upgrade_retry_for_strict_warm_start_manifest(
                state_decision,
                strict_warm_start,
            )
            if strict_warm_start is not None:
                # #2670 / #3619: before the witness consultation, so the restored stage-less
                # retry is never judged as the ``forecast`` restart the upgrade made.
                state_decision = _manual_retry_forcing_input_strict_recovery(
                    pre_upgrade_decision,
                    state_decision,
                )
                # The upgrade REWRITES the decision, so the guard must run again on
                # the rewritten one even when a leg above already consulted it: the
                # pre-upgrade decision may have carried a different ``restart_stage``
                # (#1826).  The upgrade helper's own 2-arg signature stays untouched
                # -- five existing tests call it by name -- so the consultation sits
                # here, after it returns.
                #
                # Scoped to the strict warm-start lane, exactly like the upgrade it
                # follows (that helper is a no-op when ``strict_evidence is None``).
                # A None-lane retry reaching this line is never consulted here, so
                # every None-lane emitting point of a ``forecast`` restart consults
                # the witness itself: ``scheduler_state_decision`` at its own
                # emitting return points, the ``terminal_run_manifest_missing``
                # leg (#2396) and the journal-predecessor quarantine leg (#1844)
                # of the terminal-skip dispatch above.
                state_decision = _strict_warm_start_forcing_witness_decision(
                    candidate,
                    raw_candidate_state,
                    state_decision,
                )
                state_decision = _manual_retry_added_restart_strict_fallback(
                    pre_upgrade_decision,
                    state_decision,
                )
                state_decision = _apply_explicit_missing_forcing_repair_policy(
                    context.config,
                    candidate,
                    raw_candidate_state,
                    state_decision,
                    strict_warm_start=strict_warm_start,
                )
            if strict_warm_start is not None:
                candidate = _candidate_with_state_evidence(candidate, strict_warm_start)
            if (
                state_decision is not None
                and state_decision.action == "skip"
                and state_decision.reason == "active_slurm_job"
            ):
                active_slurm_jobs = (
                    list(
                        context.active_slurm_jobs_provider_caller(
                            active_slurm_jobs_provider,
                            source_id=discovery.source_id,
                            cycle_time=discovery.cycle_time,
                            model_id=model.model_id,
                            limit=context.config.candidate_state_job_limit,
                        )
                    )
                    if callable(active_slurm_jobs_provider)
                    else list(state_decision.evidence.get("active_slurm_jobs", []))
                )
                active_slurm_jobs = context.active_slurm_jobs_bounder(
                    active_slurm_jobs,
                    max_jobs=context.config.candidate_state_job_limit,
                )
                if active_slurm_jobs and not context.config.cancel_active_slurm and not context.config.dry_run:
                    cycle_id = cycle_id_for(discovery.source_id, discovery.cycle_time)
                    sync = None
                    if allow_slurm_status_sync:
                        sync = getattr(context.orchestrator_for(discovery.source_id), "sync_cycle_statuses", None)
                    if allow_slurm_status_sync and callable(sync):
                        try:
                            synced_updates = context.active_slurm_jobs_bounder(
                                [dict(item) for item in sync(cycle_id)],
                                max_jobs=context.config.candidate_state_job_limit,
                            )
                        except Exception as error:
                            slurm_state_sync = _slurm_status_sync_failed_evidence(
                                candidate,
                                cycle_id=cycle_id,
                                active_slurm_jobs=active_slurm_jobs,
                                error=error,
                            )
                            slurm_status_sync_evidence.append(slurm_state_sync)
                            skipped.append(
                                {
                                    **candidate.to_dict(),
                                    "reason": "active_slurm_status_sync_failed",
                                    "active_slurm_jobs": _evidence_safe(active_slurm_jobs),
                                    "sync_required": True,
                                    "sync_attempted": True,
                                    "mutation_outcome": UNKNOWN_AFTER_ATTEMPT,
                                    "state_evidence": {"slurm_state_sync": slurm_state_sync},
                                }
                            )
                            continue
                        slurm_state_sync = {
                            "cycle_id": cycle_id,
                            "status": "synced",
                            "updates": synced_updates,
                            "terminal_updates": [
                                item
                                for item in synced_updates
                                if str(item.get("status") or "")
                                in CANDIDATE_CONSTRUCTION_TERMINAL_PIPELINE_STATUSES
                            ],
                        }
                        slurm_status_sync_evidence.append(slurm_state_sync)
                        if synced_updates:
                            if callable(state_provider):
                                raw_candidate_state = context.candidate_state_provider_caller(
                                    state_provider,
                                    source_id=discovery.source_id,
                                    cycle_time=discovery.cycle_time,
                                    model_id=model.model_id,
                                    run_id=candidate.run_id,
                                    forcing_version_id=candidate.forcing_version_id,
                                    candidate_id=candidate.candidate_id,
                                    retry_limit=context.config.retry_limit,
                                    job_limit=context.config.candidate_state_job_limit,
                                    event_limit=context.config.candidate_state_event_limit,
                                )
                                state_decision = context.candidate_state_decider(candidate, raw_candidate_state)
                                state_decision, warm_admission_blocker = _candidate_warm_admission_decision(
                                    context.config,
                                    candidate,
                                    raw_candidate_state,
                                    state_decision,
                                    strict_warm_start=strict_warm_start,
                                    admission_evidence={"slurm_state_sync": slurm_state_sync},
                                )
                                if warm_admission_blocker is not None:
                                    blocked.append(warm_admission_blocker)
                                    continue
                            if state_decision is not None:
                                state_decision = CandidateStateDecision(
                                    action=state_decision.action,
                                    reason=state_decision.reason,
                                    evidence={
                                        **dict(state_decision.evidence),
                                        "slurm_state_sync": slurm_state_sync,
                                    },
                                )
                            if state_decision is not None and context.candidate_state_identity_mismatch_detector(
                                state_decision.evidence,
                            ):
                                blocked.append(
                                    _blocked_candidate(
                                        candidate,
                                        "production_identity_mismatch",
                                        state_evidence=state_decision.evidence,
                                    )
                                )
                                continue
                            active_slurm_jobs = (
                                context.active_slurm_jobs_bounder(
                                    list(
                                        context.active_slurm_jobs_provider_caller(
                                            active_slurm_jobs_provider,
                                            source_id=discovery.source_id,
                                            cycle_time=discovery.cycle_time,
                                            model_id=model.model_id,
                                            limit=context.config.candidate_state_job_limit,
                                        )
                                    ),
                                    max_jobs=context.config.candidate_state_job_limit,
                                )
                                if callable(active_slurm_jobs_provider)
                                else []
                            )
                            if state_decision is not None and state_decision.action == "retry":
                                candidate = _candidate_with_state_evidence(candidate, state_decision.evidence)
                            elif state_decision is None:
                                state_evidence = {"slurm_state_sync": slurm_state_sync}
                                repaired_state_evidence = context.repaired_state_audit_evidence_builder(
                                    candidate,
                                    raw_candidate_state,
                                )
                                if repaired_state_evidence is not None:
                                    state_evidence.update(repaired_state_evidence)
                                candidate = _candidate_with_state_evidence(
                                    candidate,
                                    state_evidence,
                                )
                        if active_slurm_jobs:
                            skip_evidence = dict(state_decision.evidence if state_decision is not None else {})
                            skip_evidence["slurm_state_sync"] = slurm_state_sync
                            skipped.append(
                                {
                                    **candidate.to_dict(),
                                    "reason": "active_slurm_job",
                                    "active_slurm_jobs": _evidence_safe(active_slurm_jobs),
                                    "state_evidence": _evidence_safe(skip_evidence),
                                }
                            )
                            continue
                    if not allow_slurm_status_sync:
                        skipped.append(
                            {
                                **candidate.to_dict(),
                                "reason": "active_slurm_status_sync_deferred",
                                "cycle_id": cycle_id,
                                "active_slurm_jobs": _evidence_safe(active_slurm_jobs),
                                "sync_required": True,
                                "sync_attempted": False,
                                "mutation_occurred": False,
                            }
                        )
                        continue
                if active_slurm_jobs:
                    if context.config.cancel_active_slurm:
                        skipped.append(
                            {
                                **candidate.to_dict(),
                                "reason": "cancel_requested_active_slurm",
                                "active_slurm_jobs": _evidence_safe(active_slurm_jobs),
                                "replacement_submitted": False,
                            }
                        )
                    else:
                        skipped.append(
                            {
                                **candidate.to_dict(),
                                "reason": "active_slurm_job",
                                "active_slurm_jobs": _evidence_safe(active_slurm_jobs),
                                "state_evidence": _evidence_safe(state_decision.evidence),
                            }
                        )
                    continue
            nfs_raw_manifest_gate = _nfs_raw_manifest_gate(raw_candidate_state)
            if (
                nfs_raw_manifest_gate is not None
                and bool(nfs_raw_manifest_gate.get("required"))
                and nfs_raw_manifest_gate.get("status") != "ready"
            ):
                blocked.append(
                    _blocked_candidate(
                        candidate,
                        _nfs_raw_manifest_block_reason(nfs_raw_manifest_gate),
                        state_evidence={"nfs_raw_manifest": nfs_raw_manifest_gate},
                    )
                )
                continue
            if (
                nfs_raw_manifest_gate is not None
                and nfs_raw_manifest_gate.get("status") == "ready"
                and not _nfs_raw_manifest_matches_source_cycle(candidate, nfs_raw_manifest_gate)
            ):
                blocked.append(
                    _blocked_candidate(
                        candidate,
                        "nfs_raw_manifest_identity_mismatch",
                        state_evidence={"nfs_raw_manifest": nfs_raw_manifest_gate},
                    )
                )
                continue
            if nfs_raw_manifest_gate is not None and nfs_raw_manifest_gate.get("status") == "ready":
                candidate = _candidate_with_state_evidence(candidate, {"nfs_raw_manifest": nfs_raw_manifest_gate})
            raw_manifest_restart = _source_raw_manifest_restart_evidence(candidate, raw_candidate_state)
            raw_manifest_restart_applied = False
            canonical_readiness = context.canonical_readiness_for_candidate(candidate, cycle)
            if canonical_readiness is not None and not bool(canonical_readiness.get("ready")):
                if _decision_is_authorized_missing_forcing_repair(state_decision):
                    state_evidence = dict(state_decision.evidence)
                    repair = dict(state_evidence.get("missing_forcing_repair") or {})
                    repair.update(
                        {
                            "status": "rejected",
                            "reason": "canonical_not_ready",
                            "canonical_readiness": _evidence_safe(canonical_readiness),
                        }
                    )
                    state_evidence["missing_forcing_repair"] = repair
                    # Re-emit the token paired with the reason that blocked the
                    # candidate before repair was authorized, not a fixed one.
                    echoed_reason = _authorized_repair_blocker_reason(state_decision)
                    state_evidence.update(
                        {
                            "decision": _MISSING_FORCING_BLOCKER_DECISION_TOKENS[echoed_reason],
                            "reason": echoed_reason,
                            "classifier": "missing_upstream_artifact",
                            "restart_stage": "forecast",
                            "restart_from_stage": "forecast",
                        }
                    )
                    blocked.append(
                        _blocked_candidate(
                            candidate,
                            echoed_reason,
                            state_evidence=state_evidence,
                        )
                    )
                    continue
                if _canonical_evidence_is_fresh_zero_row(canonical_readiness):
                    state_evidence = {}
                    if state_decision is not None and state_decision.action == "retry":
                        state_evidence.update(state_decision.evidence)
                    state_evidence["canonical_readiness"] = canonical_readiness
                    if raw_manifest_restart is not None:
                        state_evidence.update(raw_manifest_restart)
                        raw_manifest_restart_applied = True
                    else:
                        state_evidence.update(_production_raw_manifest_missing_evidence(raw_candidate_state))
                        blocked.append(
                            _blocked_candidate(
                                candidate,
                                "nfs_raw_manifest_required",
                                state_evidence=state_evidence,
                            )
                        )
                        continue
                    candidate = _candidate_with_state_evidence(candidate, state_evidence)
                else:
                    state_evidence = {"canonical_readiness": canonical_readiness}
                    if state_decision is not None:
                        state_evidence["candidate_state"] = state_decision.evidence
                    blocked.append(
                        _blocked_candidate(
                            candidate,
                            str(canonical_readiness.get("reason") or "canonical_incomplete"),
                            state_evidence=state_evidence,
                        )
                    )
                    continue
            elif canonical_readiness is not None:
                candidate = _candidate_with_state_evidence(
                    candidate,
                    {"canonical_readiness": canonical_readiness},
                )
            if (
                state_decision is not None
                and state_decision.action == "retry"
                and not _candidate_is_fresh_full_chain(candidate)
                and not raw_manifest_restart_applied
            ):
                candidate = _candidate_with_state_evidence(candidate, state_decision.evidence)
            if state_decision is None:
                repaired_state_evidence = context.repaired_state_audit_evidence_builder(
                    candidate,
                    raw_candidate_state,
                )
                if repaired_state_evidence is not None:
                    candidate = _candidate_with_state_evidence(candidate, repaired_state_evidence)
            if has_active_orchestration is None:
                has_active_orchestration = bool(
                    callable(active_orchestration_provider)
                    and active_orchestration_provider(
                        source_id=discovery.source_id,
                        cycle_time=discovery.cycle_time,
                    )
                )
            active_slurm_jobs = (
                list(
                    context.active_slurm_jobs_provider_caller(
                        active_slurm_jobs_provider,
                        source_id=discovery.source_id,
                        cycle_time=discovery.cycle_time,
                        model_id=model.model_id,
                        limit=context.config.candidate_state_job_limit,
                    )
                )
                if callable(active_slurm_jobs_provider)
                else []
            )
            active_slurm_jobs = context.active_slurm_jobs_bounder(
                active_slurm_jobs,
                max_jobs=context.config.candidate_state_job_limit,
            )
            slurm_state_sync: dict[str, Any] | None = None
            if active_slurm_jobs and not context.config.cancel_active_slurm and not context.config.dry_run:
                cycle_id = cycle_id_for(discovery.source_id, discovery.cycle_time)
                sync = None
                if allow_slurm_status_sync:
                    sync = getattr(context.orchestrator_for(discovery.source_id), "sync_cycle_statuses", None)
                if allow_slurm_status_sync and callable(sync):
                    try:
                        synced_updates = context.active_slurm_jobs_bounder(
                            [dict(item) for item in sync(cycle_id)],
                            max_jobs=context.config.candidate_state_job_limit,
                        )
                    except Exception as error:
                        slurm_state_sync = _slurm_status_sync_failed_evidence(
                            candidate,
                            cycle_id=cycle_id,
                            active_slurm_jobs=active_slurm_jobs,
                            error=error,
                        )
                        slurm_status_sync_evidence.append(slurm_state_sync)
                        skipped.append(
                            {
                                **candidate.to_dict(),
                                "reason": "active_slurm_status_sync_failed",
                                "active_slurm_jobs": _evidence_safe(active_slurm_jobs),
                                "sync_required": True,
                                "sync_attempted": True,
                                "mutation_outcome": UNKNOWN_AFTER_ATTEMPT,
                                "state_evidence": {"slurm_state_sync": slurm_state_sync},
                            }
                        )
                        continue
                    slurm_state_sync = {
                        "cycle_id": cycle_id,
                        "status": "synced",
                        "updates": synced_updates,
                        "terminal_updates": [
                            item
                            for item in synced_updates
                            if str(item.get("status") or "")
                            in CANDIDATE_CONSTRUCTION_TERMINAL_PIPELINE_STATUSES
                        ],
                    }
                    slurm_status_sync_evidence.append(slurm_state_sync)
                    if synced_updates:
                        if callable(state_provider):
                            raw_candidate_state = context.candidate_state_provider_caller(
                                state_provider,
                                source_id=discovery.source_id,
                                cycle_time=discovery.cycle_time,
                                model_id=model.model_id,
                                run_id=candidate.run_id,
                                forcing_version_id=candidate.forcing_version_id,
                                candidate_id=candidate.candidate_id,
                                retry_limit=context.config.retry_limit,
                                job_limit=context.config.candidate_state_job_limit,
                                event_limit=context.config.candidate_state_event_limit,
                            )
                            state_decision = context.candidate_state_decider(candidate, raw_candidate_state)
                            state_decision, warm_admission_blocker = _candidate_warm_admission_decision(
                                context.config,
                                candidate,
                                raw_candidate_state,
                                state_decision,
                                strict_warm_start=strict_warm_start,
                                admission_evidence={"slurm_state_sync": slurm_state_sync},
                            )
                            if warm_admission_blocker is not None:
                                blocked.append(warm_admission_blocker)
                                continue
                        if state_decision is not None:
                            state_decision = CandidateStateDecision(
                                action=state_decision.action,
                                reason=state_decision.reason,
                                evidence={
                                    **dict(state_decision.evidence),
                                    "slurm_state_sync": slurm_state_sync,
                                },
                            )
                        if state_decision is not None and context.candidate_state_identity_mismatch_detector(
                            state_decision.evidence,
                        ):
                            blocked.append(
                                _blocked_candidate(
                                    candidate,
                                    "production_identity_mismatch",
                                    state_evidence=state_decision.evidence,
                                )
                            )
                            continue
                        active_slurm_jobs = (
                            context.active_slurm_jobs_bounder(
                                list(
                                    context.active_slurm_jobs_provider_caller(
                                        active_slurm_jobs_provider,
                                        source_id=discovery.source_id,
                                        cycle_time=discovery.cycle_time,
                                        model_id=model.model_id,
                                        limit=context.config.candidate_state_job_limit,
                                    )
                                ),
                                max_jobs=context.config.candidate_state_job_limit,
                            )
                            if callable(active_slurm_jobs_provider)
                            else []
                        )
                        if state_decision is not None and state_decision.action == "retry":
                            candidate = _candidate_with_state_evidence(candidate, state_decision.evidence)
                        elif state_decision is None:
                            state_evidence = {"slurm_state_sync": slurm_state_sync}
                            repaired_state_evidence = context.repaired_state_audit_evidence_builder(
                                candidate,
                                raw_candidate_state,
                            )
                            if repaired_state_evidence is not None:
                                state_evidence.update(repaired_state_evidence)
                            candidate = _candidate_with_state_evidence(candidate, state_evidence)
                elif not allow_slurm_status_sync:
                    skipped.append(
                        {
                            **candidate.to_dict(),
                            "reason": "active_slurm_status_sync_deferred",
                            "cycle_id": cycle_id,
                            "active_slurm_jobs": _evidence_safe(active_slurm_jobs),
                            "sync_required": True,
                            "sync_attempted": False,
                            "mutation_occurred": False,
                        }
                    )
                    continue
            # #3478: the output-absence recompute's own cap.  The only point the
            # first decision (past the strict warm-start rewrites) and both post-sync
            # re-decisions (which skip them) converge with no rewrite after it.
            state_decision = _missing_forecast_output_recompute_cap(
                context.active_repository, candidate, state_decision
            )
            if state_decision is not None and state_decision.action == "blocked":
                blocked.append(
                    _blocked_candidate(
                        candidate,
                        state_decision.reason or "candidate_state_blocked",
                        state_evidence=state_decision.evidence,
                    )
                )
                continue
            if (
                state_decision is not None
                and state_decision.action == "skip"
                and not (context.config.cancel_active_slurm and state_decision.reason == "active_slurm_job")
            ):
                skipped.append(
                    {
                        **candidate.to_dict(),
                        "reason": state_decision.reason,
                        "state_evidence": _evidence_safe(state_decision.evidence),
                    }
                )
                continue
            cycle_active_blocks_candidate = (
                has_active_orchestration
                and not callable(state_provider)
                and not (context.config.cancel_active_slurm and active_slurm_jobs)
            )
            if cycle_active_blocks_candidate and context.candidate_state_scoped_retry_detector(
                state_decision,
            ):
                cycle_active_blocks_candidate = False
            if cycle_active_blocks_candidate:
                skipped.append({**candidate.to_dict(), "reason": "active_duplicate_pipeline"})
                continue
            if active_slurm_jobs:
                active_slurm_skip: dict[str, Any]
                if context.config.cancel_active_slurm:
                    active_slurm_skip = {
                        **candidate.to_dict(),
                        "reason": "cancel_requested_active_slurm",
                        "active_slurm_jobs": _evidence_safe(active_slurm_jobs),
                        "replacement_submitted": False,
                    }
                else:
                    active_slurm_skip = {
                        **candidate.to_dict(),
                        "reason": "active_slurm_job",
                        "active_slurm_jobs": _evidence_safe(active_slurm_jobs),
                    }
                if slurm_state_sync is not None:
                    skip_evidence = dict(active_slurm_skip.get("state_evidence") or {})
                    skip_evidence["slurm_state_sync"] = slurm_state_sync
                    active_slurm_skip["state_evidence"] = _evidence_safe(skip_evidence)
                skipped.append(active_slurm_skip)
                continue
            if state_decision is not None and state_decision.action == "skip":
                skip_evidence = dict(state_decision.evidence)
                if slurm_state_sync is not None:
                    skip_evidence["slurm_state_sync"] = slurm_state_sync
                skipped.append(
                    {
                        **candidate.to_dict(),
                        "reason": state_decision.reason,
                        "state_evidence": _evidence_safe(skip_evidence),
                    }
                )
                continue
            if (
                context.active_repository is not None
                and context.active_repository.has_active_pipeline(
                    source_id=discovery.source_id,
                    cycle_time=discovery.cycle_time,
                    model_id=model.model_id,
                )
                and not context.candidate_state_scoped_retry_detector(state_decision)
            ):
                skipped.append({**candidate.to_dict(), "reason": "active_duplicate_pipeline"})
                continue
            candidates.append(candidate)
    # Issue #1081 §8.6: emit predecessor-select candidates for every §8
    # ``block_predecessor_pending`` block AFTER the main loop so the deep
    # candidate-factory / decision plumbing stays untouched.  The helper
    # runs the same strict-warm-start gate on each emitted candidate so a
    # predecessor whose own §8 gate blocks lands in ``blocked`` with its
    # own typed reason rather than silently masquerading as admittable.
    #
    # R2-B3 (round-2 review): pass ``max_candidates`` so an admitted
    # predecessor prepend cannot bypass the fail-closed governance cap.
    # R2-C3: hand the active_repository down so §8.6 can skip predecessor
    # cycles whose prior pipeline is still in-flight.
    # R2-C4: bind the emission summary + attach the summary to the affected
    # successor blocked entries so operators can audit
    # ``emitted / blocked / skipped / truncated`` counts without needing a
    # new tuple slot on the caller-facing shape.  The natural home is the
    # successor block's ``state_evidence`` — that block is the reason the
    # emitter fired in the first place.
    from services.orchestrator import scheduler_backfill_predecessor as _bf
    predecessor_emission_evidence = _bf.emit_predecessor_candidates(
        models=models, cycles=cycles, candidates=candidates, blocked=blocked,
        candidate_factory=context.candidate_factory,
        strict_warm_start_for_candidate=context.strict_warm_start_for_candidate,
        blocked_candidate_factory=_blocked_candidate,
        active_repository=context.active_repository,
        max_candidates=max_candidates,
        # R3-C-1: hand the main-loop ``skipped`` list down so §8.6's pre-admit
        # cap projection matches ``candidates + blocked + skipped`` at line
        # 185; otherwise admitted predecessors can silently breach the cap.
        skipped=skipped,
        # #1735 §3.2: the emitter must never prepend a predecessor candidate
        # at a cycle earlier than that model's own cutover — that prepend is
        # what recurses backward out of the window.
        lineage_cutover_for_model_source=context.lineage_cutover_for_model_source,
        # #3620: the predecessor's own state decision, read and decided as above.
        predecessor_state_decision=_predecessor_state_decision(context, state_provider),
    )
    if predecessor_emission_evidence:
        _bf.attach_emission_summary_to_blocked(
            blocked, predecessor_emission_evidence
        )
    # #1555 round 4 (c3-01): THE SINK.  Every site that writes a candidate's
    # restart stage is a source; this list is the single sink, and the one-shot
    # confirmation invariant is a property of the sink.  Three review rounds each
    # found a different source and fixed only that one, so enforcement moves here
    # -- after EVERY writer, including the §8.6 emission above, which prepends to
    # this same list object after the main loop has ended.
    _refuse_confirmed_candidates_off_forecast(candidates, blocked)
    return candidates, blocked, skipped, duplicate_exclusions, slurm_status_sync_evidence


def _predecessor_state_decision(
    context: SchedulerCandidateConstructionContext,
    state_provider: object,
) -> Callable[[SchedulerCandidateLike], CandidateStateDecision | None] | None:
    """#3620: the §8.6 emitter's state decision for a predecessor candidate.

    The state is read with the main loop's provider call and decided by the
    same decider (``classify_candidate_state`` in ``build_candidates``, the
    decider's default ``event_evidence``); the identity comes from the
    candidate, which the emitter builds from the predecessor's discovery.  The
    emitter acts on this RAW decider result only -- a ``blocked`` action and
    the manual-retry request; the blocks and rewrites the main loop applies
    AFTER the decider (the recompute cap, the strict budget leg, the repair
    policy, warm admission) are not applied to an emitted predecessor.
    ``None`` when no state provider is callable -- the main loop then decides
    nothing either.
    """

    if not callable(state_provider):
        return None

    def _decide(candidate: SchedulerCandidateLike) -> CandidateStateDecision | None:
        raw_candidate_state = context.candidate_state_provider_caller(
            state_provider,
            source_id=candidate.source_id,
            cycle_time=candidate.cycle_time_utc,
            model_id=candidate.model_id,
            run_id=candidate.run_id,
            forcing_version_id=candidate.forcing_version_id,
            candidate_id=candidate.candidate_id,
            retry_limit=context.config.retry_limit,
            job_limit=context.config.candidate_state_job_limit,
            event_limit=context.config.candidate_state_event_limit,
        )
        return context.candidate_state_decider(candidate, raw_candidate_state)

    return _decide


def _source_blocked_evidence(candidate: SchedulerCandidateLike, discovery: CycleDiscovery) -> dict[str, Any]:
    retryable = True if discovery.retryable is None else bool(discovery.retryable)
    reason = discovery.reason or "source_cycle_unavailable"
    classifier = discovery.classifier or (
        "source_unavailable" if reason == "source_cycle_unavailable" else discovery.status or "unavailable"
    )
    evidence = {
        "decision": "blocked_retryable" if retryable else "blocked_permanent",
        "reason": reason,
        "failure": {
            "classifier": classifier,
            "status": discovery.status or "unavailable",
            "reason_code": _reason_code(reason),
            "retryable": retryable,
            "permanent": not retryable,
            "attempt": 0,
            "retry_limit": None,
        },
        "retry_policy": {
            "automatic_retry_allowed": retryable,
            "enum_safe_storage": "scheduler_evidence",
            "unsupported_db_enum_written": False,
        },
        "storage": {
            "met_forecast_cycle_status_written": None,
            "ops_pipeline_event_details": True,
        },
        "identity": {
            "candidate_id": candidate.candidate_id,
            "run_id": candidate.run_id,
            "forcing_version_id": candidate.forcing_version_id,
            "source_id": discovery.source_id,
            "cycle_id": discovery.cycle_id,
            "cycle_time_utc": _format_utc(discovery.cycle_time),
            "cycle_hour": discovery.cycle_hour,
            "probe_uri": _source_secret_text_safe(discovery.probe_uri) if discovery.probe_uri is not None else None,
        },
    }
    if discovery.evidence:
        evidence["source_discovery"] = _source_discovery_evidence_safe(discovery.evidence)
    return _evidence_safe(evidence)


def _model_lineage_cutover(
    context: SchedulerCandidateConstructionContext,
    model: SchedulerModelLike,
    discovery: CycleDiscovery,
) -> _scheduler_lineage.LineageCutover | None:
    """This model's own state-lineage cutover for this cycle's source (#1735).

    ``None`` — no resolver wired, or the model never cloned — leaves the
    model admitted exactly as before this change.
    """

    resolver = context.lineage_cutover_for_model_source
    if not callable(resolver):
        return None
    return resolver(str(model.model_id), str(discovery.source_id))


def _direct_grid_model_source_is_out_of_scope(
    model: SchedulerModelLike,
    discovery: CycleDiscovery,
) -> bool:
    """Exclude an expected source-scoped variant mismatch before candidate creation.

    A direct-grid registry contains one model variant per basin and forcing
    source.  Pairing every variant with every discovered source would create a
    Cartesian product in which half the rows are intentionally inapplicable.
    Those rows are not failed work and therefore must not become candidates.

    Only the parser's precise source-scope mismatch is excluded here.  Missing
    or malformed contracts continue into ``_direct_grid_source_scope_block``
    below so contract corruption still fails closed with evidence.
    """

    resource_profile = getattr(model, "resource_profile", None)
    direct_grid_section = (
        resource_profile.get("direct_grid_forcing")
        if isinstance(resource_profile, Mapping)
        else None
    )
    if direct_grid_section is None:
        return False
    manifest = {
        "forcing_mapping_mode": "direct_grid",
        "direct_grid_forcing": direct_grid_section,
    }
    try:
        load_forcing_mapping_contract_from_manifest(
            manifest,
            source_id=discovery.source_id,
        )
    except DirectGridContractError as error:
        return str(error) == _DIRECT_GRID_SOURCE_SCOPE_ERROR_MESSAGE
    return False


def _direct_grid_source_scope_block(
    candidate: SchedulerCandidateLike,
    discovery: CycleDiscovery,
) -> SchedulerCandidateLike | None:
    """Fail-closed source-scope precondition (Epic #961, §4.1, INV-4/INV-5).

    Legacy IDW candidates (no ``resource_profile.direct_grid_forcing``) are
    passed through unchanged. When a direct-grid contract is present, invoke
    the shared parser with the requested ``source_id``: the parser's own
    membership check raises when the source is outside
    ``applicable_source_ids``. That out-of-scope error blocks the candidate
    with a distinct reason code; any other parser failure indicates a
    malformed contract row and is blocked under a separate reason code.
    The candidate never reaches ``forcing_producer.produce`` (INV-5).
    """

    resource_profile = candidate.resource_profile
    direct_grid_section = (
        resource_profile.get("direct_grid_forcing")
        if isinstance(resource_profile, Mapping)
        else None
    )
    if direct_grid_section is None:
        return None
    manifest = {
        "forcing_mapping_mode": "direct_grid",
        "direct_grid_forcing": direct_grid_section,
    }
    try:
        load_forcing_mapping_contract_from_manifest(manifest, source_id=discovery.source_id)
    except DirectGridContractError as error:
        if str(error) == _DIRECT_GRID_SOURCE_SCOPE_ERROR_MESSAGE:
            return _blocked_candidate(
                candidate,
                _DIRECT_GRID_SOURCE_OUT_OF_SCOPE_REASON,
                state_evidence=_direct_grid_source_out_of_scope_evidence(discovery, error),
            )
        return _blocked_candidate(
            candidate,
            _DIRECT_GRID_CONTRACT_INVALID_REASON,
            state_evidence=_direct_grid_contract_invalid_evidence(discovery, error),
        )
    return None


def _direct_grid_source_out_of_scope_evidence(
    discovery: CycleDiscovery,
    error: DirectGridContractError,
) -> dict[str, Any]:
    payload = error.to_dict()
    applicable = payload.get("applicable_source_ids") or ()
    return {
        "direct_grid_source_scope": {
            "code": _DIRECT_GRID_SOURCE_OUT_OF_SCOPE_REASON,
            "requested_source_id": discovery.source_id,
            "normalized_source_id": error.source_id,
            "applicable_source_ids": list(applicable),
            "message": str(error),
        }
    }


def _direct_grid_contract_invalid_evidence(
    discovery: CycleDiscovery,
    error: DirectGridContractError,
) -> dict[str, Any]:
    return {
        "direct_grid_contract": {
            "code": _DIRECT_GRID_CONTRACT_INVALID_REASON,
            "requested_source_id": discovery.source_id,
            "field": error.field,
            "message": str(error),
            "error": error.to_dict(),
        }
    }


def _reason_code(reason: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", reason.upper()).strip("_") or "UNKNOWN"


def _canonical_readiness_unavailable_evidence(
    discovery: CycleDiscovery,
    candidate: SchedulerCandidateLike,
    *,
    forecast_hours: Sequence[int],
    policy_identity: Mapping[str, Any],
    source_object_identity: Mapping[str, Any],
    reason: str,
    dependency: str,
    retryable: bool,
    error: Exception | None = None,
) -> dict[str, Any]:
    failure: dict[str, Any] = {
        "classifier": "dependency_unavailable" if "absent" in reason or "unavailable" in reason else "query_failed",
        "reason_code": _reason_code(reason),
        "dependency": dependency,
        "retryable": retryable,
        "permanent": not retryable,
    }
    if error is not None:
        failure["error_type"] = type(error).__name__
        failure["error_message_redacted"] = True
    return _evidence_safe(
        {
            "source": discovery.source_id,
            "source_id": discovery.source_id,
            "cycle_id": discovery.cycle_id,
            "cycle_time": _format_utc(discovery.cycle_time),
            "status": "canonical_unavailable",
            "ready": False,
            "reason": reason,
            "canonical_product_id": _candidate_canonical_product_id(candidate),
            "model_id": candidate.model_id,
            "basin_id": candidate.basin_id,
            "expected_leads": list(forecast_hours),
            "accepted_horizon": _accepted_horizon_from_hours(forecast_hours),
            "policy_identity": dict(policy_identity),
            "source_object_identity": dict(source_object_identity),
            "policy_identity_matched": False,
            "source_object_identity_matched": False,
            "dependency": {
                "name": dependency,
                "status": "unavailable",
                "retryable": retryable,
            },
            "failure": failure,
        }
    )


def _canonical_candidate_row_count(canonical_readiness: Mapping[str, Any] | None) -> int:
    """Count canonical rows already present for this cycle."""

    if not isinstance(canonical_readiness, Mapping):
        return 0
    try:
        return int(canonical_readiness.get("candidate_row_count") or 0)
    except (TypeError, ValueError):
        return 0


def _canonical_evidence_is_fresh_zero_row(canonical_readiness: Mapping[str, Any] | None) -> bool:
    """True only for a genuine readiness evaluation that found zero canonical rows."""

    if not isinstance(canonical_readiness, Mapping):
        return False
    if "candidate_row_count" not in canonical_readiness:
        return False
    if str(canonical_readiness.get("status") or "") == "canonical_unavailable":
        return False
    if str(canonical_readiness.get("reason") or "") == "no_expected_leads":
        return False
    if not canonical_readiness.get("expected_leads"):
        return False
    return _canonical_candidate_row_count(canonical_readiness) == 0


def _candidate_is_fresh_full_chain(candidate: SchedulerCandidateLike) -> bool:
    state_evidence = candidate.state_evidence
    if not isinstance(state_evidence, Mapping):
        return False
    marker = state_evidence.get("fresh_ingestion")
    if not isinstance(marker, Mapping):
        return False
    return bool(marker.get("required")) and str(marker.get("mode") or "") == "full_chain"


#: #1555 round 4: the sink refusal for a confirmed candidate whose effective
#: restart stage is not ``forecast``.  A ``blocked_*`` token, so it is absent
#: from both forced-resubmit whitelists by construction -- both are closed sets
#: of ``retry_*`` literals (``chain_forced_resubmit.py``,
#: ``chain_runtime_utils.py``) and nothing can revive it into a submission.
OPERATOR_REENTRY_SINK_REFUSAL_DECISION = "blocked_operator_reentry_restart_stage_refused"
OPERATOR_REENTRY_SINK_REFUSAL_REASON = "operator_reentry_restart_stage_not_forecast"


def _candidate_effective_restart_stage(candidate: SchedulerCandidateLike) -> str | None:
    """The restart stage the RUN MANIFEST's own top-level key carries, or ``None``.

    Not the raw evidence key: ``_candidate_basin_manifest``
    (``scheduler_candidate_manifest._manifest_restart_stage``) writes the
    manifest's top-level ``restart_stage`` from ``state_evidence["restart_stage"]``
    (else a downstream-stage ``restart_from_stage``) and ONLY when the candidate
    is not a fresh full-chain ingestion.  So a ``full_chain`` marker is an
    effective stage of ``None`` however the evidence key reads.

    Since #2416 the chain resolves its start (``_restart_stage_from_basins``)
    from that top-level key ONLY -- no ``state_evidence`` fallback -- so the
    manifest key is exactly where the chain starts.  The contract here is still
    NOT equality with it; it is that every divergence points in the REFUSING
    direction:

    * Truthy ``state_evidence["restart_stage"]`` and no fresh-full-chain marker:
      the manifest carries that value, the chain reads it, and the two agree.
    * Falsy key, or blanked by the fresh-full-chain exclusion: this function
      returns ``None`` and the sink's positive ``== "forecast"`` comparison
      refuses -- including when the manifest carries a ``restart_from_stage``
      fallback the chain WOULD start at.

    So a confirmed candidate can be refused for a stage the chain would have
    started at, but never admitted for one it would not.  ``restart_from_stage``
    is deliberately not consulted here; that asymmetry is what keeps the
    divergence fail-closed, so it must not be "fixed" by teaching this function
    the fallback.
    """

    state_evidence = candidate.state_evidence
    if not isinstance(state_evidence, Mapping):
        return None
    if _candidate_is_fresh_full_chain(candidate):
        return None
    stage = state_evidence.get("restart_stage")
    return str(stage) if stage not in (None, "") else None


def _refuse_confirmed_candidates_off_forecast(
    candidates: list[SchedulerCandidateLike],
    blocked: list[SchedulerCandidateLike],
) -> None:
    """Refuse, at the sink, any confirmed candidate that would not restart at ``forecast``.

    The re-entry provenance is stamped ONLY at a forecast-cohort reservation, so
    a confirmed candidate that restarts anywhere else submits work whose ability
    to move the count its confirmation is pinned to depends on a stage the
    operator never authorized -- succeed and it stamps, fail and it has submitted
    for real, moved nothing, and left the signature armed.  There is no third
    kind of event: move the count, or be refused before submitting.

    Keyed on ``candidate.state_evidence``, never on the originating decision's
    evidence: ``scheduler_candidates.py`` has a rewrite that builds the
    candidate's evidence as a NEW dict, copies the decision's evidence into it
    (confirmation block included) and overwrites the restart stage there, without
    ever touching the decision -- a decision-keyed check cannot see it.  The
    comparison is positive (``== "forecast"``), so an absent, null, empty,
    earlier OR later stage is refused on the same footing; a denylist of
    known-bad stages is exactly the shape that missed this three rounds running.

    Absence and corruption are separated (C-2): the key being ABSENT is the
    ordinary unconfirmed candidate and is kept, while the key being PRESENT with
    a non-``Mapping`` value is refused with its own ``malformed_confirmation``
    discriminator -- a fail-closed guard may not admit a block it cannot even
    read.  No writer currently produces a scalar here: both writers
    (``scheduler_candidates.py:2632-2633`` and ``:2812-2813``) build the block
    through ``scheduler_generation.operator_reentry_confirmation_evidence``
    (``scheduler_generation.py:1612-1615``), which always returns a ``dict``.
    ``_merge_state_evidence``'s ``else: merged[key] = value`` branch
    (``scheduler_candidates.py:2274-2275``) would nevertheless let a scalar
    replace the block wholesale if any future writer emitted one, so this branch
    is closed BY CONSTRUCTION, not because the scalar is unreachable today.

    Mutates ``candidates`` in place -- the §8.6 emitter already mutates this same
    list object and the caller returns it.
    """

    kept: list[SchedulerCandidateLike] = []
    for candidate in candidates:
        state_evidence = candidate.state_evidence
        if not isinstance(state_evidence, Mapping) or "operator_reentry_confirmation" not in state_evidence:
            kept.append(candidate)
            continue
        confirmation = state_evidence["operator_reentry_confirmation"]
        malformed_confirmation = not isinstance(confirmation, Mapping)
        effective_restart_stage = _candidate_effective_restart_stage(candidate)
        if not malformed_confirmation and effective_restart_stage == "forecast":
            kept.append(candidate)
            continue
        assert isinstance(state_evidence, Mapping)
        # The offending stage is NOT rewritten back to ``forecast``: the blocked
        # row must show the operator what the chain would have done.  It is
        # reported in its own bounded block instead.
        sink_refusal: dict[str, Any] = {
            "refused_restart_stage": state_evidence.get("restart_stage"),
            "refused_restart_from_stage": state_evidence.get("restart_from_stage"),
            "effective_restart_stage": effective_restart_stage,
            "fresh_full_chain": _candidate_is_fresh_full_chain(candidate),
        }
        if malformed_confirmation:
            # The bounded echo below cannot be built from a non-``Mapping``, so
            # the operator gets the discriminator and the offending type instead.
            sink_refusal["malformed_confirmation"] = True
            sink_refusal["confirmation_type"] = type(confirmation).__name__
        else:
            sink_refusal["confirmation"] = {
                "decision": confirmation.get("decision"),
                "request_id": confirmation.get("request_id"),
            }
        blocked.append(
            _blocked_candidate(
                candidate,
                OPERATOR_REENTRY_SINK_REFUSAL_REASON,
                state_evidence={
                    "decision": OPERATOR_REENTRY_SINK_REFUSAL_DECISION,
                    "reason": OPERATOR_REENTRY_SINK_REFUSAL_REASON,
                    "classifier": "operator_reentry_authorization_scope",
                    "native_shud_resubmitted": False,
                    "replacement_submitted": False,
                    "operator_reentry_sink_refusal": sink_refusal,
                    "retry_policy": {
                        "automatic_retry_allowed": False,
                        "manual_retry_required": True,
                        **_OPERATOR_REENTRY_POLICY,
                    },
                },
            )
        )
    candidates[:] = kept


def _nfs_raw_manifest_gate(raw_state: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw_state, Mapping):
        return None
    evidence = raw_state.get("nfs_raw_manifest")
    if not isinstance(evidence, Mapping):
        return None
    return _evidence_safe(dict(evidence))


def _nfs_raw_manifest_block_reason(evidence: Mapping[str, Any]) -> str:
    reason = str(evidence.get("reason") or evidence.get("status") or "unavailable")
    return reason if reason.startswith("nfs_raw_manifest_") else f"nfs_raw_manifest_{reason}"


def _is_explicit_missing_forcing_repair_target(
    config: SchedulerConfigLike,
    cycle_time: datetime,
) -> bool:
    if not bool(getattr(config, "repair_missing_forcing", False)):
        return False
    target_cycle = getattr(config, "repair_missing_forcing_cycle_time", None)
    return isinstance(target_cycle, datetime) and _format_utc(target_cycle) == _format_utc(
        cycle_time
    )


def _missing_forcing_repair_policy_evidence(
    config: SchedulerConfigLike,
    candidate: SchedulerCandidateLike,
) -> dict[str, Any]:
    target_cycle = getattr(config, "repair_missing_forcing_cycle_time", None)
    return {
        "policy": "operator_exact_cycle_missing_forcing_repair",
        "requested": True,
        "target_cycle_time": _format_utc(target_cycle) if isinstance(target_cycle, datetime) else None,
        "candidate_cycle_time": _format_utc(candidate.cycle_time_utc),
        "source_id": candidate.source_id,
        "model_id": candidate.model_id,
        "candidate_id": candidate.candidate_id,
        "default_policy": "fail_closed",
        "plan_only": bool(config.dry_run),
    }


def _missing_forcing_repair_rejected_decision(
    config: SchedulerConfigLike,
    candidate: SchedulerCandidateLike,
    decision: CandidateStateDecision,
    reason: str,
    **details: Any,
) -> CandidateStateDecision:
    original_evidence = dict(decision.evidence)
    original_raw_manifest = original_evidence.get("nfs_raw_manifest")
    if isinstance(original_raw_manifest, Mapping):
        original_evidence["nfs_raw_manifest"] = _public_raw_manifest_evidence(
            original_raw_manifest
        )
    return CandidateStateDecision(
        "blocked",
        decision.reason,
        {
            **original_evidence,
            "missing_forcing_repair": _evidence_safe(
                {
                    **_missing_forcing_repair_policy_evidence(config, candidate),
                    "status": "rejected",
                    "reason": reason,
                    **details,
                }
            ),
        },
    )


def _repair_precondition_blocker(
    config: SchedulerConfigLike,
    candidate: SchedulerCandidateLike,
    decision: CandidateStateDecision | None,
    ordinary_blocker: SchedulerCandidateLike | None,
    *,
    precondition: str,
) -> SchedulerCandidateLike | None:
    if (
        not _is_explicit_missing_forcing_repair_target(config, candidate.cycle_time_utc)
        or decision is None
        or decision.action != "blocked"
        or decision.reason not in _MISSING_FORCING_BLOCKER_REASONS
        or ordinary_blocker is None
    ):
        return None
    reason = ordinary_blocker.reason or "repair_precondition_blocked"
    rejection = _missing_forcing_repair_rejected_decision(
        config,
        candidate,
        decision,
        reason,
        detail={
            "precondition": precondition,
            "blocker": {
                "reason": reason,
                **dict(ordinary_blocker.state_evidence),
            },
        },
    )
    return _blocked_candidate(
        candidate,
        rejection.reason or decision.reason,
        state_evidence=rejection.evidence,
    )


def _decision_is_stable_missing_forcing_blocker(
    decision: CandidateStateDecision | None,
) -> bool:
    if (
        decision is None
        or decision.action != "blocked"
        or decision.reason not in _MISSING_FORCING_BLOCKER_REASONS
        or decision.evidence.get("classifier") != "missing_upstream_artifact"
        or str(decision.evidence.get("restart_stage") or "") != "forecast"
    ):
        return False
    artifact_guard = decision.evidence.get("artifact_guard")
    return (
        isinstance(artifact_guard, Mapping)
        and artifact_guard.get("artifact_type") == "forcing_package_uri"
        # Reason and stable classifier must be the SAME pair -- a mixed pair is
        # not a contract this channel has ever authorized.
        and artifact_guard.get("stable_classifier")
        == _MISSING_FORCING_BLOCKER_CLASSIFIER_BY_REASON[str(decision.reason)]
        and artifact_guard.get("artifact_exists") is False
    )


def _authorized_repair_blocker_reason(decision: CandidateStateDecision | None) -> str:
    """Recover the blocker reason an authorized repair decision was derived from.

    ``_apply_explicit_missing_forcing_repair_policy`` overwrites ``reason`` with
    ``operator_repair_missing_forcing`` but preserves the original
    ``artifact_guard`` (it only authorizes decisions that passed
    ``_decision_is_stable_missing_forcing_blocker``), so the stable classifier is
    the surviving witness of the underlying reason.
    """

    evidence = decision.evidence if decision is not None else {}
    artifact_guard = evidence.get("artifact_guard") if isinstance(evidence, Mapping) else None
    classifier = artifact_guard.get("stable_classifier") if isinstance(artifact_guard, Mapping) else None
    return _MISSING_FORCING_BLOCKER_REASON_BY_CLASSIFIER.get(
        str(classifier or ""),
        "missing_forcing_package_uri",
    )


def _candidate_warm_admission_decision(
    config: SchedulerConfigLike,
    candidate: SchedulerCandidateLike,
    raw_state: Mapping[str, Any] | None,
    decision: CandidateStateDecision | None,
    *,
    strict_warm_start: Mapping[str, Any] | None,
    admission_evidence: Mapping[str, Any] | None = None,
) -> tuple[CandidateStateDecision | None, SchedulerCandidateLike | None]:
    """Classify repair and preserve the ordinary strict-warm admission gate.

    A failed warm gate can be evaluated by the repair policy only for the exact
    operator target carrying the stable stored missing-forcing blocker.  All
    other state classifications retain the same typed warm blocker as an
    ordinary scheduler pass.  The helper owns both initial and post-sync
    reclassification so a process-wide repair flag cannot admit siblings.
    """

    can_defer_warm_gate = _is_explicit_missing_forcing_repair_target(
        config,
        candidate.cycle_time_utc,
    ) and _decision_is_stable_missing_forcing_blocker(decision)
    classified = _apply_explicit_missing_forcing_repair_policy(
        config,
        candidate,
        raw_state,
        decision,
        strict_warm_start=strict_warm_start,
    )
    if (
        strict_warm_start is None
        or bool(strict_warm_start.get("ready"))
        or can_defer_warm_gate
    ):
        return classified, None
    state_evidence = dict(strict_warm_start)
    if admission_evidence is not None:
        state_evidence = _merge_state_evidence(state_evidence, admission_evidence)
    return classified, _blocked_candidate(
        candidate,
        str(strict_warm_start.get("reason") or "state_snapshot_index_unavailable"),
        state_evidence=state_evidence,
    )


def _apply_explicit_missing_forcing_repair_policy(
    config: SchedulerConfigLike,
    candidate: SchedulerCandidateLike,
    raw_state: Mapping[str, Any] | None,
    decision: CandidateStateDecision | None,
    *,
    strict_warm_start: Mapping[str, Any] | None,
) -> CandidateStateDecision | None:
    """Authorize one exact-cycle forcing rebuild without weakening the default guard.

    The policy is deliberately evaluated after the normal candidate-state
    decision.  It can only reclassify the stable missing-forcing blocker; every
    other blocker and retry decision remains owned by the normal state machine.

    A candidate carrying an operator re-entry confirmation is refused outright
    (r2-01), ahead of every other precondition -- see the refusal below.  An
    unconfirmed blocker that descends from a §8.7 quarantine retry is refused
    right after it (#2408).
    """

    if not bool(getattr(config, "repair_missing_forcing", False)):
        return decision
    if (
        decision is None
        or decision.action != "blocked"
        or decision.reason not in _MISSING_FORCING_BLOCKER_REASONS
    ):
        return decision

    target_cycle = getattr(config, "repair_missing_forcing_cycle_time", None)
    policy_evidence = _missing_forcing_repair_policy_evidence(config, candidate)

    def rejected(reason: str, **details: Any) -> CandidateStateDecision:
        return _missing_forcing_repair_rejected_decision(
            config,
            candidate,
            decision,
            reason,
            **details,
        )

    confirmation = decision.evidence.get("operator_reentry_confirmation")
    if isinstance(confirmation, Mapping):
        # r2-01: every event descending from a one-shot confirmation must either
        # move the count that confirmation is pinned to or be refused before it
        # can submit -- there is no third kind.  This reclassification is the one
        # rewrite that can be neither: it restarts the retry at ``forcing``
        # (``restart_stage`` below, obeyed by ``chain_forecast_execution.py::_run_cycle_chain_stages``)
        # while the re-entry provenance is stamped ONLY at a forecast-cohort
        # reservation (``chain_forecast_orchestrator_cycle.py:673-684``), and the
        # stamp site cannot be moved -- ``accepted_submit_row_kind``
        # (``accepted_submit_identity.py:519``) returns ``None`` for a
        # non-forecast-cohort stage, so a ``forcing`` row can never be counted.
        # Whether the count moves therefore depends on a stage
        # the operator never authorized: the chain runs forward, so a forcing
        # stage that SUCCEEDS still reaches the reservation and stamps, but a
        # forcing stage that FAILS submits for real
        # (``retry_repair_missing_forcing`` is whitelisted for terminal
        # resubmission) and moves nothing -- and its new run-id prefix resets the
        # stage-scoped attempt, so the budget verdict lapses and the candidate
        # re-enters ``forecast`` automatically, unsigned and unstamped (round 2
        # probes 1-3).  Refuse instead: nothing submits, nothing is consumed, the
        # confirmation stays armed, and the operator restores the model's own
        # forcing (rename backfill only when the rename set is non-empty;
        # otherwise out of band -- see the runbook) -- after which the confirmed
        # re-entry restarts at ``forecast``, is stamped, and moves the count
        # exactly once.
        #
        # Lane-agnostic and arm-agnostic on purpose: both confirmable decisions
        # reach this policy through the same missing-forcing blocker, and a
        # candidate carrying NO confirmation keeps the #1844/§8.5 behaviour
        # byte-for-byte (this is the only branch that reads the block).
        #
        # Round 4: kept as DEFENCE IN DEPTH ahead of the sink guard
        # (``_refuse_confirmed_candidates_off_forecast``).  This one is keyed on
        # the DECISION's evidence because that is what the policy is handed, and
        # it lets the operator see the repair's own refusal reason rather than a
        # downstream one; the sink is what makes the invariant total.
        return rejected(
            "operator_reentry_confirmation_present",
            confirmation={
                "decision": confirmation.get("decision"),
                "request_id": confirmation.get("request_id"),
            },
        )

    # §8.7 extension of r2-01 to UNCONFIRMED candidates (#2408, owner decision
    # (b)): a blocker that descends from a journal-predecessor quarantine retry
    # is a real re-run of the stale lineage.  Reclassified here it would restart
    # at ``forcing``, where no quarantine provenance can ever be stamped (same
    # ``accepted_submit_row_kind`` reasoning as above), so a failing forcing
    # stage would submit without moving the breaker count.  Refuse instead: the
    # candidate stays on the stable missing-forcing blocker, the operator drains
    # it by restoring the model's own forcing, and the quarantine retry then
    # restarts at ``forecast`` and is stamped at the reservation.  Either
    # predicate marks the descent: the identity block survives the blocker via
    # the guard's ``**base_evidence``, and the guard records the planned retry's
    # decision literal.  A blocker carrying neither keeps today's behaviour.
    quarantine_identity = decision.evidence.get("journal_predecessor_identity")
    descent_guard = decision.evidence.get("artifact_guard")
    if isinstance(quarantine_identity, Mapping) or (
        isinstance(descent_guard, Mapping)
        and descent_guard.get("planned_retry_decision") == JOURNAL_PREDECESSOR_QUARANTINE_RETRY_DECISION
    ):
        identity = quarantine_identity if isinstance(quarantine_identity, Mapping) else {}
        return rejected(
            "journal_predecessor_quarantine_present",
            recorded_init_state_id=identity.get("recorded_init_state_id"),
            expected_init_state_id=identity.get("expected_init_state_id"),
        )

    if not isinstance(target_cycle, datetime) or _format_utc(target_cycle) != _format_utc(
        candidate.cycle_time_utc
    ):
        return rejected("exact_cycle_identity_mismatch")
    if not bool(getattr(config, "require_direct_grid", False)):
        return rejected("production_direct_grid_not_required")

    resource_profile = candidate.resource_profile
    direct_grid_section = (
        resource_profile.get("direct_grid_forcing")
        if isinstance(resource_profile, Mapping)
        else None
    )
    if (
        not isinstance(resource_profile, Mapping)
        or resource_profile.get("forcing_mapping_mode") != "direct_grid"
        or not isinstance(direct_grid_section, Mapping)
    ):
        return rejected("candidate_not_direct_grid")
    try:
        load_forcing_mapping_contract_from_manifest(
            {
                "forcing_mapping_mode": "direct_grid",
                "direct_grid_forcing": direct_grid_section,
            },
            source_id=candidate.source_id,
        )
    except DirectGridContractError as error:
        return rejected("direct_grid_contract_invalid", direct_grid_error=error.to_dict())

    artifact_guard = decision.evidence.get("artifact_guard")
    if not _decision_is_stable_missing_forcing_blocker(decision):
        return rejected("missing_forcing_blocker_contract_invalid")
    assert isinstance(artifact_guard, Mapping)
    if artifact_guard.get("unsafe_reason") not in (None, ""):
        return rejected(
            "forcing_artifact_reference_unsafe",
            unsafe_reason=artifact_guard.get("unsafe_reason"),
        )

    warm_state, warm_rejection = _verified_repair_warm_state(candidate, strict_warm_start)
    if warm_state is None:
        return rejected(warm_rejection or "warm_state_missing")

    raw_manifest, raw_rejection = _verified_repair_raw_manifest(config, candidate, raw_state)
    if raw_manifest is None:
        return rejected(raw_rejection or "raw_manifest_not_ready")

    repair_evidence: dict[str, Any] = {
        **dict(decision.evidence),
        "decision": "retry_repair_missing_forcing",
        "reason": "operator_repair_missing_forcing",
        "classifier": "operator_authorized_missing_forcing_repair",
        "restart_stage": "forcing",
        "restart_from_stage": "forcing",
        "native_shud_resubmitted": True,
        "replacement_submitted": False,
        "durable_shud_output_reused": False,
        "cold_fallback_allowed": False,
        "initial_state_selection": "preserved",
        "nfs_raw_manifest": raw_manifest,
        "fresh_ingestion": {"required": False, "mode": "repair_missing_forcing"},
        "raw_manifest_reuse": {
            "status": "ready",
            "source": NFS_RAW_MANIFEST_READY_SOURCE,
            "manifest_uri": raw_manifest.get("manifest_uri"),
        },
        "missing_forcing_repair": {
            **policy_evidence,
            "status": "authorized",
            "reason": "exact_cycle_direct_grid_raw_manifest_ready",
            "restart_stage": "forcing",
            "slurm_stage": "produce_forcing_array",
            "login_node_forcing": False,
        },
        "retry_policy": {
            **dict(decision.evidence.get("retry_policy") or {}),
            "automatic_retry_allowed": False,
            "operator_exact_cycle_repair_authorized": True,
            "cold_fallback_allowed": False,
        },
    }
    repair_evidence["candidate_state"] = _evidence_safe(dict(warm_state))
    repair_evidence["strict_warm_start"] = _evidence_safe(dict(strict_warm_start or {}))
    return CandidateStateDecision(
        "retry",
        "operator_repair_missing_forcing",
        _evidence_safe(repair_evidence),
    )


def _decision_is_authorized_missing_forcing_repair(
    decision: CandidateStateDecision | None,
) -> bool:
    if decision is None or decision.action != "retry":
        return False
    repair = decision.evidence.get("missing_forcing_repair")
    return (
        isinstance(repair, Mapping)
        and repair.get("status") == "authorized"
        and decision.evidence.get("restart_stage") == "forcing"
    )


def _verified_repair_raw_manifest(
    config: SchedulerConfigLike,
    candidate: SchedulerCandidateLike,
    raw_state: Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, str | None]:
    recorded = _nfs_raw_manifest_gate(raw_state)
    if recorded is None or recorded.get("status") != "ready" or recorded.get("required") is not True:
        return None, "raw_manifest_not_ready"
    if str(recorded.get("source") or "") != NFS_RAW_MANIFEST_READY_SOURCE:
        return None, "raw_manifest_authority_mismatch"
    if not _nfs_raw_manifest_matches_source_cycle(candidate, recorded):
        return None, "raw_manifest_identity_mismatch"
    root = getattr(config, "nfs_raw_manifest_root", None)
    if root in (None, ""):
        return None, "raw_manifest_presence_unverified"
    try:
        actual = nfs_raw_manifest_readiness(
            source_id=candidate.source_id,
            cycle_time=candidate.cycle_time_utc,
            object_store_root=str(root),
            object_store_prefix=str(getattr(config, "nfs_raw_manifest_prefix", "s3://nhms")),
            required=True,
        )
    except (OSError, ValueError):
        return None, "raw_manifest_presence_unverified"
    if actual.get("status") != "ready":
        return None, "raw_manifest_not_ready"
    if not _nfs_raw_manifest_matches_source_cycle(candidate, actual):
        return None, "raw_manifest_identity_mismatch"
    for key in ("manifest_key",):
        recorded_value = recorded.get(key)
        actual_value = actual.get(key)
        if recorded_value not in (None, "") and str(recorded_value) != str(actual_value):
            return None, "raw_manifest_identity_mismatch"
    return _public_raw_manifest_evidence(actual), None


def _verified_repair_warm_state(
    candidate: SchedulerCandidateLike,
    strict_warm_start: Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(strict_warm_start, Mapping):
        return None, "warm_state_missing"
    if strict_warm_start.get("ready") is not True:
        return None, "warm_state_not_ready"
    selected = strict_warm_start.get("candidate_state")
    if not isinstance(selected, Mapping):
        return None, "warm_state_missing"
    required_fields = ("state_id", "uri", "checksum", "valid_time")
    if any(_state_field(selected, field) in (None, "") for field in required_fields):
        return None, "warm_state_identity_incomplete"
    try:
        valid_time = _ensure_utc(
            datetime.fromisoformat(str(_state_field(selected, "valid_time")).replace("Z", "+00:00"))
        )
    except (TypeError, ValueError):
        return None, "warm_state_identity_incomplete"
    if _format_utc(valid_time) != _format_utc(candidate.cycle_time_utc):
        return None, "warm_state_valid_time_mismatch"
    lineage = selected.get("init_state_lineage") or selected.get("lineage")
    quality = str(selected.get("init_state_quality") or selected.get("quality") or "").lower()
    start_mode = str(lineage.get("start_mode") or "").lower() if isinstance(lineage, Mapping) else ""
    if not isinstance(lineage, Mapping) or not lineage:
        return None, "warm_state_identity_incomplete"
    if "cold" in quality or (start_mode and not start_mode.startswith("warm")):
        return None, "warm_state_not_warm"
    return dict(selected), None


def _production_raw_manifest_missing_evidence(raw_state: Mapping[str, Any] | None) -> dict[str, Any]:
    evidence = _nfs_raw_manifest_gate(raw_state)
    if evidence is not None:
        return {"nfs_raw_manifest": evidence}
    return {
        "nfs_raw_manifest": {
            "status": "missing",
            "ready": False,
            "required": True,
            "source": "node27_nfs_raw_manifest",
            "reason": "production_download_retired",
        }
    }


def _source_raw_manifest_restart_evidence(
    candidate: SchedulerCandidateLike,
    raw_state: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(raw_state, Mapping):
        return None
    nfs_evidence = _nfs_raw_manifest_gate(raw_state)
    manifest_uri = None
    source = "forecast_cycle"
    payload: dict[str, Any] = {}
    if nfs_evidence is not None and nfs_evidence.get("status") == "ready":
        if not _nfs_raw_manifest_matches_source_cycle(candidate, nfs_evidence):
            return None
        manifest_uri = nfs_evidence.get("manifest_uri")
        source = str(nfs_evidence.get("source") or "nfs_raw_manifest")
        payload["nfs_raw_manifest"] = nfs_evidence
    if manifest_uri in (None, ""):
        forecast_cycle = raw_state.get("forecast_cycle")
        if not isinstance(forecast_cycle, Mapping):
            return None
        status = str(forecast_cycle.get("status") or "")
        manifest_uri = forecast_cycle.get("manifest_uri")
        if status not in RAW_MANIFEST_READY_CYCLE_STATUSES or manifest_uri in (None, ""):
            return None
        if not _raw_manifest_uri_matches_source_cycle(
            str(manifest_uri),
            source_id=candidate.source_id,
            cycle_time=candidate.cycle_time_utc,
        ):
            return None
        payload["forecast_cycle"] = _evidence_safe(dict(forecast_cycle))
    return {
        **payload,
        "restart_stage": "convert",
        "restart_from_stage": "convert",
        "restart_reason": "raw_manifest_ready_without_canonical",
        "fresh_ingestion": {"required": False, "mode": "reuse_raw_then_convert"},
        "raw_manifest_reuse": {
            "status": "ready",
            "source": source,
            "manifest_uri": str(manifest_uri),
        },
    }


def _nfs_raw_manifest_matches_source_cycle(
    candidate: SchedulerCandidateLike,
    evidence: Mapping[str, Any],
) -> bool:
    manifest_uri = evidence.get("manifest_uri")
    if manifest_uri in (None, ""):
        return False
    manifest_text = str(manifest_uri)
    redacted_manifest_uri = manifest_text == "[object-uri]"
    if redacted_manifest_uri:
        for field_name in ("source_id", "cycle_id", "cycle_time"):
            if evidence.get(field_name) in (None, ""):
                return False
    elif not _raw_manifest_uri_matches_source_cycle(
        manifest_text,
        source_id=candidate.source_id,
        cycle_time=candidate.cycle_time_utc,
    ):
        return False
    source_id = evidence.get("source_id")
    if source_id not in (None, ""):
        try:
            if normalize_source_id(str(source_id)) != normalize_source_id(candidate.source_id):
                return False
        except ValueError:
            return False
    cycle_id = evidence.get("cycle_id")
    if cycle_id not in (None, "") and str(cycle_id) != str(candidate.cycle_id):
        return False
    cycle_time = evidence.get("cycle_time")
    if cycle_time not in (None, ""):
        try:
            parsed_cycle_time = _ensure_utc(
                cycle_time
                if isinstance(cycle_time, datetime)
                else datetime.fromisoformat(str(cycle_time).replace("Z", "+00:00"))
            )
        except (TypeError, ValueError):
            return False
        if _format_utc(parsed_cycle_time) != _format_utc(candidate.cycle_time_utc):
            return False
    return True


def _blocked_candidate(
    candidate: SchedulerCandidateLike,
    reason: str,
    *,
    state_evidence: Mapping[str, Any] | None = None,
) -> SchedulerCandidateLike:
    evidence = _merge_state_evidence(candidate.state_evidence, state_evidence)
    return replace(candidate, status="blocked", reason=reason, state_evidence=evidence)


def _candidate_with_state_evidence(
    candidate: SchedulerCandidateLike,
    state_evidence: Mapping[str, Any],
) -> SchedulerCandidateLike:
    return replace(
        candidate,
        state_evidence=_merge_state_evidence(candidate.state_evidence, state_evidence),
    )


def _merge_state_evidence(
    existing: Mapping[str, Any] | None,
    extra: Mapping[str, Any] | None,
) -> dict[str, Any]:
    merged = dict(existing or {})
    for key, value in dict(extra or {}).items():
        if key in merged and isinstance(merged[key], Mapping) and isinstance(value, Mapping):
            nested = dict(merged[key])
            nested.update(value)
            merged[key] = nested
        else:
            merged[key] = value
    return _evidence_safe(merged)


def _strict_not_ready_terminal_skips(
    state_decision: CandidateStateDecision | None,
    strict_warm_start: Mapping[str, Any],
    successor_state: Mapping[str, Any] | None,
) -> bool:
    """Whether ``build_candidates`` takes the strict-not-ready terminal skip exit (#1775 D4).

    Asked only inside the strict-not-ready block of ``build_candidates``
    (strict evidence present and not ready, the missing-forcing repair flag
    off), after ``classify_candidate_state()`` and before warm admission; the
    "enclosing branch" of the comment below is that block.  Read-only: the
    decision, the strict evidence and the successor state it is given.
    """

    return (
        state_decision is not None
        and state_decision.action == "skip"
        and state_decision.reason in _STRICT_WARM_START_TERMINAL_SKIP_REASONS
        # The caller's ``continue`` on this exit bypasses the whole downstream
        # terminal ladder, so it has to carry EVERY gate the cycle
        # verdict applies past the terminal decision — otherwise the
        # pass receipt reports "done" for a (model, cycle) that
        # ``_cycle_completion_verdict`` simultaneously scores
        # ``gap``: the cycle keeps the source's single oldest-gap
        # slot while the ``state_snapshot_index_*`` blocker evidence
        # operators relied on disappears from the receipt.
        #
        # The verdict path has exactly two such gates, and both are
        # REFERENCED here rather than re-implemented, so a later
        # edit to either cannot desynchronise the two paths again:
        #
        #   1. the closed not-ready reason allowlist, reached
        #      through ``_terminal_init_state_verdict`` — at this
        #      exit ``strict_warm_start`` is always not-ready (the
        #      enclosing branch guarantees it), so this predicate
        #      reduces to the allowlist test and cannot disturb the
        #      ``match`` / ``absent`` shapes;
        #   2. successor continuity, where ``None`` means "no
        #      verdict was reached" and silence is not proof —
        #      hence ``_successor_state_proves_continuity`` and NOT
        #      the laxer ``_successor_state_terminal_can_skip`` the
        #      sibling ``completed_duplicate_pipeline`` exit of
        #      ``build_candidates`` uses (it sits just ahead of the
        #      strict-not-ready block, i.e. ahead of a strict
        #      resolution being required at all).
        #
        # Non-conforming rows fall through to the existing ladder
        # and keep their pre-#1775 routing — blocked with the typed
        # strict reason — so this introduces no new wedge.
        and _scheduler_discovery._terminal_init_state_verdict(
            state_decision.evidence, strict_warm_start
        )
        != TERMINAL_INIT_STATE_CONFLICT
        and _scheduler_discovery._successor_state_proves_continuity(successor_state)
    )


#: Routes of the terminal-skip dispatch in ``build_candidates``: one per leg,
#: in the order the legs are tested.  Two are skip exits
#: (``_TERMINAL_SKIP_ROUTE_STRICT_SKIP``, ``_TERMINAL_SKIP_ROUTE_SKIP``); every
#: other route re-routes the skip decision to a retry or a block.
_TERMINAL_SKIP_ROUTE_STRICT_RUN_MANIFEST_MISSING = "strict_run_manifest_missing"
_TERMINAL_SKIP_ROUTE_STRICT_SUCCESSOR_CHECKPOINT_MISSING = "strict_successor_checkpoint_missing"
_TERMINAL_SKIP_ROUTE_STRICT_SKIP = "strict_skip"
_TERMINAL_SKIP_ROUTE_STRICT_INIT_STATE_MISMATCH = "strict_init_state_mismatch"
_TERMINAL_SKIP_ROUTE_SUCCESSOR_CHECKPOINT_MISSING = "successor_checkpoint_missing"
_TERMINAL_SKIP_ROUTE_RUN_MANIFEST_MISSING = "run_manifest_missing"
_TERMINAL_SKIP_ROUTE_IDENTITY_QUARANTINE = "identity_quarantine"
_TERMINAL_SKIP_ROUTE_SKIP = "skip"


def _terminal_skip_dispatch_route(
    context: SchedulerCandidateConstructionContext,
    candidate: SchedulerCandidateLike,
    cycle: SchedulerSourceCycleLike,
    state_decision: CandidateStateDecision,
    strict_warm_start: Mapping[str, Any] | None,
    successor_state: Mapping[str, Any] | None,
) -> tuple[str, CandidateStateDecision | None]:
    """The leg of the terminal-skip dispatch ``build_candidates`` takes for a skip decision.

    Asked for every ``skip`` decision except ``active_slurm_job`` that gets past
    warm admission, the identity-mismatch gate and the ``blocked`` gate — every
    skip reason, with or without strict evidence.  Returns the route and, on the
    two legs that judge it (``_TERMINAL_SKIP_ROUTE_RUN_MANIFEST_MISSING`` and the
    last leg), the §8.7 journal-identity quarantine decision; ``None`` on every
    other leg.  ``_TERMINAL_SKIP_ROUTE_IDENTITY_QUARANTINE`` always carries a
    decision.  The quarantine is judged lazily, after the successor and the
    run-manifest tests, exactly where the dispatch judged it inline.

    Read-only: the decision's evidence, the strict evidence, the successor state
    and, on the two quarantine legs, the repository reads of
    ``_journal_predecessor_identity_quarantine``.
    """

    if (
        strict_warm_start is not None
        and state_decision.reason in _STRICT_WARM_START_TERMINAL_SKIP_REASONS
    ):
        if _terminal_decision_matches_strict_warm_start(state_decision.evidence, strict_warm_start):
            if not _terminal_decision_run_manifest_matches_strict_warm_start(
                state_decision.evidence,
                strict_warm_start,
            ):
                return _TERMINAL_SKIP_ROUTE_STRICT_RUN_MANIFEST_MISSING, None
            elif successor_state is not None and not bool(successor_state.get("ready")):
                return _TERMINAL_SKIP_ROUTE_STRICT_SUCCESSOR_CHECKPOINT_MISSING, None
            else:
                return _TERMINAL_SKIP_ROUTE_STRICT_SKIP, None
        else:
            return _TERMINAL_SKIP_ROUTE_STRICT_INIT_STATE_MISMATCH, None
    elif (
        successor_state is not None
        and not bool(successor_state.get("ready"))
        and state_decision.reason in _STRICT_WARM_START_TERMINAL_SKIP_REASONS
    ):
        return _TERMINAL_SKIP_ROUTE_SUCCESSOR_CHECKPOINT_MISSING, None
    elif (
        state_decision.reason in _STRICT_WARM_START_TERMINAL_SKIP_REASONS
        and not _terminal_decision_has_run_manifest(state_decision.evidence)
    ):
        # #2555: the run manifest and the journal lineage are independent
        # sources, so a manifest-missing skip can also carry a stale journal
        # token.  The §8.7 quarantine judges the ORIGINAL skip first; a
        # positive decision (retry or breaker-blocked) takes over so the
        # rerun is stamped and counted by the breaker.  No judgement keeps
        # the manifest-missing retry exactly as before.
        identity_quarantine = _journal_predecessor_identity_quarantine(
            context,
            candidate,
            cycle,
            state_decision,
        )
        return _TERMINAL_SKIP_ROUTE_RUN_MANIFEST_MISSING, identity_quarantine
    else:
        identity_quarantine = _journal_predecessor_identity_quarantine(
            context,
            candidate,
            cycle,
            state_decision,
        )
        if identity_quarantine is not None:
            return _TERMINAL_SKIP_ROUTE_IDENTITY_QUARANTINE, identity_quarantine
        else:
            return _TERMINAL_SKIP_ROUTE_SKIP, None


#: The two routes of the skip dispatch that are skip exits; any other route,
#: an unknown one included, is not.
_TERMINAL_SKIP_ROUTE_SKIP_EXITS = frozenset({_TERMINAL_SKIP_ROUTE_STRICT_SKIP, _TERMINAL_SKIP_ROUTE_SKIP})


def terminal_candidate_would_skip(
    context: SchedulerCandidateConstructionContext,
    candidate: SchedulerCandidateLike,
    cycle: SchedulerSourceCycleLike,
    decision: CandidateStateDecision | None,
) -> bool:
    """Whether ``build_candidates`` lists this terminal-success candidate in ``skipped`` (#3610).

    Asked by the guard-held predicate of discovery for an in-scope model of a
    selected, available cycle that has a state provider; the gates of
    ``build_candidates`` that cannot apply there (out-of-scope and lineage
    models, an unavailable cycle, the duplicate and active-orchestration gates
    that need no state provider, the candidate limit) are not repeated.  What
    remains, in construction's order: the direct-grid contract gate; then the
    strict-not-ready block (seam A when the missing-forcing repair flag is off,
    warm admission blocks it when on); otherwise the identity-mismatch gate and
    the route of the skip dispatch (seam B), a skip exit only by
    ``_TERMINAL_SKIP_ROUTE_SKIP_EXITS``.

    Read-only: the strict and successor evidence construction reads for the
    candidate and, on the dispatch's two quarantine legs, the repository reads
    of the §8.7 quarantine.  No ``pipeline_events`` field is read anywhere on
    this path (the terminal helpers read ``terminal_source``,
    ``terminal_status``, ``hydro_run``, ``candidate_state`` and
    ``run_manifest_initial_state``), so a decision computed with
    ``event_evidence=False`` routes exactly as construction's does.
    """

    if (
        decision is None
        or decision.action != "skip"
        or decision.reason not in _STRICT_WARM_START_TERMINAL_SKIP_REASONS
    ):
        return False
    if _direct_grid_source_scope_block(candidate, cycle.discovery) is not None:
        return False
    strict_warm_start = context.strict_warm_start_for_candidate(candidate, cycle)
    successor_state = (
        context.successor_state_for_candidate(candidate, cycle)
        if callable(context.successor_state_for_candidate)
        else None
    )
    if strict_warm_start is not None and not bool(strict_warm_start.get("ready")):
        if not bool(getattr(context.config, "repair_missing_forcing", False)):
            return _strict_not_ready_terminal_skips(decision, strict_warm_start, successor_state)
        return False
    if context.candidate_state_identity_mismatch_detector(decision.evidence):
        return False
    route, _identity_quarantine = _terminal_skip_dispatch_route(
        context,
        candidate,
        cycle,
        decision,
        strict_warm_start,
        successor_state,
    )
    return route in _TERMINAL_SKIP_ROUTE_SKIP_EXITS


def _terminal_decision_matches_strict_warm_start(
    terminal_evidence: Mapping[str, Any],
    strict_evidence: Mapping[str, Any],
) -> bool:
    """Candidate-side admission check: bootstrap/special branches, then strict compare.

    A packaged-IC bootstrap has no state id by contract.  Its completed run is
    current only when the hydro row records packaged calibrated-state success
    and the run manifest binds the exact packaged-IC checksum selected now.

    The ``candidate_state`` terminal-source branch and the
    ``COLD_START_QUARANTINED`` escape prove currency from evidence other than
    the recorded init-state identity, so they short-circuit first and stay
    candidate-side — the completion verdict must never inherit them (#1183).

    The final ``hydro_run`` leg keeps :func:`_warm_state_record_matches`
    (selected-driven: a field present on the selected state but absent on the
    observed record is a mismatch) as its DEFAULT, plus exactly one narrow
    upgrade (#1736).  Every ``hydro_run`` row the file journal writes carries
    ``init_state_id`` and nothing else, so the selected-driven equality fails on
    ``checksum`` even when the recorded id is the state strict warm start just
    selected — and each already-``succeeded`` candidate of a revisited cycle was
    recomputed from scratch forever.  When the record's remaining identity
    fields are ABSENT rather than in disagreement (``terminal_init_state_match``
    answers ``match``; ``conflict``/``absent`` shapes fall through), the leg
    consults ``run_manifest_initial_state``, which does carry the full
    quadruple, and admits the reuse exit only when the manifest proves all four
    fields against the selected state.

    That manifest proof is evaluated HERE, inside the leg, on purpose.
    Relaxing the leg to return ``True`` for every id-only row whose
    ``init_state_id`` matches would send the manifest-absent and
    manifest-disagreeing rows into the call site's true branch, where its own
    run-manifest check converts them into the UNBUDGETED
    ``strict_warm_start_terminal_run_manifest_missing`` retry.  Gating the leg's
    own return value keeps those rows on the budgeted
    ``strict_warm_start_terminal_init_state_mismatch`` decision (#1173); for an
    id-only row that does reach the true branch the call site's check is a
    redundant re-check that passes by construction.

    Reuse on ``init_state_id`` alone stays forbidden: a repaired checkpoint
    keeps its deterministic ``state_id`` while its checksum changes, and the
    manifest's ``checksum`` is what preserves that protection (``3b587c55``).
    """

    if strict_evidence.get("mode") == _scheduler_generation.PACKAGED_IC_BOOTSTRAP_MODE:
        hydro_run = terminal_evidence.get("hydro_run")
        if not isinstance(hydro_run, Mapping):
            return False
        terminal_status = str(terminal_evidence.get("terminal_status") or "")
        return bool(
            terminal_evidence.get("terminal_source") == "hydro_run"
            and terminal_status
            and terminal_status == str(hydro_run.get("status") or "")
            and hydro_run.get("quality") == "packaged_calibrated_state"
            and _state_field(hydro_run, "state_id") in (None, "")
            and _terminal_decision_run_manifest_matches_strict_warm_start(
                terminal_evidence,
                strict_evidence,
            )
        )

    selected = strict_evidence.get("candidate_state")
    if not isinstance(selected, Mapping) or _state_field(selected, "state_id") in (None, ""):
        return False
    terminal_candidate_state = terminal_evidence.get("candidate_state")
    if (
        terminal_evidence.get("terminal_source") == "pipeline_job"
        and isinstance(terminal_candidate_state, Mapping)
        and _warm_state_record_matches(selected, terminal_candidate_state)
    ):
        return True
    hydro_run = terminal_evidence.get("hydro_run")
    if not isinstance(hydro_run, Mapping):
        return False
    terminal_init_state_id = _state_field(hydro_run, "state_id")
    if (
        terminal_evidence.get("terminal_source") == "pipeline_job"
        and terminal_evidence.get("terminal_status") == "succeeded"
        and terminal_init_state_id in (None, "")
        and hydro_run.get("status") == "failed"
        and hydro_run.get("error_code") == "COLD_START_QUARANTINED"
    ):
        return True
    if _warm_state_record_matches(selected, hydro_run):
        return True
    # #1736: id-only (or otherwise partially recorded, never disagreeing) row —
    # admitted only when the run manifest independently proves the quadruple.
    return terminal_init_state_match(
        selected, hydro_run
    ) == TERMINAL_INIT_STATE_MATCH and _terminal_decision_run_manifest_matches_strict_warm_start(
        terminal_evidence,
        strict_evidence,
    )


def _terminal_decision_has_run_manifest(terminal_evidence: Mapping[str, Any]) -> bool:
    run_manifest_initial_state = terminal_evidence.get("run_manifest_initial_state")
    return isinstance(run_manifest_initial_state, Mapping)


def _terminal_decision_run_manifest_matches_strict_warm_start(
    terminal_evidence: Mapping[str, Any],
    strict_evidence: Mapping[str, Any],
) -> bool:
    if strict_evidence.get("mode") == _scheduler_generation.PACKAGED_IC_BOOTSTRAP_MODE:
        expected_checksum = str(strict_evidence.get("packaged_ic_checksum") or "")
        run_manifest_initial_state = terminal_evidence.get("run_manifest_initial_state")
        return bool(
            expected_checksum
            and isinstance(run_manifest_initial_state, Mapping)
            and run_manifest_initial_state.get("quality") == "packaged_calibrated_state"
            and _state_field(run_manifest_initial_state, "state_id") in (None, "")
            and str(run_manifest_initial_state.get("packaged_ic_checksum") or "")
            == expected_checksum
        )

    selected = strict_evidence.get("candidate_state")
    if not isinstance(selected, Mapping) or _state_field(selected, "state_id") in (None, ""):
        return False
    run_manifest_initial_state = terminal_evidence.get("run_manifest_initial_state")
    if not isinstance(run_manifest_initial_state, Mapping):
        return False
    return _warm_state_record_matches(selected, run_manifest_initial_state)


def _state_field(record: Mapping[str, Any], field: str) -> Any:
    return init_state_field(record, field)


def _warm_state_record_matches(selected: Mapping[str, Any], observed: Mapping[str, Any]) -> bool:
    """Require every selected warm-state identity field to match the observed run.

    A repaired checkpoint intentionally retains its deterministic ``state_id`` while
    its checksum changes. Comparing the ID alone would therefore let a terminal run
    produced from the corrupt object masquerade as current and skip the required
    forecast replay.

    Evidence sanitizers replace URIs/paths with placeholders such as
    ``[object-uri]``; a placeholder means the value was withheld, not that it
    differs, so redacted fields are skipped instead of failing the match.
    """

    for field in ("state_id", "checksum", "uri", "valid_time"):
        expected = _state_field(selected, field)
        if expected in (None, ""):
            continue
        if str(expected) in EVIDENCE_REDACTION_PLACEHOLDERS:
            continue
        actual = _state_field(observed, field)
        if str(actual or "") in EVIDENCE_REDACTION_PLACEHOLDERS:
            continue
        if str(actual or "") != str(expected):
            return False
    return True


def _strict_warm_start_forcing_witness_decision(
    candidate: SchedulerCandidateLike,
    raw_candidate_state: Mapping[str, Any] | None,
    state_decision: CandidateStateDecision | None,
) -> CandidateStateDecision | None:
    """Consult the per-model forcing witness before a ``forecast`` restart is emitted (#1826).

    Restarting at ``forecast`` SKIPS the forcing stage, so the candidate's own
    ``forcing/<source>/<cycle>/<basin_version_id>/<model_id>/`` package must
    already exist.  ``model_id`` is content-derived, so a republish mints a new
    identity while the cycle's chain still holds the SUPERSEDED model's terminal
    ``forcing`` job; the strict warm-start reconcile then restarts at ``forecast``
    against a package that was never produced, and the forecast dies in ~1 s with
    ``ARTIFACT_NOT_FOUND`` (#1816).

    Same pattern ``scheduler_state_decision`` already applies at its six emitting
    return points: hand the decision to the existing hardened guard as the planned
    retry and return the blocker it hands back.  The blocker is returned VERBATIM,
    never re-merged, so its self-tagged ``classifier`` and
    ``artifact_guard.stable_classifier`` still satisfy
    ``_decision_is_stable_missing_forcing_blocker`` and the candidate lands in the
    stable ``blocked`` state the #1825 backfill drains.

    Only ``retry`` decisions are consulted: a decision that is already ``blocked``
    submits no forecast, and overwriting it would erase the reason it was blocked
    for (the ``strict_warm_start_retry_budget_exhausted`` budget verdict, which
    also carries ``restart_stage: "forecast"``).

    The RAW projected state is passed, not the identity-filtered decision state:
    the guard's own identity binding decides which recorded reference may witness
    this candidate, and narrowing the state first would hide the superseded
    reference from that judgement rather than reject it.
    """

    if state_decision is None or state_decision.action != "retry":
        return state_decision
    evidence = state_decision.evidence
    if str(evidence.get("restart_stage") or evidence.get("restart_from_stage") or "") != "forecast":
        return state_decision
    blocker, provenance = _missing_upstream_forecast_artifact_evidence(
        candidate,
        raw_candidate_state if isinstance(raw_candidate_state, Mapping) else {},
        evidence,
        evidence,
    )
    if blocker is not None:
        return CandidateStateDecision(
            "blocked",
            str(blocker.get("reason") or "missing_upstream_artifact"),
            blocker,
        )
    if not provenance:
        return state_decision
    # The annotation is recorded whether or not the guard blocked (#1203 AC-4), and
    # it OVERWRITES any earlier one: an annotation carried in from a consultation
    # at a different ``restart_stage`` does not describe this decision.
    return CandidateStateDecision(
        state_decision.action,
        state_decision.reason,
        {**dict(evidence), "forcing_provenance": dict(provenance)},
    )


def _manual_retry_added_restart_strict_fallback(
    pre_upgrade_decision: CandidateStateDecision | None,
    state_decision: CandidateStateDecision | None,
) -> CandidateStateDecision | None:
    """Keep a manual retry off the strict lane's witness blocker (#2600).

    The strict warm-start upgrade may rewrite a manual-retry restart stage that #2600
    ADDED (e.g. ``state_save_qc``) into a ``forecast`` restart, and the witness
    consultation then blocks it when the per-model forcing package is not witnessed.
    That blocker exists only because of the added stage, so the manual retry falls
    back to its pre-upgrade decision without that stage -- the full chain.  Every
    other decision, including a cold-start quarantined manual retry (its forced
    ``forecast`` carries no added-stage marker), keeps the strict lane's verdict.
    """

    if state_decision is None or state_decision.action != "blocked":
        return state_decision
    if (
        pre_upgrade_decision is None
        or pre_upgrade_decision.action != "retry"
        or pre_upgrade_decision.evidence.get(MANUAL_RETRY_RESTART_STAGE_ADDED_FIELD) is not True
    ):
        return state_decision
    return CandidateStateDecision(
        pre_upgrade_decision.action,
        pre_upgrade_decision.reason,
        _drop_manual_retry_added_restart_stage(pre_upgrade_decision.evidence, reason=state_decision.reason),
    )


def _manual_retry_forcing_input_strict_recovery(
    pre_upgrade_decision: CandidateStateDecision | None,
    state_decision: CandidateStateDecision | None,
) -> CandidateStateDecision | None:
    """Keep a marked full-chain manual retry off the strict lane's rewrite (#2670, #3619).

    Two markers name a manual retry with no restart stage that reruns the full chain on
    purpose, and the strict warm-start upgrade would rewrite either into a ``forecast``
    restart because no matching run manifest exists:

    * the forcing-input failure marker (#2670): the runtime rejected the forcing package
      before the run manifest reached the object store, and a ``forecast`` restart would
      re-stage the same package;
    * the pre-forecast failure marker (#3619): ``convert`` or ``forcing`` failed and the
      candidate has no durable forecast output, so there is nothing to reuse and the
      forcing package a ``forecast`` restart would need is the very thing that failed.

    The full chain regenerates forcing and writes a new run manifest from the strict
    selection, so the manifest proof does not apply: the pre-upgrade decision stands.
    Every other decision -- a marker that is not ``True``, a restart key present, not a
    ``retry`` -- keeps the upgrade's result.
    """

    if pre_upgrade_decision is None or pre_upgrade_decision.action != "retry":
        return state_decision
    evidence = pre_upgrade_decision.evidence
    if (
        evidence.get(MANUAL_RETRY_FORCING_INPUT_FAILURE_FIELD) is not True
        and evidence.get(MANUAL_RETRY_PRE_FORECAST_FAILURE_FIELD) is not True
    ):
        return state_decision
    if evidence.get("restart_stage") not in (None, "") or evidence.get("restart_from_stage") not in (None, ""):
        return state_decision
    return pre_upgrade_decision


def _upgrade_retry_for_strict_warm_start_manifest(
    state_decision: CandidateStateDecision | None,
    strict_evidence: Mapping[str, Any] | None,
) -> CandidateStateDecision | None:
    if state_decision is None or state_decision.action != "retry" or strict_evidence is None:
        return state_decision
    restart_stage = (
        state_decision.evidence.get("restart_stage")
        or state_decision.evidence.get("restart_from_stage")
    )
    canonical_stage = _canonical_downstream_stage(
        None if restart_stage in (None, "") else str(restart_stage)
    )
    if canonical_stage in _STRICT_WARM_START_PRE_FORECAST_RESTART_STAGES:
        return state_decision
    if (
        state_decision.evidence.get("native_shud_resubmitted") is True
        and state_decision.evidence.get("restart_stage") == "forecast"
    ):
        return state_decision
    if _terminal_decision_run_manifest_matches_strict_warm_start(
        state_decision.evidence,
        strict_evidence,
    ):
        return state_decision
    return CandidateStateDecision(
        "retry",
        "strict_warm_start_retry_run_manifest_mismatch",
        _strict_warm_start_retry_run_manifest_evidence(
            state_decision.evidence,
            strict_evidence,
        ),
    )


def _journal_predecessor_identity_quarantine(
    context: SchedulerCandidateConstructionContext,
    candidate: SchedulerCandidateLike,
    cycle: SchedulerSourceCycleLike,
    state_decision: CandidateStateDecision,
) -> CandidateStateDecision | None:
    """Quarantine a completed-type skip whose journal lineage is stale (§8.7, #1107).

    Returns a decision ONLY for a positive identity mismatch — the recorded
    ``init_state_id`` shares cycle T's expected base key but carries a
    different lineage suffix — either the ``retry`` quarantine or, once the
    breaker is engaged (#1157), the ``blocked`` fail-stop.  Returns ``None``
    (leave the skip alone) for every other shape: a non-completed skip reason,
    a missing lead-hours provider, a repository without the identity accessor,
    a ``hydro_run`` row that is not itself completed, no recorded identity, a
    matching token, a suffix-less legacy id, or a different base key (the
    legal env=false fallback warm start).

    The judged identity is read JOURNAL-ONLY through
    ``completed_pipeline_init_state_id`` (#1157 D1), the same accessor the
    discovery-side filter uses, so the two wirings agree on every shape the
    accessor declines: a row whose id exists only in the run manifest
    (``chain_repository_state`` backfill) or only under the bare ``state_id``
    alias yields no judgement on both sides.  The accessor also owns the
    COMPLETED-status gate, so a ``created``/``staged``/``submitted``
    placeholder superseded by a pipeline terminal still declines judgement.

    The surface can only DECLINE to skip or fail-stop, never admit a skip, so
    a no-judgement outcome keeps the pre-#1107 behavior byte-identical.
    """
    if state_decision.reason not in _JOURNAL_IDENTITY_QUARANTINE_SKIP_REASONS:
        return None
    lead_hours_provider = context.required_lead_hours_for_candidate
    if not callable(lead_hours_provider):
        return None
    identity_provider = (
        getattr(context.active_repository, "completed_pipeline_init_state_id", None)
        if context.active_repository is not None
        else None
    )
    if not callable(identity_provider):
        return None
    recorded_init_state_id = identity_provider(
        source_id=candidate.source_id,
        cycle_time=candidate.cycle_time_utc,
        model_id=candidate.model_id,
    )
    if recorded_init_state_id in (None, ""):
        return None
    try:
        required_lead_hours = int(lead_hours_provider(candidate, cycle))
        _expected_base, expected_init_state_id = _scheduler_generation.expected_journal_init_state_tokens(
            source_id=candidate.source_id,
            model_id=candidate.model_id,
            candidate_valid_time=candidate.cycle_time_utc,
            required_lead_hours=required_lead_hours,
        )
    except _scheduler_generation.JOURNAL_IDENTITY_INPUT_ERRORS:
        return None
    matches = _scheduler_generation.journal_init_state_lineage_matches_expected(
        str(recorded_init_state_id),
        source_id=candidate.source_id,
        model_id=candidate.model_id,
        candidate_valid_time=candidate.cycle_time_utc,
        required_lead_hours=required_lead_hours,
    )
    if matches is not False:
        return None
    occurrences = _scheduler_generation.journal_identity_quarantine_occurrence_count(
        context.active_repository,
        source_id=candidate.source_id,
        cycle_time=candidate.cycle_time_utc,
        model_id=candidate.model_id,
        recorded_init_state_id=str(recorded_init_state_id),
    )
    if _scheduler_generation.journal_identity_quarantine_breaker_engaged(occurrences):
        # #1555: a confirmation pinned to the model's live quarantine rerun count
        # re-emits the ordinary quarantine retry exactly once: the rerun's stamped
        # master moves the count at acceptance (whatever its outcome or token) and
        # the pin stops matching.
        confirmation = _scheduler_generation.operator_reentry_confirmation_match(
            context.active_repository,
            source_id=candidate.source_id,
            cycle_time=candidate.cycle_time_utc,
            model_id=candidate.model_id,
            decision=_scheduler_generation.OPERATOR_REENTRY_BREAKER_DECISION,
        )
        if confirmation is not None:
            return CandidateStateDecision(
                "retry",
                "journal_predecessor_identity_mismatch",
                _evidence_safe(
                    {
                        **_journal_predecessor_identity_retry_evidence(
                            state_decision.evidence,
                            recorded_init_state_id=str(recorded_init_state_id),
                            expected_init_state_id=expected_init_state_id,
                            required_lead_hours=required_lead_hours,
                            skipped_reason=str(state_decision.reason or ""),
                        ),
                        "operator_reentry_confirmation": (
                            _scheduler_generation.operator_reentry_confirmation_evidence(confirmation)
                        ),
                    }
                ),
            )
        return CandidateStateDecision(
            "blocked",
            "journal_predecessor_identity_quarantine_breaker_engaged",
            _journal_predecessor_identity_blocked_evidence(
                state_decision.evidence,
                recorded_init_state_id=str(recorded_init_state_id),
                expected_init_state_id=expected_init_state_id,
                required_lead_hours=required_lead_hours,
                skipped_reason=str(state_decision.reason or ""),
                occurrences=occurrences,
            ),
        )
    return CandidateStateDecision(
        "retry",
        "journal_predecessor_identity_mismatch",
        _journal_predecessor_identity_retry_evidence(
            state_decision.evidence,
            recorded_init_state_id=str(recorded_init_state_id),
            expected_init_state_id=expected_init_state_id,
            required_lead_hours=required_lead_hours,
            skipped_reason=str(state_decision.reason or ""),
        ),
    )


#: #1555/#1768: where ``manual_retry_required`` actually leads for the two
#: completed-skip fail-stops — the pinned confirmation command and its runbook.
_OPERATOR_REENTRY_POLICY = {
    "operator_reentry_command": "confirm-operator-reentry",
    "recovery_runbook": "node22-control-plane-manual-recovery",
}


def _journal_predecessor_identity_retry_evidence(
    terminal_evidence: Mapping[str, Any],
    *,
    recorded_init_state_id: str,
    expected_init_state_id: str,
    required_lead_hours: int,
    skipped_reason: str,
) -> dict[str, Any]:
    return _evidence_safe(
        {
            **dict(terminal_evidence),
            "decision": "retry_journal_predecessor_identity_mismatch",
            "reason": "journal_predecessor_identity_mismatch",
            "restart_stage": "forecast",
            "restart_from_stage": "forecast",
            "native_shud_resubmitted": True,
            "durable_output_reused": False,
            "journal_predecessor_identity": {
                "recorded_init_state_id": recorded_init_state_id,
                "expected_init_state_id": expected_init_state_id,
                "required_lead_hours": required_lead_hours,
                "quarantined_skip_reason": skipped_reason,
            },
        }
    )


def _journal_predecessor_identity_blocked_evidence(
    terminal_evidence: Mapping[str, Any],
    *,
    recorded_init_state_id: str,
    expected_init_state_id: str,
    required_lead_hours: int,
    skipped_reason: str,
    occurrences: int,
) -> dict[str, Any]:
    """Evidence for the §8.7 quarantine breaker's fail-stop (#1157 D3).

    ``blocked_journal_predecessor_identity_quarantine`` is deliberately absent
    from both forced-resubmit whitelists (they match the decision string
    literally), so nothing can revive the demoted candidate into a replacement
    submission — the same anti-revival shape as
    ``blocked_strict_warm_start_init_state_mismatch``.
    """
    return _evidence_safe(
        {
            **dict(terminal_evidence),
            "decision": "blocked_journal_predecessor_identity_quarantine",
            "reason": "journal_predecessor_identity_quarantine_breaker_engaged",
            "restart_stage": "forecast",
            "restart_from_stage": "forecast",
            "native_shud_resubmitted": False,
            "replacement_submitted": False,
            "durable_output_reused": False,
            "journal_predecessor_identity": {
                "recorded_init_state_id": recorded_init_state_id,
                "expected_init_state_id": expected_init_state_id,
                "required_lead_hours": required_lead_hours,
                "quarantined_skip_reason": skipped_reason,
                "occurrences": occurrences,
            },
            "retry_policy": {
                "automatic_retry_allowed": False,
                "manual_retry_required": True,
                "occurrences": occurrences,
                "occurrence_threshold": (
                    _scheduler_generation._JOURNAL_IDENTITY_QUARANTINE_BREAKER_THRESHOLD
                ),
                **_OPERATOR_REENTRY_POLICY,
            },
        }
    )


def _terminal_run_manifest_retry_evidence(
    terminal_evidence: Mapping[str, Any],
) -> dict[str, Any]:
    return _evidence_safe(
        {
            **dict(terminal_evidence),
            "decision": "retry_terminal_run_manifest_missing",
            "reason": "terminal_run_manifest_missing",
            "restart_stage": "forecast",
            "restart_from_stage": "forecast",
            "native_shud_resubmitted": True,
            "durable_output_reused": False,
        }
    )


def _strict_warm_start_terminal_mismatch_decision(
    terminal_evidence: Mapping[str, Any],
    strict_evidence: Mapping[str, Any],
    raw_candidate_state: Mapping[str, Any] | None,
    reentry_match: Callable[..., Mapping[str, Any] | None] | None = None,
) -> CandidateStateDecision:
    """Emit the terminal-mismatch retry, or a stable blocked decision once spent.

    ``reentry_match`` (#1768), bound by the caller to the candidate and the
    budget decision, is asked for a confirmation pinned to the model's live
    budget re-entry count; a match emits the ordinary retry once (the re-entry
    is stamped on its cohort master at reservation, which moves the count past
    the pin -- round 3 r3-02).  ``None`` keeps the decision byte-identical.

    Without a budget this decision re-selected every already-completed candidate
    of the cycle on every pass. The demoted decision uses ``action="blocked"`` so
    the candidate lands in the blocked list instead of the submission set, and it
    is deliberately absent from both force-resubmit whitelists (they match the
    decision string literally), so no replacement submission can revive it.

    This is the one budget read that takes the RAW projected state rather than
    the identity-filtered decision state (that one is a local of
    ``_candidate_state_decision_evaluated`` and does not flow back here), so the
    carried attempt floors (#1179) get the same candidate-authority narrowing
    applied here, at the read.  The in-window row-scan channel gets the same
    authority view (#1586): a model-less suffixed execution-cohort row still
    inside the window proves no candidate authority and contributes no attempt.
    Both halves are read through the same copy-on-read candidate-authoritative
    view (``_candidate_authoritative_stage_retry_attempt_state``), which
    deliberately does NOT run the whole ``_candidate_state_decision_state`` --
    that would ALSO take the shared-cycle aggregate arm, whose strip erases the
    floors of a candidate with no surviving own row -- exactly the wedge geometry
    this budget exists to bind (#1173 E5).  The flat top-level ``retry_count``
    channel is untouched (#1579).
    """

    state = _candidate_authoritative_stage_retry_attempt_state(
        raw_candidate_state if isinstance(raw_candidate_state, Mapping) else {},
        terminal_evidence,
    )
    attempt = _state_retry_attempt(state, stage=_STRICT_WARM_START_TERMINAL_RESTART_STAGE)
    retry_limit = _state_retry_limit(state)
    if retry_limit is not None and attempt >= retry_limit:
        confirmation = reentry_match() if reentry_match is not None else None
        if confirmation is not None:
            return CandidateStateDecision(
                "retry",
                "strict_warm_start_terminal_init_state_mismatch",
                _evidence_safe(
                    {
                        **_strict_warm_start_terminal_retry_evidence(
                            terminal_evidence, strict_evidence, attempt=attempt
                        ),
                        "operator_reentry_confirmation": (
                            _scheduler_generation.operator_reentry_confirmation_evidence(confirmation)
                        ),
                    }
                ),
            )
        return CandidateStateDecision(
            "blocked",
            "strict_warm_start_retry_budget_exhausted",
            _strict_warm_start_terminal_blocked_evidence(
                terminal_evidence,
                strict_evidence,
                attempt=attempt,
                retry_limit=retry_limit,
            ),
        )
    return CandidateStateDecision(
        "retry",
        "strict_warm_start_terminal_init_state_mismatch",
        _strict_warm_start_terminal_retry_evidence(terminal_evidence, strict_evidence, attempt=attempt),
    )


def _strict_warm_start_terminal_blocked_evidence(
    terminal_evidence: Mapping[str, Any],
    strict_evidence: Mapping[str, Any],
    *,
    attempt: int,
    retry_limit: int,
) -> dict[str, Any]:
    payload = {
        **dict(terminal_evidence),
        "decision": "blocked_strict_warm_start_init_state_mismatch",
        "reason": "strict_warm_start_retry_budget_exhausted",
        "restart_stage": _STRICT_WARM_START_TERMINAL_RESTART_STAGE,
        "restart_from_stage": _STRICT_WARM_START_TERMINAL_RESTART_STAGE,
        "strict_warm_start": _evidence_safe(dict(strict_evidence)),
        "native_shud_resubmitted": False,
        "replacement_submitted": False,
        "durable_output_reused": False,
        "retry_policy": {
            "automatic_retry_allowed": False,
            "manual_retry_required": True,
            "attempt": attempt,
            "retry_limit": retry_limit,
            **_OPERATOR_REENTRY_POLICY,
        },
    }
    selected = strict_evidence.get("candidate_state")
    if isinstance(selected, Mapping):
        payload["candidate_state"] = _evidence_safe(dict(selected))
    index = strict_evidence.get("state_snapshot_index")
    if isinstance(index, Mapping):
        payload["state_snapshot_index"] = _evidence_safe(dict(index))
    return _evidence_safe(payload)


def _strict_warm_start_terminal_retry_evidence(
    terminal_evidence: Mapping[str, Any],
    strict_evidence: Mapping[str, Any],
    *,
    attempt: int,
) -> dict[str, Any]:
    """Retry evidence; ``attempt`` is the stage-scoped attempt the budget just charged.

    It rides the evidence as the chain's mint floor (#2404): the chain mints this
    retry at ``attempt + 1`` or later whatever run_id prefix it runs under.  It
    is deliberately NOT a basin ``retry_attempt`` (that pins
    ``context.retry_attempt``, #1201 / #2393) and never reaches a run manifest.
    """

    payload = {
        **dict(terminal_evidence),
        "decision": "retry_strict_warm_start_terminal_init_state_mismatch",
        "reason": "strict_warm_start_terminal_init_state_mismatch",
        "restart_stage": "forecast",
        "restart_from_stage": "forecast",
        "strict_warm_start": _evidence_safe(dict(strict_evidence)),
        "native_shud_resubmitted": True,
        "durable_output_reused": False,
        RETRY_ATTEMPT_FLOOR_FIELD: {"stage": _STRICT_WARM_START_TERMINAL_RESTART_STAGE, "attempt": int(attempt)},
    }
    selected = strict_evidence.get("candidate_state")
    if isinstance(selected, Mapping):
        payload["candidate_state"] = _evidence_safe(dict(selected))
    index = strict_evidence.get("state_snapshot_index")
    if isinstance(index, Mapping):
        payload["state_snapshot_index"] = _evidence_safe(dict(index))
    return _evidence_safe(payload)


def _strict_warm_start_run_manifest_retry_evidence(
    terminal_evidence: Mapping[str, Any],
    strict_evidence: Mapping[str, Any],
) -> dict[str, Any]:
    payload = {
        **dict(terminal_evidence),
        "decision": "retry_strict_warm_start_terminal_run_manifest_missing",
        "reason": "strict_warm_start_terminal_run_manifest_missing",
        "restart_stage": "forecast",
        "restart_from_stage": "forecast",
        "strict_warm_start": _evidence_safe(dict(strict_evidence)),
        "native_shud_resubmitted": True,
        "durable_output_reused": False,
    }
    selected = strict_evidence.get("candidate_state")
    if isinstance(selected, Mapping):
        payload["candidate_state"] = _evidence_safe(dict(selected))
    return _evidence_safe(payload)


def _strict_warm_start_retry_run_manifest_evidence(
    retry_evidence: Mapping[str, Any],
    strict_evidence: Mapping[str, Any],
) -> dict[str, Any]:
    payload = {
        **dict(retry_evidence),
        "decision": "retry_strict_warm_start_retry_run_manifest_mismatch",
        "reason": "strict_warm_start_retry_run_manifest_mismatch",
        "restart_stage": "forecast",
        "restart_from_stage": "forecast",
        "strict_warm_start": _evidence_safe(dict(strict_evidence)),
        "native_shud_resubmitted": True,
        "durable_output_reused": False,
        "durable_shud_output_reused": False,
    }
    selected = strict_evidence.get("candidate_state")
    if isinstance(selected, Mapping):
        payload["candidate_state"] = _evidence_safe(dict(selected))
    return _evidence_safe(payload)


def _successor_state_terminal_can_skip(successor_state: Mapping[str, Any] | None) -> bool:
    return successor_state is None or bool(successor_state.get("ready"))


def _strict_warm_start_successor_retry_evidence(
    terminal_evidence: Mapping[str, Any],
    successor_state: Mapping[str, Any],
) -> dict[str, Any]:
    # A terminal forecast with the exact warm-start manifest already produced the
    # deterministic SHUD output needed by state-save/QC.  Re-running forecast
    # cannot repair a missing or rejected successor checkpoint; resume at the
    # checkpoint boundary and let the downstream artifact guards reject the
    # retry if that durable output is no longer available.
    return _evidence_safe(
        {
            **dict(terminal_evidence),
            "decision": "retry_strict_warm_start_successor_checkpoint_missing",
            "reason": "strict_warm_start_successor_checkpoint_missing",
            "restart_stage": "state_save_qc",
            "restart_from_stage": "state_save_qc",
            "successor_state": _evidence_safe(dict(successor_state)),
            "native_shud_resubmitted": False,
            "durable_shud_output_reused": True,
            "durable_output_reused": True,
            "force_native_shud_rerun": False,
        }
    )


def _slurm_status_sync_failed_evidence(
    candidate: SchedulerCandidateLike,
    *,
    cycle_id: str,
    active_slurm_jobs: Sequence[Mapping[str, Any]],
    error: Exception,
) -> dict[str, Any]:
    error_code = str(getattr(error, "error_code", "SLURM_STATUS_SYNC_FAILED") or "SLURM_STATUS_SYNC_FAILED")
    return {
        "cycle_id": cycle_id,
        "source_id": candidate.source_id,
        "cycle_time_utc": _format_utc(candidate.cycle_time_utc),
        "candidate_id": candidate.candidate_id,
        "model_id": candidate.model_id,
        "scenario_id": candidate.scenario_id,
        "run_id": candidate.run_id,
        "forcing_version_id": candidate.forcing_version_id,
        "status": "failed",
        "sync_required": True,
        "sync_called": True,
        "sync_attempted": True,
        "mutation_outcome": UNKNOWN_AFTER_ATTEMPT,
        "error_code": error_code,
        "error_message": _evidence_safe(getattr(error, "message", str(error))),
        "active_slurm_jobs": _evidence_safe(active_slurm_jobs),
        "residual_blockers": [
            {
                "code": error_code,
                "state": "blocked",
                "quality_flag": "slurm_status_sync_failed",
                "residual_risk": (
                    "Slurm status sync raised after the downstream sync method was called; "
                    "pipeline status/event mutation outcome is unknown."
                ),
            }
        ],
    }


def _source_forecast_hours(
    discovery: CycleDiscovery,
    adapter: Any | None,
    horizon: Mapping[str, Any],
) -> list[int]:
    config = getattr(adapter, "config", None)
    if config is not None and hasattr(config, "forecast_hours_for_cycle"):
        return list(config.forecast_hours_for_cycle(discovery.cycle_time))
    if config is not None and hasattr(config, "forecast_hours"):
        return list(config.forecast_hours())
    max_lead_hours = horizon.get("max_lead_hours")
    step_hours = horizon.get("forecast_step_hours") or 3
    start_hour = horizon.get("forecast_start_hour") or 0
    if max_lead_hours is None:
        max_lead_hours = (
            144 if normalize_source_id(discovery.source_id) == "IFS" and discovery.cycle_hour in {6, 18} else 168
        )
    return list(range(int(start_hour), int(max_lead_hours) + 1, int(step_hours)))


def _source_policy_identity(
    discovery: CycleDiscovery,
    adapter: Any | None,
    forecast_hours: Sequence[int],
) -> dict[str, Any]:
    if adapter is not None and hasattr(adapter, "source_policy_identity"):
        try:
            return dict(adapter.source_policy_identity(discovery.cycle_time, list(forecast_hours)))
        except TypeError:
            return dict(adapter.source_policy_identity(list(forecast_hours)))
    return {
        "source": discovery.source_id,
        "cycle_hour": discovery.cycle_hour,
        "forecast_hours": list(forecast_hours),
    }


def _source_object_identity(
    discovery: CycleDiscovery,
    adapter: Any | None,
    forecast_hours: Sequence[int],
) -> dict[str, Any]:
    if adapter is not None and hasattr(adapter, "source_object_identity"):
        return dict(adapter.source_object_identity(discovery.cycle_time, list(forecast_hours)))
    return {
        "source": discovery.source_id,
        "cycle_time": _format_utc(discovery.cycle_time),
        "cycle_id": discovery.cycle_id,
        "forecast_hour_count": len(forecast_hours),
    }


def _accepted_horizon_from_hours(forecast_hours: Sequence[int]) -> dict[str, Any]:
    hours = sorted(int(hour) for hour in forecast_hours)
    return {
        "first_lead_hour": min(hours) if hours else None,
        "last_lead_hour": max(hours) if hours else None,
        "lead_count": len(hours),
    }


#: #3478 (owner ruling of 2026-11-29): how many output-absence recomputes one
#: candidate may receive in one cycle.  A constant, not a tunable; never reset.
_MISSING_FORECAST_OUTPUT_RECOMPUTE_CAP = 2


def _missing_forecast_output_recompute_cap(
    active_repository: Any | None,
    candidate: SchedulerCandidateLike,
    state_decision: CandidateStateDecision | None,
) -> CandidateStateDecision | None:
    """Block a recompute decision once the candidate's cycle holds the cap's count of them (#3478).

    Keyed on the final evidence literal the reservation stamp reads, so what is
    capped is what is counted.  Every other decision -- including a blocker the
    ladder returned first (the forcing-package guard, the top-level
    ``permanent: true`` guard) and a manual-retry marker -- is returned
    unchanged, and so is the recompute when the repository has no
    ``missing_output_recompute_count`` or the count can not be read (fail toward
    liveness, as the §8.7 breaker does).  The retry budget is not read (#1161).
    """

    if state_decision is None or state_decision.evidence.get("decision") != MISSING_FORECAST_OUTPUT_RECOMPUTE_DECISION:
        return state_decision
    counter = (
        getattr(active_repository, "missing_output_recompute_count", None) if active_repository is not None else None
    )
    if not callable(counter):
        return state_decision
    try:
        occurrences = counter(
            source_id=candidate.source_id,
            cycle_time=candidate.cycle_time_utc,
            model_id=candidate.model_id,
        )
    except Exception:  # noqa: BLE001 - a foreign accessor must not break the pass
        return state_decision
    if type(occurrences) is not int or occurrences < _MISSING_FORECAST_OUTPUT_RECOMPUTE_CAP:
        return state_decision
    return CandidateStateDecision(
        "blocked",
        "missing_forecast_output_recompute_exhausted",
        _missing_forecast_output_recompute_exhausted_evidence(state_decision.evidence, occurrences=occurrences),
    )


def _missing_forecast_output_recompute_exhausted_evidence(
    terminal_evidence: Mapping[str, Any],
    *,
    occurrences: int,
) -> dict[str, Any]:
    """Evidence for the recompute cap's fail-stop (#3478 D5).

    ``blocked_missing_forecast_output_recompute_exhausted`` is absent from both
    forced-resubmit whitelists, so nothing revives the candidate into a
    submission.  It carries no operator re-entry policy: ``confirm-operator-reentry``
    accepts only the §8.7 breaker's and the strict budget's decisions.  The exit
    is the manual-retry marker, whose lane runs before the recompute channel.
    """
    return _evidence_safe(
        {
            **dict(terminal_evidence),
            "decision": "blocked_missing_forecast_output_recompute_exhausted",
            "reason": "missing_forecast_output_recompute_exhausted",
            "restart_stage": "forecast",
            "restart_from_stage": "forecast",
            "native_shud_resubmitted": False,
            # The recompute evidence this spreads forced a native rerun; the capped
            # row forces none (#3478).
            "force_native_shud_rerun": False,
            "replacement_submitted": False,
            "retry_policy": {
                "automatic_retry_allowed": False,
                "manual_retry_required": True,
                "occurrences": occurrences,
                "occurrence_threshold": _MISSING_FORECAST_OUTPUT_RECOMPUTE_CAP,
                "recovery_runbook": "failed-basin-retry",
            },
        }
    )
