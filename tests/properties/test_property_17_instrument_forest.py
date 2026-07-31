"""Feature: cerebro-vr-simulator, Property 17: 器械注册表与同轴森林（任务 6.3）。

design.md「Correctness Properties」原文：

    *对于任意*已注册的 instrument_type 集合（含测试期新注册的类型）与任意 `attached_parent`
    拓扑：合法 InstrumentSpec 通过 schema 校验、缺必填字段或 instrument_type 越界者被拒绝；
    工厂能为每个已注册类型构造实例，其驱动接口调用与发布的状态消息通过同一份共享 schema
    校验；`attached_parent` 构成无环森林时全部实例共存且按拓扑序构建，含环或父不存在时被
    拒绝并给出可读错误；新注册类型不改变 Guidewire 与 Catheter 的既有行为（与基线快照
    逐字段一致）。

**Validates: Requirements 3.4, 20.1, 20.2, 20.3, 20.5**

判据（oracle）按构造已知：

- **拓扑一侧**：`forests()` 只允许「父的下标小于子的下标」，因此生成的图**按构造**是无环
  森林且每个父都存在；随后打乱声明次序，保证被测的拓扑序不是「照抄输入顺序」。
  `broken_graphs()` 在同一片森林上恰好注入一处缺陷（悬空父 / 自环 / 经由祖先回边形成的
  长环），缺陷种类被记录在案，因此「必须被拒绝」这一结论由构造给出。
- **注册表一侧**：`registry_scope()` 内注册一个全新 `Instrument` 子类，注册前后对
  Guidewire / Catheter 各取一次逐字段快照比对（Req 20.5「不改既有文件、不改既有行为」）。

关于消息层枚举的边界（有意为之，不是缺陷）：`sim/bus/schema.INSTRUMENT_TYPES` 预留了
stent / coil / balloon / thrombectomy_device 四个扩展取值并对越界值一律拒绝，而
`base.known_instrument_types()` 允许注册方声明更多取值。因此本文件把新注册类型分两族：
落在预留枚举内的取值，其 `InstrumentState` 必须通过共享 schema 校验；枚举之外的取值，
状态对象的形状（字段集合、tip_index、insertion_mm 口径）仍与 Guidewire 逐字段同构，
只在 `instrument_type` 这一个字段上被消息层拒绝——断言精确落在这一处，
使「共享同一份状态格式」与「消息层枚举把关」两件事都被钉住。

单位遵循 mm–N–s（`sim/core/units.py`）：长度 mm、杨氏模量 MPa、扭转刚度 N·mm²。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from sim.bus.schema import ACTIVE_INSTRUMENT_TYPES, INSTRUMENT_TYPES, InstrumentState
from sim.core import scene_builder
from sim.core.instruments import registry
from sim.core.instruments.base import (
    GeometrySpec,
    Instrument,
    InstrumentSpec,
    MaterialSpec,
    Pose,
    SceneHandle,
    known_instrument_types,
)
from sim.core.instruments.catheter import Catheter
from sim.core.instruments.guidewire import Guidewire
from sim.core.scene_builder import ERR_INSTRUMENT_TOPOLOGY_INVALID
from tests.pbt_settings import MAX_EXAMPLES

pytestmark = pytest.mark.property


# --- 测试替身：记录构建次序的场景句柄 ----------------------------------------

class RecordingScene(SceneHandle):
    """记录 `add_instrument` 调用次序的场景句柄替身，代替真实物理后端（Req 17.2）。"""

    def __init__(self) -> None:
        self.added = []  # type: List[str]

    def add_instrument(self, spec: InstrumentSpec):
        self.added.append(spec.instrument_id)
        return ("node", spec.instrument_id)


# --- 生成器：规格字段 --------------------------------------------------------

MAX_NODES = 6

#: 场景内可用的 instrument_id（唯一性由「按下标取用」保证）。
ID_POOL = tuple("dev_{0}".format(i) for i in range(MAX_NODES))

lengths = st.floats(min_value=1.0, max_value=2000.0, allow_nan=False, allow_infinity=False)
diameters = st.floats(min_value=0.2, max_value=10.0, allow_nan=False, allow_infinity=False)
coords = st.floats(min_value=-200.0, max_value=200.0, allow_nan=False, allow_infinity=False)
drive_steps = st.floats(min_value=-500.0, max_value=500.0, allow_nan=False, allow_infinity=False)
angles = st.floats(min_value=-8.0, max_value=8.0, allow_nan=False, allow_infinity=False)


@st.composite
def geometries(draw) -> GeometrySpec:
    """几何：内径严格小于外径（内径 0 即实心导丝），单元数覆盖 1 的退化边界。"""
    outer = draw(diameters)
    hollow = draw(st.booleans())
    inner = draw(
        st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)
    ) * outer * 0.9 if hollow else 0.0
    return GeometrySpec(
        length_mm=draw(lengths),
        outer_diameter_mm=outer,
        inner_diameter_mm=inner,
        num_edges=draw(st.integers(min_value=1, max_value=12)),
    )


@st.composite
def materials(draw) -> MaterialSpec:
    return MaterialSpec(
        young_modulus_mpa=draw(
            st.floats(min_value=1.0, max_value=2.5e5, allow_nan=False, allow_infinity=False)
        ),
        poisson_ratio=draw(
            st.floats(min_value=0.0, max_value=0.49, allow_nan=False, allow_infinity=False)
        ),
        torsion_stiffness=draw(
            st.floats(min_value=1.0e-2, max_value=1.0e4, allow_nan=False, allow_infinity=False)
        ),
    )


@st.composite
def poses(draw) -> Pose:
    """位姿：位置有限，姿态为归一化四元数（`assert_unit_vector` 容差 1e-4）。"""
    raw = draw(
        st.lists(
            st.floats(min_value=-1.0, max_value=1.0, allow_nan=False, allow_infinity=False),
            min_size=4,
            max_size=4,
        )
    )
    norm = math.sqrt(sum(c * c for c in raw))
    assume(norm > 1.0e-3)
    quat = tuple(c / norm for c in raw)
    return Pose(
        position_mm=(draw(coords), draw(coords), draw(coords)),
        orientation_quat=quat,
    )


@st.composite
def specs(draw, instrument_id: str, attached_parent: Optional[str],
          types: Sequence[str] = ACTIVE_INSTRUMENT_TYPES) -> InstrumentSpec:
    return InstrumentSpec(
        instrument_id=instrument_id,
        instrument_type=draw(st.sampled_from(list(types))),
        geometry_spec=draw(geometries()),
        material_spec=draw(materials()),
        initial_pose=draw(poses()),
        attached_parent=attached_parent,
    )


# --- 生成器：无环森林与被注入缺陷的图 ----------------------------------------

@st.composite
def _parent_indices(draw) -> List[int]:
    """`parents[i] < i`（`-1` 表示最外层）——按构造即无环森林且父恒存在。"""
    count = draw(st.integers(min_value=1, max_value=MAX_NODES))
    return [draw(st.integers(min_value=-1, max_value=i - 1)) for i in range(count)]


def _specs_from_parents(draw, parents: Sequence[int],
                        types: Sequence[str] = ACTIVE_INSTRUMENT_TYPES) -> List[InstrumentSpec]:
    return [
        draw(
            specs(
                instrument_id=ID_POOL[i],
                attached_parent=None if parent < 0 else ID_POOL[parent],
                types=types,
            )
        )
        for i, parent in enumerate(parents)
    ]


@st.composite
def forests(draw, types: Sequence[str] = ACTIVE_INSTRUMENT_TYPES) -> List[InstrumentSpec]:
    """合法同轴森林；声明次序被打乱，避免「拓扑序 == 输入序」的巧合通过。"""
    parents = draw(_parent_indices())
    built = _specs_from_parents(draw, parents, types)
    return list(draw(st.permutations(built)))


@dataclass(frozen=True)
class BrokenGraph(object):
    """一片森林 + 恰好一处被记录在案的拓扑缺陷。"""

    specs: Tuple[InstrumentSpec, ...]
    kind: str
    culprit: str


@st.composite
def broken_graphs(draw) -> BrokenGraph:
    """在合法森林上注入悬空父 / 自环 / 长环之一。"""
    parents = draw(_parent_indices())
    built = _specs_from_parents(draw, parents)
    count = len(built)

    # 有祖先的下标才能构造「回边环」：parents[i] >= 0
    with_ancestor = [i for i in range(count) if parents[i] >= 0]
    kinds = ["dangling_parent", "self_loop"]
    if with_ancestor:
        kinds.append("cycle")
    kind = draw(st.sampled_from(kinds))

    if kind == "dangling_parent":
        victim = draw(st.integers(min_value=0, max_value=count - 1))
        ghost = draw(st.sampled_from(["ghost", "no_such_device", "dev_{0}".format(MAX_NODES)]))
        built[victim] = built[victim].with_parent(ghost)
        culprit = ID_POOL[victim]
    elif kind == "self_loop":
        victim = draw(st.integers(min_value=0, max_value=count - 1))
        built[victim] = built[victim].with_parent(ID_POOL[victim])
        culprit = ID_POOL[victim]
    else:
        child = draw(st.sampled_from(with_ancestor))
        # child 的祖先链（不含自身）：把其中任一祖先的父改指向 child → 形成长度 >= 2 的环
        chain = []  # type: List[int]
        cursor = parents[child]
        while cursor >= 0:
            chain.append(cursor)
            cursor = parents[cursor]
        ancestor = draw(st.sampled_from(chain))
        built[ancestor] = built[ancestor].with_parent(ID_POOL[child])
        culprit = ID_POOL[ancestor]

    shuffled = draw(st.permutations(built))
    return BrokenGraph(specs=tuple(shuffled), kind=kind, culprit=culprit)


# --- 辅助断言 ---------------------------------------------------------------

def _parent_map(spec_list: Sequence[InstrumentSpec]) -> Dict[str, Optional[str]]:
    return dict((s.instrument_id, s.attached_parent) for s in spec_list)


def _drive_and_snapshot(inst: Instrument, moves: Sequence[Tuple[float, float]]) -> Dict[str, object]:
    for dz, dtheta in moves:
        inst.drive(dz, dtheta)
    state = inst.publish_state()
    return {
        "insertion_mm": inst.insertion_mm,
        "rotation_rad": inst.rotation_rad,
        "node_count": state.node_count,
        "tip_index": state.tip_index,
        "state_insertion_mm": state.insertion_mm,
        "nodes_mm": state.nodes_mm,
        "payload_keys": tuple(sorted(state.to_payload())),
    }


# --- 条款 1：注册表查表 / 构造往返（Req 20.1、20.5） -------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(spec_list=forests())
def test_property_17_registry_lookup_and_construction_round_trip(spec_list):
    """工厂能为每个已注册类型构造实例，且实例的类与 `instrument_type` 一一对应。"""
    for spec in spec_list:
        assert spec.validate().is_ok, "按构造合法的规格被拒绝：{0}".format(spec)
        cls = registry.instrument_class_for(spec.instrument_type)
        assert cls is not None
        inst = registry.create_instrument(spec).unwrap()
        # 查表往返：类型名 → 类 → 实例 → 类型名
        assert type(inst) is cls
        assert isinstance(inst, Instrument)
        assert inst.instrument_type == spec.instrument_type
        assert registry.instrument_class_for(inst.instrument_type) is type(inst)
        # 规格原样保存，未被工厂改写
        assert inst.spec == spec
        assert inst.instrument_id == spec.instrument_id
        assert inst.attached_parent == spec.attached_parent
        assert inst.insertion_mm == 0.0 and inst.rotation_rad == 0.0
        assert not inst.is_built

    # 批量构造与逐个构造一致
    batch = registry.create_instruments(spec_list).unwrap()
    assert [i.instrument_id for i in batch] == [s.instrument_id for s in spec_list]


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(spec_list=forests(),
       bogus=st.sampled_from(["", "   ", "laser_saber", "Guidewire", "guidewire ", "x" * 200]))
def test_property_17_out_of_domain_type_and_missing_fields_are_rejected(spec_list, bogus):
    """instrument_type 越界或必填字段缺失 → `Err(device_spec_invalid)`，且工厂不构造实例。"""
    assume(bogus not in known_instrument_types())
    victim = spec_list[0]

    bad_type = InstrumentSpec(
        instrument_id=victim.instrument_id,
        instrument_type=bogus,
        geometry_spec=victim.geometry_spec,
        material_spec=victim.material_spec,
        initial_pose=victim.initial_pose,
    )
    res = bad_type.validate()
    assert res.is_err and res.error.field == "instrument_type"
    assert res.error.code == "device_spec_invalid"
    created = registry.create_instrument(bad_type)
    assert created.is_err and created.error.field == "instrument_type"

    # 必填字段缺失 / 类型错误：instrument_id 空、geometry_spec / material_spec 非法对象
    for field_name, broken in (
        ("instrument_id", InstrumentSpec(
            instrument_id="   ",
            instrument_type=victim.instrument_type,
            geometry_spec=victim.geometry_spec,
            material_spec=victim.material_spec,
        )),
        ("geometry_spec", InstrumentSpec(
            instrument_id=victim.instrument_id,
            instrument_type=victim.instrument_type,
            geometry_spec=None,
            material_spec=victim.material_spec,
        )),
        ("material_spec", InstrumentSpec(
            instrument_id=victim.instrument_id,
            instrument_type=victim.instrument_type,
            geometry_spec=victim.geometry_spec,
            material_spec=None,
        )),
    ):
        out = registry.create_instrument(broken)
        assert out.is_err, "缺字段的规格被接受：{0}".format(field_name)
        assert out.error.field == field_name
        assert out.error.code == "device_spec_invalid"


# --- 条款 2：共享驱动接口与共享状态格式（Req 20.2） --------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    geometry=geometries(),
    pose=poses(),
    material_a=materials(),
    material_b=materials(),
    moves=st.lists(st.tuples(drive_steps, angles), min_size=0, max_size=8),
)
def test_property_17_subtypes_share_one_drive_interface_and_state_format(
    geometry, pose, material_a, material_b, moves
):
    """相同几何 / 位姿下，Guidewire 与 Catheter 的驱动结果与状态消息逐字段一致。"""
    # 导管需要可容纳子器械的管腔；导丝实心 —— 只有这一处几何差异
    solid = GeometrySpec(
        length_mm=geometry.length_mm,
        outer_diameter_mm=geometry.outer_diameter_mm,
        inner_diameter_mm=0.0,
        num_edges=geometry.num_edges,
    )
    hollow = GeometrySpec(
        length_mm=geometry.length_mm,
        outer_diameter_mm=geometry.outer_diameter_mm,
        inner_diameter_mm=geometry.outer_diameter_mm * 0.5,
        num_edges=geometry.num_edges,
    )
    gw = registry.create_instrument(InstrumentSpec(
        instrument_id="gw", instrument_type="guidewire", geometry_spec=solid,
        material_spec=material_a, initial_pose=pose,
    )).unwrap()
    cath = registry.create_instrument(InstrumentSpec(
        instrument_id="cath", instrument_type="catheter", geometry_spec=hollow,
        material_spec=material_b, initial_pose=pose,
    )).unwrap()

    # 两个子类都不覆写共享接口（Req 20.2：一份驱动 + 一份状态格式）
    for cls in (Guidewire, Catheter):
        assert cls.drive is Instrument.drive
        assert cls.publish_state is Instrument.publish_state

    snap_gw = _drive_and_snapshot(gw, moves)
    snap_cath = _drive_and_snapshot(cath, moves)
    assert snap_gw["insertion_mm"] == pytest.approx(snap_cath["insertion_mm"])
    assert snap_gw["rotation_rad"] == pytest.approx(snap_cath["rotation_rad"])
    assert snap_gw["node_count"] == snap_cath["node_count"]
    assert snap_gw["tip_index"] == snap_cath["tip_index"]
    assert snap_gw["payload_keys"] == snap_cath["payload_keys"]
    assert snap_gw["nodes_mm"] == snap_cath["nodes_mm"]

    # 插入长度恒被夹紧在 [0, length_mm]，且与状态消息中的口径一致
    for inst, snap in ((gw, snap_gw), (cath, snap_cath)):
        assert 0.0 <= inst.insertion_mm <= geometry.length_mm + 1.0e-9
        assert snap["state_insertion_mm"] == pytest.approx(inst.insertion_mm)
        state = inst.publish_state()
        assert isinstance(state, InstrumentState)
        assert state.validate().is_ok, "共享状态格式未通过 schema 校验"
        assert state.node_count == geometry.node_count
        assert state.tip_index == geometry.node_count - 1


# --- 条款 3：无环森林被接受且父先于子构建（Req 3.4、20.3） ------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(spec_list=forests())
def test_property_17_forest_is_accepted_and_built_parent_before_child(spec_list):
    """森林拓扑 → 全部实例共存、按拓扑序构建，外层严格先于内层。"""
    scene = RecordingScene()
    assembly = scene_builder.build_scene(spec_list, scene).unwrap()

    ids = [s.instrument_id for s in spec_list]
    assert len(assembly) == len(ids)
    assert sorted(assembly.build_order) == sorted(ids)
    assert scene.added == list(assembly.build_order), "实际构建次序与声明的拓扑序不一致"

    position = dict((name, i) for i, name in enumerate(assembly.build_order))
    parents = _parent_map(spec_list)
    for name, parent in parents.items():
        if parent is not None:
            assert position[parent] < position[name], "子器械 {0} 先于外层 {1} 构建".format(
                name, parent
            )
        else:
            assert name in assembly.roots()
        # 同轴链自最外层起、以自身结尾，深度等于链长 - 1
        chain = assembly.coaxial_chain(name)
        assert chain[-1] == name and parents[chain[0]] is None
        assert assembly.depth_of(name) == len(chain) - 1
        assert all(position[chain[i]] < position[chain[i + 1]] for i in range(len(chain) - 1))

    # 全部实例共存且已构建，状态消息共享同一份 schema
    assert all(inst.is_built for inst in assembly)
    states = assembly.publish_states()
    assert [s.instrument_id for s in states] == list(assembly.build_order)
    assert all(s.validate().is_ok for s in states)

    # `validate_topology` 与 `build_scene` 给出同一个次序
    assert scene_builder.validate_topology(spec_list).unwrap() == assembly.build_order


# --- 条款 4：含环或悬空父被拒绝且什么都不构建（Req 20.3） -------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(graph=broken_graphs())
def test_property_17_cyclic_or_dangling_graph_is_rejected_and_builds_nothing(graph):
    """悬空父 / 自环 / 长环一律以 `instrument_topology_invalid` 拒绝整个场景。"""
    scene = RecordingScene()
    res = scene_builder.build_scene(list(graph.specs), scene)

    assert res.is_err, "含 {0} 缺陷的拓扑被接受".format(graph.kind)
    error = res.error
    assert error.code == ERR_INSTRUMENT_TOPOLOGY_INVALID
    assert error.field == "attached_parent"
    assert error.message.strip(), "错误必须给出可读原因"
    assert "器械同轴关系非法" in error.message
    assert error.instrument_ids, "错误必须指出涉事器械"
    context = error.as_context()
    assert context["field"] == "attached_parent" and context["instrument_ids"]

    # 拒绝即整体拒绝：场景里不留半成品
    assert scene.added == []
    # 拓扑校验与场景构建结论一致
    assert scene_builder.validate_topology(list(graph.specs)).is_err

    if graph.kind == "dangling_parent":
        parents = _parent_map(graph.specs)
        assert parents[graph.culprit] not in parents
        assert graph.culprit in error.instrument_ids
    else:
        assert graph.culprit in error.instrument_ids or "→" in error.message


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(spec_list=forests(), index=st.integers(min_value=0, max_value=MAX_NODES - 1))
def test_property_17_duplicate_instrument_id_is_rejected(spec_list, index):
    """`instrument_id` 在同一场景内必须唯一（森林的前提条件）。"""
    victim = spec_list[index % len(spec_list)]
    scene = RecordingScene()
    res = scene_builder.build_scene(list(spec_list) + [victim.with_parent(None)], scene)
    assert res.is_err and res.error.code == ERR_INSTRUMENT_TOPOLOGY_INVALID
    assert res.error.field == "instrument_id"
    assert victim.instrument_id in res.error.instrument_ids
    assert scene.added == []


# --- 条款 5：新注册类型扩展取值域且不改既有行为（Req 20.5） ------------------

#: 消息层预留取值（其状态消息必须通过共享 schema）与枚举之外的全新取值。
_RESERVED_NEW_TYPES = tuple(t for t in INSTRUMENT_TYPES if t not in ACTIVE_INSTRUMENT_TYPES)
_NOVEL_NEW_TYPES = ("microcatheter", "flow_diverter", "aspiration_pump")


def _extension_class(type_name: str):
    """按 Req 20.5 的扩展契约新增一个器械子类：只实现 `build`，其余全部继承。"""

    class Extension(Instrument):
        def build(self, scene: SceneHandle) -> None:
            self._scene_node = scene.add_instrument(self.spec)
            self.mark_built()

    Extension.__name__ = "Ext_{0}".format(type_name)
    return Extension


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    new_type=st.sampled_from(_RESERVED_NEW_TYPES + _NOVEL_NEW_TYPES),
    spec_list=forests(),
    moves=st.lists(st.tuples(drive_steps, angles), min_size=0, max_size=6),
)
def test_property_17_new_registration_extends_domain_without_changing_existing_types(
    new_type, spec_list, moves
):
    """注册全新 instrument_type 扩展取值域、参与同轴森林，且既有类型行为逐字段不变。"""
    baseline_geometry = spec_list[0].geometry_spec
    baseline_material = spec_list[0].material_spec
    baseline_pose = spec_list[0].initial_pose

    def baseline_spec(type_name: str, instrument_id: str,
                      parent: Optional[str] = None) -> InstrumentSpec:
        geometry = baseline_geometry
        if type_name == "catheter":
            geometry = GeometrySpec(
                length_mm=baseline_geometry.length_mm,
                outer_diameter_mm=baseline_geometry.outer_diameter_mm,
                inner_diameter_mm=baseline_geometry.outer_diameter_mm * 0.5,
                num_edges=baseline_geometry.num_edges,
            )
        return InstrumentSpec(
            instrument_id=instrument_id,
            instrument_type=type_name,
            geometry_spec=geometry,
            material_spec=baseline_material,
            initial_pose=baseline_pose,
            attached_parent=parent,
        )

    def existing_snapshots() -> Dict[str, Dict[str, object]]:
        out = {}
        for type_name in ACTIVE_INSTRUMENT_TYPES:
            inst = registry.create_instrument(baseline_spec(type_name, "base")).unwrap()
            snap = _drive_and_snapshot(inst, moves)
            snap["class"] = type(inst)
            snap["payload"] = inst.publish_state().to_payload()
            out[type_name] = snap
        return out

    before = existing_snapshots()
    known_before = known_instrument_types()
    assert new_type not in registry.registered_instrument_types()
    # 枚举之外的全新取值在注册前不属于合法取值域
    if new_type in _NOVEL_NEW_TYPES:
        assert new_type not in known_before
        assert baseline_spec(new_type, "ext").validate().is_err
    # 预留取值虽在消息层枚举内，但未注册前工厂仍无法构造
    assert registry.create_instrument(baseline_spec(new_type, "ext")).is_err

    with registry.registry_scope():
        cls = registry.register_instrument(new_type)(_extension_class(new_type))

        # 取值域被扩展，工厂查表可用
        assert new_type in known_instrument_types()
        assert new_type in registry.registered_instrument_types()
        assert registry.instrument_class_for(new_type) is cls
        ext_spec = baseline_spec(new_type, "ext")
        assert ext_spec.validate().is_ok
        ext = registry.create_instrument(ext_spec).unwrap()
        assert type(ext) is cls and isinstance(ext, Instrument)

        # 新类型共享同一份驱动接口与状态格式（一行驱动代码都不必再写）
        gw = registry.create_instrument(baseline_spec("guidewire", "gw")).unwrap()
        snap_ext = _drive_and_snapshot(ext, moves)
        snap_gw = _drive_and_snapshot(gw, moves)
        for key in ("insertion_mm", "rotation_rad", "node_count", "tip_index", "payload_keys"):
            assert snap_ext[key] == snap_gw[key], "新类型的 {0} 与既有类型不一致".format(key)
        state = ext.publish_state()
        assert isinstance(state, InstrumentState)
        res = state.validate()
        if new_type in INSTRUMENT_TYPES:
            assert res.is_ok, "预留取值的状态消息未通过共享 schema：{0}".format(
                res.error if res.is_err else ""
            )
        else:
            # 消息层枚举有意把关：仅 instrument_type 一个字段被拒，其余口径与既有类型同构
            assert res.is_err and res.error.field == "instrument_type"

        # 新类型可作为同轴森林的一员被装配（既可当外层也可当内层）
        scene = RecordingScene()
        assembly = scene_builder.build_scene(
            [
                baseline_spec("guidewire", "gw_inner", parent="ext_outer"),
                baseline_spec(new_type, "ext_outer"),
            ],
            scene,
        ).unwrap()
        assert scene.added == ["ext_outer", "gw_inner"] == list(assembly.build_order)
        assert assembly.roots() == ("ext_outer",)
        assert assembly.children_of("ext_outer") == ("gw_inner",)

        # 既有类型的行为在新注册之后逐字段不变（Req 20.5）
        during = existing_snapshots()
        assert during == before

    # 作用域退出后取值域回到注册前，既有类型仍未被扰动
    assert new_type not in registry.registered_instrument_types()
    assert known_instrument_types() == known_before
    assert existing_snapshots() == before
    assert registry.instrument_class_for("guidewire") is Guidewire
    assert registry.instrument_class_for("catheter") is Catheter
