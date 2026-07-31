"""instrument_type → Instrument 子类的注册表与工厂（Req 20.1、20.2、20.5）。

`register_instrument` 是唯一的扩展入口：新增器械种类时只写一个新模块

    @register_instrument("stent")
    class Stent(Instrument):
        def build(self, scene): ...

并补一份 `data/devices/*.yaml`，本文件与 `base.py` 无需改动（Req 20.5）——工厂按字典
查表构造，不含任何 instrument_type 的硬编码分支或白名单。注册同时会把该取值声明进
`base.known_instrument_types()`，使 `InstrumentSpec` 校验自动接纳新类型。

构造失败（未注册的类型、非法规格）以 `Err(InstrumentSpecError)` 返回；注册期的误用
（重名、非 Instrument 子类）是编程错误，直接抛异常。
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Tuple, Type

from sim.core.instruments.base import (
    ERR_DEVICE_SPEC_INVALID,
    Instrument,
    InstrumentSpec,
    InstrumentSpecError,
    declare_instrument_type,
    undeclare_instrument_type,
)
from sim.core.result import Err, Ok, Result

__all__ = [
    "INSTRUMENT_REGISTRY",
    "InstrumentRegistryError",
    "register_instrument",
    "unregister_instrument",
    "registered_instrument_types",
    "instrument_class_for",
    "create_instrument",
    "create_instruments",
    "registry_scope",
]


#: instrument_type → Instrument 子类。`guidewire.py` / `catheter.py` 各注册一次。
INSTRUMENT_REGISTRY = {}  # type: Dict[str, Type[Instrument]]


class InstrumentRegistryError(RuntimeError):
    """注册期误用（重名注册、非 Instrument 子类）——属于编程错误。"""


def register_instrument(type_name: str) -> Callable[[Type[Instrument]], Type[Instrument]]:
    """类装饰器：把 `type_name` 绑定到一个 `Instrument` 子类。

    同一取值重复注册同一个类是幂等的（便于模块重载）；绑定到不同类则抛
    `InstrumentRegistryError`，避免静默覆盖既有器械实现。
    """
    if not isinstance(type_name, str) or not type_name.strip():
        raise InstrumentRegistryError(
            "instrument_type 必须是非空字符串，实际为 {0!r}".format(type_name)
        )

    def decorator(cls: Type[Instrument]) -> Type[Instrument]:
        if not isinstance(cls, type) or not issubclass(cls, Instrument):
            raise InstrumentRegistryError(
                "{0!r} 不是 Instrument 子类，无法注册为 {1}".format(cls, type_name)
            )
        existing = INSTRUMENT_REGISTRY.get(type_name)
        if existing is not None and existing is not cls:
            raise InstrumentRegistryError(
                "instrument_type {0} 已被 {1} 注册，拒绝覆盖为 {2}".format(
                    type_name, existing.__name__, cls.__name__
                )
            )
        if existing is None:
            declare_instrument_type(type_name)
            INSTRUMENT_REGISTRY[type_name] = cls
        return cls

    return decorator


def unregister_instrument(type_name: str) -> None:
    """注销一个取值（主要供测试隔离；正常运行期不使用）。"""
    if INSTRUMENT_REGISTRY.pop(type_name, None) is not None:
        undeclare_instrument_type(type_name)


def registered_instrument_types() -> Tuple[str, ...]:
    """已注册的 instrument_type，按字典序返回。"""
    return tuple(sorted(INSTRUMENT_REGISTRY))


def instrument_class_for(type_name: str) -> Optional[Type[Instrument]]:
    """查表取子类，未注册返回 `None`。"""
    return INSTRUMENT_REGISTRY.get(type_name)


def create_instrument(spec: InstrumentSpec) -> Result[Instrument, InstrumentSpecError]:
    """按 `spec.instrument_type` 查表构造实例（工厂）。

    校验顺序：规格字段（含 instrument_type 取值域）→ 注册表查表 → 构造。
    """
    if not isinstance(spec, InstrumentSpec):
        return Err(
            InstrumentSpecError(
                field="spec",
                message="spec 必须是 InstrumentSpec，实际为 {0}".format(type(spec).__name__),
            )
        )
    res = spec.validate()
    if res.is_err:
        return Err(res.error)
    cls = INSTRUMENT_REGISTRY.get(spec.instrument_type)
    if cls is None:
        return Err(
            InstrumentSpecError(
                field="instrument_type",
                message="instrument_type {0} 尚未注册，已注册取值为 {1}".format(
                    spec.instrument_type, list(registered_instrument_types())
                ),
                code=ERR_DEVICE_SPEC_INVALID,
            )
        )
    return Ok(cls(spec))


def create_instruments(
    specs: Iterable[InstrumentSpec],
) -> Result[List[Instrument], InstrumentSpecError]:
    """批量构造：任一规格非法即整体返回首个 `Err`（同一 Session 多器械共存，Req 20.3）。"""
    built = []  # type: List[Instrument]
    for spec in specs:
        res = create_instrument(spec)
        if res.is_err:
            return Err(res.error)
        built.append(res.value)
    return Ok(built)


@contextmanager
def registry_scope() -> Iterator[Dict[str, Type[Instrument]]]:
    """临时注册作用域：退出时恢复注册表与取值域快照（测试期注册新类型用）。"""
    snapshot = dict(INSTRUMENT_REGISTRY)
    try:
        yield INSTRUMENT_REGISTRY
    finally:
        for name in list(INSTRUMENT_REGISTRY):
            if name not in snapshot:
                unregister_instrument(name)
        for name, cls in snapshot.items():
            if INSTRUMENT_REGISTRY.get(name) is not cls:
                INSTRUMENT_REGISTRY[name] = cls
                declare_instrument_type(name)
