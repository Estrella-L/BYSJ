"""订阅端丢帧与静默检测（任务 2.3，错误目录 `bus_stream_gap` / `bus_peer_silent`）。

发布端每通道的 `seq` 连续递增，因此这里用真实的 `Publisher` + 进程内总线造出「正常序列」，
再刻意丢掉中间一帧来触发 `bus_stream_gap`；静默检测用注入的假时钟精确跨过 2 s 阈值。
"""

from __future__ import annotations

from pathlib import Path

from sim.bus import monitor as bus_monitor
from sim.bus import schema
from sim.core.logging_setup import get_logger
from tests.fakes.in_memory_bus import InMemoryBus


class FakeClock(object):
    """可手动推进的单调时钟（秒）。"""

    def __init__(self, now: float = 0.0) -> None:
        self.now = float(now)

    def advance(self, seconds: float) -> float:
        self.now += float(seconds)
        return self.now

    def __call__(self) -> float:
        return self.now


def _frame(t_sim: float = 0.0) -> schema.InstrumentStateFrame:
    return schema.InstrumentStateFrame(
        t_sim=t_sim,
        instruments=(
            schema.InstrumentState(
                instrument_id="gw_1",
                instrument_type="guidewire",
                nodes_mm=(0.0, 0.0, 0.0, 1.5, -2.25, 3.125),
                tip_index=1,
                insertion_mm=12.5,
            ),
        ),
    )


class TestStreamGap:
    def test_continuous_sequence_raises_no_alert(self):
        clock = FakeClock()
        mon = bus_monitor.StreamMonitor(clock=clock)
        for seq in range(5):
            accepted, alert = mon.observe(schema.MessageType.STATE_INSTRUMENTS, seq)
            assert accepted and alert is None
        assert mon.alert_codes() == []
        assert mon.missed_frames == 0

    def test_seq_jump_reports_bus_stream_gap_with_counts(self):
        clock = FakeClock()
        mon = bus_monitor.StreamMonitor(clock=clock)
        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 40)
        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 41)

        accepted, alert = mon.observe(schema.MessageType.STATE_INSTRUMENTS, 43)

        assert accepted
        assert alert is not None
        assert alert.code == bus_monitor.ERR_BUS_STREAM_GAP
        assert alert.topic == schema.MessageType.STATE_INSTRUMENTS
        assert alert.context == {
            "expected_seq": 42,
            "received_seq": 43,
            "missed_frames": 1,
        }
        stats = mon.stats(schema.MessageType.STATE_INSTRUMENTS)
        assert (stats.gaps, stats.missed_frames, stats.expected_seq) == (1, 1, 44)

    def test_gap_is_reported_once_and_stream_resynchronizes(self):
        mon = bus_monitor.StreamMonitor(clock=FakeClock())
        for seq in (0, 1, 5, 6, 7):
            mon.observe(schema.MessageType.STATE_INSTRUMENTS, seq)
        assert mon.alert_codes() == [bus_monitor.ERR_BUS_STREAM_GAP]
        assert mon.missed_frames == 3

    def test_late_subscriber_first_frame_is_not_a_gap(self):
        """PUB 不缓存历史：晚加入的订阅者从任意 seq 起步都不算丢帧。"""
        mon = bus_monitor.StreamMonitor(clock=FakeClock())

        accepted, alert = mon.observe(schema.MessageType.STATE_INSTRUMENTS, 40)

        assert accepted and alert is None
        assert mon.stats(schema.MessageType.STATE_INSTRUMENTS).expected_seq == 41

    def test_stale_frame_is_dropped_without_alert(self):
        mon = bus_monitor.StreamMonitor(clock=FakeClock())
        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 0)
        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 1)

        accepted, alert = mon.observe(schema.MessageType.STATE_INSTRUMENTS, 1)

        assert accepted is False and alert is None
        assert mon.stats(schema.MessageType.STATE_INSTRUMENTS).stale_frames == 1
        assert mon.alert_codes() == []

    def test_channels_are_tracked_independently(self):
        mon = bus_monitor.StreamMonitor(clock=FakeClock())
        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 0)
        mon.observe(schema.MessageType.DIAG_SIMULATION, 0)
        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 2)

        assert mon.alert_codes() == [bus_monitor.ERR_BUS_STREAM_GAP]
        assert mon.alerts[0].topic == schema.MessageType.STATE_INSTRUMENTS
        assert mon.stats(schema.MessageType.DIAG_SIMULATION).gaps == 0

    def test_dropped_frame_on_a_real_publish_stream_is_detected(self):
        """在真实的 Publisher 序列上丢掉中间一帧，订阅端必须报 `bus_stream_gap`。"""
        bus = InMemoryBus()
        pub = bus.publisher()
        sub = bus.subscribe("state.")
        for i in range(4):
            pub.publish_instruments(_frame(float(i))).unwrap()

        envelopes = sub.poll()
        delivered = envelopes[:1] + envelopes[2:]  # 模拟 seq=1 的帧在传输中丢失

        mon = bus_monitor.StreamMonitor(clock=FakeClock())
        alerts = [mon.observe_envelope(env)[1] for env in delivered]

        codes = [alert.code for alert in alerts if alert is not None]
        assert codes == [bus_monitor.ERR_BUS_STREAM_GAP]
        assert mon.alerts[0].context["expected_seq"] == 1
        assert mon.alerts[0].context["received_seq"] == 2


class TestPeerSilent:
    def test_silence_shorter_than_two_seconds_is_not_reported(self):
        clock = FakeClock()
        mon = bus_monitor.StreamMonitor(clock=clock)
        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 0)

        clock.advance(1.999)

        assert mon.check_liveness() is None
        assert mon.is_silent is False

    def test_two_seconds_without_messages_reports_bus_peer_silent(self):
        clock = FakeClock()
        mon = bus_monitor.StreamMonitor(clock=clock)
        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 0)

        clock.advance(2.0)
        alert = mon.check_liveness()

        assert alert is not None
        assert alert.code == bus_monitor.ERR_BUS_PEER_SILENT
        assert alert.context["timeout_s"] == bus_monitor.DEFAULT_SILENCE_TIMEOUT_S
        assert alert.context["silent_s"] >= 2.0
        assert mon.is_silent is True

    def test_silence_is_reported_once_until_a_message_arrives(self):
        clock = FakeClock()
        mon = bus_monitor.StreamMonitor(clock=clock)
        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 0)

        clock.advance(2.5)
        assert mon.check_liveness() is not None
        clock.advance(1.0)
        assert mon.check_liveness() is None  # 同一段静默不重复告警

        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 1)
        assert mon.is_silent is False
        clock.advance(2.5)
        assert mon.check_liveness().code == bus_monitor.ERR_BUS_PEER_SILENT

    def test_startup_before_first_message_starts_the_clock(self):
        clock = FakeClock()
        mon = bus_monitor.StreamMonitor(clock=clock)

        assert mon.check_liveness() is None  # 首次调用只是起表
        clock.advance(2.0)
        assert mon.check_liveness().code == bus_monitor.ERR_BUS_PEER_SILENT


class TestStructuredLogging:
    def test_alerts_are_logged_with_their_error_codes(self, tmp_log_dir):
        clock = FakeClock()
        logger = get_logger("client", str(tmp_log_dir))
        mon = bus_monitor.StreamMonitor(clock=clock, logger=logger)

        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 0)
        mon.observe(schema.MessageType.STATE_INSTRUMENTS, 2)
        clock.advance(2.5)
        mon.check_liveness()

        written = Path(logger.path_for()).read_text(encoding="utf-8")
        assert bus_monitor.ERR_BUS_STREAM_GAP in written
        assert bus_monitor.ERR_BUS_PEER_SILENT in written
        assert '"severity": "warning"' in written  # 静默是 warning
        assert '"severity": "error"' in written  # 丢帧是 error
