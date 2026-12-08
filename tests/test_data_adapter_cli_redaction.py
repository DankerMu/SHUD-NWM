"""#3547: the data-adapter download commands redact what they write to stderr.

``nhms-gfs`` / ``nhms-ifs`` / ``nhms-era5`` (``workers/data_adapters/cli.py``) put a redacting stderr
handler on the root logger for the duration of a command and report an unhandled error through it.
The tests drive the three public entries (``main``, ``era5_main``, ``ifs_main``); the only child
interpreter is the first test, the one place where the last-resort handler and the interpreter's own
traceback exist (under pytest the root logger carries pytest's handlers).

The signature is one obviously fake constant. It is never written inline on a line that raises or
logs, so a traceback that prints source lines cannot carry it by accident.
"""

from __future__ import annotations

import importlib
import io
import json
import logging
import subprocess
import sys
import textwrap
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from packages.common.object_store import LocalObjectStore

cli_module = importlib.import_module("workers.data_adapters.cli")
ifs_module = importlib.import_module("workers.data_adapters.ifs_adapter")
CycleDiscovery = importlib.import_module("workers.data_adapters.base").CycleDiscovery
IFSAdapter = ifs_module.IFSAdapter
IFSAdapterConfig = ifs_module.IFSAdapterConfig
ForbiddenSourceError = ifs_module.ForbiddenSourceError

REPO_ROOT = Path(__file__).resolve().parents[1]
FAKE_SIG = "FAKE-SIG-3547"
FAKE_SAS_QUERY = f"sv=2021&sr=c&sig={FAKE_SIG}"
UNSIGNED_URL = "https://fakeacct.blob.core.windows.net/fake-container/ifs/20260608/00z/fake.grib2"
SIGNED_URL = f"{UNSIGNED_URL}?{FAKE_SAS_QUERY}"
UNSIGNED_TARGET = "/fake-container/ifs/20260608/00z/fake.grib2"
SIGNED_TARGET = f"{UNSIGNED_TARGET}?{FAKE_SAS_QUERY}"
FORBIDDEN_TEXT = f"403 Client Error: Forbidden for url: {SIGNED_URL}"
FORBIDDEN_TEXT_REDACTED = f"403 Client Error: Forbidden for url: {UNSIGNED_URL}"
RETRIES_TEXT = f"Max retries exceeded with url: {SIGNED_TARGET}"
RETRIES_TEXT_REDACTED = f"Max retries exceeded with url: {UNSIGNED_TARGET}"
CYCLE = "2026060800"
CLI_LOGGER = "workers.data_adapters.cli"
SECRET_PIECES = (FAKE_SIG, "sig=", "sv=2021")

IFS_ARGV = ["download", "--cycle-time", CYCLE]
GFS_ARGV = ["download", "--cycle-time", CYCLE]
ERA5_ARGV = ["download", "--date", "2026-06-08"]


@pytest.fixture(autouse=True)
def _restore_root_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A failing test cannot leak a handler or a level into later tests (the assertions do not rely on this)."""
    handlers = logging.root.handlers[:]
    level = logging.root.level
    monkeypatch.delenv("IFS_CYCLE_HOURS_UTC", raising=False)
    IFSAdapter.reset_source_cooldowns()
    yield
    logging.root.handlers[:] = handlers
    logging.root.setLevel(level)
    IFSAdapter.reset_source_cooldowns()


def _assert_no_secret(text: str) -> None:
    for piece in SECRET_PIECES:
        assert piece not in text, f"{piece!r} leaked"


def _forbidden_from_http_error() -> None:
    raise ForbiddenSourceError("IFS source forbade the availability probe") from requests.HTTPError(FORBIDDEN_TEXT)


def _runtime_error_from_connection_error() -> None:
    raise RuntimeError("x") from requests.ConnectionError(RETRIES_TEXT)


def _patch_body(monkeypatch: pytest.MonkeyPatch, name: str, body: Callable[..., dict[str, object]]) -> None:
    monkeypatch.setattr(cli_module, name, body)


def _exit_code(entry: Callable[[Sequence[str] | None], int], argv: Sequence[str]) -> int | str | None:
    """The entry's code whether it returns it (argparse, unhandled error) or raises it (click, SystemExit paths)."""
    try:
        return entry(argv)
    except SystemExit as exit_:
        return exit_.code


def _added_handlers(before: list[logging.Handler]) -> list[logging.Handler]:
    return [handler for handler in logging.root.handlers if all(handler is not old for old in before)]


def _force_argparse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "click", None)


# --------------------------------------------------------------------------- 2.1 the real leak, child interpreter

DRIVER = textwrap.dedent(
    """
    import logging

    import requests

    from workers.data_adapters import cli
    from workers.data_adapters import ifs_adapter

    FORBIDDEN_TEXT = {forbidden_text!r}
    RETRIES_TEXT = {retries_text!r}


    def body(cycle_time):
        try:
            raise ifs_adapter.ForbiddenSourceError("IFS source forbade the probe") from requests.HTTPError(
                FORBIDDEN_TEXT
            )
        except ifs_adapter.ForbiddenSourceError:
            logging.getLogger(ifs_adapter.__name__).warning("IFS availability check was forbidden", exc_info=True)
        raise ifs_adapter.NetworkDownloadError("IFS download failed") from requests.ConnectionError(RETRIES_TEXT)


    cli._download_ifs = body
    raise SystemExit(cli.ifs_main(["download", "--cycle-time", "2026060800"]))
    """
).format(forbidden_text=FORBIDDEN_TEXT, retries_text=RETRIES_TEXT)


def test_child_interpreter_stderr_carries_the_chain_without_the_signature() -> None:
    completed = subprocess.run(
        [sys.executable, "-c", DRIVER],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert completed.returncode == 1
    assert completed.stdout == ""
    err = completed.stderr
    assert "IFS availability check was forbidden\n" in err
    assert "ifs_adapter.ForbiddenSourceError: IFS source forbade the probe" in err
    assert f"requests.exceptions.HTTPError: {FORBIDDEN_TEXT_REDACTED}" in err
    assert "ifs_adapter.NetworkDownloadError: IFS download failed" in err
    assert f"requests.exceptions.ConnectionError: {RETRIES_TEXT_REDACTED}" in err
    assert err.count("The above exception was the direct cause of the following exception") == 2
    _assert_no_secret(err)


# --------------------------------------------------------------------------- 2.2 discovery path, in-process


def test_ifs_discovery_forbidden_probe_record_is_redacted_on_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden(_remote_url: str) -> bool:
        _forbidden_from_http_error()
        return False

    config = IFSAdapterConfig(
        workspace_root=tmp_path,
        preferred_source="azure",
        fallback_sources=("aws",),
        cycle_hours_utc=(0,),
        max_retries=1,
        retry_backoff_seconds=(0,),
    )
    adapter = IFSAdapter(
        config=config,
        repository=None,
        object_store=LocalObjectStore(tmp_path),
        downloader=lambda _url: b"",
        availability_checker=forbidden,
        sleeper=lambda _seconds: None,
    )
    monkeypatch.setattr(IFSAdapter, "from_env", staticmethod(lambda: adapter))

    with pytest.raises(SystemExit) as exc_info:
        cli_module.ifs_main(IFS_ARGV)

    captured = capsys.readouterr()
    assert exc_info.value.code == 1
    stdout_lines = captured.out.splitlines()
    assert len(stdout_lines) == 1
    assert json.loads(stdout_lines[0])["status"] == "forbidden"
    _assert_no_secret(captured.out)
    err = captured.err
    assert f"IFS data not yet available for {CYCLE}\n" in err
    assert "IFS availability check was forbidden for " in err
    assert "ifs_adapter.ForbiddenSourceError: IFS source forbade the availability probe" in err
    assert f"requests.exceptions.HTTPError: {FORBIDDEN_TEXT_REDACTED}" in err
    assert "The above exception was the direct cause of the following exception" in err
    _assert_no_secret(err)


# --------------------------------------------------------------------------- 2.3 unhandled error, per entry


@pytest.mark.parametrize(
    ("entry_name", "body_name", "argv"),
    [
        ("ifs_main", "_download_ifs", IFS_ARGV),
        ("main", "_download", GFS_ARGV),
        ("era5_main", "_download_era5", ERA5_ARGV),
    ],
    ids=["ifs", "gfs", "era5"],
)
def test_unhandled_error_returns_one_and_reports_the_redacted_chain_on_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    entry_name: str,
    body_name: str,
    argv: list[str],
) -> None:
    def body(*_args: object) -> dict[str, object]:
        _runtime_error_from_connection_error()
        return {}

    _patch_body(monkeypatch, body_name, body)

    assert getattr(cli_module, entry_name)(argv) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "RuntimeError: x" in captured.err
    assert f"requests.exceptions.ConnectionError: {RETRIES_TEXT_REDACTED}" in captured.err
    assert "The above exception was the direct cause of the following exception" in captured.err
    _assert_no_secret(captured.err)


# --------------------------------------------------------------------------- 2.4 third-party records


def test_multiurl_records_are_printed_once_and_redacted(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    connection_error = requests.ConnectionError(
        f"HTTPSConnectionPool(host='fakeacct.blob.core.windows.net', port=443): {RETRIES_TEXT} (Caused by fake)"
    )

    def body(_cycle_time: str) -> dict[str, object]:
        multiurl_log = logging.getLogger("multiurl.http")
        multiurl_log.error("URL %s: %s", SIGNED_URL, "403 Forbidden fake body")
        multiurl_log.warning("Server for %s does not support byte ranges, downloading whole file", SIGNED_URL)
        multiurl_log.warning("Recovering from connection error [%s], attempt %s of %s", connection_error, 1, 3)
        return {"status": "downloaded"}

    _patch_body(monkeypatch, "_download_ifs", body)

    assert _exit_code(cli_module.ifs_main, IFS_ARGV) == 0

    captured = capsys.readouterr()
    assert captured.out == '{"status": "downloaded"}\n'
    lines = captured.err.splitlines(keepends=True)
    # "URL %s: %s": the colon glued to the URL goes with the query; the body follows the next blank.
    url_line = f"URL {UNSIGNED_URL} 403 Forbidden fake body\n"
    byte_range_line = f"Server for {UNSIGNED_URL} does not support byte ranges, downloading whole file\n"
    recovering_line = (
        "Recovering from connection error [HTTPSConnectionPool(host='fakeacct.blob.core.windows.net', port=443): "
        f"{RETRIES_TEXT_REDACTED} (Caused by fake)], attempt 1 of 3\n"
    )
    assert lines == [url_line, byte_range_line, recovering_line]
    _assert_no_secret(captured.err)


# --------------------------------------------------------------------------- 2.5 visibility and shape


def test_info_on_a_debug_logger_is_not_printed_and_a_plain_warning_is_its_message(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    chatty = logging.getLogger("tests.data_adapter_cli_redaction.chatty")
    previous_level = chatty.level
    chatty.setLevel(logging.DEBUG)

    def body(_cycle_time: str) -> dict[str, object]:
        chatty.info("an info record that reaches the root handlers")
        chatty.debug("a debug record that reaches the root handlers")
        chatty.warning("a plain warning")
        return {"status": "downloaded"}

    _patch_body(monkeypatch, "_download_ifs", body)
    try:
        assert _exit_code(cli_module.ifs_main, IFS_ARGV) == 0
    finally:
        chatty.setLevel(previous_level)

    assert capsys.readouterr().err == "a plain warning\n"


def test_handle_error_writes_one_fixed_line_without_the_record(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = logging.root.handlers[:]
    installed: list[logging.Handler] = []

    def body(_cycle_time: str) -> dict[str, object]:
        installed.extend(_added_handlers(before))
        return {"status": "downloaded"}

    _patch_body(monkeypatch, "_download_ifs", body)
    assert _exit_code(cli_module.ifs_main, IFS_ARGV) == 0
    assert len(installed) == 1
    capsys.readouterr()

    # Two placeholders, one argument: formatting fails inside emit, which hands the record to handleError.
    record = logging.LogRecord("multiurl.http", logging.ERROR, __file__, 1, "URL %s %s", (SIGNED_URL,), None)
    installed[0].handle(record)

    err = capsys.readouterr().err
    assert err == "Logging error: a record could not be formatted or written; its text is withheld.\n"
    assert "--- Logging error ---" not in err
    _assert_no_secret(err)


# --------------------------------------------------------------------------- 2.6 logging state


def test_root_handlers_and_level_are_restored_after_click_success_exit_and_unhandled_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = logging.root.handlers[:]
    level = logging.root.level
    installed: list[list[logging.Handler]] = []

    def succeeds(_cycle_time: str) -> dict[str, object]:
        installed.append(_added_handlers(before))
        return {"status": "downloaded"}

    _patch_body(monkeypatch, "_download_ifs", succeeds)
    with pytest.raises(SystemExit) as success:
        cli_module.ifs_main(IFS_ARGV)
    assert success.value.code == 0
    assert len(logging.root.handlers) == len(before)
    assert all(after is old for after, old in zip(logging.root.handlers, before, strict=True))
    assert logging.root.level == level

    def exits(_cycle_time: str) -> dict[str, object]:
        installed.append(_added_handlers(before))
        raise SystemExit(1)

    _patch_body(monkeypatch, "_download_ifs", exits)
    with pytest.raises(SystemExit) as failure:
        cli_module.ifs_main(IFS_ARGV)
    assert failure.value.code == 1
    assert all(after is old for after, old in zip(logging.root.handlers, before, strict=True))
    assert logging.root.level == level

    def breaks(_cycle_time: str) -> dict[str, object]:
        installed.append(_added_handlers(before))
        raise RuntimeError("x")

    _patch_body(monkeypatch, "_download_ifs", breaks)
    assert cli_module.ifs_main(IFS_ARGV) == 1
    assert all(after is old for after, old in zip(logging.root.handlers, before, strict=True))
    assert logging.root.level == level

    # Each call did install exactly one handler of its own while its body ran.
    assert [len(added) for added in installed] == [1, 1, 1]
    capsys.readouterr()


def test_root_handlers_are_restored_after_argparse_success(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _force_argparse(monkeypatch)
    before = logging.root.handlers[:]
    level = logging.root.level
    installed: list[logging.Handler] = []

    def succeeds(_cycle_time: str) -> dict[str, object]:
        installed.extend(_added_handlers(before))
        return {"status": "downloaded"}

    _patch_body(monkeypatch, "_download_ifs", succeeds)

    assert cli_module.ifs_main(IFS_ARGV) == 0
    assert len(installed) == 1
    assert all(after is old for after, old in zip(logging.root.handlers, before, strict=True))
    assert logging.root.level == level
    assert capsys.readouterr().out == '{"status": "downloaded"}\n'


def test_two_calls_in_a_row_print_each_record_once_per_call(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def body(_cycle_time: str) -> dict[str, object]:
        logging.getLogger(ifs_module.__name__).warning("once per call")
        return {"status": "downloaded"}

    _patch_body(monkeypatch, "_download_ifs", body)

    for _call in range(2):
        assert _exit_code(cli_module.ifs_main, IFS_ARGV) == 0
        assert capsys.readouterr().err == "once per call\n"


def test_stream_is_resolved_when_the_record_is_written(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    replaced = io.StringIO()

    def body(_cycle_time: str) -> dict[str, object]:
        original = sys.stderr
        sys.stderr = replaced
        try:
            logging.getLogger(ifs_module.__name__).warning("lands in the stream of the moment")
        finally:
            sys.stderr = original
        return {"status": "downloaded"}

    _patch_body(monkeypatch, "_download_ifs", body)

    assert _exit_code(cli_module.ifs_main, IFS_ARGV) == 0
    assert replaced.getvalue() == "lands in the stream of the moment\n"
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("second_handler_first", [True, False])
def test_the_record_is_not_written_back_to(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    second_handler_first: bool,
) -> None:
    plain_stream = io.StringIO()
    plain = logging.StreamHandler(plain_stream)
    plain.setFormatter(logging.Formatter("%(message)s"))

    def body(_cycle_time: str) -> dict[str, object]:
        if not second_handler_first:
            logging.root.addHandler(plain)
        try:
            _forbidden_from_http_error()
        except ForbiddenSourceError:
            logging.getLogger(ifs_module.__name__).warning("forbidden for %s", SIGNED_URL, exc_info=True)
        return {"status": "downloaded"}

    _patch_body(monkeypatch, "_download_ifs", body)
    if second_handler_first:
        logging.root.addHandler(plain)
    try:
        assert _exit_code(cli_module.ifs_main, IFS_ARGV) == 0
    finally:
        logging.root.removeHandler(plain)

    original = plain_stream.getvalue()
    assert original.startswith(f"forbidden for {SIGNED_URL}\n")
    assert f"requests.exceptions.HTTPError: {FORBIDDEN_TEXT}\n" in original
    err = capsys.readouterr().err
    assert err.startswith(f"forbidden for {UNSIGNED_URL}\n")
    assert f"requests.exceptions.HTTPError: {FORBIDDEN_TEXT_REDACTED}\n" in err
    _assert_no_secret(err)


def test_nested_use_installs_one_handler_and_keeps_the_outer_one(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _force_argparse(monkeypatch)
    before = logging.root.handlers[:]
    seen: dict[str, list[logging.Handler]] = {}
    ifs_logger = logging.getLogger(ifs_module.__name__)

    def inner(*_args: object) -> dict[str, object]:
        seen["inner"] = _added_handlers(before)
        ifs_logger.warning("from the inner command")
        return {"inner": True}

    def outer(_cycle_time: str) -> dict[str, object]:
        seen["outer_before"] = _added_handlers(before)
        assert cli_module.main(GFS_ARGV) == 0
        seen["outer_after"] = _added_handlers(before)
        ifs_logger.warning("from the outer command after the inner one")
        return {"outer": True}

    _patch_body(monkeypatch, "_download", inner)
    _patch_body(monkeypatch, "_download_ifs", outer)

    assert cli_module.ifs_main(IFS_ARGV) == 0

    assert len(seen["outer_before"]) == 1
    assert len(seen["inner"]) == 1 and seen["inner"][0] is seen["outer_before"][0]
    assert len(seen["outer_after"]) == 1 and seen["outer_after"][0] is seen["outer_before"][0]
    assert all(after is old for after, old in zip(logging.root.handlers, before, strict=True))
    captured = capsys.readouterr()
    assert captured.err == "from the inner command\nfrom the outer command after the inner one\n"
    assert captured.out == '{"inner": true}\n{"outer": true}\n'


# --------------------------------------------------------------------------- 2.7 SystemExit / KeyboardInterrupt / usage


def test_system_exit_from_the_body_passes_through_without_an_unhandled_record(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def body(_cycle_time: str) -> dict[str, object]:
        raise SystemExit(1)

    _patch_body(monkeypatch, "_download_ifs", body)

    with pytest.raises(SystemExit) as exc_info:
        cli_module.ifs_main(IFS_ARGV)

    assert exc_info.value.code == 1
    assert [record for record in caplog.records if record.name == CLI_LOGGER] == []
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == ""


def test_keyboard_interrupt_propagates_out_of_the_argparse_entry(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _force_argparse(monkeypatch)
    before = logging.root.handlers[:]

    def body(_cycle_time: str) -> dict[str, object]:
        raise KeyboardInterrupt

    _patch_body(monkeypatch, "_download_ifs", body)

    with pytest.raises(KeyboardInterrupt):
        cli_module.ifs_main(IFS_ARGV)

    assert [record for record in caplog.records if record.name == CLI_LOGGER] == []
    assert all(after is old for after, old in zip(logging.root.handlers, before, strict=True))
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("force_argparse", [False, True])
def test_usage_error_still_exits_two(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    force_argparse: bool,
) -> None:
    if force_argparse:
        _force_argparse(monkeypatch)

    with pytest.raises(SystemExit) as exc_info:
        cli_module.ifs_main(["download"])

    assert exc_info.value.code == 2
    assert capsys.readouterr().out == ""


# --------------------------------------------------------------------------- 2.8 the five prints


def _failed_result() -> SimpleNamespace:
    failed = SimpleNamespace(status="failed", error_code="HTTP_403", error_message=FORBIDDEN_TEXT)
    return SimpleNamespace(status="failed_download", files=[failed], total_bytes_written=0, retry_count=0)


class _FailingGFSAdapter:
    config = SimpleNamespace(source_id="gfs")

    @classmethod
    def from_env(cls) -> _FailingGFSAdapter:
        return cls()

    def build_manifest(self, _cycle_time: object) -> object:
        return object()

    def download_plan(self, _manifest: object) -> SimpleNamespace:
        return _failed_result()


class _FailingERA5Adapter:
    @classmethod
    def from_env(cls, *, area: object = None) -> _FailingERA5Adapter:
        return cls()

    def build_manifest(self, _cycle_date: object) -> object:
        return object()

    def download_plan(self, _manifest: object) -> SimpleNamespace:
        return _failed_result()


class _FailingIFSAdapter:
    @classmethod
    def from_env(cls) -> _FailingIFSAdapter:
        return cls()

    def discover_cycles(self, _cycle_date: object) -> list[object]:
        return [
            CycleDiscovery(
                cycle_id="ifs_2026060800",
                source_id="IFS",
                cycle_time=datetime(2026, 6, 8, 0, tzinfo=UTC),
                cycle_hour=0,
                available=True,
                status="discovered",
            )
        ]

    def build_manifest(self, _cycle_time: object) -> object:
        return object()

    def download_plan(self, _manifest: object) -> SimpleNamespace:
        return _failed_result()


@pytest.mark.parametrize(
    ("entry_name", "adapter_name", "fake", "argv", "expected_line"),
    [
        (
            "main",
            "GFSAdapter",
            _FailingGFSAdapter,
            GFS_ARGV,
            f"Download failed for gfs {CYCLE}: HTTP_403 {FORBIDDEN_TEXT_REDACTED}\n",
        ),
        (
            "era5_main",
            "ERA5Adapter",
            _FailingERA5Adapter,
            ERA5_ARGV,
            f"Download failed for ERA5 2026-06-08: HTTP_403 {FORBIDDEN_TEXT_REDACTED}\n",
        ),
        (
            "ifs_main",
            "IFSAdapter",
            _FailingIFSAdapter,
            IFS_ARGV,
            f"Download failed for IFS {CYCLE}: HTTP_403 {FORBIDDEN_TEXT_REDACTED}\n",
        ),
    ],
    ids=["gfs", "era5", "ifs"],
)
def test_download_failed_line_is_redacted(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    entry_name: str,
    adapter_name: str,
    fake: type,
    argv: list[str],
    expected_line: str,
) -> None:
    monkeypatch.setattr(cli_module, adapter_name, fake)

    with pytest.raises(SystemExit) as exc_info:
        getattr(cli_module, entry_name)(argv)

    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == expected_line
    assert captured.out == ""
