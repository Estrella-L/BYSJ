"""纯函数式指标核心（design.md「第 5 层：Assessment_Module」，Req 12.1–12.4、17.2）。

本模块是 `wall_contact_events`、`cumulative_force`、`path_length_ratio`、
`fluoroscopy_time` 四项指标口径的唯一声明处，`SessionRunner`（任务 10.4）只负责
「什么时候采样」，不重复实现「怎么算」。

硬约束（Req 17.2、9.7）：**只依赖标准库**——不 import SOFA、ZMQ、`sim.bus`、
`sim.haptics`，因此可在无 SOFA、无硬件的 CI 里直接 `import sim.assessment.metrics`
并对给定的接触事件序列与轨迹点序列做批处理计算（Req 17.1、17.2）。
唯一的内部依赖是 `sim/core/units.py`（mm–N–s 一致单位制的常量与断言），它同样只
依赖标准库。

事件参数采用**结构化（鸭子）类型**：任何带 `.t_sim`（s）与 `.force_n`（N）属性的
对象都可传入，因此 `sim.bus.schema.WallContactEvent` 与测试替身都能直接使用，而
本模块无需 import `sim.bus`。

单位：长度 mm、力 N、时间 s，`cumulative_force` 为冲量 N·s（见 `units` 的量表）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, List, Mapping, Optional, Sequence, Tuple

from sim.core import units

try:  # Protocol 仅用于类型标注，Python < 3.8 时退化为普通基类
    from typing import Protocol
except ImportError:  # pragma: no cover - 兼容旧解释器
    Protocol = object  # type: ignore[assignment,misc]

__all__ = [
    "MetricsError",
    "SEGMENT_LABELS",
    "Vec3",
    "ContactSample",
    "Interval",
    "CenterlineSegment",
    "Centerline",
    "count_wall_contacts",
    "cumulative_force",
    "polyline_length",
    "centerline_arc_length_mm",
    "path_length_ratio",
    "fluoroscopy_time",
    "merge_intervals",
    "subtract_intervals",
    "total_duration",
]


class MetricsError(ValueError):
    """指标输入的结构性契约违反（如 Centerline 采样区间越界）。

    与 `units.UnitSystemError` 同属「编程错误」级别（design.md「Error Handling 原则 2」）：
    可预期的用户输入错误（文件缺失、YAML 字段非法）由调用方以 `Result` 返回，本异常只
    在调用方传入自相矛盾的数据结构时抛出。
    """


#: Req 2.2 规定的命名段取值域（允许只标注其中任意子集）。
SEGMENT_LABELS = (
    "aortic_arch_entry",
    "ICA_left",
    "ICA_right",
    "MCA_M1_left",
    "MCA_M1_right",
    "MCA_M2_left",
    "MCA_M2_right",
)

Vec3 = Tuple[float, float, float]


class ContactSample(Protocol):  # pragma: no cover - 纯类型声明
    """`WallContactEvent` 的结构化契约：只用到发生时刻与接触力大小。"""

    t_sim: float
    force_n: float


# --- 时间区间 ---------------------------------------------------------------

@dataclass(frozen=True)
class Interval(object):
    """闭区间 [start_s, end_s]（单位 s），用于透视开启区间与暂停区间。"""

    start_s: float
    end_s: float

    def __post_init__(self) -> None:
        start = units.assert_time_s(self.start_s, "interval.start_s")
        end = units.assert_time_s(self.end_s, "interval.end_s")
        if end < start:
            raise MetricsError(
                "区间的 end_s 必须不小于 start_s，实际为 [{0}, {1}]".format(start, end)
            )
        object.__setattr__(self, "start_s", start)
        object.__setattr__(self, "end_s", end)

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


def _as_interval(value: Any, name: str) -> Interval:
    """把 `Interval`、二元序列或 `{"start_s":…, "end_s":…}` 归一为 `Interval`。"""
    if isinstance(value, Interval):
        return value
    if isinstance(value, Mapping):
        if "start_s" in value and "end_s" in value:
            return Interval(value["start_s"], value["end_s"])
        raise MetricsError("{0} 必须包含 start_s 与 end_s 字段".format(name))
    start = getattr(value, "start_s", None)
    end = getattr(value, "end_s", None)
    if start is not None and end is not None:
        return Interval(start, end)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        if len(value) != 2:
            raise MetricsError("{0} 作为序列时必须是 (start_s, end_s)".format(name))
        return Interval(value[0], value[1])
    raise MetricsError("{0} 不是可识别的时间区间：{1!r}".format(name, value))


def merge_intervals(intervals: Iterable[Any]) -> Tuple[Interval, ...]:
    """把任意顺序、可能重叠的区间归并为不相交且按时间升序的区间序列。"""
    items = [_as_interval(iv, "interval[{0}]".format(i)) for i, iv in enumerate(intervals)]
    items = [iv for iv in items if iv.duration_s > 0.0]
    if not items:
        return ()
    items.sort(key=lambda iv: (iv.start_s, iv.end_s))
    merged = [items[0]]
    for current in items[1:]:
        last = merged[-1]
        if current.start_s <= last.end_s:  # 相接或重叠 → 合并
            if current.end_s > last.end_s:
                merged[-1] = Interval(last.start_s, current.end_s)
        else:
            merged.append(current)
    return tuple(merged)


def subtract_intervals(base: Iterable[Any], cuts: Iterable[Any]) -> Tuple[Interval, ...]:
    """从 `base` 的并集中扣除 `cuts` 的并集，返回不相交的剩余区间。"""
    remaining = list(merge_intervals(base))
    for cut in merge_intervals(cuts):
        out = []  # type: List[Interval]
        for piece in remaining:
            if cut.end_s <= piece.start_s or cut.start_s >= piece.end_s:
                out.append(piece)  # 无交集
                continue
            if cut.start_s > piece.start_s:
                out.append(Interval(piece.start_s, cut.start_s))
            if cut.end_s < piece.end_s:
                out.append(Interval(cut.end_s, piece.end_s))
        remaining = out
    return tuple(iv for iv in remaining if iv.duration_s > 0.0)


def total_duration(intervals: Iterable[Any]) -> float:
    """区间并集的总时长（s）；重叠部分只计一次。"""
    return math.fsum(iv.duration_s for iv in merge_intervals(intervals))


# --- Centerline 数据模型（对应 data/models/<model_id>/） ----------------------

@dataclass(frozen=True)
class CenterlineSegment(object):
    """`segments.json` 中的一条命名段。`sample_range` 为中心线采样点的闭区间下标。"""

    label: str
    sample_range: Tuple[int, int]
    parent: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.label, str) or not self.label.strip():
            raise MetricsError("段标签必须是非空字符串，实际为 {0!r}".format(self.label))
        rng = tuple(self.sample_range)
        if len(rng) != 2:
            raise MetricsError("{0} 的 sample_range 必须是 [start, end]".format(self.label))
        start, end = int(rng[0]), int(rng[1])
        if start < 0 or end < start:
            raise MetricsError(
                "{0} 的 sample_range 非法：[{1}, {2}]".format(self.label, start, end)
            )
        object.__setattr__(self, "sample_range", (start, end))


@dataclass(frozen=True)
class Centerline(object):
    """`centerline.json` + `segments.json` 的内存表示（Req 2.1、2.2、2.4）。

    `available=False` 表示 VMTK 提取失败、只保留了 Vessel_Model（Req 2.3）——此时
    `path_length_ratio` 返回空值。`arc_length_mm` 是预处理写出的累积弧长，本模块
    只把它当作校验/展示用的附带产物：参考弧长一律从 `points_mm` 几何重算，以保证
    「轨迹恰为该段中心线时比值为 1」这一不变量不受文件冗余字段影响。
    """

    points_mm: Tuple[Vec3, ...] = ()
    radii_mm: Tuple[float, ...] = ()
    arc_length_mm: Tuple[float, ...] = ()
    segments: Tuple[CenterlineSegment, ...] = ()
    available: bool = True
    model_id: Optional[str] = None

    def __post_init__(self) -> None:
        points = tuple(_as_vec3(p, "points_mm[{0}]".format(i))
                       for i, p in enumerate(self.points_mm))
        radii = tuple(units.assert_length_mm(r, "radii_mm[{0}]".format(i))
                      for i, r in enumerate(self.radii_mm))
        arcs = tuple(units.assert_length_mm(s, "arc_length_mm[{0}]".format(i))
                     for i, s in enumerate(self.arc_length_mm))
        if radii and len(radii) != len(points):
            raise MetricsError(
                "radii_mm 与 points_mm 数量不一致：{0} vs {1}".format(len(radii), len(points))
            )
        if arcs and len(arcs) != len(points):
            raise MetricsError(
                "arc_length_mm 与 points_mm 数量不一致：{0} vs {1}".format(len(arcs), len(points))
            )
        segments = tuple(
            seg if isinstance(seg, CenterlineSegment) else _as_segment(seg)
            for seg in self.segments
        )
        for seg in segments:
            if points and seg.sample_range[1] >= len(points):
                raise MetricsError(
                    "段 {0} 的 sample_range 越界：{1} 超出 {2} 个采样点".format(
                        seg.label, seg.sample_range, len(points)
                    )
                )
        object.__setattr__(self, "points_mm", points)
        object.__setattr__(self, "radii_mm", radii)
        object.__setattr__(self, "arc_length_mm", arcs)
        object.__setattr__(self, "segments", segments)
        object.__setattr__(self, "available", bool(self.available) and bool(points))

    def segment(self, label: str) -> Optional[CenterlineSegment]:
        """按标签查段；未标注该段时返回 None（Req 2.2 允许只标注子集）。"""
        for seg in self.segments:
            if seg.label == label:
                return seg
        return None

    @classmethod
    def from_mapping(
        cls,
        centerline: Optional[Mapping[str, Any]],
        segments: Optional[Mapping[str, Any]] = None,
    ) -> "Centerline":
        """从 `centerline.json` / `segments.json` 解析出的字典构造。

        `centerline` 为 None，或 `segments.json` 中 `centerline_available` 为 false 时，
        得到 `available=False` 的空 Centerline（Req 2.3）。
        """
        meta = dict(segments or {})
        declared = meta.get("centerline_available", True)
        seg_list = tuple(_as_segment(item) for item in meta.get("segments", ()))
        if centerline is None or not declared:
            return cls(segments=seg_list, available=False, model_id=meta.get("model_id"))
        return cls(
            points_mm=tuple(centerline.get("points_mm", ())),
            radii_mm=tuple(centerline.get("radii_mm", ())),
            arc_length_mm=tuple(centerline.get("arc_length_mm", ())),
            segments=seg_list,
            available=bool(declared),
            model_id=meta.get("model_id", centerline.get("model_id")),
        )


def _as_segment(value: Any) -> CenterlineSegment:
    if isinstance(value, CenterlineSegment):
        return value
    if isinstance(value, Mapping):
        return CenterlineSegment(
            label=value.get("label"),
            sample_range=tuple(value.get("sample_range", ())),
            parent=value.get("parent"),
        )
    raise MetricsError("段定义必须是映射或 CenterlineSegment，实际为 {0!r}".format(value))


def _as_vec3(value: Any, name: str) -> Vec3:
    if isinstance(value, (str, bytes)) or isinstance(value, Mapping):
        raise MetricsError("{0} 必须是 3 个数值分量".format(name))
    try:
        comps = tuple(value)
    except TypeError:
        raise MetricsError("{0} 必须是 3 个数值分量，实际为 {1!r}".format(name, value))
    if len(comps) != 3:
        raise MetricsError("{0} 必须是 3 个分量，实际为 {1} 个".format(name, len(comps)))
    return (
        units.assert_finite(comps[0], "{0}.x".format(name)),
        units.assert_finite(comps[1], "{0}.y".format(name)),
        units.assert_finite(comps[2], "{0}.z".format(name)),
    )


# --- 指标：接触计数与力积分 --------------------------------------------------

def count_wall_contacts(events: Iterable[ContactSample]) -> int:
    """`wall_contact_events`：接触事件序列的长度（Req 12.2）。"""
    if isinstance(events, Sequence):
        return len(events)
    return sum(1 for _ in events)


def _force_samples(events: Iterable[ContactSample]) -> List[Tuple[float, float]]:
    """抽出 (t_sim, force_n) 采样并按 (时间, 力) 升序排列。

    以 `(t_sim, force_n)` 为排序键而非仅 `t_sim`，使结果只取决于事件的多重集合、
    与输入顺序无关（同一 Physics_Tick 内多个接触事件时间戳相同）。
    """
    samples = []  # type: List[Tuple[float, float]]
    for i, event in enumerate(events):
        t = units.assert_time_s(getattr(event, "t_sim"), "events[{0}].t_sim".format(i))
        f = units.assert_force_n(getattr(event, "force_n"), "events[{0}].force_n".format(i))
        samples.append((t, f))
    samples.sort()
    return samples


def cumulative_force(events: Iterable[ContactSample]) -> float:
    """`cumulative_force`：接触力对时间的梯形积分，单位 N·s（Req 12.3）。

    ∑ ½·(fᵢ + fᵢ₊₁)·(tᵢ₊₁ − tᵢ)。空序列与单点序列结果为 0；因 `force_n ≥ 0` 且
    采样按时间升序，结果恒非负、对时间前缀单调不减。

    拼接口径：`cumulative_force(A ⧺ B)` = `cumulative_force(A)` + `cumulative_force(B)`
    + ½·(f_last(A) + f_first(B))·(t_first(B) − t_last(A))，即相差一个跨接梯形；当任一
    段为空、或 B 的首事件与 A 的末事件同时刻时严格可加。
    """
    samples = _force_samples(events)
    terms = []  # type: List[float]
    for (t0, f0), (t1, f1) in zip(samples, samples[1:]):
        terms.append(0.5 * (f0 + f1) * (t1 - t0))
    return math.fsum(terms)


# --- 指标：轨迹长度与路径长度比 ----------------------------------------------

def polyline_length(points: Iterable[Any]) -> float:
    """折线长度（mm）：相邻点欧氏距离之和；点数 < 2 时为 0。

    在共线中间点被插入时长度不变（重采样不变性）。
    """
    coords = [_as_vec3(p, "points[{0}]".format(i)) for i, p in enumerate(points)]
    terms = []  # type: List[float]
    for a, b in zip(coords, coords[1:]):
        terms.append(math.sqrt((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2 + (b[2] - a[2]) ** 2))
    return math.fsum(terms)


def centerline_arc_length_mm(
    cl: Optional[Centerline], start: str, target: str
) -> Optional[float]:
    """起点段到目标段之间的中心线弧长（mm）；无 Centerline 或段未标注时返回 None。"""
    if cl is None or not isinstance(cl, Centerline) or not cl.available:
        return None
    start_seg = cl.segment(start)
    target_seg = cl.segment(target)
    if start_seg is None or target_seg is None:
        return None
    lo = min(start_seg.sample_range[0], target_seg.sample_range[0])
    hi = max(start_seg.sample_range[1], target_seg.sample_range[1])
    if hi <= lo:
        return 0.0
    return polyline_length(cl.points_mm[lo:hi + 1])


def path_length_ratio(
    traj: Iterable[Any],
    cl: Optional[Centerline],
    start: str,
    target: str,
) -> Optional[float]:
    """`path_length_ratio`：尖端轨迹长度 ÷ 起点段到目标段的中心线弧长（Req 12.4）。

    轨迹恰为该段中心线时比值为 1（数值容差内）。以下情况返回 None（Req 2.3、12.4）：
    Centerline 缺失或不可用、`start`/`target` 未在 `segments.json` 中标注、参考弧长为 0。
    """
    reference_mm = centerline_arc_length_mm(cl, start, target)
    if reference_mm is None or reference_mm <= 0.0:
        return None
    return polyline_length(traj) / reference_mm


# --- 指标：透视时长 ---------------------------------------------------------

def fluoroscopy_time(
    intervals: Iterable[Any], pauses: Iterable[Any] = ()
) -> float:
    """`fluoroscopy_time`：透视开启区间的总时长（s），扣除暂停区间（Req 10.5、15.5）。

    透视开启区间取并集（重叠只计一次），再减去与暂停区间的交叠部分——暂停期间
    `procedure_time` 与 `fluoroscopy_time` 均不推进（Req 15.5）。
    """
    return total_duration(subtract_intervals(intervals, pauses))
