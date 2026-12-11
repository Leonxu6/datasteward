"""Descriptor-owned helpers for bounded local runtime artifacts."""
from __future__ import annotations

import os
import stat
from pathlib import Path

_READ_CHUNK_BYTES = 64 * 1024


def read_bounded_text(path: Path, *, max_bytes: int) -> str:
    """Read one stable regular file as UTF-8 without following a final symlink."""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")
    expected = os.lstat(path)
    if stat.S_ISLNK(expected.st_mode):
        raise ValueError("artifact must not be a symbolic link")
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        metadata = os.fstat(fd)
        if (metadata.st_dev, metadata.st_ino) != (expected.st_dev, expected.st_ino):
            raise ValueError("artifact changed while it was being opened")
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("artifact must be a regular file")
        if metadata.st_size > max_bytes:
            raise ValueError("artifact exceeds its size limit")
        signature = (
            metadata.st_dev,
            metadata.st_ino,
            metadata.st_size,
            metadata.st_mtime_ns,
            metadata.st_ctime_ns,
        )
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(fd, min(_READ_CHUNK_BYTES, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        if len(payload) > max_bytes:
            raise ValueError("artifact exceeds its size limit")
        final_metadata = os.fstat(fd)
        final_signature = (
            final_metadata.st_dev,
            final_metadata.st_ino,
            final_metadata.st_size,
            final_metadata.st_mtime_ns,
            final_metadata.st_ctime_ns,
        )
        if final_signature != signature or len(payload) != final_metadata.st_size:
            raise ValueError("artifact changed while it was being read")
        return payload.decode("utf-8")
    finally:
        os.close(fd)
