"""SessionRunner 状态机、计时与透视/造影口径的单元测试（Req 10.5、10.6、11.5、12.7、15.5）。"""

from __future__ import annotations

from datetime import datetime

import pytest

from sim.assessment import session_runner as sr
from sim.assessment.metrics import Centerline
from sim.assessment.session_runner import LoadedScene, SessionRunner
from sim.assessment.task_script import parse_task_script
from sim.bus import schema
from sim.bus.schema import (
    ContrastCommand,
    FluoroscopyCommand,
    RecoveryCommand,
    SessionCommand,
    WallContactEvent,
)
from tests.fakes.in_memory_bus import InMemoryBus

TASK_MAPPING = {
    "task_id": "MCA_M1_cannulation",
    "vessel_model": "cada_001",
    "start_position": "aortic_arch_entry",
    "target": "MCA_M1_left",
    "time_limit_s": 100.0,
    "metrics": [{"procedure_time": {"weight": 1.0}}],
}

CONFIG = {
    "runtime_mode": "desktop",
    "input_source": "keyboard_mouse",
    "assessment": {"contrast_ml_per_injection": 5.0},
}


def _task(**overrides):
    data = dict(TASK_MAPPING)
    data.update(overrides)
    return parse_task_script(data).unwrap()


def _runner(**kwargs):
    kwargs.setdefault("config", CONFIG)
    kwargs.setdefault("wall_clock", lambda: datetime(2024, 5, 1, 9, 0, 0))
    kwargs.setdefault("session_id_factory", lambda: "sess-1")
    return SessionRunner(**kwargs)


def _started(runner=None, **kwargs):
    runner = _runner(**kwargs) if runner is None else runner
    assert runner.start(_task(), t=0.0).is_ok
    return runner


def _contact(t_sim, force_n, instrument_id="gw_1"):
    return WallContactEvent(
        t_sim=t_sim,
        instrument_id=instrument_id,
        node_index=0,
        position_mm=(1.0, 2.0, 3.0),
        normal=(0.0, 0.0, 1.0),
        force_n=force_n,
    )


def _straight_centerline(count=11, spacing_mm=10.0):
    """沿 x 轴等距采样的中心线：start 段 [0,4]、target 段 [5,10]。"""
    points = [(i * spacing_mm, 0.0, 0.0) for i in range(count)]
    return Centerline(
        points_mm=tuple(points),
        radii_mm=tuple([2.0] * count),
        segments=(
            {"label": "aortic_arch_entry", "sample_range": [0, 4], "parent": None},
            {"label": "MCA_M1_left", "sample_range": [5, count - 1],
             "parent": "aortic_arch_entry"},
        ),
    )


# --- 状态机与装载（Req 11.5） ------------------------------------------------

def test_idle_until_started():
    runner = _runner()
    assert runner.state == sr.IDLE
    assert runner.session_id is None
    assert runner.state_snapshot() is None


def test_start_loads_model_homes_instruments_and_links_task_id():
    runner = _started()
    assert runner.state == sr.RUNNING
    assert runner.session_id == "sess-1"
    assert runner.task_id == "MCA_M1_cannulation"
    assert runner.vessel_model == "cada_001"
    assert runner.start_position == "aortic_arch_entry"
    assert runner.instrument_ids == ("gw_1", "cath_1")
    assert runner.tip_instrument_id == "gw_1"  # 最内层器械（导丝）


def test_invalid_task_script_returns_to_idle_with_field_name():
    runner = _runner()
    broken = dict(TASK_MAPPING)
    del broken["target"]
    res = runner.start(broken)
    assert res.is_err
    assert res.error.code == "task_script_invalid"
    assert res.error.field == "target"
    assert "target" in res.error.message
    assert runner.state == sr.IDLE
    assert runner.session_id is None


def test_scene_loader_failure_returns_to_idle():
    from sim.core.result import Err

    class _Boom(object):
        code = "instrument_topology_invalid"
        field = "attached_parent"
        message = "器械同轴关系非法：环路"

    runner = _runner(scene_loader=lambda task: Err(_Boom()))
    res = runner.start(_task())
    assert res.is_err
    assert res.error.code == "instrument_topology_invalid"
    assert runner.state == sr.IDLE


def test_scene_loader_supplies_ids_and_centerline():
    scene = LoadedScene(
        vessel_model="cada_002",
        instrument_ids=("gw_x",),
        tip_instrument_id="gw_x",
        centerline=_straight_centerline(),
    )
    runner = _started(scene_loader=lambda task: scene)
    assert runner.vessel_model == "cada_002"
    assert runner.instrument_ids == ("gw_x",)
    assert runner.tip_instrument_id == "gw_x"
    assert runner.centerline is not None


def test_illegal_transitions_are_rejected():
    runner = _runner()
    assert runner.pause().is_err
    assert runner.resume().is_err
    assert runner.end().is_err
    assert runner.restore_snapshot().is_err
    assert runner.abort().is_err

    _started(runner)
    assert runner.start(_task()).is_err          # 已有 Session 在身
    assert runner.resume().is_err                # 未暂停
    assert runner.restore_snapshot().is_err       # 未发散
    assert runner.pause(1.0).is_ok
    assert runner.pause(2.0).is_err              # 已暂停
    assert runner.end(2.0).is_err                # 状态图：Paused 只通往 Running
    assert runner.mark_diverged(2.0).is_err      # 只能从 Running 进入 Diverged


# --- 计时口径（Req 15.5） ----------------------------------------------------

def test_procedure_time_advances_only_in_running():
    runner = _started()
    runner.on_tick(1.0)
    runner.on_tick(2.0)
    assert runner.procedure_time_s == pytest.approx(2.0)

    runner.pause(2.0)
    runner.on_tick(5.0)          # 暂停中：冻结
    assert runner.procedure_time_s == pytest.approx(2.0)

    runner.resume(5.0)
    runner.on_tick(6.5)
    assert runner.procedure_time_s == pytest.approx(3.5)
    assert runner.elapsed_s == pytest.approx(6.5)


def test_procedure_time_frozen_while_diverged():
    runner = _started()
    runner.on_tick(1.0)
    runner.mark_diverged(1.0)
    runner.on_tick(4.0)
    assert runner.state == sr.DIVERGED
    assert runner.procedure_time_s == pytest.approx(1.0)

    assert runner.restore_snapshot(4.0).is_ok
    runner.on_tick(5.0)
    assert runner.state == sr.RUNNING
    assert runner.procedure_time_s == pytest.approx(2.0)


def test_time_cursor_is_monotone():
    runner = _started()
    runner.on_tick(3.0)
    runner.on_tick(1.0)          # 迟到的时间戳被忽略
    assert runner.t_sim == pytest.approx(3.0)
    assert runner.procedure_time_s == pytest.approx(3.0)


def test_time_limit_finishes_with_timeout():
    bus = InMemoryBus()
    sub = bus.subscribe("session.")
    runner = _runner(publisher=bus.publisher())
    assert runner.start(_task(time_limit_s=2.0), t=0.0).is_ok

    runner.on_tick(1.0)
    assert runner.state == sr.RUNNING
    snapshot = runner.on_tick(2.5)
    assert runner.state == sr.FINISHED
    assert snapshot.state == sr.FINISHED

    summaries = [e.payload for e in sub.poll() if e.type == schema.MessageType.SESSION_SUMMARY]
    assert len(summaries) == 1
    assert summaries[0].termination_reason == "timeout"
    assert summaries[0].success is False


# --- 透视口径（Req 10.5、15.5） ----------------------------------------------

def test_fluoroscopy_time_accumulates_only_while_on_and_running():
    runner = _started()
    runner.on_tick(1.0)
    assert runner.fluoroscopy_time_s == pytest.approx(0.0)

    assert runner.set_fluoroscopy(True, 1.0).is_ok
    runner.on_tick(3.0)
    assert runner.fluoroscopy_on is True
    assert runner.fluoroscopy_time_s == pytest.approx(2.0)

    runner.pause(3.0)
    runner.on_tick(8.0)                     # 暂停中透视仍开着但不计时
    assert runner.fluoroscopy_time_s == pytest.approx(2.0)

    runner.resume(8.0)
    runner.on_tick(9.0)
    assert runner.fluoroscopy_time_s == pytest.approx(3.0)

    runner.set_fluoroscopy(False, 9.0)
    runner.on_tick(12.0)
    assert runner.fluoroscopy_on is False
    assert runner.fluoroscopy_time_s == pytest.approx(3.0)
    assert runner.fluoroscopy_time_s <= runner.procedure_time_s


def test_fluoroscopy_state_is_last_command_semantics():
    runner = _started()
    for state in ("on", "off", "on", "on"):
        runner.handle_command(FluoroscopyCommand(state=state), t=1.0)
    assert runner.fluoroscopy_on is True
    runner.handle_command(FluoroscopyCommand(state="off"), t=2.0)
    assert runner.fluoroscopy_on is False


# --- 造影口径（Req 10.6） ----------------------------------------------------

def test_contrast_volume_is_injections_times_config_dose():
    runner = _started()
    for t in (1.0, 2.0, 3.0):
        assert runner.inject_contrast(t=t).is_ok
    assert runner.contrast_injections == 3
    assert runner.contrast_volume_ml == pytest.approx(15.0)


def test_contrast_dose_comes_from_config_not_from_command():
    cfg = {"assessment": {"contrast_ml_per_injection": 7.5}}
    runner = _started(config=cfg)
    runner.handle_command(ContrastCommand(volume_ml=99.0), t=1.0)
    assert runner.contrast_ml_per_injection == pytest.approx(7.5)
    assert runner.contrast_volume_ml == pytest.approx(7.5)


def test_contrast_dose_falls_back_on_invalid_config():
    runner = _started(config={"assessment": {"contrast_ml_per_injection": -1.0}})
    assert runner.contrast_ml_per_injection == pytest.approx(
        sr.DEFAULT_CONTRAST_ML_PER_INJECTION
    )


def test_contrast_rejected_without_active_session():
    runner = _runner()
    res = runner.inject_contrast(t=1.0)
    assert res.is_err
    assert res.error.code == sr.ERR_SESSION_COMMAND_REJECTED
    assert runner.contrast_volume_ml == pytest.approx(0.0)


# --- 接触与轨迹指标 ---------------------------------------------------------

def test_contacts_and_tip_path_sampled_only_in_running():
    runner = _started(centerline=_straight_centerline())
    runner.on_tick(1.0, tip=(0.0, 0.0, 0.0), contacts=[_contact(1.0, 0.0)])
    runner.on_tick(2.0, tip=(50.0, 0.0, 0.0), contacts=[_contact(2.0, 2.0)])
    assert runner.wall_contact_events == 2
    assert runner.cumulative_force_ns == pytest.approx(1.0)  # 梯形 ½(0+2)(2-1)
    assert runner.tip_path_length_mm == pytest.approx(50.0)

    runner.pause(2.0)
    runner.on_tick(3.0, tip=(100.0, 0.0, 0.0), contacts=[_contact(3.0, 5.0)])
    assert runner.wall_contact_events == 2
    assert runner.tip_path_length_mm == pytest.approx(50.0)


def test_path_length_ratio_uses_centerline_reference():
    runner = _started(centerline=_straight_centerline())
    # 参考弧长：采样点 0..10 共 100 mm；轨迹沿中心线走满全程 → 比值 1
    runner.on_tick(1.0, tip=(0.0, 0.0, 0.0))
    runner.on_tick(2.0, tip=(100.0, 0.0, 0.0))
    assert runner.metrics_snapshot().path_length_ratio == pytest.approx(1.0)


def test_path_length_ratio_is_none_without_centerline():
    runner = _started()
    runner.on_tick(1.0, tip=(0.0, 0.0, 0.0))
    runner.on_tick(2.0, tip=(10.0, 0.0, 0.0))
    assert runner.metrics_snapshot().path_length_ratio is None


def test_cannulation_needs_segment_labels():
    """无 Centerline 时段归属不可用 → 永不成功、尝试恒 0（Req 2.3、12.5）。"""
    runner = _started()
    runner.on_tick(1.0, tip=(0.0, 0.0, 0.0))
    assert runner.cannulation_attempts == 0
    assert runner.cannulation_succeeded is False
    assert runner.state == sr.RUNNING


def test_on_tick_accepts_tick_result_shape():
    from sim.bus.schema import InstrumentState
    from sim.core.backend import TickResult

    def _tick(t_sim, tip):
        return TickResult(
            t_sim=t_sim,
            dt_s=1.0,
            instruments=(
                InstrumentState(
                    instrument_id="gw_1",
                    instrument_type="guidewire",
                    nodes_mm=(0.0, 0.0, 0.0) + tip,
                    tip_index=1,
                    insertion_mm=5.0,
                ),
            ),
            contacts=(_contact(t_sim, 1.0),),
        )

    runner = _started()
    snapshot = runner.on_tick(_tick(1.0, (3.0, 4.0, 0.0)))
    assert snapshot is not None
    runner.on_tick(_tick(2.0, (0.0, 0.0, 0.0)))

    assert runner.wall_contact_events == 2
    assert runner.procedure_time_s == pytest.approx(2.0)
    assert runner.tip_path_length_mm == pytest.approx(5.0)  # (3,4,0) → (0,0,0)


# --- 发布（Req 12.7：与 Runtime_Mode 无关） ----------------------------------

def test_publishes_session_state_and_summary_over_injected_bus():
    bus = InMemoryBus()
    sub = bus.subscribe("session.")
    runner = _started(publisher=bus.publisher())
    runner.on_tick(1.0)
    runner.on_tick(2.0)
    summary = runner.end(2.0).unwrap()

    envelopes = sub.poll()
    types = [env.type for env in envelopes]
    assert schema.MessageType.SESSION_STATE in types
    assert types[-1] == schema.MessageType.SESSION_SUMMARY

    states = [e.payload for e in envelopes if e.type == schema.MessageType.SESSION_STATE]
    assert [s.state for s in states][:3] == [sr.RUNNING, sr.RUNNING, sr.RUNNING]
    assert states[-1].metrics.procedure_time_s == pytest.approx(2.0)

    published_summary = envelopes[-1].payload
    assert published_summary.session_id == "sess-1"
    assert published_summary.task_id == "MCA_M1_cannulation"
    assert published_summary.termination_reason == "user_end"
    assert published_summary.success is False
    assert published_summary.runtime_mode == "desktop"
    assert published_summary.input_source == "keyboard_mouse"
    assert published_summary.metrics.procedure_time_s == pytest.approx(
        summary.metrics.procedure_time_s
    )


def test_summary_metrics_and_alias():
    runner2 = _runner(session_id_factory=lambda: "sess-2")
    assert runner2.start(_task(), trainee_alias="student-07", t=0.0).is_ok
    runner2.set_fluoroscopy(True, 0.0)
    runner2.on_tick(4.0, contacts=[_contact(0.5, 1.0), _contact(1.5, 1.0)])
    runner2.inject_contrast(t=4.0)
    summary = runner2.end(4.0).unwrap()

    assert summary.trainee_alias == "student-07"
    assert summary.termination_reason == "user_end"
    assert summary.metrics.procedure_time_s == pytest.approx(4.0)
    assert summary.metrics.fluoroscopy_time_s == pytest.approx(4.0)
    assert summary.metrics.contrast_volume_ml == pytest.approx(5.0)
    assert summary.metrics.wall_contact_events == 2
    assert summary.metrics.cumulative_force_ns == pytest.approx(1.0)
    assert summary.started_at and summary.ended_at
    assert summary.validate().is_ok


def test_store_hook_receives_summary():
    seen = []
    runner = _started(store=lambda summary: seen.append(summary))
    runner.on_tick(1.0)
    runner.end(1.0)
    assert len(seen) == 1
    assert seen[0].session_id == "sess-1"


# --- 命令分派与恢复 ---------------------------------------------------------

def test_handle_session_and_recovery_commands(tmp_path):
    task_path = tmp_path / "MCA_M1_cannulation.yaml"
    import yaml

    task_path.write_text(yaml.safe_dump(TASK_MAPPING, allow_unicode=True), encoding="utf-8")

    runner = _runner(task_dir=str(tmp_path))
    assert runner.handle_command(
        SessionCommand(action="start", task_id="MCA_M1_cannulation"), t=0.0
    ).is_ok
    assert runner.state == sr.RUNNING
    assert runner.task_id == "MCA_M1_cannulation"

    assert runner.handle_command(SessionCommand(action="pause"), t=1.0).is_ok
    assert runner.state == sr.PAUSED
    assert runner.handle_command(SessionCommand(action="resume"), t=2.0).is_ok
    assert runner.state == sr.RUNNING

    assert runner.mark_diverged(3.0).is_ok
    assert runner.handle_command(RecoveryCommand(action="restore_snapshot"), t=4.0).is_ok
    assert runner.state == sr.RUNNING

    assert runner.mark_diverged(5.0).is_ok
    res = runner.handle_command(RecoveryCommand(action="abort"), t=6.0)
    assert res.is_ok
    assert runner.state == sr.FINISHED
    assert res.value.termination_reason == "diverged_abort"
    # 运行区间 [0,1] + [2,3] + [4,5]；暂停与发散区间被冻结
    assert res.value.metrics.procedure_time_s == pytest.approx(3.0)


def test_unknown_command_is_rejected():
    runner = _started()
    res = runner.handle_command(object())
    assert res.is_err
    assert res.error.code == sr.ERR_SESSION_COMMAND_REJECTED


def test_start_again_after_finish_resets_metrics():
    runner = _started()
    runner.set_fluoroscopy(True, 0.0)
    runner.on_tick(3.0, contacts=[_contact(1.0, 2.0), _contact(2.0, 2.0)])
    runner.inject_contrast(t=3.0)
    runner.end(3.0)
    assert runner.state == sr.FINISHED

    assert runner.start(_task(), t=0.0).is_ok
    assert runner.state == sr.RUNNING
    assert runner.procedure_time_s == pytest.approx(0.0)
    assert runner.fluoroscopy_time_s == pytest.approx(0.0)
    assert runner.contrast_volume_ml == pytest.approx(0.0)
    assert runner.wall_contact_events == 0
    assert runner.fluoroscopy_on is True  # 透视是渲染侧状态，跨 Session 保留


# --- cannulation 判定与 required_deployment 门槛（Req 12.5、12.6、20.9） ------

#: `_straight_centerline()` 上的三个采样位置：父段内、target 段内、不属于任何段。
PARENT_TIP = (0.0, 0.0, 0.0)
TARGET_TIP = (50.0, 0.0, 0.0)
OUTSIDE_TIP = (45.0, 0.0, 0.0)

RELEASE_CATH = {"instrument_id": "cath_1", "deployment_kind": "release"}


def _cannulation_runner(task_overrides=None, **kwargs):
    """在带命名段的中心线上开一个 Session（尖端坐标即可映射到段）。"""
    kwargs.setdefault("centerline", _straight_centerline())
    runner = _runner(**kwargs)
    assert runner.start(_task(**(task_overrides or {})), t=0.0).is_ok
    return runner


def _deployment(instrument_id="cath_1", kind="release", t=1.0):
    return schema.DeploymentEvent(
        instrument_id=instrument_id, deployment_kind=kind, trigger_time=t
    )


def test_segment_locator_and_target_parent_are_bound_at_load():
    runner = _cannulation_runner()
    assert runner.segment_locator is not None
    assert runner.segment_locator.available is True
    assert runner.target_parent_segment == "aortic_arch_entry"
    assert runner.cannulation_dwell_s == pytest.approx(sr.CANNULATION_DWELL_S) == 0.5


def test_dwell_below_threshold_does_not_succeed():
    runner = _cannulation_runner()
    runner.on_tick(1.0, tip=TARGET_TIP)          # 进入 target，起表
    runner.on_tick(1.4, tip=TARGET_TIP)          # 驻留 400 ms < 500 ms
    assert runner.state == sr.RUNNING
    assert runner.cannulation_succeeded is False
    assert runner.cannulation_dwell_achieved is False
    assert runner.cannulation_dwell_elapsed_s == pytest.approx(0.4)


def test_dwell_at_threshold_succeeds_and_stops_the_clock():
    seen = []
    runner = _cannulation_runner(store=seen.append)
    runner.on_tick(1.0, tip=TARGET_TIP)
    snapshot = runner.on_tick(1.5, tip=TARGET_TIP)

    assert runner.state == sr.FINISHED
    assert runner.cannulation_succeeded is True
    assert snapshot.state == sr.FINISHED
    assert runner.procedure_time_s == pytest.approx(1.5)

    # 停表：成功之后的 tick 既不采样也不推进 procedure_time
    assert runner.on_tick(9.0, tip=TARGET_TIP) is None
    assert runner.procedure_time_s == pytest.approx(1.5)

    assert len(seen) == 1
    assert seen[0].termination_reason == "success"
    assert seen[0].success is True
    assert seen[0].termination_reason in schema.TERMINATION_REASONS


def test_dwell_resets_when_tip_leaves_target():
    runner = _cannulation_runner()
    runner.on_tick(1.0, tip=TARGET_TIP)
    runner.on_tick(1.4, tip=TARGET_TIP)
    runner.on_tick(1.5, tip=OUTSIDE_TIP)         # 离开 target → 驻留清零
    assert runner.cannulation_dwell_elapsed_s == pytest.approx(0.0)

    runner.on_tick(1.9, tip=TARGET_TIP)          # 重新进入，重新起表
    runner.on_tick(2.3, tip=TARGET_TIP)          # 本段驻留仅 400 ms
    assert runner.state == sr.RUNNING
    runner.on_tick(2.4, tip=TARGET_TIP)          # 累计 500 ms
    assert runner.state == sr.FINISHED
    assert runner.cannulation_succeeded is True


def test_dwell_does_not_advance_while_paused():
    runner = _cannulation_runner()
    runner.on_tick(1.0, tip=TARGET_TIP)
    assert runner.pause(1.2).is_ok
    runner.on_tick(5.0, tip=TARGET_TIP)          # 暂停中：不采样、不计驻留
    assert runner.state == sr.PAUSED
    assert runner.cannulation_dwell_elapsed_s == pytest.approx(0.2)

    assert runner.resume(5.0).is_ok
    runner.on_tick(5.2, tip=TARGET_TIP)          # 运行侧累计 400 ms
    assert runner.state == sr.RUNNING
    runner.on_tick(5.3, tip=TARGET_TIP)          # 运行侧累计 500 ms
    assert runner.state == sr.FINISHED
    assert runner.procedure_time_s == pytest.approx(1.5)


def test_attempts_count_exits_from_the_target_parent_segment():
    runner = _cannulation_runner()
    runner.on_tick(1.0, tip=PARENT_TIP)          # 进入父段
    assert runner.cannulation_attempts == 0
    runner.on_tick(2.0, tip=OUTSIDE_TIP)         # 离开父段边界 → 1
    assert runner.cannulation_attempts == 1
    runner.on_tick(3.0, tip=OUTSIDE_TIP)         # 仍在父段外，不重复计数
    assert runner.cannulation_attempts == 1
    runner.on_tick(4.0, tip=PARENT_TIP)          # 回到父段
    runner.on_tick(5.0, tip=TARGET_TIP)          # 再次离开父段（进入 target）→ 2
    assert runner.cannulation_attempts == 2
    assert runner.metrics_snapshot().cannulation_attempts == 2


def test_attempts_do_not_grow_after_success():
    runner = _cannulation_runner()
    runner.on_tick(1.0, tip=PARENT_TIP)
    runner.on_tick(2.0, tip=TARGET_TIP)          # 父段 → target：1 次尝试
    runner.on_tick(2.5, tip=TARGET_TIP)          # 驻留 500 ms → 成功
    assert runner.state == sr.FINISHED
    assert runner.cannulation_attempts == 1

    runner.on_tick(3.0, tip=PARENT_TIP)
    runner.on_tick(4.0, tip=OUTSIDE_TIP)
    assert runner.cannulation_attempts == 1


def test_required_deployment_blocks_success_until_matching_event():
    runner = _cannulation_runner({"required_deployment": dict(RELEASE_CATH)})
    assert runner.required_deployment == RELEASE_CATH
    assert runner.required_deployment_satisfied is False

    runner.on_tick(1.0, tip=TARGET_TIP)
    runner.on_tick(1.6, tip=TARGET_TIP)          # 驻留已达标，但门槛未满足
    assert runner.state == sr.RUNNING
    assert runner.cannulation_dwell_achieved is True
    assert runner.cannulation_succeeded is False

    res = runner.on_deployment(_deployment(t=1.6), t=1.6)
    assert res.unwrap() is True
    assert runner.required_deployment_satisfied is True
    assert runner.state == sr.FINISHED
    assert runner.cannulation_succeeded is True


def test_required_deployment_before_dwell_also_succeeds():
    runner = _cannulation_runner({"required_deployment": dict(RELEASE_CATH)})
    assert runner.on_deployment(_deployment(t=0.5), t=0.5).unwrap() is True
    runner.on_tick(1.0, tip=TARGET_TIP)
    assert runner.state == sr.RUNNING
    runner.on_tick(1.5, tip=TARGET_TIP)
    assert runner.state == sr.FINISHED
    assert runner.cannulation_succeeded is True


def test_non_matching_deployment_does_not_satisfy_the_gate():
    seen = []
    runner = _cannulation_runner(
        {"required_deployment": dict(RELEASE_CATH), "time_limit_s": 3.0},
        store=seen.append,
    )
    assert runner.on_deployment(_deployment(kind="expand"), t=0.5).unwrap() is False
    assert runner.on_deployment(_deployment(instrument_id="gw_1"), t=0.6).unwrap() is False
    assert runner.required_deployment_satisfied is False

    runner.on_tick(1.0, tip=TARGET_TIP)
    runner.on_tick(2.0, tip=TARGET_TIP)          # 驻留达标但门槛未满足 → 不成功
    assert runner.state == sr.RUNNING
    runner.on_tick(3.5, tip=TARGET_TIP)          # 超过 time_limit_s → timeout
    assert runner.state == sr.FINISHED
    assert seen[0].termination_reason == "timeout"
    assert seen[0].success is False


def test_deployment_dispatch_and_rejections():
    runner = _runner()
    assert runner.on_deployment(_deployment()).is_err       # 无 Session 在身
    runner = _cannulation_runner({"required_deployment": dict(RELEASE_CATH)})
    assert runner.handle_command(_deployment(), t=1.0).unwrap() is True

    bad = runner.on_deployment({"instrument_id": "cath_1"}, t=1.0)
    assert bad.is_err
    assert bad.error.code == sr.ERR_SESSION_COMMAND_REJECTED


def test_no_required_deployment_means_gate_is_trivially_satisfied():
    runner = _cannulation_runner()
    assert runner.required_deployment is None
    assert runner.required_deployment_satisfied is True


def test_dwell_threshold_from_config_and_constructor():
    cfg = dict(CONFIG)
    cfg["assessment"] = {"contrast_ml_per_injection": 5.0, "cannulation_dwell_s": 1.0}
    runner = _cannulation_runner(config=cfg)
    assert runner.cannulation_dwell_s == pytest.approx(1.0)
    runner.on_tick(1.0, tip=TARGET_TIP)
    runner.on_tick(1.6, tip=TARGET_TIP)
    assert runner.state == sr.RUNNING
    runner.on_tick(2.0, tip=TARGET_TIP)
    assert runner.state == sr.FINISHED

    explicit = _cannulation_runner(config=cfg, cannulation_dwell_s=0.25)
    assert explicit.cannulation_dwell_s == pytest.approx(0.25)


def test_dwell_threshold_falls_back_on_invalid_config():
    cfg = {"assessment": {"cannulation_dwell_s": -1.0}}
    runner = _cannulation_runner(config=cfg)
    assert runner.cannulation_dwell_s == pytest.approx(sr.CANNULATION_DWELL_S)


def test_cannulation_degrades_without_centerline_and_ends_by_timeout():
    seen = []
    runner = _runner(store=seen.append)
    assert runner.start(_task(time_limit_s=2.0), t=0.0).is_ok
    for t in (0.5, 1.0, 1.5):
        runner.on_tick(t, tip=TARGET_TIP)
    assert runner.state == sr.RUNNING
    assert runner.cannulation_attempts == 0
    assert runner.cannulation_dwell_achieved is False

    runner.on_tick(2.5, tip=TARGET_TIP)
    assert runner.state == sr.FINISHED
    assert seen[0].termination_reason == "timeout"


def test_cannulation_degrades_when_centerline_unavailable():
    unavailable = Centerline(
        points_mm=((0.0, 0.0, 0.0), (50.0, 0.0, 0.0)),
        radii_mm=(2.0, 2.0),
        segments=(
            {"label": "aortic_arch_entry", "sample_range": [0, 0], "parent": None},
            {"label": "MCA_M1_left", "sample_range": [1, 1], "parent": "aortic_arch_entry"},
        ),
        available=False,
    )
    runner = _cannulation_runner(centerline=unavailable)
    assert runner.segment_locator.available is False
    assert runner.target_parent_segment == "aortic_arch_entry"
    for t in (1.0, 2.0, 3.0):
        runner.on_tick(t, tip=TARGET_TIP)
    assert runner.state == sr.RUNNING
    assert runner.cannulation_succeeded is False
    assert runner.cannulation_attempts == 0


def test_missing_tip_observation_neither_resets_dwell_nor_counts_attempt():
    runner = _cannulation_runner()
    runner.on_tick(1.0, tip=PARENT_TIP)
    runner.on_tick(1.2)                          # 本 tick 无尖端观测
    assert runner.cannulation_attempts == 0
    runner.on_tick(1.4, tip=TARGET_TIP)          # 父段 → target：1 次尝试
    runner.on_tick(1.6)                          # 无观测：驻留不清零
    runner.on_tick(1.9, tip=TARGET_TIP)          # 自 1.4 起累计 500 ms
    assert runner.cannulation_attempts == 1
    assert runner.state == sr.FINISHED


def test_start_again_after_success_resets_cannulation_state():
    runner = _cannulation_runner()
    runner.on_tick(1.0, tip=PARENT_TIP)
    runner.on_tick(2.0, tip=TARGET_TIP)
    runner.on_tick(2.5, tip=TARGET_TIP)
    assert runner.state == sr.FINISHED

    assert runner.start(_task(), t=0.0, centerline=_straight_centerline()).is_ok
    assert runner.cannulation_attempts == 0
    assert runner.cannulation_succeeded is False
    assert runner.cannulation_dwell_achieved is False
    assert runner.required_deployment_satisfied is True
