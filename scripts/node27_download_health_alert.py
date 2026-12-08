#!/usr/bin/env python3
"""node-27 raw download health alert (issue #3534).

On 2026-12-06 ``nhms-node27-download@IFS.service`` sat in ``activating`` for
5 h 45 min on a connection that no longer delivered data, and nothing alerted:
the download unit is a oneshot without a bounded timeout and without
``OnFailure=``, ``activating`` is not ``failed``, and the other node-27 lanes
look at other things. This probe watches the download layer from outside, one
short read-only pass per timer tick, per source (GFS, IFS), and the autopipe
unit on every pass (#3557):

- **(A) run too long** -- ``systemctl --user show`` of
  ``nhms-node27-download@<SRC>.service``. A unit in a running state
  (``activating`` / ``active`` / ``deactivating`` / ``reloading``) whose
  current run began at least the run maximum ago (default 90 min) is the
  breach ``run_too_long:<SRC>``, whatever the cause. The run began at
  ``InactiveExitTimestampMonotonic`` (microseconds on the monotonic clock; a
  oneshot never gets an ``ActiveEnterTimestamp``). ``inactive`` and
  ``failed`` pass: a failing download is the runner's ordinary retry path.
- **(B) cycle incomplete** -- the newest allowed cycle whose deadline (cycle
  time + per-source hours, default GFS 10 / IFS 12) has passed, and every older
  allowed cycle of the runner's continuity window for that source, must be
  ``ready`` by the scheduler's raw-manifest readiness rule, called with the
  arguments the runner passes. Each other status is the breach
  ``cycle_incomplete:<SRC>:<YYYYMMDDHH>``, an unreadable root included.
- **autopipe run too long** -- the run rule of (A) for the one unit
  ``AUTOPIPE_UNIT``, whatever ``NHMS_DOWNLOAD_HEALTH_SOURCES`` says, with its
  own maximum (default 180 min, twice the longest healthy tick measured): the
  breach ``run_too_long:autopipe``. That oneshot has no bounded timeout and no
  ``OnFailure=`` either, so a hung tick would otherwise freeze publish, coverage
  and MVT without a word. Its line comes after the sources' (first when it is
  the one in trouble), and its key is named first in every ``VERDICT`` list so
  the cap on named keys never hides it.
- **cannot see** -- ``systemctl`` failing, timing out or answering something
  unusable, the unit not loaded, the readiness call raising, the configuration,
  the download env file or the state file unusable, the lock held beyond the bound: exit 2,
  ``VERDICT: ERROR code=<CODE>``, state file untouched. A probe that cannot
  see never reads as OK, and exit 2 mails on every tick while it lasts. The
  same holds for the autopipe unit: ``code=SYSTEMCTL unit=<that unit>``.

Exit 0 = nothing due (no breach, or every breach alerted within the re-alert
interval, default 6 h); exit 1 = at least one due breach; exit 2 = cannot see.
The unit carries ``OnFailure=nhms-node27-unit-failure-alert@%n.service`` and
keeps stdout on the journal, so the report below is the mail body: at most 24
lines, the ``VERDICT`` block last.

The download env file also holds the download role's writer DSN (the
DATABASE_URL line), so it is never handed to the process: the unit has no
``EnvironmentFile=`` for it and this script reads it as text, keeps only the
assignments of the keys in ``DOWNLOAD_ENV_KEYS``, and puts none of them into
``os.environ``. A wanted key in any shape other than ``KEY=value`` in column
one with a plain value is refused naming the key, never the value.

Read-only: ``show`` is the only systemctl verb used, nothing is written under
the object-store root, no database is opened, and no mail is sent from here.

Injection seams: ``main(argv, now=..., monotonic=..., systemctl=...,
readiness=..., env=...)``.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import re
import stat
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_ALERT = 1
EXIT_ERROR = 2

STATE_SCHEMA_VERSION = 1
MAX_REPORT_LINES = 24
# Keys named per VERDICT list; the rest is one ``+<n>`` item (a mail line holds
# at most 998 characters; the state file keeps every key).
MAX_VERDICT_KEYS = 8
SYSTEMCTL_TIMEOUT_SECONDS = 30.0

SUPPORTED_SOURCES = ("GFS", "IFS")
DEFAULT_SOURCES = "GFS,IFS"
DEFAULT_RUN_MAX_MINUTES = 90.0
# #3557: twice the longest healthy autopipe tick measured on node-27 (5394 s,
# 2789 ticks over 25 days, all rc=0); see the runbook.
DEFAULT_AUTOPIPE_RUN_MAX_MINUTES = 180.0
DEFAULT_DEADLINE_HOURS = {"GFS": 10.0, "IFS": 12.0}
DEFAULT_REALERT_HOURS = 6.0
DEFAULT_STATE_PATH = "/home/nwm/node27-download-health-alert/state.json"
DEFAULT_DOWNLOAD_ENV_FILE = "/home/nwm/NWM/infra/env/node27-download.env"
DEFAULT_SYSTEMCTL = "/usr/bin/systemctl"
MAX_DEADLINE_HOURS = 72.0
MAX_RUN_MAX_MINUTES = 4320.0  # 72 h, the bound the deadlines have
# A pass that finds the lock held by a pass whose stamp is older than this is
# an error: above the unit's TimeoutStartSec=120 plus the timeout of the unit
# for killing it, with margin.
LOCK_HELD_MAX_SECONDS = 600

ENV_SOURCES = "NHMS_DOWNLOAD_HEALTH_SOURCES"
ENV_RUN_MAX = "NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES"
ENV_AUTOPIPE_RUN_MAX = "NHMS_DOWNLOAD_HEALTH_AUTOPIPE_RUN_MAX_MINUTES"
ENV_DEADLINE = "NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS"
ENV_REALERT = "NHMS_DOWNLOAD_HEALTH_REALERT_HOURS"
ENV_STATE_PATH = "NHMS_DOWNLOAD_HEALTH_STATE_PATH"
ENV_DOWNLOAD_ENV_FILE = "NHMS_DOWNLOAD_HEALTH_DOWNLOAD_ENV_FILE"
ENV_SYSTEMCTL = "NHMS_DOWNLOAD_HEALTH_SYSTEMCTL"

# The keys taken from the download env file, with the runner's own names.
KEY_ROOT = "OBJECT_STORE_ROOT"
KEY_PREFIX = "OBJECT_STORE_PREFIX"
KEY_HOURS = "NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC"
KEY_DELAY = "NODE27_DOWNLOAD_CYCLE_DELAY_HOURS"
# The runner's continuity window: an explicit begin, else the lookback.
KEY_WINDOW_BEGIN = "NODE27_DOWNLOAD_CONTINUITY_START_TIME"
KEY_LOOKBACK = "NODE27_DOWNLOAD_CONTINUITY_LOOKBACK_DAYS"
DOWNLOAD_ENV_KEYS = (
    KEY_ROOT,
    KEY_PREFIX,
    KEY_HOURS,
    KEY_DELAY,
    *(f"{KEY_DELAY}_{source}" for source in SUPPORTED_SOURCES),
    KEY_WINDOW_BEGIN,
    KEY_LOOKBACK,
)
# The runner's default delay and its accepted range.
DEFAULT_DELAY_HOURS = 8.0
MAX_DELAY_HOURS = 72.0
# The runner's default lookback and its accepted range (0 < days <= 90).
DEFAULT_LOOKBACK_DAYS = 14.0
MAX_LOOKBACK_DAYS = 90.0

UNIT_TEMPLATE = "nhms-node27-download@{source}.service"
# The one unit watched besides the download units; no knob names it.
AUTOPIPE_UNIT = "nhms-node27-autopipe.service"
AUTOPIPE_NAME = "autopipe"  # the report's ``unit=`` label and the breach key's suffix
AUTOPIPE_BREACH = f"run_too_long:{AUTOPIPE_NAME}"
SHOW_PROPERTIES = ("LoadState", "ActiveState", "SubState", "InactiveExitTimestampMonotonic")
NOT_RUNNING_STATES = frozenset({"inactive", "failed"})
RUNNING_STATES = frozenset({"activating", "active", "deactivating", "reloading"})

CODE_CONFIG = "CONFIG"
CODE_DOWNLOAD_ENV = "DOWNLOAD_ENV"
CODE_STATE = "STATE"
CODE_SYSTEMCTL = "SYSTEMCTL"
CODE_READINESS = "READINESS"

RUNBOOK_REFERENCE = "docs/runbooks/production-ops/download-health-alert.md"
REPORT_PREFIX = "download-health:"

_VALUE_SHAPE = re.compile(r"[A-Za-z0-9_./:,@%+\-]*")
_TOKEN_UNSAFE = re.compile(r"[^A-Za-z0-9_.:,@%+\-/]")


class ProbeError(Exception):
    """Exit 2. ``code`` is the stable cause; ``fields`` are printable tokens only."""

    def __init__(self, code: str, **fields: str) -> None:
        super().__init__(code)
        self.code = code
        self.fields = fields

    def verdict_line(self) -> str:
        parts = " ".join(f"{name}={value}" for name, value in self.fields.items())
        return f"VERDICT: ERROR code={self.code} {parts}".rstrip()


class SystemctlUnavailable(Exception):
    """``systemctl show`` gave no answer. ``reason`` is a token built here, never output."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


Systemctl = Callable[[str, Sequence[str]], Mapping[str, str]]
Readiness = Callable[..., Mapping[str, Any]]


def _token(value: object) -> str:
    text = _TOKEN_UNSAFE.sub("?", str(value))
    return text or "-"


def _number(value: float) -> str:
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


# ---------------------------------------------------------------------------
# Configuration: the knobs (process environment).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SourcePlan:
    source: str
    run_max_minutes: float
    deadline_hours: float


@dataclass(frozen=True)
class Config:
    sources: tuple[SourcePlan, ...]
    realert: timedelta
    state_path: Path
    download_env_file: Path
    systemctl: str
    autopipe_run_max_minutes: float

    @property
    def lock_path(self) -> Path:
        return self.state_path.with_name(self.state_path.name + ".lock")


def _knob_number(
    env: Mapping[str, str], key: str, default: float, *, low: float, low_open: bool, high: float | None
) -> float:
    raw = env.get(key)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ProbeError(CODE_CONFIG, key=key, reason="not_a_number") from None
    if not math.isfinite(value):
        raise ProbeError(CODE_CONFIG, key=key, reason="not_finite")
    if value < low or (low_open and value == low) or (high is not None and value > high):
        raise ProbeError(CODE_CONFIG, key=key, reason="out_of_range")
    return value


def _knob_path(env: Mapping[str, str], key: str, default: str) -> Path:
    raw = env.get(key, default)
    if not raw or not os.path.isabs(raw):
        raise ProbeError(CODE_CONFIG, key=key, reason="not_an_absolute_path")
    return Path(raw)


def _knob_sources(env: Mapping[str, str]) -> tuple[str, ...]:
    raw = env.get(ENV_SOURCES, DEFAULT_SOURCES)
    names: list[str] = []
    for item in raw.split(","):
        name = item.strip()
        if name not in SUPPORTED_SOURCES:
            raise ProbeError(CODE_CONFIG, key=ENV_SOURCES, reason="unknown_or_empty_source")
        if name not in names:
            names.append(name)
    return tuple(names)


def config_from_env(env: Mapping[str, str]) -> Config:
    """Every knob is validated before anything is observed; an empty value is an error."""

    sources = _knob_sources(env)
    shared_max = _knob_number(
        env, ENV_RUN_MAX, DEFAULT_RUN_MAX_MINUTES, low=0.0, low_open=False, high=MAX_RUN_MAX_MINUTES
    )
    plans = []
    for source in SUPPORTED_SOURCES:
        run_max = _knob_number(
            env, f"{ENV_RUN_MAX}_{source}", shared_max, low=0.0, low_open=False, high=MAX_RUN_MAX_MINUTES
        )
        deadline = _knob_number(
            env,
            f"{ENV_DEADLINE}_{source}",
            DEFAULT_DEADLINE_HOURS[source],
            low=0.0,
            low_open=True,
            high=MAX_DEADLINE_HOURS,
        )
        if source in sources:
            plans.append(SourcePlan(source=source, run_max_minutes=run_max, deadline_hours=deadline))
    plans.sort(key=lambda plan: sources.index(plan.source))
    autopipe_max = _knob_number(
        env, ENV_AUTOPIPE_RUN_MAX, DEFAULT_AUTOPIPE_RUN_MAX_MINUTES, low=0.0, low_open=False, high=MAX_RUN_MAX_MINUTES
    )
    realert_hours = _knob_number(env, ENV_REALERT, DEFAULT_REALERT_HOURS, low=0.0, low_open=True, high=None)
    try:
        realert = timedelta(hours=realert_hours)
    except OverflowError:
        raise ProbeError(CODE_CONFIG, key=ENV_REALERT, reason="out_of_range") from None
    return Config(
        sources=tuple(plans),
        realert=realert,
        state_path=_knob_path(env, ENV_STATE_PATH, DEFAULT_STATE_PATH),
        download_env_file=_knob_path(env, ENV_DOWNLOAD_ENV_FILE, DEFAULT_DOWNLOAD_ENV_FILE),
        systemctl=str(_knob_path(env, ENV_SYSTEMCTL, DEFAULT_SYSTEMCTL)),
        autopipe_run_max_minutes=autopipe_max,
    )


# ---------------------------------------------------------------------------
# The download env file, read as text (never loaded into the environment).
# ---------------------------------------------------------------------------


def _mention_pattern(key: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])")


_MENTIONS = tuple((key, _mention_pattern(key)) for key in DOWNLOAD_ENV_KEYS)


def parse_download_env(text: str) -> dict[str, str]:
    """Return the wanted keys' values; any other shape of a wanted key is refused.

    Lines split on ``\\n`` only, so a carriage return stays in the line and
    fails the value shape. A line that mentions no wanted key -- as a whole
    identifier -- is skipped without being stored, as is a ``#`` comment.
    """

    values: dict[str, str] = {}
    for number, line in enumerate(text.split("\n"), 1):
        if line.lstrip().startswith("#"):
            continue
        mentioned = [(key, match.span()[0]) for key, pattern in _MENTIONS for match in pattern.finditer(line)]
        if not mentioned:
            continue
        key, position = min(mentioned, key=lambda item: item[1])
        head = f"{key}="
        if position != 0 or len(mentioned) != 1 or not line.startswith(head):
            raise ProbeError(CODE_DOWNLOAD_ENV, key=key, line=str(number), reason="not_a_plain_assignment")
        if not _VALUE_SHAPE.fullmatch(line[len(head) :]):
            raise ProbeError(CODE_DOWNLOAD_ENV, key=key, line=str(number), reason="value_shape")
        if key in values:
            raise ProbeError(CODE_DOWNLOAD_ENV, key=key, line=str(number), reason="assigned_twice")
        values[key] = line[len(head) :]
    return values


def read_download_env(path: Path) -> dict[str, str]:
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as handle:
            text = handle.read()
    except OSError as error:
        raise ProbeError(
            CODE_DOWNLOAD_ENV, path=_token(path), reason=_token(type(error).__name__)
        ) from None
    return parse_download_env(text)


def allowed_cycle_hours(raw: str) -> tuple[int, ...]:
    """The runner's rule: comma-separated integers, de-duplicated, sorted, 0..23."""

    if not raw.strip():
        raise ValueError("empty")
    hours = tuple(sorted({int(item.strip()) for item in raw.split(",") if item.strip()}))
    if not hours or any(hour < 0 or hour > 23 for hour in hours):
        raise ValueError("out of range")
    return hours


def delay_key(values: Mapping[str, str], source: str) -> str:
    """The key the runner reads for this source: the per-source key when non-empty."""

    key = f"{KEY_DELAY}_{source}"
    return key if (values.get(key) or "").strip() else KEY_DELAY


def cycle_delay_hours(values: Mapping[str, str], source: str) -> float:
    """The runner's rule: the per-source key, else the shared key, else 8; 0..72."""

    raw = (values.get(delay_key(values, source)) or "").strip()
    if not raw:
        return DEFAULT_DELAY_HOURS
    hours = float(raw)
    if not math.isfinite(hours) or hours < 0 or hours > MAX_DELAY_HOURS:
        raise ValueError("out of range")
    return hours


def continuity_window_begin(raw: str) -> datetime:
    """The runner's parse of an explicit window begin; not aligned, not bounded."""

    try:
        from packages.common.contracts.time_normalization import parse_cycle_time
    except Exception as error:  # noqa: BLE001 - a parser that cannot be loaded is a configuration error
        raise ProbeError(CODE_CONFIG, key=KEY_WINDOW_BEGIN, reason=f"parser:{_token(type(error).__name__)}") from None
    try:
        return parse_cycle_time(raw).astimezone(UTC)
    except (ValueError, OverflowError):
        raise ProbeError(CODE_CONFIG, key=KEY_WINDOW_BEGIN, reason="not_a_cycle_time") from None


def continuity_lookback(raw: str) -> timedelta:
    """The runner's rule: empty = 14 days, else a number with 0 < days <= 90."""

    if not raw:
        return timedelta(days=DEFAULT_LOOKBACK_DAYS)
    try:
        days = float(raw)
    except ValueError:
        raise ProbeError(CODE_CONFIG, key=KEY_LOOKBACK, reason="not_days_in_0_90") from None
    if not math.isfinite(days) or days <= 0 or days > MAX_LOOKBACK_DAYS:
        raise ProbeError(CODE_CONFIG, key=KEY_LOOKBACK, reason="not_days_in_0_90")
    return timedelta(days=days)


@dataclass(frozen=True)
class DownloadSettings:
    object_store_root: Path
    object_store_prefix: str
    hours: tuple[int, ...]
    delay_hours: Mapping[str, float]  # per source of the configuration
    window_begin: datetime | None  # the explicit begin, else None
    lookback: timedelta | None  # read only without an explicit begin


def download_settings(values: Mapping[str, str], config: Config) -> DownloadSettings:
    for key in (KEY_ROOT, KEY_HOURS):
        if not values.get(key):
            raise ProbeError(CODE_DOWNLOAD_ENV, key=key, reason="missing_or_empty")
    try:
        hours = allowed_cycle_hours(values[KEY_HOURS])
    except ValueError:
        raise ProbeError(CODE_CONFIG, key=KEY_HOURS, reason="not_utc_hours") from None
    delays: dict[str, float] = {}
    for plan in config.sources:
        try:
            delay = cycle_delay_hours(values, plan.source)
        except ValueError:
            raise ProbeError(
                CODE_CONFIG, source=plan.source, key=delay_key(values, plan.source), reason="not_hours_in_0_72"
            ) from None
        if plan.deadline_hours <= delay:
            raise ProbeError(
                CODE_CONFIG,
                source=plan.source,
                key=f"{ENV_DEADLINE}_{plan.source}",
                reason="deadline_not_after_delay",
                deadline_hours=_number(plan.deadline_hours),
                delay_hours=_number(delay),
            )
        delays[plan.source] = delay
    # The runner reads the lookback only without an explicit begin.
    raw_begin = values.get(KEY_WINDOW_BEGIN, "")
    explicit_begin = continuity_window_begin(raw_begin) if raw_begin else None
    lookback = continuity_lookback(values.get(KEY_LOOKBACK, "")) if explicit_begin is None else None
    return DownloadSettings(
        object_store_root=Path(values[KEY_ROOT]),
        object_store_prefix=values.get(KEY_PREFIX, ""),
        hours=hours,
        delay_hours=delays,
        window_begin=explicit_begin,
        lookback=lookback,
    )


# ---------------------------------------------------------------------------
# (A) run too long.
# ---------------------------------------------------------------------------


def default_systemctl(unit: str, properties: Sequence[str], *, binary: str = DEFAULT_SYSTEMCTL) -> dict[str, str]:
    """``systemctl --user show <unit> -p <properties>``: argument list, no shell, bounded."""

    try:
        completed = subprocess.run(
            [binary, "--user", "show", unit, "-p", ",".join(properties)],
            capture_output=True,
            text=True,
            check=False,
            timeout=SYSTEMCTL_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise SystemctlUnavailable("timeout") from None
    except UnicodeDecodeError:
        raise SystemctlUnavailable("undecodable_output") from None
    except (OSError, subprocess.SubprocessError) as error:
        raise SystemctlUnavailable(type(error).__name__) from None
    if completed.returncode != 0:
        raise SystemctlUnavailable(f"exit_{completed.returncode}")
    answer: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        name, separator, value = line.partition("=")
        if separator and name in properties:
            answer[name] = value.strip()
    return answer


@dataclass
class Check:
    source: str  # the source, or AUTOPIPE_NAME; also the check's group in the report
    kind: str  # "run", "cycle" or "backlog"
    detail: list[str] = field(default_factory=list)
    breach: str | None = None
    error: ProbeError | None = None
    backlog_breaches: list[str] = field(default_factory=list)  # "backlog" only, oldest first
    label: str = "source"  # "unit" for the autopipe check

    @property
    def breaches(self) -> list[str]:
        return ([self.breach] if self.breach else []) + self.backlog_breaches

    def line(self) -> str:
        result = "ERROR" if self.error is not None else ("BREACH" if self.breaches else "ok")
        parts = [REPORT_PREFIX, f"{self.label}={self.source}", f"check={self.kind}", *self.detail, f"result={result}"]
        return " ".join(parts)


def check_run(plan: SourcePlan, systemctl: Systemctl, monotonic: Callable[[], float]) -> Check:
    unit = UNIT_TEMPLATE.format(source=plan.source)
    check = Check(source=plan.source, kind="run")
    return _check_unit_run(check, unit, f"run_too_long:{plan.source}", plan.run_max_minutes, systemctl, monotonic)


def check_autopipe_run(run_max_minutes: float, systemctl: Systemctl, monotonic: Callable[[], float]) -> Check:
    check = Check(source=AUTOPIPE_NAME, kind="run", label="unit")
    return _check_unit_run(check, AUTOPIPE_UNIT, AUTOPIPE_BREACH, run_max_minutes, systemctl, monotonic)


def _check_unit_run(
    check: Check,
    unit: str,
    breach: str,
    run_max_minutes: float,
    systemctl: Systemctl,
    monotonic: Callable[[], float],
) -> Check:
    """The run rule, one ``show`` of ``unit``: running for at least the maximum is ``breach``."""

    def cannot_see(reason: str) -> Check:
        check.detail.append(f"reason={reason}")
        check.error = ProbeError(CODE_SYSTEMCTL, unit=unit, reason=reason)
        return check

    try:
        answer = systemctl(unit, SHOW_PROPERTIES)
    except SystemctlUnavailable as error:
        return cannot_see(_token(error.reason))
    # The clock is read after the answer, so a run that began during the query
    # cannot come out as a negative run time.
    mono_now_us = round(monotonic() * 1_000_000)
    missing = [name for name in SHOW_PROPERTIES if name not in answer]
    if missing:
        return cannot_see(f"property_missing:{missing[0]}")
    load_state = answer["LoadState"]
    active_state = answer["ActiveState"]
    if load_state != "loaded":
        return cannot_see(f"load_state:{_token(load_state)}")
    check.detail.append(f"state={_token(active_state)}")
    if active_state in NOT_RUNNING_STATES:
        return check
    if active_state not in RUNNING_STATES:
        return cannot_see("unknown_active_state")
    raw_began = answer["InactiveExitTimestampMonotonic"]
    if not (raw_began.isascii() and raw_began.isdigit()) or int(raw_began) == 0:
        return cannot_see("run_begin_unknown")
    run_us = mono_now_us - int(raw_began)
    if run_us < 0:
        return cannot_see("run_begin_in_future")
    # The run maximum is at most MAX_RUN_MAX_MINUTES (config_from_env), so this
    # microsecond product is finite and cannot overflow.
    max_us = round(run_max_minutes * 60 * 1_000_000)
    check.detail.append(f"run_minutes={_number(run_us / 60_000_000)}")
    check.detail.append(f"max_minutes={_number(run_max_minutes)}")
    if run_us >= max_us:
        check.breach = breach
    return check


# ---------------------------------------------------------------------------
# (B) cycle incomplete.
# ---------------------------------------------------------------------------


def due_cycle(now: datetime, hours: Sequence[int], deadline_hours: float) -> datetime:
    """The newest allowed cycle C with C + deadline <= now (the runner's search)."""

    reference = now.astimezone(UTC) - timedelta(hours=deadline_hours)
    day = reference.date()
    for offset in (0, 1):
        candidate_day = day - timedelta(days=offset)
        for hour in sorted(hours, reverse=True):
            candidate = datetime(candidate_day.year, candidate_day.month, candidate_day.day, hour, tzinfo=UTC)
            if candidate <= reference:
                return candidate
    raise AssertionError("an allowed hour of the day before always qualifies")  # pragma: no cover


def default_readiness(**kwargs: Any) -> Mapping[str, Any]:
    from services.orchestrator.source_cycle_raw_manifest import nfs_raw_manifest_readiness

    return nfs_raw_manifest_readiness(**kwargs)


def check_cycle(plan: SourcePlan, settings: DownloadSettings, now: datetime, readiness: Readiness) -> Check:
    cycle = due_cycle(now, settings.hours, plan.deadline_hours)
    cycle_id = cycle.strftime("%Y%m%d%H")
    check = Check(source=plan.source, kind="cycle")
    check.detail.extend([f"cycle={cycle_id}", f"deadline_hours={_number(plan.deadline_hours)}"])
    try:
        result = readiness(
            source_id=plan.source,
            cycle_time=cycle,
            object_store_root=settings.object_store_root,
            object_store_prefix=settings.object_store_prefix,
        )
        status = result.get("status")
        reason = result.get("reason")
    except Exception as error:  # noqa: BLE001 - any failure of the readiness call is "cannot see"
        name = _token(type(error).__name__)
        check.detail.append(f"reason={name}")
        check.error = ProbeError(CODE_READINESS, source=plan.source, cycle=cycle_id, reason=name)
        return check
    check.detail.append(f"readiness={_token(status)}")
    if status != "ready":
        check.detail.append(f"reason={_token(reason) if reason is not None else '-'}")
        check.breach = f"cycle_incomplete:{plan.source}:{cycle_id}"
    return check


def allowed_cycles(first: datetime, last: datetime, hours: Sequence[int]) -> list[datetime]:
    """Allowed cycles C with first <= C <= last, oldest first (the runner's iteration)."""

    cycles = []
    day = first.astimezone(UTC).date()
    while day <= last.astimezone(UTC).date():
        for hour in sorted(hours):
            cycle = datetime(day.year, day.month, day.day, hour, tzinfo=UTC)
            if first <= cycle <= last:
                cycles.append(cycle)
        day += timedelta(days=1)
    return cycles


def latest_allowed_cycle(now: datetime, hours: Sequence[int], delay_hours: float) -> datetime:
    """The runner's latest allowed cycle: the newest allowed cycle C with C + delay <= now."""

    return due_cycle(now, hours, delay_hours)


def is_manifest_file(path: Path) -> bool:
    """``Path.is_file``; an OSError it raises (EACCES, ESTALE, EIO) counts as "not a file"."""

    try:
        return path.is_file()
    except OSError:
        return False


def raw_manifest_exists(root: Path, source: str, cycle: datetime) -> bool:
    """The runner's manifest test: ``raw/<dir>/<YYYYMMDDHH>/manifest.json``, dir = S, s, S."""

    cycle_id = cycle.strftime("%Y%m%d%H")
    names = dict.fromkeys((source, source.lower(), source.upper()))
    return any(is_manifest_file(root / "raw" / name / cycle_id / "manifest.json") for name in names)


def window_begin(settings: DownloadSettings, source: str, now: datetime) -> datetime | None:
    """Where the runner's continuity window begins for a pass over ``source`` alone.

    The explicit begin when set; else the oldest allowed cycle with a raw
    manifest file in [latest allowed - lookback, latest allowed]; else None.
    """

    if settings.window_begin is not None:
        return settings.window_begin
    assert settings.lookback is not None  # download_settings reads it without an explicit begin
    latest = latest_allowed_cycle(now, settings.hours, settings.delay_hours[source])
    for cycle in allowed_cycles(latest - settings.lookback, latest, settings.hours):
        if raw_manifest_exists(settings.object_store_root, source, cycle):
            return cycle
    return None


def check_backlog(plan: SourcePlan, settings: DownloadSettings, now: datetime, readiness: Readiness) -> Check | None:
    """Every allowed cycle of the window older than the due cycle; None when there is none."""

    first = window_begin(settings, plan.source, now)
    if first is None:
        return None
    due = due_cycle(now, settings.hours, plan.deadline_hours)
    cycles = [cycle for cycle in allowed_cycles(first, due, settings.hours) if cycle < due]
    if not cycles:
        return None
    check = Check(source=plan.source, kind="backlog", detail=[f"from={cycles[0]:%Y%m%d%H}"])
    not_ready: list[str] = []
    for cycle in cycles:
        cycle_id = cycle.strftime("%Y%m%d%H")
        try:
            result = readiness(
                source_id=plan.source,
                cycle_time=cycle,
                object_store_root=settings.object_store_root,
                object_store_prefix=settings.object_store_prefix,
            )
            status = result.get("status")
        except Exception as error:  # noqa: BLE001 - any failure of the readiness call is "cannot see"
            name = _token(type(error).__name__)
            check.detail.extend([f"cycle={cycle_id}", f"reason={name}"])
            check.error = ProbeError(CODE_READINESS, source=plan.source, cycle=cycle_id, reason=name)
            break
        if status != "ready":
            not_ready.append(cycle_id)
    check.backlog_breaches = [f"cycle_incomplete:{plan.source}:{cycle_id}" for cycle_id in not_ready]
    if check.error is None:
        check.detail.extend([f"cycles={len(cycles)}", f"not_ready={len(not_ready)}"])
        if not_ready:
            check.detail.extend([f"oldest={not_ready[0]}", f"newest={not_ready[-1]}"])
    return check


# ---------------------------------------------------------------------------
# State (JSON, atomic replace, flock beside it) and dedup.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BreachState:
    first_observed_at: datetime
    last_alerted_at: datetime


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_instant(raw: Any) -> datetime:
    if not isinstance(raw, str):
        raise ValueError("not a string")
    parsed = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
    if parsed.tzinfo is None:
        raise ValueError("no timezone")
    return parsed.astimezone(UTC)


def load_state(path: Path) -> dict[str, BreachState]:
    """Missing file = empty state; anything unusable is a STATE error, never rebuilt."""

    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except Exception as error:  # noqa: BLE001 - every read failure is a state error
        raise ProbeError(CODE_STATE, path=_token(path), reason=_token(type(error).__name__)) from None
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict) or payload.get("schema_version") != STATE_SCHEMA_VERSION:
            raise ValueError("schema_version")
        breaches = payload.get("breaches")
        if not isinstance(breaches, dict):
            raise ValueError("breaches")
        state: dict[str, BreachState] = {}
        for key, entry in breaches.items():
            if not isinstance(entry, dict):
                raise ValueError("entry")
            state[str(key)] = BreachState(
                first_observed_at=_parse_instant(entry.get("first_observed_at")),
                last_alerted_at=_parse_instant(entry.get("last_alerted_at")),
            )
        return state
    except Exception as error:  # noqa: BLE001 - every shape problem is a state error
        raise ProbeError(CODE_STATE, path=_token(path), reason=f"unusable:{_token(type(error).__name__)}") from None


def write_state(path: Path, state: Mapping[str, BreachState]) -> None:
    payload = {
        "schema_version": STATE_SCHEMA_VERSION,
        "breaches": {
            key: {"first_observed_at": _iso(entry.first_observed_at), "last_alerted_at": _iso(entry.last_alerted_at)}
            for key, entry in sorted(state.items())
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def acquire_lock(path: Path, now: datetime) -> int | None:
    """Non-blocking flock; ``None`` means another pass holds it, for at most the bound.

    The pass that takes the lock stamps the lock file's mtime with its ``now``.
    A pass that finds the lock held reads that stamp: held for more than
    ``LOCK_HELD_MAX_SECONDS`` is a STATE error (``reason=lock_held``), because a
    holder stuck for good would otherwise silence every later tick. A stamp
    ahead of ``now`` (negative age) is within the bound.
    """

    fd: int | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0), 0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("lock file is not a regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # Epoch seconds on both sides; the mtime is never turned into a datetime.
            held_seconds = now.timestamp() - os.fstat(fd).st_mtime
            os.close(fd)
            fd = None
        else:
            try:
                os.utime(fd, (now.timestamp(), now.timestamp()))
            except Exception:
                locked, fd = fd, None
                release_lock(locked)  # the next pass can take it
                raise
            return fd
    except Exception as error:  # noqa: BLE001 - a lock that cannot be opened or stamped is a state error
        if fd is not None:
            os.close(fd)
        raise ProbeError(CODE_STATE, path=_token(path), reason=f"lock:{_token(type(error).__name__)}") from None
    if held_seconds > LOCK_HELD_MAX_SECONDS:
        raise ProbeError(
            CODE_STATE, path=_token(path), reason="lock_held", held_minutes=str(int(held_seconds // 60))
        )
    return None


def release_lock(fd: int) -> None:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def dedup(
    breaches: Sequence[str], previous: Mapping[str, BreachState], *, now: datetime, realert: timedelta
) -> tuple[dict[str, BreachState], list[str]]:
    """Next state (present breaches only) and the due breaches, in report order."""

    next_state: dict[str, BreachState] = {}
    due: list[str] = []
    for key in breaches:
        prior = previous.get(key)
        # An instant later than now (the clock went backwards) never suppresses.
        if (
            prior is None
            or now - prior.last_alerted_at >= realert
            or prior.last_alerted_at > now
            or prior.first_observed_at > now
        ):
            due.append(key)
            first = min(prior.first_observed_at, now) if prior else now
            next_state[key] = BreachState(first_observed_at=first, last_alerted_at=now)
        else:
            next_state[key] = prior
    return next_state, due


# ---------------------------------------------------------------------------
# Report and CLI.
# ---------------------------------------------------------------------------


def _emit(lines: list[str]) -> None:
    print("\n".join(lines[-MAX_REPORT_LINES:]), flush=True)


def _error_report(error: ProbeError) -> int:
    _emit([error.verdict_line(), f"VERDICT: runbook={RUNBOOK_REFERENCE}"])
    return EXIT_ERROR


def _key_list(keys: Sequence[str]) -> str:
    """The first MAX_VERDICT_KEYS keys, then ``+<n>`` for the keys not named."""

    named = list(keys[:MAX_VERDICT_KEYS])
    if len(keys) > MAX_VERDICT_KEYS:
        named.append(f"+{len(keys) - MAX_VERDICT_KEYS}")
    return ",".join(named)


def _ordered_lines(checks: Sequence[Check]) -> list[str]:
    sources = list(dict.fromkeys(check.source for check in checks))
    troubled = [s for s in sources if any(c.source == s and (c.breaches or c.error) for c in checks)]
    order = troubled + [s for s in sources if s not in troubled]
    return [check.line() for source in order for check in checks if check.source == source]


def build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        description="node-27 raw download health alert (#3534): exit 1 when a raw download unit or the autopipe "
        "unit (#3557) runs too long or a raw cycle of the runner's window (the due one or older) is incomplete, "
        "exit 2 when the probe cannot see; knobs come from the environment "
        "(see infra/env/node27-download-health-alert.example)"
    )


def main(
    argv: list[str] | None = None,
    *,
    now: datetime | None = None,
    monotonic: Callable[[], float] | None = None,
    systemctl: Systemctl | None = None,
    readiness: Readiness | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    if now is not None and now.utcoffset() is None:
        raise ValueError("now must carry a timezone")
    build_parser().parse_args(argv)
    env_map = os.environ if env is None else env
    stamp = (now or datetime.now(UTC)).astimezone(UTC)
    clock = time.monotonic if monotonic is None else monotonic

    try:
        config = config_from_env(env_map)
        settings = download_settings(read_download_env(config.download_env_file), config)
    except ProbeError as error:
        return _error_report(error)

    if systemctl is None:
        binary = config.systemctl

        def systemctl(unit: str, properties: Sequence[str]) -> Mapping[str, str]:
            return default_systemctl(unit, properties, binary=binary)

    probe_readiness = default_readiness if readiness is None else readiness

    try:
        fd = acquire_lock(config.lock_path, stamp)
    except ProbeError as error:
        return _error_report(error)
    if fd is None:
        _emit([f"{REPORT_PREFIX} another pass holds the lock; tick skipped"])
        return EXIT_OK
    try:
        try:
            previous = load_state(config.state_path)
        except ProbeError as error:
            return _error_report(error)

        checks: list[Check] = []
        for plan in config.sources:
            checks.append(check_run(plan, systemctl, clock))
            checks.append(check_cycle(plan, settings, stamp, probe_readiness))
            backlog = check_backlog(plan, settings, stamp, probe_readiness)
            if backlog is not None:
                checks.append(backlog)
        # Whatever sources are configured; its `show` is the pass's last systemctl call.
        checks.append(check_autopipe_run(config.autopipe_run_max_minutes, systemctl, clock))
        lines = _ordered_lines(checks)
        breaches = [key for check in checks for key in check.breaches]
        # The autopipe key is named first in every VERDICT list (breaching=, due=,
        # suppressed=, the error path's breaching=), so the cap never hides it;
        # a stable sort keeps the sources' keys in check order.
        breaches.sort(key=lambda key: key != AUTOPIPE_BREACH)
        errors = [check.error for check in checks if check.error is not None]
        if errors:
            lines.extend(error.verdict_line() for error in errors)
            if breaches:
                lines.append(f"VERDICT: breaching={_key_list(breaches)}")
            lines.append(f"VERDICT: runbook={RUNBOOK_REFERENCE}")
            _emit(lines)
            return EXIT_ERROR

        next_state, due = dedup(breaches, previous, now=stamp, realert=config.realert)
        try:
            write_state(config.state_path, next_state)
        except Exception as error:  # noqa: BLE001 - an unwritable state is a state error
            return _error_report(
                ProbeError(CODE_STATE, path=_token(config.state_path), reason=f"write:{_token(type(error).__name__)}")
            )
    finally:
        release_lock(fd)

    if due:
        lines.append(f"VERDICT: FAIL breaching={_key_list(breaches)} due={_key_list(due)}")
    elif breaches:
        realert_hours = _number(config.realert.total_seconds() / 3600)
        lines.append(f"VERDICT: OK suppressed={_key_list(breaches)} realert_hours={realert_hours}")
    else:
        lines.append("VERDICT: OK")
    lines.append(f"VERDICT: runbook={RUNBOOK_REFERENCE}")
    _emit(lines)
    return EXIT_ALERT if due else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
