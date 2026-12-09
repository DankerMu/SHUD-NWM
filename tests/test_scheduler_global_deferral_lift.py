"""A cycle held only by the permanent-failure guard no longer holds the other sources (#3595).

Function level: the cross-source walk of the backfill leg
(``scheduler_discovery._backfill_global_turn``) and the guard-held predicate
(``scheduler_discovery._cycle_is_guard_held``).  The pass-level scenarios live in
``tests/test_scheduler_permanent_convert_failure.py`` next to the wedge they change.

Every ``services.*`` / ``tests.*`` import is function-local, as in
``tests/test_scheduler_evidence_decidability.py``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

GUARD = ("blocked", "permanent_failure_guard")
CYCLE = "2026-05-21T06:00:00Z"
MODELS = ("model_0", "model_1", "model_2")


# ---------------------------------------------------------------------------
# 2.1 -- the walk
# ---------------------------------------------------------------------------


def _at(hour: int) -> datetime:
    return datetime(2026, 5, 21, tzinfo=UTC) + timedelta(hours=hour)


def _selection(source_id: str, hour: int) -> object:
    from packages.common.contracts.time_normalization import cycle_id_for
    from services.orchestrator.scheduler_discovery import SchedulerSourceCycle
    from workers.data_adapters.base import CycleDiscovery

    cycle_time = _at(hour)
    return SchedulerSourceCycle(
        discovery=CycleDiscovery(
            cycle_id=cycle_id_for(source_id, cycle_time),
            source_id=source_id,
            cycle_time=cycle_time,
            cycle_hour=cycle_time.hour,
            available=True,
            status="discovered",
        ),
        horizon={},
    )


def _key(item: object) -> tuple[str, int]:
    discovery = item.discovery  # type: ignore[attr-defined]
    return discovery.source_id, int((discovery.cycle_time - _at(0)).total_seconds() // 3600)


def _walk(
    selections: Sequence[object], guard_held: set[tuple[str, int]]
) -> tuple[list[tuple[str, int]], list[tuple[str, int]], list[tuple[str, int]], list[tuple[str, int]]]:
    """Run the walk with a recording predicate; returns kept, deferred, lifted and the evaluated keys."""

    from services.orchestrator import scheduler_discovery

    evaluated: list[tuple[str, int]] = []

    def predicate(item: object) -> bool:
        evaluated.append(_key(item))
        return _key(item) in guard_held

    kept, deferred, lifted = scheduler_discovery._backfill_global_turn(selections, predicate)
    return [_key(i) for i in kept], [_key(i) for i in deferred], [_key(i) for i in lifted], evaluated


def test_one_selected_cycle_time_never_evaluates_the_predicate() -> None:
    from services.orchestrator import scheduler_discovery

    def predicate(_item: object) -> bool:
        raise AssertionError("the newest selected cycle time must not be evaluated")

    selections = [_selection("gfs", 6), _selection("IFS", 6)]
    kept, deferred, lifted = scheduler_discovery._backfill_global_turn(selections, predicate)

    assert (kept, deferred, lifted) == (selections, [], [])
    assert scheduler_discovery._backfill_global_turn([], predicate) == ([], [], [])


def test_two_times_the_earlier_guard_held_passes_the_turn_on() -> None:
    kept, deferred, lifted, evaluated = _walk([_selection("gfs", 0), _selection("IFS", 12)], {("gfs", 0)})

    assert (kept, deferred, lifted) == ([("gfs", 0), ("IFS", 12)], [], [("gfs", 0)])
    assert evaluated == [("gfs", 0)]


def test_two_times_the_earlier_not_guard_held_is_the_anchor() -> None:
    kept, deferred, lifted, evaluated = _walk([_selection("gfs", 0), _selection("IFS", 12)], set())

    assert (kept, deferred, lifted) == ([("gfs", 0)], [("IFS", 12)], [])
    assert evaluated == [("gfs", 0)]


def test_same_time_one_guard_held_one_not_is_the_anchor_and_lifts_nothing() -> None:
    selections = [_selection("gfs", 0), _selection("IFS", 0), _selection("ERA5", 12)]

    kept, deferred, lifted, evaluated = _walk(selections, {("gfs", 0)})

    assert (kept, deferred, lifted) == ([("gfs", 0), ("IFS", 0)], [("ERA5", 12)], [])
    # Evaluation stops at the first selection of the group that is not guard-held.
    assert evaluated == [("gfs", 0), ("IFS", 0)]


def test_consecutive_guard_held_times_each_pass_the_turn_on() -> None:
    selections = [_selection("gfs", 0), _selection("IFS", 6), _selection("ERA5", 12)]

    kept, deferred, lifted, evaluated = _walk(selections, {("gfs", 0), ("IFS", 6)})

    assert (kept, deferred, lifted) == ([("gfs", 0), ("IFS", 6), ("ERA5", 12)], [], [("gfs", 0), ("IFS", 6)])
    assert evaluated == [("gfs", 0), ("IFS", 6)]


def test_two_sources_at_one_time_both_guard_held_are_both_lifted() -> None:
    selections = [_selection("gfs", 0), _selection("IFS", 0), _selection("ERA5", 12)]

    kept, deferred, lifted, _evaluated = _walk(selections, {("gfs", 0), ("IFS", 0)})

    assert (kept, deferred, lifted) == (
        [("gfs", 0), ("IFS", 0), ("ERA5", 12)],
        [],
        [("gfs", 0), ("IFS", 0)],
    )
    assert len(lifted) == 2


def test_a_guard_held_cycle_later_than_the_anchor_is_deferred_and_never_evaluated() -> None:
    selections = [_selection("gfs", 0), _selection("IFS", 6), _selection("ERA5", 12)]

    kept, deferred, lifted, evaluated = _walk(selections, {("IFS", 6)})

    assert (kept, deferred, lifted) == ([("gfs", 0)], [("IFS", 6), ("ERA5", 12)], [])
    assert evaluated == [("gfs", 0)]


def test_the_returned_lists_keep_the_order_discovery_sorted_them_in() -> None:
    # discover_cycles sorts by (cycle_time, configured source order, cycle_hour).
    selections = [
        _selection("gfs", 0),
        _selection("IFS", 0),
        _selection("gfs", 6),
        _selection("IFS", 6),
        _selection("gfs", 12),
        _selection("IFS", 12),
    ]
    guard_held = {("gfs", 0), ("IFS", 0)}

    kept, deferred, lifted, _evaluated = _walk(selections, guard_held)

    assert kept == [("gfs", 0), ("IFS", 0), ("gfs", 6), ("IFS", 6)]
    assert deferred == [("gfs", 12), ("IFS", 12)]
    assert lifted == [("gfs", 0), ("IFS", 0)]


# ---------------------------------------------------------------------------
# 2.2 -- the predicate, real candidate factory / provider caller / decider
# ---------------------------------------------------------------------------


StateBuilder = Callable[[str], dict[str, object] | None]


def _convert_row_state(
    model_id: str, *, status: str, error_code: str | None, retry_count: int = 0
) -> dict[str, object]:
    """A single-member convert cohort's row for ``model_id`` (``tests.test_scheduler_permanent_convert_failure``)."""

    from tests.test_production_scheduler import _dt, _raw_ready_state

    run_id = f"cycle_gfs_2026052106_convert_{model_id}"
    return {
        **_raw_ready_state(_dt(CYCLE)),
        "pipeline_status": status,
        "failed_stage": "convert",
        "error_code": error_code,
        "retry_count": retry_count,
        "retry_limit": 3,
        "pipeline_jobs": [
            {
                "job_id": f"job_{run_id}_convert",
                "run_id": run_id,
                "cycle_id": "gfs_2026052106",
                "model_id": model_id,
                "job_type": "convert_canonical",
                "stage": "convert",
                "status": status,
                "retry_count": retry_count,
                "error_code": error_code,
                "updated_at": "2026-05-21T06:20:00Z",
            }
        ],
    }


def _guard(model_id: str) -> dict[str, object]:
    return _convert_row_state(model_id, status="permanently_failed", error_code="SLURM_JOB_FAILED")


def _guard_transient(model_id: str) -> dict[str, object]:
    # A transient failure that used up its retries: the retry service marks it permanently_failed.
    return _convert_row_state(model_id, status="permanently_failed", error_code="NODE_FAILURE", retry_count=3)


def _failed_at_the_retry_limit(model_id: str) -> dict[str, object]:
    return _convert_row_state(model_id, status="failed", error_code="NODE_FAILURE", retry_count=3)


def _retry(model_id: str) -> dict[str, object]:
    return _convert_row_state(model_id, status="failed", error_code="NODE_FAILURE", retry_count=0)


def _policy_blocked(model_id: str) -> dict[str, object]:
    return _convert_row_state(model_id, status="failed", error_code="POLICY_BLOCKED", retry_count=0)


def _cancelled(model_id: str) -> dict[str, object]:
    return _convert_row_state(model_id, status="cancelled", error_code=None)


def _manual_retry_requested(model_id: str) -> dict[str, object]:
    state = _guard(model_id)
    (job,) = state["pipeline_jobs"]  # type: ignore[misc]
    state["pipeline_events"] = [
        {
            "event_id": 9,
            "event_type": "retry",
            "run_id": job["run_id"],
            "model_id": model_id,
            "source": "gfs",
            "cycle_time": CYCLE,
            "entity_id": f"{job['job_id']}_retry_1",
            "created_at": "2026-05-21T06:30:00Z",
            "details": {
                "trigger": "manual",
                "manual_retry_marker": True,
                "retry_count": 1,
                "previous_job_id": job["job_id"],
                "prior_failure_reason": "SLURM_JOB_FAILED",
            },
        }
    ]
    return state


def _unprovable(_model_id: str) -> dict[str, object]:
    # The permanently failed ``incomplete`` cohort row (tests/test_candidate_state_event_evidence_parity.py).
    return {
        "pipeline_jobs": [
            {
                "job_id": "job_cycle_gfs_2026052106_convert_cohort_0123456789ab_convert",
                "run_id": "cycle_gfs_2026052106_convert_cohort_0123456789ab",
                "stage": "convert",
                "model_id": None,
                "status": "permanently_failed",
                "error_code": "SLURM_JOB_FAILED",
                "cohort_membership": "incomplete",
            }
        ],
    }


def _terminal(model_id: str) -> dict[str, object]:
    # ``terminal_hydro_success`` (tests/test_candidate_state_event_evidence_parity.py).
    run_id = f"fcst_gfs_2026052106_{model_id}"
    return {
        "hydro_status": "published",
        "hydro_run": {
            "run_id": run_id,
            "status": "published",
            "output_uri": f"s3://nhms/runs/{run_id}/output/",
            "updated_at": "2026-05-21T07:00:00Z",
        },
        "run_manifest_initial_state": {
            "quality": "fresh",
            "state_id": f"state_gfs_{model_id}_2026052106_gfs_2026052100_f006",
        },
    }


def _no_decision(_model_id: str) -> dict[str, object]:
    from tests.test_production_scheduler import _dt, _raw_ready_state

    return _raw_ready_state(_dt(CYCLE))


class _PerModelStates:
    """A model-aware ``candidate_state`` read: one state builder per ``model_id``; records the models read."""

    def __init__(self, builders: Mapping[str, StateBuilder]) -> None:
        self.builders = dict(builders)
        self.queries: list[str] = []

    def candidate_state(
        self,
        *,
        source_id: str,
        cycle_time: datetime,
        model_id: str,
        run_id: str,
        forcing_version_id: str,
        candidate_id: str,
    ) -> dict[str, object] | None:
        del source_id, cycle_time
        self.queries.append(model_id)
        state = self.builders[model_id](model_id)
        if state is None:
            return None
        return {**state, "run_id": run_id, "forcing_version_id": forcing_version_id, "candidate_id": candidate_id}


def _harness(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    repository: object | None,
    model_ids: Sequence[str] = MODELS,
) -> tuple[object, object, tuple[object, ...]]:
    """The production discovery context over ``repository``; returns it, the gfs 06Z selection and the models."""

    from services.orchestrator import scheduler as scheduler_module
    from services.orchestrator.scheduler_discovery import SchedulerSourceCycle
    from tests.test_production_scheduler import FakeAdapter, FakeRegistry, _db_free_pass_config, _dt, _model

    adapter = FakeAdapter("gfs", [(CYCLE, True)])
    scheduler = scheduler_module.ProductionScheduler(
        _db_free_pass_config(monkeypatch, tmp_path, now=_dt("2026-05-21T12:00:00Z"), sources=("gfs",)),
        registry=FakeRegistry([_model(model_id, model_id.replace("model", "basin")) for model_id in model_ids]),
        adapters={"gfs": adapter},
        active_repository=repository,
    )
    models = tuple(scheduler._discover_models()[0])
    assert [model.model_id for model in models] == list(model_ids)
    (discovery,) = adapter.discover_cycles(_dt(CYCLE), _dt(CYCLE))
    horizon = scheduler_module._source_horizon_metadata(discovery, adapter)
    selection = SchedulerSourceCycle(discovery=discovery, horizon=horizon)
    return scheduler._discovery_context(), selection, models


def _decisions(context: object, selection: object, models: Sequence[object]) -> list[tuple[str, str | None] | None]:
    """Each model's state decision as rule 1 computes it (provider caller + decider, ``event_evidence=False``)."""

    out: list[tuple[str, str | None] | None] = []
    provider = context.active_repository.candidate_state  # type: ignore[attr-defined]
    for model in models:
        candidate = context.candidate_factory(  # type: ignore[attr-defined]
            discovery=selection.discovery, model=model, horizon=selection.horizon  # type: ignore[attr-defined]
        )
        state = context.candidate_state_provider_caller(  # type: ignore[attr-defined]
            provider,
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
        out.append(None if decision is None else (decision.action, decision.reason))
    return out


def _guard_held(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, builders: Sequence[StateBuilder]
) -> tuple[bool, list[tuple[str, str | None] | None], list[str]]:
    """The predicate over three models with ``builders``; returns it, the decisions and the models it read."""

    from services.orchestrator import scheduler_discovery

    repository = _PerModelStates(dict(zip(MODELS, builders, strict=True)))
    context, selection, models = _harness(monkeypatch, tmp_path, repository)
    decisions = _decisions(context, selection, models)
    repository.queries.clear()
    held = scheduler_discovery._cycle_is_guard_held(context, selection, models)
    return held, decisions, list(repository.queries)


@pytest.mark.parametrize("guard", [_guard, _guard_transient], ids=["SLURM_JOB_FAILED", "NODE_FAILURE_permanent"])
def test_every_model_guard_blocked_is_guard_held(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, guard: StateBuilder
) -> None:
    held, decisions, read = _guard_held(monkeypatch, tmp_path, [guard, guard, guard])

    assert decisions == [GUARD] * 3
    assert held is True
    assert read == list(MODELS)


@pytest.mark.parametrize(
    ("other", "decision"),
    [
        pytest.param(_no_decision, None, id="no_decision"),
        pytest.param(_retry, ("retry", "retry_failed_candidate"), id="retry"),
        pytest.param(_manual_retry_requested, ("retry", "manual_retry_requested"), id="manual_retry_requested"),
        pytest.param(_failed_at_the_retry_limit, ("blocked", "retry_limit_exhausted"), id="retry_limit_exhausted"),
        pytest.param(_policy_blocked, ("blocked", "policy_blocked"), id="policy_blocked"),
        pytest.param(_cancelled, ("blocked", "manual_retry_required_after_cancelled"), id="cancelled"),
        pytest.param(_unprovable, ("blocked", "cohort_membership_unprovable"), id="unprovable_membership"),
    ],
)
def test_one_model_with_another_decision_is_not_guard_held_and_the_models_after_it_are_not_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    other: StateBuilder,
    decision: tuple[str, str] | None,
) -> None:
    held, decisions, read = _guard_held(monkeypatch, tmp_path, [_guard, other, _guard])

    assert decisions == [GUARD, decision, GUARD]
    assert held is False
    assert read == ["model_0", "model_1"]


# ---------------------------------------------------------------------------
# #3610 -- terminal models that candidate construction skips
# ---------------------------------------------------------------------------
#
# ``_harness``'s pass config wires no strict warm start and no successor
# evidence, so a ``_terminal`` model (a published hydro run with a run
# manifest) leaves construction through the no-strict skip exit.


def _hold(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    builders: Sequence[StateBuilder],
    *,
    adjust: Callable[[object], object] = lambda context: context,
) -> tuple[tuple[int, int] | None, bool, list[str]]:
    """The single evaluation over ``len(builders)`` models: its counts, the boolean predicate, the models read."""

    from services.orchestrator import scheduler_discovery

    model_ids = tuple(f"model_{index}" for index in range(len(builders)))
    repository = _PerModelStates(dict(zip(model_ids, builders, strict=True)))
    context, selection, models = _harness(monkeypatch, tmp_path, repository, model_ids)
    context = adjust(context)
    counts = scheduler_discovery._cycle_guard_hold_counts(context, selection, models)
    read = list(repository.queries)
    held = scheduler_discovery._cycle_is_guard_held(context, selection, models)
    return counts, held, read


def test_a_guard_blocked_model_beside_a_terminal_model_construction_skips_is_guard_held(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """2.4: the ``terminal_success`` row, paired with a guard-blocked model: held, counts (guard 1, terminal 1)."""

    counts, held, read = _hold(monkeypatch, tmp_path, [_guard, _terminal])

    assert (counts, held) == ((1, 1), True)
    assert read == ["model_0", "model_1"]


@pytest.mark.parametrize(
    ("order", "expected"),
    [
        pytest.param((_terminal, _guard), (1, 1), id="terminal_then_guard"),
        pytest.param((_terminal, _guard, _terminal), (1, 2), id="terminal_guard_terminal"),
    ],
)
def test_a_terminal_model_ahead_of_the_guard_blocked_model_counts_too(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    order: tuple[StateBuilder, ...],
    expected: tuple[int, int],
) -> None:
    """Model order does not matter: a terminal model read before any guard-blocked one still counts.

    The mirror of production's "override cohort failed, shared cohort finished".
    """

    counts, held, read = _hold(monkeypatch, tmp_path, list(order))

    assert (counts, held) == (expected, True)
    assert read == [f"model_{index}" for index in range(len(order))]


def test_a_terminal_model_alone_is_not_guard_held(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """2.4: no guard-blocked model -> not held, although construction skips the terminal model."""

    counts, held, _read = _hold(monkeypatch, tmp_path, [_terminal])

    assert (counts, held) == (None, False)


def _decided(model_id: str, action: str, reason: str) -> Callable[[object], object]:
    """Replace the discovery context's decider for ``model_id`` with a fixed decision (in-flight and similar)."""

    from services.orchestrator.scheduler_state import CandidateStateDecision

    def adjust(context: object) -> object:
        base = context.candidate_state_decider  # type: ignore[attr-defined]

        def decider(candidate: object, state: object, **kwargs: object) -> object:
            if candidate.model_id == model_id:  # type: ignore[attr-defined]
                return CandidateStateDecision(action, reason, {"decision": "stub"})
            return base(candidate, state, **kwargs)

        return replace(context, candidate_state_decider=decider)

    return adjust


@pytest.mark.parametrize(
    ("other", "adjust"),
    [
        pytest.param(_no_decision, None, id="no_decision"),
        pytest.param(_retry, None, id="retry"),
        pytest.param(_manual_retry_requested, None, id="manual_retry_requested"),
        pytest.param(_terminal, _decided("model_1", "skip", "active_slurm_job"), id="active_slurm_job"),
        pytest.param(
            _terminal, _decided("model_1", "skip", "active_duplicate_pipeline"), id="active_duplicate_pipeline"
        ),
        pytest.param(_cancelled, None, id="cancelled"),
        pytest.param(_failed_at_the_retry_limit, None, id="retry_limit_exhausted"),
        pytest.param(_policy_blocked, None, id="policy_blocked"),
        pytest.param(_unprovable, None, id="unprovable_membership"),
        pytest.param(_terminal, _decided("model_1", "skip", "terminal_completed_cycle"), id="terminal_completed_cycle"),
    ],
)
def test_any_other_decision_beside_a_terminal_and_a_guard_blocked_model_is_not_guard_held(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    other: StateBuilder,
    adjust: Callable[[object], object] | None,
) -> None:
    """2.4: guard-blocked, then the other decision, then a terminal model: not held; the walk stops at the other."""

    counts, held, read = _hold(
        monkeypatch, tmp_path, [_guard, other, _terminal], adjust=adjust or (lambda context: context)
    )

    assert (counts, held) == (None, False)
    assert read == ["model_0", "model_1"]


def test_without_the_construction_callable_a_terminal_model_does_not_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """2.5: the callable not wired -> #3595's predicate (every model guard-blocked)."""

    unwired = lambda context: replace(context, terminal_candidate_would_skip=None)  # noqa: E731

    assert _hold(monkeypatch, tmp_path, [_guard, _terminal], adjust=unwired)[:2] == (None, False)
    assert _hold(monkeypatch, tmp_path / "all_guard", [_guard, _guard], adjust=unwired)[:2] == ((2, 0), True)


def test_a_selected_all_terminal_cycle_is_not_guard_held_and_the_later_cycle_is_deferred(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """2.6, predicate level: every in-scope model a terminal model construction skips, none guard-blocked."""

    from services.orchestrator import scheduler_discovery

    repository = _PerModelStates(dict.fromkeys(MODELS, _terminal))
    context, selection, models = _harness(monkeypatch, tmp_path, repository)
    later = _selection("IFS", 30)
    wired = context.terminal_candidate_would_skip  # type: ignore[attr-defined]
    for model in models:
        candidate = context.candidate_factory(  # type: ignore[attr-defined]
            discovery=selection.discovery, model=model, horizon=selection.horizon  # type: ignore[attr-defined]
        )
        decision = context.candidate_state_decider(  # type: ignore[attr-defined]
            candidate, repository.candidate_state(
                source_id="gfs",
                cycle_time=candidate.cycle_time_utc,
                model_id=candidate.model_id,
                run_id=candidate.run_id,
                forcing_version_id=candidate.forcing_version_id,
                candidate_id=candidate.candidate_id,
            ), event_evidence=False
        )
        assert wired(candidate, selection, decision) is True

    kept, deferred, lifted = scheduler_discovery._backfill_global_turn(
        [selection, later], lambda item: scheduler_discovery._cycle_is_guard_held(context, item, models)
    )

    assert (kept, deferred, lifted) == ([selection], [later], [])


def test_an_empty_completion_scope_is_not_guard_held(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from services.orchestrator import scheduler_discovery

    repository = _PerModelStates(dict.fromkeys(MODELS, _guard))
    context, selection, models = _harness(monkeypatch, tmp_path, repository)

    assert scheduler_discovery._cycle_is_guard_held(context, selection, ()) is False
    # Every model scoped out by the source-scope filter: the scope is empty too.
    scoped_out = replace(context, model_source_is_out_of_scope=lambda _model, _discovery: True)
    assert scheduler_discovery._cycle_is_guard_held(scoped_out, selection, models) is False
    assert repository.queries == []
    # Control: the same context with the scope intact is guard-held.
    assert scheduler_discovery._cycle_is_guard_held(context, selection, models) is True


def test_no_state_provider_is_not_guard_held(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from services.orchestrator import scheduler_discovery

    context, selection, models = _harness(monkeypatch, tmp_path, None)
    assert scheduler_discovery._cycle_is_guard_held(context, selection, models) is False

    class _NoStateRead:
        def has_completed_pipeline(self, **_kwargs: object) -> bool:
            return False

    context, selection, models = _harness(monkeypatch, tmp_path / "no_read", _NoStateRead())
    assert scheduler_discovery._cycle_is_guard_held(context, selection, models) is False


# ---------------------------------------------------------------------------
# 2.10 -- cost: 132 in-scope models, real journal rows
# ---------------------------------------------------------------------------


def test_cost_of_one_evaluation_over_132_guard_blocked_models_on_the_real_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One provider call per in-scope model when every model is guard-blocked; one when the first is not.

    The journal is the real one a 132-member shared cohort wrote after its convert
    failed (``test_c19``'s setup).  The wall time is printed, not asserted.
    """

    from services.orchestrator import scheduler_discovery
    from tests import test_scheduler_permanent_convert_failure as convert_failure
    from tests.test_production_scheduler import _model

    chain = convert_failure._Chain(
        tmp_path,
        monkeypatch,
        members=convert_failure.SIZE_MEMBERS,
        cycles=(convert_failure.CHAIN_FAILED_CYCLE,),
        runtime=convert_failure._failing_convert(),
    )
    runs = [chain.run(convert_failure._at(5 * index)) for index in range(2)]
    assert [submitted for _result, submitted in runs] == [1, 0]
    assert len(runs[-1][0].evidence["blocked_candidates"]) == convert_failure.SIZE_MEMBERS

    scheduler = chain.scheduler
    models = tuple(scheduler._discover_models()[0])
    assert len(models) == convert_failure.SIZE_MEMBERS
    cycles, _evidence = scheduler._discover_cycles(convert_failure._at(5), models=models)
    (selection,) = cycles
    base = scheduler._discovery_context()
    calls: list[str] = []

    def counting_caller(provider: object, **kwargs: object) -> object:
        calls.append(str(kwargs["model_id"]))
        return base.candidate_state_provider_caller(provider, **kwargs)

    context = replace(base, candidate_state_provider_caller=counting_caller)
    started = time.perf_counter()
    held = scheduler_discovery._cycle_is_guard_held(context, selection, models)
    elapsed = time.perf_counter() - started

    assert held is True
    assert len(calls) == convert_failure.SIZE_MEMBERS
    print(f"\n#3595 cost: models={len(models)} provider_calls={len(calls)} wall={elapsed * 1000:.1f} ms")

    # A model added after the failure is no member of the failed cohort: its
    # decision is not the guard, and it is the first model in scope.
    added = _first_model_not_in_the_cohort(scheduler, _model)
    assert _decisions(base, selection, (added,)) != [GUARD]
    calls.clear()
    started = time.perf_counter()
    held = scheduler_discovery._cycle_is_guard_held(context, selection, (added, *models))
    elapsed = time.perf_counter() - started

    assert held is False
    assert calls == [added.model_id]
    print(f"#3595 cost: first model not guard-blocked provider_calls={len(calls)} wall={elapsed * 1000:.1f} ms")


def test_cost_of_one_evaluation_over_131_terminal_models_and_one_guard_blocked_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """2.11: a terminal model costs the strict and successor reads construction makes for it.

    132 in-scope models, the first guard-blocked, 131 terminal (``_harness``'s
    pass config: both providers are the scheduler's own, reached through the
    wired callable).  Then the first model disqualifying: one state read, no
    strict or successor read.  Wall times are printed, not asserted.
    """

    from services.orchestrator import scheduler as scheduler_module
    from services.orchestrator import scheduler_discovery
    from services.orchestrator.scheduler_discovery import SchedulerSourceCycle
    from tests.test_production_scheduler import FakeAdapter, FakeRegistry, _db_free_pass_config, _dt, _model

    model_ids = [f"model_{index:03d}" for index in range(132)]
    builders: dict[str, StateBuilder] = {model_id: _terminal for model_id in model_ids}
    builders[model_ids[0]] = _guard
    repository = _PerModelStates(builders)
    adapter = FakeAdapter("gfs", [(CYCLE, True)])
    scheduler = scheduler_module.ProductionScheduler(
        _db_free_pass_config(monkeypatch, tmp_path, now=_dt("2026-05-21T12:00:00Z"), sources=("gfs",)),
        registry=FakeRegistry([_model(model_id, model_id.replace("model", "basin")) for model_id in model_ids]),
        adapters={"gfs": adapter},
        active_repository=repository,
    )
    reads: dict[str, int] = {"strict": 0, "successor": 0}
    for name, attribute in (
        ("strict", "_strict_warm_start_for_candidate"),
        ("successor", "_successor_warm_start_state_for_candidate"),
    ):
        original = getattr(scheduler, attribute)

        def counting(candidate: object, cycle: object, *, _name: str = name, _original: object = original) -> object:
            reads[_name] += 1
            return _original(candidate, cycle)  # type: ignore[operator]

        monkeypatch.setattr(scheduler, attribute, counting)
    models = tuple(scheduler._discover_models()[0])
    assert len(models) == 132
    (discovery,) = adapter.discover_cycles(_dt(CYCLE), _dt(CYCLE))
    horizon = scheduler_module._source_horizon_metadata(discovery, adapter)
    selection = SchedulerSourceCycle(discovery=discovery, horizon=horizon)
    context = scheduler._discovery_context()

    started = time.perf_counter()
    counts = scheduler_discovery._cycle_guard_hold_counts(context, selection, models)
    elapsed = time.perf_counter() - started

    assert counts == (1, 131)
    assert (len(repository.queries), reads) == (132, {"strict": 131, "successor": 131})
    print(f"\n#3610 cost: models=132 state={len(repository.queries)} reads={reads} wall={elapsed * 1000:.1f} ms")

    repository.queries.clear()
    reads.update(strict=0, successor=0)
    repository.builders[model_ids[0]] = _retry
    started = time.perf_counter()
    counts = scheduler_discovery._cycle_guard_hold_counts(context, selection, models)
    elapsed = time.perf_counter() - started

    assert counts is None
    assert (repository.queries, reads) == ([model_ids[0]], {"strict": 0, "successor": 0})
    print(f"#3610 cost: first model disqualifying state=1 reads={reads} wall={elapsed * 1000:.1f} ms")


def _first_model_not_in_the_cohort(scheduler: object, model_row: Callable[..., object]) -> object:
    """A registered model outside the failed cohort, through the same registry path the pass uses."""

    from tests.test_production_scheduler import FakeRegistry

    original = scheduler.registry  # type: ignore[attr-defined]
    try:
        scheduler.registry = FakeRegistry([model_row("model_new", "basin_new")])  # type: ignore[attr-defined]
        (added,) = scheduler._discover_models()[0]  # type: ignore[attr-defined]
    finally:
        scheduler.registry = original  # type: ignore[attr-defined]
    return added
