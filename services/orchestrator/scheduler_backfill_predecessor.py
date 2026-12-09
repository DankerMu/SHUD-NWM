"""Predecessor-select candidate emission for §8.6 (Issue #1081).

When ``evaluate_transition_decision`` blocks a successor cycle T with
``block_predecessor_pending`` (typed reason
``state_snapshot_index_prior_checkpoint_missing_after_history``), §8.6
requires the scheduler to emit a NEW candidate for the predecessor cycle
BEFORE retrying T — the predecessor cycles come first in the returned
candidate list and T stays deferred (not submitted, not permanently failed)
until the predecessor lands.

This module implements that emission as a post-processing step invoked from
``services.orchestrator.scheduler_candidates.build_candidates``.  It runs
after the main construction loop so the deep candidate-factory / decision
plumbing stays untouched; it only synthesizes a CycleDiscovery for the
predecessor time and re-runs strict-warm-start gating on the synthesized
candidate so §8 semantics apply uniformly.

Constraints
-----------
- We emit predecessor candidates ONLY when the successor block carries a
  ``registry_cutover_transition`` state_evidence field pointing to
  ``block_predecessor_pending`` with a well-formed ``selected_predecessor``
  (the matcher's state-index identity: ``valid_time`` = successor cycle,
  ``cycle_id`` = producing cycle ``valid_time - lead_hours``; #1720).
  §8.6 spec Scenario "Backfill respects generation identity" refuses
  cross-generation predecessors; that guard is enforced downstream by the
  §8 gate applied to the emitted candidate itself.
- We skip emission when a candidate for the predecessor cycle is already
  present (avoid duplicates) or when the synthesized predecessor fails its
  own §8 gate; failing predecessors emit a bounded evidence entry so the
  operator can trace WHY §8.6 could not close the gap.
- Emission is bounded — no more than ``MAX_PREDECESSOR_EMISSIONS`` per
  scheduler pass so a malformed evidence stream cannot cause runaway
  candidate construction.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from packages.common.contracts.time_normalization import cycle_id_for
from services.orchestrator import scheduler_lineage as _scheduler_lineage
from services.orchestrator.scheduler_discovery import SchedulerResourceLimitError
from workers.data_adapters.base import CycleDiscovery

log = logging.getLogger(__name__)

# Bounded per-pass so a malformed evidence stream cannot drive unbounded
# construction; the scheduler pass max candidate cap (10000) still applies.
MAX_PREDECESSOR_EMISSIONS = 256

#: #1543: the closed set of skip reasons that heal without an operator, so a
#: successor whose own records carry only these (or emissions) reads
#: ``predecessor_emission_blocked=False``.  Defined in the TRANSIENT direction on
#: purpose: any skip arm added later defaults to ``True`` (fail toward
#: escalation).  The lineage scope-out is transient only for a successor that
#: itself predates the cutover — see :func:`_record_blocks_emission`.
TRANSIENT_PREDECESSOR_SKIP_REASONS = frozenset(
    (
        "predecessor_already_present",
        "predecessor_backfill_active_pipeline",
        # A config gap, already surfaced by the one-per-pass warning.
        "predecessor_raw_manifest_env_unwired",
    )
)


def _parse_aware_utc_or_none(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _predecessor_key(source_id: str, cycle_time: datetime, model_id: str) -> tuple[str, str, str]:
    return (str(source_id), cycle_time.astimezone(UTC).isoformat(), str(model_id))


def _extract_pending_predecessors(
    blocked: Sequence[Any],
    lineage_cutover_for_model_source: Any | None = None,
) -> list[dict[str, Any]]:
    """Return one dict per §8.6 predecessor-pending block.

    #1720: the predecessor ``cycle_time`` is derived from the
    ``selected_predecessor`` state-index identity as ``valid_time -
    lead_hours``.  A record whose present ``cycle_id`` disagrees with
    ``cycle_id_for(source_id, valid_time - lead_hours)`` — or whose source id
    that helper rejects — is skipped like any other malformed evidence; a
    record without ``cycle_id`` is accepted and derived.

    #1735: when a lineage resolver is supplied, a record whose predecessor
    cycle predates the model's OWN state-lineage cutover ``t*`` is marked
    ``lineage_scoped_out`` so :func:`emit_predecessor_candidates` refuses the
    prepend.  A recalibrated model's clone row makes ``exists_any_generation``
    True at every cycle, so a pre-``t*`` submission blocks as
    ``block_predecessor_pending`` and this path would answer by synthesizing a
    candidate at an EVEN EARLIER cycle — walking backward out of the window
    with no reachable base case.  Default ``None`` keeps legacy behavior.
    """
    pending: list[dict[str, Any]] = []
    for entry in blocked:
        evidence = getattr(entry, "state_evidence", None)
        if not isinstance(evidence, Mapping):
            continue
        transition = evidence.get("registry_cutover_transition")
        if not isinstance(transition, Mapping):
            continue
        if transition.get("decision") != "block_predecessor_pending":
            continue
        selected = transition.get("selected_predecessor") or {}
        if not isinstance(selected, Mapping):
            continue
        state_valid_time = _parse_aware_utc_or_none(selected.get("valid_time"))
        source_id = str(selected.get("source_id") or "")
        model_id = str(getattr(entry, "model_id", "") or "")
        if state_valid_time is None or not source_id or not model_id:
            continue
        try:
            lead_hours = int(selected.get("lead_hours") or 0)
        except (TypeError, ValueError):
            continue
        if lead_hours <= 0:
            continue
        # #1720: ``selected_predecessor`` is the matcher's state-index
        # identity — ``valid_time`` is the successor's own cycle time and the
        # predecessor (producing) cycle sits ``lead_hours`` earlier.
        cycle_time = state_valid_time - timedelta(hours=lead_hours)
        declared_cycle_id = str(selected.get("cycle_id") or "").strip()
        if declared_cycle_id:
            # A present ``cycle_id`` must name that same producing cycle.  A
            # disagreement (or a source id the helper rejects) is malformed
            # evidence: skip it, never "repair" it by preferring one field.
            try:
                expected_cycle_id = cycle_id_for(source_id, cycle_time)
            except ValueError:
                continue
            if declared_cycle_id != expected_cycle_id:
                continue
        record: dict[str, Any] = {
            "source_id": source_id,
            "cycle_time": cycle_time,
            "lead_hours": lead_hours,
            "generation": str(selected.get("generation") or ""),
            "model_id": model_id,
            "successor_candidate_id": getattr(entry, "candidate_id", ""),
        }
        cutover = (
            lineage_cutover_for_model_source(model_id, source_id)
            if callable(lineage_cutover_for_model_source)
            else None
        )
        if cutover is not None and _scheduler_lineage.is_pre_cutover(cutover, cycle_time):
            record["lineage_scoped_out"] = _scheduler_lineage.lineage_scoped_out_record(
                cutover,
                cycle_time=cycle_time,
            )
        pending.append(record)
    return pending


def _predecessor_cycle_id(source_id: str, cycle_time: datetime) -> str:
    stamp = cycle_time.astimezone(UTC).strftime("%Y%m%d%H")
    return f"{source_id}_{stamp}"


def _predecessor_raw_manifest_ready(source_id: str, cycle_time: datetime) -> tuple[bool, str]:
    """Probe raw-manifest readiness for the predecessor cycle.

    Returns ``(ready, reason)`` — R2-B4 distinguishes:

    * ``(True, "ready")`` — the raw manifest for the predecessor exists on
      disk (or in the object store) and can back a synthesized discovery.
    * ``(False, "predecessor_raw_manifest_env_unwired")`` — neither
      ``NHMS_SCHEDULER_NFS_RAW_MANIFEST_ENABLED`` nor
      ``NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST`` is set.  §8.6 emission is
      silently disabled in that environment; operators must wire the env to
      re-enable the backfill gate.  This is a config decision, distinct from
      "manifest genuinely not landed yet".
    * ``(False, "predecessor_raw_manifest_not_ready")`` — env is wired but
      the manifest is not yet ready on disk (the transient case §8.6 spec
      Scenario "Predecessor selected before successor" targets).

    §8.6 spec Scenario "Predecessor selected before successor" gates emission
    on the raw manifest for the predecessor existing.  Import is local to
    avoid a module-load-time cycle with ``services.orchestrator.scheduler``.
    """
    try:
        from services.orchestrator import source_cycle_raw_manifest
    except ImportError:  # pragma: no cover - defensive
        return False, "predecessor_raw_manifest_not_ready"
    readiness = source_cycle_raw_manifest.nfs_raw_manifest_readiness_from_env(
        source_id, cycle_time
    )
    if readiness is None:
        # Env unset — the manifest gate is not wired on this deployment.
        # Return the distinct reason so operators can trace the config gap.
        return False, "predecessor_raw_manifest_env_unwired"
    if not isinstance(readiness, Mapping):
        return False, "predecessor_raw_manifest_not_ready"
    if str(readiness.get("status") or "") == "ready":
        return True, "ready"
    return False, "predecessor_raw_manifest_not_ready"


def _attach_successor_marker(
    blocked: list[Any],
    *,
    successor_candidate_id: str,
    marker: dict[str, Any],
) -> None:
    """Attach a diagnostic marker to the successor's blocked entry.

    R2-C3 uses this to record ``predecessor_backfill_active_pipeline`` on
    the successor whose §8.6 backfill got skipped because a prior scheduler
    pass already dispatched the predecessor.  Silently no-ops if the
    successor cannot be located or its ``state_evidence`` cannot be updated;
    the marker is auxiliary observability, not gating.
    """
    if not successor_candidate_id:
        return
    for entry in blocked:
        if str(getattr(entry, "candidate_id", "") or "") != str(successor_candidate_id):
            continue
        existing = dict(getattr(entry, "state_evidence", None) or {})
        markers = dict(existing.get("predecessor_backfill_marker") or {})
        markers.update(marker)
        existing["predecessor_backfill_marker"] = markers
        try:
            import dataclasses as _dataclasses
            from dataclasses import replace as _dataclass_replace

            updated = _dataclass_replace(entry, state_evidence=existing)
        except (TypeError, ValueError):
            updated = None
        if updated is not None:
            try:
                index = blocked.index(entry)
            except ValueError:  # pragma: no cover — defensive
                return
            blocked[index] = updated
            return
        try:
            entry.state_evidence = existing  # type: ignore[misc]
        except (_dataclasses.FrozenInstanceError, AttributeError, TypeError):
            log.warning(
                "scheduler_backfill_predecessor: could not attach "
                "predecessor_backfill_marker=%s to successor candidate_id=%s "
                "(dataclass rejected update)",
                marker,
                successor_candidate_id,
            )
        return


def emit_predecessor_candidates(
    *,
    models: Sequence[Any],
    cycles: Sequence[Any],
    candidates: list[Any],
    blocked: list[Any],
    candidate_factory: Any,
    strict_warm_start_for_candidate: Any,
    blocked_candidate_factory: Any,
    active_repository: Any | None = None,
    max_candidates: int | None = None,
    skipped: Sequence[Any] | None = None,
    lineage_cutover_for_model_source: Any | None = None,
    predecessor_state_decision: Callable[[Any], Any] | None = None,
) -> list[dict[str, Any]]:
    """Emit predecessor candidates for §8.6 predecessor-pending blocks.

    Returns a list of emission-evidence dicts (one per emission attempt) for
    the scheduler pass evidence.  ``candidates`` and ``blocked`` are mutated
    in place — admittable predecessor candidates are inserted BEFORE current
    candidates (§8.6 "predecessor first" ordering); predecessor candidates
    whose own §8 gate blocks are appended to ``blocked`` so the operator can
    trace WHY the gap could not close.

    ``active_repository``:
        Optional ``ActiveCandidateRepository`` — when provided and it exposes
        ``has_active_pipeline`` the emitter skips predecessor cycles whose
        prior pipeline is still in-flight (R2-C3 defence-in-depth: a prior
        scheduler pass already dispatched the predecessor).  The skip records
        a ``predecessor_backfill_active_pipeline`` marker on the successor's
        blocked entry so the operator can trace WHY §8.6 held off.

    ``max_candidates``:
        Optional fail-closed governance cap (R2-B3).  When set, the emitter
        raises :class:`SchedulerResourceLimitError` before appending an
        admitted predecessor that would drive
        ``len(candidates) + len(blocked) + len(skipped)`` past the cap.  The
        cap is applied AFTER the main-loop check in
        :func:`services.orchestrator.scheduler_candidates.build_candidates`
        so admitted predecessors can never bypass the 10000-per-pass limit
        by prepending after the loop finishes.

    ``skipped``:
        Optional external skipped list from the main construction loop
        (R3-C-1).  Included in the cap projection so the fail-closed
        governance total mirrors the main-loop check
        ``len(candidates) + len(blocked) + len(skipped) >= max_candidates``
        at :func:`services.orchestrator.scheduler_candidates.build_candidates`
        line 185.  Omitting it silently let admitted predecessors breach the
        cap by up to ``len(skipped)``.

    ``lineage_cutover_for_model_source``:
        Optional #1735 resolver — ``(model_id, source_id)`` to that model's
        own state-lineage cutover ``t*``.  A predecessor cycle earlier than
        ``t*`` is refused with a ``lineage_scoped_out_pre_cutover`` evidence
        record instead of being prepended: the model did not exist then, so
        the emitted candidate could never run and the recursion would only
        walk further backward.  ``None`` keeps legacy behavior.

    ``predecessor_state_decision``:
        Optional #3620 collaborator -- ``(predecessor candidate)`` to that
        candidate's state decision: the state is read with the main loop's
        provider call and decided by the same decider.  The emitter acts on
        the decider's RAW result only -- a ``blocked`` action and the
        manual-retry request; the blocks and rewrites the main loop of
        ``build_candidates`` applies AFTER the decider (the recompute cap, the
        strict budget leg, the repair policy, warm admission) are not applied
        to an emitted predecessor.  Asked only once the predecessor's own
        strict gate passed, right before it would be admitted.  A ``blocked``
        decision is not emitted: the
        predecessor becomes a blocked row with the decision's reason and
        evidence (record ``blocked`` with ``blocked_by="state_decision"``, which
        never flags the successor).  A manual-retry request
        (``retry`` / ``manual_retry_requested``) is not emitted either
        (``predecessor_manual_retry_not_emittable``), and a read that raises
        fails closed (``predecessor_state_decision_failed``); neither skip is
        transient.  Every other decision is emitted unchanged.  ``None`` keeps
        legacy behavior.
    """
    skipped_count = len(skipped) if skipped is not None else 0
    pending = _extract_pending_predecessors(blocked, lineage_cutover_for_model_source)
    if not pending:
        return []

    existing_candidate_keys: set[tuple[str, str, str]] = set()
    for existing in candidates:
        cycle_time_utc = getattr(existing, "cycle_time_utc", None)
        if not isinstance(cycle_time_utc, datetime):
            continue
        existing_candidate_keys.add(
            _predecessor_key(
                getattr(existing, "source_id", ""),
                cycle_time_utc,
                getattr(existing, "model_id", ""),
            )
        )
    existing_blocked_keys: set[tuple[str, str, str]] = set()
    for entry in blocked:
        cycle_time_utc = getattr(entry, "cycle_time_utc", None)
        if not isinstance(cycle_time_utc, datetime):
            continue
        existing_blocked_keys.add(
            _predecessor_key(
                getattr(entry, "source_id", ""),
                cycle_time_utc,
                getattr(entry, "model_id", ""),
            )
        )
    cycles_by_source_time: dict[tuple[str, str], Any] = {}
    for cycle in cycles:
        discovery = getattr(cycle, "discovery", None)
        if discovery is None:
            continue
        cycle_time_iso = (
            discovery.cycle_time.astimezone(UTC).isoformat()
            if isinstance(discovery.cycle_time, datetime)
            else ""
        )
        cycles_by_source_time[(str(discovery.source_id), cycle_time_iso)] = cycle

    models_by_id: dict[str, Any] = {
        str(getattr(model, "model_id", "") or ""): model for model in models
    }

    admitted: list[Any] = []
    emission_evidence: list[dict[str, Any]] = []
    total_attempted = 0
    truncated = False
    # R2-B4: track whether the "env-unset" warning has already been emitted
    # this pass so we do not spam identical log lines for every candidate.
    env_unwired_warning_emitted = False
    # R2-C3: probe active_repository.has_active_pipeline only when it exists.
    has_active_pipeline_probe = None
    if active_repository is not None:
        probe = getattr(active_repository, "has_active_pipeline", None)
        if callable(probe):
            has_active_pipeline_probe = probe
    truncated_successor_ids: list[str] = []
    for index, record in enumerate(pending):
        if total_attempted >= MAX_PREDECESSOR_EMISSIONS:
            truncated = True
            # #1543: name every successor the cap cut off so each one is flagged.
            truncated_successor_ids = sorted(
                {str(item["successor_candidate_id"] or "") for item in pending[index:]} - {""}
            )
            break
        total_attempted += 1
        # #1735 §3.2: refuse the prepend BEFORE any dedup / manifest / gate
        # work — the cycle predates this model's own existence, so nothing
        # downstream could turn it into runnable work.
        lineage_scoped_out = record.get("lineage_scoped_out")
        if isinstance(lineage_scoped_out, Mapping):
            emission_evidence.append(
                {
                    "status": "skipped",
                    "reason": _scheduler_lineage.LINEAGE_SCOPED_OUT_REASON,
                    "successor_candidate_id": record["successor_candidate_id"],
                    "predecessor_source_id": record["source_id"],
                    "predecessor_cycle_time": record["cycle_time"].isoformat(),
                    "predecessor_model_id": record["model_id"],
                    "lineage": dict(lineage_scoped_out),
                }
            )
            continue
        key = _predecessor_key(
            record["source_id"], record["cycle_time"], record["model_id"]
        )
        if key in existing_candidate_keys or key in existing_blocked_keys:
            emission_evidence.append(
                {
                    "status": "skipped",
                    "reason": "predecessor_already_present",
                    "successor_candidate_id": record["successor_candidate_id"],
                    "predecessor_source_id": record["source_id"],
                    "predecessor_cycle_time": record["cycle_time"].isoformat(),
                    "predecessor_model_id": record["model_id"],
                }
            )
            continue
        model = models_by_id.get(record["model_id"])
        if model is None:
            emission_evidence.append(
                {
                    "status": "skipped",
                    "reason": "predecessor_model_not_available",
                    "successor_candidate_id": record["successor_candidate_id"],
                    "predecessor_model_id": record["model_id"],
                }
            )
            continue
        # R2-C3: skip when a prior pipeline is still in-flight so §8.6 does
        # not double-emit predecessor work across scheduler passes.  The
        # successor's blocked entry gains a marker so operators can trace
        # WHY the emission held off.
        if has_active_pipeline_probe is not None:
            try:
                pipeline_active = bool(
                    has_active_pipeline_probe(
                        source_id=record["source_id"],
                        cycle_time=record["cycle_time"],
                        model_id=record["model_id"],
                    )
                )
            except Exception:  # noqa: BLE001 — bounded evidence on failure
                pipeline_active = False
            if pipeline_active:
                _attach_successor_marker(
                    blocked,
                    successor_candidate_id=record["successor_candidate_id"],
                    marker={
                        "predecessor_backfill_active_pipeline": True,
                        "predecessor_cycle_time": record["cycle_time"].astimezone(
                            UTC
                        ).isoformat(),
                        "predecessor_model_id": record["model_id"],
                    },
                )
                emission_evidence.append(
                    {
                        "status": "skipped",
                        "reason": "predecessor_backfill_active_pipeline",
                        "successor_candidate_id": record["successor_candidate_id"],
                        "predecessor_source_id": record["source_id"],
                        "predecessor_cycle_time": record["cycle_time"].isoformat(),
                        "predecessor_model_id": record["model_id"],
                    }
                )
                continue
        # Reuse an existing cycle discovery when the predecessor happens to
        # sit at a source cycle already discovered this pass; otherwise
        # synthesize a minimal ready discovery — BUT only after the raw
        # manifest readiness probe reports the predecessor is available
        # on-disk.  §8.6 spec Scenario "Predecessor selected before
        # successor" gates emission on the predecessor manifest existing.
        cycle_time_iso = record["cycle_time"].astimezone(UTC).isoformat()
        source_key = (record["source_id"], cycle_time_iso)
        existing_cycle = cycles_by_source_time.get(source_key)
        if existing_cycle is not None:
            predecessor_cycle = existing_cycle
            predecessor_discovery = existing_cycle.discovery
        else:
            manifest_ready, manifest_reason = _predecessor_raw_manifest_ready(
                record["source_id"], record["cycle_time"]
            )
            if not manifest_ready:
                # R2-B4: emit a one-per-pass warning when the env is
                # unwired so operators are not misled by an indistinguishable
                # "not_ready" reason.  A wired env reporting "not ready" is
                # a legitimate transient state and does not log.
                if (
                    manifest_reason == "predecessor_raw_manifest_env_unwired"
                    and not env_unwired_warning_emitted
                ):
                    log.warning(
                        "scheduler_backfill_predecessor: raw-manifest env "
                        "not wired (NHMS_SCHEDULER_NFS_RAW_MANIFEST_ENABLED / "
                        "NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST) — §8.6 "
                        "predecessor emission is silently disabled",
                    )
                    env_unwired_warning_emitted = True
                emission_evidence.append(
                    {
                        "status": "skipped",
                        "reason": manifest_reason,
                        "successor_candidate_id": record["successor_candidate_id"],
                        "predecessor_source_id": record["source_id"],
                        "predecessor_cycle_time": cycle_time_iso,
                        "predecessor_model_id": record["model_id"],
                    }
                )
                continue
            predecessor_discovery = CycleDiscovery(
                cycle_id=_predecessor_cycle_id(record["source_id"], record["cycle_time"]),
                source_id=record["source_id"],
                cycle_time=record["cycle_time"],
                cycle_hour=int(record["cycle_time"].astimezone(UTC).hour),
                available=True,
                status="predecessor_backfill_synth",
                reason=None,
                classifier="registry_cutover_predecessor_backfill",
                retryable=False,
                probe_uri=None,
                evidence={
                    "predecessor_backfill": True,
                    "successor_candidate_id": record["successor_candidate_id"],
                    "generation": record["generation"],
                    "lead_hours": record["lead_hours"],
                },
            )
            predecessor_cycle = None
        horizon = predecessor_cycle.horizon if predecessor_cycle is not None else {}
        try:
            predecessor_candidate = candidate_factory(
                discovery=predecessor_discovery,
                model=model,
                horizon=horizon,
            )
        except Exception as error:  # noqa: BLE001 — bounded evidence on failure
            emission_evidence.append(
                {
                    "status": "skipped",
                    "reason": "predecessor_candidate_construction_failed",
                    "successor_candidate_id": record["successor_candidate_id"],
                    "error": type(error).__name__,
                }
            )
            continue

        # §8 gate the emitted predecessor: routes it to either the admit
        # list (ready) or the blocked list (its own predecessor is missing
        # / declaration-less cutover / wrong-generation etc.).  §8.6 spec
        # Scenario "Backfill respects generation identity" — a predecessor
        # from a different generation is refused via this gate.
        synthetic_cycle = predecessor_cycle
        if synthetic_cycle is None:
            # A lightweight cycle shim exposing ``discovery`` + ``horizon``
            # so ``strict_warm_start_for_candidate`` receives the same
            # protocol it does for real cycles.  We do NOT reuse the
            # SchedulerSourceCycle dataclass here to avoid importing
            # scheduler at module load time (circular).
            class _SynthCycle:
                discovery = predecessor_discovery
                horizon: dict[str, Any] = {}

            synthetic_cycle = _SynthCycle()
        try:
            gate = strict_warm_start_for_candidate(predecessor_candidate, synthetic_cycle)
        except Exception as error:  # noqa: BLE001 — bounded evidence on failure
            emission_evidence.append(
                {
                    "status": "skipped",
                    "reason": "predecessor_gate_failed",
                    "successor_candidate_id": record["successor_candidate_id"],
                    "error": type(error).__name__,
                }
            )
            continue
        if gate is not None and not bool(gate.get("ready")):
            blocked_predecessor = blocked_candidate_factory(
                predecessor_candidate,
                str(gate.get("reason") or "predecessor_backfill_blocked"),
                state_evidence={
                    **dict(gate),
                    "predecessor_backfill_marker": {
                        "predecessor_backfill": True,
                        "successor_candidate_id": record["successor_candidate_id"],
                        "generation": record["generation"],
                        "lead_hours": record["lead_hours"],
                    },
                },
            )
            blocked.append(blocked_predecessor)
            existing_blocked_keys.add(key)
            emission_evidence.append(
                {
                    "status": "blocked",
                    "reason": str(gate.get("reason") or ""),
                    "successor_candidate_id": record["successor_candidate_id"],
                    "predecessor_candidate_id": getattr(
                        predecessor_candidate, "candidate_id", ""
                    ),
                    "predecessor_source_id": record["source_id"],
                    "predecessor_cycle_time": record["cycle_time"].isoformat(),
                    "predecessor_model_id": record["model_id"],
                    "generation": record["generation"],
                    "lead_hours": record["lead_hours"],
                }
            )
            continue

        # #3620: the predecessor's own state decision, asked only now -- every
        # check above keeps its precedence and its record.  A predecessor the
        # main loop would block (a permanently failed convert, a cancelled row,
        # an exhausted retry budget, ...) is never emitted: emitting it re-ran a
        # permanently failed convert with no operator action, every pass.
        if predecessor_state_decision is not None:
            predecessor_identity = {
                "successor_candidate_id": record["successor_candidate_id"],
                "predecessor_candidate_id": getattr(predecessor_candidate, "candidate_id", ""),
                "predecessor_source_id": record["source_id"],
                "predecessor_cycle_time": record["cycle_time"].isoformat(),
                "predecessor_model_id": record["model_id"],
                "generation": record["generation"],
                "lead_hours": record["lead_hours"],
            }
            try:
                decision = predecessor_state_decision(predecessor_candidate)
            except Exception as error:  # noqa: BLE001 — fail closed with bounded evidence
                log.warning(
                    "scheduler_backfill_predecessor: state decision read failed "
                    "for predecessor source_id=%s cycle_time=%s model_id=%s "
                    "(%s: %s) — not emitted",
                    record["source_id"],
                    predecessor_identity["predecessor_cycle_time"],
                    record["model_id"],
                    type(error).__name__,
                    error,
                )
                emission_evidence.append(
                    {
                        "status": "skipped",
                        "reason": "predecessor_state_decision_failed",
                        "error": type(error).__name__,
                        **predecessor_identity,
                    }
                )
                continue
            action = getattr(decision, "action", None)
            if action == "blocked":
                # The main loop's blocked gate: the decision's reason and evidence
                # on the candidate, plus the marker the gate-blocked rows carry.
                decision_reason = str(getattr(decision, "reason", None) or "candidate_state_blocked")
                blocked.append(
                    blocked_candidate_factory(
                        predecessor_candidate,
                        decision_reason,
                        state_evidence={
                            **dict(getattr(decision, "evidence", None) or {}),
                            "predecessor_backfill_marker": {
                                "predecessor_backfill": True,
                                "successor_candidate_id": record["successor_candidate_id"],
                                "generation": record["generation"],
                                "lead_hours": record["lead_hours"],
                            },
                        },
                    )
                )
                existing_blocked_keys.add(key)
                # ``blocked_by`` tells this record from a gate-blocked one: the
                # predecessor's gate passed, so it is no self-heal evidence.
                emission_evidence.append(
                    {
                        "status": "blocked",
                        "reason": decision_reason,
                        "blocked_by": "state_decision",
                        **predecessor_identity,
                    }
                )
                continue
            if action == "retry" and getattr(decision, "reason", None) == "manual_retry_requested":
                # Carrying a manual retry through the emitter is #3612's design;
                # emitted stage-less it would run outside the failed run.
                emission_evidence.append(
                    {
                        "status": "skipped",
                        "reason": "predecessor_manual_retry_not_emittable",
                        **predecessor_identity,
                    }
                )
                continue

        # Attach a predecessor-backfill marker so downstream evidence
        # readers can trace this candidate back to the §8.6 emission.
        marker_evidence = {
            "predecessor_backfill": True,
            "successor_candidate_id": record["successor_candidate_id"],
            "generation": record["generation"],
            "lead_hours": record["lead_hours"],
        }
        existing_state = dict(getattr(predecessor_candidate, "state_evidence", {}) or {})
        existing_state["predecessor_backfill_marker"] = marker_evidence
        # Add the §8 gate evidence under a stable key so audits can trace
        # exactly which admit decision the predecessor got.
        if isinstance(gate, Mapping):
            existing_state.setdefault("predecessor_backfill_gate", dict(gate))
        try:
            import dataclasses as _dataclasses
            from dataclasses import replace as _dataclass_replace

            predecessor_candidate = _dataclass_replace(
                predecessor_candidate, state_evidence=existing_state
            )
        except (TypeError, ValueError):
            # R2-C1: narrow the fallback except so genuine bugs surface.
            # Only frozen-dataclass FrozenInstanceError and closely-related
            # attribute / type errors are silently swallowed; anything else
            # re-raises so the pass fails loudly instead of dropping the
            # marker.  Log the swallow so an operator can see the drop.
            try:
                predecessor_candidate.state_evidence = existing_state  # type: ignore[misc]
            except (
                _dataclasses.FrozenInstanceError,
                AttributeError,
                TypeError,
            ):
                log.warning(
                    "scheduler_backfill_predecessor: dropped "
                    "predecessor_backfill_marker on candidate=%s (frozen "
                    "dataclass rejected setattr fallback)",
                    getattr(predecessor_candidate, "candidate_id", ""),
                )
        # R2-B3: enforce the fail-closed governance cap AFTER the main-loop
        # check.  ``max_candidates`` is None when the caller opts out
        # (test-only paths); when set, admitted predecessor prepends must
        # not push the total past the cap or the 10000/pass guarantee is
        # silently broken.
        if max_candidates is not None:
            # R3-C-1: mirror the main-loop cap semantic at
            # ``scheduler_candidates.py:185`` — that check sums candidates +
            # blocked + skipped.  Omitting ``skipped_count`` here let admitted
            # predecessors silently breach the 10000/pass cap by up to
            # len(skipped) (~20% worst case).
            projected_total = (
                len(candidates)
                + len(blocked)
                + skipped_count
                + len(admitted)
                + 1  # this candidate is about to be admitted
            )
            if projected_total > int(max_candidates):
                raise SchedulerResourceLimitError(
                    "predecessor_emission_max_candidates_exceeded",
                    {
                        "max_candidates": int(max_candidates),
                        "current_candidates": len(candidates),
                        "current_blocked": len(blocked),
                        "current_skipped": skipped_count,
                        "predecessor_admitted": len(admitted),
                    },
                )
        admitted.append(predecessor_candidate)
        existing_candidate_keys.add(key)
        emission_evidence.append(
            {
                "status": "emitted",
                "successor_candidate_id": record["successor_candidate_id"],
                "predecessor_candidate_id": getattr(
                    predecessor_candidate, "candidate_id", ""
                ),
                "predecessor_source_id": record["source_id"],
                "predecessor_cycle_time": record["cycle_time"].isoformat(),
                "predecessor_model_id": record["model_id"],
                "generation": record["generation"],
                "lead_hours": record["lead_hours"],
            }
        )
    # Prepend so predecessor candidates come first per §8.6 ordering.
    if admitted:
        candidates[:0] = admitted
    if truncated:
        emission_evidence.append(
            {
                "status": "truncated",
                "reason": "predecessor_emission_cap_reached",
                "total_attempted": total_attempted,
                "cap": MAX_PREDECESSOR_EMISSIONS,
                "successor_candidate_ids": truncated_successor_ids,
            }
        )
    return emission_evidence


def attach_emission_summary_to_blocked(
    blocked: list[Any],
    emission_evidence: list[dict[str, Any]],
) -> None:
    """Attach the §8.6 emission summary to affected successor blocked entries.

    R2-C4: build a compact ``{totals, records}`` summary and attach it under
    ``state_evidence["predecessor_backfill"]["summary"]`` on each blocked
    successor referenced by ``emission_evidence``.  Global operator audit
    surface — for a given blocked successor an operator can now see WHY
    §8.6 fired or did not fire, in the same evidence chain that gated the
    successor.

    A truncation record is grouped under every successor it names in
    ``successor_candidate_ids`` (#1543), PROJECTED per successor: the copy
    attached to a given successor carries only the scalar
    ``successor_candidate_id`` of that successor, never the whole list (r1
    c-02).  ``pending`` is bounded by the pass candidate cap (10000), not by
    ``MAX_PREDECESSOR_EMISSIONS``, so sharing one record across N truncated
    successors serializes the full list N times — O(N**2) evidence bytes, which
    crosses ``MAX_EVIDENCE_BYTES`` at a few hundred successors and degrades the
    pass into the size fallback.  The complete list stays on a
    ``_build_candidates`` local (``scheduler_candidates.py:1235``, discarded
    right after the grouping at ``:1251-1254``) that is NEVER serialized (r2-07);
    no runtime information is lost, because the cut-off successor set is
    byte-exactly reconstructible by scanning the blocked entries for records with
    ``status == "truncated"``.

    The attach is best-effort: frozen-dataclass update failures fall back to
    direct setattr; unrecoverable failures log and drop the marker.
    """
    if not emission_evidence:
        return
    # Compact totals across all records for a discoverable top-level count.
    # Computed over the TOP-LEVEL list, so a truncation still counts once.
    totals: dict[str, int] = {}
    for record in emission_evidence:
        status = str(record.get("status") or "unknown")
        totals[status] = totals.get(status, 0) + 1
    # Group records by successor_candidate_id so each successor's block
    # entry only carries its own subset.
    by_successor: dict[str, list[dict[str, Any]]] = {}
    for record in emission_evidence:
        successor_ids = [record.get("successor_candidate_id"), *(record.get("successor_candidate_ids") or ())]
        for successor_id in dict.fromkeys(str(item or "") for item in successor_ids):
            if not successor_id:
                continue
            if record.get("successor_candidate_ids") is None:
                projected = record
            else:
                projected = {
                    key: value for key, value in record.items() if key != "successor_candidate_ids"
                }
                projected["successor_candidate_id"] = successor_id
            by_successor.setdefault(successor_id, []).append(projected)
    for successor_id, records in by_successor.items():
        _attach_summary_to_single_blocked(
            blocked, successor_id, records, totals
        )


def _record_blocks_emission(record: Mapping[str, Any], *, successor_cycle_time: Any) -> bool:
    """Whether one emission record means this pass cannot close the successor's gap.

    Emitted and ``blocked`` records never flag (the predecessor's own blocked
    entry carries its own ``operator_action_required``).  A skip or truncation
    flags unless its reason is transient.  The lineage scope-out is transient
    only when the successor itself predates the recorded cutover — discovery
    then scopes the successor out too; at or after the cutover the successor
    stays blocked for good.
    """
    if str(record.get("status") or "") not in {"skipped", "truncated"}:
        return False
    reason = str(record.get("reason") or "")
    if reason in TRANSIENT_PREDECESSOR_SKIP_REASONS:
        return False
    if reason == _scheduler_lineage.LINEAGE_SCOPED_OUT_REASON:
        lineage = record.get("lineage")
        cutover = _parse_aware_utc_or_none(lineage.get("cutover_valid_time")) if isinstance(lineage, Mapping) else None
        if cutover is not None and isinstance(successor_cycle_time, datetime):
            return not successor_cycle_time.astimezone(UTC) < cutover
    return True


def _attach_summary_to_single_blocked(
    blocked: list[Any],
    successor_id: str,
    records: list[dict[str, Any]],
    totals: dict[str, int],
) -> None:
    per_successor_totals: dict[str, int] = {}
    for record in records:
        status = str(record.get("status") or "unknown")
        per_successor_totals[status] = per_successor_totals.get(status, 0) + 1
    summary_payload = {
        "totals": per_successor_totals,
        "records": records,
        "pass_totals": totals,
    }
    for index, entry in enumerate(blocked):
        if str(getattr(entry, "candidate_id", "") or "") != successor_id:
            continue
        existing = dict(getattr(entry, "state_evidence", None) or {})
        backfill = dict(existing.get("predecessor_backfill") or {})
        backfill["summary"] = summary_payload
        existing["predecessor_backfill"] = backfill
        # #1543: top level so it survives bounded summarization, which drops
        # the whole ``predecessor_backfill`` block.
        successor_cycle_time = getattr(entry, "cycle_time_utc", None)
        existing["predecessor_emission_blocked"] = any(
            _record_blocks_emission(record, successor_cycle_time=successor_cycle_time) for record in records
        )
        try:
            import dataclasses as _dataclasses
            from dataclasses import replace as _dataclass_replace

            blocked[index] = _dataclass_replace(entry, state_evidence=existing)
            return
        except (TypeError, ValueError):
            try:
                entry.state_evidence = existing  # type: ignore[misc]
                return
            except (_dataclasses.FrozenInstanceError, AttributeError, TypeError):
                log.warning(
                    "scheduler_backfill_predecessor: could not attach "
                    "predecessor_backfill.summary to successor candidate_id=%s "
                    "(dataclass rejected update)",
                    successor_id,
                )
                return


__all__ = (
    "MAX_PREDECESSOR_EMISSIONS",
    "TRANSIENT_PREDECESSOR_SKIP_REASONS",
    "attach_emission_summary_to_blocked",
    "emit_predecessor_candidates",
)
