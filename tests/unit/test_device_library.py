"""Device_Library 加载校验的单元测试（Req 20.4、20.5）。"""

from __future__ import annotations

import copy

import pytest
import yaml

from sim.core.instruments.device_library import (
    ERR_DEVICE_SPEC_INVALID,
    REQUIRED_FIELDS,
    load_device_library,
    load_device_spec,
    parse_device_spec,
)

DEVICE_DIR = "data/devices"


def _valid_mapping():
    return {
        "device_id": "terumo_radifocus_035",
        "instrument_type": "guidewire",
        "geometry_spec": {
            "length_mm": 1500.0,
            "outer_diameter_mm": 0.89,
            "num_edges": 40,
        },
        "material_spec": {
            "young_modulus_mpa": 1.7e5,
            "poisson_ratio": 0.3,
            "torsion_stiffness": 1.0e3,
        },
        "default_behavior": {"supports_deployment": []},
    }


def test_builtin_library_loads_guidewire_and_catheter(repo_root):
    library = load_device_library(str(repo_root / DEVICE_DIR))
    assert library.errors == ()
    assert library.device_ids() == ("generic_5f_catheter", "terumo_radifocus_035")
    gw = library.get("terumo_radifocus_035").unwrap()
    assert gw.instrument_type == "guidewire"
    assert gw.length_mm == pytest.approx(1500.0)
    assert gw.outer_diameter_mm == pytest.approx(0.89)
    assert gw.num_edges == 40
    assert gw.young_modulus_mpa == pytest.approx(1.7e5)
    assert gw.supports_deployment == ()
    cath = library.get("generic_5f_catheter").unwrap()
    assert cath.instrument_type == "catheter"
    assert cath.outer_diameter_mm == pytest.approx(1.67)
    assert [s.device_id for s in library.of_type("catheter")] == ["generic_5f_catheter"]


def test_builtin_specs_round_trip(repo_root):
    for name in ("terumo_radifocus_035", "generic_5f_catheter"):
        path = repo_root / DEVICE_DIR / "{0}.yaml".format(name)
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        spec = load_device_spec(str(path)).unwrap()
        assert spec.to_mapping() == raw


def test_unknown_device_id_returns_err(repo_root):
    library = load_device_library(str(repo_root / DEVICE_DIR))
    res = library.get("no_such_device")
    assert res.is_err
    assert res.error.code == ERR_DEVICE_SPEC_INVALID
    assert res.error.field == "device_id"


@pytest.mark.parametrize("missing", REQUIRED_FIELDS)
def test_missing_required_field_is_rejected_with_field_name(missing):
    payload = _valid_mapping()
    del payload[missing]
    res = parse_device_spec(payload, source="gw.yaml")
    assert res.is_err
    assert res.error.code == ERR_DEVICE_SPEC_INVALID
    assert res.error.field == missing
    assert missing in res.error.message
    assert "gw.yaml" in res.error.message


@pytest.mark.parametrize(
    "path,bad_value",
    [
        (("device_id",), 7),
        (("instrument_type",), "grabber"),
        (("instrument_type",), None),
        (("geometry_spec",), "1500"),
        (("geometry_spec", "length_mm"), 0),
        (("geometry_spec", "outer_diameter_mm"), -0.5),
        (("geometry_spec", "num_edges"), 4.5),
        (("geometry_spec", "num_edges"), 0),
        (("material_spec", "young_modulus_mpa"), "1.7e5"),
        (("material_spec", "poisson_ratio"), 0.5),
        (("material_spec", "torsion_stiffness"), 0),
        (("default_behavior", "supports_deployment"), "release"),
        (("default_behavior", "supports_deployment"), ["teleport"]),
    ],
)
def test_illegal_values_are_rejected_with_field_name(path, bad_value):
    payload = _valid_mapping()
    node = payload
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = bad_value
    res = parse_device_spec(payload, source="gw.yaml")
    assert res.is_err
    assert res.error.code == ERR_DEVICE_SPEC_INVALID
    assert path[-1] in res.error.field
    assert path[-1] in res.error.message


def test_missing_nested_field_names_the_subfield():
    payload = _valid_mapping()
    del payload["material_spec"]["poisson_ratio"]
    res = parse_device_spec(payload, source="gw.yaml")
    assert res.is_err
    assert res.error.field == "material_spec.poisson_ratio"
    assert "poisson_ratio" in res.error.message


def test_reserved_instrument_types_are_accepted():
    payload = _valid_mapping()
    payload["device_id"] = "future_stent"
    payload["instrument_type"] = "stent"
    payload["default_behavior"]["supports_deployment"] = ["release", "expand"]
    spec = parse_device_spec(payload).unwrap()
    assert spec.instrument_type == "stent"
    assert spec.supports_deployment == ("release", "expand")


def test_extra_fields_are_preserved():
    payload = _valid_mapping()
    payload["geometry_spec"]["tip_curve_deg"] = 45.0
    original = copy.deepcopy(payload)
    spec = parse_device_spec(payload).unwrap()
    assert spec.geometry_spec["tip_curve_deg"] == pytest.approx(45.0)
    assert spec.to_mapping() == original


def _write(directory, name, mapping):
    path = directory / name
    path.write_text(
        yaml.safe_dump(mapping, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return path


def test_invalid_spec_is_skipped_and_remaining_specs_load(tmp_path, tmp_log_dir):
    from sim.core.logging_setup import JsonlLogger

    good = _valid_mapping()
    _write(tmp_path, "good.yaml", good)

    broken = _valid_mapping()
    broken["device_id"] = "broken_wire"
    del broken["material_spec"]
    _write(tmp_path, "broken.yaml", broken)

    (tmp_path / "unparsable.yaml").write_text("device_id: [oops\n", encoding="utf-8")

    logger = JsonlLogger("sim", str(tmp_log_dir))
    library = load_device_library(str(tmp_path), logger=logger)

    assert library.device_ids() == ("terumo_radifocus_035",)
    assert len(library.errors) == 2
    assert all(e.code == ERR_DEVICE_SPEC_INVALID for e in library.errors)
    sources = sorted(e.source for e in library.errors)
    assert sources == ["broken.yaml", "unparsable.yaml"]
    from pathlib import Path

    logged = Path(logger.path_for()).read_text(encoding="utf-8")
    assert logged.count(ERR_DEVICE_SPEC_INVALID) == 2


def test_duplicate_device_id_across_files_is_skipped(tmp_path):
    _write(tmp_path, "a.yaml", _valid_mapping())
    _write(tmp_path, "b.yaml", _valid_mapping())
    library = load_device_library(str(tmp_path))
    assert library.device_ids() == ("terumo_radifocus_035",)
    assert len(library.errors) == 1
    assert library.errors[0].field == "device_id"
    assert library.errors[0].source == "b.yaml"


def test_empty_directory_yields_empty_library(tmp_path):
    library = load_device_library(str(tmp_path))
    assert len(library) == 0
    assert library.errors == ()
