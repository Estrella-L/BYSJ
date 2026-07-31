"""SegmentLocator 段归属查询（任务 10.3，Req 2.2、2.3、12.5、12.6、17.2）。"""

from __future__ import annotations

import subprocess
import sys

import pytest

from sim.assessment import metrics
from sim.assessment.segment_locator import (
    DEFAULT_MEMBERSHIP_K,
    SegmentLocator,
)


def straight_centerline(spacing_mm: float = 2.0, radius_mm: float = 1.5) -> metrics.Centerline:
    """沿 +x 等间距排布的直线中心线，段划分与 segments.json 示例同构。"""
    count = 12
    return metrics.Centerline(
        points_mm=[(i * spacing_mm, 0.0, 0.0) for i in range(count)],
        radii_mm=[radius_mm] * count,
        arc_length_mm=[i * spacing_mm for i in range(count)],
        segments=[
            {"label": "aortic_arch_entry", "sample_range": [0, 3], "parent": None},
            {"label": "ICA_left", "sample_range": [4, 7], "parent": "aortic_arch_entry"},
            {"label": "MCA_M1_left", "sample_range": [8, 9], "parent": "ICA_left"},
        ],
        model_id="cada_001",
    )


class TestModuleIsolation:
    def test_module_imports_without_sofa_zmq_or_bus(self):
        """Req 17.2 / 9.7：段归属查询可在只有标准库的解释器里独立导入。"""
        script = (
            "import sys; "
            "from sim.assessment.segment_locator import SegmentLocator; "
            "loaded = set(sys.modules); "
            "assert not {'Sofa', 'SofaRuntime', 'zmq', 'msgpack'} & loaded, loaded; "
            "assert not [n for n in loaded if n.startswith('sim.bus') "
            "or n.startswith('sim.haptics')], loaded; "
            "print(SegmentLocator().locate((0.0, 0.0, 0.0)))"
        )
        proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == "None"


class TestLocate:
    def test_point_on_sample_returns_owning_segment(self):
        """Req 2.2：落在采样点上的尖端归属该采样点所属命名段。"""
        loc = SegmentLocator(straight_centerline())
        assert loc.locate((0.0, 0.0, 0.0)) == "aortic_arch_entry"
        assert loc.locate((8.0, 0.0, 0.0)) == "ICA_left"
        assert loc.locate((16.0, 0.0, 0.0)) == "MCA_M1_left"

    def test_point_inside_lumen_between_samples_is_inside(self):
        """采样点之间、管腔内的点仍判为在段内（默认 k 覆盖半个采样间距）。"""
        loc = SegmentLocator(straight_centerline())
        assert loc.locate((9.0, 0.5, 0.0)) == "ICA_left"

    def test_point_beyond_k_times_radius_returns_none(self):
        """距最近采样点超过 k×radius 的点不属于任何段（尖端在血管外）。"""
        loc = SegmentLocator(straight_centerline())
        # 最近采样点为 (8,0,0)，径向距离 3.0 mm > 1.5 × 1.5 mm
        assert loc.locate((8.0, 3.0, 0.0)) is None

    def test_k_scales_membership_threshold(self):
        """k 可配置：同一点在较大 k 下被判为在段内。"""
        cl = straight_centerline()
        strict = SegmentLocator(cl, k=1.0)
        loose = SegmentLocator(cl, k=3.0)
        probe = (8.0, 2.0, 0.0)  # 距离 2.0 mm，半径 1.5 mm
        assert strict.locate(probe) is None
        assert loose.locate(probe) == "ICA_left"

    def test_boundary_distance_equal_to_threshold_is_inside(self):
        """边界口径为闭区间：距离恰等于 k×radius 时判为在段内。"""
        loc = SegmentLocator(straight_centerline(), k=2.0)
        assert loc.locate((8.0, 3.0, 0.0)) == "ICA_left"  # 3.0 == 2.0 × 1.5

    def test_unlabeled_samples_return_none(self):
        """Req 2.2 允许只标注子集：最近采样点未被任何段覆盖时返回 None。"""
        loc = SegmentLocator(straight_centerline())
        assert loc.locate((22.0, 0.0, 0.0)) is None  # 采样点 11 未被标注

    def test_nearest_sample_wins_across_segment_boundary(self):
        """归属由最近采样点决定，跨段边界时切换标签。"""
        loc = SegmentLocator(straight_centerline())
        assert loc.locate((6.9, 0.0, 0.0)) == "aortic_arch_entry"  # 最近为采样点 3
        assert loc.locate((7.1, 0.0, 0.0)) == "ICA_left"           # 最近为采样点 4

    def test_locate_detail_reports_nearest_sample(self):
        loc = SegmentLocator(straight_centerline())
        detail = loc.locate_detail((8.0, 1.0, 0.0))
        assert detail is not None
        assert detail.sample_index == 4
        assert detail.label == "ICA_left"
        assert detail.radius_mm == pytest.approx(1.5)
        assert detail.distance_mm == pytest.approx(1.0)
        assert detail.inside is True

    def test_contains_matches_locate(self):
        loc = SegmentLocator(straight_centerline())
        assert loc.contains("ICA_left", (8.0, 0.0, 0.0)) is True
        assert loc.contains("MCA_M1_left", (8.0, 0.0, 0.0)) is False

    def test_malformed_point_raises(self):
        loc = SegmentLocator(straight_centerline())
        with pytest.raises(metrics.MetricsError):
            loc.locate((1.0, 2.0))


class TestUnavailableCenterline:
    def test_no_centerline_locate_returns_none(self):
        """Req 2.3：Centerline 缺失时 locate 返回 None 而不抛异常。"""
        loc = SegmentLocator()
        assert loc.available is False
        assert loc.locate((0.0, 0.0, 0.0)) is None
        assert loc.locate_detail((0.0, 0.0, 0.0)) is None

    def test_centerline_unavailable_flag_disables_locate(self):
        """`centerline_available: false` 的资产同样只影响 locate，不影响 parent_of。"""
        loc = SegmentLocator.from_mapping(
            None,
            {
                "model_id": "cada_002",
                "centerline_available": False,
                "segments": [
                    {"label": "ICA_left", "sample_range": [0, 5], "parent": "aortic_arch_entry"},
                ],
            },
        )
        assert loc.locate((0.0, 0.0, 0.0)) is None
        assert loc.parent_of("ICA_left") == "aortic_arch_entry"

    def test_missing_radii_without_fallback_returns_none(self):
        cl = metrics.Centerline(
            points_mm=[(0.0, 0.0, 0.0), (2.0, 0.0, 0.0)],
            segments=[{"label": "ICA_left", "sample_range": [0, 1], "parent": None}],
        )
        assert SegmentLocator(cl).locate((0.0, 0.0, 0.0)) is None
        assert SegmentLocator(cl, fallback_radius_mm=1.0).locate((0.0, 0.0, 0.0)) == "ICA_left"


class TestParentOf:
    def test_parent_chain_from_segments_json(self):
        """Req 12.6：父段来自 segments.json 的 parent 字段。"""
        loc = SegmentLocator(straight_centerline())
        assert loc.parent_of("MCA_M1_left") == "ICA_left"
        assert loc.parent_of("ICA_left") == "aortic_arch_entry"

    def test_root_segment_has_no_parent(self):
        loc = SegmentLocator(straight_centerline())
        assert loc.parent_of("aortic_arch_entry") is None
        assert loc.has_segment("aortic_arch_entry") is True

    def test_unknown_label_has_no_parent(self):
        loc = SegmentLocator(straight_centerline())
        assert loc.parent_of("MCA_M2_right") is None
        assert loc.has_segment("MCA_M2_right") is False


class TestConstruction:
    def test_from_mapping_parses_asset_files(self):
        """centerline.json + segments.json 的字典形态可直接构造。"""
        loc = SegmentLocator.from_mapping(
            {
                "points_mm": [[0.0, 0.0, 0.0], [2.0, 0.0, 0.0], [4.0, 0.0, 0.0]],
                "radii_mm": [1.0, 1.0, 1.0],
                "arc_length_mm": [0.0, 2.0, 4.0],
            },
            {
                "model_id": "cada_001",
                "centerline_available": True,
                "segments": [
                    {"label": "aortic_arch_entry", "sample_range": [0, 1], "parent": None},
                    {"label": "ICA_left", "sample_range": [2, 2], "parent": "aortic_arch_entry"},
                ],
            },
        )
        assert loc.available is True
        assert loc.labels == ("aortic_arch_entry", "ICA_left")
        assert loc.locate((4.0, 0.0, 0.0)) == "ICA_left"
        assert loc.segment("ICA_left").sample_range == (2, 2)

    def test_default_k_is_positive_and_invalid_k_rejected(self):
        assert DEFAULT_MEMBERSHIP_K > 0.0
        with pytest.raises(metrics.MetricsError):
            SegmentLocator(straight_centerline(), k=0.0)

    def test_overlapping_ranges_resolve_to_first_declared(self):
        """范围重叠时按声明顺序确定归属，结果稳定可复现。"""
        cl = metrics.Centerline(
            points_mm=[(float(i), 0.0, 0.0) for i in range(4)],
            radii_mm=[1.0] * 4,
            segments=[
                {"label": "ICA_left", "sample_range": [0, 2], "parent": None},
                {"label": "MCA_M1_left", "sample_range": [2, 3], "parent": "ICA_left"},
            ],
        )
        loc = SegmentLocator(cl)
        assert loc.locate((2.0, 0.0, 0.0)) == "ICA_left"
        assert loc.locate((3.0, 0.0, 0.0)) == "MCA_M1_left"
