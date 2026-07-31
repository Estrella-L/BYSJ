"""`KinematicStubBackend` 单元测试（Req 3.3、3.5、4.2、4.3、5.5、17.4、17.5）。

覆盖点：沿 Centerline 的解析推进、边界条件在下一 tick 生效、每 tick 一帧状态、
「尖端到壁距离 < 半径导出阈值」的接触合成、无穿透、快照往返、降级等级改节点数，
以及「不依赖 SOFA / ZMQ」这条硬约束。
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from sim.core.backend import (
    LEVEL_BASELINE,
    LEVEL_FEWER_NODES,
    LEVEL_FLOOR,
    PhysicsConfig,
)
from sim.core.instruments.base import GeometrySpec, InstrumentSpec, MaterialSpec, Pose
from sim.core.stub_backend import CenterlineSampler, KinematicStubBackend
from sim.core.units import DEFAULT_TARGET_DT_S
from sim.preprocess.centerline import Centerline, centerline_from_polyline

DT = DEFAULT_TARGET_DT_S


# --- 夹具 -------------------------------------------------------------------

def _straight_centerline(length_mm: float = 100.0, samples: int = 21, radius_mm: float = 2.0):
    step = length_mm / float(samples - 1)
    points = [(step * i, 0.0, 0.0) for i in range(samples)]
    return centerline_from_polyline(points, [radius_mm] * samples, model_id="straight")


def _tapered_centerline(
    length_mm: float = 100.0, samples: int = 21, proximal_mm: float = 2.0, distal_mm: float = 0.5
):
    step = length_mm / float(samples - 1)
    points = [(step * i, 0.0, 0.0) for i in range(samples)]
    radii = [
        proximal_mm + (distal_mm - proximal_mm) * (i / float(samples - 1))
        for i in range(samples)
    ]
    return centerline_from_polyline(points, radii, model_id="tapered")


def _bent_centerline(arm_mm: float = 50.0, samples: int = 11, radius_mm: float = 2.0):
    """L 形中心线：先沿 +x 再沿 +y，用来触发曲率引起的偏心。"""
    step = arm_mm / float(samples - 1)
    points = [(step * i, 0.0, 0.0) for i in range(samples)]
    points += [(arm_mm, step * (i + 1), 0.0) for i in range(samples - 1)]
    return centerline_from_polyline(points, [radius_mm] * len(points), model_id="bent")


def _guidewire(instrument_id: str = "gw_1", num_edges: int = 8, parent=None) -> InstrumentSpec:
    return InstrumentSpec(
        instrument_id=instrument_id,
        instrument_type="guidewire",
        geometry_spec=GeometrySpec(
            length_mm=1500.0, outer_diameter_mm=0.9, inner_diameter_mm=0.0, num_edges=num_edges
        ),
        material_spec=MaterialSpec(
            young_modulus_mpa=1.7e5, poisson_ratio=0.3, torsion_stiffness=1.0e3
        ),
        initial_pose=Pose.identity(),
        attached_parent=parent,
    )


def _catheter(instrument_id: str = "cath_1", num_edges: int = 6, parent=None) -> InstrumentSpec:
    return InstrumentSpec(
        instrument_id=instrument_id,
        instrument_type="catheter",
        geometry_spec=GeometrySpec(
            length_mm=1000.0, outer_diameter_mm=1.7, inner_diameter_mm=1.35, num_edges=num_edges
        ),
        material_spec=MaterialSpec(
            young_modulus_mpa=8.0e2, poisson_ratio=0.4, torsion_stiffness=5.0e2
        ),
        initial_pose=Pose.identity(),
        attached_parent=parent,
    )


def _loaded(centerline=None, specs=None, cfg=None) -> KinematicStubBackend:
    backend = KinematicStubBackend()
    res = backend.load_scene(
        centerline if centerline is not None else _straight_centerline(),
        specs if specs is not None else [_guidewire()],
        cfg if cfg is not None else PhysicsConfig(),
    )
    assert res.is_ok, res
    return backend


# --- 加载 -------------------------------------------------------------------

def test_load_scene_builds_instruments_and_resets_clock():
    backend = _loaded(specs=[_catheter(), _guidewire(parent="cath_1")])
    assert backend.is_loaded
    assert backend.t_sim == 0.0
    assert backend.degradation_level == LEVEL_BASELINE
    # 最外层（导管）先构建，导丝在其内（Req 20.3）
    assert backend.instrument_ids == ("cath_1", "gw_1")
    assert backend.node_count_for("gw_1") == 9
    assert backend.scene is not None
    assert set(backend.scene.nodes) == {"cath_1", "gw_1"}


def test_load_scene_accepts_loaded_asset_like_wrapper():
    class _Asset(object):
        def __init__(self, centerline):
            self.centerline = centerline

    backend = KinematicStubBackend()
    res = backend.load_scene(_Asset(_straight_centerline()), [_guidewire()], PhysicsConfig())
    assert res.is_ok


def test_load_scene_rejects_missing_or_unavailable_centerline():
    backend = KinematicStubBackend()
    missing = backend.load_scene(None, [_guidewire()], PhysicsConfig())
    assert missing.is_err
    assert missing.error.reason == "centerline_missing"

    unavailable = backend.load_scene(
        Centerline.unavailable("m1"), [_guidewire()], PhysicsConfig()
    )
    assert unavailable.is_err
    assert unavailable.error.reason in ("centerline_unavailable", "centerline_too_short")
    assert not backend.is_loaded


def test_load_scene_rejects_empty_instruments_and_invalid_topology():
    backend = KinematicStubBackend()
    empty = backend.load_scene(_straight_centerline(), [], PhysicsConfig())
    assert empty.is_err
    assert empty.error.reason == "no_instruments"

    cyclic = backend.load_scene(
        _straight_centerline(),
        [_guidewire("gw_1", parent="cath_1"), _catheter("cath_1", parent="gw_1")],
        PhysicsConfig(),
    )
    assert cyclic.is_err
    assert cyclic.error.code == "instrument_topology_invalid"


def test_load_scene_rejects_invalid_physics_config():
    backend = KinematicStubBackend()
    res = backend.load_scene(
        _straight_centerline(), [_guidewire()], PhysicsConfig(max_contact_force_n=-1.0)
    )
    assert res.is_err
    assert res.error.field_name == "max_contact_force_n"


# --- 边界条件与状态发布 -----------------------------------------------------

def test_boundary_takes_effect_on_next_tick_only():
    backend = _loaded()
    assert backend.apply_boundary("gw_1", 4.0, 0.0).is_ok
    assert backend.apply_boundary("gw_1", 6.0, 0.5).is_ok
    # 尚未 step：插入长度不变，聚合量挂在 pending 上（Req 3.3）
    assert backend.insertion_mm("gw_1") == 0.0
    assert backend.pending_boundary("gw_1") == (10.0, 0.5)

    result = backend.step(DT)
    assert backend.insertion_mm("gw_1") == pytest.approx(10.0)
    assert backend.rotation_rad("gw_1") == pytest.approx(0.5)
    assert backend.pending_boundary("gw_1") == (0.0, 0.0)
    assert result.t_sim == pytest.approx(DT)
    assert result.rotation_rad("gw_1") == pytest.approx(0.5)


def test_apply_boundary_rejects_unknown_instrument_and_unloaded_scene():
    fresh = KinematicStubBackend()
    assert fresh.apply_boundary("gw_1", 1.0, 0.0).error.reason == "scene_not_loaded"

    backend = _loaded()
    res = backend.apply_boundary("nope", 1.0, 0.0)
    assert res.is_err
    assert res.error.reason == "unknown_instrument"
    bad = backend.apply_boundary("gw_1", float("nan"), 0.0)
    assert bad.is_err
    assert bad.error.reason == "invalid_value"


def test_each_tick_publishes_exactly_one_frame_with_all_instruments():
    backend = _loaded(specs=[_catheter(), _guidewire(parent="cath_1")])
    backend.apply_boundary("gw_1", 20.0, 0.0)
    backend.apply_boundary("cath_1", 10.0, 0.0)
    result = backend.step(DT)

    frame = result.frame()
    assert frame.validate().is_ok
    assert len(frame.instruments) == 2
    assert {s.instrument_id for s in frame.instruments} == {"cath_1", "gw_1"}
    assert all(s.node_count > 0 for s in frame.instruments)
    assert result.contact_batch().validate().is_ok


def test_nodes_follow_centerline_by_insertion_length():
    backend = _loaded()
    backend.apply_boundary("gw_1", 40.0, 0.0)
    result = backend.step(DT)
    state = result.state_for("gw_1")
    coords = state.nodes_mm
    # 直线中心线沿 +x：节点在 [0, insertion] 上等分，尖端即插入长度处
    assert coords[0] == pytest.approx(0.0, abs=1e-3)
    assert coords[3 * state.tip_index] == pytest.approx(40.0, abs=1e-3)
    xs = [coords[3 * i] for i in range(state.node_count)]
    assert xs == sorted(xs)
    assert all(abs(coords[3 * i + 1]) < 1e-6 for i in range(state.node_count))


def test_insertion_saturates_at_centerline_end():
    backend = _loaded()
    backend.apply_boundary("gw_1", 400.0, 0.0)  # 中心线只有 100 mm
    result = backend.step(DT)
    state = result.state_for("gw_1")
    assert state.insertion_mm == pytest.approx(400.0)
    assert state.nodes_mm[3 * state.tip_index] == pytest.approx(100.0, abs=1e-3)


def test_step_is_deterministic_for_identical_input():
    first = _loaded()
    second = _loaded()
    for _ in range(3):
        first.apply_boundary("gw_1", 7.5, 0.2)
        second.apply_boundary("gw_1", 7.5, 0.2)
        left = first.step(DT)
        right = second.step(DT)
        assert left.state_for("gw_1").nodes_mm == right.state_for("gw_1").nodes_mm
        assert len(left.contacts) == len(right.contacts)


def test_step_requires_loaded_scene_and_positive_dt():
    fresh = KinematicStubBackend()
    with pytest.raises(RuntimeError):
        fresh.step(DT)
    backend = _loaded()
    with pytest.raises(Exception):
        backend.step(0.0)


# --- 接触合成 ---------------------------------------------------------------

def test_wide_straight_vessel_produces_no_contacts():
    backend = _loaded()
    backend.apply_boundary("gw_1", 60.0, 0.0)
    result = backend.step(DT)
    assert result.contacts == ()
    assert result.max_penetration_mm == 0.0
    assert result.stats.active_constraint_count == 0
    assert result.overloaded is False


def test_narrowing_vessel_synthesises_valid_contacts():
    backend = _loaded(centerline=_tapered_centerline())
    backend.apply_boundary("gw_1", 100.0, 0.0)
    result = backend.step(DT)

    assert result.contacts, "尖端到壁距离低于半径导出阈值时应合成接触"
    assert result.stats.active_constraint_count == len(result.contacts)
    node_count = result.state_for("gw_1").node_count
    for event in result.contacts:
        assert event.validate().is_ok
        assert event.instrument_id == "gw_1"
        assert 0 < event.node_index < node_count
        assert event.force_n >= 0.0
        assert event.force_n <= backend.config.max_contact_force_n
        norm = sum(c * c for c in event.normal) ** 0.5
        assert norm == pytest.approx(1.0, abs=1e-3)
        assert event.t_sim == pytest.approx(result.t_sim)
    # 接触集中在细段：node_index 越大（越靠尖端）越容易接触
    assert max(e.node_index for e in result.contacts) == node_count - 1
    assert result.max_penetration_mm == 0.0


def test_no_contacts_before_any_insertion():
    backend = _loaded(centerline=_tapered_centerline())
    result = backend.step(DT)
    assert result.contacts == ()
    assert result.state_for("gw_1").insertion_mm == 0.0


def test_degenerate_geometry_reports_penetration_instead_of_hiding_it():
    thin = _tapered_centerline(proximal_mm=0.4, distal_mm=0.2)  # 血管比导丝还细
    backend = _loaded(centerline=thin)
    backend.apply_boundary("gw_1", 100.0, 0.0)
    result = backend.step(DT)
    assert result.max_penetration_mm > 0.0
    assert result.contacts


def test_bend_pushes_instrument_towards_outer_wall():
    backend = _loaded(centerline=_bent_centerline())
    backend.apply_boundary("gw_1", 90.0, 0.0)
    result = backend.step(DT)
    state = result.state_for("gw_1")
    # 弯道处偏心量非零：至少一个节点离开 z=0 平面内的中心线折线（y 或 x 方向偏移）
    offsets = []
    for i in range(state.node_count):
        x, y = state.nodes_mm[3 * i], state.nodes_mm[3 * i + 1]
        on_first_arm = abs(y) < 1e-6
        on_second_arm = abs(x - 50.0) < 1e-6
        offsets.append(not (on_first_arm or on_second_arm))
    assert any(offsets)
    assert result.max_penetration_mm == 0.0


def test_rotation_moves_nodes_without_changing_clearance():
    backend = _loaded(centerline=_bent_centerline())
    backend.apply_boundary("gw_1", 90.0, 0.0)
    straight = backend.step(DT)
    backend.apply_boundary("gw_1", 0.0, 1.2)
    rotated = backend.step(DT)

    assert rotated.state_for("gw_1").nodes_mm != straight.state_for("gw_1").nodes_mm
    assert rotated.state_for("gw_1").insertion_mm == pytest.approx(90.0)
    # 到壁距离与旋转无关：接触集合不变（运动学 stub 不模拟摩擦）
    assert len(rotated.contacts) == len(straight.contacts)
    assert [e.node_index for e in rotated.contacts] == [
        e.node_index for e in straight.contacts
    ]


def test_looser_collision_level_widens_contact_threshold():
    backend = _loaded(centerline=_tapered_centerline(distal_mm=0.9))
    backend.apply_boundary("gw_1", 100.0, 0.0)
    baseline = backend.step(DT)
    backend.set_resolution(LEVEL_FEWER_NODES)
    backend.set_resolution(2)  # L2：放宽碰撞精度
    loosened = backend.step(DT)
    assert len(loosened.contacts) >= len(baseline.contacts)


# --- 速度与统计 -------------------------------------------------------------

def test_max_node_speed_tracks_advance_rate():
    backend = _loaded()
    backend.apply_boundary("gw_1", 10.0, 0.0)
    first = backend.step(DT)
    assert first.max_node_speed_mm_s == 0.0  # 首个 tick 无前一帧可比

    backend.apply_boundary("gw_1", 10.0, 0.0)
    second = backend.step(DT)
    assert second.max_node_speed_mm_s > 0.0
    assert second.max_node_speed_mm_s == pytest.approx(10.0 / DT, rel=1e-6)
    assert second.diverged() is False


def test_stats_carry_timing_and_constraint_limit():
    backend = _loaded(cfg=PhysicsConfig(max_active_constraints=1))
    backend.apply_boundary("gw_1", 10.0, 0.0)
    result = backend.step(DT)
    assert result.stats.step_time_s >= result.stats.solve_time_s >= 0.0
    assert result.stats.solver_iterations == 1
    assert result.stats.constraint_limit == 1
    assert result.degradation_level == LEVEL_BASELINE


# --- 快照 / 恢复 ------------------------------------------------------------

def test_snapshot_restore_round_trips_mechanical_state():
    backend = _loaded(centerline=_bent_centerline())
    backend.apply_boundary("gw_1", 30.0, 0.4)
    captured = backend.step(DT)
    blob = backend.snapshot()
    assert isinstance(blob, bytes)

    for _ in range(5):
        backend.apply_boundary("gw_1", 5.0, 0.1)
        backend.step(DT)
    assert backend.insertion_mm("gw_1") != pytest.approx(30.0)

    assert backend.restore(blob).is_ok
    assert backend.insertion_mm("gw_1") == 30.0
    assert backend.rotation_rad("gw_1") == 0.4
    assert backend.t_sim == pytest.approx(captured.t_sim)

    replayed = backend.step(DT)
    # 从快照恢复后再走一个空 tick，节点坐标与捕获时刻一致（Property 10 的往返判据）
    assert replayed.state_for("gw_1").nodes_mm == captured.state_for("gw_1").nodes_mm


def test_snapshot_preserves_pending_boundary_and_level():
    backend = _loaded()
    backend.apply_boundary("gw_1", 12.0, 0.0)
    backend.step(DT)
    backend.set_resolution(LEVEL_FLOOR)
    backend.apply_boundary("gw_1", 3.0, 0.25)
    blob = backend.snapshot()

    backend.set_resolution(LEVEL_FLOOR)
    backend.step(DT)
    assert backend.restore(blob).is_ok
    assert backend.degradation_level == LEVEL_FLOOR
    assert backend.pending_boundary("gw_1") == (3.0, 0.25)
    result = backend.step(DT)
    assert result.state_for("gw_1").insertion_mm == pytest.approx(15.0)


def test_restore_rejects_corrupt_or_foreign_blobs():
    backend = _loaded()
    assert KinematicStubBackend().restore(b"{}").error.reason == "scene_not_loaded"
    assert backend.restore(b"not json").error.reason == "blob_unparsable"
    assert backend.restore(b"[]").error.reason == "blob_invalid"
    assert backend.restore(b'{"schema": 99}').error.reason == "schema_mismatch"
    assert backend.restore("text").error.reason == "blob_invalid"

    other = _loaded(specs=[_guidewire("gw_other")])
    res = backend.restore(other.snapshot())
    assert res.is_err
    assert res.error.reason == "instrument_mismatch"


# --- 降级等级 ---------------------------------------------------------------

def test_set_resolution_changes_node_count_and_target_step():
    backend = _loaded(specs=[_guidewire(num_edges=40)])
    backend.apply_boundary("gw_1", 50.0, 0.0)
    baseline = backend.step(DT)
    assert baseline.state_for("gw_1").node_count == 41
    assert backend.target_dt_s == pytest.approx(DEFAULT_TARGET_DT_S)

    backend.set_resolution(LEVEL_FEWER_NODES)
    reduced = backend.step(DT)
    assert reduced.state_for("gw_1").node_count == 31
    assert reduced.degradation_level == LEVEL_FEWER_NODES
    assert reduced.max_node_speed_mm_s == 0.0  # 节点数变化后不伪造速度

    backend.set_resolution(LEVEL_FLOOR)
    floored = backend.step(DT)
    assert floored.state_for("gw_1").node_count == 21
    assert backend.target_dt_s == pytest.approx(1.0 / 30.0)
    # 插入长度不受降级影响，尖端仍在同一弧长处
    assert floored.state_for("gw_1").insertion_mm == pytest.approx(50.0)
    assert floored.state_for("gw_1").nodes_mm[3 * 20] == pytest.approx(50.0, abs=1e-3)


def test_set_resolution_rejects_out_of_range_level():
    backend = _loaded()
    with pytest.raises(ValueError):
        backend.set_resolution(7)


# --- 中心线采样器 -----------------------------------------------------------

def test_sampler_clamps_arc_length_and_falls_back_on_missing_radii():
    cl = _straight_centerline(length_mm=10.0, samples=3)
    sampler = CenterlineSampler.from_centerline(cl).unwrap()
    assert sampler.total_length_mm == pytest.approx(10.0)
    assert sampler.sample(-5.0)[0] == pytest.approx((0.0, 0.0, 0.0))
    assert sampler.sample(50.0)[0][0] == pytest.approx(10.0)
    assert sampler.sample(5.0)[1] == pytest.approx(2.0)

    without_radii = centerline_from_polyline([(0.0, 0.0, 0.0), (1.0, 0.0, 0.0)])
    fallback = CenterlineSampler.from_centerline(without_radii).unwrap()
    assert fallback.sample(0.5)[1] > 0.0


def test_sampler_rejects_too_short_centerline():
    res = CenterlineSampler.from_centerline(
        centerline_from_polyline([(0.0, 0.0, 0.0)])
    )
    assert res.is_err
    assert res.error.reason == "centerline_too_short"


# --- 无 SOFA / ZMQ 依赖（Req 17.4、17.5） ------------------------------------

def test_backend_modules_import_without_sofa_or_zmq(repo_root):
    script = (
        "import sys;"
        "import sim.core.backend, sim.core.stub_backend;"
        "assert 'Sofa' not in sys.modules, 'stub 后端不得依赖 SOFA';"
        "assert 'zmq' not in sys.modules, 'stub 后端不得依赖 ZMQ'"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
