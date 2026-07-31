"""物理步长调度与 tick_overrun 检测（design.md「TickScheduler」，Req 5.1、5.2、5.3）。

调度器是纯逻辑：给它一次 tick 的实测耗时，它告诉你「是否超时、要不要跳过下一个 tick 追赶、
是否需要向客户端广播 `simulation_degraded`」。不 import Sofa、不 import zmq，也不接触时钟；
时间信息全部由调用方在参数中传入，属性测试因此可以用完全构造的序列来覆盖决策边界。

判据（Req 5.2、5.3 与 Property 10）：

- **overrun**：单个 tick 的实测耗时 > `OVERRUN_MULTIPLIER × target_dt` 记一条 `tick_overrun`；
  超时时把下一个 tick 的 `skip_next` 计为 `MAX_SKIP_TICKS`（默认 1），未超时则为 0。
- **连续区间告警**：连续 `OVERRUN_STREAK_THRESHOLD` 次超时（默认 10）时恰发一次
  `simulation_degraded`；该段连续区间内后续超时不再重发，直到一次非超时 tick 打破 streak，
  下一次达到阈值再发一条。
- **诊断统计**：滑动窗口记录 `tick_ms` 与 `physics_hz`（`SimulationDiagnostics` 消息用），
  窗口容量恒为最近 N 次测量，中位数与最大值由 `statistics.median` 参考实现给出。

治理层（PerformanceGovernor）可通过 `set_target_dt_s` 在运行时改变步长（Req 14.8 的
L3 把目标频率降到 30 Hz）；此时 streak 与告警状态保持不变——步长变化不消除历史超时，
但会改变后续超时的判据。
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass
from typing import Deque, Dict, Optional, Tuple

from sim.bus.schema import DiagnosticAlert, MAX_DEGRADE_LEVEL
from sim.core import units
from sim.core.logging_setup import Severity

__all__ = [
    "ERR_TICK_OVERRUN",
    "ERR_SIMULATION_DEGRADED",
    "OVERRUN_MULTIPLIER",
    "OVERRUN_STREAK_THRESHOLD",
    "MAX_SKIP_TICKS",
    "DEFAULT_TICK_WINDOW",
    "TickDecision",
    "TickScheduler",
]

#: 错误目录：单 tick 超过目标步长两倍（Req 5.2，仅记日志不广播）。
ERR_TICK_OVERRUN = "tick_overrun"
#: 错误目录：连续 overrun 区间达到阈值，需广播给客户端（Req 5.3）。
ERR_SIMULATION_DEGRADED = "simulation_degraded"

#: Req 5.2：单 tick 视为 overrun 的倍率。
OVERRUN_MULTIPLIER = 2.0
#: Req 5.3：连续 overrun 达到该数即广播 `simulation_degraded`。
OVERRUN_STREAK_THRESHOLD = 10
#: Req 5.2：一次 overrun 后允许跳过的后续 tick 数。
MAX_SKIP_TICKS = 1
#: 诊断统计窗口容量（tick），采样 60 Hz 时约为 2 秒滑窗。
DEFAULT_TICK_WINDOW = 120


@dataclass(frozen=True)
class TickDecision(object):
    """一次 tick 测量后的调度决策，字段皆为可持久化的原生类型。

    - `is_overrun`：本 tick 的实测耗时是否 > `2× target_dt`（Req 5.2 的 `tick_overrun`）。
    - `skip_next`：下一个 tick 应当跳过的次数（0 或 1）。overrun 时置为 `MAX_SKIP_TICKS`。
    - `streak`：本次决策**之后**的连续 overrun 长度（非 overrun 时归零）。
    - `degraded`：本次是否首次跨过 `OVERRUN_STREAK_THRESHOLD`，需广播 `simulation_degraded`。
    - `alert`：`degraded=True` 时给出的中文可读告警载荷；否则为 `None`。
    """

    elapsed_s: float
    target_dt_s: float
    is_overrun: bool
    skip_next: int
    streak: int
    degraded: bool
    alert: Optional[DiagnosticAlert]

    def log_context(self) -> Dict[str, float]:
        return {
            "elapsed_ms": round(self.elapsed_s * 1000.0, 3),
            "target_dt_ms": round(self.target_dt_s * 1000.0, 3),
            "streak": int(self.streak),
        }


class TickScheduler(object):
    """物理调度器：把「实测耗时」映射为「调度决策 + 诊断统计」。

    使用模式（每个 Physics_Tick 一次）：

        decision = scheduler.on_tick_measured(elapsed_s)
        if decision.is_overrun:
            logger.warning(ERR_TICK_OVERRUN, **decision.log_context())
        if decision.degraded and decision.alert is not None:
            publisher.publish_alert(decision.alert)
        for _ in range(decision.skip_next):
            t_sim += target_dt_s   # 追赶

    诊断统计通过 `snapshot_diagnostics()` 一次性给出，供 `SimulationDiagnostics` 载荷使用。
    """

    def __init__(
        self,
        target_dt_s: float = units.DEFAULT_TARGET_DT_S,
        overrun_multiplier: float = OVERRUN_MULTIPLIER,
        overrun_streak_threshold: int = OVERRUN_STREAK_THRESHOLD,
        max_skip_ticks: int = MAX_SKIP_TICKS,
        window_size: int = DEFAULT_TICK_WINDOW,
        logger: Optional[object] = None,
    ) -> None:
        self._target_dt_s = float(units.assert_finite(target_dt_s, "target_dt_s"))
        if self._target_dt_s <= 0.0:
            raise units.UnitSystemError("target_dt_s 必须为正，实际为 {0}".format(target_dt_s))
        if overrun_multiplier <= 1.0:
            raise ValueError(
                "overrun_multiplier 必须 > 1，实际为 {0}".format(overrun_multiplier)
            )
        if overrun_streak_threshold < 1:
            raise ValueError(
                "overrun_streak_threshold 必须 >= 1，实际为 {0}".format(overrun_streak_threshold)
            )
        if max_skip_ticks < 0:
            raise ValueError("max_skip_ticks 必须 >= 0，实际为 {0}".format(max_skip_ticks))
        if window_size < 1:
            raise ValueError("window_size 必须 >= 1，实际为 {0}".format(window_size))
        self._multiplier = float(overrun_multiplier)
        self._streak_threshold = int(overrun_streak_threshold)
        self._max_skip = int(max_skip_ticks)
        self._window_size = int(window_size)
        self._logger = logger
        self._streak = 0
        self._alerted_for_streak = False
        self._overrun_count = 0
        self._degraded_count = 0
        self._skipped_ticks = 0
        self._decisions_made = 0
        self._ticks_ms: Deque[float] = deque(maxlen=self._window_size)

    # --- 只读属性 --------------------------------------------------------

    @property
    def target_dt_s(self) -> float:
        return self._target_dt_s

    @property
    def overrun_threshold_s(self) -> float:
        return self._target_dt_s * self._multiplier

    @property
    def overrun_streak(self) -> int:
        return self._streak

    @property
    def overrun_count(self) -> int:
        return self._overrun_count

    @property
    def degraded_alert_count(self) -> int:
        return self._degraded_count

    @property
    def skipped_ticks(self) -> int:
        """自复位以来累计的追赶跳过数（`SimulationDiagnostics.skipped_ticks`）。"""
        return self._skipped_ticks

    @property
    def sample_count(self) -> int:
        return len(self._ticks_ms)

    # --- 可变操作（治理与外部同步） ---------------------------------------

    def set_target_dt_s(self, target_dt_s: float) -> None:
        """治理层升级到 L3 后调用，把目标步长切到 30 Hz 对应的 dt。

        streak 与 `alerted_for_streak` 不重置：新步长下的历史超时事实不变。
        """
        value = float(units.assert_finite(target_dt_s, "target_dt_s"))
        if value <= 0.0:
            raise units.UnitSystemError("target_dt_s 必须为正，实际为 {0}".format(target_dt_s))
        self._target_dt_s = value

    def reset(self) -> None:
        """清空 streak、告警状态与统计（快照恢复或新 Session 起始时使用）。"""
        self._streak = 0
        self._alerted_for_streak = False
        self._overrun_count = 0
        self._degraded_count = 0
        self._skipped_ticks = 0
        self._decisions_made = 0
        self._ticks_ms.clear()

    # --- 主入口 ----------------------------------------------------------

    def on_tick_measured(self, elapsed_s: float) -> TickDecision:
        """记录一次 tick 的实测耗时，返回调度决策。

        `elapsed_s` 必须是有限的非负实数；负值会在此处被拒绝，避免时钟回拨污染统计。
        """
        elapsed = float(units.assert_time_s(elapsed_s, "elapsed_s"))
        self._decisions_made += 1
        self._ticks_ms.append(elapsed * 1000.0)

        is_overrun = elapsed > self.overrun_threshold_s
        alert: Optional[DiagnosticAlert] = None
        degraded_now = False

        if is_overrun:
            self._overrun_count += 1
            self._streak += 1
            skip_next = self._max_skip
            self._skipped_ticks += skip_next
            # Req 5.3：连续 overrun 首次跨过阈值时恰发一次
            if not self._alerted_for_streak and self._streak >= self._streak_threshold:
                self._alerted_for_streak = True
                degraded_now = True
                self._degraded_count += 1
                alert = DiagnosticAlert(
                    code=ERR_SIMULATION_DEGRADED,
                    severity=Severity.WARNING,
                    message=(
                        "物理仿真持续超时（连续 {0} 次），已启用降级追赶策略。"
                        "如仍卡顿，可在设置中降低器械节点数。"
                    ).format(self._streak),
                    context={
                        "streak": int(self._streak),
                        "target_dt_ms": round(self._target_dt_s * 1000.0, 3),
                        "last_tick_ms": round(elapsed * 1000.0, 3),
                    },
                )
        else:
            skip_next = 0
            # 一次非超时 tick 打破 streak，下次达到阈值再发一次告警
            self._streak = 0
            self._alerted_for_streak = False

        if self._logger is not None:
            if is_overrun:
                self._logger.warning(
                    ERR_TICK_OVERRUN,
                    elapsed_ms=round(elapsed * 1000.0, 3),
                    target_dt_ms=round(self._target_dt_s * 1000.0, 3),
                    streak=int(self._streak),
                    skip_next=int(skip_next),
                )
            if alert is not None:
                self._logger.warning(alert.code, **dict(alert.context))

        return TickDecision(
            elapsed_s=elapsed,
            target_dt_s=self._target_dt_s,
            is_overrun=is_overrun,
            skip_next=skip_next,
            streak=self._streak,
            degraded=degraded_now,
            alert=alert,
        )

    # --- 诊断统计 --------------------------------------------------------

    def tick_ms_median(self) -> float:
        """当前滑动窗口内的 tick 耗时中位数（ms）；无样本时为 0。"""
        return float(statistics.median(self._ticks_ms)) if self._ticks_ms else 0.0

    def tick_ms_max(self) -> float:
        """当前滑动窗口内的 tick 耗时最大值（ms）；无样本时为 0。"""
        return float(max(self._ticks_ms)) if self._ticks_ms else 0.0

    def physics_hz(self) -> float:
        """滑动窗口内的实测物理频率（Hz），以 tick 耗时中位数为基准。"""
        median_ms = self.tick_ms_median()
        return 0.0 if median_ms <= 0.0 else 1000.0 / median_ms

    def snapshot_diagnostics(
        self, degrade_level: int = 0, active_contacts: int = 0
    ) -> Tuple[float, float, float, int, int, int]:
        """把统计打包成 `SimulationDiagnostics` 需要的原生元组。

        返回 `(physics_hz, tick_ms_median, tick_ms_max, skipped_ticks,
        active_contacts, degrade_level)`；调用方组装 `t_sim` 后即可发布。
        """
        if degrade_level < 0 or degrade_level > MAX_DEGRADE_LEVEL:
            raise ValueError(
                "degrade_level 必须落在 [0, {0}] 内，实际为 {1}".format(
                    MAX_DEGRADE_LEVEL, degrade_level
                )
            )
        if active_contacts < 0:
            raise ValueError("active_contacts 必须 >= 0，实际为 {0}".format(active_contacts))
        return (
            self.physics_hz(),
            self.tick_ms_median(),
            self.tick_ms_max(),
            int(self._skipped_ticks),
            int(active_contacts),
            int(degrade_level),
        )
