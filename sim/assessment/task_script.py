"""Task_Script 加载与校验（design.md「Task_Script」，Req 11.1–11.4、20.8、20.11、20.12）。

一份 Task_Script 是 `data/tasks/*.yaml`，必填字段为 `task_id`、`vessel_model`、
`start_position`、`target`、`time_limit_s`、`metrics`；可选字段 `instruments`、
`required_deployment`、`metrics_extensions` 缺省时不报错，出现时**原样保留结构**
（Req 20.12：本版本只保留 `metrics_extensions` 的结构定义）。

失败一律以 `Err(TaskScriptError)` 返回（Error Handling 原则 2），错误码固定为
`task_script_invalid`，`message` 必含缺失或非法的字段名（Req 11.4）。

真正的「装载」（切换 Vessel_Model、器械归位 `start_position`、Session 关联 `task_id`）
属于 SessionRunner 的职责（Req 11.5），本模块只做声明式文件的解析与校验，不 import
SOFA / ZMQ（Req 17.2）。

用法：

    res = load_task_script("data/tasks/MCA_M1_cannulation.yaml")
    if res.is_err:
        logger.error(res.error.code, **res.error.as_context())
        return
    script = res.value            # script.to_mapping() 与原 YAML 结构等价
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

import yaml

from sim.bus.schema import DEPLOYMENT_KINDS
from sim.core.result import Err, Ok, Result

__all__ = [
    "ERR_TASK_SCRIPT_INVALID",
    "DEFAULT_TASK_DIR",
    "REQUIRED_FIELDS",
    "OPTIONAL_FIELDS",
    "DEFAULT_INSTRUMENTS",
    "TaskScriptError",
    "MetricSpec",
    "TaskInstrumentRef",
    "TaskScript",
    "parse_task_script",
    "load_task_script",
]

#: 错误目录中的错误码（design.md「错误目录」）：必填字段缺失或类型错误。
ERR_TASK_SCRIPT_INVALID = "task_script_invalid"

#: 内置任务脚本目录。
DEFAULT_TASK_DIR = os.path.join("data", "tasks")

#: Req 11.2 的必填字段。
REQUIRED_FIELDS = (
    "task_id",
    "vessel_model",
    "start_position",
    "target",
    "time_limit_s",
    "metrics",
)

#: Req 20.8、20.11 的可选扩展位（缺省不报错，出现时原样保留）。
OPTIONAL_FIELDS = ("instruments", "required_deployment", "metrics_extensions")


@dataclass(frozen=True)
class TaskScriptError(object):
    """Task_Script 校验失败的错误对象；`field` 供结构化日志与测试断言使用。"""

    code: str
    field: str
    message: str

    def as_context(self) -> Dict[str, Any]:
        return {"field": self.field, "detail": self.message}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}: {2}".format(self.code, self.field, self.message)


class _Invalid(Exception):
    """模块内部的校验中断，在公共边界统一转成 `Err(TaskScriptError)`。"""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.error = TaskScriptError(
            code=ERR_TASK_SCRIPT_INVALID, field=field, message=message
        )


@dataclass(frozen=True)
class MetricSpec(object):
    """`metrics` 列表中的一项：指标名 + 参数（design.md 中至少含 `weight`）。"""

    name: str
    params: Mapping[str, Any]

    @property
    def weight(self) -> Optional[float]:
        value = self.params.get("weight")
        return None if value is None else float(value)

    def to_mapping(self) -> Dict[str, Any]:
        return {self.name: dict(self.params)}


@dataclass(frozen=True)
class TaskInstrumentRef(object):
    """`instruments` 列表中的一项：引用 Device_Library 型号并给出场景内 id。"""

    device_id: str
    instrument_id: str
    attached_parent: Optional[str] = None

    def to_mapping(self) -> Dict[str, Any]:
        out = {"device_id": self.device_id, "instrument_id": self.instrument_id}
        if self.attached_parent is not None:
            out["attached_parent"] = self.attached_parent
        return out


#: `instruments` 缺省时取 Device_Library 默认导丝 + 导管（design.md「Task_Script」注释）。
DEFAULT_INSTRUMENTS = (
    TaskInstrumentRef(
        device_id="terumo_radifocus_035", instrument_id="gw_1", attached_parent="cath_1"
    ),
    TaskInstrumentRef(device_id="generic_5f_catheter", instrument_id="cath_1"),
)


@dataclass(frozen=True)
class TaskScript(object):
    """校验通过的任务脚本。`to_mapping()` 与源 YAML 结构等价（Property 3 的往返分支）。"""

    task_id: str
    vessel_model: str
    start_position: str
    target: str
    time_limit_s: float
    metrics: Tuple[MetricSpec, ...]
    instruments: Optional[Tuple[TaskInstrumentRef, ...]] = None
    required_deployment: Optional[Mapping[str, Any]] = None
    metrics_extensions: Optional[Mapping[str, Any]] = None
    #: 源文件路径（内存解析时为 None），仅用于日志与错误提示。
    source: Optional[str] = None
    #: 源文件中显式出现过的可选字段名，`to_mapping()` 据此决定是否输出该键。
    present_optional_fields: Tuple[str, ...] = ()

    @property
    def metric_names(self) -> Tuple[str, ...]:
        return tuple(m.name for m in self.metrics)

    def weight_of(self, metric_name: str) -> Optional[float]:
        for metric in self.metrics:
            if metric.name == metric_name:
                return metric.weight
        return None

    @property
    def resolved_instruments(self) -> Tuple[TaskInstrumentRef, ...]:
        """`instruments` 缺省时回退到默认导丝 + 导管（供 SessionRunner 装载使用）。"""
        if self.instruments is None:
            return DEFAULT_INSTRUMENTS
        return self.instruments

    def to_mapping(self) -> Dict[str, Any]:
        out = {
            "task_id": self.task_id,
            "vessel_model": self.vessel_model,
            "start_position": self.start_position,
            "target": self.target,
            "time_limit_s": self.time_limit_s,
            "metrics": [m.to_mapping() for m in self.metrics],
        }  # type: Dict[str, Any]
        if "instruments" in self.present_optional_fields:
            out["instruments"] = (
                None
                if self.instruments is None
                else [i.to_mapping() for i in self.instruments]
            )
        if "required_deployment" in self.present_optional_fields:
            out["required_deployment"] = _copy_structure(self.required_deployment)
        if "metrics_extensions" in self.present_optional_fields:
            out["metrics_extensions"] = _copy_structure(self.metrics_extensions)
        return out


# --- 公共入口 ---------------------------------------------------------------

def parse_task_script(
    data: Any, source: Optional[str] = None
) -> Result[TaskScript, TaskScriptError]:
    """校验已解析的 YAML 结构（Req 11.3），失败返回含字段名的 `Err`。"""
    try:
        script = _parse(data, source)
    except _Invalid as exc:
        return Err(exc.error)
    return Ok(script)


def load_task_script(path: str) -> Result[TaskScript, TaskScriptError]:
    """读取并校验一份 Task_Script 文件（Req 11.1）。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
    except (IOError, OSError) as exc:
        return Err(
            TaskScriptError(
                code=ERR_TASK_SCRIPT_INVALID,
                field="file",
                message="任务脚本文件无法读取：{0}（{1}）".format(path, exc),
            )
        )
    except yaml.YAMLError as exc:
        return Err(
            TaskScriptError(
                code=ERR_TASK_SCRIPT_INVALID,
                field="yaml",
                message="任务脚本 YAML 解析失败：{0}（{1}）".format(path, exc),
            )
        )
    return parse_task_script(raw, source=path)


# --- 内部实现 ---------------------------------------------------------------

def _parse(data: Any, source: Optional[str]) -> TaskScript:
    payload = _as_map(data, "task_script")
    for field in REQUIRED_FIELDS:
        if field not in payload:
            raise _Invalid(field, "任务脚本缺少必填字段 {0}".format(field))

    present = tuple(f for f in OPTIONAL_FIELDS if f in payload)
    instruments = (
        _parse_instruments(payload.get("instruments"))
        if "instruments" in payload
        else None
    )
    return TaskScript(
        task_id=_check_id(payload["task_id"], "task_id"),
        vessel_model=_check_id(payload["vessel_model"], "vessel_model"),
        start_position=_check_id(payload["start_position"], "start_position"),
        target=_check_id(payload["target"], "target"),
        time_limit_s=_check_positive(payload["time_limit_s"], "time_limit_s"),
        metrics=_parse_metrics(payload["metrics"]),
        instruments=instruments,
        required_deployment=_parse_required_deployment(payload.get("required_deployment")),
        metrics_extensions=_parse_metrics_extensions(payload.get("metrics_extensions")),
        source=source,
        present_optional_fields=present,
    )


def _parse_metrics(value: Any) -> Tuple[MetricSpec, ...]:
    """`metrics` 是单键映射的列表：`- procedure_time: { weight: 0.3 }`。"""
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise _Invalid("metrics", "字段 metrics 必须是列表，实际为 {0}".format(_type_name(value)))
    if not value:
        raise _Invalid("metrics", "字段 metrics 至少包含一项指标")
    specs = []  # type: List[MetricSpec]
    seen = set()
    for i, item in enumerate(value):
        where = "metrics[{0}]".format(i)
        entry = _as_map(item, where)
        if len(entry) != 1:
            raise _Invalid(
                where,
                "字段 metrics 的每一项必须是「指标名: 参数」的单键映射，实际含 {0} 个键".format(
                    len(entry)
                ),
            )
        name = list(entry.keys())[0]
        _check_id(name, "{0} 的指标名".format(where))
        if name in seen:
            raise _Invalid("{0}.{1}".format(where, name), "指标 {0} 重复声明".format(name))
        seen.add(name)
        params = _as_map(entry[name] if entry[name] is not None else {}, "{0}.{1}".format(where, name))
        if "weight" in params:
            _check_non_negative(params["weight"], "{0}.{1}.weight".format(where, name))
        specs.append(MetricSpec(name=name, params=_copy_structure(params)))
    return tuple(specs)


def _parse_instruments(value: Any) -> Optional[Tuple[TaskInstrumentRef, ...]]:
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise _Invalid(
            "instruments", "字段 instruments 必须是列表，实际为 {0}".format(_type_name(value))
        )
    refs = []  # type: List[TaskInstrumentRef]
    seen = set()
    for i, item in enumerate(value):
        where = "instruments[{0}]".format(i)
        entry = _as_map(item, where)
        for field in ("device_id", "instrument_id"):
            if field not in entry:
                raise _Invalid(
                    "{0}.{1}".format(where, field),
                    "字段 instruments 的每一项必须包含 {0}".format(field),
                )
        instrument_id = _check_id(entry["instrument_id"], "{0}.instrument_id".format(where))
        if instrument_id in seen:
            raise _Invalid(
                "{0}.instrument_id".format(where),
                "instrument_id 重复：{0}".format(instrument_id),
            )
        seen.add(instrument_id)
        parent = entry.get("attached_parent")
        if parent is not None:
            parent = _check_id(parent, "{0}.attached_parent".format(where))
        refs.append(
            TaskInstrumentRef(
                device_id=_check_id(entry["device_id"], "{0}.device_id".format(where)),
                instrument_id=instrument_id,
                attached_parent=parent,
            )
        )
    return tuple(refs)


def _parse_required_deployment(value: Any) -> Optional[Mapping[str, Any]]:
    """可选的释放达成准则（Req 20.8、20.9）；结构原样保留。"""
    if value is None:
        return None
    entry = _as_map(value, "required_deployment")
    for field in ("instrument_id", "deployment_kind"):
        if field not in entry:
            raise _Invalid(
                "required_deployment.{0}".format(field),
                "字段 required_deployment 出现时必须包含 {0}".format(field),
            )
    _check_id(entry["instrument_id"], "required_deployment.instrument_id")
    kind = entry["deployment_kind"]
    if not isinstance(kind, str) or kind not in DEPLOYMENT_KINDS:
        raise _Invalid(
            "required_deployment.deployment_kind",
            "字段 required_deployment.deployment_kind 取值越界：{0!r} 不在 {1} 中".format(
                kind, list(DEPLOYMENT_KINDS)
            ),
        )
    if entry.get("tolerance") is not None:
        _check_non_negative(entry["tolerance"], "required_deployment.tolerance")
    return _copy_structure(entry)


def _parse_metrics_extensions(value: Any) -> Optional[Mapping[str, Any]]:
    """Req 20.12：本版本只保留结构定义，不计算扩展指标。"""
    if value is None:
        return None
    return _copy_structure(_as_map(value, "metrics_extensions"))


# --- 字段级校验辅助 ---------------------------------------------------------

def _type_name(value: Any) -> str:
    return type(value).__name__


def _as_map(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _Invalid(
            name, "字段 {0} 必须是映射（map），实际为 {1}".format(name, _type_name(value))
        )
    for key in value.keys():
        if not isinstance(key, str):
            raise _Invalid(name, "字段 {0} 的键必须是字符串，实际为 {1!r}".format(name, key))
    return value


def _check_id(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _Invalid(
            name, "字段 {0} 必须是非空字符串，实际为 {1!r}".format(name, value)
        )
    return value


def _check_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Invalid(name, "字段 {0} 必须是数值，实际为 {1!r}".format(name, value))
    numeric = float(value)
    if not math.isfinite(numeric):
        raise _Invalid(name, "字段 {0} 必须是有限数值，实际为 {1!r}".format(name, value))
    return numeric


def _check_positive(value: Any, name: str) -> float:
    numeric = _check_number(value, name)
    if numeric <= 0.0:
        raise _Invalid(name, "字段 {0} 必须为正，实际为 {1}".format(name, numeric))
    return numeric


def _check_non_negative(value: Any, name: str) -> float:
    numeric = _check_number(value, name)
    if numeric < 0.0:
        raise _Invalid(name, "字段 {0} 必须非负，实际为 {1}".format(name, numeric))
    return numeric


def _copy_structure(value: Any) -> Any:
    """深拷贝可选字段结构，保证「原样保留」且不与源字典共享可变引用。"""
    if isinstance(value, Mapping):
        return dict((k, _copy_structure(v)) for k, v in value.items())
    if isinstance(value, (list, tuple)) and not isinstance(value, (str, bytes)):
        return [_copy_structure(v) for v in value]
    return value
