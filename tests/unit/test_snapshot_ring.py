"""`SnapshotRing` 的边界与错误路径用例（Req 5.5）。"""

from __future__ import annotations

import pytest

from sim.core import units
from sim.core.snapshot_ring import SnapshotRing


def test_interval_must_be_positive():
    with pytest.raises(units.UnitSystemError):
        SnapshotRing(interval_s=0.0)
    with pytest.raises(units.UnitSystemError):
        SnapshotRing(interval_s=-1.0)


def test_capacity_must_be_positive():
    with pytest.raises(ValueError):
        SnapshotRing(capacity=0)


def test_first_call_always_captures():
    """首次 `maybe_capture` 无需等 interval，直接拍一张定基准。"""
    ring = SnapshotRing(interval_s=1.0)
    record = ring.maybe_capture(0.5, lambda: b"first")
    assert record is not None
    assert record.blob == b"first"
    assert ring.size == 1


def test_interval_gates_subsequent_captures():
    ring = SnapshotRing(interval_s=1.0, capacity=3)
    ring.maybe_capture(0.0, lambda: b"a")
    assert ring.maybe_capture(0.5, lambda: b"b") is None    # 未到 interval
    assert ring.maybe_capture(1.0, lambda: b"c") is not None  # 到期
    assert ring.size == 2


def test_provider_failure_does_not_advance_timer():
    """provider 一时失败不改变「上次拍摄时间」，下一次到期依然会尝试。"""
    ring = SnapshotRing(interval_s=1.0)
    ring.maybe_capture(0.0, lambda: b"first")
    boom = []

    def bad_provider():
        boom.append(1)
        raise RuntimeError("serialize failed")

    result = ring.maybe_capture(1.5, bad_provider)
    assert result is None
    assert ring.provider_failures == 1
    assert ring.last_capture_t_sim == 0.0    # 未推进
    # 再次调用会重新尝试
    result2 = ring.maybe_capture(2.0, lambda: b"recovered")
    assert result2 is not None
    assert ring.size == 2


def test_provider_returning_non_bytes_is_ignored():
    ring = SnapshotRing(interval_s=1.0)
    ring.maybe_capture(0.0, lambda: b"a")
    result = ring.maybe_capture(1.0, lambda: "not-bytes")
    assert result is None
    assert ring.provider_failures == 1
    assert ring.size == 1


def test_capture_bypasses_interval():
    ring = SnapshotRing(interval_s=1.0)
    ring.capture(0.0, b"a")
    ring.capture(0.01, b"b")  # 无视 interval
    assert ring.size == 2


def test_capture_rejects_non_bytes():
    ring = SnapshotRing(interval_s=1.0)
    with pytest.raises(TypeError):
        ring.capture(0.0, "abc")   # type: ignore[arg-type]


def test_latest_within_age_boundary():
    ring = SnapshotRing(interval_s=1.0, capacity=3)
    ring.capture(1.0, b"a")
    ring.capture(2.0, b"b")
    ring.capture(3.0, b"c")
    # now = 3.5, age of latest = 0.5 → in
    assert ring.latest_within(0.6, 3.5).blob == b"c"
    # now = 4.5, latest age = 1.5 > 1.0 → out, mid age = 2.5 > 1.0 → out
    assert ring.latest_within(1.0, 4.5) is None
    # now = 3.5, age <= 2.5 → 最新一份
    assert ring.latest_within(2.5, 3.5).blob == b"c"


def test_latest_within_returns_latest_of_multiple_valid_records():
    ring = SnapshotRing(interval_s=0.5, capacity=3)
    ring.capture(1.0, b"a")
    ring.capture(1.5, b"b")
    ring.capture(2.0, b"c")
    assert ring.latest_within(1.0, 2.0).blob == b"c"


def test_records_are_returned_oldest_to_newest():
    ring = SnapshotRing(interval_s=0.001, capacity=3)
    ring.capture(1.0, b"a")
    ring.capture(2.0, b"b")
    ring.capture(3.0, b"c")
    ring.capture(4.0, b"d")     # 覆盖最旧的 a
    seq = [r.blob for r in ring.records()]
    assert seq == [b"b", b"c", b"d"]
    assert ring.oldest().blob == b"b"
    assert ring.latest().blob == b"d"


def test_clear_resets_state():
    ring = SnapshotRing(interval_s=1.0)
    ring.capture(0.0, b"a")
    ring.clear()
    assert ring.size == 0
    assert ring.latest() is None
    assert ring.last_capture_t_sim is None
    # 清空后首次调用再次总是触发
    result = ring.maybe_capture(0.5, lambda: b"reborn")
    assert result is not None


def test_negative_t_sim_is_rejected():
    ring = SnapshotRing(interval_s=1.0)
    with pytest.raises(units.UnitSystemError):
        ring.maybe_capture(-0.1, lambda: b"a")
    with pytest.raises(units.UnitSystemError):
        ring.capture(-0.1, b"a")
    with pytest.raises(units.UnitSystemError):
        ring.latest_within(-0.1, 0.0)
