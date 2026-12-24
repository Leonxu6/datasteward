"""Durable helpers for connector watermarks and incremental sync state."""
from __future__ import annotations

import json
import os
import stat
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Iterable

_MAX_STATE_BYTES = 1_048_576
_STATE_READ_CHUNK_BYTES = 64 * 1024


def _path(value, *, field: str) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise ValueError(f"{field} must be a filesystem path")
    if isinstance(value, str):
        if not value or value != value.strip():
            raise ValueError(f"{field} must be non-empty unpadded path text")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError(f"{field} must not contain control characters")
    try:
        path = Path(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a valid filesystem path") from exc
    if path.name in {"", ".", ".."}:
        raise ValueError(f"{field} must name a file")
    try:
        if path.is_symlink():
            raise ValueError(f"{field} must not be a symbolic link")
        if path.exists() and path.is_dir():
            raise ValueError(f"{field} must name a file, not a directory")
    except OSError as exc:
        raise ValueError(f"{field} could not be inspected") from exc
    return path


def _table_name(value, *, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"invalid {field}: {value!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"invalid {field}: control characters are not allowed")
    if value != value.strip():
        raise ValueError(f"invalid {field}: {value!r}")
    return value


def _reject_json_constant(value: str) -> None:
    raise json.JSONDecodeError("nonstandard JSON constant", value, 0)


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise json.JSONDecodeError("duplicate JSON object key", key, 0)
        result[key] = value
    return result


def _read_bounded_state(path: Path) -> bytes | None:
    """Read one stable regular-file snapshot without crossing the byte budget."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_STATE_BYTES:
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            remaining = _MAX_STATE_BYTES + 1 - total
            chunk = os.read(fd, min(_STATE_READ_CHUNK_BYTES, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > _MAX_STATE_BYTES:
                return None
        payload = b"".join(chunks)
        after = os.fstat(fd)
        before_signature = (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        )
        after_signature = (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        )
        if before_signature != after_signature or len(payload) != after.st_size:
            return None
        return payload
    finally:
        os.close(fd)


def load_json_mapping(path: Path) -> dict:
    """Load a strict JSON object, returning an empty mapping for missing/corrupt/non-object files."""
    path = _path(path, field="state path")
    try:
        raw_bytes = _read_bounded_state(path)
        if raw_bytes is None:
            return {}
        raw = json.loads(
            raw_bytes.decode("utf-8"),
            parse_constant=_reject_json_constant,
            object_pairs_hook=_unique_json_object,
        )
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _fsync_directory(path: Path) -> None:
    """Persist a completed rename on platforms that support directory handles."""
    if not hasattr(os, "O_DIRECTORY"):
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_json(path: Path, value: dict) -> None:
    """Atomically replace a JSON state file within the reader's byte budget."""
    path = _path(path, field="state path")
    if not isinstance(value, dict):
        raise TypeError("value must be a dict")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=1, default=str, allow_nan=False)
            handle.write("\n")
            handle.flush()
            if os.fstat(handle.fileno()).st_size > _MAX_STATE_BYTES:
                raise ValueError(f"state exceeds the {_MAX_STATE_BYTES}-byte limit")
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        _fsync_directory(path.parent)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def max_non_null(values: Iterable):
    """Return the maximum non-null cursor value with a stable error for mixed domains."""
    if values is None or isinstance(values, (str, bytes, bytearray, dict)):
        raise ValueError("watermark values must be a non-string iterable")
    try:
        candidates = [value for value in values if value is not None]
    except TypeError as exc:
        raise ValueError("watermark values must be iterable") from exc
    if not candidates:
        return None
    try:
        return max(candidates)
    except TypeError as exc:
        raise ValueError("watermark values must be mutually comparable") from exc


def serialize_watermark(value):
    """Keep JSON-friendly scalars intact while serializing date/time cursor values."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def validate_requested_names(requested: Iterable[str] | None, available: Iterable[str]) -> list[str] | None:
    """Validate explicitly requested table names instead of silently ignoring typos."""
    if requested is None:
        return None
    if isinstance(requested, (str, bytes, bytearray, dict)):
        raise ValueError("requested table names must be a non-string iterable")
    if available is None or isinstance(available, (str, bytes, bytearray, dict)):
        raise ValueError("available table names must be a non-string iterable")
    try:
        available_values = list(available)
    except TypeError as exc:
        raise ValueError("available table names must be iterable") from exc
    allowed: set[str] = set()
    for value in available_values:
        name = _table_name(value, field="available table name")
        if name in allowed:
            raise ValueError(f"duplicate available table name: {name}")
        allowed.add(name)

    result: list[str] = []
    seen: set[str] = set()
    try:
        iterator = iter(requested)
    except TypeError as exc:
        raise ValueError("requested table names must be iterable") from exc
    for value in iterator:
        name = _table_name(value, field="table name")
        if name not in allowed:
            raise ValueError(f"unknown table: {name}")
        if name not in seen:
            result.append(name)
            seen.add(name)
    return result
