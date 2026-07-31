"""Property 14: 指标计算不变量（任务 10.2）。

design.md「Correctness Properties」原文：

    *对于任意* Wall_Contact_Event 序列，`wall_contact_events` 等于序列长度、
    `cumulative_force` 为按时间的梯形积分且非负、对时间前缀单调不减、对序列拼接可加，
    空序列结果为零；*对于任意*尖端轨迹，其长度在插入共线中间点后不变（重采样不变性），
    `path_length_ratio` 等于轨迹长度除以起点段到目标段的中心线弧长，轨迹恰为该中心线
    时比值为 1（数值容差内），无 Centerline 时返回空值；Session 汇总恒包含全部 7 项
    指标键且类型正确。

**Validates: Requirements 12.1, 12.2, 12.3, 12.4**

覆盖范围说明：本文件针对纯函数指标核心 `sim/assessment/metrics.py`（任务 10.1）验证上述
不变量中与「事件序列 → 指标数值」有关的全部条款。属性末句「Session 汇总恒包含全部 7 项
指标键且类型正确」依赖 `SessionRunner`（任务 10.4 尚未实现），由任务 10.5 的 Property 13
测试与 10.4 的单元测试覆盖，本文件不重复。

数值口径：所有生成量级都被约束在 mm–N–s 一致单位制的合理范围内（坐标 ≤100 mm、
力 ≤20 N、时间 ≤600 s）并量化到 1e-4，使梯形积分与折线长度的累积浮点误差远小于
断言容差（相对 1e-9）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Sequence, Tuple

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from sim.assessment import metrics
from tests.pbt_settings import MAX_EXAMPLES

pytestmark = pytest.mark.property

REL_TOL = 1e-9
ABS_TOL = 1e-9


# --- 结构化替身与生成器 ------------------------------------------------------

@dataclass(frozen=True)
class Contact(object):
    """`WallContactEvent` 的结构化（鸭子类型）替身：仅 `.t_sim`（s）与 `.force_n`（N）。"""

    t_sim: float
    force_n: float


def _q(value: float, digits: int = 4) -> float:
    return round(value, digits)


times = st.floats(min_value=0.0, max_value=600.0, allow_nan=False, allow_infinity=False).map(_q)
forces = st.floats(min_value=0.0, max_value=20.0, allow_nan=False, allow_infinity=False).map(_q)
coords = st.floats(min_value=-100.0, max_value=100.0, allow_nan=False, allow_infinity=False).map(_q)

vec3 = st.tuples(coords, coords, coords)
contacts = st.builds(Contact, t_sim=times, force_n=forces)
contact_lists = st.lists(contacts, min_size=0, max_size=25)
trajectories = st.lists(vec3, min_size=0, max_size=20)


@st.composite
def contacts_with_permutation(draw) -> Tuple[List[Contact], List[Contact]]:
    events = draw(st.lists(contacts, min_size=1, max_size=20))
    return events, list(draw(st.permutations(events)))


@st.composite
def time_ordered_contacts(draw) -> List[Contact]:
    """按 (t_sim, force_n) 升序排列的事件序列，用于前缀与拼接口径。"""
    events = draw(st.lists(contacts, min_size=0, max_size=20))
    return sorted(events, key=lambda e: (e.t_sim, e.force_n))


@st.composite
def labelled_centerlines(draw) -> Tuple[metrics.Centerline, str, str]:
    """带 2–3 个连续命名段的中心线，返回 (centerline, start_label, target_label)。"""
    labels = draw(
        st.lists(st.sampled_from(metrics.SEGMENT_LABELS), min_size=2, max_size=3, unique=True)
    )
    count = draw(st.integers(min_value=len(labels), max_value=14))
    points = draw(st.lists(vec3, min_size=count, max_size=count))
    cuts = sorted(
        draw(
            st.lists(
                st.integers(min_value=1, max_value=count - 1),
                min_size=len(labels) - 1,
                max_size=len(labels) - 1,
                unique=True,
            )
        )
    )
    bounds = [0] + cuts + [count]
    segments = [
        {
            "label": label,
            "sample_range": [bounds[i], bounds[i + 1] - 1],
            "parent": labels[i - 1] if i > 0 else None,
        }
        for i, label in enumerate(labels)
    ]
    radii = draw(
        st.lists(
            st.floats(min_value=0.2, max_value=5.0, allow_nan=False, allow_infinity=False).map(_q),
            min_size=count,
            max_size=count,
        )
    )
    cl = metrics.Centerline(points_mm=points, radii_mm=radii, segments=segments, model_id="gen")
    return cl, labels[0], labels[-1]


@st.composite
def interval_sets(draw) -> Tuple[float, List[Tuple[float, float]], List[Tuple[float, float]]]:
    """(窗口时长 W, 透视开启区间, 暂停区间)，两组区间都落在 [0, W] 内。"""
    window = draw(st.floats(min_value=1.0, max_value=300.0, allow_nan=False,
                            allow_infinity=False).map(_q))
    bound = st.floats(min_value=0.0, max_value=window, allow_nan=False,
                      allow_infinity=False).map(_q)
    pair = st.tuples(bound, bound).map(lambda p: (min(p), max(p)))
    on = draw(st.lists(pair, min_size=0, max_size=8))
    pauses = draw(st.lists(pair, min_size=0, max_size=6))
    return window, on, pauses


# --- 辅助参考实现（独立于被测代码的朴素算法） --------------------------------

def _trapezoid_reference(events: Sequence[Contact]) -> float:
    samples = sorted((e.t_sim, e.force_n) for e in events)
    return math.fsum(
        0.5 * (f0 + f1) * (t1 - t0)
        for (t0, f0), (t1, f1) in zip(samples, samples[1:])
    )


def _dist(a, b) -> float:
    return math.sqrt((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2 + (b[2] - a[2]) ** 2)


def _intersection_duration(a: Sequence[metrics.Interval],
                           b: Sequence[metrics.Interval]) -> float:
    """两组（已归并的）区间交集总时长，朴素双循环参考实现。"""
    return math.fsum(
        max(0.0, min(x.end_s, y.end_s) - max(x.start_s, y.start_s))
        for x in a
        for y in b
    )


# --- 条款 1：wall_contact_events 等于序列长度（Req 12.1、12.2） ---------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(events=contact_lists)
def test_property_14_count_equals_sequence_length(events):
    assert metrics.count_wall_contacts(events) == len(events)
    # 生成器（非 Sequence）路径同样按元素计数
    assert metrics.count_wall_contacts(iter(events)) == len(events)


# --- 条款 2：cumulative_force 为梯形积分、非负、空序列为零（Req 12.3） --------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(events=contact_lists)
def test_property_14_cumulative_force_is_non_negative_trapezoid(events):
    value = metrics.cumulative_force(events)
    assert value >= 0.0
    assert value == pytest.approx(_trapezoid_reference(events), rel=REL_TOL, abs=ABS_TOL)
    if len(events) < 2:
        assert value == 0.0  # 空序列与单点序列结果为零


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(data=contacts_with_permutation())
def test_property_14_cumulative_force_is_order_independent(data):
    events, shuffled = data
    assert metrics.cumulative_force(shuffled) == pytest.approx(
        metrics.cumulative_force(events), rel=REL_TOL, abs=ABS_TOL
    )


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(force=forces, start=times,
       steps=st.lists(st.floats(min_value=0.0, max_value=10.0, allow_nan=False,
                                allow_infinity=False).map(_q), min_size=1, max_size=12))
def test_property_14_constant_force_integrates_to_force_times_duration(force, start, steps):
    stamps = [start]
    for step in steps:
        stamps.append(_q(stamps[-1] + step))
    events = [Contact(t, force) for t in stamps]
    expected = force * (stamps[-1] - stamps[0])
    assert metrics.cumulative_force(events) == pytest.approx(expected, rel=1e-9, abs=1e-9)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(events=time_ordered_contacts(), cuts=st.lists(times, min_size=1, max_size=6))
def test_property_14_cumulative_force_is_monotone_in_time_prefix(events, cuts):
    """对时间前缀单调不减：截止时刻越晚，累积冲量不减。"""
    prefixes = [
        metrics.cumulative_force([e for e in events if e.t_sim <= cut])
        for cut in sorted(cuts)
    ]
    assert all(value >= 0.0 for value in prefixes)
    for earlier, later in zip(prefixes, prefixes[1:]):
        assert later >= earlier - ABS_TOL
    assert metrics.cumulative_force(events) >= (prefixes[-1] - ABS_TOL if prefixes else 0.0)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(events=time_ordered_contacts(), split=st.integers(min_value=0, max_value=20))
def test_property_14_cumulative_force_is_additive_over_concatenation(events, split):
    """拼接可加：整体积分 = 两段积分 + 跨接梯形；任一段为空或首尾同时刻时严格可加。"""
    index = split % (len(events) + 1)
    left, right = events[:index], events[index:]
    whole = metrics.cumulative_force(events)
    parts = metrics.cumulative_force(left) + metrics.cumulative_force(right)
    if left and right:
        join = 0.5 * (left[-1].force_n + right[0].force_n) * (right[0].t_sim - left[-1].t_sim)
    else:
        join = 0.0
    assert whole == pytest.approx(parts + join, rel=REL_TOL, abs=ABS_TOL)
    if not left or not right or left[-1].t_sim == right[0].t_sim:
        assert whole == pytest.approx(parts, rel=REL_TOL, abs=ABS_TOL)


# --- 条款 3：轨迹长度的重采样不变性与三角不等式（Req 12.4） -------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(points=trajectories,
       alphas=st.lists(st.floats(min_value=0.0, max_value=1.0, allow_nan=False,
                                 allow_infinity=False), min_size=1, max_size=20))
def test_property_14_polyline_length_is_invariant_under_collinear_resampling(points, alphas):
    baseline = metrics.polyline_length(points)
    resampled = []  # type: List[Tuple[float, float, float]]
    for i, point in enumerate(points):
        resampled.append(point)
        if i + 1 < len(points):
            nxt = points[i + 1]
            alpha = alphas[i % len(alphas)]
            resampled.append(tuple(
                point[k] + alpha * (nxt[k] - point[k]) for k in range(3)
            ))
    assert metrics.polyline_length(resampled) == pytest.approx(
        baseline, rel=1e-9, abs=1e-9
    )


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(points=trajectories)
def test_property_14_polyline_length_satisfies_triangle_inequality(points):
    length = metrics.polyline_length(points)
    assert length >= 0.0
    if len(points) >= 2:
        assert length >= _dist(points[0], points[-1]) - 1e-9
    else:
        assert length == 0.0


# --- 条款 4：path_length_ratio 的定义、比值为 1 与空值语义（Req 12.4、2.3） ---

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(fixture=labelled_centerlines())
def test_property_14_path_length_ratio_is_one_for_the_centerline_itself(fixture):
    cl, start, target = fixture
    reference = metrics.centerline_arc_length_mm(cl, start, target)
    assert reference is not None
    assume(reference > 0.0)
    lo = min(cl.segment(start).sample_range[0], cl.segment(target).sample_range[0])
    hi = max(cl.segment(start).sample_range[1], cl.segment(target).sample_range[1])
    traj = cl.points_mm[lo:hi + 1]
    ratio = metrics.path_length_ratio(traj, cl, start, target)
    assert ratio == pytest.approx(1.0, rel=1e-9, abs=1e-9)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(fixture=labelled_centerlines(), traj=trajectories)
def test_property_14_path_length_ratio_equals_length_over_arc_length(traj, fixture):
    cl, start, target = fixture
    reference = metrics.centerline_arc_length_mm(cl, start, target)
    ratio = metrics.path_length_ratio(traj, cl, start, target)
    if reference is None or reference <= 0.0:
        assert ratio is None  # 参考弧长退化 → 指标不可用
    else:
        assert ratio == pytest.approx(
            metrics.polyline_length(traj) / reference, rel=REL_TOL, abs=ABS_TOL
        )


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(traj=trajectories, fixture=labelled_centerlines())
def test_property_14_path_length_ratio_is_none_without_centerline(traj, fixture):
    cl, start, target = fixture
    # 无 Centerline 对象
    assert metrics.path_length_ratio(traj, None, start, target) is None
    # VMTK 提取失败：available=False（Req 2.3）
    unavailable = metrics.Centerline.from_mapping(
        None, {"model_id": "gen", "centerline_available": False, "segments": []}
    )
    assert metrics.path_length_ratio(traj, unavailable, start, target) is None
    # 段未标注
    annotated = {seg.label for seg in cl.segments}
    missing = [label for label in metrics.SEGMENT_LABELS if label not in annotated]
    assume(missing)
    assert metrics.path_length_ratio(traj, cl, start, missing[0]) is None
    assert metrics.path_length_ratio(traj, cl, missing[0], target) is None


# --- 条款 5：fluoroscopy_time 不超过窗口且扣除暂停（Req 12.1、10.5、15.5） ----

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(fixture=interval_sets())
def test_property_14_fluoroscopy_time_is_bounded_and_excludes_pauses(fixture):
    window, on, pauses = fixture
    total_on = metrics.fluoroscopy_time(on)
    effective = metrics.fluoroscopy_time(on, pauses)

    # 落在包围窗口之内，且扣除暂停后不增加
    assert 0.0 <= effective <= total_on + ABS_TOL
    assert total_on <= window + ABS_TOL
    assert effective <= window + ABS_TOL

    # 扣除量恰为开启区间与暂停区间的交集时长
    merged_on = metrics.merge_intervals(on)
    merged_pause = metrics.merge_intervals(pauses)
    overlap = _intersection_duration(merged_on, merged_pause)
    assert effective == pytest.approx(total_on - overlap, rel=1e-9, abs=1e-9)

    # 剩余区间与任何暂停区间都不再相交
    remaining = metrics.subtract_intervals(on, pauses)
    assert _intersection_duration(remaining, merged_pause) == pytest.approx(0.0, abs=1e-9)
    assert metrics.total_duration(remaining) == pytest.approx(effective, rel=1e-9, abs=1e-9)
