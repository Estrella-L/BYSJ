"""结构化日志（Error Handling 原则 3）。

每条日志是一行 JSON，写入 `logs/<prefix>-YYYYMMDD.jsonl`，字段固定为：

- `ts`：ISO-8601 本地时间戳（含时区）
- `code`：错误目录中的错误码（如 `tick_overrun`、`sqlite_write_failed`），信息性事件用
  `info` 前缀的自定义码
- `severity`：`debug | info | warning | error`
- `context`：任意可 JSON 序列化的上下文字典

属性测试与集成测试以 `code` 断言，因此 `code` 必须来自设计文档的错误目录。
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from typing import Any, Dict, Optional

__all__ = ["Severity", "JsonlLogger", "get_logger", "reset_loggers"]

DEFAULT_LOG_DIR = "logs"


class Severity(object):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"

    ALL = (DEBUG, INFO, WARNING, ERROR)


class JsonlLogger(object):
    """按天切分的 JSONL 追加写日志器，线程安全（物理线程与 servo 线程共用）。"""

    def __init__(self, component: str, log_dir: str = DEFAULT_LOG_DIR) -> None:
        self.component = component
        self.log_dir = log_dir
        self._lock = threading.Lock()

    def path_for(self, when: Optional[datetime] = None) -> str:
        stamp = (when or datetime.now()).strftime("%Y%m%d")
        return os.path.join(self.log_dir, "{0}-{1}.jsonl".format(self.component, stamp))

    def log(self, code: str, severity: str = Severity.INFO, **context: Any) -> Dict[str, Any]:
        if severity not in Severity.ALL:
            raise ValueError("未知 severity: {0!r}".format(severity))
        now = datetime.now()
        record = {
            "ts": now.astimezone().isoformat(),
            "code": code,
            "severity": severity,
            "context": _jsonable(context),
        }
        line = json.dumps(record, ensure_ascii=False, sort_keys=True)
        with self._lock:
            if self.log_dir:
                _ensure_dir(self.log_dir)
            with open(self.path_for(now), "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return record

    def debug(self, code: str, **context: Any) -> Dict[str, Any]:
        return self.log(code, Severity.DEBUG, **context)

    def info(self, code: str, **context: Any) -> Dict[str, Any]:
        return self.log(code, Severity.INFO, **context)

    def warning(self, code: str, **context: Any) -> Dict[str, Any]:
        return self.log(code, Severity.WARNING, **context)

    def error(self, code: str, **context: Any) -> Dict[str, Any]:
        return self.log(code, Severity.ERROR, **context)


_LOGGERS = {}  # type: Dict[str, JsonlLogger]
_LOGGERS_LOCK = threading.Lock()


def get_logger(component: str = "sim", log_dir: str = DEFAULT_LOG_DIR) -> JsonlLogger:
    """取得（或创建）某个组件的日志器；`component` 即文件名前缀（sim / client）。"""
    key = "{0}::{1}".format(component, log_dir)
    with _LOGGERS_LOCK:
        logger = _LOGGERS.get(key)
        if logger is None:
            logger = JsonlLogger(component, log_dir)
            _LOGGERS[key] = logger
        return logger


def reset_loggers() -> None:
    """清空缓存，供测试隔离使用。"""
    with _LOGGERS_LOCK:
        _LOGGERS.clear()


def _ensure_dir(path: str) -> None:
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)


def _jsonable(value: Any) -> Any:
    """把上下文转换为可 JSON 序列化的形式，未知类型退化为 repr。"""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return dict((str(k), _jsonable(v)) for k, v in value.items())
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in value]
    return repr(value)
