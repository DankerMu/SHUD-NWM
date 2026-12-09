"""The same source after a permanently failed convert, under STRICT warm start (#3612, a measurement).

Every assertion here pins what the unmodified services did when this file was
written; nothing is a prediction.  #3595 left one question open for the owner:
once a cycle's convert has failed permanently, can the SAME source move past it?
This file answers it pass by pass, on the real chain, with the scheduler side
configured the way the production template configures it.

#3619 re-pinned the in-window marker (``test_m4a_a_marker_while_...``), retargeted the
``--repair-missing-forcing`` case (``test_m4b_repair_missing_forcing_...``) and added the
``test_3619_...`` shapes; those are measured on the services after that change.

#3620 re-pinned the after-window tests (``test_m2_...``, ``test_m2b_with_...``, the after-window
``test_m4a_...`` and the ``test_m5_...`` loop phase): the §8.6 emitter now asks for the predecessor's
state decision, so the failed 00Z is a guard-blocked row after it left the window instead of being
re-dispatched every pass.

The harness is ``tests/test_scheduler_permanent_convert_failure.py::_Chain``:
``ProductionScheduler.run_once``, the real ``ForecastOrchestrator``, the real file
journal, with only Slurm faked.  ``_StrictIndex`` makes it strict from this file
alone, with no change to that module.  It monkeypatches the two module-level
helpers ``_Chain.run`` calls:

* ``_db_free_pass_config``: after the original publishes its EMPTY state index and
  deletes the ambient warm-start keys, every pass sets
  ``NHMS_REQUIRE_FORECAST_WARM_START=true`` (no ``..._REQUIRED_FROM``, as in
  ``infra/env/compute.scheduler-dbfree.env.example``), ``OBJECT_STORE_PREFIX=s3://nhms``
  and ``NHMS_SCHEDULER_ALLOWED_CYCLE_HOURS_UTC=0,12`` (both template values).  It
  then republishes the state index WITH this test's entries through the production
  ``publish_state_snapshot_index``.
* ``_model``: every registry row carries its own ``package_checksum``, equal to its
  index entries' ``model_package_checksum``.  The gate therefore takes the §8 path
  (``scheduler_generation_gate.py``), not the legacy one.  The checksums differ per
  model: equal checksums exclude every model as ``duplicate_active_model_identity``.

The geometry is one source (gfs) and three models in one default-group cohort
(``cycle_gfs_<stamp>_convert_cohort_409353b97266``), on the template's ``0,12`` grid,
with backfill on, lookback 32 h, lag 10 h and one cycle per source.  The clock moves
through the window the way production time does.  At ``FIRST_PASS`` only 00Z is in the
window.  At ``IN_WINDOW`` 00Z and 12Z are.  At ``PHASE_A`` the 00Z cycle has left the
window and 12Z is the oldest gap.  At ``PHASE_B`` 12Z has left too.  Inside a phase,
passes are five minutes apart.  The start state follows the issue: the index holds
each model's own 00Z predecessor entry (valid 00Z, lead 12, produced by
``gfs_2026052012``), so 00Z passes the strict gate once and its convert fails
permanently (``SLURM_JOB_FAILED``).  No entry produced BY 00Z exists.

Where this harness differs from production (none of it touches the scheduler-side
literals pinned here):

* The orchestrator is constructed explicitly (``tests/test_orchestration_chain.py::_orchestrator``),
  so its own ``require_forecast_warm_start`` stays ``False``.  Only the scheduler
  side is strict.
* No ``state_save_qc`` lane publishes index entries.  The entry a run would
  produce is published by hand (``_StrictIndex.publish``), the way the production
  refresh lane would publish it.  For the same reason the cycle after a released
  one is held again; that is a harness consequence, not a finding.
* The window moves by advancing ``now``, not by shrinking ``lookback``
  (``test_a5`` / ``test_d7``).  It is the same edge rule.
* The run ids carry the cohort digest of ``model_0..model_2``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from packages.common.contracts.time_normalization import format_cycle_time
from packages.common.object_store import LocalObjectStore
from packages.common.state_manager import publish_state_snapshot_index
from services.orchestrator import scheduler as scheduler_module
from services.orchestrator import scheduler_candidates as scheduler_candidates_module
from services.orchestrator.file_orchestration_journal import FileOrchestrationJournalRepository
from services.orchestrator.operator_action_listing import _pass_actions, list_operator_actions
from services.orchestrator.operator_reentry_confirmation import (
    BREAKER_DECISION,
    REENTRY_DECISIONS,
    confirm_operator_reentry,
)
from services.orchestrator.scheduler_state_types import CandidateStateDecision
from tests import test_scheduler_permanent_convert_failure as pcf
from tests.lineage_state_index_fixtures import index_entry
from tests.test_cohort_membership_attribution import _Runtime
from tests.test_production_scheduler import _dt, _missing_forcing_repair_direct_grid_profile

C0 = "2026-05-21T00:00:00Z"
C1 = "2026-05-21T12:00:00Z"
CYCLES = (
    C0,
    C1,
    "2026-05-22T00:00:00Z",
    "2026-05-22T12:00:00Z",
    "2026-05-23T00:00:00Z",
    "2026-05-23T12:00:00Z",
    "2026-05-24T00:00:00Z",
)
MODELS = ("model_0", "model_1", "model_2")

FIRST_PASS = "2026-05-21T10:00:00Z"
IN_WINDOW = "2026-05-21T22:00:00Z"
PHASE_A = "2026-05-23T10:00:00Z"
PHASE_B = "2026-05-23T22:00:00Z"
PHASE_C = "2026-05-24T10:00:00Z"

EXACT_MISSING = "state_snapshot_index_exact_checkpoint_missing"
HELD_TRACKER_REASON = f"blocked:{EXACT_MISSING}"
AFTER_HISTORY = "state_snapshot_index_prior_checkpoint_missing_after_history"
PENDING = "block_predecessor_pending"
WARM = "warm_continue"
MANIFEST_NOT_READY = "predecessor_raw_manifest_not_ready"
CONVERT_RUN = "cycle_gfs_2026052100_convert_cohort_409353b97266"
#: 00Z's stage-less ``full`` cohort run: the marked forcing failure's rerun (#3619).  Before #3620 the
#: §8.6 emitter dispatched the failed 00Z under it every pass after 00Z left the window.
EMITTED_RUN = "cycle_gfs_2026052100_full_cohort_409353b97266"
CONVERT_JOB = f"job_{CONVERT_RUN}_convert"
FULL_CHAIN = ["convert", "forcing", "forecast", "state_save_qc"]
LOOP_PASSES = 6
#: #3619: the manual-retry decision's marker for a stage-less retry of a failed convert / forcing.
PRE_FORECAST = "manual_retry_pre_forecast_failure"
OVERRIDE_MODEL = "model_2"
#: The two-model default-group cohort once ``OVERRIDE_MODEL`` runs alone (#2543 split).
SPLIT_RUN = "cycle_gfs_2026052100_convert_cohort_2f213877f920"
OVERRIDE_RUN = f"cycle_gfs_2026052100_convert_{OVERRIDE_MODEL}"


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


def _checksum(model_id: str) -> str:
    return hashlib.sha256(model_id.encode("utf-8")).hexdigest()


class _StrictIndex:
    """Strict warm start on the scheduler side of ``_Chain``, plus the state index this test owns.

    ``strict=False`` keeps everything else (checksums, published entries, grid) and only
    leaves ``NHMS_REQUIRE_FORECAST_WARM_START`` unset -- the control leg.  ``models`` picks the
    registry rows: ``checksum`` (default, the §8 path), ``legacy`` (``pcf._model`` untouched, no
    checksum) or ``direct_grid`` (checksum plus the direct-grid forcing profile
    ``tests/test_production_scheduler.py::_missing_forcing_repair_direct_grid_profile``).
    """

    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, strict: bool = True, models: str = "checksum"
    ) -> None:
        self.tmp_path = tmp_path
        self.entries: list[dict[str, object]] = []
        original_config = pcf._db_free_pass_config
        original_model = pcf._model

        def _config(
            patch: pytest.MonkeyPatch, root: Path, **kwargs: object
        ) -> scheduler_module.ProductionSchedulerConfig:
            config = original_config(patch, root, **kwargs)
            patch.setenv("NHMS_SCHEDULER_ALLOWED_CYCLE_HOURS_UTC", "0,12")
            patch.setenv("OBJECT_STORE_PREFIX", "s3://nhms")
            if strict:
                patch.setenv("NHMS_REQUIRE_FORECAST_WARM_START", "true")
            publish_state_snapshot_index(
                self.entries,
                root / "object-store" / "db-free" / "state-index.json",
                object_store_root=root / "object-store",
                object_store_prefix="s3://nhms",
                generated_at=kwargs["now"],
            )
            return config

        def _model(model_id: str, basin_id: str, **kwargs: object) -> dict[str, object]:
            if models == "direct_grid":
                kwargs = {**kwargs, "resource_profile": _missing_forcing_repair_direct_grid_profile()}
            row = original_model(model_id, basin_id, **kwargs)
            row["resource_profile"] = {**dict(row["resource_profile"]), "package_checksum": _checksum(model_id)}
            return row

        monkeypatch.setattr(pcf, "_db_free_pass_config", _config)
        if models != "legacy":
            monkeypatch.setattr(pcf, "_model", _model)

    def publish(self, valid_time: str) -> None:
        """Each model's entry valid at ``valid_time``, produced by the cycle 12 h before it (lead 12)."""

        for model_id in MODELS:
            entry = index_entry(
                object_root=self.tmp_path / "object-store", model_id=model_id, valid_time=valid_time, lead_hours=12
            )
            entry["model_package_checksum"] = _checksum(model_id)
            self.entries.append(entry)


class _RepairableConvert(_Runtime):
    """Fails every 00Z convert (``SLURM_JOB_FAILED``) until ``broken`` is cleared; every other job succeeds."""

    def __init__(self) -> None:
        super().__init__(error_code_by_stage={"convert": "SLURM_JOB_FAILED"})
        self.broken = True

    def get_job_status(self, job_id: str) -> dict[str, object]:
        job = self.jobs[job_id]
        self.fail_stage = "convert" if self.broken and "_2026052100_" in str(job["run_id"]) else None
        return super().get_job_status(job_id)


class _Repairable(_Runtime):
    """Fails (or, with ``cancel``, cancels) ``stage`` of every 00Z job whose run id has ``run_marker``, until repaired.

    ``_RepairableConvert`` generalised for #3619: a ``forcing`` failure fails the job and every
    array task, as ``pcf._forcing_failing_runtime`` does; a cancelled convert is an operator
    ``scancel`` (``pcf._CancelledConvert``).  Every other job succeeds.
    """

    def __init__(self, stage: str = "convert", *, run_marker: str = "_2026052100_", cancel: bool = False) -> None:
        super().__init__(error_code_by_stage={stage: "SLURM_JOB_FAILED"})
        self.stage = stage
        self.run_marker = run_marker
        self.cancel = cancel
        self.broken = True

    def _failing(self, job: Mapping[str, object]) -> bool:
        return self.broken and job["stage"] == self.stage and self.run_marker in str(job["run_id"])

    def _arm(self, job: Mapping[str, object]) -> bool:
        failing = self._failing(job)
        self.fail_stage = self.stage if failing else None
        if self.stage != "convert":
            self.array_results_by_stage = {self.stage: ["failed"] * len(MODELS)} if failing else {}
        return failing

    def get_job_status(self, job_id: str) -> dict[str, object]:
        failing = self._arm(self.jobs[job_id])
        status = super().get_job_status(job_id)
        if self.cancel and failing and status["status"] in {"failed", "succeeded"}:
            self.jobs[job_id]["status"] = status["status"] = "cancelled"
        return status

    def get_array_task_results(self, job_id: str) -> list[dict[str, object]]:
        self._arm(self.jobs[job_id])
        return super().get_array_task_results(job_id)


def _chain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    strict: bool = True,
    history: str = C0,
    other_source: str | None = None,
    models: str = "checksum",
    runtime: _Runtime | None = None,
    **config: object,
) -> tuple[pcf._Chain, _StrictIndex]:
    """The chain, with each model's entry valid at ``history`` published before the first pass.

    ``runtime`` defaults to ``_RepairableConvert``; ``config`` reaches ``pcf._Chain`` (e.g. the
    #2543 split: ``override_model_ids`` + ``concurrent_submit_bound=1``).
    """

    index = _StrictIndex(tmp_path, monkeypatch, strict=strict, models=models)
    index.publish(history)
    chain = pcf._Chain(
        tmp_path,
        monkeypatch,
        members=len(MODELS),
        cycles=CYCLES,
        runtime=_RepairableConvert() if runtime is None else runtime,
        other_source=other_source,
        other_cycles=() if other_source is not None else None,
        backfill_enabled=True,
        lookback_hours=32,
        cycle_lag_hours=10,
        max_cycles_per_source=1,
        allowed_cycle_hours_utc=(0, 12),
        **config,
    )
    return chain, index


def _at(start: str, index: int) -> datetime:
    return _dt(start) + timedelta(minutes=5 * index)


class _Pass:
    """One pass: its result, the Slurm stages it submitted, and the chain state right after it."""

    def __init__(self, chain: pcf._Chain, now: datetime) -> None:
        before = len(chain.dispatches)
        self.result, self.submitted = chain.run(now)
        #: Every orchestrator call of this pass: (run id, restart stage, retry attempt) per basin.
        self.pass_dispatches = [
            [
                (basin.get("orchestration_run_id"), basin.get("restart_stage"), basin.get("retry_attempt"))
                for basin in call
            ]
            for call in chain.dispatches[before:]
        ]
        self.evidence = self.result.evidence
        new = chain.runtime.submissions[len(chain.runtime.submissions) - self.submitted :]
        self.stages = [payload.get("stage") for payload in new]
        self.dispatches = len(chain.dispatches)
        self.last_dispatch = [
            (basin.get("orchestration_run_id"), basin.get("restart_stage"), basin.get("retry_attempt"))
            for basin in (chain.dispatches[-1] if chain.dispatches else [])
        ]
        self.c0_jobs = _cycle_jobs(chain, C0)
        self.c0_lines = _journal_lines(chain, C0)


def _drive(chain: pcf._Chain, start: str, count: int, first: int = 0) -> list[_Pass]:
    return [_Pass(chain, _at(start, index)) for index in range(first, first + count)]


def _rows(result: scheduler_module.SchedulerPassResult) -> list[tuple[object, ...]]:
    """(field, cycle, model, reason, state decision, §8 decision, op-action key?, self-heal key?, emitted?)."""

    out = []
    for field in ("candidates", "blocked_candidates", "skipped_candidates"):
        for row in result.evidence[field]:
            evidence = row.get("state_evidence") or {}
            out.append(
                (
                    field,
                    row.get("cycle_id"),
                    row.get("model_id"),
                    row.get("reason"),
                    evidence.get("decision"),
                    (evidence.get("registry_cutover_transition") or {}).get("decision"),
                    "operator_action_required" in evidence,
                    "self_heal_expected" in evidence,
                    "predecessor_backfill_marker" in evidence,
                )
            )
    return sorted(out)


def _held(cycle_id: str, reason: str = EXACT_MISSING, *, emitted: bool = False) -> list[tuple[object, ...]]:
    return [("blocked_candidates", cycle_id, model, reason, None, PENDING, False, False, emitted) for model in MODELS]


def _guard_rows() -> list[tuple[object, ...]]:
    return [
        ("blocked_candidates", "gfs_2026052100", model, pcf.GUARD, "permanent_failure", None, False, False, False)
        for model in MODELS
    ]


def _guard_rows_after_the_window() -> list[tuple[object, ...]]:
    """``_guard_rows`` as the §8.6 emitter writes them (#3620): the same decision, plus its marker."""

    return [row[:-1] + (True,) for row in _guard_rows()]


def _guard_records(successor: str = "gfs_2026052112") -> list[tuple[object, ...]]:
    return [
        (successor, model, "blocked", pcf.GUARD, "2026-05-21T00:00:00+00:00") for model in MODELS
    ]


def _records(result: scheduler_module.SchedulerPassResult) -> list[tuple[object, ...]]:
    """``predecessor_backfill.summary.records[]``: (successor cycle, model, status, reason, predecessor time)."""

    out = []
    for row in result.evidence["blocked_candidates"]:
        summary = ((row.get("state_evidence") or {}).get("predecessor_backfill") or {}).get("summary") or {}
        for record in summary.get("records") or []:
            out.append(
                (
                    row.get("cycle_id"),
                    record.get("predecessor_model_id"),
                    record.get("status"),
                    record.get("reason"),
                    record.get("predecessor_cycle_time"),
                )
            )
    return sorted(out)


def _emission_flags(result: scheduler_module.SchedulerPassResult, cycle_id: str) -> set[object]:
    return {
        (row.get("state_evidence") or {}).get("predecessor_emission_blocked", "absent")
        for row in result.evidence["blocked_candidates"]
        if row.get("cycle_id") == cycle_id
    }


def _cycle_jobs(chain: pcf._Chain, cycle: str) -> list[tuple[str, str]]:
    cycle_id = f"gfs_{format_cycle_time(_dt(cycle))}"
    return sorted(
        (str(row["job_id"]), str(row["status"]))
        for row in FileOrchestrationJournalRepository(chain.journal.root).query_pipeline_jobs_by_cycle(cycle_id)
    )


def _journal_lines(chain: pcf._Chain, cycle: str) -> int:
    """Records in the file journal's per-cycle log (``journal/gfs/<stamp>.jsonl``)."""

    path = chain.journal.root / "journal" / "gfs" / f"{format_cycle_time(_dt(cycle))}.jsonl"
    return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0


def _no_global_turn(evidence: Mapping[str, object]) -> None:
    """#3595 does not enter: one source, so no lifted entry and a zero count."""

    assert pcf._lifted(evidence) == []
    assert evidence["backfill"]["global_deferral_lifted_count"] == 0


def _opened(evidence: Mapping[str, object]) -> list[tuple[object, object]]:
    return sorted({(row["reason"], row["consecutive_passes"]) for row in evidence["no_progress_circuit"]["open"]})


def _failed_then_out_of_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, manifest: str = "present", strict: bool = True
) -> tuple[pcf._Chain, _StrictIndex]:
    """The failing pass and one in-window pass; then, if ``manifest`` is ``absent``, 00Z's raw manifest is removed."""

    chain, index = _chain(tmp_path, monkeypatch, strict=strict)
    _Pass(chain, _dt(FIRST_PASS))
    _Pass(chain, _at(IN_WINDOW, 0))
    if manifest == "absent":
        chain.cycles = tuple(cycle for cycle in CYCLES if cycle != C0)
        (tmp_path / "object-store" / "raw" / "gfs" / "2026052100" / "manifest.json").unlink()
    return chain, index


# ---------------------------------------------------------------------------
# M0 -- the harness really is strict
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("leg", "strict", "with_predecessor"),
    [("strict_missing", True, False), ("non_strict_missing", False, False), ("strict_present", True, True)],
)
def test_m0_the_harness_is_strict_and_the_reason_literal_tells_strict_from_non_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leg: str, strict: bool, with_predecessor: bool
) -> None:
    """Control: current-generation history exists (valid 2026-05-20T12Z); 00Z's exact predecessor may not.

    Strict, missing: 00Z is blocked ``..._exact_checkpoint_missing`` with no operator signal.
    Non-strict, same index: ``..._after_history`` WITH the signal.  Strict, present: 00Z is
    dispatched as ``warm_continue``.  (An empty index would admit ``cold_new_model`` and prove nothing.)
    """

    chain, index = _chain(tmp_path, monkeypatch, strict=strict, history="2026-05-20T12:00:00Z")
    if with_predecessor:
        index.publish(C0)

    run = _Pass(chain, _dt(FIRST_PASS))

    if leg == "strict_present":
        assert (pcf._face(run.result), run.stages) == (("submitted_partial", 3, 3, 0), ["convert"])
        assert _rows(run.result) == [
            ("candidates", "gfs_2026052100", model, None, None, WARM, False, False, False) for model in MODELS
        ]
        assert run.c0_jobs == [(CONVERT_JOB, "permanently_failed")]
        return
    assert (pcf._face(run.result), run.stages, run.dispatches) == (("planned", 0, 0, 3), [], 0)
    assert _records(run.result) == [
        ("gfs_2026052100", model, "skipped", MANIFEST_NOT_READY, "2026-05-20T12:00:00+00:00") for model in MODELS
    ]
    members = [row["state_evidence"] for row in run.evidence["blocked_candidates"]]
    assert len(members) == len(MODELS)
    if leg == "strict_missing":
        assert _rows(run.result) == _held("gfs_2026052100")
        assert not any("operator_action" in evidence or "self_heal_probe" in evidence for evidence in members)
        return
    assert [row[:6] for row in _rows(run.result)] == [row[:6] for row in _held("gfs_2026052100", AFTER_HISTORY)]
    assert {row[6:] for row in _rows(run.result)} == {(True, True, False)}
    assert {
        (evidence["operator_action_required"], evidence["self_heal_expected"], evidence["mode"]) for evidence in members
    } == {(False, True, "db_free_state_continuity")}


# ---------------------------------------------------------------------------
# M1 -- the failed cycle still in the window
# ---------------------------------------------------------------------------


def test_m1_in_the_window_the_guard_holds_00z_and_defers_12z_exactly_as_in_test_a4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Strict changes nothing while 00Z is in the window.

    Every pass blocks all three 00Z members ``permanent_failure_guard`` / ``permanent_failure``, defers
    12Z ``backfill_deferred_waiting_for_prior_cycle`` and runs no Slurm job.  These are ``test_a4``'s
    literals.  12Z gets no blocked row, so its strict gate does not show.
    """

    chain, _index = _chain(tmp_path, monkeypatch)
    first = _Pass(chain, _dt(FIRST_PASS))
    assert (pcf._face(first.result), first.stages) == (("submitted_partial", 3, 3, 0), ["convert"])
    assert first.last_dispatch == [(CONVERT_RUN, "convert", None)] * 3
    assert {row[5] for row in _rows(first.result)} == {WARM}

    passes = _drive(chain, IN_WINDOW, 4)

    for run in passes:
        assert (pcf._face(run.result), run.submitted, run.dispatches) == (("planned", 0, 0, 3), 0, 1)
        assert _rows(run.result) == _guard_rows()
        assert pcf._deferred(run.evidence) == [("gfs_2026052112", pcf.DEFERRED_PRIOR)]
        assert run.c0_jobs == [(CONVERT_JOB, "permanently_failed")]
        _no_global_turn(run.evidence)


# ---------------------------------------------------------------------------
# M2 / M2b -- after the failed cycle left the window
# ---------------------------------------------------------------------------


def test_m2_out_of_the_window_12z_is_held_by_the_strict_index_reason_with_no_operator_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every 12Z member: reason ``state_snapshot_index_exact_checkpoint_missing``, ``decision`` None.

    ``registry_cutover_transition.decision`` is ``block_predecessor_pending``, with the selected
    predecessor valid at 12Z.  That transition's ``typed_reason`` is the NON-strict literal
    ``..._prior_checkpoint_missing_after_history``: the strict return (``scheduler_generation_gate.py``,
    the ``_db_free_strict_warm_start_required_for`` branch) puts the index's own reason on the
    candidate instead.  ``operator_action_required`` and ``self_heal_expected`` are absent;
    ``predecessor_emission_blocked`` is False.  Since #3620 every pass is ``planned`` with nothing
    submitted: the failed 00Z is a blocked row of its own (``test_m2b``), not a re-dispatch, so the
    pass's blocked rows are 12Z's three and 00Z's three.
    """

    chain, _index = _failed_then_out_of_window(tmp_path, monkeypatch)

    passes = _drive(chain, PHASE_A, LOOP_PASSES)

    for run in passes:
        assert [row for row in _rows(run.result) if row[0] == "blocked_candidates"] == sorted(
            _guard_rows_after_the_window() + _held("gfs_2026052112")
        )
        assert _emission_flags(run.result, "gfs_2026052112") == {False}
        assert pcf._face(run.result) == ("planned", 0, 0, 6)
        assert pcf._deferred(run.evidence) == [
            ("gfs_2026052200", pcf.DEFERRED_PRIOR),
            ("gfs_2026052212", pcf.DEFERRED_PRIOR),
            ("gfs_2026052300", pcf.DEFERRED_PRIOR),
        ]
        _no_global_turn(run.evidence)
        # 00Z's guard rows carry no ``registry_cutover_transition``: read 12Z's rows only.
        assert [
            (
                row["state_evidence"]["registry_cutover_transition"]["selected_predecessor"]["valid_time"],
                row["state_evidence"]["registry_cutover_transition"]["typed_reason"],
            )
            for row in run.evidence["blocked_candidates"]
            if row["cycle_id"] == "gfs_2026052112"
        ] == [(C1, AFTER_HISTORY)] * len(MODELS)


@pytest.mark.parametrize("strict", [True, False], ids=["strict", "non_strict"])
def test_m2b_with_its_raw_manifest_present_the_emitter_blocks_the_failed_00z_by_its_state_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strict: bool
) -> None:
    """Out of the window, §8.6 no longer emits the failed 00Z (#3620): its state decision blocks it.

    Before #3620 the emitter never asked for the predecessor's state decision: it emitted 00Z every
    pass under ``cycle_gfs_2026052100_full_cohort_<digest>``, the first such pass re-ran the
    permanently failed convert (one sbatch, failing again) and every later one resumed that failed
    row, the cycle's log growing by two records a pass.  Now the emitter reads 00Z's state the way
    the main loop does, after 00Z's own strict gate passed, and the decision is the guard's.

    Each record is ``blocked`` / ``permanent_failure_guard`` with ``blocked_by`` ``state_decision``;
    the three 00Z members are blocked rows with the same reason and decision (``permanent_failure``)
    as in the window, plus the emitter's marker.  No pass submits anything, not even the first: the
    dispatch count stays at the first pass's one, the journal keeps its single failed convert row and
    the cycle's log stays at 14 records.  12Z's ``predecessor_emission_blocked`` stays False.  Each
    00Z row's state evidence is the in-window guard row's, key for key, plus the marker.  Every
    assertion holds with the env unset too (``non_strict``).
    """

    # ``_failed_then_out_of_window``, keeping the in-window pass.
    chain, _index = _chain(tmp_path, monkeypatch, strict=strict)
    _Pass(chain, _dt(FIRST_PASS))
    in_window = _Pass(chain, _at(IN_WINDOW, 0))
    assert _journal_lines(chain, C0) == 14
    submissions = len(chain.runtime.submissions)

    passes = _drive(chain, PHASE_A, LOOP_PASSES)

    assert [run.stages for run in passes] == [[]] * LOOP_PASSES
    assert [run.dispatches for run in passes] == [1] * LOOP_PASSES
    assert [run.c0_lines for run in passes] == [14] * LOOP_PASSES
    assert len(chain.runtime.submissions) == submissions
    for run in passes:
        assert (pcf._face(run.result), run.submitted) == (("planned", 0, 0, 6), 0)
        assert _records(run.result) == _guard_records()
        assert {
            record["blocked_by"]
            for row in run.evidence["blocked_candidates"]
            for record in ((row.get("state_evidence") or {}).get("predecessor_backfill") or {})
            .get("summary", {})
            .get("records", [])
        } == {"state_decision"}
        assert [row for row in _rows(run.result) if row[1] == "gfs_2026052100"] == _guard_rows_after_the_window()
        assert run.evidence["candidates"] == []
        assert _emission_flags(run.result, "gfs_2026052112") == {False}
        assert run.c0_jobs == [(CONVERT_JOB, "permanently_failed")]
        assert run.evidence["model_run_evidence"] == []
        assert {
            (row["state_evidence"]["pipeline_job_id"], row["state_evidence"]["cohort_run_id"])
            for row in run.evidence["blocked_candidates"]
            if row["cycle_id"] == "gfs_2026052100"
        } == {(CONVERT_JOB, CONVERT_RUN)}
        guard_evidence = {
            row["model_id"]: row["state_evidence"]
            for row in in_window.evidence["blocked_candidates"]
            if row["cycle_id"] == "gfs_2026052100"
        }
        for row in run.evidence["blocked_candidates"]:
            if row["cycle_id"] != "gfs_2026052100":
                continue
            evidence = dict(row["state_evidence"])
            assert evidence.pop("predecessor_backfill_marker")["predecessor_backfill"] is True
            assert evidence == guard_evidence[row["model_id"]]


def test_m2b_without_its_raw_manifest_the_emitter_skips_00z_and_nothing_is_dispatched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raw manifest absent: every record is ``skipped`` / ``predecessor_raw_manifest_not_ready``.

    No 00Z candidate is built and nothing is dispatched or written.  ``predecessor_emission_blocked``
    is True on every 12Z member, because the reason is not in ``TRANSIENT_PREDECESSOR_SKIP_REASONS``.
    """

    chain, _index = _failed_then_out_of_window(tmp_path, monkeypatch, manifest="absent")

    passes = _drive(chain, PHASE_A, LOOP_PASSES)

    for run in passes:
        assert (pcf._face(run.result), run.submitted, run.dispatches) == (("planned", 0, 0, 3), 0, 1)
        assert _rows(run.result) == _held("gfs_2026052112")
        assert _records(run.result) == [
            ("gfs_2026052112", model, "skipped", MANIFEST_NOT_READY, "2026-05-21T00:00:00+00:00") for model in MODELS
        ]
        assert _emission_flags(run.result, "gfs_2026052112") == {True}
        assert (run.c0_jobs, run.c0_lines) == ([(CONVERT_JOB, "permanently_failed")], 14)
        _no_global_turn(run.evidence)


# ---------------------------------------------------------------------------
# M3 -- duration: the hold moves with the window and never ends by itself
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("manifest", ["present", "absent"])
def test_m3_each_window_rotation_hands_the_hold_to_the_next_cycle_and_nothing_ends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manifest: str
) -> None:
    """Steady state: held indefinitely, until somebody publishes the 00Z -> 12Z index entry.

    After 12Z leaves the window, the selected cycle (22/00Z, then 22/12Z) is held with
    ``..._exact_checkpoint_missing``.  §8.6 emits its predecessor, the cycle that just left, and that
    predecessor's own gate blocks it with the same literal (record ``blocked``); it stays listed as an
    emitted, blocked row.  Nothing is dispatched and the failed 00Z is not targeted again.  The
    tracker count of the 12Z subjects carries across the rotation: 6 loop passes + 5.
    """

    chain, _index = _failed_then_out_of_window(tmp_path, monkeypatch, manifest=manifest)
    _drive(chain, PHASE_A, LOOP_PASSES)
    dispatched = len(chain.dispatches)

    rotation_b = _drive(chain, PHASE_B, 5)
    rotation_c = _drive(chain, PHASE_C, 3)

    for runs, predecessor, successor, predecessor_time in (
        (rotation_b, "gfs_2026052112", "gfs_2026052200", "2026-05-21T12:00:00+00:00"),
        (rotation_c, "gfs_2026052200", "gfs_2026052212", "2026-05-22T00:00:00+00:00"),
    ):
        for run in runs:
            assert (pcf._face(run.result), run.submitted, run.dispatches) == (("planned", 0, 0, 6), 0, dispatched)
            assert _rows(run.result) == sorted(_held(predecessor, emitted=True) + _held(successor))
            assert _records(run.result) == [
                (successor, model, "blocked", EXACT_MISSING, predecessor_time) for model in MODELS
            ]
            _no_global_turn(run.evidence)
    assert _opened(rotation_b[-1].evidence) == [(HELD_TRACKER_REASON, 5), (HELD_TRACKER_REASON, 11)]
    assert _opened(rotation_c[-1].evidence) == [(HELD_TRACKER_REASON, 3), (HELD_TRACKER_REASON, 8)]


# ---------------------------------------------------------------------------
# M4a -- the manual-retry marker and the hand-published index entry
# ---------------------------------------------------------------------------


def _dispatched(run: _Pass, run_prefix: str) -> set[tuple[bool, object, object]]:
    """The last dispatch as (run id has ``run_prefix``, restart stage, retry attempt) -- the digest left out."""

    return {(str(run_id).startswith(run_prefix), stage, attempt) for run_id, stage, attempt in run.last_dispatch}


def _mark(chain: pcf._Chain, tmp_path: Path, capsys: pytest.CaptureFixture[str], run_id: str) -> None:
    exit_code, receipt = pcf._manual_retry_tool(chain.journal, tmp_path / "marker.json", run_id, execute=True)
    capsys.readouterr()
    assert (exit_code, [run["outcome"] for run in receipt["runs"]]) == (0, ["marked"])


def _released_rows(cycle_id: str = "gfs_2026052100", models: tuple[str, ...] = MODELS) -> list[tuple[object, ...]]:
    return [("candidates", cycle_id, model, None, "manual_retry", WARM, False, False, False) for model in models]


def _marked_evidence(run: _Pass, models: tuple[str, ...] = MODELS) -> dict[str, Mapping[str, object]]:
    """The 00Z ``candidates`` rows' state evidence of ``models``, by model; each of them is there."""

    evidence = {
        str(row["model_id"]): row["state_evidence"]
        for row in run.evidence["candidates"]
        if row.get("cycle_id") == "gfs_2026052100" and row.get("model_id") in models
    }
    assert sorted(evidence) == sorted(models)
    return evidence


def _assert_recovered(evidence: Mapping[str, Mapping[str, object]], *, restart_stage: object, attempt: int) -> None:
    """#3619: the stage-less manual retry with the marker, none of the upgrade's or the witness's keys."""

    assert {
        (
            item["decision"],
            item["reason"],
            item.get("restart_stage"),
            item[PRE_FORECAST],
            item["manual_retry"]["new_attempt"],  # type: ignore[index]
        )
        for item in evidence.values()
    } == {("manual_retry", "manual_retry_requested", restart_stage, True, attempt)}
    for item in evidence.values():
        for key in ("planned_retry_decision", "planned_retry_reason", "artifact_guard", "strict_warm_start"):
            assert key not in item, key


def _assert_strict_selected_initial_state(tmp_path: Path, run: _Pass) -> dict[str, tuple[object, object]]:
    """Each 00Z candidate's forecast run manifest starts from the state the strict resolution selected.

    Read from the orchestrator's own store (``runs/<candidate run id>/input/manifest.json``)
    and compared with the production matcher (state id and checksum) against the
    candidate's ``candidate_state``.  Returns (state id, checksum) by model.
    """

    store = LocalObjectStore(tmp_path / "orchestrator" / "object-store", "s3://nhms")
    written = {}
    for row in run.evidence["candidates"]:
        if row.get("cycle_id") != "gfs_2026052100":
            continue
        item, model, run_id = row["state_evidence"], str(row["model_id"]), row["run_id"]
        manifest = json.loads(store.read_bytes_limited(f"runs/{run_id}/input/manifest.json", max_bytes=1 << 20))
        initial = manifest["initial_state"]
        selected = item["candidate_state"]
        assert scheduler_candidates_module._warm_state_record_matches(selected, initial)
        assert (initial["state_id"], initial["checksum"]) == (selected["state_id"], selected["checksum"])  # type: ignore[index]
        written[model] = (initial["state_id"], initial["checksum"])
    return written


@pytest.mark.parametrize("rerun", ["repaired", "fails_again"])
@pytest.mark.parametrize("strict", [True, False], ids=["strict", "non_strict"])
def test_m4a_a_marker_while_00z_is_in_the_window_reruns_the_failed_convert_under_its_retry_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], strict: bool, rerun: str
) -> None:
    """In the window, the manual-retry marker releases 00Z -- re-pinned by #3619 (it was a forcing-witness block).

    Before #3619 every 00Z member was blocked ``forcing_version_row_absent`` /
    ``blocked_missing_upstream_artifact`` from the next pass on: the strict warm-start upgrade
    (``_upgrade_retry_for_strict_warm_start_manifest``) rewrote the stage-less manual retry into a
    ``forecast`` restart and the forcing witness found no package for a cycle whose convert never
    succeeded.  "Strict" there was the resolution being not None, so ``non_strict`` (env unset,
    §8 ``warm_continue`` evidence) behaved the same, and does now.

    Now the decision carries ``manual_retry_pre_forecast_failure`` and the recovery restores it
    before the witness.  The next pass dispatches every member under the failed run
    ``CONVERT_RUN`` with ``retry_attempt`` 1; with canonical not ready the raw-manifest restart
    evidence names ``convert``, so the orchestrator submits ``<failed job>_retry_1``.  12Z stays
    ``backfill_deferred_waiting_for_prior_cycle``.  ``repaired``: the chain completes (convert,
    forcing, forecast, state_save_qc) and each forecast's run manifest starts from the
    strict-selected state.  ``fails_again``: the successor fails permanently and the next pass
    blocks every member by the guard on that successor row (attempt 1) -- the marker is consumed.
    Later passes are this harness's (no state_save_qc lane publishes index entries) and are not pinned.
    """

    chain, _index = _chain(tmp_path, monkeypatch, strict=strict)
    _Pass(chain, _dt(FIRST_PASS))
    guard = _Pass(chain, _at(IN_WINDOW, 0))
    assert _rows(guard.result) == _guard_rows()
    assert guard.evidence["blocked_candidates"][0]["state_evidence"]["cohort_run_id"] == CONVERT_RUN
    _mark(chain, tmp_path, capsys, CONVERT_RUN)
    if rerun == "repaired":
        chain.runtime.broken = False

    marked = _Pass(chain, _at(IN_WINDOW, 1))

    assert _rows(marked.result) == _released_rows()
    assert marked.pass_dispatches == [[(CONVERT_RUN, "convert", 1)] * len(MODELS)]
    assert pcf._deferred(marked.evidence) == [("gfs_2026052112", pcf.DEFERRED_PRIOR)]
    evidence = _marked_evidence(marked)
    _assert_recovered(evidence, restart_stage="convert", attempt=1)
    successor = f"{CONVERT_JOB}_retry_1"
    if rerun == "repaired":
        assert (pcf._face(marked.result), marked.stages) == (("submission_failed", 0, 3, 0), FULL_CHAIN)
        assert [job for job in marked.c0_jobs if "_forecast_reconciled_" not in job[0]] == [
            (CONVERT_JOB, "permanently_failed"),
            (successor, "succeeded"),
            (f"job_{CONVERT_RUN}_forcing", "succeeded"),
            (f"job_{CONVERT_RUN}_forecast", "succeeded"),
            (f"job_{CONVERT_RUN}_state_save_qc", "succeeded"),
        ]
        # The forecast array's per-model task rows (fake Slurm job 2004, task index = member).
        assert [job for job in marked.c0_jobs if "_forecast_reconciled_" in job[0]] == [
            (f"job_fcst_gfs_2026052100_{model}_forecast_reconciled_2004_{index}", "succeeded")
            for index, model in enumerate(MODELS)
        ]
        written = _assert_strict_selected_initial_state(tmp_path, marked)
        assert {model: state_id for model, (state_id, _checksum) in written.items()} == {
            model: f"state_gfs_{model}_2026052100" for model in MODELS
        }
        return
    assert (pcf._face(marked.result), marked.stages) == (("submitted_partial", 3, 3, 0), ["convert"])
    assert marked.c0_jobs == [(CONVERT_JOB, "permanently_failed"), (successor, "permanently_failed")]

    (again,) = _drive(chain, IN_WINDOW, 1, first=2)

    assert (pcf._face(again.result), again.submitted) == (("planned", 0, 0, 3), 0)
    assert _rows(again.result) == _guard_rows()
    assert again.c0_jobs == marked.c0_jobs
    assert {
        (
            row["state_evidence"]["pipeline_job_id"],
            row["state_evidence"]["cohort_run_id"],
            row["state_evidence"]["failure"]["attempt"],
            row["state_evidence"]["retry_policy"]["manual_retry_required"],
        )
        for row in again.evidence["blocked_candidates"]
    } == {(successor, CONVERT_RUN, 1, True)}


def test_m4a_the_forcing_witness_never_judges_the_marked_retry_as_a_forecast_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The recovery runs before the witness consultation (#3619, as #2670): the witness sees the stage-less retry.

    The witness is wrapped (called through, never replaced) to record the decision it is
    handed for each 00Z member on the marked pass: the restored ``manual_retry_requested``
    with no restart stage -- never the upgrade's ``forecast`` restart.
    """

    chain, _index = _chain(tmp_path, monkeypatch)
    _Pass(chain, _dt(FIRST_PASS))
    _Pass(chain, _at(IN_WINDOW, 0))
    _mark(chain, tmp_path, capsys, CONVERT_RUN)
    chain.runtime.broken = False
    witness = scheduler_candidates_module._strict_warm_start_forcing_witness_decision
    judged: list[tuple[object, object, object]] = []

    def _recording_witness(candidate: object, raw_state: object, decision: object) -> object:
        if getattr(candidate, "cycle_id", None) == "gfs_2026052100" and decision is not None:
            judged.append((candidate.model_id, decision.reason, decision.evidence.get("restart_stage")))  # type: ignore[attr-defined]
        return witness(candidate, raw_state, decision)

    monkeypatch.setattr(scheduler_candidates_module, "_strict_warm_start_forcing_witness_decision", _recording_witness)

    marked = _Pass(chain, _at(IN_WINDOW, 1))

    assert _rows(marked.result) == _released_rows()
    assert sorted(judged) == [(model, "manual_retry_requested", None) for model in MODELS]


def test_m4a_control_an_ordinary_00z_dispatch_starts_its_forecast_from_the_same_selected_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for the ``initial_state`` check above: no failure, the first pass runs 00Z through.

    The orchestrator here is not strict, so the run manifest's ``initial_state`` is whatever the
    dispatched basin carries; this pins that an ordinary 00Z dispatch writes the same selected
    state as the recovered retry -- "like any dispatch of that cycle".
    """

    chain, _index = _chain(tmp_path, monkeypatch)
    chain.runtime.broken = False

    run = _Pass(chain, _dt(FIRST_PASS))

    assert (pcf._face(run.result), run.stages) == (("submission_failed", 0, 3, 0), FULL_CHAIN)
    written = _assert_strict_selected_initial_state(tmp_path, run)
    assert {model: state_id for model, (state_id, _checksum) in written.items()} == {
        model: f"state_gfs_{model}_2026052100" for model in MODELS
    }


@pytest.mark.parametrize("strict", [True, False], ids=["strict", "non_strict"])
def test_m4a_on_the_legacy_path_the_index_entries_block_00z_before_any_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strict: bool
) -> None:
    """The legacy-path variant (registry rows without ``package_checksum``) cannot reach the marker.

    With this test's index entries, 00Z is blocked ``state_snapshot_index_model_package_checksum_missing``
    from the very first pass, flag on or off.  It never runs a convert, so it never reaches a guard row
    a marker could act on.  The flag-on legacy run of the in-window marker is therefore not measured.
    """

    chain, _index = _chain(tmp_path, monkeypatch, strict=strict, models="legacy")

    for run in (_Pass(chain, _dt(FIRST_PASS)), _Pass(chain, _at(IN_WINDOW, 0))):
        assert (pcf._face(run.result), run.submitted, run.dispatches) == (("planned", 0, 0, 3), 0, 0)
        assert _rows(run.result) == [
            (
                "blocked_candidates",
                "gfs_2026052100",
                model,
                "state_snapshot_index_model_package_checksum_missing",
                None,
                None,
                False,
                False,
                False,
            )
            for model in MODELS
        ]


def test_m4b_repair_missing_forcing_with_the_marker_dispatches_the_recovered_retry_at_convert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The ``--repair-missing-forcing`` configuration on the in-window marker -- retargeted by #3619.

    Before #3619 this measured the repair on the marker's ``forcing_version_row_absent`` block:
    authorised, then rejected ``canonical_not_ready`` by candidate construction, no Slurm job.
    That premise no longer exists: a marked convert failure is never upgraded into the
    ``forecast`` restart the witness blocks, so there is no missing-forcing blocker to repair.

    Same models (direct-grid, ``require_direct_grid``) and the same one-shot repair pass (repair
    cycle 00Z, backfill off, one cycle, lookback 0, 00Z placed by ``cycle_lag_hours=22``), now
    switched on BEFORE the marked pass: it dispatches the recovered stage-less retry, no row
    carries a ``missing_forcing_repair`` key, and convert is submitted as ``<failed job>_retry_1``.
    """

    chain, _index = _chain(tmp_path, monkeypatch, models="direct_grid", require_direct_grid=True)
    first = _Pass(chain, _dt(FIRST_PASS))
    assert (pcf._face(first.result), first.stages) == (("submitted_partial", 3, 3, 0), ["convert"])
    assert _rows(_Pass(chain, _at(IN_WINDOW, 0)).result) == _guard_rows()
    _mark(chain, tmp_path, capsys, CONVERT_RUN)
    chain.runtime.broken = False
    chain.config.update(
        repair_missing_forcing=True,
        repair_missing_forcing_cycle_time=C0,
        backfill_enabled=False,
        lookback_hours=0,
        max_cycles_per_source=1,
        cycle_lag_hours=22,
    )

    marked = _Pass(chain, _at(IN_WINDOW, 1))

    assert (pcf._face(marked.result), marked.stages) == (("submission_failed", 0, 3, 0), FULL_CHAIN)
    assert _rows(marked.result) == _released_rows()
    assert marked.pass_dispatches == [[(CONVERT_RUN, "convert", 1)] * len(MODELS)]
    _assert_recovered(_marked_evidence(marked), restart_stage="convert", attempt=1)
    assert not [
        row
        for field in ("candidates", "blocked_candidates", "skipped_candidates")
        for row in marked.evidence[field]
        if "missing_forcing_repair" in (row.get("state_evidence") or {})
    ]
    assert [job for job in marked.c0_jobs if job[0].startswith(CONVERT_JOB)] == [
        (CONVERT_JOB, "permanently_failed"),
        (f"{CONVERT_JOB}_retry_1", "succeeded"),
    ]


# ---------------------------------------------------------------------------
# #3619 -- the same release in the other shapes the fix covers
# ---------------------------------------------------------------------------


def _blocked_run_id(run: _Pass, model_id: str) -> str:
    (row,) = [
        row
        for row in run.evidence["blocked_candidates"]
        if row["model_id"] == model_id and row["cycle_id"] == "gfs_2026052100"
    ]
    return str(row["state_evidence"]["cohort_run_id"])


def _split_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: _Runtime
) -> tuple[pcf._Chain, _StrictIndex]:
    """The strict chain with ``OVERRIDE_MODEL`` in its own one-model cohort (#2543 split, production selector)."""

    return _chain(
        tmp_path,
        monkeypatch,
        runtime=runtime,
        override_model_ids=(OVERRIDE_MODEL,),
        concurrent_submit_bound=1,
    )


@pytest.mark.parametrize("layout", ["shared", "one_model"])
def test_3619_a_marked_cancelled_convert_is_released_on_the_strict_lane_like_a_permanently_failed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], layout: str
) -> None:
    """The strict-lane mirror of ``pcf.test_e2``: the cancelled row's run is marked, its ``_retry_1`` runs.

    Every 00Z convert ends ``cancelled``; the blocks are ``manual_retry_required_after_cancelled``
    naming that row.  Marking the named run dispatches its candidates on it with ``retry_attempt`` 1
    and the marker, and the repaired convert runs through as ``<cancelled job>_retry_1``.
    ``one_model``: only the override's run is marked; the shared members stay blocked on theirs.
    """

    runtime = _Repairable(cancel=True)
    chain, _index = _split_chain(tmp_path, monkeypatch, runtime) if layout == "one_model" else _chain(
        tmp_path, monkeypatch, runtime=runtime
    )
    _Pass(chain, _dt(FIRST_PASS))
    blocked = _Pass(chain, _at(IN_WINDOW, 0))
    marked_model, marked_run = (OVERRIDE_MODEL, OVERRIDE_RUN) if layout == "one_model" else ("model_0", CONVERT_RUN)
    held_run = SPLIT_RUN if layout == "one_model" else CONVERT_RUN
    assert {
        (row["model_id"], row["reason"], row["state_evidence"]["cohort_run_id"])
        for row in blocked.evidence["blocked_candidates"]
    } == {
        (model, pcf.CANCELLED_REASON, marked_run if model == marked_model or layout == "shared" else held_run)
        for model in MODELS
    }
    assert _blocked_run_id(blocked, marked_model) == marked_run
    _mark(chain, tmp_path, capsys, marked_run)
    runtime.broken = False

    marked = _Pass(chain, _at(IN_WINDOW, 1))

    released = (OVERRIDE_MODEL,) if layout == "one_model" else MODELS
    assert marked.pass_dispatches == [[(marked_run, "convert", 1)] * len(released)]
    assert marked.stages == FULL_CHAIN
    _assert_recovered(_marked_evidence(marked, released), restart_stage="convert", attempt=1)
    assert [job for job in marked.c0_jobs if job[0].startswith(f"job_{marked_run}_convert")] == [
        (f"job_{marked_run}_convert", "cancelled"),
        (f"job_{marked_run}_convert_retry_1", "succeeded"),
    ]
    if layout == "one_model":
        assert (pcf._face(marked.result), marked.evidence["blocked_candidates"][0]["reason"]) == (
            ("submission_failed", 0, 1, 2),
            pcf.CANCELLED_REASON,
        )
        assert {
            (row["model_id"], row["state_evidence"]["cohort_run_id"]) for row in marked.evidence["blocked_candidates"]
        } == {("model_0", SPLIT_RUN), ("model_1", SPLIT_RUN)}
    else:
        assert (pcf._face(marked.result), marked.evidence["blocked_candidates"]) == (("submission_failed", 0, 3, 0), [])


@pytest.mark.parametrize("layout", ["no_cohort_converted", "shared_cohort_converted"])
def test_3619_a_one_model_cohorts_marked_convert_failure_is_released_by_its_canonical_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], layout: str
) -> None:
    """The override model's one-model cohort convert failed permanently; its run is marked.

    ``no_cohort_converted`` (both cohorts failed, canonical not ready): the override candidate is
    dispatched on its failed run ``..._convert_model_2`` at ``convert`` with ``retry_attempt`` 1, and
    the convert runs as ``<failed job>_retry_1``; the shared members stay guard-blocked.
    ``shared_cohort_converted`` (the shared cohort converted, canonical ready): it is dispatched
    stage-less on a NEW full-chain run ``..._full_model_2`` (convert a base row, as in
    ``pcf.test_c27``), carrying the decision's ``manual_retry.new_attempt``.
    """

    converted = layout == "shared_cohort_converted"
    runtime = _Repairable(run_marker=f"_2026052100_convert_{OVERRIDE_MODEL}" if converted else "_2026052100_")
    chain, _index = _split_chain(tmp_path, monkeypatch, runtime)
    _Pass(chain, _dt(FIRST_PASS))
    if converted:
        chain.canonical_ready = True
    blocked = _Pass(chain, _at(IN_WINDOW, 0))
    assert _blocked_run_id(blocked, OVERRIDE_MODEL) == OVERRIDE_RUN
    _mark(chain, tmp_path, capsys, OVERRIDE_RUN)
    runtime.broken = False

    marked = _Pass(chain, _at(IN_WINDOW, 1))

    evidence = _marked_evidence(marked, (OVERRIDE_MODEL,))
    full_run = f"cycle_gfs_2026052100_full_{OVERRIDE_MODEL}"
    override_calls = [call for call in marked.pass_dispatches if call[0][0] in (OVERRIDE_RUN, full_run)]
    if converted:
        _assert_recovered(evidence, restart_stage=None, attempt=1)
        assert override_calls == [[(full_run, None, 1)]]
        assert [job for job in marked.c0_jobs if job[0].startswith((f"job_{OVERRIDE_RUN}_", f"job_{full_run}_"))] == [
            (f"job_{OVERRIDE_RUN}_convert", "permanently_failed"),
            (f"job_{full_run}_convert", "succeeded"),
            (f"job_{full_run}_forcing", "succeeded"),
            (f"job_{full_run}_forecast", "succeeded"),
            (f"job_{full_run}_state_save_qc", "succeeded"),
        ]
        rows = {
            str(row["job_id"]): row
            for row in FileOrchestrationJournalRepository(chain.journal.root).query_pipeline_jobs_by_cycle(
                "gfs_2026052100"
            )
        }
        base = rows[f"job_{full_run}_convert"]
        assert (base["run_id"], base["retry_count"], base.get("previous_job_id")) == (full_run, 0, None)
        return
    _assert_recovered(evidence, restart_stage="convert", attempt=1)
    assert override_calls == marked.pass_dispatches == [[(OVERRIDE_RUN, "convert", 1)]]
    assert marked.stages == FULL_CHAIN
    assert [job for job in marked.c0_jobs if job[0].startswith(f"job_{OVERRIDE_RUN}_convert")] == [
        (f"job_{OVERRIDE_RUN}_convert", "permanently_failed"),
        (f"job_{OVERRIDE_RUN}_convert_retry_1", "succeeded"),
    ]
    assert {
        (row["model_id"], row["reason"], row["state_evidence"]["cohort_run_id"])
        for row in marked.evidence["blocked_candidates"]
    } == {("model_0", pcf.GUARD, SPLIT_RUN), ("model_1", pcf.GUARD, SPLIT_RUN)}


def _plant_forcing_witness(model_evidence: Mapping[str, object], object_root: Path) -> None:
    """The producer's sidecar + package manifest for one candidate (``test_manual_retry_failed_stage_restart``)."""

    identity = model_evidence["candidate_identity"]
    store = LocalObjectStore(object_root, "s3://nhms")
    package_dir = f"forcing/gfs/2026052100/{identity['basin_version_id']}/{identity['model_id']}"  # type: ignore[index]
    store.write_bytes_atomic(f"{package_dir}/forcing_package.json", b'{"schema_version": "nhms.forcing_package.v1"}')
    store.write_bytes_atomic(
        f"{package_dir}/forcing_version_record.json",
        json.dumps(
            {
                "forcing_package_uri": f"s3://nhms/{package_dir}/",
                "forcing_version_id": identity["forcing_version_id"],  # type: ignore[index]
            }
        ).encode("utf-8"),
    )


def _forecast_restart_witness_verdicts(run: _Pass) -> dict[str, tuple[object, object]]:
    """The REAL forcing witness on a ``forecast`` restart of each 00Z member of ``run``: (action, blocker reason).

    The candidate is rebuilt from the row the pass wrote (``SchedulerCandidate.to_dict`` fields);
    the raw state is empty, so only the object-store sidecar tier can witness.
    """

    names = {field.name for field in dataclasses.fields(scheduler_module.SchedulerCandidate)}
    verdicts = {}
    for row in run.evidence["blocked_candidates"]:
        if row["cycle_id"] != "gfs_2026052100":
            continue
        fields = {name: row[name] for name in names if name in row}
        fields["cycle_time_utc"] = _dt(str(row["cycle_time_utc"]))
        candidate = scheduler_module.SchedulerCandidate(**fields)
        restart = CandidateStateDecision(
            "retry", "probe", {"restart_stage": "forecast", "restart_from_stage": "forecast"}
        )
        verdict = scheduler_candidates_module._strict_warm_start_forcing_witness_decision(candidate, {}, restart)
        assert verdict is not None
        verdicts[str(row["model_id"])] = (
            verdict.action,
            None if verdict.action == "retry" else verdict.reason,
        )
    return verdicts


@pytest.mark.parametrize("packages", ["none", "mixed"])
def test_3619_a_marked_forcing_failure_reruns_the_full_chain_under_a_new_full_cohort_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], packages: str
) -> None:
    """Forcing ``permanently_failed`` after a successful convert, canonical ready, the run marked (#3619).

    The first pass converts and fails forcing (retried inline: base row, ``_retry_1`` ..
    ``_retry_1_retry_2_retry_3`` ``permanently_failed``), so the marker's new attempt is 4.  The
    marked pass dispatches every member stage-less on a NEW run ``..._full_cohort_<digest>`` with
    ``retry_attempt`` 4: convert a base row, then forcing, forecast, state_save_qc.
    ``mixed``: ``model_0``'s forcing package and sidecar exist (the others' do not), which before
    #3619 split the cohort -- ``model_0`` upgraded to a ``forecast`` restart the witness passed,
    the others blocked ``forcing_version_row_absent``.  Every member now takes the same path.
    """

    chain, _index = _chain(tmp_path, monkeypatch, runtime=_Repairable("forcing"))
    first = _Pass(chain, _dt(FIRST_PASS))
    assert first.stages == ["convert", "forcing", "forcing", "forcing", "forcing"]
    chain.canonical_ready = True
    blocked = _Pass(chain, _at(IN_WINDOW, 0))
    failed_forcing = f"job_{CONVERT_RUN}_forcing_retry_1_retry_2_retry_3"
    assert {
        (row["model_id"], row["reason"], row["state_evidence"]["pipeline_job_id"])
        for row in blocked.evidence["blocked_candidates"]
    } == {(model, pcf.GUARD, failed_forcing) for model in MODELS}
    if packages == "mixed":
        (witnessed,) = [row for row in blocked.evidence["blocked_candidates"] if row["model_id"] == "model_0"]
        _plant_forcing_witness(witnessed["state_evidence"], tmp_path / "object-store")
        # Control (#3619 fix pass 1): the plant is what the real witness reads.  A ``forecast``
        # restart of model_0 passes it; the unplanted members are blocked by it.
        assert _forecast_restart_witness_verdicts(blocked) == {
            "model_0": ("retry", None),
            "model_1": ("blocked", "forcing_version_row_absent"),
            "model_2": ("blocked", "forcing_version_row_absent"),
        }
    _mark(chain, tmp_path, capsys, _blocked_run_id(blocked, "model_0"))
    chain.runtime.broken = False

    marked = _Pass(chain, _at(IN_WINDOW, 1))

    full_run = EMITTED_RUN
    assert (pcf._face(marked.result), marked.stages) == (("submission_failed", 0, 3, 0), FULL_CHAIN)
    assert _rows(marked.result) == _released_rows()
    assert marked.pass_dispatches == [[(full_run, None, 4)] * len(MODELS)]
    evidence = _marked_evidence(marked)
    _assert_recovered(evidence, restart_stage=None, attempt=4)
    assert {item["failure"]["stage"] for item in evidence.values()} == {"forcing"}  # type: ignore[index]
    assert [job for job in marked.c0_jobs if job[0].startswith(f"job_{full_run}_")] == [
        (f"job_{full_run}_convert", "succeeded"),
        (f"job_{full_run}_forcing", "succeeded"),
        (f"job_{full_run}_forecast", "succeeded"),
        (f"job_{full_run}_state_save_qc", "succeeded"),
    ]


def test_3619_an_unmarked_cancelled_forcing_behind_a_succeeded_convert_resumes_at_forcing_on_the_strict_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real pass, strict lane, no marker (#3619 fix pass 1): a cancelled forcing needs no manual retry.

    The first pass runs without the retry service, so the failed forcing stays one row; it is then
    the operator's ``scancel`` (``cancelled``), canonical is ready.  The next pass resumes every
    member automatically at ``forcing`` (``resume_after_completed_stage``) on the run
    ``..._forcing_cohort_<digest>`` and submits forcing, forecast, state_save_qc -- no marker,
    no block, no convert.
    """

    chain, _index = _chain(tmp_path, monkeypatch, runtime=_Repairable("forcing"))
    chain.run(_dt(FIRST_PASS), retry_service=False)
    rows = FileOrchestrationJournalRepository(chain.journal.root).query_pipeline_jobs_by_cycle("gfs_2026052100")
    assert sorted((str(row["job_id"]), str(row["status"])) for row in rows) == [
        (CONVERT_JOB, "succeeded"),
        (f"job_{CONVERT_RUN}_forcing", "failed"),
    ]
    (forcing,) = [row for row in rows if row["stage"] == "forcing"]
    chain.journal.upsert_pipeline_job({**forcing, "status": "cancelled", "error_code": None})
    chain.runtime.broken = False
    chain.canonical_ready = True

    resumed = _Pass(chain, _at(IN_WINDOW, 0))

    forcing_run = "cycle_gfs_2026052100_forcing_cohort_409353b97266"
    assert (pcf._face(resumed.result), resumed.stages) == (
        ("submission_failed", 0, 3, 0),
        ["forcing", "forecast", "state_save_qc"],
    )
    assert resumed.pass_dispatches == [[(forcing_run, "forcing", None)] * len(MODELS)]
    assert _rows(resumed.result) == [
        ("candidates", "gfs_2026052100", model, None, "retry_after_completed_stage", WARM, False, False, False)
        for model in MODELS
    ]
    for row in resumed.evidence["candidates"]:
        evidence = row["state_evidence"]
        assert (evidence["reason"], evidence["restart_stage"]) == ("resume_after_completed_stage", "forcing")
        assert PRE_FORECAST not in evidence
        assert (evidence.get("manual_retry") or {}).get("marker") is not True
    assert resumed.evidence["blocked_candidates"] == []
    assert [job for job in resumed.c0_jobs if "_forecast_reconciled_" not in job[0]] == [
        (CONVERT_JOB, "succeeded"),
        (f"job_{CONVERT_RUN}_forcing", "cancelled"),
        (f"job_{forcing_run}_forcing", "succeeded"),
        (f"job_{forcing_run}_forecast", "succeeded"),
        (f"job_{forcing_run}_state_save_qc", "succeeded"),
    ]


def test_3619_a_marked_convert_failure_on_a_cycle_whose_strict_resolution_is_not_ready_stays_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The strict gate answers before any decision: the recovery is never reached (#3619 task 2.7).

    After the convert failed, the index loses 00Z's exact predecessor (history only up to
    2026-05-20T12Z, as in ``test_m0``'s ``strict_missing`` leg).  With the marker written and the
    convert repaired, every 00Z member is held ``state_snapshot_index_exact_checkpoint_missing``
    (``block_predecessor_pending``, no state decision), and nothing is dispatched or submitted.
    """

    chain, index = _chain(tmp_path, monkeypatch)
    _Pass(chain, _dt(FIRST_PASS))
    assert _rows(_Pass(chain, _at(IN_WINDOW, 0)).result) == _guard_rows()
    index.entries.clear()
    index.publish("2026-05-20T12:00:00Z")
    _mark(chain, tmp_path, capsys, CONVERT_RUN)
    chain.runtime.broken = False

    passes = _drive(chain, IN_WINDOW, 2, first=1)

    for run in passes:
        assert (pcf._face(run.result), run.submitted, run.pass_dispatches) == (("planned", 0, 0, 3), 0, [])
        assert _rows(run.result) == _held("gfs_2026052100")
        assert not any(PRE_FORECAST in row["state_evidence"] for row in run.evidence["blocked_candidates"])
        assert run.c0_jobs == [(CONVERT_JOB, "permanently_failed")]


@pytest.mark.parametrize("manifest", ["present", "absent"], ids=["marks_the_failed_convert_run", "raw_manifest_absent"])
def test_m4a_a_marker_after_00z_left_the_window_dispatches_nothing_and_only_the_published_entry_releases_12z(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    manifest: str,
) -> None:
    """Marker written on the failed run while 12Z is the selected cycle, convert repaired from then on.

    No 00Z convert reaches Slurm again.  Raw manifest present (#3620): before the marker the §8.6
    emitter turns 00Z into guard-blocked rows (record ``blocked`` / ``permanent_failure_guard``) and
    emits nothing; after it 00Z's decision is the manual-retry request, which the emitter does not
    emit either -- record ``skipped`` / ``predecessor_manual_retry_not_emittable``, so 12Z's
    ``predecessor_emission_blocked`` is True and 00Z has no row at all.  Raw manifest absent: the
    emitter skips 00Z before any decision (``predecessor_raw_manifest_not_ready``), marker or not.
    The marker adds one record to 00Z's log (14 -> 15), nothing else does.  00Z's ``state_save_qc`` is
    therefore unreachable and 12Z stays held: the "not published" control.  On the first pass after
    the 00Z -> 12Z entries are published by hand, the main loop dispatches 12Z (``warm_continue``, at
    ``convert``) through the full chain.  The ``marks_the_emitted_run`` case is gone with #3620: the
    emitted run no longer exists, so there is nothing to mark.
    """

    chain, index = _failed_then_out_of_window(tmp_path, monkeypatch, manifest=manifest)
    before = _Pass(chain, _at(PHASE_A, 0))
    _mark(chain, tmp_path, capsys, CONVERT_RUN)
    chain.runtime.broken = False
    jobs = [(CONVERT_JOB, "permanently_failed")]
    assert (before.submitted, before.dispatches, before.c0_jobs, before.c0_lines) == (0, 1, jobs, 14)
    assert before.evidence["candidates"] == []
    if manifest == "present":
        assert _rows(before.result) == sorted(_guard_rows_after_the_window() + _held("gfs_2026052112"))
        assert _records(before.result) == _guard_records()
    else:
        assert _rows(before.result) == _held("gfs_2026052112")
    assert _cycle_jobs(chain, C0) == jobs

    held = _drive(chain, PHASE_A, 3, first=1)
    index.publish(C1)
    (released,) = _drive(chain, PHASE_A, 1, first=4)

    reason = "predecessor_manual_retry_not_emittable" if manifest == "present" else MANIFEST_NOT_READY
    for run in held:
        assert (pcf._face(run.result), run.submitted, run.dispatches) == (("planned", 0, 0, 3), 0, 1)
        assert (run.c0_jobs, run.c0_lines) == (jobs, 15)
        assert _rows(run.result) == _held("gfs_2026052112")
        assert run.evidence["candidates"] == []
        assert _records(run.result) == [
            ("gfs_2026052112", model, "skipped", reason, "2026-05-21T00:00:00+00:00") for model in MODELS
        ]
        assert _emission_flags(run.result, "gfs_2026052112") == {True}
    assert (pcf._face(released.result), released.stages) == (("submission_failed", 0, 3, 0), FULL_CHAIN)
    assert _rows(released.result) == [
        ("candidates", "gfs_2026052112", model, None, None, WARM, False, False, False) for model in MODELS
    ]
    assert _dispatched(released, "cycle_gfs_2026052112_convert_cohort_") == {(True, "convert", None)}
    assert released.c0_jobs == jobs


def test_m4a_after_the_next_rotation_nothing_targets_00z_and_the_published_entry_releases_12z_through_the_emitter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Marker written once 22/00Z is the selected cycle: nothing targets 00Z any more.

    The emitter steps back one level only, to 12Z, which is blocked.  Once the 00Z -> 12Z entries are
    published, 12Z's own gate admits it as the emitted predecessor of 22/00Z (record ``emitted``).  It
    is dispatched under ``cycle_gfs_2026052112_full_cohort_<digest>`` with no restart stage and runs
    the full chain, while 22/00Z stays held.  Before the rotation (12Z selected) the failed 00Z was a
    guard-blocked row and nothing was dispatched (#3620).
    """

    chain, index = _failed_then_out_of_window(tmp_path, monkeypatch)
    loop = _Pass(chain, _at(PHASE_A, 0))
    assert (_records(loop.result), loop.dispatches) == (_guard_records(), 1)
    _Pass(chain, _at(PHASE_B, 0))
    _mark(chain, tmp_path, capsys, CONVERT_RUN)
    chain.runtime.broken = False
    dispatched = len(chain.dispatches)

    held = _drive(chain, PHASE_B, 3, first=1)
    index.publish(C1)
    (released,) = _drive(chain, PHASE_B, 1, first=4)

    for run in held:
        assert (run.submitted, run.dispatches) == (0, dispatched)
        assert _rows(run.result) == sorted(_held("gfs_2026052112", emitted=True) + _held("gfs_2026052200"))
    assert (pcf._face(released.result), released.stages) == (("submission_failed", 0, 3, 3), FULL_CHAIN)
    assert _records(released.result) == [
        ("gfs_2026052200", model, "emitted", None, "2026-05-21T12:00:00+00:00") for model in MODELS
    ]
    assert _rows(released.result) == sorted(
        [("candidates", "gfs_2026052112", model, None, None, None, False, False, True) for model in MODELS]
        + _held("gfs_2026052200")
    )
    assert _dispatched(released, "cycle_gfs_2026052112_full_cohort_") == {(True, None, None)}


# ---------------------------------------------------------------------------
# M4b -- the other exits measured here (confirm-operator-reentry; --repair-missing-forcing is above)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cycle", [C0, C1])
@pytest.mark.parametrize("decision", REENTRY_DECISIONS)
def test_m4b_confirm_operator_reentry_refuses_both_held_cycles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cycle: str, decision: str
) -> None:
    """``confirm-operator-reentry`` takes only two completed-skip decisions, neither one a held row's reason.

    The two are the quarantine breaker and the strict warm-start budget.  For both held targets
    (00Z and 12Z) and both decisions it refuses with ``completed_identity_absent``, exit 2, even with
    ``--attest``, and writes nothing.  Since #3620 the failed 00Z is a guard-blocked row in that pass
    (written by the §8.6 emitter), and ``confirm-operator-reentry`` still refuses both cycles.
    """

    chain, _index = _failed_then_out_of_window(tmp_path, monkeypatch)
    held = _Pass(chain, _at(PHASE_A, 0))
    lines = (_journal_lines(chain, C0), _journal_lines(chain, C1))

    receipt, exit_code = confirm_operator_reentry(
        journal_root=str(chain.journal.root),
        source_id="gfs",
        cycle_time=cycle,
        model_id="model_0",
        decision=decision,
        pin=0,
        operator="operator",
        reason="measurement",
        recorded_init_state_id="state_gfs_model_0_2026052100" if decision == BREAKER_DECISION else None,
        dry_run=False,
    )

    assert (exit_code, receipt["decision"], receipt["reason"]) == (2, "refused", "completed_identity_absent")
    assert (_journal_lines(chain, C0), _journal_lines(chain, C1)) == lines
    rows = held.evidence["blocked_candidates"]

    def _literals(cycle_id: str | None = None) -> set[object]:
        return {
            literal
            for row in rows
            if cycle_id is None or row["cycle_id"] == cycle_id
            for literal in (row["reason"], row["state_evidence"].get("decision"))
        }

    assert {row["cycle_id"] for row in rows} == {"gfs_2026052100", "gfs_2026052112"}
    assert _literals("gfs_2026052112") == {EXACT_MISSING, None}
    assert _literals("gfs_2026052100") == {pcf.GUARD, "permanent_failure"}
    assert all(
        "predecessor_backfill_marker" in row["state_evidence"] for row in rows if row["cycle_id"] == "gfs_2026052100"
    )
    assert not _literals() & set(REENTRY_DECISIONS)


# ---------------------------------------------------------------------------
# M5 -- the alert surface
# ---------------------------------------------------------------------------

PROBE_PREFIX = "node22-scheduler-stall-health: "
PROBE_UNITS = f"timer={pcf.probe.DEFAULT_TIMER_UNIT} service={pcf.probe.DEFAULT_SERVICE_UNIT}"
RUNBOOK = "runbook=docs/runbooks/production-ops/stuck-detection.md#stall-"


@pytest.mark.parametrize("phase", ["in_window", "loop", "steady"])
def test_m5_the_tracker_and_the_stall_probe_report_every_phase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], phase: str
) -> None:
    """The real tracker and the real probe over these passes (probe suite thresholds 3 / 3; production 20 / 20).

    In the window the probe reports ``submission_stalled`` for 00Z, ``blocked:permanent_failure_guard``.
    Once 00Z left the window and 12Z is selected (``loop``, the phase that re-dispatched 00Z before
    #3620), the §8.6 emitter blocks 00Z by its state decision: every pass is ``blocked``, the verdict
    is ``submission_stalled`` and names both cycles -- 00Z's guard subjects carry their count across
    the window edge (4 in the window + 6), 12Z's are held 6 passes.  In the steady state (00Z two
    cycles back, no longer targeted) it is ``submission_stalled`` for the two held cycles 12Z and
    22/00Z.  No tracker entry carries ``operator_action_required``.  ``list-operator-actions``'s
    per-pass extractor finds the three 00Z ``permanent_failure`` rows in the window and in the loop
    phase, none in the steady state.
    """

    chain, _index = _chain(tmp_path, monkeypatch)
    _Pass(chain, _dt(FIRST_PASS))
    runs, last = _drive(chain, IN_WINDOW, 4), _at(IN_WINDOW, 3)
    if phase != "in_window":
        runs, last = _drive(chain, PHASE_A, LOOP_PASSES), _at(PHASE_A, LOOP_PASSES - 1)
    if phase == "steady":
        runs, last = _drive(chain, PHASE_B, 5), _at(PHASE_B, 4)

    tracker = pcf._tracker(chain.evidence_dir)
    status, receipt, stderr = pcf._probe_over(tmp_path, monkeypatch, capsys, chain.evidence_dir, last_pass_now=last)

    assert not any("operator_action_required" in entry for entry in tracker)
    if phase != "loop":
        assert sorted({entry["reason"] for entry in tracker}) == (
            [pcf.TRACKER_REASON] if phase == "in_window" else [HELD_TRACKER_REASON]
        )
    shapes = {pcf.probe.classify_pass(run.evidence)[0] for run in runs}
    actions = sorted(
        (action["cycle_time"], action["model_id"], action["decision"]) for action in _pass_actions(runs[-1].evidence)
    )
    opened = sorted({(row["reason"], row["consecutive_passes"]) for row in receipt["open"]})
    if phase == "in_window":
        assert (status, receipt["verdict"], shapes, opened) == (
            1,
            "submission_stalled",
            {"blocked"},
            [(pcf.TRACKER_REASON, 4)],
        )
        assert actions == [(C0, model, "permanent_failure") for model in MODELS]
        assert stderr.splitlines() == [
            f"{PROBE_PREFIX}stuck cycle=gfs_2026052100 reason={pcf.TRACKER_REASON} "
            "subjects=3 passes=4..4 e.g. model_0, model_1, model_2",
            f"{PROBE_PREFIX}verdict=submission_stalled exit_code=1 {PROBE_UNITS} {RUNBOOK}submission-stalled",
        ]
        return
    if phase == "loop":
        assert sorted({entry["reason"] for entry in tracker}) == [pcf.TRACKER_REASON, HELD_TRACKER_REASON]
        assert (status, receipt["verdict"], shapes, opened) == (
            1,
            "submission_stalled",
            {"blocked"},
            [(pcf.TRACKER_REASON, 4 + LOOP_PASSES), (HELD_TRACKER_REASON, LOOP_PASSES)],
        )
        assert actions == [(C0, model, "permanent_failure") for model in MODELS]
        assert stderr.splitlines() == [
            f"{PROBE_PREFIX}stuck cycle=gfs_2026052100 reason={pcf.TRACKER_REASON} "
            "subjects=3 passes=10..10 e.g. model_0, model_1, model_2",
            f"{PROBE_PREFIX}stuck cycle=gfs_2026052112 reason={HELD_TRACKER_REASON} "
            "subjects=3 passes=6..6 e.g. model_0, model_1, model_2",
            f"{PROBE_PREFIX}verdict=submission_stalled exit_code=1 {PROBE_UNITS} {RUNBOOK}submission-stalled",
        ]
        return
    assert actions == []
    assert (status, receipt["verdict"], shapes, opened) == (
        1,
        "submission_stalled",
        {"blocked"},
        [(HELD_TRACKER_REASON, 5), (HELD_TRACKER_REASON, 11)],
    )
    assert stderr.splitlines() == [
        f"{PROBE_PREFIX}stuck cycle=gfs_2026052112 reason={HELD_TRACKER_REASON} "
        "subjects=3 passes=11..11 e.g. model_0, model_1, model_2",
        f"{PROBE_PREFIX}stuck cycle=gfs_2026052200 reason={HELD_TRACKER_REASON} "
        "subjects=3 passes=5..5 e.g. model_0, model_1, model_2",
        f"{PROBE_PREFIX}verdict=submission_stalled exit_code=1 {PROBE_UNITS} {RUNBOOK}submission-stalled",
    ]


def test_m5_list_operator_actions_lists_the_failed_cycle_until_it_is_two_cycles_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real ``list_operator_actions`` over the newest three passes of each phase.

    In the window it exits 1 and lists the three 00Z ``permanent_failure`` members.  After 00Z left
    the window, while 12Z is selected, it still does (#3620): the §8.6 emitter writes 00Z's guard
    rows, with the same ``decision``.  In the steady state (00Z two cycles back, which the emitter
    does not reach) it exits 0 and lists nothing, because the held rows carry no ``decision``.  The
    listing only answers for a pass that covered every production source (gfs and IFS), so IFS is
    configured here with no cycles at all; the gfs rows are the single-source ones.  Over the
    one-source passes of the other tests it exits 3 (``scope_narrowed``).
    """

    chain, _index = _chain(tmp_path, monkeypatch, other_source="IFS")
    _Pass(chain, _dt(FIRST_PASS))
    phases = (
        (IN_WINDOW, 4, _guard_rows()),
        (PHASE_A, LOOP_PASSES, sorted(_held("gfs_2026052112") + _guard_rows_after_the_window())),
        (PHASE_B, 5, sorted(_held("gfs_2026052112", emitted=True) + _held("gfs_2026052200"))),
    )
    listings = []
    for start, count, expected_rows in phases:
        runs = _drive(chain, start, count)
        assert _rows(runs[-1].result) == expected_rows
        payload, exit_code = list_operator_actions(evidence_root=str(chain.evidence_dir), passes=3)
        listings.append(
            (
                exit_code,
                sorted((row["cycle_time"], row["model_id"], row["decision"]) for row in payload["operator_actions"]),
                payload["non_evaluating_passes"],
            )
        )

    assert listings == [
        (1, [(C0, model, "permanent_failure") for model in MODELS], []),
        (1, [(C0, model, "permanent_failure") for model in MODELS], []),
        (0, [], []),
    ]
