"""消息 schema 与 Envelope 编解码（任务 1.2，Req 6.1–6.3、20.6）。

完整的往返与路由属性由任务 2.2 的 Property 4 覆盖，这里只钉住几个具体样例与
枚举越界的拒绝路径。
"""

from __future__ import annotations

import msgpack
import pytest

from sim.bus import envelope, schema


def _frame() -> schema.InstrumentStateFrame:
    return schema.InstrumentStateFrame(
        t_sim=0.25,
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


class TestRoundTrip:
    def test_instrument_frame_roundtrip_is_field_wise_equal(self):
        frame = _frame()
        raw = envelope.encode(schema.MessageType.STATE_INSTRUMENTS, 7, frame, t_wall_ns=42).unwrap()
        got = envelope.decode(raw).unwrap()
        assert (got.v, got.type, got.seq, got.t_wall_ns) == (
            schema.SCHEMA_VERSION,
            schema.MessageType.STATE_INSTRUMENTS,
            7,
            42,
        )
        assert got.payload == frame

    def test_coordinates_are_carried_as_float32_flat_array(self):
        frame = _frame()
        raw = envelope.encode(schema.MessageType.STATE_INSTRUMENTS, 0, frame, t_wall_ns=0).unwrap()
        body = msgpack.unpackb(raw, raw=False)
        nodes = body["payload"]["instruments"][0]["nodes_mm"]
        assert isinstance(nodes, bytes)
        assert len(nodes) == 6 * 4  # 每个分量 4 字节

    def test_float64_input_is_quantized_at_construction_so_roundtrip_is_exact(self):
        state = schema.InstrumentState(
            instrument_id="cath_1",
            instrument_type="catheter",
            nodes_mm=(0.1, 0.2, 0.3),
            tip_index=0,
            insertion_mm=1.0,
        )
        assert state.nodes_mm != (0.1, 0.2, 0.3)  # 已量化到 float32
        assert state.nodes_mm == schema.unpack_f32_array(schema.pack_f32_array(state.nodes_mm))

    def test_command_and_contact_messages_roundtrip(self):
        cases = [
            (
                schema.MessageType.INSERTION,
                schema.InsertionEvent("gw_1", "keyboard_mouse", 1.0, -0.5, 3.25),
            ),
            (
                schema.MessageType.DEPLOYMENT,
                schema.DeploymentEvent("cath_1", "release", 2.0, {"length_mm": 8.0}),
            ),
            (schema.MessageType.FLUOROSCOPY, schema.FluoroscopyCommand("on")),
            (schema.MessageType.CONTRAST, schema.ContrastCommand(5.0)),
            (schema.MessageType.SESSION, schema.SessionCommand("start", task_id="t1")),
            (schema.MessageType.RECOVERY, schema.RecoveryCommand("restore_snapshot")),
            (
                schema.MessageType.STATE_CONTACTS,
                schema.WallContactBatch(
                    (
                        schema.WallContactEvent(
                            t_sim=0.5,
                            instrument_id="gw_1",
                            node_index=3,
                            position_mm=(1.0, 2.0, 3.0),
                            normal=(0.0, 1.0, 0.0),
                            force_n=0.25,
                        ),
                    )
                ),
            ),
            (
                schema.MessageType.DIAG_ALERT,
                schema.DiagnosticAlert("solver_overload", "warning", "接触约束过多", {"n": 40}),
            ),
            (
                schema.MessageType.DIAG_SIMULATION,
                schema.SimulationDiagnostics(1.0, 60.0, 15.0, 22.0, 4, 0, 0),
            ),
            (
                schema.MessageType.SESSION_STATE,
                schema.SessionStateSnapshot(
                    session_id="s1",
                    task_id="t1",
                    state="running",
                    elapsed_s=12.0,
                    metrics=schema.MetricsSnapshot(
                        procedure_time_s=12.0, wall_contact_events=2, path_length_ratio=1.5
                    ),
                ),
            ),
            (
                schema.MessageType.SESSION_SUMMARY,
                schema.SessionSummary(
                    session_id="s1",
                    task_id="t1",
                    started_at="2024-01-01T09:00:00+08:00",
                    ended_at="2024-01-01T09:05:00+08:00",
                    termination_reason="success",
                    runtime_mode="desktop",
                    input_source="keyboard_mouse",
                    success=True,
                    trainee_alias=None,
                    metrics=schema.MetricsSnapshot(
                        procedure_time_s=12.0, path_length_ratio=None
                    ),
                ),
            ),
        ]
        for msg_type, payload in cases:
            raw = envelope.encode(msg_type, 1, payload, t_wall_ns=1).unwrap()
            assert envelope.decode(raw).unwrap().payload == payload


class TestEnumRejection:
    @pytest.mark.parametrize(
        "payload",
        [
            schema.DeploymentEvent("cath_1", "explode", 1.0, {}),
            schema.InsertionEvent("gw_1", "eye_tracker", 1.0, 0.0, 0.0),
        ],
    )
    def test_out_of_range_enum_is_rejected_at_validation(self, payload):
        res = payload.validate()
        assert res.is_err
        assert res.error.code == schema.ERR_SCHEMA_INVALID

    def test_encode_refuses_out_of_range_instrument_type(self):
        frame = schema.InstrumentStateFrame(
            t_sim=0.0,
            instruments=(
                schema.InstrumentState("x_1", "scalpel", (0.0, 0.0, 0.0), 0, 0.0),
            ),
        )
        res = envelope.encode(schema.MessageType.STATE_INSTRUMENTS, 0, frame)
        assert res.is_err
        assert "instrument_type" in res.error.field

    def test_decode_rejects_out_of_range_enum_from_the_wire(self):
        body = {
            "v": schema.SCHEMA_VERSION,
            "type": schema.MessageType.DEPLOYMENT,
            "seq": 0,
            "t_wall_ns": 0,
            "payload": {
                "instrument_id": "cath_1",
                "deployment_kind": "vaporize",
                "trigger_time": 0.0,
                "parameters": {},
            },
        }
        res = envelope.decode(envelope.encode_dict(body).unwrap())
        assert res.is_err
        assert res.error.field == "deployment_kind"


class TestEnvelopeErrors:
    def test_unknown_type_is_rejected(self):
        res = envelope.encode("state.unknown", 0, schema.FluoroscopyCommand("on"))
        assert res.is_err and res.error.code == schema.ERR_TYPE_UNKNOWN

    def test_payload_class_must_match_type(self):
        res = envelope.encode(schema.MessageType.INSERTION, 0, schema.FluoroscopyCommand("on"))
        assert res.is_err and res.error.field == "payload"

    def test_corrupt_bytes_and_version_mismatch(self):
        assert envelope.decode(b"\xc1not-msgpack").error.code == schema.ERR_DECODE_FAILED
        body = {
            "v": schema.SCHEMA_VERSION + 1,
            "type": schema.MessageType.RECOVERY,
            "seq": 0,
            "t_wall_ns": 0,
            "payload": {"action": "restore_snapshot"},
        }
        res = envelope.decode(envelope.encode_dict(body).unwrap())
        assert res.is_err and res.error.code == schema.ERR_VERSION_UNSUPPORTED

    def test_missing_envelope_field_names_the_field(self):
        body = {
            "v": schema.SCHEMA_VERSION,
            "type": schema.MessageType.RECOVERY,
            "t_wall_ns": 0,
            "payload": {"action": "restore_snapshot"},
        }
        res = envelope.decode(envelope.encode_dict(body).unwrap())
        assert res.is_err and res.error.field == "seq"

    def test_negative_seq_is_rejected(self):
        res = envelope.encode(
            schema.MessageType.RECOVERY, -1, schema.RecoveryCommand("restore_snapshot")
        )
        assert res.is_err and res.error.field == "seq"

    def test_topic_tables_cover_the_design_routing_table(self):
        assert set(schema.PUB_TYPES + schema.COMMAND_TYPES) == set(schema.PAYLOAD_BY_TYPE)
        for msg_type in schema.PUB_TYPES:
            assert msg_type.startswith(schema.TOPIC_PREFIXES)
