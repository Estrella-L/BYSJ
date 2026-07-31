"""真实 ZeroMQ 端口绑定与收发（任务 2.1，Req 6.1、6.2、6.4）。

进程内替身覆盖的是消息契约（`tests/unit/test_bus_publisher_puller.py`），这里补上替身
替换掉的那一层：`tcp://127.0.0.1` 绑定、PUB→SUB 的 topic 前缀过滤、PUSH→PULL 的
非阻塞排空，以及端口被占用时的 `bus_port_unavailable`。

PUB/SUB 是慢加入者语义（连接建立前发布的消息会丢），因此断言前先用重复发布探测
连接就绪，再开始计数。
"""

from __future__ import annotations

import socket
import time
from typing import List, Optional, Tuple

import pytest
import zmq

from sim.bus import envelope, schema
from sim.bus.publisher import open_publisher
from sim.bus.puller import CommandBatch, open_puller
from sim.bus.transport import (
    ERR_BUS_PORT_UNAVAILABLE,
    BusConfig,
    open_pub_transport,
    open_pull_transport,
)

pytestmark = pytest.mark.integration

_RECV_TIMEOUT_MS = 200
_READY_TIMEOUT_S = 5.0


def _free_port() -> int:
    probe = socket.socket()
    try:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
    finally:
        probe.close()


@pytest.fixture()
def bus_cfg() -> BusConfig:
    return BusConfig(host="127.0.0.1", pub_port=_free_port(), pull_port=_free_port())


@pytest.fixture()
def zmq_ctx():
    ctx = zmq.Context()
    try:
        yield ctx
    finally:
        ctx.destroy(linger=0)


def _frame(t_sim: float = 0.0) -> schema.InstrumentStateFrame:
    return schema.InstrumentStateFrame(
        t_sim=t_sim,
        instruments=(
            schema.InstrumentState(
                instrument_id="gw_1",
                instrument_type="guidewire",
                nodes_mm=(0.0, 0.0, 0.0, 1.5, -2.25, 3.125),
                tip_index=1,
                insertion_mm=42.5,
            ),
        ),
    )


def _alert() -> schema.DiagnosticAlert:
    return schema.DiagnosticAlert(
        code="simulation_degraded", severity="warning", message="仿真已降级"
    )


def _sub_socket(ctx: zmq.Context, endpoint: str, prefix: str) -> zmq.Socket:
    sub = ctx.socket(zmq.SUB)
    sub.setsockopt(zmq.LINGER, 0)
    sub.setsockopt(zmq.RCVTIMEO, _RECV_TIMEOUT_MS)
    sub.setsockopt_string(zmq.SUBSCRIBE, prefix)
    sub.connect(endpoint)
    return sub


def _recv(sub: zmq.Socket) -> Optional[Tuple[str, bytes]]:
    try:
        topic, raw = sub.recv_multipart()
    except zmq.Again:
        return None
    return topic.decode("utf-8"), raw


def _wait_until_subscribed(publisher, sub: zmq.Socket, probe: str = "state.") -> None:
    """反复发布探测帧直到 SUB 收到第一帧，随后把队列里的探测帧排空。"""
    send_probe = (
        (lambda: publisher.publish_instruments(_frame(0.0)))
        if probe == "state."
        else (lambda: publisher.publish_alert(_alert()))
    )
    deadline = time.monotonic() + _READY_TIMEOUT_S
    while time.monotonic() < deadline:
        send_probe().unwrap()
        if _recv(sub) is not None:
            while _recv(sub) is not None:
                pass
            return
    pytest.fail("SUB 未在 {0}s 内建立订阅".format(_READY_TIMEOUT_S))


def _drain(sub: zmq.Socket, expected: int) -> List[Tuple[str, bytes]]:
    got = []  # type: List[Tuple[str, bytes]]
    deadline = time.monotonic() + _READY_TIMEOUT_S
    while len(got) < expected and time.monotonic() < deadline:
        item = _recv(sub)
        if item is not None:
            got.append(item)
    return got


class TestPubSubOverLoopback:
    def test_binds_loopback_endpoint_and_round_trips_state_frame(self, bus_cfg, zmq_ctx):
        with open_publisher(bus_cfg).unwrap() as pub:
            assert pub.endpoint == "tcp://127.0.0.1:{0}".format(bus_cfg.pub_port)
            sub = _sub_socket(zmq_ctx, bus_cfg.pub_endpoint, "state.")
            try:
                _wait_until_subscribed(pub, sub)
                frame = _frame(0.75)
                sent = pub.publish_instruments(frame).unwrap()

                received = _drain(sub, 1)
                assert len(received) == 1
                topic, raw = received[0]
                assert topic == schema.MessageType.STATE_INSTRUMENTS
                env = envelope.decode(raw).unwrap()
                assert env.type == schema.MessageType.STATE_INSTRUMENTS
                assert env.seq == sent.seq
                assert env.t_wall_ns == sent.t_wall_ns
                assert env.payload == frame
            finally:
                sub.close(linger=0)

    def test_seq_is_monotonic_per_channel_over_the_wire(self, bus_cfg, zmq_ctx):
        with open_publisher(bus_cfg).unwrap() as pub:
            sub = _sub_socket(zmq_ctx, bus_cfg.pub_endpoint, "")
            try:
                _wait_until_subscribed(pub, sub)
                base = pub.next_seq(schema.MessageType.STATE_INSTRUMENTS)
                for i in range(3):
                    pub.publish_instruments(_frame(float(i))).unwrap()
                for _ in range(2):
                    pub.publish_contacts(schema.WallContactBatch(contacts=())).unwrap()

                seqs = {}
                for topic, raw in _drain(sub, 5):
                    seqs.setdefault(topic, []).append(envelope.decode(raw).unwrap().seq)
                assert seqs[schema.MessageType.STATE_INSTRUMENTS] == [base, base + 1, base + 2]
                assert seqs[schema.MessageType.STATE_CONTACTS] == [0, 1]
            finally:
                sub.close(linger=0)

    def test_prefix_filtering_drops_other_channels(self, bus_cfg, zmq_ctx):
        with open_publisher(bus_cfg).unwrap() as pub:
            diag_sub = _sub_socket(zmq_ctx, bus_cfg.pub_endpoint, "diag.")
            state_sub = _sub_socket(zmq_ctx, bus_cfg.pub_endpoint, "state.")
            try:
                _wait_until_subscribed(pub, diag_sub, probe="diag.")
                _wait_until_subscribed(pub, state_sub, probe="state.")
                while _recv(diag_sub) is not None:
                    pass

                pub.publish_alert(_alert()).unwrap()
                pub.publish_instruments(_frame(1.0)).unwrap()

                diag_topics = [topic for topic, _ in _drain(diag_sub, 1)]
                state_topics = [topic for topic, _ in _drain(state_sub, 1)]
                assert diag_topics == [schema.MessageType.DIAG_ALERT]
                assert state_topics == [schema.MessageType.STATE_INSTRUMENTS]
                assert _recv(diag_sub) is None  # state.* 不会落到 diag 订阅者
            finally:
                diag_sub.close(linger=0)
                state_sub.close(linger=0)


class TestPushPullOverLoopback:
    def test_drains_all_commands_of_one_tick_and_aggregates_by_device_id(self, bus_cfg, zmq_ctx):
        with open_puller(bus_cfg).unwrap() as puller:
            assert puller.endpoint == "tcp://127.0.0.1:{0}".format(bus_cfg.pull_port)
            push = zmq_ctx.socket(zmq.PUSH)
            push.setsockopt(zmq.LINGER, 200)
            push.connect(bus_cfg.pull_endpoint)
            try:
                events = [
                    ("gw_1", 1.0, 5.0, 0.1),
                    ("cath_1", 2.0, 0.0, 0.2),
                    ("gw_1", -0.5, -1.0, 0.3),
                ]
                for seq, (device_id, dz, dtheta, ts) in enumerate(events):
                    raw = envelope.encode(
                        schema.MessageType.INSERTION,
                        seq,
                        schema.InsertionEvent(device_id, "keyboard_mouse", dz, dtheta, ts),
                    ).unwrap()
                    push.send(raw)
                push.send(
                    envelope.encode(
                        schema.MessageType.FLUOROSCOPY, 0, schema.FluoroscopyCommand("on")
                    ).unwrap()
                )

                insertions = []
                fluoro = []
                deadline = time.monotonic() + _READY_TIMEOUT_S
                while len(insertions) < 3 and time.monotonic() < deadline:
                    batch = puller.drain()
                    insertions.extend(batch.insertions)
                    fluoro.extend(batch.fluoroscopy)
                    if batch.is_empty:
                        time.sleep(0.01)

                assert len(insertions) == 3
                assert len(fluoro) == 1
                merged = puller.drain()
                assert merged.is_empty  # 队列已被排空，本 tick 不再有残留

                agg = CommandBatch(insertions=tuple(insertions)).aggregate_insertions()
                assert list(agg.keys()) == ["gw_1", "cath_1"]
                assert agg["gw_1"].dz == pytest.approx(0.5)
                assert agg["gw_1"].dtheta == pytest.approx(4.0)
                assert agg["gw_1"].count == 2
                assert agg["cath_1"].dz == pytest.approx(2.0)
            finally:
                push.close(linger=0)

    def test_drain_returns_immediately_when_no_command_arrived(self, bus_cfg):
        with open_puller(bus_cfg).unwrap() as puller:
            started = time.monotonic()
            assert puller.drain().is_empty
            assert time.monotonic() - started < 0.5


class TestPortUnavailable:
    def test_pub_port_in_use_returns_bus_port_unavailable(self, bus_cfg):
        holder = open_pub_transport(bus_cfg).unwrap()
        try:
            res = open_publisher(bus_cfg)
            assert res.is_err
            assert res.error.code == ERR_BUS_PORT_UNAVAILABLE
            assert res.error.port == bus_cfg.pub_port
            assert res.error.endpoint == bus_cfg.pub_endpoint
            assert str(bus_cfg.pub_port) in res.error.message
        finally:
            holder.close()

    def test_pull_port_in_use_returns_bus_port_unavailable(self, bus_cfg):
        holder = open_pull_transport(bus_cfg).unwrap()
        try:
            res = open_puller(bus_cfg)
            assert res.is_err
            assert res.error.code == ERR_BUS_PORT_UNAVAILABLE
            assert res.error.port == bus_cfg.pull_port
        finally:
            holder.close()

    def test_port_unavailable_is_logged_with_error_code(self, bus_cfg, tmp_log_dir):
        from pathlib import Path

        from sim.core.logging_setup import get_logger

        logger = get_logger("sim", str(tmp_log_dir))
        holder = open_pub_transport(bus_cfg).unwrap()
        try:
            assert open_publisher(bus_cfg, logger=logger).is_err
            written = Path(logger.path_for()).read_text(encoding="utf-8")
            assert ERR_BUS_PORT_UNAVAILABLE in written
        finally:
            holder.close()

    def test_port_is_reusable_after_close(self, bus_cfg):
        first = open_publisher(bus_cfg).unwrap()
        first.close()
        second = open_publisher(bus_cfg)
        assert second.is_ok
        second.value.close()
