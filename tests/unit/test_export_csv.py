"""CSV 导出单元测试（Req 13.4、13.6、19.3）。

覆盖：

* 表头 & 列顺序 = `sessions` 表列集合（DDL 顺序）；
* 按 `started_at ∈ [start, end]` 筛选（包含端点，`None` 表示该侧不设界）；
* `datetime` 与 ISO 字符串两种时间界都接受；
* `start > end` 返回 `Err(storage_config_invalid)`，不下发查询；
* NULL 列（`trainee_alias`、`path_length_ratio`、`metrics_extensions_json`）→ 空串；
* `success` 落为 `0` / `1`，不是 `True` / `False`；
* `SqliteStore.export_csv(...)` 便捷方法转发到 `export_sessions_csv`；
* 目录不存在时自动创建；
* 数据库路径空串直接 `Err(storage_config_invalid)`。
"""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Any, List

import pytest

from sim.assessment.export_csv import (
    CSV_COLUMNS,
    ERR_CSV_EXPORT_FAILED,
    export_sessions_csv,
)
from sim.assessment.store_sqlite import (
    ERR_STORAGE_CONFIG_INVALID,
    SESSION_COLUMNS,
    SqliteStore,
)
from sim.bus.schema import MetricsSnapshot, SessionSummary


# --- 帮手 -------------------------------------------------------------------


def _metrics(
    path_length_ratio: Any = 1.4,
    **overrides: Any,
) -> MetricsSnapshot:
    values = dict(
        procedure_time_s=42.5,
        fluoroscopy_time_s=13.25,
        contrast_volume_ml=15.0,
        wall_contact_events=3,
        cumulative_force_ns=0.75,
        path_length_ratio=path_length_ratio,
        cannulation_attempts=2,
    )
    values.update(overrides)
    return MetricsSnapshot(**values)


def _summary(
    session_id: str,
    started_at: str,
    ended_at: str = "2025-01-31T23:59:59+08:00",
    trainee_alias: Any = "alias",
    termination_reason: str = "success",
    metrics: MetricsSnapshot = None,
    metrics_extensions_json: Any = None,
) -> SessionSummary:
    return SessionSummary(
        session_id=session_id,
        task_id="MCA_M1_cannulation",
        started_at=started_at,
        ended_at=ended_at,
        termination_reason=termination_reason,
        runtime_mode="desktop",
        input_source="keyboard_mouse",
        success=(termination_reason == "success"),
        trainee_alias=trainee_alias,
        metrics=metrics if metrics is not None else _metrics(),
        metrics_extensions_json=metrics_extensions_json,
    )


def _seed(db_path: Path, summaries: List[SessionSummary]) -> None:
    store = SqliteStore(db_path)
    try:
        for summary in summaries:
            assert store.write_session(summary).is_ok, summary.session_id
    finally:
        store.close()


def _read_csv(path: Path) -> List[List[str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh))


# --- 表头与列顺序 -----------------------------------------------------------


def test_csv_columns_match_ddl_order():
    """CSV 列顺序 = `sessions` 表 DDL 的列顺序（防止列错位）。"""
    assert CSV_COLUMNS == tuple(SESSION_COLUMNS)


def test_export_writes_header_and_rows(tmp_path: Path) -> None:
    """基础导出：表头 + 数据行，列顺序按 CSV_COLUMNS。"""
    db_path = tmp_path / "sessions.db"
    _seed(
        db_path,
        [
            _summary(
                session_id="s-01",
                started_at="2025-01-05T09:00:00+08:00",
            ),
            _summary(
                session_id="s-02",
                started_at="2025-01-15T09:00:00+08:00",
                termination_reason="timeout",
            ),
        ],
    )
    out = tmp_path / "out" / "sessions.csv"
    res = export_sessions_csv(db_path, out)
    assert res.is_ok
    assert res.value == 2

    lines = _read_csv(out)
    assert lines[0] == list(CSV_COLUMNS)
    assert len(lines) == 3
    # session_id 位于第 0 列；success 列以 0/1 呈现（不是 True/False）
    assert lines[1][0] == "s-01"
    assert lines[1][CSV_COLUMNS.index("success")] == "1"
    assert lines[2][CSV_COLUMNS.index("success")] == "0"


# --- 时间窗筛选 -------------------------------------------------------------


def test_export_filters_by_started_at_inclusive(tmp_path: Path) -> None:
    """`[start, end]` 是闭区间：恰好落在端点的记录也被包含。"""
    db_path = tmp_path / "sessions.db"
    _seed(
        db_path,
        [
            _summary(session_id="s-early", started_at="2025-01-01T00:00:00+08:00"),
            _summary(session_id="s-mid", started_at="2025-01-15T12:00:00+08:00"),
            _summary(session_id="s-late", started_at="2025-01-31T23:59:59+08:00"),
            _summary(session_id="s-feb", started_at="2025-02-01T00:00:00+08:00"),
        ],
    )
    out = tmp_path / "range.csv"
    res = export_sessions_csv(
        db_path,
        out,
        start="2025-01-01T00:00:00+08:00",
        end="2025-01-31T23:59:59+08:00",
    )
    assert res.is_ok
    assert res.value == 3
    lines = _read_csv(out)
    ids = [row[0] for row in lines[1:]]
    assert ids == ["s-early", "s-mid", "s-late"]


def test_export_accepts_datetime_bounds(tmp_path: Path) -> None:
    """`start` / `end` 也接受 `datetime`（内部格式化为 ISO 与 started_at 一致）。"""
    db_path = tmp_path / "sessions.db"
    _seed(
        db_path,
        [
            _summary(session_id="s-a", started_at="2025-03-01T10:00:00"),
            _summary(session_id="s-b", started_at="2025-03-02T10:00:00"),
        ],
    )
    out = tmp_path / "dt.csv"
    res = export_sessions_csv(
        db_path,
        out,
        start=datetime(2025, 3, 2, 0, 0, 0),
    )
    assert res.is_ok
    assert res.value == 1
    lines = _read_csv(out)
    assert [row[0] for row in lines[1:]] == ["s-b"]


def test_export_start_greater_than_end_returns_err(tmp_path: Path) -> None:
    """`start > end` 被拒绝（不下发查询），错误码 `storage_config_invalid`。"""
    db_path = tmp_path / "sessions.db"
    _seed(db_path, [_summary("s-1", "2025-01-10T09:00:00+08:00")])
    res = export_sessions_csv(
        db_path,
        tmp_path / "bad.csv",
        start="2025-02-01T00:00:00+08:00",
        end="2025-01-01T00:00:00+08:00",
    )
    assert res.is_err
    assert res.error.code == ERR_STORAGE_CONFIG_INVALID
    assert res.error.field == "start"


def test_export_only_one_bound(tmp_path: Path) -> None:
    """只给 `end` 时只加 `started_at <= ?` 那一半 WHERE 子句。"""
    db_path = tmp_path / "sessions.db"
    _seed(
        db_path,
        [
            _summary(session_id="s-1", started_at="2025-01-01T00:00:00+08:00"),
            _summary(session_id="s-2", started_at="2025-01-20T00:00:00+08:00"),
        ],
    )
    out = tmp_path / "half.csv"
    res = export_sessions_csv(db_path, out, end="2025-01-10T00:00:00+08:00")
    assert res.is_ok
    assert res.value == 1
    lines = _read_csv(out)
    assert [row[0] for row in lines[1:]] == ["s-1"]


# --- NULL / 空串 / 0-1 ------------------------------------------------------


def test_nulls_export_as_empty_strings(tmp_path: Path) -> None:
    """`trainee_alias=None` / `path_length_ratio=None` / `metrics_extensions_json=None`
    在 CSV 里输出空串，而不是字面量 "None"。"""
    db_path = tmp_path / "sessions.db"
    _seed(
        db_path,
        [
            _summary(
                session_id="s-null",
                started_at="2025-01-01T00:00:00+08:00",
                trainee_alias=None,
                metrics=_metrics(path_length_ratio=None),
                metrics_extensions_json=None,
            )
        ],
    )
    out = tmp_path / "nulls.csv"
    assert export_sessions_csv(db_path, out).is_ok
    lines = _read_csv(out)
    row = dict(zip(CSV_COLUMNS, lines[1]))
    assert row["trainee_alias"] == ""
    assert row["path_length_ratio"] == ""
    assert row["metrics_extensions_json"] == ""
    # 但已填充的数值列不应变空
    assert row["procedure_time_s"] != ""
    assert row["success"] in ("0", "1")


def test_success_true_maps_to_one(tmp_path: Path) -> None:
    db_path = tmp_path / "sessions.db"
    _seed(
        db_path,
        [
            _summary(
                session_id="ok",
                started_at="2025-01-01T00:00:00+08:00",
                termination_reason="success",
            ),
            _summary(
                session_id="ko",
                started_at="2025-01-02T00:00:00+08:00",
                termination_reason="timeout",
            ),
        ],
    )
    out = tmp_path / "success.csv"
    assert export_sessions_csv(db_path, out).is_ok
    lines = _read_csv(out)
    ok_row = dict(zip(CSV_COLUMNS, lines[1]))
    ko_row = dict(zip(CSV_COLUMNS, lines[2]))
    assert ok_row["success"] == "1"
    assert ko_row["success"] == "0"


def test_export_extensions_json_preserved(tmp_path: Path) -> None:
    """`metrics_extensions_json` 是 str，导出时原样写入（不再二次序列化）。"""
    db_path = tmp_path / "sessions.db"
    ext = '{"stent_deployment_accuracy_mm": 0.42}'
    _seed(
        db_path,
        [
            _summary(
                session_id="ext",
                started_at="2025-01-01T00:00:00+08:00",
                metrics_extensions_json=ext,
            )
        ],
    )
    out = tmp_path / "ext.csv"
    assert export_sessions_csv(db_path, out).is_ok
    lines = _read_csv(out)
    row = dict(zip(CSV_COLUMNS, lines[1]))
    assert row["metrics_extensions_json"] == ext


# --- 空表 / 无匹配 ----------------------------------------------------------


def test_empty_result_still_writes_header(tmp_path: Path) -> None:
    """无匹配记录时依旧写出表头并返回 0 行。"""
    db_path = tmp_path / "sessions.db"
    _seed(db_path, [_summary("s-1", "2025-01-01T00:00:00+08:00")])
    out = tmp_path / "empty.csv"
    res = export_sessions_csv(
        db_path,
        out,
        start="2099-01-01T00:00:00+08:00",
    )
    assert res.is_ok
    assert res.value == 0
    lines = _read_csv(out)
    assert lines == [list(CSV_COLUMNS)]


def test_creates_parent_directory_for_out_path(tmp_path: Path) -> None:
    db_path = tmp_path / "sessions.db"
    _seed(db_path, [_summary("s-1", "2025-01-01T00:00:00+08:00")])
    out = tmp_path / "nested" / "reports" / "sessions.csv"
    assert export_sessions_csv(db_path, out).is_ok
    assert out.exists()


# --- 错误路径 ---------------------------------------------------------------


def test_empty_database_path_returns_config_error(tmp_path: Path) -> None:
    res = export_sessions_csv("", tmp_path / "out.csv")
    assert res.is_err
    assert res.error.code == ERR_STORAGE_CONFIG_INVALID
    assert res.error.field == "database_path"


def test_empty_out_path_returns_config_error(tmp_path: Path) -> None:
    res = export_sessions_csv(tmp_path / "sessions.db", "")
    assert res.is_err
    assert res.error.code == ERR_STORAGE_CONFIG_INVALID
    assert res.error.field == "out_path"


def test_invalid_bound_type_returns_config_error(tmp_path: Path) -> None:
    """`start` 是 int（不是 datetime / str）→ 配置错误。"""
    db_path = tmp_path / "sessions.db"
    _seed(db_path, [_summary("s-1", "2025-01-01T00:00:00+08:00")])
    res = export_sessions_csv(db_path, tmp_path / "out.csv", start=12345)
    assert res.is_err
    assert res.error.code == ERR_STORAGE_CONFIG_INVALID
    assert res.error.field == "start"


# --- SqliteStore.export_csv 便捷入口 ----------------------------------------


def test_store_export_csv_convenience(tmp_path: Path) -> None:
    """`SqliteStore.export_csv(...)` 转发到 `export_sessions_csv`。"""
    db_path = tmp_path / "sessions.db"
    store = SqliteStore(db_path)
    try:
        assert store.write_session(
            _summary("s-1", "2025-01-01T00:00:00+08:00")
        ).is_ok
        assert store.write_session(
            _summary("s-2", "2025-01-02T00:00:00+08:00")
        ).is_ok
    finally:
        store.close()

    out = tmp_path / "reports" / "sessions.csv"
    res = SqliteStore(db_path).export_csv(
        out,
        start="2025-01-01T00:00:00+08:00",
        end="2025-01-01T23:59:59+08:00",
    )
    assert res.is_ok
    assert res.value == 1
    lines = _read_csv(out)
    assert lines[0] == list(CSV_COLUMNS)
    assert [row[0] for row in lines[1:]] == ["s-1"]
