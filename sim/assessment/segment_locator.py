"""命名段归属查询（design.md「第 5 层：Assessment_Module」的 `SegmentLocator`）。

职责（Req 2.2、12.5、12.6）：

* `locate(point)`：把一个空间点（通常是 Guidewire 尖端坐标，mm）映射到它所处的
  命名段标签——取最近的中心线采样点，若二者距离 ≤ `k × radius`（该采样点的血管
  半径）则判定归属该采样点所属的段，否则返回 None（尖端不在任何已标注段内）。
* `parent_of(label)`：查 `segments.json` 声明的父段标签，根段返回 None。任务 10.6
  的 `cannulation_attempts` 用它判断「离开与 target 相接的父段边界」（Req 12.6）。

硬约束（Req 17.2、9.7）：与 `metrics.py` 一样**只依赖标准库**加同样纯净的
`sim.core.units` / `sim.assessment.metrics`——不 import SOFA、ZMQ、msgpack、
`sim.bus`、`sim.haptics`，因此可在无 SOFA、无硬件的 CI 里直接导入并对给定的尖端
坐标序列做批处理判定。

中心线数据模型复用 `metrics.Centerline` / `metrics.CenterlineSegment`（
`centerline.json` + `segments.json` 的内存表示），本模块不另建一套平行模型。
Centerline 缺失或提取失败（`available=False`，Req 2.3）时 `locate` 一律返回 None，
不抛异常——此时段归属信息不可用，调用方（SessionRunner）按「未进入 target」处理。

单位：长度 mm（与 `sim.core.units` 的 mm–N–s 一致单位制一致）；`k` 无量纲。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

from sim.assessment.metrics import (
    Centerline,
    CenterlineSegment,
    MetricsError,
    Vec3,
    _as_vec3,
)
from sim.core import units

__all__ = [
    "DEFAULT_MEMBERSHIP_K",
    "NearestSample",
    "SegmentLocator",
]

#: 归属判定的半径倍数默认值（无量纲）。
#:
#: 判定用的是「点到最近**采样点**的距离」而非「点到中心线折线的垂距」，因此该距离
#: 里除了径向偏移还混入了不超过半个采样间距的轴向偏移。取 1.5 而非 1.0 是为了让
#: 位于管腔内、但恰好落在两个采样点中间的尖端仍被判为在段内；同时 1.5 仍足够小，
#: 使明显离开管腔（距离超过 1.5 倍半径）的点被判为不属于任何段。
DEFAULT_MEMBERSHIP_K: float = 1.5


@dataclass(frozen=True)
class NearestSample(object):
    """`locate_detail` 的结果：最近中心线采样点及其归属判定依据。

    `label` 为该采样点所属的命名段（采样点未被任何段覆盖时为 None，Req 2.2 允许
    只标注子集）；`inside` 为 `distance_mm <= k × radius_mm` 的判定结果。
    """

    sample_index: int
    distance_mm: float
    radius_mm: Optional[float]
    label: Optional[str]
    inside: bool


class SegmentLocator(object):
    """基于中心线采样点的段归属查询器（design.md 第 5 层）。

    `centerline` 为 None 或 `available=False` 时构造依然成功，只是 `locate` 恒为
    None（Req 2.3）；`parent_of` 仍可用于 `segments.json` 里已声明的父子关系。

    参数：
      * `k`：归属判定的半径倍数，见 `DEFAULT_MEMBERSHIP_K`。
      * `fallback_radius_mm`：当 `centerline.radii_mm` 为空（旧资产未写半径）时使用
        的替代半径；为 None 时无法判定归属，`locate` 返回 None。
    """

    def __init__(
        self,
        centerline: Optional[Centerline] = None,
        k: float = DEFAULT_MEMBERSHIP_K,
        fallback_radius_mm: Optional[float] = None,
    ) -> None:
        if centerline is not None and not isinstance(centerline, Centerline):
            raise MetricsError(
                "centerline 必须是 metrics.Centerline 或 None，实际为 {0!r}".format(centerline)
            )
        factor = units.assert_finite(k, "k")
        if factor <= 0.0:
            raise MetricsError("k 必须为正（无量纲），实际为 {0}".format(factor))
        fallback = (
            None
            if fallback_radius_mm is None
            else units.assert_positive_length_mm(fallback_radius_mm, "fallback_radius_mm")
        )
        self._centerline = centerline
        self._k = factor
        self._fallback_radius_mm = fallback
        self._sample_labels = _build_sample_labels(centerline)
        self._parents = _build_parents(centerline)

    # --- 只读属性 ---------------------------------------------------------

    @property
    def centerline(self) -> Optional[Centerline]:
        return self._centerline

    @property
    def k(self) -> float:
        return self._k

    @property
    def available(self) -> bool:
        """是否具备做段归属判定的数据（Centerline 可用且至少有一段被标注）。"""
        cl = self._centerline
        return bool(cl is not None and cl.available and self._sample_labels)

    @property
    def labels(self) -> Tuple[str, ...]:
        """`segments.json` 中已标注的段标签，按声明顺序。"""
        cl = self._centerline
        if cl is None:
            return ()
        return tuple(seg.label for seg in cl.segments)

    # --- 构造辅助 ---------------------------------------------------------

    @classmethod
    def from_mapping(
        cls,
        centerline: Optional[Mapping[str, Any]],
        segments: Optional[Mapping[str, Any]] = None,
        k: float = DEFAULT_MEMBERSHIP_K,
        fallback_radius_mm: Optional[float] = None,
    ) -> "SegmentLocator":
        """从 `centerline.json` / `segments.json` 解析出的字典直接构造。"""
        return cls(
            Centerline.from_mapping(centerline, segments),
            k=k,
            fallback_radius_mm=fallback_radius_mm,
        )

    # --- 段归属查询 -------------------------------------------------------

    def locate(self, point: Any) -> Optional[str]:
        """点 `point`（mm）所处的命名段标签；不在任何已标注段内时返回 None。

        判定口径：最近中心线采样点的距离 ≤ `k × radius` → 归属该采样点所属段。
        以下情况返回 None：Centerline 缺失或不可用（Req 2.3）、最近采样点未被任何段
        覆盖（Req 2.2 只标注子集）、无半径且未提供 `fallback_radius_mm`、距离超阈值。
        """
        detail = self.locate_detail(point)
        if detail is None or not detail.inside:
            return None
        return detail.label

    def locate_detail(self, point: Any) -> Optional[NearestSample]:
        """`locate` 的可诊断版本：返回最近采样点下标、距离、半径与判定结果。

        Centerline 缺失或无采样点时返回 None。
        """
        cl = self._centerline
        if cl is None or not cl.available or not cl.points_mm:
            return None
        probe = _as_vec3(point, "point")
        index, distance_mm = _nearest_sample(cl.points_mm, probe)
        radius_mm = self._radius_at(index)
        label = self._sample_labels.get(index)
        inside = (
            label is not None
            and radius_mm is not None
            and distance_mm <= self._k * radius_mm
        )
        return NearestSample(
            sample_index=index,
            distance_mm=distance_mm,
            radius_mm=radius_mm,
            label=label,
            inside=inside,
        )

    def contains(self, label: str, point: Any) -> bool:
        """点是否落在指定段内（`locate(point) == label`）。"""
        return self.locate(point) == label

    def _radius_at(self, index: int) -> Optional[float]:
        cl = self._centerline
        if cl is not None and cl.radii_mm:
            radius = cl.radii_mm[index]
            if radius > 0.0:
                return radius
            # 半径为 0（预处理未写出有效值）时退回 fallback，避免整段永不可达。
        return self._fallback_radius_mm

    # --- 父段查询（Req 12.6） ---------------------------------------------

    def parent_of(self, label: str) -> Optional[str]:
        """`label` 段的父段标签；根段（`parent: null`）或未标注该段时返回 None。"""
        return self._parents.get(label)

    def has_segment(self, label: str) -> bool:
        """`segments.json` 中是否标注了该段（用于区分「根段」与「未标注」）。"""
        return label in self._parents

    def segment(self, label: str) -> Optional[CenterlineSegment]:
        """按标签取段定义；未标注时返回 None（等价于 `Centerline.segment`）。"""
        cl = self._centerline
        if cl is None:
            return None
        return cl.segment(label)


# --- 内部辅助 ---------------------------------------------------------------

def _build_sample_labels(centerline: Optional[Centerline]) -> Dict[int, str]:
    """采样点下标 → 段标签。范围重叠时按 `segments` 声明顺序，先声明者胜（确定性）。"""
    labels = {}  # type: Dict[int, str]
    if centerline is None:
        return labels
    for seg in centerline.segments:
        start, end = seg.sample_range
        for index in range(start, end + 1):
            if index not in labels:
                labels[index] = seg.label
    return labels


def _build_parents(centerline: Optional[Centerline]) -> Dict[str, Optional[str]]:
    """段标签 → 父段标签（根段为 None）。"""
    parents = {}  # type: Dict[str, Optional[str]]
    if centerline is None:
        return parents
    for seg in centerline.segments:
        parents[seg.label] = seg.parent
    return parents


def _nearest_sample(points: Tuple[Vec3, ...], probe: Vec3) -> Tuple[int, float]:
    """最近采样点的 (下标, 距离 mm)；等距时取下标较小者，保证结果确定。"""
    best_index = 0
    best_sq = None  # type: Optional[float]
    px, py, pz = probe
    for index, (x, y, z) in enumerate(points):
        dx, dy, dz = x - px, y - py, z - pz
        squared = dx * dx + dy * dy + dz * dz
        if best_sq is None or squared < best_sq:
            best_index = index
            best_sq = squared
    return best_index, math.sqrt(best_sq if best_sq is not None else 0.0)
