"""第 1 层 Preprocessing_Module：网格校验、来源合规闸门、VMTK Centerline 提取与落盘。

加载闸门（Req 1.1–1.3、19.1、19.2）由两块正交的判据组成：几何合法性（`mesh_validate`）
与来源合规性（`provenance`）。`check_load` 把两者串成一个入口——先看来源，再看几何：
不合规的数据不应该被继续读取与计算。两条失败路径分别以错误目录中的
`provenance_rejected` 与 `mesh_validation_failed` 收场。
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Union

from sim.core.result import Err, Result
from sim.preprocess.assets import (
    AssetIOError,
    AssetPaths,
    LoadedAsset,
    WrittenAsset,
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
    ExtractionError,
    PolylineCenterlineExtractor,
    SegmentAnnotation,
    SegmentAnnotationError,
    centerline_from_polyline,
    label_by_start_index,
    parse_vtp_text,
    validate_segments,
)
from sim.preprocess.mesh_io import TriangleMesh, mesh_from_arrays, read_stl, write_stl
from sim.preprocess.mesh_validate import (
    ERR_MESH_VALIDATION_FAILED,
    MeshValidationError,
    MeshValidationIssue,
    MeshValidator,
    check_mesh,
    validate_mesh,
)
from sim.preprocess.provenance import (
    ERR_PROVENANCE_REJECTED,
    ComplianceError,
    ProvenanceGate,
    ProvenanceMeta,
    check_provenance,
)

__all__ = [
    "ERR_MESH_VALIDATION_FAILED",
    "ERR_PROVENANCE_REJECTED",
    "ERR_CENTERLINE_EXTRACTION_FAILED",
    "CENTERLINE_UNAVAILABLE_MESSAGE",
    "SEGMENT_LABELS",
    "TriangleMesh",
    "mesh_from_arrays",
    "read_stl",
    "write_stl",
    "Centerline",
    "CenterlineExtractor",
    "PolylineCenterlineExtractor",
    "ExtractionError",
    "SegmentAnnotation",
    "SegmentAnnotationError",
    "centerline_from_polyline",
    "label_by_start_index",
    "parse_vtp_text",
    "validate_segments",
    "AssetPaths",
    "AssetIOError",
    "WrittenAsset",
    "LoadedAsset",
    "write_model_assets",
    "load_model_assets",
    "build_model_assets",
    "MeshValidationIssue",
    "MeshValidationError",
    "MeshValidator",
    "validate_mesh",
    "check_mesh",
    "ProvenanceMeta",
    "ProvenanceGate",
    "ComplianceError",
    "check_provenance",
    "check_load",
]


def check_load(
    mesh: TriangleMesh,
    meta: Union[ProvenanceMeta, Mapping[str, Any], None],
    validator: Optional[MeshValidator] = None,
    gate: Optional[ProvenanceGate] = None,
    logger: Optional[Any] = None,
) -> Result[TriangleMesh, Union[ComplianceError, MeshValidationError]]:
    """加载闸门：来源合规且几何合法时返回 `Ok(mesh)`，否则返回首个拒绝理由。"""
    declared = meta if isinstance(meta, ProvenanceMeta) else ProvenanceMeta.from_mapping(meta)
    compliance = (gate or ProvenanceGate()).check(declared, logger=logger)
    if compliance.is_err:
        return Err(compliance.error)
    return check_mesh(mesh, validator=validator, logger=logger)
