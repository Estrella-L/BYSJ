"""PUB 侧发布器：按 topic 广播 `state.*` / `diag.*` / `session.*`（Req 6.1、6.4、6.6）。

每个 topic 是一条独立通道，`seq` 在通道内单调递增且连续，订阅端据此检测丢帧
（`bus_stream_gap`，任务 2.3）。发布器本身不认识 Runtime_Mode，Desktop 与 VR 共用
同一实例（Req 6.6）。

发布器只依赖一个 `send(topic, raw)` 发送口，因此既可挂真实 PUB 套接字，也可挂
`tests/fakes/in_memory_bus.py` 的进程内替身；墙钟通过 `clock` 注入，便于测试构造
确定性的 `t_wall_ns`（Req 6.5 的延迟统计基于该字段）。

用法：

    pub = open_publisher(BusConfig()).unwrap()
    res = pub.publish_instruments(frame)          # Result[SentMessage, SchemaError]
    if res.is_err:
        logger.error(res.error.code, **res.error.as_context())
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from sim.bus import envelope, schema
from sim.bus.schema import SchemaError
from sim.bus.transport import (
    BusConfig,
    BusError,
    ChannelSequencer,
    SentMessage,
    encode_next,
    open_pub_transport,
    type_not_on_channel,
)
from sim.core.result import Err, Ok, Result

__all__ = ["Publisher", "open_publisher"]


class Publisher(object):
    """把载荷对象校验、编码并按 topic 发布出去。"""

    def __init__(
        self,
        transport: Any,
        clock: Callable[[], int] = envelope.now_wall_ns,
        logger: Any = None,
    ) -> None:
        self._transport = transport
        self._clock = clock
        self._logger = logger
        self._seq = ChannelSequencer()
        self._sent = 0
        self._rejected = 0

    # --- 通用发布口 ---------------------------------------------------------

    def publish(self, msg_type: str, payload: Any) -> Result[SentMessage, SchemaError]:
        """发布一条 PUB 通道消息；命令类型或非法载荷被拒绝且不占用 seq。"""
        if msg_type not in schema.PUB_TYPES:
            return self._reject(type_not_on_channel(msg_type, "PUB"))

        res = encode_next(self._seq, msg_type, payload, self._clock)
        if res.is_err:
            return self._reject(res.error)

        message = res.value
        self._transport.send(message.topic, message.raw)
        self._sent += 1
        return Ok(message)

    # --- 各 topic 的便捷入口（design.md 的方向表） --------------------------

    def publish_instruments(self, frame: Any) -> Result[SentMessage, SchemaError]:
        """`state.instruments`：每个 Physics_Tick 一帧（Req 3.5）。"""
        return self.publish(schema.MessageType.STATE_INSTRUMENTS, frame)

    def publish_contacts(self, batch: Any) -> Result[SentMessage, SchemaError]:
        """`state.contacts`：本 tick 的接触事件集合，可为空集（Req 4.3、4.4）。"""
        return self.publish(schema.MessageType.STATE_CONTACTS, batch)

    def publish_deployment(self, event: Any) -> Result[SentMessage, SchemaError]:
        """`state.deployment`：已生效的器械高阶动作（Req 20.7）。"""
        return self.publish(schema.MessageType.STATE_DEPLOYMENT, event)

    def publish_diagnostics(self, diag: Any) -> Result[SentMessage, SchemaError]:
        """`diag.simulation`：频率与耗时统计（Req 5.2、14.9）。"""
        return self.publish(schema.MessageType.DIAG_SIMULATION, diag)

    def publish_alert(self, alert: Any) -> Result[SentMessage, SchemaError]:
        """`diag.alert`：降级/发散/过载等告警。"""
        return self.publish(schema.MessageType.DIAG_ALERT, alert)

    def publish_session_state(self, snapshot: Any) -> Result[SentMessage, SchemaError]:
        """`session.state`：进行中的指标快照（Req 12.1）。"""
        return self.publish(schema.MessageType.SESSION_STATE, snapshot)

    def publish_session_summary(self, summary: Any) -> Result[SentMessage, SchemaError]:
        """`session.summary`：Session 结束汇总（Req 13.2）。"""
        return self.publish(schema.MessageType.SESSION_SUMMARY, summary)

    # --- 可观测状态 ---------------------------------------------------------

    def next_seq(self, msg_type: str) -> int:
        """该通道下一条消息的 seq（也等于已发出条数），供测试断言单调性。"""
        return self._seq.peek(msg_type)

    def seq_counters(self) -> Dict[str, int]:
        return self._seq.counters()

    @property
    def sent_count(self) -> int:
        return self._sent

    @property
    def rejected_count(self) -> int:
        return self._rejected

    @property
    def endpoint(self) -> Optional[str]:
        return getattr(self._transport, "endpoint", None)

    def close(self) -> None:
        close = getattr(self._transport, "close", None)
        if close is not None:
            close()

    def __enter__(self) -> "Publisher":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _reject(self, error: SchemaError) -> Result[SentMessage, SchemaError]:
        self._rejected += 1
        if self._logger is not None:
            self._logger.error(error.code, **error.as_context())
        return Err(error)


def open_publisher(
    cfg: BusConfig,
    context: Any = None,
    clock: Callable[[], int] = envelope.now_wall_ns,
    logger: Any = None,
) -> Result[Publisher, BusError]:
    """绑定配置中的 PUB 端口并返回发布器；端口占用时返回 `bus_port_unavailable`。"""
    res = open_pub_transport(cfg, context)
    if res.is_err:
        if logger is not None:
            logger.error(res.error.code, **res.error.as_context())
        return Err(res.error)
    return Ok(Publisher(res.value, clock=clock, logger=logger))
