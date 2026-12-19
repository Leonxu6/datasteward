from __future__ import annotations

import json
from io import BytesIO
from unittest.mock import patch

import dm.pipeline.health as health


class _Cursor:
    def __init__(self, rows=None, *, fail_execute=False):
        self.rows = list(rows or [])
        self.fail_execute = fail_execute
        self.closed = False
        self.executed = []

    def execute(self, query, params=None):
        self.executed.append((query, params))
        if self.fail_execute:
            raise RuntimeError("database unavailable password=secret")
        return self

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchmany(self, size):
        return self.rows[:size]

    def close(self):
        self.closed = True


class _Connection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


class _Warehouse:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False

    def execute(self, query):
        return self._cursor.execute(query)

    def close(self):
        self.closed = True


def test_cdc_reconcile_closes_connections_and_cursors_after_success():
    pg_cursor = _Cursor([(2,)])
    pg = _Connection(pg_cursor)
    sr_cursor = _Cursor([(2,)])
    sr = _Warehouse(sr_cursor)
    with (
        patch.object(health, "_pg", return_value=pg),
        patch.object(health, "connect_ro", return_value=sr),
        patch.object(health, "business_table_names", return_value=["inventory"]),
    ):
        assert health.cdc_reconcile() == [
            {"table": "inventory", "source_pg": 2, "sink_sr": 2, "match": True}
        ]
    assert pg_cursor.closed is True
    assert pg.closed is True
    assert sr.closed is True


def test_cdc_reconcile_closes_resources_when_query_fails():
    pg_cursor = _Cursor(fail_execute=True)
    pg = _Connection(pg_cursor)
    sr = _Warehouse(_Cursor([(2,)]))
    with (
        patch.object(health, "_pg", return_value=pg),
        patch.object(health, "connect_ro", return_value=sr),
        patch.object(health, "business_table_names", return_value=["inventory"]),
    ):
        result = health.cdc_reconcile()
    assert result == {"error": "source/sink reconciliation failed"}
    assert "secret" not in result["error"]
    assert pg_cursor.closed is True
    assert pg.closed is True
    assert sr.closed is True


def test_cdc_reconcile_rejects_malformed_counts():
    invalid_rows = (None, (), (True,), (-1,), ("2",), (1, 2))
    for row in invalid_rows:
        pg_cursor = _Cursor([row] if row is not None else [])
        pg = _Connection(pg_cursor)
        sr = _Warehouse(_Cursor([(2,)]))
        with (
            patch.object(health, "_pg", return_value=pg),
            patch.object(health, "connect_ro", return_value=sr),
            patch.object(health, "business_table_names", return_value=["inventory"]),
        ):
            assert health.cdc_reconcile() == {"error": "source/sink reconciliation failed"}
        assert pg.closed is True
        assert sr.closed is True


def test_replication_slots_closes_cursor_and_connection():
    cursor = _Cursor([("slot_a", True)])
    pg = _Connection(cursor)
    with patch.object(health, "_pg", return_value=pg):
        assert health.replication_slots() == [{"slot": "slot_a", "active": True}]
    assert cursor.closed is True
    assert pg.closed is True


def test_replication_slot_failures_do_not_expose_driver_details():
    cursor = _Cursor(fail_execute=True)
    pg = _Connection(cursor)
    with patch.object(health, "_pg", return_value=pg):
        assert health.replication_slots() == {"error": "replication slot query failed"}


def test_flink_failures_do_not_expose_backend_details():
    with patch.object(health.urllib.request, "urlopen", side_effect=RuntimeError("token=secret")):
        result = health.flink_jobs()
    assert result == {"error": "Flink job query failed"}
    assert "secret" not in result["error"]


def test_flink_overview_requires_object_and_job_object_list():
    for payload in (None, [], "jobs", {"jobs": {}}, {"jobs": ["not-an-object"]}):
        with patch.object(
            health.urllib.request,
            "urlopen",
            return_value=BytesIO(json.dumps(payload).encode("utf-8")),
        ):
            assert health.flink_jobs() == {"error": "Flink job query failed"}


def test_flink_overview_accepts_missing_or_valid_jobs():
    cases = (
        ({}, []),
        ({"jobs": [{"jid": "j1", "state": "RUNNING"}]}, [{"jid": "j1", "state": "RUNNING"}]),
    )
    for payload, expected in cases:
        with patch.object(
            health.urllib.request,
            "urlopen",
            return_value=BytesIO(json.dumps(payload).encode("utf-8")),
        ):
            assert health.flink_jobs() == expected


def test_flink_overview_rejects_missing_ambiguous_or_dirty_job_ids():
    invalid_jobs = (
        [{}],
        [{"jid": ""}],
        [{"jid": " padded "}],
        [{"jid": "job-1\nshadow"}],
        [{"jid": "作业-1"}],
        [{"jid": "x" * (health._MAX_FLINK_JOB_ID + 1)}],
        [{"jid": "job-1"}, {"jid": "job-1"}],
        [{"jid": "JOB-1"}, {"jid": "job-1"}],
    )
    for jobs in invalid_jobs:
        with patch.object(
            health.urllib.request,
            "urlopen",
            return_value=BytesIO(json.dumps({"jobs": jobs}).encode("utf-8")),
        ):
            assert health.flink_jobs() == {"error": "Flink job query failed"}


def test_flink_overview_rejects_oversized_or_malformed_response_bodies():
    invalid_bodies = (
        b"x" * (health._MAX_FLINK_OVERVIEW_BYTES + 1),
        b"\xff",
        b"{not-json}",
        b'{"jobs":[],"jobs":[{"jid":"shadowed"}]}',
        b'{"jobs":[],"duration":NaN}',
        b'{"jobs":[],"duration":Infinity}',
    )
    for body in invalid_bodies:
        with patch.object(health.urllib.request, "urlopen", return_value=BytesIO(body)):
            assert health.flink_jobs() == {"error": "Flink job query failed"}


def test_flink_overview_rejects_excessive_job_catalog():
    payload = {"jobs": [{} for _ in range(health._MAX_FLINK_JOBS + 1)]}
    with patch.object(
        health.urllib.request,
        "urlopen",
        return_value=BytesIO(json.dumps(payload).encode("utf-8")),
    ):
        assert health.flink_jobs() == {"error": "Flink job query failed"}
