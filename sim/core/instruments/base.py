"""Instrument 抽象与规格声明（design.md「Instrument 抽象与注册表」，Req 20.1、20.2、20.5）。

本模块只声明「器械是什么」：几何 / 材料 / 位姿 / 同轴父引用四组参数构成 `InstrumentSpec`
（Req 20.1），`Instrument` 抽象类提供 Guidewire 与 Catheter 共享的边界条件驱动接口
（`drive`）与状态发布格式（`publish_state`，直接复用 `sim/bus/schema.InstrumentState`，
Req 20.2）。

**扩展契约（Req 20.5）**：新增一个 instrument_type 只需要「新增一份 `data/devices/*.yaml`
+ 新增一个 `sim/core/instruments/<new>.py` 并调用 `register_instrument`」。因此本模块
不含任何 instrument_type 的硬编码分支：合法取值域由 `sim/bus/schema.INSTRUMENT_TYPES`
（消息层枚举）加上注册时通过 `declare_instrument_type` 声明的扩展取值动态组成，
`base.py` 与 `registry.py` 无需再被编辑。

单位一律遵循 `sim/core/units.py` 的 mm–N–s 一致单位制，校验直接复用其断言辅助；
可预期的规格错误以 `Result`（`Ok`/`Err`）返回，异常只留给编程错误
（design.md「Error Handling 原则 2」）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from typing import Any, Dict, Iterable, Optional, Sequence, Tuple

from sim.bus.schema import DeploymentEvent, INSTRUMENT_TYPES, InstrumentState
from sim.core import units
from sim.core.result import Err, Ok, Result

__all__ = [
    "ERR_DEVICE_SPEC_INVALID",
    "InstrumentSpecError",
    "GeometrySpec",
    "MaterialSpec",
    "Pose",
    "IDENTITY_QUAT",
    "InstrumentSpec",
    "SceneHandle",
    "Instrument",
    "declare_instrument_type",
    "undeclare_instrument_type",
    "known_instrument_types",
    "declared_instrument_types",
    "rotate_vector_by_quat",
]


#: 器械规格校验失败的错误码（design.md「错误目录」，Req 20.4）。
ERR_DEVICE_SPEC_INVALID = "device_spec_invalid"


@dataclass(frozen=True)
class InstrumentSpecError(object):
    """器械规格校验失败的错误对象；`field` 给出缺失或非法的字段名（Req 20.4）。"""

    field: str
    message: str
    code: str = ERR_DEVICE_SPEC_INVALID

    def as_context(self) -> Dict[str, Any]:
        return {"field": self.field, "detail": self.message}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}: {2}".format(self.code, self.field, self.message)


# --- instrument_type 取值域：对扩展开放 --------------------------------------

#: `register_instrument` 声明的扩展取值（Req 20.5：不必回头编辑本文件）。
_DECLARED_TYPES = {}  # type: Dict[str, int]


def declare_instrument_type(type_name: str) -> str:
    """声明一个 instrument_type 取值为合法（由 `registry.register_instrument` 调用）。

    消息层枚举 `INSTRUMENT_TYPES` 已预留 stent / coil / balloon / thrombectomy_device，
    此处允许注册方进一步引入取值，使「新增模块即完成扩展」成立。
    """
    if not isinstance(type_name, str) or not type_name.strip():
        raise ValueError("instrument_type 必须是非空字符串，实际为 {0!r}".format(type_name))
    _DECLARED_TYPES[type_name] = _DECLARED_TYPES.get(type_name, 0) + 1
    return type_name


def undeclare_instrument_type(type_name: str) -> None:
    """撤销一次 `declare_instrument_type`（供注册表在测试期回滚使用）。"""
    count = _DECLARED_TYPES.get(type_name, 0) - 1
    if count > 0:
        _DECLARED_TYPES[type_name] = count
    else:
        _DECLARED_TYPES.pop(type_name, None)


def declared_instrument_types() -> Tuple[str, ...]:
    """当前通过注册声明的扩展取值（不含消息层枚举中的固有取值）。"""
    return tuple(sorted(_DECLARED_TYPES))


def known_instrument_types() -> Tuple[str, ...]:
    """合法 instrument_type 全集 = 消息层枚举 ∪ 已声明扩展取值。"""
    names = list(INSTRUMENT_TYPES)
    for name in sorted(_DECLARED_TYPES):
        if name not in names:
            names.append(name)
    return tuple(names)


# --- 几何 / 材料 / 位姿 ------------------------------------------------------

@dataclass(frozen=True)
class GeometrySpec(object):
    """器械几何参数（mm）。`inner_diameter_mm` 为 0 表示实心（导丝）。"""

    length_mm: float
    outer_diameter_mm: float
    inner_diameter_mm: float = 0.0
    num_edges: int = 30

    def validate(self, path: str = "geometry_spec") -> Result[None, InstrumentSpecError]:
        try:
            units.assert_positive_length_mm(self.length_mm, path + ".length_mm")
            outer = units.assert_positive_length_mm(
                self.outer_diameter_mm, path + ".outer_diameter_mm"
            )
            inner = units.assert_length_mm(self.inner_diameter_mm, path + ".inner_diameter_mm")
        except units.UnitSystemError as exc:
            return Err(_error_from_unit_error(exc, path))
        if inner >= outer:
            return Err(
                InstrumentSpecError(
                    field=path + ".inner_diameter_mm",
                    message="内径必须小于外径（mm）：{0} >= {1}".format(inner, outer),
                )
            )
        if isinstance(self.num_edges, bool) or not isinstance(self.num_edges, int):
            return Err(
                InstrumentSpecError(
                    field=path + ".num_edges",
                    message="num_edges 必须是整数，实际为 {0!r}".format(self.num_edges),
                )
            )
        if self.num_edges < 1:
            return Err(
                InstrumentSpecError(
                    field=path + ".num_edges",
                    message="num_edges 必须 >= 1，实际为 {0}".format(self.num_edges),
                )
            )
        return Ok(None)

    @property
    def node_count(self) -> int:
        """梁单元离散后的节点数（单元数 + 1）。"""
        return int(self.num_edges) + 1


@dataclass(frozen=True)
class MaterialSpec(object):
    """器械材料参数：杨氏模量（MPa = N/mm²）、泊松比、扭转刚度（N·mm²）。"""

    young_modulus_mpa: float
    poisson_ratio: float
    torsion_stiffness: float

    def validate(self, path: str = "material_spec") -> Result[None, InstrumentSpecError]:
        try:
            units.assert_young_modulus_mpa(
                self.young_modulus_mpa, path + ".young_modulus_mpa"
            )
            units.assert_poisson_ratio(self.poisson_ratio, path + ".poisson_ratio")
            stiffness = units.assert_finite(
                self.torsion_stiffness, path + ".torsion_stiffness"
            )
        except units.UnitSystemError as exc:
            return Err(_error_from_unit_error(exc, path))
        if stiffness <= 0.0:
            return Err(
                InstrumentSpecError(
                    field=path + ".torsion_stiffness",
                    message="扭转刚度必须为正（N·mm²），实际为 {0}".format(stiffness),
                )
            )
        return Ok(None)


#: 单位四元数 (x, y, z, w)。
IDENTITY_QUAT = (0.0, 0.0, 0.0, 1.0)  # type: Tuple[float, float, float, float]


@dataclass(frozen=True)
class Pose(object):
    """初始位姿：位置（mm）+ 姿态四元数 (x, y, z, w)。"""

    position_mm: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    orientation_quat: Tuple[float, float, float, float] = IDENTITY_QUAT

    def __post_init__(self) -> None:
        object.__setattr__(self, "position_mm", _as_tuple(self.position_mm))
        object.__setattr__(self, "orientation_quat", _as_tuple(self.orientation_quat))

    @staticmethod
    def identity() -> "Pose":
        return Pose()

    def validate(self, path: str = "initial_pose") -> Result[None, InstrumentSpecError]:
        if len(self.position_mm) != 3:
            return Err(
                InstrumentSpecError(
                    field=path + ".position_mm",
                    message="position_mm 必须是 3 个分量，实际为 {0} 个".format(
                        len(self.position_mm)
                    ),
                )
            )
        if len(self.orientation_quat) != 4:
            return Err(
                InstrumentSpecError(
                    field=path + ".orientation_quat",
                    message="orientation_quat 必须是 4 个分量 (x, y, z, w)，实际为 {0} 个".format(
                        len(self.orientation_quat)
                    ),
                )
            )
        try:
            for i, value in enumerate(self.position_mm):
                units.assert_finite(value, "{0}.position_mm[{1}]".format(path, i))
            units.assert_unit_vector(self.orientation_quat, path + ".orientation_quat")
        except units.UnitSystemError as exc:
            return Err(_error_from_unit_error(exc, path))
        return Ok(None)

    def forward_axis(self) -> Tuple[float, float, float]:
        """姿态作用于局部 +z 后的推进方向（单位向量）。"""
        return rotate_vector_by_quat(self.orientation_quat, (0.0, 0.0, 1.0))


# --- InstrumentSpec ---------------------------------------------------------

@dataclass(frozen=True)
class InstrumentSpec(object):
    """器械抽象的字段集合（Req 20.1）。

    `attached_parent` 表示同轴包含关系（导丝在导管内、导管在外鞘内），`None` 表示最外层；
    其「无环森林」拓扑校验属于场景构建职责（Req 20.3），本处只校验字段本身合法。
    """

    instrument_id: str
    instrument_type: str
    geometry_spec: GeometrySpec
    material_spec: MaterialSpec
    initial_pose: Pose = field(default_factory=Pose.identity)
    attached_parent: Optional[str] = None

    def validate(self) -> Result[None, InstrumentSpecError]:
        """字段级校验：缺失 / 类型错误 / instrument_type 越界一律返回 `Err`。"""
        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            return Err(
                InstrumentSpecError(
                    field="instrument_id",
                    message="instrument_id 必须是非空字符串，实际为 {0!r}".format(
                        self.instrument_id
                    ),
                )
            )
        allowed = known_instrument_types()
        if not isinstance(self.instrument_type, str) or self.instrument_type not in allowed:
            return Err(
                InstrumentSpecError(
                    field="instrument_type",
                    message="instrument_type 取值越界：{0!r} 不在 {1} 中".format(
                        self.instrument_type, list(allowed)
                    ),
                )
            )
        if not isinstance(self.geometry_spec, GeometrySpec):
            return Err(
                InstrumentSpecError(
                    field="geometry_spec",
                    message="geometry_spec 必须是 GeometrySpec，实际为 {0}".format(
                        type(self.geometry_spec).__name__
                    ),
                )
            )
        if not isinstance(self.material_spec, MaterialSpec):
            return Err(
                InstrumentSpecError(
                    field="material_spec",
                    message="material_spec 必须是 MaterialSpec，实际为 {0}".format(
                        type(self.material_spec).__name__
                    ),
                )
            )
        if not isinstance(self.initial_pose, Pose):
            return Err(
                InstrumentSpecError(
                    field="initial_pose",
                    message="initial_pose 必须是 Pose，实际为 {0}".format(
                        type(self.initial_pose).__name__
                    ),
                )
            )
        if self.attached_parent is not None and (
            not isinstance(self.attached_parent, str) or not self.attached_parent.strip()
        ):
            return Err(
                InstrumentSpecError(
                    field="attached_parent",
                    message="attached_parent 必须是非空字符串或 None，实际为 {0!r}".format(
                        self.attached_parent
                    ),
                )
            )
        for sub in (self.geometry_spec, self.material_spec, self.initial_pose):
            res = sub.validate()
            if res.is_err:
                return res
        return Ok(None)

    def with_parent(self, parent_id: Optional[str]) -> "InstrumentSpec":
        """返回改写 `attached_parent` 后的副本（同轴关系装配用）。"""
        return replace(self, attached_parent=parent_id)


# --- 场景句柄与 Instrument 抽象类 --------------------------------------------

class SceneHandle(ABC):
    """`Instrument.build` 拿到的场景句柄：由物理后端提供，具体成员随后端而异。

    抽象为最小面：只要求能为一根器械分配一个场景节点并返回后端自有的句柄对象，
    使 `Instrument` 子类不与任何具体后端（SOFA / Kinematic stub）耦合。
    """

    @abstractmethod
    def add_instrument(self, spec: InstrumentSpec) -> Any:
        """为 `spec` 在场景中创建节点，返回后端自定义的节点句柄。"""


class Instrument(ABC):
    """器械抽象类：子类只需实现 `build`，驱动与状态发布由本类共享（Req 20.2）。

    - `drive(dz_mm, dtheta_rad)`：唯一的边界条件驱动接口，插入长度累加并夹紧到
      `[0, length_mm]`，旋转量累加（rad）。
    - `publish_state()`：唯一的状态发布格式，直接返回 `sim/bus/schema.InstrumentState`。
    - `on_deployment(ev)`：高阶动作默认忽略（本版本导丝 / 导管不实现，Req 20.6 预留位）。
    """

    def __init__(self, spec: InstrumentSpec) -> None:
        res = spec.validate()
        if res.is_err:
            # 构造前应先经 registry.create_instrument 校验；到此即为编程错误。
            raise ValueError("非法 InstrumentSpec：{0}".format(res.error))
        self._spec = spec
        self._insertion_mm = 0.0
        self._rotation_rad = 0.0
        self._nodes_mm = None  # type: Optional[Tuple[float, ...]]
        self._built = False

    # --- 只读属性 ---------------------------------------------------------

    @property
    def spec(self) -> InstrumentSpec:
        return self._spec

    @property
    def instrument_id(self) -> str:
        return self._spec.instrument_id

    @property
    def instrument_type(self) -> str:
        return self._spec.instrument_type

    @property
    def attached_parent(self) -> Optional[str]:
        return self._spec.attached_parent

    @property
    def insertion_mm(self) -> float:
        """已插入长度（mm），恒落在 `[0, length_mm]`。"""
        return self._insertion_mm

    @property
    def rotation_rad(self) -> float:
        """近端累计旋转量（rad）。"""
        return self._rotation_rad

    @property
    def is_built(self) -> bool:
        return self._built

    @property
    def nodes_mm(self) -> Tuple[float, ...]:
        """节点坐标扁平序列 `[x0,y0,z0,x1,...]`（mm）。

        物理后端尚未写入时给出解析占位形状：自 `initial_pose` 起沿其前向轴等分的直线段。
        """
        if self._nodes_mm is not None:
            return self._nodes_mm
        return self.default_nodes_mm()

    # --- 生命周期 ---------------------------------------------------------

    @abstractmethod
    def build(self, scene: SceneHandle) -> None:
        """在场景中装配本器械（由具体子类实现）。"""

    def drive(self, dz_mm: float, dtheta_rad: float) -> None:
        """共享的边界条件驱动接口：推进增量（mm）与旋转增量（rad）。"""
        dz = units.assert_finite(dz_mm, "dz_mm")
        dtheta = units.assert_finite(dtheta_rad, "dtheta_rad")
        limit = float(self._spec.geometry_spec.length_mm)
        self._insertion_mm = min(max(self._insertion_mm + dz, 0.0), limit)
        self._rotation_rad = self._rotation_rad + dtheta

    def publish_state(self) -> InstrumentState:
        """共享的状态发布格式（Req 3.5、20.2）。"""
        coords = self.nodes_mm
        node_count = len(coords) // 3
        return InstrumentState(
            instrument_id=self.instrument_id,
            instrument_type=self.instrument_type,
            nodes_mm=coords,
            tip_index=max(node_count - 1, 0),
            insertion_mm=self._insertion_mm,
        )

    def on_deployment(self, ev: DeploymentEvent) -> None:
        """高阶器械动作（release / expand / retract / detach）默认忽略（Req 20.6）。"""
        return None

    # --- 供后端 / 子类使用 -------------------------------------------------

    def set_nodes_mm(self, coords: Sequence[float]) -> None:
        """由物理后端在每个 tick 写入最新节点坐标（mm）。"""
        values = tuple(units.assert_finite(c, "nodes_mm[{0}]".format(i))
                       for i, c in enumerate(coords))
        if not values or len(values) % 3 != 0:
            raise units.UnitSystemError(
                "nodes_mm 必须非空且长度为 3 的倍数，实际为 {0}".format(len(values))
            )
        self._nodes_mm = values

    def mark_built(self) -> None:
        """`build` 完成后由子类调用，供场景构建与测试断言使用。"""
        self._built = True

    def default_nodes_mm(self) -> Tuple[float, ...]:
        """解析占位形状：自初始位置沿前向轴按已插入长度等分的直线（mm）。"""
        geometry = self._spec.geometry_spec
        pose = self._spec.initial_pose
        origin = pose.position_mm
        axis = pose.forward_axis()
        count = geometry.node_count
        span = self._insertion_mm
        step = span / float(geometry.num_edges)
        coords = []
        for i in range(count):
            offset = step * i
            coords.extend(
                (
                    origin[0] + axis[0] * offset,
                    origin[1] + axis[1] * offset,
                    origin[2] + axis[2] * offset,
                )
            )
        return tuple(coords)

    def __repr__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "<{0} id={1} type={2} insertion={3:.3f}mm>".format(
            type(self).__name__, self.instrument_id, self.instrument_type, self._insertion_mm
        )


# --- 小工具 -----------------------------------------------------------------

def rotate_vector_by_quat(
    quat: Sequence[float], vector: Sequence[float]
) -> Tuple[float, float, float]:
    """用四元数 (x, y, z, w) 旋转三维向量：v' = v + 2·q_v×(q_v×v + w·v)。"""
    qx, qy, qz, qw = (float(c) for c in quat)
    vx, vy, vz = (float(c) for c in vector)
    tx = qy * vz - qz * vy + qw * vx
    ty = qz * vx - qx * vz + qw * vy
    tz = qx * vy - qy * vx + qw * vz
    rx = vx + 2.0 * (qy * tz - qz * ty)
    ry = vy + 2.0 * (qz * tx - qx * tz)
    rz = vz + 2.0 * (qx * ty - qy * tx)
    return (rx, ry, rz)


def _as_tuple(values: Iterable[float]) -> Tuple[float, ...]:
    if isinstance(values, (str, bytes)) or values is None:
        return tuple()
    try:
        return tuple(values)
    except TypeError:
        return tuple()


def _error_from_unit_error(exc: units.UnitSystemError, path: str) -> InstrumentSpecError:
    """把单位制断言的异常转成 `Err` 载荷：消息首个词即字段名（Req 20.4）。"""
    message = str(exc)
    field_name = message.split(" ", 1)[0] if message else path
    if not field_name.startswith(path):
        field_name = path
    return InstrumentSpecError(field=field_name, message=message)
