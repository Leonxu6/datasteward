"""Delivery actions must stay within one order item and its unfulfilled quantity."""

from dm.ontology import actions
from dm.security import User


class Cursor:
    def __init__(self, results):
        self.results = iter(results)
        self.current = None
        self.executed = []

    def execute(self, sql, params):
        self.executed.append((sql, params))
        self.current = next(self.results)

    def fetchone(self):
        return self.current

    def fetchmany(self, size):
        assert size == 2
        return self.current


class Connection:
    def __init__(self):
        self.rollbacks = 0
        self.commits = 0

    def rollback(self):
        self.rollbacks += 1

    def commit(self):
        self.commits += 1


USER = User("warehouse", role="仓管", purpose="履约")
PARAMS = {"so_id": "SO-1", "material_id": "M-2", "qty": 4}


def test_delivery_validation_requires_material_scope():
    assert actions._validate("create_delivery", {"so_id": "SO-1", "qty": 1}) == "so_id、material_id 必填"


def test_delivery_rejects_quantity_above_remaining(monkeypatch):
    cursor = Cursor([None, [("C-1", 10)], (7,)])
    connection = Connection()
    audits = []
    monkeypatch.setattr(actions, "_audit_action", lambda *args, **kwargs: audits.append((args, kwargs)))

    result = actions._h_create_delivery(
        cursor, connection, "ACT-1", "create_delivery", dict(PARAMS, qty=4), USER, False
    )

    assert result["ok"] is False
    assert "剩余 3 < 发货 4" in result["error"]
    assert connection.rollbacks == 1
    assert len(cursor.executed) == 3  # 库存不应在订单剩余量已失败后继续查询
    assert cursor.executed[1][1] == ("SO-1", "M-2")
    assert cursor.executed[2][1] == ("SO-1", "M-2")
    assert audits


def test_delivery_preview_reports_exact_remaining_quantity(monkeypatch):
    cursor = Cursor([None, [("C-1", 10)], (3,), (20,)])
    connection = Connection()
    records = []
    monkeypatch.setattr(actions, "_new_id", lambda prefix="ACT": prefix + "-1")
    monkeypatch.setattr(actions, "_record", lambda *args, **kwargs: records.append((args, kwargs)))
    monkeypatch.setattr(actions, "_audit_action", lambda *args, **kwargs: None)

    result = actions._h_create_delivery(
        cursor, connection, "ACT-1", "create_delivery", dict(PARAMS), USER, False
    )

    assert result["status"] == "pending_approval"
    assert result["preview"]["ordered_qty"] == 10
    assert result["preview"]["previously_allocated"] == 3
    assert result["preview"]["remaining_after"] == 3
    assert result["preview"]["material_id"] == "M-2"
    assert connection.rollbacks == 1
    assert records
