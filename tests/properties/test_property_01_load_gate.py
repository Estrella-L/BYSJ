"""Property 1: 加载闸门同时把关几何与来源（任务 4.2）。

**Validates: Requirements 1.1, 1.2, 1.3, 19.1, 19.2**

属性（design.md「Correctness Properties」Property 1）：

    对于任意三角网格与任意伴随的来源元数据，加载被接受当且仅当（该网格是流形且无自相交
    面片）且（来源声明属于 CADA / IntrA / IXI / 合成 / 用户明确声明公开）；被拒绝时错误
    对象必须给出失败原因，且几何类失败必须列出至少一个确实被注入缺陷的面片索引。

判据（oracle）不是重新实现闸门，而是**按构造**已知的事实：

- 网格一侧：以 `build_tube_mesh` 扫掠出的封闭流形管腔为合法基线，再按四类缺陷
  （非流形边 / 自相交 / 开边界 / 退化面）逐类**故意注入**，并记录被注入的面片索引，
  由此「错误列出的面片里至少有一个确实是被注入的那个」才可判定。
- 来源一侧：分三族生成——白名单来源（含大小写变体）、白名单外来源、以及带临床痕迹
  （医院 / patient_id / 未脱敏标记）的变体，每族的期望结论由构造方式给出。

`check_load` 先看来源再看几何，因此当两者同时不合格时期望的错误码是
`provenance_rejected`；该次序本身也一并断言。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Optional, Tuple

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sim.preprocess import check_load
from sim.preprocess.mesh_io import TriangleMesh
from sim.preprocess.mesh_validate import ERR_MESH_VALIDATION_FAILED
from sim.preprocess.provenance import (
    ALLOWED_SOURCES,
    ERR_PROVENANCE_REJECTED,
    REASON_LABELS,
    ProvenanceMeta,
)
from sim.preprocess.samples import build_tube_mesh
from tests.pbt_settings import MAX_EXAMPLES

pytestmark = pytest.mark.property

Vec3 = Tuple[float, float, float]


# --- 网格侧：合法基线 + 四类缺陷注入 ---------------------------------------


@dataclass(frozen=True)
class MeshCase(object):
    """一个网格样本：`seeded_faces` 是被注入缺陷的面片索引（合法网格为空集）。"""

    mesh: TriangleMesh
    seeded_faces: FrozenSet[int]
    expected_kind: Optional[str]
    label: str

    @property
    def is_valid(self) -> bool:
        return self.expected_kind is None


def _sweep(count: int, bend_radius_mm: float, sweep_rad: float, rise_mm: float) -> Tuple[Vec3, ...]:
    """绕 y 轴弯曲并沿 z 抬升的平滑扫掠路径（与 samples 的样例路径同构）。"""
    points = []  # type: List[Vec3]
    for i in range(count):
        t = float(i) / float(count - 1)
        angle = sweep_rad * t
        points.append(
            (
                bend_radius_mm * math.sin(angle),
                bend_radius_mm * (1.0 - math.cos(angle)),
                rise_mm * t,
            )
        )
    return tuple(points)


def _taper(count: int, start_mm: float, end_mm: float) -> Tuple[float, ...]:
    step = (end_mm - start_mm) / float(count - 1)
    return tuple(start_mm + step * i for i in range(count))


@st.composite
def valid_tubes(draw) -> TriangleMesh:
    """封闭、流形、无自相交的小体量管腔（面片数 ≈ 20–60，保证自相交检测耗时可控）。

    半径远小于弯曲半径 → 扫掠面不会自穿；顶点在环间共享 → 每条边恰属两个面。
    """
    rings = draw(st.integers(min_value=3, max_value=5))
    sides = draw(st.integers(min_value=3, max_value=6))
    bend = draw(st.floats(min_value=25.0, max_value=60.0, allow_nan=False, allow_infinity=False))
    sweep_deg = draw(st.floats(min_value=20.0, max_value=70.0, allow_nan=False))
    rise = draw(st.floats(min_value=20.0, max_value=45.0, allow_nan=False))
    r_a = draw(st.floats(min_value=0.8, max_value=3.0, allow_nan=False))
    r_b = draw(st.floats(min_value=0.8, max_value=3.0, allow_nan=False))
    path = _sweep(rings, bend, math.radians(sweep_deg), rise)
    radii = _taper(rings, max(r_a, r_b), min(r_a, r_b))
    return build_tube_mesh(path, radii, sides=sides)


def _inject_non_manifold(mesh: TriangleMesh, face_index: int) -> MeshCase:
    """给一条内部边再挂一个面片 → 该边被 3 个面共享（非流形边）。"""
    a, b = int(mesh.faces[face_index][0]), int(mesh.faces[face_index][1])
    centroid = mesh.vertices.mean(axis=0)
    mid = 0.5 * (mesh.vertices[a] + mesh.vertices[b])
    direction = mid - centroid
    norm = float(np.linalg.norm(direction))
    direction = direction / norm if norm > 1.0e-9 else np.asarray([0.0, 0.0, 1.0])
    apex = mid + direction * 8.0
    vertices = np.vstack([mesh.vertices, apex[None, :]])
    new_face = [a, b, len(mesh.vertices)]
    faces = np.vstack([mesh.faces, np.asarray([new_face], dtype=np.int64)])
    return MeshCase(
        mesh=TriangleMesh(vertices, faces),
        seeded_faces=frozenset({mesh.face_count}),
        expected_kind="non_manifold_edge",
        label="non_manifold_edge",
    )


def _inject_open_boundary(mesh: TriangleMesh, face_index: int) -> MeshCase:
    """删掉一个面片 → 其三条边只剩 1 个拥有者（开边界）；被注入者是相邻面片。"""
    removed = set(int(v) for v in mesh.faces[face_index])
    neighbours = set()  # type: set
    for i in range(mesh.face_count):
        if i == face_index:
            continue
        if len(removed & set(int(v) for v in mesh.faces[i])) >= 2:
            neighbours.add(i - 1 if i > face_index else i)
    keep = [i for i in range(mesh.face_count) if i != face_index]
    faces = mesh.faces[np.asarray(keep, dtype=np.int64)]
    return MeshCase(
        mesh=TriangleMesh(mesh.vertices, faces),
        seeded_faces=frozenset(int(i) for i in neighbours),
        expected_kind="open_boundary",
        label="open_boundary",
    )


def _inject_degenerate(mesh: TriangleMesh, face_index: int) -> MeshCase:
    """追加一个含重复顶点索引的面片 → 退化面。"""
    a, b = int(mesh.faces[face_index][0]), int(mesh.faces[face_index][1])
    faces = np.vstack([mesh.faces, np.asarray([[a, a, b]], dtype=np.int64)])
    return MeshCase(
        mesh=TriangleMesh(mesh.vertices, faces),
        seeded_faces=frozenset({mesh.face_count}),
        expected_kind="degenerate_face",
        label="degenerate_face",
    )


#: 一对互穿、互不共享顶点的三角片（局部坐标，mm）。
_CROSSING_PATCH = np.asarray(
    [
        [0.0, 0.0, 0.0],
        [10.0, 0.0, 0.0],
        [0.0, 10.0, 0.0],
        [2.0, 2.0, -5.0],
        [3.0, 2.0, 5.0],
        [2.0, 3.0, 5.0],
    ],
    dtype=np.float64,
)


def _inject_self_intersection(mesh: TriangleMesh, _face_index: int) -> MeshCase:
    """在包围盒之外追加一对真实互穿的面片 → 自相交。"""
    offset = mesh.vertices.max(axis=0) + np.asarray([25.0, 25.0, 25.0])
    base = len(mesh.vertices)
    vertices = np.vstack([mesh.vertices, _CROSSING_PATCH + offset])
    faces = np.vstack(
        [
            mesh.faces,
            np.asarray(
                [[base, base + 1, base + 2], [base + 3, base + 4, base + 5]], dtype=np.int64
            ),
        ]
    )
    return MeshCase(
        mesh=TriangleMesh(vertices, faces),
        seeded_faces=frozenset({mesh.face_count, mesh.face_count + 1}),
        expected_kind="self_intersection",
        label="self_intersection",
    )


_INJECTORS = {
    "non_manifold_edge": _inject_non_manifold,
    "open_boundary": _inject_open_boundary,
    "degenerate_face": _inject_degenerate,
    "self_intersection": _inject_self_intersection,
}


@st.composite
def defective_meshes(draw) -> MeshCase:
    """合法管腔 + 恰好一类被记录在案的缺陷。"""
    mesh = draw(valid_tubes())
    kind = draw(st.sampled_from(sorted(_INJECTORS)))
    face_index = draw(st.integers(min_value=0, max_value=mesh.face_count - 1))
    return _INJECTORS[kind](mesh, face_index)


@st.composite
def valid_mesh_cases(draw) -> MeshCase:
    return MeshCase(
        mesh=draw(valid_tubes()), seeded_faces=frozenset(), expected_kind=None, label="valid"
    )


def mesh_cases() -> st.SearchStrategy:
    return st.one_of(valid_mesh_cases(), defective_meshes())


# --- 来源侧：白名单 / 白名单外 / 临床痕迹 -----------------------------------


@dataclass(frozen=True)
class MetaCase(object):
    """一份来源元数据样本；`expected_reason` 为 None 表示按构造应当通过闸门。"""

    meta: ProvenanceMeta
    expected_reason: Optional[str]
    label: str

    @property
    def is_allowed(self) -> bool:
        return self.expected_reason is None


_BENIGN_LICENSES = ("CC0-1.0", "CC-BY-4.0", "public-dataset", "")
_BENIGN_NOTES = ("合成管腔样例，由脚本生成", "public dataset export", "teaching demo", "")
_BENIGN_EXTRA = ({}, {"generator": "tests.properties"}, {"mimics_dataset": "CADA"})

#: 白名单外的自述来源（刻意避开临床痕迹词，以隔离「不在白名单」这一单一原因）。
_DISALLOWED_SOURCES = ("", "unknown", "internal_scan", "vendor_x", "MyDataset", "CADA-like")

#: 携带临床 / 未脱敏痕迹的元数据片段（Req 19.2）。
_MARKER_EXTRAS = (
    {"institution": "XX 医院"},
    {"hospital": "General Hospital"},
    {"patient_id": "P-001"},
    {"comment": "not de-identified"},
    {"deidentified": False},
)


@st.composite
def _spelling(draw, canonical: str) -> str:
    """来源名的大小写 / 空白变体：白名单匹配对这些变体不敏感。"""
    return draw(
        st.sampled_from(
            [canonical, canonical.lower(), canonical.upper(), "  {0} ".format(canonical)]
        )
    )


@st.composite
def allowed_metas(draw) -> MetaCase:
    canonical = draw(st.sampled_from(ALLOWED_SOURCES))
    declared_public = draw(st.booleans())
    meta = ProvenanceMeta(
        source=draw(_spelling(canonical)),
        license=draw(st.sampled_from(_BENIGN_LICENSES)),
        declared_public=declared_public,
        notes=draw(st.sampled_from(_BENIGN_NOTES)),
        extra=dict(draw(st.sampled_from(_BENIGN_EXTRA))),
    )
    # `user_declared_public` 的前提是用户确实声明了公开，否则「明确声明」不成立。
    missing = canonical == "user_declared_public" and not declared_public
    return MetaCase(
        meta=meta,
        expected_reason="declaration_missing" if missing else None,
        label="allowed" if not missing else "declaration_missing",
    )


@st.composite
def disallowed_metas(draw) -> MetaCase:
    meta = ProvenanceMeta(
        source=draw(st.sampled_from(_DISALLOWED_SOURCES)),
        license=draw(st.sampled_from(_BENIGN_LICENSES)),
        declared_public=draw(st.booleans()),
        notes=draw(st.sampled_from(_BENIGN_NOTES)),
        extra=dict(draw(st.sampled_from(_BENIGN_EXTRA))),
    )
    return MetaCase(meta=meta, expected_reason="source_not_allowed", label="source_not_allowed")


@st.composite
def marker_metas(draw) -> MetaCase:
    """自述来源在白名单内，但元数据留有临床痕迹 → 仍须拒绝（证据优先于字段）。"""
    canonical = draw(st.sampled_from(ALLOWED_SOURCES))
    extra = dict(draw(st.sampled_from(_BENIGN_EXTRA)))  # type: Dict[str, object]
    extra.update(draw(st.sampled_from(_MARKER_EXTRAS)))
    meta = ProvenanceMeta(
        source=draw(_spelling(canonical)),
        license=draw(st.sampled_from(_BENIGN_LICENSES)),
        declared_public=True,
        notes=draw(st.sampled_from(_BENIGN_NOTES)),
        extra=extra,
    )
    return MetaCase(meta=meta, expected_reason="clinical_marker", label="clinical_marker")


def meta_cases() -> st.SearchStrategy:
    return st.one_of(allowed_metas(), disallowed_metas(), marker_metas())


def clean_metas() -> st.SearchStrategy:
    """恒应通过来源闸门的元数据（把 `declared_public` 钉成 True）。"""
    return allowed_metas().filter(lambda case: case.is_allowed)


# --- 属性断言 ---------------------------------------------------------------


def _assert_gate(mesh_case: MeshCase, meta_case: MetaCase) -> None:
    result = check_load(mesh_case.mesh, meta_case.meta)

    if meta_case.expected_reason is not None:
        # 来源先于几何：不合规数据不应被继续读取与计算
        assert result.is_err, "不合规来源 {0!r} 被接受".format(meta_case.meta.source)
        error = result.error
        assert error.code == ERR_PROVENANCE_REJECTED
        assert error.reason == meta_case.expected_reason
        assert REASON_LABELS[error.reason] in error.message
        return

    if not mesh_case.is_valid:
        assert result.is_err, "含 {0} 缺陷的网格被接受".format(mesh_case.label)
        error = result.error
        assert error.code == ERR_MESH_VALIDATION_FAILED
        assert error.reason and error.reason != "未知原因"
        assert mesh_case.expected_kind in error.kinds
        seeded_reported = mesh_case.seeded_faces & set(error.face_indices)
        assert seeded_reported, "错误未列出任何被注入缺陷的面片：{0} vs {1}".format(
            sorted(mesh_case.seeded_faces), sorted(error.face_indices)
        )
        return

    assert result.is_ok, "合法网格 + 合规来源被拒绝：{0}".format(
        result.error.message if result.is_err else ""
    )
    assert result.value is mesh_case.mesh


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(mesh_case=mesh_cases(), meta_case=meta_cases())
def test_property_01_load_is_accepted_iff_geometry_and_source_are_clean(mesh_case, meta_case):
    """加载被接受 ⟺ 几何合法 ∧ 来源合规；拒绝时错误必须给出原因。"""
    _assert_gate(mesh_case, meta_case)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(mesh_case=defective_meshes(), meta_case=clean_metas())
def test_property_01_geometry_failure_lists_a_seeded_face(mesh_case, meta_case):
    """几何类失败必须列出至少一个确实被注入缺陷的面片索引（Req 1.3）。"""
    _assert_gate(mesh_case, meta_case)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(mesh_case=valid_mesh_cases(), meta_case=meta_cases())
def test_property_01_source_whitelist_decides_valid_geometry(mesh_case, meta_case):
    """几何完全合法时，结论只由来源白名单与临床痕迹决定（Req 19.1、19.2）。"""
    _assert_gate(mesh_case, meta_case)
