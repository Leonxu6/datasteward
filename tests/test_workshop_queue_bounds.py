import sqlite3

import pytest

from dm.app.pages import workshop


class Cursor:
    description = [("id",), ("value",)]

    def __init__(self, rows, error=None):
        self.rows = rows
        self.error = error
        self.fetch_sizes = []

    def fetchmany(self, size):
        self.fetch_sizes.append(size)
        if self.error:
            raise self.error
        return self.rows[:size]


class Connection:
    def __init__(self, cursor):
        self.cursor = cursor
        self.closed = False

    def execute(self, sql):
        assert sql == "SELECT queue"
        return self.cursor

    def close(self):
        self.closed = True


def test_queue_query_returns_one_page_and_truncation_signal(monkeypatch):
    cursor = Cursor([(index, f"v{index}") for index in range(5)])
    connection = Connection(cursor)
    monkeypatch.setattr(workshop, "connect_ro", lambda: connection)

    rows, truncated = workshop._q("SELECT queue", limit=3)

    assert rows == [
        {"id": 0, "value": "v0"},
        {"id": 1, "value": "v1"},
        {"id": 2, "value": "v2"},
    ]
    assert truncated is True
    assert cursor.fetch_sizes == [4]
    assert connection.closed is True


def test_queue_query_reports_complete_short_page(monkeypatch):
    cursor = Cursor([(1, "only")])
    connection = Connection(cursor)
    monkeypatch.setattr(workshop, "connect_ro", lambda: connection)

    assert workshop._q("SELECT queue", limit=3) == ([{"id": 1, "value": "only"}], False)
    assert connection.closed is True


def test_queue_query_closes_connection_when_fetch_fails(monkeypatch):
    cursor = Cursor([], error=RuntimeError("read failed"))
    connection = Connection(cursor)
    monkeypatch.setattr(workshop, "connect_ro", lambda: connection)

    with pytest.raises(RuntimeError, match="read failed"):
        workshop._q("SELECT queue", limit=3)

    assert connection.closed is True


@pytest.mark.parametrize(
    ("description", "rows", "message"),
    [
        ([("id",), "value"], [(1, 2)], "malformed column metadata"),
        ([("id",), ("id",)], [(1, 2)], "duplicate column"),
        ([("id",), ("value",)], [(1,)], "row width"),
        ([("id",)], ["text row"], "non-text positional"),
        ([("id",)], [object()], "sized sequences"),
    ],
)
def test_queue_query_rejects_malformed_records_and_closes_connection(
    monkeypatch, description, rows, message
):
    cursor = Cursor(rows)
    cursor.description = description
    connection = Connection(cursor)
    monkeypatch.setattr(workshop, "connect_ro", lambda: connection)

    with pytest.raises(ValueError, match=message):
        workshop._q("SELECT queue", limit=3)

    assert connection.closed is True


@pytest.mark.parametrize("limit", [True, False, 0, -1, 101, 1.5, "15"])
def test_queue_query_rejects_invalid_limits_before_connect(monkeypatch, limit):
    monkeypatch.setattr(
        workshop,
        "connect_ro",
        lambda: (_ for _ in ()).throw(AssertionError("database should not be opened")),
    )

    with pytest.raises(ValueError, match="queue limit"):
        workshop._q("SELECT queue", limit=limit)


def test_delivery_queue_aggregates_repeated_lines_and_subtracts_allocations():
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        """
        CREATE TABLE sales_order (so_id TEXT, material_id TEXT, qty INTEGER, status TEXT);
        CREATE TABLE delivery_note (so_id TEXT, material_id TEXT, qty INTEGER);
        CREATE TABLE inventory (material_id TEXT, qty INTEGER);
        INSERT INTO sales_order VALUES
          ('SO-1', 'M-1', 5, '未完成'),
          ('SO-1', 'M-1', 7, '未完成'),
          ('SO-2', 'M-2', 4, '未完成'),
          ('SO-3', 'M-3', 8, '已取消');
        INSERT INTO delivery_note VALUES
          ('SO-1', 'M-1', 3),
          ('SO-1', 'M-1', 2),
          ('SO-2', 'M-2', 4);
        INSERT INTO inventory VALUES ('M-1', 4), ('M-1', 6), ('M-2', 20);
        """
    )
    try:
        rows = connection.execute(workshop._DELIVERY_QUEUE_SQL).fetchall()
    finally:
        connection.close()

    assert rows == [("SO-1", "M-1", 7, 10)]
