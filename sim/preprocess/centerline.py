"""Centerline 提取与命名段标注（Req 2.1–2.4；design.md `CenterlineExtractor`）。

三件事，各自可单独测试：

1. **调用外部工具**：`CenterlineExtractor` 组装 `vmtkcenterlines --pipe
   vmtkbranchextractor` 命令行，并把「真正执行进程」这一副作用收束到一个可注入的
   `CommandRunner` 边界上。因此无 VMTK 的环境（CI、答辩用笔记本）里既能用测试替身
   驱动全流程，也能让缺失 VMTK 这条路径以 `centerline_extraction_failed` 正常收场
   （Req 2.3）——`extract` **永不抛异常**。
2. **解析 vtp**：VMTK 的输出是 VTK XML PolyData。`parse_vtp_text` 只依赖标准库的
   `xml.etree`，从 `Points` 取坐标、从 `PointData` 取 `MaximumInscribedSphereRadius`
   作为每点半径（Req 2.1），并按 `Lines` 的 connectivity/offsets 把点排成**有序**采样
   序列，再按相邻点距离累积出弧长。
3. **命名段**：`SegmentAnnotation` 的标签取值域固定为 Req 2.2 的 7 个枚举值，允许只标注
   任意子集；父子关系必须构成无环森林（父必须也被标注、不得自环或成环），由
   `validate_segments` 判定并拒绝。

无 VMTK 时的兜底：`PolylineCenterlineExtractor` 直接把已知的解析中心线（如内置样例的
扫掠路径）包装成同一接口，使 `data/samples/` 的样例资产可在纯 numpy 环境中生成
（Req 17.3）。它**不是** VMTK 的替代实现，只是「中心线已知」情形的显式旁路。

单位：坐标与半径均为 mm（`sim/core/units.py` 的 mm–N–s 一致单位制）。
"""

from __future__ import annotations

import math
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ElementTree
import shutil
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from sim.core.result import Err, Ok, Result

__all__ = [
    "ERR_CENTERLINE_EXTRACTION_FAILED",
    "ERR_SEGMENT_ANNOTATION_INVALID",
    "CENTERLINE_UNAVAILABLE_MESSAGE",
    "SEGMENT_LABELS",
    "RADIUS_ARRAY_NAME",
    "DEFAULT_VMTK_TIMEOUT_S",
    "CommandResult",
    "SubprocessRunner",
    "ExtractionError",
    "SegmentAnnotationError",
    "SegmentAnnotation",
    "Centerline",
    "validate_segments",
    "annotate",
    "label_by_start_index",
    "centerline_from_polyline",
    "parse_vtp_text",
    "CenterlineExtractor",
    "PolylineCenterlineExtractor",
]

#: 错误目录中的错误码（design.md「错误目录」，Req 2.3）。
ERR_CENTERLINE_EXTRACTION_FAILED = "centerline_extraction_failed"

#: 命名段标注非法（未知标签 / 悬空父 / 成环）。仅在离线预处理阶段产生，运行时不可见，
#: 因此不进入运行时错误目录；CLI 以非零返回码收场。
ERR_SEGMENT_ANNOTATION_INVALID = "segment_annotation_invalid"

#: 错误目录规定的用户可见提示（Req 2.3）。
CENTERLINE_UNAVAILABLE_MESSAGE = "该模型缺少 Centerline，任务评估中的 path length ratio 指标将不可用"

#: Req 2.2 的命名标签取值域（允许只标注其中任意子集）。
#: 与 `sim.assessment.metrics.SEGMENT_LABELS` 必须逐项一致，但两侧各自声明——
#: 第 1 层不依赖第 5 层（依赖方向约束），一致性由单元测试守住。
SEGMENT_LABELS = (
    "aortic_arch_entry",
    "ICA_left",
    "ICA_right",
    "MCA_M1_left",
    "MCA_M1_right",
    "MCA_M2_left",
    "MCA_M2_right",
)

#: VMTK 写在 `PointData` 里的最大内切球半径数组名（即每点半径，Req 2.1）。
RADIUS_ARRAY_NAME = "MaximumInscribedSphereRadius"

#: 外部命令超时（s）：中心线提取是离线一次性步骤，给足时间但不允许无限挂起。
DEFAULT_VMTK_TIMEOUT_S = 600.0

Vec3 = Tuple[float, float, float]


# --- 外部进程边界 -----------------------------------------------------------

@dataclass(frozen=True)
class CommandResult(object):
    """外部命令的执行结果；`returncode != 0` 即失败。"""

    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class SubprocessRunner(object):
    """默认 `CommandRunner`：真的起一个子进程。

    可执行文件缺失（未装 VMTK）不抛异常，而是返回 `returncode=127`，让上层沿
    `centerline_extraction_failed` 的降级路径走（Req 2.3）。
    """

    #: shell 惯例：127 = command not found，124 = 超时被杀。
    NOT_FOUND_RETURNCODE = 127
    TIMEOUT_RETURNCODE = 124

    def __call__(
        self, argv: Sequence[str], timeout: Optional[float] = None
    ) -> CommandResult:
        try:
            completed = subprocess.run(  # noqa: S603 - argv 为列表形式，无 shell 注入面
                list(argv),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                shell=False,
            )
        except FileNotFoundError as exc:
            return CommandResult(self.NOT_FOUND_RETURNCODE, "", "找不到可执行文件：{0}".format(exc))
        except subprocess.TimeoutExpired:
            return CommandResult(
                self.TIMEOUT_RETURNCODE, "", "命令超时（>{0} s）".format(timeout)
            )
        except OSError as exc:
            return CommandResult(self.NOT_FOUND_RETURNCODE, "", "无法启动进程：{0}".format(exc))
        return CommandResult(
            completed.returncode,
            _decode(completed.stdout),
            _decode(completed.stderr),
        )


def _decode(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


# --- 错误对象 ---------------------------------------------------------------

@dataclass(frozen=True)
class ExtractionError(object):
    """Centerline 提取失败；`code` 固定为错误目录中的 `centerline_extraction_failed`。"""

    reason: str
    detail: str = ""
    argv: Tuple[str, ...] = ()
    returncode: Optional[int] = None
    code: str = ERR_CENTERLINE_EXTRACTION_FAILED

    def __post_init__(self) -> None:
        object.__setattr__(self, "argv", tuple(str(a) for a in self.argv))

    @property
    def message(self) -> str:
        """中文用户可见提示（design.md「错误目录」，Req 2.3）。"""
        return CENTERLINE_UNAVAILABLE_MESSAGE

    def as_context(self) -> Dict[str, Any]:
        return {
            "reason": self.reason,
            "detail": self.detail,
            "argv": list(self.argv),
            "returncode": self.returncode,
        }

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}（{2}: {3}）".format(self.code, self.message, self.reason, self.detail)


@dataclass(frozen=True)
class SegmentAnnotationError(object):
    """命名段标注非法（未知标签 / 重复标签 / 区间越界 / 悬空父 / 成环）。"""

    reason: str
    detail: str = ""
    labels: Tuple[str, ...] = ()
    code: str = ERR_SEGMENT_ANNOTATION_INVALID

    def __post_init__(self) -> None:
        object.__setattr__(self, "labels", tuple(str(l) for l in self.labels))

    @property
    def message(self) -> str:
        return "命名段标注非法：{0}".format(self.detail or self.reason)

    def as_context(self) -> Dict[str, Any]:
        return {"reason": self.reason, "detail": self.detail, "labels": list(self.labels)}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}".format(self.code, self.message)


# --- 数据模型 ---------------------------------------------------------------

@dataclass(frozen=True)
class SegmentAnnotation(object):
    """`segments.json` 的一条命名段：标签 + 采样点闭区间下标 + 父段标签。

    结构性归一在这里做（下标转 int），取值域与拓扑判定交给 `validate_segments`——
    非法标注是可预期的人工输入错误，应以 `Result` 拒绝而不是抛异常。
    """

    label: str
    sample_range: Tuple[int, int]
    parent: Optional[str] = None

    def __post_init__(self) -> None:
        rng = tuple(self.sample_range)
        if len(rng) != 2:
            raise ValueError("sample_range 必须是 [start, end] 两个下标")
        object.__setattr__(self, "label", str(self.label))
        object.__setattr__(self, "sample_range", (int(rng[0]), int(rng[1])))
        parent = self.parent
        object.__setattr__(self, "parent", None if parent is None else str(parent))

    @property
    def start(self) -> int:
        return self.sample_range[0]

    @property
    def end(self) -> int:
        return self.sample_range[1]

    def as_dict(self) -> Dict[str, Any]:
        return {
            "label": self.label,
            "sample_range": [self.start, self.end],
            "parent": self.parent,
        }

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "SegmentAnnotation":
        return cls(
            label=mapping.get("label", ""),
            sample_range=tuple(mapping.get("sample_range", (0, 0))),
            parent=mapping.get("parent"),
        )


@dataclass(frozen=True)
class Centerline(object):
    """有序采样点 + 每点半径 + 累积弧长 + 命名段（Req 2.1、2.2）。

    `available=False` 表示提取失败、只保留了网格（Req 2.3）。落盘格式与
    `sim.assessment.metrics.Centerline.from_mapping` 的读取口径一致：
    `centerline.json` 存 `points_mm`/`radii_mm`/`arc_length_mm`，`segments.json`
    存 `model_id`/`centerline_available`/`segments`。
    """

    points_mm: Tuple[Vec3, ...] = ()
    radii_mm: Tuple[float, ...] = ()
    arc_length_mm: Tuple[float, ...] = ()
    segments: Tuple[SegmentAnnotation, ...] = ()
    available: bool = True
    model_id: Optional[str] = None

    def __post_init__(self) -> None:
        points = tuple(_as_vec3(p) for p in self.points_mm)
        radii = tuple(float(r) for r in self.radii_mm)
        if radii and len(radii) != len(points):
            raise ValueError(
                "radii_mm 与 points_mm 数量不一致：{0} vs {1}".format(len(radii), len(points))
            )
        arcs = tuple(float(s) for s in self.arc_length_mm)
        if not arcs:
            arcs = cumulative_arc_length(points)
        elif len(arcs) != len(points):
            raise ValueError(
                "arc_length_mm 与 points_mm 数量不一致：{0} vs {1}".format(len(arcs), len(points))
            )
        segments = tuple(
            seg if isinstance(seg, SegmentAnnotation) else SegmentAnnotation.from_mapping(seg)
            for seg in self.segments
        )
        object.__setattr__(self, "points_mm", points)
        object.__setattr__(self, "radii_mm", radii)
        object.__setattr__(self, "arc_length_mm", arcs)
        object.__setattr__(self, "segments", segments)
        object.__setattr__(self, "available", bool(self.available) and bool(points))
        object.__setattr__(
            self, "model_id", None if self.model_id is None else str(self.model_id)
        )

    # --- 查询 ---------------------------------------------------------------

    @property
    def sample_count(self) -> int:
        return len(self.points_mm)

    @property
    def total_length_mm(self) -> float:
        return self.arc_length_mm[-1] if self.arc_length_mm else 0.0

    @property
    def labels(self) -> Tuple[str, ...]:
        return tuple(seg.label for seg in self.segments)

    def segment(self, label: str) -> Optional[SegmentAnnotation]:
        for seg in self.segments:
            if seg.label == label:
                return seg
        return None

    # --- 派生 ---------------------------------------------------------------

    def with_segments(
        self, segments: Iterable[Any]
    ) -> Result["Centerline", SegmentAnnotationError]:
        """校验并附上命名段；非法标注返回 `Err`（不修改原对象）。"""
        checked = validate_segments(segments, sample_count=self.sample_count)
        if checked.is_err:
            return Err(checked.error)
        return Ok(
            Centerline(
                points_mm=self.points_mm,
                radii_mm=self.radii_mm,
                arc_length_mm=self.arc_length_mm,
                segments=checked.value,
                available=self.available,
                model_id=self.model_id,
            )
        )

    def with_model_id(self, model_id: Optional[str]) -> "Centerline":
        return Centerline(
            points_mm=self.points_mm,
            radii_mm=self.radii_mm,
            arc_length_mm=self.arc_length_mm,
            segments=self.segments,
            available=self.available,
            model_id=model_id,
        )

    @classmethod
    def unavailable(
        cls, model_id: Optional[str] = None, segments: Iterable[Any] = ()
    ) -> "Centerline":
        """提取失败时的降级对象（Req 2.3）。"""
        return cls(segments=tuple(segments), available=False, model_id=model_id)

    # --- 落盘 / 回读 --------------------------------------------------------

    def as_centerline_dict(self) -> Dict[str, Any]:
        """`centerline.json` 的内容（design.md「血管资产」）。"""
        return {
            "points_mm": [list(p) for p in self.points_mm],
            "radii_mm": list(self.radii_mm),
            "arc_length_mm": list(self.arc_length_mm),
        }

    def as_segments_dict(self, model_id: Optional[str] = None) -> Dict[str, Any]:
        """`segments.json` 的内容（含 `centerline_available`，Req 2.3）。"""
        return {
            "model_id": model_id if model_id is not None else self.model_id,
            "centerline_available": bool(self.available),
            "segments": [seg.as_dict() for seg in self.segments],
        }

    @classmethod
    def from_mapping(
        cls,
        centerline: Optional[Mapping[str, Any]],
        segments: Optional[Mapping[str, Any]] = None,
    ) -> "Centerline":
        """从 `centerline.json` / `segments.json` 解析出的字典重建（Req 2.4）。"""
        meta = dict(segments or {})
        declared = bool(meta.get("centerline_available", True))
        seg_list = tuple(
            SegmentAnnotation.from_mapping(item) for item in meta.get("segments", ())
        )
        if centerline is None or not declared:
            return cls(segments=seg_list, available=False, model_id=meta.get("model_id"))
        return cls(
            points_mm=tuple(tuple(p) for p in centerline.get("points_mm", ())),
            radii_mm=tuple(centerline.get("radii_mm", ())),
            arc_length_mm=tuple(centerline.get("arc_length_mm", ())),
            segments=seg_list,
            available=True,
            model_id=meta.get("model_id", centerline.get("model_id")),
        )


# --- 几何辅助 ---------------------------------------------------------------

def _as_vec3(value: Any) -> Vec3:
    comps = tuple(float(c) for c in value)
    if len(comps) != 3:
        raise ValueError("采样点必须是 3 个分量，实际为 {0} 个".format(len(comps)))
    for c in comps:
        if not math.isfinite(c):
            raise ValueError("采样点坐标必须是有限数值")
    return comps


def cumulative_arc_length(points: Sequence[Vec3]) -> Tuple[float, ...]:
    """从首点起的累积弧长（mm）：首点为 0，其后按相邻点欧氏距离累加。"""
    if not points:
        return ()
    out = [0.0]
    for a, b in zip(points, points[1:]):
        step = math.sqrt(
            (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2 + (b[2] - a[2]) ** 2
        )
        out.append(out[-1] + step)
    return tuple(out)


def centerline_from_polyline(
    points: Iterable[Any],
    radii: Optional[Iterable[float]] = None,
    model_id: Optional[str] = None,
) -> Centerline:
    """把已知折线（+ 每点半径）包装成 `Centerline`，弧长自动累积。"""
    pts = tuple(_as_vec3(p) for p in points)
    rad = tuple(float(r) for r in radii) if radii is not None else ()
    return Centerline(points_mm=pts, radii_mm=rad, model_id=model_id)


# --- 命名段校验（Req 2.2） ---------------------------------------------------

def validate_segments(
    segments: Iterable[Any], sample_count: Optional[int] = None
) -> Result[Tuple[SegmentAnnotation, ...], SegmentAnnotationError]:
    """校验命名段集合：标签属于 7 值枚举、无重复、区间合法、父子关系构成无环森林。

    判定顺序（先局部再全局，报错更可定位）：

    1. `unknown_label`：标签不在 `SEGMENT_LABELS` 内（Req 2.2 的取值域）。
    2. `duplicate_label`：同一标签出现多次（否则「父」指向谁不唯一）。
    3. `invalid_range` / `range_out_of_bounds`：`[start, end]` 必须满足
       `0 ≤ start ≤ end`，且在给定采样点数内。
    4. `missing_parent`：父标签必须也在本次标注集合内（不允许悬空父）。
    5. `cycle`：沿父指针上行必须终止于根（禁止自环与任意环）。

    允许多个根（森林）：Req 2.2 允许只标注任意子集，例如只标 `ICA_right` 与
    `MCA_M1_right`，或标出左右两条互不相连的链，此时不存在唯一根。
    """
    items = []  # type: List[SegmentAnnotation]
    for raw in segments:
        if isinstance(raw, SegmentAnnotation):
            items.append(raw)
        elif isinstance(raw, Mapping):
            items.append(SegmentAnnotation.from_mapping(raw))
        else:
            return Err(
                SegmentAnnotationError(
                    reason="malformed_entry",
                    detail="段定义必须是映射或 SegmentAnnotation，实际为 {0!r}".format(raw),
                )
            )

    for seg in items:
        if seg.label not in SEGMENT_LABELS:
            return Err(
                SegmentAnnotationError(
                    reason="unknown_label",
                    detail="标签 {0!r} 不在允许的取值域 {1} 内".format(
                        seg.label, "/".join(SEGMENT_LABELS)
                    ),
                    labels=(seg.label,),
                )
            )

    seen = []  # type: List[str]
    for seg in items:
        if seg.label in seen:
            return Err(
                SegmentAnnotationError(
                    reason="duplicate_label",
                    detail="标签 {0} 重复标注".format(seg.label),
                    labels=(seg.label,),
                )
            )
        seen.append(seg.label)

    for seg in items:
        if seg.start < 0 or seg.end < seg.start:
            return Err(
                SegmentAnnotationError(
                    reason="invalid_range",
                    detail="段 {0} 的 sample_range 非法：[{1}, {2}]".format(
                        seg.label, seg.start, seg.end
                    ),
                    labels=(seg.label,),
                )
            )
        if sample_count is not None and seg.end >= sample_count:
            return Err(
                SegmentAnnotationError(
                    reason="range_out_of_bounds",
                    detail="段 {0} 的 sample_range [{1}, {2}] 超出 {3} 个采样点".format(
                        seg.label, seg.start, seg.end, sample_count
                    ),
                    labels=(seg.label,),
                )
            )

    parents = dict((seg.label, seg.parent) for seg in items)
    for seg in items:
        if seg.parent is not None and seg.parent not in parents:
            return Err(
                SegmentAnnotationError(
                    reason="missing_parent",
                    detail="段 {0} 的父段 {1} 未被标注".format(seg.label, seg.parent),
                    labels=(seg.label,),
                )
            )

    for seg in items:
        chain = [seg.label]
        current = seg.parent
        while current is not None:
            if current in chain:
                chain.append(current)
                return Err(
                    SegmentAnnotationError(
                        reason="cycle",
                        detail="父子关系成环：{0}".format(" → ".join(chain)),
                        labels=tuple(chain),
                    )
                )
            chain.append(current)
            current = parents[current]

    return Ok(tuple(items))


def annotate(
    cl: Centerline, segments: Iterable[Any]
) -> Result[Centerline, SegmentAnnotationError]:
    """模块级便捷入口：校验并把命名段附到中心线上。"""
    return cl.with_segments(segments)


def label_by_start_index(
    cl: Centerline, mapping: Mapping[int, str]
) -> Result[Centerline, SegmentAnnotationError]:
    """按「起始采样下标 → 标签」的人工标注生成链式命名段（design.md 的 `label`）。

    下标升序排列后，每段占据 `[start_i, start_{i+1} - 1]`，最后一段延伸到末采样点；
    父段取上一段（沿中心线的自然顺序），构成一条链——链是无环树的特例。
    """
    if not mapping:
        return cl.with_segments(())
    normalized = {}  # type: Dict[int, str]
    for key, label in mapping.items():
        try:
            index = int(key)
        except (TypeError, ValueError):
            return Err(
                SegmentAnnotationError(
                    reason="malformed_entry",
                    detail="mapping 的键必须是采样点下标（整数），实际为 {0!r}".format(key),
                )
            )
        if index in normalized:
            return Err(
                SegmentAnnotationError(
                    reason="malformed_entry",
                    detail="起始下标 {0} 被重复标注".format(index),
                )
            )
        normalized[index] = str(label)
    ordered = [(start, normalized[start]) for start in sorted(normalized)]
    segments = []  # type: List[SegmentAnnotation]
    last_index = max(cl.sample_count - 1, 0)
    for i, (start, label) in enumerate(ordered):
        end = ordered[i + 1][0] - 1 if i + 1 < len(ordered) else last_index
        parent = ordered[i - 1][1] if i > 0 else None
        segments.append(
            SegmentAnnotation(label=label, sample_range=(start, end), parent=parent)
        )
    return cl.with_segments(segments)


# --- vtp 解析 ---------------------------------------------------------------

def parse_vtp_text(text: str) -> Result[Centerline, ExtractionError]:
    """解析 VTK XML PolyData（`.vtp`）为有序采样点 + 每点半径 + 弧长（Req 2.1）。

    只支持 ASCII 的 `DataArray`（VMTK 默认写出即为此形式）；`appended`/`binary`
    编码返回 `Err`，由调用方沿降级路径处理，而不是猜测二进制布局。
    """
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        return Err(ExtractionError(reason="vtp_unparsable", detail="XML 解析失败：{0}".format(exc)))

    piece = root.find(".//Piece")
    if piece is None:
        return Err(ExtractionError(reason="vtp_unparsable", detail="缺少 Piece 节点"))

    points_node = piece.find("./Points/DataArray")
    if points_node is None:
        return Err(ExtractionError(reason="vtp_unparsable", detail="缺少 Points/DataArray"))
    coords = _ascii_floats(points_node)
    if coords is None:
        return Err(
            ExtractionError(
                reason="unsupported_vtp_format",
                detail="Points 的 DataArray 不是 ascii 编码（format={0!r}）".format(
                    points_node.get("format")
                ),
            )
        )
    if not coords or len(coords) % 3 != 0:
        return Err(
            ExtractionError(
                reason="vtp_unparsable",
                detail="Points 坐标个数 {0} 不是 3 的倍数".format(len(coords)),
            )
        )
    points = [
        (coords[i], coords[i + 1], coords[i + 2]) for i in range(0, len(coords), 3)
    ]

    radius_node = _find_named_array(piece, RADIUS_ARRAY_NAME)
    if radius_node is None:
        return Err(
            ExtractionError(
                reason="radius_array_missing",
                detail="PointData 中没有 {0} 数组".format(RADIUS_ARRAY_NAME),
            )
        )
    radii = _ascii_floats(radius_node)
    if radii is None:
        return Err(
            ExtractionError(
                reason="unsupported_vtp_format",
                detail="{0} 的 DataArray 不是 ascii 编码".format(RADIUS_ARRAY_NAME),
            )
        )
    if len(radii) != len(points):
        return Err(
            ExtractionError(
                reason="vtp_unparsable",
                detail="半径个数 {0} 与采样点个数 {1} 不一致".format(len(radii), len(points)),
            )
        )

    order = _line_order(piece, len(points))
    if order is None:
        return Err(
            ExtractionError(
                reason="vtp_unparsable", detail="Lines 的 connectivity/offsets 不自洽"
            )
        )

    ordered_points = []  # type: List[Vec3]
    ordered_radii = []  # type: List[float]
    previous = None  # type: Optional[int]
    for index in order:
        if index == previous:
            continue  # 分叉点在相邻分支间重复出现，只保留一次
        ordered_points.append(points[index])
        ordered_radii.append(radii[index])
        previous = index
    if len(ordered_points) < 2:
        return Err(
            ExtractionError(
                reason="too_few_samples",
                detail="有序采样点只有 {0} 个，无法构成中心线".format(len(ordered_points)),
            )
        )
    if any(r < 0.0 or not math.isfinite(r) for r in ordered_radii):
        return Err(
            ExtractionError(reason="vtp_unparsable", detail="半径含负值或非有限数值")
        )
    try:
        return Ok(centerline_from_polyline(ordered_points, ordered_radii))
    except ValueError as exc:
        return Err(ExtractionError(reason="vtp_unparsable", detail=str(exc)))


def _ascii_floats(node: ElementTree.Element) -> Optional[List[float]]:
    """读取一个 ascii `DataArray` 的数值；非 ascii 编码返回 None。"""
    fmt = (node.get("format") or "ascii").strip().lower()
    if fmt != "ascii":
        return None
    text = node.text or ""
    values = []  # type: List[float]
    for token in text.split():
        try:
            values.append(float(token))
        except ValueError:
            return []
    return values


def _find_named_array(piece: ElementTree.Element, name: str) -> Optional[ElementTree.Element]:
    lowered = name.lower()
    for node in piece.iter("DataArray"):
        if (node.get("Name") or "").strip().lower() == lowered:
            return node
    return None


def _line_order(piece: ElementTree.Element, point_count: int) -> Optional[List[int]]:
    """按 `Lines` 的 connectivity/offsets 串出遍历顺序；无 Lines 时按点序。

    `vmtkbranchextractor` 输出每个分支一条 line。分支按 offsets 的先后顺序依次拼接，
    得到「有序采样点」序列（Req 2.1）。
    """
    connectivity = None  # type: Optional[List[float]]
    offsets = None  # type: Optional[List[float]]
    lines = piece.find("./Lines")
    if lines is not None:
        conn_node = _find_named_array(lines, "connectivity")
        off_node = _find_named_array(lines, "offsets")
        if conn_node is not None:
            connectivity = _ascii_floats(conn_node)
            if connectivity is None:
                return None
        if off_node is not None:
            offsets = _ascii_floats(off_node)
            if offsets is None:
                return None
    if not connectivity:
        return list(range(point_count))
    indices = [int(v) for v in connectivity]
    if any(i < 0 or i >= point_count for i in indices):
        return None
    if not offsets:
        return indices
    order = []  # type: List[int]
    start = 0
    for raw in offsets:
        end = int(raw)
        if end < start or end > len(indices):
            return None
        order.extend(indices[start:end])
        start = end
    if start != len(indices):  # offsets 未覆盖全部 connectivity
        return None
    return order


# --- 提取器 -----------------------------------------------------------------

class CenterlineExtractor(object):
    """`vmtkcenterlines --pipe vmtkbranchextractor` 的包装（design.md `CenterlineExtractor`）。

    参数：

    - `runner`：外部命令执行边界，默认 `SubprocessRunner()`；测试注入替身即可在无 VMTK
      的环境里覆盖成功路径与各类失败路径。
    - `executable` / `branch_extractor`：两个 VMTK 子命令名（可指向自定义安装路径）。
    - `seed_selector`：`vmtkcenterlines` 的种子选择方式，默认 `openprofiles`
      （用开口截面自动取种子，适合批处理；交互式的 `pickpoint` 不能用于无 GUI 流程）。
    - `timeout_s`：单次调用超时。
    """

    def __init__(
        self,
        runner: Optional[Any] = None,
        executable: str = "vmtkcenterlines",
        branch_extractor: str = "vmtkbranchextractor",
        seed_selector: Optional[str] = "openprofiles",
        timeout_s: float = DEFAULT_VMTK_TIMEOUT_S,
    ) -> None:
        self.runner = runner if runner is not None else SubprocessRunner()
        self.executable = str(executable)
        self.branch_extractor = str(branch_extractor)
        self.seed_selector = seed_selector
        self.timeout_s = float(timeout_s)

    def build_argv(self, mesh_path: str, out_path: str) -> List[str]:
        """组装命令行：`vmtkcenterlines -ifile … --pipe vmtkbranchextractor -ofile …`。"""
        argv = [self.executable, "-ifile", str(mesh_path)]
        if self.seed_selector:
            argv += ["-seedselector", str(self.seed_selector)]
        argv += ["--pipe", self.branch_extractor, "-ofile", str(out_path)]
        return argv

    def extract(
        self, mesh_path: str, logger: Optional[Any] = None
    ) -> Result[Centerline, ExtractionError]:
        """提取中心线；任何失败都以 `Err(ExtractionError)` 收场，**不抛异常**（Req 2.3）。"""
        error = None  # type: Optional[ExtractionError]
        if not os.path.isfile(mesh_path):
            error = ExtractionError(
                reason="mesh_missing", detail="找不到输入网格 {0}".format(mesh_path)
            )
        else:
            error, centerline = self._run(mesh_path)
            if error is None and centerline is not None:
                return Ok(centerline)
        if logger is not None and error is not None:
            logger.warning(error.code, message=error.message, **error.as_context())
        return Err(error)

    def label(
        self, cl: Centerline, mapping: Mapping[int, str]
    ) -> Result[Centerline, SegmentAnnotationError]:
        """人工标注入口（design.md `label`）：下标 → 标签，链式父子关系。

        与设计草图的差别：返回 `Result` 而不是裸 `Centerline`，因为非法标注（未知标签、
        成环）是可预期的人工输入错误，按 Error Handling 原则 2 应以 `Result` 拒绝。
        """
        return label_by_start_index(cl, mapping)

    # --- 内部 ---------------------------------------------------------------

    def _run(self, mesh_path: str) -> Tuple[Optional[ExtractionError], Optional[Centerline]]:
        work_dir = tempfile.mkdtemp(prefix="cerebro-centerline-")
        out_path = os.path.join(work_dir, "centerline.vtp")
        argv = self.build_argv(mesh_path, out_path)
        try:
            try:
                result = _call_runner(self.runner, argv, self.timeout_s)
            except Exception as exc:  # noqa: BLE001 - 任何 runner 异常都降级，绝不外抛
                return (
                    ExtractionError(
                        reason="runner_failed",
                        detail="执行 VMTK 命令时异常：{0}".format(exc),
                        argv=argv,
                    ),
                    None,
                )
            if not isinstance(result, CommandResult):
                result = CommandResult(
                    int(getattr(result, "returncode", 1)),
                    _decode(getattr(result, "stdout", "")),
                    _decode(getattr(result, "stderr", "")),
                )
            if not result.ok:
                reason = (
                    "vmtk_not_available"
                    if result.returncode == SubprocessRunner.NOT_FOUND_RETURNCODE
                    else "vmtk_failed"
                )
                return (
                    ExtractionError(
                        reason=reason,
                        detail=(result.stderr or result.stdout or "无输出").strip()[:500],
                        argv=argv,
                        returncode=result.returncode,
                    ),
                    None,
                )
            if not os.path.isfile(out_path):
                return (
                    ExtractionError(
                        reason="output_missing",
                        detail="VMTK 返回 0 但没有写出 {0}".format(out_path),
                        argv=argv,
                        returncode=result.returncode,
                    ),
                    None,
                )
            try:
                with open(out_path, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError as exc:
                return (
                    ExtractionError(
                        reason="output_unreadable",
                        detail="无法读取 {0}：{1}".format(out_path, exc),
                        argv=argv,
                    ),
                    None,
                )
            parsed = parse_vtp_text(text)
            if parsed.is_err:
                failure = parsed.error
                return (
                    ExtractionError(
                        reason=failure.reason,
                        detail=failure.detail,
                        argv=argv,
                        returncode=result.returncode,
                    ),
                    None,
                )
            return None, parsed.value
        finally:
            _remove_tree(work_dir)


class PolylineCenterlineExtractor(object):
    """「中心线已知」情形的显式旁路：把给定折线原样返回，不依赖任何外部工具。

    用途：`data/samples/` 的内置样例网格是按解析路径扫掠出来的管腔，其中心线与每点
    半径在生成时就精确已知（Req 17.3），无需也不应再跑一遍 VMTK。此外它也是
    `CenterlineExtractor` 接口的最小测试替身。
    """

    def __init__(self, centerline: Centerline) -> None:
        self.centerline = centerline

    def build_argv(self, mesh_path: str, out_path: str) -> List[str]:  # pragma: no cover
        return []

    def extract(
        self, mesh_path: str, logger: Optional[Any] = None
    ) -> Result[Centerline, ExtractionError]:
        if not self.centerline.available:
            return Err(
                ExtractionError(reason="not_available", detail="给定的中心线不可用")
            )
        return Ok(self.centerline)

    def label(
        self, cl: Centerline, mapping: Mapping[int, str]
    ) -> Result[Centerline, SegmentAnnotationError]:
        return label_by_start_index(cl, mapping)


def _call_runner(runner: Any, argv: Sequence[str], timeout_s: float) -> Any:
    """调用 runner；允许只接受 `argv` 的极简替身（此时忽略超时参数）。"""
    try:
        return runner(argv, timeout=timeout_s)
    except TypeError as exc:
        if "timeout" not in str(exc):
            raise
        return runner(argv)


def _remove_tree(path: str) -> None:
    """清理临时目录；清理失败不影响主流程。"""
    shutil.rmtree(path, ignore_errors=True)
