"""文件连接器：CSV / Excel（接 MES 导出、线下台账）。"""
import csv
import io
import os
import stat
from os import PathLike
from pathlib import Path
from typing import Optional

from dm.config import FILE_SOURCE_DIR
from dm.connect.base import ColumnDef, Connector, DatasetDef, Source, normalize_read_limit, read_row_budget

_EXTS = (".csv", ".xlsx", ".xls")
_EXT_PRIORITY = {ext: idx for idx, ext in enumerate(_EXTS)}
_TEMP_PREFIXES = ("~$", "._")
_MAX_COLUMN_NAME = 256
_MAX_FILE_ROWS = read_row_budget(None)


def default_file_source() -> Source:
    return Source(name="file_drop", source_type="file", params={"dir": str(FILE_SOURCE_DIR)}, description="文件源（CSV/Excel，接 MES 导出/线下表）")


def _dtype_to_base(dtype) -> str:
    s = str(dtype).lower()
    if s.startswith(("int", "uint")): return "integer"
    if s.startswith("float"): return "double"
    if s.startswith("datetime"): return "timestamp"
    if s in {"bool", "boolean"}: return "boolean"
    return "varchar"


class FileConnector(Connector):
    source_type = "file"

    def _dir(self) -> Path:
        raw = self.source.params.get("dir", FILE_SOURCE_DIR)
        if not isinstance(raw, (str, PathLike)):
            raise ValueError(f"文件源目录必须是路径字符串: {raw!r}")
        if isinstance(raw, str):
            if not raw.strip():
                raise ValueError("文件源目录不能为空")
            if raw != raw.strip():
                raise ValueError(f"文件源目录不能包含首尾空白: {raw!r}")
        try:
            return Path(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"文件源目录不是有效路径: {raw!r}") from exc

    def _validated_dir(self) -> Path:
        d = self._dir()
        if not d.exists(): raise FileNotFoundError(f"文件源目录不存在: {d}")
        if not d.is_dir(): raise NotADirectoryError(f"文件源路径不是目录: {d}")
        return d

    @staticmethod
    def _validate_name(name: str) -> str:
        if not isinstance(name, str) or not name.strip(): raise ValueError("文件源数据集名称不能为空")
        if name != name.strip(): raise ValueError(f"文件源数据集名称不能包含首尾空白: {name!r}")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in name): raise ValueError(f"文件源数据集名称不能包含控制字符: {name!r}")
        if Path(name).name != name or "/" in name or "\\" in name or name in {".", ".."}: raise ValueError(f"文件源数据集名称只能是当前目录下的文件名或 stem: {name!r}")
        return name

    @staticmethod
    def _validate_cursor(cursor_col) -> str:
        if not isinstance(cursor_col, str) or not cursor_col.strip():
            raise ValueError("增量读取提供 since 时必须同时提供非空 cursor_col")
        if cursor_col != cursor_col.strip():
            raise ValueError(f"cursor_col 不能包含首尾空白: {cursor_col!r}")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in cursor_col):
            raise ValueError(f"cursor_col 不能包含控制字符: {cursor_col!r}")
        return cursor_col

    @staticmethod
    def _normalize_column_name(column) -> str:
        try:
            name = str(column)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"文件列名无法转换为文本 ({exc.__class__.__name__})") from exc
        if not name or not name.strip():
            raise ValueError("文件列名不能为空")
        if len(name) > _MAX_COLUMN_NAME:
            raise ValueError(f"文件列名过长（最大 {_MAX_COLUMN_NAME} 字符）")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
            raise ValueError("文件列名不能包含控制字符")
        return name

    @classmethod
    def _normalized_column_names(cls, columns) -> list[str]:
        names = [cls._normalize_column_name(column) for column in columns]
        folded = [name.casefold() for name in names]
        if len(folded) != len(set(folded)):
            raise ValueError("文件列名规范化后存在重复")
        return names

    @classmethod
    def _normalize_columns(cls, df):
        names = cls._normalized_column_names(df.columns)
        df.columns = names
        return df

    @classmethod
    def _validate_csv_header(cls, handle) -> None:
        """Reject duplicate source headers before pandas can silently mangle them."""
        text = io.TextIOWrapper(handle, encoding="utf-8-sig", newline="")
        try:
            try:
                header = next(csv.reader(text))
            except StopIteration:
                return
            except (csv.Error, UnicodeError) as exc:
                raise ValueError("CSV 表头无法解析") from exc
            cls._normalized_column_names(header)
        finally:
            text.detach()
            handle.seek(0)

    def _supported_files(self, d: Optional[Path] = None) -> list[Path]:
        d = d or self._validated_dir()
        return sorted(
            (
                p for p in d.iterdir()
                if not p.is_symlink()
                and not p.name.startswith(_TEMP_PREFIXES)
                and p.is_file()
                and p.suffix.lower() in _EXTS
            ),
            key=lambda p: (p.stem.casefold(), _EXT_PRIORITY[p.suffix.lower()], p.name.casefold(), p.name),
        )

    def _logical_files(self, d: Optional[Path] = None) -> list[Path]:
        groups: dict[str, list[Path]] = {}
        for p in self._supported_files(d):
            self._validate_name(p.stem)
            groups.setdefault(p.stem.casefold(), []).append(p)
        chosen = []
        for group in groups.values():
            best_priority = min(_EXT_PRIORITY[p.suffix.lower()] for p in group)
            preferred = [p for p in group if _EXT_PRIORITY[p.suffix.lower()] == best_priority]
            if len(preferred) > 1:
                names = ", ".join(sorted(p.name for p in preferred))
                raise ValueError(f"文件源 stem 存在仅大小写不同的歧义: {preferred[0].stem!r} -> {names}")
            chosen.append(preferred[0])
        return chosen

    @staticmethod
    def _single_casefold_match(paths: list[Path], requested: str, attr: str) -> Optional[Path]:
        folded = requested.casefold()
        matches = [p for p in paths if getattr(p, attr).casefold() == folded]
        if len(matches) > 1:
            names = ", ".join(sorted(p.name for p in matches))
            raise ValueError(f"文件源名称存在仅大小写不同的歧义: {requested!r} -> {names}")
        return matches[0] if matches else None

    def _path(self, name: str) -> Path:
        d = self._validated_dir(); name = self._validate_name(name); files = self._supported_files(d)
        literal = next((p for p in files if p.name == name), None)
        if literal is not None: return literal
        exact = self._single_casefold_match(files, name, "name")
        if exact is not None: return exact
        by_stem = [p for p in files if p.stem.casefold() == name.casefold()]
        if by_stem:
            best_priority = min(_EXT_PRIORITY[p.suffix.lower()] for p in by_stem)
            preferred = [p for p in by_stem if _EXT_PRIORITY[p.suffix.lower()] == best_priority]
            if len(preferred) > 1:
                names = ", ".join(sorted(p.name for p in preferred))
                raise ValueError(f"文件源 stem 存在仅大小写不同的歧义: {name!r} -> {names}")
            return preferred[0]
        raise FileNotFoundError(f"文件源未找到: {name}（目录 {d}）")

    def _read_df(self, path: Path, nrows: Optional[int] = None):
        import pandas as pd
        if path.is_symlink():
            raise ValueError("文件源不能是符号链接")
        flags = os.O_RDONLY
        flags |= getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NONBLOCK", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError("文件源必须是普通文件")
            with os.fdopen(descriptor, "rb") as handle:
                descriptor = -1
                if path.suffix.lower() == ".csv":
                    self._validate_csv_header(handle)
                    return pd.read_csv(handle, nrows=nrows)
                return pd.read_excel(handle, nrows=nrows)
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def test_connection(self) -> tuple:
        try:
            d = self._dir()
        except ValueError as exc:
            return False, str(exc)
        if not d.exists(): return False, f"目录不存在: {d}"
        if not d.is_dir(): return False, f"路径不是目录: {d}"
        return True, "ok"

    def introspect(self) -> list:
        d = self._validated_dir()
        out = []
        for p in self._logical_files(d):
            try:
                df = self._normalize_columns(self._read_df(p, nrows=100))
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"读取文件元数据失败: {p.name} ({exc.__class__.__name__})") from exc
            cols = [ColumnDef(name=c, data_type=_dtype_to_base(df[c].dtype)) for c in df.columns]
            out.append(DatasetDef(name=self._validate_name(p.stem), columns=cols))
        return out

    def read_table(self, name: str, limit: Optional[int] = None, cursor_col: Optional[str] = None, since=None) -> tuple:
        limit = normalize_read_limit(limit); incremental = since is not None
        if cursor_col is not None and since is None: raise ValueError("增量读取提供 cursor_col 时必须同时提供 since")
        if incremental: cursor_col = self._validate_cursor(cursor_col)
        bounded_scan = incremental or limit is None or limit > _MAX_FILE_ROWS
        nrows = _MAX_FILE_ROWS + 1 if bounded_scan else limit
        df = self._normalize_columns(self._read_df(self._path(name), nrows=nrows))
        if len(df) > _MAX_FILE_ROWS:
            raise RuntimeError(f"文件源读取超过 {_MAX_FILE_ROWS} 行预算")
        if incremental:
            if cursor_col not in df.columns: raise ValueError(f"增量游标列不存在: {cursor_col}")
            try:
                mask = df[cursor_col] > since
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"增量游标比较失败: {cursor_col!r} dtype={df[cursor_col].dtype}, since_type={type(since).__name__}"
                ) from exc
            df = df[mask]
            if limit is not None: df = df.head(limit)
        cols = list(df.columns); rows = [tuple(r) for r in df.itertuples(index=False, name=None)]
        return cols, rows

    def capabilities(self) -> dict:
        return {"snapshot": True, "incremental": True, "cdc": False}
