"""`DivergenceMonitor` 的边界与配置校验用例（Req 5.4、5.5）。"""

from __future__ import annotations

import pytest

from sim.core import units
from sim.core.divergence_monitor import (
    ERR_SIMULATION_DIVERGED,
    DivergenceMonitor,
)


def test_threshold_must_be_positive():
    with pytest.raises(units.UnitSystemError):
        DivergenceMonitor(threshold_mm_s=0.0)
    with pytest.raises(units.UnitSystemError):
        DivergenceMonitor(threshold_mm_s=-1.0)


def test_negative_speed_is_rejected():
    monitor = DivergenceMonitor()
    with pytest.raises(units.UnitSystemError):
        monitor.check(-1.0)


def test_at_threshold_is_not_diverged():
    """严格大于阈值才判定发散（`>`）。"""
    monitor = DivergenceMonitor()
    d = monitor.check(units.DIVERGENCE_SPEED_MM_S)
    assert not d.diverged and d.alert is None


def test_first_trigger_produces_alert_with_context():
    monitor = DivergenceMonitor()
    d = monitor.check(units.DIVERGENCE_SPEED_MM_S * 1.5)
    assert d.triggered_now and d.diverged
    assert d.alert is not None
    assert d.alert.code == ERR_SIMULATION_DIVERGED
    assert d.alert.severity == "error"
    assert "m/s" in d.alert.message
    assert "max_speed_m_s" in d.alert.context
    # 首次触发计数 +1
    assert monitor.trigger_count == 1


def test_diverged_state_persists_without_re_alerting():
    monitor = DivergenceMonitor()
    monitor.check(units.DIVERGENCE_SPEED_MM_S * 2.0)
    for _ in range(5):
        d = monitor.check(units.DIVERGENCE_SPEED_MM_S * 2.0)
        assert d.diverged and not d.triggered_now
        assert d.alert is None


def test_diverged_state_persists_even_when_speed_falls():
    """一旦进入发散态就保持，直到 `reset()`。"""
    monitor = DivergenceMonitor()
    monitor.check(units.DIVERGENCE_SPEED_MM_S * 2.0)
    d = monitor.check(1.0)
    assert d.diverged and not d.triggered_now


def test_reset_rearms_alert():
    monitor = DivergenceMonitor()
    monitor.check(units.DIVERGENCE_SPEED_MM_S * 3.0)
    monitor.reset()
    assert not monitor.is_diverged
    d = monitor.check(units.DIVERGENCE_SPEED_MM_S * 1.1)
    assert d.triggered_now
    assert monitor.trigger_count == 2


def test_logger_receives_error_on_trigger():
    class Rec(object):
        def __init__(self):
            self.records = []

        def error(self, code, **ctx):
            self.records.append((code, ctx))

        def info(self, code, **ctx):
            pass

        def warning(self, code, **ctx):
            pass

        def debug(self, code, **ctx):
            pass

    logger = Rec()
    monitor = DivergenceMonitor(logger=logger)
    monitor.check(units.DIVERGENCE_SPEED_MM_S * 1.5)
    assert len(logger.records) == 1
    assert logger.records[0][0] == ERR_SIMULATION_DIVERGED


def test_excess_property_reports_positive_only_when_over():
    monitor = DivergenceMonitor()
    d1 = monitor.check(100.0)
    assert d1.excess_mm_s == 0.0
    d2 = monitor.check(units.DIVERGENCE_SPEED_MM_S * 2.0)
    assert d2.excess_mm_s == pytest.approx(units.DIVERGENCE_SPEED_MM_S)
