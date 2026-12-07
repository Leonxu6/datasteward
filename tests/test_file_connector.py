"""FileConnector 的纯单元测试：目录校验、文件解析、类型归一与增量读取边界。"""

import os
from pathlib import Path

import pandas as pd
import pytest

from dm.connect.base import Source
from dm.connect.file import FileConnector, _dtype_to_base


def _connector(path: Path) -> FileConnector:
    return FileConnector(Source(name="test_files", source_type="file", params={"dir": str(path)}))


@pytest.mark.parametrize(("dtype", "expected"), [("int64", "integer"), ("Int64", "integer"), ("uint32", "integer"), ("Float64", "double"), ("bool", "boolean"), ("boolean", "boolean"), ("datetime64[ns]", "timestamp"), ("object", "varchar")])
def test_dtype_to_base_handles_numpy_and_nullable_pandas_dtypes(dtype, expected):
    assert _dtype_to_base(dtype) == expected


def test_connection_rejects_regular_file(tmp_path):
    source_path = tmp_path / "not-a-directory"; source_path.write_text("data", encoding="utf-8")
    ok, message = _connector(source_path).test_connection()
    assert ok is False and "不是目录" in message


@pytest.mark.parametrize("configured_dir", [None, "", "   ", 123, True])
def test_connection_rejects_invalid_directory_config(configured_dir):
    connector = FileConnector(Source(name="files", source_type="file", params={"dir": configured_dir}))
    ok, message = connector.test_connection()
    assert ok is False and "目录" in message


@pytest.mark.parametrize("configured_dir", [None, "", "   ", 123, True])
def test_introspect_rejects_invalid_directory_config(configured_dir):
    connector = FileConnector(Source(name="files", source_type="file", params={"dir": configured_dir}))
    with pytest.raises(ValueError, match="目录"):
        connector.introspect()


def test_introspect_rejects_missing_source_directory(tmp_path):
    with pytest.raises(FileNotFoundError, match="目录不存在"):
        _connector(tmp_path / "missing").introspect()


def test_introspect_rejects_regular_file_source(tmp_path):
    source_path = tmp_path / "not-a-directory"; source_path.write_text("data", encoding="utf-8")
    with pytest.raises(NotADirectoryError, match="不是目录"):
        _connector(source_path).introspect()


def test_introspect_redacts_supported_file_read_errors(tmp_path, monkeypatch):
    broken = tmp_path / "broken.csv"; broken.write_text("id\n1\n", encoding="utf-8")
    connector = _connector(tmp_path)

    def fail_read(path, nrows=None):
        raise RuntimeError("parse failed: password=secret")

    monkeypatch.setattr(connector, "_read_df", fail_read)
    with pytest.raises(ValueError, match=r"读取文件元数据失败: broken\.csv \(RuntimeError\)") as exc_info:
        connector.introspect()
    assert "password=secret" not in str(exc_info.value)


def test_read_table_rejects_path_traversal(tmp_path):
    (tmp_path / "orders.csv").write_text("id\n1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="当前目录"): _connector(tmp_path).read_table("../orders")


@pytest.mark.parametrize("requested_name", [" orders", "orders ", "\torders", "orders\n"])
def test_read_table_rejects_padded_dataset_names(tmp_path, requested_name):
    (tmp_path / "orders.csv").write_text("id\n1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="首尾空白"): _connector(tmp_path).read_table(requested_name)


@pytest.mark.parametrize("requested_name", ["orders", "Orders.CSV"])
def test_read_table_resolves_case_insensitive_csv_names(tmp_path, requested_name):
    (tmp_path / "Orders.CSV").write_text("id,name\n1,alpha\n2,beta\n", encoding="utf-8")
    columns, rows = _connector(tmp_path).read_table(requested_name, limit=1)
    assert columns == ["id", "name"] and rows == [(1, "alpha")]


def test_exact_filename_disambiguates_case_collisions(tmp_path):
    (tmp_path / "orders.csv").write_text("id\n1\n", encoding="utf-8")
    (tmp_path / "Orders.csv").write_text("id\n2\n", encoding="utf-8")
    columns, rows = _connector(tmp_path).read_table("Orders.csv")
    assert columns == ["id"] and rows == [(2,)]


def test_case_insensitive_filename_lookup_rejects_ambiguous_collisions(tmp_path):
    (tmp_path / "orders.csv").write_text("id\n1\n", encoding="utf-8")
    (tmp_path / "Orders.csv").write_text("id\n2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="仅大小写不同的歧义"):
        _connector(tmp_path).read_table("ORDERS.CSV")


def test_case_insensitive_stem_lookup_rejects_ambiguous_best_format(tmp_path):
    (tmp_path / "orders.csv").write_text("id\n1\n", encoding="utf-8")
    (tmp_path / "Orders.csv").write_text("id\n2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="stem 存在仅大小写不同的歧义"):
        _connector(tmp_path).read_table("orders")


def test_introspect_rejects_casefold_ambiguous_stems(tmp_path):
    (tmp_path / "orders.csv").write_text("id\n1\n", encoding="utf-8")
    (tmp_path / "Orders.csv").write_text("id\n2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="stem 存在仅大小写不同的歧义"):
        _connector(tmp_path).introspect()


@pytest.mark.parametrize("header", ["id,id", "ID,id"])
def test_csv_reader_rejects_duplicate_source_headers_before_pandas_mangles_them(
    tmp_path, header
):
    (tmp_path / "orders.csv").write_text(f"{header}\n1,2\n", encoding="utf-8")

    with pytest.raises(ValueError, match="列名规范化后存在重复"):
        _connector(tmp_path).read_table("orders")


def test_csv_header_parser_preserves_quoted_commas_and_utf8_bom(tmp_path):
    (tmp_path / "orders.csv").write_bytes(
        '\ufeff"order,id",name\n1,alpha\n'.encode("utf-8")
    )

    columns, rows = _connector(tmp_path).read_table("orders")

    assert columns == ["order,id", "name"]
    assert rows == [(1, "alpha")]


def test_duplicate_stem_keeps_csv_priority(tmp_path):
    (tmp_path / "orders.csv").write_text("id\n7\n", encoding="utf-8"); (tmp_path / "orders.xlsx").write_text("not a real workbook", encoding="utf-8")
    columns, rows = _connector(tmp_path).read_table("orders")
    assert columns == ["id"] and rows == [(7,)]


def test_introspect_deduplicates_same_logical_stem(tmp_path):
    (tmp_path / "orders.csv").write_text("id,name\n7,alpha\n", encoding="utf-8"); (tmp_path / "orders.xlsx").write_text("not a real workbook", encoding="utf-8"); (tmp_path / "customers.csv").write_text("id\n9\n", encoding="utf-8")
    datasets = _connector(tmp_path).introspect()
    assert [dataset.name for dataset in datasets] == ["customers", "orders"]
    assert next(dataset for dataset in datasets if dataset.name == "orders").col_names() == ["id", "name"]


def test_introspect_ignores_directories_named_like_supported_files(tmp_path):
    (tmp_path / "nested.csv").mkdir(); (tmp_path / "actual.csv").write_text("id,active\n1,true\n", encoding="utf-8")
    datasets = _connector(tmp_path).introspect()
    assert [dataset.name for dataset in datasets] == ["actual"] and datasets[0].col_names() == ["id", "active"]


def test_descriptor_reader_rejects_symlink_source(tmp_path):
    target = tmp_path / "outside.csv"
    target.write_text("id\n1\n", encoding="utf-8")
    link = tmp_path / "orders.csv"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("filesystem does not permit symlink creation")

    with pytest.raises(ValueError, match="符号链接"):
        _connector(tmp_path)._read_df(link)


@pytest.mark.skipif(
    not hasattr(os, "mkfifo") or not hasattr(os, "O_NONBLOCK"),
    reason="platform cannot create and reject FIFOs without blocking",
)
def test_descriptor_reader_rejects_fifo_without_blocking(tmp_path):
    fifo = tmp_path / "orders.csv"
    os.mkfifo(fifo)

    with pytest.raises(ValueError, match="普通文件"):
        _connector(tmp_path)._read_df(fifo)


def test_zero_limit_returns_no_rows(tmp_path):
    (tmp_path / "orders.csv").write_text("id\n1\n2\n", encoding="utf-8")
    columns, rows = _connector(tmp_path).read_table("orders", limit=0)
    assert columns == ["id"] and rows == []


def test_snapshot_limit_is_pushed_down_to_reader(tmp_path, monkeypatch):
    (tmp_path / "orders.csv").write_text("id\n1\n2\n3\n", encoding="utf-8"); connector = _connector(tmp_path); calls = []
    def fake_read(path, nrows=None):
        calls.append(nrows); df = pd.DataFrame({"id": [1, 2, 3]}); return df.head(nrows) if nrows is not None else df
    monkeypatch.setattr(connector, "_read_df", fake_read); columns, rows = connector.read_table("orders", limit=2)
    assert calls == [2] and columns == ["id"] and rows == [(1,), (2,)]


def test_incremental_limit_is_applied_after_cursor_filter(tmp_path, monkeypatch):
    (tmp_path / "orders.csv").write_text("id,updated_at\n", encoding="utf-8"); connector = _connector(tmp_path); calls = []
    def fake_read(path, nrows=None):
        calls.append(nrows); return pd.DataFrame({"id": [1, 2, 3], "updated_at": ["2026-07-01", "2026-08-01", "2026-08-07"]})
    monkeypatch.setattr(connector, "_read_df", fake_read); columns, rows = connector.read_table("orders", limit=1, cursor_col="updated_at", since="2026-07-15")
    assert calls == [100_001] and columns == ["id", "updated_at"] and rows == [(2, "2026-08-01")]


@pytest.mark.parametrize(
    ("limit", "cursor_col", "since"),
    [
        (None, None, None),
        (10, "updated_at", "2026-07-15"),
        (10, None, None),
    ],
)
def test_file_reads_reject_materialization_beyond_global_budget(
    tmp_path, monkeypatch, limit, cursor_col, since
):
    (tmp_path / "orders.csv").write_text("id,updated_at\n", encoding="utf-8")
    connector = _connector(tmp_path)
    calls = []

    monkeypatch.setattr("dm.connect.file._MAX_FILE_ROWS", 2)

    def fake_read(path, nrows=None):
        calls.append(nrows)
        return pd.DataFrame(
            {
                "id": [1, 2, 3],
                "updated_at": ["2026-07-01", "2026-08-01", "2026-08-07"],
            }
        )

    monkeypatch.setattr(connector, "_read_df", fake_read)

    with pytest.raises(RuntimeError, match="超过 2 行预算"):
        connector.read_table("orders", limit=limit, cursor_col=cursor_col, since=since)

    assert calls == [3]


def test_negative_limit_is_rejected(tmp_path):
    (tmp_path / "orders.csv").write_text("id\n1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="不能为负数"): _connector(tmp_path).read_table("orders", limit=-1)


@pytest.mark.parametrize("cursor_col", [None, "", "   ", 123])
def test_incremental_read_requires_nonempty_cursor_column(tmp_path, cursor_col):
    with pytest.raises(ValueError, match="非空 cursor_col"): _connector(tmp_path).read_table("orders", cursor_col=cursor_col, since="2026-07-01")


def test_incremental_read_rejects_cursor_without_since(tmp_path):
    with pytest.raises(ValueError, match="同时提供 since"):
        _connector(tmp_path).read_table("orders", cursor_col="updated_at")


def test_incremental_read_rejects_unknown_cursor_column(tmp_path):
    (tmp_path / "orders.csv").write_text("id,updated_at\n1,2026-08-01\n", encoding="utf-8")
    with pytest.raises(ValueError, match="游标列不存在"): _connector(tmp_path).read_table("orders", cursor_col="missing", since="2026-07-01")


def test_incremental_read_filters_rows(tmp_path):
    (tmp_path / "orders.csv").write_text("id,updated_at\n1,2026-07-01\n2,2026-08-01\n3,2026-08-07\n", encoding="utf-8")
    columns, rows = _connector(tmp_path).read_table("orders", cursor_col="updated_at", since="2026-07-15")
    assert columns == ["id", "updated_at"] and rows == [(2, "2026-08-01"), (3, "2026-08-07")]
