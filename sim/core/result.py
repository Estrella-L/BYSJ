"""`Result[T, E]` 风格返回（design.md「Error Handling 原则 2」）。

可预期的失败（消息校验、文件解析、写库）一律以 `Ok`/`Err` 返回，异常只保留给真正的
编程错误（如 `units.UnitSystemError`）。这样调用方在类型层面被迫处理失败分支，也便于
属性测试对「拒绝」路径做断言。

用法：

    res = decode(raw)
    if res.is_err:
        logger.error(res.error.code, **res.error.as_context())
        return
    envelope = res.value
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Generic, TypeVar, Union

__all__ = ["Ok", "Err", "Result", "UnwrapError"]

T = TypeVar("T")
U = TypeVar("U")
E = TypeVar("E")


class UnwrapError(RuntimeError):
    """在错误分支上取值（或反之）——属于编程错误。"""


@dataclass(frozen=True)
class Ok(Generic[T]):
    """成功分支，携带值。"""

    value: T

    @property
    def is_ok(self) -> bool:
        return True

    @property
    def is_err(self) -> bool:
        return False

    @property
    def error(self) -> Any:
        raise UnwrapError("Ok 没有 error")

    def unwrap(self) -> T:
        return self.value

    def map(self, fn: Callable[[T], U]) -> "Ok[U]":
        return Ok(fn(self.value))


@dataclass(frozen=True)
class Err(Generic[E]):
    """失败分支，携带错误对象（通常含错误目录中的 `code`）。"""

    error: E

    @property
    def is_ok(self) -> bool:
        return False

    @property
    def is_err(self) -> bool:
        return True

    @property
    def value(self) -> Any:
        raise UnwrapError("Err 没有 value")

    def unwrap(self) -> Any:
        raise UnwrapError("unwrap 了一个 Err: {0!r}".format(self.error))

    def map(self, fn: Callable[[Any], Any]) -> "Err[E]":
        return self


Result = Union[Ok[T], Err[E]]
