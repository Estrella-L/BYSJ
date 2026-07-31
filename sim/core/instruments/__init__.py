"""器械抽象与注册表：`base.py` / `registry.py` / `guidewire.py` / `catheter.py`。

扩展新 instrument_type 的固定路径：新增一份 `data/devices/*.yaml` + 新增一个模块并调用
`register_instrument`，既有模块内容不变（Req 20.5）。
"""

from sim.core.instruments.base import (  # noqa: E402  (包内便捷再导出)
    ERR_DEVICE_SPEC_INVALID,
    GeometrySpec,
    Instrument,
    InstrumentSpec,
    InstrumentSpecError,
    MaterialSpec,
    Pose,
    SceneHandle,
    known_instrument_types,
)
from sim.core.instruments.registry import (  # noqa: E402
    INSTRUMENT_REGISTRY,
    InstrumentRegistryError,
    create_instrument,
    create_instruments,
    instrument_class_for,
    register_instrument,
    registered_instrument_types,
    registry_scope,
    unregister_instrument,
)

# 导入具体子类以触发注册（各文件调用 `register_instrument` 一次，Req 20.2）。
# 新增器械种类时只在此追加一行 import，既有子类文件内容不变（Req 20.5）。
from sim.core.instruments.catheter import Catheter  # noqa: E402,F401
from sim.core.instruments.guidewire import Guidewire  # noqa: E402,F401

__all__ = [
    "ERR_DEVICE_SPEC_INVALID",
    "GeometrySpec",
    "MaterialSpec",
    "Pose",
    "InstrumentSpec",
    "InstrumentSpecError",
    "Instrument",
    "SceneHandle",
    "known_instrument_types",
    "INSTRUMENT_REGISTRY",
    "InstrumentRegistryError",
    "register_instrument",
    "unregister_instrument",
    "registered_instrument_types",
    "instrument_class_for",
    "create_instrument",
    "create_instruments",
    "registry_scope",
    "Guidewire",
    "Catheter",
]
