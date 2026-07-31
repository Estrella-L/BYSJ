"""物理后端抽象 `ISimulationBackend` 与一次 tick 的结果对象（design.md「第 2 层：
Simulation_Core」，Req 3.3、3.5、17.4、17.5）。

本模块只声明**契约**，不含任何求解实现，也**不 import Sofa / zmq**：`SofaBackend`
（SofaPython3 场景图）与 `KinematicStubBackend`（沿 Centerline 的解析推进）各自实现同一组
方法，调度层（TickScheduler）、接触收集（ContactCollector）、治理（PerformanceGovernor）与
Session 层都只依赖这里的类型。因此总线、任务、指标、UI 的端到端脚本可以在没有 SOFA 的
CI 环境里跑（Req 17.4、17.5）。

`ISimulationBackend` 是**结构化 Protocol**（`typing.Protocol`）而不是抽象基类：后端不必继承
任何东西，只要方法签名对得上即可替换（design.md「物理后端」）。`runtime_checkable` 只校验
方法存在性，够用于「是否像一个后端」的粗判。

与 design.md 草图的三处签名偏差（Error Handling 原则 2：可预期失败用 `Result` 而不是异常）：

| 方法 | 草图 | 本模块 | 原因 |
|---|---|---|---|
| `load_scene` | `-> None` | `-> Result[SceneAssembly, Any]` | 缺 Centerline、器械同轴关系成环、型号非法都是**可预期**的加载失败，须让调用方在类型层面处理 |
| `apply_boundary` | `-> None` | `-> Result[None, BackendError]` | `InsertionEvent.device_id` 指向不存在的器械是可预期的输入错误，静默忽略会掩盖问题 |
| `restore` | `-> None` | `-> Result[None, BackendError]` | 快照 blob 可能损坏或与当前场景不匹配（Req 5.5 的恢复路径） |

`step` / `snapshot` / `set_resolution` 与草图一致：它们的失败只可能来自编程错误（未加载场景、
非法步长、越界降级等级），按原则 2 直接抛异常。

单位一律沿用 `sim/core/units.py` 的 mm–N–s 一致单位制。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Protocol, Sequence, Tuple, runtime_checkable

from sim.bus.schema import (
    MAX_DEGRADE_LEVEL,
    InstrumentState,
    InstrumentStateFrame,
    WallContactBatch,
    WallContactEvent,
)
from sim.core import units
from sim.core.instruments.base import InstrumentSpec
from sim.core.result import Err, Ok, Result

__all__ = [
    "ERR_BACKEND_STATE_INVALID",
    "BackendError",
    "DegradationLevel",
    "LEVEL_BASELINE",
    "LEVEL_FEWER_NODES",
    "LEVEL_LOOSER_COLLISION",
    "LEVEL_FLOOR",
    "DEGRADATION_LEVELS",
    "NODE_SCALE_BY_LEVEL",
    "TARGET_HZ_BY_LEVEL",
    "CONTACT_TOLERANCE_SCALE_BY_LEVEL",
    "SOLVER_OVERLOAD_CONSTRAINTS",
    "assert_degradation_level",
    "node_scale_for",
    "scaled_num_edges",
    "target_dt_s_for",
    "contact_tolerance_scale_for",
    "PhysicsConfig",
    "SolverStats",
    "TickResult",
    "ISimulationBackend",
]


#: 后端内部状态错误（未知 instrument_id、快照 blob 损坏）。不面向客户端广播，
#: 故不进入 design.md 的运行时错误目录；与 `assets.ERR_ASSET_IO_FAILED` 同类处理。
ERR_BACKEND_STATE_INVALID = "backend_state_invalid"


@dataclass(frozen=True)
class BackendError(object):
    """后端可预期失败的错误对象；`field` 指向出问题的字段或标识。"""

    reason: str
    detail: str = ""
    field_name: str = ""
    code: str = ERR_BACKEND_STATE_INVALID

    @property
    def message(self) -> str:
        return "物理后端状态非法：{0}".format(self.detail or self.reason)

    def as_context(self) -> Dict[str, Any]:
        return {"reason": self.reason, "detail": self.detail, "field": self.field_name}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}".format(self.code, self.message)


# --- 降级阶梯（design.md「降级阶梯（性能）」，Req 14.8） ----------------------

#: 降级等级就是 L0–L3 这四个整数（消息层以 `degrade_level` 整数承载）。
DegradationLevel = int

LEVEL_BASELINE = 0          # 出厂默认
LEVEL_FEWER_NODES = 1       # 节点数 0.75×
LEVEL_LOOSER_COLLISION = 2  # 放宽碰撞检测精度
LEVEL_FLOOR = 3             # 节点数 0.5× 且目标频率降到 30 Hz（触底）

DEGRADATION_LEVELS = tuple(range(MAX_DEGRADE_LEVEL + 1))  # (0, 1, 2, 3)

#: 各等级的 Instrument 节点数缩放因子。
NODE_SCALE_BY_LEVEL = (1.0, 0.75, 0.75, 0.5)

#: 各等级的目标物理频率（Hz）：仅 L3 下调到 30 Hz。
TARGET_HZ_BY_LEVEL = (60.0, 60.0, 60.0, 30.0)

#: 各等级的碰撞容差缩放（L2 起「增大 alarm/contact distance」）。
CONTACT_TOLERANCE_SCALE_BY_LEVEL = (1.0, 1.0, 2.0, 2.0)

#: Req 4.5：单 tick 激活约束数超过该阈值即记 `solver_overload` 并继续运行。
SOLVER_OVERLOAD_CONSTRAINTS = 32


def assert_degradation_level(level: Any, name: str = "level") -> int:
    """降级等级必须是 0–3 的整数；越界即编程错误（治理层负责单调升级）。"""
    if isinstance(level, bool) or not isinstance(level, int):
        raise ValueError("{0} 必须是整数降级等级，实际为 {1!r}".format(name, level))
    if level not in DEGRADATION_LEVELS:
        raise ValueError(
            "{0} 必须落在 {1} 内，实际为 {2}".format(name, list(DEGRADATION_LEVELS), level)
        )
    return int(level)


def node_scale_for(level: DegradationLevel) -> float:
    """该等级下的 Instrument 节点数缩放因子。"""
    return NODE_SCALE_BY_LEVEL[assert_degradation_level(level)]


def scaled_num_edges(num_edges: int, level: DegradationLevel) -> int:
    """按降级等级缩放梁单元数，至少保留 1 个单元（即 2 个节点）。"""
    if isinstance(num_edges, bool) or not isinstance(num_edges, int) or num_edges < 1:
        raise ValueError("num_edges 必须是 >= 1 的整数，实际为 {0!r}".format(num_edges))
    scaled = int(round(num_edges * node_scale_for(level)))
    return max(scaled, 1)


def target_dt_s_for(
    level: DegradationLevel, base_dt_s: float = units.DEFAULT_TARGET_DT_S
) -> float:
    """该等级下的目标步长（s）：以 L0 的配置步长为基准，按目标频率之比放大。"""
    base = units.assert_finite(base_dt_s, "base_dt_s")
    if base <= 0.0:
        raise units.UnitSystemError("base_dt_s 必须为正（s），实际为 {0}".format(base))
    index = assert_degradation_level(level)
    return base * (TARGET_HZ_BY_LEVEL[LEVEL_BASELINE] / TARGET_HZ_BY_LEVEL[index])


def contact_tolerance_scale_for(level: DegradationLevel) -> float:
    """该等级下的碰撞容差缩放因子（L2 起放宽）。"""
    return CONTACT_TOLERANCE_SCALE_BY_LEVEL[assert_degradation_level(level)]


# --- 物理配置 ---------------------------------------------------------------

@dataclass(frozen=True)
class PhysicsConfig(object):
    """后端共享的物理参数（`config/simulator.yaml` 的 `physics` 段，Req 5.1、4.5）。

    字段全部是一致单位制下的量：步长 s、长度 mm、力 N、刚度 N/mm。两种后端解释这些参数
    的方式不同（SOFA 交给求解器，Stub 用于解析接触合成），但取值域与含义一致。
    """

    target_dt_s: float = units.DEFAULT_TARGET_DT_S
    geometric_tolerance_mm: float = units.GEOMETRIC_TOLERANCE_MM
    #: 接触阈值相对局部血管半径的比例：尖端到壁距离 < factor × 半径 即判定接触。
    contact_clearance_factor: float = 0.25
    #: 合成接触力的线性刚度（N/mm）。
    contact_stiffness_n_per_mm: float = 0.5
    #: 单次接触力上限（N），避免退化几何下的数值爆炸。
    max_contact_force_n: float = 5.0
    #: 曲率引起的偏心增益（mm）：弯曲处器械贴外壁的程度，恒被局部余隙夹紧。
    eccentricity_gain_mm: float = 1.0
    #: Req 4.5 的激活约束告警阈值。
    max_active_constraints: int = SOLVER_OVERLOAD_CONSTRAINTS
    #: Req 5.4 的发散判定速度（mm/s）。
    divergence_speed_mm_s: float = units.DIVERGENCE_SPEED_MM_S

    def validate(self) -> Result[None, BackendError]:
        """取值域校验；非法配置以 `Err` 返回（配置是可预期的人工输入）。"""
        positive = (
            ("target_dt_s", self.target_dt_s),
            ("contact_stiffness_n_per_mm", self.contact_stiffness_n_per_mm),
            ("max_contact_force_n", self.max_contact_force_n),
            ("divergence_speed_mm_s", self.divergence_speed_mm_s),
        )
        non_negative = (
            ("geometric_tolerance_mm", self.geometric_tolerance_mm),
            ("contact_clearance_factor", self.contact_clearance_factor),
            ("eccentricity_gain_mm", self.eccentricity_gain_mm),
        )
        for name, value in positive:
            try:
                numeric = units.assert_finite(value, name)
            except units.UnitSystemError as exc:
                return Err(BackendError(reason="invalid_value", detail=str(exc), field_name=name))
            if numeric <= 0.0:
                return Err(
                    BackendError(
                        reason="invalid_value",
                        detail="{0} 必须为正，实际为 {1}".format(name, numeric),
                        field_name=name,
                    )
                )
        for name, value in non_negative:
            try:
                numeric = units.assert_finite(value, name)
            except units.UnitSystemError as exc:
                return Err(BackendError(reason="invalid_value", detail=str(exc), field_name=name))
            if numeric < 0.0:
                return Err(
                    BackendError(
                        reason="invalid_value",
                        detail="{0} 必须非负，实际为 {1}".format(name, numeric),
                        field_name=name,
                    )
                )
        if (
            isinstance(self.max_active_constraints, bool)
            or not isinstance(self.max_active_constraints, int)
            or self.max_active_constraints < 1
        ):
            return Err(
                BackendError(
                    reason="invalid_value",
                    detail="max_active_constraints 必须是 >= 1 的整数，实际为 {0!r}".format(
                        self.max_active_constraints
                    ),
                    field_name="max_active_constraints",
                )
            )
        return Ok(None)

    @classmethod
    def from_mapping(
        cls, section: Optional[Mapping[str, Any]]
    ) -> Result["PhysicsConfig", BackendError]:
        """从配置文件的 `physics` 段构造；未出现的键取默认值。"""
        data = dict(section or {})
        defaults = cls()
        kwargs = {}  # type: Dict[str, Any]
        for name in (
            "target_dt_s",
            "geometric_tolerance_mm",
            "contact_clearance_factor",
            "contact_stiffness_n_per_mm",
            "max_contact_force_n",
            "eccentricity_gain_mm",
            "divergence_speed_mm_s",
        ):
            raw = data.get(name, getattr(defaults, name))
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                return Err(
                    BackendError(
                        reason="invalid_type",
                        detail="{0} 必须是实数，实际为 {1!r}".format(name, raw),
                        field_name=name,
                    )
                )
            kwargs[name] = float(raw)
        raw_limit = data.get("max_active_constraints", defaults.max_active_constraints)
        if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
            return Err(
                BackendError(
                    reason="invalid_type",
                    detail="max_active_constraints 必须是整数，实际为 {0!r}".format(raw_limit),
                    field_name="max_active_constraints",
                )
            )
        kwargs["max_active_constraints"] = int(raw_limit)
        cfg = cls(**kwargs)
        res = cfg.validate()
        if res.is_err:
            return Err(res.error)
        return Ok(cfg)


# --- 一次 tick 的结果 --------------------------------------------------------

@dataclass(frozen=True)
class SolverStats(object):
    """求解统计：约束规模 + 计时（ContactCollector 8.3、TickScheduler 8.6、
    PerformanceGovernor 8.8 都读这里）。"""

    active_constraint_count: int = 0
    solver_iterations: int = 0
    #: 约束求解本身的耗时（s）。
    solve_time_s: float = 0.0
    #: 整个 `step()` 的墙钟耗时（s），供 tick_overrun 判定（Req 5.2）。
    step_time_s: float = 0.0
    #: Req 4.5 的告警阈值，随 `PhysicsConfig` 传入，便于测试改写。
    constraint_limit: int = SOLVER_OVERLOAD_CONSTRAINTS

    @property
    def overloaded(self) -> bool:
        """激活约束数是否超过阈值（Req 4.5 的 `solver_overload` 条件）。"""
        return int(self.active_constraint_count) > int(self.constraint_limit)

    def as_context(self) -> Dict[str, Any]:
        return {
            "active_constraint_count": int(self.active_constraint_count),
            "solver_iterations": int(self.solver_iterations),
            "solve_time_s": float(self.solve_time_s),
            "step_time_s": float(self.step_time_s),
            "constraint_limit": int(self.constraint_limit),
        }


@dataclass(frozen=True)
class TickResult(object):
    """一个 Physics_Tick 的产出：节点坐标 + 接触 + 求解统计（design.md 的 `step` 注释）。

    直接复用消息层类型（`InstrumentState` / `WallContactEvent`），使「发布」退化为一次
    包装（`frame()` / `contact_batch()`），后端与总线之间不需要第三套结构。

    `rotations_rad` 单列一份是因为 `InstrumentState` 只带插入长度；Property 8 要求校验
    「tick 结束时的插入长度**与旋转量**等于截至该 tick 的事件聚合量」。
    """

    t_sim: float
    dt_s: float
    instruments: Tuple[InstrumentState, ...] = ()
    contacts: Tuple[WallContactEvent, ...] = ()
    stats: SolverStats = field(default_factory=SolverStats)
    rotations_rad: Mapping[str, float] = field(default_factory=dict)
    #: 本 tick 内的最大节点速度（mm/s），供 DivergenceMonitor 判定（Req 5.4）。
    max_node_speed_mm_s: float = 0.0
    #: 本 tick 结束后最深的壁外深度（mm）；无穿透时为 0（Property 9 的 ε 判据）。
    max_penetration_mm: float = 0.0
    #: 产出该结果时后端所处的降级等级（节点数变化时客户端不做插值，Req 7.10）。
    degradation_level: DegradationLevel = LEVEL_BASELINE

    def __post_init__(self) -> None:
        object.__setattr__(self, "instruments", tuple(self.instruments))
        object.__setattr__(self, "contacts", tuple(self.contacts))
        object.__setattr__(self, "rotations_rad", dict(self.rotations_rad))

    # --- 查询 ---------------------------------------------------------------

    @property
    def instrument_ids(self) -> Tuple[str, ...]:
        return tuple(s.instrument_id for s in self.instruments)

    def state_for(self, instrument_id: str) -> Optional[InstrumentState]:
        for state in self.instruments:
            if state.instrument_id == instrument_id:
                return state
        return None

    def contacts_for(self, instrument_id: str) -> Tuple[WallContactEvent, ...]:
        return tuple(e for e in self.contacts if e.instrument_id == instrument_id)

    def node_counts(self) -> Dict[str, int]:
        return dict((s.instrument_id, s.node_count) for s in self.instruments)

    def rotation_rad(self, instrument_id: str) -> Optional[float]:
        value = self.rotations_rad.get(instrument_id)
        return None if value is None else float(value)

    @property
    def has_contacts(self) -> bool:
        return bool(self.contacts)

    @property
    def overloaded(self) -> bool:
        """Req 4.5：本 tick 的激活约束数是否越过告警阈值。"""
        return self.stats.overloaded

    def diverged(self, max_speed_mm_s: Optional[float] = None) -> bool:
        """Req 5.4：最大节点速度是否越过发散阈值（默认 5 m/s）。"""
        limit = (
            units.DIVERGENCE_SPEED_MM_S if max_speed_mm_s is None else float(max_speed_mm_s)
        )
        return float(self.max_node_speed_mm_s) > limit

    # --- 发布 ---------------------------------------------------------------

    def frame(self) -> InstrumentStateFrame:
        """打包成 `state.instruments` 的载荷（Req 3.5：每 tick 一帧，含全部器械）。"""
        return InstrumentStateFrame(t_sim=float(self.t_sim), instruments=self.instruments)

    def contact_batch(self) -> WallContactBatch:
        """打包成 `state.contacts` 的载荷（可为空集，Req 4.4）。"""
        return WallContactBatch(contacts=self.contacts)


# --- 后端契约 ---------------------------------------------------------------

@runtime_checkable
class ISimulationBackend(Protocol):
    """物理后端的结构化契约（design.md「第 2 层：Simulation_Core」）。

    实现方无需继承本 Protocol：`SofaBackend` 与 `KinematicStubBackend` 只要方法签名一致
    即可互换（Req 17.4、17.5）。
    """

    def load_scene(
        self,
        model: Any,
        instruments: Sequence[InstrumentSpec],
        cfg: PhysicsConfig,
    ) -> Result[Any, Any]:
        """装载血管资产与器械；失败以 `Err` 返回（成功值为 `SceneAssembly`）。"""

    def apply_boundary(
        self, instrument_id: str, dz_mm: float, dtheta_rad: float
    ) -> Result[None, BackendError]:
        """把近端位移与旋转量登记为边界条件，在**下一个** `step` 内生效（Req 3.3）。"""

    def step(self, dt_s: float) -> TickResult:
        """推进一个 Physics_Tick，返回节点坐标 + 接触 + 求解统计。"""

    def snapshot(self) -> bytes:
        """导出可恢复的状态 blob（Req 5.5 的 1 Hz 自动快照）。"""

    def restore(self, blob: bytes) -> Result[None, BackendError]:
        """从快照 blob 恢复；blob 损坏或与当前场景不匹配时返回 `Err`。"""

    def set_resolution(self, level: DegradationLevel) -> None:
        """应用降级等级（改变器械节点数 / 碰撞精度 / 目标步长，Req 14.8）。"""
