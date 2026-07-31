"""血管资产落盘与回读（Req 1.5、2.3、2.4；design.md「血管资产」）。

一个 `model_id` 目录 = 四个独立文件，互不耦合：

```
data/models/<model_id>/
├─ mesh.stl          # 三角网格（ASCII STL，往返无损）
├─ centerline.json   # {"points_mm": [...], "radii_mm": [...], "arc_length_mm": [...]}
├─ segments.json     # {"model_id", "centerline_available", "segments": [...]}
└─ provenance.json   # {"source", "license", "declared_public", "notes", ...}
```

为什么中心线拆成两个文件：`segments.json` 是**是否存在中心线**这一事实的权威声明
（`centerline_available`），而 `centerline.json` 只在存在时出现。提取失败时（Req 2.3）
网格与来源照常落盘、`segments.json` 写 `centerline_available: false`、`centerline.json`
不写（若目录里残留旧文件则删掉，避免「声明不可用但文件还在」的矛盾状态）。回读侧的
`sim.assessment.metrics.Centerline.from_mapping` 正是按这个口径把缺失识别为
`path_length_ratio` 返回空值。

落盘前会再过一遍命名段校验（`centerline.validate_segments`）：写进磁盘的资产必须满足
「标签属于 7 值枚举的子集、父子关系构成无环森林」这一不变量（Req 2.2）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Union

from sim.core.result import Err, Ok, Result
from sim.preprocess.centerline import (
    CENTERLINE_UNAVAILABLE_MESSAGE,
    ERR_CENTERLINE_EXTRACTION_FAILED,
    Centerline,
    CenterlineExtractor,
    ExtractionError,
    SegmentAnnotationError,
    label_by_start_index,
    validate_segments,
)
from sim.preprocess.mesh_io import MeshIOError, TriangleMesh, read_stl, write_stl
from sim.preprocess.mesh_validate import MeshValidationError, MeshValidator
from sim.preprocess.provenance import ComplianceError, ProvenanceGate, ProvenanceMeta

__all__ = [
    "ERR_ASSET_IO_FAILED",
    "MESH_FILENAME",
    "CENTERLINE_FILENAME",
    "SEGMENTS_FILENAME",
    "PROVENANCE_FILENAME",
    "ASSET_FILENAMES",
    "AssetIOError",
    "AssetPaths",
    "WrittenAsset",
    "LoadedAsset",
    "asset_paths",
    "write_model_assets",
    "load_model_assets",
    "build_model_assets",
]

MESH_FILENAME = "mesh.stl"
CENTERLINE_FILENAME = "centerline.json"
SEGMENTS_FILENAME = "segments.json"
PROVENANCE_FILENAME = "provenance.json"

#: 一份完整资产的文件清单（`centerline.json` 在降级情形下缺席）。
ASSET_FILENAMES = (MESH_FILENAME, CENTERLINE_FILENAME, SEGMENTS_FILENAME, PROVENANCE_FILENAME)

#: 资产读写的 IO / 结构失败。仅出现在离线预处理阶段（磁盘不可写、JSON 损坏），
#: 运行时不可见，故不进入 design.md 的运行时错误目录。
ERR_ASSET_IO_FAILED = "asset_io_failed"


@dataclass(frozen=True)
class AssetIOError(object):
    """资产读写失败（目录不可写、文件缺失、JSON 非法）。"""

    reason: str
    detail: str = ""
    path: str = ""
    code: str = ERR_ASSET_IO_FAILED

    @property
    def message(self) -> str:
        return "血管资产读写失败：{0}".format(self.detail or self.reason)

    def as_context(self) -> Dict[str, Any]:
        return {"reason": self.reason, "detail": self.detail, "path": self.path}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}".format(self.code, self.message)


@dataclass(frozen=True)
class AssetPaths(object):
    """一份资产的四个文件路径；`centerline` 在中心线不可用时为 None。"""

    model_dir: str
    mesh: str
    segments: str
    provenance: str
    centerline: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "model_dir": self.model_dir,
            "mesh": self.mesh,
            "segments": self.segments,
            "provenance": self.provenance,
            "centerline": self.centerline,
        }


@dataclass(frozen=True)
class WrittenAsset(object):
    """落盘结果。`centerline_available` 为假时携带错误目录中的码与中文提示（Req 2.3）。"""

    model_id: str
    paths: AssetPaths
    centerline_available: bool
    error_code: Optional[str] = None
    message: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "model_id": self.model_id,
            "paths": self.paths.as_dict(),
            "centerline_available": self.centerline_available,
            "error_code": self.error_code,
            "message": self.message,
        }


@dataclass(frozen=True)
class LoadedAsset(object):
    """回读结果：网格 + 中心线（含命名段）+ 来源元数据（Req 2.4）。"""

    model_id: Optional[str]
    mesh: TriangleMesh
    centerline: Centerline
    provenance: ProvenanceMeta
    paths: AssetPaths

    @property
    def centerline_available(self) -> bool:
        return bool(self.centerline.available)


def asset_paths(model_dir: str, centerline_available: bool = True) -> AssetPaths:
    """给定模型目录，返回四个文件的路径。"""
    directory = os.path.abspath(str(model_dir))
    return AssetPaths(
        model_dir=directory,
        mesh=os.path.join(directory, MESH_FILENAME),
        segments=os.path.join(directory, SEGMENTS_FILENAME),
        provenance=os.path.join(directory, PROVENANCE_FILENAME),
        centerline=os.path.join(directory, CENTERLINE_FILENAME) if centerline_available else None,
    )


# --- 写出 -------------------------------------------------------------------

def write_model_assets(
    model_dir: str,
    model_id: str,
    mesh: TriangleMesh,
    centerline: Optional[Centerline] = None,
    provenance: Union[ProvenanceMeta, Mapping[str, Any], None] = None,
    extraction_error: Optional[ExtractionError] = None,
    binary_stl: bool = False,
    logger: Optional[Any] = None,
) -> Result[WrittenAsset, Union[AssetIOError, MeshIOError, SegmentAnnotationError]]:
    """把网格、中心线、命名段与来源写进 `model_dir`（Req 1.5、2.4）。

    `centerline` 为 None / `available=False` / 空采样点，或给出了 `extraction_error`
    时走降级路径：网格与来源照常写，`segments.json` 标记 `centerline_available: false`，
    结果携带 `centerline_extraction_failed` 与中文提示（Req 2.3）。这条路径**不返回
    `Err`**——模型仍然可加载，只是缺少中心线。
    """
    declared = (
        provenance
        if isinstance(provenance, ProvenanceMeta)
        else ProvenanceMeta.from_mapping(provenance)
    )
    available = (
        centerline is not None
        and centerline.available
        and centerline.sample_count > 0
        and extraction_error is None
    )
    source = centerline if centerline is not None else Centerline.unavailable(model_id)
    checked = validate_segments(
        source.segments, sample_count=source.sample_count if available else None
    )
    if checked.is_err:
        return Err(checked.error)

    paths = asset_paths(model_dir, centerline_available=available)
    try:
        os.makedirs(paths.model_dir, exist_ok=True)
    except OSError as exc:
        return Err(
            AssetIOError(
                reason="dir_uncreatable",
                detail="无法创建目录 {0}：{1}".format(paths.model_dir, exc),
                path=paths.model_dir,
            )
        )

    written = write_stl(paths.mesh, mesh, binary=binary_stl, name=str(model_id))
    if written.is_err:
        return Err(written.error)

    if available:
        failure = _write_json(paths.centerline, source.as_centerline_dict())
        if failure is not None:
            return Err(failure)
    else:
        stale = os.path.join(paths.model_dir, CENTERLINE_FILENAME)
        if os.path.isfile(stale):
            try:
                os.remove(stale)  # 避免「声明不可用但文件仍在」的矛盾状态
            except OSError:
                pass

    segments_doc = source.as_segments_dict(model_id=model_id)
    segments_doc["centerline_available"] = bool(available)
    failure = _write_json(paths.segments, segments_doc)
    if failure is not None:
        return Err(failure)

    failure = _write_json(paths.provenance, declared.as_dict())
    if failure is not None:
        return Err(failure)

    if available:
        return Ok(
            WrittenAsset(
                model_id=str(model_id), paths=paths, centerline_available=True
            )
        )
    message = extraction_error.message if extraction_error is not None else CENTERLINE_UNAVAILABLE_MESSAGE
    if logger is not None:
        context = extraction_error.as_context() if extraction_error is not None else {}
        logger.warning(
            ERR_CENTERLINE_EXTRACTION_FAILED,
            message=message,
            model_id=str(model_id),
            model_dir=paths.model_dir,
            **context
        )
    return Ok(
        WrittenAsset(
            model_id=str(model_id),
            paths=paths,
            centerline_available=False,
            error_code=ERR_CENTERLINE_EXTRACTION_FAILED,
            message=message,
        )
    )


# --- 回读 -------------------------------------------------------------------

def load_model_assets(
    model_dir: str,
) -> Result[LoadedAsset, Union[AssetIOError, MeshIOError]]:
    """从 `model_dir` 回读一份资产（Req 1.5、2.4）。

    `centerline.json` 缺失或 `segments.json` 声明 `centerline_available: false` 时，
    网格与命名段照常返回，中心线为 `available=False` 的降级对象（Req 2.3）。
    """
    paths = asset_paths(model_dir, centerline_available=True)
    mesh_read = read_stl(paths.mesh)
    if mesh_read.is_err:
        return Err(mesh_read.error)

    segments_doc = _read_json(paths.segments, required=True)
    if isinstance(segments_doc, AssetIOError):
        return Err(segments_doc)
    provenance_doc = _read_json(paths.provenance, required=True)
    if isinstance(provenance_doc, AssetIOError):
        return Err(provenance_doc)

    declared_available = bool((segments_doc or {}).get("centerline_available", True))
    centerline_doc = None  # type: Optional[Any]
    if declared_available:
        centerline_doc = _read_json(paths.centerline, required=False)
        if isinstance(centerline_doc, AssetIOError):
            return Err(centerline_doc)

    try:
        centerline = Centerline.from_mapping(centerline_doc, segments_doc)
    except ValueError as exc:
        return Err(
            AssetIOError(
                reason="centerline_invalid",
                detail="中心线文件内容非法：{0}".format(exc),
                path=paths.centerline or "",
            )
        )
    resolved = asset_paths(model_dir, centerline_available=centerline.available)
    return Ok(
        LoadedAsset(
            model_id=(segments_doc or {}).get("model_id"),
            mesh=mesh_read.value,
            centerline=centerline,
            provenance=ProvenanceMeta.from_mapping(provenance_doc),
            paths=resolved,
        )
    )


# --- 端到端：提取 + 落盘 ----------------------------------------------------

def build_model_assets(
    mesh_path: str,
    model_dir: str,
    model_id: str,
    provenance: Union[ProvenanceMeta, Mapping[str, Any], None] = None,
    extractor: Optional[Any] = None,
    label_map: Optional[Mapping[int, str]] = None,
    extra_segments: Optional[Any] = None,
    validator: Optional[MeshValidator] = None,
    gate: Optional[ProvenanceGate] = None,
    binary_stl: bool = False,
    logger: Optional[Any] = None,
) -> Result[
    WrittenAsset,
    Union[AssetIOError, MeshIOError, MeshValidationError, ComplianceError, SegmentAnnotationError],
]:
    """串联「读 STL → 来源与几何闸门 → 中心线提取 → 命名段 → 落盘」（design.md 第 1 层）。

    中心线提取失败不构成 `Err`：网格与来源照常落盘，返回值携带
    `centerline_extraction_failed` 与中文提示（Req 2.3）。`Err` 只用于真正拒绝加载的
    情形（来源不合规、网格非法、磁盘不可写、命名段非法）。
    """
    from sim.preprocess import check_load  # 局部导入：避免包初始化时的循环引用

    mesh_read = read_stl(mesh_path)
    if mesh_read.is_err:
        if logger is not None:
            error = mesh_read.error
            logger.error(error.code, message=error.message, path=mesh_path, **error.as_context())
        return Err(mesh_read.error)
    gated = check_load(mesh_read.value, provenance, validator=validator, gate=gate, logger=logger)
    if gated.is_err:
        return Err(gated.error)
    mesh = gated.value

    extracted = (extractor or CenterlineExtractor()).extract(mesh_path, logger=logger)
    if extracted.is_err:
        return write_model_assets(
            model_dir,
            model_id,
            mesh,
            centerline=None,
            provenance=provenance,
            extraction_error=extracted.error,
            binary_stl=binary_stl,
            logger=logger,
        )

    centerline = extracted.value.with_model_id(model_id)
    if label_map:
        labelled = label_by_start_index(centerline, label_map)
        if labelled.is_err:
            return Err(labelled.error)
        centerline = labelled.value
    elif extra_segments is not None:
        annotated = centerline.with_segments(extra_segments)
        if annotated.is_err:
            return Err(annotated.error)
        centerline = annotated.value

    return write_model_assets(
        model_dir,
        model_id,
        mesh,
        centerline=centerline,
        provenance=provenance,
        binary_stl=binary_stl,
        logger=logger,
    )


# --- JSON 读写 --------------------------------------------------------------

def _write_json(path: Optional[str], payload: Mapping[str, Any]) -> Optional[AssetIOError]:
    if path is None:  # pragma: no cover - 调用方保证
        return AssetIOError(reason="path_missing", detail="缺少写出路径")
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
    except OSError as exc:
        return AssetIOError(
            reason="file_unwritable",
            detail="无法写入 {0}：{1}".format(path, exc),
            path=path,
        )
    except (TypeError, ValueError) as exc:
        return AssetIOError(
            reason="not_serializable",
            detail="内容无法序列化为 JSON：{0}".format(exc),
            path=path,
        )
    return None


def _read_json(path: Optional[str], required: bool) -> Any:
    """读 JSON；`required=False` 且文件不存在时返回 None，其余失败返回 `AssetIOError`。"""
    if path is None:
        return None
    if not os.path.isfile(path):
        if required:
            return AssetIOError(
                reason="missing_file", detail="缺少文件 {0}".format(path), path=path
            )
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except OSError as exc:
        return AssetIOError(
            reason="file_unreadable", detail="无法读取 {0}：{1}".format(path, exc), path=path
        )
    except ValueError as exc:
        return AssetIOError(
            reason="json_invalid", detail="{0} 不是合法 JSON：{1}".format(path, exc), path=path
        )
