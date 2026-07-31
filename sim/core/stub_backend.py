"""`KinematicStubBackend`：不依赖 SOFA 的运动学后端（design.md「第 2 层」，Req 17.4、17.5）。

它把器械**沿 Centerline 按插入长度解析推进**，并用「尖端到血管壁距离 < 阈值」合成
`WallContactEvent`，因此 Message_Bus、任务调度、指标与 UI 的端到端脚本可以在没有 SOFA 的
CI 环境里跑（Req 17.5），涉及物理的属性（Property 8/9/10）也能在 100 次迭代内跑完。

**它不是求解器**：没有梁力学、没有摩擦、没有约束求解。它只保证一组可被属性测试依赖的
运动学不变量：

1. 插入长度与旋转量恒等于截至当前 tick 的边界条件聚合量（Req 3.3、Property 8）；
2. 每个 tick 恰好产出一份包含全部器械的状态（Req 3.5）；
3. 节点恒位于血管壁**之内**——偏心量被「局部半径 − 器械半径 − 几何容差」夹紧
   （Property 9 的无穿透判据）；退化几何（血管比器械还细）无法用运动学修正，此时
   `TickResult.max_penetration_mm > 0` 显式暴露事实，而不是悄悄伪装成无穿透；
4. `snapshot`/`restore` 是精确往返：节点坐标是 (插入长度, 旋转量, 降级等级) 的纯函数，
   快照只需记这三样（Req 5.5、Property 10）。

运动学模型（每个 tick 重算，无历史依赖，故完全确定性）：

- 节点 i 落在弧长 `min(insertion × i / num_edges, 中心线总长)` 处，节点 0 为入口、
  末节点为尖端；
- 弯曲处器械贴外壁：偏心方向取曲率向量的反向（指向弯道外侧），大小为
  `eccentricity_gain_mm × 曲率代理量`，并被局部余隙夹紧；
- 近端旋转量把偏心方向绕切线旋转（Rodrigues），于是旋转在节点坐标上可观测，
  却不改变到壁距离——接触集合与旋转无关，符合「运动学 stub 不模拟摩擦」的定位；
- 到壁距离 `clearance = 局部半径 − 器械外半径 − 偏心量`，当它小于**由半径导出的阈值**
  `contact_clearance_factor × 局部半径` 时合成一条接触，力为线性弹簧
  `contact_stiffness_n_per_mm × (阈值 − clearance)` 并按 `max_contact_force_n` 截断。

**Centerline 模型的选择**：仓库里有两份同名模型——`sim.preprocess.centerline.Centerline`
（预处理产物，`load_model_assets` 回读出来的就是它）与 `sim.assessment.metrics.Centerline`
（指标层的只读视图）。本后端以**前者**为输入口径，因为血管资产的加载链
（`load_model_assets` → `LoadedAsset.centerline`）直接给出它，无需任何转换；同时为了不让
第 2 层依赖第 1 层，这里只做**结构化访问**（`points_mm` / `radii_mm` / `arc_length_mm` /
`available`），因此两份模型都能直接喂进来。

本模块**不 import Sofa，也不 import zmq**。
"""

from __future__ import annotations

import bisect
import json
import math
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from sim.bus.schema import InstrumentState, WallContactEvent
from sim.core import units
from sim.core.backend import (
    LEVEL_BASELINE,
    BackendError,
    DegradationLevel,
    PhysicsConfig,
    SolverStats,
    TickResult,
    assert_degradation_level,
    contact_tolerance_scale_for,
    scaled_num_edges,
    target_dt_s_for,
)
from sim.core.instruments.base import Instrument, InstrumentSpec, SceneHandle
from sim.core.result import Err, Ok, Result
from sim.core.scene_builder import SceneAssembly, build_scene

__all__ = [
    "SNAPSHOT_SCHEMA_VERSION",
    "FALLBACK_RADIUS_MM",
    "StubSceneNode",
    "StubSceneHandle",
    "CenterlineSampler",
    "NodeSample",
    "KinematicStubBackend",
]

Vec3 = Tuple[float, float, float]

#: 快照 blob 的格式版本；不匹配即拒绝恢复。
SNAPSHOT_SCHEMA_VERSION = 1

#: 中心线没有半径数组时使用的兜底血管半径（mm）。预处理产物一般都带
#: `MaximumInscribedSphereRadius`（Req 2.1），这里只为「半径缺失」这一降级情形兜底。
FALLBACK_RADIUS_MM = 2.0

_EPS = 1e-12


# --- 场景句柄 ---------------------------------------------------------------

@dataclass(frozen=True)
class StubSceneNode(object):
    """Stub 后端的「场景节点」：只记标识与离散规模，没有任何求解组件。"""

    instrument_id: str
    instrument_type: str
    num_edges: int
    order: int

    @property
    def node_count(self) -> int:
        return int(self.num_edges) + 1


class StubSceneHandle(SceneHandle):
    """`Instrument.build` 拿到的句柄：登记器械并返回 `StubSceneNode`。"""

    def __init__(self) -> None:
        self.nodes = {}  # type: Dict[str, StubSceneNode]
        self.order = []  # type: List[str]

    def add_instrument(self, spec: InstrumentSpec) -> StubSceneNode:
        node = StubSceneNode(
            instrument_id=spec.instrument_id,
            instrument_type=spec.instrument_type,
            num_edges=int(spec.geometry_spec.num_edges),
            order=len(self.order),
        )
        self.nodes[spec.instrument_id] = node
        self.order.append(spec.instrument_id)
        return node


# --- 中心线采样 -------------------------------------------------------------

@dataclass(frozen=True)
class CenterlineSampler(object):
    """按弧长对中心线做线性插值采样（位置 / 半径 / 切线）。

    构造后即不可变，`sample` 是纯函数：同一弧长永远给出同一结果，这是 stub 后端
    「确定性」的来源。
    """

    points_mm: Tuple[Vec3, ...]
    radii_mm: Tuple[float, ...]
    arc_length_mm: Tuple[float, ...]

    @classmethod
    def from_centerline(cls, source: Any) -> Result["CenterlineSampler", BackendError]:
        """从 `Centerline`（预处理或指标层任一版本）结构化地取出三组数组。"""
        if source is None:
            return Err(
                BackendError(
                    reason="centerline_missing",
                    detail="血管资产没有可用的 Centerline，运动学 stub 无法推进",
                    field_name="model.centerline",
                )
            )
        if getattr(source, "available", True) is False:
            return Err(
                BackendError(
                    reason="centerline_unavailable",
                    detail="Centerline 被标记为不可用（centerline_available: false）",
                    field_name="model.centerline",
                )
            )
        raw_points = getattr(source, "points_mm", ())
        points = []  # type: List[Vec3]
        for i, item in enumerate(raw_points):
            comps = tuple(float(c) for c in item)
            if len(comps) != 3 or any(not math.isfinite(c) for c in comps):
                return Err(
                    BackendError(
                        reason="centerline_invalid",
                        detail="采样点 {0} 必须是 3 个有限分量，实际为 {1!r}".format(i, item),
                        field_name="model.centerline.points_mm",
                    )
                )
            points.append((comps[0], comps[1], comps[2]))
        if len(points) < 2:
            return Err(
                BackendError(
                    reason="centerline_too_short",
                    detail="中心线至少需要 2 个采样点，实际为 {0} 个".format(len(points)),
                    field_name="model.centerline.points_mm",
                )
            )
        radii = tuple(float(r) for r in getattr(source, "radii_mm", ()) or ())
        if radii and len(radii) != len(points):
            return Err(
                BackendError(
                    reason="centerline_invalid",
                    detail="radii_mm 与 points_mm 数量不一致：{0} vs {1}".format(
                        len(radii), len(points)
                    ),
                    field_name="model.centerline.radii_mm",
                )
            )
        if any((not math.isfinite(r)) or r < 0.0 for r in radii):
            return Err(
                BackendError(
                    reason="centerline_invalid",
                    detail="radii_mm 含负值或非有限数值",
                    field_name="model.centerline.radii_mm",
                )
            )
        arcs = tuple(float(s) for s in getattr(source, "arc_length_mm", ()) or ())
        if len(arcs) != len(points):
            arcs = _cumulative_arc_length(points)
        return Ok(
            cls(points_mm=tuple(points), radii_mm=radii, arc_length_mm=tuple(arcs))
        )

    # --- 查询 ---------------------------------------------------------------

    @property
    def sample_count(self) -> int:
        return len(self.points_mm)

    @property
    def total_length_mm(self) -> float:
        return float(self.arc_length_mm[-1]) if self.arc_length_mm else 0.0

    @property
    def mean_spacing_mm(self) -> float:
        """相邻采样点的平均间距（mm），作为曲率探测步长。"""
        segments = max(self.sample_count - 1, 1)
        spacing = self.total_length_mm / float(segments)
        return spacing if spacing > _EPS else 1.0

    def radius_at_index(self, index: int) -> float:
        if not self.radii_mm:
            return FALLBACK_RADIUS_MM
        return float(self.radii_mm[index])

    def sample(self, arc_mm: float) -> Tuple[Vec3, float, Vec3]:
        """给定弧长（自动夹紧到 `[0, 总长]`），返回 (位置, 局部半径, 单位切线)。"""
        total = self.total_length_mm
        s = min(max(float(arc_mm), 0.0), total)
        arcs = self.arc_length_mm
        index = bisect.bisect_right(arcs, s) - 1
        index = min(max(index, 0), self.sample_count - 2)
        span = arcs[index + 1] - arcs[index]
        u = 0.0 if span <= _EPS else (s - arcs[index]) / span
        a = self.points_mm[index]
        b = self.points_mm[index + 1]
        position = (
            a[0] + (b[0] - a[0]) * u,
            a[1] + (b[1] - a[1]) * u,
            a[2] + (b[2] - a[2]) * u,
        )
        radius = self.radius_at_index(index) + (
            self.radius_at_index(index + 1) - self.radius_at_index(index)
        ) * u
        tangent = self._tangent_at_index(index)
        return (position, float(radius), tangent)

    def _tangent_at_index(self, index: int) -> Vec3:
        """段 `index` 的单位切线；退化段（重复点）向后寻找下一段非零方向。"""
        count = self.sample_count
        for i in range(index, count - 1):
            direction = _sub(self.points_mm[i + 1], self.points_mm[i])
            if _norm(direction) > _EPS:
                return _normalize(direction)
        for i in range(index, 0, -1):
            direction = _sub(self.points_mm[i], self.points_mm[i - 1])
            if _norm(direction) > _EPS:
                return _normalize(direction)
        return (0.0, 0.0, 1.0)


@dataclass(frozen=True)
class NodeSample(object):
    """一个器械节点的运动学解算结果（位置 + 到壁几何量）。"""

    index: int
    arc_mm: float
    position_mm: Vec3
    #: 由中心线指向弯道外侧、并按近端旋转量绕切线旋转后的单位径向量。
    radial: Vec3
    vessel_radius_mm: float
    eccentricity_mm: float
    #: 到血管壁的距离（mm）；负值表示壁外（退化几何，血管比器械还细）。
    clearance_mm: float
    #: 由局部半径导出的接触阈值（mm）。
    contact_threshold_mm: float

    @property
    def in_contact(self) -> bool:
        return self.clearance_mm < self.contact_threshold_mm

    @property
    def penetration_mm(self) -> float:
        return max(-self.clearance_mm, 0.0)

    def wall_point_mm(self) -> Vec3:
        """壁上的接触点：自节点沿径向外推 `max(clearance, 0)`。"""
        return _add(self.position_mm, _scale(self.radial, max(self.clearance_mm, 0.0)))

    def inward_normal(self) -> Vec3:
        """接触法向：自壁指向管腔内（单位向量，Req 4.3）。"""
        return _scale(self.radial, -1.0)


# --- 后端 -------------------------------------------------------------------

class KinematicStubBackend(object):
    """`ISimulationBackend` 的运动学实现（结构化满足协议，无需继承）。"""

    def __init__(self) -> None:
        self._cfg = PhysicsConfig()
        self._sampler = None  # type: Optional[CenterlineSampler]
        self._scene = None  # type: Optional[StubSceneHandle]
        self._assembly = None  # type: Optional[SceneAssembly]
        self._level = LEVEL_BASELINE  # type: DegradationLevel
        self._t_sim = 0.0
        self._pending = {}  # type: Dict[str, Tuple[float, float]]
        self._prev_coords = {}  # type: Dict[str, Tuple[float, ...]]
        self._base_edges = {}  # type: Dict[str, int]

    # --- 只读属性 ---------------------------------------------------------

    @property
    def config(self) -> PhysicsConfig:
        return self._cfg

    @property
    def is_loaded(self) -> bool:
        return self._assembly is not None and self._sampler is not None

    @property
    def assembly(self) -> Optional[SceneAssembly]:
        return self._assembly

    @property
    def scene(self) -> Optional[StubSceneHandle]:
        return self._scene

    @property
    def centerline(self) -> Optional[CenterlineSampler]:
        return self._sampler

    @property
    def t_sim(self) -> float:
        return self._t_sim

    @property
    def degradation_level(self) -> DegradationLevel:
        return self._level

    @property
    def target_dt_s(self) -> float:
        """当前降级等级下的目标步长（L3 为 30 Hz，Req 14.8）。"""
        return target_dt_s_for(self._level, self._cfg.target_dt_s)

    @property
    def instrument_ids(self) -> Tuple[str, ...]:
        if self._assembly is None:
            return ()
        return tuple(self._assembly.build_order)

    def num_edges_for(self, instrument_id: str) -> int:
        """当前降级等级下该器械的梁单元数。"""
        base = self._base_edges.get(instrument_id)
        if base is None:
            raise KeyError("未知 instrument_id：{0}".format(instrument_id))
        return scaled_num_edges(base, self._level)

    def node_count_for(self, instrument_id: str) -> int:
        return self.num_edges_for(instrument_id) + 1

    def insertion_mm(self, instrument_id: str) -> float:
        return self._instrument(instrument_id).insertion_mm

    def rotation_rad(self, instrument_id: str) -> float:
        return self._instrument(instrument_id).rotation_rad

    def pending_boundary(self, instrument_id: str) -> Tuple[float, float]:
        """尚未在 `step` 中生效的边界条件聚合量（Req 3.3 的「下一个 tick」）。"""
        return self._pending.get(instrument_id, (0.0, 0.0))

    # --- ISimulationBackend ----------------------------------------------

    def load_scene(
        self,
        model: Any,
        instruments: Sequence[InstrumentSpec],
        cfg: Optional[PhysicsConfig] = None,
    ) -> Result[SceneAssembly, Any]:
        """装载血管资产与器械；任一环节失败即拒绝整个场景（不留半成品状态）。

        `model` 可以是 `LoadedAsset`（取 `.centerline`）或 `Centerline` 本身。
        """
        physics = PhysicsConfig() if cfg is None else cfg
        checked = physics.validate()
        if checked.is_err:
            return Err(checked.error)

        sampler = CenterlineSampler.from_centerline(_resolve_centerline(model))
        if sampler.is_err:
            return Err(sampler.error)

        specs = list(instruments)
        if not specs:
            return Err(
                BackendError(
                    reason="no_instruments",
                    detail="场景至少需要一根器械",
                    field_name="instruments",
                )
            )

        scene = StubSceneHandle()
        built = build_scene(specs, scene)
        if built.is_err:
            return Err(built.error)

        self._cfg = physics
        self._sampler = sampler.value
        self._scene = scene
        self._assembly = built.value
        self._level = LEVEL_BASELINE
        self._t_sim = 0.0
        self._pending = {}
        self._prev_coords = {}
        self._base_edges = dict(
            (spec.instrument_id, int(spec.geometry_spec.num_edges)) for spec in specs
        )
        self._refresh_nodes()
        return Ok(built.value)

    def apply_boundary(
        self, instrument_id: str, dz_mm: float, dtheta_rad: float
    ) -> Result[None, BackendError]:
        """登记近端位移与旋转量；在**下一个** `step` 内作为边界条件生效（Req 3.3）。"""
        if not self.is_loaded:
            return Err(
                BackendError(
                    reason="scene_not_loaded",
                    detail="尚未 load_scene，无法施加边界条件",
                    field_name="instrument_id",
                )
            )
        if instrument_id not in self._base_edges:
            return Err(
                BackendError(
                    reason="unknown_instrument",
                    detail="场景中没有 instrument_id {0!r}，已装载的器械为 {1}".format(
                        instrument_id, list(self.instrument_ids)
                    ),
                    field_name="instrument_id",
                )
            )
        try:
            dz = units.assert_finite(dz_mm, "dz_mm")
            dtheta = units.assert_finite(dtheta_rad, "dtheta_rad")
        except units.UnitSystemError as exc:
            return Err(
                BackendError(reason="invalid_value", detail=str(exc), field_name="dz_mm")
            )
        pending_dz, pending_dtheta = self._pending.get(instrument_id, (0.0, 0.0))
        self._pending[instrument_id] = (pending_dz + dz, pending_dtheta + dtheta)
        return Ok(None)

    def step(self, dt_s: float) -> TickResult:
        """推进一个 Physics_Tick：应用边界条件 → 重算节点 → 合成接触 → 统计。"""
        if not self.is_loaded:
            raise RuntimeError("尚未 load_scene，无法 step")
        dt = units.assert_finite(dt_s, "dt_s")
        if dt <= 0.0:
            raise units.UnitSystemError("dt_s 必须为正（s），实际为 {0}".format(dt))

        started = time.perf_counter()
        for instrument_id, (dz, dtheta) in list(self._pending.items()):
            self._instrument(instrument_id).drive(dz, dtheta)
        self._pending = {}

        solve_started = time.perf_counter()
        self._t_sim = self._t_sim + dt
        states = []  # type: List[InstrumentState]
        contacts = []  # type: List[WallContactEvent]
        rotations = {}  # type: Dict[str, float]
        max_speed = 0.0
        max_penetration = 0.0

        for instrument_id in self.instrument_ids:
            instrument = self._instrument(instrument_id)
            coords, samples = self._solve_instrument(instrument)
            max_speed = max(max_speed, self._node_speed(instrument_id, coords, dt))
            instrument.set_nodes_mm(coords)
            self._prev_coords[instrument_id] = coords
            states.append(instrument.publish_state())
            rotations[instrument_id] = instrument.rotation_rad
            # 节点 0 位于入口（弧长 0）、尚未进入血管；未插入时全部节点堆在入口——
            # 两种情形都不合成接触，但穿透深度照常统计（Property 9 覆盖全部节点）。
            advanced = instrument.insertion_mm > 0.0
            for sample in samples:
                max_penetration = max(max_penetration, sample.penetration_mm)
                if advanced and sample.index > 0 and sample.in_contact:
                    contacts.append(self._contact_event(instrument_id, sample))

        solve_time = time.perf_counter() - solve_started
        stats = SolverStats(
            active_constraint_count=len(contacts),
            solver_iterations=1,
            solve_time_s=solve_time,
            step_time_s=time.perf_counter() - started,
            constraint_limit=int(self._cfg.max_active_constraints),
        )
        return TickResult(
            t_sim=self._t_sim,
            dt_s=dt,
            instruments=tuple(states),
            contacts=tuple(contacts),
            stats=stats,
            rotations_rad=rotations,
            max_node_speed_mm_s=max_speed,
            max_penetration_mm=max_penetration,
            degradation_level=self._level,
        )

    def snapshot(self) -> bytes:
        """导出状态 blob（Req 5.5）。

        节点坐标是 (插入长度, 旋转量, 降级等级) 的纯函数，因此只需记这三样加上 `t_sim`
        与未生效的边界条件，就能精确复现机械状态。
        """
        if not self.is_loaded:
            raise RuntimeError("尚未 load_scene，无法 snapshot")
        payload = {
            "schema": SNAPSHOT_SCHEMA_VERSION,
            "t_sim": float(self._t_sim),
            "level": int(self._level),
            "instruments": [
                {
                    "instrument_id": instrument_id,
                    "insertion_mm": float(self.insertion_mm(instrument_id)),
                    "rotation_rad": float(self.rotation_rad(instrument_id)),
                }
                for instrument_id in self.instrument_ids
            ],
            "pending": [
                {"instrument_id": key, "dz_mm": float(value[0]), "dtheta_rad": float(value[1])}
                for key, value in sorted(self._pending.items())
            ],
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")

    def restore(self, blob: bytes) -> Result[None, BackendError]:
        """从快照 blob 恢复；blob 损坏或与当前场景不匹配时返回 `Err`（Req 5.5）。"""
        if not self.is_loaded:
            return Err(
                BackendError(
                    reason="scene_not_loaded",
                    detail="尚未 load_scene，无法 restore",
                    field_name="blob",
                )
            )
        if not isinstance(blob, (bytes, bytearray)):
            return Err(
                BackendError(
                    reason="blob_invalid",
                    detail="快照必须是 bytes，实际为 {0}".format(type(blob).__name__),
                    field_name="blob",
                )
            )
        try:
            payload = json.loads(bytes(blob).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            return Err(
                BackendError(
                    reason="blob_unparsable",
                    detail="快照内容无法解析：{0}".format(exc),
                    field_name="blob",
                )
            )
        if not isinstance(payload, Mapping):
            return Err(
                BackendError(
                    reason="blob_invalid", detail="快照顶层必须是映射", field_name="blob"
                )
            )
        if payload.get("schema") != SNAPSHOT_SCHEMA_VERSION:
            return Err(
                BackendError(
                    reason="schema_mismatch",
                    detail="快照格式版本不受支持：{0!r}".format(payload.get("schema")),
                    field_name="schema",
                )
            )
        entries = payload.get("instruments")
        if not isinstance(entries, (list, tuple)):
            return Err(
                BackendError(
                    reason="blob_invalid",
                    detail="instruments 必须是数组",
                    field_name="instruments",
                )
            )
        parsed = {}  # type: Dict[str, Tuple[float, float]]
        for item in entries:
            if not isinstance(item, Mapping):
                return Err(
                    BackendError(
                        reason="blob_invalid",
                        detail="instruments 的元素必须是映射",
                        field_name="instruments",
                    )
                )
            instrument_id = item.get("instrument_id")
            if instrument_id not in self._base_edges:
                return Err(
                    BackendError(
                        reason="instrument_mismatch",
                        detail="快照中的 instrument_id {0!r} 不在当前场景内".format(instrument_id),
                        field_name="instrument_id",
                    )
                )
            try:
                insertion = units.assert_length_mm(item.get("insertion_mm"), "insertion_mm")
                rotation = units.assert_finite(item.get("rotation_rad"), "rotation_rad")
            except units.UnitSystemError as exc:
                return Err(
                    BackendError(
                        reason="blob_invalid", detail=str(exc), field_name="instruments"
                    )
                )
            parsed[str(instrument_id)] = (insertion, rotation)
        missing = [i for i in self.instrument_ids if i not in parsed]
        if missing:
            return Err(
                BackendError(
                    reason="instrument_mismatch",
                    detail="快照缺少器械 {0}".format(missing),
                    field_name="instruments",
                )
            )
        try:
            t_sim = units.assert_time_s(payload.get("t_sim"), "t_sim")
            level = assert_degradation_level(payload.get("level"), "level")
        except (units.UnitSystemError, ValueError) as exc:
            return Err(BackendError(reason="blob_invalid", detail=str(exc), field_name="t_sim"))

        pending = {}  # type: Dict[str, Tuple[float, float]]
        for item in payload.get("pending") or ():
            if not isinstance(item, Mapping):
                return Err(
                    BackendError(
                        reason="blob_invalid",
                        detail="pending 的元素必须是映射",
                        field_name="pending",
                    )
                )
            instrument_id = str(item.get("instrument_id"))
            if instrument_id not in self._base_edges:
                return Err(
                    BackendError(
                        reason="instrument_mismatch",
                        detail="pending 中的 instrument_id {0!r} 不在当前场景内".format(
                            instrument_id
                        ),
                        field_name="pending",
                    )
                )
            try:
                dz = units.assert_finite(item.get("dz_mm"), "dz_mm")
                dtheta = units.assert_finite(item.get("dtheta_rad"), "dtheta_rad")
            except units.UnitSystemError as exc:
                return Err(
                    BackendError(reason="blob_invalid", detail=str(exc), field_name="pending")
                )
            pending[instrument_id] = (dz, dtheta)

        for instrument_id, (insertion, rotation) in parsed.items():
            self._set_absolute_state(instrument_id, insertion, rotation)
        self._t_sim = t_sim
        self._level = level
        self._pending = pending
        self._prev_coords = {}  # 恢复不构成运动，下一 tick 不参与速度判定
        self._refresh_nodes()
        return Ok(None)

    def set_resolution(self, level: DegradationLevel) -> None:
        """应用降级等级：改变节点数（L1/L3）与碰撞容差（L2 起），并重算节点坐标。"""
        target = assert_degradation_level(level)
        if target == self._level:
            return
        self._level = target
        self._prev_coords = {}  # 节点数变化后旧坐标不可比，避免伪造速度
        if self.is_loaded:
            self._refresh_nodes()

    # --- 内部：运动学解算 -------------------------------------------------

    def _solve_instrument(
        self, instrument: Instrument
    ) -> Tuple[Tuple[float, ...], Tuple[NodeSample, ...]]:
        """按插入长度沿中心线解析推进，返回扁平坐标与逐节点到壁几何量。"""
        sampler = self._sampler
        if sampler is None:  # pragma: no cover - 调用方已通过 is_loaded 保证
            raise RuntimeError("尚未 load_scene")
        edges = self.num_edges_for(instrument.instrument_id)
        insertion = instrument.insertion_mm
        rotation = instrument.rotation_rad
        instrument_radius = 0.5 * float(instrument.spec.geometry_spec.outer_diameter_mm)
        tolerance = float(self._cfg.geometric_tolerance_mm)
        threshold_scale = contact_tolerance_scale_for(self._level)
        total = sampler.total_length_mm
        # 曲率的平滑尺度取「梁单元长度」与「中心线采样间距」的较大者：真实器械的抗弯刚度
        # 会把折线上的离散拐角摊平到一个单元长度上，若只用采样间距，拐角处的曲率会被
        # 相邻两个采样点「跨过去」而检测不到。
        probe = max(sampler.mean_spacing_mm, insertion / float(edges))

        coords = []  # type: List[float]
        samples = []  # type: List[NodeSample]
        for i in range(edges + 1):
            arc = min(insertion * (float(i) / float(edges)), total)
            position, radius, tangent = sampler.sample(arc)
            second, span = _second_difference(sampler, arc, probe)
            outward = _outward_direction(second, tangent)
            radial = _rotate_about_axis(outward, tangent, rotation)
            head_room = radius - instrument_radius - tolerance
            curvature_proxy = _norm(second) / span if span > _EPS else 0.0
            eccentricity = min(
                float(self._cfg.eccentricity_gain_mm) * curvature_proxy,
                max(head_room, 0.0),
            )
            node_position = _add(position, _scale(radial, eccentricity))
            coords.extend(node_position)
            clearance = radius - instrument_radius - eccentricity
            samples.append(
                NodeSample(
                    index=i,
                    arc_mm=arc,
                    position_mm=node_position,
                    radial=radial,
                    vessel_radius_mm=radius,
                    eccentricity_mm=eccentricity,
                    clearance_mm=clearance,
                    contact_threshold_mm=float(self._cfg.contact_clearance_factor)
                    * radius
                    * threshold_scale,
                )
            )
        return (tuple(coords), tuple(samples))

    def _contact_event(self, instrument_id: str, sample: NodeSample) -> WallContactEvent:
        """把一个越过阈值的节点合成为 `WallContactEvent`（Req 4.3）。"""
        overlap = sample.contact_threshold_mm - sample.clearance_mm
        force = min(
            float(self._cfg.contact_stiffness_n_per_mm) * max(overlap, 0.0),
            float(self._cfg.max_contact_force_n),
        )
        return WallContactEvent(
            t_sim=self._t_sim,
            instrument_id=instrument_id,
            node_index=sample.index,
            position_mm=sample.wall_point_mm(),
            normal=sample.inward_normal(),
            force_n=force,
        )

    def _node_speed(
        self, instrument_id: str, coords: Tuple[float, ...], dt_s: float
    ) -> float:
        """与上一 tick 相比的最大节点速度（mm/s）；节点数变化时视为 0。"""
        previous = self._prev_coords.get(instrument_id)
        if previous is None or len(previous) != len(coords):
            return 0.0
        fastest = 0.0
        for i in range(0, len(coords), 3):
            dx = coords[i] - previous[i]
            dy = coords[i + 1] - previous[i + 1]
            dz = coords[i + 2] - previous[i + 2]
            fastest = max(fastest, math.sqrt(dx * dx + dy * dy + dz * dz))
        return fastest / dt_s

    def _refresh_nodes(self) -> None:
        """按当前插入长度 / 旋转量 / 降级等级重算全部器械的节点坐标。"""
        for instrument_id in self.instrument_ids:
            instrument = self._instrument(instrument_id)
            coords, _ = self._solve_instrument(instrument)
            instrument.set_nodes_mm(coords)

    def _set_absolute_state(
        self, instrument_id: str, insertion_mm: float, rotation_rad: float
    ) -> None:
        """把器械状态设成绝对值，只经由共享的 `drive` 接口（Req 20.2）。

        先归零（`dz` 取足够负的值让 `drive` 夹紧到 0；`dtheta` 取当前旋转量的相反数，
        `x + (-x) == 0.0` 在 IEEE-754 下精确），再施加一次绝对量（`0 + x == x` 亦精确），
        于是 `snapshot`/`restore` 是逐位往返（Property 10）。
        """
        instrument = self._instrument(instrument_id)
        limit = float(instrument.spec.geometry_spec.length_mm)
        instrument.drive(-(limit + instrument.insertion_mm + 1.0), -instrument.rotation_rad)
        instrument.drive(insertion_mm, rotation_rad)

    def _instrument(self, instrument_id: str) -> Instrument:
        if self._assembly is None:
            raise RuntimeError("尚未 load_scene")
        found = self._assembly.get(instrument_id)
        if found is None:
            raise KeyError("未知 instrument_id：{0}".format(instrument_id))
        return found


# --- 几何小工具 -------------------------------------------------------------

def _resolve_centerline(model: Any) -> Any:
    """从 `LoadedAsset` / `Centerline` / 直接给出的对象里取出中心线。"""
    if model is None:
        return None
    inner = getattr(model, "centerline", None)
    if inner is not None:
        return inner
    if hasattr(model, "points_mm"):
        return model
    return None


def _cumulative_arc_length(points: Sequence[Vec3]) -> Tuple[float, ...]:
    out = [0.0]
    for a, b in zip(points, points[1:]):
        out.append(out[-1] + _norm(_sub(b, a)))
    return tuple(out)


def _outward_direction(second_difference: Vec3, tangent: Vec3) -> Vec3:
    """弯道外侧的单位径向量：曲率向量的反向，与切线正交；直段取稳定的任意法向。"""
    perpendicular = _reject(_scale(second_difference, -1.0), tangent)
    if _norm(perpendicular) <= 1e-9:
        return _any_perpendicular(tangent)
    return _normalize(perpendicular)


def _second_difference(
    sampler: CenterlineSampler, arc_mm: float, probe_mm: float
) -> Tuple[Vec3, float]:
    """中心差分的二阶差 `p(s-h) + p(s+h) - 2p(s)`（指向弯道内侧）与实际步长 h。

    步长按到两端的距离对称收缩：否则端点处的单边截断会把**直线**也算成弯的
    （`p(s-h)` 被夹紧回 `p(s)`，二阶差退化成一阶差）。收缩到 0 时返回零向量，
    即端点不产生偏心。
    """
    total = sampler.total_length_mm
    s = min(max(float(arc_mm), 0.0), total)
    h = min(float(probe_mm), s, total - s)
    if h <= _EPS:
        return ((0.0, 0.0, 0.0), 0.0)
    center, _, _ = sampler.sample(s)
    back, _, _ = sampler.sample(s - h)
    front, _, _ = sampler.sample(s + h)
    return (
        (
            back[0] + front[0] - 2.0 * center[0],
            back[1] + front[1] - 2.0 * center[1],
            back[2] + front[2] - 2.0 * center[2],
        ),
        h,
    )


def _rotate_about_axis(vector: Vec3, axis: Vec3, angle_rad: float) -> Vec3:
    """Rodrigues 旋转：把 `vector` 绕单位轴 `axis` 转 `angle_rad`。"""
    if abs(angle_rad) <= _EPS:
        return vector
    unit = _normalize(axis) if abs(_norm(axis) - 1.0) > 1e-9 else axis
    cos_a = math.cos(angle_rad)
    sin_a = math.sin(angle_rad)
    dot = _dot(unit, vector)
    cross = _cross(unit, vector)
    return (
        vector[0] * cos_a + cross[0] * sin_a + unit[0] * dot * (1.0 - cos_a),
        vector[1] * cos_a + cross[1] * sin_a + unit[1] * dot * (1.0 - cos_a),
        vector[2] * cos_a + cross[2] * sin_a + unit[2] * dot * (1.0 - cos_a),
    )


def _any_perpendicular(vector: Vec3) -> Vec3:
    """给定非零向量的一个确定性单位法向（与最不平行的坐标轴叉乘）。"""
    axis_index = min(range(3), key=lambda i: abs(vector[i]))
    axis = [0.0, 0.0, 0.0]
    axis[axis_index] = 1.0
    candidate = _cross(vector, (axis[0], axis[1], axis[2]))
    if _norm(candidate) <= _EPS:  # pragma: no cover - 仅退化零向量可达
        return (1.0, 0.0, 0.0)
    return _normalize(candidate)


def _reject(vector: Vec3, axis: Vec3) -> Vec3:
    """`vector` 中与 `axis` 正交的分量。"""
    unit = _normalize(axis) if _norm(axis) > _EPS else (0.0, 0.0, 1.0)
    scale = _dot(vector, unit)
    return _sub(vector, _scale(unit, scale))


def _add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _scale(a: Vec3, k: float) -> Vec3:
    return (a[0] * k, a[1] * k, a[2] * k)


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a: Vec3) -> float:
    return math.sqrt(_dot(a, a))


def _normalize(a: Vec3) -> Vec3:
    length = _norm(a)
    if length <= _EPS:
        return (0.0, 0.0, 1.0)
    return (a[0] / length, a[1] / length, a[2] / length)
