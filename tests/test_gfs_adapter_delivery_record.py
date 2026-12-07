"""Each GFS raw file this system downloads is recorded with the backend that delivered it (#3561).

Contract: ``openspec/changes/archive/2026-12-07-record-gfs-delivering-backend``
(design.md rules 1-9, tasks.md 2.1-2.11).
The record is ``raw/gfs/<cycle>/delivery.json``: per ``local_key`` the configured name of the delivering
backend (``s3``, ``gcs``, ``azure``, ``ftpprd``, ``nomads``), the sha256 and the size of the stored bytes. It
is merged across passes, kept when the cycle completes, never part of the manifest or an identity digest,
and a failure to read or write it never changes a download.

Every command is the production order ``build_manifest(cycle)`` then ``download_plan(manifest)`` with the
adapter of ``tests/test_gfs_adapter_resume.py::make_adapter`` (production bundle layout: one file per forecast
hour shared by its variables, f000-f009), a repository whose upsert keeps preserved statuses, a fixed wall
clock and a recording sleeper (nothing sleeps). Backends are scripted per host by ``Backends``; the cdo clip
is patched (``tests.test_gfs_adapter._patch_cdo``), so every cloud mirror stores ``CLIPPED`` for every file
and NOMADS stores ``nomads_bytes(hour)``. No test touches the network.
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
import logging
import re
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from packages.common.object_store import LocalObjectStore, ObjectStoreError
from tests.test_gfs_adapter import _patch_cdo
from tests.test_gfs_adapter_fails_fast import IDENTITY_ENV_KEYS
from tests.test_gfs_adapter_manifest_persistence import RealUpsertRepository
from tests.test_gfs_adapter_resume import (
    CLIPPED,
    CYCLE,
    CYCLE_ISO,
    GRIB_BYTES,
    HOURS,
    MANIFEST_KEY,
    MIRROR_BASE_URLS,
    PROGRESS_KEY,
    bundle_key,
    idx_text,
    make_adapter,
    patch_checksum_failure,
    patch_progress_write,
    read_progress,
    record_every_bundle_then_kill_before_verification,
    row_status,
    statuses_by_key,
)
from tests.test_ifs_adapter_delivery_record import watch_store

gfs_module = importlib.import_module("workers.data_adapters.gfs_adapter")
cli_module = importlib.import_module("workers.data_adapters.cli")

SCHEMA = "nhms.gfs.delivery.v1"
SIDECAR_NAME = "delivery.json"
SIDECAR_KEY = f"raw/gfs/{CYCLE}/{SIDECAR_NAME}"
ADAPTER_LOGGER = "workers.data_adapters.gfs_adapter"
WARNING_TEXT = "GFS delivery record file"
NOW = datetime(2026, 5, 7, 6, 0, tzinfo=UTC)
NOMADS_HOST = "nomads.ncep.noaa.gov"  # GFSAdapterConfig.base_url's default host (GFS_NOMADS_BASE_URL is cleared)
BACKEND_BY_HOST = {urlparse(url).netloc: backend for backend, url in MIRROR_BASE_URLS.items()}
SUCCESS_KEYS = {"status", "total_bytes_written", "retry_count", "files", "delivered_by"}
# Manifest entries of f000-f009 with the seven default variables: f000 has no apcp / dswrf.
ENTRY_COUNT = 5 + 7 * 3

SLEEPS: list[float] = []


@pytest.fixture(autouse=True)
def _gfs_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in IDENTITY_ENV_KEYS:
        monkeypatch.delenv(name, raising=False)
    _patch_cdo(monkeypatch)
    SLEEPS.clear()
    yield
    assert SLEEPS == []


def nomads_bytes(hour: int) -> bytes:
    return f"GRIB nomads subset f{hour:03d} 7777".encode()


def delivered_bytes(backend: str, hour: int) -> bytes:
    return nomads_bytes(hour) if backend == "nomads" else CLIPPED


def record(backend: str, hour: int) -> dict[str, Any]:
    content = delivered_bytes(backend, hour)
    return {"source": backend, "checksum": hashlib.sha256(content).hexdigest(), "size_bytes": len(content)}


def expected_files(backend_by_hour: dict[int, str]) -> dict[str, dict[str, Any]]:
    return {bundle_key(hour): record(backend, hour) for hour, backend in backend_by_hour.items()}


class Backends:
    """The injected downloader, scripted per backend.

    ``outcomes[backend]`` is one outcome for every file or ``{hour: outcome}`` (``ok`` when absent); a backend
    not listed answers ``ok``. A cloud mirror is the host of its ``.idx`` URL (``MIRROR_BASE_URLS``); every
    other non-range URL is the NOMADS grib-filter. Every cloud mirror serves the same ``.idx`` text and Range
    bytes; NOMADS answers ``nomads_bytes(hour)``.

    Outcomes: ``ok``; ``missing`` (cloud: ``IdxRecordNotFoundError``; NOMADS: its 404, ``FileUnavailableError``);
    ``net`` (``NetworkDownloadError``: a cloud mirror makes one attempt and the chain moves on); ``503``
    (``RateLimitedError``: the mirror's cooldown opens); ``403`` (``ForbiddenSourceError``).
    """

    def __init__(self, outcomes: dict[str, str | dict[int, str]] | None = None) -> None:
        self.outcomes = outcomes or {}
        self.calls: list[tuple[str, int]] = []

    def __call__(self, url: str) -> bytes:
        if "#range=" in url:
            _base, _, range_header = url.partition("#range=")
            start_text, _, end_text = range_header.split("=", 1)[1].partition("-")
            end = int(end_text) + 1 if end_text else len(GRIB_BYTES)
            return GRIB_BYTES[int(start_text) : end]
        parsed = urlparse(url)
        if parsed.path.endswith(".idx"):
            backend = BACKEND_BY_HOST[parsed.netloc]
            match = re.search(r"\.f(\d{3})\.idx$", parsed.path)
        else:
            assert parsed.netloc == NOMADS_HOST, url
            backend = "nomads"
            (file_name,) = parse_qs(parsed.query)["file"]
            match = re.search(r"\.f(\d{3})$", file_name)
        assert match is not None, url
        hour = int(match.group(1))
        self.calls.append((backend, hour))
        spec = self.outcomes.get(backend, "ok")
        outcome = spec if isinstance(spec, str) else spec.get(hour, "ok")
        if outcome == "ok":
            return nomads_bytes(hour) if backend == "nomads" else idx_text(hour).encode("utf-8")
        if outcome == "missing" and backend == "nomads":
            raise gfs_module.FileUnavailableError(f"nomads 404 for f{hour:03d}", attempts=1)
        if outcome == "missing":
            raise gfs_module.IdxRecordNotFoundError(f"no .idx record for f{hour:03d} on {backend}", attempts=1)
        if outcome == "net":
            raise gfs_module.NetworkDownloadError(f"{backend} connection reset", attempts=1)
        if outcome == "503":
            raise gfs_module.RateLimitedError(f"{backend} rate limited (HTTP 503)", attempts=1)
        if outcome == "403":
            raise gfs_module.ForbiddenSourceError(f"{backend} 403", attempts=1)
        raise AssertionError(f"unknown outcome {outcome!r}")

    def asked(self, backend: str) -> list[int]:
        return [hour for seen, hour in self.calls if seen == backend]


def scripted(
    root: Path,
    source_backends: tuple[str, ...],
    repository: RealUpsertRepository | None = None,
) -> Any:
    adapter = make_adapter(
        LocalObjectStore(root),
        repository if repository is not None else RealUpsertRepository(),
        Backends(),
        source_backends=source_backends,
    )
    adapter.wall_clock = lambda: NOW
    adapter.sleeper = SLEEPS.append
    return adapter


def run(adapter: Any, backends: Backends) -> tuple[Any, Any]:
    adapter.downloader = backends
    manifest = adapter.build_manifest(CYCLE)
    return manifest, adapter.download_plan(manifest)


def sidecar_path(root: Path) -> Path:
    return root / "raw" / "gfs" / CYCLE / SIDECAR_NAME


def read_sidecar(root: Path) -> dict[str, Any]:
    return json.loads(sidecar_path(root).read_bytes())


def sidecar_bytes_or_none(root: Path) -> bytes | None:
    path = sidecar_path(root)
    return path.read_bytes() if path.exists() else None


def seed_sidecar(root: Path, content: bytes) -> None:
    path = sidecar_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def document(**overrides: Any) -> bytes:
    """A sidecar valid for this cycle (compact JSON: any rewrite, even of the same content, changes the bytes)."""

    content = {
        "schema": SCHEMA,
        "source_id": "gfs",
        "cycle_time": CYCLE_ISO,
        "files": {"raw/gfs/2026050700/gone.grib2": {"source": "azure", "checksum": "ab", "size_bytes": 5}},
    }
    content.update(overrides)
    return json.dumps(content).encode("utf-8")


def sources_by_key(result: Any) -> dict[str, set[str | None]]:
    """The ``source`` of every ``downloaded`` result, per file (a file's results repeat per manifest entry)."""

    by_key: dict[str, set[str | None]] = {}
    for file in result.files:
        if file.status == "downloaded":
            by_key.setdefault(file.local_key, set()).add(file.source)
    return by_key


def open_circuit(root: Path, backend: str) -> None:
    """The persisted cooldown / 403 breaker state the adapter writes, open for another hour at ``NOW``."""

    path = root / "state" / "source_circuit" / f"gfs_{backend}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {
        "opened_at": NOW.isoformat(),
        "cooldown_until": (NOW + timedelta(hours=1)).isoformat(),
        "last_status": "HTTP_403" if backend == "nomads" else "RATE_LIMITED",
    }
    path.write_text(json.dumps(state), encoding="utf-8")


def sidecar_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        entry for entry in caplog.records if entry.levelno >= logging.WARNING and SIDECAR_NAME in entry.getMessage()
    ]


def warnings_at_or_above(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [entry for entry in caplog.records if entry.levelno >= logging.WARNING]


def assert_one_sidecar_warning(caplog: pytest.LogCaptureFixture, *, exc_info: bool) -> None:
    """Exactly one WARNING, from the GFS adapter's logger, naming the GFS delivery record file; nothing else."""

    (warning,) = sidecar_warnings(caplog)
    assert warning.name == ADAPTER_LOGGER
    assert warning.levelno == logging.WARNING
    assert WARNING_TEXT in warning.getMessage()
    assert (warning.exc_info is not None) is exc_info
    assert warnings_at_or_above(caplog) == [warning]


def patch_cli_adapter(monkeypatch: pytest.MonkeyPatch, adapter: Any) -> None:
    class FromEnv:
        @classmethod
        def from_env(cls) -> Any:
            return adapter

    monkeypatch.setattr(cli_module, "GFSAdapter", FromEnv)


# --- 2.1 the label of the delivering backend ---------------------------------------------------------------

DELIVERY_CASES = {
    # case -> (configured order, outcomes, circuit open before the pass, the backend delivering each hour)
    "a-no-index-record": (("s3", "gcs"), {"s3": {3: "missing"}}, None, {0: "s3", 3: "gcs", 6: "s3", 9: "s3"}),
    "b-network-error": (("s3", "nomads"), {"s3": {3: "net"}}, None, {0: "s3", 3: "nomads", 6: "s3", 9: "s3"}),
    "c-cooling-down": (("s3", "gcs"), {}, "s3", dict.fromkeys(HOURS, "gcs")),
    # The 503 on f003 opens the s3 cooldown: from then on s3 is skipped without a request.
    "d-rate-limited": (("s3", "azure"), {"s3": {3: "503"}}, None, {0: "s3", 3: "azure", 6: "azure", 9: "azure"}),
    "e-nomads-breaker-open": (("nomads", "gcs"), {}, "nomads", dict.fromkeys(HOURS, "gcs")),
    "f-nomads-404": (
        ("nomads", "ftpprd"),
        {"nomads": {3: "missing"}},
        None,
        {0: "nomads", 3: "ftpprd", 6: "nomads", 9: "nomads"},
    ),
}


@pytest.mark.parametrize("case", list(DELIVERY_CASES))
def test_record_names_the_backend_that_delivered_each_file(tmp_path: Path, case: str) -> None:
    source_backends, outcomes, open_before, expected = DELIVERY_CASES[case]
    if open_before is not None:
        open_circuit(tmp_path, open_before)
    backends = Backends(outcomes)
    adapter = scripted(tmp_path, source_backends)

    _manifest, result = run(adapter, backends)

    assert result.status == "raw_complete"
    assert sources_by_key(result) == {bundle_key(hour): {backend} for hour, backend in expected.items()}
    for file in result.files:
        hour = next(hour for hour in HOURS if file.local_key == bundle_key(hour))
        content = delivered_bytes(expected[hour], hour)
        assert (file.checksum, file.bytes_written) == (hashlib.sha256(content).hexdigest(), len(content))
        assert adapter.object_store.read_bytes(file.local_key) == content
    files = read_sidecar(tmp_path)["files"]
    assert files == expected_files(expected)
    for file in result.files:
        assert files[file.local_key] == {
            "source": file.source,
            "checksum": file.checksum,
            "size_bytes": file.bytes_written,
        }
    if case == "c-cooling-down":
        assert backends.asked("s3") == []
    if case == "d-rate-limited":
        assert backends.asked("s3") == [0, 3]
    if case == "e-nomads-breaker-open":
        assert backends.asked("nomads") == []


def test_only_downloaded_results_carry_the_backend(tmp_path: Path) -> None:
    repository = RealUpsertRepository()
    failing = Backends({"s3": {6: "missing"}, "gcs": {6: "missing"}})
    _manifest, failed_pass = run(scripted(tmp_path, ("s3", "gcs"), repository), failing)
    assert failed_pass.status == "failed_download"
    assert {(file.local_key, file.status, file.source) for file in failed_pass.files} == {
        (bundle_key(0), "downloaded", "s3"),
        (bundle_key(3), "downloaded", "s3"),
        (bundle_key(6), "failed", None),
    }

    _manifest, result = run(scripted(tmp_path, ("s3", "gcs"), repository), Backends({"s3": "missing"}))

    assert result.status == "raw_complete"
    assert {(file.local_key, file.status, file.source) for file in result.files} == {
        (bundle_key(0), "already_done", None),
        (bundle_key(3), "already_done", None),
        (bundle_key(6), "downloaded", "gcs"),
        (bundle_key(9), "downloaded", "gcs"),
    }


# --- 2.2 shape; kept after the progress file is gone; one write per fetched file ------------------------------


def test_sidecar_shape_one_record_and_one_write_per_file_and_it_outlives_the_progress_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = scripted(tmp_path, ("s3", "gcs"))
    calls = watch_store(monkeypatch, (SIDECAR_KEY, PROGRESS_KEY))

    manifest, result = run(adapter, Backends({"s3": {3: "missing"}}))

    assert result.status == "raw_complete"
    assert len(manifest.entries) == len(result.files) == ENTRY_COUNT
    assert len({entry.local_key for entry in manifest.entries}) == len(HOURS)
    assert (manifest.source_id, manifest.cycle_time.isoformat()) == ("gfs", CYCLE_ISO)
    expected = {
        "schema": SCHEMA,
        "source_id": manifest.source_id,
        "cycle_time": manifest.cycle_time.isoformat(),
        "files": expected_files({0: "s3", 3: "gcs", 6: "s3", 9: "s3"}),
    }
    assert read_sidecar(tmp_path) == expected
    assert sidecar_path(tmp_path).read_bytes() == json.dumps(expected, indent=2, sort_keys=True).encode()
    # One write per fetched file, although every file has five or seven manifest entries.
    assert calls.count(("write_bytes_atomic", SIDECAR_KEY)) == len(HOURS)
    # The progress file of #3550 was in use and deleted at completion; the sidecar was not.
    assert calls.count(("write_bytes_atomic", PROGRESS_KEY)) == len(HOURS)
    assert ("delete", PROGRESS_KEY) in calls
    assert ("delete", SIDECAR_KEY) not in calls
    assert not adapter.object_store.exists(PROGRESS_KEY)
    assert adapter.object_store.exists(SIDECAR_KEY)


# --- 2.3 merge across passes -------------------------------------------------------------------------------------


@pytest.mark.parametrize("sidecar_before_pass_2", ["as-written", "deleted", "garbage"])
def test_resumed_pass_keeps_the_records_of_the_files_it_did_not_fetch(
    tmp_path: Path, sidecar_before_pass_2: str
) -> None:
    repository = RealUpsertRepository()
    # Pass 1: s3 delivers f000 and f003; nobody has f006 -> the pass fails there.
    first = Backends({"s3": {6: "missing", 9: "missing"}, "gcs": {6: "missing", 9: "missing"}})
    _manifest, failed_pass = run(scripted(tmp_path, ("s3", "gcs"), repository), first)
    assert failed_pass.status == "failed_download"
    left = copy.deepcopy(read_sidecar(tmp_path))
    assert left["files"] == expected_files({0: "s3", 3: "s3"})
    if sidecar_before_pass_2 == "deleted":
        sidecar_path(tmp_path).unlink()
    elif sidecar_before_pass_2 == "garbage":
        seed_sidecar(tmp_path, b"\xff{garbage")
    # Pass 2: a new adapter, the same configuration; s3 delivers nothing, gcs delivers.
    second = Backends({"s3": "missing"})

    _manifest, result = run(scripted(tmp_path, ("s3", "gcs"), repository), second)

    assert result.status == "raw_complete"
    # Trust in the resumed pass does not depend on the sidecar: the same files are fetched in every variant.
    assert second.asked("gcs") == [6, 9]
    assert statuses_by_key(result) == {
        bundle_key(0): {"already_done"},
        bundle_key(3): {"already_done"},
        bundle_key(6): {"downloaded"},
        bundle_key(9): {"downloaded"},
    }
    assert {file.source for file in result.files if file.status == "already_done"} == {None}
    files = read_sidecar(tmp_path)["files"]
    fetched = expected_files({6: "gcs", 9: "gcs"})
    if sidecar_before_pass_2 == "as-written":
        assert files == {
            bundle_key(0): left["files"][bundle_key(0)],
            bundle_key(3): left["files"][bundle_key(3)],
            **fetched,
        }
        assert files[bundle_key(0)]["source"] == files[bundle_key(3)]["source"] == "s3"
    else:
        assert files == fetched


# --- 2.4 an existing sidecar that is not valid for this cycle; malformed records ----------------------------------

INVALID_SIDECARS = {
    "not-json": b"{not json",
    "not-utf8": b'{"schema": "\xff\xfe"}',
    "json-list": b"[]",
    "ifs-schema": document(schema="nhms.ifs.delivery.v1"),
    "other-cycle": document(cycle_time="2026-05-06T18:00:00+00:00"),
    "files-not-object": document(files=[]),
}


@pytest.mark.parametrize("content", list(INVALID_SIDECARS.values()), ids=list(INVALID_SIDECARS))
def test_sidecar_not_valid_for_this_cycle_is_replaced_by_this_pass_with_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: bytes
) -> None:
    caplog.set_level(logging.WARNING)
    seed_sidecar(tmp_path, content)

    _manifest, result = run(scripted(tmp_path, ("s3",)), Backends())

    assert result.status == "raw_complete"
    assert_one_sidecar_warning(caplog, exc_info=False)
    assert read_sidecar(tmp_path) == {
        "schema": SCHEMA,
        "source_id": "gfs",
        "cycle_time": CYCLE_ISO,
        "files": expected_files(dict.fromkeys(HOURS, "s3")),
    }


def test_malformed_records_are_dropped_and_the_others_kept(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    kept = {"source": "azure", "checksum": "ab", "size_bytes": 5}
    seed_sidecar(
        tmp_path,
        document(
            files={
                "raw/gfs/2026050700/kept.grib2": kept,
                "raw/gfs/2026050700/not-a-dict.grib2": "azure",
                "raw/gfs/2026050700/empty-source.grib2": {"source": "", "checksum": "ab", "size_bytes": 5},
                "raw/gfs/2026050700/bool-size.grib2": {"source": "azure", "checksum": "ab", "size_bytes": True},
                "raw/gfs/2026050700/str-size.grib2": {"source": "azure", "checksum": "ab", "size_bytes": "5"},
            }
        ),
    )

    _manifest, result = run(scripted(tmp_path, ("s3",)), Backends())

    assert result.status == "raw_complete"
    assert read_sidecar(tmp_path)["files"] == {
        "raw/gfs/2026050700/kept.grib2": kept,
        **expected_files(dict.fromkeys(HOURS, "s3")),
    }
    assert warnings_at_or_above(caplog) == []


def record_manifest_writes(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """Record the content of every write of ``manifest.json``, in order, on any store (every write still happens)."""

    original = LocalObjectStore.write_bytes_atomic
    writes: list[bytes] = []

    def write_bytes_atomic(self: LocalObjectStore, key_or_uri: str, content: bytes) -> str:
        if key_or_uri == MANIFEST_KEY:
            writes.append(content)
        return original(self, key_or_uri, content)

    monkeypatch.setattr(LocalObjectStore, "write_bytes_atomic", write_bytes_atomic)
    return writes


def assert_same_pass_as_control(store: Path, result: Any, control_store: Path, control: Any) -> None:
    """Rule 5: a sidecar failure changes no result, retry count, raw byte or ``manifest.json`` byte.

    The manifest is byte-comparable across store roots (``uri_for_key`` is relative; 2.7 (ii)).
    """

    def outcome(file: Any) -> tuple[Any, ...]:
        return (file.local_key, file.status, file.checksum, file.bytes_written, file.error_code)

    assert [outcome(file) for file in result.files] == [outcome(file) for file in control.files]
    assert (result.retry_count, result.total_bytes_written) == (control.retry_count, control.total_bytes_written)
    for hour in HOURS:
        assert (store / bundle_key(hour)).read_bytes() == (control_store / bundle_key(hour)).read_bytes()
    assert (store / MANIFEST_KEY).read_bytes() == (control_store / MANIFEST_KEY).read_bytes()


# --- 2.5 a sidecar that could not be read is never overwritten -----------------------------------------------------

READ_FAILURES = {
    "exists": ("exists", ObjectStoreError("injected: cannot stat")),
    "read": ("read_bytes_limited", ObjectStoreError("injected: cannot read")),
}


@pytest.mark.parametrize("case", list(READ_FAILURES))
def test_unreadable_sidecar_is_kept_byte_identical_and_the_download_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    method, error = READ_FAILURES[case]
    original = document()
    manifest_writes = record_manifest_writes(monkeypatch)
    # The control: the same pass and the same sidecar on another store, nothing injected.
    seed_sidecar(tmp_path / "control", original)
    _manifest, control = run(scripted(tmp_path / "control", ("s3",)), Backends())
    control_manifest_writes = list(manifest_writes)
    manifest_writes.clear()
    store = tmp_path / "store"
    seed_sidecar(store, original)
    adapter = scripted(store, ("s3",))
    calls = watch_store(monkeypatch, (SIDECAR_KEY,), fail={(method, SIDECAR_KEY): error})
    caplog.set_level(logging.WARNING)

    _manifest, result = run(adapter, Backends())

    assert (method, SIDECAR_KEY) in calls
    assert_one_sidecar_warning(caplog, exc_info=False)
    assert sidecar_path(store).read_bytes() == original
    assert ("write_bytes_atomic", SIDECAR_KEY) not in calls
    assert ("delete", SIDECAR_KEY) not in calls
    assert result.status == control.status == "raw_complete"
    assert {file.status for file in result.files} == {"downloaded"}
    assert_same_pass_as_control(store, result, tmp_path / "control", control)
    assert control_manifest_writes
    assert manifest_writes == control_manifest_writes
    assert row_status(adapter) == "raw_complete"


# --- 2.6 a failed write stops the recording for the pass, nothing else ------------------------------------------------

WRITE_FAILURES = {
    "os-error": OSError(28, "injected: no space left"),
    # What LocalObjectStore.write_bytes_atomic raises in production: it wraps every failure.
    "object-store-error": ObjectStoreError("injected: Failed to write object"),
}


def fail_every_sidecar_write(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    original = LocalObjectStore.write_bytes_atomic

    def write_bytes_atomic(self: LocalObjectStore, key_or_uri: str, content: bytes) -> str:
        if key_or_uri == SIDECAR_KEY:
            raise error
        return original(self, key_or_uri, content)

    monkeypatch.setattr(LocalObjectStore, "write_bytes_atomic", write_bytes_atomic)


@pytest.mark.parametrize("case", list(WRITE_FAILURES))
def test_sidecar_write_failure_warns_once_and_changes_no_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    # s3 drops f003 with a network error (one retry counted); gcs delivers it.
    outcomes: dict[str, str | dict[int, str]] = {"s3": {3: "net"}}
    manifest_writes = record_manifest_writes(monkeypatch)
    _manifest, control = run(scripted(tmp_path / "control", ("s3", "gcs")), Backends(outcomes))
    assert control.retry_count == 1
    control_manifest_writes = list(manifest_writes)
    manifest_writes.clear()
    store = tmp_path / "store"
    adapter = scripted(store, ("s3", "gcs"))
    fail_every_sidecar_write(monkeypatch, WRITE_FAILURES[case])
    calls = watch_store(monkeypatch, (SIDECAR_KEY, PROGRESS_KEY))
    caplog.set_level(logging.WARNING)

    _manifest, result = run(adapter, Backends(outcomes))

    assert_one_sidecar_warning(caplog, exc_info=True)
    assert calls.count(("write_bytes_atomic", SIDECAR_KEY)) == 1
    assert result.status == "raw_complete"
    assert [(file.local_key, file.status, file.error_code) for file in result.files] == [
        (file.local_key, file.status, file.error_code) for file in control.files
    ]
    assert {file.status for file in result.files} == {"downloaded"}
    assert (result.retry_count, result.total_bytes_written) == (control.retry_count, control.total_bytes_written)
    assert row_status(adapter) == "raw_complete"
    for hour, backend in {0: "s3", 3: "gcs", 6: "s3", 9: "s3"}.items():
        assert adapter.object_store.read_bytes(bundle_key(hour)) == delivered_bytes(backend, hour)
    # The progress file of #3550 went on as before: one write per file, deleted at completion.
    assert calls.count(("write_bytes_atomic", PROGRESS_KEY)) == len(HOURS)
    assert ("delete", PROGRESS_KEY) in calls
    assert not adapter.object_store.exists(PROGRESS_KEY)
    assert not sidecar_path(store).exists()
    assert_same_pass_as_control(store, result, tmp_path / "control", control)
    assert control_manifest_writes
    assert manifest_writes == control_manifest_writes


# --- 2.7 identity and trust do not depend on the sidecar ---------------------------------------------------------


def test_manifest_identity_and_trust_do_not_depend_on_the_sidecar(tmp_path: Path) -> None:
    seen: dict[str, tuple[Any, ...]] = {}
    for variant in ("as-written", "deleted", "garbage"):
        root = tmp_path / variant
        repository = RealUpsertRepository()
        _manifest, first = run(scripted(root, ("s3",), repository), Backends())
        assert first.status == "raw_complete"
        assert read_sidecar(root)["files"] == expected_files(dict.fromkeys(HOURS, "s3"))
        if variant == "deleted":
            sidecar_path(root).unlink()
        elif variant == "garbage":
            seed_sidecar(root, b"\xff{garbage")
        adapter = scripted(root, ("s3",), repository)
        backends = Backends()
        adapter.downloader = backends

        manifest = adapter.build_manifest(CYCLE)
        trusted = copy.deepcopy(
            adapter._trusted_prior_source_object_identity(manifest, adapter._get_cycle(manifest.cycle_time))
        )
        result = adapter.download_plan(manifest)

        assert result.status == "already_done"
        assert {file.status for file in result.files} == {"already_done"}
        assert backends.calls == []
        assert row_status(adapter) == "raw_complete"
        assert trusted is not None
        stored = json.loads((root / MANIFEST_KEY).read_bytes())
        seen[variant] = (
            copy.deepcopy(adapter.source_policy_identity()),
            stored,
            copy.deepcopy(stored["metadata"]["source_object_identity"]),
            copy.deepcopy(manifest.metadata["source_object_identity"]),
            trusted,
        )
    assert seen["as-written"] == seen["deleted"] == seen["garbage"]


def _keys_of(value: object) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _keys_of(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys_of(item)


def test_the_delivering_backend_does_not_reach_the_manifest(tmp_path: Path) -> None:
    one, two = tmp_path / "s3-delivers", tmp_path / "gcs-delivers"
    _manifest, first = run(scripted(one, ("s3", "gcs")), Backends())
    second_backends = Backends({"s3": "missing"})
    _manifest, second = run(scripted(two, ("s3", "gcs")), second_backends)
    assert first.status == second.status == "raw_complete"
    assert second_backends.asked("gcs") == HOURS

    # The two stores were delivered by different backends ...
    assert read_sidecar(one)["files"] == expected_files(dict.fromkeys(HOURS, "s3"))
    assert read_sidecar(two)["files"] == expected_files(dict.fromkeys(HOURS, "gcs"))
    # ... of the same bytes ...
    for hour in HOURS:
        assert (one / bundle_key(hour)).read_bytes() == (two / bundle_key(hour)).read_bytes() == CLIPPED
    # ... and wrote the same manifest and the same identity.
    texts = [(root / MANIFEST_KEY).read_bytes() for root in (one, two)]
    assert texts[0] == texts[1]
    documents = [json.loads(text) for text in texts]
    assert documents[0]["metadata"]["source_object_identity"] == documents[1]["metadata"]["source_object_identity"]
    assert b"deliver" not in texts[0]
    assert not [key for key in _keys_of(documents[0]) if "deliver" in key or key == "source_backend"]


# --- 2.8 labels only / 2.9 the CLI's success JSON -------------------------------------------------------------------


def test_records_and_cli_output_carry_backend_names_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = scripted(tmp_path, ("s3", "gcs", "nomads"))
    adapter.downloader = Backends({"s3": {3: "missing", 6: "net"}, "gcs": {3: "missing"}})
    patch_cli_adapter(monkeypatch, adapter)

    summary = cli_module._download("gfs", CYCLE)

    assert summary["status"] == "raw_complete"
    raw = sidecar_path(tmp_path).read_bytes()
    hosts = [urlparse(url).netloc for url in MIRROR_BASE_URLS.values()] + [NOMADS_HOST]
    printed = json.dumps(summary, sort_keys=True).encode()
    for content in (raw, printed):
        for host in hosts:
            assert host.encode() not in content
        assert b"://" not in content
        assert b"?" not in content
    expected = {0: "s3", 3: "nomads", 6: "gcs", 9: "s3"}
    files = read_sidecar(tmp_path)["files"]
    assert {entry["source"] for entry in files.values()} == set(adapter.config.source_backends)
    assert files == expected_files(expected)
    assert summary["delivered_by"] == {"gcs": 1, "nomads": 1, "s3": 2}


def test_cli_counts_distinct_files_per_backend_and_nothing_on_a_complete_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = scripted(tmp_path, ("s3", "gcs"))
    adapter.downloader = Backends({"s3": {3: "missing"}})
    patch_cli_adapter(monkeypatch, adapter)

    summary = cli_module._download("gfs", CYCLE)

    assert set(summary) == SUCCESS_KEYS
    assert summary["status"] == "raw_complete"
    assert summary["files"] == ENTRY_COUNT  # manifest entries, as before
    assert summary["delivered_by"] == {"gcs": 1, "s3": 3}  # files, not entries
    assert list(summary["delivered_by"]) == ["gcs", "s3"]
    assert summary["total_bytes_written"] == len(HOURS) * len(CLIPPED)
    assert summary["retry_count"] == 0

    again = cli_module._download("gfs", CYCLE)

    assert set(again) == SUCCESS_KEYS
    assert again["status"] == "already_done"
    assert again["files"] == ENTRY_COUNT
    assert again["delivered_by"] == {}


def test_cli_failed_download_still_prints_no_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    adapter = scripted(tmp_path, ("s3", "gcs"))
    adapter.downloader = Backends({"s3": {3: "missing"}, "gcs": {3: "missing"}})
    patch_cli_adapter(monkeypatch, adapter)

    with pytest.raises(SystemExit) as excinfo:
        cli_module._download("gfs", CYCLE)

    captured = capsys.readouterr()
    assert excinfo.value.code == 1
    assert captured.out == ""
    assert f"Download failed for gfs {CYCLE}" in captured.err


# --- 2.10 the record does not depend on the progress file ---------------------------------------------------------


def test_record_goes_on_when_the_progress_file_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    progress_writes = patch_progress_write(monkeypatch, on_write=1, error=OSError(28, "injected: no space left"))

    _manifest, result = run(scripted(tmp_path, ("s3", "gcs")), Backends({"s3": {3: "missing"}}))

    assert result.status == "raw_complete"
    assert len(progress_writes) == 1  # the progress file failed on its first write and stopped recording
    assert read_sidecar(tmp_path)["files"] == expected_files({0: "s3", 3: "gcs", 6: "s3", 9: "s3"})


def test_raw_complete_cycle_records_a_file_it_fetches_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repository = RealUpsertRepository()
    _manifest, first_pass = run(scripted(tmp_path, ("s3", "gcs"), repository), Backends())
    assert first_pass.status == "raw_complete"
    first = read_sidecar(tmp_path)
    assert first["files"] == expected_files(dict.fromkeys(HOURS, "s3"))
    (tmp_path / bundle_key(3)).unlink()
    calls = watch_store(monkeypatch, (PROGRESS_KEY,))
    backends = Backends({"s3": {3: "missing"}})

    _manifest, result = run(scripted(tmp_path, ("s3", "gcs"), repository), backends)

    assert result.status == "raw_complete"
    assert sources_by_key(result) == {bundle_key(3): {"gcs"}}
    # Files trusted through the stored manifest identity are already done and carry no backend.
    assert {file.source for file in result.files if file.status == "already_done"} == {None}
    assert {file.local_key for file in result.files if file.status == "already_done"} == {
        bundle_key(hour) for hour in (0, 6, 9)
    }
    assert calls == []  # no progress file on a raw_complete cycle
    assert read_sidecar(tmp_path)["files"] == {
        bundle_key(0): first["files"][bundle_key(0)],
        bundle_key(3): record("gcs", 3),
        bundle_key(6): first["files"][bundle_key(6)],
        bundle_key(9): first["files"][bundle_key(9)],
    }


# --- 2.11 the early returns neither read nor write the sidecar ------------------------------------------------------


@pytest.mark.parametrize("sidecar", ["absent", "present"])
def test_pass_over_a_complete_cycle_does_not_touch_the_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sidecar: str
) -> None:
    repository = RealUpsertRepository()
    run(scripted(tmp_path, ("s3",), repository), Backends())
    sidecar_path(tmp_path).unlink(missing_ok=True)
    before = None
    if sidecar == "present":
        before = document()
        seed_sidecar(tmp_path, before)
    calls = watch_store(monkeypatch, (SIDECAR_KEY,))
    backends = Backends()

    _manifest, result = run(scripted(tmp_path, ("s3",), repository), backends)

    assert result.status == "already_done"
    assert backends.calls == []
    assert calls == []
    assert sidecar_bytes_or_none(tmp_path) == before


def test_verify_only_pass_of_a_recorded_unfinished_cycle_does_not_touch_the_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = scripted(tmp_path, ("s3",))
    record_every_bundle_then_kill_before_verification(adapter, monkeypatch)
    assert set(read_progress(adapter)["files"]) == {bundle_key(hour) for hour in HOURS}
    snapshot = sidecar_bytes_or_none(tmp_path)
    assert snapshot is not None
    assert json.loads(snapshot)["files"] == expected_files(dict.fromkeys(HOURS, "s3"))
    calls = watch_store(monkeypatch, (SIDECAR_KEY,))
    backends = Backends()

    _manifest, result = run(adapter, backends)

    assert result.status == "raw_complete"
    assert {file.status for file in result.files} == {"already_done"}
    assert backends.calls == []
    assert calls == []
    assert sidecar_bytes_or_none(tmp_path) == snapshot


def test_pre_scan_failure_does_not_touch_the_sidecar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = scripted(tmp_path, ("s3",))
    # A stored bundle above the size limit fails the pass in the pre-scan (FileTooLargeError), before the loop.
    adapter.config = replace(adapter.config, max_file_size_bytes=len(CLIPPED) - 1)
    adapter.object_store.write_bytes_atomic(bundle_key(0), CLIPPED)
    before = document()
    seed_sidecar(tmp_path, before)
    calls = watch_store(monkeypatch, (SIDECAR_KEY,))
    backends = Backends()

    _manifest, result = run(adapter, backends)

    assert result.status == "failed_download"
    assert [(file.local_key, file.status, file.error_code) for file in result.files] == [
        (bundle_key(0), "failed", "FILE_TOO_LARGE")
    ]
    assert backends.calls == []
    assert calls == []
    assert sidecar_bytes_or_none(tmp_path) == before


def test_nothing_to_download_pass_whose_verification_fails_does_not_touch_the_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = scripted(tmp_path, ("s3",))
    record_every_bundle_then_kill_before_verification(adapter, monkeypatch)
    snapshot = sidecar_bytes_or_none(tmp_path)
    assert snapshot is not None
    manifest = adapter.build_manifest(CYCLE)
    backends = Backends()
    adapter.downloader = backends
    calls = watch_store(monkeypatch, (SIDECAR_KEY,))

    with monkeypatch.context() as patch:
        patch_checksum_failure(patch)
        result = adapter.download_plan(manifest)

    assert result.status == "failed_download"
    assert {file.status for file in result.files} == {"already_done"}
    assert row_status(adapter) == "failed_download"
    assert backends.calls == []
    assert calls == []
    assert sidecar_bytes_or_none(tmp_path) == snapshot
