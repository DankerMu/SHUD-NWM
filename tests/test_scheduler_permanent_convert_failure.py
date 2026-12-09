"""What the scheduler and the stall probe do after a permanently failed convert (issue #3574).

Slice 1 (#3594) pinned the behaviour as found; step 1 of the owner's decision
(``openspec/changes/attribute-cohort-convert-failure-to-members``) changed it, and
the pins that described what it removed were flipped here, not deleted.
The question of #3574: a cycle's canonical convert fails deterministically (the
Slurm job fails, the row ends ``permanently_failed`` with ``SLURM_JOB_FAILED`` or
``CONVERT_FAILED``).  What do later scheduler passes do with that cycle, what
happens to later cycles of the same source and of the other source, and does an
existing alert lane tell the operator?

Two kinds of state reach the scheduler here:

* ``test_a1``-``test_a6`` inject the candidate state through a fake repository, in
  the shape the real file journal projects for a SINGLE-MEMBER convert cohort
  (the convert row names its ``model_id``).  ``test_a7_*single_member*`` shows that
  this is what the real journal writes for one model, and that it blocks as
  ``permanent_failure_guard``.
* ``test_a7_*`` and the ``c``-series drive the real chain end to end --
  ``ProductionScheduler.run_once`` -> the real ``ForecastOrchestrator`` -> the real
  ``FileOrchestrationJournalRepository`` -> ``run_once`` again -- with only Slurm
  faked.  Which convert row a candidate gets depends on its execution cohort:

  - A cohort of more than one model writes ONE model-less convert row
    (``chain_runtime_utils._cycle_pipeline_job_model_id``, a rule older than
    #2543) that records its ``cohort_members`` (#2546); the journal projects it
    ``cohort_membership=member`` for each member.  Since #3574 step 1 ``convert``
    is in ``COHORT_MEMBER_ATTRIBUTED_STAGES`` (``scheduler_state_types.py``), so
    that row is each member's own on both sides: a permanently failed row blocks
    every member by ``permanent_failure_guard``, exactly as a one-model cohort's
    row does.  Before, it was ``legacy_non_authoritative`` for every member, the
    state decision was ``None``, and each pass re-dispatched the members at
    ``convert`` with nothing reaching Slurm.
  - #2543 split each cohort by the Slurm gateway's resource-profile override
    keys (active only with the ``slurm`` gateway backend): every override model
    runs as its own one-model cohort, whose convert row names its model, and that
    candidate is blocked as ``permanent_failure_guard`` -- unchanged by step 1
    (``test_a7_real_chain_override_model_*``).  Production lists override models.

  A blocked candidate's evidence names the failed row (``pipeline_job_id``) and,
  for a ``cycle_<source>_<stamp>_...`` run, the run id the manual-retry tool takes
  (``cohort_run_id``).

The ``b``-series pins the observation side: the real no-progress tracker update
(``scheduler_no_progress.observe_pass``, reached through its single call site in
``run_once``) and the real stall probe (``scripts/node22_scheduler_stall_health.py``)
run over the evidence root the real passes wrote.
"""

from __future__ import annotations

import contextlib
import copy
import json
import shutil
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from packages.common.contracts.time_normalization import cycle_id_for, format_cycle_time
from scripts import node22_manual_retry_failed_runs as manual_retry_tool
from scripts import node22_scheduler_stall_health as probe
from services.orchestrator import (
    file_journal_candidates,
    scheduler_generation_gate,
    scheduler_no_progress,
    scheduler_runtime,
    scheduler_state_types,
)
from services.orchestrator import scheduler as scheduler_module
from services.orchestrator.chain import ForecastOrchestrator
from services.orchestrator.chain_runtime_utils import _retry_attempt_from_basins
from services.orchestrator.chain_stages import COMPUTE_STATE_SAVE_QC_TERMINAL_STAGE
from services.orchestrator.file_orchestration_journal import (
    FileJournalRetryService,
    FileOrchestrationJournalRepository,
)
from services.orchestrator.operator_action_listing import _pass_actions
from services.orchestrator.reconcile_records import ReconcileQueryUnavailable
from services.orchestrator.retry import RetryConfig
from services.orchestrator.scheduler_evidence_payload import _bounded_breaker_released_source_cycles
from tests import test_convert_cohort_members as convert_members
from tests.test_cohort_membership_attribution import _Runtime
from tests.test_node22_scheduler_stall_health import (
    SUPPRESSED_REASON,
    _receipt,
    _run,
    _systemd_timestamp,
    _timer_properties,
)
from tests.test_orchestration_chain import FakeCycleSlurmClient, _orchestrator
from tests.test_production_scheduler import (
    FakeActiveRepository,
    FakeAdapter,
    FakeCanonicalReadinessProvider,
    FakeProductionOrchestrator,
    FakeRegistry,
    _canonical_rows,
    _db_free_pass_config,
    _dt,
    _model,
    _raw_ready_state,
)
from workers.canonical_converter.converter import GFS_REQUIRED_STANDARD_VARIABLES, evaluate_canonical_readiness

ERROR_CODES = ("SLURM_JOB_FAILED", "CONVERT_FAILED")
GUARD = "permanent_failure_guard"
TRACKER_REASON = f"blocked:{GUARD}"
DEFERRED_PRIOR = "backfill_deferred_waiting_for_prior_cycle"
DEFERRED_GLOBAL_PRIOR = "backfill_deferred_waiting_for_global_prior_cycle"
#: The ``source_cycles`` entry naming a guard-held cycle that passed the turn on (#3595).
LIFTED_TYPE = "backfill_global_deferral_lifted"
LIFTED_REASON = "permanent_failure_global_deferral_lifted"
CIRCUIT_PASSES = 3

FAILED_CYCLE = "2026-05-21T06:00:00Z"
NEWER_CYCLE = "2026-05-21T12:00:00Z"
PASS_NOW = "2026-05-21T12:00:00Z"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _readiness(source_id: str, cycle: str) -> dict[str, object]:
    """Zero canonical rows for ``(source, cycle)``: canonical NOT ready, a convert is due.

    The identities are the ``FakeAdapter`` defaults, so the scheduler sees one
    consistent source identity.
    """

    cycle_time = _dt(cycle)
    return evaluate_canonical_readiness(
        source_id=source_id,
        cycle_time=cycle_time,
        products=[],
        forecast_hours=(0, 3),
        policy_identity={"source": source_id, "forecast_hours": [0, 3]},
        source_object_identity={"source": source_id, "object": "fake"},
        canonical_product_id=f"canon_{cycle_id_for(source_id, cycle_time)}",
        model_id="model_a",
        basin_id="basin_a",
    ).evidence


def _ready_readiness(source_id: str, cycle: str) -> dict[str, object]:
    """Canonical READY for ``(source, cycle)`` -- what a succeeded convert leaves behind."""

    cycle_time = _dt(cycle)
    policy = {"source": source_id, "forecast_hours": [0, 3]}
    source_object = {"source": source_id, "object": "fake"}
    evidence = evaluate_canonical_readiness(
        source_id=source_id,
        cycle_time=cycle_time,
        products=_canonical_rows(
            source_id=source_id,
            cycle_time=cycle_time,
            variables=GFS_REQUIRED_STANDARD_VARIABLES,
            forecast_hours=(0, 3),
            policy_identity=policy,
            source_object_identity=source_object,
        ),
        forecast_hours=(0, 3),
        policy_identity=policy,
        source_object_identity=source_object,
        canonical_product_id=f"canon_{cycle_id_for(source_id, cycle_time)}",
        model_id="model_a",
        basin_id="basin_a",
    ).evidence
    assert evidence["ready"] is True
    return evidence


def _readiness_provider(*pairs: tuple[str, str]) -> FakeCanonicalReadinessProvider:
    return FakeCanonicalReadinessProvider({(source, _dt(cycle)): _readiness(source, cycle) for source, cycle in pairs})


def _permanent_convert_state(cycle: str, error_code: str, *, source_id: str = "gfs") -> dict[str, object]:
    """Raw ready, canonical not ready, convert ``permanently_failed`` -- injected.

    The row is the one the real journal writes for a SINGLE-MEMBER convert cohort
    (``test_a7_real_chain_single_member_*``): it names ``model_id`` and its run id
    is ``cycle_<src>_<stamp>_convert_<model>`` -- also the shape of a #2543 override
    model's own cohort.  A default-group cohort of several models writes a
    model-less row instead, which blocks its members since #3574 step 1
    (``test_a7_*default_group*``).
    """

    cycle_time = _dt(cycle)
    stamp = format_cycle_time(cycle_time)
    run_id = f"cycle_{source_id.lower()}_{stamp}_convert_model_a"
    return {
        **_raw_ready_state(cycle_time, source_id=source_id),
        "pipeline_status": "permanently_failed",
        "failed_stage": "convert",
        "error_code": error_code,
        "retry_count": 0,
        "retry_limit": 3,
        "pipeline_jobs": [
            {
                "job_id": f"job_{run_id}_convert",
                "run_id": run_id,
                "cycle_id": cycle_id_for(source_id, cycle_time),
                "model_id": "model_a",
                "job_type": "convert_canonical",
                "stage": "convert",
                "status": "permanently_failed",
                "retry_count": 0,
                "error_code": error_code,
                "updated_at": "2026-05-21T06:20:00Z",
            }
        ],
    }


class _PerSourceCycleStates(FakeActiveRepository):
    """Candidate state per ``(source, cycle)``.

    The DB-free stand-in for the file journal's ``candidate_state`` read (writes
    go through the injected orchestrator, so it declares ``supports_writes``).
    """

    supports_writes = True

    def __init__(self, states: Mapping[tuple[str, str], dict[str, object]]) -> None:
        super().__init__(active=False, completed=False)
        self.states = {(source.lower(), _dt(cycle)): dict(state) for (source, cycle), state in states.items()}
        self.queries: list[tuple[str, datetime]] = []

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
        del model_id
        self.queries.append((source_id, cycle_time))
        state = self.states.get((source_id.lower(), cycle_time))
        if state is None:
            return None
        return {**state, "run_id": run_id, "forcing_version_id": forcing_version_id, "candidate_id": candidate_id}


def _scheduler(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    states: Mapping[tuple[str, str], dict[str, object]],
    cycles: Mapping[str, tuple[str, ...]],
    **config: object,
) -> tuple[scheduler_module.ProductionScheduler, FakeProductionOrchestrator, _PerSourceCycleStates]:
    """A submitting DB-free scheduler over injected per-(source, cycle) states.

    Every listed cycle is raw-ready with zero canonical rows unless ``states``
    overrides it.
    """

    sources = tuple(cycles)
    seeded = {
        (source, cycle): _raw_ready_state(_dt(cycle), source_id=source)
        for source in sources
        for cycle in cycles[source]
    }
    seeded.update(states)
    repository = _PerSourceCycleStates(seeded)
    orchestrator = FakeProductionOrchestrator()
    scheduler = scheduler_module.ProductionScheduler(
        _db_free_pass_config(
            monkeypatch,
            tmp_path,
            now=_dt(PASS_NOW),
            dry_run=False,
            sources=sources,
            no_progress_circuit_passes=CIRCUIT_PASSES,
            **config,
        ),
        registry=FakeRegistry([_model("model_a", "basin_a")]),
        adapters={source: FakeAdapter(source, [(cycle, True) for cycle in cycles[source]]) for source in sources},
        active_repository=repository,
        canonical_readiness_provider=_readiness_provider(
            *((source, cycle) for source in sources for cycle in cycles[source])
        ),
        orchestrator_factory=lambda _source_id: orchestrator,
    )
    return scheduler, orchestrator, repository


def _blocked(evidence: Mapping[str, object]) -> list[tuple[str, str]]:
    return [(str(row["cycle_id"]), str(row["reason"])) for row in evidence["blocked_candidates"]]


def _submitted(orchestrator: FakeProductionOrchestrator) -> list[tuple[str, datetime, list[object]]]:
    return [
        (call["source"], call["cycle_time"], [basin.get("restart_stage") for basin in call["basins"]])
        for call in orchestrator.calls
    ]


def _deferred(evidence: Mapping[str, object]) -> list[tuple[str, str]]:
    return [
        (str(item["cycle_id"]), str(item["reason"]))
        for item in evidence["source_cycles"]
        if item.get("type") == "backfill_deferred"
    ]


def _lifted(evidence: Mapping[str, object]) -> list[dict[str, object]]:
    return [dict(item) for item in evidence["source_cycles"] if item.get("type") == LIFTED_TYPE]


def _tracker(evidence_dir: Path) -> list[dict[str, object]]:
    path = evidence_dir / scheduler_no_progress.STATE_FILENAME
    return json.loads(path.read_text(encoding="utf-8"))["entries"]


def _evidence_dir(scheduler: scheduler_module.ProductionScheduler) -> Path:
    return Path(scheduler.config.evidence_dir)


# ---------------------------------------------------------------------------
# A -- the scheduler, injected single-member state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("error_code", ERROR_CODES)
def test_a1_permanently_failed_convert_is_blocked_by_the_guard_and_not_resubmitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """A1: raw ready, canonical not ready, convert ``permanently_failed`` -> blocked at convert.

    Injected single-member row shape (see the module docstring and A7).
    """

    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", FAILED_CYCLE): _permanent_convert_state(FAILED_CYCLE, error_code)},
        cycles={"gfs": (FAILED_CYCLE,)},
    )

    result = scheduler.run_once()

    assert result.status == "planned"
    assert orchestrator.calls == []
    assert result.evidence["counts"]["submitted_count"] == 0
    assert _blocked(result.evidence) == [("gfs_2026052106", GUARD)]
    state_evidence = result.evidence["blocked_candidates"][0]["state_evidence"]
    assert state_evidence["decision"] == "permanent_failure"
    assert state_evidence["stage"] == "convert"
    assert state_evidence["failure"]["reason_code"] == error_code
    assert state_evidence["failure"]["permanent"] is True
    assert state_evidence["retry_policy"]["automatic_retry_allowed"] is False
    assert state_evidence["retry_policy"]["manual_retry_required"] is True


@pytest.mark.parametrize("error_code", ERROR_CODES)
def test_a2_a_second_pass_on_the_same_state_is_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """A2: pass two blocks the same way; nothing submitted, the state the fake holds is untouched."""

    scheduler, orchestrator, repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", FAILED_CYCLE): _permanent_convert_state(FAILED_CYCLE, error_code)},
        cycles={"gfs": (FAILED_CYCLE,)},
    )
    before = copy.deepcopy(repository.states)

    first = scheduler.run_once()
    second = scheduler.run_once()

    assert orchestrator.calls == []
    assert repository.states == before
    assert _blocked(second.evidence) == _blocked(first.evidence) == [("gfs_2026052106", GUARD)]
    first_policy = first.evidence["blocked_candidates"][0]["state_evidence"]["retry_policy"]
    second_policy = second.evidence["blocked_candidates"][0]["state_evidence"]["retry_policy"]
    assert second_policy == first_policy
    assert second_policy["attempt"] == 0


@pytest.mark.parametrize("error_code", ERROR_CODES)
def test_a3_legacy_mode_moves_on_to_the_newer_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """A3: backfill off -> only the newest cycle is a candidate; it converts, the failed one drops out."""

    scheduler, orchestrator, repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", FAILED_CYCLE): _permanent_convert_state(FAILED_CYCLE, error_code)},
        cycles={"gfs": (FAILED_CYCLE, NEWER_CYCLE)},
        backfill_enabled=False,
    )

    result = scheduler.run_once()

    assert _submitted(orchestrator) == [("gfs", _dt(NEWER_CYCLE), ["convert"])]
    assert result.evidence["blocked_candidates"] == []
    assert {row["cycle_id"] for row in result.evidence["candidates"]} == {"gfs_2026052112"}
    assert _dt(FAILED_CYCLE) not in {cycle_time for _source, cycle_time in repository.queries}


@pytest.mark.parametrize("error_code", ERROR_CODES)
def test_a4_backfill_wedges_the_source_behind_the_failed_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """A4 (#3574): the WEDGE.  Backfill on (production: on, 32 h lookback, 1 cycle per source).

    The failed (older) cycle holds the source's only oldest-first slot and is
    blocked; the newer cycle is deferred waiting for it; nothing is submitted.
    """

    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", FAILED_CYCLE): _permanent_convert_state(FAILED_CYCLE, error_code)},
        cycles={"gfs": (FAILED_CYCLE, NEWER_CYCLE)},
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )

    result = scheduler.run_once()

    assert orchestrator.calls == []
    assert result.evidence["counts"]["submitted_count"] == 0
    assert _blocked(result.evidence) == [("gfs_2026052106", GUARD)]
    assert _deferred(result.evidence) == [("gfs_2026052112", DEFERRED_PRIOR)]


@pytest.mark.parametrize(
    ("lookback_hours", "failed_in_window"),
    [
        # The lower edge is ``floor(end - lookback)`` on the cycle grid: 7 h back from
        # 12Z is 05Z, floored to 00Z, so the 00Z cycle is still inside.
        (7, True),
        # 6 h back is exactly 06Z: the 00Z cycle has left the window.
        (6, False),
    ],
)
def test_a5_the_wedge_ends_when_the_failed_cycle_leaves_the_lookback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lookback_hours: int, failed_in_window: bool
) -> None:
    """A5 (recon INFERRED, pinned here): out of the window, the deferred newer cycle converts.

    The window's lower edge is ``floor(floor(now - lag) - lookback)`` on the cycle
    grid (``scheduler_discovery.discover_cycles``; ``lag`` =
    ``NHMS_SCHEDULER_CYCLE_LAG_HOURS``, ``lookback`` = ``NHMS_SCHEDULER_LOOKBACK_HOURS``),
    and the failed cycle is selected while it is at or above that edge.  Here,
    with lag 0, ``lookback`` 7 still holds the 00Z cycle at 12Z and ``lookback`` 6
    releases it; the lag term is pinned by
    ``test_a5_the_cycle_lag_moves_the_window_edge_too``.  With both knobs and the
    floors, the wedge lasts longer than ``lag + lookback`` hours after the cycle.
    """

    failed = "2026-05-21T00:00:00Z"
    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", failed): _permanent_convert_state(failed, "CONVERT_FAILED")},
        cycles={"gfs": (failed, NEWER_CYCLE)},
        backfill_enabled=True,
        lookback_hours=lookback_hours,
        max_cycles_per_source=1,
    )

    result = scheduler.run_once()

    if failed_in_window:
        assert orchestrator.calls == []
        assert _blocked(result.evidence) == [("gfs_2026052100", GUARD)]
        assert _deferred(result.evidence) == [("gfs_2026052112", DEFERRED_PRIOR)]
    else:
        assert _submitted(orchestrator) == [("gfs", _dt(NEWER_CYCLE), ["convert"])]
        assert result.evidence["blocked_candidates"] == []
        assert _deferred(result.evidence) == []


@pytest.mark.parametrize(
    ("cycle_lag_hours", "failed_in_window"),
    [
        # Lag 0: edge floor(12Z - 6 h) = 06Z, the 00Z cycle is out.
        (0, False),
        # Lag 1, same lookback: floor(12Z - 1 h) = 06Z, minus 6 h = 00Z, it is back in.
        (1, True),
    ],
)
def test_a5_the_cycle_lag_moves_the_window_edge_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cycle_lag_hours: int, failed_in_window: bool
) -> None:
    """A5, lag term: at the same ``lookback`` (6 h) only ``NHMS_SCHEDULER_CYCLE_LAG_HOURS`` moves the edge."""

    failed, newer = "2026-05-21T00:00:00Z", "2026-05-21T06:00:00Z"
    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", failed): _permanent_convert_state(failed, "CONVERT_FAILED")},
        cycles={"gfs": (failed, newer)},
        backfill_enabled=True,
        lookback_hours=6,
        cycle_lag_hours=cycle_lag_hours,
        max_cycles_per_source=1,
    )

    result = scheduler.run_once()

    if failed_in_window:
        assert orchestrator.calls == []
        assert _blocked(result.evidence) == [("gfs_2026052100", GUARD)]
        assert _deferred(result.evidence) == [("gfs_2026052106", DEFERRED_PRIOR)]
    else:
        assert _submitted(orchestrator) == [("gfs", _dt(newer), ["convert"])]
        assert result.evidence["blocked_candidates"] == []


@pytest.mark.parametrize(
    ("backfill_enabled", "ifs_cycle", "lifted_count"),
    [
        # Legacy: every source picks its own newest cycle; IFS is untouched.
        (False, NEWER_CYCLE, None),
        # Backfill, the IFS gap is at the SAME cycle time as the failed gfs cycle:
        # both are the global oldest, IFS converts.
        (True, FAILED_CYCLE, 0),
        # Backfill, the oldest IFS gap is LATER than the failed gfs cycle.  Every
        # in-scope model of the gfs cycle is blocked by the permanent-failure guard,
        # so the cycle is guard-held and passes the turn on (#3595,
        # ``scheduler_discovery._backfill_global_turn``): IFS converts in the same
        # pass, the gfs cycle stays selected and blocked.  The wedge stays per-source.
        (True, NEWER_CYCLE, 1),
    ],
)
def test_a6_the_other_source_in_the_same_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backfill_enabled: bool,
    ifs_cycle: str,
    lifted_count: int | None,
) -> None:
    """A6: what the second source does while gfs holds a permanently failed convert."""

    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", FAILED_CYCLE): _permanent_convert_state(FAILED_CYCLE, "SLURM_JOB_FAILED")},
        cycles={"gfs": (FAILED_CYCLE,), "IFS": (ifs_cycle,)},
        backfill_enabled=backfill_enabled,
        lookback_hours=32,
        max_cycles_per_source=1,
    )

    result = scheduler.run_once()

    assert _blocked(result.evidence) == [("gfs_2026052106", GUARD)]
    assert _submitted(orchestrator) == [("IFS", _dt(ifs_cycle), ["convert"])]
    assert _deferred(result.evidence) == []
    if lifted_count is None:
        assert "global_deferral_lifted_count" not in result.evidence["backfill"]
    else:
        assert result.evidence["backfill"]["global_deferral_lifted_count"] == lifted_count
    if lifted_count != 1:
        assert _lifted(result.evidence) == []
        return
    (entry,) = _lifted(result.evidence)
    assert entry == {
        "type": LIFTED_TYPE,
        "source_id": "gfs",
        "cycle_id": "gfs_2026052106",
        "cycle_time_utc": FAILED_CYCLE,
        "cycle_hour": 6,
        "reason": LIFTED_REASON,
        "guard_held_model_count": 1,
        "terminal_model_count": 0,
    }
    # Inert, like the leg entry (tests/test_scheduler_evidence_decidability.py): the
    # progress guard does not count it, the operator listing and the bounded
    # breaker-released projection skip it.
    assert scheduler_runtime._source_cycle_evidence_progressed([entry]) is False
    assert _pass_actions({"source_cycles": [entry]}) == []
    assert _bounded_breaker_released_source_cycles([entry]) == ([], 0)


# ---------------------------------------------------------------------------
# A7 -- the real chain: scheduler -> orchestrator -> file journal -> scheduler
# ---------------------------------------------------------------------------


# NFS-required discovery surfaces only the 00Z / 12Z production cadence, so the
# real-chain cycles sit on it.  A single-cycle pass runs at 06Z (window end 06Z:
# only 00Z is discovered), a two-cycle backfill pass at 12Z.
CHAIN_FAILED_CYCLE = "2026-05-21T00:00:00Z"
CHAIN_FAILED_CYCLE_ID = "gfs_2026052100"
CHAIN_SINGLE_CYCLE_NOW = "2026-05-21T06:00:00Z"


def _write_nfs_raw_manifest(tmp_path: Path, cycle: str, *, source_id: str = "gfs") -> None:
    """A node-27 raw manifest under the DB-free env's raw authority root (``tmp_path/object-store``)."""

    stamp = format_cycle_time(_dt(cycle))
    source = source_id
    raw_key = f"raw/{source}/{stamp}/{source.lower()}.t{stamp[-2:]}z.f000.grib2"
    root = tmp_path / "object-store"
    (root / raw_key).parent.mkdir(parents=True, exist_ok=True)
    (root / raw_key).write_bytes(b"raw")
    entry = {"remote_url": "https://example.invalid", "local_key": raw_key, "variable": "v", "forecast_hour": 0}
    (root / f"raw/{source}/{stamp}/manifest.json").write_text(
        json.dumps(
            {
                "source_id": source,
                "cycle_time": _dt(cycle).isoformat(),
                "manifest_uri": f"s3://nhms/raw/{source}/{stamp}/manifest.json",
                "entries": [entry],
            }
        ),
        encoding="utf-8",
    )


def _activate_resource_profile_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override_model_ids: tuple[str, ...]
) -> None:
    """Turn the #2543 split on through its production selector, not a patch.

    ``scheduler_cohort_split.resource_profile_override_model_ids`` reads
    ``SlurmGatewaySettings``: the split is active only for the ``slurm`` backend and
    takes the ``overrides`` keys of ``SLURM_GATEWAY_RESOURCE_PROFILES_PATH`` (the
    gateway's own loader).  Only that selector reads the backend here: the
    orchestrator's Slurm client is the injected fake.
    """

    profiles = tmp_path / "resource_profiles.yaml"
    lines = [
        "resource_profiles:",
        "  default:",
        "    partition: compute",
        "    nodes: 1",
        "    ntasks: 1",
        "    cpus_per_task: 4",
        "    memory_gb: 8",
        '    walltime: "01:00:00"',
        "  overrides:",
    ]
    for model_id in override_model_ids:
        lines += [f"    {model_id}:", "      cpus_per_task: 12", "      memory_gb: 8"]
    profiles.write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setenv("SLURM_GATEWAY_BACKEND", "slurm")
    monkeypatch.setenv("SLURM_GATEWAY_RESOURCE_PROFILES_PATH", str(profiles))


def _real_chain_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    members: int,
    cycles: tuple[str, ...],
    passes: int,
    now: str,
    error_code: str = "SLURM_JOB_FAILED",
    override_model_ids: tuple[str, ...] = (),
    **config: object,
) -> tuple[list[scheduler_module.SchedulerPassResult], list[int], FileOrchestrationJournalRepository, Path]:
    """Run ``passes`` real scheduler passes from ``now``, five minutes apart, whose convert always fails on Slurm.

    The retry service keeps the default budget (``RetryConfig().max_retries``), so a
    failure becomes permanent at attempt 0 only because its code is not transient.
    ``override_model_ids`` activates the #2543 resource-profile split the way
    production does (see ``_activate_resource_profile_split``).
    Returns the pass results, the Slurm submissions each pass caused, the journal
    and the evidence root.
    """

    chain = _Chain(
        tmp_path,
        monkeypatch,
        members=members,
        cycles=cycles,
        runtime=_Runtime(fail_stage="convert", error_code_by_stage={"convert": error_code}),
        override_model_ids=override_model_ids,
        **config,
    )
    results: list[scheduler_module.SchedulerPassResult] = []
    submissions: list[int] = []
    for index in range(passes):
        result, submitted = chain.run(_dt(now) + timedelta(minutes=5 * index))
        results.append(result)
        submissions.append(submitted)
    return results, submissions, chain.journal, chain.evidence_dir


def _sacct_unavailable(_key: str) -> None:
    raise ReconcileQueryUnavailable("sacct is not reachable from this test")


class _RecordingOrchestrator(ForecastOrchestrator):
    """The real orchestrator; it only records the basins each dispatch carried (#3574 step 1)."""

    dispatch_log: list[list[dict[str, object]]]

    def orchestrate_cycle(self, source: str, cycle_time: datetime, basins: list[dict[str, object]]) -> object:
        self.dispatch_log.append([dict(basin) for basin in basins])
        return super().orchestrate_cycle(source, cycle_time, basins)


class _Chain:
    """One real chain over passes: ``run_once`` -> real orchestrator -> real file journal, Slurm faked.

    The body of ``_real_chain_passes``, kept per pass so a test can act between
    passes (a manual-retry marker, a registry change) or stop one pass's
    orchestrator after ``convert`` (``terminal_stage``).  ``other_source`` adds a
    second source whose dispatches go to ``FakeProductionOrchestrator`` -- it
    "submits" on every pass, the geometry of ``test_b1``.  The second source
    discovers ``other_cycles`` (default: the same ``cycles``), so it can hold a
    cycle LATER than gfs's (#3595).
    """

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        members: int,
        cycles: tuple[str, ...],
        runtime: _Runtime,
        override_model_ids: tuple[str, ...] = (),
        other_source: str | None = None,
        other_cycles: tuple[str, ...] | None = None,
        **config: object,
    ) -> None:
        monkeypatch.setenv("NHMS_ORCHESTRATOR_TERMINAL_STAGE", COMPUTE_STATE_SAVE_QC_TERMINAL_STAGE)
        monkeypatch.setenv("NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST", "true")
        if override_model_ids:
            _activate_resource_profile_split(tmp_path, monkeypatch, override_model_ids)
        else:
            monkeypatch.delenv("SLURM_GATEWAY_BACKEND", raising=False)
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.model_ids = [f"model_{member}" for member in range(members)]
        self.cycles = cycles
        self.runtime = runtime
        self.retry_config = RetryConfig(backoff_schedule=[0])
        assert self.retry_config.max_retries > 0
        self.journal = FileOrchestrationJournalRepository(tmp_path / "workspace" / "journal")
        self.other_source = other_source
        self.other_cycles = cycles if other_cycles is None else other_cycles
        self.other_orchestrator = FakeProductionOrchestrator() if other_source is not None else None
        self.config = config
        self.dispatches: list[list[dict[str, object]]] = []
        self.evidence_dir = tmp_path
        #: What gfs's canonical readiness reports: not ready (a convert is due) unless a
        #: test sets it after a convert succeeded.  The other source's is never ready.
        self.canonical_ready = False

    def run(
        self,
        now: datetime,
        *,
        terminal_stage: str = COMPUTE_STATE_SAVE_QC_TERMINAL_STAGE,
        retry_service: bool = True,
    ) -> tuple[scheduler_module.SchedulerPassResult, int]:
        """One pass at ``now``; returns its result and the Slurm submissions it caused.

        ``retry_service=False`` runs this pass's orchestrator without the retry
        service, so a failed row stays ``failed`` with its retries left -- the state
        a pass that dies during its inline retry backoff leaves behind.
        """

        cycles_by_source = {"gfs": self.cycles}
        if self.other_source is not None:
            cycles_by_source[self.other_source] = self.other_cycles
        sources = tuple(cycles_by_source)
        extra = {} if self.other_source is None else {"sources": sources}
        pass_config = _db_free_pass_config(
            self.monkeypatch,
            self.tmp_path,
            now=now,
            dry_run=False,
            no_progress_circuit_passes=CIRCUIT_PASSES,
            **extra,
            **self.config,
        )
        for source in sources:
            for cycle in cycles_by_source[source]:
                _write_nfs_raw_manifest(self.tmp_path, cycle, source_id=source)
        orchestrator = _orchestrator(
            self.tmp_path / "orchestrator",
            self.journal,
            self.runtime,
            retry_service=FileJournalRetryService(self.journal, self.retry_config) if retry_service else None,
            terminal_stage=terminal_stage,
            orchestrator_cls=_RecordingOrchestrator,
        )
        orchestrator.dispatch_log = self.dispatches

        def _factory(source_id: str) -> object:
            return orchestrator if source_id.lower() == "gfs" else self.other_orchestrator

        scheduler = scheduler_module.ProductionScheduler(
            pass_config,
            registry=FakeRegistry(
                [_model(model_id, model_id.replace("model", "basin")) for model_id in self.model_ids]
            ),
            adapters={
                source: FakeAdapter(source, [(cycle, True) for cycle in cycles_by_source[source]]) for source in sources
            },
            active_repository=FileOrchestrationJournalRepository(self.journal.root),
            canonical_readiness_provider=FakeCanonicalReadinessProvider(
                {
                    (source, _dt(cycle)): (
                        _ready_readiness if self.canonical_ready and source == "gfs" else _readiness
                    )(source, cycle)
                    for source in sources
                    for cycle in cycles_by_source[source]
                }
            ),
            orchestrator_factory=_factory,
            # Slurm accounting is a system boundary: restart reconcile of an
            # in-flight row would otherwise spawn ``sacct``.  Unavailable is what
            # it answers on a host without Slurm.
            reconcile_sacct_query=_sacct_unavailable,
            reconcile_comment_query=_sacct_unavailable,
        )
        before = len(self.runtime.submissions)
        result = scheduler.run_once()
        self.evidence_dir = _evidence_dir(scheduler)
        #: The last pass's scheduler, for reading its discovery context after the pass.
        self.scheduler = scheduler
        return result, len(self.runtime.submissions) - before


def _convert_rows(journal: FileOrchestrationJournalRepository, cycle_id: str) -> list[tuple[object, object, object]]:
    return [
        (row["model_id"], row["status"], row["error_code"])
        for row in FileOrchestrationJournalRepository(journal.root).query_pipeline_jobs_by_cycle(cycle_id)
        if row.get("stage") == "convert"
    ]


def _face(result: scheduler_module.SchedulerPassResult) -> tuple[str, int, int, int]:
    counts = result.evidence["counts"]
    return result.status, counts["submitted_count"], counts["failed_count"], counts["blocked_candidate_count"]


@pytest.mark.parametrize("error_code", ERROR_CODES)
def test_a7_real_chain_single_member_convert_failure_is_blocked_on_the_next_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """A7, one model: the journal's own rows project to ``permanent_failure_guard`` -- A1's injected shape."""

    results, submissions, journal, _evidence = _real_chain_passes(
        tmp_path,
        monkeypatch,
        members=1,
        cycles=(CHAIN_FAILED_CYCLE,),
        passes=2,
        now=CHAIN_SINGLE_CYCLE_NOW,
        error_code=error_code,
    )

    # Neither code is transient (services/orchestrator/retry.py): with a non-zero
    # retry budget the first failure is already permanent, one sbatch in total.
    assert _convert_rows(journal, CHAIN_FAILED_CYCLE_ID) == [("model_0", "permanently_failed", error_code)]
    assert submissions == [1, 0]
    assert _face(results[0]) == ("submitted_partial", 1, 1, 0)
    assert _face(results[1]) == ("planned", 0, 0, 1)
    assert _blocked(results[1].evidence) == [(CHAIN_FAILED_CYCLE_ID, GUARD)]


def _convert_job_rows(journal: FileOrchestrationJournalRepository) -> list[dict[str, object]]:
    """The failed cycle's convert rows as the journal holds them, oldest first."""

    return [
        dict(row)
        for row in FileOrchestrationJournalRepository(journal.root).query_pipeline_jobs_by_cycle(CHAIN_FAILED_CYCLE_ID)
        if row.get("stage") == "convert"
    ]


def _assert_blocked_by_row(
    result: scheduler_module.SchedulerPassResult,
    rows_by_model: Mapping[str, Mapping[str, object]],
    *,
    reason: str = GUARD,
    reason_code: str,
) -> None:
    """Exactly the models of ``rows_by_model`` are blocked, each naming the convert row it was read from (#3574)."""

    blocked = {str(row["model_id"]): row for row in result.evidence["blocked_candidates"]}
    assert sorted(blocked) == sorted(rows_by_model)
    for model_id, job in rows_by_model.items():
        evidence = blocked[model_id]["state_evidence"]
        assert (blocked[model_id]["reason"], evidence["decision"], evidence["reason"]) == (
            reason,
            "permanent_failure",
            reason,
        )
        assert (evidence["stage"], evidence["failure"]["stage"]) == ("convert", "convert")
        assert evidence["failure"]["reason_code"] == reason_code
        assert evidence["retry_policy"]["automatic_retry_allowed"] is False
        assert evidence["retry_policy"]["manual_retry_required"] is True
        assert (evidence["pipeline_job_id"], evidence["cohort_run_id"]) == (job["job_id"], job["run_id"])


MEMBERS = ("model_0", "model_1", "model_2")


@pytest.mark.parametrize("error_code", ERROR_CODES)
def test_a7_real_chain_default_group_members_are_blocked_by_their_cohorts_failed_convert_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """A7, three models, no override model (split inactive): one default-group cohort (#3574 step 1).

    The cohort writes ONE model-less convert row recording its three members.
    Before #3574 step 1 that row was dropped from every member's decision state
    (``convert`` was not member-attributed) and each pass re-dispatched the members
    at ``convert``; the orchestrator re-read the dead row and submitted nothing, so
    the pass reported them submitted AND failed.  ``convert`` is now a
    member-attributed stage: from pass two on every member is blocked by the guard
    exactly as a one-model cohort is (``test_a7_real_chain_single_member_*``),
    nothing is dispatched, and the row is untouched.
    """

    results, submissions, journal, _evidence = _real_chain_passes(
        tmp_path,
        monkeypatch,
        members=3,
        cycles=(CHAIN_FAILED_CYCLE,),
        passes=3,
        now=CHAIN_SINGLE_CYCLE_NOW,
        error_code=error_code,
    )

    (row,) = _convert_job_rows(journal)
    assert (row["model_id"], row["status"], row["error_code"], row["retry_count"]) == (
        None,
        "permanently_failed",
        error_code,
        0,
    )
    assert submissions == [1, 0, 0]
    assert _face(results[0]) == ("submitted_partial", 3, 3, 0)
    for result in results[1:]:
        assert _face(result) == ("planned", 0, 0, 3)
        assert result.evidence["candidates"] == []
        _assert_blocked_by_row(result, dict.fromkeys(MEMBERS, row), reason_code=error_code)


def test_a7_real_chain_default_group_only_backfill_blocks_the_failed_cycle_and_defers_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A7 + A4 for a cycle whose candidates are ALL default-group: every member blocked, the next cycle deferred.

    The wedge itself is unchanged by #3574 step 1: backfill keeps selecting the
    failed (older) cycle and the newer one stays
    ``backfill_deferred_waiting_for_prior_cycle``.  What changed is that the hold
    is now a blocked row per member instead of a re-dispatch that fails each pass.
    """

    results, submissions, journal, _evidence = _real_chain_passes(
        tmp_path,
        monkeypatch,
        members=3,
        cycles=(CHAIN_FAILED_CYCLE, NEWER_CYCLE),
        passes=3,
        now=PASS_NOW,
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )

    (row,) = _convert_job_rows(journal)
    assert (row["model_id"], row["status"], row["error_code"]) == (None, "permanently_failed", "SLURM_JOB_FAILED")
    assert _convert_rows(journal, "gfs_2026052112") == []
    assert submissions == [1, 0, 0]
    assert _face(results[0]) == ("submitted_partial", 3, 3, 0)
    for result in results[1:]:
        assert _face(result) == ("planned", 0, 0, 3)
        _assert_blocked_by_row(result, dict.fromkeys(MEMBERS, row), reason_code="SLURM_JOB_FAILED")
    for result in results:
        assert {row["cycle_id"] for row in result.evidence["candidates"]} <= {CHAIN_FAILED_CYCLE_ID}
        assert _deferred(result.evidence) == [("gfs_2026052112", DEFERRED_PRIOR)]


OVERRIDE_MODEL = "model_2"
OVERRIDE_PASSES = CIRCUIT_PASSES + 1


def _override_chain_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, passes: int
) -> tuple[list[scheduler_module.SchedulerPassResult], list[int], FileOrchestrationJournalRepository, Path]:
    """Three models, ``model_2`` a resource-profile override model, backfill as in production.

    The split is activated through its production selector
    (``_activate_resource_profile_split``), not by patching
    ``resource_profile_override_model_ids``.  ``concurrent_submit_bound=1`` makes
    the two execution cohorts submit one after the other: the shared fake Slurm
    client (``tests.test_orchestration_chain.FakeCycleSlurmClient._submit``) raises
    "orchestrator submitted a stage before the previous stage reached terminal
    status" when two cohorts overlap, which the orchestrator records as an extra
    ``submission_failed`` / ``SBATCH_SUBMISSION_FAILED`` convert row plus a
    ``_retry_1`` row.  That row is an artefact of the single-stream test double,
    not production behaviour, so it is kept out rather than asserted on.
    """

    return _real_chain_passes(
        tmp_path,
        monkeypatch,
        members=3,
        cycles=(CHAIN_FAILED_CYCLE, NEWER_CYCLE),
        passes=passes,
        now=PASS_NOW,
        override_model_ids=(OVERRIDE_MODEL,),
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
        concurrent_submit_bound=1,
    )


def test_a7_real_chain_override_model_and_default_group_members_are_each_blocked_by_their_own_cohort_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A7, split ACTIVE (#2543): both cohorts of one failed cycle block alike (#3574 step 1).

    The override model's one-model cohort writes a convert row naming it; the
    default-group cohort (model_0, model_1) writes one model-less row.  From pass
    two on all three candidates are blocked by ``permanent_failure_guard``, each
    naming its own cohort's row; the override candidate's decision is the one it
    had before (its row names its model, it never depended on the attributed
    stages).  Nothing reaches Slurm after pass one; the newer cycle stays deferred.
    """

    results, submissions, journal, _evidence = _override_chain_passes(tmp_path, monkeypatch, passes=OVERRIDE_PASSES)

    split = results[0].evidence["resource_profile_split"]
    assert (split["active"], split["inactive_reason"], split["applied_override_model_ids"]) == (
        True,
        None,
        [OVERRIDE_MODEL],
    )
    assert len(_convert_job_rows(journal)) == 2
    rows = {str(row["model_id"]): row for row in _convert_job_rows(journal)}
    assert sorted((model_id, row["status"], row["error_code"]) for model_id, row in rows.items()) == [
        ("None", "permanently_failed", "SLURM_JOB_FAILED"),
        (OVERRIDE_MODEL, "permanently_failed", "SLURM_JOB_FAILED"),
    ]
    shared, override = rows["None"], rows[OVERRIDE_MODEL]
    assert str(override["run_id"]).startswith("cycle_gfs_2026052100_")
    assert submissions == [2] + [0] * (OVERRIDE_PASSES - 1)
    assert _face(results[0]) == ("submitted_partial", 3, 3, 0)
    for result in results[1:]:
        assert _face(result) == ("planned", 0, 0, 3)
        assert result.evidence["candidates"] == []
        _assert_blocked_by_row(
            result,
            {"model_0": shared, "model_1": shared, OVERRIDE_MODEL: override},
            reason_code="SLURM_JOB_FAILED",
        )
        override_evidence = next(
            row["state_evidence"] for row in result.evidence["blocked_candidates"] if row["model_id"] == OVERRIDE_MODEL
        )
        assert override_evidence["retry_policy"] == {
            "automatic_retry_allowed": False,
            "manual_retry_required": True,
            "attempt": 0,
            "retry_limit": override_evidence["retry_policy"]["retry_limit"],
        }
    for result in results:
        assert _deferred(result.evidence) == [("gfs_2026052112", DEFERRED_PRIOR)]


# ---------------------------------------------------------------------------
# B -- the no-progress tracker and the stall probe
# ---------------------------------------------------------------------------


def _probe_over(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    evidence_dir: Path,
    *,
    last_pass_now: datetime,
) -> tuple[int, dict[str, object], str]:
    """Run the real stall probe over the evidence root the real passes wrote.

    The probe's clock is five minutes after the last pass clock and the timer
    fired one minute before it; every other knob is the probe suite's
    ``BASE_CONFIG`` (circuit, no-submission streak and lock thresholds 3 / 3 / 2).
    Returns the exit status, the receipt and the probe's stderr -- the journal
    lines the unit-failure mail carries.
    """

    now = last_pass_now + timedelta(minutes=5)
    shim_dir = tmp_path / "probe"
    shim_dir.mkdir()
    capsys.readouterr()
    status, receipts, _log = _run(
        shim_dir,
        monkeypatch,
        evidence_root=evidence_dir,
        receipt_root=tmp_path / "probe-receipts",
        timer_properties=_timer_properties(last_trigger=_systemd_timestamp(now - timedelta(minutes=1))),
        now=now,
    )
    return status, _receipt(receipts), capsys.readouterr().err


def _wedge_with_progressing_other_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[scheduler_module.ProductionScheduler, FakeProductionOrchestrator]:
    """gfs holds the blocked failed cycle while IFS submits every pass (A6, same cycle time)."""

    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", FAILED_CYCLE): _permanent_convert_state(FAILED_CYCLE, "SLURM_JOB_FAILED")},
        cycles={"gfs": (FAILED_CYCLE,), "IFS": (FAILED_CYCLE,)},
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )
    return scheduler, orchestrator


def test_b1_blocked_guard_with_progress_elsewhere_opens_the_circuit_and_the_mail_names_the_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """B1: verdict ``no_progress_circuit_open``, exit 1 -- and the mail names the cycle.

    The unit (``nhms-node22-scheduler-stall-health.service``) runs the probe with no
    ``--json`` and no ``EnvironmentFile``; the failure mail carries the unit's last
    30 journal lines, i.e. the probe's stderr.  That is one ``stuck`` line naming
    the cycle, ``blocked:permanent_failure_guard`` and the model, then the
    ``verdict=`` line with the runbook anchor.  The full subject id lives only in
    the receipt (``latest.json`` under the receipt root).
    """

    scheduler, _orchestrator = _wedge_with_progressing_other_source(tmp_path, monkeypatch)
    results = [scheduler.run_once() for _ in range(CIRCUIT_PASSES)]
    candidate_id = results[-1].evidence["blocked_candidates"][0]["candidate_id"]
    assert [result.evidence["counts"]["submitted_count"] for result in results] == [1] * CIRCUIT_PASSES

    status, receipt, stderr = _probe_over(
        tmp_path, monkeypatch, capsys, _evidence_dir(scheduler), last_pass_now=_dt(PASS_NOW)
    )

    assert status == 1
    assert receipt["verdict"] == "no_progress_circuit_open"
    assert [(row["subject_id"], row["reason"], row["consecutive_passes"]) for row in receipt["open"]] == [
        (candidate_id, TRACKER_REASON, CIRCUIT_PASSES)
    ]
    assert stderr.splitlines() == [
        "node22-scheduler-stall-health: stuck cycle=gfs_2026052106 reason=blocked:permanent_failure_guard "
        "subjects=1 passes=3..3 e.g. model_a",
        "node22-scheduler-stall-health: verdict=no_progress_circuit_open exit_code=1 "
        f"timer={probe.DEFAULT_TIMER_UNIT} service={probe.DEFAULT_SERVICE_UNIT} "
        "runbook=docs/runbooks/production-ops/stuck-detection.md#stall-no-progress-circuit-open",
    ]
    assert candidate_id not in stderr


def test_b1_blocked_guard_with_nothing_else_submitting_is_submission_stalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """B1, the wedged-everything geometry (A4: one source, nothing else to submit): slot 11 outranks the circuit.

    Every pass is blocked with nothing submitted, so the blocked streak reaches
    its threshold together with the circuit and ``submission_stalled`` is
    reported; the open circuit entry is still in the receipt.  Production
    defaults are 20 / 20 (``DEFAULT_NO_SUBMISSION_PASSES`` / ``DEFAULT_CIRCUIT_PASSES``).
    """

    scheduler, _orchestrator, _repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", FAILED_CYCLE): _permanent_convert_state(FAILED_CYCLE, "SLURM_JOB_FAILED")},
        cycles={"gfs": (FAILED_CYCLE, NEWER_CYCLE)},
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )
    for _ in range(CIRCUIT_PASSES):
        scheduler.run_once()

    status, receipt, stderr = _probe_over(
        tmp_path, monkeypatch, capsys, _evidence_dir(scheduler), last_pass_now=_dt(PASS_NOW)
    )

    assert status == 1
    assert receipt["verdict"] == "submission_stalled"
    assert [row["reason"] for row in receipt["open"]] == [TRACKER_REASON]
    assert "verdict=submission_stalled" in stderr
    assert stderr.splitlines() == [
        "node22-scheduler-stall-health: stuck cycle=gfs_2026052106 reason=blocked:permanent_failure_guard "
        "subjects=1 passes=3..3 e.g. model_a",
        "node22-scheduler-stall-health: verdict=submission_stalled exit_code=1 "
        f"timer={probe.DEFAULT_TIMER_UNIT} service={probe.DEFAULT_SERVICE_UNIT} "
        "runbook=docs/runbooks/production-ops/stuck-detection.md#stall-submission-stalled",
    ]
    assert probe.DEFAULT_NO_SUBMISSION_PASSES == probe.DEFAULT_CIRCUIT_PASSES == 20


def test_b2_one_pass_below_the_threshold_is_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """B2: threshold - 1 passes -> ``ok``, exit 0, nothing open yet."""

    scheduler, _orchestrator = _wedge_with_progressing_other_source(tmp_path, monkeypatch)
    for _ in range(CIRCUIT_PASSES - 1):
        scheduler.run_once()

    status, receipt, stderr = _probe_over(
        tmp_path, monkeypatch, capsys, _evidence_dir(scheduler), last_pass_now=_dt(PASS_NOW)
    )

    assert status == 0
    assert receipt["verdict"] == "ok"
    assert receipt["open"] == []
    assert [(row["reason"], row["consecutive_passes"]) for row in _tracker(_evidence_dir(scheduler))] == [
        (TRACKER_REASON, CIRCUIT_PASSES - 1)
    ]
    assert stderr.splitlines() == ["node22-scheduler-stall-health: verdict=ok"]


def test_b3_the_guard_reason_is_on_no_suppression_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B3: neither the tracker nor the probe suppresses ``blocked:permanent_failure_guard``.

    The probe's only default suppression is a reconcile reason class; the tracker
    has no suppression at all, so the real blocked row is observed and an entry
    at the shipped threshold is open.
    """

    scheduler, _orchestrator = _wedge_with_progressing_other_source(tmp_path, monkeypatch)
    evidence = scheduler.run_once().evidence

    observations = scheduler_no_progress.candidate_observations(evidence)
    assert observations.source_present is True
    assert [(item.subject_kind, item.reason) for item in observations.observations] == [("candidate", TRACKER_REASON)]
    # Shipped defaults: only the two roots are given, both under tmp_path.
    config = probe.load_config(
        {
            probe.ENV_EVIDENCE_ROOT: str(_evidence_dir(scheduler)),
            probe.ENV_RECEIPT_ROOT: str(tmp_path / "probe-receipts"),
        }
    )
    assert config.suppressed_reasons == frozenset({SUPPRESSED_REASON})
    assert config.circuit_passes == probe.DEFAULT_CIRCUIT_PASSES
    entry = probe.TrackerEntry(
        subject_kind="candidate",
        subject_id=observations.observations[0].subject_id,
        reason=TRACKER_REASON,
        consecutive_passes=config.circuit_passes,
    )
    assert probe.partition_tracker_entries(
        [entry], threshold=config.circuit_passes, suppressed_reasons=config.suppressed_reasons
    ) == ([entry], [], [])


def test_b4_the_real_tracker_counts_consecutive_blocked_passes_and_drops_the_entry_when_it_clears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B4: through ``run_once``'s own ``observe_pass`` call -- count, reason string, reset."""

    scheduler, orchestrator, repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", FAILED_CYCLE): _permanent_convert_state(FAILED_CYCLE, "CONVERT_FAILED")},
        cycles={"gfs": (FAILED_CYCLE,)},
    )
    evidence_dir = _evidence_dir(scheduler)
    counts = []
    for _ in range(4):
        result = scheduler.run_once()
        counts.append([(row["reason"], row["consecutive_passes"]) for row in _tracker(evidence_dir)])
    candidate_id = result.evidence["blocked_candidates"][0]["candidate_id"]
    assert counts == [[(TRACKER_REASON, passes)] for passes in (1, 2, 3, 4)]
    assert [(row["subject_kind"], row["subject_id"]) for row in _tracker(evidence_dir)] == [("candidate", candidate_id)]
    assert [row["subject_id"] for row in result.evidence["no_progress_circuit"]["open"]] == [candidate_id]

    # The row clears (a fresh raw-ready cycle state): the candidate converts, the entry is dropped.
    repository.states[("gfs", _dt(FAILED_CYCLE))] = _raw_ready_state(_dt(FAILED_CYCLE))
    cleared = scheduler.run_once()
    assert len(orchestrator.calls) == 1
    assert cleared.evidence["blocked_candidates"] == []
    assert _tracker(evidence_dir) == []

    # Blocked again: the count restarts at one.
    repository.states[("gfs", _dt(FAILED_CYCLE))] = _permanent_convert_state(FAILED_CYCLE, "CONVERT_FAILED")
    scheduler.run_once()
    assert [(row["reason"], row["consecutive_passes"]) for row in _tracker(evidence_dir)] == [(TRACKER_REASON, 1)]


def test_b5_the_deferred_newer_cycle_gets_no_tracker_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B5: A4's deferred cycle is a ``source_cycles`` row, not a blocked candidate -- one entry, one finding."""

    scheduler, _orchestrator, _repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", FAILED_CYCLE): _permanent_convert_state(FAILED_CYCLE, "SLURM_JOB_FAILED")},
        cycles={"gfs": (FAILED_CYCLE, NEWER_CYCLE)},
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )
    results = [scheduler.run_once() for _ in range(CIRCUIT_PASSES)]

    evidence = results[-1].evidence
    assert _deferred(evidence) == [("gfs_2026052112", DEFERRED_PRIOR)]
    blocked_id = evidence["blocked_candidates"][0]["candidate_id"]
    assert [(row["subject_id"], row["reason"]) for row in _tracker(_evidence_dir(scheduler))] == [
        (blocked_id, TRACKER_REASON)
    ]
    assert [row["subject_id"] for row in evidence["no_progress_circuit"]["open"]] == [blocked_id]


def _assert_members_reach_the_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    results: list[scheduler_module.SchedulerPassResult],
    evidence_dir: Path,
    *,
    last_pass_now: datetime,
    verdict: str,
    exit_status: int,
) -> None:
    """Every blocked member is a tracker subject; the probe gives ``verdict``; its mail names the cycle, no full id."""

    member_ids = sorted(str(row["candidate_id"]) for row in results[-1].evidence["blocked_candidates"])
    assert len(member_ids) == 3
    blocked_passes = len(results) - 1
    assert sorted(
        (row["subject_id"], row["reason"], row["consecutive_passes"]) for row in _tracker(evidence_dir)
    ) == [(subject_id, TRACKER_REASON, blocked_passes) for subject_id in member_ids]

    status, receipt, stderr = _probe_over(tmp_path, monkeypatch, capsys, evidence_dir, last_pass_now=last_pass_now)

    assert (status, receipt["verdict"]) == (exit_status, verdict)
    if exit_status:
        assert sorted((row["subject_id"], row["reason"]) for row in receipt["open"]) == [
            (subject_id, TRACKER_REASON) for subject_id in member_ids
        ]
        assert f"verdict={verdict}" in stderr
        # The stuck line names the cycle and the models, never a full subject id.
        assert not any(subject_id in stderr for subject_id in member_ids)
        assert stderr.splitlines() == [
            f"node22-scheduler-stall-health: stuck cycle={CHAIN_FAILED_CYCLE_ID} reason={TRACKER_REASON} "
            f"subjects=3 passes={blocked_passes}..{blocked_passes} e.g. model_0, model_1, model_2",
            f"node22-scheduler-stall-health: verdict={verdict} exit_code=1 "
            f"timer={probe.DEFAULT_TIMER_UNIT} service={probe.DEFAULT_SERVICE_UNIT} "
            f"runbook=docs/runbooks/production-ops/stuck-detection.md#stall-{verdict.replace('_', '-')}",
        ]
    else:
        assert receipt["open"] == []


@pytest.mark.parametrize(
    ("passes", "verdict", "exit_status"),
    [
        # Pass one ran the convert; passes two..N are blocked with nothing submitted.
        # N - 1 == both thresholds: slot 11 ``submission_stalled`` outranks the circuit.
        (CIRCUIT_PASSES + 1, "submission_stalled", 1),
        # One blocked pass below either threshold.
        (CIRCUIT_PASSES, "ok", 0),
    ],
)
def test_b6_a_cycle_with_no_override_candidate_reaches_the_tracker_and_stalls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    passes: int,
    verdict: str,
    exit_status: int,
) -> None:
    """B6: a failed cycle whose candidates are ALL default-group now reaches the tracker and the probe (#3574).

    Before #3574 step 1 such a cycle reached no lane (no tracker entry, every
    pass ``progress``, probe ``ok`` past both thresholds).  Now every member is a
    ``blocked:permanent_failure_guard`` subject; under backfill the newer cycle is
    deferred, nothing else submits, and the probe reports ``submission_stalled``.
    """

    results, _submissions, _journal, evidence_dir = _real_chain_passes(
        tmp_path,
        monkeypatch,
        members=3,
        cycles=(CHAIN_FAILED_CYCLE, NEWER_CYCLE),
        passes=passes,
        now=PASS_NOW,
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )

    assert all(probe.classify_pass(result.evidence)[0] != probe.SHAPE_PROGRESS for result in results[1:])
    _assert_members_reach_the_probe(
        tmp_path,
        monkeypatch,
        capsys,
        results,
        evidence_dir,
        last_pass_now=_dt(PASS_NOW) + timedelta(minutes=5 * (passes - 1)),
        verdict=verdict,
        exit_status=exit_status,
    )


@pytest.mark.parametrize(
    ("passes", "verdict", "exit_status"),
    [
        (OVERRIDE_PASSES, "submission_stalled", 1),
        (OVERRIDE_PASSES - 1, "ok", 0),
    ],
)
def test_b7_override_and_default_group_candidates_all_reach_the_tracker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    passes: int,
    verdict: str,
    exit_status: int,
) -> None:
    """B7: split active -- every candidate of the failed cycle is a tracker subject, whatever its cohort (#3574).

    Before #3574 step 1 only the override candidate was counted and the
    default-group re-dispatch kept every pass ``progress``, so the verdict came
    from the circuit.  Now no pass after the first submits: ``submission_stalled``.
    """

    results, _submissions, _journal, evidence_dir = _override_chain_passes(tmp_path, monkeypatch, passes=passes)

    assert any(f":{OVERRIDE_MODEL}:" in str(row["candidate_id"]) for row in results[-1].evidence["blocked_candidates"])
    _assert_members_reach_the_probe(
        tmp_path,
        monkeypatch,
        capsys,
        results,
        evidence_dir,
        last_pass_now=_dt(PASS_NOW) + timedelta(minutes=5 * (passes - 1)),
        verdict=verdict,
        exit_status=exit_status,
    )


@pytest.mark.parametrize(
    ("passes", "verdict", "exit_status"),
    [
        (CIRCUIT_PASSES + 1, "no_progress_circuit_open", 1),
        (CIRCUIT_PASSES, "ok", 0),
    ],
)
def test_b8_default_group_members_open_the_circuit_while_another_source_submits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    passes: int,
    verdict: str,
    exit_status: int,
) -> None:
    """B8 (#3574): the real gfs chain wedged at a shared-cohort convert while IFS keeps submitting.

    IFS's cycle has the failed gfs cycle's time, so backfill does not defer it
    (``test_a6``); its dispatches go to ``FakeProductionOrchestrator`` and count as
    submitted on every pass, so the passes are ``progress`` and the verdict comes
    from the circuit.
    """

    chain = _Chain(
        tmp_path,
        monkeypatch,
        members=3,
        cycles=(CHAIN_FAILED_CYCLE,),
        runtime=_Runtime(fail_stage="convert", error_code_by_stage={"convert": "SLURM_JOB_FAILED"}),
        other_source="IFS",
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )
    now = _dt(CHAIN_SINGLE_CYCLE_NOW)
    results = [chain.run(now + timedelta(minutes=5 * index))[0] for index in range(passes)]

    assert chain.other_orchestrator is not None
    assert [call["source"] for call in chain.other_orchestrator.calls] == ["IFS"] * passes
    assert all(probe.classify_pass(result.evidence)[0] == probe.SHAPE_PROGRESS for result in results)
    _assert_members_reach_the_probe(
        tmp_path,
        monkeypatch,
        capsys,
        results,
        chain.evidence_dir,
        last_pass_now=now + timedelta(minutes=5 * (passes - 1)),
        verdict=verdict,
        exit_status=exit_status,
    )


# ---------------------------------------------------------------------------
# C -- #3574 step 1: a shared cohort's convert row is its members' own
# ---------------------------------------------------------------------------

#: ``COHORT_MEMBER_ATTRIBUTED_STAGES`` before #3574 step 1.  Only readers key on the
#: set; the convert row's member list is written under its own literal
#: (``chain_forecast_orchestrator_cycle._MEMBER_RECORDING_DOWNSTREAM_STAGES``), so a
#: pass run under this value writes the journal the pre-change code wrote.
_PRE_3574_ATTRIBUTED_STAGES = frozenset({"forcing", "parse", "state_save_qc", "publish"})
UNPROVABLE = "cohort_membership_unprovable"
ABSENT = object()


@contextmanager
def _pre_3574_attribution(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    with monkeypatch.context() as patch:
        patch.setattr(scheduler_state_types, "COHORT_MEMBER_ATTRIBUTED_STAGES", _PRE_3574_ATTRIBUTED_STAGES)
        patch.setattr(file_journal_candidates, "COHORT_MEMBER_ATTRIBUTED_STAGES", _PRE_3574_ATTRIBUTED_STAGES)
        yield


def _at(minutes: int) -> datetime:
    return _dt(CHAIN_SINGLE_CYCLE_NOW) + timedelta(minutes=minutes)


def _failing_convert(error_code: str = "SLURM_JOB_FAILED") -> _Runtime:
    return _Runtime(fail_stage="convert", error_code_by_stage={"convert": error_code})


def _shared_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: _Runtime, **config: object) -> _Chain:
    """Three models, one default-group cohort, the single 00Z cycle."""

    return _Chain(tmp_path, monkeypatch, members=3, cycles=(CHAIN_FAILED_CYCLE,), runtime=runtime, **config)


def _state_evidence(result: scheduler_module.SchedulerPassResult, field: str = "candidates") -> dict[str, Mapping]:
    return {str(row["model_id"]): row["state_evidence"] for row in result.evidence[field]}


def _stages(runtime: _Runtime, submitted: int) -> list[object]:
    return [payload.get("stage") for payload in runtime.submissions[len(runtime.submissions) - submitted :]]


def _manual_retry_tool(
    journal: FileOrchestrationJournalRepository, receipt: Path, run_id: str, *, execute: bool
) -> tuple[int, dict[str, object]]:
    """``scripts/node22_manual_retry_failed_runs.py`` itself, against the test journal only."""

    argv = [
        "--journal-root",
        str(journal.root),
        "--run-id",
        run_id,
        "--reason",
        "convert input repaired",
        "--requested-by",
        "operator",
        "--output",
        str(receipt),
    ]
    exit_code = manual_retry_tool.main([*argv, "--execute"] if execute else argv)
    return exit_code, json.loads(receipt.read_text(encoding="utf-8"))


def test_c1_a_manual_retry_marker_releases_the_shared_cohort_and_its_members_resume_at_forcing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The release path, real chain: block -> the tool's marker -> retry successor -> resume at forcing.

    The convert fails once (``SLURM_JOB_FAILED``, permanent) and succeeds on any
    later attempt.  The run id handed to the tool is the one the blocked row's
    evidence names.  The retry pass stops after ``convert`` so the following pass
    shows the members' own decision; with canonical then ready they resume at
    forcing by ``resume_after_completed_stage`` -- the decision literal is
    asserted, not only that forcing was submitted.
    """

    chain = _shared_chain(
        tmp_path,
        monkeypatch,
        _Runtime(failures_before_success_by_stage={"convert": 1}, error_code_by_stage={"convert": "SLURM_JOB_FAILED"}),
    )
    assert chain.run(_at(0))[1] == 1
    blocked, submitted = chain.run(_at(5))
    (failed,) = _convert_job_rows(chain.journal)
    assert submitted == 0
    _assert_blocked_by_row(blocked, dict.fromkeys(MEMBERS, failed), reason_code="SLURM_JOB_FAILED")
    run_id = str(blocked.evidence["blocked_candidates"][0]["state_evidence"]["cohort_run_id"])

    exit_code, receipt = _manual_retry_tool(chain.journal, tmp_path / "marker.json", run_id, execute=True)
    capsys.readouterr()
    assert (exit_code, receipt["runs"][0]["outcome"]) == (0, "marked")

    released, submitted = chain.run(_at(10), terminal_stage="convert")
    assert submitted == 1
    assert released.evidence["blocked_candidates"] == []
    decisions = _state_evidence(released)
    assert sorted(decisions) == list(MEMBERS)
    assert {(evidence["decision"], evidence["reason"]) for evidence in decisions.values()} == {
        ("manual_retry", "manual_retry_requested")
    }
    assert _retry_attempt_from_basins(chain.dispatches[-1]) == 1
    rows = {str(row["job_id"]): row for row in _convert_job_rows(chain.journal)}
    successor = rows[f"{failed['job_id']}_retry_1"]
    assert (successor["model_id"], successor["status"], successor["run_id"]) == (None, "succeeded", failed["run_id"])
    assert (rows[str(failed["job_id"])]["status"], rows[str(failed["job_id"])]["retry_count"]) == (
        "permanently_failed",
        0,
    )

    chain.canonical_ready = True
    resumed, submitted = chain.run(_at(15))
    decisions = _state_evidence(resumed)
    assert sorted(decisions) == list(MEMBERS)
    assert {(evidence["reason"], evidence["restart_stage"]) for evidence in decisions.values()} == {
        ("resume_after_completed_stage", "forcing")
    }
    assert _stages(chain.runtime, submitted)[0] == "forcing"
    assert {str(row["job_id"]): row["status"] for row in _convert_job_rows(chain.journal)} == {
        str(failed["job_id"]): "permanently_failed",
        str(successor["job_id"]): "succeeded",
    }


class _SnapshotWhileConvertRuns(_Runtime):
    """Copies the journal while the convert job is in flight.

    At poll ``poll`` of the convert job the journal row is the one the
    orchestrator wrote before that poll: ``pending`` (written at submission)
    before poll 1, ``running`` before poll 2.  The Slurm double kept for the
    reader knows the job and reports it running forever, so a reader pass's
    status sync sees it still in flight.
    """

    def __init__(self, *, journal_root: Path, snapshot_root: Path, poll: int, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.journal_root = journal_root
        self.snapshot_root = snapshot_root
        self.poll = poll
        self.reader_runtime: _Runtime | None = None

    def get_job_status(self, job_id: str) -> dict[str, object]:
        job = self.jobs[job_id]
        if self.reader_runtime is None and job["stage"] == "convert" and self.poll_counts[job_id] + 1 == self.poll:
            shutil.copytree(self.journal_root, self.snapshot_root)
            reader = _Runtime(never_terminal_stage="convert")
            reader.jobs = copy.deepcopy(self.jobs)
            reader.poll_counts = dict(self.poll_counts)
            reader.submissions = copy.deepcopy(self.submissions)
            reader.next_job = self.next_job
            self.reader_runtime = reader
        return super().get_job_status(job_id)


def _in_flight_reader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, poll: int) -> _Chain:
    """A chain whose journal is the writer's journal while its shared convert job was in flight."""

    writer_root, reader_root = tmp_path / "writer", tmp_path / "reader"
    writer_root.mkdir()
    (reader_root / "workspace").mkdir(parents=True)
    runtime = _SnapshotWhileConvertRuns(
        journal_root=writer_root / "workspace" / "journal",
        snapshot_root=reader_root / "workspace" / "journal",
        poll=poll,
    )
    _shared_chain(writer_root, monkeypatch, runtime).run(_at(0))
    assert runtime.reader_runtime is not None
    return _shared_chain(reader_root, monkeypatch, runtime.reader_runtime)


IN_FLIGHT = [
    pytest.param(1, "pending", ("slurm_status_synced", 0, 0, 0), id="pending"),
    pytest.param(2, "running", ("planned", 0, 0, 0), id="running"),
]


@pytest.mark.parametrize(("poll", "journal_status", "face"), IN_FLIGHT)
def test_c2_an_in_flight_shared_cohort_convert_row_keeps_its_members_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, poll: int, journal_status: str, face: tuple[str, int, int, int]
) -> None:
    """In flight: the members are skipped ``active_slurm_job`` and nothing is dispatched -- as before #3574."""

    reader = _in_flight_reader(tmp_path, monkeypatch, poll=poll)
    (row,) = _convert_job_rows(reader.journal)
    assert (row["model_id"], row["status"]) == (None, journal_status)

    result, submitted = reader.run(_at(5))

    assert (submitted, reader.dispatches, _face(result)) == (0, [], face)
    assert result.evidence["candidates"] == [] == result.evidence["blocked_candidates"]
    skipped = result.evidence["skipped_candidates"]
    assert sorted((row["model_id"], row["reason"]) for row in skipped) == [
        (model_id, "active_slurm_job") for model_id in MEMBERS
    ]
    for skipped_row in skipped:
        assert [job["job_id"] for job in skipped_row["active_slurm_jobs"]] == [row["job_id"]]


@pytest.mark.parametrize("case", ["in_flight", "succeeded", "permanently_failed"])
def test_c3_a_journal_written_before_the_change_reads_as_the_fixture_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Deployment compatibility: rows the pre-#3574 code wrote, read by today's code.

    The writing pass runs under the pre-change attributed stages
    (``_pre_3574_attribution``); the reading pass under today's.  In flight ->
    ``active_slurm_job`` skip; succeeded -> on to forcing; failed -> members
    blocked; never a ``cohort_membership_unprovable`` block.
    """

    if case == "in_flight":
        with _pre_3574_attribution(monkeypatch):
            reader = _in_flight_reader(tmp_path, monkeypatch, poll=2)
    else:
        runtime = _failing_convert() if case == "permanently_failed" else _Runtime()
        reader = _shared_chain(tmp_path, monkeypatch, runtime)
        with _pre_3574_attribution(monkeypatch):
            reader.run(_at(0), terminal_stage="convert")
    (row,) = _convert_job_rows(reader.journal)
    assert row["model_id"] is None
    assert [member["model_id"] for member in row["cohort_members"]] == list(MEMBERS)
    reader.canonical_ready = case == "succeeded"

    result, submitted = reader.run(_at(5))

    reasons = {str(item["reason"]) for item in result.evidence["blocked_candidates"]}
    assert UNPROVABLE not in reasons
    if case == "in_flight":
        assert (submitted, reader.dispatches) == (0, [])
        assert sorted((item["model_id"], item["reason"]) for item in result.evidence["skipped_candidates"]) == [
            (model_id, "active_slurm_job") for model_id in MEMBERS
        ]
    elif case == "succeeded":
        assert {
            (model_id, evidence["reason"], evidence["restart_stage"])
            for model_id, evidence in _state_evidence(result).items()
        } == {(model_id, "resume_after_completed_stage", "forcing") for model_id in MEMBERS}
        assert _stages(reader.runtime, submitted)[0] == "forcing"
    else:
        assert submitted == 0
        _assert_blocked_by_row(result, dict.fromkeys(MEMBERS, row), reason_code="SLURM_JOB_FAILED")


def test_c4_a_transient_convert_failure_retries_and_then_blocks_both_cohort_kinds_alike(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``NODE_FAILURE`` (transient), split active: the one-model cohort is the reference.

    Both cohorts retry inside pass one -- the retry service mints ``_retry_1`` ..
    ``_retry_<max>`` successors, the attempt rises to the budget, the last row is
    ``permanently_failed`` -- and from pass two on every candidate is blocked by
    ``permanent_failure_guard`` with the transient code, naming its cohort's latest
    row.  Before #3574 step 1 only the override candidate was blocked; the shared
    cohort's members were re-dispatched at ``convert`` on every pass.
    """

    chain = _shared_chain(
        tmp_path,
        monkeypatch,
        _failing_convert("NODE_FAILURE"),
        override_model_ids=(OVERRIDE_MODEL,),
        concurrent_submit_bound=1,
    )
    runs = [chain.run(_at(5 * index)) for index in range(4)]

    budget = chain.retry_config.max_retries
    rows = _convert_job_rows(chain.journal)
    latest: dict[object, Mapping[str, object]] = {}
    for model_id in (None, OVERRIDE_MODEL):
        attempts = sorted((row for row in rows if row["model_id"] == model_id), key=lambda row: int(row["retry_count"]))
        assert [(row["status"], row["retry_count"], row["error_code"]) for row in attempts] == [
            ("failed", attempt, "NODE_FAILURE") for attempt in range(budget)
        ] + [("permanently_failed", budget, "NODE_FAILURE")]
        assert [row["job_id"] for row in attempts] == [
            str(attempts[0]["job_id"]) + "".join(f"_retry_{index}" for index in range(1, attempt + 1))
            for attempt in range(budget + 1)
        ]
        latest[model_id] = attempts[-1]
    assert [submitted for _result, submitted in runs] == [2 * (budget + 1), 0, 0, 0]
    for result, _submitted in runs[1:]:
        assert _face(result) == ("planned", 0, 0, 3)
        _assert_blocked_by_row(
            result,
            {"model_0": latest[None], "model_1": latest[None], OVERRIDE_MODEL: latest[OVERRIDE_MODEL]},
            reason_code="NODE_FAILURE",
        )
        assert {
            model_id: evidence["retry_policy"]["attempt"]
            for model_id, evidence in _state_evidence(result, "blocked_candidates").items()
        } == dict.fromkeys(MEMBERS, budget)


class _CancelledConvert(_Runtime):
    """Every convert job ends ``cancelled`` (an operator ``scancel``)."""

    def get_job_status(self, job_id: str) -> dict[str, object]:
        status = super().get_job_status(job_id)
        if status["stage"] == "convert" and status["status"] in {"failed", "succeeded"}:
            self.jobs[job_id]["status"] = status["status"] = "cancelled"
        return status


def test_c5_a_cancelled_shared_cohort_convert_row_holds_every_member_for_a_manual_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelled -> decision ``cancelled_manual_retry_required`` per member (before: re-dispatched at convert)."""

    chain = _shared_chain(tmp_path, monkeypatch, _CancelledConvert())
    runs = [chain.run(_at(5 * index)) for index in range(3)]

    (row,) = _convert_job_rows(chain.journal)
    assert (row["model_id"], row["status"]) == (None, "cancelled")
    assert [submitted for _result, submitted in runs] == [1, 0, 0]
    for result, _submitted in runs[1:]:
        assert _face(result) == ("planned", 0, 0, 3)
        assert sorted(
            (item["model_id"], item["reason"], item["state_evidence"]["decision"])
            for item in result.evidence["blocked_candidates"]
        ) == [
            (model_id, "manual_retry_required_after_cancelled", "cancelled_manual_retry_required")
            for model_id in MEMBERS
        ]
        for item in result.evidence["blocked_candidates"]:
            # #3600: the cancelled rung names the cancelled row and the run to mark;
            # ``identity.run_id`` stays the candidate's own run id.
            evidence = item["state_evidence"]
            assert evidence["pipeline_job_id"] == row["job_id"]
            assert evidence["cohort_run_id"] == row["run_id"]
            assert evidence["identity"]["run_id"] == f"fcst_gfs_2026052100_{item['model_id']}"
            assert evidence["identity"]["run_id"] != evidence["cohort_run_id"]


def test_c6_a_succeeded_shared_cohort_convert_row_lets_its_members_continue_at_forcing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: convert succeeded, no later stage row -> each member continues at forcing, as before #3574.

    A convert success completes nothing: the decision is the resume, not a
    terminal skip.  The pass face is this harness's (its forcing double leaves
    no forcing version for two of the three models), identical before and after.
    """

    chain = _shared_chain(tmp_path, monkeypatch, _Runtime())
    first, submitted = chain.run(_at(0), terminal_stage="convert")
    assert (_face(first), submitted) == (("submitted", 3, 0, 0), 1)
    (row,) = _convert_job_rows(chain.journal)
    assert (row["model_id"], row["status"]) == (None, "succeeded")
    chain.canonical_ready = True

    result, submitted = chain.run(_at(5))

    assert {
        (model_id, evidence["decision"], evidence["reason"], evidence["restart_stage"])
        for model_id, evidence in _state_evidence(result).items()
    } == {(model_id, "retry_after_completed_stage", "resume_after_completed_stage", "forcing") for model_id in MEMBERS}
    assert _stages(chain.runtime, submitted) == ["forcing", "forecast", "state_save_qc"]
    assert _face(result) == ("submission_failed", 0, 3, 0)


def _pass_decisions(result: scheduler_module.SchedulerPassResult) -> list[tuple[object, ...]]:
    return sorted(
        (
            field,
            row.get("model_id"),
            row.get("reason"),
            (row.get("state_evidence") or {}).get("decision"),
            (row.get("state_evidence") or {}).get("reason"),
            (row.get("state_evidence") or {}).get("restart_stage"),
        )
        for field in ("candidates", "blocked_candidates", "skipped_candidates")
        for row in result.evidence[field]
    )


def test_c7_the_happy_path_changes_only_in_the_member_convert_row_becoming_authoritative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Happy path, real chain, run twice: under the pre-#3574 stage set and under today's.

    Decisions, submissions and pass faces are identical pass by pass (the faces
    are this harness's, see ``test_c6``).  The WHOLE ``state_evidence`` of every
    candidate is diffed recursively, pass by pass.  Two normalisations only: a
    timestamp string inside this test's wall-clock window (the journal's
    ``created_at`` / ``updated_at``) reads as ``<wall-clock>``, and
    ``legacy_non_authoritative`` is compared as a set (its positions shift when
    an entry leaves).  The exact difference: on passes two and three the member
    convert row -- ``pipeline_jobs[0]``, the cohort's model-less convert row --
    leaves ``legacy_non_authoritative`` and its ``source`` / ``cycle_time``
    appear under ``compared``; pass one differs in nothing.

    The chain does not reach a terminal success here: the run-tree copyback after
    ``state_save_qc`` fails (``OBJECT_STORE_COPYBACK_REFERENCED_TREE_MISSING`` --
    the Slurm double writes no forcing / model-package trees), the harness's
    ``submission_failed`` face of ``test_c6``.
    """

    window_start = datetime.now(UTC)

    Runs = list[tuple[scheduler_module.SchedulerPassResult, int]]

    def _passes(root: Path, *, pre_change: bool) -> tuple[_Chain, Runs]:
        root.mkdir()
        chain = _shared_chain(root, monkeypatch, _Runtime())
        runs = []
        for index in range(3):
            if pre_change:
                with _pre_3574_attribution(monkeypatch):
                    runs.append(chain.run(_at(5 * index)))
            else:
                runs.append(chain.run(_at(5 * index)))
        return chain, runs

    _old_chain, before = _passes(tmp_path / "before", pre_change=True)
    chain, after = _passes(tmp_path / "after", pre_change=False)
    window_end = datetime.now(UTC)

    def _flat(value: object, path: str = "") -> dict[str, object]:
        if isinstance(value, Mapping):
            items = value.items()
        elif isinstance(value, list) and path.endswith("legacy_non_authoritative"):
            return {f"{path}.{entry}": True for entry in value} or {path: "<empty>"}
        elif isinstance(value, list):
            items = ((f"[{index}]", item) for index, item in enumerate(value))
        else:
            if isinstance(value, str):
                with contextlib.suppress(ValueError):
                    if window_start <= datetime.fromisoformat(value.replace("Z", "+00:00")) <= window_end:
                        return {path: "<wall-clock>"}
            return {path: value}
        flat: dict[str, object] = {}
        for key, item in items:
            key = str(key)
            flat.update(_flat(item, f"{path}{key}" if key.startswith("[") or not path else f"{path}.{key}"))
        return flat

    def _evidence(result: scheduler_module.SchedulerPassResult) -> dict[tuple[str, str], dict[str, object]]:
        return {
            (field, str(row.get("model_id"))): _flat(row.get("state_evidence") or {})
            for field in ("candidates", "blocked_candidates", "skipped_candidates")
            for row in result.evidence[field]
        }

    assert [(_face(result), submitted) for result, submitted in after] == [
        (("submission_failed", 0, 3, 0), 4),
        (("planned", 0, 0, 2), 0),
        (("planned", 0, 0, 2), 0),
    ]
    assert [(_face(result), submitted) for result, submitted in before] == [
        (_face(result), submitted) for result, submitted in after
    ]
    assert [_pass_decisions(result) for result, _ in before] == [_pass_decisions(result) for result, _ in after]
    (convert_row,) = _convert_job_rows(chain.journal)
    moved = {
        "production_identity_validation.compared.pipeline_jobs[0].cycle_time",
        "production_identity_validation.compared.pipeline_jobs[0].source",
        "production_identity_validation.legacy_non_authoritative.pipeline_jobs[0]",
    }
    for index, ((old, _), (new, _)) in enumerate(zip(before, after, strict=True)):
        old_evidence, new_evidence = _evidence(old), _evidence(new)
        assert sorted(old_evidence) == sorted(new_evidence)
        assert old_evidence
        for key, new_flat in new_evidence.items():
            old_flat = old_evidence[key]
            differing = {
                path
                for path in old_flat.keys() | new_flat.keys()
                if old_flat.get(path, ABSENT) != new_flat.get(path, ABSENT)
            }
            assert differing == (set() if index == 0 else moved), (index, key)
            if index:
                assert "production_identity_validation.legacy_non_authoritative.pipeline_jobs[0]" not in new_flat
                compared = "production_identity_validation.compared.pipeline_jobs[0]"
                assert (new_flat[f"{compared}.source"], new_flat[f"{compared}.cycle_time"]) == (
                    "gfs",
                    CHAIN_FAILED_CYCLE,
                )
                assert (new_flat["pipeline_jobs[0].stage"], new_flat["pipeline_jobs[0].job_id"]) == (
                    "convert",
                    convert_row["job_id"],
                )
                assert (new_flat["pipeline_jobs[0].run_id"], new_flat["pipeline_jobs[0].status"]) == (
                    convert_row["run_id"],
                    "succeeded",
                )
                assert convert_row["model_id"] is None
                assert "pipeline_jobs[0].model_id" not in new_flat


def _seeded_chain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    rows: Callable[[dict[str, object]], list[dict[str, object]]],
    runtime: _Runtime,
) -> tuple[_Chain, list[dict[str, object]]]:
    """A chain whose journal holds only convert rows derived from the one a real pass wrote.

    A real pass (convert permanently failed) writes the shared cohort's row in a
    template journal; ``rows`` turns it into the historical or damaged shapes
    under test, which go into a fresh journal through ``upsert_pipeline_job`` --
    the way ``tests/test_cohort_membership_attribution.py`` seeds historical rows.
    """

    (tmp_path / "template").mkdir()
    (tmp_path / "seeded").mkdir()
    template = _shared_chain(tmp_path / "template", monkeypatch, _failing_convert())
    template.run(_at(0))
    (row,) = _convert_job_rows(template.journal)
    chain = _shared_chain(tmp_path / "seeded", monkeypatch, runtime)
    chain.journal.ensure_forecast_cycle(source_id="gfs", cycle_time=_dt(CHAIN_FAILED_CYCLE))
    for seeded in rows(row):
        chain.journal.upsert_pipeline_job(seeded)
    return chain, _convert_job_rows(chain.journal)


def _without_members(row: dict[str, object]) -> list[dict[str, object]]:
    """The row as the pre-#2546 writer stored it: no ``cohort_members``."""

    return [{key: value for key, value in row.items() if key != "cohort_members"}]


def _with_incomplete_members(row: dict[str, object]) -> dict[str, object]:
    members = [dict(member) for member in row["cohort_members"]]
    members[-1]["model_id"] = ""
    return {**row, "cohort_members": members}


def _with_member_success(row: dict[str, object]) -> list[dict[str, object]]:
    """The incomplete failed row, then a ``member`` success of a later convert attempt of the same cohort."""

    success_job_id = f"{row['job_id']}_retry_1"
    return [
        _with_incomplete_members(row),
        {
            **row,
            "job_id": success_job_id,
            "idempotency_key": f"{success_job_id}:convert",
            "status": "succeeded",
            "retry_count": 1,
            "error_code": None,
            "error_message": None,
            "slurm_job_id": "2999",
            "exit_code": 0,
            "previous_job_id": row["job_id"],
            "submitted_at": "2026-05-01T01:00:00Z",
            "started_at": "2026-05-01T01:01:00Z",
            "finished_at": "2026-05-01T01:02:00Z",
        },
    ]


def test_c8_a_sibling_cohorts_failed_convert_row_does_not_reach_the_override_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``non_member``: only the shared cohort's convert fails; the override candidate's decision is unchanged."""

    class _SharedConvertFails(_Runtime):
        def get_job_status(self, job_id: str) -> dict[str, object]:
            self.fail_stage = "convert" if "_cohort_" in str(self.jobs[job_id]["run_id"]) else None
            return super().get_job_status(job_id)

    chain = _shared_chain(
        tmp_path,
        monkeypatch,
        _SharedConvertFails(error_code_by_stage={"convert": "SLURM_JOB_FAILED"}),
        override_model_ids=(OVERRIDE_MODEL,),
        concurrent_submit_bound=1,
    )
    chain.run(_at(0))
    rows = {str(row["model_id"]): row for row in _convert_job_rows(chain.journal)}
    assert {model_id: row["status"] for model_id, row in rows.items()} == {
        "None": "permanently_failed",
        OVERRIDE_MODEL: "succeeded",
    }

    result, _submitted = chain.run(_at(5))

    override_rows = [row for row in _pass_decisions(result) if row[1] == OVERRIDE_MODEL]
    assert override_rows == OVERRIDE_AFTER_SIBLING_FAILURE
    assert sorted(
        (row["model_id"], row["reason"])
        for row in result.evidence["blocked_candidates"]
        if row["model_id"] != OVERRIDE_MODEL
    ) == [("model_0", GUARD), ("model_1", GUARD)]


#: The override candidate's decision on the pass after its own cohort succeeded
#: and the sibling (shared) cohort's convert failed -- identical before #3574.
OVERRIDE_AFTER_SIBLING_FAILURE = [
    ("skipped_candidates", OVERRIDE_MODEL, "terminal_hydro_success", "skip_terminal", None, None)
]


def test_c9_a_convert_row_that_records_no_members_keeps_its_pre_change_decisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``unwitnessed`` (pre-#2546 row): unattributed; each pass re-dispatches the members, as before #3574."""

    chain, (row,) = _seeded_chain(tmp_path, monkeypatch, rows=_without_members, runtime=_failing_convert())
    assert row.get("cohort_members") in (None, [])

    runs = [chain.run(_at(5 * index)) for index in range(2)]

    assert [(_face(result), submitted) for result, submitted in runs] == [(("submitted_partial", 3, 3, 0), 0)] * 2
    for result, _submitted in runs:
        assert result.evidence["blocked_candidates"] == []
        assert sorted(
            (model_id, evidence.get("decision"), evidence.get("restart_stage"))
            for model_id, evidence in _state_evidence(result).items()
        ) == [(model_id, None, "convert") for model_id in MEMBERS]


def test_c10_a_permanently_failed_convert_row_with_incomplete_membership_blocks_as_unprovable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``incomplete``: ``cohort_membership_unprovable`` for every candidate (as other stages; before and after)."""

    chain, (row,) = _seeded_chain(
        tmp_path, monkeypatch, rows=lambda row: [_with_incomplete_members(row)], runtime=_failing_convert()
    )

    result, submitted = chain.run(_at(5))

    assert (submitted, _face(result)) == (0, ("planned", 0, 0, 3))
    blocked = _state_evidence(result, "blocked_candidates")
    assert sorted(blocked) == list(MEMBERS)
    for evidence in blocked.values():
        assert (evidence["reason"], evidence["stage"]) == (UNPROVABLE, "convert")
        assert (evidence["pipeline_job_id"], evidence["cohort_run_id"]) == (row["job_id"], row["run_id"])


def test_c11_a_members_succeeded_convert_row_releases_an_unprovable_convert_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New with #3574 step 1: a ``member`` convert success is the candidate's own, so it outranks the unprovable row.

    Before, the success was not the members' (convert was not attributed) and every
    member stayed blocked ``cohort_membership_unprovable``.  The success completes
    nothing: the members resume at forcing.
    """

    chain, rows = _seeded_chain(tmp_path, monkeypatch, rows=_with_member_success, runtime=_Runtime())
    assert sorted(str(row["status"]) for row in rows) == ["permanently_failed", "succeeded"]
    chain.canonical_ready = True

    result, submitted = chain.run(_at(5))

    assert result.evidence["blocked_candidates"] == []
    assert {
        (model_id, evidence["reason"], evidence["restart_stage"])
        for model_id, evidence in _state_evidence(result).items()
    } == {(model_id, "resume_after_completed_stage", "forcing") for model_id in MEMBERS}
    assert _stages(chain.runtime, submitted)[0] == "forcing"


def test_c12_a_partially_failed_member_convert_row_is_attributed_to_no_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A member row that ended partially with no per-task outcomes is ``unknown`` and attributed to nobody.

    ``file_journal_candidates`` computes that outcome only for the attributed
    stages (its by-value import of the stage set), so this pins that the import
    follows the set: the members are re-dispatched exactly as for an unattributed
    row, never blocked by it.
    """

    chain, (row,) = _seeded_chain(
        tmp_path,
        monkeypatch,
        rows=lambda row: [{**row, "status": "partially_failed"}],
        runtime=_failing_convert(),
    )
    assert row["status"] == "partially_failed"

    result, _submitted = chain.run(_at(5))

    assert result.evidence["blocked_candidates"] == []
    assert sorted(
        (model_id, evidence.get("decision"), evidence.get("restart_stage"))
        for model_id, evidence in _state_evidence(result).items()
    ) == [(model_id, None, "convert") for model_id in MEMBERS]


def test_c13_a_model_added_after_the_failure_converts_in_its_own_cohort_while_the_members_stay_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Membership change after a permanent failure (#3574 residual).

    The recorded members stay blocked until a manual retry; the new model is
    ``non_member`` of that row and is dispatched alone, so its own one-model
    convert runs.  Before #3574 step 1 all four were dispatched and the whole new
    cohort converted afresh.
    """

    chain = _shared_chain(tmp_path, monkeypatch, _failing_convert())
    chain.run(_at(0))
    (failed,) = _convert_job_rows(chain.journal)
    chain.model_ids.append("model_3")

    result, submitted = chain.run(_at(5))

    assert submitted == 1
    _assert_blocked_by_row(result, dict.fromkeys(MEMBERS, failed), reason_code="SLURM_JOB_FAILED")
    assert sorted(_state_evidence(result)) == ["model_3"]
    assert sorted((str(row["model_id"]), row["status"]) for row in _convert_job_rows(chain.journal)) == [
        ("None", "permanently_failed"),
        ("model_3", "permanently_failed"),
    ]


def test_c14_the_tool_previews_the_run_id_each_blocked_row_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--run-id`` accepts both evidence-named run ids (shared and one-model cohort), preview only.

    The preview names the very row the blocked evidence names and writes nothing:
    the next pass blocks the same way.
    """

    results, _submissions, journal, _evidence = _override_chain_passes(tmp_path, monkeypatch, passes=2)
    blocked = _state_evidence(results[-1], "blocked_candidates")
    assert sorted(blocked) == list(MEMBERS)
    run_ids = sorted({str(evidence["cohort_run_id"]) for evidence in blocked.values()})
    assert len(run_ids) == 2

    for index, run_id in enumerate(run_ids):
        exit_code, receipt = _manual_retry_tool(journal, tmp_path / f"preview-{index}.json", run_id, execute=False)
        (entry,) = receipt["runs"]
        named = {str(e["pipeline_job_id"]) for e in blocked.values() if e["cohort_run_id"] == run_id}
        assert (exit_code, entry["outcome"], entry["preview"]["decision"]) == (0, "preview_only", "would_mark")
        assert {entry["preview"]["job_id"]} == named
    capsys.readouterr()

    again, submitted = _Chain(
        tmp_path,
        monkeypatch,
        members=3,
        cycles=(CHAIN_FAILED_CYCLE, NEWER_CYCLE),
        runtime=_failing_convert(),
        override_model_ids=(OVERRIDE_MODEL,),
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
        concurrent_submit_bound=1,
    ).run(_dt(PASS_NOW) + timedelta(minutes=10))
    assert submitted == 0
    assert _state_evidence(again, "blocked_candidates").keys() == blocked.keys()
    assert {model_id: e["reason"] for model_id, e in _state_evidence(again, "blocked_candidates").items()} == {
        model_id: GUARD for model_id in MEMBERS
    }


def test_c15_after_a_failed_manual_retry_the_evidence_names_the_successor_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The original convert row failed, its manual-retry successor failed too: the latest row is named."""

    chain = _shared_chain(tmp_path, monkeypatch, _failing_convert())
    chain.run(_at(0))
    blocked, _submitted = chain.run(_at(5))
    (original,) = _convert_job_rows(chain.journal)
    run_id = str(blocked.evidence["blocked_candidates"][0]["state_evidence"]["cohort_run_id"])
    assert _manual_retry_tool(chain.journal, tmp_path / "marker.json", run_id, execute=True)[0] == 0
    capsys.readouterr()

    assert chain.run(_at(10))[1] == 1
    result, submitted = chain.run(_at(15))

    rows = {str(row["job_id"]): row for row in _convert_job_rows(chain.journal)}
    successor = rows[f"{original['job_id']}_retry_1"]
    assert (successor["status"], successor["run_id"]) == ("permanently_failed", original["run_id"])
    assert submitted == 0
    _assert_blocked_by_row(result, dict.fromkeys(MEMBERS, successor), reason_code="SLURM_JOB_FAILED")
    assert {
        model_id: evidence["retry_policy"]["attempt"]
        for model_id, evidence in _state_evidence(result, "blocked_candidates").items()
    } == dict.fromkeys(MEMBERS, 1)


@pytest.mark.parametrize(
    ("status", "error_code", "retry_count", "reason"),
    [
        ("permanently_failed", "SLURM_JOB_FAILED", 0, GUARD),
        ("failed", "NODE_FAILURE", 3, "retry_limit_exhausted"),
        ("failed", "POLICY_BLOCKED", 0, "policy_blocked"),
    ],
)
def test_c16_every_permanent_failure_reason_names_the_failed_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, error_code: str, retry_count: int, reason: str
) -> None:
    """All three reasons of the permanent-failure rung carry ``pipeline_job_id`` / ``cohort_run_id`` (injected state).

    ``retry_limit_exhausted`` and ``policy_blocked`` are not reached by the real
    chain (the retry service marks a used-up row ``permanently_failed``), so the
    state is injected as ``test_a1`` injects it.
    """

    state = _permanent_convert_state(FAILED_CYCLE, error_code)
    job = {**state["pipeline_jobs"][0], "status": status, "retry_count": retry_count}
    state.update(pipeline_status=status, retry_count=retry_count, pipeline_jobs=[job])
    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch, tmp_path, states={("gfs", FAILED_CYCLE): state}, cycles={"gfs": (FAILED_CYCLE,)}
    )

    result = scheduler.run_once()

    assert orchestrator.calls == []
    (row,) = result.evidence["blocked_candidates"]
    evidence = row["state_evidence"]
    assert (row["reason"], evidence["decision"], evidence["reason"]) == (reason, "permanent_failure", reason)
    assert (evidence["pipeline_job_id"], evidence["cohort_run_id"]) == (job["job_id"], job["run_id"])
    assert str(job["run_id"]).startswith("cycle_gfs_")


def test_c17_a_row_of_a_non_cycle_run_names_no_cohort_run_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``cohort_run_id`` only for a ``cycle_<source>_<stamp>_...`` run; ``pipeline_job_id`` always."""

    state = _permanent_convert_state(FAILED_CYCLE, "CONVERT_FAILED")
    job = {**state["pipeline_jobs"][0], "run_id": "fcst_gfs_2026052106_model_a", "job_id": "job_fcst_convert"}
    state["pipeline_jobs"] = [job]
    scheduler, _orchestrator, _repository = _scheduler(
        monkeypatch, tmp_path, states={("gfs", FAILED_CYCLE): state}, cycles={"gfs": (FAILED_CYCLE,)}
    )

    (row,) = scheduler.run_once().evidence["blocked_candidates"]

    assert row["state_evidence"]["pipeline_job_id"] == "job_fcst_convert"
    assert "cohort_run_id" not in row["state_evidence"]


def test_c17_a_row_of_a_bare_cycle_run_names_it_as_the_cohort_run_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The positive boundary of ``test_c17``: the bare ``cycle_<source>_<stamp>`` run id, no suffix, is named."""

    state = _permanent_convert_state(FAILED_CYCLE, "CONVERT_FAILED")
    run_id = f"cycle_gfs_{format_cycle_time(_dt(FAILED_CYCLE))}"
    assert run_id == "cycle_gfs_2026052106"
    job = {**state["pipeline_jobs"][0], "run_id": run_id, "job_id": f"job_{run_id}_convert"}
    state["pipeline_jobs"] = [job]
    scheduler, _orchestrator, _repository = _scheduler(
        monkeypatch, tmp_path, states={("gfs", FAILED_CYCLE): state}, cycles={"gfs": (FAILED_CYCLE,)}
    )

    (row,) = scheduler.run_once().evidence["blocked_candidates"]

    assert row["reason"] == GUARD
    assert (row["state_evidence"]["pipeline_job_id"], row["state_evidence"]["cohort_run_id"]) == (
        "job_cycle_gfs_2026052106_convert",
        "cycle_gfs_2026052106",
    )


def _no_failed_convert_row(job: dict[str, object]) -> list[dict[str, object]]:
    return []


def _only_another_stages_failed_row(job: dict[str, object]) -> list[dict[str, object]]:
    """The convert row succeeded; the only failed row is a later forcing row of a cycle-scope run."""

    return [
        {**job, "status": "succeeded", "error_code": None},
        {
            **job,
            "job_id": "job_cycle_gfs_2026052106_convert_model_a_forcing",
            "job_type": "produce_forcing_array",
            "stage": "forcing",
            "status": "permanently_failed",
            "error_code": "NODE_FAILURE",
            "updated_at": "2026-05-21T06:30:00Z",
        },
    ]


@pytest.mark.parametrize("jobs", [_no_failed_convert_row, _only_another_stages_failed_row])
def test_c23_no_failed_row_of_the_failed_stage_names_neither_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: Callable[[dict[str, object]], list[dict[str, object]]]
) -> None:
    """The state says convert failed permanently but holds no failed convert row (injected).

    The guard still blocks; neither key is written -- not as ``None``, and not
    taken from another stage's failed row.
    """

    state = _permanent_convert_state(FAILED_CYCLE, "CONVERT_FAILED")
    (job,) = state["pipeline_jobs"]
    state["pipeline_jobs"] = jobs(job)
    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch, tmp_path, states={("gfs", FAILED_CYCLE): state}, cycles={"gfs": (FAILED_CYCLE,)}
    )

    result = scheduler.run_once()

    assert orchestrator.calls == []
    assert result.evidence["candidates"] == []
    (row,) = result.evidence["blocked_candidates"]
    evidence = row["state_evidence"]
    assert (row["reason"], evidence["decision"], evidence["stage"]) == (GUARD, "permanent_failure", "convert")
    assert "pipeline_job_id" not in evidence
    assert "cohort_run_id" not in evidence


def test_c18_a_shared_cohort_convert_row_still_failed_at_the_retry_limit_blocks_every_member(tmp_path: Path) -> None:
    """``retry_limit_exhausted`` for a model-less member row (injected: the real chain marks such a row permanent).

    The real orchestrator writes the shared cohort's failed convert row (no retry
    service, so it stays ``failed``); it is re-written with its attempt at the
    limit the decision reads (``retry_limit=1``).
    """

    root = tmp_path / "journal"
    convert_members._run_unit(
        root,
        tmp_path / "unit",
        FakeCycleSlurmClient(fail_stage="convert", error_code_by_stage={"convert": "NODE_FAILURE"}),
        convert_members._DEFAULT,
    )
    rows = convert_members._convert_rows(root)
    (row,) = rows.values()
    assert (row["model_id"], row["status"], row["retry_count"]) == (None, "failed", 0)
    FileOrchestrationJournalRepository(root).upsert_pipeline_job({**row, "retry_count": 1})

    for candidate in convert_members._DEFAULT:
        decision, _state = convert_members._decision(root, candidate)
        assert decision is not None
        assert (decision.action, decision.reason, decision.evidence["decision"]) == (
            "blocked",
            "retry_limit_exhausted",
            "permanent_failure",
        )
        assert decision.evidence["failure"]["reason_code"] == "NODE_FAILURE"
        assert (decision.evidence["pipeline_job_id"], decision.evidence["cohort_run_id"]) == (
            row["job_id"],
            row["run_id"],
        )


SIZE_MEMBERS = 132
#: The probe's read caps (``scripts/node22_scheduler_stall_health.py``).
TRACKER_CAP = probe.MAX_TRACKER_BYTES
EVIDENCE_CAP = probe.MAX_EVIDENCE_BYTES


def _written_blocked_rows(result: scheduler_module.SchedulerPassResult) -> tuple[dict[str, object], list[dict]]:
    assert result.artifact_path is not None
    written = json.loads(Path(result.artifact_path).read_text(encoding="utf-8"))
    return written, written["blocked_candidates"]


def test_c19_a_132_member_cohort_stays_within_the_tracker_and_evidence_caps_and_summarizes_with_its_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Production size: 132 members of one shared cohort, convert permanently failed.

    Three passes: every member becomes a tracker subject; the tracker stays below
    a quarter of the probe's cap and each pass's evidence below half of its cap
    (measured about 41 KB and 2 MB, indent-2), the passes are written
    unsummarized, and every WRITTEN blocked row names the failed row.  A fourth
    pass with the byte cap lowered below that size is summarized by the
    non-blocking tier, and every summarized blocked row still carries both keys.
    """

    chain = _Chain(
        tmp_path, monkeypatch, members=SIZE_MEMBERS, cycles=(CHAIN_FAILED_CYCLE,), runtime=_failing_convert()
    )
    runs = [chain.run(_at(5 * index)) for index in range(3)]

    (row,) = _convert_job_rows(chain.journal)
    assert [submitted for _result, submitted in runs] == [1, 0, 0]
    tracker_bytes = (chain.evidence_dir / scheduler_no_progress.STATE_FILENAME).stat().st_size
    assert len(_tracker(chain.evidence_dir)) == SIZE_MEMBERS
    assert tracker_bytes < TRACKER_CAP // 4
    for result, _submitted in runs[1:]:
        written, blocked = _written_blocked_rows(result)
        assert Path(result.artifact_path).stat().st_size < EVIDENCE_CAP // 2
        assert "evidence_compaction" not in written
        assert len(blocked) == SIZE_MEMBERS
        for item in blocked:
            assert (item["state_evidence"]["pipeline_job_id"], item["state_evidence"]["cohort_run_id"]) == (
                row["job_id"],
                row["run_id"],
            )
    full_bytes = Path(runs[-1][0].artifact_path).stat().st_size
    print(f"\n#3574 size: tracker={tracker_bytes} B evidence={full_bytes} B")

    monkeypatch.setattr("services.orchestrator.scheduler.MAX_EVIDENCE_BYTES", full_bytes // 2)
    summarized, _submitted = chain.run(_at(15))

    written, blocked = _written_blocked_rows(summarized)
    assert written["evidence_compaction"]["mode"] == "non_blocking_summary"
    assert "limit" not in written
    assert len(blocked) == SIZE_MEMBERS
    for item in blocked:
        assert "state_evidence" not in item
        assert (item["reason"], item["pipeline_job_id"], item["cohort_run_id"]) == (GUARD, row["job_id"], row["run_id"])


def test_c20_a_summarized_pass_keeps_the_failed_row_on_every_blocked_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the byte cap lowered so the non-blocking summary tier applies, both keys sit at each row's top level."""

    chain = _shared_chain(tmp_path, monkeypatch, _failing_convert())
    chain.run(_at(0))
    (row,) = _convert_job_rows(chain.journal)
    full, _submitted = chain.run(_at(5))
    full_bytes = Path(full.artifact_path).stat().st_size
    monkeypatch.setattr("services.orchestrator.scheduler.MAX_EVIDENCE_BYTES", full_bytes // 2)

    summarized, _submitted = chain.run(_at(10))

    written, blocked = _written_blocked_rows(summarized)
    assert written["evidence_compaction"]["mode"] == "non_blocking_summary"
    assert "limit" not in written
    assert written["status"] == full.status
    assert sorted(item["model_id"] for item in blocked) == list(MEMBERS)
    for item in blocked:
        assert "state_evidence" not in item
        assert (item["reason"], item["pipeline_job_id"], item["cohort_run_id"]) == (GUARD, row["job_id"], row["run_id"])


def _later(timestamp: object, minutes: int) -> str:
    return (_dt(str(timestamp)) + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def _forcing_failing_runtime(members: int) -> _Runtime:
    return _Runtime(fail_stage="forcing", array_results_by_stage={"forcing": ["failed"] * members})


def _convert_success_then_forcing_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, members: int
) -> tuple[dict[str, object], list[dict[str, object]]]:
    """The convert row and ALL forcing rows a real pass writes when the cohort's forcing fails permanently.

    The forcing failure is retried inline, so there are several forcing rows (the
    base row, then ``_retry_1`` .. ``_retry_<max>``, each naming its predecessor in
    ``previous_job_id``); the last is ``permanently_failed``.
    """

    (tmp_path / "template").mkdir()
    template = _Chain(
        tmp_path / "template",
        monkeypatch,
        members=members,
        cycles=(CHAIN_FAILED_CYCLE,),
        runtime=_forcing_failing_runtime(members),
    )
    template.run(_at(0))
    rows = FileOrchestrationJournalRepository(template.journal.root).query_pipeline_jobs_by_cycle(
        CHAIN_FAILED_CYCLE_ID
    )
    assert sorted({str(row["stage"]) for row in rows}) == ["convert", "forcing"]
    (convert,) = [dict(row) for row in rows if row["stage"] == "convert"]
    forcing = [dict(row) for row in rows if row["stage"] == "forcing"]
    assert len(forcing) == 1 + template.retry_config.max_retries
    assert [row["status"] for row in forcing] == ["failed"] * (len(forcing) - 1) + ["permanently_failed"]
    assert convert["status"] == "succeeded"
    assert (convert["model_id"] is None) is (members > 1)
    return convert, forcing


def _forcing_failing_chain(
    root: Path, monkeypatch: pytest.MonkeyPatch, *, members: int, rows: tuple[dict[str, object], ...]
) -> _Chain:
    root.mkdir()
    chain = _Chain(
        root, monkeypatch, members=members, cycles=(CHAIN_FAILED_CYCLE,), runtime=_forcing_failing_runtime(members)
    )
    chain.journal.ensure_forecast_cycle(source_id="gfs", cycle_time=_dt(CHAIN_FAILED_CYCLE))
    for row in rows:
        chain.journal.upsert_pipeline_job(row)
    seeded = FileOrchestrationJournalRepository(chain.journal.root).query_pipeline_jobs_by_cycle(CHAIN_FAILED_CYCLE_ID)
    assert sorted(str(row["job_id"]) for row in seeded) == sorted(str(row["job_id"]) for row in rows)
    job_ids = {str(row["job_id"]) for row in seeded}
    assert {str(row["previous_job_id"]) for row in seeded if row.get("previous_job_id")} <= job_ids
    chain.canonical_ready = True
    return chain


def _forcing_failed_then_convert_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, members: int, newer_than_forcing: bool
) -> _Chain:
    """A cohort whose forcing failed permanently after its convert succeeded, plus a second convert success.

    A real pass writes the convert success and the forcing failure (every forcing
    attempt row) in a template journal; a seeded journal holds all of them plus a
    later convert attempt of the same cohort that succeeded (a restart from
    convert, as a marker on an upstream failure can cause), its row recording the
    same members.  With ``newer_than_forcing`` its ``submitted_at`` /
    ``finished_at`` / ``updated_at`` are all later than every forcing row's;
    without (the original geometry), only its ``submitted_at`` is later than the
    permanently failed forcing row's -- ``finished_at`` / ``updated_at`` are older.
    """

    convert, forcing_rows = _convert_success_then_forcing_failure(tmp_path, monkeypatch, members=members)
    forcing = forcing_rows[-1]
    rerun_job_id = f"{convert['job_id']}_rerun"
    rerun = {
        **convert,
        "job_id": rerun_job_id,
        "idempotency_key": f"{rerun_job_id}:convert",
        "slurm_job_id": "2999",
        "submitted_at": "2026-05-01T02:00:00Z",
        "started_at": "2026-05-01T02:01:00Z",
        "finished_at": "2026-05-01T02:02:00Z",
    }
    if newer_than_forcing:
        newest = max(str(row[key]) for row in forcing_rows for key in ("submitted_at", "finished_at", "updated_at"))
        rerun.update(
            submitted_at=_later(newest, 1),
            started_at=_later(newest, 2),
            finished_at=_later(newest, 3),
            updated_at=_later(newest, 4),
            created_at=_later(newest, 1),
        )
    chain = _forcing_failing_chain(
        tmp_path / "seeded", monkeypatch, members=members, rows=(convert, *forcing_rows, rerun)
    )
    (stored,) = [row for row in _convert_job_rows(chain.journal) if row["job_id"] == rerun_job_id]
    assert {
        key: _dt(str(stored[key])) > _dt(str(forcing[key])) for key in ("submitted_at", "finished_at", "updated_at")
    } == (
        dict.fromkeys(("submitted_at", "finished_at", "updated_at"), True)
        if newer_than_forcing
        else {"submitted_at": True, "finished_at": False, "updated_at": False}
    )
    return chain


@pytest.mark.parametrize("members", [len(MEMBERS), 1], ids=["shared", "one_model"])
def test_c21_a_member_convert_success_older_than_the_forcing_failure_keeps_the_members_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, members: int
) -> None:
    """A second convert success whose row is older than the forcing failure completes nothing: GUARD on forcing.

    Both cohort kinds decide alike, before and after #3574 step 1.
    """

    chain = _forcing_failed_then_convert_rerun(tmp_path, monkeypatch, members=members, newer_than_forcing=False)

    result, submitted = chain.run(_at(5))

    assert submitted == 0
    assert result.evidence["skipped_candidates"] == []
    blocked = _state_evidence(result, "blocked_candidates")
    assert sorted(blocked) == list(chain.model_ids)
    assert {(evidence["reason"], evidence["stage"]) for evidence in blocked.values()} == {(GUARD, "forcing")}


@pytest.mark.parametrize("members", [len(MEMBERS), 1], ids=["shared", "one_model"])
def test_c21_a_member_convert_success_newer_than_the_forcing_failure_restarts_both_cohort_kinds_at_forcing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, members: int
) -> None:
    """A convert success newer in every timestamp than the forcing failure: both cohort kinds restart at forcing.

    Not a block: ``retry_after_completed_stage`` from forcing, only forcing
    reaches Slurm (the runtime fails it again and the inline retry runs).  New
    for the shared cohort with #3574 step 1 -- before, its members did not own
    the convert success and stayed blocked by the guard on forcing (0
    submissions); the one-model cohort decided this way before too.

    It does not pin "a convert success is no completion": the completed-stage
    rung (``scheduler_state_decision.py:327``) precedes the terminal-success rung
    (:330), so treating convert as a completion stage changes nothing here (the
    pass evidence is identical); the older geometry above and ``test_c23`` pin it.
    """

    chain = _forcing_failed_then_convert_rerun(tmp_path, monkeypatch, members=members, newer_than_forcing=True)

    result, submitted = chain.run(_at(5))

    assert result.evidence["blocked_candidates"] == []
    assert result.evidence["skipped_candidates"] == []
    assert {
        model_id: (evidence["decision"], evidence["restart_stage"])
        for model_id, evidence in _state_evidence(result).items()
    } == dict.fromkeys(chain.model_ids, ("retry_after_completed_stage", "forcing"))
    assert _stages(chain.runtime, submitted) == ["forcing"] * 4


def _failed_unrepaired_download_row(convert: dict[str, object]) -> dict[str, object]:
    """The cycle's model-less source-cycle download row, permanently failed and never repaired.

    Shape of ``tests/test_file_journal_repository_semantics.py``'s
    ``_failed_source_cycle_download_job``; written before the convert row.
    """

    stamp = format_cycle_time(_dt(CHAIN_FAILED_CYCLE))
    job_id = f"job_cycle_gfs_{stamp}_download"
    return {
        "job_id": job_id,
        "idempotency_key": f"{job_id}:download",
        "run_id": f"cycle_gfs_{stamp}",
        "cycle_id": CHAIN_FAILED_CYCLE_ID,
        "model_id": None,
        "job_type": "download_source_cycle",
        "stage": "download",
        "status": "permanently_failed",
        "slurm_job_id": "6101",
        "retry_count": 3,
        "error_code": "SLURM_JOB_FAILED",
        "error_message": "download source cycle failed",
        "submitted_at": "2026-05-01T00:00:00Z",
        "finished_at": "2026-05-01T00:10:00Z",
        "created_at": _later(convert["created_at"], -60),
        "updated_at": _later(convert["updated_at"], -60),
    }


@pytest.mark.parametrize("members", [len(MEMBERS), 1], ids=["shared", "one_model"])
def test_c24_a_member_convert_success_beside_an_unrepaired_failed_download_resumes_at_forcing_for_both_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, members: int
) -> None:
    """The members' only attributed row is the cohort's succeeded convert row; the cycle also has a failed download.

    No forcing row yet (seeded: the convert row a real pass wrote, plus the
    download row).  Both cohort kinds resume at forcing:
    ``retry_after_completed_stage`` from forcing, only forcing reaches Slurm.
    Before #3574 step 1 the shared members had no row of their own, took the
    shared-cycle aggregate and were blocked by the guard on ``download`` (0
    submissions); the one-model cohort decided as now.
    """

    convert, _forcing_rows = _convert_success_then_forcing_failure(tmp_path, monkeypatch, members=members)
    chain = _forcing_failing_chain(
        tmp_path / "seeded",
        monkeypatch,
        members=members,
        rows=(_failed_unrepaired_download_row(convert), convert),
    )
    stored = FileOrchestrationJournalRepository(chain.journal.root).query_pipeline_jobs_by_cycle(CHAIN_FAILED_CYCLE_ID)
    assert sorted((str(row["stage"]), str(row["status"])) for row in stored) == [
        ("convert", "succeeded"),
        ("download", "permanently_failed"),
    ]

    result, submitted = chain.run(_at(5))

    assert result.evidence["blocked_candidates"] == []
    assert result.evidence["skipped_candidates"] == []
    assert {
        model_id: (evidence["decision"], evidence["restart_stage"])
        for model_id, evidence in _state_evidence(result).items()
    } == dict.fromkeys(chain.model_ids, ("retry_after_completed_stage", "forcing"))
    assert _stages(chain.runtime, submitted) == ["forcing"] * 4


def test_c22_a_failed_convert_row_with_retries_left_retries_alike_for_both_cohort_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.7 across passes: a pass leaves both cohorts' convert rows ``failed`` (``NODE_FAILURE``) at attempt 0.

    The inline retry sleeps its backoff inside the pass, so a production pass
    reaches this state only when it ends during that backoff; here pass one runs
    without the retry service.  Pass two decides ``retry_failed_candidate`` at
    attempt 0 for every candidate of both cohort kinds (before #3574 step 1 the
    shared cohort's members had no decision); the dispatch carries no
    ``retry_attempt``, yet the orchestrator retries the ``failed`` row: successors
    ``_retry_1`` .. ``_retry_<max>`` are minted and the attempt rises to the
    budget.  From pass three on every candidate is blocked by the guard.
    """

    chain = _shared_chain(
        tmp_path,
        monkeypatch,
        _failing_convert("NODE_FAILURE"),
        override_model_ids=(OVERRIDE_MODEL,),
        concurrent_submit_bound=1,
    )
    first, submitted = chain.run(_at(0), retry_service=False)
    assert submitted == 2
    assert sorted(
        (str(row["model_id"]), row["status"], row["retry_count"]) for row in _convert_job_rows(chain.journal)
    ) == [("None", "failed", 0), (OVERRIDE_MODEL, "failed", 0)]

    retried, submitted = chain.run(_at(5))

    budget = chain.retry_config.max_retries
    assert submitted == 2 * budget
    assert {
        model_id: (evidence["decision"], evidence["reason"], evidence["retry_policy"]["attempt"])
        for model_id, evidence in _state_evidence(retried).items()
    } == dict.fromkeys(MEMBERS, ("retry_failed", "retry_failed_candidate", 0))
    assert [[basin.get("retry_attempt") for basin in dispatch] for dispatch in chain.dispatches[-2:]] in (
        [[None, None], [None]],
        [[None], [None, None]],
    )
    rows = _convert_job_rows(chain.journal)
    for model_id in (None, OVERRIDE_MODEL):
        attempts = sorted((row for row in rows if row["model_id"] == model_id), key=lambda row: int(row["retry_count"]))
        assert [(row["status"], row["retry_count"]) for row in attempts] == [
            ("failed", attempt) for attempt in range(budget)
        ] + [("permanently_failed", budget)]
    latest = {
        str(model_id): max(
            (row for row in rows if row["model_id"] == model_id), key=lambda row: int(row["retry_count"])
        )
        for model_id in (None, OVERRIDE_MODEL)
    }

    for index in (2, 3):
        result, submitted = chain.run(_at(5 * index))
        assert (submitted, _face(result)) == (0, ("planned", 0, 0, 3))
        _assert_blocked_by_row(
            result,
            {"model_0": latest["None"], "model_1": latest["None"], OVERRIDE_MODEL: latest[OVERRIDE_MODEL]},
            reason_code="NODE_FAILURE",
        )


class _ConvertFailsFor(_Runtime):
    """Fails ``convert`` only for runs whose id contains ``run_marker`` (every other stage succeeds)."""

    def __init__(self, run_marker: str) -> None:
        super().__init__(error_code_by_stage={"convert": "SLURM_JOB_FAILED"})
        self.run_marker = run_marker

    def get_job_status(self, job_id: str) -> dict[str, object]:
        self.fail_stage = "convert" if self.run_marker in str(self.jobs[job_id]["run_id"]) else None
        return super().get_job_status(job_id)


CANONICAL_READY_PASSES = 3


def _split_chain_with_canonical_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runtime: _Runtime,
    *,
    now: datetime | None = None,
    **config: object,
) -> tuple[_Chain, dict[str, dict[str, object]]]:
    """Split ACTIVE, pass zero with canonical not ready; canonical ready from pass one on.

    Pass zero runs at ``now`` (default ``_at(0)``); ``config`` reaches ``_Chain``
    (an ``other_source`` / ``other_cycles``, backfill settings).
    Returns the chain and the convert rows pass zero wrote, keyed by ``model_id``
    (``"None"`` for the shared cohort's model-less row).
    """

    chain = _shared_chain(
        tmp_path, monkeypatch, runtime, override_model_ids=(OVERRIDE_MODEL,), concurrent_submit_bound=1, **config
    )
    chain.run(_at(0) if now is None else now)
    rows = _convert_job_rows(chain.journal)
    assert len(rows) == 2
    chain.canonical_ready = True
    return chain, {str(row["model_id"]): row for row in rows}


@pytest.mark.parametrize(
    "fresh_convert",
    ["would_fail", "would_succeed"],
)
def test_c25_with_canonical_ready_a_shared_cohorts_failed_convert_row_holds_its_members_and_no_fresh_convert_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fresh_convert: str
) -> None:
    """Item 2: the shared cohort's convert ``permanently_failed``, the override cohort's succeeded, canonical ready.

    Every later pass blocks both shared members by the guard on the shared row;
    nothing is dispatched for them, no Slurm submission, and the journal keeps
    exactly the two original convert rows -- no ``..._full_cohort_...`` run.  The
    override candidate stays ``skip_terminal``.  This is parity with the one-model
    cohort (``test_c26``).  ``would_succeed`` fails only the original cohort's
    convert, so a fresh convert would succeed: it is never submitted either.

    Measured before #3574 step 1: once canonical is ready the members carry no
    ``restart_stage``, so they were dispatched as a ``full`` cohort under a NEW run
    id ``cycle_gfs_2026052100_full_cohort_<digest>`` and one fresh convert was
    submitted; if it failed again, the members were re-dispatched every pass with
    nothing submitted and no block (if it succeeded, the chain ran to the end).
    A guard that yields once canonical is ready is a follow-up issue, not this change.
    """

    marker = "_cohort_" if fresh_convert == "would_fail" else "_convert_cohort_"
    chain, rows = _split_chain_with_canonical_ready(tmp_path, monkeypatch, _ConvertFailsFor(marker))
    shared = rows["None"]
    assert (shared["status"], rows[OVERRIDE_MODEL]["status"]) == ("permanently_failed", "succeeded")
    assert "_convert_cohort_" in str(shared["run_id"])
    dispatched = len(chain.dispatches)

    for index in range(1, CANONICAL_READY_PASSES + 1):
        result, submitted = chain.run(_at(5 * index))

        assert (submitted, _face(result)) == (0, ("planned", 0, 0, 2))
        assert result.evidence["candidates"] == []
        _assert_blocked_by_row(result, {"model_0": shared, "model_1": shared}, reason_code="SLURM_JOB_FAILED")
        assert [row for row in _pass_decisions(result) if row[1] == OVERRIDE_MODEL] == OVERRIDE_AFTER_SIBLING_FAILURE

    assert len(chain.dispatches) == dispatched
    assert sorted(str(row["job_id"]) for row in _convert_job_rows(chain.journal)) == sorted(
        str(row["job_id"]) for row in rows.values()
    )
    jobs = FileOrchestrationJournalRepository(chain.journal.root).query_pipeline_jobs_by_cycle(CHAIN_FAILED_CYCLE_ID)
    assert not [row for row in jobs if "_full_cohort_" in str(row.get("run_id"))]


def test_c26_with_canonical_ready_a_one_model_cohorts_failed_convert_row_holds_its_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control (the mirror of ``test_c25``): the override's one-model cohort convert failed, the shared one succeeded.

    With canonical ready, every later pass blocks the override candidate by the
    guard on its own row; it is not dispatched and nothing reaches Slurm.  Green
    before and after #3574 step 1: its row names its model, so it was always the
    candidate's own -- the reference the shared cohort is brought to.  The shared
    members are this harness's (``skip_terminal`` / ``forcing_version_row_absent``,
    as in ``test_c6``).
    """

    chain, rows = _split_chain_with_canonical_ready(
        tmp_path, monkeypatch, _ConvertFailsFor(f"_convert_{OVERRIDE_MODEL}")
    )
    override = rows[OVERRIDE_MODEL]
    assert (rows["None"]["status"], override["status"]) == ("succeeded", "permanently_failed")
    dispatched = len(chain.dispatches)

    for index in range(1, CANONICAL_READY_PASSES + 1):
        result, submitted = chain.run(_at(5 * index))

        assert (submitted, _face(result)) == (0, ("planned", 0, 0, 2))
        assert result.evidence["candidates"] == []
        blocked = _state_evidence(result, "blocked_candidates")
        evidence = blocked[OVERRIDE_MODEL]
        assert (evidence["reason"], evidence["decision"], evidence["failure"]["stage"]) == (
            GUARD,
            "permanent_failure",
            "convert",
        )
        assert sorted((row["model_id"], row["reason"]) for row in result.evidence["skipped_candidates"]) == [
            ("model_0", "terminal_hydro_success")
        ]
        assert blocked["model_1"]["reason"] == "forcing_version_row_absent"

    assert len(chain.dispatches) == dispatched
    assert sorted(str(row["job_id"]) for row in _convert_job_rows(chain.journal)) == sorted(
        str(row["job_id"]) for row in rows.values()
    )


class _ConvertFailsFirst(_Runtime):
    """Fails the first ``failures`` convert jobs whose run id contains ``run_marker`` (``None``: all of them)."""

    def __init__(self, run_marker: str, failures: int | None) -> None:
        super().__init__(error_code_by_stage={"convert": "SLURM_JOB_FAILED"})
        self.run_marker = run_marker
        self.failures = failures
        self.failed_jobs: set[str] = set()

    def get_job_status(self, job_id: str) -> dict[str, object]:
        job = self.jobs[job_id]
        fails = job["stage"] == "convert" and self.run_marker in str(job["run_id"])
        if fails and job_id not in self.failed_jobs:
            fails = self.failures is None or len(self.failed_jobs) < self.failures
            if fails:
                self.failed_jobs.add(job_id)
        self.fail_stage = "convert" if fails else None
        return super().get_job_status(job_id)


def _cycle_jobs(chain: _Chain) -> dict[str, dict[str, object]]:
    return {
        str(row["job_id"]): dict(row)
        for row in FileOrchestrationJournalRepository(chain.journal.root).query_pipeline_jobs_by_cycle(
            CHAIN_FAILED_CYCLE_ID
        )
    }


def _mark(chain: _Chain, result: scheduler_module.SchedulerPassResult, model_id: str, receipt: Path) -> str:
    """Mark, through the tool, the run the blocked row of ``model_id`` names as ``cohort_run_id``."""

    (item,) = [row for row in result.evidence["blocked_candidates"] if row["model_id"] == model_id]
    run_id = str(item["state_evidence"]["cohort_run_id"])
    exit_code, written = _manual_retry_tool(chain.journal, receipt, run_id, execute=True)
    assert (exit_code, [run["outcome"] for run in written["runs"]]) == (0, ["marked"])
    return run_id


def _released(result: scheduler_module.SchedulerPassResult, models: Sequence[str]) -> None:
    decisions = _state_evidence(result)
    assert sorted(decisions) == sorted(models)
    for evidence in decisions.values():
        assert (evidence["decision"], evidence["reason"], evidence.get("restart_stage")) == (
            "manual_retry",
            "manual_retry_requested",
            None,
        )


SHARED_MEMBERS = ("model_0", "model_1")
FULL_CHAIN_STAGES = ["convert", "forcing", "forecast", "state_save_qc"]


@pytest.mark.parametrize("rerun", ["succeeds", "fails_again"])
def test_c27_a_manual_retry_with_canonical_ready_releases_the_shared_cohort_under_a_new_full_cohort_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], rerun: str
) -> None:
    """The release in the ``test_c25`` layout (canonical ready): repeatable, but NOT a ``_retry_<n>`` successor.

    The marked run is the blocked rows' ``cohort_run_id``
    (``..._convert_cohort_<digest>``).  On the next pass the members decide
    ``manual_retry`` / ``manual_retry_requested`` with no ``restart_stage``, so
    their cohort key is ``full`` and they are dispatched under a NEW run
    ``..._full_cohort_<same digest>`` (``retry_attempt`` 1): its convert row is a
    BASE row ``job_<new run>_convert`` (no ``previous_job_id``), and when it
    succeeds the same pass goes on through forcing / forecast / state_save_qc.
    The marked row stays as it was.  (With canonical NOT ready, ``test_c1``: the
    retry is ``<failed job id>_retry_1`` on the same ``_convert_cohort_`` run.)

    ``succeeds``: the following pass blocks no member by the guard (model_0
    ``skip_terminal``; model_1 ``forcing_version_row_absent``, this harness's, as
    in ``test_c6``).  ``fails_again``: the following pass blocks the members on
    the NEW run's row, naming the new run as ``cohort_run_id``; marking that run
    dispatches the cohort again on the same run with a ``_retry_1`` convert row,
    and the renewed block names that row -- no dead end.  The one-model mirror is
    ``test_c27_..._one_model_...``.
    """

    chain, rows = _split_chain_with_canonical_ready(
        tmp_path, monkeypatch, _ConvertFailsFirst("_cohort_", 1 if rerun == "succeeds" else None)
    )
    shared = rows["None"]
    full_run = str(shared["run_id"]).replace("_convert_cohort_", "_full_cohort_")
    assert full_run != shared["run_id"] and full_run.startswith("cycle_gfs_2026052100_full_cohort_")

    blocked, submitted = chain.run(_at(5))
    assert submitted == 0
    _assert_blocked_by_row(blocked, dict.fromkeys(SHARED_MEMBERS, shared), reason_code="SLURM_JOB_FAILED")
    assert _mark(chain, blocked, "model_0", tmp_path / "marker.json") == shared["run_id"]
    capsys.readouterr()

    before = _cycle_jobs(chain)
    released, submitted = chain.run(_at(10))

    _released(released, SHARED_MEMBERS)
    assert released.evidence["blocked_candidates"] == []
    assert [(basin["orchestration_run_id"], basin["retry_attempt"]) for basin in chain.dispatches[-1]] == [
        (full_run, 1)
    ] * len(SHARED_MEMBERS)
    new_rows = {job_id: row for job_id, row in _cycle_jobs(chain).items() if job_id not in before}
    convert = new_rows[f"job_{full_run}_convert"]
    assert (convert["run_id"], convert["retry_count"], convert.get("previous_job_id")) == (full_run, 0, None)
    assert f"{shared['job_id']}_retry_1" not in _cycle_jobs(chain)
    assert _cycle_jobs(chain)[str(shared["job_id"])] == before[str(shared["job_id"])]
    if rerun == "succeeds":
        assert _stages(chain.runtime, submitted) == FULL_CHAIN_STAGES
        assert convert["status"] == "succeeded"
        assert {row["stage"] for row in new_rows.values() if row["run_id"] == full_run} == set(FULL_CHAIN_STAGES)

        following, submitted = chain.run(_at(15))

        assert submitted == 0
        assert _pass_decisions(following) == [
            (
                "blocked_candidates",
                "model_1",
                "forcing_version_row_absent",
                "blocked_missing_upstream_artifact",
                "forcing_version_row_absent",
                "forecast",
            ),
            ("skipped_candidates", "model_0", "terminal_hydro_success", "skip_terminal", None, None),
            ("skipped_candidates", OVERRIDE_MODEL, "terminal_hydro_success", "skip_terminal", None, None),
        ]
        return

    assert (_stages(chain.runtime, submitted), convert["status"]) == (["convert"], "permanently_failed")
    reblocked, submitted = chain.run(_at(15))
    assert submitted == 0
    _assert_blocked_by_row(reblocked, dict.fromkeys(SHARED_MEMBERS, convert), reason_code="SLURM_JOB_FAILED")
    assert _mark(chain, reblocked, "model_0", tmp_path / "marker_2.json") == full_run
    capsys.readouterr()

    before = _cycle_jobs(chain)
    again, submitted = chain.run(_at(20))

    _released(again, SHARED_MEMBERS)
    assert [basin["orchestration_run_id"] for basin in chain.dispatches[-1]] == [full_run] * len(SHARED_MEMBERS)
    assert _stages(chain.runtime, submitted) == ["convert"]
    (retried,) = [row for job_id, row in _cycle_jobs(chain).items() if job_id not in before]
    assert (retried["job_id"], retried["run_id"], retried["status"]) == (
        f"job_{full_run}_convert_retry_1",
        full_run,
        "permanently_failed",
    )
    renewed, submitted = chain.run(_at(25))
    assert submitted == 0
    _assert_blocked_by_row(renewed, dict.fromkeys(SHARED_MEMBERS, retried), reason_code="SLURM_JOB_FAILED")


def test_c27_a_manual_retry_with_canonical_ready_releases_a_one_model_cohort_under_a_new_full_model_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The mirror (``test_c26`` layout): the one-model cohort is released the same way -- shared == one-model.

    Marking its ``cohort_run_id`` (``..._convert_model_2``) dispatches the override
    candidate under a NEW run ``..._full_model_2`` with ``manual_retry`` /
    ``manual_retry_requested`` and no ``restart_stage``; the convert row is the
    base ``job_<new run>_convert`` and the chain runs on to state_save_qc.
    Measured the same on the unmodified services (marking the row's run id).
    """

    chain, rows = _split_chain_with_canonical_ready(
        tmp_path, monkeypatch, _ConvertFailsFirst(f"_convert_{OVERRIDE_MODEL}", 1)
    )
    override = rows[OVERRIDE_MODEL]
    full_run = str(override["run_id"]).replace("_convert_", "_full_")
    assert full_run == f"cycle_gfs_2026052100_full_{OVERRIDE_MODEL}"

    blocked, submitted = chain.run(_at(5))
    assert submitted == 0
    evidence = _state_evidence(blocked, "blocked_candidates")[OVERRIDE_MODEL]
    assert (evidence["reason"], evidence["pipeline_job_id"]) == (GUARD, override["job_id"])
    assert _mark(chain, blocked, OVERRIDE_MODEL, tmp_path / "marker.json") == override["run_id"]
    capsys.readouterr()

    before = _cycle_jobs(chain)
    released, submitted = chain.run(_at(10))

    _released(released, (OVERRIDE_MODEL,))
    assert [(basin["orchestration_run_id"], basin["retry_attempt"]) for basin in chain.dispatches[-1]] == [
        (full_run, 1)
    ]
    assert _stages(chain.runtime, submitted) == FULL_CHAIN_STAGES
    convert = _cycle_jobs(chain)[f"job_{full_run}_convert"]
    assert (convert["status"], convert["retry_count"], convert.get("previous_job_id")) == ("succeeded", 0, None)
    assert f"{override['job_id']}_retry_1" not in _cycle_jobs(chain)
    assert _cycle_jobs(chain)[str(override["job_id"])] == before[str(override["job_id"])]

    following, submitted = chain.run(_at(15))

    assert submitted == 0
    assert [row for row in _pass_decisions(following) if row[1] == OVERRIDE_MODEL] == [
        ("skipped_candidates", OVERRIDE_MODEL, "terminal_hydro_success", "skip_terminal", None, None)
    ]


# ---------------------------------------------------------------------------
# D -- #3595: a guard-held cycle no longer holds the other sources
# ---------------------------------------------------------------------------

IFS_LATER_CYCLE_ID = cycle_id_for("IFS", _dt(NEWER_CYCLE))


class _PerModelCycleStates(_PerSourceCycleStates):
    """``_PerSourceCycleStates`` plus states keyed ``(source, cycle, model)``, read before the per-cycle one."""

    def __init__(
        self,
        states: Mapping[tuple[str, str], dict[str, object]],
        model_states: Mapping[tuple[str, str, str], dict[str, object]],
    ) -> None:
        super().__init__(states)
        self.model_states = {
            (source.lower(), _dt(cycle), model_id): dict(state)
            for (source, cycle, model_id), state in model_states.items()
        }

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
        state = self.model_states.get((source_id.lower(), cycle_time, model_id))
        if state is None:
            return super().candidate_state(
                source_id=source_id,
                cycle_time=cycle_time,
                model_id=model_id,
                run_id=run_id,
                forcing_version_id=forcing_version_id,
                candidate_id=candidate_id,
            )
        self.queries.append((source_id, cycle_time))
        return {**state, "run_id": run_id, "forcing_version_id": forcing_version_id, "candidate_id": candidate_id}


def _two_model_scheduler(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    model_states: Mapping[tuple[str, str, str], dict[str, object]],
    cycles: Mapping[str, tuple[str, ...]],
    **config: object,
) -> tuple[scheduler_module.ProductionScheduler, FakeProductionOrchestrator]:
    """``_scheduler`` with two registered models (``model_a``, ``model_b``) and per-model states."""

    sources = tuple(cycles)
    seeded = {
        (source, cycle): _raw_ready_state(_dt(cycle), source_id=source)
        for source in sources
        for cycle in cycles[source]
    }
    orchestrator = FakeProductionOrchestrator()
    scheduler = scheduler_module.ProductionScheduler(
        _db_free_pass_config(
            monkeypatch,
            tmp_path,
            now=_dt(PASS_NOW),
            dry_run=False,
            sources=sources,
            no_progress_circuit_passes=CIRCUIT_PASSES,
            **config,
        ),
        registry=FakeRegistry([_model("model_a", "basin_a"), _model("model_b", "basin_b")]),
        adapters={source: FakeAdapter(source, [(cycle, True) for cycle in cycles[source]]) for source in sources},
        active_repository=_PerModelCycleStates(seeded, model_states),
        canonical_readiness_provider=_readiness_provider(
            *((source, cycle) for source in sources for cycle in cycles[source])
        ),
        orchestrator_factory=lambda _source_id: orchestrator,
    )
    return scheduler, orchestrator


def test_d1_the_same_source_stays_behind_its_guard_held_cycle_while_the_other_source_converts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.4: A6's third row plus a later gfs cycle: that one stays ``..._waiting_for_prior_cycle``, not submitted."""

    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", FAILED_CYCLE): _permanent_convert_state(FAILED_CYCLE, "SLURM_JOB_FAILED")},
        cycles={"gfs": (FAILED_CYCLE, NEWER_CYCLE), "IFS": (NEWER_CYCLE,)},
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )

    result = scheduler.run_once()

    assert _submitted(orchestrator) == [("IFS", _dt(NEWER_CYCLE), ["convert"])]
    assert _blocked(result.evidence) == [("gfs_2026052106", GUARD)]
    assert _deferred(result.evidence) == [("gfs_2026052112", DEFERRED_PRIOR)]
    assert [entry["cycle_id"] for entry in _lifted(result.evidence)] == ["gfs_2026052106"]
    assert result.evidence["backfill"]["global_deferral_lifted_count"] == 1


def test_d2_a_cycle_with_one_model_guard_blocked_and_one_with_work_still_holds_the_other_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.5: model_a blocked by the guard, model_b has no decision (it converts) -> not guard-held, IFS deferred."""

    scheduler, orchestrator = _two_model_scheduler(
        monkeypatch,
        tmp_path,
        model_states={("gfs", FAILED_CYCLE, "model_a"): _permanent_convert_state(FAILED_CYCLE, "SLURM_JOB_FAILED")},
        cycles={"gfs": (FAILED_CYCLE,), "IFS": (NEWER_CYCLE,)},
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )

    result = scheduler.run_once()

    assert [(row["model_id"], row["reason"]) for row in result.evidence["blocked_candidates"]] == [("model_a", GUARD)]
    assert [(call["source"], call["cycle_time"]) for call in orchestrator.calls] == [("gfs", _dt(FAILED_CYCLE))]
    assert [basin.get("model_id") for basin in orchestrator.calls[0]["basins"]] == ["model_b"]
    assert _deferred(result.evidence) == [(IFS_LATER_CYCLE_ID, DEFERRED_GLOBAL_PRIOR)]
    assert _lifted(result.evidence) == []
    assert result.evidence["backfill"]["global_deferral_lifted_count"] == 0


def _two_source_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: _Runtime | None = None) -> _Chain:
    """Three models in one shared gfs cohort at 00Z; IFS holds only the LATER 12Z cycle; backfill as in production."""

    return _Chain(
        tmp_path,
        monkeypatch,
        members=3,
        cycles=(CHAIN_FAILED_CYCLE,),
        runtime=_failing_convert() if runtime is None else runtime,
        other_source="IFS",
        other_cycles=(NEWER_CYCLE,),
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )


def _other_calls(chain: _Chain) -> list[tuple[object, object]]:
    assert chain.other_orchestrator is not None
    return [(call["source"], call["cycle_time"]) for call in chain.other_orchestrator.calls]


CHAIN_LIFTED_ENTRY = {
    "type": LIFTED_TYPE,
    "source_id": "gfs",
    "cycle_id": CHAIN_FAILED_CYCLE_ID,
    "cycle_time_utc": CHAIN_FAILED_CYCLE,
    "cycle_hour": 0,
    "reason": LIFTED_REASON,
    "guard_held_model_count": len(MEMBERS),
    "terminal_model_count": 0,
}


def test_d3_real_chain_the_other_sources_later_cycle_is_dispatched_while_the_shared_cohort_is_guard_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.6: pass one fails the shared convert (IFS deferred); pass two lifts the deferral and dispatches IFS.

    Discovery and candidate construction read the same attributed row: every
    member is blocked by the guard in construction AND decided guard-blocked in
    discovery (else IFS would stay deferred).  The operator listing lists each
    member once, as ``permanent_failure``.
    """

    chain = _two_source_chain(tmp_path, monkeypatch)
    now = _dt(PASS_NOW)

    first, submitted = chain.run(now)
    assert submitted == 1
    assert _deferred(first.evidence) == [(IFS_LATER_CYCLE_ID, DEFERRED_GLOBAL_PRIOR)]
    assert first.evidence["backfill"]["global_deferral_lifted_count"] == 0
    assert _other_calls(chain) == []
    (row,) = _convert_job_rows(chain.journal)
    assert (row["model_id"], row["status"]) == (None, "permanently_failed")

    second, submitted = chain.run(now + timedelta(minutes=5))

    assert submitted == 0
    assert _other_calls(chain) == [("IFS", _dt(NEWER_CYCLE))]
    assert _deferred(second.evidence) == []
    _assert_blocked_by_row(second, dict.fromkeys(MEMBERS, row), reason_code="SLURM_JOB_FAILED")
    assert _lifted(second.evidence) == [CHAIN_LIFTED_ENTRY]
    assert second.evidence["backfill"]["global_deferral_lifted_count"] == 1
    assert sorted((action["model_id"], action["decision"]) for action in _pass_actions(second.evidence)) == [
        (model_id, "permanent_failure") for model_id in MEMBERS
    ]


def _file_kinds(*roots: Path) -> set[str]:
    """Every file under ``roots`` as a name pattern: digit runs -> ``#``, hex digests -> ``*``."""

    import re

    kinds = set()
    for root in roots:
        for path in root.rglob("*"):
            if path.is_file():
                relative = str(path.relative_to(root))
                kinds.add(f"{root.name}/" + re.sub(r"\d+", "#", re.sub(r"[0-9a-f]{12,}", "*", relative)))
    return kinds


def test_d4_real_chain_a_manual_retry_ends_the_exception_and_nothing_is_written_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.7: lift -> the tool's marker -> the gfs cycle is the anchor again, IFS deferred again, count 0."""

    chain = _two_source_chain(tmp_path, monkeypatch)
    now = _dt(PASS_NOW)
    chain.run(now)
    before_lift = _file_kinds(chain.evidence_dir, chain.journal.root)
    lifted, _submitted = chain.run(now + timedelta(minutes=5))
    assert lifted.evidence["backfill"]["global_deferral_lifted_count"] == 1
    assert _file_kinds(chain.evidence_dir, chain.journal.root) == before_lift
    run_id = str(lifted.evidence["blocked_candidates"][0]["state_evidence"]["cohort_run_id"])

    exit_code, receipt = _manual_retry_tool(chain.journal, tmp_path / "marker.json", run_id, execute=True)
    capsys.readouterr()
    assert (exit_code, receipt["runs"][0]["outcome"]) == (0, "marked")

    released, submitted = chain.run(now + timedelta(minutes=10))

    assert submitted == 1
    assert released.evidence["blocked_candidates"] == []
    assert {
        (evidence["decision"], evidence["reason"]) for evidence in _state_evidence(released).values()
    } == {("manual_retry", "manual_retry_requested")}
    assert sorted(_state_evidence(released)) == list(MEMBERS)
    assert [basin["retry_attempt"] for basin in chain.dispatches[-1]] == [1] * len(MEMBERS)
    assert _deferred(released.evidence) == [(IFS_LATER_CYCLE_ID, DEFERRED_GLOBAL_PRIOR)]
    assert _lifted(released.evidence) == []
    assert released.evidence["backfill"]["global_deferral_lifted_count"] == 0
    assert _other_calls(chain) == [("IFS", _dt(NEWER_CYCLE))]
    # The only new kind is the journal's own record of the retried convert row.
    assert _file_kinds(chain.evidence_dir, chain.journal.root) - before_lift == {
        "journal/pipeline-jobs/job_cycle_gfs_#_convert_cohort_*_convert_retry_#.json"
    }


@pytest.mark.parametrize(
    ("passes", "verdict", "exit_status"),
    [
        (CIRCUIT_PASSES + 1, "no_progress_circuit_open", 1),
        (CIRCUIT_PASSES, "ok", 0),
    ],
)
def test_d5_real_chain_the_guard_held_members_open_the_circuit_while_the_other_sources_later_cycle_submits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    passes: int,
    verdict: str,
    exit_status: int,
) -> None:
    """2.8: ``test_b8`` with IFS's cycle LATER than the failed one: it submits from pass two on.

    Pass one runs the gfs convert (IFS deferred); from pass two on IFS is
    dispatched every pass (its fake orchestrator records no state), so every pass
    is ``progress`` and the members' tracker entries count each pass: the circuit
    reports the cycle.
    """

    chain = _two_source_chain(tmp_path, monkeypatch)
    now = _dt(PASS_NOW)
    results = [chain.run(now + timedelta(minutes=5 * index))[0] for index in range(passes)]

    assert _other_calls(chain) == [("IFS", _dt(NEWER_CYCLE))] * (passes - 1)
    assert all(probe.classify_pass(result.evidence)[0] == probe.SHAPE_PROGRESS for result in results)
    assert [result.evidence["backfill"]["global_deferral_lifted_count"] for result in results] == [0] + [1] * (
        passes - 1
    )
    _assert_members_reach_the_probe(
        tmp_path,
        monkeypatch,
        capsys,
        results,
        chain.evidence_dir,
        last_pass_now=now + timedelta(minutes=5 * (passes - 1)),
        verdict=verdict,
        exit_status=exit_status,
    )


def _source_cycle_audit(result: scheduler_module.SchedulerPassResult, source_id: str) -> tuple[object, object]:
    (audit,) = [
        item
        for item in result.evidence["source_cycles"]
        if item.get("type") == "backfill_audit" and item.get("source_id") == source_id
    ]
    return audit["complete_count"], audit["gap_count"]


@pytest.mark.parametrize("failed_cohort", ["shared", "override"])
def test_d6_measured_a_cycle_with_one_cohort_failed_and_the_other_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_cohort: str
) -> None:
    """The ``test_c25`` / ``test_c26`` layouts, IFS later (#3595 2.9 measured; #3610 2.1 asserts ``shared``).

    ``shared`` (``test_c25``): the shared cohort's convert ``permanently_failed``,
    the override cohort reached terminal success.  model_0 / model_1 are blocked
    by the guard, model_2 is ``skip_terminal`` -- a terminal model candidate
    construction skips (the no-strict exit: this harness wires no strict warm
    start).  The cycle is guard-held (#3610): it stays selected with its
    candidates listed, IFS's later cycle is selected and dispatched in the same
    pass, and the lifted entry counts 2 guard-blocked and 1 terminal model.

    ``override`` (``test_c26``): the override cohort's convert failed, the shared
    one completed.  The harness unsets the warm-start switches
    (``_DB_FREE_PASS_AMBIENT_ENV_KEYS``), so completion scoring reaches
    ``has_completed_pipeline``.  The shared cohort's ``state_save_qc`` row
    records model_0 / model_1 as its members, so it is not model_2's completion
    (#3609): the gfs cycle scores ``gap`` and stays selected.  model_2 is blocked
    by the guard, model_0 is ``skip_terminal``, and model_1 is blocked
    ``forcing_version_row_absent``.  That last block comes from this harness's
    forcing double (as in ``test_c26``): in production model_1 would be
    terminal, the cycle guard-held (#3610) and IFS's later cycle NOT deferred.
    Here the block is neither guard nor terminal, so nothing is lifted and IFS's
    later cycle waits ``backfill_deferred_waiting_for_global_prior_cycle`` every
    pass, never dispatched -- a harness outcome, pinned as measured.  Before
    #3609 the cycle scored ``complete`` (``backfill_audit`` complete 1), nothing
    of it was listed, and IFS converted every pass.  Production also runs the
    strict path, so this row does not say what production does.
    """

    runtime = _ConvertFailsFor("_cohort_" if failed_cohort == "shared" else f"_convert_{OVERRIDE_MODEL}")
    now = _dt(PASS_NOW)
    chain, rows = _split_chain_with_canonical_ready(
        tmp_path,
        monkeypatch,
        runtime,
        now=now,
        other_source="IFS",
        other_cycles=(NEWER_CYCLE,),
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )
    failed_key = "None" if failed_cohort == "shared" else OVERRIDE_MODEL
    assert {key: row["status"] for key, row in rows.items()} == {
        key: ("permanently_failed" if key == failed_key else "succeeded") for key in ("None", OVERRIDE_MODEL)
    }

    for index in range(1, CANONICAL_READY_PASSES + 1):
        result, submitted = chain.run(now + timedelta(minutes=5 * index))

        assert submitted == 0
        if failed_cohort == "shared":
            assert _source_cycle_audit(result, "gfs") == (0, 4)
            assert _lifted(result.evidence) == [
                {
                    "type": LIFTED_TYPE,
                    "source_id": "gfs",
                    "cycle_id": CHAIN_FAILED_CYCLE_ID,
                    "cycle_time_utc": CHAIN_FAILED_CYCLE,
                    "cycle_hour": 0,
                    "reason": LIFTED_REASON,
                    "guard_held_model_count": 2,
                    "terminal_model_count": 1,
                }
            ]
            assert result.evidence["backfill"]["global_deferral_lifted_count"] == 1
            # Was ("planned", 0, 0, 2) while the cycle held IFS (#3595 2.9 measurement).
            assert _face(result) == ("submitted", 3, 0, 2)
            assert _deferred(result.evidence) == []
            # Selected and dispatched in this pass; two dispatches per pass: the override model is its own cohort.
            assert _other_calls(chain) == [("IFS", _dt(NEWER_CYCLE))] * (2 * index)
            assert {row["source_id"] for row in result.evidence["candidates"]} == {"IFS"}
            assert [
                decision for decision in _pass_decisions(result) if decision[0] != "candidates"
            ] == [
                ("blocked_candidates", "model_0", GUARD, "permanent_failure", GUARD, None),
                ("blocked_candidates", "model_1", GUARD, "permanent_failure", GUARD, None),
                ("skipped_candidates", OVERRIDE_MODEL, "terminal_hydro_success", "skip_terminal", None, None),
            ]
        else:
            assert _lifted(result.evidence) == []
            assert result.evidence["backfill"]["global_deferral_lifted_count"] == 0
            # Was (1, 3), ("submitted", 3, 0, 0), no deferral, IFS dispatched every pass (#3609).
            assert _source_cycle_audit(result, "gfs") == (0, 4)
            assert _face(result) == ("planned", 0, 0, 2)
            assert _deferred(result.evidence) == [(IFS_LATER_CYCLE_ID, DEFERRED_GLOBAL_PRIOR)]
            assert _other_calls(chain) == []
            assert result.evidence["candidates"] == []
            assert _pass_decisions(result) == [
                (
                    "blocked_candidates",
                    "model_1",
                    "forcing_version_row_absent",
                    "blocked_missing_upstream_artifact",
                    "forcing_version_row_absent",
                    "forecast",
                ),
                ("blocked_candidates", OVERRIDE_MODEL, GUARD, "permanent_failure", GUARD, None),
                ("skipped_candidates", "model_0", "terminal_hydro_success", "skip_terminal", None, None),
            ]


def test_d12_with_strict_warm_start_off_a_failed_one_model_cohort_keeps_its_cycle_a_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#3609: the ``test_c26`` layout under backfill, gfs alone, ``NHMS_REQUIRE_FORECAST_WARM_START`` off.

    The shared cohort's model-less ``state_save_qc`` row succeeded for its
    members only; it is not the override model's completion, whose own convert
    ``permanently_failed``.  This harness gives every model a ``None`` strict
    (and successor) resolution, so completion scoring skips its per-model
    branch: the cycle's ``gap`` (instead of ``complete``) comes from the
    ``has_completed_pipeline`` fallback answering no for the override model and
    the ``candidate_state`` loop after it, not from the D8.9 compat shortcut.
    The shortcut (``candidate_pipeline_already_complete``, live because the
    harness unsets the switch on every pass) is covered by the direct calls at
    the end: no for the override model, yes for the members.  The override
    model is listed as blocked by the guard on every pass.
    """

    chain, rows = _split_chain_with_canonical_ready(
        tmp_path,
        monkeypatch,
        _ConvertFailsFor(f"_convert_{OVERRIDE_MODEL}"),
        now=_dt(PASS_NOW),
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )
    assert (rows["None"]["status"], rows[OVERRIDE_MODEL]["status"]) == ("succeeded", "permanently_failed")

    for index in range(1, CANONICAL_READY_PASSES + 1):
        result, submitted = chain.run(_dt(PASS_NOW) + timedelta(minutes=5 * index))

        assert scheduler_generation_gate.forecast_warm_start_env_enabled(chain.scheduler) is False
        assert submitted == 0
        assert _source_cycle_audit(result, "gfs") == (0, 4)
        assert _face(result) == ("planned", 0, 0, 2)
        assert result.evidence["candidates"] == []
        blocked = _state_evidence(result, "blocked_candidates")
        assert (
            blocked[OVERRIDE_MODEL]["reason"],
            blocked[OVERRIDE_MODEL]["decision"],
            blocked[OVERRIDE_MODEL]["failure"]["stage"],
        ) == (GUARD, "permanent_failure", "convert")
        shortcut = {
            model_id: scheduler_generation_gate.candidate_pipeline_already_complete(
                chain.scheduler,
                # The shortcut reads only these three fields of the candidate.
                SimpleNamespace(source_id="gfs", cycle_time_utc=_dt(CHAIN_FAILED_CYCLE), model_id=model_id),
            )
            for model_id in MEMBERS
        }
        assert shortcut == {"model_0": True, "model_1": True, OVERRIDE_MODEL: False}


def test_d7_measured_the_same_sources_next_cycle_after_the_failed_cycle_left_the_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.9b, a measurement for the owner's question (a) (no production change).

    One source, the 00Z shared convert fails, the 12Z cycle waits
    ``backfill_deferred_waiting_for_prior_cycle``.  Then the window moves past 00Z
    the way ``test_a5`` moves it (``lookback`` 32 -> 6 at 12Z: edge 06Z).  On the
    first pass after that the 12Z members have NO state decision (decision and
    reason ``None``, ``restart_stage`` ``convert``) and are dispatched under a new
    ``cycle_gfs_2026052112_convert_cohort_<digest>`` run -- not held, by no
    reason.  This harness wires no strict warm-start resolution
    (``strict_warm_start_for_candidate`` answers ``None``), so the production
    warm-start predecessor gate is NOT exercised here.  The chain then runs to
    its terminal stage, and on the pass after that the 12Z cycle scores
    ``complete``: nothing is selected.
    """

    chain = _Chain(
        tmp_path,
        monkeypatch,
        members=3,
        cycles=(CHAIN_FAILED_CYCLE, NEWER_CYCLE),
        runtime=_ConvertFailsFor("_2026052100_"),
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )
    now = _dt(PASS_NOW)
    held = [chain.run(now + timedelta(minutes=5 * index)) for index in range(2)]
    assert [submitted for _result, submitted in held] == [1, 0]
    assert _face(held[1][0]) == ("planned", 0, 0, 3)
    assert _deferred(held[1][0].evidence) == [("gfs_2026052112", DEFERRED_PRIOR)]

    chain.config["lookback_hours"] = 6
    moved, submitted = chain.run(now + timedelta(minutes=10))

    assert (submitted, _face(moved)) == (4, ("submission_failed", 0, 3, 0))
    assert _deferred(moved.evidence) == []
    assert _source_cycle_audit(moved, "gfs") == (0, 1)
    assert _pass_decisions(moved) == [("candidates", model_id, None, None, None, "convert") for model_id in MEMBERS]
    assert {row["cycle_id"] for row in moved.evidence["candidates"]} == {"gfs_2026052112"}
    assert [(basin["model_id"], basin["restart_stage"]) for basin in chain.dispatches[-1]] == [
        (model_id, "convert") for model_id in MEMBERS
    ]
    assert {str(basin["orchestration_run_id"]) for basin in chain.dispatches[-1]} == {
        str(chain.dispatches[-1][0]["orchestration_run_id"])
    }
    assert str(chain.dispatches[-1][0]["orchestration_run_id"]).startswith("cycle_gfs_2026052112_convert_cohort_")

    following, submitted = chain.run(now + timedelta(minutes=15))

    assert (submitted, _face(following)) == (0, ("planned", 0, 0, 0))
    assert _source_cycle_audit(following, "gfs") == (1, 0)
    assert _pass_decisions(following) == []


# Three ascending cycle times for the three-source scenarios (#3595 fix pass 1).
T1_CYCLE = "2026-05-21T00:00:00Z"
T2_CYCLE = "2026-05-21T06:00:00Z"
T3_CYCLE = "2026-05-21T12:00:00Z"
GLOBAL_TURN_TYPES = (LIFTED_TYPE, "backfill_deferred", "backfill_leg")


def _global_turn_types(evidence: Mapping[str, object]) -> list[str]:
    """The ``type`` of every lifted, global-deferred and leg entry of ``source_cycles``, in evidence order."""

    return [
        str(item["type"])
        for item in evidence["source_cycles"]
        if item.get("type") in GLOBAL_TURN_TYPES
        and (item.get("type") != "backfill_deferred" or item.get("reason") == DEFERRED_GLOBAL_PRIOR)
    ]


def test_d8_consecutive_guard_held_cycle_times_each_pass_the_turn_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec "Consecutive guard-held cycle times each pass the turn on", through ``run_once``.

    gfs at T1 and IFS at T2 are guard-held (their one model blocked by the guard),
    ERA5 has an ordinary gap at T3: all three stay selected, ERA5 converts, one
    lifted entry per lifted cycle in ascending cycle order, count 2.
    """

    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={
            ("gfs", T1_CYCLE): _permanent_convert_state(T1_CYCLE, "SLURM_JOB_FAILED"),
            ("IFS", T2_CYCLE): _permanent_convert_state(T2_CYCLE, "CONVERT_FAILED", source_id="IFS"),
        },
        cycles={"gfs": (T1_CYCLE,), "IFS": (T2_CYCLE,), "ERA5": (T3_CYCLE,)},
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )

    result = scheduler.run_once()

    assert _submitted(orchestrator) == [("ERA5", _dt(T3_CYCLE), ["convert"])]
    assert _blocked(result.evidence) == [("gfs_2026052100", GUARD), ("ifs_2026052106", GUARD)]
    assert [(row["source_id"], row["model_id"]) for row in result.evidence["blocked_candidates"]] == [
        ("gfs", "model_a"),
        ("IFS", "model_a"),
    ]
    assert _deferred(result.evidence) == []
    assert _lifted(result.evidence) == [
        {
            "type": LIFTED_TYPE,
            "source_id": "gfs",
            "cycle_id": "gfs_2026052100",
            "cycle_time_utc": T1_CYCLE,
            "cycle_hour": 0,
            "reason": LIFTED_REASON,
            "guard_held_model_count": 1,
            "terminal_model_count": 0,
        },
        {
            "type": LIFTED_TYPE,
            "source_id": "IFS",
            "cycle_id": "ifs_2026052106",
            "cycle_time_utc": T2_CYCLE,
            "cycle_hour": 6,
            "reason": LIFTED_REASON,
            "guard_held_model_count": 1,
            "terminal_model_count": 0,
        },
    ]
    assert result.evidence["backfill"]["global_deferral_lifted_count"] == 2
    assert _global_turn_types(result.evidence) == [LIFTED_TYPE, LIFTED_TYPE, "backfill_leg"]


def test_d9_two_sources_at_one_cycle_time_one_guard_held_still_hold_the_later_third(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec "Two sources at one cycle time, one guard-held", through ``run_once``.

    gfs and IFS both select T1; gfs is guard-held, IFS has an ordinary gap.  The
    T1 group does not pass the turn on: both stay selected (IFS converts, gfs is
    blocked), ERA5's later T3 waits for the global prior cycle, count 0.
    """

    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch,
        tmp_path,
        states={("gfs", T1_CYCLE): _permanent_convert_state(T1_CYCLE, "SLURM_JOB_FAILED")},
        cycles={"gfs": (T1_CYCLE,), "IFS": (T1_CYCLE,), "ERA5": (T3_CYCLE,)},
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )

    result = scheduler.run_once()

    assert _submitted(orchestrator) == [("IFS", _dt(T1_CYCLE), ["convert"])]
    assert _blocked(result.evidence) == [("gfs_2026052100", GUARD)]
    assert _deferred(result.evidence) == [("era5_2026052112", DEFERRED_GLOBAL_PRIOR)]
    assert _lifted(result.evidence) == []
    assert result.evidence["backfill"]["global_deferral_lifted_count"] == 0
    assert _global_turn_types(result.evidence) == ["backfill_deferred", "backfill_leg"]


def _registry_scheduler(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    models: Sequence[Mapping[str, object]],
    model_states: Mapping[tuple[str, str, str], dict[str, object]],
    cycles: Mapping[str, tuple[str, ...]],
    **config: object,
) -> tuple[scheduler_module.ProductionScheduler, FakeProductionOrchestrator]:
    """``_two_model_scheduler`` over the registry rows ``models``."""

    sources = tuple(cycles)
    seeded = {
        (source, cycle): _raw_ready_state(_dt(cycle), source_id=source)
        for source in sources
        for cycle in cycles[source]
    }
    orchestrator = FakeProductionOrchestrator()
    scheduler = scheduler_module.ProductionScheduler(
        _db_free_pass_config(
            monkeypatch,
            tmp_path,
            now=_dt(PASS_NOW),
            dry_run=False,
            sources=sources,
            no_progress_circuit_passes=CIRCUIT_PASSES,
            **config,
        ),
        registry=FakeRegistry(list(models)),
        adapters={source: FakeAdapter(source, [(cycle, True) for cycle in cycles[source]]) for source in sources},
        active_repository=_PerModelCycleStates(seeded, model_states),
        canonical_readiness_provider=_readiness_provider(
            *((source, cycle) for source in sources for cycle in cycles[source])
        ),
        orchestrator_factory=lambda _source_id: orchestrator,
    )
    return scheduler, orchestrator


def test_d10_the_lifted_entry_counts_the_models_in_scope_not_the_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``guard_held_model_count`` counts the guard-blocked models in the cycle's scope, not every registered model.

    The registry holds ``model_a`` and an IFS-only direct-grid variant
    (``tests/test_scheduler_backfill.py::_source_scoped_model``), which the source
    scope filters out of the gfs cycle.  Only ``model_a``'s gfs T1 state is the
    guard; the variant reads raw-ready, no decision.  gfs T1 is still guard-held
    and lifted with count 1; IFS at T2 is the anchor and converts; ERA5 at T3
    waits for the global prior cycle.
    """

    from dataclasses import replace

    from services.orchestrator import scheduler_candidates, scheduler_discovery
    from tests.test_scheduler_backfill import _source_scoped_model

    scheduler, orchestrator = _registry_scheduler(
        monkeypatch,
        tmp_path,
        models=[_model("model_a", "basin_a"), _source_scoped_model("model_x_ifs_only", "basin_x", source_ids=["ifs"])],
        model_states={("gfs", T1_CYCLE, "model_a"): _permanent_convert_state(T1_CYCLE, "SLURM_JOB_FAILED")},
        cycles={"gfs": (T1_CYCLE,), "IFS": (T2_CYCLE,), "ERA5": (T3_CYCLE,)},
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )
    registered = {model.model_id: model for model in scheduler._discover_models()[0]}
    assert sorted(registered) == ["model_a", "model_x_ifs_only"]
    (gfs_discovery,) = scheduler.adapters["gfs"].discover_cycles(_dt(T1_CYCLE), _dt(T1_CYCLE))
    # Trap guard: the variant is SCOPED OUT of the gfs cycle (a malformed contract would block it instead).
    out_of_scope = scheduler_candidates._direct_grid_model_source_is_out_of_scope
    assert out_of_scope(registered["model_x_ifs_only"], gfs_discovery) is True
    assert out_of_scope(registered["model_a"], gfs_discovery) is False
    # Control: with the scope filter off, the variant is in scope with no guard decision -> not guard-held.
    context = scheduler._discovery_context()
    selection = scheduler_discovery.SchedulerSourceCycle(
        discovery=gfs_discovery,
        horizon=context.source_horizon_metadata(gfs_discovery, scheduler.adapters["gfs"]),
    )
    models = tuple(registered.values())
    assert scheduler_discovery._cycle_is_guard_held(context, selection, models) is True
    unscoped = replace(context, model_source_is_out_of_scope=None)
    assert scheduler_discovery._cycle_is_guard_held(unscoped, selection, models) is False

    result = scheduler.run_once()

    assert [(row["source_id"], row["model_id"], row["reason"]) for row in result.evidence["blocked_candidates"]] == [
        ("gfs", "model_a", GUARD)
    ]
    assert [(call["source"], call["cycle_time"]) for call in orchestrator.calls] == [("IFS", _dt(T2_CYCLE))]
    assert _deferred(result.evidence) == [("era5_2026052112", DEFERRED_GLOBAL_PRIOR)]
    assert _lifted(result.evidence) == [
        {
            "type": LIFTED_TYPE,
            "source_id": "gfs",
            "cycle_id": "gfs_2026052100",
            "cycle_time_utc": T1_CYCLE,
            "cycle_hour": 0,
            "reason": LIFTED_REASON,
            "guard_held_model_count": 1,
            "terminal_model_count": 0,
        }
    ]
    assert result.evidence["backfill"]["global_deferral_lifted_count"] == 1
    # Lifted entries first, then the global-deferred ones, the leg entry last.
    assert _global_turn_types(result.evidence) == [LIFTED_TYPE, "backfill_deferred", "backfill_leg"]


def test_d11_an_all_terminal_cycle_scored_complete_is_not_selected_and_never_evaluated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#3610 2.3: gfs T1's one model reached terminal success -> ``complete``: not selected, no lifted entry.

    IFS T2 is the anchor (an ordinary gap) and converts, ERA5 T3 waits for the
    global prior cycle; the guard-held evaluation runs for IFS only.
    """

    from services.orchestrator import scheduler_discovery

    run_id = "fcst_gfs_2026052100_model_a"
    terminal = {
        **_raw_ready_state(_dt(T1_CYCLE)),
        "hydro_status": "published",
        "hydro_run": {"run_id": run_id, "status": "published", "output_uri": f"s3://nhms/runs/{run_id}/output/"},
        "run_manifest_initial_state": {
            "quality": "fresh",
            "state_id": "state_gfs_model_a_2026052100_gfs_2026052012_f012",
        },
    }
    scheduler, orchestrator = _registry_scheduler(
        monkeypatch,
        tmp_path,
        models=[_model("model_a", "basin_a")],
        model_states={("gfs", T1_CYCLE, "model_a"): terminal},
        cycles={"gfs": (T1_CYCLE,), "IFS": (T2_CYCLE,), "ERA5": (T3_CYCLE,)},
        backfill_enabled=True,
        lookback_hours=32,
        max_cycles_per_source=1,
    )
    (gfs_discovery,) = scheduler.adapters["gfs"].discover_cycles(_dt(T1_CYCLE), _dt(T1_CYCLE))
    assert scheduler._cycle_completion_status(gfs_discovery, scheduler._discover_models()[0]) == "complete"
    evaluated: list[str] = []
    original = scheduler_discovery._cycle_guard_hold_counts

    def recording(context: object, source_cycle: object, models: object) -> object:
        evaluated.append(source_cycle.discovery.cycle_id)  # type: ignore[attr-defined]
        return original(context, source_cycle, models)  # type: ignore[arg-type]

    monkeypatch.setattr(scheduler_discovery, "_cycle_guard_hold_counts", recording)

    result = scheduler.run_once()

    assert evaluated == ["ifs_2026052106"]
    assert [(call["source"], call["cycle_time"]) for call in orchestrator.calls] == [("IFS", _dt(T2_CYCLE))]
    assert _deferred(result.evidence) == [("era5_2026052112", DEFERRED_GLOBAL_PRIOR)]
    assert _lifted(result.evidence) == []
    assert result.evidence["backfill"]["global_deferral_lifted_count"] == 0
    assert _source_cycle_audit(result, "gfs") == (1, 0)
    assert [row for row in result.evidence["skipped_candidates"] if row["source_id"] == "gfs"] == []


# ---------------------------------------------------------------------------
# E -- #3600: a cancelled-row block names the row and the run to mark
# ---------------------------------------------------------------------------

CANCELLED_REASON = "manual_retry_required_after_cancelled"
CANCELLED_DECISION = "cancelled_manual_retry_required"


def _assert_cancelled_by_row(
    result: scheduler_module.SchedulerPassResult, rows_by_model: Mapping[str, Mapping[str, object]]
) -> None:
    """Exactly the models of ``rows_by_model`` are blocked as cancelled, each naming its cancelled row (#3600)."""

    blocked = {str(row["model_id"]): row for row in result.evidence["blocked_candidates"]}
    assert sorted(blocked) == sorted(rows_by_model)
    for model_id, job in rows_by_model.items():
        evidence = blocked[model_id]["state_evidence"]
        assert (blocked[model_id]["reason"], evidence["decision"], evidence["reason"]) == (
            CANCELLED_REASON,
            CANCELLED_DECISION,
            CANCELLED_REASON,
        )
        assert (evidence["pipeline_job_id"], evidence["cohort_run_id"]) == (job["job_id"], job["run_id"])
        assert evidence["identity"]["run_id"] == f"fcst_gfs_2026052100_{model_id}"


def _cancelled_split_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Chain:
    """Split ACTIVE: ``model_2`` runs as its own one-model cohort; every convert ends ``cancelled``."""

    return _shared_chain(
        tmp_path,
        monkeypatch,
        _CancelledConvert(),
        override_model_ids=(OVERRIDE_MODEL,),
        concurrent_submit_bound=1,
    )


def test_e1_a_cancelled_one_model_cohort_convert_row_is_named_on_that_models_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.2: the override model's one-model cohort row is named on its block; each shared member names the shared row."""

    chain = _cancelled_split_chain(tmp_path, monkeypatch)
    assert chain.run(_at(0))[1] == 2
    rows = {str(row["model_id"]): row for row in _convert_job_rows(chain.journal)}
    assert {model_id: row["status"] for model_id, row in rows.items()} == {
        "None": "cancelled",
        OVERRIDE_MODEL: "cancelled",
    }
    assert rows[OVERRIDE_MODEL]["run_id"] == f"cycle_gfs_2026052100_convert_{OVERRIDE_MODEL}"

    result, submitted = chain.run(_at(5))

    assert (submitted, _face(result)) == (0, ("planned", 0, 0, 3))
    _assert_cancelled_by_row(
        result, {"model_0": rows["None"], "model_1": rows["None"], OVERRIDE_MODEL: rows[OVERRIDE_MODEL]}
    )


@pytest.mark.parametrize("layout", ["shared", "one_model"])
def test_e2_the_tool_accepts_the_cancelled_rows_cohort_run_id_and_the_next_pass_dispatches_the_cohort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], layout: str
) -> None:
    """2.3: the ``cohort_run_id`` a cancelled block names is the run the tool marks, and marking it releases the cohort.

    Preview first (``would_mark`` the very row the block names, nothing written),
    then ``--execute``; the next pass decides ``manual_retry`` /
    ``manual_retry_requested`` for the cohort's candidates and dispatches them on
    the marked run: its convert is retried as ``<cancelled job id>_retry_1``.  The
    decision is asserted, not completion -- ``_CancelledConvert`` cancels the
    successor as well.  ``one_model``: only the override model's run is marked; the
    shared members stay blocked on their own cancelled row.
    """

    chain = _cancelled_split_chain(tmp_path, monkeypatch) if layout == "one_model" else _shared_chain(
        tmp_path, monkeypatch, _CancelledConvert()
    )
    chain.run(_at(0))
    rows = {str(row["model_id"]): row for row in _convert_job_rows(chain.journal)}
    blocked, submitted = chain.run(_at(5))
    assert submitted == 0
    released_models = (OVERRIDE_MODEL,) if layout == "one_model" else MEMBERS
    cancelled = rows[OVERRIDE_MODEL] if layout == "one_model" else rows["None"]
    evidence = _state_evidence(blocked, "blocked_candidates")[released_models[0]]
    run_id = str(evidence["cohort_run_id"])
    assert (run_id, evidence["pipeline_job_id"]) == (cancelled["run_id"], cancelled["job_id"])

    unmarked = _cycle_jobs(chain)
    exit_code, receipt = _manual_retry_tool(chain.journal, tmp_path / "preview.json", run_id, execute=False)
    (entry,) = receipt["runs"]
    assert (exit_code, entry["outcome"]) == (0, "preview_only")
    assert (entry["preview"]["decision"], entry["preview"]["job_id"], entry["preview"]["status"]) == (
        "would_mark",
        evidence["pipeline_job_id"],
        "cancelled",
    )
    assert _cycle_jobs(chain) == unmarked
    exit_code, receipt = _manual_retry_tool(chain.journal, tmp_path / "marker.json", run_id, execute=True)
    assert (exit_code, [run["outcome"] for run in receipt["runs"]]) == (0, ["marked"])
    capsys.readouterr()

    before = _cycle_jobs(chain)
    released, submitted = chain.run(_at(10))

    assert submitted == 1
    decisions = _state_evidence(released)
    assert sorted(decisions) == sorted(released_models)
    assert {(e["decision"], e["reason"]) for e in decisions.values()} == {("manual_retry", "manual_retry_requested")}
    assert [basin["orchestration_run_id"] for basin in chain.dispatches[-1]] == [run_id] * len(released_models)
    new_rows = {job_id: row for job_id, row in _cycle_jobs(chain).items() if job_id not in before}
    assert {job_id: (row["run_id"], row["stage"]) for job_id, row in new_rows.items()} == {
        f"{cancelled['job_id']}_retry_1": (run_id, "convert")
    }
    if layout == "one_model":
        _assert_cancelled_by_row(released, {"model_0": rows["None"], "model_1": rows["None"]})
    else:
        assert released.evidence["blocked_candidates"] == []


def test_e3_after_a_manual_retry_whose_successor_is_cancelled_again_the_evidence_names_the_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """2.4: the original cancelled row is followed by its cancelled ``_retry_1`` successor: the successor is named.

    And the tool marks the run the renewed block names again (preview ``would_mark`` that row).
    """

    chain = _shared_chain(tmp_path, monkeypatch, _CancelledConvert())
    chain.run(_at(0))
    blocked, _submitted = chain.run(_at(5))
    (original,) = _convert_job_rows(chain.journal)
    _assert_cancelled_by_row(blocked, dict.fromkeys(MEMBERS, original))
    assert _mark(chain, blocked, "model_0", tmp_path / "marker.json") == original["run_id"]
    capsys.readouterr()
    assert chain.run(_at(10))[1] == 1

    result, submitted = chain.run(_at(15))

    rows = {str(row["job_id"]): row for row in _convert_job_rows(chain.journal)}
    successor = rows[f"{original['job_id']}_retry_1"]
    assert (successor["status"], successor["run_id"]) == ("cancelled", original["run_id"])
    assert rows[str(original["job_id"])]["status"] == "cancelled"
    assert submitted == 0
    _assert_cancelled_by_row(result, dict.fromkeys(MEMBERS, successor))
    exit_code, receipt = _manual_retry_tool(
        chain.journal, tmp_path / "preview.json", str(original["run_id"]), execute=False
    )
    capsys.readouterr()
    (entry,) = receipt["runs"]
    assert (exit_code, entry["preview"]["decision"], entry["preview"]["job_id"]) == (
        0,
        "would_mark",
        successor["job_id"],
    )


CANCELLED_RUN = "cycle_gfs_2026052106_convert_model_a"
OTHER_RUN = "cycle_gfs_2026052106_full_model_a"


def _injected_row(job_id: str, run_id: str, stage: str, status: str, finished_at: str) -> dict[str, object]:
    """A row in ``_permanent_convert_state``'s shape (single-member cohort, ``model_a``)."""

    return {
        "job_id": job_id,
        "run_id": run_id,
        "cycle_id": "gfs_2026052106",
        "model_id": "model_a",
        "job_type": {"convert": "convert_canonical", "forcing": "produce_forcing_array"}[stage],
        "stage": stage,
        "status": status,
        "retry_count": 0,
        "error_code": None,
        "finished_at": finished_at,
        "updated_at": finished_at,
    }


def _cancelled_block(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    jobs: list[dict[str, object]],
    *,
    pipeline_status: str | None = "cancelled",
    hydro_status: str | None = None,
) -> dict[str, object]:
    """Run one pass over an injected state and return the cancelled block's evidence (asserting the decision)."""

    state = _permanent_convert_state(FAILED_CYCLE, "SLURM_JOB_FAILED")
    for key in ("pipeline_status", "failed_stage", "error_code", "retry_count"):
        del state[key]
    state["pipeline_jobs"] = jobs
    if pipeline_status is not None:
        state["pipeline_status"] = pipeline_status
    if hydro_status is not None:
        state["hydro_status"] = hydro_status
    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch, tmp_path, states={("gfs", FAILED_CYCLE): state}, cycles={"gfs": (FAILED_CYCLE,)}
    )

    result = scheduler.run_once()

    assert orchestrator.calls == []
    assert result.evidence["candidates"] == []
    (row,) = result.evidence["blocked_candidates"]
    evidence = row["state_evidence"]
    assert (row["reason"], evidence["decision"], evidence["reason"]) == (
        CANCELLED_REASON,
        CANCELLED_DECISION,
        CANCELLED_REASON,
    )
    assert evidence["identity"]["run_id"] == "fcst_gfs_2026052106_model_a"
    return evidence


@pytest.mark.parametrize(
    "jobs",
    [
        pytest.param([], id="no_job_rows"),
        pytest.param(
            [_injected_row("job_convert", CANCELLED_RUN, "convert", "succeeded", "2026-05-21T06:20:00Z")],
            id="no_cancelled_row",
        ),
        pytest.param(
            [
                _injected_row("job_convert", CANCELLED_RUN, "convert", "cancelled", "2026-05-21T06:20:00Z"),
                _injected_row("job_rerun_convert", OTHER_RUN, "convert", "succeeded", "2026-05-21T06:30:00Z"),
            ],
            id="cancelled_row_rerun_on_another_run",
        ),
    ],
)
def test_e4_a_hydro_cancelled_block_without_a_current_cancelled_row_names_neither_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: list[dict[str, object]]
) -> None:
    """2.5: only ``hydro_status`` is cancelled; no cancelled job row, or one a later convert row superseded.

    The superseded row's run would be a stale target for the tool, so it is not
    named -- not as ``None`` either.
    """

    evidence = _cancelled_block(tmp_path, monkeypatch, jobs, pipeline_status=None, hydro_status="cancelled")

    assert "pipeline_job_id" not in evidence
    assert "cohort_run_id" not in evidence


def test_e5_a_current_cancelled_row_of_a_non_cycle_run_names_only_its_job_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.5: ``cohort_run_id`` only for a cycle-scope run; ``pipeline_job_id`` always."""

    run_id = "fcst_gfs_2026052106_model_a"
    jobs = [_injected_row("job_fcst_convert", run_id, "convert", "cancelled", "2026-05-21T06:20:00Z")]

    evidence = _cancelled_block(tmp_path, monkeypatch, jobs)

    assert evidence["pipeline_job_id"] == "job_fcst_convert"
    assert "cohort_run_id" not in evidence


def test_e6_of_two_current_cancelled_rows_of_different_stages_the_latest_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.5: a cancelled convert row and a LATER cancelled forcing row, neither followed by a row of its stage."""

    jobs = [
        _injected_row("job_convert", CANCELLED_RUN, "convert", "cancelled", "2026-05-21T06:20:00Z"),
        _injected_row("job_forcing", CANCELLED_RUN, "forcing", "cancelled", "2026-05-21T06:30:00Z"),
    ]

    evidence = _cancelled_block(tmp_path, monkeypatch, jobs)

    assert (evidence["pipeline_job_id"], evidence["cohort_run_id"]) == ("job_forcing", CANCELLED_RUN)


def test_e7_a_summarized_pass_keeps_the_cancelled_row_on_every_blocked_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.6: ``test_c20`` for the cancelled rung -- both keys at each summarized row's top level."""

    chain = _shared_chain(tmp_path, monkeypatch, _CancelledConvert())
    chain.run(_at(0))
    (row,) = _convert_job_rows(chain.journal)
    full, _submitted = chain.run(_at(5))
    full_bytes = Path(full.artifact_path).stat().st_size
    monkeypatch.setattr("services.orchestrator.scheduler.MAX_EVIDENCE_BYTES", full_bytes // 2)

    summarized, _submitted = chain.run(_at(10))

    written, blocked = _written_blocked_rows(summarized)
    assert written["evidence_compaction"]["mode"] == "non_blocking_summary"
    assert "limit" not in written
    assert sorted(item["model_id"] for item in blocked) == list(MEMBERS)
    for item in blocked:
        assert "state_evidence" not in item
        assert (item["reason"], item["pipeline_job_id"], item["cohort_run_id"]) == (
            CANCELLED_REASON,
            row["job_id"],
            row["run_id"],
        )


def test_e8_the_permanent_failure_rung_still_names_the_failed_row_beside_a_newer_cancelled_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.9: injected (no real-chain state reaches the permanent rung with a cancelled latest row)."""

    state = _permanent_convert_state(FAILED_CYCLE, "SLURM_JOB_FAILED")
    (failed,) = state["pipeline_jobs"]
    newer = _injected_row("job_cancelled_convert", CANCELLED_RUN, "convert", "cancelled", "2026-05-21T06:30:00Z")
    state["pipeline_jobs"] = [failed, newer]
    scheduler, orchestrator, _repository = _scheduler(
        monkeypatch, tmp_path, states={("gfs", FAILED_CYCLE): state}, cycles={"gfs": (FAILED_CYCLE,)}
    )

    (row,) = scheduler.run_once().evidence["blocked_candidates"]

    assert orchestrator.calls == []
    evidence = row["state_evidence"]
    assert (row["reason"], evidence["decision"]) == (GUARD, "permanent_failure")
    assert (evidence["pipeline_job_id"], evidence["cohort_run_id"]) == (failed["job_id"], failed["run_id"])


def test_e9_only_a_later_row_of_the_same_stage_supersedes_a_cancelled_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later row of ANOTHER stage does not supersede: the cancelled convert row is still named."""

    jobs = [
        _injected_row("job_convert", CANCELLED_RUN, "convert", "cancelled", "2026-05-21T06:20:00Z"),
        _injected_row("job_forcing", OTHER_RUN, "forcing", "succeeded", "2026-05-21T06:30:00Z"),
    ]

    evidence = _cancelled_block(tmp_path, monkeypatch, jobs)

    assert (evidence["pipeline_job_id"], evidence["cohort_run_id"]) == ("job_convert", CANCELLED_RUN)


def test_e10_a_repaired_cancelled_row_is_not_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancelled row annotated ``repair_status: repaired`` is repaired-stage evidence: neither key."""

    jobs = [
        {
            **_injected_row("job_convert", CANCELLED_RUN, "convert", "cancelled", "2026-05-21T06:20:00Z"),
            "repair_status": "repaired",
        }
    ]

    evidence = _cancelled_block(tmp_path, monkeypatch, jobs)

    assert "pipeline_job_id" not in evidence
    assert "cohort_run_id" not in evidence
