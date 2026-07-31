"""Centerline 提取、命名段与资产落盘的单元测试（Req 1.5、2.1–2.4、17.3）。

覆盖三条主线：vtp 解析与 VMTK 调用边界（含未安装 VMTK 的降级路径）、命名段的取值域
与无环树约束、资产四文件的往返与降级形态。属性 2（任务 4.4）另行覆盖全量随机输入。
"""

from __future__ import annotations

import json
import os

import numpy as np
import pytest

from sim.assessment import metrics
from sim.preprocess import check_load
from sim.preprocess.assets import (
    CENTERLINE_FILENAME,
    MESH_FILENAME,
    PROVENANCE_FILENAME,
    SEGMENTS_FILENAME,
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
    PolylineCenterlineExtractor,
    SegmentAnnotation,
    centerline_from_polyline,
    label_by_start_index,
    parse_vtp_text,
    validate_segments,
)
from sim.preprocess.mesh_io import read_stl, write_stl
from sim.preprocess.provenance import ProvenanceMeta
from sim.preprocess.samples import (
    DEFAULT_SAMPLES_ROOT,
    SAMPLE_DATASETS,
    SAMPLE_SPECS,
    build_sample,
    build_tube_mesh,
    load_sample,
    sample_dir,
)

VTP_TWO_BRANCHES = """<?xml version="1.0"?>
<VTKFile type="PolyData" version="0.1" byte_order="LittleEndian">
  <PolyData>
    <Piece NumberOfPoints="4" NumberOfLines="2">
      <PointData Scalars="MaximumInscribedSphereRadius">
        <DataArray type="Float64" Name="MaximumInscribedSphereRadius" NumberOfComponents="1" format="ascii">
          2.0 1.9 1.8 1.7
        </DataArray>
      </PointData>
      <Points>
        <DataArray type="Float64" NumberOfComponents="3" format="ascii">
          0 0 0  0 0 1  0 0 3  0 0 6
        </DataArray>
      </Points>
      <Lines>
        <DataArray type="Int64" Name="connectivity" format="ascii">0 1 2 2 3</DataArray>
        <DataArray type="Int64" Name="offsets" format="ascii">3 5</DataArray>
      </Lines>
    </Piece>
  </PolyData>
</VTKFile>
"""

VTP_NO_RADIUS = VTP_TWO_BRANCHES.replace("MaximumInscribedSphereRadius", "Curvature")

VTP_BINARY_POINTS = VTP_TWO_BRANCHES.replace(
    'type="Float64" NumberOfComponents="3" format="ascii"',
    'type="Float64" NumberOfComponents="3" format="appended" offset="0"',
)


class _StubRunner(object):
    """`CommandRunner` 替身：按脚本行为写出 vtp 或返回失败码，记录收到的 argv。"""

    def __init__(self, returncode=0, vtp_text=None, stderr=""):
        self.returncode = returncode
        self.vtp_text = vtp_text
        self.stderr = stderr
        self.calls = []

    def __call__(self, argv, timeout=None):
        self.calls.append(list(argv))
        if self.vtp_text is not None:
            out_path = argv[argv.index("-ofile") + 1]
            with open(out_path, "w", encoding="utf-8") as fh:
                fh.write(self.vtp_text)
        return CommandResult(self.returncode, "", self.stderr)


# --- vtp 解析（Req 2.1） -----------------------------------------------------

def test_parse_vtp_yields_ordered_points_radii_and_arc_length():
    result = parse_vtp_text(VTP_TWO_BRANCHES)

    assert result.is_ok, result.error
    cl = result.value
    # 两条分支在采样点 2 处相接，重复的分叉点只保留一次
    assert cl.points_mm == ((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, 3.0), (0.0, 0.0, 6.0))
    assert cl.radii_mm == (2.0, 1.9, 1.8, 1.7)
    assert cl.arc_length_mm == (0.0, 1.0, 3.0, 6.0)
    assert cl.total_length_mm == pytest.approx(6.0)
    assert cl.available is True


def test_parse_vtp_rejects_missing_radius_array():
    result = parse_vtp_text(VTP_NO_RADIUS)

    assert result.is_err
    assert result.error.reason == "radius_array_missing"
    assert result.error.code == ERR_CENTERLINE_EXTRACTION_FAILED


def test_parse_vtp_rejects_non_ascii_data_array_and_broken_xml():
    binary = parse_vtp_text(VTP_BINARY_POINTS)
    broken = parse_vtp_text("<VTKFile><Piece>")

    assert binary.is_err and binary.error.reason == "unsupported_vtp_format"
    assert broken.is_err and broken.error.reason == "vtp_unparsable"


# --- VMTK 调用边界（Req 2.1、2.3） -------------------------------------------

def test_build_argv_pipes_branch_extractor(tmp_path):
    extractor = CenterlineExtractor()

    argv = extractor.build_argv(str(tmp_path / "mesh.stl"), str(tmp_path / "out.vtp"))

    assert argv[0] == "vmtkcenterlines"
    assert argv[argv.index("--pipe") + 1] == "vmtkbranchextractor"
    assert argv[-2:] == ["-ofile", str(tmp_path / "out.vtp")]


def test_extract_parses_runner_output(tmp_path):
    mesh_path = tmp_path / "mesh.stl"
    mesh, _, _ = build_sample("intra")
    assert write_stl(str(mesh_path), mesh).is_ok
    runner = _StubRunner(vtp_text=VTP_TWO_BRANCHES)
    extractor = CenterlineExtractor(runner=runner)

    result = extractor.extract(str(mesh_path))

    assert result.is_ok, result.error
    assert result.value.sample_count == 4
    assert runner.calls and runner.calls[0][0] == "vmtkcenterlines"


def test_extract_degrades_when_vmtk_is_missing(tmp_path):
    """未安装 VMTK（returncode 127）不抛异常，而是给出错误目录中的码与中文提示。"""
    mesh_path = tmp_path / "mesh.stl"
    mesh, _, _ = build_sample("ixi")
    assert write_stl(str(mesh_path), mesh).is_ok
    extractor = CenterlineExtractor(runner=_StubRunner(returncode=127, stderr="not found"))

    result = extractor.extract(str(mesh_path))

    assert result.is_err
    assert result.error.code == ERR_CENTERLINE_EXTRACTION_FAILED
    assert result.error.reason == "vmtk_not_available"
    assert result.error.message == CENTERLINE_UNAVAILABLE_MESSAGE


def test_extract_with_real_subprocess_runner_never_raises(tmp_path):
    """本仓库的运行环境没有安装 VMTK：真实 runner 也必须以 Err 收场。"""
    mesh_path = tmp_path / "mesh.stl"
    mesh, _, _ = build_sample("cada")
    assert write_stl(str(mesh_path), mesh).is_ok

    result = CenterlineExtractor().extract(str(mesh_path))

    assert result.is_err
    assert result.error.code == ERR_CENTERLINE_EXTRACTION_FAILED
    assert result.error.message == CENTERLINE_UNAVAILABLE_MESSAGE


def test_extract_reports_missing_mesh_and_missing_output(tmp_path):
    missing = CenterlineExtractor(runner=_StubRunner()).extract(str(tmp_path / "nope.stl"))
    mesh_path = tmp_path / "mesh.stl"
    mesh, _, _ = build_sample("intra")
    assert write_stl(str(mesh_path), mesh).is_ok
    silent = CenterlineExtractor(runner=_StubRunner()).extract(str(mesh_path))

    assert missing.is_err and missing.error.reason == "mesh_missing"
    assert silent.is_err and silent.error.reason == "output_missing"


# --- 命名段（Req 2.2） ------------------------------------------------------

def test_segment_labels_match_assessment_enum():
    """第 1 层与第 5 层各自声明标签枚举，取值必须逐项一致。"""
    assert SEGMENT_LABELS == metrics.SEGMENT_LABELS
    assert len(SEGMENT_LABELS) == 7


def test_validate_segments_accepts_any_subset_forest():
    segments = [
        SegmentAnnotation("ICA_right", (0, 3)),
        SegmentAnnotation("MCA_M1_right", (4, 6), parent="ICA_right"),
        SegmentAnnotation("ICA_left", (7, 9)),  # 第二个根：森林也是无环的
    ]

    result = validate_segments(segments, sample_count=10)

    assert result.is_ok, result.error
    assert set(seg.label for seg in result.value) <= set(SEGMENT_LABELS)


@pytest.mark.parametrize(
    "segments,expected_reason",
    [
        ([SegmentAnnotation("basilar", (0, 1))], "unknown_label"),
        (
            [SegmentAnnotation("ICA_left", (0, 1)), SegmentAnnotation("ICA_left", (2, 3))],
            "duplicate_label",
        ),
        ([SegmentAnnotation("ICA_left", (3, 1))], "invalid_range"),
        ([SegmentAnnotation("ICA_left", (0, 99))], "range_out_of_bounds"),
        ([SegmentAnnotation("ICA_left", (0, 1), parent="MCA_M1_left")], "missing_parent"),
        ([SegmentAnnotation("ICA_left", (0, 1), parent="ICA_left")], "cycle"),
        (
            [
                SegmentAnnotation("ICA_left", (0, 1), parent="MCA_M1_left"),
                SegmentAnnotation("MCA_M1_left", (2, 3), parent="MCA_M2_left"),
                SegmentAnnotation("MCA_M2_left", (4, 5), parent="ICA_left"),
            ],
            "cycle",
        ),
    ],
)
def test_validate_segments_rejects_invalid_annotations(segments, expected_reason):
    result = validate_segments(segments, sample_count=10)

    assert result.is_err
    assert result.error.reason == expected_reason
    assert result.error.message


def test_label_by_start_index_builds_chain():
    cl = centerline_from_polyline([(0, 0, float(i)) for i in range(8)], [1.0] * 8)

    result = label_by_start_index(cl, {0: "aortic_arch_entry", 3: "ICA_left", 5: "MCA_M1_left"})

    assert result.is_ok, result.error
    segments = result.value.segments
    assert [seg.as_dict() for seg in segments] == [
        {"label": "aortic_arch_entry", "sample_range": [0, 2], "parent": None},
        {"label": "ICA_left", "sample_range": [3, 4], "parent": "aortic_arch_entry"},
        {"label": "MCA_M1_left", "sample_range": [5, 7], "parent": "ICA_left"},
    ]


# --- STL 写出（Req 1.5） ----------------------------------------------------

def test_ascii_stl_roundtrip_preserves_geometry(tmp_path):
    mesh, _, _ = build_sample("cada")
    path = tmp_path / "mesh.stl"

    assert write_stl(str(path), mesh).is_ok
    reread = read_stl(str(path))

    assert reread.is_ok, reread.error
    assert reread.value.face_count == mesh.face_count
    assert np.allclose(np.sort(reread.value.triangles.reshape(-1, 9), axis=0),
                       np.sort(mesh.triangles.reshape(-1, 9), axis=0))


# --- 资产落盘与回读（Req 1.5、2.4） -----------------------------------------

def test_write_and_load_assets_roundtrip(tmp_path):
    mesh, centerline, provenance = build_sample("cada")
    model_dir = tmp_path / "cada_sample_001"

    written = write_model_assets(str(model_dir), "cada_sample_001", mesh, centerline, provenance)
    assert written.is_ok, written.error
    assert written.value.centerline_available is True
    for name in (MESH_FILENAME, CENTERLINE_FILENAME, SEGMENTS_FILENAME, PROVENANCE_FILENAME):
        assert (model_dir / name).is_file()

    loaded = load_model_assets(str(model_dir))
    assert loaded.is_ok, loaded.error
    asset = loaded.value
    assert asset.model_id == "cada_sample_001"
    assert asset.centerline.points_mm == centerline.points_mm
    assert asset.centerline.radii_mm == centerline.radii_mm
    assert asset.centerline.arc_length_mm == centerline.arc_length_mm
    assert [s.as_dict() for s in asset.centerline.segments] == [
        s.as_dict() for s in centerline.segments
    ]
    assert asset.provenance.as_dict() == provenance.as_dict()
    assert asset.mesh.face_count == mesh.face_count


def test_write_assets_rejects_cyclic_segments(tmp_path):
    mesh, centerline, provenance = build_sample("intra")
    broken = Centerline(
        points_mm=centerline.points_mm,
        radii_mm=centerline.radii_mm,
        segments=(
            SegmentAnnotation("ICA_left", (0, 2), parent="MCA_M1_left"),
            SegmentAnnotation("MCA_M1_left", (3, 5), parent="ICA_left"),
        ),
    )

    result = write_model_assets(str(tmp_path / "m"), "m", mesh, broken, provenance)

    assert result.is_err
    assert result.error.reason == "cycle"
    assert not (tmp_path / "m" / SEGMENTS_FILENAME).exists()


def test_extraction_failure_keeps_mesh_and_marks_unavailable(tmp_path, tmp_log_dir):
    from sim.core.logging_setup import JsonlLogger

    mesh, centerline, provenance = build_sample("ixi")
    model_dir = tmp_path / "degraded"
    logger = JsonlLogger("sim", str(tmp_log_dir))
    error = ExtractionError(reason="vmtk_not_available", detail="未安装 VMTK", returncode=127)

    written = write_model_assets(
        str(model_dir),
        "degraded_001",
        mesh,
        centerline=None,
        provenance=provenance,
        extraction_error=error,
        logger=logger,
    )

    assert written.is_ok, written.error
    report = written.value
    assert report.centerline_available is False
    assert report.error_code == ERR_CENTERLINE_EXTRACTION_FAILED
    assert report.message == CENTERLINE_UNAVAILABLE_MESSAGE
    assert (model_dir / MESH_FILENAME).is_file()  # 网格被保留（Req 2.3）
    assert not (model_dir / CENTERLINE_FILENAME).exists()
    segments_doc = json.loads((model_dir / SEGMENTS_FILENAME).read_text(encoding="utf-8"))
    assert segments_doc["centerline_available"] is False

    loaded = load_model_assets(str(model_dir))
    assert loaded.is_ok, loaded.error
    assert loaded.value.centerline.available is False
    # 下游 path_length_ratio 因此返回空值（Req 2.3、12.4）
    consumer = metrics.Centerline.from_mapping(None, segments_doc)
    assert metrics.path_length_ratio([(0, 0, 0), (0, 0, 1)], consumer, "ICA_left", "MCA_M1_left") is None
    logged = (tmp_log_dir / os.listdir(str(tmp_log_dir))[0]).read_text(encoding="utf-8")
    assert ERR_CENTERLINE_EXTRACTION_FAILED in logged


def test_stale_centerline_file_is_removed_on_degraded_rewrite(tmp_path):
    mesh, centerline, provenance = build_sample("intra")
    model_dir = tmp_path / "m"
    assert write_model_assets(str(model_dir), "m", mesh, centerline, provenance).is_ok
    assert (model_dir / CENTERLINE_FILENAME).is_file()

    again = write_model_assets(str(model_dir), "m", mesh, None, provenance)

    assert again.is_ok, again.error
    assert not (model_dir / CENTERLINE_FILENAME).exists()


def test_polyline_extractor_drives_the_same_pipeline(tmp_path):
    mesh, centerline, provenance = build_sample("intra")
    mesh_path = tmp_path / "in.stl"
    assert write_stl(str(mesh_path), mesh).is_ok
    from sim.preprocess.assets import build_model_assets

    result = build_model_assets(
        str(mesh_path),
        str(tmp_path / "out"),
        "intra_sample_001",
        provenance=provenance,
        extractor=PolylineCenterlineExtractor(centerline),
        label_map={0: "ICA_right", 4: "MCA_M1_right"},
    )

    assert result.is_ok, result.error
    assert result.value.centerline_available is True
    loaded = load_model_assets(str(tmp_path / "out"))
    assert loaded.is_ok, loaded.error
    assert loaded.value.centerline.labels == ("ICA_right", "MCA_M1_right")


def test_build_model_assets_degrades_without_vmtk(tmp_path):
    mesh, _, provenance = build_sample("ixi")
    mesh_path = tmp_path / "in.stl"
    assert write_stl(str(mesh_path), mesh).is_ok
    from sim.preprocess.assets import build_model_assets

    result = build_model_assets(
        str(mesh_path),
        str(tmp_path / "out"),
        "ixi_sample_001",
        provenance=provenance,
        extractor=CenterlineExtractor(runner=_StubRunner(returncode=127)),
    )

    assert result.is_ok, result.error
    assert result.value.centerline_available is False
    assert result.value.message == CENTERLINE_UNAVAILABLE_MESSAGE
    assert (tmp_path / "out" / MESH_FILENAME).is_file()


def test_build_model_assets_rejects_noncompliant_provenance(tmp_path):
    mesh, _, _ = build_sample("intra")
    mesh_path = tmp_path / "in.stl"
    assert write_stl(str(mesh_path), mesh).is_ok
    from sim.preprocess.assets import build_model_assets

    result = build_model_assets(
        str(mesh_path),
        str(tmp_path / "out"),
        "m",
        provenance={"source": "CADA", "institution": "XX 医院"},
        extractor=PolylineCenterlineExtractor(centerline_from_polyline([(0, 0, 0), (0, 0, 1)])),
    )

    assert result.is_err
    assert result.error.code == "provenance_rejected"
    assert not (tmp_path / "out").exists()


# --- 内置样例（Req 17.3） ---------------------------------------------------

def test_tube_mesh_is_closed_and_manifold():
    mesh = build_tube_mesh([(0.0, 0.0, float(i) * 5.0) for i in range(5)], [2.0] * 5, sides=6)

    gate = check_load(mesh, ProvenanceMeta(source="synthetic"))

    assert gate.is_ok, gate.error


@pytest.mark.parametrize("dataset", SAMPLE_DATASETS)
def test_builtin_sample_assets_are_committed_and_pass_the_gate(dataset, repo_root):
    directory = repo_root / sample_dir(dataset, root=DEFAULT_SAMPLES_ROOT)
    assert directory.is_dir()

    loaded = load_sample(dataset, root=str(repo_root / DEFAULT_SAMPLES_ROOT))
    assert loaded.is_ok, loaded.error
    asset = loaded.value
    assert asset.model_id == SAMPLE_SPECS[dataset].model_id
    gate = check_load(asset.mesh, asset.provenance)
    assert gate.is_ok, gate.error
    assert asset.centerline.available is True
    assert asset.centerline.sample_count == SAMPLE_SPECS[dataset].sample_count
    assert set(asset.centerline.labels) <= set(SEGMENT_LABELS)
    assert asset.centerline.labels  # 每份样例都至少标注一个段


@pytest.mark.parametrize("dataset", SAMPLE_DATASETS)
def test_builtin_sample_centerline_is_consumable_by_metrics(dataset, repo_root):
    directory = repo_root / sample_dir(dataset, root=DEFAULT_SAMPLES_ROOT)
    centerline_doc = json.loads((directory / CENTERLINE_FILENAME).read_text(encoding="utf-8"))
    segments_doc = json.loads((directory / SEGMENTS_FILENAME).read_text(encoding="utf-8"))

    consumer = metrics.Centerline.from_mapping(centerline_doc, segments_doc)

    assert consumer.available is True
    labels = [seg.label for seg in consumer.segments]
    start, target = labels[0], labels[-1]
    reference = metrics.centerline_arc_length_mm(consumer, start, target)
    assert reference is not None and reference > 0.0
    # 轨迹恰为该段中心线时，path length ratio 为 1（Property 14 的口径）
    lo = consumer.segment(start).sample_range[0]
    hi = consumer.segment(target).sample_range[1]
    ratio = metrics.path_length_ratio(consumer.points_mm[lo:hi + 1], consumer, start, target)
    assert ratio == pytest.approx(1.0, rel=1e-9)
