"""数值发散判定（design.md「DivergenceMonitor」，Req 5.4、5.5）。

监视器是纯逻辑：给它一次 tick 观测到的最大节点速度（mm/s），它告诉你是否越过发散阈值
以及是否首次进入发散态（首次进入时才发一条 `simulation_diverged` 广播）。

判据（Property 10）：

- **发散条件**：`max_node_speed_mm_s > threshold`（默认 5 m/s = 5000 mm/s，Req 5.4）。
  当且仅当条件成立时进入发散态。
- **一次性告警**：进入发散态那一 tick 触发一次告警；此后**只要还在发散态就不重发**，
  避免刷屏。恢复（`reset()`）后阈值再次跨越时重新触发（Req 5.5 的从快照恢复路径）。
- **状态持续**：发散态一经进入即持续到显式 `reset()`；这与 SessionRunner
  的 `Running → Diverged → Recovery` 状态机吻合——发散期间不再步进物理主循环，
  由用户命令 `restore_snapshot` 或 `abort` 决定后续走向。

不 import Sofa、zmq，也不接触时钟；仅依赖 `sim.core.units` 的阈值常量。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

from sim.bus.schema import DiagnosticAlert
from sim.core import units
from sim.core.logging_setup import Severity

__all__ = [
    "ERR_SIMULATION_DIVERGED",
    "DivergenceDecision",
    "DivergenceMonitor",
]

#: 错误目录：仿真数值发散（Req 5.4，需广播给客户端）。
ERR_SIMULATION_DIVERGED = "simulation_diverged"


@dataclass(frozen=True)
class DivergenceDecision(object):
    """一次速度检查后的判定结果，用于驱动主循环与总线告警。

    - `diverged`：本 tick 结束后监视器是否处于发散态。
    - `triggered_now`：本 tick 是否从非发散态首次进入发散态；只有此值为 True 时才广播。
    - `max_speed_mm_s` / `threshold_mm_s`：诊断信息，供日志与 HUD 使用。
    - `alert`：`triggered_now=True` 时给出的中文告警载荷。
    """

    diverged: bool
    triggered_now: bool
    max_speed_mm_s: float
    threshold_mm_s: float
    alert: Optional[DiagnosticAlert]

    @property
    def excess_mm_s(self) -> float:
        """超过阈值的部分（mm/s）；未越过阈值时为 0。"""
        return max(self.max_speed_mm_s - self.threshold_mm_s, 0.0)

    def log_context(self) -> Dict[str, float]:
        return {
            "max_speed_m_s": round(units.mm_s_to_m_s(self.max_speed_mm_s), 6),
            "threshold_m_s": round(units.mm_s_to_m_s(self.threshold_mm_s), 6),
        }


class DivergenceMonitor(object):
    """速度阈值发散判定器。

    使用模式（每个 Physics_Tick 一次，读取 `TickResult.max_node_speed_mm_s`）：

        decision = monitor.check(tick.max_node_speed_mm_s)
        if decision.triggered_now:
            publisher.publish_alert(decision.alert)
            session.enter_diverged_state()
        if decision.diverged:
            return   # 暂停仿真，等待用户命令
    """

    def __init__(
        self,
        threshold_mm_s: float = units.DIVERGENCE_SPEED_MM_S,
        logger: Optional[object] = None,
    ) -> None:
        value = float(units.assert_finite(threshold_mm_s, "threshold_mm_s"))
        if value <= 0.0:
            raise units.UnitSystemError(
                "threshold_mm_s 必须为正（mm/s），实际为 {0}".format(threshold_mm_s)
            )
        self._threshold = value
        self._logger = logger
        self._diverged = False
        self._trigger_count = 0

    @property
    def is_diverged(self) -> bool:
        return self._diverged

    @property
    def threshold_mm_s(self) -> float:
        return self._threshold

    @property
    def trigger_count(self) -> int:
        """累计进入发散态的次数（每次 `reset()` 后再进入即 +1）。"""
        return self._trigger_count

    def check(self, max_node_speed_mm_s: float) -> DivergenceDecision:
        """比较速度与阈值；首次跨越时构造告警，已发散状态下静默保持。"""
        speed = float(units.assert_speed_mm_s(max_node_speed_mm_s, "max_node_speed_mm_s"))
        exceeds = speed > self._threshold
        triggered_now = False
        alert: Optional[DiagnosticAlert] = None

        if exceeds and not self._diverged:
            self._diverged = True
            triggered_now = True
            self._trigger_count += 1
            alert = DiagnosticAlert(
                code=ERR_SIMULATION_DIVERGED,
                severity=Severity.ERROR,
                message=(
                    "物理仿真数值发散（最大节点速度 {0:.2f} m/s，超过阈值 {1:.2f} m/s），"
                    "已暂停推进。可从最近的自动快照恢复，或结束本次训练。"
                ).format(units.mm_s_to_m_s(speed), units.mm_s_to_m_s(self._threshold)),
                context={
                    "max_speed_m_s": round(units.mm_s_to_m_s(speed), 6),
                    "threshold_m_s": round(units.mm_s_to_m_s(self._threshold), 6),
                },
            )
            if self._logger is not None:
                self._logger.error(alert.code, **dict(alert.context))

        return DivergenceDecision(
            diverged=self._diverged,
            triggered_now=triggered_now,
            max_speed_mm_s=speed,
            threshold_mm_s=self._threshold,
            alert=alert,
        )

    def reset(self) -> None:
        """从快照恢复或 abort 后调用，允许下一次跨越阈值再次触发告警（Req 5.5）。"""
        self._diverged = False
