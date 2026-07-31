"""写库失败时的本地备份（design.md 错误目录 `sqlite_write_failed`，Req 13.5）。

`JsonFallbackStore` 有两种被调姿势：

* **作为 `SqliteStore.fallback` 注入**：签名 `(summary, exc) -> Result[Path, StorageError]`。
  写文件 `<backup_dir>/session-<session_id>.json`，内容：
      {
        "reason": "sqlite_write_failed",
        "fallback_written_at": "<ISO wall clock>",
        "session": <summary.to_payload()>
      }
  并调一条 `logger.error("sqlite_write_failed", session_id=..., backup_path=..., detail=...)`
  结构化日志。
* **直接作为 `SessionRunner(store=...)` 使用**：签名 `(summary)`，此时 `reason`
  用 `"direct_fallback"`，`detail` 为空。同样落备份文件与错误日志。

备份文件用 UTF-8、`ensure_ascii=False`、`indent=2`：中文可读、便于人工排查。
`summary.to_payload()` 已经是纯字典（含嵌套的 `metrics` 字典），因此不需要在 store
里再做序列化——避免嵌套 JSON（`metrics_extensions_json` 也仅原样透传）。

**隐私约束（Req 13.6、19.3）**：备份 JSON 里与受训者相关的只有可选匿名标识
`trainee_alias`；不写任何可直接识别自然人的字段。日志上下文同样只出现
`session_id` / `backup_path` / `detail` 三个中性键。

只依赖标准库 `json` / `os` / `pathlib` / `datetime`：不 import SOFA / ZMQ / msgpack /
`sim.haptics`（Req 17.2、9.7）。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, Union

from sim.assessment.store_sqlite import ERR_SQLITE_WRITE_FAILED, StorageError
from sim.bus.schema import SessionSummary
from sim.core.result import Err, Ok, Result

__all__ = [
    "REASON_SQLITE_WRITE_FAILED",
    "REASON_DIRECT_FALLBACK",
    "JsonFallbackStore",
]

#: 备份文件里的 `reason` 取值：SQLite 写失败被兜底 vs 直接当作主存储。
REASON_SQLITE_WRITE_FAILED = "sqlite_write_failed"
REASON_DIRECT_FALLBACK = "direct_fallback"


class JsonFallbackStore(object):
    """把 Session 汇总落成 `<backup_dir>/session-<session_id>.json`（Req 13.5）。

    参数：

    - `backup_dir`：备份目录（配置键 `assessment.backup_dir`，出厂 `data/backup`）；
      不存在时写入前自动 `mkdir(parents=True, exist_ok=True)`。
    - `logger`：`sim.core.logging_setup.JsonlLogger` 形状的可选日志器。
    """

    def __init__(
        self,
        backup_dir: Union[str, "os.PathLike[str]"],
        logger: Any = None,
    ) -> None:
        self.backup_dir = _normalize_dir(backup_dir)
        self._logger = logger

    # --- 主入口 -------------------------------------------------------------

    def write_session(
        self,
        summary: SessionSummary,
        exc: Optional[BaseException] = None,
    ) -> Result[Path, StorageError]:
        """写备份 JSON；`exc` 非 None 视为 SqliteStore 兜底路径，None 视为直接兜底。"""
        session_id = getattr(summary, "session_id", None) or ""
        if not isinstance(session_id, str) or not session_id.strip():
            error = StorageError(
                code=ERR_SQLITE_WRITE_FAILED,
                field="session_id",
                message="备份文件名需要非空 session_id，实际为 {0!r}".format(session_id),
            )
            self._log_failure(session_id="", backup_path="", detail=error.message)
            return Err(error)

        reason = REASON_SQLITE_WRITE_FAILED if exc is not None else REASON_DIRECT_FALLBACK
        detail = "" if exc is None else _detail_of(exc)
        backup_path = self.backup_dir / "session-{0}.json".format(session_id)

        try:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "reason": reason,
                "fallback_written_at": _now_iso(),
                "session": _session_payload(summary),
            }
            text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
            with backup_path.open("w", encoding="utf-8") as fh:
                fh.write(text)
                fh.write("\n")
        except (OSError, TypeError, ValueError) as write_exc:
            error = StorageError(
                code=ERR_SQLITE_WRITE_FAILED,
                field="backup_dir",
                message="写备份文件失败（{0}）：{1}".format(backup_path, write_exc),
            )
            self._log_failure(
                session_id=session_id,
                backup_path=str(backup_path),
                detail=error.message,
            )
            return Err(error)

        # 写盘成功也走 error 级日志 —— 错误码是「sqlite_write_failed」的处置记录，
        # 让运维一眼看到「哪条 Session 落到了备份 JSON、原始失败原因是什么」。
        self._log_failure(
            session_id=session_id,
            backup_path=str(backup_path),
            detail=detail,
        )
        return Ok(backup_path)

    def __call__(
        self,
        summary: SessionSummary,
        exc: Optional[BaseException] = None,
    ) -> Result[Path, StorageError]:
        return self.write_session(summary, exc)

    # --- 内部 ---------------------------------------------------------------

    def _log_failure(self, session_id: str, backup_path: str, detail: str) -> None:
        if self._logger is None:
            return
        self._logger.error(
            ERR_SQLITE_WRITE_FAILED,
            session_id=session_id,
            backup_path=backup_path,
            detail=detail,
        )


# --- 工具 -------------------------------------------------------------------


def _normalize_dir(value: Union[str, "os.PathLike[str]", None]) -> Path:
    if value is None:
        return Path(".")
    if isinstance(value, Path):
        return value
    return Path(os.fspath(value))


def _session_payload(summary: SessionSummary) -> Any:
    """SessionSummary → 可 JSON 序列化的字典（Envelope 载荷形式）。"""
    to_payload = getattr(summary, "to_payload", None)
    if callable(to_payload):
        return to_payload()
    if isinstance(summary, dict):
        return dict(summary)
    # 兜底：极端场景把整个对象 repr 出去，保住可读性。
    return repr(summary)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _detail_of(exc: BaseException) -> str:
    text = str(exc)
    if text:
        return text
    return exc.__class__.__name__
