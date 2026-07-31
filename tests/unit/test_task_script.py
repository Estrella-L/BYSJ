"""Task_Script 加载校验的单元测试（Req 11.1–11.4、20.8、20.11、20.12）。"""

from __future__ import annotations

import copy

import pytest
import yaml

from sim.assessment.task_script import (
    DEFAULT_INSTRUMENTS,
    ERR_TASK_SCRIPT_INVALID,
    OPTIONAL_FIELDS,
    REQUIRED_FIELDS,
    load_task_script,
    parse_task_script,
)

BUILTIN_TASK = "data/tasks/MCA_M1_cannulation.yaml"


def _valid_mapping():
    return {
        "task_id": "MCA_M1_cannulation",
        "vessel_model": "cada_001",
        "start_position": "aortic_arch_entry",
        "target": "MCA_M1_left",
        "time_limit_s": 300.0,
        "metrics": [
            {"procedure_time": {"weight": 0.3}},
            {"wall_contact_events": {"weight": 0.4}},
            {"path_length_ratio": {"weight": 0.3}},
        ],
    }


def test_builtin_task_script_loads(repo_root):
    res = load_task_script(str(repo_root / BUILTIN_TASK))
    assert res.is_ok, getattr(res, "error", None)
    script = res.value
    assert script.task_id == "MCA_M1_cannulation"
    assert script.vessel_model == "cada_001"
    assert script.start_position == "aortic_arch_entry"
    assert script.target == "MCA_M1_left"
    assert script.time_limit_s == pytest.approx(300.0)
    assert script.metric_names == (
        "procedure_time",
        "wall_contact_events",
        "path_length_ratio",
    )
    assert script.weight_of("wall_contact_events") == pytest.approx(0.4)
    assert [i.instrument_id for i in script.instruments] == ["gw_1", "cath_1"]
    assert script.instruments[0].attached_parent == "cath_1"
    assert script.instruments[1].attached_parent is None


def test_builtin_task_script_round_trips(repo_root):
    path = repo_root / BUILTIN_TASK
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    script = load_task_script(str(path)).unwrap()
    assert script.to_mapping() == raw


@pytest.mark.parametrize("missing", REQUIRED_FIELDS)
def test_missing_required_field_is_rejected_with_field_name(missing):
    payload = _valid_mapping()
    del payload[missing]
    res = parse_task_script(payload, source="mem")
    assert res.is_err
    assert res.error.code == ERR_TASK_SCRIPT_INVALID
    assert res.error.field == missing
    assert missing in res.error.message


@pytest.mark.parametrize(
    "field,bad_value",
    [
        ("task_id", 42),
        ("vessel_model", ""),
        ("start_position", None),
        ("target", ["MCA_M1_left"]),
        ("time_limit_s", "300"),
        ("time_limit_s", 0),
        ("metrics", {}),
        ("metrics", []),
    ],
)
def test_wrong_type_is_rejected_with_field_name(field, bad_value):
    payload = _valid_mapping()
    payload[field] = bad_value
    res = parse_task_script(payload)
    assert res.is_err
    assert res.error.code == ERR_TASK_SCRIPT_INVALID
    assert field in res.error.field
    assert field in res.error.message


def test_optional_fields_may_be_absent_and_fall_back_to_default_instruments():
    script = parse_task_script(_valid_mapping()).unwrap()
    assert script.instruments is None
    assert script.required_deployment is None
    assert script.metrics_extensions is None
    assert script.present_optional_fields == ()
    assert script.resolved_instruments == DEFAULT_INSTRUMENTS
    # 缺省的可选字段不出现在往返结构中
    assert set(script.to_mapping()) == set(REQUIRED_FIELDS)


def test_optional_extension_fields_are_preserved_verbatim():
    payload = _valid_mapping()
    payload["required_deployment"] = {
        "instrument_id": "stent_1",
        "deployment_kind": "expand",
        "tolerance": 1.5,
    }
    payload["metrics_extensions"] = {
        "stent_deployment_accuracy_mm": {"weight": 0.2, "nested": [1, 2]}
    }
    original = copy.deepcopy(payload)
    script = parse_task_script(payload).unwrap()
    assert script.required_deployment == original["required_deployment"]
    assert script.metrics_extensions == original["metrics_extensions"]
    assert set(script.present_optional_fields) == {
        "required_deployment",
        "metrics_extensions",
    }
    assert script.to_mapping() == original
    # 深拷贝：改动源结构不影响已解析对象
    payload["metrics_extensions"]["stent_deployment_accuracy_mm"]["weight"] = 9.9
    assert script.metrics_extensions["stent_deployment_accuracy_mm"]["weight"] == 0.2


def test_required_deployment_enum_is_checked():
    payload = _valid_mapping()
    payload["required_deployment"] = {
        "instrument_id": "stent_1",
        "deployment_kind": "explode",
    }
    res = parse_task_script(payload)
    assert res.is_err
    assert res.error.field == "required_deployment.deployment_kind"
    assert "deployment_kind" in res.error.message


def test_null_optional_fields_round_trip_as_null():
    payload = _valid_mapping()
    for name in OPTIONAL_FIELDS:
        payload[name] = None
    script = parse_task_script(payload).unwrap()
    assert script.resolved_instruments == DEFAULT_INSTRUMENTS
    assert script.to_mapping() == payload


def test_duplicate_instrument_id_is_rejected():
    payload = _valid_mapping()
    payload["instruments"] = [
        {"device_id": "terumo_radifocus_035", "instrument_id": "gw_1"},
        {"device_id": "generic_5f_catheter", "instrument_id": "gw_1"},
    ]
    res = parse_task_script(payload)
    assert res.is_err
    assert res.error.field == "instruments[1].instrument_id"


def test_instrument_entry_missing_device_id_is_rejected():
    payload = _valid_mapping()
    payload["instruments"] = [{"instrument_id": "gw_1"}]
    res = parse_task_script(payload)
    assert res.is_err
    assert "device_id" in res.error.field
    assert "device_id" in res.error.message


def test_metrics_entry_must_be_single_key_mapping():
    payload = _valid_mapping()
    payload["metrics"] = [{"procedure_time": {}, "path_length_ratio": {}}]
    res = parse_task_script(payload)
    assert res.is_err
    assert res.error.field == "metrics[0]"


def test_missing_file_returns_err_not_exception(tmp_path):
    res = load_task_script(str(tmp_path / "nope.yaml"))
    assert res.is_err
    assert res.error.code == ERR_TASK_SCRIPT_INVALID
    assert res.error.field == "file"


def test_malformed_yaml_returns_err(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("task_id: [unclosed\n", encoding="utf-8")
    res = load_task_script(str(bad))
    assert res.is_err
    assert res.error.field == "yaml"
