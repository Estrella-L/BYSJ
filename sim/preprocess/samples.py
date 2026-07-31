"""内置样例血管资产（Req 17.3；design.md「每个受支持数据集内置一份小体量样例」）。

三个受支持的公开数据集（CADA / IntrA / IXI）各有一份 `data/samples/<dataset>/`：一份
封闭的小体量管腔网格 + 精确已知的中心线 + 一个命名段子集 + 合规的 `provenance.json`。
它们既是单元测试夹具，也是无真实数据时的演示模型。

几何怎么来的（重要，勿误认为真实解剖数据）：网格是**按解析路径扫掠**出来的合成管腔
——沿一条大曲率半径的空间曲线放置正 K 边形横截面环，环间连成侧面、两端加锥形封盖，
得到封闭、流形、无自相交的三角网格；中心线就是那条解析路径本身，每点半径即该处横截面
的外接圆半径。因此这里的 `centerline.json` 是**合成值**，不是 VMTK 的输出；真实数据集
导出的 STL 仍应走 `CenterlineExtractor`（`vmtkcenterlines --pipe vmtkbranchextractor`）。
`provenance.json` 的 `source` 相应写 `synthetic`，并在 `notes` 里说明其模仿的数据集，
以免被误当成 CADA/IntrA/IXI 的真实几何（Req 19.1、19.2）。

重新生成：`python -m sim.preprocess.samples`（覆盖 `data/samples/`）。
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from sim.core.result import Result
from sim.preprocess.assets import LoadedAsset, WrittenAsset, load_model_assets, write_model_assets
from sim.preprocess.centerline import Centerline, centerline_from_polyline, label_by_start_index
from sim.preprocess.mesh_io import TriangleMesh
from sim.preprocess.provenance import ProvenanceMeta

__all__ = [
    "SAMPLE_DATASETS",
    "DEFAULT_SAMPLES_ROOT",
    "SampleSpec",
    "SAMPLE_SPECS",
    "sample_dir",
    "build_tube_mesh",
    "build_sample",
    "write_sample",
    "write_all_samples",
    "load_sample",
    "main",
]

#: 受支持的数据集目录名（Req 1.4、17.3）。
SAMPLE_DATASETS = ("cada", "intra", "ixi")

DEFAULT_SAMPLES_ROOT = os.path.join("data", "samples")

Vec3 = Tuple[float, float, float]


@dataclass(frozen=True)
class SampleSpec(object):
    """一份样例的生成参数。

    - `path_points_mm` / `radii_mm`：解析中心线（即扫掠路径）与每点半径。
    - `sides`：横截面边数，越小文件越小；6 边形足以体现管腔拓扑。
    - `label_starts`：`{起始采样下标: 标签}`，只标注 7 值枚举的一个子集（Req 2.2）。
    """

    dataset: str
    model_id: str
    path_points_mm: Tuple[Vec3, ...]
    radii_mm: Tuple[float, ...]
    label_starts: Mapping[int, str]
    notes: str
    sides: int = 6

    @property
    def sample_count(self) -> int:
        return len(self.path_points_mm)


def _sweep_path(
    count: int,
    bend_radius_mm: float,
    sweep_rad: float,
    rise_mm: float,
    origin: Vec3 = (0.0, 0.0, 0.0),
) -> Tuple[Vec3, ...]:
    """一段绕 y 轴弯曲、同时沿 z 抬升的平滑曲线（大曲率半径，保证扫掠后不自相交）。"""
    points = []  # type: List[Vec3]
    for i in range(count):
        t = float(i) / float(count - 1)
        angle = sweep_rad * t
        points.append(
            (
                round(origin[0] + bend_radius_mm * math.sin(angle), 6),
                round(origin[1] + bend_radius_mm * (1.0 - math.cos(angle)), 6),
                round(origin[2] + rise_mm * t, 6),
            )
        )
    return tuple(points)


def _taper(count: int, start_mm: float, end_mm: float) -> Tuple[float, ...]:
    """线性收细的半径序列（近端粗、远端细，符合血管由主干到分支的走向）。"""
    if count == 1:
        return (start_mm,)
    step = (end_mm - start_mm) / float(count - 1)
    return tuple(round(start_mm + step * i, 6) for i in range(count))


SAMPLE_SPECS = {
    "cada": SampleSpec(
        dataset="cada",
        model_id="cada_sample_001",
        path_points_mm=_sweep_path(11, 40.0, math.radians(70.0), 45.0),
        radii_mm=_taper(11, 3.0, 1.2),
        label_starts={0: "aortic_arch_entry", 3: "ICA_left", 6: "MCA_M1_left", 9: "MCA_M2_left"},
        notes="合成管腔样例，几何模仿 CADA 数据集的主动脉弓—ICA—MCA 走向；由脚本生成，非真实人体扫描数据",
    ),
    "intra": SampleSpec(
        dataset="intra",
        model_id="intra_sample_001",
        path_points_mm=_sweep_path(9, 30.0, math.radians(55.0), 28.0, origin=(0.0, 0.0, 0.0)),
        radii_mm=_taper(9, 2.2, 1.0),
        label_starts={0: "ICA_right", 4: "MCA_M1_right"},
        notes="合成管腔样例，几何模仿 IntrA 数据集的颅内动脉段；由脚本生成，非真实人体扫描数据",
    ),
    "ixi": SampleSpec(
        dataset="ixi",
        model_id="ixi_sample_001",
        path_points_mm=_sweep_path(9, 55.0, math.radians(40.0), 36.0),
        radii_mm=_taper(9, 2.6, 1.4),
        label_starts={0: "ICA_left", 5: "MCA_M1_left"},
        notes="合成管腔样例，几何模仿 IXI 数据集 MRA 重建的血管走向；由脚本生成，非真实人体扫描数据",
    ),
}  # type: Dict[str, SampleSpec]


def sample_dir(dataset: str, root: str = DEFAULT_SAMPLES_ROOT) -> str:
    """样例目录路径（`data/samples/<dataset>`）。"""
    key = str(dataset).lower()
    if key not in SAMPLE_SPECS:
        raise KeyError("未知样例数据集 {0!r}，可选 {1}".format(dataset, "/".join(SAMPLE_DATASETS)))
    return os.path.join(root, key)


# --- 管腔网格生成 -----------------------------------------------------------

def _frames(points: Sequence[Vec3]) -> List[Tuple[np.ndarray, np.ndarray]]:
    """沿折线的平行传输参考架：返回每个采样点的两个横截面基向量。

    用平行传输（parallel transport）而非固定上向量，避免曲线转向与上向量近平行时
    参考架翻转、进而把侧面拧成自相交的曲面。
    """
    coords = [np.asarray(p, dtype=np.float64) for p in points]
    tangents = []  # type: List[np.ndarray]
    for i in range(len(coords)):
        if i == 0:
            t = coords[1] - coords[0]
        elif i == len(coords) - 1:
            t = coords[-1] - coords[-2]
        else:
            t = coords[i + 1] - coords[i - 1]
        norm = float(np.linalg.norm(t))
        tangents.append(t / norm if norm > 0.0 else np.array([0.0, 0.0, 1.0]))

    # 初始法向：取与首切向最不平行的坐标轴做正交化
    axis = int(np.argmin(np.abs(tangents[0])))
    seed = np.zeros(3)
    seed[axis] = 1.0
    normal = seed - tangents[0] * float(np.dot(seed, tangents[0]))
    normal = normal / float(np.linalg.norm(normal))

    frames = []  # type: List[Tuple[np.ndarray, np.ndarray]]
    for i, tangent in enumerate(tangents):
        if i > 0:
            # 把上一段的法向投影到当前横截面并重新归一（离散平行传输）
            normal = normal - tangent * float(np.dot(normal, tangent))
            length = float(np.linalg.norm(normal))
            if length <= 1e-12:  # pragma: no cover - 仅在极端折角出现
                axis = int(np.argmin(np.abs(tangent)))
                seed = np.zeros(3)
                seed[axis] = 1.0
                normal = seed - tangent * float(np.dot(seed, tangent))
                length = float(np.linalg.norm(normal))
            normal = normal / length
        binormal = np.cross(tangent, normal)
        frames.append((normal.copy(), binormal))
    return frames


def build_tube_mesh(
    path_points_mm: Sequence[Vec3], radii_mm: Sequence[float], sides: int = 6
) -> TriangleMesh:
    """沿折线扫掠正 `sides` 边形横截面，生成封闭的管腔三角网格。

    结构：`N` 个横截面环（每环 `sides` 个顶点）+ 两个封盖中心点；侧面每个四边形拆成两个
    三角片，封盖为扇形。顶点是共享的，因此边的共享面数处处为 2（流形、封闭），可直接
    通过 `mesh_validate` 的四类判据。
    """
    if len(path_points_mm) < 2:
        raise ValueError("扫掠路径至少需要 2 个采样点")
    if len(radii_mm) != len(path_points_mm):
        raise ValueError("radii_mm 与 path_points_mm 数量必须一致")
    if sides < 3:
        raise ValueError("横截面边数至少为 3")

    frames = _frames(path_points_mm)
    vertices = []  # type: List[List[float]]
    for center, radius, (normal, binormal) in zip(path_points_mm, radii_mm, frames):
        origin = np.asarray(center, dtype=np.float64)
        for k in range(sides):
            angle = 2.0 * math.pi * k / sides
            offset = normal * (radius * math.cos(angle)) + binormal * (radius * math.sin(angle))
            # 量化到 1e-6 mm（与 `mesh_io.DEFAULT_WELD_DECIMALS` 同量级）：远低于几何容差，
            # 但让 ASCII STL 里的数字保持短小，committed 样例文件不至于臃肿。
            vertices.append([round(float(v), 6) for v in (origin + offset)])

    ring_count = len(path_points_mm)
    start_cap = len(vertices)
    vertices.append([float(v) for v in path_points_mm[0]])
    end_cap = len(vertices)
    vertices.append([float(v) for v in path_points_mm[-1]])

    faces = []  # type: List[List[int]]
    for i in range(ring_count - 1):
        base = i * sides
        nxt = (i + 1) * sides
        for k in range(sides):
            k2 = (k + 1) % sides
            faces.append([base + k, nxt + k, nxt + k2])
            faces.append([base + k, nxt + k2, base + k2])
    for k in range(sides):  # 起始端封盖（朝外，绕向与侧面相反）
        k2 = (k + 1) % sides
        faces.append([start_cap, k2, k])
    last = (ring_count - 1) * sides
    for k in range(sides):  # 末端封盖
        k2 = (k + 1) % sides
        faces.append([end_cap, last + k, last + k2])
    return TriangleMesh(np.asarray(vertices, dtype=np.float64), np.asarray(faces, dtype=np.int64))


# --- 样例装配 ---------------------------------------------------------------

def build_sample(dataset: str) -> Tuple[TriangleMesh, Centerline, ProvenanceMeta]:
    """生成一份样例的网格、中心线（含命名段）与来源元数据。"""
    spec = SAMPLE_SPECS[str(dataset).lower()]
    mesh = build_tube_mesh(spec.path_points_mm, spec.radii_mm, sides=spec.sides)
    centerline = centerline_from_polyline(
        spec.path_points_mm, spec.radii_mm, model_id=spec.model_id
    )
    labelled = _chain_segments(centerline, spec.label_starts)
    provenance = ProvenanceMeta(
        source="synthetic",
        license="CC0-1.0",
        declared_public=True,
        notes=spec.notes,
        extra={"mimics_dataset": spec.dataset.upper(), "generator": "sim.preprocess.samples"},
    )
    return mesh, labelled, provenance


def _chain_segments(centerline: Centerline, label_starts: Mapping[int, str]) -> Centerline:
    """把 `{起始下标: 标签}` 变成链式命名段并附到中心线上（失败即编程错误，直接抛出）。"""
    result = label_by_start_index(centerline, label_starts)
    if result.is_err:  # pragma: no cover - SAMPLE_SPECS 是内置常量，应恒合法
        raise ValueError(result.error.message)
    return result.value


def write_sample(
    dataset: str, root: str = DEFAULT_SAMPLES_ROOT, logger: Optional[Any] = None
) -> Result[WrittenAsset, Any]:
    """生成并落盘一份样例资产到 `<root>/<dataset>/`。"""
    spec = SAMPLE_SPECS[str(dataset).lower()]
    mesh, centerline, provenance = build_sample(dataset)
    return write_model_assets(
        sample_dir(dataset, root=root),
        spec.model_id,
        mesh,
        centerline=centerline,
        provenance=provenance,
        logger=logger,
    )


def write_all_samples(
    root: str = DEFAULT_SAMPLES_ROOT, logger: Optional[Any] = None
) -> List[Result[WrittenAsset, Any]]:
    """生成三份样例（CADA / IntrA / IXI 各一份，Req 17.3）。"""
    return [write_sample(dataset, root=root, logger=logger) for dataset in SAMPLE_DATASETS]


def load_sample(dataset: str, root: str = DEFAULT_SAMPLES_ROOT) -> Result[LoadedAsset, Any]:
    """回读一份内置样例（单元测试夹具用）。"""
    return load_model_assets(sample_dir(dataset, root=root))


def main(argv: Optional[Sequence[str]] = None) -> int:
    """`python -m sim.preprocess.samples [root]`：重新生成全部样例资产。"""
    root = argv[0] if argv else DEFAULT_SAMPLES_ROOT
    failures = 0
    for result in write_all_samples(root=root):
        if result.is_err:
            failures += 1
            print("样例生成失败：{0}".format(result.error))
        else:
            written = result.value
            print(
                "已写出 {0} → {1}（中心线 {2} 个采样点）".format(
                    written.model_id,
                    written.paths.model_dir,
                    len(SAMPLE_SPECS[os.path.basename(written.paths.model_dir)].path_points_mm),
                )
            )
    return 1 if failures else 0


if __name__ == "__main__":  # pragma: no cover - 手工执行入口
    import sys

    sys.exit(main(sys.argv[1:]))
