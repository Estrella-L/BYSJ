"""SqliteStore 单元测试（Req 13.1、13.2、13.3、13.5、13.6、19.3、20.12）。

覆盖：

* `sessions` 表建表幂等（多次 `write_session` 不重复建表）；
* 参数化写入把 `SessionSummary` 的每列按 DDL 顺序落库，`success` 落 INTEGER 0/1、
  `path_length_ratio` 为 None 时落 SQL NULL；
* `session_id` 主键冲突（`sqlite3.IntegrityError`）走 fallback 并透传 fallback 的返回值；
* 未注入 fallback 时冲突返回 `Err(sqlite_write_failed, field="database_path")`；
* `trainee_alias=None` 与 `metrics_extensions_json` 为 JSON 串的场景可读回；
* 空字符串 `database_path` 归到 `storage_config_invalid`；
* 各类终止原因（success/timeout/user_end/diverged_abort）都能写入。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, List, Tuple

import pytest

from sim.assessment.store_sqlite import (
    CREATE_TABLE_SQL,
    ERR_SQLITE_WRITE_FAILED,
    ERR_STORAGE_CONFIG_INVALID,
    SESSION_COLUMNS,
    SqliteStore,
    StorageError,
    summary_to_row,
)
from sim.bus.schema import MetricsSnapshot, SessionSummary
from sim.core.result import Err, Ok


# --- 帮手 -------------------------------------------------------------------


def _metrics(**overrides: Any) -> MetricsSnapshot:
    values = dict(
        procedure_time_s=42.5,
        fluoroscopy_time_s=13.25,
        contrast_volume_ml=15.0,
        wall_contact_events=3,
        cumulative_force_ns=0.75,
        path_length_ratio=1.4,
        cannulation_attempts=2,
    )
    values.update(overrides)
    return MetricsSnapshot(**values)


def _summary(
    session_id: str = "sess-001",
    task_id: str = "MCA_M1_cannulation",
    trainee_alias: Any = "trainee-alpha",
    started_at: str = "2025-01-15T09:00:00+08:00",
    ended_at: str = "2025-01-15T09:01:42+08:00",
    termination_reason: str = "success",
    runtime_mode: str = "desktop",
    input_source: str = "keyboard_mouse",
    success: bool = True,
    metrics: MetricsSnapshot = None,
    metrics_extensions_json: Any = None,
) -> SessionSummary:
    return SessionSummary(
        session_id=session_id,
        task_id=task_id,
        started_at=started_at,
        ended_at=ended_at,
        termination_reason=termination_reason,
        runtime_mode=runtime_mode,
        input_source=input_source,
        success=success,
        trainee_alias=trainee_alias,
        metrics=metrics if metrics is not None else _metrics(),
        metrics_extensions_json=metrics_extensions_json,
    )


class _RecordingLogger(object):
    """最小 JsonlLogger 桩：只把 `.error(code, **ctx)` 的调用参数记下来。"""

    def __init__(self) -> None:
        self.errors = []  # type: List[Tuple[str, dict]]
        self.warnings = []  # type: List[Tuple[str, dict]]
        self.infos = []  # type: List[Tuple[str, dict]]

    def error(self, code: str, **context: Any) -> None:
        self.errors.append((code, dict(context)))

    def warning(self, code: str, **context: Any) -> None:
        self.warnings.append((code, dict(context)))

    def info(self, code: str, **context: Any) -> None:
        self.infos.append((code, dict(context)))


def _read_all(db_path: Path) -> List[tuple]:
    conn = sqlite3.connect(str(db_path))
    try:
        sql = "SELECT {0} FROM sessions ORDER BY session_id".format(
            ", ".join(SESSION_COLUMNS)
        )
        return list(conn.execute(sql).fetchall())
    finally:
        conn.close()


# --- 建表与写入 -------------------------------------------------------------


def test_summary_to_row_follows_ddl_order():
    """`summary_to_row` 的元组必须与 SESSION_COLUMNS 逐位对齐（防止列错位）。"""
    summary = _summary()
    row = summary_to_row(summary)
    assert len(row) == len(SESSION_COLUMNS)
    named = dict(zip(SESSION_COLUMNS, row))
    assert named["session_id"] == "sess-001"
    assert named["trainee_alias"] == "trainee-alpha"
    assert named["success"] == 1  # INTEGER 0/1，不是 True/False
    assert named["schema_version"] == 1
    assert named["procedure_time_s"] == pytest.approx(42.5)
    assert named["fluoroscopy_time_s"] == pytest.approx(13.25)
    assert named["contrast_volume_ml"] == pytest.approx(15.0)
    assert named["wall_contact_events"] == 3
    assert named["cumulative_force_ns"] == pytest.approx(0.75)
    assert named["path_length_ratio"] == pytest.approx(1.4)
    assert named["cannulation_attempts"] == 2
    assert named["metrics_extensions_json"] is None


def test_summary_to_row_preserves_nulls_for_optional_fields():
    """`path_length_ratio` / `trainee_alias` / `metrics_extensions_json` 保 NULL。"""
    summary = _summary(
        trainee_alias=None,
        metrics=_metrics(path_length_ratio=None),
        metrics_extensions_json=None,
    )
    row = summary_to_row(summary)
    named = dict(zip(SESSION_COLUMNS, row))
    assert named["trainee_alias"] is None
    assert named["path_length_ratio"] is None
    assert named["metrics_extensions_json"] is None


def test_write_creates_schema_and_persists_all_columns(tmp_path: Path) -> None:
    """首次 write 建表并把 SessionSummary 的每列写入 DB。"""
    db_path = tmp_path / "sessions.db"
    store = SqliteStore(db_path)
    try:
        summary = _summary(metrics_extensions_json='{"stent_deployment_accuracy_mm": 0.42}')
        res = store.write_session(summary)
        assert res == Ok(None)
    finally:
        store.close()

    rows = _read_all(db_path)
    assert len(rows) == 1
    named = dict(zip(SESSION_COLUMNS, rows[0]))
    assert named["session_id"] == "sess-001"
    assert named["task_id"] == "MCA_M1_cannulation"
    assert named["trainee_alias"] == "trainee-alpha"
    assert named["success"] == 1
    assert named["runtime_mode"] == "desktop"
    assert named["input_source"] == "keyboard_mouse"
    assert named["schema_version"] == 1
    # metrics_extensions_json 原样透传（不做二次序列化，Req 20.12）
    assert json.loads(named["metrics_extensions_json"])["stent_deployment_accuracy_mm"] == 0.42


def test_write_creates_parent_directory(tmp_path: Path) -> None:
    """数据库路径的父目录不存在时自动创建。"""
    db_path = tmp_path / "nested" / "data" / "sessions.db"
    store = SqliteStore(db_path)
    try:
        assert store.write_session(_summary()) == Ok(None)
        assert db_path.exists()
    finally:
        store.close()


def test_schema_creation_is_idempotent(tmp_path: Path) -> None:
    """预先建表后再让 store 建表也不报错；多次写入依旧成功。"""
    db_path = tmp_path / "sessions.db"
    pre = sqlite3.connect(str(db_path))
    try:
        pre.execute(CREATE_TABLE_SQL)
        pre.commit()
    finally:
        pre.close()

    store = SqliteStore(db_path)
    try:
        assert store.write_session(_summary(session_id="s-1")).is_ok
        assert store.write_session(_summary(session_id="s-2")).is_ok
    finally:
        store.close()
    assert len(_read_all(db_path)) == 2


def test_write_stores_null_for_missing_optional_fields(tmp_path: Path) -> None:
    """`trainee_alias` / `path_length_ratio` 为 None 时数据库存 NULL（Req 12.4、13.6）。"""
    db_path = tmp_path / "sessions.db"
    store = SqliteStore(db_path)
    try:
        summary = _summary(
            trainee_alias=None,
            metrics=_metrics(path_length_ratio=None),
            metrics_extensions_json=None,
        )
        assert store.write_session(summary).is_ok
    finally:
        store.close()
    rows = _read_all(db_path)
    named = dict(zip(SESSION_COLUMNS, rows[0]))
    assert named["trainee_alias"] is None
    assert named["path_length_ratio"] is None
    assert named["metrics_extensions_json"] is None


@pytest.mark.parametrize(
    "reason,success",
    [
        ("success", True),
        ("timeout", False),
        ("user_end", False),
        ("diverged_abort", False),
    ],
)
def test_all_termination_reasons_persist(tmp_path: Path, reason: str, success: bool) -> None:
    """`termination_reason` 的四种取值都能写入并读回。"""
    db_path = tmp_path / "sessions.db"
    store = SqliteStore(db_path)
    try:
        summary = _summary(
            session_id="sess-{0}".format(reason),
            termination_reason=reason,
            success=success,
        )
        assert store.write_session(summary).is_ok
    finally:
        store.close()

    rows = _read_all(db_path)
    named = dict(zip(SESSION_COLUMNS, rows[0]))
    assert named["termination_reason"] == reason
    assert named["success"] == (1 if success else 0)


# --- Fallback / 冲突 --------------------------------------------------------


def test_duplicate_session_id_without_fallback_returns_err(tmp_path: Path) -> None:
    """`session_id` 主键冲突 → `Err(sqlite_write_failed, field=database_path)`。"""
    db_path = tmp_path / "sessions.db"
    logger = _RecordingLogger()
    store = SqliteStore(db_path, logger=logger)
    try:
        assert store.write_session(_summary(session_id="dup")).is_ok
        second = store.write_session(_summary(session_id="dup"))
    finally:
        store.close()

    assert second.is_err
    err = second.error
    assert isinstance(err, StorageError)
    assert err.code == ERR_SQLITE_WRITE_FAILED
    assert err.field == "database_path"
    # 结构化日志里只出现中性字段 session_id / detail（隐私约束 Req 13.6、19.3）
    assert logger.errors, "logger 未记 sqlite_write_failed"
    code, context = logger.errors[0]
    assert code == ERR_SQLITE_WRITE_FAILED
    assert context["session_id"] == "dup"
    assert "detail" in context
    assert set(context.keys()) <= {"session_id", "detail"}


def test_duplicate_session_id_routes_to_fallback(tmp_path: Path) -> None:
    """注入 fallback 时冲突被转发，写库路径直接透传 fallback 返回值。"""
    db_path = tmp_path / "sessions.db"
    calls = []  # type: List[tuple]

    def _fallback(summary: SessionSummary, exc: BaseException) -> Any:
        calls.append((summary.session_id, type(exc).__name__))
        return Ok(Path("/tmp/backup/session-dup.json"))

    logger = _RecordingLogger()
    store = SqliteStore(db_path, logger=logger, fallback=_fallback)
    try:
        assert store.write_session(_summary(session_id="dup")).is_ok
        second = store.write_session(_summary(session_id="dup"))
    finally:
        store.close()

    assert calls == [("dup", "IntegrityError")]
    assert second.is_ok
    assert second.value == Path("/tmp/backup/session-dup.json")
    # 日志仍然记录了 sqlite_write_failed（Req 13.5）
    assert logger.errors[0][0] == ERR_SQLITE_WRITE_FAILED


def test_empty_database_path_is_storage_config_invalid(tmp_path: Path) -> None:
    """空字符串路径归到 `storage_config_invalid`（不去 SQLite 层碰运气）。"""
    store = SqliteStore("")
    res = store.write_session(_summary())
    assert res.is_err
    # 未注入 fallback 时应直接返回配置错误
    assert res.error.code == ERR_STORAGE_CONFIG_INVALID
    assert res.error.field == "database_path"


def test_store_can_be_used_as_session_runner_hook(tmp_path: Path) -> None:
    """实例可直接作为 `SessionRunner(store=...)` 的持久化钩子（`__call__ = write_session`）。"""
    db_path = tmp_path / "sessions.db"
    store = SqliteStore(db_path)
    try:
        outcome = store(_summary())  # 直接调用实例
        assert outcome == Ok(None)
    finally:
        store.close()
    assert len(_read_all(db_path)) == 1


def test_close_is_idempotent_and_allows_reopen(tmp_path: Path) -> None:
    """`close()` 之后再写会重新连接、重新建表。"""
    db_path = tmp_path / "sessions.db"
    store = SqliteStore(db_path)
    assert store.write_session(_summary(session_id="s-1")).is_ok
    store.close()
    store.close()  # 幂等
    assert store.write_session(_summary(session_id="s-2")).is_ok
    store.close()
    assert len(_read_all(db_path)) == 2
