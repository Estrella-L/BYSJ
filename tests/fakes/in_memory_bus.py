"""进程内 Message_Bus 替身：与真实总线共用同一消息契约（任务 2.1，供 Property 4 使用）。

替身只替换「字节怎么送到对端」这一层，编解码、每通道 `seq`、topic 前缀过滤、PULL 侧
非阻塞排空全部走 `sim/bus/` 的真实实现，因此属性测试在这里断言的性质对真实 ZeroMQ
传输同样成立（真实传输的额外部分——端口绑定与跨进程收发——由集成测试覆盖）。

语义对齐要点：

- PUB 是「广播 + 无缓存」：只有在发布时刻已存在的订阅者会收到该消息（慢加入者丢帧）。
- SUB 端按 topic 前缀过滤，前缀集合缺省为 `schema.TOPIC_PREFIXES`。
- PUSH/PULL 是全量、保序的单一队列，`Puller.drain()` 一次取空。

用法：

    bus = InMemoryBus()
    sub = bus.subscribe("state.")          # 只订阅状态通道
    pub = bus.publisher()
    pub.publish_instruments(frame)
    envelopes = sub.poll()                 # [Envelope(type='state.instruments', seq=0, ...)]

    client = bus.client()                  # PUSH 侧
    client.send_insertion(InsertionEvent(...))
    batch = bus.puller().drain()           # 按 device_id 聚合：batch.aggregate_insertions()
"""

from __future__ import annotations

from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple

from sim.bus import schema
from sim.bus.envelope import Envelope, decode
from sim.bus.publisher import Publisher
from sim.bus.puller import DEFAULT_MAX_DRAIN, Puller
from sim.bus.schema import SchemaError
from sim.bus.transport import ChannelSequencer, SentMessage, encode_next, type_not_on_channel
from sim.core.result import Err, Ok, Result

__all__ = [
    "SteppingClock",
    "InMemorySubscriber",
    "InMemoryCommandClient",
    "InMemoryBus",
]


class SteppingClock(object):
    """确定性墙钟（ns）：每次调用前进固定步长，便于断言 `t_wall_ns` 单调递增。"""

    def __init__(self, start_ns: int = 0, step_ns: int = 1_000_000) -> None:
        self.value = int(start_ns)
        self.step_ns = int(step_ns)

    def __call__(self) -> int:
        current = self.value
        self.value += self.step_ns
        return current


class InMemorySubscriber(object):
    """SUB 端替身：按 topic 前缀过滤并缓存收到的原始帧。"""

    def __init__(self, prefixes: Sequence[str] = schema.TOPIC_PREFIXES) -> None:
        self.prefixes = tuple(prefixes)
        self._inbox = deque()  # type: Deque[Tuple[str, bytes]]
        self.history = []  # type: List[Tuple[str, bytes]]

    def matches(self, topic: str) -> bool:
        return bool(self.prefixes) and topic.startswith(self.prefixes)

    def offer(self, topic: str, raw: bytes) -> bool:
        """总线在发布时调用；返回该订阅者是否接收了这一帧。"""
        if not self.matches(topic):
            return False
        self._inbox.append((topic, bytes(raw)))
        self.history.append((topic, bytes(raw)))
        return True

    @property
    def pending(self) -> int:
        return len(self._inbox)

    def poll_raw(self) -> List[Tuple[str, bytes]]:
        """取走并返回全部待处理帧的 `(topic, raw)`。"""
        out = list(self._inbox)
        self._inbox.clear()
        return out

    def poll_results(self) -> List[Result[Envelope, SchemaError]]:
        """取走全部待处理帧并逐条解码（保留失败分支，供负例测试断言）。"""
        return [decode(raw) for _, raw in self.poll_raw()]

    def poll(self) -> List[Envelope]:
        """取走全部待处理帧并解码；出现解码失败即抛 `UnwrapError`（测试应当立即失败）。"""
        return [res.unwrap() for res in self.poll_results()]

    def topics(self) -> List[str]:
        """历史上收到的 topic 序列，便于断言路由集合。"""
        return [topic for topic, _ in self.history]


class _FanoutTransport(object):
    """PUB 发送口替身：把 `(topic, raw)` 扇出给当前所有匹配的订阅者。"""

    def __init__(self, bus: "InMemoryBus") -> None:
        self._bus = bus
        self.endpoint = "inproc://pub"
        self.sent = []  # type: List[Tuple[str, bytes]]

    def send(self, topic: str, raw: bytes) -> None:
        self.sent.append((topic, bytes(raw)))
        self._bus._fanout(topic, raw)

    def close(self) -> None:  # 替身无资源可释放，仅满足接口
        return None


class _QueueTransport(object):
    """PULL 接收口替身：从命令队列非阻塞取一条。"""

    def __init__(self, queue: Deque[bytes]) -> None:
        self._queue = queue
        self.endpoint = "inproc://pull"

    def recv_nowait(self) -> Optional[bytes]:
        if not self._queue:
            return None
        return self._queue.popleft()

    def close(self) -> None:
        return None


class InMemoryCommandClient(object):
    """PUSH 端替身（客户端侧）：用同一编码路径与每通道 seq 发送命令。"""

    def __init__(self, queue: Deque[bytes], clock: Callable[[], int]) -> None:
        self._queue = queue
        self._clock = clock
        self._seq = ChannelSequencer()

    def send(self, msg_type: str, payload: Any) -> Result[SentMessage, SchemaError]:
        """校验并编码后入队；命令通道之外的类型与非法载荷被拒绝且不占用 seq。"""
        if msg_type not in schema.COMMAND_TYPES:
            return Err(type_not_on_channel(msg_type, "PUSH"))
        res = encode_next(self._seq, msg_type, payload, self._clock)
        if res.is_err:
            return Err(res.error)
        self._queue.append(res.value.raw)
        return Ok(res.value)

    def send_raw(self, raw: bytes) -> None:
        """直接注入原始字节，供解码失败路径的负例测试使用。"""
        self._queue.append(bytes(raw))

    def send_insertion(self, event: Any) -> Result[SentMessage, SchemaError]:
        return self.send(schema.MessageType.INSERTION, event)

    def send_deployment(self, event: Any) -> Result[SentMessage, SchemaError]:
        return self.send(schema.MessageType.DEPLOYMENT, event)

    def send_fluoroscopy(self, command: Any) -> Result[SentMessage, SchemaError]:
        return self.send(schema.MessageType.FLUOROSCOPY, command)

    def send_contrast(self, command: Any) -> Result[SentMessage, SchemaError]:
        return self.send(schema.MessageType.CONTRAST, command)

    def send_session(self, command: Any) -> Result[SentMessage, SchemaError]:
        return self.send(schema.MessageType.SESSION, command)

    def send_recovery(self, command: Any) -> Result[SentMessage, SchemaError]:
        return self.send(schema.MessageType.RECOVERY, command)

    def next_seq(self, msg_type: str) -> int:
        return self._seq.peek(msg_type)

    def seq_counters(self) -> Dict[str, int]:
        return self._seq.counters()


class InMemoryBus(object):
    """一条进程内总线：一个 PUB 扇出点 + 一个 PUSH/PULL 命令队列。"""

    def __init__(self, clock: Optional[Callable[[], int]] = None) -> None:
        self.clock = SteppingClock() if clock is None else clock
        self._subscribers = []  # type: List[InMemorySubscriber]
        self._commands = deque()  # type: Deque[bytes]
        self._pub_transport = _FanoutTransport(self)
        self._publisher = None  # type: Optional[Publisher]
        self._puller = None  # type: Optional[Puller]

    # --- sim 侧 -------------------------------------------------------------

    def publisher(self, logger: Any = None) -> Publisher:
        """取得（惟一的）发布器，多次调用返回同一实例以保持 seq 连续。"""
        if self._publisher is None:
            self._publisher = Publisher(self._pub_transport, clock=self.clock, logger=logger)
        return self._publisher

    def puller(self, logger: Any = None, max_messages: int = DEFAULT_MAX_DRAIN) -> Puller:
        """取得（惟一的）命令收取器。"""
        if self._puller is None:
            self._puller = Puller(
                _QueueTransport(self._commands), logger=logger, max_messages=max_messages
            )
        return self._puller

    # --- client 侧 ----------------------------------------------------------

    def subscribe(self, *prefixes: str) -> InMemorySubscriber:
        """注册一个 SUB 订阅者；不传前缀即订阅全部 `state.` / `diag.` / `session.`。"""
        selected = prefixes if prefixes else schema.TOPIC_PREFIXES
        sub = InMemorySubscriber(selected)
        self._subscribers.append(sub)
        return sub

    def client(self) -> InMemoryCommandClient:
        """新建一个 PUSH 端；多个客户端共享同一队列（PULL 侧全量收取）。"""
        return InMemoryCommandClient(self._commands, self.clock)

    # --- 观测 ---------------------------------------------------------------

    @property
    def subscribers(self) -> Tuple[InMemorySubscriber, ...]:
        return tuple(self._subscribers)

    @property
    def pending_commands(self) -> int:
        return len(self._commands)

    @property
    def published(self) -> List[Tuple[str, bytes]]:
        """PUB 侧发出的全部 `(topic, raw)`，与订阅者是否存在无关。"""
        return list(self._pub_transport.sent)

    def _fanout(self, topic: str, raw: bytes) -> None:
        for sub in self._subscribers:
            sub.offer(topic, raw)
