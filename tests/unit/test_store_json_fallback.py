"""JsonFallbackStore 单元测试（Req 13.5、13.6、19.3、20.12）。

覆盖：

* 作为 SqliteStore 的 fallback（`(summary, exc)`）：写 `session-<id>.json`，`reason`
  为 `sqlite_write_failed`，记 `logger.error("sqlite_write_failed", session_id=...,
  backup_path=..., detail=...)`；
* 作为直接钩子（`(summary)`）：`reason` 为 `direct_fallback`；
* 备份目录不存在时自动创建；
* 备份 JSON 里 `session` 就是 `SessionSummary.to_payload()` 的原样字典（`trainee_alias`
  可为空、`metrics_extensions_json` 原样透传，不做二次序列化）；
* 空 `session_id` 时返回 `Err(sqlite_write_failed)`；
* 写盘失败也归到 `sqlite_write_failed`，并再记一条 error 日志。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, List, Tuple

import pytest

from sim.assessment.store_json_fallback import (
    REASON_DIRECT_FALLBACK,
    REASON_SQLITE_WRITE_FAILED,
    JsonFallbackStore,
)
from sim.assessment.store_sqlite import ERR_SQLITE_WRITE_FAILED, StorageError
from sim.bus.schema import MetricsSnapshot, SessionSummary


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
    session_id: str = "sess-99",
    trainee_alias: Any = None,
    metrics_extensions_json: Any = None,
    termination_reason: str = "success",
) -> SessionSummary:
    return SessionSummary(
        session_id=session_id,
        task_id="MCA_M1_cannulation",
        started_at="2025-02-01T10:00:00+08:00",
        ended_at="2025-02-01T10:01:23+08:00",
        termination_reason=termination_reason,
        runtime_mode="desktop",
        input_source="keyboard_mouse",
        success=(termination_reason == "success"),
        trainee_alias=trainee_alias,
        metrics=_metrics(),
        metrics_extensions_json=metrics_extensions_json,
    )


class _RecordingLogger(object):
    def __init__(self) -> None:
        self.errors = []  # type: List[Tuple[str, dict]]

    def error(self, code: str, **context: Any) -> None:
        self.errors.append((code, dict(context)))

    def warning(self, code: str, **context: Any) -> None:
        pass

    def info(self, code: str, **context: Any) -> None:
        pass


# --- 主路径：作为 SqliteStore.fallback ----------------------------------------


def test_writes_backup_file_when_used_as_fallback(tmp_path: Path) -> None:
    """带 exc 调用 → reason=sqlite_write_failed，写 `session-<id>.json`。"""
    logger = _RecordingLogger()
    store = JsonFallbackStore(tmp_path / "backup", logger=logger)
    summary = _summary(session_id="s-01", trainee_alias="alias-x")
    exc = RuntimeError("disk full")

    result = store(summary, exc)
    assert result.is_ok
    backup_path = result.value
    assert isinstance(backup_path, Path)
    assert backup_path.name == "session-s-01.json"
    assert backup_path.exists()

    data = json.loads(backup_path.read_text(encoding="utf-8"))
    assert data["reason"] == REASON_SQLITE_WRITE_FAILED
    assert isinstance(data["fallback_written_at"], str) and data["fallback_written_at"]
    # `session` 就是 SessionSummary.to_payload() 的原样字典
    assert data["session"]["session_id"] == "s-01"
    assert data["session"]["trainee_alias"] == "alias-x"
    assert data["session"]["schema_version"] == 1
    # metrics 是嵌套字典
    assert data["session"]["metrics"]["procedure_time_s"] == pytest.approx(42.5)

    # 日志上下文只出现三个中性字段（Req 13.6、19.3）
    assert logger.errors, "fallback 未记 error 日志"
    code, context = logger.errors[0]
    assert code == ERR_SQLITE_WRITE_FAILED
    assert context["session_id"] == "s-01"
    assert context["backup_path"] == str(backup_path)
    assert context["detail"] == "disk full"


def test_writes_backup_file_when_used_directly(tmp_path: Path) -> None:
    """不带 exc → reason=direct_fallback，detail 空串。"""
    logger = _RecordingLogger()
    store = JsonFallbackStore(tmp_path / "backup", logger=logger)
    summary = _summary(session_id="s-direct")

    result = store(summary)  # 只传 summary
    assert result.is_ok
    data = json.loads(result.value.read_text(encoding="utf-8"))
    assert data["reason"] == REASON_DIRECT_FALLBACK
    # 日志仍走 error 级 + sqlite_write_failed 码（design.md 错误目录的处置记录）
    assert logger.errors[0][0] == ERR_SQLITE_WRITE_FAILED
    assert logger.errors[0][1]["detail"] == ""


def test_write_creates_backup_dir_when_missing(tmp_path: Path) -> None:
    """备份目录不存在时自动创建。"""
    target = tmp_path / "does" / "not" / "exist"
    assert not target.exists()
    store = JsonFallbackStore(target)
    assert store(_summary(session_id="s-mk")).is_ok
    assert (target / "session-s-mk.json").exists()


def test_trainee_alias_none_and_extensions_json_pass_through(tmp_path: Path) -> None:
    """`trainee_alias=None` 与 `metrics_extensions_json` 字符串都被原样落到 JSON。"""
    store = JsonFallbackStore(tmp_path)
    ext = '{"stent_deployment_accuracy_mm": 0.42}'
    summary = _summary(
        session_id="s-null",
        trainee_alias=None,
        metrics_extensions_json=ext,
    )
    result = store(summary, RuntimeError("locked"))
    assert result.is_ok
    data = json.loads(result.value.read_text(encoding="utf-8"))
    assert data["session"]["trainee_alias"] is None
    # 关键：不在 store 里再序列化 —— 值仍是原字符串，不是嵌套 JSON 对象
    assert data["session"]["metrics_extensions_json"] == ext


class _StubSummary(object):
    """假 SessionSummary：绕开 dataclass 校验，专门测 session_id 空的失败路径。

    生产路径下 SessionSummary 的 `validate()` 会先拒绝空 session_id，但 dataclass
    构造并不做校验，因此备份 store 需要自己再挡一次（避免生成 `session-.json`）。
    """

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id

    def to_payload(self) -> dict:
        return {"session_id": self.session_id}


def test_empty_session_id_returns_err(tmp_path: Path) -> None:
    """`session_id` 空串 → Err(sqlite_write_failed, field=session_id)，并记 error 日志。"""
    logger = _RecordingLogger()
    store = JsonFallbackStore(tmp_path, logger=logger)
    result = store(_StubSummary(""))
    assert result.is_err
    err = result.error
    assert isinstance(err, StorageError)
    assert err.code == ERR_SQLITE_WRITE_FAILED
    assert err.field == "session_id"
    assert logger.errors[0][0] == ERR_SQLITE_WRITE_FAILED
    # 没有生成任何备份文件（避免 `session-.json` 这种坏文件名）
    assert list(tmp_path.iterdir()) == []


def test_write_failure_returns_err_and_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """写盘失败（`json.dumps` 抛异常）也归到 `sqlite_write_failed` 并记一条 error 日志。"""
    import sim.assessment.store_json_fallback as module

    logger = _RecordingLogger()
    store = JsonFallbackStore(tmp_path, logger=logger)

    def _boom(*args: Any, **kwargs: Any) -> str:
        raise ValueError("cannot serialize")

    # 让 store 内部的 json.dumps 抛异常，模拟序列化 / 写盘失败。
    monkeypatch.setattr(module.json, "dumps", _boom)
    result = store(_summary(session_id="s-fail"))
    assert result.is_err
    err = result.error
    assert isinstance(err, StorageError)
    assert err.code == ERR_SQLITE_WRITE_FAILED
    assert err.field == "backup_dir"
    assert any(evt[0] == ERR_SQLITE_WRITE_FAILED for evt in logger.errors)
    # 备份文件因为异常没有落成完整文件
    assert not (tmp_path / "session-s-fail.json").exists()


def test_backup_file_name_uses_session_id_only(tmp_path: Path) -> None:
    """备份文件名严格是 `session-<session_id>.json`（不掺其它标识）。"""
    store = JsonFallbackStore(tmp_path)
    summary = _summary(session_id="abc-123")
    result = store(summary)
    assert result.is_ok
    assert result.value == tmp_path / "session-abc-123.json"
