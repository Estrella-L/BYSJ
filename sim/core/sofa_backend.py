"""`SofaBackend`：SofaPython3 + BeamAdapter 场景装配（design.md「第 2 层：Simulation_Core」，
Req 3.1、3.2、4.1）。

本文件的目标是**装配蓝图 + 结构化契约**：在没有 SOFA / BeamAdapter 的开发环境里
（本仓库的 CI 与答辩笔记本都不装 SofaPython3），本模块必须**能被导入且实例化**，让
`ISimulationBackend` 的其它消费方（TickScheduler、ContactCollector、Session 层、总线）
可以在结构化替身之外获得一份「像 SOFA 后端」的对象。真实求解由 8.3 号任务把
`_flush_boundaries_to_sofa` / `_read_tick_result` 里的 TODO 逐条替换成 SofaPython3 调用
后接入；本轮先冻结装配拓扑、组件表、单位换算。

关键契约：

1. **模块顶层不 import Sofa**。所有 SOFA 依赖收束到 `_ensure_sofa()`，仅在
   `load_scene()` 调用点才真正尝试 `import Sofa`。缺失 SOFA 以
   `BackendError(reason="sofa_unavailable", code="backend_state_invalid")` 收场，
   不抛异常。
2. **结构化满足 `ISimulationBackend`**（`typing.Protocol`，`runtime_checkable`）：
   `load_scene`/`apply_boundary`/`step`/`snapshot`/`restore`/`set_resolution` 六个方法
   的签名逐字对齐 `backend.py`；不继承 Protocol，只结构化匹配。
3. **一致单位制换算集中在一处**（`_to_sofa_length`、`_to_sofa_young_modulus`、
   `_to_sofa_density`、`_to_sofa_time`）：项目内部走 mm–N–s 一致单位制（`units.py`），
   SOFA 通用 API 走 SI（m、kg、Pa、s）。装配点直接调用这些私有辅助，禁止在多处重复
   写换算常数。
4. **降级映射**只走 `backend.py` 的既定曲线：`scaled_num_edges`、
   `contact_tolerance_scale_for`、`target_dt_s_for`，不自定义缩放。

`_assemble_sofa_scene` 的组件表对应 design.md「第 2 层：Simulation_Core」中的
SofaBackend 组件表：

| 层级 | 角色 | 组件 |
|---|---|---|
| 根节点 | 动画循环与约束 | `FreeMotionAnimationLoop` + `GenericConstraintSolver` |
| 根节点 | 碰撞管线 | `CollisionPipeline` + `BruteForceBroadPhase` + `BVHNarrowPhase` + `LocalMinDistance` + 摩擦接触约束 |
| 血管子节点 | 网格 | `MeshSTLLoader` + `TriangleSetTopologyContainer` + `MechanicalObject` + `TriangleCollisionModel(moving=false, simulated=false)` |
| 器械子节点 | 时间积分与线性求解 | `EulerImplicitSolver` + `BTDLinearSolver` |
| 器械子节点 | 器械几何/材料 | `WireRestShape` + `WireBeamInterpolation` |
| 器械子节点 | 器械力学 | `AdaptiveBeamForceFieldAndMass` |
| 器械子节点 | 近端驱动 | `InterventionalRadiologyController` |
| 器械子节点 | 碰撞模型 | `AdaptiveBeamMapping` → `PointCollisionModel` / `LineCollisionModel` |
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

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

# 注意：`Sofa` / `SofaRuntime` **不在模块顶层** import，任何 SOFA 相关模块查找都
# 走 `_ensure_sofa()` 惰性加载，保证无 SOFA 环境（本仓库的 CI / 答辩笔记本）能顺利
# 导入并实例化 `SofaBackend`（`load_scene` 才是唯一触发真实 import 的入口）。


__all__ = [
    "SNAPSHOT_SCHEMA_VERSION",
    "DEFAULT_DENSITY_KG_M3",
    "SofaSceneNode",
    "SofaBackend",
]


#: 快照 blob 的格式版本；不匹配即拒绝恢复（与 StubBackend 采用同一常量语义，独立编号）。
SNAPSHOT_SCHEMA_VERSION = 1

#: MaterialSpec 目前不带 density_kg_m3 字段（Req 3.2 明确的四要素只涵盖长度 / 直径 /
#: 杨氏模量 / 泊松比 / 扭转刚度）。真实 SOFA 装配需要一个正数密度让梁具备惯性，这里
#: 采用镍钛（Nitinol）近似值 6450 kg/m³ 作为兜底：Nitinol 是介入导丝主流材质，
#: 装配骨架用它不至于让惯性量级失真。任务 8.3 若要求引入真实密度，只需在
#: `MaterialSpec` 增加字段后把此常量降级为缺省即可。
DEFAULT_DENSITY_KG_M3 = 6450.0


# --- 场景句柄（对应 StubSceneHandle 的形状，但独立定义避免耦合） --------------

@dataclass(frozen=True)
class SofaSceneNode(object):
    """SOFA 后端返回给 `Instrument.build` 的轻量场景节点句柄。

    真实 SOFA 装配里，此对象会持有 SOFA 的 `sofa.core.Node` 引用；本骨架版本只记
    标识与顺序，与 `StubSceneNode` 的接口保持一致（`instrument_id` / `instrument_type` /
    `num_edges` / `order`），使日后接入 SOFA 时不用改 Instrument 端的读取代码。
    """

    instrument_id: str
    instrument_type: str
    num_edges: int
    order: int

    @property
    def node_count(self) -> int:
        return int(self.num_edges) + 1


class _SofaSceneHandle(SceneHandle):
    """`build_scene` 的实现方：为每根器械登记一个 `SofaSceneNode`。

    不从 `stub_backend` 复用 `StubSceneHandle` —— 避免第 2 层内部两个后端产生耦合，
    也避免测试意外互相干扰。
    """

    def __init__(self) -> None:
        self.nodes = {}  # type: Dict[str, SofaSceneNode]
        self.order = []  # type: List[str]

    def add_instrument(self, spec: InstrumentSpec) -> SofaSceneNode:
        node = SofaSceneNode(
            instrument_id=spec.instrument_id,
            instrument_type=spec.instrument_type,
            num_edges=int(spec.geometry_spec.num_edges),
            order=len(self.order),
        )
        self.nodes[spec.instrument_id] = node
        self.order.append(spec.instrument_id)
        return node


# --- 单位换算：mm–N–s ↔ SOFA 的 SI（m / kg / Pa） ---------------------------
# 集中在这几个私有辅助里，装配点直接调用，禁止在多处重复写换算常数。

def _to_sofa_length(value_mm: float) -> float:
    """mm → m（SOFA 长度、`LocalMinDistance.alarmDistance/contactDistance`）。"""
    return units.mm_to_m(float(value_mm))


def _to_sofa_young_modulus(value_mpa: float) -> float:
    """MPa → Pa（`WireRestShape.youngModulus`）。"""
    return units.mpa_to_pa(float(value_mpa))


def _to_sofa_density(value_kg_per_m3: float) -> float:
    """密度：本项目在结构上仍以 kg/m³ 记，直接透传给 SOFA。"""
    return float(value_kg_per_m3)


def _to_sofa_time(value_s: float) -> float:
    """时间：s → s（放这里只为让「装配点全部走换算辅助」的约束成立）。"""
    return float(value_s)


# --- SofaBackend ------------------------------------------------------------

class SofaBackend(object):
    """`ISimulationBackend` 的 SOFA + BeamAdapter 装配骨架（结构化匹配 Protocol）。

    本版本尚未接入 SOFA 的真实求解：`step` 返回一个「空产出」的 `TickResult`
    （instruments 走 `SceneAssembly.publish_states()`，contacts 为空，stats 为默认
    `SolverStats`）。真实接入由任务 8.3 完成——把 `_flush_boundaries_to_sofa` 与
    `_read_tick_result` 里的 TODO 换成 SofaPython3 调用即可，装配拓扑、组件表、
    单位换算已在本文件里冻结。
    """

    def __init__(self, config: PhysicsConfig, logger: Any = None) -> None:
        self._config = config
        self._logger = logger
        self._level = LEVEL_BASELINE  # type: DegradationLevel
        self._scene = None  # type: Optional[SceneAssembly]
        self._scene_handle = None  # type: Optional[_SofaSceneHandle]
        self._boundary_queue = {}  # type: Dict[str, Tuple[float, float]]
        self._t_sim = 0.0
        # `Sofa` 模块引用：`_ensure_sofa` 成功后填入；缺失 SOFA 时保持 `None`，
        # `_assemble_sofa_scene` 的所有真实 API 调用都由 `if self._sofa is not None:`
        # 守卫，保证「模块可在无 SOFA 环境里被导入并实例化」。
        self._sofa = None  # type: Optional[Any]
        # 真实 SOFA 时这里会存 SOFA 的 root node；本骨架不构造，只用 `None` 占位。
        self._root_node = None  # type: Optional[Any]

    # --- 只读属性（便于测试与治理层观察） --------------------------------

    @property
    def config(self) -> PhysicsConfig:
        return self._config

    @property
    def is_loaded(self) -> bool:
        return self._scene is not None

    @property
    def scene(self) -> Optional[SceneAssembly]:
        return self._scene

    @property
    def degradation_level(self) -> DegradationLevel:
        return self._level

    @property
    def instrument_ids(self) -> Tuple[str, ...]:
        if self._scene is None:
            return ()
        return tuple(self._scene.build_order)

    def pending_boundary(self, instrument_id: str) -> Tuple[float, float]:
        return self._boundary_queue.get(instrument_id, (0.0, 0.0))

    # --- ISimulationBackend ----------------------------------------------

    def load_scene(
        self,
        model: Any,
        instruments: Sequence[InstrumentSpec],
        cfg: PhysicsConfig,
    ) -> Result[SceneAssembly, Any]:
        """装载血管资产与器械（Req 3.1、3.2、4.1）。

        - 先 `_ensure_sofa`，缺失 SOFA 立即以 `sofa_unavailable` 收场；
        - 再走 `build_scene(instruments, _SofaSceneHandle())` 校验规格与同轴森林拓扑，
          失败透传 `Err`（Req 20.3 的 `instrument_topology_invalid` 由 scene_builder 产出）；
        - 最后调用 `_assemble_sofa_scene` 把 design.md 组件表逐一挂到根节点上。

        任一环节失败即拒绝整个场景，不留半成品状态。
        """
        sofa_ok = self._ensure_sofa()
        if sofa_ok.is_err:
            return Err(sofa_ok.error)

        physics = cfg if cfg is not None else self._config
        checked = physics.validate()
        if checked.is_err:
            return Err(checked.error)

        specs = list(instruments)
        if not specs:
            return Err(
                BackendError(
                    reason="no_instruments",
                    detail="场景至少需要一根器械",
                    field_name="instruments",
                )
            )

        handle = _SofaSceneHandle()
        built = build_scene(specs, handle)
        if built.is_err:
            return Err(built.error)

        assembly = built.value
        try:
            self._assemble_sofa_scene(model, assembly)
        except BaseException as exc:  # pragma: no cover - 骨架版本 SOFA 缺失时不会走到
            # SofaPython3 抛出的异常统一裹成 BackendError；避免把 SOFA 的具体异常
            # 类型泄漏到调用方（TickScheduler / Session 层不应感知 SOFA）。
            return Err(
                BackendError(
                    reason="sofa_assembly_failed",
                    detail="SOFA 场景装配失败：{0}".format(exc),
                    field_name="scene",
                )
            )

        self._config = physics
        self._scene = assembly
        self._scene_handle = handle
        self._level = LEVEL_BASELINE
        self._boundary_queue = {}
        self._t_sim = 0.0
        return Ok(assembly)

    def apply_boundary(
        self, instrument_id: str, dz_mm: float, dtheta_rad: float
    ) -> Result[None, BackendError]:
        """把近端位移与旋转量累加到边界条件队列，在**下一个** `step` 内经
        `InterventionalRadiologyController` 生效（Req 3.3）。

        两个可预期失败分别给出独立的 reason 码，便于治理层与日志诊断：
        - 场景未加载 → ``scene_not_loaded``（TickScheduler 不应绕过 load_scene 调用，
          但 Session 层可能在切换任务的窗口内提前收到 InsertionEvent）；
        - 场景已加载但 instrument_id 未知 → ``unknown_instrument``。
        """
        if self._scene is None:
            return Err(
                BackendError(
                    reason="scene_not_loaded",
                    detail="尚未 load_scene，无法施加边界条件",
                    field_name="instrument_id",
                )
            )
        if instrument_id not in self._scene.instruments:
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
        prev_dz, prev_dtheta = self._boundary_queue.get(instrument_id, (0.0, 0.0))
        self._boundary_queue[instrument_id] = (prev_dz + dz, prev_dtheta + dtheta)
        return Ok(None)

    def step(self, dt_s: float) -> TickResult:
        """推进一个 Physics_Tick 并返回节点坐标 + 接触 + 求解统计。

        本版本尚未接入 SOFA 的真实求解：
        - `_flush_boundaries_to_sofa` 目前只清空队列（真实 SOFA 时会写入
          `InterventionalRadiologyController`）；
        - `_read_tick_result` 目前返回一个空产出（instruments 走
          `SceneAssembly.publish_states()`，contacts 为空，`SolverStats` 为默认值），
          使 `SofaBackend` 结构化满足 `ISimulationBackend`；
        - 任务 8.3（接触采集 & 状态发布）会把这两个 TODO 换成 SofaPython3 调用，
          从此再读节点坐标、接触事件与约束乘子。

        未加载场景是编程错误（TickScheduler 不应在 load_scene 失败时继续调 step），
        故此处抛 `RuntimeError`。
        """
        self._ensure_loaded()
        dt = units.assert_finite(dt_s, "dt_s")
        if dt <= 0.0:
            raise units.UnitSystemError("dt_s 必须为正（s），实际为 {0}".format(dt))

        self._flush_boundaries_to_sofa()
        self._advance_sofa(dt)
        self._t_sim = self._t_sim + dt
        return self._read_tick_result(dt)

    def snapshot(self) -> bytes:
        """导出状态 blob（Req 5.5）。

        Blob 里只放对复现机械状态**充分且必要**的量：
        - `schema_version`：与本模块顶部常量比对；
        - `level`：降级等级（影响节点数、碰撞容差与目标步长）；
        - 每根器械的 `insertion_mm` / `rotation_rad`（边界条件累计量）；
        - `pending`：尚未在 `step` 中生效的边界条件队列，避免恢复后丢失最近输入。

        实节点坐标不入盘：真实 SOFA 接入后由 SofaBackend 在 `restore` 后重跑一次
        场景初始化 + `_flush_boundaries_to_sofa` 复现。
        """
        self._ensure_loaded()
        assembly = self._scene
        assert assembly is not None
        payload = {
            "schema": SNAPSHOT_SCHEMA_VERSION,
            "t_sim": float(self._t_sim),
            "level": int(self._level),
            "instruments": [
                {
                    "instrument_id": instrument_id,
                    "insertion_mm": float(assembly.instruments[instrument_id].insertion_mm),
                    "rotation_rad": float(assembly.instruments[instrument_id].rotation_rad),
                }
                for instrument_id in self.instrument_ids
            ],
            "pending": [
                {
                    "instrument_id": key,
                    "dz_mm": float(value[0]),
                    "dtheta_rad": float(value[1]),
                }
                for key, value in sorted(self._boundary_queue.items())
            ],
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")

    def restore(self, blob: bytes) -> Result[None, BackendError]:
        """从 blob 恢复；版本号或器械集合不一致时返回 `Err(snapshot_mismatch)`。

        校验策略与 `StubBackend.restore` 保持同构：
        - schema 不同 → `snapshot_mismatch`；
        - 快照的 instrument_id 集合与当前 `SceneAssembly` 不一致 → `snapshot_mismatch`；
        - 数值非法（NaN / inf / 长度为负）→ `blob_invalid`。
        """
        self._ensure_loaded()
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
                    reason="snapshot_mismatch",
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
            if instrument_id not in self.instrument_ids:
                return Err(
                    BackendError(
                        reason="snapshot_mismatch",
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
                    reason="snapshot_mismatch",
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
            if instrument_id not in self.instrument_ids:
                return Err(
                    BackendError(
                        reason="snapshot_mismatch",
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

        # 把每根器械的插入长度 / 旋转量恢复到快照值（走共享 drive 接口，与 StubBackend 一致）。
        for instrument_id, (insertion, rotation) in parsed.items():
            self._set_absolute_state(instrument_id, insertion, rotation)
        self._t_sim = t_sim
        self._level = level
        self._boundary_queue = pending
        # TODO(sofa)：真实 SOFA 接入后，这里需要把 SOFA 侧的 `MechanicalObject.position`
        # 与 `InterventionalRadiologyController.xtip` 同步到恢复后的插入长度，
        # 使碰撞检测与力反馈立即反映 restore 结果。
        return Ok(None)

    def set_resolution(self, level: DegradationLevel) -> None:
        """应用降级等级；未加载场景时只更新等级值（Req 14.8）。"""
        target = assert_degradation_level(level)
        self._level = target
        if self._scene is not None and self._sofa is not None:
            # TODO(sofa)：真实 SOFA 接入后，本处需要按新等级：
            #   - 用 `scaled_num_edges(base, level)` 重新设置每根器械的 `numEdges`
            #     并触发 `WireBeamInterpolation.reinit()`；
            #   - 按 `contact_tolerance_scale_for(level)` 更新 `LocalMinDistance.alarmDistance`
            #     与 `contactDistance`；
            #   - 让 SOFA 重建碰撞管线（BroadPhase/NarrowPhase）以吸收新的容差。
            # 骨架版本无 SOFA，不做任何真实调整。
            pass

    # --- 内部：SOFA 依赖惰性加载 ----------------------------------------

    def _ensure_sofa(self) -> Result[None, BackendError]:
        """尝试 `import Sofa`；成功缓存到 `self._sofa` 并返回 `Ok(None)`，
        失败返回 `Err(sofa_unavailable)`。

        本函数是**唯一**触发 `import Sofa` 的地方。模块顶层不 import Sofa，任何
        无 SOFA 环境（CI、答辩笔记本、`compileall` 快速检查）都能顺利导入本模块。
        """
        if self._sofa is not None:
            return Ok(None)
        try:
            import Sofa  # type: ignore  # noqa: F401
        except ImportError as exc:
            return Err(
                BackendError(
                    reason="sofa_unavailable",
                    detail="SofaPython3 未安装，无法装载 SOFA 后端：{0}".format(exc),
                    field_name="runtime",
                )
            )
        try:
            import SofaRuntime  # type: ignore  # noqa: F401
        except ImportError as exc:  # pragma: no cover - 无 SOFA 环境无法覆盖
            return Err(
                BackendError(
                    reason="sofa_unavailable",
                    detail="SofaRuntime 未安装：{0}".format(exc),
                    field_name="runtime",
                )
            )
        self._sofa = Sofa  # type: ignore[assignment]
        return Ok(None)

    def _ensure_loaded(self) -> None:
        if self._scene is None:
            # 未加载场景是编程错误：TickScheduler / Session 层不应绕过 load_scene 直接调 step。
            raise RuntimeError("尚未 load_scene，无法在 SofaBackend 上执行该操作")

    # --- 内部：SOFA 场景装配骨架 -----------------------------------------

    def _assemble_sofa_scene(self, model: Any, assembly: SceneAssembly) -> None:
        """按 design.md 的 SofaBackend 组件表把根节点组装出来（骨架版本）。

        本函数的目标是**把装配拓扑与参数换算写全**，让日后接入真实 SOFA 的人不用再
        翻 design.md 就能补齐 API 调用。函数体里的每一节都由 `if self._sofa is not None:`
        守卫真实调用，无 SOFA 时不执行任何 `Sofa.*`，使无 SOFA 环境可以走一遍
        `load_scene`（`_ensure_sofa` 已经过滤了这条路径，这里是二重保护）。
        """
        sofa = self._sofa
        # ---------- 根节点：动画循环 + 约束 + 碰撞管线 ----------
        # 组件对应 design.md「SofaBackend 组件表」第 1、6 行：
        # - `FreeMotionAnimationLoop` 与 `GenericConstraintSolver` 一起构成基于约束的
        #   自由运动求解循环（BeamAdapter 官方示例的标准配置）。
        # - 碰撞管线：`BruteForceBroadPhase` + `BVHNarrowPhase` + `LocalMinDistance`
        #   + 摩擦接触约束；`LocalMinDistance` 的 alarm/contactDistance 由
        #   `PhysicsConfig.geometric_tolerance_mm` × `contact_tolerance_scale_for(level)`
        #   换算成 SI（m）后写入。
        contact_scale = contact_tolerance_scale_for(self._level)
        alarm_distance_mm = self._config.geometric_tolerance_mm * contact_scale * 5.0
        contact_distance_mm = self._config.geometric_tolerance_mm * contact_scale
        alarm_distance = _to_sofa_length(alarm_distance_mm)
        contact_distance = _to_sofa_length(contact_distance_mm)
        # `target_dt_s_for` 用于真实 SOFA 时把根节点的 `dt` 设置为当前降级等级下的目标步长。
        root_dt = _to_sofa_time(target_dt_s_for(self._level, self._config.target_dt_s))
        if sofa is not None:  # pragma: no cover - 无 SOFA 环境不执行
            root = sofa.Core.Node("root")  # type: ignore[attr-defined]
            root.dt = root_dt
            # 动画循环与约束求解器：约束求解器的迭代次数与容差沿用 BeamAdapter 官方
            # 示例的经验值（迭代 25 次、tolerance 1e-3）；日后若要暴露到 PhysicsConfig，
            # 只需在此改成读 self._config.* 字段。
            root.addObject("FreeMotionAnimationLoop")
            root.addObject(
                "GenericConstraintSolver",
                maxIterations=25,
                tolerance=1.0e-3,
            )
            # 碰撞管线：BeamAdapter 需要摩擦接触约束以正确处理导丝-血管壁滑动。
            root.addObject("CollisionPipeline", depth=6, verbose=0, draw=0)
            root.addObject("BruteForceBroadPhase")
            root.addObject("BVHNarrowPhase")
            root.addObject(
                "LocalMinDistance",
                alarmDistance=alarm_distance,
                contactDistance=contact_distance,
                angleCone=0.02,
            )
            # 摩擦接触约束响应：`FrictionContactConstraint` 是 SOFA 里典型的名字，具体
            # 组件类名随 SOFA 版本可能是 `FrictionContact` 或 `RuleBasedContactManager`
            # 配 `friction`；日后按实际 API 定名。
            root.addObject(
                "RuleBasedContactManager",
                name="ContactManager",
                response="FrictionContactConstraint",
                responseParams="mu=0.1",
            )
            self._root_node = root
        else:
            # 无 SOFA 时留下装配「参数曾被计算过」的痕迹，便于日志与测试观察。
            self._root_node = None
            _ = (alarm_distance, contact_distance, root_dt)  # 让静态检查器识别使用

        # ---------- 血管子节点：MeshSTLLoader + Triangle 拓扑 + 刚性壁 ----------
        # 组件对应 design.md 组件表中血管侧的三件：
        #   `MeshSTLLoader` → `TriangleSetTopologyContainer` → `MechanicalObject`
        #                                                 → `TriangleCollisionModel(moving=false, simulated=false)`
        # `moving=false, simulated=false` 是 Req 4.1 的关键：血管壁被视为刚性三角网格，
        # 不参与动力学求解，只提供无穿透约束。
        stl_path = _resolve_mesh_path(model)
        if sofa is not None and self._root_node is not None:  # pragma: no cover
            vessel = self._root_node.addChild("vessel")
            # `translation`/`scale` 使用一致单位制：mm → m。SOFA 的 MeshSTLLoader 默认
            # 直接读 STL 单位（mm），我们统一把它转成 m 后写入，避免与器械侧的 SI 单位混用。
            vessel.addObject(
                "MeshSTLLoader",
                name="vessel_loader",
                filename=stl_path,
                scale3d=[_to_sofa_length(1.0)] * 3,
                translation=[0.0, 0.0, 0.0],
            )
            vessel.addObject(
                "TriangleSetTopologyContainer",
                name="vessel_topo",
                src="@vessel_loader",
            )
            vessel.addObject(
                "MechanicalObject",
                name="vessel_state",
                template="Vec3d",
                src="@vessel_loader",
            )
            vessel.addObject(
                "TriangleCollisionModel",
                moving=False,
                simulated=False,
            )

        # ---------- 每根器械子节点 ----------
        # 组件对应 design.md 组件表中器械侧的六件：
        #   `EulerImplicitSolver` + `BTDLinearSolver` +
        #   `WireRestShape` + `WireBeamInterpolation` + `AdaptiveBeamForceFieldAndMass` +
        #   `InterventionalRadiologyController`
        # 参数换算规则集中如下：
        #   - `length` = `geometry_spec.length_mm` × mm→m；
        #   - `radius` = `geometry_spec.outer_diameter_mm / 2` × mm→m；
        #   - `youngModulus` = `material_spec.young_modulus_mpa` × MPa→Pa；
        #   - `poissonRatio` = `material_spec.poisson_ratio`（无量纲，直接透传）；
        #   - `density` = `material_spec.density_kg_m3`（当前 spec 不含此字段时使用
        #     `DEFAULT_DENSITY_KG_M3` 兜底并加日志）；
        #   - `numEdges` = `scaled_num_edges(geometry_spec.num_edges, level)`（Req 14.8 降级）；
        #   - `speed` / `step`：`InterventionalRadiologyController` 需要一个「每 tick
        #     推进的固定步长」上限，这里取 `PhysicsConfig.target_dt_s` × 参考速度
        #     （50 mm/s，介入操作典型上限）作为骨架默认；日后接入真实设备后由
        #     `Interaction_Adapter` 的死区上限驱动。
        for instrument in assembly.ordered_instruments():
            self._assemble_instrument_subgraph(instrument)

    def _assemble_instrument_subgraph(self, instrument: Instrument) -> None:
        """把一根器械的子节点组装到根节点下（骨架版本）。

        每一段都对应 design.md 组件表的一行，参数从 InstrumentSpec 里取并经私有换算辅助
        转到 SOFA 的 SI 单位；实际 API 调用被 `if self._sofa is not None:` 守卫。
        """
        sofa = self._sofa
        spec = instrument.spec
        geometry = spec.geometry_spec
        material = spec.material_spec

        # 换算：所有 SOFA 参数在这里一次性算好，装配点只做「传参」不做「换算」。
        length_m = _to_sofa_length(geometry.length_mm)
        radius_m = _to_sofa_length(0.5 * geometry.outer_diameter_mm)
        inner_radius_m = _to_sofa_length(0.5 * geometry.inner_diameter_mm)
        young_pa = _to_sofa_young_modulus(material.young_modulus_mpa)
        poisson = float(material.poisson_ratio)
        density = _to_sofa_density(
            getattr(material, "density_kg_m3", DEFAULT_DENSITY_KG_M3)
        )
        num_edges = scaled_num_edges(int(geometry.num_edges), self._level)
        # `InterventionalRadiologyController` 需要 `speed`（mm/s → m/s）与 `step`
        # （每 tick 的推进步长，mm → m）。这里以 target_dt_s 为一次 tick 的参考时间。
        controller_speed_m_s = units.mm_s_to_m_s(50.0)
        controller_step_m = _to_sofa_length(
            50.0 * target_dt_s_for(self._level, self._config.target_dt_s)
        )

        if sofa is None or self._root_node is None:
            # 无 SOFA 时不做真实装配；上面所有换算量都已计算过，日后接入
            # SOFA 时只需照抄 API 调用。用 `_` 让静态检查器识别「已使用」。
            _ = (
                length_m,
                radius_m,
                inner_radius_m,
                young_pa,
                poisson,
                density,
                num_edges,
                controller_speed_m_s,
                controller_step_m,
            )
            return

        # 以下代码在无 SOFA 环境不会运行；仅作日后接入时的调用蓝本。
        node = self._root_node.addChild(spec.instrument_id)  # pragma: no cover
        # 时间积分 + 线性求解（组件表第 2 行）。
        node.addObject("EulerImplicitSolver", rayleighStiffness=0.2, rayleighMass=0.1)
        node.addObject("BTDLinearSolver")
        node.addObject(
            "MechanicalObject",
            template="Rigid3d",
            name="{0}_state".format(spec.instrument_id),
        )
        # 器械几何 / 材料（组件表第 3 行）。
        node.addObject(
            "WireRestShape",
            name="{0}_rest".format(spec.instrument_id),
            straightLength=length_m,
            length=length_m,
            numEdges=num_edges,
            youngModulus=young_pa,
            poissonRatio=poisson,
            radius=radius_m,
            innerRadius=inner_radius_m,
            density=density,
        )
        node.addObject(
            "WireBeamInterpolation",
            name="{0}_interp".format(spec.instrument_id),
            WireRestShape="@{0}_rest".format(spec.instrument_id),
            radius=radius_m,
        )
        # 器械力学（组件表第 4 行）。
        node.addObject(
            "AdaptiveBeamForceFieldAndMass",
            name="{0}_beam".format(spec.instrument_id),
            interpolation="@{0}_interp".format(spec.instrument_id),
            massDensity=density,
        )
        # 近端驱动（组件表第 5 行）：`InterventionalRadiologyController` 每 tick
        # 从 `_boundary_queue[instrument_id]` 读增量并落到 `xtip`/`rotationInstrument`。
        node.addObject(
            "InterventionalRadiologyController",
            name="{0}_controller".format(spec.instrument_id),
            template="Rigid3d",
            instruments=["@{0}_interp".format(spec.instrument_id)],
            controlledInstrument=0,
            speed=controller_speed_m_s,
            step=controller_step_m,
            startingPos=[0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0],
            xtip=[0.0],
            rotationInstrument=[0.0],
        )
        # 器械侧碰撞模型（组件表第 6 行，器械侧）：
        # 通过 `AdaptiveBeamMapping` 把梁的自由度映射到点/线碰撞模型。
        collision = node.addChild("collision")
        collision.addObject(
            "MechanicalObject",
            template="Vec3d",
            name="{0}_collision_state".format(spec.instrument_id),
        )
        collision.addObject(
            "AdaptiveBeamMapping",
            interpolation="@../{0}_interp".format(spec.instrument_id),
            input="@../{0}_state".format(spec.instrument_id),
            output="@{0}_collision_state".format(spec.instrument_id),
        )
        collision.addObject("PointCollisionModel")
        collision.addObject("LineCollisionModel")

    # --- 内部：边界条件写入 + 单 tick 推进 --------------------------------

    def _flush_boundaries_to_sofa(self) -> None:
        """把累计的 (dz, dtheta) 写入 SOFA 的 `InterventionalRadiologyController`。

        本骨架版本只做两件事：把队列同步给每根 `Instrument`（沿用 base 类的 `drive`
        接口，与 StubBackend 保持一致，让 `publish_state` 立刻反映最新插入长度），然后
        清空队列。真实 SOFA 时会在此追加对每根器械的 `xtip`/`rotationInstrument` 写入。
        """
        if self._scene is None:
            return
        for instrument_id, (dz, dtheta) in list(self._boundary_queue.items()):
            instrument = self._scene.instruments.get(instrument_id)
            if instrument is None:
                continue
            instrument.drive(dz, dtheta)
            if self._sofa is not None and self._root_node is not None:  # pragma: no cover
                # TODO(sofa)：真实 SOFA 时把新的 xtip / rotationInstrument 写入
                # 对应 InterventionalRadiologyController，例如：
                #   controller.xtip = [instrument.insertion_mm * 1e-3]
                #   controller.rotationInstrument = [instrument.rotation_rad]
                pass
        self._boundary_queue = {}

    def _advance_sofa(self, dt_s: float) -> None:
        """驱动 SOFA 推进一步（本骨架不做任何事）。"""
        if self._sofa is None or self._root_node is None:
            return
        # TODO(sofa)：真实 SOFA 时调用 SofaRuntime.animate(self._root_node, dt_s)
        # 或等价的 `Sofa.Simulation.animate(root, dt)`；本骨架版本留空。
        _ = dt_s  # noqa: F841

    def _read_tick_result(self, dt_s: float) -> TickResult:
        """把 SOFA 本 tick 的状态读回 `TickResult`（本骨架返回空产出）。

        任务 8.3 会在此把节点坐标、接触事件、约束乘子从 SOFA 里读出来并合成
        `WallContactEvent`；本版本先返回 `SceneAssembly.publish_states()` 与空接触，
        使 `SofaBackend` 结构化满足 `ISimulationBackend`（`step` 必须返回 `TickResult`）。
        """
        assembly = self._scene
        assert assembly is not None
        states = assembly.publish_states()
        rotations = dict(
            (instrument_id, float(assembly.instruments[instrument_id].rotation_rad))
            for instrument_id in self.instrument_ids
        )
        stats = SolverStats(
            active_constraint_count=0,
            solver_iterations=0,
            solve_time_s=0.0,
            step_time_s=0.0,
            constraint_limit=int(self._config.max_active_constraints),
        )
        return TickResult(
            t_sim=self._t_sim,
            dt_s=float(dt_s),
            instruments=states,
            contacts=(),
            stats=stats,
            rotations_rad=rotations,
            max_node_speed_mm_s=0.0,
            max_penetration_mm=0.0,
            degradation_level=self._level,
        )

    # --- 内部：restore 时把绝对状态经共享 drive 接口回填 --------------------

    def _set_absolute_state(
        self, instrument_id: str, insertion_mm: float, rotation_rad: float
    ) -> None:
        """把器械状态设成绝对值，只经由共享的 `Instrument.drive`（Req 20.2）。

        先归零再施加一次绝对量：IEEE-754 下 `x + (-x) == 0.0` 与 `0 + x == x` 都精确，
        因此 snapshot/restore 是逐位往返（与 StubBackend 同构）。
        """
        assembly = self._scene
        assert assembly is not None
        instrument = assembly.instruments[instrument_id]
        limit = float(instrument.spec.geometry_spec.length_mm)
        instrument.drive(-(limit + instrument.insertion_mm + 1.0), -instrument.rotation_rad)
        instrument.drive(insertion_mm, rotation_rad)


# --- 辅助：从 `model` 里取出 STL 路径 --------------------------------------

def _resolve_mesh_path(model: Any) -> str:
    """从 `LoadedAsset` / 直接给出的路径里取出 STL 文件路径。

    真实 SOFA 装配需要一个字符串路径喂给 `MeshSTLLoader.filename`；本函数只做
    「找路径」这一步，不做 IO。找不到时返回空串——骨架版本的 `_assemble_sofa_scene`
    只在 `self._sofa is not None` 时才把它传给 SOFA，因此空串不会引发导入期问题。
    """
    if model is None:
        return ""
    # `LoadedAsset` 有 `paths.mesh`。
    paths = getattr(model, "paths", None)
    if paths is not None:
        mesh_path = getattr(paths, "mesh", None)
        if isinstance(mesh_path, str) and mesh_path:
            return mesh_path
    # 直接给的是字符串路径。
    if isinstance(model, str):
        return model
    # 兜底：给的是原始 `TriangleMesh` 或其它对象，SofaBackend 只在真实 SOFA 存在
    # 时才用得到此路径，这里不再报错。
    return ""
