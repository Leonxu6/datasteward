from decimal import Decimal, localcontext

import pytest

from dm.eval.grading import grade_numeric
from dm.eval.schema import EvalCaseError


def test_numeric_grader_preserves_decimal_precision():
    expected = Decimal("12345678901234567890.1250")
    ok, rendered = grade_numeric([(expected,)], "value=12345678901234567890.125")
    assert ok is True
    assert rendered == "12345678901234567890.125"


def test_numeric_grader_rejects_non_finite_decimals():
    with pytest.raises(EvalCaseError, match="finite"):
        grade_numeric([(Decimal("NaN"),)], "NaN")


def test_numeric_grader_does_not_round_large_integral_truth():
    expected = 9007199254740993
    assert grade_numeric([(expected,)], "value=9007199254740993") == (True, str(expected))
    assert grade_numeric([(expected,)], "value=9007199254740992") == (False, str(expected))


def test_numeric_grader_does_not_round_decimal_truth_to_context_precision():
    exact = "1234567890123456789012345678.125"
    expected = Decimal(exact + "00")
    with localcontext() as context:
        context.prec = 8
        assert grade_numeric([(expected,)], "value=" + exact) == (True, exact)
        assert grade_numeric([(expected,)], "value=1234567900000000000000000000") == (False, exact)


@pytest.mark.parametrize(
    ("truth", "answer", "neighbor"),
    [
        (1.0000000000000002, "1.0000000000000002", "1"),
        (0.9999999999999999, "0.9999999999999999", "1"),
        (1e23, "1e+23", "99999999999999991611392"),
    ],
)
def test_numeric_grader_uses_round_trip_float_text(truth, answer, neighbor):
    assert grade_numeric([(truth,)], answer) == (True, answer)
    assert grade_numeric([(truth,)], neighbor) == (False, answer)


def test_numeric_grader_preserves_simple_float_display():
    assert grade_numeric([(12.0,)], "12") == (True, "12")
    assert grade_numeric([(-0.0,)], "0") == (True, "0")


def test_numeric_grader_keeps_extreme_decimal_exponents_compact():
    assert grade_numeric([(Decimal("1e-1000000"),)], "value=1e-1000000") == (True, "1E-1000000")
