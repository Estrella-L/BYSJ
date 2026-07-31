"""Property 3: 声明式文件校验与任务装载（任务 5.2）。

design.md「Correctness Properties」原文：

    *对于任意*合法的 Task_Script 或 Device_Library 型号文件，解析-序列化往返等价且加载
    成功，加载后器械近端位于 `start_position` 段起点、Session 与 `task_id` 关联、可选字段
    （`required_deployment`、`metrics_extensions`）缺省时不报错、出现时原样保留；
    *对于任意*从合法文件中删除任一必填字段或破坏其类型所得的变体，加载被拒绝且错误消息
    包含该字段名。

**Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.5, 20.4, 20.8, 20.11**

覆盖范围说明：本文件覆盖声明式文件层可验证的全部条款——
`sim/assessment/task_script.py`（Req 11.1–11.4、20.8、20.11）与
`sim/core/instruments/device_library.py`（Req 20.4）的解析-序列化往返、可选字段的
「缺省安全 / 出现时原样保留」、以及「删字段 / 坏类型 ⇒ 拒绝且错误消息含字段名」。
属性中「器械近端位于 `start_position` 段起点、Session 与 `task_id` 关联」（Req 11.5 的
真正装载动作）属于 SessionRunner 的职责（任务 10.4 尚未实现），由任务 10.5 的属性测试
覆盖；本文件在装载侧只断言当前可得的部分：`task_id` 的传播、`instruments` 缺省时回退到
`DEFAULT_INSTRUMENTS`（供 SessionRunner 归位使用）与已加载脚本的字段不变量。

生成口径：标识符取 `[a-z][a-z0-9_]{0,14}`（YAML 安全）；数值量级约束在 mm–N–s 一致单位制
的合理区间内并量化到 1e-4，使 YAML 落盘-读回保持精确相等。往返分支只生成**不含未知顶层
键**的文件：`to_mapping()` 按 schema 输出，未知顶层键不在往返契约内（嵌套的额外键则原样
保留，见 `tests/unit/test_device_library.py::test_extra_fields_are_preserved`）。
"""

from __future__ import annotations

import copy
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from sim.assessment.task_script import (
    DEFAULT_INSTRUMENTS,
    ERR_TASK_SCRIPT_INVALID,
    OPTIONAL_FIELDS,
    load_task_script,
    parse_task_script,
)
from sim.assessment.task_script import REQUIRED_FIELDS as TASK_REQUIRED_FIELDS
from sim.bus.schema import DEPLOYMENT_KINDS, INSTRUMENT_TYPES
from sim.core.instruments.device_library import (
    ERR_DEVICE_SPEC_INVALID,
    REQUIRED_BEHAVIOR_FIELDS,
    REQUIRED_GEOMETRY_FIELDS,
    REQUIRED_MATERIAL_FIELDS,
    load_device_library,
    load_device_spec,
    parse_device_spec,
)
from sim.core.instruments.device_library import REQUIRED_FIELDS as DEVICE_REQUIRED_FIELDS
from tests.pbt_settings import MAX_EXAMPLES

pytestmark = pytest.mark.property


# --- 通用生成器 -------------------------------------------------------------

identifiers = st.from_regex(r"[a-z][a-z0-9_]{0,14}", fullmatch=True)


def _q(value: float, digits: int = 4) -> float:
    return round(value, digits)


def _floats(lo: float, hi: float) -> st.SearchStrategy:
    return st.floats(
        min_value=lo, max_value=hi, allow_nan=False, allow_infinity=False
    ).map(_q)


#: 可选扩展字段承载的任意 YAML/JSON 结构（原样保留分支使用）。
_scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-1000, max_value=1000),
    _floats(-100.0, 100.0),
    identifiers,
)
json_values = st.recursive(
    _scalars,
    lambda children: st.one_of(
        st.lists(children, max_size=3),
        st.dictionaries(identifiers, children, max_size=3),
    ),
    max_leaves=6,
)


def _extras(reserved: Tuple[str, ...]) -> st.SearchStrategy:
    """嵌套映射内的额外键（不与必填键冲突），用于验证「原样保留」。"""
    return st.dictionaries(
        identifiers.filter(lambda k: k not in reserved), json_values, max_size=2
    )


def _dump(directory: Path, name: str, mapping: Dict[str, Any]) -> Path:
    path = directory / name
    path.write_text(
        yaml.safe_dump(mapping, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return path


# --- Task_Script 生成器（Req 11.2） -----------------------------------------

@st.composite
def metric_entries(draw) -> List[Dict[str, Any]]:
    names = draw(st.lists(identifiers, min_size=1, max_size=4, unique=True))
    entries = []  # type: List[Dict[str, Any]]
    for name in names:
        params = draw(_extras(("weight",)))
        if draw(st.booleans()):
            params["weight"] = draw(_floats(0.0, 1.0))
        entries.append({name: params})
    return entries


@st.composite
def instrument_entries(draw) -> List[Dict[str, Any]]:
    ids = draw(st.lists(identifiers, min_size=1, max_size=3, unique=True))
    out = []  # type: List[Dict[str, Any]]
    for instrument_id in ids:
        entry = {"device_id": draw(identifiers), "instrument_id": instrument_id}
        if draw(st.booleans()):
            entry["attached_parent"] = draw(identifiers)
        out.append(entry)
    return out


@st.composite
def required_deployments(draw) -> Dict[str, Any]:
    entry = {
        "instrument_id": draw(identifiers),
        "deployment_kind": draw(st.sampled_from(DEPLOYMENT_KINDS)),
    }  # type: Dict[str, Any]
    if draw(st.booleans()):
        entry["tolerance"] = draw(_floats(0.0, 10.0))
    entry.update(draw(_extras(("instrument_id", "deployment_kind", "tolerance"))))
    return entry


@st.composite
def valid_task_scripts(draw, optional: str = "any") -> Dict[str, Any]:
    """合法 Task_Script 映射；`optional` 为 none / all / any 控制可选字段是否出现。"""
    payload = {
        "task_id": draw(identifiers),
        "vessel_model": draw(identifiers),
        "start_position": draw(identifiers),
        "target": draw(identifiers),
        "time_limit_s": draw(_floats(0.1, 3600.0)),
        "metrics": draw(metric_entries()),
    }  # type: Dict[str, Any]
    if optional == "none":
        return payload

    def _include() -> bool:
        return True if optional == "all" else draw(st.booleans())

    if _include():
        payload["instruments"] = draw(instrument_entries())
    if _include():
        payload["required_deployment"] = draw(required_deployments())
    if _include():
        payload["metrics_extensions"] = draw(
            st.dictionaries(identifiers, json_values, max_size=3)
        )
    return payload


#: 破坏必填字段类型的取值（每一项都必须被拒绝，Req 11.3、11.4）。
_TASK_BAD_VALUES = {
    "task_id": (42, None, "", "   ", ["x"], {}, True),
    "vessel_model": (7, None, "", [], {"a": 1}, False),
    "start_position": (0, None, "", 3.5, ["a"]),
    "target": (-1, None, "", {}, ["a"]),
    "time_limit_s": ("300", None, 0, -1.0, True, [300.0], {}),
    "metrics": ({}, None, "procedure_time", 5, [], [None], ["x"], [{}], [{"a": 1, "b": 2}]),
}


@st.composite
def task_type_mutations(draw) -> Tuple[Dict[str, Any], str, Any]:
    payload = draw(valid_task_scripts())
    field = draw(st.sampled_from(TASK_REQUIRED_FIELDS))
    bad = draw(st.sampled_from(_TASK_BAD_VALUES[field]))
    payload[field] = bad
    return payload, field, bad


# --- Device_Library 生成器（Req 20.4） --------------------------------------

@st.composite
def valid_device_specs(draw) -> Dict[str, Any]:
    geometry = {
        "length_mm": draw(_floats(0.1, 2000.0)),
        "outer_diameter_mm": draw(_floats(0.05, 30.0)),
        "num_edges": draw(st.integers(min_value=1, max_value=200)),
    }  # type: Dict[str, Any]
    geometry.update(draw(_extras(REQUIRED_GEOMETRY_FIELDS)))
    material = {
        "young_modulus_mpa": draw(_floats(1.0, 3.0e5)),
        "poisson_ratio": draw(_floats(-0.99, 0.49)),
        "torsion_stiffness": draw(_floats(0.1, 1.0e4)),
    }  # type: Dict[str, Any]
    material.update(draw(_extras(REQUIRED_MATERIAL_FIELDS)))
    behavior = {
        "supports_deployment": draw(
            st.lists(st.sampled_from(DEPLOYMENT_KINDS), max_size=4)
        )
    }  # type: Dict[str, Any]
    behavior.update(draw(_extras(REQUIRED_BEHAVIOR_FIELDS)))
    return {
        "device_id": draw(identifiers),
        "instrument_type": draw(st.sampled_from(INSTRUMENT_TYPES)),
        "geometry_spec": geometry,
        "material_spec": material,
        "default_behavior": behavior,
    }


#: (字段路径, 非法取值)：每一项都必须被拒绝且错误消息含末级字段名（Req 20.4）。
_DEVICE_BAD_VALUES = (
    [(("device_id",), bad) for bad in (7, None, "", "  ", [], {}, True)]
    + [(("instrument_type",), bad) for bad in ("grabber", None, 5, "", ["guidewire"])]
    + [(("geometry_spec",), bad) for bad in ("1500", None, 5, [], True)]
    + [(("material_spec",), bad) for bad in ("x", None, 1.5, [], False)]
    + [(("default_behavior",), bad) for bad in ("release", None, 0, [], True)]
    + [(("geometry_spec", "length_mm"), bad) for bad in (0, -1.0, "1500", None, True)]
    + [(("geometry_spec", "outer_diameter_mm"), bad) for bad in (0, -0.5, "0.89", None)]
    + [(("geometry_spec", "num_edges"), bad) for bad in (4.5, 0, -3, "40", None, True)]
    + [(("material_spec", "young_modulus_mpa"), bad) for bad in (0, -1.0, "1.7e5", None)]
    + [(("material_spec", "poisson_ratio"), bad) for bad in (0.5, 1.0, -1.0, "0.3", None)]
    + [(("material_spec", "torsion_stiffness"), bad) for bad in (0, -5.0, "1e3", None)]
    + [
        (("default_behavior", "supports_deployment"), bad)
        for bad in ("release", ["teleport"], 5, {}, [None])
    ]
)


@st.composite
def device_type_mutations(draw) -> Tuple[Dict[str, Any], Tuple[str, ...], Any]:
    payload = draw(valid_device_specs())
    path, bad = draw(st.sampled_from(_DEVICE_BAD_VALUES))
    node = payload
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = bad
    return payload, path, bad


#: 型号文件的必填字段全集（含嵌套子字段）：(路径, 末级字段名)。
_DEVICE_REQUIRED_PATHS = (
    [((name,), name) for name in DEVICE_REQUIRED_FIELDS]
    + [(("geometry_spec", name), name) for name in REQUIRED_GEOMETRY_FIELDS]
    + [(("material_spec", name), name) for name in REQUIRED_MATERIAL_FIELDS]
    + [(("default_behavior", name), name) for name in REQUIRED_BEHAVIOR_FIELDS]
)


# --- 条款 1：Task_Script 解析-序列化往返等价且加载成功（Req 11.1、11.3） ------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payload=valid_task_scripts())
def test_property_03_task_script_round_trips_in_memory(payload):
    original = copy.deepcopy(payload)
    res = parse_task_script(payload, source="mem")
    assert res.is_ok, getattr(res, "error", None)
    assert res.value.to_mapping() == original


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payload=valid_task_scripts())
def test_property_03_task_script_round_trips_through_yaml_file(payload):
    original = copy.deepcopy(payload)
    directory = Path(tempfile.mkdtemp(prefix="cerebro-task-"))
    try:
        path = _dump(directory, "task.yaml", payload)
        assert yaml.safe_load(path.read_text(encoding="utf-8")) == original
        res = load_task_script(str(path))
        assert res.is_ok, getattr(res, "error", None)
        script = res.value
        assert script.to_mapping() == original
        assert script.source == str(path)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


# --- 条款 2：可选字段缺省不报错 / 出现时原样保留（Req 20.8、20.11） ----------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payload=valid_task_scripts(optional="none"))
def test_property_03_optional_fields_are_absent_safe(payload):
    original = copy.deepcopy(payload)
    script = parse_task_script(payload).unwrap()
    assert script.instruments is None
    assert script.required_deployment is None
    assert script.metrics_extensions is None
    assert script.present_optional_fields == ()
    # 缺省的可选字段不出现在往返结构中，且不凭空产生默认值
    assert script.to_mapping() == original
    assert set(script.to_mapping()) == set(TASK_REQUIRED_FIELDS)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payload=valid_task_scripts(optional="all"))
def test_property_03_optional_fields_are_preserved_verbatim(payload):
    original = copy.deepcopy(payload)
    script = parse_task_script(payload).unwrap()
    assert set(script.present_optional_fields) == set(OPTIONAL_FIELDS)
    assert script.required_deployment == original["required_deployment"]
    assert script.metrics_extensions == original["metrics_extensions"]
    assert script.to_mapping() == original
    # 深拷贝语义：改动源结构不回写到已解析对象
    payload["metrics_extensions"]["__probe__"] = 1
    payload["required_deployment"]["__probe__"] = 1
    assert "__probe__" not in script.metrics_extensions
    assert "__probe__" not in script.required_deployment


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payload=valid_task_scripts(optional="none"))
def test_property_03_explicit_null_optional_fields_are_accepted(payload):
    for name in OPTIONAL_FIELDS:
        payload[name] = None
    original = copy.deepcopy(payload)
    script = parse_task_script(payload).unwrap()
    assert script.resolved_instruments == DEFAULT_INSTRUMENTS
    assert script.to_mapping() == original


# --- 条款 3：加载成功后的脚本不变量（Req 11.5 中当前可得的部分） -------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payload=valid_task_scripts())
def test_property_03_loaded_script_invariants(payload):
    """`task_id` 传播、指标口径、`instruments` 缺省回退。

    注意：Req 11.5 的「Guidewire/Catheter 近端归位到 `start_position` 段起点、Session 与
    `task_id` 关联」需要 SessionRunner（任务 10.4），推迟到 10.x 的属性测试；这里断言
    装载所依赖的输入侧不变量。
    """
    original = copy.deepcopy(payload)
    script = parse_task_script(payload).unwrap()

    # Session 关联所依赖的 task_id 与 Vessel_Model / 起止段原样传播
    assert script.task_id == original["task_id"]
    assert script.vessel_model == original["vessel_model"]
    assert script.start_position == original["start_position"]
    assert script.target == original["target"]
    assert script.time_limit_s > 0.0

    # 指标顺序与权重与声明一致
    declared = [list(entry.keys())[0] for entry in original["metrics"]]
    assert list(script.metric_names) == declared
    for entry in original["metrics"]:
        name = list(entry.keys())[0]
        expected = entry[name].get("weight")
        if expected is None:
            assert script.weight_of(name) is None
        else:
            assert script.weight_of(name) == pytest.approx(expected)

    # 器械装载清单恒非空且 instrument_id 唯一（SessionRunner 据此归位近端）
    resolved = script.resolved_instruments
    assert len(resolved) >= 1
    assert len({ref.instrument_id for ref in resolved}) == len(resolved)
    if "instruments" in original:
        assert [ref.instrument_id for ref in resolved] == [
            entry["instrument_id"] for entry in original["instruments"]
        ]
    else:
        assert resolved == DEFAULT_INSTRUMENTS


# --- 条款 4：删字段 / 坏类型 ⇒ 拒绝且消息含字段名（Req 11.3、11.4） ----------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payload=valid_task_scripts(), field=st.sampled_from(TASK_REQUIRED_FIELDS))
def test_property_03_task_script_missing_required_field_is_rejected(payload, field):
    del payload[field]
    res = parse_task_script(payload, source="mem")
    assert res.is_err
    assert res.error.code == ERR_TASK_SCRIPT_INVALID
    assert res.error.field == field
    assert field in res.error.message
    assert field in res.error.as_context()["detail"]


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(mutation=task_type_mutations())
def test_property_03_task_script_corrupted_field_type_is_rejected(mutation):
    payload, field, bad = mutation
    res = parse_task_script(payload, source="mem")
    assert res.is_err, "{0}={1!r} 应被拒绝".format(field, bad)
    assert res.error.code == ERR_TASK_SCRIPT_INVALID
    assert field in res.error.field
    assert field in res.error.message


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payload=valid_task_scripts(optional="none"), deployment=required_deployments(),
       field=st.sampled_from(("instrument_id", "deployment_kind")))
def test_property_03_required_deployment_subfields_are_checked(payload, deployment, field):
    """`required_deployment` 出现时其子字段同样被校验（Req 20.8）。"""
    del deployment[field]
    payload["required_deployment"] = deployment
    res = parse_task_script(payload)
    assert res.is_err
    assert res.error.field == "required_deployment.{0}".format(field)
    assert field in res.error.message


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payload=valid_task_scripts(), field=st.sampled_from(TASK_REQUIRED_FIELDS))
def test_property_03_missing_field_is_rejected_when_loaded_from_file(payload, field):
    """删字段的变体经 YAML 文件加载同样被拒绝（Req 11.1、11.4）。"""
    del payload[field]
    directory = Path(tempfile.mkdtemp(prefix="cerebro-task-"))
    try:
        path = _dump(directory, "task.yaml", payload)
        res = load_task_script(str(path))
        assert res.is_err
        assert res.error.code == ERR_TASK_SCRIPT_INVALID
        assert field in res.error.message
    finally:
        shutil.rmtree(directory, ignore_errors=True)


# --- 条款 5：Device_Library 型号文件往返与加载（Req 20.4） -------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payload=valid_device_specs())
def test_property_03_device_spec_round_trips_in_memory(payload):
    original = copy.deepcopy(payload)
    res = parse_device_spec(payload, source="gen.yaml")
    assert res.is_ok, getattr(res, "error", None)
    spec = res.value
    assert spec.to_mapping() == original
    assert spec.device_id == original["device_id"]
    assert spec.instrument_type == original["instrument_type"]
    assert spec.length_mm == pytest.approx(original["geometry_spec"]["length_mm"])
    assert spec.num_edges == original["geometry_spec"]["num_edges"]
    assert spec.supports_deployment == tuple(
        original["default_behavior"]["supports_deployment"]
    )
    # 深拷贝语义：源结构改动不回写
    payload["geometry_spec"]["__probe__"] = 1
    assert "__probe__" not in spec.geometry_spec


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payloads=st.lists(valid_device_specs(), min_size=1, max_size=4))
def test_property_03_device_library_loads_every_valid_spec(payloads):
    """目录内每份合法型号都被加载且往返等价（device_id 唯一时无错误）。"""
    unique = {}  # type: Dict[str, Dict[str, Any]]
    for i, payload in enumerate(payloads):
        payload = copy.deepcopy(payload)
        payload["device_id"] = "{0}_{1}".format(payload["device_id"], i)
        unique[payload["device_id"]] = payload

    directory = Path(tempfile.mkdtemp(prefix="cerebro-devices-"))
    try:
        for device_id, payload in unique.items():
            path = _dump(directory, "{0}.yaml".format(device_id), payload)
            assert load_device_spec(str(path)).unwrap().to_mapping() == payload
        library = load_device_library(str(directory))
        assert library.errors == ()
        assert library.device_ids() == tuple(sorted(unique))
        for device_id, payload in unique.items():
            assert library.get(device_id).unwrap().to_mapping() == payload
    finally:
        shutil.rmtree(directory, ignore_errors=True)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(good=valid_device_specs(), broken=valid_device_specs(),
       mutation=st.sampled_from(_DEVICE_REQUIRED_PATHS))
def test_property_03_invalid_spec_is_skipped_and_valid_specs_remain(good, broken, mutation):
    """无效型号被跳过、其余型号继续加载，错误消息含文件名与字段名（Req 20.4）。"""
    path_keys, name = mutation
    good = copy.deepcopy(good)
    good["device_id"] = "good_device"
    broken = copy.deepcopy(broken)
    broken["device_id"] = "broken_device"
    node = broken
    for key in path_keys[:-1]:
        node = node[key]
    del node[path_keys[-1]]

    directory = Path(tempfile.mkdtemp(prefix="cerebro-devices-"))
    try:
        _dump(directory, "good.yaml", good)
        _dump(directory, "broken.yaml", broken)
        library = load_device_library(str(directory))
        assert library.device_ids() == ("good_device",)
        assert len(library.errors) == 1
        err = library.errors[0]
        assert err.code == ERR_DEVICE_SPEC_INVALID
        assert err.source == "broken.yaml"
        assert name in err.field
        assert name in err.message
        assert "broken.yaml" in err.message
    finally:
        shutil.rmtree(directory, ignore_errors=True)


# --- 条款 6：型号文件删字段 / 坏类型 ⇒ 拒绝且消息含字段名（Req 20.4） --------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(payload=valid_device_specs(), mutation=st.sampled_from(_DEVICE_REQUIRED_PATHS))
def test_property_03_device_spec_missing_required_field_is_rejected(payload, mutation):
    path_keys, name = mutation
    node = payload
    for key in path_keys[:-1]:
        node = node[key]
    del node[path_keys[-1]]
    res = parse_device_spec(payload, source="gen.yaml")
    assert res.is_err
    assert res.error.code == ERR_DEVICE_SPEC_INVALID
    assert res.error.field == ".".join(path_keys)
    assert name in res.error.message
    assert "gen.yaml" in res.error.message


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(mutation=device_type_mutations())
def test_property_03_device_spec_corrupted_field_type_is_rejected(mutation):
    payload, path_keys, bad = mutation
    name = path_keys[-1]
    res = parse_device_spec(payload, source="gen.yaml")
    assert res.is_err, "{0}={1!r} 应被拒绝".format(".".join(path_keys), bad)
    assert res.error.code == ERR_DEVICE_SPEC_INVALID
    assert name in res.error.field
    assert name in res.error.message


# --- 条款 7：内置声明式文件是上述属性的具体实例（Req 11.1、20.4） ------------

def test_property_03_builtin_files_satisfy_the_property(repo_root):
    task_path = repo_root / "data" / "tasks" / "MCA_M1_cannulation.yaml"
    raw = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    script = load_task_script(str(task_path)).unwrap()
    assert script.to_mapping() == raw
    assert script.task_id == raw["task_id"]

    library = load_device_library(str(repo_root / "data" / "devices"))
    assert library.errors == ()
    assert len(library) >= 2
    for device_id in library.device_ids():
        spec = library.get(device_id).unwrap()
        source = repo_root / "data" / "devices" / spec.source
        assert spec.to_mapping() == yaml.safe_load(source.read_text(encoding="utf-8"))
