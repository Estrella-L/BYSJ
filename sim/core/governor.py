"""性能治理与单调不可逆降级阶梯（design.md「PerformanceGovernor」，Req 14.1、14.3、14.8）。

治理器是纯逻辑：给它一次实测（Physics_Tick 频率 + 可选 Render_Frame 帧率），它给出当前
应处于的降级等级 L0–L3，并在等级提升时构造 `performance_degraded` 告警。

判据（Property 11）：

- **单调不可逆**：等级序列 `level_k` 满足 `level_{k+1} >= level_k`，恒不越过 `LEVEL_FLOOR`；
  一旦触底后仅记录日志而不再改变配置。
- **持续低于下限才升级**：滑动窗口内的样本中位数低于当前等级对应的下限一定次数后升级
  一档，防止单个尖峰误触发。
- **节点数单调不增**：每档的节点缩放因子由 `sim.core.backend.NODE_SCALE_BY_LEVEL` 提供，
  L0→L3 分别为 1.0/0.75/0.75/0.5，随等级不增。
- **每次提升恰记一条日志与一条告警**：`GovernorDecision.escalated` 仅在等级发生变化的那次
  为 `True`，其余为 `False`。

治理器不直接触发后端切换：它只出决策，主循环拿到 `escalated=True` 后再调用
`backend.set_resolution(level)` 与 `tick_scheduler.set_target_dt_s(target_dt_s_for(level))`，
这样测试可以在无后端时验证治理逻辑。

不 import Sofa、zmq；仅依赖 `sim.core.backend` 的等级常量与 `sim.bus.schema` 的告警载荷。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from statistics import median
from typing import Deque, Dict, Optional

from sim.bus.schema import DiagnosticAlert
from sim.core import units
from sim.core.backend import (
    DEGRADATION_LEVELS,
    DegradationLevel,
    LEVEL_BASELINE,
    LEVEL_FLOOR,
    NODE_SCALE_BY_LEVEL,
    TARGET_HZ_BY_LEVEL,
    assert_degradation_level,
    scaled_num_edges,
    target_dt_s_for,
)
from sim.core.logging_setup import Severity

__all__ = [
    "ERR_PERFORMANCE_DEGRADED",
    "HardwareTier",
    "RuntimeMode",
    "PhysicsHzFloors",
    "RenderFpsFloors",
    "DEFAULT_WINDOW_SIZE",
    "DEFAULT_SUSTAINED_BELOW",
    "PerformanceSample",
    "GovernorDecision",
    "PerformanceGovernor",
]

#: 错误目录：性能降级（Req 14.8），每次等级提升记一条。
ERR_PERFORMANCE_DEGRADED = "performance_degraded"


class HardwareTier(object):
    """硬件档位（Req 14.2–14.5 的三档下限）。"""

    BASELINE = "baseline"       # Baseline_Hardware：核显轻薄本
    TARGET = "target"           # Target_Hardware：RTX 4060 Laptop 级独显
    VR_TARGET = "vr_target"     # Target_Hardware 之上、跑 VR 的档位

    ALL = (BASELINE, TARGET, VR_TARGET)


class RuntimeMode(object):
    """Runtime_Mode（design.md「Runtime_Mode 与输入源解析」）。"""

    DESKTOP = "desktop"
    VR = "vr"

    ALL = (DESKTOP, VR)


#: Physics_Tick 频率下限（Hz），键为 (硬件档位, Runtime_Mode)（Req 14.2、14.4、14.5）。
PhysicsHzFloors = {
    (HardwareTier.BASELINE, RuntimeMode.DESKTOP): 30.0,
    (HardwareTier.TARGET, RuntimeMode.DESKTOP): 60.0,
    (HardwareTier.TARGET, RuntimeMode.VR): 55.0,
    (HardwareTier.VR_TARGET, RuntimeMode.DESKTOP): 60.0,
    (HardwareTier.VR_TARGET, RuntimeMode.VR): 55.0,
    # VR 场景下 baseline 硬件不作性能承诺，但仍给一个 30 Hz 的兜底
    (HardwareTier.BASELINE, RuntimeMode.VR): 30.0,
}

#: Render_Frame 帧率下限（fps）。为 None 表示不作硬性下限（治理时忽略帧率）。
RenderFpsFloors = {
    (HardwareTier.BASELINE, RuntimeMode.DESKTOP): 30.0,
    (HardwareTier.TARGET, RuntimeMode.DESKTOP): 60.0,
    (HardwareTier.TARGET, RuntimeMode.VR): 72.0,
    (HardwareTier.VR_TARGET, RuntimeMode.DESKTOP): 60.0,
    (HardwareTier.VR_TARGET, RuntimeMode.VR): 72.0,
    (HardwareTier.BASELINE, RuntimeMode.VR): 30.0,
}

#: 治理窗口容量（样本数）：60 Hz 采样时约为半秒。
DEFAULT_WINDOW_SIZE = 30
#: 窗口内连续低于下限的样本数达到该值才升级；避免瞬时抖动误触发。
DEFAULT_SUSTAINED_BELOW = 30


def _assert_tier(tier: str) -> str:
    if tier not in HardwareTier.ALL:
        raise ValueError(
            "tier 必须是 {0} 之一，实际为 {1!r}".format(list(HardwareTier.ALL), tier)
        )
    return tier


def _assert_mode(mode: str) -> str:
    if mode not in RuntimeMode.ALL:
        raise ValueError(
            "mode 必须是 {0} 之一，实际为 {1!r}".format(list(RuntimeMode.ALL), mode)
        )
    return mode


@dataclass(frozen=True)
class PerformanceSample(object):
    """一次实测样本。`render_fps` 允许为 None（无 GUI 批处理模式）。"""

    physics_hz: float
    render_fps: Optional[float] = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "physics_hz",
            float(units.assert_finite(self.physics_hz, "physics_hz")),
        )
        if self.physics_hz < 0.0:
            raise units.UnitSystemError(
                "physics_hz 必须非负，实际为 {0}".format(self.physics_hz)
            )
        if self.render_fps is not None:
            fps = float(units.assert_finite(self.render_fps, "render_fps"))
            if fps < 0.0:
                raise units.UnitSystemError(
                    "render_fps 必须非负，实际为 {0}".format(self.render_fps)
                )
            object.__setattr__(self, "render_fps", fps)


@dataclass(frozen=True)
class GovernorDecision(object):
    """一次治理决策。

    - `level`：本次决策**之后**的当前等级。
    - `previous_level` / `escalated`：本次是否发生了等级提升（`escalated=True` 时二者不等）。
    - `reason`：等级提升的原因（`physics_hz_below_floor` / `render_fps_below_floor` /
      `floor_reached`）；未提升时为 `""`。
    - `target_dt_s`：本等级对应的目标物理步长（供 `TickScheduler.set_target_dt_s` 使用）。
    - `alert`：`escalated=True` 时给出的中文可读告警；否则为 `None`。
    """

    level: DegradationLevel
    previous_level: DegradationLevel
    escalated: bool
    reason: str
    physics_hz: float
    render_fps: Optional[float]
    physics_hz_floor: float
    render_fps_floor: Optional[float]
    target_dt_s: float
    tier: str
    mode: str
    alert: Optional[DiagnosticAlert]

    def log_context(self) -> Dict[str, object]:
        return {
            "level": int(self.level),
            "previous_level": int(self.previous_level),
            "reason": self.reason,
            "physics_hz": round(self.physics_hz, 3),
            "render_fps": None if self.render_fps is None else round(self.render_fps, 3),
            "tier": self.tier,
            "mode": self.mode,
        }


class PerformanceGovernor(object):
    """治理器：把「实测频率序列」映射为「单调不减的降级等级序列」。

    使用模式（每个 Physics_Tick 一次或按定期）：

        sample = PerformanceSample(physics_hz=sched.physics_hz(),
                                    render_fps=renderer.fps_avg())
        decision = governor.observe(sample)
        if decision.escalated:
            backend.set_resolution(decision.level)
            sched.set_target_dt_s(decision.target_dt_s)
            publisher.publish_alert(decision.alert)
    """

    def __init__(
        self,
        tier: str,
        mode: str,
        window_size: int = DEFAULT_WINDOW_SIZE,
        sustained_below: int = DEFAULT_SUSTAINED_BELOW,
        base_dt_s: float = units.DEFAULT_TARGET_DT_S,
        logger: Optional[object] = None,
    ) -> None:
        self._tier = _assert_tier(tier)
        self._mode = _assert_mode(mode)
        if window_size < 1:
            raise ValueError("window_size 必须 >= 1，实际为 {0}".format(window_size))
        if sustained_below < 1:
            raise ValueError("sustained_below 必须 >= 1，实际为 {0}".format(sustained_below))
        if sustained_below > window_size:
            raise ValueError(
                "sustained_below ({0}) 不能超过 window_size ({1})".format(
                    sustained_below, window_size
                )
            )
        base = float(units.assert_finite(base_dt_s, "base_dt_s"))
        if base <= 0.0:
            raise units.UnitSystemError("base_dt_s 必须为正，实际为 {0}".format(base_dt_s))
        self._base_dt_s = base
        self._window_size = int(window_size)
        self._sustained = int(sustained_below)
        self._logger = logger
        self._level: DegradationLevel = LEVEL_BASELINE
        self._physics_hz_window: Deque[float] = deque(maxlen=self._window_size)
        self._render_fps_window: Deque[float] = deque(maxlen=self._window_size)
        self._escalation_count = 0
        self._floor_touches = 0

    # --- 只读属性 --------------------------------------------------------

    @property
    def tier(self) -> str:
        return self._tier

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def level(self) -> DegradationLevel:
        return self._level

    @property
    def escalation_count(self) -> int:
        return self._escalation_count

    @property
    def floor_touches(self) -> int:
        """触底后（L3）继续被观测的次数——只记日志、不再升级。"""
        return self._floor_touches

    @property
    def physics_hz_floor(self) -> float:
        return PhysicsHzFloors[(self._tier, self._mode)]

    @property
    def render_fps_floor(self) -> Optional[float]:
        return RenderFpsFloors.get((self._tier, self._mode))

    @property
    def target_dt_s(self) -> float:
        return target_dt_s_for(self._level, self._base_dt_s)

    def node_scale(self) -> float:
        """本等级下的 Instrument 节点缩放因子（供后端与 UI 显示）。"""
        return NODE_SCALE_BY_LEVEL[self._level]

    def scaled_num_edges(self, base_num_edges: int) -> int:
        return scaled_num_edges(base_num_edges, self._level)

    # --- 主入口 ----------------------------------------------------------

    def observe(self, sample: PerformanceSample) -> GovernorDecision:
        """记录一次样本并根据滑动窗口内的持续低频决定是否升级一档。"""
        self._physics_hz_window.append(float(sample.physics_hz))
        if sample.render_fps is not None:
            self._render_fps_window.append(float(sample.render_fps))

        previous_level = self._level
        reason = ""
        escalated = False
        alert: Optional[DiagnosticAlert] = None

        floor_hz = self.physics_hz_floor
        floor_fps = self.render_fps_floor

        if self._level >= LEVEL_FLOOR:
            # Req 14.8：触底后仅记日志，等级不再变化
            self._floor_touches += 1
            if self._logger is not None and (
                self._below(self._physics_hz_window, floor_hz)
                or (floor_fps is not None and self._below(self._render_fps_window, floor_fps))
            ):
                self._logger.info(
                    "info.governor_floor",
                    tier=self._tier,
                    mode=self._mode,
                    physics_hz=round(sample.physics_hz, 3),
                    render_fps=(
                        None if sample.render_fps is None else round(sample.render_fps, 3)
                    ),
                )
        else:
            below_physics = self._sustained_below(self._physics_hz_window, floor_hz)
            below_render = (
                floor_fps is not None
                and self._sustained_below(self._render_fps_window, floor_fps)
            )
            if below_physics or below_render:
                new_level = min(self._level + 1, LEVEL_FLOOR)
                self._level = assert_degradation_level(new_level)
                reason = (
                    "physics_hz_below_floor" if below_physics else "render_fps_below_floor"
                )
                escalated = True
                self._escalation_count += 1
                # 升级后窗口清空：让新等级的判据从零开始积累样本
                self._physics_hz_window.clear()
                self._render_fps_window.clear()
                alert = self._build_alert(previous_level, reason, sample)

        if escalated and self._logger is not None:
            self._logger.warning(
                ERR_PERFORMANCE_DEGRADED,
                level=int(self._level),
                previous_level=int(previous_level),
                reason=reason,
                tier=self._tier,
                mode=self._mode,
            )

        return GovernorDecision(
            level=self._level,
            previous_level=previous_level,
            escalated=escalated,
            reason=reason,
            physics_hz=float(sample.physics_hz),
            render_fps=None if sample.render_fps is None else float(sample.render_fps),
            physics_hz_floor=float(floor_hz),
            render_fps_floor=None if floor_fps is None else float(floor_fps),
            target_dt_s=self.target_dt_s,
            tier=self._tier,
            mode=self._mode,
            alert=alert,
        )

    def reset(self) -> None:
        """把治理器还原到 L0（仅用于测试与新一轮 Session）。

        运行时不应主动降级，Req 14.8 明确要求「单调不可逆」。生产逻辑不要调用这一方法。
        """
        self._level = LEVEL_BASELINE
        self._physics_hz_window.clear()
        self._render_fps_window.clear()
        self._escalation_count = 0
        self._floor_touches = 0

    # --- 内部 ------------------------------------------------------------

    def _sustained_below(self, window: Deque[float], floor: float) -> bool:
        """滑动窗口是否已积累到 `sustained_below` 且中位数低于下限。

        窗口未填满时不升级（避免刚启动就误判），这样属性测试也能显式控制升级时刻。
        """
        if len(window) < self._sustained:
            return False
        recent = list(window)[-self._sustained :]
        return median(recent) < floor

    @staticmethod
    def _below(window: Deque[float], floor: float) -> bool:
        return bool(window) and median(window) < floor

    def _build_alert(
        self,
        previous_level: DegradationLevel,
        reason: str,
        sample: PerformanceSample,
    ) -> DiagnosticAlert:
        node_scale = NODE_SCALE_BY_LEVEL[self._level]
        target_hz = TARGET_HZ_BY_LEVEL[self._level]
        return DiagnosticAlert(
            code=ERR_PERFORMANCE_DEGRADED,
            severity=Severity.WARNING,
            message=(
                "性能不足，仿真已从 L{0} 降至 L{1}："
                "节点数缩放至 {2:.0%}，目标物理频率 {3:.0f} Hz。"
            ).format(previous_level, self._level, node_scale, target_hz),
            context={
                "level": int(self._level),
                "previous_level": int(previous_level),
                "reason": reason,
                "tier": self._tier,
                "mode": self._mode,
                "physics_hz": round(sample.physics_hz, 3),
                "render_fps": (
                    None if sample.render_fps is None else round(sample.render_fps, 3)
                ),
                "node_scale": node_scale,
                "target_hz": target_hz,
            },
        )
