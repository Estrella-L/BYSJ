"""Message_Bus 端到端延迟统计的 Python 侧参考实现（Req 6.5、14.9）。

C# 侧 `CerebroVR.Core/Bus/LatencyMonitor.cs` 是运行时使用的实现（诊断叠加层读它的中位数）；
本模块是**逐字段等价的 Python 参考实现**，主要用途是 Property 11 的对齐断言：C# 侧与 Python 侧
在同一份样本序列上给出同一份中位数与最大值。为此两侧遵守以下共同约定：

- **时钟基准**：发布端 `t_wall_ns` 为 `time.time_ns()`（Unix epoch 纳秒），本机接收时刻同源。
  差值即端到端延迟；负差被视为时钟抖动，截断为 0（Property 11 的稳定性要求）。
- **窗口**：容量为 `window_size`（默认 120，60 Hz 下约 2 秒），环形覆盖旧样本。
- **中位数**：偶数样本取中间两值的均值，为避免大整数溢出，用 `lo + (hi - lo) // 2` 的偏置写法
  与 C# 侧完全一致。

本模块不 import Sofa、zmq，也不接触真实时钟——所有时间信息由调用方传入，属性测试因此
可以在完全构造的样本序列上比对两侧结果。
"""

from __future__ import annotations

import time
from typing import Callable, Iterable, Optional

__all__ = [
    "DEFAULT_WINDOW_SIZE",
    "BUDGET_MS",
    "LatencyMonitor",
]

#: 默认滑动窗口容量：60 Hz 下约 2 秒。
DEFAULT_WINDOW_SIZE = 120

#: Req 6.5 规定的端到端延迟中位数上限（ms）。
BUDGET_MS = 5.0


class LatencyMonitor(object):
    """`Message_Bus` 端到端延迟的滑窗中位数统计器。

    使用模式（订阅端每条消息一次）：

        latency_ns = monitor.record(envelope.t_wall_ns)   # 用注入时钟
        # 或
        latency_ns = monitor.record(envelope.t_wall_ns, local_receive_ns)

        median_ms = monitor.median_ms      # 供诊断叠加层显示
    """

    def __init__(
        self,
        window_size: int = DEFAULT_WINDOW_SIZE,
        clock_ns: Optional[Callable[[], int]] = None,
    ) -> None:
        size = int(window_size) if window_size and window_size >= 1 else DEFAULT_WINDOW_SIZE
        self._window: list = [0] * size
        self._window_size = size
        self._next = 0
        self._sample_count = 0
        self._total_samples = 0
        self._last_latency_ns = 0
        self._clock_ns = clock_ns if clock_ns is not None else time.time_ns

    # --- 只读属性 --------------------------------------------------------

    @property
    def window_size(self) -> int:
        return self._window_size

    @property
    def sample_count(self) -> int:
        return self._sample_count

    @property
    def total_samples(self) -> int:
        """累计记录过的样本总数（含被挤出窗口的）。"""
        return self._total_samples

    @property
    def last_latency_ns(self) -> int:
        return self._last_latency_ns

    @property
    def last_latency_ms(self) -> float:
        return self._last_latency_ns / 1_000_000.0

    # --- 记录 ------------------------------------------------------------

    def record(self, t_wall_ns: int, local_receive_ns: Optional[int] = None) -> int:
        """记录一条消息的延迟（ns）；`local_receive_ns` 缺省时用注入时钟。

        与 C# 侧一致：负差被截断为 0，避免时钟抖动/乱序污染窗口。
        """
        receive_ns = int(self._clock_ns()) if local_receive_ns is None else int(local_receive_ns)
        latency = receive_ns - int(t_wall_ns)
        if latency < 0:
            latency = 0
        self._window[self._next] = latency
        self._next = (self._next + 1) % self._window_size
        if self._sample_count < self._window_size:
            self._sample_count += 1
        self._total_samples += 1
        self._last_latency_ns = latency
        return latency

    def record_many(self, samples: Iterable[int], local_receive_ns_iter: Optional[Iterable[int]] = None) -> None:
        """便捷入口：逐个记录一批样本，供测试与集成脚本使用。"""
        if local_receive_ns_iter is None:
            for t_wall in samples:
                self.record(int(t_wall))
        else:
            for t_wall, receive in zip(samples, local_receive_ns_iter):
                self.record(int(t_wall), int(receive))

    # --- 统计 ------------------------------------------------------------

    @property
    def median_ns(self) -> int:
        """滑动窗口中位数（ns）；无样本时为 0，偶数样本用与 C# 侧一致的偏置写法。"""
        if self._sample_count == 0:
            return 0
        sorted_window = sorted(self._window[: self._sample_count])
        mid = self._sample_count // 2
        if self._sample_count % 2 == 1:
            return int(sorted_window[mid])
        lo = int(sorted_window[mid - 1])
        hi = int(sorted_window[mid])
        return lo + (hi - lo) // 2

    @property
    def median_ms(self) -> float:
        return self.median_ns / 1_000_000.0

    @property
    def max_ns(self) -> int:
        if self._sample_count == 0:
            return 0
        return int(max(self._window[: self._sample_count]))

    def meets_budget(self, budget_ms: float = BUDGET_MS) -> bool:
        """中位数是否满足给定预算；无样本时视为满足（Req 6.5）。"""
        return self._sample_count == 0 or self.median_ms <= float(budget_ms)

    def reset(self) -> None:
        """清空窗口（重新装载 Session 或重连总线时调用）。"""
        for i in range(self._window_size):
            self._window[i] = 0
        self._next = 0
        self._sample_count = 0
        self._total_samples = 0
        self._last_latency_ns = 0
