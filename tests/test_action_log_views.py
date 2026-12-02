from dm.ontology import actions as A


def _record(action_id: str, status: str = "pending") -> dict:
    return {
        "action_id": action_id,
        "ts": "2026-12-02T09:00:00Z",
        "action": "adjust_safety_stock",
        "target": "M0001",
        "before": {"safety_stock": 10},
        "after": {"safety_stock": 20},
        "status": status,
        "user": "operator",
        "role": "管理层",
    }


def test_action_views_ignore_unrelated_malformed_records(monkeypatch):
    valid = _record("ACT-VALID")
    records = [None, {}, {"action_id": 123, "status": "pending"}, valid]
    monkeypatch.setattr(A, "read_log", lambda name: records if name == "action_log" else [])

    assert A.pending_actions() == [valid]
    assert A.action_history() == [valid]


def test_malformed_latest_state_does_not_revive_older_pending_action(monkeypatch):
    pending = _record("ACT-CORRUPTED")
    malformed_latest = {"action_id": "ACT-CORRUPTED", "status": "executed"}
    records = [pending, malformed_latest]
    monkeypatch.setattr(A, "read_log", lambda name: records if name == "action_log" else [])

    assert A.pending_actions() == []
    assert A.action_history() == []


def test_action_views_keep_latest_complete_state(monkeypatch):
    pending = _record("ACT-COMPLETE")
    executed = _record("ACT-COMPLETE", "executed")
    records = [pending, executed]
    monkeypatch.setattr(A, "read_log", lambda name: records if name == "action_log" else [])

    assert A.pending_actions() == []
    assert A.action_history() == [executed]
