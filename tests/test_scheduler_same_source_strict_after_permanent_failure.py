"""The same source after a permanently failed convert, under STRICT warm start (#3612, a measurement).

Every assertion here pins what the unmodified services did when this file was
written; nothing is a prediction.  #3595 left one question open for the owner:
once a cycle's convert has failed permanently, can the SAME source move past it?
This file answers it pass by pass, on the real chain, with the scheduler side
configured the way the production template configures it.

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

import hashlib
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from packages.common.contracts.time_normalization import format_cycle_time
from packages.common.state_manager import publish_state_snapshot_index
from services.orchestrator import scheduler as scheduler_module
from services.orchestrator.file_orchestration_journal import FileOrchestrationJournalRepository
from services.orchestrator.operator_action_listing import _pass_actions, list_operator_actions
from services.orchestrator.operator_reentry_confirmation import (
    BREAKER_DECISION,
    REENTRY_DECISIONS,
    confirm_operator_reentry,
)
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
#: The run the §8.6 emitter's candidate is dispatched under: no state decision, so a ``full`` cohort.
EMITTED_RUN = "cycle_gfs_2026052100_full_cohort_409353b97266"
CONVERT_JOB = f"job_{CONVERT_RUN}_convert"
EMITTED_JOB = f"job_{EMITTED_RUN}_convert"
FULL_CHAIN = ["convert", "forcing", "forecast", "state_save_qc"]
LOOP_PASSES = 6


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


def _chain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    strict: bool = True,
    history: str = C0,
    other_source: str | None = None,
    models: str = "checksum",
    **config: object,
) -> tuple[pcf._Chain, _StrictIndex]:
    """The chain, with each model's entry valid at ``history`` published before the first pass."""

    index = _StrictIndex(tmp_path, monkeypatch, strict=strict, models=models)
    index.publish(history)
    chain = pcf._Chain(
        tmp_path,
        monkeypatch,
        members=len(MODELS),
        cycles=CYCLES,
        runtime=_RepairableConvert(),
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
        self.result, self.submitted = chain.run(now)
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


def _emitted_c0_rows() -> list[tuple[object, ...]]:
    return [("candidates", "gfs_2026052100", model, None, None, None, False, False, True) for model in MODELS]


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
    ``predecessor_emission_blocked`` is False.  Every pass is ``submitted_partial`` with 3 submitted
    and 3 failed: the re-dispatched 00Z (``test_m2b``).
    """

    chain, _index = _failed_then_out_of_window(tmp_path, monkeypatch)

    passes = _drive(chain, PHASE_A, LOOP_PASSES)

    for run in passes:
        assert [row for row in _rows(run.result) if row[0] == "blocked_candidates"] == _held("gfs_2026052112")
        assert _emission_flags(run.result, "gfs_2026052112") == {False}
        assert pcf._face(run.result) == ("submitted_partial", 3, 3, 3)
        assert pcf._deferred(run.evidence) == [
            ("gfs_2026052200", pcf.DEFERRED_PRIOR),
            ("gfs_2026052212", pcf.DEFERRED_PRIOR),
            ("gfs_2026052300", pcf.DEFERRED_PRIOR),
        ]
        _no_global_turn(run.evidence)
        assert [
            (
                row["state_evidence"]["registry_cutover_transition"]["selected_predecessor"]["valid_time"],
                row["state_evidence"]["registry_cutover_transition"]["typed_reason"],
            )
            for row in run.evidence["blocked_candidates"]
        ] == [(C1, AFTER_HISTORY)] * len(MODELS)


@pytest.mark.parametrize("strict", [True, False], ids=["strict", "non_strict"])
def test_m2b_with_its_raw_manifest_present_the_emitter_re_dispatches_the_failed_00z_every_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strict: bool
) -> None:
    """The (i)-type loop -- measured, not endorsed: §8.6 emits 00Z every pass, past the guard.

    This contradicts the issue's prediction (ii) (``predecessor_backfill_active_pipeline``): the
    emitter's active-pipeline probe does not answer true for the failed cycle's journal rows.  Every
    assertion holds with the env unset too (``non_strict``): the loop does not depend on strict mode.

    Each record is ``emitted``.  The three 00Z members are in ``candidates`` with no state decision,
    and the orchestrator is called under ``cycle_gfs_2026052100_full_cohort_<digest>`` every pass.
    Only the first such pass reaches Slurm, with one convert that fails again.  After that the
    orchestrator finds the run's ``permanently_failed`` convert row and resumes it without an sbatch
    (``chain_forecast_execution.py`` ``_run_cycle_chain``: ``not self._job_needs_submission`` ->
    ``_resume_cycle_stage``).  The journal holds two convert rows from then on.  The cycle's log
    gains 13 records on the first emitting pass and 2 on every later one.  The pass evidence still
    reports ``slurm_submit_count`` 3.
    """

    chain, _index = _failed_then_out_of_window(tmp_path, monkeypatch, strict=strict)
    assert _journal_lines(chain, C0) == 14

    passes = _drive(chain, PHASE_A, LOOP_PASSES)

    assert [run.stages for run in passes] == [["convert"]] + [[]] * (LOOP_PASSES - 1)
    assert [run.dispatches for run in passes] == [2, 3, 4, 5, 6, 7]
    assert [run.c0_lines for run in passes] == [27, 29, 31, 33, 35, 37]
    for run in passes:
        assert _records(run.result) == [
            ("gfs_2026052112", model, "emitted", None, "2026-05-21T00:00:00+00:00") for model in MODELS
        ]
        assert [row for row in _rows(run.result) if row[0] == "candidates"] == _emitted_c0_rows()
        assert run.last_dispatch == [(EMITTED_RUN, None, None)] * 3
        assert run.c0_jobs == [(CONVERT_JOB, "permanently_failed"), (EMITTED_JOB, "permanently_failed")]
        proof = run.evidence["execution_write_proof"]
        assert (proof["slurm_submit_count"], proof["submitted_count"]) == (3, 3)
        assert {
            (row["status"], row["error_code"], row["stage_statuses"][0]["pipeline_job_id"])
            for row in run.evidence["model_run_evidence"]
        } == {("failed", "CANDIDATE_FAILED", EMITTED_JOB)}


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


@pytest.mark.parametrize("strict", [True, False], ids=["strict", "non_strict"])
def test_m4a_a_marker_while_00z_is_in_the_window_turns_its_members_into_a_forcing_witness_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], strict: bool
) -> None:
    """In the window, the manual-retry marker alone does not release 00Z -- measured, not endorsed.

    This contradicts the issue's expectation for (4a) that a marker written in the window (the
    ``test_c1`` shape) lets the failed cycle run again.  The marker goes on the blocked rows'
    ``cohort_run_id`` and the convert is repaired.  From the next pass on, every 00Z member is blocked
    ``forcing_version_row_absent`` / ``blocked_missing_upstream_artifact`` (``warm_continue``), its
    ``artifact_guard.planned_retry_decision`` is ``retry_strict_warm_start_retry_run_manifest_mismatch``,
    and no Slurm job runs.

    The cause is in ``scheduler_candidates.py``.  Whenever the candidate's strict warm-start resolution
    is not None (``strict_warm_start``), ``_upgrade_retry_for_strict_warm_start_manifest``
    rewrites the stage-less manual retry into a ``forecast`` restart.
    ``_strict_warm_start_forcing_witness_decision`` then finds no forcing package for a cycle
    whose convert never succeeded.

    "Not None" is broader than the env flag.  Here the env is unset (``non_strict``) and the §8
    ``warm_continue`` evidence is still not None, with the same result.  The legacy path also returns
    non-None, when the flag is on or the entry is ready (``scheduler_generation_gate.py``).
    ``test_c1`` releases because its index is EMPTY and the flag unset: the cold-start passthrough
    answers None.  This test does not cover a real flag-on legacy run; see
    ``test_m4a_on_the_legacy_path_the_index_entries_block_00z_before_any_marker``.

    Publishing the 00Z -> 12Z entry while 00Z is in the window changes nothing.  The
    ``--repair-missing-forcing`` pass on this block is ``test_m4b_repair_missing_forcing_...``.
    """

    chain, index = _chain(tmp_path, monkeypatch, strict=strict)
    _Pass(chain, _dt(FIRST_PASS))
    guard = _Pass(chain, _at(IN_WINDOW, 0))
    assert _rows(guard.result) == _guard_rows()
    assert guard.evidence["blocked_candidates"][0]["state_evidence"]["cohort_run_id"] == CONVERT_RUN
    _mark(chain, tmp_path, capsys, CONVERT_RUN)
    chain.runtime.broken = False

    marked = _drive(chain, IN_WINDOW, 3, first=1)
    index.publish(C1)
    published = _drive(chain, IN_WINDOW, 2, first=4)

    for run in marked + published:
        assert (pcf._face(run.result), run.submitted, run.dispatches) == (("planned", 0, 0, 3), 0, 1)
        assert _rows(run.result) == [
            (
                "blocked_candidates",
                "gfs_2026052100",
                model,
                "forcing_version_row_absent",
                "blocked_missing_upstream_artifact",
                WARM,
                False,
                False,
                False,
            )
            for model in MODELS
        ]
        assert pcf._deferred(run.evidence) == [("gfs_2026052112", pcf.DEFERRED_PRIOR)]
        assert run.c0_jobs == [(CONVERT_JOB, "permanently_failed")]
        assert _planned_retries(run) == [
            (
                "retry_strict_warm_start_retry_run_manifest_mismatch",
                "strict_warm_start_retry_run_manifest_mismatch",
                "forecast",
            )
        ] * len(MODELS)


def _planned_retries(run: _Pass) -> list[tuple[object, object, object]]:
    """Every blocked row's ``artifact_guard`` planned retry (decision, reason) and its ``restart_stage``."""

    return [
        (
            row["state_evidence"]["artifact_guard"]["planned_retry_decision"],
            row["state_evidence"]["artifact_guard"]["planned_retry_reason"],
            row["state_evidence"]["restart_stage"],
        )
        for row in run.evidence["blocked_candidates"]
    ]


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


def test_m4b_repair_missing_forcing_on_the_marker_block_is_authorised_then_rejected_canonical_not_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The ``--repair-missing-forcing`` exit (``NHMS_SCHEDULER_REPAIR_MISSING_FORCING`` + ``..._CYCLE_TIME``).

    It is tried on the in-window marker block.  The models are direct-grid and
    ``require_direct_grid`` is on (template: ``NHMS_SCHEDULER_REQUIRE_DIRECT_GRID=true``).  The block
    is the same ``forcing_version_row_absent`` as with plain models.  The repair pass has the shape the
    config demands: repair cycle 00Z, backfill off, one cycle, lookback 0.  The 00Z window is placed by
    ``cycle_lag_hours=22``; the operator's own way of placing it is not in the repo.

    ``_apply_explicit_missing_forcing_repair_policy`` authorises the repair.  The canonical-readiness
    step of candidate construction then rejects it, because this harness's readiness provider answers
    not ready for a cycle with no canonical product (the stand-in for "the convert never succeeded"):
    ``missing_forcing_repair.status`` ``rejected`` / ``canonical_not_ready``.  Every member is back on
    ``forcing_version_row_absent`` (decision ``blocked_forcing_version_row_absent``) and no Slurm job
    runs.

    Counterfactual leg: with canonical reported READY (this journal holds no successful convert), the
    same pass dispatches ``retry_repair_missing_forcing`` at ``forcing``.  It submits forcing, forecast
    and state_save_qc, and never runs convert.  Canonical readiness is the only thing between the flag
    and a forcing run.

    A pass with no readiness provider cannot happen in db-free production: a ``None`` provider is
    replaced by the file provider (``scheduler_core.py`` :132-136).
    """

    chain, _index = _chain(tmp_path, monkeypatch, models="direct_grid", require_direct_grid=True)
    first = _Pass(chain, _dt(FIRST_PASS))
    assert (pcf._face(first.result), first.stages) == (("submitted_partial", 3, 3, 0), ["convert"])
    assert _rows(_Pass(chain, _at(IN_WINDOW, 0)).result) == _guard_rows()
    _mark(chain, tmp_path, capsys, CONVERT_RUN)
    chain.runtime.broken = False
    marked = _Pass(chain, _at(IN_WINDOW, 1))
    assert {row[3:6] for row in _rows(marked.result)} == {
        ("forcing_version_row_absent", "blocked_missing_upstream_artifact", WARM)
    }
    chain.config.update(
        repair_missing_forcing=True,
        repair_missing_forcing_cycle_time=C0,
        backfill_enabled=False,
        lookback_hours=0,
        max_cycles_per_source=1,
        cycle_lag_hours=22,
    )

    repairs = _drive(chain, IN_WINDOW, 2, first=2)
    chain.canonical_ready = True
    (counterfactual,) = _drive(chain, IN_WINDOW, 1, first=4)

    for run in repairs:
        assert (pcf._face(run.result), run.submitted, run.dispatches) == (("planned", 0, 0, 3), 0, 1)
        assert _rows(run.result) == [
            (
                "blocked_candidates",
                "gfs_2026052100",
                model,
                "forcing_version_row_absent",
                "blocked_forcing_version_row_absent",
                WARM,
                False,
                False,
                False,
            )
            for model in MODELS
        ]
        assert [
            (
                row["state_evidence"]["missing_forcing_repair"]["status"],
                row["state_evidence"]["missing_forcing_repair"]["reason"],
                row["state_evidence"]["missing_forcing_repair"]["canonical_readiness"]["ready"],
            )
            for row in run.evidence["blocked_candidates"]
        ] == [("rejected", "canonical_not_ready", False)] * len(MODELS)
        assert run.c0_jobs == [(CONVERT_JOB, "permanently_failed")]
    assert (pcf._face(counterfactual.result), counterfactual.stages) == (
        ("submission_failed", 0, 3, 0),
        ["forcing", "forecast", "state_save_qc"],
    )
    assert _rows(counterfactual.result) == [
        ("candidates", "gfs_2026052100", model, None, "retry_repair_missing_forcing", WARM, False, False, False)
        for model in MODELS
    ]
    assert counterfactual.last_dispatch == [("cycle_gfs_2026052100_forcing_cohort_409353b97266", "forcing", None)] * 3
    assert [job for job in counterfactual.c0_jobs if job[0].endswith("_convert")] == [
        (CONVERT_JOB, "permanently_failed")
    ]


@pytest.mark.parametrize(
    ("manifest", "marked_run"),
    [("present", CONVERT_RUN), ("present", EMITTED_RUN), ("absent", CONVERT_RUN)],
    ids=["marks_the_failed_convert_run", "marks_the_emitted_run", "raw_manifest_absent"],
)
def test_m4a_a_marker_after_00z_left_the_window_changes_nothing_and_only_the_published_entry_releases_12z(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    manifest: str,
    marked_run: str,
) -> None:
    """Marker written while 12Z is the selected cycle, convert repaired from then on.

    No 00Z convert reaches Slurm again, whichever failed run is marked.  With the raw manifest present
    the emitter keeps dispatching 00Z, but the candidate has no ``retry_attempt``, so the orchestrator
    resumes the failed row (``_terminal_stage_needs_manual_retry`` is False).  With it absent nothing
    dispatches 00Z at all.  00Z's ``state_save_qc`` is therefore unreachable and 12Z stays held: the
    "not published" control.  On the first pass after the 00Z -> 12Z entries are published by hand,
    the main loop dispatches 12Z (``warm_continue``, at ``convert``) through the full chain.
    """

    chain, index = _failed_then_out_of_window(tmp_path, monkeypatch, manifest=manifest)
    _Pass(chain, _at(PHASE_A, 0))
    _mark(chain, tmp_path, capsys, marked_run)
    chain.runtime.broken = False
    jobs = [(CONVERT_JOB, "permanently_failed")]
    if manifest == "present":
        jobs.append((EMITTED_JOB, "permanently_failed"))
    assert _cycle_jobs(chain, C0) == jobs

    held = _drive(chain, PHASE_A, 3, first=1)
    index.publish(C1)
    (released,) = _drive(chain, PHASE_A, 1, first=4)

    for run in held:
        assert (run.submitted, run.c0_jobs) == (0, jobs)
        assert [row for row in _rows(run.result) if row[0] == "blocked_candidates"] == _held("gfs_2026052112")
        if manifest == "absent":
            assert run.evidence["candidates"] == []
        else:
            assert run.last_dispatch == [(EMITTED_RUN, None, None)] * 3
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
    the full chain, while 22/00Z stays held.
    """

    chain, index = _failed_then_out_of_window(tmp_path, monkeypatch)
    _Pass(chain, _at(PHASE_A, 0))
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
    ``--attest``, and writes nothing.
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
    held_literals = {
        literal
        for row in held.evidence["blocked_candidates"]
        for literal in (row["reason"], row["state_evidence"].get("decision"))
    }
    assert held_literals == {EXACT_MISSING, None}
    assert not held_literals & set(REENTRY_DECISIONS)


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
    In the loop the re-dispatch makes every pass ``progress`` (3 submitted), so the verdict is
    ``no_progress_circuit_open`` for 12Z, ``blocked:state_snapshot_index_exact_checkpoint_missing``.
    In the steady state it is ``submission_stalled`` for both held cycles.  No tracker entry carries
    ``operator_action_required``.  ``list-operator-actions``'s per-pass extractor finds a row only in
    the window (00Z ``permanent_failure``).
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
    assert actions == []
    if phase == "loop":
        assert (status, receipt["verdict"], shapes, opened) == (
            1,
            "no_progress_circuit_open",
            {"progress"},
            [(HELD_TRACKER_REASON, LOOP_PASSES)],
        )
        assert stderr.splitlines() == [
            f"{PROBE_PREFIX}stuck cycle=gfs_2026052112 reason={HELD_TRACKER_REASON} "
            "subjects=3 passes=6..6 e.g. model_0, model_1, model_2",
            f"{PROBE_PREFIX}verdict=no_progress_circuit_open exit_code=1 {PROBE_UNITS} "
            f"{RUNBOOK}no-progress-circuit-open",
        ]
        return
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


def test_m5_list_operator_actions_lists_the_failed_cycle_only_while_it_is_in_the_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real ``list_operator_actions`` over the newest three passes of each phase.

    In the window it exits 1 and lists the three 00Z ``permanent_failure`` members.  In the loop and
    the steady state it exits 0 and lists nothing, because the held rows carry no ``decision``.  The
    listing only answers for a pass that covered every production source (gfs and IFS), so IFS is
    configured here with no cycles at all; the gfs rows are the single-source ones.  Over the
    one-source passes of the other tests it exits 3 (``scope_narrowed``).
    """

    chain, _index = _chain(tmp_path, monkeypatch, other_source="IFS")
    _Pass(chain, _dt(FIRST_PASS))
    phases = (
        (IN_WINDOW, 4, _guard_rows()),
        (PHASE_A, LOOP_PASSES, sorted(_held("gfs_2026052112") + _emitted_c0_rows())),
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
        (0, [], []),
        (0, [], []),
    ]
