"""Property 2: 资产往返与 Centerline 缺失降级（任务 4.4）。

Feature: cerebro-vr-simulator, Property 2: 对于任意通过闸门的 Vessel_Model 及其 Centerline
与命名段配置，落盘后重新加载得到的几何、有序采样点、每点半径、标签与父子关系与原值等价；
命名段集合恒为标签枚举的子集且父子关系构成无环树；当 Centerline 提取失败时，模型仍可加载、
`centerline_available` 为假、`path_length_ratio` 返回空值且提示消息非空。

**Validates: Requirements 1.5, 2.1, 2.2, 2.3, 2.4**

判据（oracle）说明：

- **几何等价**的口径必须考虑 STL 的格式性质：STL 是面片汤（每个三角片独立写三个顶点），
  `read_stl` 读回后按坐标焊接顶点。因此「等价」= 面片的顶点坐标多重集合逐位相同、面片数
  相同、焊接后的顶点数相同。`build_tube_mesh` 生成的顶点本身唯一且量化到 1e-6 mm，ASCII
  STL 又用 `repr` 写出（最短可往返表示），所以这里可以断言**逐位精确**而非近似相等。
- **采样点 / 半径 / 弧长**经 `json.dump` 往返同样逐位精确（Python 的 float repr 可往返），
  故直接比较元组。
- **无环树**不复用 `validate_segments` 的判定，而是在测试内独立沿父指针上行、以 visited
  集合判环，避免「用被测实现证明被测实现」。
- **降级分支**覆盖三条真实失败路径：VMTK 未安装（returncode 127）、VMTK 报错（非零码）、
  VMTK 返回 0 但输出不可解析，以及直接以 `extraction_error` 落盘的写出路径。

生成器把量级约束在 mm 单位制的合理范围内（弯曲半径 25–60 mm、管腔半径 0.6–3.0 mm、
横截面 3–7 边、采样点 3–8 个），使扫掠面不自穿、顶点不重合，网格恒能通过第 4.1 的闸门；
落盘一律写进系统临时目录，不触碰仓库的 `data/`。
"""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sim.assessment import metrics
from sim.preprocess import check_load
from sim.preprocess.assets import (
    CENTERLINE_FILENAME,
    MESH_FILENAME,
    PROVENANCE_FILENAME,
    SEGMENTS_FILENAME,
    build_model_assets,
    load_model_assets,
    write_model_assets,
)
from sim.preprocess.centerline import (
    CENTERLINE_UNAVAILABLE_MESSAGE,
    ERR_CENTERLINE_EXTRACTION_FAILED,
    SEGMENT_LABELS,
    Centerline,
    CenterlineExtractor,
    CommandResult,
    ExtractionError,
    SegmentAnnotation,
    centerline_from_polyline,
)
from sim.preprocess.mesh_io import TriangleMesh, weld_vertices, write_stl
from sim.preprocess.provenance import ALLOWED_SOURCES, ProvenanceMeta
from sim.preprocess.samples import build_tube_mesh
from tests.pbt_settings import MAX_EXAMPLES

pytestmark = pytest.mark.property

Vec3 = Tuple[float, float, float]


# --- 生成器 -----------------------------------------------------------------


@dataclass(frozen=True)
class AssetCase(object):
    """一份待落盘的资产：模型标识 + 网格 + 中心线（含命名段）+ 来源元数据。"""

    model_id: str
    mesh: TriangleMesh
    centerline: Centerline
    provenance: ProvenanceMeta


def _sweep(count: int, bend_radius_mm: float, sweep_rad: float, rise_mm: float) -> Tuple[Vec3, ...]:
    """绕 y 轴弯曲并沿 z 抬升的平滑扫掠路径（大曲率半径 → 扫掠面不自穿）。"""
    points = []  # type: List[Vec3]
    for i in range(count):
        t = float(i) / float(count - 1)
        angle = sweep_rad * t
        points.append(
            (
                round(bend_radius_mm * math.sin(angle), 6),
                round(bend_radius_mm * (1.0 - math.cos(angle)), 6),
                round(rise_mm * t, 6),
            )
        )
    return tuple(points)


def _taper(count: int, start_mm: float, end_mm: float) -> Tuple[float, ...]:
    step = (end_mm - start_mm) / float(count - 1)
    return tuple(round(start_mm + step * i, 6) for i in range(count))


model_ids = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789_", min_size=1, max_size=12
).map(lambda s: "m_" + s)


@st.composite
def _tube_geometry(draw) -> Tuple[Tuple[Vec3, ...], Tuple[float, ...], int]:
    """扫掠管腔的参数：有序采样点、每点半径、横截面边数。"""
    rings = draw(st.integers(min_value=3, max_value=8))
    sides = draw(st.integers(min_value=3, max_value=7))
    bend = draw(st.floats(min_value=25.0, max_value=60.0, allow_nan=False, allow_infinity=False))
    sweep_deg = draw(st.floats(min_value=20.0, max_value=70.0, allow_nan=False))
    rise = draw(st.floats(min_value=20.0, max_value=45.0, allow_nan=False))
    r_a = draw(st.floats(min_value=0.6, max_value=3.0, allow_nan=False))
    r_b = draw(st.floats(min_value=0.6, max_value=3.0, allow_nan=False))
    path = _sweep(rings, bend, math.radians(sweep_deg), rise)
    radii = _taper(rings, max(r_a, r_b), min(r_a, r_b))
    return path, radii, sides


@st.composite
def _segment_annotations(draw, sample_count: int) -> Tuple[SegmentAnnotation, ...]:
    """7 值枚举的任意子集，按采样区间连续切分，父指针为「上一段或无」→ 恒为无环森林。"""
    labels = draw(
        st.lists(
            st.sampled_from(SEGMENT_LABELS),
            min_size=0,
            max_size=min(len(SEGMENT_LABELS), sample_count),
            unique=True,
        )
    )
    if not labels:
        return ()
    cuts = sorted(
        draw(
            st.lists(
                st.integers(min_value=1, max_value=sample_count - 1),
                min_size=len(labels) - 1,
                max_size=len(labels) - 1,
                unique=True,
            )
        )
    )
    bounds = [0] + cuts + [sample_count]
    segments = []  # type: List[SegmentAnnotation]
    for i, label in enumerate(labels):
        parent = labels[i - 1] if i > 0 and draw(st.booleans()) else None
        segments.append(
            SegmentAnnotation(
                label=label, sample_range=(bounds[i], bounds[i + 1] - 1), parent=parent
            )
        )
    return tuple(segments)


@st.composite
def _provenances(draw) -> ProvenanceMeta:
    """恒能通过来源闸门的合规元数据（白名单来源 + 明确声明公开）。"""
    return ProvenanceMeta(
        source=draw(st.sampled_from(ALLOWED_SOURCES)),
        license=draw(st.sampled_from(("CC0-1.0", "CC-BY-4.0", "public-dataset", ""))),
        declared_public=True,
        notes=draw(st.sampled_from(("合成管腔样例，由脚本生成", "public dataset export", ""))),
        extra=dict(draw(st.sampled_from(({}, {"generator": "tests.properties"})))),
    )


@st.composite
def asset_cases(draw) -> AssetCase:
    """一份完整、合规、可落盘的资产。"""
    path, radii, sides = draw(_tube_geometry())
    model_id = draw(model_ids)
    mesh = build_tube_mesh(path, radii, sides=sides)
    centerline = centerline_from_polyline(path, radii, model_id=model_id)
    annotated = centerline.with_segments(draw(_segment_annotations(len(path))))
    assert annotated.is_ok, annotated.error  # 按构造合法：区间连续、父指针成链
    return AssetCase(
        model_id=model_id,
        mesh=mesh,
        centerline=annotated.value,
        provenance=draw(_provenances()),
    )


#: 降级分支的失败形态（reason 由生产代码判定，这里只控制外部工具的行为）。
_FAILURE_MODES = ("vmtk_missing", "vmtk_error", "unparsable_output", "declared_failure")


class _FailingRunner(object):
    """`CommandRunner` 替身：按指定方式让 `vmtkcenterlines` 失败。"""

    def __init__(self, mode: str) -> None:
        self.mode = mode

    def __call__(self, argv: Sequence[str], timeout: Optional[float] = None) -> CommandResult:
        if self.mode == "vmtk_missing":
            return CommandResult(127, "", "找不到可执行文件：vmtkcenterlines")
        if self.mode == "vmtk_error":
            return CommandResult(1, "", "segmentation fault in vmtkcenterlines")
        out_path = list(argv)[list(argv).index("-ofile") + 1]
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write("<VTKFile><PolyData><Piece></Piece></PolyData></VTKFile>")
        return CommandResult(0, "", "")


# --- 辅助判据 ---------------------------------------------------------------


@pytest.fixture(scope="session")
def asset_root(tmp_path_factory) -> str:
    """pytest 托管的临时根目录（session 作用域：Hypothesis 不允许在 `@given` 里用
    函数作用域夹具，而每个样例的隔离由 `_model_dir` 自己建子目录并即时清理保证）。"""
    return str(tmp_path_factory.mktemp("assets"))


@contextmanager
def _model_dir(root: str) -> Iterator[str]:
    """每个样例一个独立的临时目录（不触碰仓库 `data/`），退出即删除。"""
    case_dir = tempfile.mkdtemp(prefix="model-", dir=root)
    try:
        yield os.path.join(case_dir, "model")
    finally:
        shutil.rmtree(case_dir, ignore_errors=True)


def _triangle_rows(mesh: TriangleMesh) -> List[Tuple[float, ...]]:
    """面片的顶点坐标行（(M, 9)）按字典序排序，作为与索引编号无关的几何指纹。"""
    return sorted(tuple(row) for row in mesh.triangles.reshape(-1, 9).tolist())


def _assert_geometry_equivalent(loaded: TriangleMesh, original: TriangleMesh) -> None:
    assert loaded.face_count == original.face_count
    welded_vertices, _ = weld_vertices(original.triangles)
    assert loaded.vertex_count == len(welded_vertices)
    assert _triangle_rows(loaded) == _triangle_rows(original)
    assert np.all(np.isfinite(loaded.vertices))


def _assert_acyclic_tree(segments: Sequence[Any]) -> None:
    """标签属于 7 值枚举的子集、无重复；沿父指针上行必然终止（无环）且父必被标注。"""
    labels = [seg.label for seg in segments]
    assert set(labels) <= set(SEGMENT_LABELS)
    assert len(set(labels)) == len(labels)
    parents = dict((seg.label, seg.parent) for seg in segments)
    for label in labels:
        seen = set()  # type: set
        current = label
        while current is not None:
            assert current not in seen, "父子关系成环：{0}".format(sorted(seen))
            seen.add(current)
            assert current in parents, "悬空父段 {0}".format(current)
            current = parents[current]


def _read_docs(model_dir: str) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """读回 `centerline.json`（可能缺席）与 `segments.json`。"""
    centerline_path = os.path.join(model_dir, CENTERLINE_FILENAME)
    doc = None  # type: Optional[Dict[str, Any]]
    if os.path.isfile(centerline_path):
        with open(centerline_path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    with open(os.path.join(model_dir, SEGMENTS_FILENAME), "r", encoding="utf-8") as fh:
        return doc, json.load(fh)


# --- 条款 1：落盘 → 回读的等价性（Req 1.5、2.1、2.4） ------------------------


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(case=asset_cases())
def test_property_02_write_then_load_preserves_mesh_centerline_and_annotations(case, asset_root):
    """几何、有序采样点、每点半径、标签与父子关系、来源元数据往返等价。"""
    with _model_dir(asset_root) as model_dir:
        gate = check_load(case.mesh, case.provenance)
        assert gate.is_ok, gate.error  # 生成的资产按构造通过闸门

        written = write_model_assets(
            model_dir, case.model_id, case.mesh, case.centerline, case.provenance
        )
        assert written.is_ok, written.error
        assert written.value.centerline_available is True
        assert written.value.error_code is None
        for name in (MESH_FILENAME, CENTERLINE_FILENAME, SEGMENTS_FILENAME, PROVENANCE_FILENAME):
            assert os.path.isfile(os.path.join(model_dir, name)), name

        loaded = load_model_assets(model_dir)
        assert loaded.is_ok, loaded.error
        asset = loaded.value

        assert asset.model_id == case.model_id
        assert asset.centerline_available is True
        _assert_geometry_equivalent(asset.mesh, case.mesh)

        # 有序采样点、每点半径、累积弧长：JSON 往返逐位精确
        assert asset.centerline.points_mm == case.centerline.points_mm
        assert asset.centerline.radii_mm == case.centerline.radii_mm
        assert asset.centerline.arc_length_mm == case.centerline.arc_length_mm
        assert asset.centerline.sample_count == case.centerline.sample_count

        # 标签与父子关系
        assert [seg.as_dict() for seg in asset.centerline.segments] == [
            seg.as_dict() for seg in case.centerline.segments
        ]
        assert asset.provenance.as_dict() == case.provenance.as_dict()


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(case=asset_cases())
def test_property_02_labels_are_enum_subset_and_parents_form_an_acyclic_tree(case, asset_root):
    """命名段集合恒为 7 值枚举的子集，父子关系构成无环树，且经落盘后仍成立（Req 2.2）。"""
    _assert_acyclic_tree(case.centerline.segments)

    with _model_dir(asset_root) as model_dir:
        written = write_model_assets(
            model_dir, case.model_id, case.mesh, case.centerline, case.provenance
        )
        assert written.is_ok, written.error
        _, segments_doc = _read_docs(model_dir)
        assert segments_doc["centerline_available"] is True
        assert segments_doc["model_id"] == case.model_id

        loaded = load_model_assets(model_dir)
        assert loaded.is_ok, loaded.error
        _assert_acyclic_tree(loaded.value.centerline.segments)

        # 第 5 层消费者看到的也是同一份可用中心线（Req 2.4、12.4）
        centerline_doc, _ = _read_docs(model_dir)
        consumer = metrics.Centerline.from_mapping(centerline_doc, segments_doc)
        assert consumer.available is True
        assert set(seg.label for seg in consumer.segments) <= set(metrics.SEGMENT_LABELS)
        labels = [seg.label for seg in consumer.segments]
        if labels:
            start, target = labels[0], labels[-1]
            reference = metrics.centerline_arc_length_mm(consumer, start, target)
            assert reference is not None
            ratio = metrics.path_length_ratio(consumer.points_mm, consumer, start, target)
            assert (ratio is None) == (reference <= 0.0)


# --- 条款 2：Centerline 缺失时的降级（Req 2.3） ------------------------------


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(case=asset_cases(), mode=st.sampled_from(_FAILURE_MODES))
def test_property_02_missing_centerline_still_loads_and_yields_empty_ratio(case, mode, asset_root):
    """提取失败：模型仍可加载、`centerline_available` 为假、提示非空、比值为空值。"""
    with _model_dir(asset_root) as model_dir:
        if mode == "declared_failure":
            # 直接以 `extraction_error` 走写出路径：命名段可保留，中心线不可用
            error = ExtractionError(
                reason="vmtk_not_available", detail="未安装 VMTK", returncode=127
            )
            written = write_model_assets(
                model_dir,
                case.model_id,
                case.mesh,
                centerline=Centerline.unavailable(case.model_id, case.centerline.segments),
                provenance=case.provenance,
                extraction_error=error,
            )
        else:
            # 端到端：读 STL → 闸门 → 提取失败 → 保留网格落盘
            source_dir = os.path.join(os.path.dirname(model_dir), "input")
            os.makedirs(source_dir, exist_ok=True)
            mesh_path = os.path.join(source_dir, "in.stl")
            assert write_stl(mesh_path, case.mesh).is_ok
            written = build_model_assets(
                mesh_path,
                model_dir,
                case.model_id,
                provenance=case.provenance,
                extractor=CenterlineExtractor(runner=_FailingRunner(mode)),
            )

        # 提取失败不构成 Err：模型仍然可加载（Req 2.3）
        assert written.is_ok, written.error
        report = written.value
        assert report.centerline_available is False
        assert report.error_code == ERR_CENTERLINE_EXTRACTION_FAILED
        assert report.message == CENTERLINE_UNAVAILABLE_MESSAGE
        assert report.message.strip()  # 提示消息非空

        # 网格与来源照常落盘，centerline.json 缺席
        assert os.path.isfile(os.path.join(model_dir, MESH_FILENAME))
        assert os.path.isfile(os.path.join(model_dir, PROVENANCE_FILENAME))
        assert not os.path.exists(os.path.join(model_dir, CENTERLINE_FILENAME))
        centerline_doc, segments_doc = _read_docs(model_dir)
        assert centerline_doc is None
        assert segments_doc["centerline_available"] is False

        loaded = load_model_assets(model_dir)
        assert loaded.is_ok, loaded.error
        asset = loaded.value
        assert asset.centerline_available is False
        assert asset.centerline.available is False
        assert asset.centerline.sample_count == 0
        _assert_geometry_equivalent(asset.mesh, case.mesh)
        _assert_acyclic_tree(asset.centerline.segments)
        assert asset.provenance.as_dict() == case.provenance.as_dict()

        # 下游指标：path_length_ratio 对任意标签组合恒为空值（Req 2.3、12.4）
        consumer = metrics.Centerline.from_mapping(centerline_doc, segments_doc)
        assert consumer.available is False
        traj = list(case.centerline.points_mm)
        for start in SEGMENT_LABELS:
            for target in SEGMENT_LABELS:
                assert metrics.path_length_ratio(traj, consumer, start, target) is None
        assert metrics.centerline_arc_length_mm(consumer, SEGMENT_LABELS[0], SEGMENT_LABELS[-1]) is None
