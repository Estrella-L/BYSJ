"""1 Hz 自动快照与最近 2 份保留（design.md「SnapshotRing」，Req 5.5、Property 10）。

`SnapshotRing` 只管「什么时候该拍一张、留住哪几张、按年龄取回哪一张」，快照 blob 的
序列化格式由后端负责（`KinematicStubBackend.snapshot()` 与将来的 `SofaBackend.snapshot()`
各自决定）。因此本模块不 import Sofa，也不认识具体 blob 的内容——它是纯粹的环形缓冲。

**时间口径统一在 t_sim（仿真时间）**：Req 5.5 的「不早于 1 秒前的自动快照」是相对物理时间
的，与墙钟无关；这样在 tick 追赶或降级到 30 Hz 时，恢复窗口不会被墙钟漂移悄悄拉长。

判据（Property 10 的第四条）：

- **拍摄条件**：`maybe_capture(t_sim, provider)` 距上一次拍摄的 `t_sim` 增量
  `>= interval_s` 才触发；首次调用总是拍摄（用调用时的 `t_sim` 作为基准）。
- **年龄不超过阈值**：`latest_within(max_age_s, now_t_sim)` 只返回 `now - t_sim <= max_age_s`
  的记录，恢复路径以此挑最新一份「不早于 1 秒前」的快照。
- **容量恒定**：环形缓冲最多留最近 `capacity` 份（默认 2，Req 5.5），超容量后最旧的一份
  被覆盖。

拍摄失败（`provider` 抛出 / 返回非 `bytes`）不写入缓冲，也不改变「上次拍摄时间」——下一次
到期依然会尝试；这样后端瞬时不可序列化时不会把恢复窗口悄悄拖到 2 秒之外。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Optional, Tuple

from sim.core import units

__all__ = [
    "DEFAULT_SNAPSHOT_INTERVAL_S",
    "DEFAULT_SNAPSHOT_CAPACITY",
    "SnapshotRecord",
    "SnapshotRing",
]

#: Req 5.5 的自动快照间隔默认值：1 秒。
DEFAULT_SNAPSHOT_INTERVAL_S = 1.0
#: Req 5.5 保留最近 2 份。
DEFAULT_SNAPSHOT_CAPACITY = 2


@dataclass(frozen=True)
class SnapshotRecord(object):
    """一份自动快照：仿真时间戳 + 序列化后的字节。

    `blob` 由后端定义格式（`KinematicStubBackend` 用 JSON、`SofaBackend` 将来可能用二进制），
    此处只保证「往返一致」：`blob` 是被后端 `snapshot()` 直接返回的字节。
    """

    t_sim: float
    blob: bytes

    @property
    def size_bytes(self) -> int:
        return len(self.blob)


class SnapshotRing(object):
    """按 `interval_s` 自动拍摄、按 `capacity` 保留最近若干份的环形缓冲。

    使用模式：

        ring = SnapshotRing(interval_s=1.0, capacity=2)
        # 每个 Physics_Tick 结束后调用一次
        ring.maybe_capture(t_sim, lambda: backend.snapshot())
        # 收到 restore_snapshot 命令时取最近一份（不早于 1 秒前）
        record = ring.latest_within(1.0, t_sim)
        if record is not None:
            backend.restore(record.blob)
    """

    def __init__(
        self,
        interval_s: float = DEFAULT_SNAPSHOT_INTERVAL_S,
        capacity: int = DEFAULT_SNAPSHOT_CAPACITY,
    ) -> None:
        interval = float(units.assert_finite(interval_s, "interval_s"))
        if interval <= 0.0:
            raise units.UnitSystemError(
                "interval_s 必须为正（s），实际为 {0}".format(interval_s)
            )
        if capacity < 1:
            raise ValueError("capacity 必须 >= 1，实际为 {0}".format(capacity))
        self._interval_s = interval
        self._capacity = int(capacity)
        self._records: Deque[SnapshotRecord] = deque(maxlen=self._capacity)
        self._last_capture_t: Optional[float] = None
        self._attempts = 0
        self._captured = 0
        self._provider_failures = 0

    # --- 只读属性 --------------------------------------------------------

    @property
    def interval_s(self) -> float:
        return self._interval_s

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def size(self) -> int:
        return len(self._records)

    @property
    def last_capture_t_sim(self) -> Optional[float]:
        return self._last_capture_t

    @property
    def attempts(self) -> int:
        return self._attempts

    @property
    def captured_count(self) -> int:
        return self._captured

    @property
    def provider_failures(self) -> int:
        return self._provider_failures

    def records(self) -> Tuple[SnapshotRecord, ...]:
        """按拍摄时间由旧到新返回全部保留的快照。"""
        return tuple(self._records)

    # --- 拍摄 ------------------------------------------------------------

    def maybe_capture(
        self,
        t_sim: float,
        blob_provider: Callable[[], bytes],
    ) -> Optional[SnapshotRecord]:
        """按 `interval_s` 判断是否到期，到期即调用 `blob_provider()` 并写入环形缓冲。

        `blob_provider` 是一个 thunk，避免每 tick 都做无谓的序列化开销——只有真正到期时
        才会被调用。成功返回新写入的记录；未到期或 provider 失败时返回 `None`。
        """
        now = float(units.assert_time_s(t_sim, "t_sim"))
        self._attempts += 1
        if self._last_capture_t is not None and (now - self._last_capture_t) < self._interval_s:
            return None
        try:
            blob = blob_provider()
        except Exception:
            # provider 一时失败不改变「上次拍摄时间」，下一次到期依然会尝试
            self._provider_failures += 1
            return None
        if not isinstance(blob, (bytes, bytearray)):
            self._provider_failures += 1
            return None
        return self._store(now, bytes(blob))

    def capture(self, t_sim: float, blob: bytes) -> SnapshotRecord:
        """无视间隔的强制拍摄；用于测试与显式「保存进度」类命令。"""
        now = float(units.assert_time_s(t_sim, "t_sim"))
        if not isinstance(blob, (bytes, bytearray)):
            raise TypeError("blob 必须是 bytes 或 bytearray，实际为 {0}".format(type(blob).__name__))
        self._attempts += 1
        return self._store(now, bytes(blob))

    # --- 查询 ------------------------------------------------------------

    def latest(self) -> Optional[SnapshotRecord]:
        return self._records[-1] if self._records else None

    def oldest(self) -> Optional[SnapshotRecord]:
        return self._records[0] if self._records else None

    def latest_within(
        self, max_age_s: float, now_t_sim: float
    ) -> Optional[SnapshotRecord]:
        """返回年龄 `now_t_sim - t_sim <= max_age_s` 的最新一份；否则 `None`。"""
        age_limit = float(units.assert_time_s(max_age_s, "max_age_s"))
        now = float(units.assert_time_s(now_t_sim, "now_t_sim"))
        for record in reversed(self._records):
            if now - record.t_sim <= age_limit:
                return record
        return None

    def clear(self) -> None:
        """清空缓冲并复位「上次拍摄时间」，供 Session 复位或新场景装载后使用。"""
        self._records.clear()
        self._last_capture_t = None

    # --- 内部 ------------------------------------------------------------

    def _store(self, t_sim: float, blob: bytes) -> SnapshotRecord:
        record = SnapshotRecord(t_sim=t_sim, blob=blob)
        self._records.append(record)
        self._last_capture_t = t_sim
        self._captured += 1
        return record
