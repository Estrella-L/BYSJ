using System.Collections.Generic;
using CerebroVR.Core.Bus;
using MessagePack;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Bus
{
    /// <summary>
    /// C# 侧消息 schema 与解码的示例测试（Req 6.3、6.6、16.1）。
    /// 跨语言黄金样例比对属于任务 2.3，这里只覆盖本端往返、topic 常量表与解码失败路径。
    /// </summary>
    [TestFixture]
    public sealed class MessageSchemaTests
    {
        [Test]
        public void Envelope_RoundTrips_InstrumentStateFrame_WithFloat32Nodes()
        {
            var frame = new InstrumentStateFrame
            {
                TSim = 1.25,
                Instruments =
                {
                    new InstrumentState
                    {
                        InstrumentId = "gw_1",
                        InstrumentType = "guidewire",
                        NodesMm = new[] { 0f, 1.5f, -2.25f, 3f, 4f, 5f },
                        TipIndex = 1,
                        InsertionMm = 12.5
                    }
                }
            };

            var bytes = MessageCodec.Encode(BusTopics.StateInstruments, 7, 1_234_567_890L, frame);
            var decoded = MessageCodec.Decode<InstrumentStateFrame>(bytes);

            Assert.That(decoded.IsOk, Is.True, decoded.ToString());
            var envelope = decoded.Value;
            Assert.That(envelope.V, Is.EqualTo(MessageSchema.Version));
            Assert.That(envelope.Type, Is.EqualTo(BusTopics.StateInstruments));
            Assert.That(envelope.Seq, Is.EqualTo(7));
            Assert.That(envelope.TWallNs, Is.EqualTo(1_234_567_890L));
            Assert.That(envelope.Payload.TSim, Is.EqualTo(1.25));
            Assert.That(envelope.Payload.Instruments, Has.Count.EqualTo(1));

            var state = envelope.Payload.Instruments[0];
            Assert.That(state.InstrumentId, Is.EqualTo("gw_1"));
            Assert.That(state.InstrumentType, Is.EqualTo("guidewire"));
            Assert.That(state.NodesMm, Is.EqualTo(frame.Instruments[0].NodesMm));
            Assert.That(state.NodeCount, Is.EqualTo(2));
            Assert.That(state.TipIndex, Is.EqualTo(1));
            Assert.That(state.InsertionMm, Is.EqualTo(12.5));
        }

        [Test]
        public void Envelope_RoundTrips_WallContactBatch()
        {
            var batch = new WallContactBatch
            {
                Contacts =
                {
                    new WallContactEvent
                    {
                        TSim = 0.5,
                        InstrumentId = "gw_1",
                        NodeIndex = 12,
                        PositionMm = new[] { 1f, 2f, 3f },
                        Normal = new[] { 0f, 0f, 1f },
                        ForceN = 0.35
                    }
                }
            };

            var bytes = MessageCodec.Encode(BusTopics.StateContacts, 1, 1, batch);
            var decoded = MessageCodec.Decode<WallContactBatch>(bytes);

            Assert.That(decoded.IsOk, Is.True, decoded.ToString());
            var ev = decoded.Value.Payload.Contacts[0];
            Assert.That(ev.NodeIndex, Is.EqualTo(12));
            Assert.That(ev.PositionMm, Is.EqualTo(new[] { 1f, 2f, 3f }));
            Assert.That(ev.Normal, Is.EqualTo(new[] { 0f, 0f, 1f }));
            Assert.That(ev.ForceN, Is.EqualTo(0.35));
        }

        [Test]
        public void Float32Arrays_AreCarriedAsMessagePackBin()
        {
            var bytes = MessageCodec.Encode(BusTopics.StateContacts, 1, 1, new WallContactBatch
            {
                Contacts =
                {
                    new WallContactEvent
                    {
                        InstrumentId = "gw_1",
                        PositionMm = new[] { 1.5f, 2.25f, -3.125f },
                        Normal = new[] { 0f, 0f, 1f }
                    }
                }
            });

            // bin8（0xC4）+ 长度 12：与 Python 侧 pack_f32_array 的线上表示一致（Req 6.3）。
            var json = MessagePackSerializer.ConvertToJson(bytes, MessageCodec.Options);
            Assert.That(json, Does.Contain("\"contacts\""));
            Assert.That(System.Array.IndexOf(bytes, (byte)0xC4), Is.GreaterThan(0),
                "坐标必须以 MessagePack bin 承载");
        }

        [Test]
        public void DecodeAny_DispatchesByType()
        {
            var bytes = MessageCodec.Encode(BusTopics.CommandInsertion, 3, 42, new InsertionEvent
            {
                DeviceId = "cath_1",
                SourceId = "keyboard_mouse",
                Dz = 1.0,
                Dtheta = -2.5,
                Timestamp = 9.75
            });

            var decoded = MessageCodec.DecodeAny(bytes);

            Assert.That(decoded.IsOk, Is.True, decoded.ToString());
            Assert.That(decoded.Value.Type, Is.EqualTo(BusTopics.CommandInsertion));
            Assert.That(decoded.Value.Seq, Is.EqualTo(3));
            Assert.That(decoded.Value.TryGetPayload<InsertionEvent>(out var payload), Is.True);
            Assert.That(payload.DeviceId, Is.EqualTo("cath_1"));
            Assert.That(payload.Dz, Is.EqualTo(1.0));
            Assert.That(payload.Dtheta, Is.EqualTo(-2.5));
        }

        [Test]
        public void DeploymentEvent_RoundTrips_ArbitraryParameters()
        {
            var bytes = MessageCodec.Encode(BusTopics.StateDeployment, 5, 10, new DeploymentEvent
            {
                InstrumentId = "coil_1",
                DeploymentKind = "release",
                TriggerTime = 3.5,
                Parameters = new Dictionary<string, object?>
                {
                    { "length_mm", 20.0 },
                    { "label", "distal" }
                }
            });

            var decoded = MessageCodec.Decode<DeploymentEvent>(bytes);

            Assert.That(decoded.IsOk, Is.True, decoded.ToString());
            var payload = decoded.Value.Payload;
            Assert.That(payload.DeploymentKind, Is.EqualTo("release"));
            Assert.That(payload.Parameters["length_mm"], Is.EqualTo(20.0));
            Assert.That(payload.Parameters["label"], Is.EqualTo("distal"));
        }

        [Test]
        public void SessionSummary_RoundTrips_NullablePathLengthRatio()
        {
            var bytes = MessageCodec.Encode(BusTopics.SessionSummary, 1, 1, new SessionSummaryMessage
            {
                SessionId = "s-1",
                TaskId = "MCA_M1_cannulation",
                TraineeAlias = null,
                StartedAt = "2024-01-01T00:00:00+08:00",
                EndedAt = "2024-01-01T00:05:00+08:00",
                TerminationReason = "success",
                RuntimeMode = "desktop",
                InputSource = "keyboard_mouse",
                Success = true,
                Metrics = new MetricsSnapshot { PathLengthRatio = null, WallContactEvents = 4 }
            });

            var decoded = MessageCodec.Decode<SessionSummaryMessage>(bytes);

            Assert.That(decoded.IsOk, Is.True, decoded.ToString());
            Assert.That(decoded.Value.Payload.Metrics.PathLengthRatio, Is.Null);
            Assert.That(decoded.Value.Payload.Metrics.WallContactEvents, Is.EqualTo(4));
            Assert.That(decoded.Value.Payload.TraineeAlias, Is.Null);
        }

        [Test]
        public void Decode_RejectsOutOfRangeEnum_WithFieldName()
        {
            var bytes = MessageCodec.Encode(BusTopics.CommandInsertion, 1, 1, new InsertionEvent
            {
                DeviceId = "gw_1",
                SourceId = "brain_interface",
                Dz = 0.5
            });

            var decoded = MessageCodec.Decode<InsertionEvent>(bytes);

            Assert.That(decoded.IsErr, Is.True);
            Assert.That(decoded.Error.Code, Is.EqualTo(DecodeErrorCodes.MessageFieldInvalid));
            Assert.That(decoded.Error.Field, Is.EqualTo("payload.source_id"));
        }

        [Test]
        public void Decode_RejectsInvalidInstrumentTypeAndTipIndex()
        {
            var badType = MessageCodec.Encode(BusTopics.StateInstruments, 1, 1, new InstrumentStateFrame
            {
                Instruments = { new InstrumentState { InstrumentId = "x", InstrumentType = "laser" } }
            });
            var badTip = MessageCodec.Encode(BusTopics.StateInstruments, 1, 1, new InstrumentStateFrame
            {
                Instruments =
                {
                    new InstrumentState
                    {
                        InstrumentId = "x",
                        InstrumentType = "catheter",
                        NodesMm = new[] { 0f, 0f, 0f },
                        TipIndex = 5
                    }
                }
            });

            var typeResult = MessageCodec.Decode<InstrumentStateFrame>(badType);
            var tipResult = MessageCodec.Decode<InstrumentStateFrame>(badTip);

            Assert.That(typeResult.IsErr, Is.True);
            Assert.That(typeResult.Error.Field, Is.EqualTo("payload.instruments[0].instrument_type"));
            Assert.That(tipResult.IsErr, Is.True);
            Assert.That(tipResult.Error.Field, Is.EqualTo("payload.instruments[0].tip_index"));
        }

        [Test]
        public void Decode_RejectsUnknownType()
        {
            var bytes = MessageCodec.Encode("state.telepathy", 1, 1, new ContrastCommand { VolumeMl = 5.0 });

            var any = MessageCodec.DecodeAny(bytes);
            var typed = MessageCodec.Decode<ContrastCommand>(bytes);

            Assert.That(any.IsErr, Is.True);
            Assert.That(any.Error.Code, Is.EqualTo(DecodeErrorCodes.MessageTypeUnknown));
            Assert.That(typed.IsErr, Is.True);
            Assert.That(typed.Error.Code, Is.EqualTo(DecodeErrorCodes.MessageTypeUnknown));
        }

        [Test]
        public void Decode_RejectsUnsupportedSchemaVersion()
        {
            var bytes = MessageCodec.EncodeEnvelope(new Envelope<ContrastCommand>
            {
                V = MessageSchema.Version + 1,
                Type = BusTopics.CommandContrast,
                Seq = 1,
                TWallNs = 1,
                Payload = new ContrastCommand { VolumeMl = 5.0 }
            });

            var decoded = MessageCodec.Decode<ContrastCommand>(bytes);

            Assert.That(decoded.IsErr, Is.True);
            Assert.That(decoded.Error.Code, Is.EqualTo(DecodeErrorCodes.MessageVersionUnsupported));
            Assert.That(decoded.Error.Field, Is.EqualTo("v"));
        }

        [Test]
        public void Decode_RejectsPayloadTypeMismatch()
        {
            var bytes = MessageCodec.Encode(BusTopics.CommandContrast, 1, 1, new ContrastCommand { VolumeMl = 5.0 });

            var decoded = MessageCodec.Decode<FluoroscopyCommand>(bytes);

            Assert.That(decoded.IsErr, Is.True);
            Assert.That(decoded.Error.Code, Is.EqualTo(DecodeErrorCodes.MessageTypeMismatch));
        }

        [Test]
        public void Decode_ReturnsErrorInsteadOfThrowing_OnGarbageBytes()
        {
            var garbage = new byte[] { 0xC1, 0x2A, 0x7F, 0x00 };

            var header = MessageCodec.DecodeHeader(garbage);
            var typed = MessageCodec.Decode<InsertionEvent>(garbage);
            var any = MessageCodec.DecodeAny(garbage);

            Assert.That(header.IsErr, Is.True);
            Assert.That(header.Error.Code, Is.EqualTo(DecodeErrorCodes.MessageDecodeFailed));
            Assert.That(typed.IsErr, Is.True);
            Assert.That(typed.Error.Code, Is.EqualTo(DecodeErrorCodes.MessageDecodeFailed));
            Assert.That(any.IsErr, Is.True);
            Assert.That(any.Error.Code, Is.EqualTo(DecodeErrorCodes.MessageDecodeFailed));
        }

        [Test]
        public void DecodeHeader_SkipsPayload_AndExposesLatencyFields()
        {
            var bytes = MessageCodec.Encode(BusTopics.DiagSimulation, 99, 555, new SimulationDiagnostics
            {
                PhysicsHz = 60.0,
                TickMsMedian = 12.5,
                TickMsMax = 20.0,
                DegradeLevel = 2,
                SkippedTicks = 1,
                ActiveContacts = 8
            });

            var header = MessageCodec.DecodeHeader(bytes);

            Assert.That(header.IsOk, Is.True, header.ToString());
            Assert.That(header.Value.Type, Is.EqualTo(BusTopics.DiagSimulation));
            Assert.That(header.Value.Seq, Is.EqualTo(99));
            Assert.That(header.Value.TWallNs, Is.EqualTo(555));
        }

        [Test]
        public void BusTopics_PublishTopicsCarrySubscribePrefixes()
        {
            foreach (var topic in BusTopics.PublishTopics)
            {
                Assert.That(BusTopics.PrefixOf(topic), Is.Not.Null, topic);
                Assert.That(BusTopics.IsPublishTopic(topic), Is.True, topic);
                Assert.That(MessageCodec.PayloadTypeFor(topic), Is.Not.Null, topic);
            }

            foreach (var topic in BusTopics.CommandTopics)
            {
                Assert.That(BusTopics.IsCommandTopic(topic), Is.True, topic);
                Assert.That(MessageCodec.PayloadTypeFor(topic), Is.Not.Null, topic);
            }

            Assert.That(BusTopics.SubscribePrefixes,
                Is.EquivalentTo(new[] { "state.", "diag.", "session." }));
            Assert.That(BusTopics.MatchesPrefix(BusTopics.SessionSummary, BusTopics.SessionPrefix), Is.True);
            Assert.That(BusTopics.MatchesPrefix(BusTopics.StateContacts, BusTopics.DiagPrefix), Is.False);
            Assert.That(BusTopics.IsKnownTopic("state.unknown"), Is.False);
        }

        [Test]
        public void Envelope_SerializesAsStringKeyedMap()
        {
            var bytes = MessageCodec.Encode(BusTopics.CommandRecovery, 2, 3,
                new RecoveryCommand { Action = "restore_snapshot" });

            var json = MessagePackSerializer.ConvertToJson(bytes, MessageCodec.Options);

            Assert.That(json, Does.Contain("\"v\":1"));
            Assert.That(json, Does.Contain("\"type\":\"recovery\""));
            Assert.That(json, Does.Contain("\"seq\":2"));
            Assert.That(json, Does.Contain("\"t_wall_ns\":3"));
            Assert.That(json, Does.Contain("\"payload\""));
            Assert.That(json, Does.Contain("\"action\":\"restore_snapshot\""));
        }
    }
}
