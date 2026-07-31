"""预处理 CLI 的单元测试（Req 1.1、1.4、1.5、2.3、2.4、19.4）。

覆盖返回码矩阵与结构化日志：成功、来源不合规、网格校验失败、输出目录不可写、参数非法，
以及「中心线缺失仍算成功」的降级口径。全部用注入的提取器 / 显式 `--skip-centerline`
运行，不依赖本机安装 VMTK。
"""

from __future__ import annotations

import io
import json
import os

import pytest

from sim.core.banner import DISCLAIMER
from sim.core.logging_setup import JsonlLogger
from sim.preprocess.assets import (
    CENTERLINE_FILENAME,
    ERR_ASSET_IO_FAILED,
    MESH_FILENAME,
    PROVENANCE_FILENAME,
    SEGMENTS_FILENAME,
)
from sim.preprocess.centerline import (
    CENTERLINE_UNAVAILABLE_MESSAGE,
    ERR_CENTERLINE_EXTRACTION_FAILED,
    PolylineCenterlineExtractor,
)
from sim.preprocess.cli import (
    ERR_ARGUMENT_INVALID,
    EXIT_ASSET_IO_FAILED,
    EXIT_CENTERLINE_REQUIRED,
    EXIT_MESH_VALIDATION_FAILED,
    EXIT_OK,
    EXIT_PROVENANCE_REJECTED,
    EXIT_SEGMENT_ANNOTATION_INVALID,
    EXIT_USAGE,
    INFO_COMPLETED,
    load_meta_document,
    parse_label_map,
    run,
)
from sim.preprocess.mesh_io import ERR_MESH_VALIDATION_FAILED, TriangleMesh, write_stl
from sim.preprocess.provenance import ERR_PROVENANCE_REJECTED as ERR_PROVENANCE_REJECTED_CODE
from sim.preprocess.samples import build_sample


@pytest.fixture()
def workspace(tmp_path):
    """一份合法的样例 STL + 独立日志目录 + 精确已知的中心线提取替身。"""
    mesh, centerline, _ = build_sample("cada")
    stl_path = tmp_path / "input.stl"
    assert write_stl(str(stl_path), mesh).is_ok
    logger = JsonlLogger("sim", str(tmp_path / "logs"))
    return {
        "stl": str(stl_path),
        "out": str(tmp_path / "models" / "cada_sample_001"),
        "logger": logger,
        "extractor": PolylineCenterlineExtractor(centerline),
        "root": tmp_path,
    }


def _invoke(workspace, *extra):
    """跑一次 CLI，返回 `(返回码, stdout, stderr, 日志记录列表)`。"""
    out, err = io.StringIO(), io.StringIO()
    argv = [
        "--input",
        workspace["stl"],
        "--dataset",
        "synthetic",
        "--out",
        workspace["out"],
    ] + list(extra)
    code = run(
        argv,
        logger=workspace["logger"],
        extractor=workspace["extractor"],
        stdout=out,
        stderr=err,
    )
    return code, out.getvalue(), err.getvalue(), _log_records(workspace["logger"])


def _log_records(logger):
    path = logger.path_for()
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _codes(records):
    return [record["code"] for record in records]


# --- 成功路径 ---------------------------------------------------------------

def test_success_writes_four_files_and_returns_zero(workspace):
    code, stdout, stderr, records = _invoke(workspace)

    assert code == EXIT_OK
    assert stderr == ""
    assert DISCLAIMER in stdout  # Req 19.4：启动即声明仅供教学与研究
    for name in (MESH_FILENAME, CENTERLINE_FILENAME, SEGMENTS_FILENAME, PROVENANCE_FILENAME):
        assert os.path.isfile(os.path.join(workspace["out"], name)), name
    assert INFO_COMPLETED in _codes(records)


def test_success_json_summary_and_label_map(workspace):
    code, stdout, _, _ = _invoke(
        workspace, "--json", "--label", "0=ICA_left", "--label", "5=MCA_M1_left"
    )

    assert code == EXIT_OK
    summary = json.loads(stdout.strip().splitlines()[-1])
    assert summary["ok"] is True
    assert summary["centerline_available"] is True
    assert summary["model_id"] == "cada_sample_001"

    with open(os.path.join(workspace["out"], SEGMENTS_FILENAME), "r", encoding="utf-8") as fh:
        segments = json.load(fh)
    assert [seg["label"] for seg in segments["segments"]] == ["ICA_left", "MCA_M1_left"]
    assert segments["centerline_available"] is True


def test_model_id_defaults_to_output_directory_name(workspace):
    code, _, _, _ = _invoke(workspace)

    assert code == EXIT_OK
    with open(os.path.join(workspace["out"], SEGMENTS_FILENAME), "r", encoding="utf-8") as fh:
        assert json.load(fh)["model_id"] == os.path.basename(workspace["out"])


# --- 中心线缺失：降级但仍成功（Req 2.3） -------------------------------------

def test_missing_centerline_is_success_with_chinese_hint(workspace):
    code, stdout, stderr, records = _invoke(workspace, "--skip-centerline")

    assert code == EXIT_OK  # 资产可用，只是 path length ratio 不可用
    assert CENTERLINE_UNAVAILABLE_MESSAGE in stderr
    assert "降级" in stdout
    assert ERR_CENTERLINE_EXTRACTION_FAILED in _codes(records)
    assert not os.path.isfile(os.path.join(workspace["out"], CENTERLINE_FILENAME))
    with open(os.path.join(workspace["out"], SEGMENTS_FILENAME), "r", encoding="utf-8") as fh:
        assert json.load(fh)["centerline_available"] is False


def test_require_centerline_turns_degradation_into_failure(workspace):
    code, _, stderr, records = _invoke(workspace, "--skip-centerline", "--require-centerline")

    assert code == EXIT_CENTERLINE_REQUIRED
    assert CENTERLINE_UNAVAILABLE_MESSAGE in stderr
    assert os.path.isfile(os.path.join(workspace["out"], MESH_FILENAME))  # 网格仍保留
    assert ERR_CENTERLINE_EXTRACTION_FAILED in _codes(records)


# --- 拒绝路径 ---------------------------------------------------------------

def test_source_outside_whitelist_is_rejected(workspace):
    out, err = io.StringIO(), io.StringIO()
    code = run(
        [
            "--input",
            workspace["stl"],
            "--dataset",
            "hospital_export",
            "--out",
            workspace["out"],
        ],
        logger=workspace["logger"],
        extractor=workspace["extractor"],
        stdout=out,
        stderr=err,
    )

    assert code == EXIT_PROVENANCE_REJECTED
    assert "数据合规" in err.getvalue()
    assert ERR_PROVENANCE_REJECTED_CODE in _codes(_log_records(workspace["logger"]))
    assert not os.path.isdir(workspace["out"])  # 不合规的数据不落盘


def test_clinical_marker_in_meta_is_rejected(workspace):
    meta_path = os.path.join(str(workspace["root"]), "meta.json")
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump({"patient_id": "P-001"}, fh)

    code, _, stderr, records = _invoke(workspace, "--meta", meta_path)

    assert code == EXIT_PROVENANCE_REJECTED
    assert "数据合规" in stderr
    assert ERR_PROVENANCE_REJECTED_CODE in _codes(records)


def test_user_declared_public_requires_declaration(workspace):
    out, err = io.StringIO(), io.StringIO()
    base = ["--input", workspace["stl"], "--out", workspace["out"]]
    code = run(
        base + ["--dataset", "user_declared_public"],
        logger=workspace["logger"],
        extractor=workspace["extractor"],
        stdout=out,
        stderr=err,
    )
    assert code == EXIT_PROVENANCE_REJECTED

    code = run(
        base + ["--dataset", "user_declared_public", "--declared-public"],
        logger=workspace["logger"],
        extractor=workspace["extractor"],
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert code == EXIT_OK


def test_invalid_mesh_returns_mesh_validation_failure(tmp_path):
    import numpy as np

    open_mesh = TriangleMesh(
        np.asarray([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]),
        np.asarray([[0, 1, 2]]),
    )
    stl_path = tmp_path / "open.stl"
    assert write_stl(str(stl_path), open_mesh).is_ok
    logger = JsonlLogger("sim", str(tmp_path / "logs"))
    err = io.StringIO()

    code = run(
        [
            "--input",
            str(stl_path),
            "--dataset",
            "synthetic",
            "--out",
            str(tmp_path / "models" / "open"),
            "--skip-centerline",
        ],
        logger=logger,
        stdout=io.StringIO(),
        stderr=err,
    )

    assert code == EXIT_MESH_VALIDATION_FAILED
    assert "网格校验失败" in err.getvalue()
    assert ERR_MESH_VALIDATION_FAILED in _codes(_log_records(logger))


def test_missing_input_file_returns_non_zero_without_traceback(tmp_path):
    logger = JsonlLogger("sim", str(tmp_path / "logs"))
    err = io.StringIO()

    code = run(
        [
            "--input",
            str(tmp_path / "nope.stl"),
            "--dataset",
            "synthetic",
            "--out",
            str(tmp_path / "models" / "nope"),
        ],
        logger=logger,
        stdout=io.StringIO(),
        stderr=err,
    )

    assert code == EXIT_MESH_VALIDATION_FAILED
    assert err.getvalue().strip()
    assert ERR_MESH_VALIDATION_FAILED in _codes(_log_records(logger))


def test_unwritable_output_returns_asset_io_failure(workspace):
    blocker = os.path.join(str(workspace["root"]), "blocked")
    with open(blocker, "w", encoding="utf-8") as fh:
        fh.write("not a directory")

    out, err = io.StringIO(), io.StringIO()
    code = run(
        [
            "--input",
            workspace["stl"],
            "--dataset",
            "synthetic",
            "--out",
            os.path.join(blocker, "model"),
            "--skip-centerline",
        ],
        logger=workspace["logger"],
        stdout=out,
        stderr=err,
    )

    assert code == EXIT_ASSET_IO_FAILED
    assert err.getvalue().strip()
    assert ERR_ASSET_IO_FAILED in _codes(_log_records(workspace["logger"]))


def test_unknown_segment_label_returns_segment_failure(workspace):
    code, _, stderr, _ = _invoke(workspace, "--label", "0=basilar_artery")

    assert code == EXIT_SEGMENT_ANNOTATION_INVALID
    assert "命名段" in stderr


# --- 参数校验 ---------------------------------------------------------------

@pytest.mark.parametrize(
    "value", ["ICA_left", "x=ICA_left", "-1=ICA_left", "0="]
)
def test_malformed_label_is_argument_error(workspace, value):
    code, _, stderr, records = _invoke(workspace, "--label", value)

    assert code == EXIT_USAGE
    assert "参数错误" in stderr
    assert ERR_ARGUMENT_INVALID in _codes(records)


def test_negative_index_via_equals_form_reports_module_reason(workspace):
    """取值以 - 开头时用等号形式，模块自己的校验给出更具体的中文原因。"""
    code, _, stderr, records = _invoke(workspace, "--label=-1=ICA_left")

    assert code == EXIT_USAGE
    assert "非负" in stderr
    assert ERR_ARGUMENT_INVALID in _codes(records)


def test_duplicate_label_index_is_argument_error(workspace):
    code, _, _, _ = _invoke(workspace, "--label", "0=ICA_left", "--label", "0=ICA_right")
    assert code == EXIT_USAGE


def test_missing_meta_file_is_argument_error(workspace):
    code, _, stderr, _ = _invoke(workspace, "--meta", os.path.join(str(workspace["root"]), "x.json"))

    assert code == EXIT_USAGE
    assert "--meta" in stderr


def test_parse_label_map_and_meta_helpers(tmp_path):
    mapping, reason = parse_label_map(["0=ICA_left", " 3 = MCA_M1_left "])
    assert mapping == {0: "ICA_left", 3: "MCA_M1_left"}
    assert reason == ""

    assert parse_label_map(["nope"])[0] is None

    document, reason = load_meta_document(None)
    assert document == {} and reason == ""

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert load_meta_document(str(bad))[0] is None

    array = tmp_path / "array.json"
    array.write_text("[1, 2]", encoding="utf-8")
    assert load_meta_document(str(array))[0] is None


def test_help_exits_zero_without_traceback():
    assert run(["--help"], stdout=io.StringIO(), stderr=io.StringIO()) == EXIT_OK


def test_missing_required_flag_is_usage_error(workspace):
    """argparse 的用法错误同样走中文提示 + 结构化日志（不再直接写 sys.stderr 后退出）。"""
    err = io.StringIO()
    code = run(
        ["--input", "a.stl"], logger=workspace["logger"], stdout=io.StringIO(), stderr=err
    )

    assert code == EXIT_USAGE
    assert "参数错误" in err.getvalue()
    assert "usage:" in err.getvalue()  # 用法摘要仍然可见
    assert ERR_ARGUMENT_INVALID in _codes(_log_records(workspace["logger"]))


def test_module_entry_delegates_to_implementation():
    import sim.cli.preprocess as entry
    from sim.preprocess import cli

    assert entry.main is cli.main
    assert entry.run is cli.run
