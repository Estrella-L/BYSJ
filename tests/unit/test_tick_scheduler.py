"""`TickScheduler` 的边界与配置校验用例（Req 5.1、5.2、5.3）。

property_10 的属性测试已经覆盖了主流路径；这里补充配置错误、`reset()`、
`set_target_dt_s()` 与 `snapshot_diagnostics()` 的细节路径。
"""

from __future__ import annotations

import pytest

from sim.core import units
from sim.core.tick_scheduler import (
    DEFAULT_TICK_WINDOW,
    ERR_SIMULATION_DEGRADED,
    ERR_TICK_OVERRUN,
    MAX_SKIP_TICKS,
    OVERRUN_STREAK_THRESHOLD,
    TickScheduler,
)


class _CaptureLogger(object):
    def __init__(self) -> None:
        self.records = []

    def _put(self, sev, code, **ctx):
        self.records.append((sev, code, ctx))

    def debug(self, code, **ctx):
        self._put("debug", code, **ctx)

    def info(self, code, **ctx):
        self._put("info", code, **ctx)

    def warning(self, code, **ctx):
        self._put("warning", code, **ctx)

    def error(self, code, **ctx):
        self._put("error", code, **ctx)


TARGET_DT = 1.0 / 60.0
OVERRUN_ELAPSED = TARGET_DT * 3.0


def test_target_dt_must_be_positive():
    with pytest.raises(units.UnitSystemError):
        TickScheduler(target_dt_s=0.0)
    with pytest.raises(units.UnitSystemError):
        TickScheduler(target_dt_s=-1e-3)


def test_multiplier_must_be_greater_than_one():
    with pytest.raises(ValueError):
        TickScheduler(overrun_multiplier=1.0)


def test_streak_threshold_must_be_positive():
    with pytest.raises(ValueError):
        TickScheduler(overrun_streak_threshold=0)


def test_window_size_must_be_positive():
    with pytest.raises(ValueError):
        TickScheduler(window_size=0)


def test_negative_elapsed_is_rejected():
    scheduler = TickScheduler(target_dt_s=TARGET_DT)
    with pytest.raises(units.UnitSystemError):
        scheduler.on_tick_measured(-1e-6)


def test_defaults_match_design_document():
    scheduler = TickScheduler()
    assert scheduler.target_dt_s == units.DEFAULT_TARGET_DT_S
    assert scheduler.overrun_threshold_s == pytest.approx(scheduler.target_dt_s * 2.0)
    assert scheduler.sample_count == 0


def test_at_threshold_is_not_overrun():
    """Req 5.2 的判据用严格大于（`>`），刚好等于阈值不算 overrun。"""
    scheduler = TickScheduler(target_dt_s=TARGET_DT)
    decision = scheduler.on_tick_measured(scheduler.overrun_threshold_s)
    assert not decision.is_overrun and decision.skip_next == 0


def test_reset_clears_streak_and_counters():
    scheduler = TickScheduler(target_dt_s=TARGET_DT)
    for _ in range(OVERRUN_STREAK_THRESHOLD):
        scheduler.on_tick_measured(OVERRUN_ELAPSED)
    assert scheduler.overrun_streak == OVERRUN_STREAK_THRESHOLD
    assert scheduler.degraded_alert_count == 1
    scheduler.reset()
    assert scheduler.overrun_streak == 0
    assert scheduler.overrun_count == 0
    assert scheduler.degraded_alert_count == 0
    assert scheduler.skipped_ticks == 0
    assert scheduler.sample_count == 0


def test_set_target_dt_updates_threshold_without_touching_streak():
    scheduler = TickScheduler(target_dt_s=TARGET_DT)
    for _ in range(3):
        scheduler.on_tick_measured(OVERRUN_ELAPSED)
    assert scheduler.overrun_streak == 3
    scheduler.set_target_dt_s(1.0 / 30.0)     # L3 目标步长
    assert scheduler.overrun_streak == 3
    assert scheduler.target_dt_s == pytest.approx(1.0 / 30.0)
    with pytest.raises(units.UnitSystemError):
        scheduler.set_target_dt_s(-1.0)


def test_second_degraded_alert_after_break():
    """一次非 overrun 后重置 streak，再次达到阈值可再发一次告警。"""
    scheduler = TickScheduler(target_dt_s=TARGET_DT)
    for _ in range(OVERRUN_STREAK_THRESHOLD):
        scheduler.on_tick_measured(OVERRUN_ELAPSED)
    scheduler.on_tick_measured(TARGET_DT * 0.1)    # 打破 streak
    for _ in range(OVERRUN_STREAK_THRESHOLD - 1):
        d = scheduler.on_tick_measured(OVERRUN_ELAPSED)
        assert not d.degraded
    final = scheduler.on_tick_measured(OVERRUN_ELAPSED)
    assert final.degraded
    assert scheduler.degraded_alert_count == 2


def test_logger_receives_overrun_and_degraded():
    logger = _CaptureLogger()
    scheduler = TickScheduler(target_dt_s=TARGET_DT, logger=logger)
    for _ in range(OVERRUN_STREAK_THRESHOLD):
        scheduler.on_tick_measured(OVERRUN_ELAPSED)
    codes = [r[1] for r in logger.records]
    assert codes.count(ERR_TICK_OVERRUN) == OVERRUN_STREAK_THRESHOLD
    assert codes.count(ERR_SIMULATION_DEGRADED) == 1


def test_snapshot_diagnostics_shape():
    scheduler = TickScheduler(target_dt_s=TARGET_DT)
    scheduler.on_tick_measured(TARGET_DT * 0.5)
    scheduler.on_tick_measured(OVERRUN_ELAPSED)
    hz, med, mx, skipped, contacts, level = scheduler.snapshot_diagnostics(
        degrade_level=2, active_contacts=5
    )
    assert hz > 0.0 and med > 0.0 and mx >= med
    assert skipped == MAX_SKIP_TICKS   # 一次 overrun 跳一次
    assert contacts == 5 and level == 2


def test_snapshot_diagnostics_rejects_invalid_arguments():
    scheduler = TickScheduler(target_dt_s=TARGET_DT)
    with pytest.raises(ValueError):
        scheduler.snapshot_diagnostics(degrade_level=-1)
    with pytest.raises(ValueError):
        scheduler.snapshot_diagnostics(degrade_level=999)
    with pytest.raises(ValueError):
        scheduler.snapshot_diagnostics(active_contacts=-3)


def test_default_window_uses_recent_samples():
    """滑动窗口容量为 `DEFAULT_TICK_WINDOW`，超出后旧样本被丢弃。"""
    scheduler = TickScheduler(target_dt_s=TARGET_DT)
    for _ in range(DEFAULT_TICK_WINDOW + 5):
        scheduler.on_tick_measured(TARGET_DT * 0.5)
    assert scheduler.sample_count == DEFAULT_TICK_WINDOW
    for _ in range(DEFAULT_TICK_WINDOW):
        scheduler.on_tick_measured(TARGET_DT * 1.5)
    assert scheduler.tick_ms_max() < TARGET_DT * 2.0 * 1000.0 + 1e-6  # 阈值内
