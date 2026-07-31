"""PULL 侧收取器：非阻塞取走本 tick 的全部命令并按 `device_id` 聚合（Req 6.2、6.4）。

design.md 的时序：`PULL->>SC: 非阻塞收取本 tick 全部命令并按 device_id 聚合`。因此
`Puller.drain()` 一次调用就把套接字队列排空（受 `max_messages` 保护，避免高频输入
把一个 tick 拖长），按到达顺序分类到 `CommandBatch` 的各个桶里；InsertionEvent 另有
`aggregate_insertions()` 把同一 tick 内同一 `device_id` 的增量求和，这正是 Property 8
所说的「截至该 tick 的事件聚合量」。

解码失败与走错通道的消息不会中断本 tick：它们进入 `rejected`（可选地写一条结构化
日志），其余命令照常交付（Error Handling 原则 2）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from sim.bus import schema
from sim.bus.envelope import decode
from sim.bus.schema import SchemaError
from sim.bus.transport import (
    BusConfig,
    BusError,
    open_pull_transport,
    type_not_on_channel,
)
from sim.core.result import Err, Ok, Result

__all__ = [
    "DEFAULT_MAX_DRAIN",
    "InsertionAggregate",
    "CommandBatch",
    "Puller",
    "open_puller",
]

#: 单次 drain 最多收取的消息条数：即使客户端疯狂发送，一个 tick 也不会被无限拖长。
DEFAULT_MAX_DRAIN = 4096

_BUCKETS = {
    schema.MessageType.INSERTION: "insertions",
    schema.MessageType.DEPLOYMENT: "deployments",
    schema.MessageType.FLUOROSCOPY: "fluoroscopy",
    schema.MessageType.CONTRAST: "contrast",
    schema.MessageType.SESSION: "session",
    schema.MessageType.RECOVERY: "recovery",
}


@dataclass(frozen=True)
class InsertionAggregate(object):
    """同一 tick 内某个 `device_id` 的推进-旋转聚合量（mm / 度）。"""

    device_id: str
    dz: float
    dtheta: float
    count: int
    latest_timestamp: float
    source_ids: Tuple[str, ...]


@dataclass(frozen=True)
class CommandBatch(object):
    """一个 tick 收到的全部命令，各桶内保持 PUSH 侧的发送顺序（Property 4）。"""

    insertions: Tuple[Any, ...] = ()
    deployments: Tuple[Any, ...] = ()
    fluoroscopy: Tuple[Any, ...] = ()
    contrast: Tuple[Any, ...] = ()
    session: Tuple[Any, ...] = ()
    recovery: Tuple[Any, ...] = ()
    rejected: Tuple[SchemaError, ...] = ()

    @property
    def accepted_count(self) -> int:
        return sum(
            len(getattr(self, name))
            for name in ("insertions", "deployments", "fluoroscopy", "contrast", "session", "recovery")
        )

    @property
    def is_empty(self) -> bool:
        return self.accepted_count == 0 and not self.rejected

    def aggregate_insertions(self) -> Dict[str, InsertionAggregate]:
        """按 `device_id` 聚合：`dz` / `dtheta` 求和，时间戳取该 device 最后一个事件。

        返回字典按 `device_id` 首次出现的顺序排列，使下游应用边界条件的顺序确定。
        """
        order = []  # type: List[str]
        acc = {}  # type: Dict[str, Dict[str, Any]]
        for event in self.insertions:
            slot = acc.get(event.device_id)
            if slot is None:
                order.append(event.device_id)
                slot = {"dz": 0.0, "dtheta": 0.0, "count": 0, "ts": 0.0, "sources": []}
                acc[event.device_id] = slot
            slot["dz"] += float(event.dz)
            slot["dtheta"] += float(event.dtheta)
            slot["count"] += 1
            slot["ts"] = float(event.timestamp)
            if event.source_id not in slot["sources"]:
                slot["sources"].append(event.source_id)

        out = {}  # type: Dict[str, InsertionAggregate]
        for device_id in order:
            slot = acc[device_id]
            out[device_id] = InsertionAggregate(
                device_id=device_id,
                dz=slot["dz"],
                dtheta=slot["dtheta"],
                count=slot["count"],
                latest_timestamp=slot["ts"],
                source_ids=tuple(slot["sources"]),
            )
        return out


class Puller(object):
    """从一个 `recv_nowait()` 接收口排空命令队列。

    接收口既可是真实 PULL 套接字，也可是进程内替身，两者共用同一消息契约。
    """

    def __init__(
        self,
        transport: Any,
        logger: Any = None,
        max_messages: int = DEFAULT_MAX_DRAIN,
    ) -> None:
        if max_messages < 1:
            raise ValueError("max_messages 必须为正，实际为 {0}".format(max_messages))
        self._transport = transport
        self._logger = logger
        self._max_messages = max_messages
        self._received = 0
        self._rejected = 0
        self._truncated_drains = 0

    def drain(self) -> CommandBatch:
        """非阻塞收取本 tick 全部命令；队列空即返回，绝不等待。"""
        buckets = dict((name, []) for name in set(_BUCKETS.values()))  # type: Dict[str, List[Any]]
        rejected = []  # type: List[SchemaError]

        for _ in range(self._max_messages):
            raw = self._transport.recv_nowait()
            if raw is None:
                break
            self._received += 1
            res = decode(raw)
            if res.is_err:
                self._note_rejected(rejected, res.error)
                continue
            msg_type = res.value.type
            bucket = _BUCKETS.get(msg_type)
            if bucket is None:
                self._note_rejected(rejected, type_not_on_channel(msg_type, "PULL"))
                continue
            buckets[bucket].append(res.value.payload)
        else:
            # 队列里还有消息：留给下一个 tick，并记一次截断以便诊断。
            self._truncated_drains += 1

        return CommandBatch(
            insertions=tuple(buckets["insertions"]),
            deployments=tuple(buckets["deployments"]),
            fluoroscopy=tuple(buckets["fluoroscopy"]),
            contrast=tuple(buckets["contrast"]),
            session=tuple(buckets["session"]),
            recovery=tuple(buckets["recovery"]),
            rejected=tuple(rejected),
        )

    @property
    def received_count(self) -> int:
        return self._received

    @property
    def rejected_count(self) -> int:
        return self._rejected

    @property
    def truncated_drains(self) -> int:
        return self._truncated_drains

    @property
    def endpoint(self) -> Optional[str]:
        return getattr(self._transport, "endpoint", None)

    def close(self) -> None:
        close = getattr(self._transport, "close", None)
        if close is not None:
            close()

    def __enter__(self) -> "Puller":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _note_rejected(self, sink: List[SchemaError], error: SchemaError) -> None:
        self._rejected += 1
        sink.append(error)
        if self._logger is not None:
            self._logger.error(error.code, **error.as_context())


def open_puller(
    cfg: BusConfig,
    context: Any = None,
    logger: Any = None,
    max_messages: int = DEFAULT_MAX_DRAIN,
) -> Result[Puller, BusError]:
    """绑定配置中的 PULL 端口并返回收取器；端口占用时返回 `bus_port_unavailable`。"""
    res = open_pull_transport(cfg, context)
    if res.is_err:
        if logger is not None:
            logger.error(res.error.code, **res.error.as_context())
        return Err(res.error)
    return Ok(Puller(res.value, logger=logger, max_messages=max_messages))
