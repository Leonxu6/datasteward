"""JSON contract shared by isolated worker arguments and results."""
import json
import math

MAX_CONTAINER_DEPTH = 64


def _reject_constant(token: str) -> None:
    raise ValueError("non-standard JSON number")


def _finite_float(token: str) -> float:
    # parse_constant does not see valid JSON exponents such as 1e400.
    number = float(token)
    if not math.isfinite(number):
        raise ValueError("JSON number exceeds the finite float range")
    return number


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _check_depth(value: object, depth: int = 0) -> None:
    if not isinstance(value, (dict, list)):
        return
    if depth >= MAX_CONTAINER_DEPTH:
        raise ValueError("worker JSON nesting is too deep")
    for child in value.values() if isinstance(value, dict) else value:
        _check_depth(child, depth + 1)


def decode_worker_json(payload: str) -> object:
    """Reject excessive nesting independently of the interpreter recursion limit."""
    try:
        value = json.loads(
            payload,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
            object_pairs_hook=_unique_object,
        )
        _check_depth(value)
        return value
    except RecursionError:
        raise ValueError("worker JSON nesting is too deep") from None
