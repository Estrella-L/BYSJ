"""SceneBuilder：同轴森林校验与按拓扑序装配器械（design.md「Instrument 抽象与注册表」，
Req 3.4、20.2、20.3）。

一个 Session 内可共存多根器械（导丝 + 导管，未来 stent/coil…），彼此的同轴包含关系由
`InstrumentSpec.attached_parent` 声明：`attached_parent` 指向**外层**器械，`None` 表示自身
即最外层。合法拓扑必须是一片**无环森林**——

1. `instrument_id` 在场景内唯一；
2. 每个非空 `attached_parent` 都能在同一场景中找到；
3. 不存在自环或更长的环路。

三者任一被违反即拒绝构建整个场景，返回 `instrument_topology_invalid`（错误目录，Req 20.3）；
合法时按拓扑序（**最外层在前**，父先于子）逐根 `build`，保证子器械装配时其外套已存在。

本模块不 import SOFA / ZMQ：`build` 的目标是 `base.SceneHandle`，具体后端（SofaBackend /
KinematicStubBackend）在其后接管，因此场景装配逻辑可在 CI 中用测试替身完整验证（Req 17.2）。

另提供 Device_Library → `InstrumentSpec` 的桥接：型号文件是「出厂参数」，Task_Script 的
`instruments` 条目补上场景内的 `instrument_id` 与 `attached_parent`，两者合成一份可构建的
`InstrumentSpec`（Req 20.4、3.2）。

用法：

    specs = specs_from_task_instruments(script.resolved_instruments, library).unwrap()
    res = build_scene(specs, scene_handle)
    if res.is_err:
        logger.error(res.error.code, **res.error.as_context())
        return
    assembly = res.value            # assembly.build_order 为最外层优先的拓扑序
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from sim.bus.schema import InstrumentState
from sim.core.instruments.base import (
    GeometrySpec,
    Instrument,
    InstrumentSpec,
    InstrumentSpecError,
    MaterialSpec,
    Pose,
    SceneHandle,
)
from sim.core.instruments.device_library import DeviceLibrary, DeviceSpec
from sim.core.instruments.registry import create_instruments
from sim.core.result import Err, Ok, Result

__all__ = [
    "ERR_INSTRUMENT_TOPOLOGY_INVALID",
    "SceneTopologyError",
    "SceneAssembly",
    "validate_topology",
    "topological_order",
    "build_scene",
    "instrument_spec_from_device",
    "specs_from_task_instruments",
]


#: 错误目录中的错误码：`attached_parent` 成环或父缺失（Req 20.3）。
ERR_INSTRUMENT_TOPOLOGY_INVALID = "instrument_topology_invalid"


@dataclass(frozen=True)
class SceneTopologyError(object):
    """同轴关系非法的错误对象；`instrument_ids` 给出环路或悬空父所在的器械。"""

    field: str
    message: str
    instrument_ids: Tuple[str, ...] = ()
    code: str = ERR_INSTRUMENT_TOPOLOGY_INVALID

    def as_context(self) -> Dict[str, Any]:
        return {
            "field": self.field,
            "detail": self.message,
            "instrument_ids": list(self.instrument_ids),
        }

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}: {2}".format(self.code, self.field, self.message)


@dataclass(frozen=True)
class SceneAssembly(object):
    """一次成功装配的结果：器械实例 + 最外层优先的构建次序（Req 3.4、20.3）。"""

    instruments: Mapping[str, Instrument] = field(default_factory=dict)
    build_order: Tuple[str, ...] = ()

    def __len__(self) -> int:
        return len(self.instruments)

    def __contains__(self, instrument_id: object) -> bool:
        return instrument_id in self.instruments

    def __iter__(self):
        """按构建次序迭代器械实例。"""
        return iter(self.ordered_instruments())

    def ordered_instruments(self) -> Tuple[Instrument, ...]:
        return tuple(self.instruments[i] for i in self.build_order)

    def get(self, instrument_id: str) -> Optional[Instrument]:
        return self.instruments.get(instrument_id)

    def roots(self) -> Tuple[str, ...]:
        """最外层器械（`attached_parent is None`），保持构建次序。"""
        return tuple(
            i for i in self.build_order if self.instruments[i].attached_parent is None
        )

    def children_of(self, instrument_id: str) -> Tuple[str, ...]:
        """直接位于 `instrument_id` 内部的器械，保持构建次序。"""
        return tuple(
            i
            for i in self.build_order
            if self.instruments[i].attached_parent == instrument_id
        )

    def coaxial_chain(self, instrument_id: str) -> Tuple[str, ...]:
        """从最外层到 `instrument_id` 的同轴链（含自身）。"""
        chain = []  # type: List[str]
        current = instrument_id  # type: Optional[str]
        while current is not None and current in self.instruments:
            chain.append(current)
            current = self.instruments[current].attached_parent
        chain.reverse()
        return tuple(chain)

    def depth_of(self, instrument_id: str) -> int:
        """同轴嵌套深度：最外层为 0，其内的器械依次 +1。"""
        return max(len(self.coaxial_chain(instrument_id)) - 1, 0)

    def publish_states(self) -> Tuple[InstrumentState, ...]:
        """按构建次序收集各器械的状态消息（共享格式，Req 3.5、20.2）。"""
        return tuple(inst.publish_state() for inst in self.ordered_instruments())


# --- 拓扑校验 ---------------------------------------------------------------

def validate_topology(
    specs: Sequence[InstrumentSpec],
) -> Result[Tuple[str, ...], SceneTopologyError]:
    """校验 `attached_parent` 构成无环森林，成功返回最外层优先的拓扑序。

    检查次序固定为「id 唯一 → 父存在 → 无环」，使错误消息尽可能指向根本原因。
    同一层内的相对次序沿用声明次序（稳定排序），便于测试与日志复现。
    """
    parents = {}  # type: Dict[str, Optional[str]]
    order = []  # type: List[str]
    for spec in specs:
        instrument_id = spec.instrument_id
        if instrument_id in parents:
            return Err(
                SceneTopologyError(
                    field="instrument_id",
                    message="器械同轴关系非法：instrument_id {0!r} 在同一场景中重复声明".format(
                        instrument_id
                    ),
                    instrument_ids=(instrument_id,),
                )
            )
        parents[instrument_id] = spec.attached_parent
        order.append(instrument_id)

    for instrument_id in order:
        parent = parents[instrument_id]
        if parent is None:
            continue
        if parent == instrument_id:
            return Err(
                SceneTopologyError(
                    field="attached_parent",
                    message="器械同轴关系非法：环路 {0} → {0}（attached_parent 指向自身）".format(
                        instrument_id
                    ),
                    instrument_ids=(instrument_id,),
                )
            )
        if parent not in parents:
            return Err(
                SceneTopologyError(
                    field="attached_parent",
                    message="器械同轴关系非法：悬空父 {0} 的 attached_parent {1!r} 不存在".format(
                        instrument_id, parent
                    ),
                    instrument_ids=(instrument_id, parent),
                )
            )

    resolved = _stable_topological_order(order, parents)
    if resolved is None:
        cycle = _find_cycle(order, parents)
        return Err(
            SceneTopologyError(
                field="attached_parent",
                message="器械同轴关系非法：环路 {0}".format(" → ".join(cycle)),
                instrument_ids=tuple(cycle[:-1]) if len(cycle) > 1 else tuple(cycle),
            )
        )
    return Ok(resolved)


def topological_order(
    specs: Sequence[InstrumentSpec],
) -> Result[Tuple[str, ...], SceneTopologyError]:
    """`validate_topology` 的别名，语义强调「取构建次序」。"""
    return validate_topology(specs)


def _stable_topological_order(
    order: Sequence[str], parents: Mapping[str, Optional[str]]
) -> Optional[Tuple[str, ...]]:
    """父先于子的稳定拓扑序；存在环时返回 `None`（此时前置检查已确认父都存在）。"""
    placed = set()  # type: set
    result = []  # type: List[str]
    remaining = list(order)
    while remaining:
        progressed = False
        pending = []  # type: List[str]
        for instrument_id in remaining:
            parent = parents[instrument_id]
            if parent is None or parent in placed:
                result.append(instrument_id)
                placed.add(instrument_id)
                progressed = True
            else:
                pending.append(instrument_id)
        if not progressed:
            return None
        remaining = pending
    return tuple(result)


def _find_cycle(
    order: Sequence[str], parents: Mapping[str, Optional[str]]
) -> Tuple[str, ...]:
    """沿 `attached_parent` 上溯找出一条环路，用于可读错误消息。"""
    for start in order:
        seen = []  # type: List[str]
        seen_set = set()  # type: set
        current = start  # type: Optional[str]
        while current is not None:
            if current in seen_set:
                loop = seen[seen.index(current):]
                return tuple(loop + [current])
            seen.append(current)
            seen_set.add(current)
            current = parents.get(current)
    return tuple()


# --- 场景装配 ---------------------------------------------------------------

def build_scene(
    specs: Sequence[InstrumentSpec], scene: SceneHandle
) -> Result[SceneAssembly, Any]:
    """校验规格与拓扑后按最外层优先的次序装配全部器械。

    任一环节失败即**拒绝构建整个场景**（错误目录中 `instrument_topology_invalid` 的处理
    策略），不留下半成品：规格错误以 `InstrumentSpecError` 返回，拓扑错误以
    `SceneTopologyError` 返回，两者都带 `code` / `field` / `as_context()`。
    """
    spec_list = list(specs)
    if not spec_list:
        return Ok(SceneAssembly(instruments={}, build_order=()))

    topo = validate_topology(spec_list)
    if topo.is_err:
        return Err(topo.error)

    created = create_instruments(spec_list)
    if created.is_err:
        return Err(created.error)

    instruments = dict((inst.instrument_id, inst) for inst in created.value)
    for instrument_id in topo.value:
        instruments[instrument_id].build(scene)
    return Ok(SceneAssembly(instruments=instruments, build_order=topo.value))


# --- Device_Library → InstrumentSpec 桥接 -----------------------------------

def instrument_spec_from_device(
    device: DeviceSpec,
    instrument_id: str,
    initial_pose: Optional[Pose] = None,
    attached_parent: Optional[str] = None,
) -> Result[InstrumentSpec, InstrumentSpecError]:
    """把型号「出厂参数」+ 场景内标识合成一份 `InstrumentSpec`（Req 20.4）。

    `inner_diameter_mm` 是型号文件的可选字段，缺省视为实心（导丝）。
    """
    spec = InstrumentSpec(
        instrument_id=instrument_id,
        instrument_type=device.instrument_type,
        geometry_spec=GeometrySpec(
            length_mm=device.length_mm,
            outer_diameter_mm=device.outer_diameter_mm,
            inner_diameter_mm=float(device.geometry_spec.get("inner_diameter_mm", 0.0) or 0.0),
            num_edges=device.num_edges,
        ),
        material_spec=MaterialSpec(
            young_modulus_mpa=device.young_modulus_mpa,
            poisson_ratio=device.poisson_ratio,
            torsion_stiffness=device.torsion_stiffness,
        ),
        initial_pose=initial_pose if initial_pose is not None else Pose.identity(),
        attached_parent=attached_parent,
    )
    res = spec.validate()
    if res.is_err:
        return Err(res.error)
    return Ok(spec)


def specs_from_task_instruments(
    refs: Iterable[Any],
    library: DeviceLibrary,
    poses: Optional[Mapping[str, Pose]] = None,
) -> Result[List[InstrumentSpec], Any]:
    """把 Task_Script 的 `instruments` 条目解析成可构建的 `InstrumentSpec` 列表。

    `refs` 中每一项需提供 `device_id` / `instrument_id` / `attached_parent`
    （即 `sim.assessment.task_script.TaskInstrumentRef`）；未知型号以型号库自身的
    `device_spec_invalid` 返回，避免在此重复定义错误码。
    """
    out = []  # type: List[InstrumentSpec]
    for ref in refs:
        found = library.get(ref.device_id)
        if found.is_err:
            return Err(found.error)
        pose = None if poses is None else poses.get(ref.instrument_id)
        res = instrument_spec_from_device(
            found.value,
            instrument_id=ref.instrument_id,
            initial_pose=pose,
            attached_parent=getattr(ref, "attached_parent", None),
        )
        if res.is_err:
            return Err(res.error)
        out.append(res.value)
    return Ok(out)
