"""网格校验闸门与 STL 读取（任务 4.1；Req 1.1、1.2、1.3、1.4）。

夹具以正四面体为「合法闭合网格」基线，再逐类注入缺陷，断言缺陷种类与被注入的面片索引
都出现在 `MeshValidationIssue` 里（Req 1.3 要求错误日志附错误面片索引）。
"""

from __future__ import annotations

import json
import struct

import numpy as np

from sim.core import logging_setup
from sim.preprocess import check_load, mesh_validate
from sim.preprocess.mesh_io import TriangleMesh, mesh_from_arrays, read_stl, read_stl_bytes

TETRA_VERTICES = [
    [0.0, 0.0, 0.0],
    [10.0, 0.0, 0.0],
    [0.0, 10.0, 0.0],
    [0.0, 0.0, 10.0],
]
# 四个面的绕向统一朝外，构成闭合流形网格
TETRA_FACES = [[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]]


def tetra() -> TriangleMesh:
    return mesh_from_arrays(TETRA_VERTICES, TETRA_FACES)


def kinds_of(issues) -> set:
    return {issue["kind"] for issue in issues}


def faces_of(issues, kind: str) -> set:
    out = set()
    for issue in issues:
        if issue["kind"] == kind:
            out.update(issue["face_indices"])
    return out


class TestValidMesh:
    def test_closed_tetrahedron_has_no_issues(self):
        assert mesh_validate.validate_mesh(tetra()) == []

    def test_gate_returns_ok_with_the_same_mesh(self):
        result = mesh_validate.check_mesh(tetra())
        assert result.is_ok
        assert result.value.face_count == 4

    def test_two_disjoint_closed_shells_still_pass(self):
        offset = np.asarray([100.0, 0.0, 0.0])
        vertices = TETRA_VERTICES + [(np.asarray(v) + offset).tolist() for v in TETRA_VERTICES]
        faces = TETRA_FACES + [[i + 4 for i in face] for face in TETRA_FACES]
        assert mesh_validate.validate_mesh(mesh_from_arrays(vertices, faces)) == []


class TestDefectDetection:
    def test_open_boundary_reports_the_faces_left_behind(self):
        # 拿掉第 3 个面（顶点 1,2,3）→ 其余 3 个面各留一条裸边
        mesh = mesh_from_arrays(TETRA_VERTICES, TETRA_FACES[:3])
        issues = mesh_validate.validate_mesh(mesh)
        assert "open_boundary" in kinds_of(issues)
        assert faces_of(issues, "open_boundary") == {0, 1, 2}

    def test_non_manifold_edge_reports_all_three_owners(self):
        # 追加一个悬挂面片，令边 (0,1) 被 3 个面共享
        vertices = TETRA_VERTICES + [[5.0, -8.0, 4.0]]
        faces = TETRA_FACES + [[0, 1, 4]]
        issues = mesh_validate.validate_mesh(mesh_from_arrays(vertices, faces))
        assert "non_manifold_edge" in kinds_of(issues)
        assert {0, 1, 4}.issubset(faces_of(issues, "non_manifold_edge"))

    def test_duplicate_face_is_non_manifold(self):
        faces = TETRA_FACES + [TETRA_FACES[0]]
        issues = mesh_validate.validate_mesh(mesh_from_arrays(TETRA_VERTICES, faces))
        assert "non_manifold_edge" in kinds_of(issues)
        assert {0, 4}.issubset(faces_of(issues, "non_manifold_edge"))

    def test_degenerate_face_with_repeated_vertex_index(self):
        faces = TETRA_FACES + [[1, 1, 2]]
        issues = mesh_validate.validate_mesh(mesh_from_arrays(TETRA_VERTICES, faces))
        assert "degenerate_face" in kinds_of(issues)
        assert faces_of(issues, "degenerate_face") == {4}

    def test_degenerate_face_with_zero_area(self):
        # 三个共线顶点 → 面积为 0
        vertices = TETRA_VERTICES + [[1.0, 0.0, 0.0], [2.0, 0.0, 0.0]]
        faces = TETRA_FACES + [[0, 4, 5]]
        issues = mesh_validate.validate_mesh(mesh_from_arrays(vertices, faces))
        assert "degenerate_face" in kinds_of(issues)
        assert 4 in faces_of(issues, "degenerate_face")

    def test_self_intersection_reports_the_crossing_pair(self):
        # 两个互穿的三角片，不共享任何顶点
        vertices = [
            [0.0, 0.0, 0.0],
            [10.0, 0.0, 0.0],
            [0.0, 10.0, 0.0],
            [2.0, 2.0, -5.0],
            [3.0, 2.0, 5.0],
            [2.0, 3.0, 5.0],
        ]
        faces = [[0, 1, 2], [3, 4, 5]]
        issues = mesh_validate.validate_mesh(mesh_from_arrays(vertices, faces))
        assert "self_intersection" in kinds_of(issues)
        assert faces_of(issues, "self_intersection") == {0, 1}

    def test_neighbouring_faces_sharing_an_edge_are_not_self_intersecting(self):
        issues = mesh_validate.validate_mesh(tetra())
        assert "self_intersection" not in kinds_of(issues)


class TestGateFailurePath:
    def test_error_carries_code_reason_and_face_indices(self):
        mesh = mesh_from_arrays(TETRA_VERTICES, TETRA_FACES[:3])
        result = mesh_validate.check_mesh(mesh)
        assert result.is_err
        error = result.error
        assert error.code == "mesh_validation_failed"
        assert error.message.startswith("网格校验失败：")
        assert "开边界" in error.message
        assert error.face_indices == (0, 1, 2)

    def test_open_boundary_can_be_tolerated_by_configuration(self):
        mesh = mesh_from_arrays(TETRA_VERTICES, TETRA_FACES[:3])
        validator = mesh_validate.MeshValidator(reject_open_boundary=False)
        assert validator.check(mesh).is_ok

    def test_rejection_writes_a_structured_log_with_face_indices(self, tmp_log_dir):
        logger = logging_setup.get_logger("sim", str(tmp_log_dir))
        faces = TETRA_FACES + [[1, 1, 2]]
        result = mesh_validate.check_mesh(mesh_from_arrays(TETRA_VERTICES, faces), logger=logger)
        assert result.is_err

        records = [
            json.loads(line)
            for line in open(logger.path_for(), encoding="utf-8").read().splitlines()
        ]
        assert [r["code"] for r in records] == ["mesh_validation_failed"]
        assert records[0]["severity"] == "error"
        assert 4 in records[0]["context"]["face_indices"]
        assert "degenerate_face" in records[0]["context"]["kinds"]


class TestStlIo:
    def test_ascii_and_binary_roundtrip_to_the_same_welded_mesh(self, tmp_path):
        tris = np.asarray(TETRA_VERTICES, dtype=np.float64)[np.asarray(TETRA_FACES)]

        ascii_path = tmp_path / "tetra_ascii.stl"
        ascii_path.write_text(_ascii_stl(tris), encoding="utf-8")
        binary_path = tmp_path / "tetra_bin.stl"
        binary_path.write_bytes(_binary_stl(tris))

        from_ascii = read_stl(str(ascii_path))
        from_binary = read_stl(str(binary_path))
        assert from_ascii.is_ok and from_binary.is_ok
        # STL 不共享顶点，焊接后必须回到 4 顶点 / 4 面的闭合拓扑
        for mesh in (from_ascii.value, from_binary.value):
            assert (mesh.vertex_count, mesh.face_count) == (4, 4)
            assert mesh_validate.validate_mesh(mesh) == []

    def test_unparseable_file_fails_with_mesh_validation_failed(self):
        result = read_stl_bytes(b"not an stl at all")
        assert result.is_err
        assert result.error.code == "mesh_validation_failed"
        assert "STL 文件无法解析" in result.error.message

    def test_missing_file_is_reported_as_result_not_exception(self, tmp_path):
        result = mesh_validate.validate_stl_file(str(tmp_path / "nope.stl"))
        assert result.is_err
        assert result.error.code == "mesh_validation_failed"


class TestCombinedLoadGate:
    def test_valid_mesh_from_allowed_source_is_accepted(self):
        result = check_load(tetra(), {"source": "CADA", "license": "public-dataset"})
        assert result.is_ok

    def test_geometry_defect_is_rejected_even_for_allowed_source(self):
        mesh = mesh_from_arrays(TETRA_VERTICES, TETRA_FACES[:3])
        result = check_load(mesh, {"source": "IXI"})
        assert result.is_err
        assert result.error.code == "mesh_validation_failed"
        assert result.error.face_indices

    def test_provenance_is_checked_before_geometry(self):
        mesh = mesh_from_arrays(TETRA_VERTICES, TETRA_FACES[:3])
        result = check_load(mesh, {"source": "unknown-source"})
        assert result.is_err
        assert result.error.code == "provenance_rejected"


def _ascii_stl(tris: np.ndarray) -> str:
    lines = ["solid tetra"]
    for tri in tris:
        lines.append("  facet normal 0 0 0")
        lines.append("    outer loop")
        for vertex in tri:
            lines.append("      vertex {0!r} {1!r} {2!r}".format(*[float(c) for c in vertex]))
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append("endsolid tetra")
    return "\n".join(lines) + "\n"


def _binary_stl(tris: np.ndarray) -> bytes:
    out = [b"\0" * 80, struct.pack("<I", len(tris))]
    for tri in tris:
        values = [0.0, 0.0, 0.0] + [float(c) for vertex in tri for c in vertex]
        out.append(struct.pack("<12f", *values))
        out.append(struct.pack("<H", 0))
    return b"".join(out)
