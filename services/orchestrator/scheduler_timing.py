"""Per-pass scheduler timing collector.

Every production scheduler pass of the compute role constructs one
:class:`SchedulerPassTiming` instance at ``run_once`` entry.  The collector
records ``time.monotonic()`` deltas for wall-clock durations and
``time.process_time()`` deltas for CPU accounting, exposes three nested
context managers (``pass_span`` / ``stage_span`` / ``candidate_span``),
serialises a level-gated ``timing:`` block for the pass evidence JSON, and
emits one-line JSON records to stdout on pass / stage boundaries; readers follow whatever
stdout is connected to, for the compute role's unit a file (``StandardOutput=append:``), not the journal.

The callers (``scheduler_runtime``, ``scheduler_execution``,
``chain_forecast_execution``, ``chain_stage_execution``) open the spans and
attribute the measurements; this module owns the collector object shape, the
cycle-stage wraps (:func:`slurm_wait_span`, :func:`cohort_sub_phase_span`),
the union-of-intervals invariants, and the stdout emission contract.
"""

from __future__ import annotations

import json
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, Callable, Iterable, Iterator, Mapping

__all__ = (
    "SCHEDULER_PASS_TIMING_SCHEMA_VERSION",
    "SchedulerPassTiming",
    "StageSpan",
    "cohort_sub_phase_span",
    "current_scheduler_pass_timing",
    "current_stage_span",
    "set_current_scheduler_pass_timing",
    "set_current_stage_span",
    "slurm_wait_span",
)

SCHEDULER_PASS_TIMING_SCHEMA_VERSION = "nhms.scheduler_pass_timing.v1"

# The four cohort sub-phases of the cycle-stage path, measured once per stage
# and written onto each entering basin's candidate record as an equal share.
_CYCLE_STAGE_SUB_PHASES = (
    "build_stage_manifest_ms",
    "submit_sbatch_ms",
    "poll_until_terminal_ms",
    "post_stage_hook_ms",
)

# SUB-3 (#861) concurrency-safe wiring: replace the previous
# ``orchestrator._scheduler_pass_timing`` + ``_scheduler_active_stage_span``
# attribute stash (which raced under ``concurrent_submit_bound > 1`` because
# a single ``ForecastOrchestrator`` instance may be reused by multiple
# ``ThreadPoolExecutor`` workers) with ``contextvars.ContextVar`` slots.
# ``ContextVar`` is per-thread by default under ``ThreadPoolExecutor.map``
# (each worker starts with an empty context), so parallel cohorts cannot
# clobber each other's active span.
_CURRENT_PASS_TIMING: ContextVar["SchedulerPassTiming | None"] = ContextVar(
    "nhms_scheduler_pass_timing", default=None
)
_CURRENT_STAGE_SPAN: ContextVar["StageSpan | None"] = ContextVar(
    "nhms_scheduler_active_stage_span", default=None
)


def current_scheduler_pass_timing() -> "SchedulerPassTiming | None":
    """Return the per-thread active ``SchedulerPassTiming`` collector, if any."""

    return _CURRENT_PASS_TIMING.get()


def current_stage_span() -> "StageSpan | None":
    """Return the per-thread active :class:`StageSpan`, if any."""

    return _CURRENT_STAGE_SPAN.get()


@contextmanager
def set_current_scheduler_pass_timing(
    collector: "SchedulerPassTiming | None",
) -> Iterator[None]:
    """Bind ``collector`` as the active timing collector for the current context.

    Used by ``scheduler_execution.execute_candidate_cohort`` immediately before
    dispatching to ``orchestrator.orchestrate_cycle`` so downstream code inside
    ``chain_forecast_execution._run_cycle_chain`` can reach the per-pass
    collector without a shared-orchestrator attribute stash.
    """

    token = _CURRENT_PASS_TIMING.set(collector)
    try:
        yield
    finally:
        _CURRENT_PASS_TIMING.reset(token)


@contextmanager
def set_current_stage_span(span: "StageSpan | None") -> Iterator[None]:
    """Bind ``span`` as the active stage span for the current context.

    Called from ``chain_forecast_execution._run_cycle_chain_stages`` around each
    per-pipeline-stage iteration so the cycle-stage wraps
    (:func:`slurm_wait_span`, :func:`cohort_sub_phase_span`) inside the
    current worker thread can read the active stage record without a shared
    attribute stash.
    """

    token = _CURRENT_STAGE_SPAN.set(span)
    try:
        yield
    finally:
        _CURRENT_STAGE_SPAN.reset(token)


@contextmanager
def slurm_wait_span(sub_phase: str) -> Iterator[None]:
    """Book the block as Slurm wait of the current stage span.

    Wraps a Slurm-boundary call of the cycle-stage path (the gateway submit,
    the terminal poll): its wall-clock becomes a Slurm-wait interval of the
    stage and is added to the cohort sub-phase ``sub_phase``
    (``submit_sbatch_ms`` / ``poll_until_terminal_ms``).  The interval is
    recorded in ``finally``, so a call that raises still attributes the wall
    it consumed; the block's return value and exception pass through
    untouched.  With no collector or no stage span bound it does nothing.
    """

    collector = current_scheduler_pass_timing()
    span = current_stage_span()
    if collector is None or span is None:
        yield
        return
    start_ns = time.monotonic_ns()
    try:
        yield
    finally:
        end_ns = time.monotonic_ns()
        span.add_slurm_wait_interval(collector._ms_from_pass_entry(start_ns), collector._ms_from_pass_entry(end_ns))
        span.add_sub_phase_ms(sub_phase, (end_ns - start_ns) / 1_000_000.0)


@contextmanager
def cohort_sub_phase_span(sub_phase: str) -> Iterator[None]:
    """Add the block's wall-clock to the cohort sub-phase ``sub_phase`` of the current stage span.

    For the python-side sub-phases of the cycle-stage path
    (``build_stage_manifest_ms``, ``post_stage_hook_ms``): accumulated only,
    never Slurm wait.  Same pass-through and no-op rules as
    :func:`slurm_wait_span`.
    """

    span = current_stage_span()
    if current_scheduler_pass_timing() is None or span is None:
        yield
        return
    start_ns = time.monotonic_ns()
    try:
        yield
    finally:
        span.add_sub_phase_ms(sub_phase, (time.monotonic_ns() - start_ns) / 1_000_000.0)


# ± tolerance for the invariant check on the returned dict.
_INVARIANT_TOLERANCE_MS = 5.0


def _default_now_iso() -> str:
    """Return a UTC ISO-8601 timestamp with a ``Z`` suffix (jq-friendly)."""

    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class StageSpan:
    """Mutable stage-record surface used by callers inside ``stage_span``.

    The core module owns the invariants; SUB-3 (scheduler_execution) and
    SUB-4 (chain_forecast_execution) will call these setters to populate
    the concrete stage counters and the direct-measured Slurm-wait
    intervals.
    """

    __slots__ = (
        "_record",
        "_stage_start_ms",
        "_slurm_wait_intervals",
        "_entering_basins",
        "_sub_phase_ms",
    )

    def __init__(
        self,
        record: dict[str, Any],
        stage_start_ms: float,
        slurm_wait_intervals: list[tuple[float, float]],
    ) -> None:
        self._record = record
        self._stage_start_ms = stage_start_ms
        self._slurm_wait_intervals = slurm_wait_intervals
        self._entering_basins: tuple[tuple[Any, Any, Any], ...] = ()
        self._sub_phase_ms: dict[str, float] = dict.fromkeys(_CYCLE_STAGE_SUB_PHASES, 0.0)

    @property
    def record(self) -> dict[str, Any]:
        return self._record

    @property
    def stage_started_ms_from_pass_entry(self) -> float:
        return self._stage_start_ms

    def set_dispatch_ms(self, value: float) -> None:
        self._record["dispatch_ms"] = float(value)

    def set_basin_count(self, value: int) -> None:
        self._record["basin_count"] = int(value)

    def set_submitted_count(self, value: int) -> None:
        self._record["submitted_count"] = int(value)

    def set_failed_count(self, value: int) -> None:
        self._record["failed_count"] = int(value)

    def set_entering_basins(self, basins: Iterable[Mapping[str, Any]]) -> None:
        """Snapshot the identities of the basins entering the stage.

        One candidate record per identity is written when the span closes at
        level ``candidate``: ``model_id``, ``basin`` (the entry's
        ``basin_id``) and ``source_id`` of each cohort entry.
        """

        self._entering_basins = tuple(
            (basin.get("model_id"), basin.get("basin_id"), basin.get("source_id")) for basin in basins
        )

    def add_sub_phase_ms(self, sub_phase: str, value_ms: float) -> None:
        """Accumulate a cohort sub-phase over the stage (retries inside the stage add up)."""

        self._sub_phase_ms[sub_phase] = self._sub_phase_ms.get(sub_phase, 0.0) + float(value_ms)

    def add_slurm_wait_interval(self, start_ms_from_pass_entry: float, end_ms_from_pass_entry: float) -> None:
        """Record a direct-measured Slurm-wait interval on the pass timeline.

        Interval endpoints are expressed as milliseconds from pass entry
        (see :meth:`SchedulerPassTiming._ms_from_pass_entry`) and are the
        ONLY supported way to attribute Slurm wall-clock: the pass
        collector unions overlapping intervals across all stages at
        finalisation so ``pass.slurm_wait_ms`` stays correct when
        ``concurrent_submit_bound > 1``.  Delta-only accumulators are
        deliberately not exposed — they cannot participate in the
        union-of-intervals computation and would silently leak Slurm
        wall-clock into ``pass.python_time_ms``.
        """

        interval = (float(start_ms_from_pass_entry), float(end_ms_from_pass_entry))
        self._slurm_wait_intervals.append(interval)
        self._record["slurm_wait_ms"] = float(self._record.get("slurm_wait_ms", 0.0)) + max(
            0.0, interval[1] - interval[0]
        )


class SchedulerPassTiming:
    """Per-pass timing collector.

    Construct as the first statement of ``run_once`` (before every side
    effect, per D4) so ``timing.pass`` is always populated even for the
    earliest-exit branches.

    Parameters
    ----------
    pass_id:
        Minted ``scheduler_<cycle>_<hex12>`` string from ``run_once``.
    level:
        One of ``"pass"``, ``"stage"``, ``"candidate"`` (case-insensitive).
        Validation is deferred to ``run_once`` per D4; unknown values are
        preserved verbatim.
    now_iso_fn:
        Callable returning a UTC ISO-8601 timestamp string.  Injected so
        tests can replace the clock without monkeypatching ``datetime``.
    """

    __slots__ = (
        "_pass_id",
        "_level",
        "_now_iso",
        "_pass_start_monotonic_ns",
        "_cpu_start",
        "_pass_started_at",
        "_pass_finished_at",
        "_stages",
        "_candidates",
        "_restart_reconcile",
        "_slurm_wait_intervals",
        "_pass_entered",
    )

    def __init__(
        self,
        pass_id: str,
        level: str,
        now_iso_fn: Callable[[], str] | None = None,
    ) -> None:
        self._pass_id = pass_id
        self._level = level.lower() if isinstance(level, str) else level
        self._now_iso = now_iso_fn or _default_now_iso
        self._pass_start_monotonic_ns = time.monotonic_ns()
        self._cpu_start = time.process_time()
        self._pass_started_at: str | None = None
        self._pass_finished_at: str | None = None
        self._stages: list[dict[str, Any]] = []
        self._candidates: list[dict[str, Any]] = []
        self._restart_reconcile: dict[str, float] = {
            "python_time_ms": 0.0,
            "slurm_wait_ms": 0.0,
            "total_wall_ms": 0.0,
        }
        self._slurm_wait_intervals: list[tuple[float, float]] = []
        self._pass_entered = False

    # -- introspection --------------------------------------------------

    @property
    def pass_id(self) -> str:
        return self._pass_id

    @property
    def level(self) -> str:
        return self._level

    # -- ms-from-pass-entry helpers ------------------------------------

    def _ms_from_pass_entry(self, monotonic_ns: int | None = None) -> float:
        """Milliseconds since pass entry (construction time)."""

        if monotonic_ns is None:
            monotonic_ns = time.monotonic_ns()
        return (monotonic_ns - self._pass_start_monotonic_ns) / 1_000_000.0

    # -- context managers ---------------------------------------------

    @contextmanager
    def pass_span(self) -> Iterator["SchedulerPassTiming"]:
        """Enter/exit the pass boundary; emits ``pass:started``/``pass:finished`` stdout."""

        self._pass_entered = True
        self._pass_started_at = self._now_iso()
        self._emit_stdout(self._boundary_record("pass", "started"))
        try:
            yield self
        finally:
            self._pass_finished_at = self._now_iso()
            self._emit_stdout(self._boundary_record("pass", "finished"))

    @contextmanager
    def stage_span(
        self,
        stage_name: str,
        *,
        source_id: str | None = None,
        cycle_id: str | None = None,
    ) -> Iterator[StageSpan]:
        """Open a stage record.

        Callers should populate the returned :class:`StageSpan` via its
        setters as the stage progresses.  The stage record is committed to
        ``timing.stages`` on ``__exit__``.

        At level ``pass`` no stage record is retained and no stdout is
        emitted (the returned :class:`StageSpan` is still functional so
        callers don't need branching logic).
        """

        stage_start_monotonic_ns = time.monotonic_ns()
        stage_started_ms_from_pass_entry = self._ms_from_pass_entry(stage_start_monotonic_ns)
        record: dict[str, Any] = {
            "schema_version": SCHEDULER_PASS_TIMING_SCHEMA_VERSION,
            "source_id": source_id,
            "cycle_id": cycle_id,
            "stage_name": stage_name,
            "stage_started_ms_from_pass_entry": stage_started_ms_from_pass_entry,
            "stage_finished_ms_from_pass_entry": 0.0,
            "build_candidates_ms": 0.0,
            "dispatch_ms": 0.0,
            "slurm_wait_ms": 0.0,
            "python_time_ms": 0.0,
            "total_wall_ms": 0.0,
            "basin_count": 0,
            "submitted_count": 0,
            "failed_count": 0,
        }
        span = StageSpan(record, stage_started_ms_from_pass_entry, self._slurm_wait_intervals)
        emit = self._level != "pass"
        if emit:
            self._emit_stdout(self._stage_boundary_record("started", stage_name, source_id, cycle_id))
        try:
            yield span
        finally:
            stage_finished_ms_from_pass_entry = self._ms_from_pass_entry()
            total_wall_ms = max(0.0, stage_finished_ms_from_pass_entry - stage_started_ms_from_pass_entry)
            slurm_wait_ms = float(record.get("slurm_wait_ms", 0.0))
            # python_time_ms = total_wall - slurm_wait so the per-stage
            # invariant holds by construction; if callers set explicit
            # build_candidates_ms + dispatch_ms they must satisfy
            # build_candidates_ms + dispatch_ms == python_time_ms (± 5 ms),
            # which SUB-3 wiring is responsible for.
            record["stage_finished_ms_from_pass_entry"] = stage_finished_ms_from_pass_entry
            record["total_wall_ms"] = total_wall_ms
            record["python_time_ms"] = max(0.0, total_wall_ms - slurm_wait_ms)
            if self._level != "pass":
                self._stages.append(record)
            if self._level == "candidate":
                self._append_stage_candidates(
                    span, stage_name, cycle_id, total_wall_ms, stage_finished_ms_from_pass_entry
                )
            if emit:
                self._emit_stdout(self._stage_boundary_record("finished", stage_name, source_id, cycle_id))

    def _append_stage_candidates(
        self,
        span: StageSpan,
        stage_name: str,
        cycle_id: str | None,
        total_wall_ms: float,
        stage_finished_ms_from_pass_entry: float,
    ) -> None:
        """One candidate record per basin that entered the stage, each with an equal share.

        The cycle-stage path submits once per stage for the whole cohort, so the
        cohort sub-phases and the stage wall are divided by the number of
        entering basins.  No entering basin, no record.  Never stdout.
        """

        basins = span._entering_basins
        if not basins:
            return
        count = len(basins)
        shares = {name: value / count for name, value in span._sub_phase_ms.items()}
        for model_id, basin, source_id in basins:
            self._candidates.append(
                {
                    "schema_version": SCHEDULER_PASS_TIMING_SCHEMA_VERSION,
                    "model_id": model_id,
                    "basin": basin,
                    "source_id": source_id,
                    "cycle_id": cycle_id,
                    "stage_name": stage_name,
                    "candidate_started_ms_from_pass_entry": span.stage_started_ms_from_pass_entry,
                    "candidate_finished_ms_from_pass_entry": stage_finished_ms_from_pass_entry,
                    "total_wall_ms": total_wall_ms / count,
                    **shares,
                }
            )

    @contextmanager
    def candidate_span(
        self,
        stage_name: str,
        *,
        model_id: str | None = None,
        basin: str | None = None,
        source_id: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Open a candidate record; no-op below level ``candidate``.

        Never emits stdout (candidate volume would flood the stdout stream).
        """

        if self._level != "candidate":
            # Return a throwaway dict so callers can write to it without
            # branching; it is not retained anywhere.
            yield {}
            return
        candidate_start_ms = self._ms_from_pass_entry()
        record: dict[str, Any] = {
            "schema_version": SCHEDULER_PASS_TIMING_SCHEMA_VERSION,
            "model_id": model_id,
            "basin": basin,
            "source_id": source_id,
            "stage_name": stage_name,
            "candidate_started_ms_from_pass_entry": candidate_start_ms,
            "candidate_finished_ms_from_pass_entry": 0.0,
            "total_wall_ms": 0.0,
        }
        try:
            yield record
        finally:
            candidate_finished_ms = self._ms_from_pass_entry()
            record["candidate_finished_ms_from_pass_entry"] = candidate_finished_ms
            record["total_wall_ms"] = max(0.0, candidate_finished_ms - candidate_start_ms)
            self._candidates.append(record)

    # -- per-basin / per-cohort sub-phase attribution ----------------

    def attribute_per_basin_fields(
        self,
        *,
        basin: str,
        source_id: str,
        fields: dict[str, float],
        cycle_id: str | None = None,
    ) -> None:
        """Fan per-basin / per-cohort sub-phase ``*_ms`` fields onto every
        already-recorded candidate record matching ``(basin, source_id)``.

        Used by SUB-4 (``scheduler_execution.execute_candidate_cohort``) to
        push the five per-basin measurements (``output_uri_lookup_ms``,
        ``basin_manifest_build_ms``, ``slurm_env_check_ms``,
        ``secret_manifest_scan_ms``, ``resource_profile_check_ms``) plus the
        two per-cohort equal-share measurements (``stage_raw_input_ms``,
        ``orchestrator_dispatch_ms``) onto every candidate record whose
        ``(basin, source_id)`` matches this basin — one call per surviving
        basin fans the values to the record of every stage that basin entered,
        written by :meth:`stage_span` when each stage of ``orchestrate_cycle``
        closes.

        With ``cycle_id`` given, only records of that cycle are updated (plus
        records that carry no ``cycle_id``, which the ``candidate_span`` path
        writes): one pass can hold the same ``(basin, source_id)`` in cohorts
        of two cycles (``max_cycles_per_source > 1``), and one cohort's
        fan-out must not overwrite the other's.

        No-op below ``candidate`` level (no candidate records exist).
        Idempotent within a pass (last writer wins; SUB-4 issues exactly
        one call per basin so this is a plain assignment).
        """

        if self._level != "candidate":
            return
        for record in self._candidates:
            if record.get("basin") != basin or record.get("source_id") != source_id:
                continue
            if cycle_id is None or record.get("cycle_id", cycle_id) == cycle_id:
                for key, value in fields.items():
                    record[key] = float(value)

    # -- restart_reconcile pseudo-record ------------------------------

    def record_restart_reconcile(
        self,
        *,
        python_time_ms: float,
        slurm_wait_ms: float,
        span_start_ms_from_pass_entry: float,
        span_end_ms_from_pass_entry: float,
    ) -> None:
        """Record the pass-level ``restart_reconcile`` pseudo-stage.

        SUB-2 wiring calls this after ``_run_restart_reconcile`` completes;
        the interval endpoints feed the pass-level union-of-intervals
        computation so no Slurm wall-clock silently leaks into
        ``python_time_ms``.
        """

        python_time_ms = float(python_time_ms)
        slurm_wait_ms = float(slurm_wait_ms)
        self._restart_reconcile = {
            "python_time_ms": python_time_ms,
            "slurm_wait_ms": slurm_wait_ms,
            "total_wall_ms": python_time_ms + slurm_wait_ms,
        }
        if slurm_wait_ms > 0.0:
            self._slurm_wait_intervals.append(
                (float(span_start_ms_from_pass_entry), float(span_end_ms_from_pass_entry))
            )

    # -- finalisation --------------------------------------------------

    def finalize_evidence(self, status: str) -> dict[str, Any]:
        """Build the level-gated ``timing:`` block.

        Invariants are checked with a ±5 ms tolerance; violations are
        appended as diagnostic ``invariant_violations`` entries rather than
        raised so instrumentation can never crash the scheduler.

        Idempotent w.r.t. ``_pass_finished_at``: callers may invoke
        ``finalize_evidence`` from inside ``pass_span`` (before the
        ``pass_span`` ``finally`` fires) — SUB-2 does exactly this so the
        finalised ``timing:`` block is written to the on-disk evidence
        artifact BEFORE ``pass_span.__exit__``. Backfill the timestamp here
        if the pass_span finally has not yet run so ``pass.pass_finished_at``
        never serialises as ``null``. The ``pass_span`` finally still fires
        later; re-assigning is safe (the second value is close enough that
        no consumer distinguishes them).
        """

        if self._pass_finished_at is None:
            self._pass_finished_at = self._now_iso()
        total_wall_ms = self._ms_from_pass_entry()
        total_cpu_ms = max(0, int((time.process_time() - self._cpu_start) * 1000))
        slurm_wait_ms = _union_ms(self._slurm_wait_intervals)
        # Guard: union may exceed total_wall_ms if a caller mis-reports
        # intervals; clamp so python_time_ms cannot go negative.
        slurm_wait_ms = min(slurm_wait_ms, total_wall_ms)
        python_time_ms = max(0.0, total_wall_ms - slurm_wait_ms)

        pass_block: dict[str, Any] = {
            "schema_version": SCHEDULER_PASS_TIMING_SCHEMA_VERSION,
            "pass_id": self._pass_id,
            "pass_started_at": self._pass_started_at,
            "pass_finished_at": self._pass_finished_at,
            "status": status,
            "total_wall_ms": total_wall_ms,
            "total_cpu_ms": total_cpu_ms,
            "python_time_ms": python_time_ms,
            "slurm_wait_ms": slurm_wait_ms,
        }

        stages_out = list(self._stages) if self._level != "pass" else []
        candidates_out = list(self._candidates) if self._level == "candidate" else []
        restart_reconcile_out: dict[str, float] = (
            dict(self._restart_reconcile) if self._level != "pass" else {}
        )

        block: dict[str, Any] = {
            "schema_version": SCHEDULER_PASS_TIMING_SCHEMA_VERSION,
            "pass": pass_block,
            "stages": stages_out,
            "candidates": candidates_out,
            "restart_reconcile": restart_reconcile_out,
        }

        violations = self._check_invariants(
            pass_block=pass_block,
            stages=stages_out,
            restart_reconcile=restart_reconcile_out,
        )
        if violations:
            block["invariant_violations"] = violations
        return block

    # -- invariant checks ---------------------------------------------

    def _check_invariants(
        self,
        *,
        pass_block: dict[str, Any],
        stages: list[dict[str, Any]],
        restart_reconcile: dict[str, float],
    ) -> list[dict[str, Any]]:
        violations: list[dict[str, Any]] = []
        pass_total = float(pass_block["total_wall_ms"])
        pass_python = float(pass_block["python_time_ms"])
        pass_slurm = float(pass_block["slurm_wait_ms"])
        pass_delta = abs((pass_python + pass_slurm) - pass_total)
        if pass_delta > _INVARIANT_TOLERANCE_MS:
            violations.append(
                {
                    "scope": "pass",
                    "reason": "sum_mismatch",
                    "delta_ms": pass_delta,
                    "total_wall_ms": pass_total,
                    "python_time_ms": pass_python,
                    "slurm_wait_ms": pass_slurm,
                }
            )
        for stage in stages:
            stage_total = float(stage.get("total_wall_ms", 0.0))
            stage_python = float(stage.get("python_time_ms", 0.0))
            stage_slurm = float(stage.get("slurm_wait_ms", 0.0))
            delta = abs((stage_python + stage_slurm) - stage_total)
            if delta > _INVARIANT_TOLERANCE_MS:
                violations.append(
                    {
                        "scope": "stage",
                        "reason": "sum_mismatch",
                        "stage_name": stage.get("stage_name"),
                        "source_id": stage.get("source_id"),
                        "cycle_id": stage.get("cycle_id"),
                        "delta_ms": delta,
                        "total_wall_ms": stage_total,
                        "python_time_ms": stage_python,
                        "slurm_wait_ms": stage_slurm,
                    }
                )
        # Union-of-intervals invariant for the pass slurm_wait_ms.  We
        # compute the expected union from the collected intervals against
        # the pass slurm_wait_ms value already stored on the pass block.
        # This is redundant with construction, but guards against future
        # code paths that override slurm_wait_ms.
        union = _union_ms(self._slurm_wait_intervals)
        # Match the clamp applied at construction so the invariant does
        # not falsely trip when a caller over-reports intervals; the clamp
        # itself is captured as the "sum_mismatch" violation above.
        union = min(union, pass_total)
        union_delta = abs(union - pass_slurm)
        if union_delta > _INVARIANT_TOLERANCE_MS:
            violations.append(
                {
                    "scope": "pass_union",
                    "reason": "union_mismatch",
                    "delta_ms": union_delta,
                    "union_ms": union,
                    "pass_slurm_wait_ms": pass_slurm,
                }
            )
        # Sanity: restart_reconcile total should equal python + slurm.
        rr_python = float(restart_reconcile.get("python_time_ms", 0.0))
        rr_slurm = float(restart_reconcile.get("slurm_wait_ms", 0.0))
        rr_total = float(restart_reconcile.get("total_wall_ms", 0.0))
        if restart_reconcile and abs((rr_python + rr_slurm) - rr_total) > _INVARIANT_TOLERANCE_MS:
            violations.append(
                {
                    "scope": "restart_reconcile",
                    "reason": "sum_mismatch",
                    "delta_ms": abs((rr_python + rr_slurm) - rr_total),
                    "total_wall_ms": rr_total,
                    "python_time_ms": rr_python,
                    "slurm_wait_ms": rr_slurm,
                }
            )
        return violations

    # -- stdout emission ----------------------------------------------

    def _boundary_record(self, layer: str, phase: str) -> dict[str, Any]:
        return {
            "schema_version": SCHEDULER_PASS_TIMING_SCHEMA_VERSION,
            "ts": self._now_iso(),
            "pass_id": self._pass_id,
            "level": self._level,
            "phase": f"{layer}:{phase}",
        }

    def _stage_boundary_record(
        self,
        phase: str,
        stage_name: str,
        source_id: str | None,
        cycle_id: str | None,
    ) -> dict[str, Any]:
        record = self._boundary_record("stage", phase)
        record["stage_name"] = stage_name
        if source_id is not None:
            record["source_id"] = source_id
        if cycle_id is not None:
            record["cycle_id"] = cycle_id
        return record

    def _emit_stdout(self, record: dict[str, Any]) -> None:
        """Write one JSON line to stdout, flushed immediately.

        Readers follow whatever stdout is connected to, line by line; the
        record MUST be a single line ending in ``\\n`` with no embedded
        newlines inside the JSON body.
        """

        # ``print`` appends exactly one ``\n`` and ``json.dumps`` without
        # ``indent`` never introduces embedded newlines.  ``flush=True`` is required: the compute
        # role's unit sends stdout to a file (``StandardOutput=append:``), block-buffered without it.
        print(json.dumps(record, ensure_ascii=False), flush=True, file=sys.stdout)


# -- helpers ------------------------------------------------------------


def _union_ms(intervals: list[tuple[float, float]]) -> float:
    """Sum lengths of the union of overlapping half-open intervals.

    Each interval is ``(start_ms_from_pass_entry, end_ms_from_pass_entry)``.
    Overlapping intervals collapse into their union so concurrent stage
    dispatch (``concurrent_submit_bound > 1``) doesn't inflate
    ``pass.slurm_wait_ms``.  When intervals are strictly non-overlapping
    the result equals the naive sum.
    """

    if not intervals:
        return 0.0
    # Normalise: drop degenerate or reversed intervals; clamp lower bound
    # so a single mis-reported endpoint can't push totals negative.
    cleaned: list[tuple[float, float]] = []
    for start, end in intervals:
        start_f = float(start)
        end_f = float(end)
        if end_f <= start_f:
            continue
        cleaned.append((start_f, end_f))
    if not cleaned:
        return 0.0
    cleaned.sort()
    total = 0.0
    current_start, current_end = cleaned[0]
    for start, end in cleaned[1:]:
        if start <= current_end:
            if end > current_end:
                current_end = end
        else:
            total += current_end - current_start
            current_start, current_end = start, end
    total += current_end - current_start
    return total


def _now(config: Any) -> datetime:
    return config.now or datetime.now(UTC)


def _sleep(seconds: float) -> None:
    import time

    time.sleep(seconds)
