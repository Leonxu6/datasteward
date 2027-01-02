import json

import pytest

from dm.kg import graph_cli


def test_parse_args_accepts_json_objects():
    assert graph_cli._parse_args('{"entity_id":"M0001","limit":3}') == {"entity_id": "M0001", "limit": 3}


@pytest.mark.parametrize("raw", ["[1,2]", '"text"', "null", "true", "1"])
def test_parse_args_rejects_non_object_json(raw):
    with pytest.raises(ValueError, match="JSON 对象"):
        graph_cli._parse_args(raw)


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_parse_args_rejects_nonstandard_json_constants(constant):
    with pytest.raises(ValueError, match="必须是合法 JSON"):
        graph_cli._parse_args('{"limit":' + constant + "}")


@pytest.mark.parametrize("value", ["1e400", "-1e400", "[" * 2000 + "]" * 2000])
def test_graph_cli_rejects_unrepresentable_args_before_query(monkeypatch, capsys, value):
    raw = '{"private":"not-for-logs","limit":' + value + '}'
    monkeypatch.setattr(graph_cli.sys, "argv", ["graph_cli", "find_related", raw])
    assert graph_cli.main() == 2
    output = capsys.readouterr()
    assert output.err == ""
    assert output.out.startswith("DMJSON:")
    assert json.loads(output.out.removeprefix("DMJSON:")) == {"error": "graph CLI 参数必须是合法 JSON"}


def test_parse_args_rejects_duplicate_object_keys():
    with pytest.raises(ValueError, match="必须是合法 JSON"):
        graph_cli._parse_args('{"limit":3,"limit":99}')


def test_parse_args_redacts_json_decoder_details():
    secret = "super-secret-token"
    with pytest.raises(ValueError, match="必须是合法 JSON") as exc_info:
        graph_cli._parse_args('{"token":"' + secret)
    assert secret not in str(exc_info.value)


def test_parse_args_rejects_non_text_inputs():
    with pytest.raises(ValueError, match="JSON 文本"):
        graph_cli._parse_args(b'{"entity_id":"M0001"}')


def test_parse_args_rejects_oversized_payload_before_json_decode():
    raw = '{"entity_id":"' + ("M" * graph_cli._MAX_ARGS_CHARS) + '"}'
    with pytest.raises(ValueError, match="大小上限"):
        graph_cli._parse_args(raw)


def test_emit_uses_strict_json(capsys):
    graph_cli._emit({"ok": True, "items": [1, 2]})
    line = capsys.readouterr().out.strip()
    assert line.startswith("DMJSON:")
    assert json.loads(line.removeprefix("DMJSON:")) == {"ok": True, "items": [1, 2]}


def test_emit_rejects_nonstandard_json_numbers():
    with pytest.raises(ValueError):
        graph_cli._emit({"value": float("nan")})
