"""Safe JSONL persistence helpers for audit/task/eval logs."""
from __future__ import annotations

import fcntl
import json
import os
import re
import stat
from datetime import date, datetime, timezone
from pathlib import Path

_LOG_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_MAX_LINE_BYTES = 1024 * 1024
_MAX_FILE_BYTES = 64 * 1024 * 1024
_MAX_RECORDS = 100_000


def utc_timestamp() -> str:
    """Return a second-precision ISO timestamp with an explicit UTC offset."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"nonstandard JSON constant: {value}")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict:
    output: dict = {}
    for key, value in pairs:
        if key in output:
            raise ValueError(f"duplicate JSON object key: {key}")
        output[key] = value
    return output


def _log_dir(value) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise ValueError("log_dir must be a filesystem path")
    try:
        return Path(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("log_dir must be a valid filesystem path") from exc


def normalize_log_name(name) -> str:
    """Reject path traversal and ambiguous log file names."""
    if not isinstance(name, str) or not _LOG_NAME.fullmatch(name):
        raise ValueError("log name must match [A-Za-z0-9][A-Za-z0-9_-]{0,63}")
    return name


def log_path(log_dir: Path, name) -> Path:
    return _log_dir(log_dir) / f"{normalize_log_name(name)}.jsonl"


def _json_default(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def encode_record(record: dict) -> bytes:
    if not isinstance(record, dict):
        raise TypeError("record must be a dict")
    line = json.dumps(
        record,
        ensure_ascii=False,
        default=_json_default,
        separators=(",", ":"),
        allow_nan=False,
    )
    payload = (line + "\n").encode("utf-8")
    if len(payload) > _MAX_LINE_BYTES:
        raise ValueError(f"JSONL record exceeds {_MAX_LINE_BYTES} bytes")
    return payload


def append_jsonl(log_dir: Path, name, record: dict) -> None:
    """Append and fsync one complete bounded UTF-8 JSON line.

    The write-side byte budget matches ``read_jsonl`` so a successful append
    cannot make the active log unreadable.  A process lock keeps the capacity
    check and append together when multiple workers share the same log.
    """
    directory = _log_dir(log_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = log_path(directory, name)
    payload = encode_record(record)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o640)
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError("JSONL target must be a regular file")
        if hasattr(os, "fchmod"):
            os.fchmod(fd, stat.S_IMODE(metadata.st_mode) & 0o640)
        fcntl.flock(fd, fcntl.LOCK_EX)
        original_size = os.fstat(fd).st_size
        try:
            if original_size + len(payload) > _MAX_FILE_BYTES:
                raise OSError(
                    f"JSONL target would exceed {_MAX_FILE_BYTES} bytes; archive or rotate it"
                )
            offset = 0
            while offset < len(payload):
                written = os.write(fd, payload[offset:])
                if written <= 0:
                    raise OSError(
                        f"short JSONL append stalled after {offset}/{len(payload)} bytes"
                    )
                offset += written
            os.fsync(fd)
        except Exception:
            try:
                os.ftruncate(fd, original_size)
                os.fsync(fd)
            except OSError as rollback_error:
                raise OSError(
                    "JSONL append failed and could not restore the previous file size"
                ) from rollback_error
            raise
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def read_jsonl(log_dir: Path, name) -> list[dict]:
    """Read bounded unambiguous JSON-object lines while skipping corrupt records."""
    path = log_path(log_dir, name)
    flags = os.O_RDONLY
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return []
    output: list[dict] = []
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError("JSONL source must be a regular file")
        if metadata.st_size > _MAX_FILE_BYTES:
            raise OSError(f"JSONL source exceeds {_MAX_FILE_BYTES} bytes; archive or rotate it")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            bytes_read = 0
            while True:
                line = handle.readline(_MAX_LINE_BYTES + 1)
                if not line:
                    break
                bytes_read += len(line)
                if bytes_read > _MAX_FILE_BYTES:
                    raise OSError(
                        f"JSONL source exceeds {_MAX_FILE_BYTES} bytes while reading; "
                        "archive or rotate it"
                    )
                if len(line) > _MAX_LINE_BYTES:
                    if not line.endswith(b"\n"):
                        while line and not line.endswith(b"\n"):
                            line = handle.readline(_MAX_LINE_BYTES + 1)
                            bytes_read += len(line)
                            if bytes_read > _MAX_FILE_BYTES:
                                raise OSError(
                                    f"JSONL source exceeds {_MAX_FILE_BYTES} bytes while reading; "
                                    "archive or rotate it"
                                )
                    continue
                try:
                    text = line.decode("utf-8").strip()
                except UnicodeDecodeError:
                    continue
                if not text:
                    continue
                try:
                    value = json.loads(
                        text,
                        parse_constant=_reject_json_constant,
                        object_pairs_hook=_unique_json_object,
                    )
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(value, dict):
                    if len(output) >= _MAX_RECORDS:
                        raise OSError(
                            f"JSONL source exceeds {_MAX_RECORDS} valid records; "
                            "archive or rotate it"
                        )
                    output.append(value)
    finally:
        if fd >= 0:
            os.close(fd)
    return output
