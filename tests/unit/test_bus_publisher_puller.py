"""PUB 发布器、PULL 收取器与进程内替身（任务 2.1，Req 6.1、6.2、6.4、6.6）。

这里只钉住不需要真实套接字的语义：配置解析、每通道 `seq` 单调递增、topic 前缀过滤、
按 `device_id` 聚合、非法消息不打断本 tick。真实端口绑定与跨套接字收发见
`tests/integration/test_bus_sockets.py`，完整往返属性见任务 2.2 的 Property 4。
"""

from __future__ import annotations

import pytest

from sim.bus import schema, transport
from sim.bus.transport import BusConfig
from sim.core.config import ERR_CONFIG_INVALID, load_config
from tests.fakes.in_memory_bus import InMemoryBus


def _frame(t_sim: float = 0.0) -> schema.InstrumentStateFrame:
    return schema.InstrumentStateFrame(
        t_sim=t_sim,
        instruments=(
            schema.InstrumentState(
                instrument_id="gw_1",
                instrument_type="guidewire",
                nodes_mm=(0.0, 0.0, 0.0, 1.0, 2.0, 3.0),
                tip_index=1,
                insertion_mm=10.0,
            ),
        ),
    )


def _alert() -> schema.DiagnosticAlert:
    return schema.DiagnosticAlert(
        code="simulation_degraded",
        severity="warning",
        message="仿真已降级",
    )


class TestBusConfig:
    def test_reads_host_and_ports_from_repo_config(self, repo_root):
        cfg = load_config(str(repo_root / "config" / "simulator.yaml")).unwrap()
        bus = BusConfig.from_config(cfg).unwrap()
        assert (bus.host, bus.pub_port, bus.pull_port) == ("127.0.0.1", 5555, 5556)
        assert bus.pub_endpoint == "tcp://127.0.0.1:5555"
        assert bus.pull_endpoint == "tcp://127.0.0.1:5556"

    def test_missing_bus_section_falls_back_to_loopback_defaults(self):
        bus = BusConfig.from_config({}).unwrap()
        assert bus.pub_endpoint == "tcp://127.0.0.1:{0}".format(transport.DEFAULT_PUB_PORT)
        assert bus.pull_endpoint == "tcp://127.0.0.1:{0}".format(transport.DEFAULT_PULL_PORT)

    def test_localhost_is_normalized_to_loopback_address(self):
        bus = BusConfig.from_config({"bus": {"host": "localhost"}}).unwrap()
        assert bus.host == "127.0.0.1"

    @pytest.mark.parametrize(
        "section,field",
        [
            ({"host": "192.168.1.10"}, "bus.host"),
            ({"pub_port": "5555"}, "bus.pub_port"),
            ({"pub_port": 70000}, "bus.pub_port"),
            ({"pub_port": 5555, "pull_port": 5555}, "bus.pull_port"),
        ],
    )
    def test_rejects_non_loopback_host_and_illegal_ports(self, section, field):
        res = BusConfig.from_config({"bus": section})
        assert res.is_err
        assert res.error.code == ERR_CONFIG_INVALID
        assert res.error.field == field


class TestPublisherSequencing:
    def test_seq_is_monotonic_and_independent_per_channel(self):
        bus = InMemoryBus()
        pub = bus.publisher()
        sub = bus.subscribe()

        for i in range(3):
            assert pub.publish_instruments(_frame(t_sim=float(i))).unwrap().seq == i
        for i in range(2):
            assert pub.publish_contacts(schema.WallContactBatch(contacts=())).unwrap().seq == i
        assert pub.publish_alert(_alert()).unwrap().seq == 0

        by_channel = {}
        for env in sub.poll():
            by_channel.setdefault(env.type, []).append(env.seq)
        assert by_channel == {
            schema.MessageType.STATE_INSTRUMENTS: [0, 1, 2],
            schema.MessageType.STATE_CONTACTS: [0, 1],
            schema.MessageType.DIAG_ALERT: [0],
        }

    def test_wall_clock_is_non_decreasing_across_messages(self):
        bus = InMemoryBus()
        pub = bus.publisher()
        stamps = [pub.publish_instruments(_frame(float(i))).unwrap().t_wall_ns for i in range(4)]
        assert stamps == sorted(stamps)

    def test_rejected_payload_does_not_consume_seq(self):
        bus = InMemoryBus()
        pub = bus.publisher()
        sub = bus.subscribe()

        bad = schema.InstrumentStateFrame(t_sim=0.0, instruments=())
        res = pub.publish_instruments(bad)
        assert res.is_err
        assert res.error.code == schema.ERR_SCHEMA_INVALID
        assert pub.next_seq(schema.MessageType.STATE_INSTRUMENTS) == 0

        assert pub.publish_instruments(_frame()).unwrap().seq == 0
        assert [env.seq for env in sub.poll()] == [0]
        assert (pub.sent_count, pub.rejected_count) == (1, 1)

    def test_command_type_is_not_publishable_on_pub_channel(self):
        pub = InMemoryBus().publisher()
        res = pub.publish(
            schema.MessageType.INSERTION,
            schema.InsertionEvent("gw_1", "keyboard_mouse", 1.0, 0.0, 0.0),
        )
        assert res.is_err
        assert res.error.code == schema.ERR_TYPE_UNKNOWN

    def test_rejection_is_logged_with_error_code(self, tmp_log_dir):
        from pathlib import Path

        from sim.core.logging_setup import get_logger

        logger = get_logger("sim", str(tmp_log_dir))
        pub = InMemoryBus().publisher(logger=logger)
        pub.publish_instruments(schema.InstrumentStateFrame(t_sim=0.0, instruments=()))
        written = Path(logger.path_for()).read_text(encoding="utf-8")
        assert schema.ERR_SCHEMA_INVALID in written


class TestTopicFiltering:
    def test_subscriber_only_receives_its_prefix(self):
        bus = InMemoryBus()
        pub = bus.publisher()
        state_sub = bus.subscribe("state.")
        diag_sub = bus.subscribe("diag.")
        all_sub = bus.subscribe()

        pub.publish_instruments(_frame())
        pub.publish_alert(_alert())
        pub.publish_session_summary(
            schema.SessionSummary(
                session_id="s1",
                task_id="MCA_M1_cannulation",
                started_at="2024-01-01T09:00:00+08:00",
                ended_at="2024-01-01T09:05:00+08:00",
                termination_reason="user_end",
                runtime_mode="desktop",
                input_source="keyboard_mouse",
                success=False,
                metrics=schema.MetricsSnapshot(procedure_time_s=1.0),
            )
        )

        assert state_sub.topics() == [schema.MessageType.STATE_INSTRUMENTS]
        assert diag_sub.topics() == [schema.MessageType.DIAG_ALERT]
        assert all_sub.topics() == [
            schema.MessageType.STATE_INSTRUMENTS,
            schema.MessageType.DIAG_ALERT,
            schema.MessageType.SESSION_SUMMARY,
        ]
        assert all(t.startswith(schema.TOPIC_PREFIXES) for t in all_sub.topics())

    def test_late_subscriber_misses_earlier_messages(self):
        bus = InMemoryBus()
        pub = bus.publisher()
        pub.publish_instruments(_frame())
        late = bus.subscribe()
        pub.publish_instruments(_frame(1.0))
        assert [env.seq for env in late.poll()] == [1]


class TestPullerAggregation:
    def test_drain_on_empty_queue_returns_empty_batch_without_blocking(self):
        batch = InMemoryBus().puller().drain()
        assert batch.is_empty
        assert batch.aggregate_insertions() == {}

    def test_insertions_are_aggregated_per_device_id(self):
        bus = InMemoryBus()
        client = bus.client()
        events = [
            ("gw_1", 1.0, 5.0, 0.1),
            ("cath_1", 2.0, 0.0, 0.2),
            ("gw_1", -0.25, -1.0, 0.3),
            ("gw_1", 0.5, 0.0, 0.4),
        ]
        for device_id, dz, dtheta, ts in events:
            client.send_insertion(
                schema.InsertionEvent(device_id, "keyboard_mouse", dz, dtheta, ts)
            ).unwrap()

        batch = bus.puller().drain()
        assert len(batch.insertions) == 4
        agg = batch.aggregate_insertions()
        assert list(agg.keys()) == ["gw_1", "cath_1"]  # 按首次出现顺序
        assert agg["gw_1"].dz == pytest.approx(1.25)
        assert agg["gw_1"].dtheta == pytest.approx(4.0)
        assert agg["gw_1"].count == 3
        assert agg["gw_1"].latest_timestamp == pytest.approx(0.4)
        assert agg["cath_1"].dz == pytest.approx(2.0)
        assert agg["cath_1"].source_ids == ("keyboard_mouse",)

    def test_all_command_channels_are_bucketed_in_one_drain(self):
        bus = InMemoryBus()
        client = bus.client()
        client.send_insertion(schema.InsertionEvent("gw_1", "replay", 1.0, 0.0, 0.0)).unwrap()
        client.send_deployment(schema.DeploymentEvent("cath_1", "release", 1.0)).unwrap()
        client.send_fluoroscopy(schema.FluoroscopyCommand("on")).unwrap()
        client.send_contrast(schema.ContrastCommand(5.0)).unwrap()
        client.send_session(schema.SessionCommand("start", task_id="t1")).unwrap()
        client.send_recovery(schema.RecoveryCommand("restore_snapshot")).unwrap()

        batch = bus.puller().drain()
        assert batch.accepted_count == 6
        assert batch.rejected == ()
        assert (
            len(batch.insertions),
            len(batch.deployments),
            len(batch.fluoroscopy),
            len(batch.contrast),
            len(batch.session),
            len(batch.recovery),
        ) == (1, 1, 1, 1, 1, 1)
        assert bus.pending_commands == 0

    def test_undecodable_and_misrouted_messages_do_not_drop_valid_ones(self):
        bus = InMemoryBus()
        client = bus.client()
        client.send_raw(b"\xc1not-msgpack")
        client.send_insertion(schema.InsertionEvent("gw_1", "keyboard_mouse", 1.0, 0.0, 0.0))
        # 状态消息走错通道：PULL 侧不认识它
        from sim.bus import envelope

        client.send_raw(
            envelope.encode(schema.MessageType.STATE_INSTRUMENTS, 0, _frame()).unwrap()
        )

        puller = bus.puller()
        batch = puller.drain()
        assert len(batch.insertions) == 1
        codes = sorted(err.code for err in batch.rejected)
        assert codes == [schema.ERR_DECODE_FAILED, schema.ERR_TYPE_UNKNOWN]
        assert puller.rejected_count == 2

    def test_pub_channel_types_are_refused_by_command_client(self):
        res = InMemoryBus().client().send(schema.MessageType.STATE_INSTRUMENTS, _frame())
        assert res.is_err
        assert res.error.code == schema.ERR_TYPE_UNKNOWN

    def test_drain_is_bounded_and_leaves_remainder_for_next_tick(self):
        bus = InMemoryBus()
        client = bus.client()
        for i in range(5):
            client.send_insertion(
                schema.InsertionEvent("gw_1", "keyboard_mouse", 1.0, 0.0, float(i))
            ).unwrap()

        puller = bus.puller(max_messages=2)
        first = puller.drain()
        assert len(first.insertions) == 2
        assert puller.truncated_drains == 1
        assert bus.pending_commands == 3
        assert len(puller.drain().insertions) == 2
        assert len(puller.drain().insertions) == 1
