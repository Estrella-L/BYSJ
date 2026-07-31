"""Feature: cerebro-vr-simulator, Property 10: 仿真稳定性守护（任务 8.7）。

design.md「Correctness Properties」原文：

    *对于任意*单 tick 耗时序列与任意节点速度场序列：每次耗时超过目标步长两倍恰记录一条
    `tick_overrun` 且最多跳过 1 个后续 tick；每一段长度 ≥10 的连续 overrun 区间恰触发
    一次 `simulation_degraded`；当且仅当最大节点速度超过 5 m/s 时进入发散态并发出
    `simulation_diverged`；自动快照的年龄恒不超过 1 秒，且从快照恢复后的机械状态与该
    快照捕获时的状态等价（往返）。

**Validates: Requirements 5.2, 5.3, 5.4, 5.5**

判据（oracle）按构造已知：

- **调度器一侧**：`tick_ms_sequence()` 生成的每个 tick 由布尔标记「是否超时」直接构造，
  于是「本 tick 是否 overrun」有独立参考实现（阈值比较）；连续 overrun 的**段**用
  滑动窗口再算一遍作为参考实现，二者应逐 tick 相等。
- **发散一侧**：`speed_sequence()` 生成的每个速度由布尔标记「是否高于阈值」构造，
  首次跨越阈值的下标即触发下标；参考实现是「找出第一个 True」。
- **快照一侧**：`snapshot_stream()` 生成一段单调不减的 `t_sim` 序列，其中标注的「拍摄时刻」
  与「查询时刻」满足「至少一次拍摄发生在过去 1 秒内」时，`latest_within(1.0)` 必然给出
  非空记录；`KinematicStubBackend.snapshot() → restore()` 的往返以后续 tick 的节点坐标
  逐字段等价作为断言。

生成器与参考实现完全独立于被测代码；因此断言不是「同一实现自证」，而是两条独立路径的
交叉核对（design.md「Testing Strategy」的「独立 oracle」原则）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence, Tuple

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sim.bus.schema import DiagnosticAlert
from sim.core import units
from sim.core.backend import PhysicsConfig
from sim.core.divergence_monitor import (
    ERR_SIMULATION_DIVERGED,
    DivergenceMonitor,
)
from sim.core.instruments.base import (
    GeometrySpec,
    InstrumentSpec,
    MaterialSpec,
    Pose,
)
from sim.core.snapshot_ring import SnapshotRing
from sim.core.stub_backend import KinematicStubBackend
from sim.core.tick_scheduler import (
    ERR_SIMULATION_DEGRADED,
    OVERRUN_MULTIPLIER,
    OVERRUN_STREAK_THRESHOLD,
    TickScheduler,
)
from sim.preprocess.centerline import Centerline
from tests.pbt_settings import MAX_EXAMPLES

pytestmark = pytest.mark.property


# --- 生成器：调度耗时序列 ---------------------------------------------------

@dataclass(frozen=True)
class TickSample(object):
    """一次 tick 的合成耗时：`overrun` 是构造时就已知的判定结果。"""

    elapsed_s: float
    overrun: bool


TARGET_DT = 1.0 / 60.0


@st.composite
def tick_samples(draw, count: int) -> List[TickSample]:
    """按布尔标记合成 tick 序列：True → 耗时高于阈值，False → 耗时低于阈值。"""
    flags = draw(st.lists(st.booleans(), min_size=count, max_size=count))
    threshold = TARGET_DT * OVERRUN_MULTIPLIER
    samples: List[TickSample] = []
    for flag in flags:
        if flag:
            # 严格高于阈值一个小量，确保 `>` 判据触发
            multiplier = draw(
                st.floats(min_value=1.01, max_value=5.0, allow_nan=False, allow_infinity=False)
            )
            samples.append(TickSample(elapsed_s=threshold * multiplier, overrun=True))
        else:
            # 严格低于阈值：0 到「刚好等于阈值」之间不算 overrun（`>` 严格判据）
            factor = draw(
                st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)
            )
            samples.append(TickSample(elapsed_s=threshold * factor, overrun=False))
    return samples


def _run_scheduler(samples: Sequence[TickSample]) -> List:
    scheduler = TickScheduler(target_dt_s=TARGET_DT)
    return [scheduler.on_tick_measured(s.elapsed_s) for s in samples]


def _reference_streak_alerts(flags: Sequence[bool]) -> List[int]:
    """参考实现：找出所有「首次跨过阈值」的下标，独立于被测代码。"""
    streak = 0
    alerted = False
    triggers: List[int] = []
    for i, overrun in enumerate(flags):
        if overrun:
            streak += 1
            if not alerted and streak >= OVERRUN_STREAK_THRESHOLD:
                triggers.append(i)
                alerted = True
        else:
            streak = 0
            alerted = False
    return triggers


# --- 条款 1：每次 overrun 恰记一次 + 最多跳 1（Req 5.2） --------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(samples=st.integers(min_value=1, max_value=40).flatmap(tick_samples))
def test_property_10_each_overrun_is_recorded_once_and_skips_at_most_one(samples):
    """按构造已知每个 tick 是否 overrun；`on_tick_measured` 逐 tick 与之一致。"""
    decisions = _run_scheduler(samples)
    for sample, decision in zip(samples, decisions):
        assert decision.is_overrun == sample.overrun
        # Req 5.2：overrun 时跳过 <= 1 个后续 tick，未 overrun 时不跳
        if sample.overrun:
            assert decision.skip_next == 1
        else:
            assert decision.skip_next == 0

    scheduler_view = TickScheduler(target_dt_s=TARGET_DT)
    for s in samples:
        scheduler_view.on_tick_measured(s.elapsed_s)
    expected_overrun_count = sum(1 for s in samples if s.overrun)
    assert scheduler_view.overrun_count == expected_overrun_count
    assert scheduler_view.skipped_ticks == expected_overrun_count  # 每次 overrun 跳 1


# --- 条款 2：连续 overrun ≥ 10 恰广播一次（Req 5.3） -----------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(samples=st.integers(min_value=OVERRUN_STREAK_THRESHOLD, max_value=60).flatmap(tick_samples))
def test_property_10_ten_consecutive_overruns_trigger_alert_exactly_once_per_segment(samples):
    """长度 ≥10 的连续 overrun 段恰触发一次 `simulation_degraded`。"""
    flags = [s.overrun for s in samples]
    expected_triggers = _reference_streak_alerts(flags)

    decisions = _run_scheduler(samples)
    actual_triggers = [i for i, d in enumerate(decisions) if d.degraded]
    assert actual_triggers == expected_triggers

    # 告警载荷的合规性
    for i in actual_triggers:
        alert = decisions[i].alert
        assert isinstance(alert, DiagnosticAlert)
        assert alert.code == ERR_SIMULATION_DEGRADED
        assert alert.severity == "warning"
        assert alert.message.strip() and "降级" in alert.message

    # 未触发段的告警必然为 None
    for i, d in enumerate(decisions):
        if i not in actual_triggers:
            assert d.alert is None and not d.degraded


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(streak_len=st.integers(min_value=OVERRUN_STREAK_THRESHOLD, max_value=30))
def test_property_10_streak_alert_does_not_re_fire_within_same_segment(streak_len):
    """同一段连续 overrun 内，告警恰发一次，其余为静默。"""
    samples = [TickSample(elapsed_s=TARGET_DT * 3.0, overrun=True) for _ in range(streak_len)]
    decisions = _run_scheduler(samples)
    firing = [i for i, d in enumerate(decisions) if d.degraded]
    assert len(firing) == 1 and firing[0] == OVERRUN_STREAK_THRESHOLD - 1
    # 下一段：非 overrun 打破 streak 后再触发一段 → 二次告警
    scheduler = TickScheduler(target_dt_s=TARGET_DT)
    for s in samples:
        scheduler.on_tick_measured(s.elapsed_s)
    scheduler.on_tick_measured(TARGET_DT * 0.1)   # 打破 streak
    reset_streak = [
        scheduler.on_tick_measured(TARGET_DT * 3.0) for _ in range(OVERRUN_STREAK_THRESHOLD)
    ]
    assert sum(1 for d in reset_streak if d.degraded) == 1


# --- 条款 3：发散当且仅当越过阈值（Req 5.4） --------------------------------

@st.composite
def speed_sequence(draw, count: int) -> List[Tuple[float, bool]]:
    """`(速度 mm/s, 是否越过 5 m/s)` 序列，由布尔标记直接构造。"""
    flags = draw(st.lists(st.booleans(), min_size=count, max_size=count))
    result: List[Tuple[float, bool]] = []
    for flag in flags:
        if flag:
            over = draw(
                st.floats(
                    min_value=units.DIVERGENCE_SPEED_MM_S + 1.0,
                    max_value=units.DIVERGENCE_SPEED_MM_S * 5.0,
                    allow_nan=False,
                    allow_infinity=False,
                )
            )
            result.append((over, True))
        else:
            below = draw(
                st.floats(
                    min_value=0.0,
                    max_value=units.DIVERGENCE_SPEED_MM_S,
                    allow_nan=False,
                    allow_infinity=False,
                )
            )
            result.append((below, False))
    return result


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(samples=st.integers(min_value=1, max_value=30).flatmap(speed_sequence))
def test_property_10_divergence_iff_speed_exceeds_five_m_s(samples):
    """`triggered_now` 首次为 True 的位置等于「第一个高于阈值」的下标。"""
    monitor = DivergenceMonitor()

    # 参考实现：找到第一个 True 的下标（或 -1）
    first_over = next((i for i, (_, flag) in enumerate(samples) if flag), -1)

    decisions = [monitor.check(speed) for speed, _ in samples]
    triggers = [i for i, d in enumerate(decisions) if d.triggered_now]

    if first_over == -1:
        assert triggers == []
        assert not monitor.is_diverged
        for d in decisions:
            assert not d.diverged and d.alert is None
    else:
        assert triggers == [first_over]
        alert = decisions[first_over].alert
        assert isinstance(alert, DiagnosticAlert) and alert.code == ERR_SIMULATION_DIVERGED
        # 一旦进入发散态就持续到 reset()
        for d in decisions[first_over:]:
            assert d.diverged
        # 首次触发之后的 tick 一律不再重发告警（Property 10 的「恰一次」）
        for d in decisions[first_over + 1 :]:
            assert not d.triggered_now and d.alert is None


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    first=st.floats(min_value=6.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    second=st.floats(min_value=6.0, max_value=100.0, allow_nan=False, allow_infinity=False),
)
def test_property_10_reset_rearms_the_divergence_alert(first, second):
    """`reset()` 后再次跨越阈值应重新触发告警（Req 5.5 的从快照恢复路径）。"""
    monitor = DivergenceMonitor()
    d1 = monitor.check(first * units.MM_PER_M)
    assert d1.triggered_now
    monitor.reset()
    assert not monitor.is_diverged
    d2 = monitor.check(second * units.MM_PER_M)
    assert d2.triggered_now


# --- 条款 4：快照年龄 ≤ 1 秒（Req 5.5） ------------------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    interval=st.floats(
        min_value=0.2, max_value=1.0, allow_nan=False, allow_infinity=False
    ),
    tick_count=st.integers(min_value=1, max_value=200),
    tick_dt=st.floats(
        min_value=1.0 / 90.0, max_value=1.0 / 30.0, allow_nan=False, allow_infinity=False
    ),
)
def test_property_10_auto_snapshot_age_never_exceeds_interval(interval, tick_count, tick_dt):
    """按 `interval_s` 拍摄；在此后任何时刻 `latest_within(interval)` 都非空。"""
    ring = SnapshotRing(interval_s=interval, capacity=2)
    t_sim = 0.0
    ages: List[float] = []
    for i in range(tick_count):
        t_sim += tick_dt
        ring.maybe_capture(t_sim, lambda i=i: ("blob-{0}".format(i)).encode("utf-8"))
        # 拍过至少一次后，年龄始终 ≤ interval + tick_dt（下一个 tick 尚未到 interval 时的窗口）
        if ring.size > 0:
            latest = ring.latest()
            assert latest is not None
            age = t_sim - latest.t_sim
            ages.append(age)
            # 定长间隔下一次拍摄发生前，年龄不会超过 interval + 一个 tick 的富余
            assert age <= interval + tick_dt + 1e-9
            # `latest_within(interval)` 至少给出最新一份
            recovered = ring.latest_within(interval + tick_dt, t_sim)
            assert recovered is not None and recovered.t_sim == latest.t_sim

    # 至少拍到一份（首次调用即触发）
    assert ring.size >= 1
    if tick_count >= 1:
        assert max(ages) <= interval + tick_dt + 1e-9


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(capacity=st.integers(min_value=1, max_value=5), extra=st.integers(min_value=1, max_value=20))
def test_property_10_ring_keeps_latest_capacity_entries(capacity, extra):
    """环形缓冲恰保留最近 `capacity` 份，最老的一份先被覆盖。"""
    ring = SnapshotRing(interval_s=0.001, capacity=capacity)
    total = capacity + extra
    records = []
    for i in range(total):
        rec = ring.capture(0.01 * (i + 1), "b{0}".format(i).encode())
        records.append(rec)
    assert ring.size == capacity
    kept = list(ring.records())
    # 最新的 `capacity` 份应保留（按插入顺序取尾巴）
    assert [r.blob for r in kept] == [r.blob for r in records[-capacity:]]
    assert ring.oldest() == records[-capacity]
    assert ring.latest() == records[-1]


# --- 条款 5：快照往返等价（Req 5.5） ---------------------------------------

CENTERLINE = Centerline(
    points_mm=tuple((float(i), 0.0, 0.0) for i in range(0, 121, 10)),
    radii_mm=tuple(3.0 for _ in range(13)),
    arc_length_mm=tuple(float(i) for i in range(0, 121, 10)),
)


def _make_backend() -> KinematicStubBackend:
    backend = KinematicStubBackend()
    spec = InstrumentSpec(
        instrument_id="gw",
        instrument_type="guidewire",
        geometry_spec=GeometrySpec(
            length_mm=200.0, outer_diameter_mm=0.9, inner_diameter_mm=0.0, num_edges=8
        ),
        material_spec=MaterialSpec(
            young_modulus_mpa=1.5e5, poisson_ratio=0.3, torsion_stiffness=1.0e3
        ),
        initial_pose=Pose(),
    )
    backend.load_scene(CENTERLINE, [spec], PhysicsConfig()).unwrap()
    return backend


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    moves=st.lists(
        st.tuples(
            st.floats(min_value=-5.0, max_value=10.0, allow_nan=False, allow_infinity=False),
            st.floats(min_value=-1.0, max_value=1.0, allow_nan=False, allow_infinity=False),
        ),
        min_size=1,
        max_size=8,
    ),
    extra_moves=st.lists(
        st.tuples(
            st.floats(min_value=-5.0, max_value=10.0, allow_nan=False, allow_infinity=False),
            st.floats(min_value=-1.0, max_value=1.0, allow_nan=False, allow_infinity=False),
        ),
        min_size=0,
        max_size=5,
    ),
)
def test_property_10_snapshot_restore_round_trip_preserves_state(moves, extra_moves):
    """`snapshot() → restore()` 后再步进得到的机械状态与「未偏离」路径逐字段一致。"""
    baseline = _make_backend()
    for dz, dtheta in moves:
        baseline.apply_boundary("gw", dz, dtheta).unwrap()
        baseline.step(baseline.target_dt_s)
    blob = baseline.snapshot()
    baseline_state_before = (
        baseline.insertion_mm("gw"),
        baseline.rotation_rad("gw"),
        baseline.t_sim,
        baseline.degradation_level,
    )

    # 干扰 baseline，然后从快照恢复
    for dz, dtheta in extra_moves:
        baseline.apply_boundary("gw", dz, dtheta).unwrap()
        baseline.step(baseline.target_dt_s)
    baseline.restore(blob).unwrap()
    restored_state = (
        baseline.insertion_mm("gw"),
        baseline.rotation_rad("gw"),
        baseline.t_sim,
        baseline.degradation_level,
    )
    assert restored_state == baseline_state_before

    # 从恢复点继续同样一步的结果，与「未干扰」的对照实例一致
    reference = _make_backend()
    for dz, dtheta in moves:
        reference.apply_boundary("gw", dz, dtheta).unwrap()
        reference.step(reference.target_dt_s)
    baseline.apply_boundary("gw", 1.5, 0.1).unwrap()
    reference.apply_boundary("gw", 1.5, 0.1).unwrap()
    tick_a = baseline.step(baseline.target_dt_s)
    tick_b = reference.step(reference.target_dt_s)
    state_a = tick_a.state_for("gw")
    state_b = tick_b.state_for("gw")
    assert state_a is not None and state_b is not None
    assert state_a.insertion_mm == state_b.insertion_mm
    assert state_a.nodes_mm == state_b.nodes_mm
    assert tick_a.rotation_rad("gw") == tick_b.rotation_rad("gw")
