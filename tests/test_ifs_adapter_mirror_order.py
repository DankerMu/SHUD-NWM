"""A mirror that exhausted its network retries is tried last for the rest of the command (#3535).

Contract: ``openspec/changes/archive/2026-12-07-order-failed-ifs-mirrors-last`` (design.md, tasks.md).
#3554 (``openspec/changes/archive/2026-12-07-ask-ecmwf-last-and-listed-ifs-mirrors-once``): ``ecmwf`` is asked
last, listed or not, and a listed mirror gets one attempt per later file.
Most tests inject a scripted ``downloader`` that records every call as ``(mirror, forecast hour)``;
one test runs the real path against local ``Mirror`` servers on 127.0.0.1. Adapters come from
``build_adapter`` of ``tests/test_ifs_adapter_http_status.py`` (fixed clock, recorded sleeps, no
real sleep); the imported autouse fixture keeps requests on 127.0.0.1 and empties the cooldown
table before and after every test.
"""

from __future__ import annotations

import functools
import importlib
import logging
import re
from collections.abc import Callable
from dataclasses import replace
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlparse

import pytest

from tests.test_ifs_adapter_http_status import (
    COOLDOWN,
    CYCLE,
    GRIB_BLOB,
    NOW,
    _isolated_network_env_and_cooldowns,  # noqa: F401 - the autouse isolation fixture, applied here too
    build_adapter,
    cooldowns,
    cycle_row,
    discover,
    entry_for,
)
from tests.test_ifs_adapter_read_timeout import Mirror, run_capped

ifs_module = importlib.import_module("workers.data_adapters.ifs_adapter")

IFSAdapter = ifs_module.IFSAdapter
IFSAdapterError = ifs_module.IFSAdapterError
NetworkDownloadError = ifs_module.NetworkDownloadError
RateLimitedError = ifs_module.RateLimitedError
CdoClipError = ifs_module.CdoClipError
DownloadedPayload = ifs_module.DownloadedPayload

LISTING_PHRASE = "tried last for the rest of this command"
MAX_RETRIES = 2
ATTEMPTS = 1 + MAX_RETRIES
# The scripted downloader never builds a client, so the routes build_adapter installs are never used.
UNUSED_ROUTE = "http://127.0.0.1:9"
_HOUR_RE = re.compile(r"\.f(\d{3})\.")


def http_error(status: int) -> HTTPError:
    return HTTPError("https://mirror.invalid/data.grib2", status, f"status {status}", Message(), None)


class Script:
    """Scripted mirrors: ``outcomes[mirror]`` is one outcome for every file or ``{hour: outcome}`` ("ok" if absent).

    Outcomes: ``ok``, ``net`` (an unclassified error, retried), ``404`` / ``403`` / ``429`` / ``503``
    (urllib ``HTTPError``), ``cdo`` (``CdoClipError``), ``oversize`` (a payload above the size limit).
    """

    def __init__(self, outcomes: dict[str, str | dict[int, str]]) -> None:
        self.outcomes = outcomes
        self.calls: list[tuple[str, int]] = []

    def __call__(self, url: str) -> bytes | Any:
        parsed = urlparse(url)
        match = _HOUR_RE.search(parsed.path)
        assert match is not None, url
        source, hour = parsed.netloc, int(match.group(1))
        self.calls.append((source, hour))
        spec = self.outcomes[source]
        outcome = spec if isinstance(spec, str) else spec.get(hour, "ok")
        if outcome == "ok":
            return b"GRIB " + f"{source} f{hour:03d}".encode() + b" 7777"
        if outcome == "net":
            raise TimeoutError(f"read timed out ({source})")
        if outcome in ("404", "403", "429", "503"):
            raise http_error(int(outcome))
        if outcome == "cdo":
            raise CdoClipError("cdo failed")
        if outcome == "oversize":
            return DownloadedPayload(content=b"GRIB", checksum="0" * 64, bytes_written=10**12)
        raise AssertionError(f"unknown outcome {outcome!r}")

    def walk(self, hour: int) -> list[str]:
        """The mirrors asked for one file, in the order they were first asked."""
        walked: list[str] = []
        for source, seen_hour in self.calls:
            if seen_hour == hour and source not in walked:
                walked.append(source)
        return walked

    def attempts(self, source: str, hour: int | None = None) -> int:
        return sum(1 for seen, seen_hour in self.calls if seen == source and (hour is None or seen_hour == hour))


def scripted_adapter(
    tmp_path: Path, sources: tuple[str, ...], script: Script, *, sleeps: list[float] | None = None
) -> IFSAdapter:
    adapter = build_adapter(
        tmp_path,
        {source: UNUSED_ROUTE for source in sources},
        sleeps=sleeps if sleeps is not None else [],
        max_retries=MAX_RETRIES,
    )
    adapter.downloader = script
    assert adapter.config.sources() == sources
    return adapter


def moving_clock(adapter: IFSAdapter) -> dict[str, float]:
    now = {"t": NOW}
    adapter.clock = lambda: now["t"]
    return now


# --- 2.1 / 2.2: a failing first mirror costs its retries once per command, not once per file ---------


@pytest.mark.parametrize("hours", [[0, 3, 6], [0, 3, 6, 9, 12, 15]], ids=["3-files", "6-files"])
def test_failed_mirror_is_asked_for_the_first_file_only(tmp_path: Path, hours: list[int]) -> None:
    script = Script({"srv-a": "net", "srv-b": "ok"})
    sleeps: list[float] = []
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b"), script, sleeps=sleeps)

    result = adapter.download_plan(adapter.build_manifest(CYCLE, forecast_hours=hours))

    assert result.status == "raw_complete"
    assert [file.status for file in result.files] == ["downloaded"] * len(hours)
    assert cycle_row(adapter)["status"] == "raw_complete"
    assert script.walk(hours[0]) == ["srv-a", "srv-b"]
    assert script.attempts("srv-a", hours[0]) == ATTEMPTS
    for hour in hours[1:]:
        assert script.walk(hour) == ["srv-b"], hour
    # The same for 3 and 6 files: the retries of the dead mirror are spent on the first file only.
    assert script.attempts("srv-a") == ATTEMPTS
    assert script.attempts("srv-b") == len(hours)
    assert sleeps == [1.0, 2.0]
    assert cooldowns() == {}


def _index_path(hour: int) -> str:
    return f"/20261206/00z/ifs/0p25/oper/20261206000000-{hour}h-oper-fc.index"


def test_real_path_silent_mirror_gets_requests_for_the_first_file_only(tmp_path: Path) -> None:
    # Real path: ecmwf-opendata -> multiurl -> requests against 127.0.0.1. The first mirror never
    # answers any .index GET (read timeout 0.5 s); max_retries=1, so it costs 2 x 0.5 s per file it is asked.
    silent_counts: list[int] = []
    for size in (3, 6):
        hours = [3 * step for step in range(size)]
        silent = Mirror(blob=GRIB_BLOB, silent_paths=tuple(_index_path(hour) for hour in hours))
        healthy = Mirror(blob=GRIB_BLOB)
        try:
            sleeps: list[float] = []
            adapter = build_adapter(
                tmp_path / f"{size}-files",
                {"srv-a": silent.base_url, "srv-b": healthy.base_url},
                sleeps=sleeps,
                max_retries=1,
            )
            manifest = adapter.build_manifest(CYCLE, forecast_hours=hours)

            # Generous cap: on the unmodified adapter every file waits on the silent mirror.
            outcome, _elapsed = run_capped(functools.partial(adapter.download_plan, manifest), cap=30.0)

            assert "error" not in outcome, repr(outcome)
            result = outcome["value"]
            assert result.status == "raw_complete"
            assert [file.status for file in result.files] == ["downloaded"] * size
            silent_paths = [path for _method, path, _range in silent.requests]
            assert silent_paths == [_index_path(0)] * (1 + adapter.config.max_retries)
            assert healthy.count(".index") == size
            assert sleeps == [1.0]
            assert cooldowns() == {}
            silent_counts.append(len(silent.requests))
        finally:
            silent.close()
            healthy.close()
    assert silent_counts[0] == silent_counts[1]


# --- 2.3 - 2.6: walk order -------------------------------------------------------------------------


def test_listed_mirror_is_still_tried_and_delivers_when_the_others_fail(tmp_path: Path) -> None:
    script = Script({"srv-a": {0: "net", 3: "ok"}, "srv-b": {0: "ok", 3: "net"}})
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b"), script)

    result = adapter.download_plan(adapter.build_manifest(CYCLE, forecast_hours=[0, 3]))

    assert result.status == "raw_complete"
    assert [file.status for file in result.files] == ["downloaded", "downloaded"]
    assert script.walk(0) == ["srv-a", "srv-b"]
    assert script.walk(3) == ["srv-b", "srv-a"]
    assert script.attempts("srv-b", 3) == ATTEMPTS
    assert script.attempts("srv-a", 3) == 1
    assert adapter.object_store.read_bytes(result.files[1].local_key) == b"GRIB srv-a f003 7777"


def test_listed_mirror_that_delivers_stays_listed(tmp_path: Path) -> None:
    script = Script({"srv-a": {0: "net"}, "srv-b": {3: "404"}})
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b"), script)

    result = adapter.download_plan(adapter.build_manifest(CYCLE, forecast_hours=[0, 3, 6]))

    assert result.status == "raw_complete"
    assert script.walk(0) == ["srv-a", "srv-b"]
    assert script.walk(3) == ["srv-b", "srv-a"]  # srv-a delivered file 2 ...
    assert script.walk(6) == ["srv-b"]  # ... and is still asked after srv-b on file 3
    assert adapter._network_failed_sources == ["srv-a"]


def test_listed_mirrors_are_walked_in_the_order_they_were_listed(tmp_path: Path) -> None:
    script = Script(
        {
            "srv-a": {0: "404", 3: "net", 6: "net"},
            "srv-b": {0: "net", 6: "net"},
            "srv-c": {6: "net"},
        }
    )
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b", "srv-c"), script)

    result = adapter.download_plan(adapter.build_manifest(CYCLE, forecast_hours=[0, 3, 6]))

    assert script.walk(0) == ["srv-a", "srv-b", "srv-c"]
    assert script.walk(3) == ["srv-a", "srv-c"]  # srv-b listed: not reached, srv-c delivered
    assert script.walk(6) == ["srv-c", "srv-b", "srv-a"]
    # #3554 R2: the listed srv-a and srv-b get one attempt, the unlisted srv-c its retries.
    assert [script.attempts(source, 6) for source in ("srv-a", "srv-b", "srv-c")] == [1, 1, ATTEMPTS]
    assert result.status == "failed_download"
    assert [file.status for file in result.files] == ["downloaded", "downloaded", "failed"]
    assert result.files[2].error_code == "NETWORK_ERROR"
    assert adapter._network_failed_sources == ["srv-b", "srv-a", "srv-c"]


PRODUCTION_SOURCES = ("aws", "azure", "google", "ecmwf")


def test_ecmwf_is_asked_last_after_every_cloud_mirror_is_listed(tmp_path: Path) -> None:
    # #3554 task 2.1. (a) The cloud mirrors keep failing: each is asked once more, ecmwf last delivers.
    cloud = ("aws", "azure", "google")
    still_dead = Script({"aws": "net", "azure": "net", "google": "net", "ecmwf": "ok"})
    sleeps: list[float] = []
    adapter = scripted_adapter(tmp_path / "dead", PRODUCTION_SOURCES, still_dead, sleeps=sleeps)

    result = adapter.download_plan(adapter.build_manifest(CYCLE, forecast_hours=[0, 3]))

    assert result.status == "raw_complete"
    assert still_dead.walk(0) == list(PRODUCTION_SOURCES)
    assert [still_dead.attempts(source, 0) for source in cloud] == [ATTEMPTS] * 3
    assert still_dead.walk(3) == ["aws", "azure", "google", "ecmwf"]
    assert [still_dead.attempts(source, 3) for source in cloud] == [1, 1, 1]
    assert still_dead.attempts("ecmwf", 3) == 1
    assert adapter.object_store.read_bytes(result.files[1].local_key) == b"GRIB ecmwf f003 7777"
    assert sleeps == [1.0, 2.0] * 3  # the backoffs of file 1 only
    assert adapter._network_failed_sources == list(cloud)
    assert cooldowns() == {}

    # (b) Fresh adapter, same file 1; on file 2 aws has recovered: it is asked first, once, and ecmwf not at all.
    # build_adapter sets preferred_source="aws", fallback_sources=("azure", "google", "ecmwf") explicitly.
    script = Script({"aws": {0: "net"}, "azure": {0: "net"}, "google": {0: "net"}, "ecmwf": "ok"})
    adapter = scripted_adapter(tmp_path / "recovered", PRODUCTION_SOURCES, script)
    assert (adapter.config.preferred_source, adapter.config.fallback_sources) == ("aws", ("azure", "google", "ecmwf"))

    result = adapter.download_plan(adapter.build_manifest(CYCLE, forecast_hours=[0, 3]))

    assert result.status == "raw_complete"
    assert script.walk(0) == list(PRODUCTION_SOURCES)
    assert [script.attempts(source, 0) for source in ("aws", "azure", "google")] == [ATTEMPTS] * 3
    assert script.walk(3) == ["aws"]
    assert script.attempts("aws", 3) == 1
    assert script.attempts("ecmwf", 3) == 0
    assert adapter.object_store.read_bytes(result.files[1].local_key) == b"GRIB aws f003 7777"
    assert adapter._network_failed_sources == ["aws", "azure", "google"]


def test_every_mirror_failing_is_network_error_and_the_next_file_walks_the_listing_order(tmp_path: Path) -> None:
    script = Script({source: "net" for source in PRODUCTION_SOURCES})
    adapter = scripted_adapter(tmp_path, PRODUCTION_SOURCES, script)
    manifest = adapter.build_manifest(CYCLE, forecast_hours=[0, 3])

    result = adapter.download_plan(manifest)

    assert result.status == "failed_download"
    assert result.files[0].error_code == "NETWORK_ERROR"
    assert cycle_row(adapter)["error_code"] == "NETWORK_ERROR"
    assert script.walk(0) == list(PRODUCTION_SOURCES)
    assert [script.attempts(source, 0) for source in PRODUCTION_SOURCES] == [ATTEMPTS] * 4
    assert adapter._network_failed_sources == list(adapter.config.sources())

    with pytest.raises(NetworkDownloadError):
        adapter._download_entry(manifest.entries[1])

    assert script.walk(3) == adapter._network_failed_sources
    # #3554 R2: every mirror is listed on file 2, so each gets one attempt.
    assert [script.attempts(source, 3) for source in PRODUCTION_SOURCES] == [1] * 4
    assert cooldowns() == {}


def test_listing_order_differs_from_the_configured_order_when_mirrors_fail_in_turn(tmp_path: Path) -> None:
    # Behavioural variant of the second half of 2.6: the listing order is not the configured order.
    script = Script(
        {
            "aws": {0: "404", 3: "net", 6: "net"},
            "azure": "net",
            "google": "net",
            "ecmwf": {3: "net", 6: "net"},
        }
    )
    adapter = scripted_adapter(tmp_path, PRODUCTION_SOURCES, script)

    result, _retries = adapter._download_entry(entry_for(0))
    listed_after_first = list(getattr(adapter, "_network_failed_sources", []))
    with pytest.raises(NetworkDownloadError) as excinfo:
        adapter._download_entry(entry_for(3))
    listed_after_second = list(getattr(adapter, "_network_failed_sources", []))
    with pytest.raises(NetworkDownloadError):
        adapter._download_entry(entry_for(6))

    assert result.status == "downloaded"
    assert script.walk(0) == ["aws", "azure", "google", "ecmwf"]
    # #3554 R1: ecmwf, unlisted on file 2, is still asked after the listed azure and google.
    assert script.walk(3) == ["aws", "azure", "google", "ecmwf"]
    assert excinfo.value.error_code == "NETWORK_ERROR"
    # #3554 R2: the unlisted aws and ecmwf get their retries, the listed azure and google one attempt.
    assert [script.attempts(source, 3) for source in PRODUCTION_SOURCES] == [ATTEMPTS, 1, 1, ATTEMPTS]
    assert script.walk(6) == ["azure", "google", "aws", "ecmwf"]
    assert [script.attempts(source, 6) for source in PRODUCTION_SOURCES] == [1] * 4
    assert listed_after_first == ["azure", "google"]
    assert listed_after_second == ["azure", "google", "aws", "ecmwf"]
    assert script.walk(6) == listed_after_second
    assert cooldowns() == {}


# --- #3554 2.3 - 2.6, 2.9: ecmwf last, one attempt on a listed mirror --------------------------------


def test_listed_ecmwf_stays_last_and_is_asked_once(tmp_path: Path) -> None:
    # ecmwf is listed first (file 1), aws second (file 2); on file 3 every mirror fails.
    script = Script(
        {
            "aws": {0: "404", 3: "net", 6: "net"},
            "azure": {0: "404", 3: "404", 6: "net"},
            "google": {0: "404", 3: "404", 6: "net"},
            "ecmwf": {0: "net", 3: "404", 6: "net"},
        }
    )
    adapter = scripted_adapter(tmp_path, PRODUCTION_SOURCES, script)

    for hour in (0, 3, 6):
        with pytest.raises(NetworkDownloadError):
            adapter._download_entry(entry_for(hour))

    assert script.walk(0) == list(PRODUCTION_SOURCES)
    assert script.walk(3) == list(PRODUCTION_SOURCES)
    assert script.attempts("ecmwf", 3) == 1
    assert script.walk(6) == ["azure", "google", "aws", "ecmwf"]
    assert {source: script.attempts(source, 6) for source in PRODUCTION_SOURCES} == {
        "aws": 1,
        "azure": ATTEMPTS,
        "google": ATTEMPTS,
        "ecmwf": 1,
    }
    assert adapter._network_failed_sources == ["ecmwf", "aws", "azure", "google"]
    assert cooldowns() == {}


def test_listed_mirror_gets_one_attempt_without_backoff(tmp_path: Path) -> None:
    script = Script({"srv-a": "net", "srv-b": {0: "ok", 3: "404"}})
    sleeps: list[float] = []
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b"), script, sleeps=sleeps)

    result = adapter.download_plan(adapter.build_manifest(CYCLE, forecast_hours=[0, 3]))

    assert script.attempts("srv-a", 0) == ATTEMPTS
    assert script.walk(3) == ["srv-b", "srv-a"]
    assert script.attempts("srv-a", 3) == 1
    assert sleeps == [1.0, 2.0]  # file 1's backoffs; none after the single attempt on file 2
    assert result.status == "failed_download"
    assert [file.status for file in result.files] == ["downloaded", "failed"]
    assert result.files[1].error_code == "NETWORK_ERROR"
    assert cycle_row(adapter)["error_code"] == "NETWORK_ERROR"
    assert result.retry_count == MAX_RETRIES  # file 1's retries; file 2 adds 0

    with pytest.raises(NetworkDownloadError) as excinfo:
        adapter._download_entry(entry_for(3))

    assert excinfo.value.attempts == 0
    assert script.attempts("srv-a", 3) == 2
    assert sleeps == [1.0, 2.0]
    assert cooldowns() == {}


def test_listed_mirror_delivers_on_its_single_attempt_and_stays_listed(tmp_path: Path) -> None:
    script = Script({"srv-a": {0: "net", 3: "ok", 6: "net"}, "srv-b": {0: "ok", 3: "404", 6: "404"}})
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b"), script)
    adapter._download_entry(entry_for(0))

    result, retries = adapter._download_entry(entry_for(3))

    assert result.status == "downloaded"
    assert retries == 0
    assert adapter.object_store.read_bytes(entry_for(3).local_key) == b"GRIB srv-a f003 7777"
    assert script.walk(3) == ["srv-b", "srv-a"]
    assert script.attempts("srv-a", 3) == 1
    assert adapter._network_failed_sources == ["srv-a"]

    with pytest.raises(NetworkDownloadError):
        adapter._download_entry(entry_for(6))

    assert script.walk(6) == ["srv-b", "srv-a"]
    assert script.attempts("srv-a", 6) == 1
    assert adapter._network_failed_sources == ["srv-a"]


@pytest.mark.parametrize(
    ("status", "error_class", "error_code"),
    [
        ("429", RateLimitedError, "RATE_LIMITED"),
        ("503", RateLimitedError, "RATE_LIMITED"),
        ("404", ifs_module.FileUnavailableError, "HTTP_404"),
        ("403", ifs_module.ForbiddenSourceError, "HTTP_403"),
    ],
)
def test_classified_answer_on_the_single_attempt_is_handled_as_for_any_mirror(
    tmp_path: Path, status: str, error_class: type[Exception], error_code: str
) -> None:
    # srv-b answers 403, the lowest line of the final-error table, so srv-a's answer decides the code.
    script = Script({"srv-a": {0: "net", 3: status, 6: "ok"}, "srv-b": {0: "ok", 3: "403", 6: "403"}})
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b"), script)
    adapter._download_entry(entry_for(0))
    assert cooldowns() == {}

    with pytest.raises(error_class) as excinfo:
        adapter._download_entry(entry_for(3))

    assert excinfo.value.error_code == error_code
    assert script.walk(3) == ["srv-b", "srv-a"]
    assert script.attempts("srv-a", 3) == 1
    assert adapter._network_failed_sources == ["srv-a"]
    if status in ("429", "503"):
        assert cooldowns() == {"srv-a": NOW + COOLDOWN}
        # Cooling and listed: no request while it cools; the file counts as rate limited.
        with pytest.raises(RateLimitedError) as cooling:
            adapter._download_entry(entry_for(6))
        assert cooling.value.error_code == "RATE_LIMITED"
        assert script.attempts("srv-a", 6) == 0
    else:
        assert cooldowns() == {}


def test_listings_leave_config_identity_discovery_and_the_warning_count_unchanged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=ifs_module.LOGGER.name)
    # Listing order google, ecmwf, aws, azure differs from the configured order; listed mirrors fail again on file 3.
    script = Script(
        {
            "aws": {0: "404", 3: "net", 6: "net"},
            "azure": {0: "404", 3: "net", 6: "net"},
            "google": "net",
            "ecmwf": "net",
        }
    )
    adapter = scripted_adapter(tmp_path / "listed", PRODUCTION_SOURCES, script)
    sources_before = adapter.config.sources()
    policy_before = adapter.source_policy_identity(CYCLE, [0, 3, 6])

    for hour in (0, 3, 6):
        with pytest.raises(NetworkDownloadError):
            adapter._download_entry(entry_for(hour))

    assert adapter._network_failed_sources == ["google", "ecmwf", "aws", "azure"]
    assert adapter.config.sources() == sources_before
    assert adapter.source_policy_identity(CYCLE, [0, 3, 6]) == policy_before
    messages = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    listing = [message for message in messages if LISTING_PHRASE in message]
    assert listing == [
        f"IFS source google exhausted its retries on {entry_for(0).local_key}; {LISTING_PHRASE}",
        f"IFS source ecmwf exhausted its retries on {entry_for(0).local_key}; {LISTING_PHRASE}",
        f"IFS source aws exhausted its retries on {entry_for(3).local_key}; {LISTING_PHRASE}",
        f"IFS source azure exhausted its retries on {entry_for(3).local_key}; {LISTING_PHRASE}",
    ]
    per_failure = [message for message in messages if "trying next mirror" in message]
    assert len(per_failure) == 2 + 4 + 4

    # Discovery on the listed instance probes exactly as on a fresh one: configured order, one probe each.
    outcomes = {"aws": "net", "azure": "net", "google": "net", "ecmwf": "ok"}
    probes: list[str] = []
    adapter.availability_checker = _recording_checker(outcomes, probes)
    fresh = scripted_adapter(tmp_path / "fresh", PRODUCTION_SOURCES, Script({s: "ok" for s in PRODUCTION_SOURCES}))
    fresh_probes: list[str] = []
    fresh.availability_checker = _recording_checker(outcomes, fresh_probes)

    assert discover(adapter).available is True
    assert discover(fresh).available is True
    assert probes == fresh_probes == list(PRODUCTION_SOURCES)
    assert adapter._network_failed_sources == ["google", "ecmwf", "aws", "azure"]
    assert cooldowns() == {}


# --- 2.9: log ----------------------------------------------------------------------------------------


def test_one_listing_warning_per_mirror_and_the_per_failure_warning_stays(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=ifs_module.LOGGER.name)
    script = Script({"srv-a": "net", "srv-b": {0: "ok", 3: "net"}})
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b"), script)

    adapter._download_entry(entry_for(0))  # srv-a listed
    with pytest.raises(NetworkDownloadError):
        adapter._download_entry(entry_for(3))  # srv-b listed; srv-a fails again while already listed

    assert script.walk(3) == ["srv-b", "srv-a"]
    messages = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    listing = [message for message in messages if LISTING_PHRASE in message]
    assert len(listing) == 2, listing
    assert listing == [
        f"IFS source srv-a exhausted its retries on {entry_for(0).local_key}; {LISTING_PHRASE}",
        f"IFS source srv-b exhausted its retries on {entry_for(3).local_key}; {LISTING_PHRASE}",
    ]
    for message in listing:
        assert "rate limit" not in message.lower()
        assert "cooldown" not in message.lower()
    per_failure = [message for message in messages if "trying next mirror" in message]
    assert per_failure == [
        f"IFS source srv-a failed for {entry_for(0).local_key}; trying next mirror",
        f"IFS source srv-b failed for {entry_for(3).local_key}; trying next mirror",
        f"IFS source srv-a failed for {entry_for(3).local_key}; trying next mirror",
    ]


# --- 2.7: what does not list a mirror (control) -------------------------------------------------------

PROPAGATING = {
    "checksum": "CHECKSUM_MISMATCH",
    "oversize": "FILE_TOO_LARGE",
    "store": "IFS_ADAPTER_ERROR",
    "cdo": "CDO_CLIP_FAILED",
}


@pytest.mark.parametrize("failure", ["404", "403", "429", "503", *PROPAGATING])
def test_other_failures_do_not_move_the_mirror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    first_outcome = failure if failure in ("404", "403", "429", "503", "cdo", "oversize") else "ok"
    script = Script({"srv-a": {0: first_outcome}, "srv-b": "ok"})
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b"), script)
    now = moving_clock(adapter)
    entry = entry_for(0)
    if failure == "checksum":
        entry = replace(entry, expected_checksum="0" * 64)
    if failure == "store":
        # LocalObjectStore is a frozen dataclass: patch the class for this test only.
        store_class = type(adapter.object_store)
        write = store_class.write_bytes_atomic
        refused: list[str] = []

        def refuse_first_write(store: Any, key: str, payload: bytes) -> Any:
            if not refused:
                refused.append(key)
                raise OSError("disk full")
            return write(store, key, payload)

        monkeypatch.setattr(store_class, "write_bytes_atomic", refuse_first_write)

    if failure in PROPAGATING:
        with pytest.raises(IFSAdapterError) as excinfo:
            adapter._download_entry(entry)
        assert excinfo.value.error_code == PROPAGATING[failure]
        assert script.walk(0) == ["srv-a"]
    else:
        result, _retries = adapter._download_entry(entry)
        assert result.status == "downloaded"
        assert script.walk(0) == ["srv-a", "srv-b"]
    assert script.attempts("srv-a", 0) == 1
    assert getattr(adapter, "_network_failed_sources", []) == []

    adapter._download_entry(entry_for(3))

    if failure in ("429", "503"):
        assert script.walk(3) == ["srv-b"]  # cooling: skipped wherever it stands
        assert cooldowns() == {"srv-a": NOW + COOLDOWN}
        now["t"] += COOLDOWN + 1
        adapter._download_entry(entry_for(6))
        assert script.walk(6) == ["srv-a"]  # its configured place once the cooldown has passed
    else:
        assert script.walk(3) == ["srv-a"]
        assert cooldowns() == {}


# --- 2.8: apart from the cooldown (control) ------------------------------------------------------------


def test_network_failure_writes_no_cooldown_and_a_listed_mirror_is_not_rate_limited(tmp_path: Path) -> None:
    script = Script({"srv-a": {0: "net", 3: "404"}, "srv-b": {0: "ok", 3: "404"}})
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b"), script)

    result = adapter.download_plan(adapter.build_manifest(CYCLE, forecast_hours=[0, 3]))

    assert cooldowns() == {}
    assert result.status == "failed_download"
    assert [file.status for file in result.files] == ["downloaded", "failed"]
    assert result.files[1].error_code == "HTTP_404"
    assert cycle_row(adapter)["error_code"] == "HTTP_404"
    assert sorted(script.walk(3)) == ["srv-a", "srv-b"]
    assert script.attempts("srv-a", 3) == script.attempts("srv-b", 3) == 1


def _cool_a_listed_mirror(tmp_path: Path) -> tuple[Script, IFSAdapter, dict[str, float]]:
    """srv-a fails f000 with network errors (listed), then cools; on f003 srv-b answers 404 while srv-a cools."""
    script = Script({"srv-a": {0: "net"}, "srv-b": {3: "404", 6: "net"}})
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b"), script)
    now = moving_clock(adapter)
    adapter._download_entry(entry_for(0))
    assert cooldowns() == {}
    ifs_module._IFS_SOURCE_COOLDOWN_UNTIL["srv-a"] = NOW + 100.0

    # The walk reaches the cooling, listed srv-a: it is skipped and counts as rate limited.
    with pytest.raises(RateLimitedError) as excinfo:
        adapter._download_entry(entry_for(3))

    assert excinfo.value.error_code == "RATE_LIMITED"
    assert script.walk(3) == ["srv-b"]
    assert script.attempts("srv-a", 3) == 0
    now["t"] = NOW + 101.0
    return script, adapter, now


def test_cooling_listed_mirror_is_skipped_while_cooling_and_tried_after(tmp_path: Path) -> None:
    script, adapter, _now = _cool_a_listed_mirror(tmp_path)

    result, _retries = adapter._download_entry(entry_for(6))

    assert result.status == "downloaded"
    assert "srv-a" in script.walk(6)
    assert adapter.object_store.read_bytes(entry_for(6).local_key) == b"GRIB srv-a f006 7777"


def test_cooling_listed_mirror_is_walked_last_once_the_cooldown_has_passed(tmp_path: Path) -> None:
    # New behaviour (rule 3): red on the unmodified adapter, where srv-a is asked first again.
    script, adapter, _now = _cool_a_listed_mirror(tmp_path)

    adapter._download_entry(entry_for(6))

    assert script.walk(6) == ["srv-b", "srv-a"]


# --- 2.12: scope (control) ------------------------------------------------------------------------------


def test_new_instance_starts_from_the_configured_order(tmp_path: Path) -> None:
    script = Script({"srv-a": {0: "net"}, "srv-b": "ok"})
    adapter = scripted_adapter(tmp_path / "first", ("srv-a", "srv-b"), script)
    sources_before = adapter.config.sources()
    policy_before = adapter.source_policy_identity(CYCLE, [0, 3])
    adapter._download_entry(entry_for(0))

    assert adapter.config.sources() == sources_before
    assert adapter.source_policy_identity(CYCLE, [0, 3]) == policy_before

    fresh_script = Script({"srv-a": {3: "net"}, "srv-b": "ok"})
    fresh = scripted_adapter(tmp_path / "second", ("srv-a", "srv-b"), fresh_script)
    assert getattr(fresh, "_network_failed_sources", []) == []
    fresh._download_entry(entry_for(0))

    assert fresh_script.walk(0) == ["srv-a"]
    assert fresh.source_policy_identity(CYCLE, [0, 3]) == policy_before

    # #3554: srv-a, listed on the old instance, gets its full retries on the new one.
    fresh._download_entry(entry_for(3))
    assert fresh_script.attempts("srv-a", 3) == ATTEMPTS


def _recording_checker(outcomes: dict[str, str], probes: list[str]) -> Callable[[str], bool]:
    def check(url: str) -> bool:
        source = urlparse(url).netloc
        probes.append(source)
        if outcomes[source] == "net":
            raise NetworkDownloadError(f"probe of {source} timed out")
        return True

    return check


def test_discovery_ignores_the_list_and_a_failed_probe_lists_nothing(tmp_path: Path) -> None:
    # A listed mirror is still probed first by discovery.
    script = Script({"srv-a": {0: "net"}, "srv-b": "ok"})
    adapter = scripted_adapter(tmp_path / "listed", ("srv-a", "srv-b"), script)
    adapter._download_entry(entry_for(0))
    probes: list[str] = []
    adapter.availability_checker = _recording_checker({"srv-a": "ok", "srv-b": "ok"}, probes)

    assert discover(adapter).available is True
    assert probes == ["srv-a"]

    # A probe that fails with a network error does not move the mirror for downloads.
    fresh_script = Script({"srv-a": "ok", "srv-b": "ok"})
    fresh = scripted_adapter(tmp_path / "probe", ("srv-a", "srv-b"), fresh_script)
    fresh_probes: list[str] = []
    fresh.availability_checker = _recording_checker({"srv-a": "net", "srv-b": "ok"}, fresh_probes)

    assert discover(fresh).available is True
    assert fresh_probes == ["srv-a", "srv-b"]
    assert getattr(fresh, "_network_failed_sources", []) == []
    fresh._download_entry(entry_for(3))
    assert fresh_script.walk(3) == ["srv-a"]
    assert cooldowns() == {}


def test_walk_follows_a_replaced_config_that_no_longer_names_a_listed_mirror(tmp_path: Path) -> None:
    script = Script({"srv-a": {0: "net"}, "srv-b": {3: "net"}, "srv-c": {3: "net"}})
    adapter = scripted_adapter(tmp_path, ("srv-a", "srv-b"), script)
    adapter._download_entry(entry_for(0))
    adapter.config = replace(adapter.config, preferred_source="srv-b", fallback_sources=("srv-c",))

    # Every configured mirror fails f003: the listed srv-a, no longer configured, is still not asked.
    with pytest.raises(NetworkDownloadError):
        adapter._download_entry(entry_for(3))

    assert script.walk(3) == ["srv-b", "srv-c"]
    assert script.attempts("srv-a", 3) == 0


# --- #3562: a listed mirror that answers only the index costs one HEAD per later file ----------------


def _data_path(hour: int) -> str:
    return _index_path(hour).removesuffix(".index") + ".grib2"


def test_real_path_listed_index_only_mirror_costs_one_head_per_later_file(tmp_path: Path) -> None:
    # Real path against 127.0.0.1 (openspec/changes/archive/2026-12-07-bound-ifs-attempt-to-one-timeout, tasks.md 2.7).
    # srv-a answers every .index but neither HEAD nor GET of a data object; the healthy mirror is
    # routed under the source name ecmwf, which is always walked last, so the listed srv-a is asked
    # once for every later file. One attempt on srv-a must end at its silent HEAD.
    hours = [0, 3, 6]
    data_paths = tuple(_data_path(hour) for hour in hours)
    index_only = Mirror(blob=GRIB_BLOB, silent_head_paths=data_paths, silent_paths=data_paths)
    healthy = Mirror(blob=GRIB_BLOB)
    try:
        sleeps: list[float] = []
        adapter = build_adapter(
            tmp_path,
            {"srv-a": index_only.base_url, "ecmwf": healthy.base_url},
            sleeps=sleeps,
            max_retries=1,
        )
        manifest = adapter.build_manifest(CYCLE, forecast_hours=hours)

        outcome, elapsed = run_capped(functools.partial(adapter.download_plan, manifest), cap=30.0)

        assert "error" not in outcome, repr(outcome)
        result = outcome["value"]
        assert [(file.status, file.source) for file in result.files] == [("downloaded", "ecmwf")] * len(hours)
        assert sleeps == [1.0]
        assert cooldowns() == {}

        def asked(hour: int) -> list[tuple[str, str]]:
            return [(method, path) for method, path, _range in index_only.requests if f"-{hour}h-" in path]

        evidence = f"{index_only.requests} in {elapsed:.2f}s"
        one_attempt = [("GET", _index_path(0)), ("HEAD", _data_path(0))]
        assert asked(0) == one_attempt * (1 + adapter.config.max_retries), evidence
        for hour in hours[1:]:
            assert asked(hour) == [("GET", _index_path(hour)), ("HEAD", _data_path(hour))], evidence
    finally:
        index_only.close()
        healthy.close()
