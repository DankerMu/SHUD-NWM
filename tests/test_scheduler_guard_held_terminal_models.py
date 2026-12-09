"""A guard-held cycle may hold models that finished, if construction skips them (#3610).

Proposal rules 1-3 of ``openspec/changes/widen-guard-held-to-terminal-models``:
one guard-blocked model (``model_a``) beside one terminal-success model
(``model_b``) passes the cross-source turn on when -- and only when --
candidate construction lists ``model_b`` in ``skipped_candidates`` under its
terminal reason.

Each row pins ``model_b``'s strict warm-start and successor evidence on the
scheduler INSTANCE (``_strict_warm_start_for_candidate`` /
``_successor_warm_start_state_for_candidate``), source- and model-scoped: the
discovery context and the construction context both read those bound
methods, so completion scoring, the guard-held predicate and candidate
construction see the same evidence.  ``model_a`` gets a ready successor and no
strict evidence: completion scoring then reads its (guard) decision and scores
the gfs cycle a gap, and construction blocks it on the guard.

* 2.7 / 2.6 -- real passes over ``_registry_scheduler`` (gfs T1 failed, IFS T3 later);
* 2.8 -- the parity table: the predicate side through discovery (decision with
  ``event_evidence=False``, the callable discovery wires), the construction
  side through ``build_candidates``;
* 2.9 -- no candidate of a lifted cycle is in ``candidates`` or submitted.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

import pytest

from tests import test_scheduler_permanent_convert_failure as convert_failure
from tests.test_production_scheduler import _dt, _model, _raw_ready_state

T1 = "2026-05-21T00:00:00Z"
T3 = "2026-05-21T12:00:00Z"
GFS_CYCLE_ID = "gfs_2026052100"
IFS_LATER_CYCLE_ID = "ifs_2026052112"
GUARD = "permanent_failure_guard"
TERMINAL_REASONS = {"terminal_hydro_success", "terminal_pipeline_success"}
LIFTED_TYPE = "backfill_global_deferral_lifted"
LIFTED_REASON = "permanent_failure_global_deferral_lifted"
DEFERRED_GLOBAL_PRIOR = "backfill_deferred_waiting_for_global_prior_cycle"

SELECTED_STATE_ID = "state_gfs_model_b_2026052100_gfs_2026052012_f012"
SELECTED_STATE = {
    "state_id": SELECTED_STATE_ID,
    "init_state_id": SELECTED_STATE_ID,
    "init_state_checksum": "sha256:" + "d" * 64,
    "init_state_uri": "s3://nhms/states/gfs/model_b/2026052100/state.cfg.ic",
    "init_state_valid_time": T1,
}
STRICT_READY = {"status": "ready", "ready": True, "candidate_state": SELECTED_STATE}
# Allowlisted not-ready reason: the init-state verdict is ``unverifiable``, not ``conflict``.
STRICT_NOT_READY = {"status": "blocked", "ready": False, "reason": "state_snapshot_index_exact_checkpoint_missing"}
# Any other not-ready reason: the init-state verdict is ``conflict``.
STRICT_NOT_READY_CONFLICT = {"status": "blocked", "ready": False, "reason": "state_snapshot_index_checksum_mismatch"}
READY = {"status": "ready", "ready": True}
NOT_READY = {"status": "blocked", "ready": False}

_RUN_ID = "fcst_gfs_2026052100_model_b"
HYDRO_RUN_ABSENT = {
    "run_id": _RUN_ID,
    "status": "published",
    "output_uri": f"s3://nhms/runs/{_RUN_ID}/output/",
    "updated_at": "2026-05-21T01:00:00Z",
}
HYDRO_RUN_ID_ONLY = {**HYDRO_RUN_ABSENT, "init_state_id": SELECTED_STATE_ID}
HYDRO_RUN_FULL = {**HYDRO_RUN_ABSENT, **{key: value for key, value in SELECTED_STATE.items() if key != "state_id"}}
HYDRO_RUN_CONFLICT = {**HYDRO_RUN_ABSENT, "init_state_id": "state_gfs_model_b_2026052100_gfs_2026052000_f024"}
MANIFEST_PROVING = dict(SELECTED_STATE)
MANIFEST_OTHER = {"quality": "fresh", "state_id": "state_gfs_model_b_2026052100_gfs_2026052006_f018"}


def _terminal_state(
    hydro_run: Mapping[str, object], manifest: Mapping[str, object] | None, *, pipeline: bool = False
) -> dict[str, object]:
    """A raw-ready gfs T1 state whose hydro run published: ``terminal_hydro_success``.

    ``pipeline``: no hydro run status; the pipeline published and its candidate-scoped
    ``publish`` event is in ``pipeline_events``: ``terminal_pipeline_success``.  A
    ``hydro_run`` with an ``init_state_id`` keeps only its run id and that id (the
    journal's id-only hydro row), without a status.
    """

    if pipeline:
        run_id = str(hydro_run["run_id"])
        state: dict[str, object] = {
            **_raw_ready_state(_dt(T1)),
            "pipeline_status": "published",
            "pipeline_events": [
                {
                    "stage": "publish",
                    "status_to": "published",
                    "run_id": run_id,
                    "model_id": "model_b",
                    "created_at": "2026-05-21T01:00:00Z",
                }
            ],
        }
        if "init_state_id" in hydro_run:
            state["hydro_run"] = {"run_id": run_id, "init_state_id": hydro_run["init_state_id"]}
    else:
        state = {
            **_raw_ready_state(_dt(T1)),
            "hydro_status": "published",
            "hydro_run": dict(hydro_run),
        }
    if manifest is not None:
        state["run_manifest_initial_state"] = dict(manifest)
    return state


def _stale_token(model_id: str) -> str:
    """Same base key as cycle T1's expected predecessor token, another lineage suffix (§8.7 positive mismatch)."""

    from services.orchestrator import scheduler_generation

    base, expected = scheduler_generation.expected_journal_init_state_tokens(
        source_id="gfs", model_id=model_id, candidate_valid_time=_dt(T1), required_lead_hours=12
    )
    token = f"{base}_gfs_2026051800_f072"
    assert token != expected
    return token


class _StaleTokenStates(convert_failure._PerModelCycleStates):
    """``_PerModelCycleStates`` plus the journal identity accessor the §8.7 filter reads."""

    stale_models: frozenset[str] = frozenset()

    def completed_pipeline_init_state_id(self, *, source_id: str, cycle_time: datetime, model_id: str) -> str | None:
        if source_id.lower() == "gfs" and cycle_time == _dt(T1) and model_id in self.stale_models:
            return _stale_token(model_id)
        return None


@dataclass(frozen=True)
class Row:
    """One shape of ``model_b`` at gfs T1 beside the guard-blocked ``model_a``."""

    hydro_run: Mapping[str, object]
    manifest: Mapping[str, object] | None
    strict: Mapping[str, object] | None
    successor: Mapping[str, object] | None
    held: bool
    # The bucket and reason construction lists model_b under (``state_evidence.reason`` for a candidate).
    listed: tuple[str, str]
    stale_token: bool = False
    repair_flag: bool = False
    # The decision's identity validation reads ``mismatch`` (the detector, patched on both sides).
    identity_mismatch: bool = False
    # ``terminal_pipeline_success`` (pipeline events in the state) instead of ``terminal_hydro_success``.
    pipeline_success: bool = False

    @property
    def reason(self) -> str:
        return "terminal_pipeline_success" if self.pipeline_success else "terminal_hydro_success"
    level: str = "real_pass"
    extra: Mapping[str, object] = field(default_factory=dict)


ROWS = {
    # The three skip exits.
    "exit1_strict_not_ready_continuity": Row(
        HYDRO_RUN_ABSENT, MANIFEST_PROVING, STRICT_NOT_READY, READY, True, ("skipped", "terminal_hydro_success")
    ),
    "exit2_strict_ready_matching": Row(
        HYDRO_RUN_ID_ONLY, MANIFEST_PROVING, STRICT_READY, READY, True, ("skipped", "terminal_hydro_success")
    ),
    "exit2_strict_ready_matching_no_successor_verdict": Row(
        HYDRO_RUN_ID_ONLY, MANIFEST_PROVING, STRICT_READY, None, True, ("skipped", "terminal_hydro_success")
    ),
    "exit3_no_strict": Row(
        HYDRO_RUN_ABSENT, MANIFEST_PROVING, None, READY, True, ("skipped", "terminal_hydro_success")
    ),
    "exit3_no_strict_no_successor_verdict": Row(
        HYDRO_RUN_ABSENT, MANIFEST_PROVING, None, None, True, ("skipped", "terminal_hydro_success")
    ),
    # The predicate follows construction: the strict lane never consults the §8.7 quarantine.
    "exit2_strict_ready_matching_stale_token": Row(
        HYDRO_RUN_ID_ONLY,
        MANIFEST_PROVING,
        STRICT_READY,
        READY,
        True,
        ("skipped", "terminal_hydro_success"),
        stale_token=True,
    ),
    # Re-routes: still automatic work or its own blocker.
    "strict_not_ready_init_state_conflict": Row(
        HYDRO_RUN_ABSENT,
        MANIFEST_PROVING,
        STRICT_NOT_READY_CONFLICT,
        READY,
        False,
        ("blocked", STRICT_NOT_READY_CONFLICT["reason"]),
    ),
    "strict_not_ready_without_continuity": Row(
        HYDRO_RUN_ABSENT, MANIFEST_PROVING, STRICT_NOT_READY, None, False, ("blocked", STRICT_NOT_READY["reason"])
    ),
    "strict_not_ready_repair_flag_on": Row(
        HYDRO_RUN_ABSENT,
        MANIFEST_PROVING,
        STRICT_NOT_READY,
        READY,
        False,
        ("blocked", STRICT_NOT_READY["reason"]),
        repair_flag=True,
        level="predicate_and_construction",
    ),
    "strict_ready_matching_run_manifest_not_matching": Row(
        HYDRO_RUN_FULL,
        MANIFEST_OTHER,
        STRICT_READY,
        READY,
        False,
        ("retry", "strict_warm_start_terminal_run_manifest_missing"),
    ),
    "strict_ready_successor_checkpoint_missing": Row(
        HYDRO_RUN_FULL,
        MANIFEST_PROVING,
        STRICT_READY,
        NOT_READY,
        False,
        ("retry", "strict_warm_start_successor_checkpoint_missing"),
    ),
    "strict_ready_not_matching": Row(
        HYDRO_RUN_CONFLICT,
        MANIFEST_PROVING,
        STRICT_READY,
        READY,
        False,
        ("retry", "strict_warm_start_terminal_init_state_mismatch"),
    ),
    "no_strict_successor_not_ready": Row(
        HYDRO_RUN_ABSENT,
        MANIFEST_PROVING,
        None,
        NOT_READY,
        False,
        ("retry", "strict_warm_start_successor_checkpoint_missing"),
    ),
    "no_strict_run_manifest_missing": Row(
        HYDRO_RUN_ABSENT, None, None, READY, False, ("retry", "terminal_run_manifest_missing")
    ),
    # The quarantine decision computed on the manifest-missing leg is the one construction uses.
    "no_strict_run_manifest_missing_stale_token": Row(
        HYDRO_RUN_ABSENT,
        None,
        None,
        READY,
        False,
        ("retry", "journal_predecessor_identity_mismatch"),
        stale_token=True,
    ),
    # ``terminal_pipeline_success``: the decision construction makes reads ``pipeline_events``;
    # discovery's (``event_evidence=False``) only leaves them out of the evidence.
    "exit3_no_strict_pipeline_success": Row(
        HYDRO_RUN_ABSENT,
        MANIFEST_PROVING,
        None,
        READY,
        True,
        ("skipped", "terminal_pipeline_success"),
        pipeline_success=True,
    ),
    # Drift row: strict ready x ``terminal_pipeline_success`` -- the strict-match exit for a
    # pipeline-job terminal source (id-only hydro row, the run manifest proving the selected state).
    "exit2_strict_ready_pipeline_success": Row(
        HYDRO_RUN_ID_ONLY,
        MANIFEST_PROVING,
        STRICT_READY,
        READY,
        True,
        ("skipped", "terminal_pipeline_success"),
        pipeline_success=True,
    ),
    "no_strict_pipeline_success_run_manifest_missing": Row(
        HYDRO_RUN_ABSENT,
        None,
        None,
        READY,
        False,
        ("retry", "terminal_run_manifest_missing"),
        pipeline_success=True,
    ),
    "no_strict_journal_identity_quarantine": Row(
        HYDRO_RUN_ABSENT,
        MANIFEST_PROVING,
        None,
        READY,
        False,
        ("retry", "journal_predecessor_identity_mismatch"),
        stale_token=True,
    ),
}


class _RepairFlagOn:
    """The pass config with only ``repair_missing_forcing`` turned on (no exact-cycle target)."""

    def __init__(self, config: object) -> None:
        self._config = config

    repair_missing_forcing = True

    def __getattr__(self, name: str) -> object:
        return getattr(self._config, name)


def _build(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    states: Mapping[str, Mapping[str, object]],
    evidence: Mapping[str, tuple[Mapping[str, object] | None, Mapping[str, object] | None]],
    stale_models: Sequence[str] = (),
    model_b_row: Mapping[str, object] | None = None,
) -> tuple[object, object]:
    """``_registry_scheduler`` over gfs T1 (``states`` per model) and IFS T3, backfill as in production.

    ``evidence`` maps a model id to its gfs ``(strict, successor)`` evidence; every
    other candidate (IFS included) answers ``None`` for both.
    """

    stale = type("_Stale", (_StaleTokenStates,), {"stale_models": frozenset(stale_models)})
    with monkeypatch.context() as patch:
        patch.setattr(convert_failure, "_PerModelCycleStates", stale)
        scheduler, orchestrator = convert_failure._registry_scheduler(
            monkeypatch,
            tmp_path,
            models=[_model("model_a", "basin_a"), model_b_row or _model("model_b", "basin_b")],
            model_states={("gfs", T1, model_id): dict(state) for model_id, state in states.items()},
            cycles={"gfs": (T1,), "IFS": (T3,)},
            backfill_enabled=True,
            lookback_hours=32,
            max_cycles_per_source=1,
        )

    def pinned(index: int):
        def provider(candidate: object, _cycle: object) -> dict[str, object] | None:
            if str(candidate.source_id).lower() != "gfs":  # type: ignore[attr-defined]
                return None
            value = evidence.get(str(candidate.model_id), (None, None))[index]  # type: ignore[attr-defined]
            return None if value is None else {**value}

        return provider

    monkeypatch.setattr(scheduler, "_strict_warm_start_for_candidate", pinned(0))
    monkeypatch.setattr(scheduler, "_successor_warm_start_state_for_candidate", pinned(1))
    return scheduler, orchestrator


def _row_scheduler(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, row: Row, *, model_b_row: Mapping[str, object] | None = None
) -> tuple[object, object]:
    return _build(
        monkeypatch,
        tmp_path,
        states={
            "model_a": convert_failure._permanent_convert_state(T1, "SLURM_JOB_FAILED"),
            "model_b": _terminal_state(row.hydro_run, row.manifest, pipeline=row.pipeline_success),
        },
        evidence={"model_a": (None, READY), "model_b": (row.strict, row.successor)},
        stale_models=("model_b",) if row.stale_token else (),
        model_b_row=model_b_row,
    )


def _selection(scheduler: object) -> tuple[object, object]:
    from services.orchestrator import scheduler_discovery

    context = scheduler._discovery_context()  # type: ignore[attr-defined]
    adapter = scheduler.adapters["gfs"]  # type: ignore[attr-defined]
    (discovery,) = adapter.discover_cycles(_dt(T1), _dt(T1))
    selection = scheduler_discovery.SchedulerSourceCycle(
        discovery=discovery, horizon=context.source_horizon_metadata(discovery, adapter)
    )
    return context, selection


def _model_named(scheduler: object, model_id: str) -> object:
    (model,) = [model for model in scheduler._discover_models()[0] if model.model_id == model_id]  # type: ignore[attr-defined]
    return model


def _discovery_side(context: object, selection: object, model: object) -> tuple[tuple[str, str | None], bool]:
    """The predicate side: the decision as discovery reads it, and what the wired callable answers."""

    candidate = context.candidate_factory(  # type: ignore[attr-defined]
        discovery=selection.discovery, model=model, horizon=selection.horizon  # type: ignore[attr-defined]
    )
    state = context.candidate_state_provider_caller(  # type: ignore[attr-defined]
        context.active_repository.candidate_state,  # type: ignore[attr-defined]
        source_id=candidate.source_id,
        cycle_time=candidate.cycle_time_utc,
        model_id=candidate.model_id,
        run_id=candidate.run_id,
        forcing_version_id=candidate.forcing_version_id,
        candidate_id=candidate.candidate_id,
        retry_limit=context.config.retry_limit,  # type: ignore[attr-defined]
        job_limit=context.config.candidate_state_job_limit,  # type: ignore[attr-defined]
        event_limit=context.config.candidate_state_event_limit,  # type: ignore[attr-defined]
    )
    decision = context.candidate_state_decider(candidate, state, event_evidence=False)  # type: ignore[attr-defined]
    wired = context.terminal_candidate_would_skip  # type: ignore[attr-defined]
    assert callable(wired)
    return (decision.action, decision.reason), bool(wired(candidate, selection, decision))


def _construction_side(construction_context: object, selection: object, model: object) -> tuple[str, str]:
    """Where ``build_candidates`` lists ``model``: the bucket and the reason (a candidate's decision reason)."""

    from services.orchestrator import scheduler_candidates

    candidates, blocked, skipped, _duplicates, _sync = scheduler_candidates.build_candidates(
        construction_context, models=[model], cycles=[selection]  # type: ignore[arg-type]
    )
    rows = [
        *(("candidates", row.to_dict()) for row in candidates),
        *(("blocked", row.to_dict()) for row in blocked),
        *(("skipped", row) for row in skipped),
    ]
    (listed,) = [(bucket, row) for bucket, row in rows if row.get("model_id") == model.model_id]  # type: ignore[attr-defined]
    bucket, row = listed
    if bucket == "candidates":
        return "retry", str((row.get("state_evidence") or {}).get("reason"))
    evidence = row.get("state_evidence") or {}
    if bucket == "blocked" and evidence.get("classifier") == "missing_upstream_artifact":
        # A forecast-restart re-route the per-model forcing witness blocked (this harness
        # publishes no forcing): the guard keeps the retry it planned.
        return "retry", str(evidence["artifact_guard"]["planned_retry_reason"])
    return bucket, str(row.get("reason"))


# ---------------------------------------------------------------------------
# 2.7 -- real passes, one per leg
# ---------------------------------------------------------------------------


def _lifted_entry(guard: int, terminal: int) -> dict[str, object]:
    return {
        "type": LIFTED_TYPE,
        "source_id": "gfs",
        "cycle_id": GFS_CYCLE_ID,
        "cycle_time_utc": T1,
        "cycle_hour": 0,
        "reason": LIFTED_REASON,
        "guard_held_model_count": guard,
        "terminal_model_count": terminal,
    }


def _calls(orchestrator: object) -> list[tuple[object, object]]:
    return [(call["source"], call["cycle_time"]) for call in orchestrator.calls]  # type: ignore[attr-defined]


def _assert_held(
    result: object, orchestrator: object, *, terminal_models: Sequence[str], reason: str = "terminal_hydro_success"
) -> None:
    evidence = result.evidence  # type: ignore[attr-defined]
    assert convert_failure._lifted(evidence) == [_lifted_entry(1, len(terminal_models))]
    assert evidence["backfill"]["global_deferral_lifted_count"] == 1
    assert convert_failure._deferred(evidence) == []
    # The other source's later cycle is selected and dispatched in this pass.
    assert _calls(orchestrator) == [("IFS", _dt(T3))]
    # The lifted cycle stays selected with its candidates listed (2.9: none of them runs).
    assert [(row["model_id"], row["reason"]) for row in evidence["blocked_candidates"]] == [("model_a", GUARD)]
    assert sorted(
        (row["model_id"], row["reason"]) for row in evidence["skipped_candidates"] if row["source_id"] == "gfs"
    ) == [(model_id, reason) for model_id in terminal_models]
    assert [row for row in evidence["candidates"] if row["source_id"] == "gfs"] == []


def _assert_not_held(result: object, orchestrator: object) -> None:
    evidence = result.evidence  # type: ignore[attr-defined]
    assert convert_failure._lifted(evidence) == []
    assert evidence["backfill"]["global_deferral_lifted_count"] == 0
    assert convert_failure._deferred(evidence) == [(IFS_LATER_CYCLE_ID, DEFERRED_GLOBAL_PRIOR)]
    assert ("IFS", _dt(T3)) not in _calls(orchestrator)
    guard_rows = [row for row in evidence["blocked_candidates"] if row["model_id"] == "model_a"]
    assert [(row["model_id"], row["reason"]) for row in guard_rows] == [("model_a", GUARD)]


@pytest.mark.parametrize("name", [name for name, row in ROWS.items() if row.level == "real_pass"])
def test_a_real_pass_lifts_the_cycle_only_when_construction_skips_the_terminal_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    row = ROWS[name]
    scheduler, orchestrator = _row_scheduler(monkeypatch, tmp_path, row)
    context, selection = _selection(scheduler)
    # Trap guards: model_b's decision is terminal success, model_a's is the guard.
    candidate = context.candidate_factory(  # type: ignore[attr-defined]
        discovery=selection.discovery, model=_model_named(scheduler, "model_b"), horizon=selection.horizon
    )
    assert candidate.model_id == "model_b"
    assert scheduler._cycle_completion_status(selection.discovery, scheduler._discover_models()[0]) == "gap"

    result = scheduler.run_once()

    if row.held:
        _assert_held(result, orchestrator, terminal_models=("model_b",), reason=row.reason)
    else:
        _assert_not_held(result, orchestrator)
        assert "model_b" not in {
            row["model_id"]
            for row in result.evidence["skipped_candidates"]
            if row["reason"] in TERMINAL_REASONS
        }


# ---------------------------------------------------------------------------
# 2.8 -- parity: the predicate side through discovery, construction through build_candidates
# ---------------------------------------------------------------------------


def _malformed_direct_grid_row() -> dict[str, object]:
    from tests.test_scheduler_backfill import _direct_grid_forcing_contract

    contract = _direct_grid_forcing_contract(applicable_source_ids=["gfs"])
    del contract["binding_checksum"]
    return _model(
        "model_b",
        "basin_b",
        resource_profile={
            "runnable": True,
            "memory_gb": 8,
            "display_capabilities": {"tiles": True},
            "canonical_grid_key": "canonical-grid-lineage",
            "direct_grid_forcing": contract,
        },
    )


PARITY_ROWS = {
    **ROWS,
    "malformed_direct_grid_contract": Row(
        HYDRO_RUN_ABSENT,
        MANIFEST_PROVING,
        None,
        READY,
        False,
        ("blocked", "direct_grid_contract_invalid"),
        level="parity",
        extra={"model_b_row": "malformed_direct_grid"},
    ),
    # The identity-mismatch gate sits on the "otherwise" leg only: it blocks the
    # no-strict skip, and never reaches a candidate that leaves at seam A.
    "no_strict_identity_mismatch": Row(
        HYDRO_RUN_ABSENT,
        MANIFEST_PROVING,
        None,
        READY,
        False,
        ("blocked", "production_identity_mismatch"),
        identity_mismatch=True,
        level="parity",
    ),
    "exit1_identity_mismatch_not_consulted": Row(
        HYDRO_RUN_ABSENT,
        MANIFEST_PROVING,
        STRICT_NOT_READY,
        READY,
        True,
        ("skipped", "terminal_hydro_success"),
        identity_mismatch=True,
        level="parity",
    ),
}


@pytest.mark.parametrize("name", list(PARITY_ROWS))
def test_parity_the_predicate_counts_a_terminal_model_iff_construction_skips_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    from services.orchestrator import scheduler_candidates

    row = PARITY_ROWS[name]
    model_b_row = _malformed_direct_grid_row() if row.extra.get("model_b_row") == "malformed_direct_grid" else None
    scheduler, _orchestrator = _row_scheduler(monkeypatch, tmp_path, row, model_b_row=model_b_row)
    if row.repair_flag:
        monkeypatch.setattr(scheduler, "config", _RepairFlagOn(scheduler.config))
    if row.identity_mismatch:
        # Where both contexts read the detector: the construction context is built from
        # this module attribute at call time, and discovery's callable builds it then.
        from services.orchestrator import scheduler as scheduler_module

        monkeypatch.setattr(
            scheduler_module,
            "_candidate_state_has_identity_mismatch",
            lambda evidence: evidence.get("decision") == "skip_terminal",
        )
    context, selection = _selection(scheduler)
    model = _model_named(scheduler, "model_b")
    if name == "malformed_direct_grid_contract":
        # Trap guard: the model is IN the cycle's scope and construction blocks it on the contract.
        assert scheduler_candidates._direct_grid_model_source_is_out_of_scope(model, selection.discovery) is False

    # Read-only backstop: asking the predicate first, repeatedly, changes neither answer.
    answers = {_discovery_side(context, selection, model) for _ in range(3)}
    assert len(answers) == 1
    ((decision, counted),) = answers
    listed = _construction_side(scheduler._candidate_construction_context(), selection, model)

    assert decision == ("skip", row.reason)
    assert listed == row.listed
    assert counted is (listed[0] == "skipped" and listed[1] in TERMINAL_REASONS)
    assert counted is row.held


@pytest.mark.parametrize("successor", [READY, NOT_READY], ids=["successor_ready", "successor_not_ready"])
def test_parity_a_terminal_completed_cycle_is_never_counted_and_construction_skips_it_under_its_own_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, successor: Mapping[str, object]
) -> None:
    """``terminal_completed_cycle`` without a run manifest: no terminal model, and neither reason-gated leg is taken.

    Same stub decision on both sides (the decider of the discovery and of the
    construction context): the skip dispatch's successor-checkpoint and
    manifest-missing legs serve only the two terminal-success reasons, so this
    skip leaves through the last leg whatever the successor says.
    """

    from services.orchestrator.scheduler_state import CandidateStateDecision

    row = replace(ROWS["exit3_no_strict"], successor=successor)
    scheduler, _orchestrator = _row_scheduler(monkeypatch, tmp_path, row)
    context, selection = _selection(scheduler)
    model = _model_named(scheduler, "model_b")

    def decider(candidate: object, state: object, **_kwargs: object) -> object:
        del candidate, state
        return CandidateStateDecision("skip", "terminal_completed_cycle", {"decision": "skip_terminal"})

    decision, counted = _discovery_side(replace(context, candidate_state_decider=decider), selection, model)
    listed = _construction_side(
        replace(scheduler._candidate_construction_context(), candidate_state_decider=decider), selection, model
    )

    assert decision == ("skip", "terminal_completed_cycle")
    assert counted is False
    assert listed == ("skipped", "terminal_completed_cycle")


# ---------------------------------------------------------------------------
# 2.6 -- a selected cycle whose models are all terminal, none guard-blocked
# ---------------------------------------------------------------------------


def test_a_selected_all_terminal_cycle_is_not_guard_held_and_holds_the_other_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Strict ready and matching, a run manifest, a ready successor and a stale journal token for both models.

    Completion scoring answers ``gap`` (the §8.7 identity check of
    ``cycle_completion_status``), so the cycle is selected; construction skips
    both models at the strict-match exit (the strict lane never consults the
    quarantine).  No model is guard-blocked: the cycle keeps the turn.
    """

    selected_a = {
        key: (value.replace("model_b", "model_a") if isinstance(value, str) else value)
        for key, value in SELECTED_STATE.items()
    }
    strict_a = {"status": "ready", "ready": True, "candidate_state": selected_a}
    hydro_a = {
        **{key: str(value).replace("model_b", "model_a") for key, value in HYDRO_RUN_ABSENT.items()},
        "init_state_id": selected_a["init_state_id"],
    }
    scheduler, orchestrator = _build(
        monkeypatch,
        tmp_path,
        states={
            "model_a": _terminal_state(hydro_a, selected_a),
            "model_b": _terminal_state(HYDRO_RUN_ID_ONLY, MANIFEST_PROVING),
        },
        evidence={"model_a": (strict_a, READY), "model_b": (STRICT_READY, READY)},
        stale_models=("model_a", "model_b"),
    )
    context, selection = _selection(scheduler)
    models = scheduler._discover_models()[0]
    assert scheduler._cycle_completion_status(selection.discovery, models, horizon=selection.horizon) == "gap"
    for model in models:
        assert _discovery_side(context, selection, model) == (("skip", "terminal_hydro_success"), True)
        assert _construction_side(scheduler._candidate_construction_context(), selection, model) == (
            "skipped",
            "terminal_hydro_success",
        )

    result = scheduler.run_once()

    assert convert_failure._lifted(result.evidence) == []
    assert result.evidence["backfill"]["global_deferral_lifted_count"] == 0
    assert convert_failure._deferred(result.evidence) == [(IFS_LATER_CYCLE_ID, DEFERRED_GLOBAL_PRIOR)]
    assert _calls(orchestrator) == []
    assert sorted((row["model_id"], row["reason"]) for row in result.evidence["skipped_candidates"]) == [
        ("model_a", "terminal_hydro_success"),
        ("model_b", "terminal_hydro_success"),
    ]


# ---------------------------------------------------------------------------
# 2.9 -- the invariant on the injected strict layout with two terminal models
# ---------------------------------------------------------------------------


def test_a_lifted_cycle_with_one_guard_and_two_terminal_models_submits_nothing_of_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``model_b`` leaves at the strict-not-ready exit, ``model_c`` at the strict-match exit; one pass."""

    from tests.test_production_scheduler import _model as model_row

    selected_c = {
        key: (value.replace("model_b", "model_c") if isinstance(value, str) else value)
        for key, value in SELECTED_STATE.items()
    }
    hydro_c = {
        **{key: str(value).replace("model_b", "model_c") for key, value in HYDRO_RUN_ABSENT.items()},
        "init_state_id": selected_c["init_state_id"],
    }
    stale = type("_Stale", (_StaleTokenStates,), {"stale_models": frozenset()})
    with monkeypatch.context() as patch:
        patch.setattr(convert_failure, "_PerModelCycleStates", stale)
        scheduler, orchestrator = convert_failure._registry_scheduler(
            monkeypatch,
            tmp_path,
            models=[model_row("model_a", "basin_a"), model_row("model_b", "basin_b"), model_row("model_c", "basin_c")],
            model_states={
                ("gfs", T1, "model_a"): convert_failure._permanent_convert_state(T1, "SLURM_JOB_FAILED"),
                ("gfs", T1, "model_b"): _terminal_state(HYDRO_RUN_ABSENT, MANIFEST_PROVING),
                ("gfs", T1, "model_c"): _terminal_state(hydro_c, selected_c),
            },
            cycles={"gfs": (T1,), "IFS": (T3,)},
            backfill_enabled=True,
            lookback_hours=32,
            max_cycles_per_source=1,
        )
    pinned = {
        "model_a": (None, READY),
        "model_b": (STRICT_NOT_READY, READY),
        "model_c": ({"status": "ready", "ready": True, "candidate_state": selected_c}, READY),
    }

    def provider(index: int):
        def read(candidate: object, _cycle: object) -> dict[str, object] | None:
            if str(candidate.source_id).lower() != "gfs":  # type: ignore[attr-defined]
                return None
            value = pinned[str(candidate.model_id)][index]  # type: ignore[attr-defined]
            return None if value is None else {**value}

        return read

    monkeypatch.setattr(scheduler, "_strict_warm_start_for_candidate", provider(0))
    monkeypatch.setattr(scheduler, "_successor_warm_start_state_for_candidate", provider(1))

    result = scheduler.run_once()

    _assert_held(result, orchestrator, terminal_models=("model_b", "model_c"))


# ---------------------------------------------------------------------------
# Review P2: an unknown dispatch route fails closed on both callers
# ---------------------------------------------------------------------------


def test_an_unknown_dispatch_route_raises_in_construction_and_never_counts_as_a_skip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from services.orchestrator import scheduler_candidates

    scheduler, _orchestrator = _row_scheduler(monkeypatch, tmp_path, ROWS["exit3_no_strict"])
    context, selection = _selection(scheduler)
    model = _model_named(scheduler, "model_b")
    # Control: the known route is a skip on both callers.
    assert _discovery_side(context, selection, model)[1] is True

    monkeypatch.setattr(scheduler_candidates, "_terminal_skip_dispatch_route", lambda *_args: ("bogus", None))

    assert _discovery_side(context, selection, model)[1] is False
    with pytest.raises(AssertionError, match="bogus"):
        scheduler_candidates.build_candidates(
            scheduler._candidate_construction_context(), models=[model], cycles=[selection]
        )


# ---------------------------------------------------------------------------
# Review round 1: model order, and one evaluation per lifted cycle
# ---------------------------------------------------------------------------


def test_a_real_pass_lifts_the_cycle_when_the_terminal_model_is_read_before_the_guard_blocked_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``model_0`` (terminal, no-strict exit) is read before ``model_a`` (guard-blocked).

    The in-scope models are read in model-id order, so the terminal model is
    named to sort first.  The mirror of production's "override cohort failed,
    shared cohort finished": the terminal model is read first and still counts.
    """

    from services.orchestrator import scheduler_discovery

    with monkeypatch.context() as patch:
        patch.setattr(convert_failure, "_PerModelCycleStates", _StaleTokenStates)
        scheduler, orchestrator = convert_failure._registry_scheduler(
            monkeypatch,
            tmp_path,
            models=[_model("model_0", "basin_0"), _model("model_a", "basin_a")],
            model_states={
                ("gfs", T1, "model_a"): convert_failure._permanent_convert_state(T1, "SLURM_JOB_FAILED"),
                ("gfs", T1, "model_0"): _terminal_state(
                    {key: str(value).replace("model_b", "model_0") for key, value in HYDRO_RUN_ABSENT.items()},
                    MANIFEST_PROVING,
                ),
            },
            cycles={"gfs": (T1,), "IFS": (T3,)},
            backfill_enabled=True,
            lookback_hours=32,
            max_cycles_per_source=1,
        )
    pinned = {"model_a": (None, READY), "model_0": (None, READY)}

    def provider(index: int):
        def read(candidate: object, _cycle: object) -> dict[str, object] | None:
            if str(candidate.source_id).lower() != "gfs":  # type: ignore[attr-defined]
                return None
            value = pinned[str(candidate.model_id)][index]  # type: ignore[attr-defined]
            return None if value is None else {**value}

        return read

    monkeypatch.setattr(scheduler, "_strict_warm_start_for_candidate", provider(0))
    monkeypatch.setattr(scheduler, "_successor_warm_start_state_for_candidate", provider(1))
    context, selection = _selection(scheduler)
    models = scheduler._discover_models()[0]
    # Trap guard: the predicate reads the terminal model first.
    scoped = scheduler_discovery._models_in_completion_scope(context, selection.discovery, models)
    assert [model.model_id for model in scoped] == ["model_0", "model_a"]

    result = scheduler.run_once()

    _assert_held(result, orchestrator, terminal_models=("model_0",))


def test_a_lifting_pass_evaluates_each_cycle_once_and_reads_each_model_state_once_for_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The lifted entry's counts come from the walk's own evaluation: no second evaluation per lifted cycle.

    Records every call of ``_cycle_guard_hold_counts`` in the pass and the state
    reads answered inside those calls (a call the provider caller retries with
    fewer keyword arguments after a ``TypeError`` is not an answered read).
    """

    from services.orchestrator import scheduler_discovery

    scheduler, orchestrator = _row_scheduler(monkeypatch, tmp_path, ROWS["exit3_no_strict"])
    evaluated: list[str] = []
    reads_inside: list[str] = []
    inside = [False]
    repository = scheduler.active_repository
    original_state = repository.candidate_state

    def counting_state(**kwargs: object) -> object:
        answer = original_state(**kwargs)
        if inside[0]:
            reads_inside.append(str(kwargs["model_id"]))
        return answer

    monkeypatch.setattr(repository, "candidate_state", counting_state)
    original = scheduler_discovery._cycle_guard_hold_counts

    def recording(context: object, source_cycle: object, models: object) -> object:
        evaluated.append(source_cycle.discovery.cycle_id)  # type: ignore[attr-defined]
        inside[0] = True
        try:
            return original(context, source_cycle, models)  # type: ignore[arg-type]
        finally:
            inside[0] = False

    monkeypatch.setattr(scheduler_discovery, "_cycle_guard_hold_counts", recording)

    result = scheduler.run_once()

    _assert_held(result, orchestrator, terminal_models=("model_b",))
    assert evaluated == [GFS_CYCLE_ID]
    assert sorted(reads_inside) == ["model_a", "model_b"]
