"""Session 记录的 CSV 导出（design.md「SQLite 模式」尾注，Req 13.4）。

口径：按 `started_at` 落在 `[start, end]` 内筛选（**含端点**，`None` 表示该侧不设界），
表头与列顺序**等于** `sessions` 表的列集合（`store_sqlite.SESSION_COLUMNS`）。因此
CSV 与库表逐列一致；无匹配记录时仍写出表头并返回 0 行。

时间界可以是 `datetime` 或已格式化的 ISO-8601 字符串；比较在 ISO 文本上进行，与
`started_at` 的存储形式一致（都由 `datetime.isoformat()` 得来）。若同时给出
`start` 与 `end` 且 `start > end`，返回 `Err(storage_config_invalid)` 而不下发查询。

**NULL / 布尔 / 空值口径**：
* SQLite 里 `success` 是 INTEGER 0/1，读回也是 int，`csv.writer` 直接输出 `0` / `1`
  （不是 `True` / `False`）；
* `path_length_ratio` 存 NULL → 读回 None → CSV 输出空串（不是 `"None"`）；
* `trainee_alias` / `metrics_extensions_json` 为 NULL 同样输出空串。

**隐私约束（Req 13.6、19.3）**：导出列就是表列，与受训者相关的只有可选匿名标识
`trainee_alias`；不导出、也无处导出任何可直接识别自然人的字段。

只依赖标准库 `csv` / `sqlite3` / `os` / `pathlib` / `datetime`：不 import SOFA / ZMQ /
msgpack / `sim.haptics`（Req 17.2、9.7）。

用法：

    res = export_sessions_csv("data/sessions.db", "out/sessions.csv",
                              start="2025-01-01T00:00:00",
                              end="2025-01-31T23:59:59")
    if res.is_err:
        logger.error(res.error.code, **res.error.as_context())
    else:
        print("导出 {0} 行".format(res.value))
"""

from __future__ import annotations

import csv
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple, Union

from sim.assessment.store_sqlite import (
    ERR_SQLITE_WRITE_FAILED,
    ERR_STORAGE_CONFIG_INVALID,
    SESSION_COLUMNS,
    StorageError,
)
from sim.core.result import Err, Ok, Result

__all__ = [
    "ERR_CSV_EXPORT_FAILED",
    "CSV_COLUMNS",
    "export_sessions_csv",
]

#: 写 CSV 失败（磁盘、权限）时的内部错误码；不面向客户端广播。
ERR_CSV_EXPORT_FAILED = "csv_export_failed"

#: 表头 & 列顺序 = `sessions` 表列集合（Req 13.4）。
CSV_COLUMNS: Tuple[str, ...] = tuple(SESSION_COLUMNS)


def export_sessions_csv(
    database_path: Union[str, "os.PathLike[str]"],
    out_path: Union[str, "os.PathLike[str]"],
    start: Any = None,
    end: Any = None,
) -> Result[int, StorageError]:
    """导出 `[start, end]` 内的 Session 记录为 CSV，返回写出的数据行数。"""

    db_text = _normalize_path(database_path)
    if not db_text:
        return Err(
            StorageError(
                code=ERR_STORAGE_CONFIG_INVALID,
                field="database_path",
                message="database_path 必须是非空路径",
            )
        )
    out_text = _normalize_path(out_path)
    if not out_text:
        return Err(
            StorageError(
                code=ERR_STORAGE_CONFIG_INVALID,
                field="out_path",
                message="out_path 必须是非空路径",
            )
        )

    bounds_res = _resolve_bounds(start, end)
    if bounds_res.is_err:
        return Err(bounds_res.error)
    start_iso, end_iso = bounds_res.value

    query_res = _select_rows(db_text, start_iso, end_iso)
    if query_res.is_err:
        return Err(query_res.error)
    rows = query_res.value

    return _write_csv(out_text, rows)


# --- 时间界归一化 -----------------------------------------------------------


def _resolve_bounds(
    start: Any, end: Any
) -> Result[Tuple[Optional[str], Optional[str]], StorageError]:
    try:
        start_iso = _as_iso(start, "start")
        end_iso = _as_iso(end, "end")
    except _BoundError as err:
        return Err(
            StorageError(
                code=ERR_STORAGE_CONFIG_INVALID,
                field=err.field,
                message=err.message,
            )
        )
    if start_iso is not None and end_iso is not None and start_iso > end_iso:
        return Err(
            StorageError(
                code=ERR_STORAGE_CONFIG_INVALID,
                field="start",
                message="start ({0}) 必须 <= end ({1})".format(start_iso, end_iso),
            )
        )
    return Ok((start_iso, end_iso))


class _BoundError(Exception):
    """内部：时间界取值非法。公共边界统一转成 `Err(StorageError)`。"""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


def _as_iso(value: Any, field: str) -> Optional[str]:
    """把 `datetime` / ISO 字符串规整为可与 `started_at` 直接比较的文本。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        return text
    raise _BoundError(
        field,
        "{0} 必须是 datetime、ISO-8601 字符串或 None，实际为 {1!r}".format(field, value),
    )


# --- 取数 -------------------------------------------------------------------


def _select_rows(
    database_path: str, start_iso: Optional[str], end_iso: Optional[str]
) -> Result[List[Tuple[Any, ...]], StorageError]:
    clauses = []  # type: List[str]
    params = []  # type: List[Any]
    if start_iso is not None:
        clauses.append("started_at >= ?")
        params.append(start_iso)
    if end_iso is not None:
        clauses.append("started_at <= ?")
        params.append(end_iso)
    sql = "SELECT {0} FROM sessions".format(", ".join(SESSION_COLUMNS))
    if clauses:
        sql = "{0} WHERE {1}".format(sql, " AND ".join(clauses))
    sql = "{0} ORDER BY started_at ASC, session_id ASC".format(sql)

    try:
        conn = sqlite3.connect(database_path)
    except (sqlite3.Error, OSError) as exc:
        return Err(
            StorageError(
                code=ERR_SQLITE_WRITE_FAILED,
                field="database_path",
                message="打开 SQLite 失败（{0}）：{1}".format(database_path, exc),
            )
        )
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
    except (sqlite3.Error, OSError) as exc:
        return Err(
            StorageError(
                code=ERR_SQLITE_WRITE_FAILED,
                field="database_path",
                message="查询 SQLite 失败（{0}）：{1}".format(database_path, exc),
            )
        )
    finally:
        try:
            conn.close()
        except sqlite3.Error:  # pragma: no cover - 关闭失败无可补救
            pass
    return Ok(list(rows))


# --- 写盘 -------------------------------------------------------------------


def _write_csv(
    out_path: str, rows: Sequence[Sequence[Any]]
) -> Result[int, StorageError]:
    try:
        _ensure_parent_dir(out_path)
        # newline="" 是 csv 模块在 Windows 上不产生空行的官方口径。
        with open(out_path, "w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(CSV_COLUMNS)
            for row in rows:
                writer.writerow(_row_cells(row))
    except (OSError, csv.Error) as exc:
        return Err(
            StorageError(
                code=ERR_CSV_EXPORT_FAILED,
                field="out_path",
                message="写 CSV 文件失败（{0}）：{1}".format(out_path, exc),
            )
        )
    return Ok(len(rows))


def _row_cells(row: Sequence[Any]) -> List[Any]:
    """按 CSV_COLUMNS 顺序取值；NULL → 空串（`csv.writer` 会字面写入空）。

    行来自 `SELECT SESSION_COLUMNS FROM sessions`，顺序天然对齐；这里只把 None
    折成空串，其余值 `csv.writer` 会用 `str()` 转义。`success` 已经是 int 0/1、
    `path_length_ratio` 保持 float 或空串。
    """
    return ["" if value is None else value for value in row]


# --- 路径工具 ---------------------------------------------------------------


def _normalize_path(value: Union[str, "os.PathLike[str]", None]) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, Path):
        return str(value)
    try:
        return os.fspath(value)
    except TypeError:
        return ""


def _ensure_parent_dir(path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
