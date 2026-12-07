"""Each IFS raw file this system downloads is recorded with the mirror that delivered it (#3553).

Contract: ``openspec/changes/archive/2026-12-07-record-ifs-delivering-mirror`` (design.md rules 1-8, tasks.md 2).
The record is ``raw/IFS/<cycle>/delivery.json``: per ``local_key`` the label of the delivering mirror,
the sha256 and the size of the stored bytes. It is merged across passes, kept when the cycle
completes, never part of the manifest or an identity digest, and a failure to read or write it
never changes a download.

Most tests inject the scripted ``downloader`` of ``tests/test_ifs_adapter_mirror_order.py`` (its
``ok`` bytes name the mirror and the hour); one test runs the real path against local ``Mirror``
servers on 127.0.0.1. Adapters come from ``build_adapter`` of ``tests/test_ifs_adapter_http_status.py``
(fixed clock, recorded sleeps); its imported autouse fixture keeps requests on 127.0.0.1 and empties
the cooldown table before and after every test.
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
import logging
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from packages.common.object_store import LocalObjectStore, ObjectStoreError
from tests.test_ifs_adapter import FakeMetRepository
from tests.test_ifs_adapter_http_status import (
    CYCLE,
    GRIB_BLOB,
    _isolated_network_env_and_cooldowns,  # noqa: F401 - the autouse isolation fixture, applied here too
    build_adapter,
    cooldowns,
    cycle_row,
)
from tests.test_ifs_adapter_mirror_order import MAX_RETRIES, UNUSED_ROUTE, Script
from tests.test_ifs_adapter_read_timeout import Answer, Mirror
from tests.test_ifs_adapter_resume import CYCLE as RESUME_CYCLE
from tests.test_ifs_adapter_resume import (
    RealUpsertRepository,
    patch_progress_write,
    progress_document,
    record_for,
    stage_stored_bundles,
    write_progress,
)
from tests.test_ifs_adapter_resume import bundle_key as resume_bundle_key
from tests.test_ifs_adapter_resume import new_adapter as new_resume_adapter
from tests.test_ifs_adapter_resume import payload as resume_payload

ifs_module = importlib.import_module("workers.data_adapters.ifs_adapter")
cli_module = importlib.import_module("workers.data_adapters.cli")
IFSAdapter = ifs_module.IFSAdapter

SCHEMA = "nhms.ifs.delivery.v1"
SIDECAR_NAME = "delivery.json"
SIDECAR_KEY = f"raw/IFS/{CYCLE}/{SIDECAR_NAME}"
PROGRESS_KEY = f"raw/IFS/{CYCLE}/download-progress.json"
CYCLE_ISO = "2026-12-06T00:00:00+00:00"
HOURS = [0, 3, 6]
SUCCESS_KEYS = {"status", "total_bytes_written", "retry_count", "files", "delivered_by"}


def bundle(hour: int, cycle: str = CYCLE) -> str:
    return f"raw/IFS/{cycle}/ifs.t00z.f{hour:03d}.bundle.grib2"


def delivered(source: str, hour: int) -> bytes:
    """The bytes the scripted mirror ``source`` answers ``ok`` with (``Script`` of the mirror-order file)."""
    return b"GRIB " + f"{source} f{hour:03d}".encode() + b" 7777"


def record(source: str, content: bytes) -> dict[str, Any]:
    return {"source": source, "checksum": hashlib.sha256(content).hexdigest(), "size_bytes": len(content)}


class SameBytes(Script):
    """``Script`` whose ``ok`` bytes depend on the forecast hour only, whichever mirror answers."""

    def __call__(self, url: str) -> bytes | Any:
        content = super().__call__(url)
        if isinstance(content, bytes):
            return same_bytes(self.calls[-1][1])
        return content


def same_bytes(hour: int) -> bytes:
    return f"GRIB same bytes f{hour:03d} 7777".encode()


def scripted(
    tmp_path: Path,
    script: Script,
    *,
    sources: tuple[str, ...] = ("srv-a", "srv-b"),
    repository: FakeMetRepository | None = None,
    variables: tuple[str, ...] = ("2t",),
) -> Any:
    adapter = build_adapter(
        tmp_path,
        {source: UNUSED_ROUTE for source in sources},
        sleeps=[],
        max_retries=MAX_RETRIES,
        repository=repository,
    )
    adapter.config = replace(adapter.config, variables=variables)
    adapter.downloader = script
    adapter.availability_checker = lambda _url: True
    assert adapter.config.sources() == sources
    return adapter


def run(adapter: Any, hours: list[int] = HOURS, cycle: str = CYCLE) -> tuple[Any, Any]:
    manifest = adapter.build_manifest(cycle, forecast_hours=hours)
    return manifest, adapter.download_plan(manifest)


def sidecar_path(tmp_path: Path, cycle: str = CYCLE) -> Path:
    return tmp_path / "raw" / "IFS" / cycle / SIDECAR_NAME


def read_sidecar(tmp_path: Path, cycle: str = CYCLE) -> dict[str, Any]:
    return json.loads(sidecar_path(tmp_path, cycle).read_bytes())


def seed_sidecar(tmp_path: Path, content: bytes, cycle: str = CYCLE) -> None:
    path = sidecar_path(tmp_path, cycle)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def sources_by_key(result: Any) -> dict[str, str | None]:
    return {file.local_key: file.source for file in result.files if file.status == "downloaded"}


def sidecar_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        entry for entry in caplog.records if entry.levelno == logging.WARNING and SIDECAR_NAME in entry.getMessage()
    ]


WATCHED_METHODS = ("exists", "read_bytes", "read_bytes_limited", "write_bytes_atomic", "delete")


def watch_store(
    monkeypatch: pytest.MonkeyPatch,
    keys: tuple[str, ...],
    *,
    fail: dict[tuple[str, str], BaseException] | None = None,
) -> list[tuple[str, str]]:
    """Record ``(method, key)`` of every object-store call on ``keys``; ``fail`` makes the first such call raise.

    Every other call is real, as in ``patch_progress_write`` of the resume file.
    """

    calls: list[tuple[str, str]] = []
    failures = dict(fail or {})

    def wrap(name: str, original: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(self: LocalObjectStore, key_or_uri: str, *args: Any, **kwargs: Any) -> Any:
            if key_or_uri in keys:
                calls.append((name, key_or_uri))
                error = failures.pop((name, key_or_uri), None)
                if error is not None:
                    raise error
            return original(self, key_or_uri, *args, **kwargs)

        return wrapper

    for name in WATCHED_METHODS:
        monkeypatch.setattr(LocalObjectStore, name, wrap(name, getattr(LocalObjectStore, name)))
    return calls


def patch_cli_adapter(monkeypatch: pytest.MonkeyPatch, adapter: Any) -> None:
    class FromEnv:
        @classmethod
        def from_env(cls) -> Any:
            return adapter

    monkeypatch.setattr(cli_module, "IFSAdapter", FromEnv)


@pytest.fixture(autouse=True)
def _empty_cooldown_table_around_each_test() -> Iterator[None]:
    assert cooldowns() == {}
    yield
    IFSAdapter.reset_source_cooldowns()
    assert cooldowns() == {}


# --- 2.1 the label of the delivering mirror ----------------------------------------------------------

FIRST_MIRROR_FAILURES = {
    # failure on f003 -> (srv-a outcomes, the mirror that delivers each hour)
    "404": ({3: "404"}, {0: "srv-a", 3: "srv-b", 6: "srv-a"}),
    "403": ({3: "403"}, {0: "srv-a", 3: "srv-b", 6: "srv-a"}),
    # Retries exhausted on f003: srv-a is listed and walked last, so srv-b delivers f006 too.
    "network": ({3: "net"}, {0: "srv-a", 3: "srv-b", 6: "srv-b"}),
    # 429 on f003 starts a cooldown: on f006 srv-a is skipped without a request.
    "cooling": ({3: "429"}, {0: "srv-a", 3: "srv-b", 6: "srv-b"}),
}


@pytest.mark.parametrize("failure", list(FIRST_MIRROR_FAILURES))
def test_record_names_the_mirror_that_delivered_each_file(tmp_path: Path, failure: str) -> None:
    outcomes, expected = FIRST_MIRROR_FAILURES[failure]
    script = Script({"srv-a": outcomes, "srv-b": "ok"})
    adapter = scripted(tmp_path, script)

    _manifest, result = run(adapter)

    assert result.status == "raw_complete"
    assert read_sidecar(tmp_path)["files"] == {
        bundle(hour): record(source, delivered(source, hour)) for hour, source in expected.items()
    }
    assert sources_by_key(result) == {bundle(hour): source for hour, source in expected.items()}
    for hour, source in expected.items():
        assert adapter.object_store.read_bytes(bundle(hour)) == delivered(source, hour)
    if failure == "cooling":
        assert script.attempts("srv-a", 6) == 0


def test_only_downloaded_results_carry_the_label(tmp_path: Path) -> None:
    # Pass 1: srv-a delivers f000 and f003, nobody delivers f006 -> a failed result.
    first = scripted(tmp_path, Script({"srv-a": {6: "404"}, "srv-b": {6: "404"}}))
    _manifest, failed_pass = run(first)
    assert failed_pass.status == "failed_download"
    assert [(file.status, file.source) for file in failed_pass.files] == [
        ("downloaded", "srv-a"),
        ("downloaded", "srv-a"),
        ("failed", None),
    ]
    # Pass 2 resumes through the progress file: f000 and f003 already done, f006 fetched from srv-b.
    second = scripted(tmp_path, Script({"srv-a": "404", "srv-b": "ok"}))

    _manifest, result = run(second)

    assert result.status == "raw_complete"
    assert [(file.local_key, file.status, file.source) for file in result.files] == [
        (bundle(0), "already_done", None),
        (bundle(3), "already_done", None),
        (bundle(6), "downloaded", "srv-b"),
    ]


# --- 2.2 shape; kept after the progress file is gone; one write per fetched file -----------------------


def test_sidecar_shape_one_record_and_one_write_per_file_and_it_outlives_the_progress_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = Script({"srv-a": {3: "404"}, "srv-b": "ok"})
    adapter = scripted(tmp_path, script, variables=("2t", "2d"))
    calls = watch_store(monkeypatch, (SIDECAR_KEY, PROGRESS_KEY))

    manifest, result = run(adapter)

    assert result.status == "raw_complete"
    assert len(manifest.entries) == len(result.files) == 2 * len(HOURS)
    assert manifest.cycle_time.isoformat() == CYCLE_ISO
    expected = {
        "schema": SCHEMA,
        "source_id": "IFS",
        "cycle_time": CYCLE_ISO,
        "files": {
            bundle(0): record("srv-a", delivered("srv-a", 0)),
            bundle(3): record("srv-b", delivered("srv-b", 3)),
            bundle(6): record("srv-a", delivered("srv-a", 6)),
        },
    }
    assert read_sidecar(tmp_path) == expected
    assert sidecar_path(tmp_path).read_bytes() == json.dumps(expected, indent=2, sort_keys=True).encode()
    # One write per fetched file, although each file has two manifest entries.
    assert calls.count(("write_bytes_atomic", SIDECAR_KEY)) == len(HOURS)
    # The progress file was in use, was deleted at rule 8 of #3533, and the sidecar was not.
    assert calls.count(("write_bytes_atomic", PROGRESS_KEY)) == len(HOURS)
    assert ("delete", PROGRESS_KEY) in calls
    assert ("delete", SIDECAR_KEY) not in calls
    assert not adapter.object_store.exists(PROGRESS_KEY)
    assert adapter.object_store.exists(SIDECAR_KEY)


# --- 2.3 merge across passes ----------------------------------------------------------------------------


def _failed_first_pass(tmp_path: Path) -> dict[str, Any]:
    """srv-a delivers f000 and f003; nobody delivers f006. Returns the sidecar the pass left."""
    script = Script({"srv-a": {6: "404"}, "srv-b": {6: "404"}})
    adapter = scripted(tmp_path, script)
    _manifest, result = run(adapter)
    assert result.status == "failed_download"
    left = read_sidecar(tmp_path)
    assert left["files"] == {hour_key: record("srv-a", delivered("srv-a", h)) for h, hour_key in _keys((0, 3))}
    return copy.deepcopy(left)


def _keys(hours: tuple[int, ...]) -> list[tuple[int, str]]:
    return [(hour, bundle(hour)) for hour in hours]


def test_second_pass_keeps_the_records_of_the_files_it_did_not_fetch(tmp_path: Path) -> None:
    first = _failed_first_pass(tmp_path)
    script = Script({"srv-a": "404", "srv-b": "ok"})
    adapter = scripted(tmp_path, script)

    _manifest, result = run(adapter)

    assert result.status == "raw_complete"
    assert {file.local_key: file.status for file in result.files} == {
        bundle(0): "already_done",
        bundle(3): "already_done",
        bundle(6): "downloaded",
    }
    assert script.attempts("srv-b", 0) == script.attempts("srv-b", 3) == 0
    files = read_sidecar(tmp_path)["files"]
    assert files == {
        bundle(0): first["files"][bundle(0)],
        bundle(3): first["files"][bundle(3)],
        bundle(6): record("srv-b", delivered("srv-b", 6)),
    }
    assert files[bundle(0)]["source"] == files[bundle(3)]["source"] == "srv-a"


def test_file_changed_between_passes_of_an_unfinished_cycle_is_fetched_again_and_its_record_replaced(
    tmp_path: Path,
) -> None:
    first = _failed_first_pass(tmp_path)
    (tmp_path / bundle(0)).write_bytes(b"GRIB changed on disk f000 7777")
    script = Script({"srv-a": "404", "srv-b": "ok"})
    adapter = scripted(tmp_path, script)

    _manifest, result = run(adapter)

    assert result.status == "raw_complete"
    assert sources_by_key(result) == {bundle(0): "srv-b", bundle(6): "srv-b"}
    assert read_sidecar(tmp_path)["files"] == {
        bundle(0): record("srv-b", delivered("srv-b", 0)),
        bundle(3): first["files"][bundle(3)],
        bundle(6): record("srv-b", delivered("srv-b", 6)),
    }


# --- 2.4 an existing sidecar that is not valid for this cycle; malformed records ------------------------

STALE_RECORD = {"raw/IFS/2026120600/old.grib2": {"source": "srv-z", "checksum": "ab", "size_bytes": 5}}


def _document(**overrides: Any) -> bytes:
    document = {"schema": SCHEMA, "source_id": "IFS", "cycle_time": CYCLE_ISO, "files": STALE_RECORD}
    document.update(overrides)
    return json.dumps(document).encode()


INVALID_SIDECARS = {
    "not-json": b"{not json",
    "not-utf8": b'{"schema": "\xff\xfe"}',
    "too-deep": b"[" * 100_000 + b"]" * 100_000,
    "json-list": b"[]",
    "wrong-schema": _document(schema="nhms.ifs.delivery.v0"),
    "wrong-source": _document(source_id="GFS"),
    "other-cycle": _document(cycle_time="2026-12-05T00:00:00+00:00"),
    "files-not-object": _document(files=[]),
    "files-missing": json.dumps({"schema": SCHEMA, "source_id": "IFS", "cycle_time": CYCLE_ISO}).encode(),
}


@pytest.mark.parametrize("content", list(INVALID_SIDECARS.values()), ids=list(INVALID_SIDECARS))
def test_sidecar_not_valid_for_this_cycle_is_replaced_by_this_pass_with_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: bytes
) -> None:
    caplog.set_level(logging.WARNING, logger=ifs_module.LOGGER.name)
    seed_sidecar(tmp_path, content)
    adapter = scripted(tmp_path, Script({"srv-a": "ok", "srv-b": "ok"}))

    _manifest, result = run(adapter)

    assert result.status == "raw_complete"
    assert len(sidecar_warnings(caplog)) == 1
    assert [entry.levelno for entry in caplog.records if entry.levelno >= logging.WARNING] == [logging.WARNING]
    assert read_sidecar(tmp_path) == {
        "schema": SCHEMA,
        "source_id": "IFS",
        "cycle_time": CYCLE_ISO,
        "files": {key: record("srv-a", delivered("srv-a", hour)) for hour, key in _keys(tuple(HOURS))},
    }


def test_malformed_records_are_dropped_and_the_others_kept(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger=ifs_module.LOGGER.name)
    kept = {"source": "srv-z", "checksum": "ab", "size_bytes": 5}
    seed_sidecar(
        tmp_path,
        _document(
            files={
                "raw/IFS/2026120600/kept.grib2": kept,
                "raw/IFS/2026120600/not-a-dict.grib2": "srv-z",
                "raw/IFS/2026120600/empty-source.grib2": {"source": "", "checksum": "ab", "size_bytes": 5},
                "raw/IFS/2026120600/source-not-str.grib2": {"source": 5, "checksum": "ab", "size_bytes": 5},
                "raw/IFS/2026120600/no-checksum.grib2": {"source": "srv-z", "size_bytes": 5},
                "raw/IFS/2026120600/bool-size.grib2": {"source": "srv-z", "checksum": "ab", "size_bytes": True},
                "raw/IFS/2026120600/str-size.grib2": {"source": "srv-z", "checksum": "ab", "size_bytes": "5"},
            }
        ),
    )
    adapter = scripted(tmp_path, Script({"srv-a": "ok", "srv-b": "ok"}))

    _manifest, result = run(adapter, hours=[0])

    assert result.status == "raw_complete"
    assert read_sidecar(tmp_path)["files"] == {
        "raw/IFS/2026120600/kept.grib2": kept,
        bundle(0): record("srv-a", delivered("srv-a", 0)),
    }
    assert sidecar_warnings(caplog) == []


# --- 2.5 a sidecar that could not be read is never overwritten -------------------------------------------

READ_FAILURES = {
    "exists-object-store-error": ("exists", ObjectStoreError("injected: cannot stat")),
    "read-object-store-error": ("read_bytes_limited", ObjectStoreError("injected: cannot read")),
    "read-os-error": ("read_bytes_limited", OSError(5, "injected: I/O error")),
}


@pytest.mark.parametrize("case", list(READ_FAILURES))
def test_unreadable_sidecar_is_kept_byte_identical_and_the_download_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    caplog.set_level(logging.WARNING, logger=ifs_module.LOGGER.name)
    method, error = READ_FAILURES[case]
    original = _document()  # compact JSON: any rewrite, even of the same content, changes the bytes
    seed_sidecar(tmp_path, original)
    adapter = scripted(tmp_path, Script({"srv-a": "ok", "srv-b": "ok"}))
    calls = watch_store(monkeypatch, (SIDECAR_KEY,), fail={(method, SIDECAR_KEY): error})

    _manifest, result = run(adapter)

    assert (method, SIDECAR_KEY) in calls
    assert len(sidecar_warnings(caplog)) == 1
    # Every mirror answers ok: the sidecar warning is the only record at WARNING or above.
    assert [entry.levelno for entry in caplog.records if entry.levelno >= logging.WARNING] == [logging.WARNING]
    assert sidecar_path(tmp_path).read_bytes() == original
    assert ("write_bytes_atomic", SIDECAR_KEY) not in calls
    assert ("delete", SIDECAR_KEY) not in calls
    assert result.status == "raw_complete"
    assert [file.status for file in result.files] == ["downloaded"] * len(HOURS)
    assert cycle_row(adapter)["status"] == "raw_complete"


# --- 2.6 a failed write stops the recording for the pass, nothing else -----------------------------------


WRITE_FAILURES = {
    "os-error": OSError(28, "injected: no space left"),
    # What LocalObjectStore.write_bytes_atomic raises in production: it wraps every failure.
    "object-store-error": ObjectStoreError("injected: Failed to write object"),
}


@pytest.mark.parametrize("case", list(WRITE_FAILURES))
def test_sidecar_write_failure_warns_once_and_changes_no_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    caplog.set_level(logging.WARNING, logger=ifs_module.LOGGER.name)
    adapter = scripted(tmp_path, Script({"srv-a": "ok", "srv-b": "ok"}))
    calls = watch_store(
        monkeypatch,
        (SIDECAR_KEY, PROGRESS_KEY),
        fail={("write_bytes_atomic", SIDECAR_KEY): WRITE_FAILURES[case]},
    )

    _manifest, result = run(adapter)

    warnings = sidecar_warnings(caplog)
    assert len(warnings) == 1
    # Every mirror answers ok: the sidecar warning is the only record at WARNING or above.
    assert [entry.levelno for entry in caplog.records if entry.levelno >= logging.WARNING] == [logging.WARNING]
    assert warnings[0].exc_info is not None
    assert calls.count(("write_bytes_atomic", SIDECAR_KEY)) == 1
    assert result.status == "raw_complete"
    assert [file.status for file in result.files] == ["downloaded"] * len(HOURS)
    assert [file.error_code for file in result.files] == [None] * len(HOURS)
    assert cycle_row(adapter)["status"] == "raw_complete"
    for hour in HOURS:
        assert adapter.object_store.read_bytes(bundle(hour)) == delivered("srv-a", hour)
    # The progress file of #3533 went on as before: one write per file, deleted at rule 8.
    assert calls.count(("write_bytes_atomic", PROGRESS_KEY)) == len(HOURS)
    assert ("delete", PROGRESS_KEY) in calls
    assert not adapter.object_store.exists(PROGRESS_KEY)
    assert not sidecar_path(tmp_path).exists()


def test_write_helper_returns_false_on_a_record_json_cannot_encode(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=ifs_module.LOGGER.name)
    adapter = scripted(tmp_path, Script({}))
    manifest = adapter.build_manifest(CYCLE, forecast_hours=[0])
    records = {bundle(0): {"source": "srv-a", "checksum": object(), "size_bytes": 1}}

    written = ifs_module._write_delivery_records(adapter.object_store, SIDECAR_KEY, manifest, records)

    assert written is False
    assert len(sidecar_warnings(caplog)) == 1
    assert [entry.levelno for entry in caplog.records if entry.levelno >= logging.WARNING] == [logging.WARNING]
    assert not sidecar_path(tmp_path).exists()


# --- 2.7 identity and manifest do not depend on the delivering mirror -----------------------------------


def _deliver(tmp_path: Path, outcomes: dict[str, str | dict[int, str]], repository: FakeMetRepository) -> Any:
    adapter = scripted(tmp_path, SameBytes(outcomes), repository=repository)
    manifest, result = run(adapter)
    assert result.status == "raw_complete"
    return manifest


def _keys_of(value: object) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _keys_of(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys_of(item)


def test_manifest_is_the_same_whichever_mirror_delivered(tmp_path: Path) -> None:
    _deliver(tmp_path / "one", {"srv-a": "ok", "srv-b": "ok"}, FakeMetRepository())
    _deliver(tmp_path / "two", {"srv-a": {3: "404"}, "srv-b": "ok"}, FakeMetRepository())

    # The two runs were delivered by different mirrors ...
    assert read_sidecar(tmp_path / "one")["files"][bundle(3)]["source"] == "srv-a"
    assert read_sidecar(tmp_path / "two")["files"][bundle(3)]["source"] == "srv-b"
    # ... and wrote the same manifest.
    texts = [(tmp_path / store / "raw" / "IFS" / CYCLE / "manifest.json").read_text() for store in ("one", "two")]
    assert json.loads(texts[0]) == json.loads(texts[1])
    for text in texts:
        assert "delivery" not in text
        assert not [key for key in _keys_of(json.loads(text)) if "deliver" in key]


def test_identity_is_unchanged_when_another_mirror_delivers_a_file_again(tmp_path: Path) -> None:
    repository = RealUpsertRepository()
    first = _deliver(tmp_path, {"srv-a": "ok", "srv-b": "ok"}, repository)
    identity = copy.deepcopy(first.metadata["source_object_identity"])
    persisted = json.loads((tmp_path / "raw" / "IFS" / CYCLE / "manifest.json").read_text())
    assert persisted["metadata"]["source_object_identity"] == identity
    (tmp_path / bundle(3)).unlink()

    second = _deliver(tmp_path, {"srv-a": {3: "404"}, "srv-b": "ok"}, repository)

    assert second.metadata["source_object_identity"] == identity
    persisted = json.loads((tmp_path / "raw" / "IFS" / CYCLE / "manifest.json").read_text())
    assert persisted["metadata"]["source_object_identity"] == identity
    assert read_sidecar(tmp_path)["files"] == {
        bundle(0): record("srv-a", same_bytes(0)),
        bundle(3): record("srv-b", same_bytes(3)),
        bundle(6): record("srv-a", same_bytes(6)),
    }


# --- 2.8 labels only, on the real path ---------------------------------------------------------------------


def test_real_path_records_and_reports_labels_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IFS_FORECAST_END_HOUR", "6")
    first = Mirror(blob=GRIB_BLOB, answers={"-3h-": Answer(404)})
    second = Mirror(blob=GRIB_BLOB)
    try:
        sleeps: list[float] = []
        adapter = build_adapter(tmp_path, {"srv-a": first.base_url, "srv-b": second.base_url}, sleeps=sleeps)
        adapter.availability_checker = lambda _url: True
        patch_cli_adapter(monkeypatch, adapter)

        summary = cli_module._download_ifs(CYCLE)

        assert summary["status"] == "raw_complete"
        assert second.count(".index") == 1  # srv-b was asked for f003 only
        content = GRIB_BLOB[:100]  # the 2t range of the served object
        expected = {0: "srv-a", 3: "srv-b", 6: "srv-a"}
        for hour in HOURS:
            assert adapter.object_store.read_bytes(bundle(hour)) == content
        assert read_sidecar(tmp_path)["files"] == {
            bundle(hour): record(source, content) for hour, source in expected.items()
        }
        raw = sidecar_path(tmp_path).read_bytes()
        for leak in (b"127.0.0.1", b"?", b"http"):
            assert leak not in raw
        for mirror in (first, second):
            assert f":{mirror.server.server_address[1]}".encode() not in raw
        assert summary["delivered_by"] == {"srv-a": 2, "srv-b": 1}
        assert set(summary["delivered_by"]) == set(adapter.config.sources())
        printed = json.dumps(summary, sort_keys=True)
        assert "127.0.0.1" not in printed
        assert sleeps == []
    finally:
        first.close()
        second.close()


# --- 2.9 the CLI's success JSON -------------------------------------------------------------------------------


def test_cli_counts_distinct_files_per_mirror_and_nothing_on_a_complete_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IFS_FORECAST_END_HOUR", "6")
    adapter = scripted(
        tmp_path,
        Script({"srv-a": {3: "404"}, "srv-b": "ok"}),
        repository=RealUpsertRepository(),
        variables=("2t", "2d"),
    )
    patch_cli_adapter(monkeypatch, adapter)

    summary = cli_module._download_ifs(CYCLE)

    assert set(summary) == SUCCESS_KEYS
    assert summary["status"] == "raw_complete"
    assert summary["files"] == 2 * len(HOURS)  # manifest entries, one per variable
    assert summary["delivered_by"] == {"srv-a": 2, "srv-b": 1}  # files, not results
    assert summary["total_bytes_written"] == sum(
        len(delivered(source, hour)) for hour, source in ((0, "srv-a"), (3, "srv-b"), (6, "srv-a"))
    )

    again = cli_module._download_ifs(CYCLE)

    assert set(again) == SUCCESS_KEYS
    assert again["status"] == "already_done"
    assert again["files"] == 2 * len(HOURS)
    assert again["delivered_by"] == {}


def test_cli_failed_download_still_prints_no_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("IFS_FORECAST_END_HOUR", "6")
    adapter = scripted(tmp_path, Script({"srv-a": {3: "404"}, "srv-b": {3: "404"}}))
    patch_cli_adapter(monkeypatch, adapter)

    with pytest.raises(SystemExit) as excinfo:
        cli_module._download_ifs(CYCLE)

    captured = capsys.readouterr()
    assert excinfo.value.code == 1
    assert captured.out == ""
    assert "Download failed for IFS" in captured.err


# --- 2.10 the record does not depend on the progress file -------------------------------------------------------


def test_record_goes_on_when_the_progress_file_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    progress_writes = patch_progress_write(monkeypatch, on_write=1, error=OSError(28, "injected: no space left"))
    adapter = scripted(tmp_path, Script({"srv-a": {3: "404"}, "srv-b": "ok"}))

    _manifest, result = run(adapter, cycle=RESUME_CYCLE)

    assert result.status == "raw_complete"
    assert len(progress_writes) == 1  # the progress file failed on its first write and stopped recording
    expected = {0: "srv-a", 3: "srv-b", 6: "srv-a"}
    assert read_sidecar(tmp_path, RESUME_CYCLE)["files"] == {
        bundle(hour, RESUME_CYCLE): record(source, delivered(source, hour)) for hour, source in expected.items()
    }


@pytest.mark.parametrize("damage", ["deleted", "emptied"])
def test_raw_complete_cycle_records_a_file_it_fetches_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    repository = RealUpsertRepository()
    run(scripted(tmp_path, Script({"srv-a": "ok", "srv-b": "ok"}), repository=repository))
    assert cycle_row_status(repository) == "raw_complete"
    first = read_sidecar(tmp_path)
    if damage == "deleted":
        (tmp_path / bundle(3)).unlink()
    else:
        (tmp_path / bundle(3)).write_bytes(b"")
    calls = watch_store(monkeypatch, (PROGRESS_KEY,))
    adapter = scripted(tmp_path, Script({"srv-a": {3: "404"}, "srv-b": "ok"}), repository=repository)

    _manifest, result = run(adapter)

    assert result.status == "raw_complete"
    assert sources_by_key(result) == {bundle(3): "srv-b"}
    assert calls == []  # no progress file on a raw_complete cycle
    assert read_sidecar(tmp_path)["files"] == {
        bundle(0): first["files"][bundle(0)],
        bundle(3): record("srv-b", delivered("srv-b", 3)),
        bundle(6): first["files"][bundle(6)],
    }


def cycle_row_status(repository: FakeMetRepository) -> str:
    (row,) = repository.cycles.values()
    return str(row["status"])


# --- 2.12 the early returns neither read nor write the sidecar (control) -------------------------------------------


@pytest.mark.parametrize("sidecar", ["absent", "present"])
def test_pass_over_a_complete_cycle_does_not_touch_the_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sidecar: str
) -> None:
    repository = RealUpsertRepository()
    run(scripted(tmp_path, Script({"srv-a": "ok", "srv-b": "ok"}), repository=repository))
    sidecar_path(tmp_path).unlink(missing_ok=True)
    before = None
    if sidecar == "present":
        before = _document()  # compact JSON: a rewrite, even of the same content, would show
        seed_sidecar(tmp_path, before)
    calls = watch_store(monkeypatch, (SIDECAR_KEY,))
    script = Script({"srv-a": "ok", "srv-b": "ok"})

    _manifest, result = run(scripted(tmp_path, script, repository=repository))

    assert result.status == "already_done"
    assert script.calls == []
    assert calls == []
    if before is None:
        assert not sidecar_path(tmp_path).exists()
    else:
        assert sidecar_path(tmp_path).read_bytes() == before


def test_verify_only_pass_of_a_recorded_unfinished_cycle_does_not_touch_the_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = new_resume_adapter(tmp_path)
    hours = [0, 3, 6]
    manifest = stage_stored_bundles(adapter, hours, hours)
    write_progress(
        adapter,
        progress_document(manifest, {resume_bundle_key(hour): record_for(resume_payload(hour)) for hour in hours}),
    )
    sidecar_key = f"raw/IFS/{RESUME_CYCLE}/{SIDECAR_NAME}"
    calls = watch_store(monkeypatch, (sidecar_key,))
    adapter.downloader = Script({})

    result = adapter.download_plan(manifest)

    assert result.status == "raw_complete"
    assert {file.status for file in result.files} == {"already_done"}
    assert calls == []
    assert not sidecar_path(tmp_path, RESUME_CYCLE).exists()
