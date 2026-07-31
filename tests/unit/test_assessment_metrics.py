"""纯函数指标核心（任务 10.1，Req 12.1–12.4、17.2）。"""

from __future__ import annotations

import math
import subprocess
import sys
from dataclasses import dataclass

import pytest

from sim.assessment import metrics
from sim.core import units


@dataclass(frozen=True)
class FakeContact:
    """`WallContactEvent` 的结构化替身：只需 `.t_sim` 与 `.force_n`。"""

    t_sim: float
    force_n: float


def straight_centerline(spacing_mm: float = 2.0, count: int = 11) -> metrics.Centerline:
    """沿 +x 等间距排布的直线中心线，便于手算弧长。"""
    points = [(i * spacing_mm, 0.0, 0.0) for i in range(count)]
    return metrics.Centerline(
        points_mm=points,
        radii_mm=[1.5] * count,
        arc_length_mm=[i * spacing_mm for i in range(count)],
        segments=[
            {"label": "aortic_arch_entry", "sample_range": [0, 3], "parent": None},
            {"label": "ICA_left", "sample_range": [4, 7], "parent": "aortic_arch_entry"},
            {"label": "MCA_M1_left", "sample_range": [8, 10], "parent": "ICA_left"},
        ],
    )


class TestModuleIsolation:
    def test_module_imports_without_sofa_zmq_or_bus(self):
        """Req 17.2 / 9.7：指标核心可在只有标准库的解释器里独立导入。"""
        script = (
            "import sys; "
            "import sim.assessment.metrics as m; "
            "loaded = set(sys.modules); "
            "assert not {'Sofa', 'SofaRuntime', 'zmq', 'msgpack'} & loaded, loaded; "
            "assert not [n for n in loaded if n.startswith('sim.bus') "
            "or n.startswith('sim.haptics')], loaded; "
            "print(m.count_wall_contacts([]))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == "0"

    def test_bus_schema_event_is_accepted_structurally(self):
        """鸭子类型：真正的 `WallContactEvent` 也能直接喂进指标函数。"""
        from sim.bus.schema import WallContactEvent

        events = [
            WallContactEvent(
                t_sim=t,
                instrument_id="gw",
                node_index=3,
                position_mm=(1.0, 2.0, 3.0),
                normal=(0.0, 0.0, 1.0),
                force_n=f,
            )
            for t, f in ((0.0, 0.0), (1.0, 2.0))
        ]
        assert metrics.count_wall_contacts(events) == 2
        assert metrics.cumulative_force(events) == pytest.approx(1.0)


class TestCountWallContacts:
    def test_empty_sequence_is_zero(self):
        assert metrics.count_wall_contacts([]) == 0

    def test_counts_every_event_including_duplicates(self):
        events = [FakeContact(0.5, 0.2), FakeContact(0.5, 0.4), FakeContact(1.0, 0.1)]
        assert metrics.count_wall_contacts(events) == 3

    def test_accepts_generators(self):
        assert metrics.count_wall_contacts(FakeContact(i * 0.1, 1.0) for i in range(4)) == 4


class TestCumulativeForce:
    def test_empty_and_single_sample_are_zero(self):
        assert metrics.cumulative_force([]) == 0.0
        assert metrics.cumulative_force([FakeContact(1.0, 5.0)]) == 0.0

    def test_constant_force_integrates_to_force_times_duration(self):
        # 2 N 持续 3 s → 6 N·s
        events = [FakeContact(t, 2.0) for t in (0.0, 1.0, 2.0, 3.0)]
        assert metrics.cumulative_force(events) == pytest.approx(6.0)

    def test_linear_ramp_uses_trapezoid_rule(self):
        # 0 N → 4 N 线性上升，历时 2 s → ½·4·2 = 4 N·s
        events = [FakeContact(0.0, 0.0), FakeContact(2.0, 4.0)]
        assert metrics.cumulative_force(events) == pytest.approx(4.0)

    def test_result_is_independent_of_input_order(self):
        events = [FakeContact(0.0, 1.0), FakeContact(0.5, 3.0), FakeContact(1.0, 1.0)]
        assert metrics.cumulative_force(list(reversed(events))) == pytest.approx(
            metrics.cumulative_force(events)
        )

    def test_prefix_in_time_is_monotone_non_decreasing(self):
        events = [FakeContact(t, 1.0 + t) for t in (0.0, 0.4, 0.9, 1.5)]
        prefixes = [metrics.cumulative_force(events[: n + 1]) for n in range(len(events))]
        assert all(b >= a >= 0.0 for a, b in zip(prefixes, prefixes[1:]))

    def test_same_timestamp_events_form_zero_width_trapezoids(self):
        # 同一 Physics_Tick 内的两个接触事件不产生额外冲量
        events = [FakeContact(0.0, 1.0), FakeContact(0.0, 9.0), FakeContact(1.0, 1.0)]
        assert metrics.cumulative_force(events) == pytest.approx(5.0)

    def test_concatenation_differs_only_by_joining_trapezoid(self):
        left = [FakeContact(0.0, 1.0), FakeContact(1.0, 1.0)]
        right = [FakeContact(2.0, 3.0), FakeContact(3.0, 3.0)]
        join = 0.5 * (1.0 + 3.0) * (2.0 - 1.0)
        assert metrics.cumulative_force(left + right) == pytest.approx(
            metrics.cumulative_force(left) + metrics.cumulative_force(right) + join
        )

    @pytest.mark.parametrize(
        "bad",
        [FakeContact(-0.1, 1.0), FakeContact(0.0, -1.0), FakeContact(float("nan"), 1.0)],
    )
    def test_rejects_values_outside_the_unit_contract(self, bad):
        with pytest.raises(units.UnitSystemError):
            metrics.cumulative_force([bad, FakeContact(1.0, 1.0)])


class TestPolylineLength:
    def test_fewer_than_two_points_is_zero(self):
        assert metrics.polyline_length([]) == 0.0
        assert metrics.polyline_length([(1.0, 2.0, 3.0)]) == 0.0

    def test_sums_euclidean_distances(self):
        pts = [(0.0, 0.0, 0.0), (3.0, 4.0, 0.0), (3.0, 4.0, 12.0)]
        assert metrics.polyline_length(pts) == pytest.approx(17.0)

    def test_is_invariant_to_collinear_resampling(self):
        coarse = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)]
        fine = [(0.0, 0.0, 0.0), (2.5, 0.0, 0.0), (7.5, 0.0, 0.0), (10.0, 0.0, 0.0)]
        assert metrics.polyline_length(fine) == pytest.approx(metrics.polyline_length(coarse))

    def test_rejects_malformed_points(self):
        with pytest.raises(metrics.MetricsError):
            metrics.polyline_length([(0.0, 0.0), (1.0, 1.0)])
        with pytest.raises(units.UnitSystemError):
            metrics.polyline_length([(0.0, 0.0, 0.0), (1.0, 1.0, float("inf"))])


class TestPathLengthRatio:
    def test_ratio_is_one_when_trajectory_equals_the_centerline(self):
        cl = straight_centerline()
        traj = cl.points_mm[0:11]
        assert metrics.path_length_ratio(traj, cl, "aortic_arch_entry", "MCA_M1_left") == (
            pytest.approx(1.0)
        )

    def test_ratio_equals_trajectory_length_over_arc_length(self):
        cl = straight_centerline()  # 采样点间距 2 mm，段 0..7 共 14 mm
        reference = metrics.centerline_arc_length_mm(cl, "aortic_arch_entry", "ICA_left")
        assert reference == pytest.approx(14.0)
        traj = [(0.0, 0.0, 0.0), (0.0, 0.0, 21.0)]
        ratio = metrics.path_length_ratio(traj, cl, "aortic_arch_entry", "ICA_left")
        assert ratio == pytest.approx(21.0 / 14.0)

    def test_segment_order_does_not_change_the_reference_length(self):
        cl = straight_centerline()
        forward = metrics.centerline_arc_length_mm(cl, "aortic_arch_entry", "MCA_M1_left")
        backward = metrics.centerline_arc_length_mm(cl, "MCA_M1_left", "aortic_arch_entry")
        assert forward == pytest.approx(backward)

    def test_returns_none_without_centerline(self):
        """Req 2.3 / 12.4：缺少 Centerline 时该指标不可用。"""
        traj = [(0.0, 0.0, 0.0), (5.0, 0.0, 0.0)]
        assert metrics.path_length_ratio(traj, None, "ICA_left", "MCA_M1_left") is None

        unavailable = metrics.Centerline.from_mapping(
            None, {"model_id": "cada_001", "centerline_available": False, "segments": []}
        )
        assert unavailable.available is False
        assert metrics.path_length_ratio(traj, unavailable, "ICA_left", "MCA_M1_left") is None

    def test_returns_none_when_label_is_not_annotated(self):
        cl = straight_centerline()
        assert metrics.path_length_ratio(
            cl.points_mm, cl, "aortic_arch_entry", "MCA_M2_right"
        ) is None

    def test_returns_none_when_reference_arc_length_is_degenerate(self):
        cl = metrics.Centerline(
            points_mm=[(0.0, 0.0, 0.0), (0.0, 0.0, 0.0)],
            radii_mm=[1.0, 1.0],
            segments=[{"label": "ICA_left", "sample_range": [0, 1]}],
        )
        assert metrics.path_length_ratio(cl.points_mm, cl, "ICA_left", "ICA_left") is None

    def test_empty_trajectory_yields_zero_ratio(self):
        cl = straight_centerline()
        assert metrics.path_length_ratio([], cl, "aortic_arch_entry", "ICA_left") == 0.0


class TestCenterlineModel:
    def test_from_mapping_reads_the_asset_file_shape(self):
        cl = metrics.Centerline.from_mapping(
            {
                "points_mm": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]],
                "radii_mm": [2.0, 2.1],
                "arc_length_mm": [0.0, 1.0],
            },
            {
                "model_id": "cada_001",
                "centerline_available": True,
                "segments": [{"label": "ICA_left", "sample_range": [0, 1], "parent": None}],
            },
        )
        assert cl.available is True
        assert cl.model_id == "cada_001"
        assert cl.points_mm == ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0))
        assert cl.segment("ICA_left").sample_range == (0, 1)
        assert cl.segment("ICA_right") is None

    def test_labels_cover_the_requirement_2_2_domain(self):
        assert metrics.SEGMENT_LABELS == (
            "aortic_arch_entry",
            "ICA_left",
            "ICA_right",
            "MCA_M1_left",
            "MCA_M1_right",
            "MCA_M2_left",
            "MCA_M2_right",
        )

    def test_rejects_inconsistent_or_out_of_range_data(self):
        with pytest.raises(metrics.MetricsError):
            metrics.Centerline(points_mm=[(0.0, 0.0, 0.0)], radii_mm=[1.0, 2.0])
        with pytest.raises(metrics.MetricsError):
            metrics.Centerline(
                points_mm=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0)],
                segments=[{"label": "ICA_left", "sample_range": [0, 5]}],
            )
        with pytest.raises(metrics.MetricsError):
            metrics.CenterlineSegment(label="ICA_left", sample_range=(4, 2))


class TestFluoroscopyTime:
    def test_no_intervals_is_zero(self):
        assert metrics.fluoroscopy_time([], []) == 0.0

    def test_sums_interval_durations(self):
        intervals = [metrics.Interval(1.0, 3.5), (10.0, 11.0)]
        assert metrics.fluoroscopy_time(intervals) == pytest.approx(3.5)

    def test_overlapping_intervals_count_once(self):
        intervals = [(0.0, 5.0), (2.0, 7.0), (6.0, 6.5)]
        assert metrics.fluoroscopy_time(intervals) == pytest.approx(7.0)

    def test_paused_time_is_excluded(self):
        """Req 15.5：暂停期间 fluoroscopy_time 不推进。"""
        intervals = [(0.0, 10.0)]
        pauses = [(2.0, 4.0), (8.0, 12.0)]
        assert metrics.fluoroscopy_time(intervals, pauses) == pytest.approx(6.0)

    def test_pause_fully_covering_the_interval_yields_zero(self):
        assert metrics.fluoroscopy_time([(3.0, 4.0)], [(0.0, 9.0)]) == 0.0

    def test_pause_inside_interval_splits_it(self):
        remaining = metrics.subtract_intervals([(0.0, 6.0)], [(2.0, 3.0)])
        assert [(iv.start_s, iv.end_s) for iv in remaining] == [(0.0, 2.0), (3.0, 6.0)]

    def test_never_exceeds_the_enclosing_procedure_window(self):
        procedure_s = 12.0
        intervals = [(0.0, 4.0), (5.0, 9.0), (9.0, 12.0)]
        pauses = [(6.0, 7.0)]
        assert metrics.fluoroscopy_time(intervals, pauses) <= procedure_s

    def test_rejects_reversed_or_negative_intervals(self):
        with pytest.raises(metrics.MetricsError):
            metrics.Interval(5.0, 1.0)
        with pytest.raises(units.UnitSystemError):
            metrics.Interval(-1.0, 1.0)
        with pytest.raises(units.UnitSystemError):
            metrics.fluoroscopy_time([(0.0, math.inf)])
