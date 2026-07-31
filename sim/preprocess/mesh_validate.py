"""网格校验闸门（Req 1.2、1.3；design.md「第 1 层：Preprocessing_Module」）。

四类缺陷对应 `MeshValidationIssue.kind` 的四个取值，判据全部用 numpy 实现，不依赖
trimesh / VTK，使闸门在只装了 numpy 的环境中可运行：

| kind | 判据 |
|---|---|
| `degenerate_face` | 面片有重复顶点索引、面积 ≤ 容差，或坐标含非有限数值 |
| `non_manifold_edge` | 存在被 ≥3 个面共享的边（含完全重复的面片） |
| `open_boundary` | 存在只被 1 个面共享的边（网格不闭合） |
| `self_intersection` | 存在不共享顶点、却真实相交的面片对（三角-三角相交测试） |

设计取舍：

- 拓扑判据在**焊接后的**索引上计算（见 `mesh_io.weld_vertices`）。
- 自相交用「扫掠轴 + AABB 预筛 + 精确三角相交」两级流程；只共享顶点或边的相邻面片按
  定义不算自相交，故按索引排除。仅接触（区间重合长度 ≤ 容差）也不算，避免把公差级别的
  贴合面误报成缺陷。
- 开边界默认视为拒绝理由（Req 1.2 要求「网格是流形」，闭合血管腔不应有裸边），需要放宽
  时把 `reject_open_boundary=False` 传给 `MeshValidator`。

可预期失败一律以 `Result` 返回（Error Handling 原则 2），`Err` 携带错误目录中的
`mesh_validation_failed` 与中文提示「网格校验失败：<原因>，问题面片 <索引>」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from sim.core.result import Err, Ok, Result
from sim.core.units import GEOMETRIC_TOLERANCE_MM
from sim.preprocess.mesh_io import (
    ERR_MESH_VALIDATION_FAILED,
    MeshIOError,
    TriangleMesh,
    read_stl,
)

try:  # Python 3.8+ 标准库；3.7 回退到 dict 别名以便模块仍可导入
    from typing import TypedDict
except ImportError:  # pragma: no cover
    TypedDict = dict  # type: ignore[assignment,misc]

__all__ = [
    "ERR_MESH_VALIDATION_FAILED",
    "ISSUE_KINDS",
    "KIND_LABELS",
    "DEFAULT_AREA_TOL_MM2",
    "MAX_REPORTED_FACE_INDICES",
    "MeshValidationIssue",
    "MeshValidationError",
    "MeshValidator",
    "validate_mesh",
    "check_mesh",
    "validate_stl_file",
]

#: `MeshValidationIssue.kind` 的取值域（design.md 的 Literal 枚举）。
ISSUE_KINDS = ("non_manifold_edge", "self_intersection", "open_boundary", "degenerate_face")

#: 中文原因标签，用于拼装用户可见提示。
KIND_LABELS = {
    "non_manifold_edge": "非流形边",
    "self_intersection": "自相交面片",
    "open_boundary": "开边界",
    "degenerate_face": "退化面",
}

#: 退化面的面积阈值（mm²）：约等于边长 1e-4 mm 的三角形，远小于血管网格的有效面片尺度。
DEFAULT_AREA_TOL_MM2 = 1.0e-8

#: 中文提示里最多列出的面片索引个数（完整列表在 `issues` 与结构化日志中）。
MAX_REPORTED_FACE_INDICES = 8


class MeshValidationIssue(TypedDict):
    """单条网格缺陷记录（design.md 的 TypedDict 定义）。"""

    kind: str
    face_indices: List[int]
    detail: str


@dataclass(frozen=True)
class MeshValidationError(object):
    """网格校验失败的错误对象；`code` 固定为错误目录中的 `mesh_validation_failed`。"""

    issues: Tuple[MeshValidationIssue, ...] = ()
    code: str = ERR_MESH_VALIDATION_FAILED

    def __post_init__(self) -> None:
        object.__setattr__(self, "issues", tuple(self.issues))

    @property
    def kinds(self) -> Tuple[str, ...]:
        """按 `ISSUE_KINDS` 顺序去重后的缺陷种类。"""
        present = set(issue["kind"] for issue in self.issues)
        return tuple(kind for kind in ISSUE_KINDS if kind in present)

    @property
    def face_indices(self) -> Tuple[int, ...]:
        """所有缺陷涉及的面片索引（升序去重），Req 1.3 要求随日志一并输出。"""
        out = set()  # type: set
        for issue in self.issues:
            out.update(int(i) for i in issue["face_indices"])
        return tuple(sorted(out))

    @property
    def reason(self) -> str:
        return "、".join(KIND_LABELS.get(kind, kind) for kind in self.kinds) or "未知原因"

    @property
    def message(self) -> str:
        """中文用户可见提示（design.md「错误目录」）。"""
        indices = self.face_indices
        shown = ", ".join(str(i) for i in indices[:MAX_REPORTED_FACE_INDICES])
        if len(indices) > MAX_REPORTED_FACE_INDICES:
            shown += " 等 {0} 个".format(len(indices))
        if not indices:
            shown = "无"
        return "网格校验失败：{0}，问题面片 {1}".format(self.reason, shown)

    def as_context(self) -> Dict[str, Any]:
        return {
            "kinds": list(self.kinds),
            "face_indices": list(self.face_indices),
            "issues": [dict(issue) for issue in self.issues],
        }

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}".format(self.code, self.message)


class MeshValidator(object):
    """四类缺陷检测器（design.md `MeshValidator`）。

    参数：

    - `area_tol_mm2`：退化面的面积阈值（mm²）。
    - `tol_mm`：自相交判定的几何容差（mm），默认取 `units.GEOMETRIC_TOLERANCE_MM`。
    - `check_self_intersection`：关掉可跳过 O(候选对) 的精确相交测试（大网格调试用）。
    - `reject_open_boundary`：开边界是否构成拒绝理由（默认是）。
    - `max_issues_per_kind`：每类缺陷最多记录多少条，避免病态网格产生百万级日志。
    """

    def __init__(
        self,
        area_tol_mm2: float = DEFAULT_AREA_TOL_MM2,
        tol_mm: float = GEOMETRIC_TOLERANCE_MM,
        check_self_intersection: bool = True,
        reject_open_boundary: bool = True,
        max_issues_per_kind: int = 64,
    ) -> None:
        if area_tol_mm2 < 0.0:
            raise ValueError("area_tol_mm2 必须非负")
        if tol_mm < 0.0:
            raise ValueError("tol_mm 必须非负")
        if max_issues_per_kind <= 0:
            raise ValueError("max_issues_per_kind 必须为正")
        self.area_tol_mm2 = float(area_tol_mm2)
        self.tol_mm = float(tol_mm)
        self.check_self_intersection = bool(check_self_intersection)
        self.reject_open_boundary = bool(reject_open_boundary)
        self.max_issues_per_kind = int(max_issues_per_kind)

    # --- 公共接口 -----------------------------------------------------------

    def validate(self, mesh: TriangleMesh) -> List[MeshValidationIssue]:
        """返回全部缺陷；空列表表示网格通过校验。"""
        repeated, non_finite, tiny = self._degenerate_masks(mesh)
        issues = self._degenerate_issues(repeated, non_finite, tiny)
        # 重复索引的面片会产生自环边，必须从拓扑统计中剔除；零面积面片索引仍然合法，
        # 保留在边统计里以免凭空造出开边界。
        topo_invalid = set(int(i) for i in np.flatnonzero(repeated))
        issues.extend(self._edge_issues(mesh, skip_faces=topo_invalid))
        if self.check_self_intersection:
            skip = topo_invalid | set(int(i) for i in np.flatnonzero(non_finite | tiny))
            issues.extend(self._self_intersections(mesh, skip_faces=skip))
        return _sorted_issues(issues)

    def check(
        self, mesh: TriangleMesh, logger: Optional[Any] = None
    ) -> Result[TriangleMesh, MeshValidationError]:
        """闸门形态：通过返回 `Ok(mesh)`，否则 `Err(MeshValidationError)`。

        传入 `logger`（`sim.core.logging_setup.JsonlLogger`）时，拒绝路径会写一条带
        `face_indices` 的结构化错误日志（Req 1.3）。
        """
        issues = self.validate(mesh)
        fatal = [
            issue
            for issue in issues
            if issue["kind"] != "open_boundary" or self.reject_open_boundary
        ]
        if not fatal:
            return Ok(mesh)
        error = MeshValidationError(issues=tuple(fatal))
        if logger is not None:
            logger.error(error.code, message=error.message, **error.as_context())
        return Err(error)

    # --- 判据实现 -----------------------------------------------------------

    def _degenerate_masks(
        self, mesh: TriangleMesh
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """返回（重复索引、非有限坐标、面积过小）三个面片布尔掩码。"""
        faces = mesh.faces
        empty = np.zeros((mesh.face_count,), dtype=bool)
        if not len(faces):
            return empty, empty, empty
        repeated = (
            (faces[:, 0] == faces[:, 1])
            | (faces[:, 1] == faces[:, 2])
            | (faces[:, 0] == faces[:, 2])
        )
        tris = mesh.triangles
        non_finite = ~np.isfinite(tris).all(axis=(1, 2))
        areas = mesh.face_areas()
        with np.errstate(invalid="ignore"):
            tiny = (~repeated) & (~non_finite) & (areas <= self.area_tol_mm2)
        return repeated, non_finite, tiny

    def _degenerate_issues(
        self, repeated: np.ndarray, non_finite: np.ndarray, tiny: np.ndarray
    ) -> List[MeshValidationIssue]:
        issues = []  # type: List[MeshValidationIssue]
        for indices, detail in (
            (np.flatnonzero(repeated), "面片存在重复顶点索引"),
            (np.flatnonzero(non_finite), "面片坐标包含非有限数值"),
            (np.flatnonzero(tiny), "面片面积不超过容差 {0:g} mm²".format(self.area_tol_mm2)),
        ):
            for face_index in indices[: self.max_issues_per_kind]:
                issues.append(
                    MeshValidationIssue(
                        kind="degenerate_face",
                        face_indices=[int(face_index)],
                        detail=detail,
                    )
                )
        return issues

    def _edge_issues(
        self, mesh: TriangleMesh, skip_faces: Optional[set] = None
    ) -> List[MeshValidationIssue]:
        """边共享面数 != 2 → 非流形边（≥3）或开边界（==1）。"""
        skip = skip_faces or set()
        keep = np.asarray(
            [i for i in range(mesh.face_count) if i not in skip], dtype=np.int64
        )
        if not len(keep):
            return []
        faces = mesh.faces[keep]
        edges = np.concatenate(
            [faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]], axis=0
        )
        edges = np.sort(edges, axis=1)
        owners = np.concatenate([keep, keep, keep])
        _, inverse, counts = np.unique(edges, axis=0, return_inverse=True, return_counts=True)
        inverse = np.asarray(inverse).reshape(-1)
        order = np.argsort(inverse, kind="stable")
        sorted_inverse = inverse[order]
        starts = np.searchsorted(sorted_inverse, np.arange(len(counts)), side="left")

        non_manifold = []  # type: List[MeshValidationIssue]
        open_boundary = []  # type: List[MeshValidationIssue]
        for edge_id in np.flatnonzero(counts != 2):
            count = int(counts[edge_id])
            members = owners[order[starts[edge_id] : starts[edge_id] + count]]
            face_indices = sorted(set(int(i) for i in members))
            if count == 1:
                open_boundary.append(
                    MeshValidationIssue(
                        kind="open_boundary",
                        face_indices=face_indices,
                        detail="存在只被 1 个面共享的边（网格不闭合）",
                    )
                )
            else:
                non_manifold.append(
                    MeshValidationIssue(
                        kind="non_manifold_edge",
                        face_indices=face_indices,
                        detail="存在被 {0} 个面共享的边".format(count),
                    )
                )
        return non_manifold[: self.max_issues_per_kind] + open_boundary[: self.max_issues_per_kind]

    def _self_intersections(
        self, mesh: TriangleMesh, skip_faces: Optional[set] = None
    ) -> List[MeshValidationIssue]:
        skip = skip_faces or set()
        tris = mesh.triangles
        if len(tris) < 2:
            return []
        issues = []  # type: List[MeshValidationIssue]
        seen = set()  # type: set
        for i, j in _candidate_pairs(tris):
            if i in skip or j in skip:
                continue
            if _shares_vertex(mesh.faces[i], mesh.faces[j]):
                continue
            if not np.isfinite(tris[i]).all() or not np.isfinite(tris[j]).all():
                continue
            if _tri_tri_intersect(tris[i], tris[j], self.tol_mm):
                key = (int(i), int(j))
                if key in seen:
                    continue
                seen.add(key)
                issues.append(
                    MeshValidationIssue(
                        kind="self_intersection",
                        face_indices=[int(i), int(j)],
                        detail="面片 {0} 与 {1} 相交".format(i, j),
                    )
                )
                if len(issues) >= self.max_issues_per_kind:
                    break
        return issues


# --- 模块级便捷函数 ---------------------------------------------------------

def validate_mesh(
    mesh: TriangleMesh, validator: Optional[MeshValidator] = None
) -> List[MeshValidationIssue]:
    """用默认配置校验网格，返回缺陷列表。"""
    return (validator or MeshValidator()).validate(mesh)


def check_mesh(
    mesh: TriangleMesh,
    validator: Optional[MeshValidator] = None,
    logger: Optional[Any] = None,
) -> Result[TriangleMesh, MeshValidationError]:
    """闸门形态的便捷入口。"""
    return (validator or MeshValidator()).check(mesh, logger=logger)


def validate_stl_file(
    path: str,
    validator: Optional[MeshValidator] = None,
    logger: Optional[Any] = None,
) -> Result[TriangleMesh, Any]:
    """读 STL（Req 1.1）并过一遍校验闸门；两类失败都以 `mesh_validation_failed` 收场。"""
    read = read_stl(path)
    if read.is_err:
        error = read.error  # type: MeshIOError
        if logger is not None:
            logger.error(error.code, message=error.message, path=path, **error.as_context())
        return Err(error)
    return check_mesh(read.value, validator=validator, logger=logger)


# --- 几何内核 ---------------------------------------------------------------

def _sorted_issues(issues: Sequence[MeshValidationIssue]) -> List[MeshValidationIssue]:
    """按 kind 的枚举顺序、再按面片索引排序，保证输出可复现。"""
    rank = dict((kind, i) for i, kind in enumerate(ISSUE_KINDS))
    return sorted(
        issues, key=lambda issue: (rank.get(issue["kind"], len(ISSUE_KINDS)), issue["face_indices"])
    )


def _shares_vertex(face_a: np.ndarray, face_b: np.ndarray) -> bool:
    """相邻面片（共享顶点或边）按定义不算自相交。"""
    return bool(set(int(v) for v in face_a) & set(int(v) for v in face_b))


def _candidate_pairs(tris: np.ndarray):
    """AABB 扫掠预筛：沿包围盒最长轴排序后只比较区间重叠的面片对。"""
    lo = tris.min(axis=1)
    hi = tris.max(axis=1)
    extent = hi.max(axis=0) - lo.min(axis=0)
    axis = int(np.argmax(extent))
    order = np.argsort(lo[:, axis], kind="stable")
    count = len(order)
    for a in range(count):
        i = int(order[a])
        for b in range(a + 1, count):
            j = int(order[b])
            if lo[j, axis] > hi[i, axis]:
                break
            if np.any(lo[j] > hi[i]) or np.any(lo[i] > hi[j]):
                continue
            yield (i, j) if i < j else (j, i)


def _tri_tri_intersect(a: np.ndarray, b: np.ndarray, tol: float) -> bool:
    """三角-三角相交测试（Möller 区间重叠法 + 共面 2D 退化分支）。"""
    normal_a = np.cross(a[1] - a[0], a[2] - a[0])
    normal_b = np.cross(b[1] - b[0], b[2] - b[0])
    len_a = float(np.linalg.norm(normal_a))
    len_b = float(np.linalg.norm(normal_b))
    if len_a <= 0.0 or len_b <= 0.0:
        return False  # 退化面由 degenerate_face 判据单独报告
    unit_a = normal_a / len_a
    unit_b = normal_b / len_b

    dist_a = (a - b[0]) @ unit_b  # a 的三个顶点到 b 所在平面的有符号距离（mm）
    dist_b = (b - a[0]) @ unit_a
    if np.all(dist_a > tol) or np.all(dist_a < -tol):
        return False
    if np.all(dist_b > tol) or np.all(dist_b < -tol):
        return False

    if np.all(np.abs(dist_a) <= tol) and np.all(np.abs(dist_b) <= tol):
        return _coplanar_overlap(a, b, unit_a, tol)

    direction = np.cross(unit_a, unit_b)
    norm = float(np.linalg.norm(direction))
    if norm <= 1.0e-12:
        return False  # 平行但不共面
    direction = direction / norm
    span_a = _plane_crossing_span(a, dist_a, direction, tol)
    span_b = _plane_crossing_span(b, dist_b, direction, tol)
    if span_a is None or span_b is None:
        return False
    overlap = min(span_a[1], span_b[1]) - max(span_a[0], span_b[0])
    return bool(overlap > tol)


def _plane_crossing_span(
    tri: np.ndarray, dist: np.ndarray, direction: np.ndarray, tol: float
) -> Optional[Tuple[float, float]]:
    """三角片与另一平面的交线段在 `direction` 上的投影区间。"""
    values = []  # type: List[float]
    for i in range(3):
        j = (i + 1) % 3
        di = float(dist[i])
        dj = float(dist[j])
        if abs(di) <= tol:
            values.append(float(tri[i] @ direction))
        if (di > tol and dj < -tol) or (di < -tol and dj > tol):
            weight = di / (di - dj)
            point = tri[i] + (tri[j] - tri[i]) * weight
            values.append(float(point @ direction))
    if len(values) < 2:
        return None
    return (min(values), max(values))


def _coplanar_overlap(a: np.ndarray, b: np.ndarray, normal: np.ndarray, tol: float) -> bool:
    """共面情形：投影到主平面后判断真实重叠（仅共边接触不算）。"""
    drop = int(np.argmax(np.abs(normal)))
    keep = [i for i in range(3) if i != drop]
    p = a[:, keep]
    q = b[:, keep]
    eps = max(tol * tol, 1.0e-18)
    for i in range(3):
        for j in range(3):
            if _segments_cross(p[i], p[(i + 1) % 3], q[j], q[(j + 1) % 3], eps):
                return True
    for point in p:
        if _point_strictly_inside(point, q, eps):
            return True
    for point in q:
        if _point_strictly_inside(point, p, eps):
            return True
    return False


def _cross2(o: np.ndarray, u: np.ndarray, v: np.ndarray) -> float:
    return float((u[0] - o[0]) * (v[1] - o[1]) - (u[1] - o[1]) * (v[0] - o[0]))


def _segments_cross(
    p1: np.ndarray, p2: np.ndarray, q1: np.ndarray, q2: np.ndarray, eps: float
) -> bool:
    """2D 线段真交叉（严格异侧，端点接触不算）。"""
    d1 = _cross2(p1, p2, q1)
    d2 = _cross2(p1, p2, q2)
    d3 = _cross2(q1, q2, p1)
    d4 = _cross2(q1, q2, p2)
    if min(abs(d1), abs(d2), abs(d3), abs(d4)) <= eps:
        return False
    return (d1 > 0.0) != (d2 > 0.0) and (d3 > 0.0) != (d4 > 0.0)


def _point_strictly_inside(point: np.ndarray, tri: np.ndarray, eps: float) -> bool:
    signs = [_cross2(tri[i], tri[(i + 1) % 3], point) for i in range(3)]
    if min(abs(s) for s in signs) <= eps:
        return False
    return all(s > 0.0 for s in signs) or all(s < 0.0 for s in signs)
