"""Instrument 抽象、Spec 与注册表（任务 6.1，Req 20.1、20.2、20.5）。"""

from __future__ import annotations

import math

import pytest

from sim.bus.schema import INSTRUMENT_TYPES, InstrumentState
from sim.core.instruments import base, registry
from sim.core.instruments.base import (
    GeometrySpec,
    Instrument,
    InstrumentSpec,
    MaterialSpec,
    Pose,
)


def make_geometry(**overrides) -> GeometrySpec:
    kwargs = dict(length_mm=1800.0, outer_diameter_mm=0.89, inner_diameter_mm=0.0, num_edges=30)
    kwargs.update(overrides)
    return GeometrySpec(**kwargs)


def make_material(**overrides) -> MaterialSpec:
    kwargs = dict(young_modulus_mpa=2.0e5, poisson_ratio=0.3, torsion_stiffness=1.0e3)
    kwargs.update(overrides)
    return MaterialSpec(**kwargs)


def make_spec(**overrides) -> InstrumentSpec:
    kwargs = dict(
        instrument_id="gw-01",
        instrument_type="guidewire",
        geometry_spec=make_geometry(),
        material_spec=make_material(),
        initial_pose=Pose(position_mm=(0.0, 0.0, 0.0)),
        attached_parent=None,
    )
    kwargs.update(overrides)
    return InstrumentSpec(**kwargs)


class DummyInstrument(Instrument):
    """测试用最小子类：只记录 build 调用，其余行为全部来自抽象基类。"""

    def __init__(self, spec: InstrumentSpec) -> None:
        super().__init__(spec)
        self.built_with = None

    def build(self, scene) -> None:
        self.built_with = scene
        self.mark_built()


@pytest.fixture()
def scoped_registry():
    with registry.registry_scope() as reg:
        yield reg


class TestSpecValidation:
    def test_valid_spec_passes(self):
        assert make_spec().validate().is_ok

    def test_rejects_empty_instrument_id(self):
        err = make_spec(instrument_id="  ").validate().error
        assert err.code == base.ERR_DEVICE_SPEC_INVALID
        assert err.field == "instrument_id"

    def test_rejects_out_of_domain_instrument_type(self):
        err = make_spec(instrument_type="laser_saber").validate().error
        assert err.field == "instrument_type"
        assert "laser_saber" in err.message

    def test_reserved_future_types_are_in_domain(self):
        # Req 20.5 预留取值：stent / coil / balloon / thrombectomy_device
        for name in ("stent", "coil", "balloon", "thrombectomy_device"):
            assert name in INSTRUMENT_TYPES
            assert make_spec(instrument_type=name).validate().is_ok

    @pytest.mark.parametrize(
        "overrides,expected_field",
        [
            (dict(length_mm=0.0), "geometry_spec.length_mm"),
            (dict(outer_diameter_mm=-0.5), "geometry_spec.outer_diameter_mm"),
            (dict(inner_diameter_mm=0.89), "geometry_spec.inner_diameter_mm"),
            (dict(num_edges=0), "geometry_spec.num_edges"),
            (dict(num_edges=2.5), "geometry_spec.num_edges"),
        ],
    )
    def test_geometry_field_errors_name_the_field(self, overrides, expected_field):
        err = make_spec(geometry_spec=make_geometry(**overrides)).validate().error
        assert err.field == expected_field

    @pytest.mark.parametrize(
        "overrides,expected_field",
        [
            (dict(young_modulus_mpa=0.0), "material_spec.young_modulus_mpa"),
            (dict(poisson_ratio=0.5), "material_spec.poisson_ratio"),
            (dict(torsion_stiffness=-1.0), "material_spec.torsion_stiffness"),
            (dict(young_modulus_mpa=float("nan")), "material_spec.young_modulus_mpa"),
        ],
    )
    def test_material_field_errors_name_the_field(self, overrides, expected_field):
        err = make_spec(material_spec=make_material(**overrides)).validate().error
        assert err.field == expected_field

    def test_rejects_non_unit_quaternion_and_short_position(self):
        bad_quat = make_spec(initial_pose=Pose(orientation_quat=(0.0, 0.0, 0.0, 2.0)))
        assert bad_quat.validate().error.field == "initial_pose.orientation_quat"
        bad_pos = make_spec(initial_pose=Pose(position_mm=(1.0, 2.0)))
        assert bad_pos.validate().error.field == "initial_pose.position_mm"

    def test_rejects_wrong_sub_spec_types(self):
        assert make_spec(geometry_spec=None).validate().error.field == "geometry_spec"
        assert make_spec(material_spec={}).validate().error.field == "material_spec"
        assert make_spec(initial_pose=(0, 0, 0)).validate().error.field == "initial_pose"

    def test_attached_parent_accepts_none_or_non_empty_id(self):
        assert make_spec(attached_parent="cath-01").validate().is_ok
        assert make_spec(attached_parent="").validate().error.field == "attached_parent"

    def test_with_parent_returns_copy(self):
        spec = make_spec()
        child = spec.with_parent("cath-01")
        assert child.attached_parent == "cath-01"
        assert spec.attached_parent is None
        assert child.instrument_id == spec.instrument_id


class TestSharedDriveAndPublish:
    def test_drive_clamps_insertion_to_geometry_length(self):
        inst = DummyInstrument(make_spec(geometry_spec=make_geometry(length_mm=100.0)))
        inst.drive(30.0, 0.0)
        assert inst.insertion_mm == pytest.approx(30.0)
        inst.drive(500.0, 0.0)
        assert inst.insertion_mm == pytest.approx(100.0)
        inst.drive(-1000.0, 0.0)
        assert inst.insertion_mm == pytest.approx(0.0)

    def test_drive_accumulates_rotation(self):
        inst = DummyInstrument(make_spec())
        inst.drive(0.0, math.pi / 2)
        inst.drive(0.0, -math.pi)
        assert inst.rotation_rad == pytest.approx(-math.pi / 2)

    def test_drive_rejects_non_finite_increments(self):
        inst = DummyInstrument(make_spec())
        with pytest.raises(Exception):
            inst.drive(float("nan"), 0.0)

    def test_publish_state_matches_shared_schema(self):
        inst = DummyInstrument(make_spec(geometry_spec=make_geometry(num_edges=4)))
        inst.drive(40.0, 0.0)
        state = inst.publish_state()
        assert isinstance(state, InstrumentState)
        assert state.validate().is_ok
        assert state.node_count == 5
        assert state.tip_index == 4
        assert state.insertion_mm == pytest.approx(40.0)
        # 默认占位形状沿 +z 均分插入长度
        assert state.nodes_mm[-1] == pytest.approx(40.0, abs=1e-3)

    def test_backend_written_nodes_are_published(self):
        inst = DummyInstrument(make_spec())
        inst.set_nodes_mm([0.0, 0.0, 0.0, 1.0, 2.0, 3.0])
        state = inst.publish_state()
        assert state.node_count == 2
        assert state.tip_index == 1
        assert state.validate().is_ok

    def test_set_nodes_rejects_ragged_input(self):
        inst = DummyInstrument(make_spec())
        with pytest.raises(Exception):
            inst.set_nodes_mm([0.0, 1.0])

    def test_on_deployment_is_ignored_by_default(self):
        from sim.bus.schema import DeploymentEvent

        inst = DummyInstrument(make_spec())
        ev = DeploymentEvent(instrument_id="gw-01", deployment_kind="release", trigger_time=1.0)
        assert inst.on_deployment(ev) is None

    def test_build_receives_scene_and_marks_built(self):
        inst = DummyInstrument(make_spec())
        assert inst.is_built is False
        sentinel = object()
        inst.build(sentinel)
        assert inst.built_with is sentinel and inst.is_built is True

    def test_instrument_cannot_be_instantiated_without_build(self):
        with pytest.raises(TypeError):
            Instrument(make_spec())  # type: ignore[abstract]

    def test_constructor_rejects_invalid_spec(self):
        with pytest.raises(ValueError):
            DummyInstrument(make_spec(instrument_id=""))

    def test_pose_forward_axis_follows_orientation(self):
        # 绕 y 轴 +90°：局部 +z → 全局 +x
        s = math.sin(math.pi / 4)
        pose = Pose(orientation_quat=(0.0, s, 0.0, math.cos(math.pi / 4)))
        axis = pose.forward_axis()
        assert axis[0] == pytest.approx(1.0, abs=1e-9)
        assert axis[1] == pytest.approx(0.0, abs=1e-9)
        assert axis[2] == pytest.approx(0.0, abs=1e-9)


class TestRegistryAndFactory:
    def test_register_and_construct_by_type(self, scoped_registry):
        @registry.register_instrument("stent")
        class Stent(DummyInstrument):
            pass

        assert scoped_registry["stent"] is Stent
        assert "stent" in registry.registered_instrument_types()
        res = registry.create_instrument(make_spec(instrument_type="stent"))
        assert res.is_ok and isinstance(res.value, Stent)
        assert res.value.instrument_type == "stent"

    def test_registering_brand_new_type_extends_spec_domain(self, scoped_registry):
        # Req 20.5：只新增模块即可扩展，base.py / registry.py 无需改动
        novel = "flow_diverter"
        assert novel not in INSTRUMENT_TYPES
        assert make_spec(instrument_type=novel).validate().is_err

        @registry.register_instrument(novel)
        class FlowDiverter(DummyInstrument):
            pass

        assert novel in base.known_instrument_types()
        res = registry.create_instrument(make_spec(instrument_type=novel))
        assert res.is_ok and isinstance(res.value, FlowDiverter)

    def test_registry_scope_restores_snapshot(self):
        with registry.registry_scope():
            @registry.register_instrument("coil")
            class Coil(DummyInstrument):
                pass

            assert "coil" in registry.INSTRUMENT_REGISTRY
        assert "coil" not in registry.INSTRUMENT_REGISTRY
        assert "coil" not in base.declared_instrument_types()

    def test_unregistered_type_is_rejected_by_factory(self, scoped_registry):
        registry.unregister_instrument("balloon")
        res = registry.create_instrument(make_spec(instrument_type="balloon"))
        assert res.is_err
        assert res.error.field == "instrument_type"
        assert res.error.code == base.ERR_DEVICE_SPEC_INVALID

    def test_factory_propagates_spec_errors(self, scoped_registry):
        @registry.register_instrument("stent")
        class Stent(DummyInstrument):
            pass

        res = registry.create_instrument(
            make_spec(instrument_type="stent", geometry_spec=make_geometry(length_mm=-1.0))
        )
        assert res.is_err and res.error.field == "geometry_spec.length_mm"

    def test_duplicate_registration_is_idempotent_for_same_class(self, scoped_registry):
        @registry.register_instrument("stent")
        class Stent(DummyInstrument):
            pass

        registry.register_instrument("stent")(Stent)
        assert registry.instrument_class_for("stent") is Stent

    def test_conflicting_registration_raises(self, scoped_registry):
        @registry.register_instrument("stent")
        class Stent(DummyInstrument):
            pass

        with pytest.raises(registry.InstrumentRegistryError):
            @registry.register_instrument("stent")
            class OtherStent(DummyInstrument):
                pass

    def test_registering_non_instrument_raises(self, scoped_registry):
        with pytest.raises(registry.InstrumentRegistryError):
            @registry.register_instrument("stent")
            class NotAnInstrument(object):
                pass

    def test_create_instruments_supports_coaxial_coexistence(self, scoped_registry):
        @registry.register_instrument("stent")
        class Stent(DummyInstrument):
            pass

        specs = [
            make_spec(instrument_id="stent-01", instrument_type="stent"),
            make_spec(instrument_id="stent-02", instrument_type="stent", attached_parent="stent-01"),
        ]
        res = registry.create_instruments(specs)
        assert res.is_ok and len(res.value) == 2
        assert [i.attached_parent for i in res.value] == [None, "stent-01"]

    def test_create_instruments_returns_first_error(self, scoped_registry):
        res = registry.create_instruments([make_spec(instrument_type="not_a_type")])
        assert res.is_err and res.error.field == "instrument_type"
