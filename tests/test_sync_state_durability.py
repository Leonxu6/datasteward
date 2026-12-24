import os
import stat

import pytest

import dm.connect.sync_state as sync_state


def test_atomic_state_writer_preserves_readable_state_at_byte_limit(tmp_path, monkeypatch):
    path = tmp_path / "cursor.json"
    cursor = {"cursor": "订单"}
    sync_state.atomic_write_json(path, cursor)
    byte_limit = path.stat().st_size
    monkeypatch.setattr(sync_state, "_MAX_STATE_BYTES", byte_limit)

    replacement = {"cursor": "库存"}
    sync_state.atomic_write_json(path, replacement)
    assert path.stat().st_size == byte_limit
    assert sync_state.load_json_mapping(path) == replacement

    with pytest.raises(ValueError, match="state exceeds"):
        sync_state.atomic_write_json(path, {"cursor": "库存1"})

    assert sync_state.load_json_mapping(path) == replacement
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(not hasattr(os, "O_DIRECTORY"), reason="platform has no directory handles")
def test_atomic_state_writer_syncs_parent_directory_after_replace(tmp_path, monkeypatch):
    path = tmp_path / "state" / "cursor.json"
    events: list[str] = []
    real_fsync = sync_state.os.fsync
    real_replace = sync_state.os.replace

    def tracking_fsync(fd: int) -> None:
        mode = sync_state.os.fstat(fd).st_mode
        events.append("directory-fsync" if stat.S_ISDIR(mode) else "file-fsync")
        real_fsync(fd)

    def tracking_replace(source, target) -> None:
        events.append("replace")
        real_replace(source, target)

    monkeypatch.setattr(sync_state.os, "fsync", tracking_fsync)
    monkeypatch.setattr(sync_state.os, "replace", tracking_replace)

    sync_state.atomic_write_json(path, {"cursor": 7})

    assert events == ["file-fsync", "replace", "directory-fsync"]
