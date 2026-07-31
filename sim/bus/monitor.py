"""订阅端的丢帧与静默检测（任务 2.3，错误目录 `bus_stream_gap` / `bus_peer_silent`）。

发布端在每条通道上把 `seq` 连续递增（`sim/bus/transport.py` 的 `ChannelSequencer`），
因此订阅端只要比较「期望 seq」与「实到 seq」就能判定 PUB 通道的丢帧；而 PUB/SUB 本身
没有心跳，客户端只能靠「多久没收到任何状态消息」判断对端是否还活着。本模块把这两件事
收在一处，供 Presentation_Client 侧的订阅循环与诊断叠加层复用：

| 错误码 | 触发条件 | 处理 |
|---|---|---|
| `bus_stream_gap` | 收到的 `seq` 大于期望值（中间帧丢失） | 丢弃过期帧、重置插值缓冲、计入诊断（Req 6.1） |
| `bus_peer_silent` | 超过 `silence_timeout_s`（默认 2 s）未收到任何消息 | 进入等待态并持续重连（Req 18.1） |

约定：

- `observe()` 返回 `(accepted, alert)`。`accepted` 为 False 表示这一帧应当被丢弃：
  `seq` 小于期望值意味着它是过期/重复帧（design.md「丢弃过期帧」）。
- 每条通道的**首帧只用于定基准**：PUB 不缓存历史，晚加入的订阅者从任意 `seq` 开始都属正常
  （`tests/fakes/in_memory_bus.py` 的「慢加入者」语义），因此首帧不报丢帧。
- 丢帧告警只描述缺口，不改变通道的期望 seq 走向：告警后期望值跟随实到帧继续推进，
  这样一次丢帧不会把后续每一帧都误判成丢帧。
- 静默告警在同一段静默期内只发一次，收到新消息后重新武装，避免刷屏。
- 时钟通过 `clock` 注入（默认 `time.monotonic`），测试可用假时钟精确跨过 2 s 阈值。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = [
    "ERR_BUS_STREAM_GAP",
    "ERR_BUS_PEER_SILENT",
    "DEFAULT_SILENCE_TIMEOUT_S",
    "MonitorAlert",
    "ChannelStats",
    "StreamMonitor",
]

#: 错误目录：订阅端检测到 `seq` 跳变（Req 6.1）。
ERR_BUS_STREAM_GAP = "bus_stream_gap"
#: 错误目录：超过 2 s 未收到状态消息（Req 18.1）。
ERR_BUS_PEER_SILENT = "bus_peer_silent"

#: design.md 错误目录写死的 2 s 阈值。
DEFAULT_SILENCE_TIMEOUT_S = 2.0


@dataclass(frozen=True)
class MonitorAlert(object):
    """总线健康告警；`code` 取自错误目录，供结构化日志与测试断言使用。"""

    code: str
    topic: Optional[str]
    message: str
    context: Dict[str, Any] = field(default_factory=dict)

    def as_context(self) -> Dict[str, Any]:
        ctx = {"detail": self.message}
        if self.topic is not None:
            ctx["topic"] = self.topic
        ctx.update(self.context)
        return ctx

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}: {2}".format(self.code, self.topic, self.message)


@dataclass
class ChannelStats(object):
    """单条通道（topic/type）的接收统计，供诊断叠加层显示丢帧计数。"""

    expected_seq: int = 0
    received: int = 0
    accepted: int = 0
    gaps: int = 0
    missed_frames: int = 0
    stale_frames: int = 0
    #: 是否已由首帧确定基准 seq。PUB 无缓存，晚加入的订阅者从任意 seq 开始都属正常。
    synced: bool = False


class StreamMonitor(object):
    """订阅端的丢帧 + 静默检测器。

    用法：

        monitor = StreamMonitor(clock=time.monotonic, logger=logger)
        for topic, raw in sub.poll_raw():
            env = decode(raw).unwrap()
            accepted, alert = monitor.observe(env.type, env.seq)
            if alert is not None:
                reset_interpolation_buffer()          # 丢弃过期帧、重置插值缓冲
            if accepted:
                render(env)
        silent = monitor.check_liveness()             # 每帧调用一次
    """

    def __init__(
        self,
        silence_timeout_s: float = DEFAULT_SILENCE_TIMEOUT_S,
        clock: Callable[[], float] = time.monotonic,
        logger: Any = None,
    ) -> None:
        if silence_timeout_s <= 0.0:
            raise ValueError("silence_timeout_s 必须为正，实际为 {0}".format(silence_timeout_s))
        self.silence_timeout_s = float(silence_timeout_s)
        self._clock = clock
        self._logger = logger
        self._channels = {}  # type: Dict[str, ChannelStats]
        self._last_seen = None  # type: Optional[float]
        self._silent = False
        self._alerts = []  # type: List[MonitorAlert]

    # --- 观测入口 -----------------------------------------------------------

    def observe(
        self, msg_type: str, seq: int, now: Optional[float] = None
    ) -> Tuple[bool, Optional[MonitorAlert]]:
        """记录一帧的到达；返回 `(是否接受该帧, 告警或 None)`。"""
        stamp = self._clock() if now is None else float(now)
        self._last_seen = stamp
        self._silent = False

        stats = self._channels.get(msg_type)
        if stats is None:
            stats = ChannelStats()
            self._channels[msg_type] = stats
        stats.received += 1

        if not stats.synced:
            # 首帧只用来定基准：PUB 不缓存历史，晚加入的订阅者从任意 seq 开始都是正常的。
            stats.synced = True
            stats.expected_seq = seq + 1
            stats.accepted += 1
            return (True, None)

        expected = stats.expected_seq
        if seq < expected:
            # 过期或重复帧：丢弃，不推进期望值。
            stats.stale_frames += 1
            return (False, None)

        alert = None  # type: Optional[MonitorAlert]
        if seq > expected:
            missed = seq - expected
            stats.gaps += 1
            stats.missed_frames += missed
            alert = self._emit(
                MonitorAlert(
                    code=ERR_BUS_STREAM_GAP,
                    topic=msg_type,
                    message="检测到丢帧：期望 seq {0}，实到 {1}，缺 {2} 帧".format(
                        expected, seq, missed
                    ),
                    context={
                        "expected_seq": expected,
                        "received_seq": seq,
                        "missed_frames": missed,
                    },
                )
            )

        stats.expected_seq = seq + 1
        stats.accepted += 1
        return (True, alert)

    def observe_envelope(self, env: Any, now: Optional[float] = None):
        """`observe()` 的便捷包装：直接接受 `sim.bus.envelope.Envelope`。"""
        return self.observe(env.type, env.seq, now=now)

    def check_liveness(self, now: Optional[float] = None) -> Optional[MonitorAlert]:
        """静默检测：距上一条消息超过阈值时返回 `bus_peer_silent`（同一段静默只报一次）。

        尚未收到过任何消息时，以首次调用的时刻作为计时起点，因此启动阶段不会立刻告警。
        """
        stamp = self._clock() if now is None else float(now)
        if self._last_seen is None:
            self._last_seen = stamp
            return None
        silent_s = stamp - self._last_seen
        if silent_s < self.silence_timeout_s or self._silent:
            return None
        self._silent = True
        return self._emit(
            MonitorAlert(
                code=ERR_BUS_PEER_SILENT,
                topic=None,
                message="与仿真进程的连接中断，正在重连（已静默 {0:.3f} s）".format(silent_s),
                context={
                    "silent_s": round(silent_s, 6),
                    "timeout_s": self.silence_timeout_s,
                },
            )
        )

    # --- 可观测状态 ---------------------------------------------------------

    @property
    def is_silent(self) -> bool:
        """当前是否处于已告警的静默态（客户端据此进入等待态）。"""
        return self._silent

    @property
    def alerts(self) -> Tuple[MonitorAlert, ...]:
        """按发生顺序记录的全部告警，便于测试与诊断叠加层读取。"""
        return tuple(self._alerts)

    def alert_codes(self) -> List[str]:
        return [alert.code for alert in self._alerts]

    def stats(self, msg_type: str) -> ChannelStats:
        """某条通道的统计；未收到过任何帧时返回全零快照。"""
        return self._channels.get(msg_type, ChannelStats())

    def channels(self) -> Dict[str, ChannelStats]:
        return dict(self._channels)

    @property
    def missed_frames(self) -> int:
        """全部通道累计丢帧数（诊断叠加层的「丢帧计数」）。"""
        return sum(stats.missed_frames for stats in self._channels.values())

    @property
    def last_seen(self) -> Optional[float]:
        return self._last_seen

    def _emit(self, alert: MonitorAlert) -> MonitorAlert:
        self._alerts.append(alert)
        if self._logger is not None:
            if alert.code == ERR_BUS_PEER_SILENT:
                self._logger.warning(alert.code, **alert.as_context())
            else:
                self._logger.error(alert.code, **alert.as_context())
        return alert
