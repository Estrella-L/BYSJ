"""三角网格容器与最小 STL 读取器（Req 1.1、1.4）。

为什么自己写读取器：预处理层的重依赖（trimesh / VTK / VMTK）是可选安装项，而网格校验
与来源闸门必须在只有 numpy 的环境里可导入、可测试（Req 17.4 的 CI 可运行性）。本模块
只依赖标准库 + numpy，负责两件事：

1. `TriangleMesh`：坐标以 mm 表示（`sim/core/units.py` 的 mm–N–s 一致单位制），面片是
   顶点索引三元组。
2. `read_stl`：二进制与 ASCII STL 解析。STL 不共享顶点（每个三角片独立写三个顶点），
   因此解析后必须按坐标**焊接**重复顶点，否则任何 STL 在拓扑上都会呈现为「每条边只属于
   一个面」的假开边界，非流形判据便失去意义。

错误码复用错误目录中的 `mesh_validation_failed`：从加载闸门的视角看，「STL 无法解析」与
「网格不合法」都表现为拒绝加载该模型，不引入目录外的新错误码。
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from typing import Any, Dict, Sequence, Tuple

import numpy as np

from sim.core.result import Err, Ok, Result

__all__ = [
    "ERR_MESH_VALIDATION_FAILED",
    "DEFAULT_WELD_DECIMALS",
    "MeshIOError",
    "TriangleMesh",
    "mesh_from_arrays",
    "weld_vertices",
    "read_stl",
    "read_stl_bytes",
    "stl_ascii_text",
    "stl_binary_bytes",
    "write_stl",
]

#: 错误目录中的错误码（design.md「错误目录」）。
ERR_MESH_VALIDATION_FAILED = "mesh_validation_failed"

#: 顶点焊接的量化位数：1e-6 mm（纳米级），远小于血管几何的有效精度。
DEFAULT_WELD_DECIMALS = 6


@dataclass(frozen=True)
class MeshIOError(object):
    """STL 解析失败的错误对象；`code` 供结构化日志与测试断言使用。"""

    reason: str
    detail: str
    code: str = ERR_MESH_VALIDATION_FAILED

    @property
    def message(self) -> str:
        """中文用户可见提示（Error Handling 原则 4）。"""
        if self.reason == "file_unwritable":
            return "网格写出失败：无法写入 STL 文件（{0}）".format(self.detail)
        return "网格校验失败：STL 文件无法解析（{0}）".format(self.detail)

    def as_context(self) -> Dict[str, Any]:
        return {"reason": self.reason, "detail": self.detail}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}".format(self.code, self.message)


@dataclass(frozen=True, eq=False)
class TriangleMesh(object):
    """三角网格：`vertices` 为 (N, 3) 的 mm 坐标，`faces` 为 (M, 3) 的顶点索引。

    `eq=False`：字段是 numpy 数组，逐字段比较会得到数组而非布尔值。需要比较时用
    `numpy.array_equal` 显式比较。
    """

    vertices: np.ndarray
    faces: np.ndarray

    def __post_init__(self) -> None:
        vertices = np.asarray(self.vertices, dtype=np.float64).reshape(-1, 3)
        faces = np.asarray(self.faces, dtype=np.int64).reshape(-1, 3)
        if faces.size and (faces.min() < 0 or faces.max() >= len(vertices)):
            raise ValueError(
                "faces 顶点索引越界：允许区间 [0, {0})".format(len(vertices))
            )
        object.__setattr__(self, "vertices", vertices)
        object.__setattr__(self, "faces", faces)

    @property
    def vertex_count(self) -> int:
        return int(len(self.vertices))

    @property
    def face_count(self) -> int:
        return int(len(self.faces))

    @property
    def triangles(self) -> np.ndarray:
        """(M, 3, 3) 的面片顶点坐标视图。"""
        if not self.face_count:
            return np.zeros((0, 3, 3), dtype=np.float64)
        return self.vertices[self.faces]

    def face_areas(self) -> np.ndarray:
        """每个面片的面积（mm²）。"""
        tris = self.triangles
        if not len(tris):
            return np.zeros((0,), dtype=np.float64)
        cross = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
        return 0.5 * np.linalg.norm(cross, axis=1)


def mesh_from_arrays(
    vertices: Sequence[Sequence[float]], faces: Sequence[Sequence[int]]
) -> TriangleMesh:
    """便捷构造：接受任意可转成 (N,3) / (M,3) 的序列。"""
    return TriangleMesh(np.asarray(vertices, dtype=np.float64), np.asarray(faces, dtype=np.int64))


def weld_vertices(
    corners: np.ndarray, decimals: int = DEFAULT_WELD_DECIMALS
) -> Tuple[np.ndarray, np.ndarray]:
    """把 (M, 3, 3) 的独立三角片顶点焊接为 (`vertices`, `faces`)。

    量化到 `decimals` 位小数后取唯一值，使几何上重合的顶点获得同一索引，从而恢复
    「一条内部边被恰好两个面共享」的拓扑，供非流形 / 开边界判据使用。
    """
    corners = np.asarray(corners, dtype=np.float64).reshape(-1, 3, 3)
    flat = corners.reshape(-1, 3)
    if not len(flat):
        return np.zeros((0, 3), dtype=np.float64), np.zeros((0, 3), dtype=np.int64)
    keys = np.round(flat, decimals)
    # 消除 -0.0 与 0.0 的键差异
    keys = keys + 0.0
    _, first_index, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    inverse = np.asarray(inverse).reshape(-1)
    vertices = flat[np.sort(first_index)]
    # np.unique 的 inverse 指向排序后的唯一值顺序；重建索引映射到 vertices 的顺序
    order = np.argsort(np.argsort(first_index))
    faces = order[inverse].reshape(-1, 3).astype(np.int64)
    return vertices, faces


def read_stl(path: str, decimals: int = DEFAULT_WELD_DECIMALS) -> Result[TriangleMesh, MeshIOError]:
    """读取 STL 文件（二进制或 ASCII），失败返回 `Err(MeshIOError)`（不抛异常）。"""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        return Err(MeshIOError(reason="file_unreadable", detail="无法读取文件 {0}：{1}".format(path, exc)))
    return read_stl_bytes(data, decimals=decimals)


def read_stl_bytes(
    data: bytes, decimals: int = DEFAULT_WELD_DECIMALS
) -> Result[TriangleMesh, MeshIOError]:
    """从字节串解析 STL，自动判别二进制 / ASCII。"""
    if not data:
        return Err(MeshIOError(reason="empty_file", detail="文件为空"))
    if _looks_binary(data):
        return _read_binary(data, decimals)
    return _read_ascii(data, decimals)


# --- 写出 -------------------------------------------------------------------

def _face_normals(mesh: "TriangleMesh") -> np.ndarray:
    """单位面法向；退化面（叉积为零）写出零向量（STL 允许）。"""
    tris = mesh.triangles
    if not len(tris):
        return np.zeros((0, 3), dtype=np.float64)
    normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    lengths = np.linalg.norm(normals, axis=1)
    safe = lengths > 0.0
    out = np.zeros_like(normals)
    out[safe] = normals[safe] / lengths[safe][:, None]
    return out


def _fmt(value: float) -> str:
    """`repr` 而非定点格式：Python 的 float repr 是最短的**可往返**表示，
    使「写盘 → 读回」在二进制层面精确复原（Property 2 的几何等价）。"""
    return repr(float(value))


def stl_ascii_text(mesh: TriangleMesh, name: str = "mesh") -> str:
    """序列化为 ASCII STL 文本（默认格式：可 diff、可人工检查、往返无损）。"""
    normals = _face_normals(mesh)
    tris = mesh.triangles
    lines = ["solid {0}".format(name)]
    for i in range(len(tris)):
        # 法向是冗余信息（读取时由顶点重算），量化到 1e-9 以压缩文件；
        # 顶点坐标保持完整精度，保证读回后几何逐位一致。
        n = [round(float(c), 9) for c in normals[i]]
        lines.append(
            "  facet normal {0} {1} {2}".format(_fmt(n[0]), _fmt(n[1]), _fmt(n[2]))
        )
        lines.append("    outer loop")
        for corner in tris[i]:
            lines.append(
                "      vertex {0} {1} {2}".format(
                    _fmt(corner[0]), _fmt(corner[1]), _fmt(corner[2])
                )
            )
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append("endsolid {0}".format(name))
    return "\n".join(lines) + "\n"


def stl_binary_bytes(mesh: TriangleMesh, header: str = "cerebro-vr mesh") -> bytes:
    """序列化为二进制 STL（float32，体积小但有精度损失）。"""
    normals = _face_normals(mesh)
    tris = mesh.triangles
    out = bytearray(header.encode("utf-8", errors="replace")[:80].ljust(80, b"\0"))
    out += struct.pack("<I", len(tris))
    for i in range(len(tris)):
        values = list(normals[i]) + list(tris[i].reshape(-1))
        out += struct.pack("<12f", *[float(v) for v in values])
        out += struct.pack("<H", 0)
    return bytes(out)


def write_stl(
    path: str,
    mesh: TriangleMesh,
    binary: bool = False,
    name: str = "mesh",
) -> Result[str, MeshIOError]:
    """把网格写成 STL；成功返回 `Ok(path)`，IO 失败返回 `Err(MeshIOError)`（不抛异常）。

    默认 ASCII：`read_stl` 的往返在 ASCII 下精确（见 `_fmt`），二进制受 float32 限制。
    """
    if not mesh.face_count:
        return Err(MeshIOError(reason="no_faces", detail="网格没有任何三角面片，拒绝写出"))
    directory = os.path.dirname(os.path.abspath(path))
    try:
        if directory:
            os.makedirs(directory, exist_ok=True)
        if binary:
            with open(path, "wb") as fh:
                fh.write(stl_binary_bytes(mesh))
        else:
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(stl_ascii_text(mesh, name=name))
    except OSError as exc:
        return Err(
            MeshIOError(reason="file_unwritable", detail="无法写入文件 {0}：{1}".format(path, exc))
        )
    return Ok(path)


# --- 内部实现 ---------------------------------------------------------------

def _looks_binary(data: bytes) -> bool:
    """二进制判据：头 80 字节后紧跟的面片数与文件长度自洽（84 + 50n）。"""
    if len(data) < 84:
        return False
    count = struct.unpack("<I", data[80:84])[0]
    return len(data) == 84 + 50 * count


def _read_binary(data: bytes, decimals: int) -> Result[TriangleMesh, MeshIOError]:
    count = struct.unpack("<I", data[80:84])[0]
    corners = np.zeros((count, 3, 3), dtype=np.float64)
    try:
        for i in range(count):
            base = 84 + 50 * i
            # 每条记录：3 个 float 法向 + 9 个 float 顶点坐标 + 2 字节属性
            values = struct.unpack("<12f", data[base : base + 48])
            corners[i] = np.asarray(values[3:12], dtype=np.float64).reshape(3, 3)
    except struct.error as exc:
        return Err(MeshIOError(reason="binary_truncated", detail="二进制记录不完整：{0}".format(exc)))
    return _finish(corners, decimals)


def _read_ascii(data: bytes, decimals: int) -> Result[TriangleMesh, MeshIOError]:
    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return Err(
            MeshIOError(reason="not_stl", detail="既不是自洽的二进制 STL，也不是 UTF-8 文本")
        )
    lowered = text.lstrip()
    if not lowered.lower().startswith("solid"):
        return Err(MeshIOError(reason="not_stl", detail="ASCII STL 必须以 solid 开头"))
    coords = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line.lower().startswith("vertex"):
            continue
        parts = line.split()
        if len(parts) != 4:
            return Err(
                MeshIOError(
                    reason="ascii_malformed",
                    detail="第 {0} 行 vertex 应有 3 个坐标，实际为 {1} 个".format(lineno, len(parts) - 1),
                )
            )
        try:
            coords.append([float(parts[1]), float(parts[2]), float(parts[3])])
        except ValueError:
            return Err(
                MeshIOError(reason="ascii_malformed", detail="第 {0} 行坐标不是实数".format(lineno))
            )
    if len(coords) % 3 != 0:
        return Err(
            MeshIOError(
                reason="ascii_malformed",
                detail="vertex 行数 {0} 不是 3 的倍数".format(len(coords)),
            )
        )
    corners = np.asarray(coords, dtype=np.float64).reshape(-1, 3, 3)
    return _finish(corners, decimals)


def _finish(corners: np.ndarray, decimals: int) -> Result[TriangleMesh, MeshIOError]:
    if not len(corners):
        return Err(MeshIOError(reason="no_faces", detail="STL 中没有任何三角面片"))
    vertices, faces = weld_vertices(corners, decimals=decimals)
    return Ok(TriangleMesh(vertices, faces))
