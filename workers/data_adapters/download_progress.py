"""The download progress file shared by the IFS and GFS adapters (#3533, #3550).

Evidence, written by the download path, of which raw files a pass of an unfinished cycle stored
under which ``source_policy``. Rules: ``openspec/changes/archive/2026-12-06-resume-interrupted-ifs-download/design.md``
(rules 1-8) and, for GFS, ``openspec/changes/archive/2026-12-07-resume-interrupted-gfs-download/design.md`` (rules 1-9).

Each adapter passes its own ``ProgressFormat``: the schema id, the source label of the log text,
its own logger (log records keep the adapter's logger name) and its own digest function.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from packages.common.object_store import LocalObjectStore, ObjectStoreError
from packages.common.status_vocab import CYCLE_DOWNLOAD_UNFINISHED_STATUSES

from .base import DownloadFileResult, DownloadManifest, ManifestEntry

FILENAME = "download-progress.json"
READ_LIMIT_BYTES = 256 * 1024
STATUSES = CYCLE_DOWNLOAD_UNFINISHED_STATUSES


@dataclass(frozen=True)
class ProgressFormat:
    """What differs between the adapters; ``entry_metadata_keys`` empty = records carry no ``entry_metadata``."""

    schema: str
    label: str
    logger: logging.Logger
    digest: Callable[[Any], str]
    entry_metadata_keys: tuple[str, ...] = ()


def progress_header(
    manifest: DownloadManifest,
    existing_cycle: Mapping[str, Any] | None,
    progress_format: ProgressFormat,
) -> dict[str, str] | None:
    """Rule 1: the progress file is used only for an unfinished cycle whose manifest carries a source_policy."""

    source_policy = manifest.metadata.get("source_policy")
    if not isinstance(source_policy, Mapping):
        return None
    if existing_cycle is not None and existing_cycle.get("status") not in STATUSES:
        return None
    return {
        "schema": progress_format.schema,
        "source_id": manifest.source_id,
        "cycle_time": manifest.cycle_time.isoformat(),
        "source_policy_digest": progress_format.digest(source_policy),
    }


def read_progress(
    object_store: LocalObjectStore,
    key: str,
    header: Mapping[str, str] | None,
    progress_format: ProgressFormat,
) -> dict[str, dict[str, Any]]:
    """Rule 2: the records of a usable progress file; an unusable one counts as absent (no records)."""

    if header is None:
        return {}
    try:
        if not object_store.exists(key):
            return {}
        payload = json.loads(object_store.read_bytes_limited(key, max_bytes=READ_LIMIT_BYTES).decode("utf-8"))
    except (OSError, ObjectStoreError, ValueError, RecursionError) as error:
        progress_format.logger.warning(
            "Ignoring unreadable %s download progress file %s: %s",
            progress_format.label,
            key,
            type(error).__name__,
        )
        return {}
    records = usable_progress_records(payload, header, entry_metadata_keys=progress_format.entry_metadata_keys)
    if records is None:
        progress_format.logger.warning(
            "Ignoring %s download progress file %s of another pass identity or format",
            progress_format.label,
            key,
        )
        return {}
    return records


def usable_progress_records(
    payload: Any,
    header: Mapping[str, str],
    *,
    entry_metadata_keys: tuple[str, ...] = (),
) -> dict[str, dict[str, Any]] | None:
    """The records of ``payload`` when it belongs to ``header``; ``None`` when one record is malformed.

    With ``entry_metadata_keys`` empty (IFS) a record's ``entry_metadata`` key is dropped. Otherwise (GFS)
    ``entry_metadata`` must be a JSON object whose keys are among them, each mapped to a JSON object; any other
    shape makes the record malformed and the whole payload unusable (``None``).
    """

    if not isinstance(payload, dict):
        return None
    if any(payload.get(field_name) != value for field_name, value in header.items()):
        return None
    files = payload.get("files")
    if not isinstance(files, dict):
        return None
    records: dict[str, dict[str, Any]] = {}
    for local_key, record in files.items():
        if not isinstance(record, dict):
            return None
        size_bytes = record.get("size_bytes")
        checksum = record.get("checksum")
        if type(size_bytes) is not int or not isinstance(checksum, str):
            return None
        records[local_key] = {"size_bytes": size_bytes, "checksum": checksum}
        if entry_metadata_keys and "entry_metadata" in record:
            entry_metadata = record["entry_metadata"]
            if not isinstance(entry_metadata, dict):
                return None
            for name, value in entry_metadata.items():
                if name not in entry_metadata_keys or not isinstance(value, dict):
                    return None
            records[local_key]["entry_metadata"] = entry_metadata
    return records


def progress_already_done_result(
    object_store: LocalObjectStore,
    entry: ManifestEntry,
    record: Mapping[str, Any],
    *,
    minimum_size: int,
    maximum_size: int,
    progress_format: ProgressFormat,
) -> DownloadFileResult | None:
    """Rule 3: a stored file is done only when its size and sha256 equal its record."""

    try:
        if not object_store.exists(entry.local_key):
            return None
        size_bytes = object_store.size(entry.local_key)
        if size_bytes == 0 or size_bytes < minimum_size or size_bytes > maximum_size:
            return None
        if size_bytes != record["size_bytes"]:
            return None
        stored_size_bytes, checksum = object_store.size_and_checksum(entry.local_key)
    except (OSError, ObjectStoreError, ValueError):
        progress_format.logger.warning(
            "Failed to check recorded %s raw object %s; fetching it again",
            progress_format.label,
            entry.local_key,
            exc_info=True,
        )
        return None
    if stored_size_bytes != record["size_bytes"] or checksum != record["checksum"]:
        return None
    if entry.expected_checksum is not None and checksum != entry.expected_checksum:
        return None
    return DownloadFileResult(local_key=entry.local_key, status="already_done", checksum=checksum)


def write_progress(
    object_store: LocalObjectStore,
    key: str,
    header: Mapping[str, str],
    records: Mapping[str, Mapping[str, Any]],
    progress_format: ProgressFormat,
) -> bool:
    """Rules 5-7: rewrite the progress file atomically; a failure is logged and never fails the download."""

    document = {**header, "files": {local_key: dict(record) for local_key, record in records.items()}}
    try:
        object_store.write_bytes_atomic(key, json.dumps(document, indent=2, sort_keys=True).encode("utf-8"))
    except (OSError, ObjectStoreError, ValueError):
        progress_format.logger.warning(
            "Failed to write %s download progress file %s; this pass stops recording",
            progress_format.label,
            key,
            exc_info=True,
        )
        return False
    return True


def delete_progress(object_store: LocalObjectStore, key: str, progress_format: ProgressFormat) -> None:
    """Rule 8: drop the progress file before verification; a delete error is logged and never fails the pass."""

    try:
        object_store.delete(key)
    except (OSError, ObjectStoreError, ValueError):
        progress_format.logger.warning(
            "Failed to delete %s download progress file %s",
            progress_format.label,
            key,
            exc_info=True,
        )
