"""Session 持久化：SQLite 单文件库（design.md「SQLite 模式（Req 13）」，Req 13.1–13.4）。

本模块是 design.md `sessions` 表的可执行副本：`SESSION_COLUMNS` 与 `CREATE_TABLE_SQL`
逐列照抄设计文档的 DDL（列名、类型、顺序都不改），因此 `sim/bus/schema.py` 的
`SessionSummary`（含嵌套的 `MetricsSnapshot`）可以**直接**落库，`runtime_mode`、
`input_source`（Req 13.3）与 `metrics_extensions_json`（Req 20.12 预留）都在其中。

`SqliteStore` 是 `SessionRunner(store=...)` 的持久化钩子（`__call__ = write_session`）：

* 写入用参数化 `INSERT`，`session_id` 主键冲突会抛 `sqlite3.IntegrityError`；
* 任何 `sqlite3.Error` / `OSError` 都记一条 `logger.error("sqlite_write_failed", ...)`
  结构化日志（Req 13.5），然后：
    - 注入了 `fallback` 时把 `(summary, exc)` 转给它，透传其 `Result` 返回值；
    - 未注入 `fallback` 时返回 `Err(StorageError(code="sqlite_write_failed", ...))`。

**隐私约束（Req 13.6、19.3）**：表里与本模块写入的字段中，与受训者相关的只有可选
匿名标识 `trainee_alias`（可为 NULL）。任何可直接识别自然人的字段（姓名、病历号/MRN、
`hospital`、`patient_id` 等）一律不落盘 —— 表结构本身就是这条约束的执行点，日志上下文
也只包含 `session_id` 与 `detail` 这类中性字段。

只依赖标准库 `sqlite3` / `os` / `pathlib`：不 import SOFA / ZMQ / msgpack /
`sim.haptics`（Req 17.2、9.7），也与 Runtime_Mode 无关（Req 12.7）。
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple, Union

from sim.bus.schema import SessionSummary
from sim.core.result import Err, Ok, Result

__all__ = [
    "ERR_SQLITE_WRITE_FAILED",
    "ERR_STORAGE_CONFIG_INVALID",
    "SESSION_COLUMNS",
    "CREATE_TABLE_SQL",
    "CREATE_INDEX_SQL",
    "StorageError",
    "SqliteStore",
    "summary_to_row",
]

#: 错误目录中的错误码（design.md「错误目录」）：写库异常（锁、磁盘、权限、主键冲突）。
ERR_SQLITE_WRITE_FAILED = "sqlite_write_failed"

#: 明显的配置错误（例如空字符串路径）；不面向客户端广播，仅在 `Result` 里返回。
ERR_STORAGE_CONFIG_INVALID = "storage_config_invalid"

#: `sessions` 表的列集合，**顺序与 DDL 逐字对齐**（Req 13.2、13.3、13.4）。
#: CSV 导出的表头也等于这里（列顺序绝不因字段名相近而调换，尤其
#: `contrast_volume_ml`/`wall_contact_events`/`cumulative_force_ns` 三列）。
SESSION_COLUMNS: Tuple[str, ...] = (
    "session_id",
    "task_id",
    "trainee_alias",
    "started_at",
    "ended_at",
    "termination_reason",
    "runtime_mode",
    "input_source",
    "success",
    "schema_version",
    "procedure_time_s",
    "fluoroscopy_time_s",
    "contrast_volume_ml",
    "wall_contact_events",
    "cumulative_force_ns",
    "path_length_ratio",
    "cannulation_attempts",
    "metrics_extensions_json",
)

CREATE_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS sessions (\n"
    "  session_id TEXT PRIMARY KEY, task_id TEXT NOT NULL,\n"
    "  trainee_alias TEXT,\n"
    "  started_at TEXT NOT NULL, ended_at TEXT NOT NULL,\n"
    "  termination_reason TEXT NOT NULL,\n"
    "  runtime_mode TEXT NOT NULL, input_source TEXT NOT NULL,\n"
    "  success INTEGER NOT NULL, schema_version INTEGER NOT NULL,\n"
    "  procedure_time_s REAL, fluoroscopy_time_s REAL, contrast_volume_ml REAL,\n"
    "  wall_contact_events INTEGER, cumulative_force_ns REAL,\n"
    "  path_length_ratio REAL,\n"
    "  cannulation_attempts INTEGER,\n"
    "  metrics_extensions_json TEXT\n"
    ")"
)

CREATE_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_sessions_started_at ON sessions(started_at)"
)

#: 参数化 INSERT：列名来自本模块常量、值以占位符绑定，不做字符串拼接。
#: 使用普通 INSERT（非 REPLACE / IGNORE）—— `session_id` 重复会抛 `IntegrityError`，
#: 从而触发 `sqlite_write_failed` 与 fallback 路径。
_INSERT_SQL = "INSERT INTO sessions ({0}) VALUES ({1})".format(
    ", ".join(SESSION_COLUMNS), ", ".join("?" for _ in SESSION_COLUMNS)
)


@dataclass(frozen=True)
class StorageError(object):
    """持久化/导出失败的错误对象；与 `MetricsError` / `TaskScriptError` 同风格。

    `field` 供结构化日志与测试断言使用；`as_context()` 产出 `logger.error` 的补充字段。
    """

    code: str
    field: str
    message: str

    def as_context(self) -> Dict[str, Any]:
        return {"field": self.field, "detail": self.message}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}: {2}".format(self.code, self.field, self.message)


#: `SqliteStore.fallback` 的形状：`(summary, exc) -> Result[Any, StorageError]`。
#: 返回值由 `write_session` 透传出去，因此 `Ok(Path)` 也是合法的成功回执。
FallbackHook = Callable[[SessionSummary, BaseException], Result[Any, StorageError]]


def summary_to_row(summary: SessionSummary) -> Tuple[Any, ...]:
    """按 `SESSION_COLUMNS` 的顺序把 `SessionSummary` 拆成 DB 值元组。

    * `success` 落 INTEGER 0/1（与 DDL 一致，也是 CSV 导出的口径）；
    * `path_length_ratio` 为 None 时落 NULL，不做 0.0 兜底（Req 12.4、17.2）；
    * `metrics_extensions_json` 已经是 str 或 None，**不再序列化**（避免嵌套 JSON）。
    """
    metrics = summary.metrics
    path_ratio = metrics.path_length_ratio
    return (
        summary.session_id,
        summary.task_id,
        summary.trainee_alias,
        summary.started_at,
        summary.ended_at,
        summary.termination_reason,
        summary.runtime_mode,
        summary.input_source,
        1 if summary.success else 0,
        int(summary.schema_version),
        float(metrics.procedure_time_s),
        float(metrics.fluoroscopy_time_s),
        float(metrics.contrast_volume_ml),
        int(metrics.wall_contact_events),
        float(metrics.cumulative_force_ns),
        None if path_ratio is None else float(path_ratio),
        int(metrics.cannulation_attempts),
        summary.metrics_extensions_json,
    )


class SqliteStore(object):
    """`sessions` 表的写口（design.md `SqliteStore`，Req 13.1–13.3）。

    参数：

    - `database_path`：SQLite 单文件库路径（配置键 `assessment.database_path`，出厂
      `data/sessions.db`）；父目录不存在时写入前自动 `os.makedirs(..., exist_ok=True)`。
    - `logger`：`sim.core.logging_setup.JsonlLogger` 形状的可选日志器；写失败时记
      `.error("sqlite_write_failed", session_id=..., detail=...)`。
    - `fallback`：可选兜底钩子 `(summary, exc) -> Result[Any, StorageError]`；写失败时
      被调用并透传其返回值（典型注入是 `JsonFallbackStore(...)`，实现 Req 13.5）。

    `__call__ = write_session`，因此实例可直接作为 `SessionRunner(store=...)` 的持久化钩子。
    """

    def __init__(
        self,
        database_path: Union[str, "os.PathLike[str]"],
        logger: Any = None,
        fallback: Optional[FallbackHook] = None,
    ) -> None:
        self._logger = logger
        self._fallback = fallback
        self._conn = None  # type: Optional[sqlite3.Connection]
        self._schema_ready = False
        self._config_error = None  # type: Optional[StorageError]
        self.database_path = _normalize_path(database_path)
        if not self.database_path:
            self._config_error = StorageError(
                code=ERR_STORAGE_CONFIG_INVALID,
                field="database_path",
                message="database_path 必须是非空路径",
            )

    # --- 写入 ---------------------------------------------------------------

    def write_session(self, summary: SessionSummary) -> Result[Any, StorageError]:
        """按 `sessions` 表结构参数化写入一条 Session 记录（Req 13.2、13.3）。

        - 成功：返回 `Ok(None)`。
        - 失败：先记结构化日志 `sqlite_write_failed`，再走 fallback 或直接返回 `Err`。
        """
        if self._config_error is not None:
            return self._on_failure(summary, RuntimeError(self._config_error.message))
        try:
            self._ensure_schema()
            row = summary_to_row(summary)
            conn = self._connect()
            with conn:
                conn.execute(_INSERT_SQL, row)
        except (sqlite3.Error, OSError) as exc:
            return self._on_failure(summary, exc)
        return Ok(None)

    __call__ = write_session

    # --- 便捷：CSV 导出（转发到 export_csv.export_sessions_csv） ----------

    def export_csv(
        self,
        out_path: Union[str, "os.PathLike[str]"],
        start: Any = None,
        end: Any = None,
    ) -> Result[int, StorageError]:
        """按 `started_at ∈ [start, end]` 导出为 CSV（Req 13.4）；委托给 `export_sessions_csv`。"""
        # 局部导入避免模块级循环依赖（export_csv 已从本模块拿列集合与错误对象）。
        from sim.assessment.export_csv import export_sessions_csv

        return export_sessions_csv(self.database_path, out_path, start=start, end=end)

    # --- 生命周期 -----------------------------------------------------------

    def close(self) -> None:
        """关闭底层连接（幂等）。之后再写会重新连接并重新建表。"""
        conn = self._conn
        self._conn = None
        self._schema_ready = False
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:  # pragma: no cover - 关闭失败无可补救
                pass

    def __enter__(self) -> "SqliteStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.close()
        return False

    # --- 内部 ---------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            _ensure_parent_dir(self.database_path)
            self._conn = sqlite3.connect(self.database_path)
        return self._conn

    def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        conn = self._connect()
        with conn:
            conn.execute(CREATE_TABLE_SQL)
            conn.execute(CREATE_INDEX_SQL)
        self._schema_ready = True

    def _on_failure(
        self, summary: SessionSummary, exc: BaseException
    ) -> Result[Any, StorageError]:
        session_id = getattr(summary, "session_id", None) or ""
        detail = str(exc) if str(exc) else exc.__class__.__name__
        if self._logger is not None:
            # 隐私约束：日志上下文里不塞任何可识别自然人的键（Req 13.6、19.3）。
            self._logger.error(
                ERR_SQLITE_WRITE_FAILED,
                session_id=session_id,
                detail=detail,
            )
        if self._fallback is not None:
            return self._fallback(summary, exc)
        # 配置本身不合法（如空路径）时优先返回配置错误；其余归一到写库错误码。
        if self._config_error is not None:
            return Err(self._config_error)
        return Err(
            StorageError(
                code=ERR_SQLITE_WRITE_FAILED,
                field="database_path",
                message="写入 SQLite 失败（{0}）：{1}".format(self.database_path, detail),
            )
        )


# --- 内部工具 ---------------------------------------------------------------


def _normalize_path(value: Union[str, "os.PathLike[str]", None]) -> str:
    """把 `str` / `Path` 归一为字符串路径；`None` 或空串视为非法。"""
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
