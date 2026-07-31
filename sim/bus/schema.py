"""Message_Bus 载荷 schema（design.md「消息载荷」「跨层：Message_Bus」，Req 6.1–6.3、20.6）。

本模块是 Python 侧消息契约的唯一声明处，`sim/bus/envelope.py` 只负责 Envelope 层的
MessagePack 编解码，C# 侧 `CerebroVR.Core/Bus/MessageSchema.cs` 镜像同一份结构。

约定：

- 数值单位遵循 `sim/core/units.py` 的 mm–N–s 一致单位制，唯一例外是 `dtheta` 用度
  （与 Req 8.4 的 `InsertionEvent` 定义一致）。
- 坐标（节点序列、接触位置、接触法向）以 **float32 扁平数组** 承载以压低序列化开销，
  因此构造时即把坐标量化到 float32，保证「编码→解码」与原值逐字段等价（Property 4）。
- 枚举字段（`instrument_type`、`deployment_kind`、`source_id` 等）越界时在校验期被拒绝，
  以 `Result[T, SchemaError]` 返回而不抛异常（Error Handling 原则 2）。
- 法向的单位性不在此校验：它由物理层保证并由 Property 9 断言，消息层只要求分量有限、
  模长非零，避免把物理不变量重复编码进传输层。
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple

from sim.core.logging_setup import Severity
from sim.core.result import Err, Ok, Result

__all__ = [
    "SCHEMA_VERSION",
    "MessageType",
    "STATE_TYPES",
    "DIAG_TYPES",
    "SESSION_TYPES",
    "PUB_TYPES",
    "COMMAND_TYPES",
    "TOPIC_PREFIXES",
    "INSTRUMENT_TYPES",
    "ACTIVE_INSTRUMENT_TYPES",
    "DEPLOYMENT_KINDS",
    "INPUT_SOURCES",
    "SOURCE_IDS",
    "ALERT_CODES",
    "SEVERITIES",
    "FLUOROSCOPY_STATES",
    "SESSION_ACTIONS",
    "SESSION_STATES",
    "RECOVERY_ACTIONS",
    "METRIC_KEYS",
    "TERMINATION_REASONS",
    "RUNTIME_MODES",
    "ERR_SCHEMA_INVALID",
    "ERR_DECODE_FAILED",
    "ERR_TYPE_UNKNOWN",
    "ERR_VERSION_UNSUPPORTED",
    "SchemaError",
    "quantize_f32",
    "pack_f32_array",
    "unpack_f32_array",
    "InsertionEvent",
    "InstrumentState",
    "InstrumentStateFrame",
    "WallContactEvent",
    "WallContactBatch",
    "DeploymentEvent",
    "SimulationDiagnostics",
    "DiagnosticAlert",
    "MetricsSnapshot",
    "SessionStateSnapshot",
    "SessionSummary",
    "FluoroscopyCommand",
    "ContrastCommand",
    "SessionCommand",
    "RecoveryCommand",
    "PAYLOAD_BY_TYPE",
    "payload_class_for",
    "decode_payload",
]

#: Envelope 的 schema 版本；两侧不一致时解码直接拒绝。
SCHEMA_VERSION = 1


class MessageType(object):
    """topic / type 取值表（design.md「跨层：Message_Bus」的方向表）。"""

    # sim → client（PUB）
    STATE_INSTRUMENTS = "state.instruments"
    STATE_CONTACTS = "state.contacts"
    STATE_DEPLOYMENT = "state.deployment"
    DIAG_SIMULATION = "diag.simulation"
    DIAG_ALERT = "diag.alert"
    SESSION_STATE = "session.state"
    SESSION_SUMMARY = "session.summary"

    # client → sim（PUSH）
    INSERTION = "insertion"
    DEPLOYMENT = "deployment"
    FLUOROSCOPY = "fluoroscopy"
    CONTRAST = "contrast"
    SESSION = "session"
    RECOVERY = "recovery"


STATE_TYPES = (
    MessageType.STATE_INSTRUMENTS,
    MessageType.STATE_CONTACTS,
    MessageType.STATE_DEPLOYMENT,
)
DIAG_TYPES = (MessageType.DIAG_SIMULATION, MessageType.DIAG_ALERT)
SESSION_TYPES = (MessageType.SESSION_STATE, MessageType.SESSION_SUMMARY)
PUB_TYPES = STATE_TYPES + DIAG_TYPES + SESSION_TYPES
COMMAND_TYPES = (
    MessageType.INSERTION,
    MessageType.DEPLOYMENT,
    MessageType.FLUOROSCOPY,
    MessageType.CONTRAST,
    MessageType.SESSION,
    MessageType.RECOVERY,
)

#: SUB 端按前缀过滤（design.md：SUB 端按 topic 前缀过滤）。
TOPIC_PREFIXES = ("state.", "diag.", "session.")


# --- 枚举取值域 -------------------------------------------------------------

#: 本版本已实现的 instrument_type（Req 20.1）。
ACTIVE_INSTRUMENT_TYPES = ("guidewire", "catheter")
#: 连同 Req 20.5 预留的扩展取值构成完整枚举；越界值一律拒绝。
INSTRUMENT_TYPES = ACTIVE_INSTRUMENT_TYPES + (
    "stent",
    "coil",
    "balloon",
    "thrombectomy_device",
)

#: Req 20.6：release | expand | retract | detach。
DEPLOYMENT_KINDS = ("release", "expand", "retract", "detach")

#: Req 16.2：配置可选的输入源。
INPUT_SOURCES = ("keyboard_mouse", "vr_controller", "touch_haptic")
#: InsertionEvent.source_id 额外允许 replay（Req 17.4 的内存回放接口）。
SOURCE_IDS = INPUT_SOURCES + ("replay",)

#: diag.alert 允许的错误码（design.md「错误目录」中面向客户端广播的那几条）。
ALERT_CODES = (
    "simulation_degraded",
    "simulation_diverged",
    "solver_overload",
    "performance_degraded",
)

SEVERITIES = tuple(Severity.ALL)

FLUOROSCOPY_STATES = ("on", "off")
#: design.md「Session 生命周期」的命令：start / pause / resume / end。
SESSION_ACTIONS = ("start", "pause", "resume", "end")
#: design.md「Session 生命周期」的 SessionRunner 状态机取值。
SESSION_STATES = ("idle", "loading", "running", "paused", "diverged", "finished")
#: design.md「Session 生命周期」：Diverged 态只接受 restore_snapshot / abort（Req 5.5）。
RECOVERY_ACTIONS = ("restore_snapshot", "abort")
TERMINATION_REASONS = ("success", "timeout", "user_end", "diverged_abort")
RUNTIME_MODES = ("desktop", "vr")

#: 指标快照的字段集合，与 design.md 的 SQLite `sessions` 表逐列对齐（Req 12.1、13.2）。
METRIC_KEYS = (
    "procedure_time_s",
    "fluoroscopy_time_s",
    "contrast_volume_ml",
    "wall_contact_events",
    "cumulative_force_ns",
    "path_length_ratio",
    "cannulation_attempts",
)

#: 降级阶梯 L0–L3（design.md「降级阶梯」）。
MAX_DEGRADE_LEVEL = 3


# --- 错误对象 ---------------------------------------------------------------

ERR_SCHEMA_INVALID = "message_schema_invalid"
ERR_DECODE_FAILED = "message_decode_failed"
ERR_TYPE_UNKNOWN = "message_type_unknown"
ERR_VERSION_UNSUPPORTED = "message_version_unsupported"


@dataclass(frozen=True)
class SchemaError(object):
    """消息校验 / 解码失败的错误对象，`code` 供结构化日志与测试断言使用。"""

    code: str
    field: str
    message: str

    def as_context(self) -> Dict[str, Any]:
        return {"field": self.field, "detail": self.message}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}: {2}".format(self.code, self.field, self.message)


class _Invalid(Exception):
    """模块内部使用的校验中断，在公共边界统一转成 `Err(SchemaError)`。"""

    def __init__(self, field: str, message: str, code: str = ERR_SCHEMA_INVALID) -> None:
        super().__init__(message)
        self.error = SchemaError(code=code, field=field, message=message)


# --- float32 扁平数组 -------------------------------------------------------

def quantize_f32(value: float, name: str = "value") -> float:
    """把 float64 量化到 float32 可表示的最近值，超出量程则视为无穷（随后被校验拒绝）。"""
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except (OverflowError, struct.error):
        return math.inf if value > 0 else -math.inf
    except TypeError:
        raise _Invalid(name, "坐标分量必须是实数，实际为 {0!r}".format(value))


def pack_f32_array(values: Sequence[float]) -> bytes:
    """扁平坐标序列 → little-endian float32 字节串（MessagePack bin）。"""
    return struct.pack("<{0}f".format(len(values)), *values)


def unpack_f32_array(blob: bytes, name: str = "coords") -> Tuple[float, ...]:
    """little-endian float32 字节串 → 扁平坐标元组。"""
    if len(blob) % 4 != 0:
        raise _Invalid(name, "float32 数组字节数必须是 4 的倍数，实际为 {0}".format(len(blob)))
    count = len(blob) // 4
    return struct.unpack("<{0}f".format(count), blob)


def _as_f32_tuple(values: Iterable[float], name: str) -> Tuple[float, ...]:
    if isinstance(values, (bytes, bytearray)):
        return unpack_f32_array(bytes(values), name)
    if isinstance(values, (str, Mapping)) or values is None:
        raise _Invalid(name, "{0} 必须是数值序列或 float32 字节串".format(name))
    out = []
    for i, item in enumerate(values):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise _Invalid(
                "{0}[{1}]".format(name, i), "坐标分量必须是实数，实际为 {0!r}".format(item)
            )
        out.append(quantize_f32(float(item), name))
    return tuple(out)


# --- 字段级校验辅助（失败抛 _Invalid，公共边界转 Err） ------------------------

def _as_map(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _Invalid(name, "{0} 必须是映射（map），实际为 {1}".format(name, type(value).__name__))
    for key in value.keys():
        if not isinstance(key, str):
            raise _Invalid(name, "{0} 的键必须是字符串，实际为 {1!r}".format(name, key))
    return value


def _pick(payload: Mapping[str, Any], key: str) -> Any:
    if key not in payload:
        raise _Invalid(key, "缺少必填字段 {0}".format(key))
    return payload[key]


def _check_id(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _Invalid(name, "{0} 必须是非空字符串，实际为 {1!r}".format(name, value))
    return value


def _check_text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise _Invalid(name, "{0} 必须是字符串，实际为 {1!r}".format(name, value))
    return value


def _check_optional_text(value: Any, name: str) -> Optional[str]:
    if value is None:
        return None
    return _check_text(value, name)


def _check_enum(value: Any, allowed: Sequence[str], name: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise _Invalid(
            name,
            "{0} 取值越界：{1!r} 不在 {2} 中".format(name, value, list(allowed)),
        )
    return value


def _check_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Invalid(name, "{0} 必须是实数，实际为 {1!r}".format(name, value))
    numeric = float(value)
    if not math.isfinite(numeric):
        raise _Invalid(name, "{0} 必须是有限数值，实际为 {1!r}".format(name, value))
    return numeric


def _check_non_negative(value: Any, name: str) -> float:
    numeric = _check_finite(value, name)
    if numeric < 0.0:
        raise _Invalid(name, "{0} 必须非负，实际为 {1}".format(name, numeric))
    return numeric


def _check_index(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _Invalid(name, "{0} 必须是整数，实际为 {1!r}".format(name, value))
    if value < 0:
        raise _Invalid(name, "{0} 必须非负，实际为 {1}".format(name, value))
    return value


def _check_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise _Invalid(name, "{0} 必须是布尔值，实际为 {1!r}".format(name, value))
    return value


def _try_f32_tuple(values: Any, name: str) -> Any:
    """构造期的宽容量化：无法量化时原样保留，交由 `validate()` 给出 `Err`。"""
    try:
        return _as_f32_tuple(values, name)
    except _Invalid:
        return values


def _check_vec3(values: Sequence[float], name: str) -> Tuple[float, float, float]:
    coords = _as_f32_tuple(values, name)
    if len(coords) != 3:
        raise _Invalid(name, "{0} 必须是 3 个分量，实际为 {1} 个".format(name, len(coords)))
    for i, c in enumerate(coords):
        _check_finite(c, "{0}[{1}]".format(name, i))
    return (coords[0], coords[1], coords[2])


_PARAM_SCALARS = (bool, int, float, str, bytes)


def _check_params(value: Any, name: str) -> Dict[str, Any]:
    """`DeploymentEvent.parameters` 一类的开放字典：键为字符串，值限于可 MessagePack 化的类型。"""
    mapping = _as_map(value, name)
    out = {}  # type: Dict[str, Any]
    for key, item in mapping.items():
        out[key] = _check_param_value(item, "{0}.{1}".format(name, key))
    return out


def _check_param_value(value: Any, name: str) -> Any:
    if value is None or isinstance(value, _PARAM_SCALARS):
        if isinstance(value, float) and not math.isfinite(value):
            raise _Invalid(name, "{0} 必须是有限数值".format(name))
        return value
    if isinstance(value, Mapping):
        return _check_params(value, name)
    if isinstance(value, (list, tuple)):
        return [_check_param_value(v, "{0}[{1}]".format(name, i)) for i, v in enumerate(value)]
    raise _Invalid(name, "{0} 的类型 {1} 不可序列化".format(name, type(value).__name__))


def _check_optional_finite(value: Any, name: str) -> Optional[float]:
    """可空的有限数值（无 Centerline 时 `path_length_ratio` 为空，Req 12.3、17.2）。"""
    if value is None:
        return None
    return _check_finite(value, name)


def _ok(obj: Any) -> Result[Any, SchemaError]:
    """构造后统一跑一遍 `validate()`，把结果转成 Result。"""
    res = obj.validate()
    if res.is_err:
        return Err(res.error)
    return Ok(obj)


# --- 载荷基类 ---------------------------------------------------------------

class _Payload(object):
    """所有载荷共享的校验 / 编解码骨架。

    子类实现三件事：`TYPE`（对应 topic/type 表）、`_check()`（抛 `_Invalid`）、
    `to_payload()` / `_parse()`（MessagePack 友好的字典互转）。
    """

    TYPE = ""

    def _check(self) -> None:  # pragma: no cover - 抽象
        raise NotImplementedError

    def validate(self) -> Result[None, SchemaError]:
        """字段校验（含枚举越界拒绝），失败返回 `Err(SchemaError)`。"""
        try:
            self._check()
        except _Invalid as exc:
            return Err(exc.error)
        return Ok(None)

    def to_payload(self) -> Dict[str, Any]:  # pragma: no cover - 抽象
        raise NotImplementedError

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "_Payload":  # pragma: no cover - 抽象
        raise NotImplementedError

    @classmethod
    def from_payload(cls, payload: Any) -> Result[Any, SchemaError]:
        """从解码后的字典重建载荷，结构或枚举不合法时返回 `Err(SchemaError)`。"""
        try:
            obj = cls._parse(_as_map(payload, "payload"))
        except _Invalid as exc:
            return Err(exc.error)
        return _ok(obj)


# --- client → sim：输入与命令 ------------------------------------------------

@dataclass(frozen=True)
class InsertionEvent(_Payload):
    """推进-旋转输入（Req 8.4、21.10 的同一结构）。`dz` 单位 mm，`dtheta` 单位度。"""

    TYPE = MessageType.INSERTION

    device_id: str
    source_id: str
    dz: float
    dtheta: float
    timestamp: float

    def _check(self) -> None:
        _check_id(self.device_id, "device_id")
        _check_enum(self.source_id, SOURCE_IDS, "source_id")
        _check_finite(self.dz, "dz")
        _check_finite(self.dtheta, "dtheta")
        _check_non_negative(self.timestamp, "timestamp")

    def to_payload(self) -> Dict[str, Any]:
        return {
            "device_id": self.device_id,
            "source_id": self.source_id,
            "dz": float(self.dz),
            "dtheta": float(self.dtheta),
            "timestamp": float(self.timestamp),
        }

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "InsertionEvent":
        return cls(
            device_id=_check_text(_pick(payload, "device_id"), "device_id"),
            source_id=_check_text(_pick(payload, "source_id"), "source_id"),
            dz=_check_finite(_pick(payload, "dz"), "dz"),
            dtheta=_check_finite(_pick(payload, "dtheta"), "dtheta"),
            timestamp=_check_finite(_pick(payload, "timestamp"), "timestamp"),
        )


@dataclass(frozen=True)
class FluoroscopyCommand(_Payload):
    """透视开关命令（Req 10.5）。"""

    TYPE = MessageType.FLUOROSCOPY

    state: str

    def _check(self) -> None:
        _check_enum(self.state, FLUOROSCOPY_STATES, "state")

    def to_payload(self) -> Dict[str, Any]:
        return {"state": self.state}

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "FluoroscopyCommand":
        return cls(state=_check_text(_pick(payload, "state"), "state"))


@dataclass(frozen=True)
class ContrastCommand(_Payload):
    """造影剂注射命令（Req 10.6），`volume_ml` 为本次注射体积。"""

    TYPE = MessageType.CONTRAST

    volume_ml: float

    def _check(self) -> None:
        _check_non_negative(self.volume_ml, "volume_ml")

    def to_payload(self) -> Dict[str, Any]:
        return {"volume_ml": float(self.volume_ml)}

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "ContrastCommand":
        return cls(volume_ml=_check_finite(_pick(payload, "volume_ml"), "volume_ml"))


@dataclass(frozen=True)
class SessionCommand(_Payload):
    """Session 控制命令（Req 15.5、21.18）；`task_id` 仅在 start 时必需。"""

    TYPE = MessageType.SESSION

    action: str
    task_id: Optional[str] = None
    trainee_alias: Optional[str] = None

    def _check(self) -> None:
        _check_enum(self.action, SESSION_ACTIONS, "action")
        _check_optional_text(self.task_id, "task_id")
        _check_optional_text(self.trainee_alias, "trainee_alias")
        if self.action == "start":
            _check_id(self.task_id, "task_id")

    def to_payload(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "task_id": self.task_id,
            "trainee_alias": self.trainee_alias,
        }

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "SessionCommand":
        return cls(
            action=_check_text(_pick(payload, "action"), "action"),
            task_id=_check_optional_text(payload.get("task_id"), "task_id"),
            trainee_alias=_check_optional_text(payload.get("trainee_alias"), "trainee_alias"),
        )


@dataclass(frozen=True)
class RecoveryCommand(_Payload):
    """发散后的恢复 / 放弃命令（Req 5.5、15.6）。"""

    TYPE = MessageType.RECOVERY

    action: str

    def _check(self) -> None:
        _check_enum(self.action, RECOVERY_ACTIONS, "action")

    def to_payload(self) -> Dict[str, Any]:
        return {"action": self.action}

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "RecoveryCommand":
        return cls(action=_check_text(_pick(payload, "action"), "action"))


@dataclass(frozen=True)
class DeploymentEvent(_Payload):
    """器械高阶动作（Req 20.6）。上行为命令（`deployment`），下行为已生效事件
    （`state.deployment`，Req 20.7），两向共用同一结构。"""

    TYPE = MessageType.DEPLOYMENT

    instrument_id: str
    deployment_kind: str
    trigger_time: float
    parameters: Mapping[str, Any] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        params = {} if self.parameters is None else dict(self.parameters)
        object.__setattr__(self, "parameters", params)

    def _check(self) -> None:
        _check_id(self.instrument_id, "instrument_id")
        _check_enum(self.deployment_kind, DEPLOYMENT_KINDS, "deployment_kind")
        _check_non_negative(self.trigger_time, "trigger_time")
        _check_params(self.parameters, "parameters")

    def to_payload(self) -> Dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "deployment_kind": self.deployment_kind,
            "trigger_time": float(self.trigger_time),
            "parameters": dict(self.parameters),
        }

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "DeploymentEvent":
        return cls(
            instrument_id=_check_text(_pick(payload, "instrument_id"), "instrument_id"),
            deployment_kind=_check_text(_pick(payload, "deployment_kind"), "deployment_kind"),
            trigger_time=_check_finite(_pick(payload, "trigger_time"), "trigger_time"),
            parameters=_check_params(payload.get("parameters") or {}, "parameters"),
        )


# --- sim → client：状态 ------------------------------------------------------

@dataclass(frozen=True)
class InstrumentState(_Payload):
    """单根器械的当前状态；`nodes_mm` 是 `[x0,y0,z0,x1,...]` 的 float32 扁平数组。"""

    TYPE = ""  # 仅作为 InstrumentStateFrame 的元素出现

    instrument_id: str
    instrument_type: str
    nodes_mm: Tuple[float, ...]
    tip_index: int
    insertion_mm: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "nodes_mm", _try_f32_tuple(self.nodes_mm, "nodes_mm"))

    @property
    def node_count(self) -> int:
        return len(self.nodes_mm) // 3

    def _check(self) -> None:
        _check_id(self.instrument_id, "instrument_id")
        _check_enum(self.instrument_type, INSTRUMENT_TYPES, "instrument_type")
        coords = self.nodes_mm
        if not isinstance(coords, tuple):
            raise _Invalid("nodes_mm", "nodes_mm 必须是数值序列或 float32 字节串")
        if len(coords) % 3 != 0:
            raise _Invalid(
                "nodes_mm", "nodes_mm 长度必须是 3 的倍数，实际为 {0}".format(len(coords))
            )
        if not coords:
            raise _Invalid("nodes_mm", "nodes_mm 至少包含一个节点")
        for i, c in enumerate(coords):
            _check_finite(c, "nodes_mm[{0}]".format(i))
        _check_index(self.tip_index, "tip_index")
        if self.tip_index >= self.node_count:
            raise _Invalid(
                "tip_index",
                "tip_index 越界：{0} 不在 [0, {1}) 内".format(self.tip_index, self.node_count),
            )
        _check_non_negative(self.insertion_mm, "insertion_mm")

    def to_payload(self) -> Dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "instrument_type": self.instrument_type,
            "nodes_mm": pack_f32_array(self.nodes_mm),
            "tip_index": int(self.tip_index),
            "insertion_mm": float(self.insertion_mm),
        }

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "InstrumentState":
        return cls(
            instrument_id=_check_text(_pick(payload, "instrument_id"), "instrument_id"),
            instrument_type=_check_text(_pick(payload, "instrument_type"), "instrument_type"),
            nodes_mm=_as_f32_tuple(_pick(payload, "nodes_mm"), "nodes_mm"),
            tip_index=_check_index(_pick(payload, "tip_index"), "tip_index"),
            insertion_mm=_check_finite(_pick(payload, "insertion_mm"), "insertion_mm"),
        )


@dataclass(frozen=True)
class InstrumentStateFrame(_Payload):
    """每个 Physics_Tick 一帧，包含全部器械（Req 3.5、Property 8）。"""

    TYPE = MessageType.STATE_INSTRUMENTS

    t_sim: float
    instruments: Tuple[InstrumentState, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "instruments", tuple(self.instruments))

    def _check(self) -> None:
        _check_non_negative(self.t_sim, "t_sim")
        if not self.instruments:
            raise _Invalid("instruments", "instruments 不能为空")
        seen = set()
        for i, state in enumerate(self.instruments):
            if not isinstance(state, InstrumentState):
                raise _Invalid(
                    "instruments[{0}]".format(i), "元素必须是 InstrumentState"
                )
            res = state.validate()
            if res.is_err:
                raise _Invalid(
                    "instruments[{0}].{1}".format(i, res.error.field), res.error.message
                )
            if state.instrument_id in seen:
                raise _Invalid(
                    "instruments[{0}].instrument_id".format(i),
                    "instrument_id 重复：{0}".format(state.instrument_id),
                )
            seen.add(state.instrument_id)

    def to_payload(self) -> Dict[str, Any]:
        return {
            "t_sim": float(self.t_sim),
            "instruments": [s.to_payload() for s in self.instruments],
        }

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "InstrumentStateFrame":
        raw = _pick(payload, "instruments")
        if not isinstance(raw, (list, tuple)):
            raise _Invalid("instruments", "instruments 必须是数组")
        states = []
        for i, item in enumerate(raw):
            states.append(
                InstrumentState._parse(_as_map(item, "instruments[{0}]".format(i)))
            )
        return cls(t_sim=_check_finite(_pick(payload, "t_sim"), "t_sim"), instruments=tuple(states))


@dataclass(frozen=True)
class WallContactEvent(_Payload):
    """血管壁接触事件（Req 4.3、4.4）。坐标与法向以 float32 承载。"""

    TYPE = ""  # 以 WallContactBatch 形式发布（topic state.contacts）

    t_sim: float
    instrument_id: str
    node_index: int
    position_mm: Tuple[float, float, float]
    normal: Tuple[float, float, float]
    force_n: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "position_mm", _try_f32_tuple(self.position_mm, "position_mm"))
        object.__setattr__(self, "normal", _try_f32_tuple(self.normal, "normal"))

    def _check(self) -> None:
        _check_non_negative(self.t_sim, "t_sim")
        _check_id(self.instrument_id, "instrument_id")
        _check_index(self.node_index, "node_index")
        _check_vec3(self.position_mm, "position_mm")
        normal = _check_vec3(self.normal, "normal")
        if math.sqrt(sum(c * c for c in normal)) <= 0.0:
            raise _Invalid("normal", "normal 的模长必须为正")
        _check_non_negative(self.force_n, "force_n")

    def to_payload(self) -> Dict[str, Any]:
        return {
            "t_sim": float(self.t_sim),
            "instrument_id": self.instrument_id,
            "node_index": int(self.node_index),
            "position_mm": pack_f32_array(self.position_mm),
            "normal": pack_f32_array(self.normal),
            "force_n": float(self.force_n),
        }

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "WallContactEvent":
        return cls(
            t_sim=_check_finite(_pick(payload, "t_sim"), "t_sim"),
            instrument_id=_check_text(_pick(payload, "instrument_id"), "instrument_id"),
            node_index=_check_index(_pick(payload, "node_index"), "node_index"),
            position_mm=_check_vec3(_pick(payload, "position_mm"), "position_mm"),
            normal=_check_vec3(_pick(payload, "normal"), "normal"),
            force_n=_check_finite(_pick(payload, "force_n"), "force_n"),
        )


@dataclass(frozen=True)
class WallContactBatch(_Payload):
    """一个 Physics_Tick 内的接触事件集合（topic `state.contacts`，可为空集）。"""

    TYPE = MessageType.STATE_CONTACTS

    contacts: Tuple[WallContactEvent, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "contacts", tuple(self.contacts))

    def _check(self) -> None:
        for i, event in enumerate(self.contacts):
            if not isinstance(event, WallContactEvent):
                raise _Invalid("contacts[{0}]".format(i), "元素必须是 WallContactEvent")
            res = event.validate()
            if res.is_err:
                raise _Invalid(
                    "contacts[{0}].{1}".format(i, res.error.field), res.error.message
                )

    def to_payload(self) -> Dict[str, Any]:
        return {"contacts": [e.to_payload() for e in self.contacts]}

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "WallContactBatch":
        raw = _pick(payload, "contacts")
        if not isinstance(raw, (list, tuple)):
            raise _Invalid("contacts", "contacts 必须是数组")
        events = [
            WallContactEvent._parse(_as_map(item, "contacts[{0}]".format(i)))
            for i, item in enumerate(raw)
        ]
        return cls(contacts=tuple(events))


# --- sim → client：诊断与 Session ---------------------------------------------

@dataclass(frozen=True)
class SimulationDiagnostics(_Payload):
    """频率与耗时统计（topic `diag.simulation`，Req 5.2、14.9）。"""

    TYPE = MessageType.DIAG_SIMULATION

    t_sim: float
    physics_hz: float
    tick_ms_median: float
    tick_ms_max: float
    active_contacts: int
    skipped_ticks: int
    degrade_level: int

    def _check(self) -> None:
        _check_non_negative(self.t_sim, "t_sim")
        _check_non_negative(self.physics_hz, "physics_hz")
        _check_non_negative(self.tick_ms_median, "tick_ms_median")
        _check_non_negative(self.tick_ms_max, "tick_ms_max")
        _check_index(self.active_contacts, "active_contacts")
        _check_index(self.skipped_ticks, "skipped_ticks")
        level = _check_index(self.degrade_level, "degrade_level")
        if level > MAX_DEGRADE_LEVEL:
            raise _Invalid(
                "degrade_level",
                "degrade_level 越界：{0} 不在 [0, {1}] 内".format(level, MAX_DEGRADE_LEVEL),
            )

    def to_payload(self) -> Dict[str, Any]:
        return {
            "t_sim": float(self.t_sim),
            "physics_hz": float(self.physics_hz),
            "tick_ms_median": float(self.tick_ms_median),
            "tick_ms_max": float(self.tick_ms_max),
            "active_contacts": int(self.active_contacts),
            "skipped_ticks": int(self.skipped_ticks),
            "degrade_level": int(self.degrade_level),
        }

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "SimulationDiagnostics":
        return cls(
            t_sim=_check_finite(_pick(payload, "t_sim"), "t_sim"),
            physics_hz=_check_finite(_pick(payload, "physics_hz"), "physics_hz"),
            tick_ms_median=_check_finite(_pick(payload, "tick_ms_median"), "tick_ms_median"),
            tick_ms_max=_check_finite(_pick(payload, "tick_ms_max"), "tick_ms_max"),
            active_contacts=_check_index(_pick(payload, "active_contacts"), "active_contacts"),
            skipped_ticks=_check_index(_pick(payload, "skipped_ticks"), "skipped_ticks"),
            degrade_level=_check_index(_pick(payload, "degrade_level"), "degrade_level"),
        )


@dataclass(frozen=True)
class DiagnosticAlert(_Payload):
    """告警消息（topic `diag.alert`）：`code` 取自错误目录中面向客户端广播的那几条。"""

    TYPE = MessageType.DIAG_ALERT

    code: str
    severity: str
    message: str
    context: Mapping[str, Any] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        ctx = {} if self.context is None else dict(self.context)
        object.__setattr__(self, "context", ctx)

    def _check(self) -> None:
        _check_enum(self.code, ALERT_CODES, "code")
        _check_enum(self.severity, SEVERITIES, "severity")
        if not _check_text(self.message, "message").strip():
            raise _Invalid("message", "message 必须是非空的中文可读提示")
        _check_params(self.context, "context")

    def to_payload(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "context": dict(self.context),
        }

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "DiagnosticAlert":
        return cls(
            code=_check_text(_pick(payload, "code"), "code"),
            severity=_check_text(_pick(payload, "severity"), "severity"),
            message=_check_text(_pick(payload, "message"), "message"),
            context=_check_params(payload.get("context") or {}, "context"),
        )


@dataclass(frozen=True)
class MetricsSnapshot(_Payload):
    """指标快照，`session.state` 与 `session.summary` 共用（Req 12.1、13.2）。

    字段与 SQLite `sessions` 表逐列同名同序：计数类为整数，其余为有限浮点，
    `path_length_ratio` 在无 Centerline 时为空（Req 12.3、17.2）。
    """

    TYPE = ""  # 仅作为 Session 消息的嵌套结构出现

    procedure_time_s: float = 0.0
    fluoroscopy_time_s: float = 0.0
    contrast_volume_ml: float = 0.0
    wall_contact_events: int = 0
    cumulative_force_ns: float = 0.0
    path_length_ratio: Optional[float] = None
    cannulation_attempts: int = 0

    def _check(self) -> None:
        _check_non_negative(self.procedure_time_s, "procedure_time_s")
        _check_non_negative(self.fluoroscopy_time_s, "fluoroscopy_time_s")
        _check_non_negative(self.contrast_volume_ml, "contrast_volume_ml")
        _check_index(self.wall_contact_events, "wall_contact_events")
        _check_non_negative(self.cumulative_force_ns, "cumulative_force_ns")
        _check_optional_finite(self.path_length_ratio, "path_length_ratio")
        _check_index(self.cannulation_attempts, "cannulation_attempts")

    def to_payload(self) -> Dict[str, Any]:
        ratio = self.path_length_ratio
        return {
            "procedure_time_s": float(self.procedure_time_s),
            "fluoroscopy_time_s": float(self.fluoroscopy_time_s),
            "contrast_volume_ml": float(self.contrast_volume_ml),
            "wall_contact_events": int(self.wall_contact_events),
            "cumulative_force_ns": float(self.cumulative_force_ns),
            "path_length_ratio": None if ratio is None else float(ratio),
            "cannulation_attempts": int(self.cannulation_attempts),
        }

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "MetricsSnapshot":
        return cls(
            procedure_time_s=_check_finite(_pick(payload, "procedure_time_s"), "procedure_time_s"),
            fluoroscopy_time_s=_check_finite(
                _pick(payload, "fluoroscopy_time_s"), "fluoroscopy_time_s"
            ),
            contrast_volume_ml=_check_finite(
                _pick(payload, "contrast_volume_ml"), "contrast_volume_ml"
            ),
            wall_contact_events=_check_index(
                _pick(payload, "wall_contact_events"), "wall_contact_events"
            ),
            cumulative_force_ns=_check_finite(
                _pick(payload, "cumulative_force_ns"), "cumulative_force_ns"
            ),
            path_length_ratio=_check_optional_finite(
                _pick(payload, "path_length_ratio"), "path_length_ratio"
            ),
            cannulation_attempts=_check_index(
                _pick(payload, "cannulation_attempts"), "cannulation_attempts"
            ),
        )


def _check_metrics(value: Any, name: str = "metrics") -> MetricsSnapshot:
    """把嵌套的 metrics 结构（对象或字典）规整为 `MetricsSnapshot`。"""
    if isinstance(value, MetricsSnapshot):
        res = value.validate()
        if res.is_err:
            raise _Invalid("{0}.{1}".format(name, res.error.field), res.error.message)
        return value
    return MetricsSnapshot._parse(_as_map(value, name))


@dataclass(frozen=True)
class SessionStateSnapshot(_Payload):
    """进行中的指标快照（topic `session.state`，Req 12.1、15.5）。

    `state` 取 design.md「Session 生命周期」状态机的取值；计时口径只在 `running` 推进。
    """

    TYPE = MessageType.SESSION_STATE

    session_id: str
    task_id: str
    state: str
    elapsed_s: float
    metrics: MetricsSnapshot = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        metrics = MetricsSnapshot() if self.metrics is None else self.metrics
        object.__setattr__(self, "metrics", metrics)

    def _check(self) -> None:
        _check_id(self.session_id, "session_id")
        _check_id(self.task_id, "task_id")
        _check_enum(self.state, SESSION_STATES, "state")
        _check_non_negative(self.elapsed_s, "elapsed_s")
        _check_metrics(self.metrics)

    def to_payload(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "task_id": self.task_id,
            "state": self.state,
            "elapsed_s": float(self.elapsed_s),
            "metrics": self.metrics.to_payload(),
        }

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "SessionStateSnapshot":
        return cls(
            session_id=_check_text(_pick(payload, "session_id"), "session_id"),
            task_id=_check_text(_pick(payload, "task_id"), "task_id"),
            state=_check_text(_pick(payload, "state"), "state"),
            elapsed_s=_check_finite(_pick(payload, "elapsed_s"), "elapsed_s"),
            metrics=_check_metrics(_pick(payload, "metrics")),
        )


@dataclass(frozen=True)
class SessionSummary(_Payload):
    """Session 结束汇总（topic `session.summary`，Req 13.2、13.3、15.4）。

    字段与 design.md 的 SQLite `sessions` 表逐列对齐，因此这条消息可以直接落库；
    `trainee_alias` 为可选匿名标识（Req 13.6、19.3），`metrics_extensions_json` 为
    Req 20.12 预留。
    """

    TYPE = MessageType.SESSION_SUMMARY

    session_id: str
    task_id: str
    started_at: str
    ended_at: str
    termination_reason: str
    runtime_mode: str
    input_source: str
    success: bool
    trainee_alias: Optional[str] = None
    schema_version: int = SCHEMA_VERSION
    metrics: MetricsSnapshot = None  # type: ignore[assignment]
    metrics_extensions_json: Optional[str] = None

    def __post_init__(self) -> None:
        metrics = MetricsSnapshot() if self.metrics is None else self.metrics
        object.__setattr__(self, "metrics", metrics)

    def _check(self) -> None:
        _check_id(self.session_id, "session_id")
        _check_id(self.task_id, "task_id")
        _check_id(self.started_at, "started_at")
        _check_id(self.ended_at, "ended_at")
        _check_enum(self.termination_reason, TERMINATION_REASONS, "termination_reason")
        _check_enum(self.runtime_mode, RUNTIME_MODES, "runtime_mode")
        _check_enum(self.input_source, INPUT_SOURCES, "input_source")
        _check_bool(self.success, "success")
        _check_optional_text(self.trainee_alias, "trainee_alias")
        version = _check_index(self.schema_version, "schema_version")
        if version != SCHEMA_VERSION:
            raise _Invalid(
                "schema_version",
                "schema_version 必须为 {0}，实际为 {1}".format(SCHEMA_VERSION, version),
            )
        _check_metrics(self.metrics)
        _check_optional_text(self.metrics_extensions_json, "metrics_extensions_json")

    def to_payload(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "task_id": self.task_id,
            "trainee_alias": self.trainee_alias,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "termination_reason": self.termination_reason,
            "runtime_mode": self.runtime_mode,
            "input_source": self.input_source,
            "success": bool(self.success),
            "schema_version": int(self.schema_version),
            "metrics": self.metrics.to_payload(),
            "metrics_extensions_json": self.metrics_extensions_json,
        }

    @classmethod
    def _parse(cls, payload: Mapping[str, Any]) -> "SessionSummary":
        return cls(
            session_id=_check_text(_pick(payload, "session_id"), "session_id"),
            task_id=_check_text(_pick(payload, "task_id"), "task_id"),
            trainee_alias=_check_optional_text(_pick(payload, "trainee_alias"), "trainee_alias"),
            started_at=_check_text(_pick(payload, "started_at"), "started_at"),
            ended_at=_check_text(_pick(payload, "ended_at"), "ended_at"),
            termination_reason=_check_text(
                _pick(payload, "termination_reason"), "termination_reason"
            ),
            runtime_mode=_check_text(_pick(payload, "runtime_mode"), "runtime_mode"),
            input_source=_check_text(_pick(payload, "input_source"), "input_source"),
            success=_check_bool(_pick(payload, "success"), "success"),
            schema_version=_check_index(_pick(payload, "schema_version"), "schema_version"),
            metrics=_check_metrics(_pick(payload, "metrics")),
            metrics_extensions_json=_check_optional_text(
                _pick(payload, "metrics_extensions_json"), "metrics_extensions_json"
            ),
        )


# --- type → 载荷类的路由表 ---------------------------------------------------

PAYLOAD_BY_TYPE = {
    MessageType.STATE_INSTRUMENTS: InstrumentStateFrame,
    MessageType.STATE_CONTACTS: WallContactBatch,
    MessageType.STATE_DEPLOYMENT: DeploymentEvent,
    MessageType.DIAG_SIMULATION: SimulationDiagnostics,
    MessageType.DIAG_ALERT: DiagnosticAlert,
    MessageType.SESSION_STATE: SessionStateSnapshot,
    MessageType.SESSION_SUMMARY: SessionSummary,
    MessageType.INSERTION: InsertionEvent,
    MessageType.DEPLOYMENT: DeploymentEvent,
    MessageType.FLUOROSCOPY: FluoroscopyCommand,
    MessageType.CONTRAST: ContrastCommand,
    MessageType.SESSION: SessionCommand,
    MessageType.RECOVERY: RecoveryCommand,
}


def payload_class_for(msg_type: str) -> Result[type, SchemaError]:
    """按 topic/type 取对应载荷类；未知 type 返回 `message_type_unknown`。"""
    cls = PAYLOAD_BY_TYPE.get(msg_type) if isinstance(msg_type, str) else None
    if cls is None:
        return Err(
            SchemaError(
                code=ERR_TYPE_UNKNOWN,
                field="type",
                message="未知消息类型：{0!r}".format(msg_type),
            )
        )
    return Ok(cls)


def decode_payload(msg_type: str, payload: Any) -> Result[Any, SchemaError]:
    """按 type 解析载荷字典为对应载荷对象（含枚举越界拒绝）。"""
    cls_res = payload_class_for(msg_type)
    if cls_res.is_err:
        return Err(cls_res.error)
    return cls_res.value.from_payload(payload)
