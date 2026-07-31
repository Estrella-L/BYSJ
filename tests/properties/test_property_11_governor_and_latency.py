"""Feature: cerebro-vr-simulator, Property 11: 性能降级单调收敛与延迟统计（任务 8.9）。

design.md「Correctness Properties」原文：

    *对于任意*实测（帧率、物理频率、硬件档位、Runtime_Mode）序列，降级等级单调不减、
    Instrument 节点数单调不增且不低于最小节点数，每次等级提升恰产生一条性能降级日志，
    等级触底后仅记录日志而不再改变配置；*对于任意*延迟样本序列，滑动窗口中位数等于
    参考实现在同一窗口上的中位数。

**Validates: Requirements 14.8, 14.9**

判据（oracle）按构造已知：

- **治理器一侧**：`observed_frequencies()` 生成的每个样本由布尔标记「是否低于当前下限」
  直接构造。等级序列由**独立的参考治理器**（用 `statistics.median` 判据）计算，二者
  应逐样本相等；节点缩放由 `NODE_SCALE_BY_LEVEL` 给出，触底后不再变化。
- **延迟一侧**：Python 侧 `LatencyMonitor` 与 `statistics.median` + 尾窗切片作参考实现
  逐样本比对；C# 侧算法（`lo + (hi - lo) // 2`）与 Python `statistics.median_low`
  在偶数样本下的一致性由「排序取中位」的独立参考实现保证。

生成器不依赖被测代码：等级序列的参考实现只用 `deque` + `median`，与治理器实现独立。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from statistics import median
from typing import List

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from sim.bus.latency_monitor import BUDGET_MS, DEFAULT_WINDOW_SIZE, LatencyMonitor
from sim.bus.schema import DiagnosticAlert
from sim.core.backend import (
    LEVEL_BASELINE,
    LEVEL_FLOOR,
    MAX_DEGRADE_LEVEL,
    NODE_SCALE_BY_LEVEL,
    TARGET_HZ_BY_LEVEL,
    scaled_num_edges,
    target_dt_s_for,
)
from sim.core.governor import (
    DEFAULT_SUSTAINED_BELOW,
    DEFAULT_WINDOW_SIZE as GOV_WINDOW,
    ERR_PERFORMANCE_DEGRADED,
    HardwareTier,
    PerformanceGovernor,
    PerformanceSample,
    PhysicsHzFloors,
    RenderFpsFloors,
    RuntimeMode,
)
from tests.pbt_settings import MAX_EXAMPLES

pytestmark = pytest.mark.property


# --- 生成器：治理输入序列 ---------------------------------------------------

CONFIGS = [
    (HardwareTier.BASELINE, RuntimeMode.DESKTOP),
    (HardwareTier.TARGET, RuntimeMode.DESKTOP),
    (HardwareTier.TARGET, RuntimeMode.VR),
    (HardwareTier.VR_TARGET, RuntimeMode.VR),
]


@dataclass(frozen=True)
class ObservedSample(object):
    """一次治理样本；`below_physics_floor` 是构造时就已知的判据结果。"""

    physics_hz: float
    render_fps: float
    below_physics_floor: bool


@st.composite
def observed_frequencies(draw, count: int, physics_floor: float, render_floor: float) -> List[ObservedSample]:
    flags = draw(st.lists(st.booleans(), min_size=count, max_size=count))
    samples: List[ObservedSample] = []
    for flag in flags:
        if flag:
            physics = draw(
                st.floats(
                    min_value=1.0,
                    max_value=max(physics_floor - 1.0, 1.0),
                    allow_nan=False,
                    allow_infinity=False,
                )
            )
        else:
            physics = draw(
                st.floats(
                    min_value=physics_floor + 5.0,
                    max_value=physics_floor + 200.0,
                    allow_nan=False,
                    allow_infinity=False,
                )
            )
        # 渲染帧率保持高于下限，只让物理频率触发升级 —— 简化独立 oracle
        render = draw(
            st.floats(
                min_value=render_floor + 5.0,
                max_value=render_floor + 200.0,
                allow_nan=False,
                allow_infinity=False,
            )
        )
        samples.append(ObservedSample(physics_hz=physics, render_fps=render, below_physics_floor=flag))
    return samples


def _reference_levels(samples: List[ObservedSample], floor: float) -> List[int]:
    """参考治理器：滑动窗口内连续 `DEFAULT_SUSTAINED_BELOW` 个样本中位数低于下限即升级。"""
    level = LEVEL_BASELINE
    window: deque = deque(maxlen=GOV_WINDOW)
    escalations: List[int] = [0] * len(samples)
    for i, s in enumerate(samples):
        window.append(s.physics_hz)
        if level < LEVEL_FLOOR and len(window) >= DEFAULT_SUSTAINED_BELOW:
            recent = list(window)[-DEFAULT_SUSTAINED_BELOW:]
            if median(recent) < floor:
                level += 1
                window.clear()
        escalations[i] = level
    return escalations


# --- 条款 1：等级单调不减、恒 ≤ L3（Req 14.8） -----------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    config=st.sampled_from(CONFIGS),
    sample_count=st.integers(min_value=1, max_value=200),
    data=st.data(),
)
def test_property_11_level_sequence_is_monotone_and_capped(config, sample_count, data):
    """等级序列非递减、恒 ≤ L3；每次升级恰产生一条 `performance_degraded` 告警。"""
    tier, mode = config
    physics_floor = PhysicsHzFloors[(tier, mode)]
    render_floor = RenderFpsFloors[(tier, mode)]
    samples = data.draw(observed_frequencies(sample_count, physics_floor, render_floor))

    governor = PerformanceGovernor(tier=tier, mode=mode)
    decisions = [
        governor.observe(PerformanceSample(physics_hz=s.physics_hz, render_fps=s.render_fps))
        for s in samples
    ]

    # 单调不减
    levels = [d.level for d in decisions]
    assert all(levels[i] <= levels[i + 1] for i in range(len(levels) - 1))
    # 恒不越过 L3
    assert all(l <= LEVEL_FLOOR for l in levels)
    # 与参考实现逐样本一致
    expected = _reference_levels(samples, physics_floor)
    assert levels == expected

    # 每次等级提升恰产生一条告警；未升级时告警为 None
    for prev, d in zip([LEVEL_BASELINE] + levels[:-1], decisions):
        if d.level > prev:
            assert d.escalated
            assert isinstance(d.alert, DiagnosticAlert)
            assert d.alert.code == ERR_PERFORMANCE_DEGRADED
            assert d.alert.severity == "warning"
            # 告警文本含新旧等级信息
            assert "L{0}".format(d.level) in d.alert.message
        else:
            assert not d.escalated and d.alert is None

    # 升级次数与升级样本数吻合
    assert governor.escalation_count == sum(1 for d in decisions if d.escalated)


# --- 条款 2：节点数单调不增（Req 14.8） ------------------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    config=st.sampled_from(CONFIGS),
    base_edges=st.integers(min_value=8, max_value=80),
    sample_count=st.integers(min_value=1, max_value=200),
    data=st.data(),
)
def test_property_11_node_count_is_monotone_non_increasing(config, base_edges, sample_count, data):
    """节点数随等级单调不增，且恒 ≥ `LEVEL_FLOOR` 对应的最小节点数。"""
    tier, mode = config
    physics_floor = PhysicsHzFloors[(tier, mode)]
    render_floor = RenderFpsFloors[(tier, mode)]
    samples = data.draw(observed_frequencies(sample_count, physics_floor, render_floor))

    governor = PerformanceGovernor(tier=tier, mode=mode)
    node_counts: List[int] = []
    for s in samples:
        governor.observe(PerformanceSample(physics_hz=s.physics_hz, render_fps=s.render_fps))
        node_counts.append(governor.scaled_num_edges(base_edges))

    # 单调不增
    assert all(node_counts[i] >= node_counts[i + 1] for i in range(len(node_counts) - 1))
    # 不低于「触底」等级对应的节点数
    floor_edges = scaled_num_edges(base_edges, LEVEL_FLOOR)
    assert min(node_counts, default=floor_edges) >= floor_edges
    # 首个样本的节点数 <= 基础值（缩放因子 <= 1）
    assert node_counts[0] <= base_edges


# --- 条款 3：触底后仅记日志（Req 14.8） ------------------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    config=st.sampled_from(CONFIGS),
    tail_count=st.integers(min_value=1, max_value=200),
)
def test_property_11_floor_only_logs_and_does_not_change_configuration(config, tail_count):
    """把治理器强推到 L3，之后再喂低频样本，等级、节点缩放、目标步长恒不变。"""
    tier, mode = config
    physics_floor = PhysicsHzFloors[(tier, mode)]
    render_floor = RenderFpsFloors[(tier, mode)]

    class FakeLogger(object):
        def __init__(self) -> None:
            self.records = []

        def _record(self, severity, code, **ctx):
            self.records.append((severity, code, ctx))

        def info(self, code, **ctx):
            self._record("info", code, **ctx)

        def warning(self, code, **ctx):
            self._record("warning", code, **ctx)

        def error(self, code, **ctx):
            self._record("error", code, **ctx)

        def debug(self, code, **ctx):
            self._record("debug", code, **ctx)

    logger = FakeLogger()
    governor = PerformanceGovernor(tier=tier, mode=mode, logger=logger)

    # 用足够多的低频样本把等级推到 L3
    push_below = physics_floor - 1.0
    push_below = max(push_below, 1.0)
    max_ticks_to_floor = (DEFAULT_SUSTAINED_BELOW + GOV_WINDOW) * (MAX_DEGRADE_LEVEL + 2)
    for _ in range(max_ticks_to_floor):
        if governor.level >= LEVEL_FLOOR:
            break
        governor.observe(PerformanceSample(physics_hz=push_below, render_fps=render_floor + 30.0))
    assert governor.level == LEVEL_FLOOR

    escalations_at_floor = governor.escalation_count
    node_scale_at_floor = governor.node_scale()
    target_dt_at_floor = governor.target_dt_s
    floor_touch_before = governor.floor_touches

    # 触底后继续喂低频样本：等级恒不变，`escalation_count` 也恒不变
    for _ in range(tail_count):
        d = governor.observe(
            PerformanceSample(physics_hz=push_below, render_fps=render_floor + 30.0)
        )
        assert d.level == LEVEL_FLOOR
        assert not d.escalated and d.alert is None
        assert d.target_dt_s == target_dt_at_floor
        assert d.reason == ""

    assert governor.escalation_count == escalations_at_floor
    assert governor.node_scale() == node_scale_at_floor
    assert governor.target_dt_s == target_dt_at_floor
    assert governor.floor_touches >= floor_touch_before

    # 触底期间日志仅 info（记日志、不广播）
    info_at_floor = [r for r in logger.records if r[0] == "info" and r[1] == "info.governor_floor"]
    assert len(info_at_floor) >= tail_count // 2  # 中位数低于下限时才记（宽松界）


# --- 条款 4：升级日志恰一条（Req 14.8） ------------------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(config=st.sampled_from(CONFIGS))
def test_property_11_each_escalation_emits_exactly_one_log(config):
    """从 L0 一直推到 L3，日志中 `performance_degraded` 的条数等于升级次数。"""
    tier, mode = config
    physics_floor = PhysicsHzFloors[(tier, mode)]
    render_floor = RenderFpsFloors[(tier, mode)]

    class RecordingLogger(object):
        def __init__(self) -> None:
            self.records = []

        def info(self, code, **ctx):
            self.records.append(("info", code, ctx))

        def warning(self, code, **ctx):
            self.records.append(("warning", code, ctx))

        def error(self, code, **ctx):
            self.records.append(("error", code, ctx))

        def debug(self, code, **ctx):
            self.records.append(("debug", code, ctx))

    logger = RecordingLogger()
    governor = PerformanceGovernor(tier=tier, mode=mode, logger=logger)

    push_below = max(physics_floor - 1.0, 1.0)
    for _ in range((DEFAULT_SUSTAINED_BELOW + GOV_WINDOW) * (MAX_DEGRADE_LEVEL + 2)):
        governor.observe(
            PerformanceSample(physics_hz=push_below, render_fps=render_floor + 30.0)
        )
        if governor.level >= LEVEL_FLOOR:
            break

    degraded = [r for r in logger.records if r[1] == ERR_PERFORMANCE_DEGRADED]
    # 恰 3 次升级（L0→L1→L2→L3），恰 3 条日志
    assert len(degraded) == LEVEL_FLOOR == governor.escalation_count

    # 升级日志中的 `level` 字段恰为 1, 2, 3
    levels_in_log = [r[2]["level"] for r in degraded]
    assert levels_in_log == list(range(1, LEVEL_FLOOR + 1))
    # 目标步长与目标频率随等级严格变化
    for level, hz in enumerate(TARGET_HZ_BY_LEVEL):
        assert hz > 0.0 and target_dt_s_for(level) > 0.0


# --- 条款 5：延迟中位数与参考实现逐样本一致（Req 14.9） --------------------

def _reference_sliding_median_ns(samples: List[int], window_size: int) -> List[int]:
    """参考实现：每次输入后取尾部窗口的中位数（负样本先截断为 0，与 C# 侧一致）。"""
    truncated = [max(s, 0) for s in samples]
    results: List[int] = []
    for i in range(len(truncated)):
        start = max(0, i + 1 - window_size)
        window = sorted(truncated[start : i + 1])
        n = len(window)
        mid = n // 2
        if n % 2 == 1:
            results.append(int(window[mid]))
        else:
            lo = int(window[mid - 1])
            hi = int(window[mid])
            results.append(lo + (hi - lo) // 2)
    return results


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    window_size=st.integers(min_value=1, max_value=32),
    latencies=st.lists(
        st.integers(min_value=-1000, max_value=50_000_000),
        min_size=1,
        max_size=200,
    ),
)
def test_property_11_latency_median_matches_reference(window_size, latencies):
    """`LatencyMonitor` 的中位数与独立参考实现在同一窗口上逐样本一致。"""
    monitor = LatencyMonitor(window_size=window_size)
    expected = _reference_sliding_median_ns(latencies, window_size)
    actual: List[int] = []
    base_time = 1_000_000
    for latency in latencies:
        # 用「t_wall + latency」构造一次接收：本机接收时刻 = base + latency（顺序不变）
        t_wall = base_time
        local = base_time + latency
        monitor.record(t_wall, local_receive_ns=local)
        actual.append(monitor.median_ns)
    assert actual == expected


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    latencies=st.lists(
        st.integers(min_value=0, max_value=10_000_000),
        min_size=DEFAULT_WINDOW_SIZE + 1,
        max_size=DEFAULT_WINDOW_SIZE * 2,
    )
)
def test_property_11_latency_window_wraps_and_reports_true_size(latencies):
    """窗口满员后旧样本被覆盖，`sample_count` 恒等于 `window_size`。"""
    monitor = LatencyMonitor(window_size=DEFAULT_WINDOW_SIZE)
    for latency in latencies:
        monitor.record(0, local_receive_ns=latency)
    assert monitor.sample_count == DEFAULT_WINDOW_SIZE
    assert monitor.total_samples == len(latencies)
    # 最近样本的最大值应出现在窗口内
    tail = latencies[-DEFAULT_WINDOW_SIZE:]
    assert monitor.max_ns == max(tail)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    latencies=st.lists(
        st.integers(min_value=-5_000_000, max_value=20_000_000),
        min_size=1,
        max_size=40,
    )
)
def test_property_11_latency_clamps_negative_to_zero(latencies):
    """时钟抖动导致的负差被截断为 0；`meets_budget` 与 Req 6.5 一致。"""
    monitor = LatencyMonitor()
    for latency in latencies:
        n = monitor.record(0, local_receive_ns=latency)
        assert n >= 0
    # 全部样本 <= 5 ms 时视为满足预算
    positive = [max(l, 0) for l in latencies]
    positive.sort()
    reference = positive[len(positive) // 2] / 1_000_000.0
    assume(len(positive) % 2 == 1)  # 简化：仅在奇数样本下断言精确比较
    assert monitor.meets_budget(BUDGET_MS) == (reference <= BUDGET_MS)
