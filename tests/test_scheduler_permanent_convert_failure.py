"""What the scheduler and the stall probe do TODAY after a permanently failed convert (issue #3574, slice 1).

Test-only pins of current behaviour; no production code changes with this module.
The question of #3574: a cycle's canonical convert fails deterministically (the
Slurm job fails, the row ends ``permanently_failed`` with ``SLURM_JOB_FAILED`` or
``CONVERT_FAILED``).  What do later scheduler passes do with that cycle, what
happens to later cycles of the same source and of the other source, and does an
existing alert lane tell the operator?

Two kinds of state reach the scheduler here, and they do NOT behave alike:

* ``test_a1``-``test_a6`` inject the candidate state through a fake repository, in
  the shape the real file journal projects for a SINGLE-MEMBER convert cohort
  (the convert row names its ``model_id``).  ``test_a7_*single_member*`` shows that
  this is what the real journal writes for one model, and that it blocks as
  ``permanent_failure_guard``.
* ``test_a7_*`` drive the real chain end to end -- ``ProductionScheduler.run_once``
  -> the real ``ForecastOrchestrator`` -> the real ``FileOrchestrationJournalRepository``
  -> ``run_once`` again -- with only Slurm faked.  Which convert row a candidate
  gets depends on its execution cohort:

  - A cohort of more than one model writes ONE model-less convert row
    (``chain_runtime_utils._cycle_pipeline_job_model_id``, a rule older than
    #2543).  #2546 made that row record ``cohort_members`` and the journal
    projects it ``cohort_membership=member``, but ``convert`` is deliberately not
    in ``COHORT_MEMBER_ATTRIBUTED_STAGES`` (``scheduler_state_types.py``, already
    pinned by ``tests/test_convert_cohort_members.py``).  So for each member the
    permanently failed row is ``legacy_non_authoritative``
    (``scheduler_state_evidence_owner._candidate_state_identity_validation``), is
    dropped from the decision state together with the top-level failure fields
    (``scheduler_state_identity_filter._candidate_state_decision_views``), and the
    state decision is ``None``.  Each later pass re-dispatches these
    DEFAULT-GROUP candidates at ``convert``; the orchestrator re-reads the same
    permanently failed row and submits nothing to Slurm, and the pass reports them
    as submitted AND failed.
  - #2543 split each cohort by the Slurm gateway's resource-profile override
    keys (active only with the ``slurm`` gateway backend): every override model
    runs as its own one-model cohort, whose convert row names its model, and that
    candidate IS blocked as ``permanent_failure_guard``
    (``test_a7_real_chain_override_model_*``).  Production lists override models.

  Recon (``.workplans/3574/recon.md`` item 1) and the issue brief expected
  ``blocked: permanent_failure_guard`` for every candidate; that holds for
  single-member cohorts only.

The ``b``-series pins the observation side: the real no-progress tracker update
(``scheduler_no_progress.observe_pass``, reached through its single call site in
``run_once``) and the real stall probe (``scripts/node22_scheduler_stall_health.py``)
run over the evidence root the real passes wrote.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from packages.common.contracts.time_normalization import cycle_id_for, format_cycle_time
from scripts import node22_scheduler_stall_health as probe
from services.orchestrator import scheduler as scheduler_module
from services.orchestrator import scheduler_no_progress
from services.orchestrator.chain_stages import COMPUTE_STATE_SAVE_QC_TERMINAL_STAGE
from services.orchestrator.file_orchestration_journal import (
    FileJournalRetryService,
    FileOrchestrationJournalRepository,
)
from services.orchestrator.retry import RetryConfig
from tests.test_cohort_membership_attribution import _Runtime
from tests.test_node22_scheduler_stall_health import (
    SUPPRESSED_REASON,
    _receipt,
    _run,
    _systemd_timestamp,
    _timer_properties,
)
from tests.test_orchestration_chain import _orchestrator
from tests.test_production_scheduler import (
    FakeActiveRepository,
    FakeAdapter,
    FakeCanonicalReadinessProvider,
    FakeProductionOrchestrator,
    FakeRegistry,
    _db_free_pass_config,
    _dt,
    _model,
    _raw_ready_state,
)
from workers.canonical_converter.converter import evaluate_canonical_readiness

ERROR_CODES = ("SLURM_JOB_FAILED", "CONVERT_FAILED")
GUARD = "permanent_failure_guard"
TRACKER_REASON = f"blocked:{GUARD}"
DEFERRED_PRIOR = "backfill_deferred_waiting_for_prior_cycle"
DEFERRED_GLOBAL_PRIOR = "backfill_deferred_waiting_for_global_prior_cycle"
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


def _readiness_provider(*pairs: tuple[str, str]) -> FakeCanonicalReadinessProvider:
    return FakeCanonicalReadinessProvider({(source, _dt(cycle)): _readiness(source, cycle) for source, cycle in pairs})


def _permanent_convert_state(cycle: str, error_code: str, *, source_id: str = "gfs") -> dict[str, object]:
    """Raw ready, canonical not ready, convert ``permanently_failed`` -- injected.

    The row is the one the real journal writes for a SINGLE-MEMBER convert cohort
    (``test_a7_real_chain_single_member_*``): it names ``model_id`` and its run id
    is ``cycle_<src>_<stamp>_convert_<model>`` -- also the shape of a #2543 override
    model's own cohort.  A default-group cohort of several models writes a
    model-less row instead, which does not block (``test_a7_*default_group*``).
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
    ("backfill_enabled", "ifs_cycle", "ifs_deferred"),
    [
        # Legacy: every source picks its own newest cycle; IFS is untouched.
        (False, NEWER_CYCLE, None),
        # Backfill, the IFS gap is at the SAME cycle time as the failed gfs cycle:
        # both are the global oldest, IFS converts.
        (True, FAILED_CYCLE, None),
        # Backfill, the oldest IFS gap is LATER than the failed gfs cycle: the global
        # oldest-first rule (``scheduler_discovery.discover_cycles``) defers it as
        # well -- the wedge is cross-source, not per-source.
        (True, NEWER_CYCLE, DEFERRED_GLOBAL_PRIOR),
    ],
)
def test_a6_the_other_source_in_the_same_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backfill_enabled: bool,
    ifs_cycle: str,
    ifs_deferred: str | None,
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
    if ifs_deferred is None:
        assert _submitted(orchestrator) == [("IFS", _dt(ifs_cycle), ["convert"])]
        assert _deferred(result.evidence) == []
    else:
        assert orchestrator.calls == []
        assert result.evidence["counts"]["submitted_count"] == 0
        assert _deferred(result.evidence) == [(cycle_id_for("IFS", _dt(ifs_cycle)), ifs_deferred)]


# ---------------------------------------------------------------------------
# A7 -- the real chain: scheduler -> orchestrator -> file journal -> scheduler
# ---------------------------------------------------------------------------


# NFS-required discovery surfaces only the 00Z / 12Z production cadence, so the
# real-chain cycles sit on it.  A single-cycle pass runs at 06Z (window end 06Z:
# only 00Z is discovered), a two-cycle backfill pass at 12Z.
CHAIN_FAILED_CYCLE = "2026-05-21T00:00:00Z"
CHAIN_FAILED_CYCLE_ID = "gfs_2026052100"
CHAIN_SINGLE_CYCLE_NOW = "2026-05-21T06:00:00Z"


def _write_nfs_raw_manifest(tmp_path: Path, cycle: str) -> None:
    """A node-27 raw manifest under the DB-free env's raw authority root (``tmp_path/object-store``)."""

    stamp = format_cycle_time(_dt(cycle))
    raw_key = f"raw/gfs/{stamp}/gfs.t{stamp[-2:]}z.f000.grib2"
    root = tmp_path / "object-store"
    (root / raw_key).parent.mkdir(parents=True, exist_ok=True)
    (root / raw_key).write_bytes(b"raw")
    entry = {"remote_url": "https://example.invalid", "local_key": raw_key, "variable": "v", "forecast_hour": 0}
    (root / f"raw/gfs/{stamp}/manifest.json").write_text(
        json.dumps(
            {
                "source_id": "gfs",
                "cycle_time": _dt(cycle).isoformat(),
                "manifest_uri": f"s3://nhms/raw/gfs/{stamp}/manifest.json",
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

    monkeypatch.setenv("NHMS_ORCHESTRATOR_TERMINAL_STAGE", COMPUTE_STATE_SAVE_QC_TERMINAL_STAGE)
    monkeypatch.setenv("NHMS_SCHEDULER_REQUIRE_NFS_RAW_MANIFEST", "true")
    if override_model_ids:
        _activate_resource_profile_split(tmp_path, monkeypatch, override_model_ids)
    else:
        monkeypatch.delenv("SLURM_GATEWAY_BACKEND", raising=False)
    runtime = _Runtime(fail_stage="convert", error_code_by_stage={"convert": error_code})
    retry_config = RetryConfig(backoff_schedule=[0])
    assert retry_config.max_retries > 0
    results: list[scheduler_module.SchedulerPassResult] = []
    submissions: list[int] = []
    journal = FileOrchestrationJournalRepository(tmp_path / "workspace" / "journal")
    evidence_dir = tmp_path
    for index in range(passes):
        pass_config = _db_free_pass_config(
            monkeypatch,
            tmp_path,
            now=_dt(now) + timedelta(minutes=5 * index),
            dry_run=False,
            no_progress_circuit_passes=CIRCUIT_PASSES,
            **config,
        )
        for cycle in cycles:
            _write_nfs_raw_manifest(tmp_path, cycle)
        orchestrator = _orchestrator(
            tmp_path / "orchestrator",
            journal,
            runtime,
            retry_service=FileJournalRetryService(journal, retry_config),
            terminal_stage=COMPUTE_STATE_SAVE_QC_TERMINAL_STAGE,
        )
        scheduler = scheduler_module.ProductionScheduler(
            pass_config,
            registry=FakeRegistry([_model(f"model_{member}", f"basin_{member}") for member in range(members)]),
            adapters={"gfs": FakeAdapter("gfs", [(cycle, True) for cycle in cycles])},
            active_repository=FileOrchestrationJournalRepository(journal.root),
            canonical_readiness_provider=_readiness_provider(*(("gfs", cycle) for cycle in cycles)),
            orchestrator_factory=lambda _source_id, orchestrator=orchestrator: orchestrator,
        )
        before = len(runtime.submissions)
        results.append(scheduler.run_once())
        submissions.append(len(runtime.submissions) - before)
        evidence_dir = _evidence_dir(scheduler)
    return results, submissions, journal, evidence_dir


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


@pytest.mark.parametrize("error_code", ERROR_CODES)
def test_a7_real_chain_default_group_candidates_are_redispatched_every_pass_not_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """A7, three models, no override model (split inactive): one default-group cohort.

    Brief and recon expected ``blocked``; it is not.  The model-less convert cohort
    row is dropped from every member's decision state (module docstring:
    ``convert`` is not in ``COHORT_MEMBER_ATTRIBUTED_STAGES``), the state decision
    is ``None``, and each candidate is dispatched at ``convert`` again on every
    pass.  The orchestrator re-reads the permanently failed row and sends nothing
    to Slurm, so each pass reports every candidate as submitted and failed: no
    blocked row, no new Slurm job.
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

    assert _convert_rows(journal, CHAIN_FAILED_CYCLE_ID) == [(None, "permanently_failed", error_code)]
    assert submissions == [1, 0, 0]
    assert [_face(result) for result in results] == [("submitted_partial", 3, 3, 0)] * 3
    for result in results[1:]:
        assert result.evidence["blocked_candidates"] == []
        assert {row["cycle_id"] for row in result.evidence["candidates"]} == {CHAIN_FAILED_CYCLE_ID}
        assert {row["state_evidence"].get("restart_stage") for row in result.evidence["candidates"]} == {"convert"}


def test_a7_real_chain_default_group_only_backfill_redispatches_the_failed_cycle_and_defers_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A7 + A4 for a cycle whose candidates are ALL default-group: the wedge without a blocked row.

    Backfill keeps selecting the failed (older) cycle, which is re-dispatched and
    fails again each pass; the newer cycle stays deferred.  With an override
    model in the cycle, see ``test_a7_real_chain_override_model_*``.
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

    assert _convert_rows(journal, CHAIN_FAILED_CYCLE_ID) == [(None, "permanently_failed", "SLURM_JOB_FAILED")]
    assert _convert_rows(journal, "gfs_2026052112") == []
    assert submissions == [1, 0, 0]
    for result in results:
        assert _face(result) == ("submitted_partial", 3, 3, 0)
        assert {row["cycle_id"] for row in result.evidence["candidates"]} == {CHAIN_FAILED_CYCLE_ID}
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


def test_a7_real_chain_override_model_is_blocked_while_default_group_candidates_are_redispatched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A7, split ACTIVE (#2543): the MIXED outcome on one failed cycle.

    The override model's one-model cohort writes a convert row naming it and is
    blocked as ``permanent_failure_guard`` from pass two on; the default-group
    cohort (model_0, model_1) writes one model-less row and its candidates are
    re-dispatched at ``convert`` on every pass.  Nothing reaches Slurm after pass
    one; the newer cycle stays deferred throughout.
    """

    results, submissions, journal, _evidence = _override_chain_passes(tmp_path, monkeypatch, passes=OVERRIDE_PASSES)

    split = results[0].evidence["resource_profile_split"]
    assert (split["active"], split["inactive_reason"], split["applied_override_model_ids"]) == (
        True,
        None,
        [OVERRIDE_MODEL],
    )
    assert sorted(
        _convert_rows(journal, CHAIN_FAILED_CYCLE_ID), key=lambda row: str(row[0])
    ) == [
        (None, "permanently_failed", "SLURM_JOB_FAILED"),
        (OVERRIDE_MODEL, "permanently_failed", "SLURM_JOB_FAILED"),
    ]
    assert submissions == [2] + [0] * (OVERRIDE_PASSES - 1)
    assert _face(results[0]) == ("submitted_partial", 3, 3, 0)
    for result in results[1:]:
        assert _face(result) == ("submitted_partial", 2, 2, 1)
        blocked = result.evidence["blocked_candidates"]
        assert [(row["model_id"], row["reason"], row["state_evidence"]["stage"]) for row in blocked] == [
            (OVERRIDE_MODEL, GUARD, "convert")
        ]
        assert sorted(
            (row["model_id"], row["state_evidence"].get("restart_stage")) for row in result.evidence["candidates"]
        ) == [("model_0", "convert"), ("model_1", "convert")]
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


def test_b1_blocked_guard_with_progress_elsewhere_opens_the_circuit_but_the_mail_names_no_subject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """B1: verdict ``no_progress_circuit_open``, exit 1 -- and the mail does NOT name the cycle.

    The unit (``nhms-node22-scheduler-stall-health.service``) runs the probe with no
    ``--json`` and no ``EnvironmentFile``; the failure mail carries the unit's last
    30 journal lines, i.e. the probe's stderr.  That is one ``verdict=`` line with
    the runbook anchor.  The subject id and ``blocked:permanent_failure_guard``
    live only in the receipt (``latest.json`` under the receipt root).  The brief
    expected them in the mail.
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
        "node22-scheduler-stall-health: verdict=no_progress_circuit_open exit_code=1 "
        f"timer={probe.DEFAULT_TIMER_UNIT} service={probe.DEFAULT_SERVICE_UNIT} "
        "runbook=docs/runbooks/production-ops/stuck-detection.md#stall-no-progress-circuit-open"
    ]
    assert candidate_id not in stderr
    assert GUARD not in stderr
    assert "2026052106" not in stderr


def test_b1_blocked_guard_with_nothing_else_submitting_is_submission_stalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """B1, the wedged-everything geometry (A4 / A6 cross-source): slot 11 outranks the circuit.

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
    assert GUARD not in stderr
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


def test_b6_a_cycle_with_no_override_candidate_is_invisible_to_the_tracker_and_the_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """B6: a failed cycle whose candidates are ALL default-group reaches no lane.

    No tracker entry, every pass ``progress``, probe ``ok``: past both probe
    thresholds (3 here) the verdict is still ``ok`` with exit 0, so the unit never
    fails and no mail is sent.  True only for a cycle with NO override candidate;
    with one, ``test_b7_*`` shows the override candidate opening the circuit.
    """

    passes = CIRCUIT_PASSES + 1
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

    for result in results:
        assert scheduler_no_progress.candidate_observations(result.evidence).observations == ()
        assert probe.classify_pass(result.evidence)[0] == probe.SHAPE_PROGRESS
        assert result.evidence["no_progress_circuit"]["tracked"] == 0
    status, receipt, _stderr = _probe_over(
        tmp_path,
        monkeypatch,
        capsys,
        evidence_dir,
        last_pass_now=_dt(PASS_NOW) + timedelta(minutes=5 * (passes - 1)),
    )
    assert (status, receipt["verdict"], receipt["open"]) == (0, "ok", [])


@pytest.mark.parametrize(
    ("passes", "verdict", "exit_status"),
    [
        # Pass one ran the convert; passes two..N are blocked.  N - 1 == threshold: open.
        (OVERRIDE_PASSES, "no_progress_circuit_open", 1),
        # One blocked pass below the threshold: nothing open yet.
        (OVERRIDE_PASSES - 1, "ok", 0),
    ],
)
def test_b7_the_override_candidate_alone_opens_the_circuit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    passes: int,
    verdict: str,
    exit_status: int,
) -> None:
    """B7: split active -- the real tracker counts the override candidate, the real probe opens the circuit.

    Every pass still submits (the default-group re-dispatch), so the passes are
    ``progress`` and ``submission_stalled`` cannot fire; the verdict comes from the
    circuit, threshold 3 here (production 20).  The default-group candidates have
    no tracker entry.
    """

    results, _submissions, _journal, evidence_dir = _override_chain_passes(tmp_path, monkeypatch, passes=passes)

    blocked_passes = passes - 1
    override_id = results[-1].evidence["blocked_candidates"][0]["candidate_id"]
    assert f":{OVERRIDE_MODEL}:" in override_id
    assert [(row["subject_id"], row["reason"], row["consecutive_passes"]) for row in _tracker(evidence_dir)] == [
        (override_id, TRACKER_REASON, blocked_passes)
    ]
    assert all(probe.classify_pass(result.evidence)[0] == probe.SHAPE_PROGRESS for result in results)

    status, receipt, stderr = _probe_over(
        tmp_path,
        monkeypatch,
        capsys,
        evidence_dir,
        last_pass_now=_dt(PASS_NOW) + timedelta(minutes=5 * (passes - 1)),
    )

    assert (status, receipt["verdict"]) == (exit_status, verdict)
    if exit_status:
        assert [(row["subject_id"], row["reason"]) for row in receipt["open"]] == [(override_id, TRACKER_REASON)]
        assert f"verdict={verdict}" in stderr
        assert override_id not in stderr
    else:
        assert receipt["open"] == []
