import pytest

from dm.orchestration.health_alerts import deliver_alert


def test_push_alert_reports_success_after_delivery():
    delivered = []

    assert deliver_alert(delivered.append, "healthy") is True
    assert delivered == ["healthy"]


@pytest.mark.parametrize("error", [RuntimeError("offline"), SystemExit("missing webhook")])
def test_push_alert_contains_delivery_failures(error):
    def fail(_message):
        raise error

    assert deliver_alert(fail, "alert") is False
