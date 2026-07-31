"""最小配置读取（`config/simulator.yaml` 是唯一运行时配置，Req 18.5）。

这里只做两件事：把 YAML 读成嵌套字典，以及按点分路径取值。各模块自己把关心的
片段解析成强类型配置对象（例如 `sim/bus/transport.py` 的 `BusConfig`），因此本模块
不认识任何具体字段，也不做默认值填充之外的语义判断。

失败以 `Result[T, ConfigError]` 返回（Error Handling 原则 2）：文件缺失/不可读为
`config_read_failed`，内容不是映射或路径上出现非映射节点为 `config_invalid`。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

import yaml

from sim.core.result import Err, Ok, Result

__all__ = [
    "DEFAULT_CONFIG_PATH",
    "ERR_CONFIG_READ_FAILED",
    "ERR_CONFIG_INVALID",
    "ConfigError",
    "load_config",
    "get_value",
    "get_section",
]

#: 仓库根下的唯一配置文件（相对路径，按进程工作目录解析）。
DEFAULT_CONFIG_PATH = os.path.join("config", "simulator.yaml")

ERR_CONFIG_READ_FAILED = "config_read_failed"
ERR_CONFIG_INVALID = "config_invalid"


@dataclass(frozen=True)
class ConfigError(object):
    """配置读取/解析失败；`field` 为点分路径，便于日志与测试断言。"""

    code: str
    field: str
    message: str

    def as_context(self) -> Dict[str, Any]:
        return {"field": self.field, "detail": self.message}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}: {2}".format(self.code, self.field, self.message)


def load_config(path: Optional[str] = None) -> Result[Dict[str, Any], ConfigError]:
    """读取 YAML 配置为嵌套字典；空文件视为空配置（全部取默认值）。"""
    target = DEFAULT_CONFIG_PATH if path is None else str(path)
    try:
        with open(target, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
    except OSError as exc:
        return Err(
            ConfigError(
                code=ERR_CONFIG_READ_FAILED,
                field="path",
                message="无法读取配置文件 {0}：{1}".format(target, exc),
            )
        )
    except yaml.YAMLError as exc:
        return Err(
            ConfigError(
                code=ERR_CONFIG_INVALID,
                field="path",
                message="配置文件 {0} 不是合法 YAML：{1}".format(target, exc),
            )
        )

    if raw is None:
        return Ok({})
    if not isinstance(raw, Mapping):
        return Err(
            ConfigError(
                code=ERR_CONFIG_INVALID,
                field="path",
                message="配置文件顶层必须是映射，实际为 {0}".format(type(raw).__name__),
            )
        )
    return Ok(dict(raw))


def get_value(cfg: Mapping[str, Any], dotted: str, default: Any = None) -> Any:
    """按 `bus.pub_port` 这样的点分路径取值；路径不存在或中途不是映射时返回 `default`。"""
    node = cfg  # type: Any
    for key in dotted.split("."):
        if not isinstance(node, Mapping) or key not in node:
            return default
        node = node[key]
    return default if node is None else node


def get_section(cfg: Mapping[str, Any], dotted: str) -> Dict[str, Any]:
    """取一个子映射；缺失或类型不符时返回空字典，交由调用方走默认值路径。"""
    node = get_value(cfg, dotted)
    if isinstance(node, Mapping):
        return dict(node)
    return {}
