import pytest

from dm.orchestration.health_alerts import HealthAlertInputError, normalize_failures


def test_health_summary_result_count_is_bounded():
    summary = {"results": [{"id": f"c{i}", "status": "ok"} for i in range(1_001)]}
    with pytest.raises(HealthAlertInputError, match="more than 1000"):
        normalize_failures(summary)


def test_failure_render_cap_does_not_skip_validation_of_later_results():
    summary = {
        "results": [
            {"id": f"check-{index}", "status": "fail", "message": "down"}
            for index in range(100)
        ]
        + [{"id": "corrupt", "status": "unknown", "message": "bad state"}]
    }

    with pytest.raises(HealthAlertInputError, match="invalid status"):
        normalize_failures(summary)
