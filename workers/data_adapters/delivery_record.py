"""The delivery record file shared by the IFS and GFS adapters (#3553, #3561).

A record, kept with the cycle, of which mirror or backend delivered each raw file this system
downloaded. Never read for a decision and never part of the manifest or an identity digest; a record
whose checksum differs from the file on disk is stale. Rules:
``openspec/changes/archive/2026-12-07-record-ifs-delivering-mirror/design.md`` (rules 1-8) and, for GFS,
``openspec/changes/archive/2026-12-07-record-gfs-delivering-backend/design.md`` (rules 1-9).

Each adapter passes its own ``DeliveryFormat``: the schema id, the source label of the log text and its
own logger (log records keep the adapter's logger name).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass

from packages.common.object_store import LocalObjectStore, ObjectStoreError

from .base import DownloadManifest

FILENAME = "delivery.json"
READ_LIMIT_BYTES = 256 * 1024


@dataclass(frozen=True)
class DeliveryFormat:
    """What differs between the adapters."""

    schema: str
    label: str
    logger: logging.Logger


def delivery_header(manifest: DownloadManifest, delivery_format: DeliveryFormat) -> dict[str, str]:
    return {
        "schema": delivery_format.schema,
        "source_id": manifest.source_id,
        "cycle_time": manifest.cycle_time.isoformat(),
    }


def read_delivery_records(
    object_store: LocalObjectStore,
    key: str,
    manifest: DownloadManifest,
    delivery_format: DeliveryFormat,
) -> dict[str, dict[str, object]] | None:
    """Rule 4: the records to merge into; None = the file could not be read and this pass records nothing."""

    try:
        if not object_store.exists(key):
            return {}
        payload = json.loads(object_store.read_bytes_limited(key, max_bytes=READ_LIMIT_BYTES).decode("utf-8"))
    except (OSError, ObjectStoreError) as error:
        delivery_format.logger.warning(
            "Cannot read %s delivery record file %s (%s); this pass records no deliveries",
            delivery_format.label,
            key,
            type(error).__name__,
        )
        return None
    except (ValueError, RecursionError) as error:
        delivery_format.logger.warning(
            "Replacing unparsable %s delivery record file %s: %s",
            delivery_format.label,
            key,
            type(error).__name__,
        )
        return {}
    records = valid_delivery_records(payload, delivery_header(manifest, delivery_format))
    if records is None:
        delivery_format.logger.warning(
            "Replacing %s delivery record file %s of another cycle or format",
            delivery_format.label,
            key,
        )
        return {}
    return records


def valid_delivery_records(
    payload: object,
    header: Mapping[str, str],
) -> dict[str, dict[str, object]] | None:
    if not isinstance(payload, dict):
        return None
    if any(payload.get(field_name) != value for field_name, value in header.items()):
        return None
    files = payload.get("files")
    if not isinstance(files, dict):
        return None
    records: dict[str, dict[str, object]] = {}
    for local_key, record in files.items():
        if not isinstance(record, dict):
            continue
        source = record.get("source")
        checksum = record.get("checksum")
        size_bytes = record.get("size_bytes")
        if not isinstance(source, str) or not source or not isinstance(checksum, str) or type(size_bytes) is not int:
            continue
        records[local_key] = {"source": source, "checksum": checksum, "size_bytes": size_bytes}
    return records


def write_delivery_records(
    object_store: LocalObjectStore,
    key: str,
    manifest: DownloadManifest,
    records: Mapping[str, Mapping[str, object]],
    delivery_format: DeliveryFormat,
) -> bool:
    """Rules 2 and 5: rewrite the record file atomically; a failure is logged once and never fails the download."""

    files = {local_key: dict(record) for local_key, record in records.items()}
    document = {**delivery_header(manifest, delivery_format), "files": files}
    try:
        object_store.write_bytes_atomic(key, json.dumps(document, indent=2, sort_keys=True).encode("utf-8"))
    except (OSError, ObjectStoreError, ValueError, TypeError):
        delivery_format.logger.warning(
            "Failed to write %s delivery record file %s; this pass stops recording deliveries",
            delivery_format.label,
            key,
            exc_info=True,
        )
        return False
    return True
