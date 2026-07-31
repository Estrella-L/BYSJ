"""Device_Library：文件式器械型号库（design.md「Device_Library 型号文件」，Req 20.4、20.5）。

`data/devices/*.yaml` 每份文件声明一种型号，必填 `device_id`、`instrument_type`、
`geometry_spec`、`material_spec`、`default_behavior`；数值遵循 `sim/core/units.py` 的
mm–N–s 一致单位制（杨氏模量以 MPa 声明）。

校验失败一律以 `device_spec_invalid` 返回（Error Handling 原则 2），错误消息含文件名与
非法/缺失的字段名；**批量加载时无效型号被跳过，其余型号继续加载**（错误目录的处理策略）。

`instrument_type` 与 `supports_deployment` 的取值域复用 `sim/bus/schema.py` 的
`INSTRUMENT_TYPES` / `DEPLOYMENT_KINDS`，因此新增一种器械只需加一份 YAML（Req 20.5）。

本模块返回自带的 `DeviceSpec`（YAML 的镜像结构），不依赖 `base.py` 的 `InstrumentSpec`：
型号文件是「出厂参数」，而 `InstrumentSpec` 还需要场景内的 `instrument_id`、`initial_pose`
与 `attached_parent`，两者的桥接由器械构建环节完成。

用法：

    library = load_device_library("data/devices")
    for err in library.errors:          # 被跳过的无效型号
        logger.warning(err.code, **err.as_context())
    spec = library.get("terumo_radifocus_035").unwrap()
"""

from __future__ import annotations

import glob
import math
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

import yaml

from sim.bus.schema import DEPLOYMENT_KINDS, INSTRUMENT_TYPES
from sim.core.result import Err, Ok, Result
from sim.core.units import (
    UnitSystemError,
    assert_poisson_ratio,
    assert_positive_length_mm,
    assert_young_modulus_mpa,
)

__all__ = [
    "ERR_DEVICE_SPEC_INVALID",
    "DEFAULT_DEVICE_DIR",
    "REQUIRED_FIELDS",
    "REQUIRED_GEOMETRY_FIELDS",
    "REQUIRED_MATERIAL_FIELDS",
    "REQUIRED_BEHAVIOR_FIELDS",
    "DeviceSpecError",
    "DeviceSpec",
    "DeviceLibrary",
    "parse_device_spec",
    "load_device_spec",
    "load_device_library",
]

#: 错误目录中的错误码：型号文件缺字段或类型越界。
ERR_DEVICE_SPEC_INVALID = "device_spec_invalid"

#: 内置型号目录。
DEFAULT_DEVICE_DIR = os.path.join("data", "devices")

#: Req 20.4 的必填字段（`device_id` 作为库内主键同样必填）。
REQUIRED_FIELDS = (
    "device_id",
    "instrument_type",
    "geometry_spec",
    "material_spec",
    "default_behavior",
)

REQUIRED_GEOMETRY_FIELDS = ("length_mm", "outer_diameter_mm", "num_edges")
REQUIRED_MATERIAL_FIELDS = ("young_modulus_mpa", "poisson_ratio", "torsion_stiffness")
REQUIRED_BEHAVIOR_FIELDS = ("supports_deployment",)


@dataclass(frozen=True)
class DeviceSpecError(object):
    """型号文件校验失败的错误对象；`source` 为文件名，便于「跳过该型号」的日志。"""

    code: str
    field: str
    message: str
    source: Optional[str] = None

    def as_context(self) -> Dict[str, Any]:
        return {"field": self.field, "detail": self.message, "source": self.source}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}: {2}".format(self.code, self.field, self.message)


class _Invalid(Exception):
    """模块内部的校验中断，在公共边界统一转成 `Err(DeviceSpecError)`。"""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass(frozen=True)
class DeviceSpec(object):
    """一份校验通过的型号声明；`to_mapping()` 与源 YAML 结构等价。"""

    device_id: str
    instrument_type: str
    geometry_spec: Mapping[str, Any]
    material_spec: Mapping[str, Any]
    default_behavior: Mapping[str, Any]
    source: Optional[str] = None

    # --- 几何（mm） ---
    @property
    def length_mm(self) -> float:
        return float(self.geometry_spec["length_mm"])

    @property
    def outer_diameter_mm(self) -> float:
        return float(self.geometry_spec["outer_diameter_mm"])

    @property
    def num_edges(self) -> int:
        return int(self.geometry_spec["num_edges"])

    # --- 材料（MPa / 无量纲） ---
    @property
    def young_modulus_mpa(self) -> float:
        return float(self.material_spec["young_modulus_mpa"])

    @property
    def poisson_ratio(self) -> float:
        return float(self.material_spec["poisson_ratio"])

    @property
    def torsion_stiffness(self) -> float:
        return float(self.material_spec["torsion_stiffness"])

    # --- 默认行为 ---
    @property
    def supports_deployment(self) -> Tuple[str, ...]:
        """本型号支持的高阶动作（Req 20.6）；导丝/导管为空元组。"""
        return tuple(self.default_behavior["supports_deployment"])

    def to_mapping(self) -> Dict[str, Any]:
        return {
            "device_id": self.device_id,
            "instrument_type": self.instrument_type,
            "geometry_spec": _copy_structure(self.geometry_spec),
            "material_spec": _copy_structure(self.material_spec),
            "default_behavior": _copy_structure(self.default_behavior),
        }


@dataclass(frozen=True)
class DeviceLibrary(object):
    """一次批量加载的结果：可用型号 + 被跳过的无效型号错误列表。"""

    specs: Mapping[str, DeviceSpec] = field(default_factory=dict)
    errors: Tuple[DeviceSpecError, ...] = ()
    directory: Optional[str] = None

    def __len__(self) -> int:
        return len(self.specs)

    def __contains__(self, device_id: object) -> bool:
        return device_id in self.specs

    def device_ids(self) -> Tuple[str, ...]:
        return tuple(sorted(self.specs.keys()))

    def get(self, device_id: str) -> Result[DeviceSpec, DeviceSpecError]:
        """按 `device_id` 取型号；未知型号同样以 `Err` 返回（不抛异常）。"""
        spec = self.specs.get(device_id)
        if spec is None:
            return Err(
                DeviceSpecError(
                    code=ERR_DEVICE_SPEC_INVALID,
                    field="device_id",
                    message="器械型号 {0!r} 不在 Device_Library 中".format(device_id),
                    source=self.directory,
                )
            )
        return Ok(spec)

    def of_type(self, instrument_type: str) -> Tuple[DeviceSpec, ...]:
        return tuple(
            self.specs[k] for k in self.device_ids()
            if self.specs[k].instrument_type == instrument_type
        )


# --- 公共入口 ---------------------------------------------------------------

def parse_device_spec(
    data: Any, source: Optional[str] = None
) -> Result[DeviceSpec, DeviceSpecError]:
    """校验已解析的 YAML 结构，失败返回含字段名的 `Err`。"""
    try:
        spec = _parse(data, source)
    except _Invalid as exc:
        return Err(_error(exc.field, exc.message, source))
    return Ok(spec)


def load_device_spec(path: str) -> Result[DeviceSpec, DeviceSpecError]:
    """读取并校验单份型号文件。"""
    source = os.path.basename(path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
    except (IOError, OSError) as exc:
        return Err(
            _error("file", "器械型号 {0} 无效：文件无法读取（{1}）".format(source, exc), source)
        )
    except yaml.YAMLError as exc:
        return Err(
            _error("yaml", "器械型号 {0} 无效：YAML 解析失败（{1}）".format(source, exc), source)
        )
    return parse_device_spec(raw, source=source)


def load_device_library(
    directory: str = DEFAULT_DEVICE_DIR, logger: Any = None
) -> DeviceLibrary:
    """加载目录下全部 `*.yaml` 型号；无效型号跳过并继续（错误目录的处理策略）。

    `logger` 可传入 `sim.core.logging_setup.JsonlLogger`，被跳过的型号以
    `device_spec_invalid` 记一条 warning。
    """
    specs = {}  # type: Dict[str, DeviceSpec]
    errors = []  # type: List[DeviceSpecError]
    paths = sorted(
        glob.glob(os.path.join(directory, "*.yaml"))
        + glob.glob(os.path.join(directory, "*.yml"))
    )
    for path in paths:
        res = load_device_spec(path)
        if res.is_err:
            errors.append(res.error)
            continue
        spec = res.value
        if spec.device_id in specs:
            errors.append(
                _error(
                    "device_id",
                    "器械型号 {0} 无效：device_id {1!r} 与 {2} 重复".format(
                        spec.source, spec.device_id, specs[spec.device_id].source
                    ),
                    spec.source,
                )
            )
            continue
        specs[spec.device_id] = spec

    if logger is not None:
        for err in errors:
            logger.warning(err.code, **err.as_context())

    return DeviceLibrary(specs=specs, errors=tuple(errors), directory=directory)


# --- 内部实现 ---------------------------------------------------------------

def _error(field_name: str, message: str, source: Optional[str]) -> DeviceSpecError:
    return DeviceSpecError(
        code=ERR_DEVICE_SPEC_INVALID, field=field_name, message=message, source=source
    )


def _parse(data: Any, source: Optional[str]) -> DeviceSpec:
    payload = _as_map(data, "device_spec")
    for name in REQUIRED_FIELDS:
        if name not in payload:
            raise _Invalid(name, _msg(source, "缺少必填字段 {0}".format(name)))

    instrument_type = payload["instrument_type"]
    if not isinstance(instrument_type, str) or instrument_type not in INSTRUMENT_TYPES:
        raise _Invalid(
            "instrument_type",
            _msg(
                source,
                "字段 instrument_type 取值越界：{0!r} 不在 {1} 中".format(
                    instrument_type, list(INSTRUMENT_TYPES)
                ),
            ),
        )

    return DeviceSpec(
        device_id=_check_id(payload["device_id"], "device_id", source),
        instrument_type=instrument_type,
        geometry_spec=_parse_geometry(payload["geometry_spec"], source),
        material_spec=_parse_material(payload["material_spec"], source),
        default_behavior=_parse_behavior(payload["default_behavior"], source),
        source=source,
    )


def _parse_geometry(value: Any, source: Optional[str]) -> Mapping[str, Any]:
    spec = _as_map(value, "geometry_spec", source)
    for name in REQUIRED_GEOMETRY_FIELDS:
        if name not in spec:
            raise _Invalid(
                "geometry_spec.{0}".format(name),
                _msg(source, "字段 geometry_spec 缺少 {0}".format(name)),
            )
    # 长度量纲的取值约束由 units.py 统一声明（mm–N–s 一致单位制）。
    _unit_check(assert_positive_length_mm, spec["length_mm"], "geometry_spec.length_mm", source)
    _unit_check(
        assert_positive_length_mm,
        spec["outer_diameter_mm"],
        "geometry_spec.outer_diameter_mm",
        source,
    )
    _check_positive_int(spec["num_edges"], "geometry_spec.num_edges", source)
    return _copy_structure(spec)


def _parse_material(value: Any, source: Optional[str]) -> Mapping[str, Any]:
    spec = _as_map(value, "material_spec", source)
    for name in REQUIRED_MATERIAL_FIELDS:
        if name not in spec:
            raise _Invalid(
                "material_spec.{0}".format(name),
                _msg(source, "字段 material_spec 缺少 {0}".format(name)),
            )
    # 杨氏模量（MPa）与泊松比的许可区间同样取自 units.py，避免两处各写一遍。
    _unit_check(
        assert_young_modulus_mpa,
        spec["young_modulus_mpa"],
        "material_spec.young_modulus_mpa",
        source,
    )
    _unit_check(
        assert_poisson_ratio, spec["poisson_ratio"], "material_spec.poisson_ratio", source
    )
    _check_positive(spec["torsion_stiffness"], "material_spec.torsion_stiffness", source)
    return _copy_structure(spec)


def _parse_behavior(value: Any, source: Optional[str]) -> Mapping[str, Any]:
    spec = _as_map(value, "default_behavior", source)
    for name in REQUIRED_BEHAVIOR_FIELDS:
        if name not in spec:
            raise _Invalid(
                "default_behavior.{0}".format(name),
                _msg(source, "字段 default_behavior 缺少 {0}".format(name)),
            )
    kinds = spec["supports_deployment"]
    if kinds is None:
        kinds = []
    if isinstance(kinds, (str, bytes)) or not isinstance(kinds, (list, tuple)):
        raise _Invalid(
            "default_behavior.supports_deployment",
            _msg(
                source,
                "字段 default_behavior.supports_deployment 必须是列表，实际为 {0}".format(
                    type(kinds).__name__
                ),
            ),
        )
    for i, kind in enumerate(kinds):
        if not isinstance(kind, str) or kind not in DEPLOYMENT_KINDS:
            raise _Invalid(
                "default_behavior.supports_deployment[{0}]".format(i),
                _msg(
                    source,
                    "字段 default_behavior.supports_deployment 取值越界：{0!r} 不在 {1} 中".format(
                        kind, list(DEPLOYMENT_KINDS)
                    ),
                ),
            )
    out = _copy_structure(spec)
    out["supports_deployment"] = list(kinds)
    return out


# --- 字段级校验辅助 ---------------------------------------------------------

def _msg(source: Optional[str], detail: str) -> str:
    if source:
        return "器械型号 {0} 无效：{1}".format(source, detail)
    return "器械型号无效：{0}".format(detail)


def _unit_check(assertion: Any, value: Any, name: str, source: Optional[str]) -> float:
    """把 `units.py` 的契约断言（异常风格）转成本模块的 `device_spec_invalid`。

    型号文件来自用户，属于可预期的输入错误，必须走 Result 分支（Error Handling 原则 2），
    因此这里捕获 `UnitSystemError` 并保留其含字段名的说明文本。
    """
    try:
        return assertion(value, name)
    except UnitSystemError as exc:
        raise _Invalid(name, _msg(source, "字段 {0}".format(exc)))


def _as_map(value: Any, name: str, source: Optional[str] = None) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _Invalid(
            name,
            _msg(
                source,
                "字段 {0} 必须是映射（map），实际为 {1}".format(name, type(value).__name__),
            ),
        )
    for key in value.keys():
        if not isinstance(key, str):
            raise _Invalid(
                name,
                _msg(source, "字段 {0} 的键必须是字符串，实际为 {1!r}".format(name, key)),
            )
    return value


def _check_id(value: Any, name: str, source: Optional[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _Invalid(
            name,
            _msg(source, "字段 {0} 必须是非空字符串，实际为 {1!r}".format(name, value)),
        )
    return value


def _check_number(value: Any, name: str, source: Optional[str]) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Invalid(
            name, _msg(source, "字段 {0} 必须是数值，实际为 {1!r}".format(name, value))
        )
    numeric = float(value)
    if not math.isfinite(numeric):
        raise _Invalid(
            name, _msg(source, "字段 {0} 必须是有限数值，实际为 {1!r}".format(name, value))
        )
    return numeric


def _check_positive(value: Any, name: str, source: Optional[str]) -> float:
    numeric = _check_number(value, name, source)
    if numeric <= 0.0:
        raise _Invalid(
            name, _msg(source, "字段 {0} 必须为正，实际为 {1}".format(name, numeric))
        )
    return numeric


def _check_positive_int(value: Any, name: str, source: Optional[str]) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _Invalid(
            name, _msg(source, "字段 {0} 必须是整数，实际为 {1!r}".format(name, value))
        )
    if value <= 0:
        raise _Invalid(
            name, _msg(source, "字段 {0} 必须为正整数，实际为 {1}".format(name, value))
        )
    return value


def _copy_structure(value: Any) -> Any:
    """深拷贝，保证型号结构原样保留且不与源字典共享可变引用。"""
    if isinstance(value, Mapping):
        return dict((k, _copy_structure(v)) for k, v in value.items())
    if isinstance(value, (list, tuple)) and not isinstance(value, (str, bytes)):
        return [_copy_structure(v) for v in value]
    return value
