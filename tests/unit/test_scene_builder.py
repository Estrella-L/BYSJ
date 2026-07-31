"""Guidewire / Catheter 与同轴场景构建（任务 6.2，Req 3.4、20.2、20.3）。"""

from __future__ import annotations

import math

import pytest

from sim.bus.schema import InstrumentState
from sim.core import scene_builder
from sim.core.instruments import registry
from sim.core.instruments.base import (
    GeometrySpec,
    Instrument,
    InstrumentSpec,
    MaterialSpec,
    Pose,
    SceneHandle,
)
from sim.core.instruments.catheter import Catheter
from sim.core.instruments.device_library import load_device_library
from sim.core.instruments.guidewire import Guidewire
from sim.core.scene_builder import ERR_INSTRUMENT_TOPOLOGY_INVALID


class RecordingScene(SceneHandle):
    """测试替身：记录 `add_instrument` 的调用次序，代替真实物理后端。"""

    def __init__(self) -> None:
        self.added = []

    def add_instrument(self, spec: InstrumentSpec):
        self.added.append(spec.instrument_id)
        return ("node", spec.instrument_id)


def guidewire_spec(instrument_id="gw_1", attached_parent=None, **overrides) -> InstrumentSpec:
    kwargs = dict(
        instrument_id=instrument_id,
        instrument_type="guidewire",
        geometry_spec=GeometrySpec(
            length_mm=1500.0, outer_diameter_mm=0.89, inner_diameter_mm=0.0, num_edges=10
        ),
        material_spec=MaterialSpec(
            young_modulus_mpa=1.7e5, poisson_ratio=0.3, torsion_stiffness=1.0e3
        ),
        initial_pose=Pose.identity(),
        attached_parent=attached_parent,
    )
    kwargs.update(overrides)
    return InstrumentSpec(**kwargs)


def catheter_spec(instrument_id="cath_1", attached_parent=None, **overrides) -> InstrumentSpec:
    kwargs = dict(
        instrument_id=instrument_id,
        instrument_type="catheter",
        geometry_spec=GeometrySpec(
            length_mm=1000.0, outer_diameter_mm=1.67, inner_diameter_mm=1.35, num_edges=10
        ),
        material_spec=MaterialSpec(
            young_modulus_mpa=7.0e2, poisson_ratio=0.4, torsion_stiffness=1.0e2
        ),
        initial_pose=Pose.identity(),
        attached_parent=attached_parent,
    )
    kwargs.update(overrides)
    return InstrumentSpec(**kwargs)


class TestRegistrationAndSharedBehaviour:
    def test_both_types_are_registered_once(self):
        assert registry.instrument_class_for("guidewire") is Guidewire
        assert registry.instrument_class_for("catheter") is Catheter

    def test_factory_builds_concrete_subclasses(self):
        gw = registry.create_instrument(guidewire_spec()).unwrap()
        cath = registry.create_instrument(catheter_spec()).unwrap()
        assert isinstance(gw, Guidewire) and isinstance(cath, Catheter)
        assert isinstance(gw, Instrument) and isinstance(cath, Instrument)

    def test_drive_and_publish_come_from_the_shared_base(self):
        # Req 20.2：两个子类都不覆写 drive / publish_state
        for cls in (Guidewire, Catheter):
            assert "drive" not in vars(cls)
            assert "publish_state" not in vars(cls)
            assert cls.drive is Instrument.drive
            assert cls.publish_state is Instrument.publish_state

    def test_shared_drive_semantics_identical_for_both(self):
        gw = Guidewire(guidewire_spec(geometry_spec=GeometrySpec(
            length_mm=100.0, outer_diameter_mm=0.89, num_edges=4
        )))
        cath = Catheter(catheter_spec(geometry_spec=GeometrySpec(
            length_mm=100.0, outer_diameter_mm=1.67, inner_diameter_mm=1.35, num_edges=4
        )))
        for inst in (gw, cath):
            inst.drive(30.0, math.pi / 2)
            inst.drive(500.0, -math.pi)
        assert gw.insertion_mm == pytest.approx(cath.insertion_mm) == pytest.approx(100.0)
        assert gw.rotation_rad == pytest.approx(cath.rotation_rad)

    def test_published_state_shares_one_schema(self):
        gw = Guidewire(guidewire_spec())
        cath = Catheter(catheter_spec())
        gw.drive(50.0, 0.0)
        cath.drive(50.0, 0.0)
        for inst, expected_type in ((gw, "guidewire"), (cath, "catheter")):
            state = inst.publish_state()
            assert isinstance(state, InstrumentState)
            assert state.validate().is_ok
            assert state.instrument_type == expected_type
            assert state.node_count == 11 and state.tip_index == 10
            assert state.insertion_mm == pytest.approx(50.0)

    def test_build_records_scene_node(self):
        scene = RecordingScene()
        gw = Guidewire(guidewire_spec())
        assert gw.scene_node is None
        gw.build(scene)
        assert gw.is_built and gw.scene_node == ("node", "gw_1")
        assert scene.added == ["gw_1"]

    def test_catheter_exposes_lumen_diameter(self):
        assert Catheter(catheter_spec()).lumen_diameter_mm == pytest.approx(1.35)


class TestTopologyValidation:
    def test_forest_is_accepted_and_ordered_outermost_first(self):
        specs = [guidewire_spec(attached_parent="cath_1"), catheter_spec()]
        order = scene_builder.validate_topology(specs).unwrap()
        assert order == ("cath_1", "gw_1")

    def test_deep_chain_is_ordered_by_containment(self):
        specs = [
            guidewire_spec(attached_parent="cath_1"),
            catheter_spec(instrument_id="cath_1", attached_parent="sheath_1"),
            catheter_spec(instrument_id="sheath_1"),
        ]
        assert scene_builder.validate_topology(specs).unwrap() == (
            "sheath_1",
            "cath_1",
            "gw_1",
        )

    def test_multiple_roots_keep_declaration_order(self):
        specs = [catheter_spec(instrument_id="cath_b"), catheter_spec(instrument_id="cath_a")]
        assert scene_builder.topological_order(specs).unwrap() == ("cath_b", "cath_a")

    def test_missing_parent_is_rejected(self):
        res = scene_builder.validate_topology([guidewire_spec(attached_parent="ghost")])
        assert res.is_err
        assert res.error.code == ERR_INSTRUMENT_TOPOLOGY_INVALID
        assert res.error.field == "attached_parent"
        assert "ghost" in res.error.message
        assert "gw_1" in res.error.instrument_ids

    def test_self_parent_is_rejected(self):
        res = scene_builder.validate_topology([guidewire_spec(attached_parent="gw_1")])
        assert res.is_err and res.error.code == ERR_INSTRUMENT_TOPOLOGY_INVALID
        assert "gw_1" in res.error.message

    def test_two_node_cycle_is_rejected(self):
        specs = [
            guidewire_spec(attached_parent="cath_1"),
            catheter_spec(instrument_id="cath_1", attached_parent="gw_1"),
        ]
        res = scene_builder.validate_topology(specs)
        assert res.is_err and res.error.code == ERR_INSTRUMENT_TOPOLOGY_INVALID
        assert set(res.error.instrument_ids) == {"gw_1", "cath_1"}

    def test_longer_cycle_is_rejected_with_readable_message(self):
        specs = [
            catheter_spec(instrument_id="a", attached_parent="c"),
            catheter_spec(instrument_id="b", attached_parent="a"),
            catheter_spec(instrument_id="c", attached_parent="b"),
        ]
        res = scene_builder.validate_topology(specs)
        assert res.is_err and "→" in res.error.message
        assert res.error.as_context()["instrument_ids"]

    def test_cycle_alongside_valid_tree_is_still_rejected(self):
        specs = [
            catheter_spec(instrument_id="cath_1"),
            guidewire_spec(attached_parent="cath_1"),
            catheter_spec(instrument_id="x", attached_parent="y"),
            catheter_spec(instrument_id="y", attached_parent="x"),
        ]
        assert scene_builder.validate_topology(specs).is_err

    def test_duplicate_instrument_id_is_rejected(self):
        specs = [catheter_spec(), catheter_spec()]
        res = scene_builder.validate_topology(specs)
        assert res.is_err and res.error.field == "instrument_id"

    def test_empty_scene_is_valid(self):
        assert scene_builder.validate_topology([]).unwrap() == ()


class TestBuildScene:
    def test_builds_in_topological_order(self):
        scene = RecordingScene()
        specs = [guidewire_spec(attached_parent="cath_1"), catheter_spec()]
        assembly = scene_builder.build_scene(specs, scene).unwrap()
        assert scene.added == ["cath_1", "gw_1"]
        assert assembly.build_order == ("cath_1", "gw_1")
        assert all(inst.is_built for inst in assembly)

    def test_coexistence_and_containment_queries(self):
        scene = RecordingScene()
        specs = [
            guidewire_spec(attached_parent="cath_1"),
            catheter_spec(instrument_id="cath_1", attached_parent="sheath_1"),
            catheter_spec(instrument_id="sheath_1"),
        ]
        assembly = scene_builder.build_scene(specs, scene).unwrap()
        assert len(assembly) == 3 and "gw_1" in assembly
        assert assembly.roots() == ("sheath_1",)
        assert assembly.children_of("cath_1") == ("gw_1",)
        assert assembly.coaxial_chain("gw_1") == ("sheath_1", "cath_1", "gw_1")
        assert assembly.depth_of("sheath_1") == 0 and assembly.depth_of("gw_1") == 2

    def test_instruments_are_driven_independently(self):
        scene = RecordingScene()
        specs = [guidewire_spec(attached_parent="cath_1"), catheter_spec()]
        assembly = scene_builder.build_scene(specs, scene).unwrap()
        assembly.get("gw_1").drive(120.0, 0.0)
        assert assembly.get("gw_1").insertion_mm == pytest.approx(120.0)
        assert assembly.get("cath_1").insertion_mm == pytest.approx(0.0)
        states = assembly.publish_states()
        assert [s.instrument_id for s in states] == ["cath_1", "gw_1"]
        assert all(s.validate().is_ok for s in states)

    def test_illegal_topology_builds_nothing(self):
        scene = RecordingScene()
        specs = [guidewire_spec(attached_parent="ghost"), catheter_spec()]
        res = scene_builder.build_scene(specs, scene)
        assert res.is_err and res.error.code == ERR_INSTRUMENT_TOPOLOGY_INVALID
        assert scene.added == []

    def test_invalid_spec_is_reported_as_device_spec_invalid(self):
        scene = RecordingScene()
        bad = guidewire_spec(instrument_type="laser_saber")
        res = scene_builder.build_scene([bad], scene)
        assert res.is_err and res.error.field == "instrument_type"
        assert scene.added == []

    def test_empty_scene_yields_empty_assembly(self):
        assembly = scene_builder.build_scene([], RecordingScene()).unwrap()
        assert len(assembly) == 0 and assembly.build_order == ()


DEVICE_DIR = "data/devices"


def builtin_library(repo_root):
    return load_device_library(str(repo_root / DEVICE_DIR))


class TestDeviceLibraryBridge:
    def test_builds_scene_from_device_library_and_task_refs(self, repo_root):
        from sim.assessment.task_script import DEFAULT_INSTRUMENTS

        library = builtin_library(repo_root)
        specs = scene_builder.specs_from_task_instruments(
            DEFAULT_INSTRUMENTS, library
        ).unwrap()
        assert [s.instrument_id for s in specs] == ["gw_1", "cath_1"]
        assert [s.instrument_type for s in specs] == ["guidewire", "catheter"]

        scene = RecordingScene()
        assembly = scene_builder.build_scene(specs, scene).unwrap()
        # 导丝声明 attached_parent=cath_1 → 导管（外层）先构建
        assert scene.added == ["cath_1", "gw_1"]
        assert isinstance(assembly.get("gw_1"), Guidewire)
        assert isinstance(assembly.get("cath_1"), Catheter)
        assert assembly.get("cath_1").lumen_diameter_mm == pytest.approx(1.35)
        assert assembly.get("gw_1").spec.geometry_spec.inner_diameter_mm == pytest.approx(0.0)
        assert assembly.get("gw_1").spec.geometry_spec.length_mm == pytest.approx(1500.0)

    def test_unknown_device_id_is_rejected(self, repo_root):
        from sim.assessment.task_script import TaskInstrumentRef

        library = builtin_library(repo_root)
        res = scene_builder.specs_from_task_instruments(
            [TaskInstrumentRef(device_id="no_such_device", instrument_id="gw_1")], library
        )
        assert res.is_err and res.error.code == "device_spec_invalid"

    def test_initial_pose_override_is_applied(self, repo_root):
        library = builtin_library(repo_root)
        device = library.get("terumo_radifocus_035").unwrap()
        pose = Pose(position_mm=(1.0, 2.0, 3.0))
        spec = scene_builder.instrument_spec_from_device(
            device, instrument_id="gw_1", initial_pose=pose, attached_parent="cath_1"
        ).unwrap()
        assert spec.initial_pose.position_mm == (1.0, 2.0, 3.0)
        assert spec.attached_parent == "cath_1"
