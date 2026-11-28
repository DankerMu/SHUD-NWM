"""End-to-end tests for §8.6 predecessor emission (Issue #1081, R2-A1 fix).

Round-2 review R2-A1 found that ``services.orchestrator.scheduler_backfill_
predecessor.emit_predecessor_candidates`` had ZERO test coverage — the whole
415-line module and the §8.6 spec Scenario "predecessor selected before
successor" have no oracle.  This module fills that gap by driving
``emit_predecessor_candidates`` directly against realistic-shape blocked
entries and asserting the observable AC5 behavior:

- The emitted predecessor candidate is *prepended* before the successor
  (§8.6 ordering).
- Emission gates on raw-manifest readiness with distinguishable reasons
  (env-unwired vs manifest-not-ready — R2-B4).
- Duplicate predecessor emission is suppressed.
- The predecessor's own §8 gate can block emission (Backfill respects
  generation identity).
- Emission is bounded by ``MAX_PREDECESSOR_EMISSIONS = 256``.
- The R2-B3 ``max_candidates`` cap is enforced (predecessor prepend cannot
  bypass the fail-closed governance limit).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from packages.common.contracts.time_normalization import cycle_id_for, format_cycle_time
from services.orchestrator import scheduler as scheduler_module
from services.orchestrator import scheduler_backfill_predecessor as _bf
from services.orchestrator.file_orchestration_journal import FileOrchestrationJournalRepository
from tests.test_file_orchestration_journal import _latest_view
from workers.data_adapters.base import CycleDiscovery

SchedulerCandidate = scheduler_module.SchedulerCandidate


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _candidate(
    *,
    candidate_id: str,
    cycle_id: str,
    cycle_time: datetime,
    model_id: str = "model_a",
    source_id: str = "gfs",
    status: str = "blocked",
    reason: str | None = None,
    state_evidence: dict[str, Any] | None = None,
) -> SchedulerCandidate:
    """Construct a minimal SchedulerCandidate for use in blocked / candidates."""
    return SchedulerCandidate(
        candidate_id=candidate_id,
        source_id=source_id,
        cycle_id=cycle_id,
        cycle_time_utc=cycle_time,
        model_id=model_id,
        basin_id="basin_a",
        basin_version_id="v1",
        river_network_version_id="v1",
        segment_count=1,
        output_segment_count=1,
        model_package_uri="s3://nhms/models/model_a/package.tar.gz",
        resource_profile={"package_checksum": "b" * 64},
        display_capabilities={},
        horizon={},
        scenario_id="scenario",
        run_id="run",
        forcing_version_id="forcing",
        status=status,
        reason=reason,
        state_evidence=state_evidence or {},
    )


def _predecessor_pending_evidence(
    *,
    predecessor_cycle_time: datetime = _dt("2026-07-06T00:00:00Z"),
    source_id: str = "gfs",
    lead_hours: int = 12,
    generation: str = "manifest-newgen",
) -> dict[str, Any]:
    """Build a ``registry_cutover_transition`` state evidence pointing at a
    §8.6 pending predecessor (the shape emit_predecessor_candidates scans).

    #1720: ``selected_predecessor`` is the matcher's state-index identity —
    ``valid_time`` is the SUCCESSOR cycle (predecessor cycle + lead) and
    ``cycle_id`` names the predecessor (producing) cycle."""
    return {
        "registry_cutover_transition": {
            "decision": "block_predecessor_pending",
            "generation": generation,
            "selected_predecessor": {
                "source_id": source_id,
                "valid_time": (predecessor_cycle_time + timedelta(hours=lead_hours)).isoformat(),
                "cycle_id": cycle_id_for(source_id, predecessor_cycle_time),
                "lead_hours": lead_hours,
                "generation": generation,
            },
        }
    }


class _FakeModel:
    def __init__(self, model_id: str = "model_a") -> None:
        self.model_id = model_id


def _blocked_candidate_factory(
    candidate: SchedulerCandidate,
    reason: str,
    *,
    state_evidence: dict[str, Any] | None = None,
) -> SchedulerCandidate:
    from dataclasses import replace

    merged = dict(candidate.state_evidence or {})
    merged.update(state_evidence or {})
    return replace(candidate, status="blocked", reason=reason, state_evidence=merged)


def _candidate_factory(
    *,
    discovery: CycleDiscovery,
    model: Any,
    horizon: Any,
) -> SchedulerCandidate:
    """Emit a fresh candidate for a synthesized predecessor discovery."""
    from dataclasses import replace

    return replace(
        _candidate(
            candidate_id=f"cand_{discovery.cycle_id}_{model.model_id}",
            cycle_id=discovery.cycle_id,
            cycle_time=discovery.cycle_time,
            model_id=model.model_id,
            source_id=discovery.source_id,
            status="pending",
        ),
        horizon=dict(horizon or {}),
    )


def _wire_manifest_ready(monkeypatch: Any, status: str = "ready") -> None:
    """Force the raw-manifest readiness probe to return the given status.

    The default behaviour of ``nfs_raw_manifest_readiness_from_env`` returns
    ``None`` (env-unset) which R2-B4 now distinguishes from not-ready.  Tests
    that want to drive the "ready" branch monkeypatch the helper.
    """
    from services.orchestrator import source_cycle_raw_manifest

    def _readiness(source_id: str, cycle_time: datetime) -> dict[str, Any]:
        return {
            "status": status,
            "source_id": source_id,
            "cycle_time": cycle_time.isoformat(),
        }

    monkeypatch.setattr(
        source_cycle_raw_manifest,
        "nfs_raw_manifest_readiness_from_env",
        _readiness,
    )


def _gate_ready(candidate: SchedulerCandidate, cycle: Any) -> dict[str, Any]:
    return {
        "ready": True,
        "status": "ready",
        "reason": None,
        "mode": "db_free_cold_new_model",
    }


def _gate_blocked(reason: str) -> Any:
    def _fn(candidate: SchedulerCandidate, cycle: Any) -> dict[str, Any]:
        return {
            "ready": False,
            "status": "blocked",
            "reason": reason,
            "mode": "db_free_state_continuity",
        }

    return _fn


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_emit_predecessor_prepends_before_successor(monkeypatch: Any) -> None:
    """AC5: predecessor cycle T-12h must land at index 0, successor stays deferred."""
    _wire_manifest_ready(monkeypatch)
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    other_admitted = _candidate(
        candidate_id="cand_ifs_2026070612_model_a",
        cycle_id="ifs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        source_id="ifs",
        status="pending",
    )
    candidates: list[SchedulerCandidate] = [other_admitted]
    blocked: list[SchedulerCandidate] = [successor]
    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
    )
    # Prepended: predecessor first, then the previously-admitted candidate.
    assert len(candidates) == 2
    assert candidates[0].cycle_time_utc == _dt("2026-07-06T00:00:00Z")
    assert candidates[0].source_id == "gfs"
    assert candidates[0].model_id == "model_a"
    assert candidates[1].candidate_id == "cand_ifs_2026070612_model_a"
    # Successor stays deferred; its blocked entry is unchanged.
    assert len(blocked) == 1
    assert blocked[0].candidate_id == "cand_gfs_2026070612_model_a"
    # Emission evidence records the "emitted" status.
    assert any(record.get("status") == "emitted" for record in evidence)
    # The emitted predecessor carries the backfill marker in state_evidence.
    predecessor = candidates[0]
    marker = predecessor.state_evidence.get("predecessor_backfill_marker")
    assert marker is not None
    assert marker["predecessor_backfill"] is True
    assert marker["successor_candidate_id"] == "cand_gfs_2026070612_model_a"


def test_emit_predecessor_gates_on_raw_manifest_readiness(monkeypatch: Any) -> None:
    """Env wired + manifest NOT ready → skipped w/ predecessor_raw_manifest_not_ready."""
    _wire_manifest_ready(monkeypatch, status="not_ready")
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    candidates: list[SchedulerCandidate] = []
    blocked: list[SchedulerCandidate] = [successor]
    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
    )
    assert candidates == []
    assert len(blocked) == 1  # successor untouched
    reasons = [record.get("reason") for record in evidence]
    assert "predecessor_raw_manifest_not_ready" in reasons
    assert "predecessor_raw_manifest_env_unwired" not in reasons


def test_emit_predecessor_env_unwired_reports_distinct_reason() -> None:
    """R2-B4: env-unset returns None → distinct env_unwired reason, not the
    same enum as legitimately not-ready.  No monkeypatch of the readiness
    helper — its default returns None when both env vars are unset."""
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    candidates: list[SchedulerCandidate] = []
    blocked: list[SchedulerCandidate] = [successor]
    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
    )
    assert candidates == []
    reasons = [record.get("reason") for record in evidence]
    assert "predecessor_raw_manifest_env_unwired" in reasons


def test_emit_predecessor_skips_duplicate(monkeypatch: Any) -> None:
    """A pre-existing candidate at the predecessor key → skipped w/
    predecessor_already_present; no double-emit."""
    _wire_manifest_ready(monkeypatch)
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    already_present_predecessor = _candidate(
        candidate_id="cand_gfs_2026070600_model_a",
        cycle_id="gfs_2026070600",
        cycle_time=_dt("2026-07-06T00:00:00Z"),
        status="pending",
    )
    candidates: list[SchedulerCandidate] = [already_present_predecessor]
    blocked: list[SchedulerCandidate] = [successor]
    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
    )
    # No new prepend — length is unchanged.
    assert len(candidates) == 1
    assert candidates[0].candidate_id == "cand_gfs_2026070600_model_a"
    reasons = [record.get("reason") for record in evidence]
    assert "predecessor_already_present" in reasons


def test_emit_predecessor_own_gate_blocks_prepend(monkeypatch: Any) -> None:
    """The predecessor's own §8 gate blocks (e.g. its own declaration is
    stale) → predecessor is appended to blocked with the gating reason,
    NOT prepended to admitted candidates."""
    _wire_manifest_ready(monkeypatch)
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    candidates: list[SchedulerCandidate] = []
    blocked: list[SchedulerCandidate] = [successor]
    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_blocked("registry_cutover_declaration_stale"),
        blocked_candidate_factory=_blocked_candidate_factory,
    )
    assert candidates == []
    # successor + newly blocked predecessor
    assert len(blocked) == 2
    predecessor_blocked = blocked[-1]
    assert predecessor_blocked.reason == "registry_cutover_declaration_stale"
    # The predecessor's blocked entry carries the marker so audit can trace.
    marker = predecessor_blocked.state_evidence.get("predecessor_backfill_marker")
    assert marker is not None
    assert marker["successor_candidate_id"] == "cand_gfs_2026070612_model_a"
    # Emission evidence records the block with the gate's reason.
    blocks = [record for record in evidence if record.get("status") == "blocked"]
    assert len(blocks) == 1
    assert blocks[0]["reason"] == "registry_cutover_declaration_stale"


def test_emit_predecessor_truncates_at_max_emissions(monkeypatch: Any) -> None:
    """Fixture with more than MAX_PREDECESSOR_EMISSIONS pending predecessors →
    emitter caps at MAX and surfaces the truncation evidence entry.

    We build 300 successors — each with a UNIQUE ``(source_id, cycle_time,
    model_id)`` predecessor key so ``existing_blocked_keys`` doesn't dedup
    them away.  Same predecessor cycle_time (2026-07-06T00Z) works when the
    ``model_id`` differs per successor.
    """
    _wire_manifest_ready(monkeypatch)
    successors: list[SchedulerCandidate] = []
    for i in range(300):
        pred_time = _dt("2026-07-06T00:00:00Z")
        succ_time = _dt("2026-07-06T12:00:00Z")
        model_id = f"model_{i:04d}"
        succ = _candidate(
            candidate_id=f"cand_gfs_{succ_time.strftime('%Y%m%d%H')}_{model_id}",
            cycle_id=f"gfs_{succ_time.strftime('%Y%m%d%H')}",
            cycle_time=succ_time,
            model_id=model_id,
            state_evidence={
                "registry_cutover_transition": {
                    "decision": "block_predecessor_pending",
                    "generation": "manifest-newgen",
                    "selected_predecessor": {
                        "source_id": "gfs",
                        "valid_time": succ_time.isoformat(),
                        "cycle_id": cycle_id_for("gfs", pred_time),
                        "lead_hours": 12,
                        "generation": "manifest-newgen",
                    },
                }
            },
        )
        successors.append(succ)
    blocked: list[SchedulerCandidate] = list(successors)
    candidates: list[SchedulerCandidate] = []
    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel(model_id=f"model_{i:04d}") for i in range(300)],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
    )
    # Emitter capped at MAX_PREDECESSOR_EMISSIONS admitted predecessors.
    admitted_events = [record for record in evidence if record.get("status") == "emitted"]
    assert len(admitted_events) == _bf.MAX_PREDECESSOR_EMISSIONS
    assert len(candidates) == _bf.MAX_PREDECESSOR_EMISSIONS
    # Truncated record surfaces the cap.
    truncated_events = [record for record in evidence if record.get("status") == "truncated"]
    assert len(truncated_events) == 1
    assert truncated_events[0]["reason"] == "predecessor_emission_cap_reached"
    assert truncated_events[0]["cap"] == _bf.MAX_PREDECESSOR_EMISSIONS


def test_emit_predecessor_prepend_respects_max_candidates(monkeypatch: Any) -> None:
    """R2-B3: predecessor prepend must not bypass the fail-closed max_candidates
    cap.  Fixture: 4 pre-emission candidates + 3 pending predecessors, cap=5 →
    the 2nd prepend attempt raises SchedulerResourceLimitError before appending."""
    _wire_manifest_ready(monkeypatch)
    # 3 distinct successor blocks whose predecessors are all admittable.
    blocked: list[SchedulerCandidate] = []
    for hour_shift in (12, 24, 36):
        succ_time = _dt("2026-07-06T00:00:00Z") + timedelta(hours=hour_shift)
        pred_time = succ_time - timedelta(hours=12)
        blocked.append(
            _candidate(
                candidate_id=f"cand_gfs_{succ_time.strftime('%Y%m%d%H')}_model_a",
                cycle_id=f"gfs_{succ_time.strftime('%Y%m%d%H')}",
                cycle_time=succ_time,
                state_evidence={
                    "registry_cutover_transition": {
                        "decision": "block_predecessor_pending",
                        "generation": "manifest-newgen",
                        "selected_predecessor": {
                            "source_id": "gfs",
                            "valid_time": succ_time.isoformat(),
                            "cycle_id": cycle_id_for("gfs", pred_time),
                            "lead_hours": 12,
                            "generation": "manifest-newgen",
                        },
                    }
                },
            )
        )
    # 4 pre-emission candidates that are unrelated to the pending predecessors.
    candidates: list[SchedulerCandidate] = [
        _candidate(
            candidate_id=f"cand_pre_{i}",
            cycle_id=f"gfs_2026070500_{i}",
            cycle_time=_dt("2026-07-05T00:00:00Z"),
            model_id=f"model_pre_{i}",
            status="pending",
        )
        for i in range(4)
    ]
    # Cap = 5.  Pre = 4 candidates + 3 blocked = 7, but blocked is included in
    # the sum.  After admitting the 1st predecessor: candidates=5, blocked=3,
    # admitted=1 → sum = 4 + 3 + 1 = 8 > 5 → the FIRST prepend already
    # exceeds the cap.  Assert a SchedulerResourceLimitError is raised.
    with pytest.raises(_bf.SchedulerResourceLimitError):
        _bf.emit_predecessor_candidates(
            models=[_FakeModel(model_id=f"model_pre_{i}") for i in range(4)]
            + [_FakeModel("model_a")],
            cycles=[],
            candidates=candidates,
            blocked=blocked,
            candidate_factory=_candidate_factory,
            strict_warm_start_for_candidate=_gate_ready,
            blocked_candidate_factory=_blocked_candidate_factory,
            max_candidates=5,
        )


def test_emit_predecessor_skips_active_pipeline(monkeypatch: Any) -> None:
    """R2-C3: a predecessor cycle with an active pipeline in the repository
    is skipped and the successor block gains a diagnostic marker."""
    _wire_manifest_ready(monkeypatch)
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    candidates: list[SchedulerCandidate] = []
    blocked: list[SchedulerCandidate] = [successor]

    class _ActiveRepo:
        def has_active_pipeline(self, **kwargs: Any) -> bool:
            return True

    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
        active_repository=_ActiveRepo(),
    )
    assert candidates == []
    assert len(blocked) == 1
    successor_after = blocked[0]
    marker = successor_after.state_evidence.get("predecessor_backfill_marker") or {}
    assert marker.get("predecessor_backfill_active_pipeline") is True
    reasons = [record.get("reason") for record in evidence]
    assert "predecessor_backfill_active_pipeline" in reasons


# The §8.6 predecessor cycle the default `_predecessor_pending_evidence` points
# at; the journal fixture below has to be written at exactly this cycle for the
# emitter's probe to find it.
_JOURNAL_PREDECESSOR_CYCLE_TIME = _dt("2026-07-06T00:00:00Z")


def _predecessor_journal_repository(root: Path, hydro_status: str) -> FileOrchestrationJournalRepository:
    """A REAL file journal whose predecessor run sits at ``hydro_status`` with NO job rows.

    No pipeline-job row exists, so ``has_active_pipeline`` can only answer from
    the hydro-active arm — which is the arm this change moved.
    """

    latest = root / f"latest/gfs/{format_cycle_time(_JOURNAL_PREDECESSOR_CYCLE_TIME)}/model_a.json"
    latest.parent.mkdir(parents=True, exist_ok=True)
    latest.write_text(
        json.dumps(
            _latest_view(cycle_time=_JOURNAL_PREDECESSOR_CYCLE_TIME, hydro_status=hydro_status, jobs=[])
        ),
        encoding="utf-8",
    )
    return FileOrchestrationJournalRepository(root)


def _emit_with_active_repository(
    monkeypatch: Any, repository: FileOrchestrationJournalRepository
) -> tuple[list[dict[str, Any]], list[SchedulerCandidate], list[SchedulerCandidate]]:
    """Drive one emission pass for a §8.6 predecessor-pending successor."""

    _wire_manifest_ready(monkeypatch)
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    candidates: list[SchedulerCandidate] = []
    blocked: list[SchedulerCandidate] = [successor]
    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
        active_repository=repository,
    )
    return evidence, candidates, blocked


def test_emit_predecessor_skips_pending_predecessor_on_the_real_file_journal(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A predecessor run at ``"pending"`` now holds §8.6 off — measured, not faked.

    ``test_emit_predecessor_skips_active_pipeline`` above pins the emitter's own
    R2-C3 wiring with a stub that always answers ``True``.  This one pins the
    integration the ``"pending"`` adjudication actually changes: the emitter
    reads a real ``FileOrchestrationJournalRepository``, whose
    ``has_active_pipeline`` decides on the shared
    ``scheduler_state_types.ACTIVE_HYDRO_STATUSES``.  Before ``"pending"``
    joined that set the journal answered ``False`` on this shape and §8.6
    prepended a duplicate predecessor for a cycle whose retry was already in
    flight.

    The ``"failed"`` control is not decoration: ``has_active_pipeline`` fails
    CLOSED (any ``FileOrchestrationJournalError`` becomes ``True``), so a
    malformed journal fixture would fake the skip verdict.  Only a control that
    the SAME fixture builder drives to ``emitted`` proves the view was really
    read.
    """

    pending_repository = _predecessor_journal_repository(tmp_path / "pending", "pending")
    failed_repository = _predecessor_journal_repository(tmp_path / "failed", "failed")

    evidence, candidates, blocked = _emit_with_active_repository(monkeypatch, pending_repository)

    assert [(record.get("status"), record.get("reason")) for record in evidence] == [
        ("skipped", "predecessor_backfill_active_pipeline")
    ]
    assert candidates == []
    # The successor stays blocked and carries the operator-facing marker.
    assert len(blocked) == 1
    marker = blocked[0].state_evidence.get("predecessor_backfill_marker") or {}
    assert marker.get("predecessor_backfill_active_pipeline") is True

    control_evidence, control_candidates, control_blocked = _emit_with_active_repository(
        monkeypatch, failed_repository
    )

    assert [record.get("status") for record in control_evidence] == ["emitted"]
    assert len(control_candidates) == 1
    assert control_candidates[0].cycle_time_utc == _JOURNAL_PREDECESSOR_CYCLE_TIME
    assert control_candidates[0].model_id == "model_a"
    assert len(control_blocked) == 1


def test_emit_predecessor_prepend_cap_counts_skipped_items(monkeypatch: Any) -> None:
    """R3-C-1 / F1: the pre-admit cap projection must include ``len(skipped)``.

    Fixture: pre-existing candidates=9700, blocked=299 (1 of which is the
    predecessor-pending successor), skipped=1 (unrelated external skip).
    max_candidates=10000.  At the FIRST admission attempt the projected
    total is 9700 + 299 + 1 (skipped) + 0 (admitted) + 1 (this candidate)
    == 10001 > 10000 → SchedulerResourceLimitError.

    Without the fix the projection would be 9700 + 299 + 0 + 1 == 10000,
    NOT greater-than the cap, and admission would silently breach the
    10000-per-pass governance limit by 1 (in the worst case, up to
    len(skipped) which the main loop tracks in the tens/hundreds).
    """
    _wire_manifest_ready(monkeypatch)
    # 9700 pre-emission candidates (unrelated to the predecessor emission).
    candidates: list[SchedulerCandidate] = [
        _candidate(
            candidate_id=f"cand_pre_{i}",
            cycle_id=f"gfs_2026070500_{i}",
            cycle_time=_dt("2026-07-05T00:00:00Z"),
            model_id=f"model_pre_{i}",
            status="pending",
        )
        for i in range(9700)
    ]
    # 299 blocked entries — 1 is the predecessor-pending successor, the
    # remaining 298 are unrelated blocks (no predecessor evidence).
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    blocked: list[SchedulerCandidate] = [successor] + [
        _candidate(
            candidate_id=f"cand_blk_{i}",
            cycle_id=f"gfs_2026070400_{i}",
            cycle_time=_dt("2026-07-04T00:00:00Z"),
            model_id=f"model_blk_{i}",
            reason="unrelated_block",
        )
        for i in range(298)
    ]
    # 1 external skipped entry — shape mirrors what the main loop appends
    # (dict with candidate fields + reason).  We only care about ``len``
    # here; the projection doesn't inspect the contents.
    skipped_external: list[dict[str, Any]] = [
        {"candidate_id": "cand_skipped_0", "reason": "active_duplicate_pipeline"}
    ]
    # Without ``skipped_external`` the total would be exactly the cap
    # (10000) — with it the FIRST admit attempt breaches by 1.
    with pytest.raises(_bf.SchedulerResourceLimitError) as exc_info:
        _bf.emit_predecessor_candidates(
            models=[_FakeModel(model_id=f"model_pre_{i}") for i in range(9700)]
            + [_FakeModel("model_a")],
            cycles=[],
            candidates=candidates,
            blocked=blocked,
            candidate_factory=_candidate_factory,
            strict_warm_start_for_candidate=_gate_ready,
            blocked_candidate_factory=_blocked_candidate_factory,
            max_candidates=10000,
            skipped=skipped_external,
        )
    # The error payload reports skipped explicitly so operators can trace
    # why the cap tripped where the pre-fix projection missed it.
    details = exc_info.value.details
    assert details.get("current_skipped") == 1
    assert details.get("max_candidates") == 10000
    assert exc_info.value.reason == "predecessor_emission_max_candidates_exceeded"
    # No admit occurred: candidates list unchanged.
    assert len(candidates) == 9700


def test_emission_summary_attached_to_blocked_successor(monkeypatch: Any) -> None:
    """R3-T-3 / F4: attach_emission_summary_to_blocked writes a summary
    payload to each successor's blocked entry with per-successor totals
    plus the pass-level totals across ``emitted / blocked / skipped /
    truncated``.  This is the operator-audit trail for §8.6 emissions."""
    _wire_manifest_ready(monkeypatch)
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    candidates: list[SchedulerCandidate] = []
    blocked: list[SchedulerCandidate] = [successor]
    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
    )
    assert len(evidence) == 1
    assert evidence[0]["status"] == "emitted"
    # Attach the summary — mutates ``blocked`` in place.
    _bf.attach_emission_summary_to_blocked(blocked, evidence)
    successor_after = next(
        entry
        for entry in blocked
        if entry.candidate_id == "cand_gfs_2026070612_model_a"
    )
    backfill = successor_after.state_evidence.get("predecessor_backfill")
    assert backfill is not None
    summary = backfill.get("summary")
    assert summary is not None
    # Per-successor totals: 1 emission targeted this successor.
    per_successor_totals = summary["totals"]
    assert per_successor_totals == {"emitted": 1}
    # Pass-level totals: same 1 emission (single-successor fixture).
    pass_totals = summary["pass_totals"]
    assert pass_totals == {"emitted": 1}
    # Records preserved so the operator can trace WHICH emissions fired.
    records = summary["records"]
    assert len(records) == 1
    assert records[0]["status"] == "emitted"
    assert records[0]["successor_candidate_id"] == "cand_gfs_2026070612_model_a"


def test_env_unwired_warning_is_one_per_pass(
    monkeypatch: Any, caplog: Any
) -> None:
    """R2-B4 / F6: env-unwired warning is deduped to one-per-pass.

    Fixture: two distinct predecessor-pending successors, both requiring
    predecessor emission.  Env is NOT wired (no ``_wire_manifest_ready``
    monkeypatch), so both emissions hit the ``env_unwired`` branch.  The
    log warning MUST fire exactly once across the two attempts — spamming
    an identical operator warning per candidate would drown other signal.
    """
    import logging as _logging
    successor_a = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        model_id="model_a",
        state_evidence=_predecessor_pending_evidence(
            predecessor_cycle_time=_dt("2026-07-06T00:00:00Z"),
        ),
    )
    successor_b = _candidate(
        candidate_id="cand_gfs_2026070700_model_b",
        cycle_id="gfs_2026070700",
        cycle_time=_dt("2026-07-07T00:00:00Z"),
        model_id="model_b",
        state_evidence=_predecessor_pending_evidence(
            predecessor_cycle_time=_dt("2026-07-06T12:00:00Z"),
        ),
    )
    candidates: list[SchedulerCandidate] = []
    blocked: list[SchedulerCandidate] = [successor_a, successor_b]
    with caplog.at_level(
        _logging.WARNING,
        logger="services.orchestrator.scheduler_backfill_predecessor",
    ):
        evidence = _bf.emit_predecessor_candidates(
            models=[_FakeModel("model_a"), _FakeModel("model_b")],
            cycles=[],
            candidates=candidates,
            blocked=blocked,
            candidate_factory=_candidate_factory,
            strict_warm_start_for_candidate=_gate_ready,
            blocked_candidate_factory=_blocked_candidate_factory,
        )
    # Both attempts hit the env-unwired branch.
    reasons = [record.get("reason") for record in evidence]
    assert reasons.count("predecessor_raw_manifest_env_unwired") == 2
    # Exactly ONE warning log emitted for the two attempts.
    env_unwired_records = [
        record
        for record in caplog.records
        if "not wired" in record.getMessage()
        and record.name == "services.orchestrator.scheduler_backfill_predecessor"
    ]
    assert len(env_unwired_records) == 1


def test_emit_predecessor_skips_when_present_in_existing_blocked_keys(
    monkeypatch: Any,
) -> None:
    """R2-B / F6: the ``existing_blocked_keys`` dedup branch of
    ``emit_predecessor_candidates`` short-circuits when the predecessor
    already sits on the blocked list (e.g. a prior pass parked it there).
    Mirrors the ``existing_candidate_keys`` coverage but on the blocked side.
    """
    _wire_manifest_ready(monkeypatch)
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    # A prior-blocked predecessor whose (source_id, cycle_time, model_id)
    # matches the pending predecessor key — this should short-circuit
    # emission with ``predecessor_already_present`` on the blocked side.
    already_blocked_predecessor = _candidate(
        candidate_id="cand_gfs_2026070600_model_a",
        cycle_id="gfs_2026070600",
        cycle_time=_dt("2026-07-06T00:00:00Z"),
        model_id="model_a",
        source_id="gfs",
        reason="unrelated_prior_block",
    )
    candidates: list[SchedulerCandidate] = []
    blocked: list[SchedulerCandidate] = [
        successor,
        already_blocked_predecessor,
    ]
    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
    )
    # No new prepend — predecessor already sits on blocked.
    assert candidates == []
    # No new blocked append — the prior-blocked predecessor is unchanged.
    assert len(blocked) == 2
    # Emission evidence carries the dedup reason.
    reasons = [record.get("reason") for record in evidence]
    assert "predecessor_already_present" in reasons
    statuses = [record.get("status") for record in evidence]
    assert statuses == ["skipped"]


# ---------------------------------------------------------------------------
# #1152 task 2.1: env-wired REAL §8 gate integration.
#
# Every other test in this module stubs ``strict_warm_start_for_candidate``.
# This one drives the real gate through ``ProductionScheduler._build_candidates``
# so the no-earlier-history geometry is pinned end-to-end: the emitted
# predecessor is itself blocked with the same typed reason and carries the
# #1152 operator signal, proving the §8.6 gap cannot self-heal.
# ---------------------------------------------------------------------------


def test_emitted_predecessor_reblocks_with_operator_action_under_real_gate(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    """#1152: real §8 gate + ``NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST=true``.

    Fixture: one current-generation state entry at 2026-05-19T00Z — real
    history, but two full days before the 12Z candidate and therefore the exact
    warm-start predecessor of NEITHER the 12Z successor nor the 00Z predecessor
    §8.6 emits.  The successor blocks with ``block_predecessor_pending``; §8.6
    emits the 00Z predecessor, whose OWN §8 gate reproduces the identical
    geometry — so the emitted predecessor is blocked, not admitted, and the gap
    does not close without an operator backfilling the missing state.

    #1775 D5 re-fixtured this: the entry used to sit at 2026-05-22T00Z, LATER
    than the candidate cycle, which made the generation-scoped signal report
    history the strictly-earlier probe could not see.  A future-dated entry is
    now correctly not history (a run's own output does not prove it had a
    predecessor), so the two-day-old entry above supplies the same
    ``block_predecessor_pending`` geometry from a real predecessor gap.  The
    one consequence for the assertions: the predecessor's strictly-earlier
    history probe now reports ``history_exists=True``, which is what makes the
    ``after_history`` reason honest here.

    Silent-skip traps this test must avoid (tasks.md 2.1): the predecessor
    cycle is deliberately NOT injected into ``cycles`` (that would make the
    main loop block it first and the emitter dedup via
    ``predecessor_already_present``), and its raw manifest IS staged under
    the wired ``NHMS_SCHEDULER_NFS_RAW_MANIFEST_ROOT`` (otherwise
    ``_predecessor_raw_manifest_ready`` returns
    ``predecessor_raw_manifest_not_ready`` and the §8 gate never runs).  The
    ``status == "blocked"`` pin on the emission-evidence record is what
    forecloses every silent-skip variant.
    """
    import json
    from pathlib import Path

    from services.orchestrator import scheduler_generation as generation
    from services.orchestrator.scheduler import ProductionSchedulerConfig
    from tests.test_production_scheduler import (
        FakeRegistry,
        ProductionScheduler,
        _gfs_default_forecast_hours,
        _old_generation_state_entry,
        _set_db_free_scheduler_env,
        _write_db_free_file_provider_fixtures,
        _write_db_free_state_index_fixture,
        _write_missing_forcing_repair_raw_manifest,
    )
    from tests.test_production_scheduler import (
        _dt as _pdt,
    )

    roots, paths = _set_db_free_scheduler_env(
        monkeypatch, Path(tmp_path) / "db-free-local-root"
    )
    cycle_time = _pdt("2026-05-21T12:00:00Z")
    predecessor_cycle_time = _pdt("2026-05-21T00:00:00Z")
    generated_at = _pdt("2026-05-21T18:00:00Z")
    fixture = _write_db_free_file_provider_fixtures(
        monkeypatch,
        roots,
        paths,
        cycle_time=cycle_time,
        forecast_hours=_gfs_default_forecast_hours(),
        generated_at=generated_at,
    )
    candidate_checksum = fixture["package_checksum"]
    if len(candidate_checksum) != 64 or any(
        ch not in "0123456789abcdef" for ch in candidate_checksum
    ):
        candidate_checksum = "b" * 64
    _write_db_free_state_index_fixture(
        roots,
        paths,
        cycle_time=cycle_time,
        package_checksum=candidate_checksum,
        generated_at=generated_at,
        entries=[
            _old_generation_state_entry(
                roots,
                old_package_checksum=candidate_checksum,
                state_id="state_current_gen_earlier_history",
                valid_time="2026-05-19T00:00:00Z",
                cycle_id="gfs_2026051812",
                lead_hours=12,
            )
        ],
    )
    declaration_path = Path(tmp_path) / "cutover-declaration.json"
    declaration_path.write_text(
        json.dumps(
            {
                "schema_version": generation.CUTOVER_DECLARATION_SCHEMA_VERSION,
                "generated_at": generated_at.isoformat().replace("+00:00", "Z"),
                "generation": generation.derive_generation(candidate_checksum),
                "entries": [
                    {
                        "model_id": "model_a",
                        "old_checksum": "a" * 64,
                        "new_checksum": candidate_checksum,
                        "effective_cycle_utc": "2026-05-21T00:00:00Z",
                        "transition_mode": "replace",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(generation.CUTOVER_DECLARATION_ENV, str(declaration_path))
    monkeypatch.setenv("NHMS_REQUIRE_FORECAST_WARM_START", "false")
    # #1152 task 2.1 precondition: wire the raw-manifest gate ON and stage the
    # predecessor's manifest under the object-store root the readiness probe
    # reads (``NHMS_SCHEDULER_NFS_RAW_MANIFEST_ROOT`` == object_store_root).
    # The successor's manifest is staged too so env=true cannot flip the
    # successor off the ``block_predecessor_pending`` path under test.
    monkeypatch.setenv("NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST", "true")
    _write_missing_forcing_repair_raw_manifest(
        roots["object_store_root"], cycle_time=predecessor_cycle_time
    )
    _write_missing_forcing_repair_raw_manifest(
        roots["object_store_root"], cycle_time=cycle_time
    )
    model = {
        **fixture["model"],
        "resource_profile": {
            **dict(fixture["model"]["resource_profile"]),
            "package_checksum": candidate_checksum,
        },
    }

    scheduler = ProductionScheduler(
        ProductionSchedulerConfig(
            now=generated_at, allowed_cycle_hours_utc=(0, 12), scheduler_db_free_required=True
        ),
        registry=FakeRegistry([model]),
        adapters={},
        orchestrator_factory=lambda _source_id: pytest.fail(
            "predecessor-pending cutover must not build orchestrator"
        ),
    )
    candidates, blocked, _skipped, _dup, _slurm = scheduler._build_candidates(
        models=[scheduler_module._coerce_registered_model(model)],
        cycles=[
            scheduler_module.SchedulerSourceCycle(
                discovery=CycleDiscovery(
                    cycle_id="gfs_2026052112",
                    source_id="gfs",
                    cycle_time=cycle_time,
                    cycle_hour=12,
                    available=True,
                    status="discovered",
                ),
                horizon={},
            )
        ],
    )

    # Nothing is admitted: neither the successor nor the emitted predecessor.
    assert candidates == []
    # The successor's blocked entry carries the §8.6 emission summary.
    successor_blocked = [
        entry for entry in blocked if entry.cycle_time_utc == cycle_time
    ]
    assert len(successor_blocked) == 1
    summary = (
        successor_blocked[0]
        .state_evidence.get("predecessor_backfill", {})
        .get("summary", {})
    )
    records = summary.get("records") or []
    # The emission-evidence pin (tasks.md 2.1): the predecessor record MUST be
    # ``blocked`` — every silent-skip variant would report ``skipped`` here.
    predecessor_records = [
        record
        for record in records
        if record.get("predecessor_cycle_time")
        == predecessor_cycle_time.isoformat()
    ]
    assert len(predecessor_records) == 1, records
    assert predecessor_records[0]["status"] == "blocked", records
    assert (
        predecessor_records[0]["reason"]
        == "state_snapshot_index_prior_checkpoint_missing_after_history"
    )

    # The emitted predecessor itself landed on ``blocked`` with the identical
    # typed reason — the gap does not self-heal.
    predecessor_blocked = [
        entry for entry in blocked if entry.cycle_time_utc == predecessor_cycle_time
    ]
    assert len(predecessor_blocked) == 1
    predecessor_evidence = predecessor_blocked[0].state_evidence
    assert (
        predecessor_blocked[0].reason
        == "state_snapshot_index_prior_checkpoint_missing_after_history"
    )
    # D5 re-fixture: the two-day-old entry IS strictly-earlier history for the
    # emitted predecessor too — the block is "prior checkpoint missing AFTER
    # history", and this is the geometry that makes that reason literal.
    assert predecessor_evidence["state_history"]["history_exists"] is True
    # #1152: the operator signal fires — this population cannot self-heal.
    assert predecessor_evidence["operator_action_required"] is True
    assert predecessor_evidence["self_heal_expected"] is False
    assert predecessor_evidence["operator_action"] == "backfill_predecessor_state"
    assert (
        predecessor_evidence["runbook"]
        == "docs/runbooks/scheduler-dbfree-typed-reasons.md"
    )
    # Round-2 single-level semantics: the field on an EMITTED predecessor's own
    # record answers only "does MY own single-level backfill close MY gap".
    # Here it reads False because the predecessor's own probe (at
    # predecessor_cycle_time − lead) finds nothing either; in a ≥2-gap chain
    # the same field can read self_heal_expected=True on this record while the
    # successor is still stalled, so chain convergence is read off the
    # SUCCESSOR's record only (runbook: 单级语义).
    assert predecessor_evidence["self_heal_probe"] == {
        "ready": False,
        "reason": "state_snapshot_index_exact_checkpoint_missing",
    }
    # Non-goal guard: the gate decision / failure block are unchanged.
    assert predecessor_evidence["failure"]["retryable"] is True
    assert predecessor_evidence["failure"]["permanent"] is False


def test_emitted_predecessor_admitted_when_self_heal_expected(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    """#1152 round-3: the POSITIVE leg of the operator signal, end-to-end.

    Same real-gate wiring as
    ``test_emitted_predecessor_reblocks_with_operator_action_under_real_gate``
    (``NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST=true``, both raw manifests
    staged, predecessor cycle deliberately absent from ``cycles``); the ONLY
    delta is the state-index geometry, which becomes the self-heal one: a
    single current-generation entry sitting exactly on the emitted
    predecessor's own warm-start slot (``valid_time`` 2026-05-21T00Z produced
    by ``gfs_2026052012`` at ``lead_hours`` 12, candidate checksum, state
    object intact).

    This pins the claim the ``self_heal_expected=True`` branch actually makes:
    the successor still blocks with the typed reason and names NO operator
    action, and the §8.6-emitted predecessor is genuinely ADMITTED by its own
    §8 gate (``status="emitted"`` on the emission record, candidate present in
    ``candidates``) — i.e. the gap really does close on the next natural pass.
    Without this test the runbook's "``operator_action_required=false`` → stand
    down" instruction rests only on the probe's own return value.
    """
    import json
    from pathlib import Path

    from services.orchestrator import scheduler_generation as generation
    from services.orchestrator.scheduler import ProductionSchedulerConfig
    from tests.test_production_scheduler import (
        FakeRegistry,
        ProductionScheduler,
        _gfs_default_forecast_hours,
        _old_generation_state_entry,
        _set_db_free_scheduler_env,
        _write_db_free_file_provider_fixtures,
        _write_db_free_state_index_fixture,
        _write_missing_forcing_repair_raw_manifest,
    )
    from tests.test_production_scheduler import (
        _dt as _pdt,
    )

    roots, paths = _set_db_free_scheduler_env(
        monkeypatch, Path(tmp_path) / "db-free-local-root"
    )
    cycle_time = _pdt("2026-05-21T12:00:00Z")
    predecessor_cycle_time = _pdt("2026-05-21T00:00:00Z")
    generated_at = _pdt("2026-05-21T18:00:00Z")
    fixture = _write_db_free_file_provider_fixtures(
        monkeypatch,
        roots,
        paths,
        cycle_time=cycle_time,
        forecast_hours=_gfs_default_forecast_hours(),
        generated_at=generated_at,
    )
    candidate_checksum = fixture["package_checksum"]
    if len(candidate_checksum) != 64 or any(
        ch not in "0123456789abcdef" for ch in candidate_checksum
    ):
        candidate_checksum = "b" * 64
    # Self-heal geometry: the ONE current-generation entry sits exactly on the
    # emitted predecessor's own warm-start slot (T − lead_hours = 00Z).
    _write_db_free_state_index_fixture(
        roots,
        paths,
        cycle_time=cycle_time,
        package_checksum=candidate_checksum,
        generated_at=generated_at,
        entries=[
            _old_generation_state_entry(
                roots,
                old_package_checksum=candidate_checksum,
                state_id="state_current_gen_prior_history",
                valid_time="2026-05-21T00:00:00Z",
                cycle_id="gfs_2026052012",
                lead_hours=12,
            )
        ],
    )
    declaration_path = Path(tmp_path) / "cutover-declaration.json"
    declaration_path.write_text(
        json.dumps(
            {
                "schema_version": generation.CUTOVER_DECLARATION_SCHEMA_VERSION,
                "generated_at": generated_at.isoformat().replace("+00:00", "Z"),
                "generation": generation.derive_generation(candidate_checksum),
                "entries": [
                    {
                        "model_id": "model_a",
                        "old_checksum": "a" * 64,
                        "new_checksum": candidate_checksum,
                        "effective_cycle_utc": "2026-05-21T00:00:00Z",
                        "transition_mode": "replace",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(generation.CUTOVER_DECLARATION_ENV, str(declaration_path))
    monkeypatch.setenv("NHMS_REQUIRE_FORECAST_WARM_START", "false")
    monkeypatch.setenv("NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST", "true")
    _write_missing_forcing_repair_raw_manifest(
        roots["object_store_root"], cycle_time=predecessor_cycle_time
    )
    _write_missing_forcing_repair_raw_manifest(
        roots["object_store_root"], cycle_time=cycle_time
    )
    model = {
        **fixture["model"],
        "resource_profile": {
            **dict(fixture["model"]["resource_profile"]),
            "package_checksum": candidate_checksum,
        },
    }

    scheduler = ProductionScheduler(
        ProductionSchedulerConfig(
            now=generated_at, allowed_cycle_hours_utc=(0, 12), scheduler_db_free_required=True
        ),
        registry=FakeRegistry([model]),
        adapters={},
        orchestrator_factory=lambda _source_id: pytest.fail(
            "predecessor-pending cutover must not build orchestrator"
        ),
    )
    candidates, blocked, _skipped, _dup, _slurm = scheduler._build_candidates(
        models=[scheduler_module._coerce_registered_model(model)],
        cycles=[
            scheduler_module.SchedulerSourceCycle(
                discovery=CycleDiscovery(
                    cycle_id="gfs_2026052112",
                    source_id="gfs",
                    cycle_time=cycle_time,
                    cycle_hour=12,
                    available=True,
                    status="discovered",
                ),
                horizon={},
            )
        ],
    )

    # The successor still blocks with the typed reason, and names no operator
    # action: this is the self-heal population.
    successor_blocked = [
        entry for entry in blocked if entry.cycle_time_utc == cycle_time
    ]
    assert len(successor_blocked) == 1
    successor_evidence = successor_blocked[0].state_evidence
    assert (
        successor_blocked[0].reason
        == "state_snapshot_index_prior_checkpoint_missing_after_history"
    )
    assert successor_evidence["self_heal_expected"] is True
    assert successor_evidence["operator_action_required"] is False
    assert successor_evidence["self_heal_probe"] == {"ready": True, "reason": None}
    assert "operator_action" not in successor_evidence
    assert "runbook" not in successor_evidence

    # The §8.6-emitted predecessor is ADMITTED by its own §8 gate — the claim
    # ``self_heal_expected=True`` makes, proven end-to-end rather than by
    # re-reading the probe.
    summary = (
        successor_blocked[0]
        .state_evidence.get("predecessor_backfill", {})
        .get("summary", {})
    )
    records = summary.get("records") or []
    predecessor_records = [
        record
        for record in records
        if record.get("predecessor_cycle_time")
        == predecessor_cycle_time.isoformat()
    ]
    assert len(predecessor_records) == 1, records
    assert predecessor_records[0]["status"] == "emitted", records
    admitted = [
        entry for entry in candidates if entry.cycle_time_utc == predecessor_cycle_time
    ]
    assert len(admitted) == 1, [entry.cycle_time_utc for entry in candidates]
    # ...and it is NOT parked on blocked.
    assert [
        entry for entry in blocked if entry.cycle_time_utc == predecessor_cycle_time
    ] == []


def test_cutover_boundary_predecessor_admitted_despite_operator_action_flag(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    """#1152 phase-7: the CONSERVATIVE false positive at the declared-cutover
    boundary, pinned end-to-end.

    Geometry (same real-gate wiring as the two tests above; only the state
    index and ``effective_cycle_utc`` move): the state index holds ONLY an
    old-generation entry at 2026-05-20T12Z, and the declaration's
    ``effective_cycle_utc`` is 2026-05-21T00Z — i.e. exactly
    ``T − required_lead_hours`` for the 12Z successor, so the §8.6-emitted
    predecessor sits ON the cutover boundary.

    Consequence: the successor's self-heal probe (an exact warm-start lookup at
    00Z with the candidate checksum) finds nothing and therefore reports
    ``operator_action_required=True`` — but the emitted predecessor is NOT
    blocked: its own §8 transition lands on ``COLD_DECLARED_CUTOVER`` and it is
    ADMITTED (``mode="db_free_cold_declared_cutover"``,
    ``status="emitted"``).  The boolean is a false positive in the SAFE
    direction, and the runbook's two-step triage (boolean, then the emission
    record) is what resolves it — an operator who stops at the boolean would
    manually schedule a cycle this same pass already dispatched.
    """
    import json
    from pathlib import Path

    from services.orchestrator import scheduler_generation as generation
    from services.orchestrator.scheduler import ProductionSchedulerConfig
    from tests.test_production_scheduler import (
        FakeRegistry,
        ProductionScheduler,
        _gfs_default_forecast_hours,
        _old_generation_state_entry,
        _set_db_free_scheduler_env,
        _write_db_free_file_provider_fixtures,
        _write_db_free_state_index_fixture,
        _write_missing_forcing_repair_raw_manifest,
    )
    from tests.test_production_scheduler import (
        _dt as _pdt,
    )

    roots, paths = _set_db_free_scheduler_env(
        monkeypatch, Path(tmp_path) / "db-free-local-root"
    )
    cycle_time = _pdt("2026-05-21T12:00:00Z")
    predecessor_cycle_time = _pdt("2026-05-21T00:00:00Z")
    generated_at = _pdt("2026-05-21T18:00:00Z")
    fixture = _write_db_free_file_provider_fixtures(
        monkeypatch,
        roots,
        paths,
        cycle_time=cycle_time,
        forecast_hours=_gfs_default_forecast_hours(),
        generated_at=generated_at,
    )
    candidate_checksum = fixture["package_checksum"]
    if len(candidate_checksum) != 64 or any(
        ch not in "0123456789abcdef" for ch in candidate_checksum
    ):
        candidate_checksum = "b" * 64
    # Old-generation-only history, strictly earlier than the predecessor slot:
    # nothing current-generation exists anywhere in the index.
    _write_db_free_state_index_fixture(
        roots,
        paths,
        cycle_time=cycle_time,
        package_checksum=candidate_checksum,
        generated_at=generated_at,
        entries=[
            _old_generation_state_entry(
                roots,
                old_package_checksum="a" * 64,
                state_id="state_old_gen_pre_cutover_history",
                valid_time="2026-05-20T12:00:00Z",
                cycle_id="gfs_2026052000",
                lead_hours=12,
            )
        ],
    )
    declaration_path = Path(tmp_path) / "cutover-declaration.json"
    declaration_path.write_text(
        json.dumps(
            {
                "schema_version": generation.CUTOVER_DECLARATION_SCHEMA_VERSION,
                "generated_at": generated_at.isoformat().replace("+00:00", "Z"),
                "generation": generation.derive_generation(candidate_checksum),
                "entries": [
                    {
                        "model_id": "model_a",
                        "old_checksum": "a" * 64,
                        "new_checksum": candidate_checksum,
                        # == T − required_lead_hours: the emitted predecessor
                        # sits exactly ON the declared cutover boundary.
                        "effective_cycle_utc": "2026-05-21T00:00:00Z",
                        "transition_mode": "replace",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(generation.CUTOVER_DECLARATION_ENV, str(declaration_path))
    monkeypatch.setenv("NHMS_REQUIRE_FORECAST_WARM_START", "false")
    monkeypatch.setenv("NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST", "true")
    _write_missing_forcing_repair_raw_manifest(
        roots["object_store_root"], cycle_time=predecessor_cycle_time
    )
    _write_missing_forcing_repair_raw_manifest(
        roots["object_store_root"], cycle_time=cycle_time
    )
    model = {
        **fixture["model"],
        "resource_profile": {
            **dict(fixture["model"]["resource_profile"]),
            "package_checksum": candidate_checksum,
        },
    }

    scheduler = ProductionScheduler(
        ProductionSchedulerConfig(
            now=generated_at, allowed_cycle_hours_utc=(0, 12), scheduler_db_free_required=True
        ),
        registry=FakeRegistry([model]),
        adapters={},
        orchestrator_factory=lambda _source_id: pytest.fail(
            "predecessor-pending cutover must not build orchestrator"
        ),
    )
    candidates, blocked, _skipped, _dup, _slurm = scheduler._build_candidates(
        models=[scheduler_module._coerce_registered_model(model)],
        cycles=[
            scheduler_module.SchedulerSourceCycle(
                discovery=CycleDiscovery(
                    cycle_id="gfs_2026052112",
                    source_id="gfs",
                    cycle_time=cycle_time,
                    cycle_hour=12,
                    available=True,
                    status="discovered",
                ),
                horizon={},
            )
        ],
    )

    # The successor blocks with the typed reason and reads operator-action.
    successor_blocked = [
        entry for entry in blocked if entry.cycle_time_utc == cycle_time
    ]
    assert len(successor_blocked) == 1
    successor_evidence = successor_blocked[0].state_evidence
    assert (
        successor_blocked[0].reason
        == "state_snapshot_index_prior_checkpoint_missing_after_history"
    )
    assert successor_evidence["operator_action_required"] is True
    assert successor_evidence["self_heal_expected"] is False
    assert successor_evidence["self_heal_probe"]["ready"] is False
    assert (
        successor_evidence["self_heal_probe"]["reason"]
        == "state_snapshot_index_exact_checkpoint_missing"
    )

    # ...yet the emitted predecessor is ADMITTED via the declared cutover.
    admitted = [
        entry for entry in candidates if entry.cycle_time_utc == predecessor_cycle_time
    ]
    assert len(admitted) == 1, [entry.cycle_time_utc for entry in candidates]
    assert [
        entry for entry in blocked if entry.cycle_time_utc == predecessor_cycle_time
    ] == []
    predecessor_gate = dict(
        admitted[0].state_evidence.get("predecessor_backfill_gate") or {}
    )
    assert predecessor_gate["mode"] == "db_free_cold_declared_cutover", predecessor_gate
    assert predecessor_gate["ready"] is True

    # The emission record says ``emitted`` — the second triage step that keeps
    # an operator from manually scheduling a cycle this pass already dispatched.
    summary = successor_evidence.get("predecessor_backfill", {}).get("summary", {})
    records = summary.get("records") or []
    assert len(records) == 1, records
    assert records[0]["status"] == "emitted", records
    assert (
        records[0]["predecessor_cycle_time"] == predecessor_cycle_time.isoformat()
    ), records


# ---------------------------------------------------------------------------
# #1735 trap 3: the emitter must not prepend a candidate at a cycle that
# predates that model's own state-lineage cutover.  A recalibrated model's
# clone row makes ``exists_any_generation`` True at EVERY cycle, so a pre-``t*``
# submission blocks as ``block_predecessor_pending`` and this path answers by
# synthesizing a candidate at an even earlier cycle — the backward-recursion
# dead chain observed on the retired node-22 host (four ``M1'`` blocks at ``2026080700``, a
# cycle outside the 336h window and reachable only by prepending).
# ---------------------------------------------------------------------------


def _lineage_resolver(cutover_time: datetime, *, model_id: str = "model_a", source_id: str = "gfs") -> Any:
    from services.orchestrator import scheduler_lineage

    def _resolve(requested_model_id: str, requested_source_id: str) -> Any:
        if requested_model_id != model_id or requested_source_id != source_id:
            return None
        return scheduler_lineage.LineageCutover(
            model_id=model_id,
            source_id=source_id,
            predecessor_model_id="model_a_legacy",
            cutover_time=cutover_time,
            clone_gate_kind="state_compatibility",
        )

    return _resolve


def test_emit_predecessor_refuses_a_prepend_before_the_models_own_cutover(
    monkeypatch: Any,
) -> None:
    """5.6: cycle ``t*`` selected ⇒ no prepend of ``M'`` at ``t*-12h``."""
    _wire_manifest_ready(monkeypatch)
    cutover_time = _dt("2026-07-06T12:00:00Z")
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=cutover_time,
        state_evidence=_predecessor_pending_evidence(),
    )
    candidates: list[SchedulerCandidate] = []
    blocked: list[SchedulerCandidate] = [successor]

    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
        lineage_cutover_for_model_source=_lineage_resolver(cutover_time),
    )

    assert candidates == []
    assert [entry.candidate_id for entry in blocked] == ["cand_gfs_2026070612_model_a"]
    assert [record["status"] for record in evidence] == ["skipped"]
    assert evidence[0]["reason"] == "lineage_scoped_out_pre_cutover"
    assert evidence[0]["predecessor_cycle_time"] == _dt("2026-07-06T00:00:00Z").isoformat()
    assert evidence[0]["lineage"]["predecessor_model_id"] == "model_a_legacy"
    assert evidence[0]["lineage"]["cutover_valid_time"] == "2026-07-06T12:00:00Z"


def test_emit_predecessor_without_a_resolver_still_prepends(monkeypatch: Any) -> None:
    """Fixture guard for the test above: the prepend is what the guard removes."""
    _wire_manifest_ready(monkeypatch)
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    candidates: list[SchedulerCandidate] = []

    _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=[successor],
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
    )

    assert [entry.cycle_time_utc for entry in candidates] == [_dt("2026-07-06T00:00:00Z")]


def test_emit_predecessor_at_or_after_the_cutover_is_unchanged(monkeypatch: Any) -> None:
    """The boundary is strict: a predecessor cycle AT ``t*`` is still emitted."""
    _wire_manifest_ready(monkeypatch)
    predecessor_cycle_time = _dt("2026-07-06T00:00:00Z")
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    candidates: list[SchedulerCandidate] = []

    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=[successor],
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
        lineage_cutover_for_model_source=_lineage_resolver(predecessor_cycle_time),
    )

    assert [entry.cycle_time_utc for entry in candidates] == [predecessor_cycle_time]
    assert [record["status"] for record in evidence] == ["emitted"]


def test_emit_predecessor_lineage_guard_is_scoped_to_the_matching_model(
    monkeypatch: Any,
) -> None:
    """A cutover on a different model must not suppress this model's prepend."""
    _wire_manifest_ready(monkeypatch)
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_predecessor_pending_evidence(),
    )
    candidates: list[SchedulerCandidate] = []

    _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=[successor],
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
        lineage_cutover_for_model_source=_lineage_resolver(
            _dt("2026-07-06T12:00:00Z"), model_id="model_b"
        ),
    )

    assert [entry.cycle_time_utc for entry in candidates] == [_dt("2026-07-06T00:00:00Z")]


# ---------------------------------------------------------------------------
# #1720: ``selected_predecessor`` is the matcher's state-index identity
# (``valid_time`` = successor cycle T, ``cycle_id`` = producing cycle T - lead).
# §8.6 derives the predecessor cycle from that identity and refuses evidence
# whose two fields disagree.  Expected values are literal wall-clock cycles,
# independent of the helpers under test.
# ---------------------------------------------------------------------------


def _selected_predecessor_evidence(selected: dict[str, Any]) -> dict[str, Any]:
    return {
        "registry_cutover_transition": {
            "decision": "block_predecessor_pending",
            "generation": "manifest-newgen",
            "selected_predecessor": {"generation": "manifest-newgen", **selected},
        }
    }


def _emit_for_successor(
    selected: dict[str, Any],
    *,
    source_id: str = "gfs",
    lineage_cutover_for_model_source: Any | None = None,
) -> tuple[list[SchedulerCandidate], list[SchedulerCandidate], list[dict[str, Any]]]:
    successor = _candidate(
        candidate_id=f"cand_{source_id}_2026070612_model_a",
        cycle_id=f"{source_id}_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        source_id=source_id,
        state_evidence=_selected_predecessor_evidence(selected),
    )
    candidates: list[SchedulerCandidate] = []
    blocked: list[SchedulerCandidate] = [successor]
    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()],
        cycles=[],
        candidates=candidates,
        blocked=blocked,
        candidate_factory=_candidate_factory,
        strict_warm_start_for_candidate=_gate_ready,
        blocked_candidate_factory=_blocked_candidate_factory,
        lineage_cutover_for_model_source=lineage_cutover_for_model_source,
    )
    return candidates, blocked, evidence


def test_unified_identity_emits_the_producing_cycle(monkeypatch: Any) -> None:
    """Spec: valid_time 12Z + lead 12 + cycle_id gfs_2026070600 → 00Z candidate."""
    _wire_manifest_ready(monkeypatch)
    candidates, blocked, evidence = _emit_for_successor(
        {
            "source_id": "gfs",
            "valid_time": "2026-07-06T12:00:00Z",
            "cycle_id": "gfs_2026070600",
            "lead_hours": 12,
        }
    )

    assert [entry.cycle_time_utc for entry in candidates] == [_dt("2026-07-06T00:00:00Z")]
    assert candidates[0].cycle_id == "gfs_2026070600"
    assert candidates[0].source_id == "gfs"
    assert candidates[0].model_id == "model_a"
    assert [entry.candidate_id for entry in blocked] == ["cand_gfs_2026070612_model_a"]
    emitted = [record for record in evidence if record.get("status") == "emitted"]
    assert len(emitted) == 1


def test_unified_identity_for_ifs_with_24h_lead_emits_previous_day_cycle(
    monkeypatch: Any,
) -> None:
    """Boundary: ifs, lead 24 → valid_time 2026-07-06T12Z names cycle 2026-07-05T12Z."""
    _wire_manifest_ready(monkeypatch)
    candidates, blocked, evidence = _emit_for_successor(
        {
            "source_id": "ifs",
            "valid_time": "2026-07-06T12:00:00Z",
            "cycle_id": "ifs_2026070512",
            "lead_hours": 24,
        },
        source_id="ifs",
    )

    assert [entry.cycle_time_utc for entry in candidates] == [_dt("2026-07-05T12:00:00Z")]
    assert candidates[0].cycle_id == "ifs_2026070512"
    assert candidates[0].source_id == "ifs"
    assert [entry.candidate_id for entry in blocked] == ["cand_ifs_2026070612_model_a"]
    assert [record["status"] for record in evidence] == ["emitted"]


def test_identity_with_disagreeing_cycle_id_is_not_emitted(monkeypatch: Any) -> None:
    """A cycle_id naming a cycle other than valid_time - lead_hours is malformed."""
    _wire_manifest_ready(monkeypatch)
    candidates, blocked, evidence = _emit_for_successor(
        {
            "source_id": "gfs",
            # Old (pre-#1720) mislabeled shape: valid_time carried T - lead
            # (00Z) and cycle_id named that same cycle.  Derived producing
            # cycle 2026-07-05T12Z disagrees with gfs_2026070600 → skipped.
            "valid_time": "2026-07-06T00:00:00Z",
            "cycle_id": "gfs_2026070600",
            "lead_hours": 12,
        }
    )

    assert candidates == []
    assert [entry.candidate_id for entry in blocked] == ["cand_gfs_2026070612_model_a"]
    assert evidence == []


def test_identity_with_unknown_source_and_cycle_id_is_not_emitted(monkeypatch: Any) -> None:
    """``cycle_id_for`` rejecting the source id is malformed evidence, not a crash."""
    _wire_manifest_ready(monkeypatch)
    candidates, _blocked, evidence = _emit_for_successor(
        {
            "source_id": "not-a-source",
            "valid_time": "2026-07-06T12:00:00Z",
            "cycle_id": "not-a-source_2026070600",
            "lead_hours": 12,
        },
        source_id="not-a-source",
    )

    assert candidates == []
    assert evidence == []


def test_identity_without_cycle_id_is_derived(monkeypatch: Any) -> None:
    """Missing cycle_id → accepted; cycle derived as valid_time - lead_hours."""
    _wire_manifest_ready(monkeypatch)
    candidates, _blocked, evidence = _emit_for_successor(
        {
            "source_id": "gfs",
            "valid_time": "2026-07-06T12:00:00Z",
            "lead_hours": 12,
        }
    )

    assert [entry.cycle_time_utc for entry in candidates] == [_dt("2026-07-06T00:00:00Z")]
    assert candidates[0].cycle_id == "gfs_2026070600"
    assert [record["status"] for record in evidence] == ["emitted"]


def test_era5_identity_with_lowercased_cycle_id_is_emitted(monkeypatch: Any) -> None:
    """ERA5: the producer's cycle_id is lowercased (``era5_…``); the guard uses
    the same helper, so the record is emitted, and the candidate keeps the
    case-preserving ``_predecessor_cycle_id`` value (D5, unchanged)."""
    _wire_manifest_ready(monkeypatch)
    candidates, _blocked, evidence = _emit_for_successor(
        {
            "source_id": "ERA5",
            "valid_time": "2026-07-06T12:00:00Z",
            "cycle_id": "era5_2026070600",
            "lead_hours": 12,
        },
        source_id="ERA5",
    )

    assert [entry.cycle_time_utc for entry in candidates] == [_dt("2026-07-06T00:00:00Z")]
    assert candidates[0].source_id == "ERA5"
    assert candidates[0].cycle_id == "ERA5_2026070600"
    assert [record["status"] for record in evidence] == ["emitted"]


def test_lineage_scope_out_sees_the_derived_predecessor_cycle(monkeypatch: Any) -> None:
    """#1735 × #1720: t*=06Z, successor T=12Z, lead 12 → predecessor 00Z < t*.

    The scope-out record and the emission evidence carry the 00Z predecessor
    cycle — the same values the pre-#1720 shape produced — not the 12Z
    successor cycle now stored in ``valid_time``."""
    _wire_manifest_ready(monkeypatch)
    selected = {
        "source_id": "gfs",
        "valid_time": "2026-07-06T12:00:00Z",
        "cycle_id": "gfs_2026070600",
        "lead_hours": 12,
    }
    resolver = _lineage_resolver(_dt("2026-07-06T06:00:00Z"))
    successor = _candidate(
        candidate_id="cand_gfs_2026070612_model_a",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        state_evidence=_selected_predecessor_evidence(selected),
    )

    records = _bf._extract_pending_predecessors([successor], resolver)
    assert len(records) == 1
    assert records[0]["cycle_time"] == _dt("2026-07-06T00:00:00Z")
    assert records[0]["lineage_scoped_out"]["cycle_time_utc"] == "2026-07-06T00:00:00Z"
    assert records[0]["lineage_scoped_out"]["cutover_valid_time"] == "2026-07-06T06:00:00Z"

    candidates, _blocked, evidence = _emit_for_successor(
        selected, lineage_cutover_for_model_source=resolver
    )
    assert candidates == []
    assert [record["reason"] for record in evidence] == ["lineage_scoped_out_pre_cutover"]
    assert evidence[0]["predecessor_cycle_time"] == "2026-07-06T00:00:00+00:00"


# ---------------------------------------------------------------------------
# #1543: ``predecessor_emission_blocked`` — did THIS pass's §8.6 emission for a
# blocked successor actually have a path to close its gap?  Orthogonal to the
# gate's ``operator_action_required`` (predecessor slot readiness).  Transient
# skips read ``False``; every other skip or a cap truncation reads ``True``.
# ---------------------------------------------------------------------------

_SUCCESSOR_ID = "cand_gfs_2026070612_model_a"


def _pending_successor(
    *,
    candidate_id: str = _SUCCESSOR_ID,
    model_id: str = "model_a",
    predecessor_cycle_time: datetime = _dt("2026-07-06T00:00:00Z"),
) -> SchedulerCandidate:
    return _candidate(
        candidate_id=candidate_id,
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        model_id=model_id,
        state_evidence=_predecessor_pending_evidence(predecessor_cycle_time=predecessor_cycle_time),
    )


def _emit_and_attach(
    blocked: list[SchedulerCandidate],
    *,
    models: list[Any] | None = None,
    candidates: list[SchedulerCandidate] | None = None,
    candidate_factory: Any = _candidate_factory,
    gate: Any = _gate_ready,
    **kwargs: Any,
) -> list[dict[str, Any]]:
    evidence = _bf.emit_predecessor_candidates(
        models=[_FakeModel()] if models is None else models,
        cycles=[],
        candidates=[] if candidates is None else candidates,
        blocked=blocked,
        candidate_factory=candidate_factory,
        strict_warm_start_for_candidate=gate,
        blocked_candidate_factory=_blocked_candidate_factory,
        **kwargs,
    )
    _bf.attach_emission_summary_to_blocked(blocked, evidence)
    return evidence


def _successor_evidence(blocked: list[SchedulerCandidate], candidate_id: str = _SUCCESSOR_ID) -> Any:
    return next(entry for entry in blocked if entry.candidate_id == candidate_id).state_evidence


def _raising_candidate_factory(**_kwargs: Any) -> SchedulerCandidate:
    raise RuntimeError("synthetic construction failure")


def _raising_gate(_candidate: SchedulerCandidate, _cycle: Any) -> dict[str, Any]:
    raise RuntimeError("synthetic gate failure")


@pytest.mark.parametrize(
    ("arm", "expected_reason"),
    [
        ("manifest_not_ready", "predecessor_raw_manifest_not_ready"),
        ("model_not_available", "predecessor_model_not_available"),
        ("construction_failed", "predecessor_candidate_construction_failed"),
        ("gate_failed", "predecessor_gate_failed"),
    ],
)
def test_non_transient_predecessor_skip_flags_the_successor_emission_blocked(
    monkeypatch: Any,
    arm: str,
    expected_reason: str,
) -> None:
    """B.1: a skip that cannot heal on its own marks the successor ``True``."""
    _wire_manifest_ready(monkeypatch, status="not_ready" if arm == "manifest_not_ready" else "ready")
    blocked = [_pending_successor()]

    evidence = _emit_and_attach(
        blocked,
        models=[] if arm == "model_not_available" else None,
        candidate_factory=_raising_candidate_factory if arm == "construction_failed" else _candidate_factory,
        gate=_raising_gate if arm == "gate_failed" else _gate_ready,
    )

    assert [(record["status"], record["reason"]) for record in evidence] == [("skipped", expected_reason)]
    assert _successor_evidence(blocked)["predecessor_emission_blocked"] is True


def test_emission_cap_truncation_names_and_flags_the_cut_off_successor(monkeypatch: Any) -> None:
    """B.1 cap arm + B.6: the truncation record locates the successor it cut off."""
    _wire_manifest_ready(monkeypatch)
    monkeypatch.setattr(_bf, "MAX_PREDECESSOR_EMISSIONS", 1)
    first = _pending_successor(candidate_id="cand_gfs_2026070612_model_a", model_id="model_a")
    second = _pending_successor(candidate_id="cand_gfs_2026070612_model_b", model_id="model_b")
    blocked = [first, second]

    evidence = _emit_and_attach(blocked, models=[_FakeModel("model_a"), _FakeModel("model_b")])

    truncated = [record for record in evidence if record["status"] == "truncated"]
    assert truncated == [
        {
            "status": "truncated",
            "reason": "predecessor_emission_cap_reached",
            "total_attempted": 1,
            "cap": 1,
            "successor_candidate_ids": ["cand_gfs_2026070612_model_b"],
        }
    ]
    assert _successor_evidence(blocked, "cand_gfs_2026070612_model_b")["predecessor_emission_blocked"] is True
    # The emitted successor stays unflagged, and the pass totals still count the
    # truncation once.
    emitted_evidence = _successor_evidence(blocked, "cand_gfs_2026070612_model_a")
    assert emitted_evidence["predecessor_emission_blocked"] is False
    assert emitted_evidence["predecessor_backfill"]["summary"]["pass_totals"] == {"emitted": 1, "truncated": 1}
    cut_off_summary = _successor_evidence(blocked, "cand_gfs_2026070612_model_b")["predecessor_backfill"]["summary"]
    assert cut_off_summary["totals"] == {"truncated": 1}
    # r1 c-02: the record ATTACHED to a successor names only that successor.  The
    # full cut-off list lives on a ``_build_candidates`` local that is never
    # serialized (r2-07); nothing is lost, since scanning the blocked entries for
    # ``status == "truncated"`` reconstructs that set byte-exactly.
    assert cut_off_summary["records"] == [
        {
            "status": "truncated",
            "reason": "predecessor_emission_cap_reached",
            "total_attempted": 1,
            "cap": 1,
            "successor_candidate_id": "cand_gfs_2026070612_model_b",
        }
    ]
    # The non-truncated single-successor summary shape is otherwise unchanged:
    # an emitted record keeps its own scalar id and grows no list.
    (emitted_record,) = emitted_evidence["predecessor_backfill"]["summary"]["records"]
    assert emitted_record["status"] == "emitted"
    assert emitted_record["successor_candidate_id"] == "cand_gfs_2026070612_model_a"
    assert "successor_candidate_ids" not in emitted_record


def test_emission_cap_truncation_evidence_stays_linear_in_the_cut_off_successors(monkeypatch: Any) -> None:
    """r1 c-02: the truncation record must not fan its whole id list out per successor.

    ``pending`` is bounded by the pass candidate cap (10000), not by
    ``MAX_PREDECESSOR_EMISSIONS``, so a shared record carrying the full
    ``successor_candidate_ids`` list serializes once per truncated successor —
    O(N**2) evidence bytes, which crosses ``MAX_EVIDENCE_BYTES`` at a few
    hundred successors and degrades the whole pass into the size fallback.
    """

    _wire_manifest_ready(monkeypatch)
    successor_count = 600
    blocked = [
        _pending_successor(candidate_id=f"cand_gfs_2026070612_model_{index:04d}", model_id=f"model_{index:04d}")
        for index in range(successor_count)
    ]
    models = [_FakeModel(f"model_{index:04d}") for index in range(successor_count)]

    evidence = _emit_and_attach(blocked, models=models)

    (truncation,) = [record for record in evidence if record["status"] == "truncated"]
    cut_off_ids = truncation["successor_candidate_ids"]
    assert len(cut_off_ids) == successor_count - _bf.MAX_PREDECESSOR_EMISSIONS
    attached = [
        _successor_evidence(blocked, candidate_id)["predecessor_backfill"]["summary"] for candidate_id in cut_off_ids
    ]
    per_successor_bytes = [len(json.dumps(summary, sort_keys=True, default=str)) for summary in attached]
    # Every attached record names exactly one successor -- its own.
    for candidate_id, summary in zip(cut_off_ids, attached, strict=True):
        assert [record["successor_candidate_id"] for record in summary["records"]] == [candidate_id]
        assert all("successor_candidate_ids" not in record for record in summary["records"])
    # Real serialized size, per successor: bounded by a constant, not by N.
    # At HEAD each attached record carried all 344 ids (~12 KB); the projection
    # leaves a single scalar id behind.
    assert max(per_successor_bytes) < 1024
    # ... and therefore linear in total.  The quadratic shape would be
    # ~344 * 12 KB ~= 4.2 MB, i.e. within a whisker of MAX_EVIDENCE_BYTES.
    assert sum(per_successor_bytes) < 300_000
    # Pass totals are unchanged: the truncation still counts exactly once.
    assert all(summary["pass_totals"]["truncated"] == 1 for summary in attached)
    assert all(summary["totals"] == {"truncated": 1} for summary in attached)


@pytest.mark.parametrize(
    "arm",
    ["already_present", "active_pipeline", "env_unwired", "emitted"],
)
def test_transient_predecessor_outcome_leaves_the_successor_unflagged(monkeypatch: Any, arm: str) -> None:
    """B.3: transient skips and a real emission read ``False`` — never absent."""
    if arm != "env_unwired":
        _wire_manifest_ready(monkeypatch)
    candidates: list[SchedulerCandidate] = []
    if arm == "already_present":
        candidates.append(
            _candidate(
                candidate_id="cand_gfs_2026070600_model_a",
                cycle_id="gfs_2026070600",
                cycle_time=_dt("2026-07-06T00:00:00Z"),
                status="pending",
            )
        )

    class _ActiveRepo:
        def has_active_pipeline(self, **_kwargs: Any) -> bool:
            return True

    unrelated = _candidate(
        candidate_id="cand_gfs_2026070612_model_z",
        cycle_id="gfs_2026070612",
        cycle_time=_dt("2026-07-06T12:00:00Z"),
        model_id="model_z",
        reason="unrelated_block",
    )
    blocked = [_pending_successor(), unrelated]

    evidence = _emit_and_attach(
        blocked,
        candidates=candidates,
        active_repository=_ActiveRepo() if arm == "active_pipeline" else None,
    )

    expected = {
        "already_present": ("skipped", "predecessor_already_present"),
        "active_pipeline": ("skipped", "predecessor_backfill_active_pipeline"),
        "env_unwired": ("skipped", "predecessor_raw_manifest_env_unwired"),
        "emitted": ("emitted", None),
    }[arm]
    assert [(record["status"], record.get("reason")) for record in evidence] == [expected]
    assert _successor_evidence(blocked)["predecessor_emission_blocked"] is False
    # A blocked entry the emitter never recorded anything for carries no flag.
    assert "predecessor_emission_blocked" not in _successor_evidence(blocked, "cand_gfs_2026070612_model_z")


@pytest.mark.parametrize(
    ("cutover", "expected_flag"),
    [
        # Successor 12Z precedes t*=18Z: discovery scopes the successor out too.
        ("2026-07-06T18:00:00Z", False),
        # Successor 12Z is at/after t*=06Z: the successor stays blocked forever.
        ("2026-07-06T06:00:00Z", True),
    ],
)
def test_lineage_scoped_out_skip_flags_only_a_successor_at_or_after_the_cutover(
    monkeypatch: Any,
    cutover: str,
    expected_flag: bool,
) -> None:
    """B.4 (F9): the lineage scope-out is transient only when the successor predates ``t*``."""
    _wire_manifest_ready(monkeypatch)
    blocked = [_pending_successor()]

    evidence = _emit_and_attach(blocked, lineage_cutover_for_model_source=_lineage_resolver(_dt(cutover)))

    assert [record["reason"] for record in evidence] == ["lineage_scoped_out_pre_cutover"]
    assert _successor_evidence(blocked)["predecessor_emission_blocked"] is expected_flag


def test_emission_blocked_flag_survives_bounded_summarization(monkeypatch: Any) -> None:
    """B.7: both ``True`` and ``False`` survive the bounded candidate summary."""
    from services.orchestrator import scheduler_evidence_payload

    _wire_manifest_ready(monkeypatch, status="not_ready")
    flagged = [_pending_successor()]
    _emit_and_attach(flagged)
    _wire_manifest_ready(monkeypatch)
    unflagged = [_pending_successor()]
    _emit_and_attach(unflagged)

    flagged_summary = scheduler_evidence_payload._bounded_candidate_summary(flagged[0].to_dict())
    unflagged_summary = scheduler_evidence_payload._bounded_candidate_summary(unflagged[0].to_dict())

    assert flagged_summary["predecessor_emission_blocked"] is True
    assert unflagged_summary["predecessor_emission_blocked"] is False
    assert scheduler_evidence_payload._bounded_candidate_summary(flagged_summary) == flagged_summary
    assert scheduler_evidence_payload._bounded_candidate_summary(unflagged_summary) == unflagged_summary


def test_missing_predecessor_manifest_is_not_reported_as_self_healing_under_real_gate(
    monkeypatch: Any,
    tmp_path: Any,
) -> None:
    """B.2: ``operator_action_required=False`` AND ``predecessor_emission_blocked=True``.

    Same real-gate self-heal geometry as
    ``test_emitted_predecessor_admitted_when_self_heal_expected`` (the
    predecessor slot verifies ready, so the gate names no operator action) with
    ONE delta: the predecessor's raw manifest is not staged under the wired
    env.  The emitter skips it as ``predecessor_raw_manifest_not_ready``, so the
    gap cannot close this pass even though the gate's boolean says stand down —
    the two axes disagree, and only the new flag reports it.
    """
    from services.orchestrator import scheduler_evidence_payload
    from services.orchestrator import scheduler_generation as generation
    from services.orchestrator.scheduler import ProductionSchedulerConfig
    from tests.test_production_scheduler import (
        FakeRegistry,
        ProductionScheduler,
        _gfs_default_forecast_hours,
        _old_generation_state_entry,
        _set_db_free_scheduler_env,
        _write_db_free_file_provider_fixtures,
        _write_db_free_state_index_fixture,
        _write_missing_forcing_repair_raw_manifest,
    )
    from tests.test_production_scheduler import (
        _dt as _pdt,
    )

    roots, paths = _set_db_free_scheduler_env(monkeypatch, Path(tmp_path) / "db-free-local-root")
    cycle_time = _pdt("2026-05-21T12:00:00Z")
    generated_at = _pdt("2026-05-21T18:00:00Z")
    fixture = _write_db_free_file_provider_fixtures(
        monkeypatch,
        roots,
        paths,
        cycle_time=cycle_time,
        forecast_hours=_gfs_default_forecast_hours(),
        generated_at=generated_at,
    )
    candidate_checksum = fixture["package_checksum"]
    if len(candidate_checksum) != 64 or any(ch not in "0123456789abcdef" for ch in candidate_checksum):
        candidate_checksum = "b" * 64
    _write_db_free_state_index_fixture(
        roots,
        paths,
        cycle_time=cycle_time,
        package_checksum=candidate_checksum,
        generated_at=generated_at,
        entries=[
            _old_generation_state_entry(
                roots,
                old_package_checksum=candidate_checksum,
                state_id="state_current_gen_prior_history",
                valid_time="2026-05-21T00:00:00Z",
                cycle_id="gfs_2026052012",
                lead_hours=12,
            )
        ],
    )
    declaration_path = Path(tmp_path) / "cutover-declaration.json"
    declaration_path.write_text(
        json.dumps(
            {
                "schema_version": generation.CUTOVER_DECLARATION_SCHEMA_VERSION,
                "generated_at": generated_at.isoformat().replace("+00:00", "Z"),
                "generation": generation.derive_generation(candidate_checksum),
                "entries": [
                    {
                        "model_id": "model_a",
                        "old_checksum": "a" * 64,
                        "new_checksum": candidate_checksum,
                        "effective_cycle_utc": "2026-05-21T00:00:00Z",
                        "transition_mode": "replace",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(generation.CUTOVER_DECLARATION_ENV, str(declaration_path))
    monkeypatch.setenv("NHMS_REQUIRE_FORECAST_WARM_START", "false")
    monkeypatch.setenv("NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST", "true")
    # The ONLY delta from the self-heal test: the successor's manifest is staged,
    # the predecessor's is not.
    _write_missing_forcing_repair_raw_manifest(roots["object_store_root"], cycle_time=cycle_time)
    model = {
        **fixture["model"],
        "resource_profile": {
            **dict(fixture["model"]["resource_profile"]),
            "package_checksum": candidate_checksum,
        },
    }
    scheduler = ProductionScheduler(
        ProductionSchedulerConfig(
            now=generated_at, allowed_cycle_hours_utc=(0, 12), scheduler_db_free_required=True
        ),
        registry=FakeRegistry([model]),
        adapters={},
        orchestrator_factory=lambda _source_id: pytest.fail("predecessor-pending cutover must not build orchestrator"),
    )

    candidates, blocked, _skipped, _dup, _slurm = scheduler._build_candidates(
        models=[scheduler_module._coerce_registered_model(model)],
        cycles=[
            scheduler_module.SchedulerSourceCycle(
                discovery=CycleDiscovery(
                    cycle_id="gfs_2026052112",
                    source_id="gfs",
                    cycle_time=cycle_time,
                    cycle_hour=12,
                    available=True,
                    status="discovered",
                ),
                horizon={},
            )
        ],
    )

    assert candidates == []
    (successor,) = [entry for entry in blocked if entry.cycle_time_utc == cycle_time]
    records = successor.state_evidence["predecessor_backfill"]["summary"]["records"]
    assert [(record["status"], record["reason"]) for record in records] == [
        ("skipped", "predecessor_raw_manifest_not_ready")
    ]
    assert successor.state_evidence["operator_action_required"] is False
    assert successor.state_evidence["predecessor_emission_blocked"] is True
    summary = scheduler_evidence_payload._bounded_candidate_summary(successor.to_dict())
    assert summary["operator_action_required"] is False
    assert summary["predecessor_emission_blocked"] is True
