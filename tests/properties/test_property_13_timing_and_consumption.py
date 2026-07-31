"""Property 13: 计时与用量口径（任务 10.5）。

design.md「Correctness Properties」原文：

    *对于任意*透视开关命令、暂停/恢复命令与造影注射命令的混合序列，Fluoroscopy_State
    等于最后一条开关命令的语义；`fluoroscopy_time` 等于运行态下透视开启区间时长之和
    且恒不超过 `procedure_time`；暂停区间内 `procedure_time` 与 `fluoroscopy_time` 的
    增量均为零；`contrast_volume` 等于注射次数乘以单次用量。

**Validates: Requirements 10.1, 10.5, 10.6, 15.5**

被测对象是 `sim/assessment/session_runner.py` 的 `SessionRunner`（任务 10.4、10.6）。
生成的命令序列覆盖状态机的全部入口：`start` / `on_tick` 推进 / `pause` / `resume` /
`mark_diverged` / `restore_snapshot` / 透视开关（`FluoroscopyCommand`）/ 造影注射
（`ContrastCommand`）/ `end`。非法命令（例如在 Paused 状态再次 `pause`）不被过滤掉——
它们必须被拒绝且不改变任何计时口径，这本身就是属性的一部分。

**参考模型**：不复用被测代码的内部区间账本，而是只用公开只读属性
（`state` / `t_sim` / `fluoroscopy_on`）把时间轴切成一串 `Span`：每条命令执行前记下
「游标 + 状态 + 透视开关」，执行后读新游标，游标推进的那一段归属于**执行前**的状态与
开关值——这正是实现的语义（各入口一律先 `_advance(t)` 再做状态转移 / 翻转开关）。于是

* `procedure_time` = 状态为 Running 的 Span 时长之和（Req 15.5）；
* `fluoroscopy_time` = 「状态为 Running 且透视开启」的 Span 时长之和，即
  「透视开启区间 ∩ Running 区间」（Req 10.5）；
* Loading / Paused / Diverged / Finished / Idle 的 Span 一律不计入两项计时。

数值口径：时间戳量化到 1e-4 s 且不超过 ~600 s，Span 彼此相接不重叠，故参考模型的
`fsum` 与实现的「区间归并后求和」偏差远小于断言容差（相对 1e-9）。任务的
`time_limit_s` 取 1e6 s、且不注入 Centerline，使随机序列既不会撞上 `timeout`
也不会撞上 cannulation `success`，从而把观察面收敛到计时与用量本身。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime
from typing import List, Sequence

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sim.assessment import session_runner as sr
from sim.assessment.session_runner import SessionRunner
from sim.assessment.task_script import parse_task_script
from sim.bus.schema import ContrastCommand, FluoroscopyCommand
from tests.pbt_settings import MAX_EXAMPLES

pytestmark = pytest.mark.property

REL_TOL = 1e-9
ABS_TOL = 1e-9

#: `assessment.contrast_ml_per_injection`：单次注射的记账用量（Req 10.6）。
CONTRAST_ML = 5.0

TASK_MAPPING = {
    "task_id": "MCA_M1_cannulation",
    "vessel_model": "cada_001",
    "start_position": "aortic_arch_entry",
    "target": "MCA_M1_left",
    # 取足够大的时限，使随机序列不会以 timeout 收尾（timeout 属 Property 12 的观察面）。
    "time_limit_s": 1.0e6,
    "metrics": [{"procedure_time": {"weight": 1.0}}],
}

CONFIG = {
    "runtime_mode": "desktop",
    "input_source": "keyboard_mouse",
    "assessment": {"contrast_ml_per_injection": CONTRAST_ML},
}


def _q(value: float, digits: int = 4) -> float:
    return round(float(value), digits)


def _task():
    return parse_task_script(dict(TASK_MAPPING)).unwrap()


def _runner() -> SessionRunner:
    """无 publisher、无 store、无 Centerline 的纯计时 Runner。"""
    return SessionRunner(
        config=CONFIG,
        wall_clock=lambda: datetime(2024, 5, 1, 9, 0, 0),
        session_id_factory=lambda: "sess-prop13",
        publish_state_on_tick=False,
    )


# --- 命令序列生成器 ----------------------------------------------------------

#: 权重靠重复条目表达：tick 多一些，保证时间轴真的被推进。
KIND_POOL = (
    "tick",
    "tick",
    "tick",
    "tick",
    "fluoro",
    "fluoro",
    "contrast",
    "pause",
    "resume",
    "diverge",
    "restore",
    "end",
    "start",
)

deltas = st.floats(
    min_value=-8.0, max_value=20.0, allow_nan=False, allow_infinity=False
).map(_q)
volumes = st.floats(
    min_value=0.0, max_value=50.0, allow_nan=False, allow_infinity=False
).map(_q)


@dataclass(frozen=True)
class Cmd(object):
    """一条命令：`dt` 是相对上一次**请求**时刻的增量（可为负，用于喂更早的时间戳）。"""

    kind: str
    dt: float
    flag: bool
    volume_ml: float


commands = st.builds(
    Cmd,
    kind=st.sampled_from(KIND_POOL),
    dt=deltas,
    flag=st.booleans(),
    volume_ml=volumes,
)
command_lists = st.lists(commands, min_size=0, max_size=30)


# --- 参考模型 ---------------------------------------------------------------

@dataclass(frozen=True)
class Span(object):
    """时间轴上的一段：游标从 `start_s` 推进到 `end_s` 期间的状态与透视开关。"""

    state: str
    fluoroscopy_on: bool
    start_s: float
    end_s: float

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


@dataclass(frozen=True)
class Step(object):
    """一条命令执行前后的可观测量，用于「冻结」与「单调」两类断言。"""

    kind: str
    state_before: str
    state_after: str
    t_before: float
    t_after: float
    pt_before: float
    pt_after: float
    ft_before: float
    ft_after: float
    restarted: bool


@dataclass(frozen=True)
class Trace(object):
    runner: SessionRunner
    spans: List[Span]
    steps: List[Step]
    injections: int
    expected_fluoroscopy: bool

    def running_time_s(self) -> float:
        return math.fsum(s.duration_s for s in self.spans if s.state == sr.RUNNING)

    def running_fluoroscopy_time_s(self) -> float:
        return math.fsum(
            s.duration_s
            for s in self.spans
            if s.state == sr.RUNNING and s.fluoroscopy_on
        )


def _apply(runner: SessionRunner, cmd: Cmd, t: float):
    """把一条生成的命令派发到状态机入口；返回 (是否新开了 Session, 命令结果)。"""
    if cmd.kind == "tick":
        return False, runner.on_tick(t)
    if cmd.kind == "pause":
        return False, runner.pause(t)
    if cmd.kind == "resume":
        return False, runner.resume(t)
    if cmd.kind == "diverge":
        return False, runner.mark_diverged(t)
    if cmd.kind == "restore":
        return False, runner.restore_snapshot(t)
    if cmd.kind == "fluoro":
        state = "on" if cmd.flag else "off"
        return False, runner.handle_command(FluoroscopyCommand(state=state), t=t)
    if cmd.kind == "contrast":
        return False, runner.handle_command(ContrastCommand(volume_ml=cmd.volume_ml), t=t)
    if cmd.kind == "end":
        return False, runner.end(t)
    outcome = runner.start(_task(), t=t)
    return bool(outcome.is_ok), outcome


def _replay(cmds: Sequence[Cmd], start_t: float = 0.0) -> Trace:
    """在一个新 Runner 上回放命令序列，同时用公开属性构建参考模型。"""
    runner = _runner()
    assert runner.start(_task(), t=start_t).is_ok

    spans = []  # type: List[Span]
    steps = []  # type: List[Step]
    injections = 0
    expected_fluoroscopy = False  # 构造后的 Fluoroscopy_State

    requested = start_t
    prev_t = runner.t_sim
    prev_state = runner.state
    prev_fluoro = runner.fluoroscopy_on

    for cmd in cmds:
        # 请求时刻按 dt 游走；dt 为负即「喂一个更早的时间戳」。
        requested = max(0.0, _q(requested + cmd.dt))
        pt_before = runner.procedure_time_s
        ft_before = runner.fluoroscopy_time_s

        restarted, outcome = _apply(runner, cmd, requested)

        t_after = runner.t_sim
        if not restarted and t_after > prev_t:
            spans.append(Span(prev_state, prev_fluoro, prev_t, t_after))
        if cmd.kind == "fluoro":
            # 无论当前状态如何，开关命令一律被接受（Req 10.1、10.5）。
            expected_fluoroscopy = cmd.flag
        elif cmd.kind == "contrast" and outcome is not None and outcome.is_ok:
            injections += 1
        if restarted:
            # 新 Session 重置账目与时间轴，参考模型同步重置。
            spans = []
            injections = 0

        steps.append(
            Step(
                kind=cmd.kind,
                state_before=prev_state,
                state_after=runner.state,
                t_before=prev_t,
                t_after=t_after,
                pt_before=pt_before,
                pt_after=runner.procedure_time_s,
                ft_before=ft_before,
                ft_after=runner.fluoroscopy_time_s,
                restarted=restarted,
            )
        )
        prev_t = t_after
        prev_state = runner.state
        prev_fluoro = runner.fluoroscopy_on

    return Trace(
        runner=runner,
        spans=spans,
        steps=steps,
        injections=injections,
        expected_fluoroscopy=expected_fluoroscopy,
    )


# --- 条款 1：procedure_time 只累计 Running 区间（Req 15.5） -------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(cmds=command_lists)
def test_property_13_procedure_time_equals_running_intervals(cmds):
    trace = _replay(cmds)
    runner = trace.runner

    assert runner.procedure_time_s == pytest.approx(
        trace.running_time_s(), rel=REL_TOL, abs=ABS_TOL
    )
    assert runner.procedure_time_s >= 0.0
    # 含暂停与发散的墙上时长恒不小于净手术时长
    assert runner.elapsed_s >= runner.procedure_time_s - ABS_TOL


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(cmds=command_lists)
def test_property_13_metrics_are_monotone_within_a_session(cmds):
    """时间游标与两项计时在同一 Session 内单调不减；新 Session 把账目清零。"""
    trace = _replay(cmds)
    for step in trace.steps:
        if step.restarted:
            assert step.pt_after == 0.0
            assert step.ft_after == 0.0
            continue
        assert step.t_after >= step.t_before
        assert step.pt_after >= step.pt_before - ABS_TOL
        assert step.ft_after >= step.ft_before - ABS_TOL


# --- 条款 2：非 Running 状态的增量为零（Req 15.5） ---------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(cmds=command_lists)
def test_property_13_frozen_states_do_not_advance_timers(cmds):
    """Loading / Paused / Diverged / Finished / Idle 期间两项计时的增量均为零。"""
    trace = _replay(cmds)
    for step in trace.steps:
        if step.restarted or step.state_before == sr.RUNNING:
            continue
        assert step.pt_after == pytest.approx(step.pt_before, rel=REL_TOL, abs=ABS_TOL)
        assert step.ft_after == pytest.approx(step.ft_before, rel=REL_TOL, abs=ABS_TOL)

    # 参考模型侧：非 Running 的 Span 一条也没被计入
    frozen = math.fsum(
        s.duration_s for s in trace.spans if s.state != sr.RUNNING
    )
    assert trace.runner.procedure_time_s == pytest.approx(
        math.fsum(s.duration_s for s in trace.spans) - frozen, rel=REL_TOL, abs=ABS_TOL
    )


# --- 条款 3：fluoroscopy_time = 透视开启 ∩ Running，且 ≤ procedure_time ------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(cmds=command_lists)
def test_property_13_fluoroscopy_time_is_running_intersection_and_bounded(cmds):
    trace = _replay(cmds)
    runner = trace.runner

    assert runner.fluoroscopy_time_s == pytest.approx(
        trace.running_fluoroscopy_time_s(), rel=REL_TOL, abs=ABS_TOL
    )
    assert runner.fluoroscopy_time_s >= 0.0
    assert runner.fluoroscopy_time_s <= runner.procedure_time_s + ABS_TOL


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(cmds=command_lists)
def test_property_13_fluoroscopy_time_never_exceeds_procedure_time_at_any_step(cmds):
    trace = _replay(cmds)
    for step in trace.steps:
        assert step.ft_before <= step.pt_before + ABS_TOL
        assert step.ft_after <= step.pt_after + ABS_TOL


# --- 条款 4：Fluoroscopy_State 等于最后一条开关命令的语义（Req 10.1、10.5） ---

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(cmds=command_lists)
def test_property_13_fluoroscopy_state_follows_last_switch_command(cmds):
    trace = _replay(cmds)
    assert trace.runner.fluoroscopy_on is trace.expected_fluoroscopy

    switches = [c for c in cmds if c.kind == "fluoro"]
    if switches:
        assert trace.runner.fluoroscopy_on is switches[-1].flag
    else:
        assert trace.runner.fluoroscopy_on is False


# --- 条款 5：contrast_volume = 注射次数 × 单次用量（Req 10.6） ---------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(cmds=command_lists)
def test_property_13_contrast_volume_equals_injections_times_unit_dose(cmds):
    trace = _replay(cmds)
    runner = trace.runner

    assert runner.contrast_ml_per_injection == CONTRAST_ML
    assert runner.contrast_injections == trace.injections
    assert runner.contrast_volume_ml == pytest.approx(
        trace.injections * CONTRAST_ML, rel=REL_TOL, abs=ABS_TOL
    )
    assert runner.metrics_snapshot().contrast_volume_ml == pytest.approx(
        runner.contrast_volume_ml, rel=REL_TOL, abs=ABS_TOL
    )


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(cmds=command_lists, alt=st.lists(volumes, min_size=1, max_size=8))
def test_property_13_contrast_volume_ignores_command_volume_ml(cmds, alt):
    """命令里的 `volume_ml` 只是客户端提示值，不参与口径计算（Req 10.6、12.7）。"""
    swapped = [
        replace(cmd, volume_ml=alt[i % len(alt)]) for i, cmd in enumerate(cmds)
    ]
    baseline = _replay(cmds)
    variant = _replay(swapped)

    assert variant.runner.contrast_injections == baseline.runner.contrast_injections
    assert variant.runner.contrast_volume_ml == pytest.approx(
        baseline.runner.contrast_volume_ml, rel=REL_TOL, abs=ABS_TOL
    )
    assert variant.runner.contrast_volume_ml == pytest.approx(
        baseline.injections * CONTRAST_ML, rel=REL_TOL, abs=ABS_TOL
    )


# --- 条款 6：时间游标单调不减，旧时间戳不会让指标倒退 -------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    cmds=command_lists,
    lags=st.lists(
        st.floats(min_value=0.0, max_value=50.0, allow_nan=False,
                  allow_infinity=False).map(_q),
        min_size=1,
        max_size=6,
    ),
)
def test_property_13_stale_timestamps_do_not_rewind_metrics(cmds, lags):
    trace = _replay(cmds)
    runner = trace.runner

    cursor = runner.t_sim
    procedure = runner.procedure_time_s
    fluoroscopy = runner.fluoroscopy_time_s

    for lag in lags:
        runner.on_tick(max(0.0, _q(cursor - lag)))
        assert runner.t_sim == cursor  # 游标只前进，不回退
        assert runner.procedure_time_s == pytest.approx(
            procedure, rel=REL_TOL, abs=ABS_TOL
        )
        assert runner.fluoroscopy_time_s == pytest.approx(
            fluoroscopy, rel=REL_TOL, abs=ABS_TOL
        )
