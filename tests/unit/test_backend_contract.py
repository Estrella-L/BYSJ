"""`sim/core/backend.py` 的契约与派生量单元测试（Req 3.5、4.5、5.1、5.4、14.8）。"""

from __future__ import annotations

import pytest

from sim.bus.schema import InstrumentState, WallContactEvent
from sim.core import units
from sim.core.backend import (
    DEGRADATION_LEVELS,
    LEVEL_BASELINE,
    LEVEL_FEWER_NODES,
    LEVEL_FLOOR,
    LEVEL_LOOSER_COLLISION,
    SOLVER_OVERLOAD_CONSTRAINTS,
    ISimulationBackend,
    PhysicsConfig,
    SolverStats,
    TickResult,
    assert_degradation_level,
    contact_tolerance_scale_for,
    node_scale_for,
    scaled_num_edges,
    target_dt_s_for,
)
from sim.core.stub_backend import KinematicStubBackend


def _state(instrument_id: str = "gw_1", nodes: int = 3) -> InstrumentState:
    coords = []
    for i in range(nodes):
        coords.extend((float(i), 0.0, 0.0))
    return InstrumentState(
        instrument_id=instrument_id,
        instrument_type="guidewire",
        nodes_mm=tuple(coords),
        tip_index=nodes - 1,
        insertion_mm=float(nodes),
    )


def _contact(instrument_id: str = "gw_1", node_index: int = 2) -> WallContactEvent:
    return WallContactEvent(
        t_sim=0.5,
        instrument_id=instrument_id,
        node_index=node_index,
        position_mm=(1.0, 2.0, 3.0),
        normal=(0.0, 0.0, 1.0),
        force_n=0.25,
    )


# --- 降级阶梯 ---------------------------------------------------------------

def test_degradation_ladder_matches_design_table():
    assert DEGRADATION_LEVELS == (0, 1, 2, 3)
    assert node_scale_for(LEVEL_BASELINE) == 1.0
    assert node_scale_for(LEVEL_FEWER_NODES) == 0.75
    assert node_scale_for(LEVEL_FLOOR) == 0.5
    # L2 不动节点数，只放宽碰撞精度
    assert node_scale_for(LEVEL_LOOSER_COLLISION) == node_scale_for(LEVEL_FEWER_NODES)
    assert contact_tolerance_scale_for(LEVEL_FEWER_NODES) == 1.0
    assert contact_tolerance_scale_for(LEVEL_LOOSER_COLLISION) > 1.0


def test_target_dt_doubles_at_floor_level():
    base = units.DEFAULT_TARGET_DT_S
    assert target_dt_s_for(LEVEL_BASELINE, base) == pytest.approx(base)
    assert target_dt_s_for(LEVEL_LOOSER_COLLISION, base) == pytest.approx(base)
    assert target_dt_s_for(LEVEL_FLOOR, base) == pytest.approx(1.0 / 30.0)


def test_scaled_num_edges_keeps_at_least_one_edge():
    assert scaled_num_edges(40, LEVEL_BASELINE) == 40
    assert scaled_num_edges(40, LEVEL_FEWER_NODES) == 30
    assert scaled_num_edges(40, LEVEL_FLOOR) == 20
    assert scaled_num_edges(1, LEVEL_FLOOR) == 1


@pytest.mark.parametrize("bad", [-1, 4, 1.0, True, "1", None])
def test_assert_degradation_level_rejects_out_of_range(bad):
    with pytest.raises(ValueError):
        assert_degradation_level(bad)


# --- PhysicsConfig ----------------------------------------------------------

def test_physics_config_defaults_are_valid_and_match_units_module():
    cfg = PhysicsConfig()
    assert cfg.validate().is_ok
    assert cfg.target_dt_s == units.DEFAULT_TARGET_DT_S
    assert cfg.geometric_tolerance_mm == units.GEOMETRIC_TOLERANCE_MM
    assert cfg.divergence_speed_mm_s == units.DIVERGENCE_SPEED_MM_S
    assert cfg.max_active_constraints == SOLVER_OVERLOAD_CONSTRAINTS


def test_physics_config_rejects_non_positive_step():
    res = PhysicsConfig(target_dt_s=0.0).validate()
    assert res.is_err
    assert res.error.field_name == "target_dt_s"


def test_physics_config_from_mapping_fills_defaults_and_rejects_bad_types():
    ok = PhysicsConfig.from_mapping({"target_dt_s": 0.01, "max_active_constraints": 16})
    assert ok.is_ok
    assert ok.value.target_dt_s == pytest.approx(0.01)
    assert ok.value.max_active_constraints == 16
    assert ok.value.contact_stiffness_n_per_mm == PhysicsConfig().contact_stiffness_n_per_mm

    assert PhysicsConfig.from_mapping(None).is_ok
    bad = PhysicsConfig.from_mapping({"target_dt_s": "fast"})
    assert bad.is_err
    assert bad.error.field_name == "target_dt_s"


# --- SolverStats / TickResult ----------------------------------------------

def test_solver_stats_overload_uses_configured_limit():
    assert SolverStats(active_constraint_count=32).overloaded is False
    assert SolverStats(active_constraint_count=33).overloaded is True
    assert SolverStats(active_constraint_count=5, constraint_limit=4).overloaded is True
    assert "active_constraint_count" in SolverStats().as_context()


def test_tick_result_packs_publishable_payloads():
    result = TickResult(
        t_sim=0.25,
        dt_s=units.DEFAULT_TARGET_DT_S,
        instruments=(_state("gw_1"), _state("cath_1")),
        contacts=(_contact("gw_1"),),
        rotations_rad={"gw_1": 1.5},
    )
    frame = result.frame()
    assert frame.validate().is_ok
    assert frame.t_sim == pytest.approx(0.25)
    assert len(frame.instruments) == 2
    batch = result.contact_batch()
    assert batch.validate().is_ok
    assert result.instrument_ids == ("gw_1", "cath_1")
    assert result.state_for("cath_1") is not None
    assert result.state_for("nope") is None
    assert result.contacts_for("gw_1") == result.contacts
    assert result.contacts_for("cath_1") == ()
    assert result.node_counts() == {"gw_1": 3, "cath_1": 3}
    assert result.rotation_rad("gw_1") == pytest.approx(1.5)
    assert result.rotation_rad("cath_1") is None
    assert result.has_contacts is True


def test_tick_result_divergence_threshold_is_five_metres_per_second():
    slow = TickResult(t_sim=1.0, dt_s=0.01, max_node_speed_mm_s=4999.0)
    fast = TickResult(t_sim=1.0, dt_s=0.01, max_node_speed_mm_s=5001.0)
    assert slow.diverged() is False
    assert fast.diverged() is True
    assert slow.diverged(max_speed_mm_s=100.0) is True


# --- Protocol ---------------------------------------------------------------

def test_stub_backend_structurally_satisfies_protocol_without_inheritance():
    backend = KinematicStubBackend()
    assert isinstance(backend, ISimulationBackend)
    # 结构化满足：后端并不继承 Protocol（design.md「物理后端」）
    assert ISimulationBackend not in type(backend).__mro__
    for name in (
        "load_scene",
        "apply_boundary",
        "step",
        "snapshot",
        "restore",
        "set_resolution",
    ):
        assert callable(getattr(backend, name))
