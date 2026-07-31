"""Message_Bus 传输层：端点配置、每通道 seq 计数器、ZeroMQ 套接字封装。

`publisher.py` / `puller.py` 只依赖这里的两个极小接口，因此进程内替身
（`tests/fakes/in_memory_bus.py`）可以在不启动任何套接字的情况下复用完全相同的
编解码与 seq 语义（design.md「跨层：Message_Bus」，Req 6.1、6.2、6.4、6.6）：

- 发送侧：`send(topic: str, raw: bytes) -> None`
- 接收侧：`recv_nowait() -> bytes | None`（无消息时返回 None，绝不阻塞）

端口与 host 从 `config/simulator.yaml` 的 `bus:` 段读取，两端一律绑定回环地址
（Req 6.4）；端口被占用时以 `bus_port_unavailable` 返回而不抛异常（错误目录）。
消息格式与端口约定与 Runtime_Mode 无关（Req 6.6），故本模块不认识 runtime_mode。
"""

from __future__ import annotations

import errno
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, Optional

import zmq

from sim.bus import envelope, schema
from sim.bus.schema import SchemaError
from sim.core.config import ERR_CONFIG_INVALID, ConfigError, get_value
from sim.core.result import Err, Ok, Result

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PUB_PORT",
    "DEFAULT_PULL_PORT",
    "LOOPBACK_HOSTS",
    "ERR_BUS_PORT_UNAVAILABLE",
    "ERR_BUS_BIND_FAILED",
    "BusError",
    "BusConfig",
    "SentMessage",
    "ChannelSequencer",
    "encode_next",
    "type_not_on_channel",
    "ZmqSendTransport",
    "ZmqRecvTransport",
    "open_pub_transport",
    "open_pull_transport",
]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PUB_PORT = 5555
DEFAULT_PULL_PORT = 5556

#: Req 6.4：仅允许同一主机的回环地址；`localhost` 归一化为 127.0.0.1。
LOOPBACK_HOSTS = {"127.0.0.1": "127.0.0.1", "localhost": "127.0.0.1", "::1": "::1"}

#: 错误目录：端口被占用 → 启动器退出并给出改端口指引（Req 6.4）。
ERR_BUS_PORT_UNAVAILABLE = "bus_port_unavailable"
#: 其它绑定失败（地址非法、权限不足等）；与「占用」区分开以免误导用户改端口。
ERR_BUS_BIND_FAILED = "bus_bind_failed"

#: 「地址已被占用」的 errno 取值集合。ZeroMQ 在 Windows 上把 WSAEADDRINUSE 重映射为
#: 自己的 `zmq.EADDRINUSE`（不等于 `errno.EADDRINUSE`），因此三种来源都要认。
_ADDR_IN_USE = frozenset(
    code
    for code in (
        errno.EADDRINUSE,
        getattr(errno, "WSAEADDRINUSE", None),
        getattr(zmq, "EADDRINUSE", None),
        10048,
    )
    if code is not None
)


@dataclass(frozen=True)
class BusError(object):
    """总线层失败对象；`code` 取自错误目录，供结构化日志与测试断言使用。"""

    code: str
    endpoint: str
    message: str
    port: Optional[int] = None

    def as_context(self) -> Dict[str, Any]:
        return {"endpoint": self.endpoint, "port": self.port, "detail": self.message}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}: {2}".format(self.code, self.endpoint, self.message)


@dataclass(frozen=True)
class BusConfig(object):
    """`bus:` 段的强类型视图：PUB 广播状态、PULL 收取命令（Req 6.1、6.2、6.4）。"""

    host: str = DEFAULT_HOST
    pub_port: int = DEFAULT_PUB_PORT
    pull_port: int = DEFAULT_PULL_PORT

    @property
    def pub_endpoint(self) -> str:
        return self._endpoint(self.pub_port)

    @property
    def pull_endpoint(self) -> str:
        return self._endpoint(self.pull_port)

    def _endpoint(self, port: int) -> str:
        host = "[{0}]".format(self.host) if ":" in self.host else self.host
        return "tcp://{0}:{1}".format(host, port)

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> Result["BusConfig", ConfigError]:
        """从配置字典解析；缺失字段取默认值，非法取值返回 `config_invalid`。"""
        host_raw = get_value(cfg, "bus.host", DEFAULT_HOST)
        if not isinstance(host_raw, str) or host_raw.strip() == "":
            return Err(_cfg_err("bus.host", "host 必须是非空字符串，实际为 {0!r}".format(host_raw)))
        host_key = host_raw.strip().lower()
        if host_key not in LOOPBACK_HOSTS:
            return Err(
                _cfg_err(
                    "bus.host",
                    "Req 6.4 要求总线运行在同一主机的回环地址上，{0!r} 不是回环地址".format(host_raw),
                )
            )
        host = LOOPBACK_HOSTS[host_key]

        ports = {}
        for name, default in (("pub_port", DEFAULT_PUB_PORT), ("pull_port", DEFAULT_PULL_PORT)):
            res = _parse_port(cfg, "bus.{0}".format(name), default)
            if res.is_err:
                return Err(res.error)
            ports[name] = res.value

        if ports["pub_port"] == ports["pull_port"]:
            return Err(
                _cfg_err(
                    "bus.pull_port",
                    "pub_port 与 pull_port 不能相同（均为 {0}）".format(ports["pub_port"]),
                )
            )
        return Ok(cls(host=host, pub_port=ports["pub_port"], pull_port=ports["pull_port"]))


def _cfg_err(field: str, message: str) -> ConfigError:
    return ConfigError(code=ERR_CONFIG_INVALID, field=field, message=message)


def _parse_port(cfg: Mapping[str, Any], field: str, default: int) -> Result[int, ConfigError]:
    value = get_value(cfg, field, default)
    if isinstance(value, bool) or not isinstance(value, int):
        return Err(_cfg_err(field, "端口必须是整数，实际为 {0!r}".format(value)))
    if not 1 <= value <= 65535:
        return Err(_cfg_err(field, "端口 {0} 超出 [1, 65535]".format(value)))
    return Ok(int(value))


@dataclass(frozen=True)
class SentMessage(object):
    """一条已编码待发（或已发）的消息；`topic` 即 `type`（design.md 的 topic/type 表）。"""

    msg_type: str
    seq: int
    t_wall_ns: int
    raw: bytes

    @property
    def topic(self) -> str:
        return self.msg_type


class ChannelSequencer(object):
    """每通道（topic/type）独立的单调递增 seq，订阅端据此检测丢帧（`bus_stream_gap`）。"""

    def __init__(self) -> None:
        self._next = {}  # type: Dict[str, int]

    def peek(self, msg_type: str) -> int:
        """下一条消息将使用的 seq；也等于该通道已发出的消息条数。"""
        return self._next.get(msg_type, 0)

    def take(self, msg_type: str) -> int:
        """取用一个 seq 并递增该通道计数。"""
        seq = self.peek(msg_type)
        self._next[msg_type] = seq + 1
        return seq

    def counters(self) -> Dict[str, int]:
        """各通道下一个 seq 的快照，便于测试观察计数器状态。"""
        return dict(self._next)

    @property
    def total(self) -> int:
        return sum(self._next.values())


def encode_next(
    sequencer: ChannelSequencer,
    msg_type: str,
    payload: Any,
    clock: Callable[[], int] = envelope.now_wall_ns,
) -> Result[SentMessage, SchemaError]:
    """用通道的下一个 seq 编码一条消息。

    校验失败时**不**消耗 seq：这样接收端看到的序列始终连续，`bus_stream_gap` 只会由
    真正的丢帧触发，而不会由发送端拒绝的消息触发。
    """
    seq = sequencer.peek(msg_type)
    t_wall_ns = int(clock())
    res = envelope.encode(msg_type, seq, payload, t_wall_ns=t_wall_ns)
    if res.is_err:
        return Err(res.error)
    sequencer.take(msg_type)
    return Ok(SentMessage(msg_type=msg_type, seq=seq, t_wall_ns=t_wall_ns, raw=res.value))


def type_not_on_channel(msg_type: str, channel: str) -> SchemaError:
    """把「消息类型走错通道」统一表达为 `message_type_unknown`（该通道不认识它）。"""
    return SchemaError(
        code=schema.ERR_TYPE_UNKNOWN,
        field="type",
        message="{0!r} 不是 {1} 通道的消息类型".format(msg_type, channel),
    )


# --- ZeroMQ 套接字封装 -------------------------------------------------------

class _ZmqTransport(object):
    """持有套接字（可选持有 Context）的公共关闭逻辑。"""

    def __init__(self, socket: Any, context: Any, owns_context: bool, endpoint: str) -> None:
        self._socket = socket
        self._context = context
        self._owns_context = owns_context
        self.endpoint = endpoint
        self._closed = False

    @property
    def socket(self) -> Any:
        return self._socket

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._socket.close(linger=0)
        if self._owns_context:
            self._context.term()


class ZmqSendTransport(_ZmqTransport):
    """PUB 套接字：以 `[topic, payload]` 双帧发送，SUB 端按首帧前缀过滤。"""

    def send(self, topic: str, raw: bytes) -> None:
        self._socket.send_multipart([topic.encode("utf-8"), bytes(raw)])


class ZmqRecvTransport(_ZmqTransport):
    """PULL 套接字：非阻塞收取，无消息时返回 None。"""

    def recv_nowait(self) -> Optional[bytes]:
        try:
            return self._socket.recv(zmq.NOBLOCK)
        except zmq.Again:
            return None


def open_pub_transport(
    cfg: BusConfig, context: Any = None
) -> Result[ZmqSendTransport, BusError]:
    """绑定 PUB 端点（Req 6.1）；端口占用时返回 `bus_port_unavailable`。"""
    return _open(cfg.pub_endpoint, cfg.pub_port, zmq.PUB, ZmqSendTransport, context)


def open_pull_transport(
    cfg: BusConfig, context: Any = None
) -> Result[ZmqRecvTransport, BusError]:
    """绑定 PULL 端点（Req 6.2）；端口占用时返回 `bus_port_unavailable`。"""
    return _open(cfg.pull_endpoint, cfg.pull_port, zmq.PULL, ZmqRecvTransport, context)


def _open(
    endpoint: str, port: int, socket_type: int, wrapper: type, context: Any
) -> Result[Any, BusError]:
    owns_context = context is None
    ctx = zmq.Context() if owns_context else context
    socket = ctx.socket(socket_type)
    socket.setsockopt(zmq.LINGER, 0)
    try:
        socket.bind(endpoint)
    except zmq.ZMQError as exc:
        socket.close(linger=0)
        if owns_context:
            ctx.term()
        in_use = exc.errno in _ADDR_IN_USE
        return Err(
            BusError(
                code=ERR_BUS_PORT_UNAVAILABLE if in_use else ERR_BUS_BIND_FAILED,
                endpoint=endpoint,
                port=port,
                message=(
                    "端口 {0} 已被占用，请在配置中更换".format(port)
                    if in_use
                    else "绑定 {0} 失败：{1}".format(endpoint, exc)
                ),
            )
        )
    return Ok(wrapper(socket, ctx, owns_context, endpoint))
