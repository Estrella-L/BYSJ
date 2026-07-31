using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using CerebroVR.Core.Bus;

namespace CerebroVR.Core.Tests.Bus
{
    /// <summary>
    /// 跨语言黄金样例的 C# 侧定义（任务 2.3，Req 6.1、6.3）。
    ///
    /// 这里的取值与 Python 侧 <c>sim/bus/golden.py</c> 的 <c>SAMPLES</c> 一一对应：同一组逻辑取值
    /// 由两侧各自编码落盘，再由对侧解码并逐字段比对，任一侧的字段名、字段类型、枚举取值或坐标
    /// 线上表示（float32 bin ↔ 数组）发生漂移都会让跨向解码失败。
    ///
    /// 样例字节是签入仓库的固定资产，测试期不调用另一门语言的运行时；刷新方式见
    /// <see cref="GoldenSampleTests.RegenerateCsharpGoldenSamples"/>。
    /// </summary>
    public static class GoldenSamples
    {
        public const string ManifestName = "manifest.json";

        /// <summary>坐标只用 float32 可精确表示的取值，使两侧的量化结果逐位一致。</summary>
        public sealed class GoldenSample
        {
            public GoldenSample(string name, string type, long seq, long tWallNs,
                                object payload, Func<byte[]> encode)
            {
                Name = name;
                Type = type;
                Seq = seq;
                TWallNs = tWallNs;
                Payload = payload;
                Encode = encode;
            }

            public string Name { get; }

            public string Type { get; }

            public long Seq { get; }

            public long TWallNs { get; }

            /// <summary>本端期望解出的载荷（也是本端写盘时编码的载荷）。</summary>
            public object Payload { get; }

            public Func<byte[]> Encode { get; }

            public string FileName => Name + ".msgpack";

            public override string ToString() => Name;
        }

        private static GoldenSample Make<TPayload>(string name, string type, long seq, long tWallNs,
                                                   TPayload payload)
            where TPayload : class =>
            new GoldenSample(name, type, seq, tWallNs, payload,
                () => MessageCodec.Encode(type, seq, tWallNs, payload));

        private static MetricsSnapshot Metrics(double? pathLengthRatio) => new MetricsSnapshot
        {
            ProcedureTimeS = 42.5,
            FluoroscopyTimeS = 12.25,
            ContrastVolumeMl = 15.0,
            WallContactEvents = 4,
            CumulativeForceNs = 1.75,
            PathLengthRatio = pathLengthRatio,
            CannulationAttempts = 2
        };

        private static readonly GoldenSample[] SampleList =
        {
            Make("state_instruments", BusTopics.StateInstruments, 7, 1_700_000_000_000_000_000L,
                new InstrumentStateFrame
                {
                    TSim = 0.25,
                    Instruments =
                    {
                        new InstrumentState
                        {
                            InstrumentId = "gw_1",
                            InstrumentType = "guidewire",
                            NodesMm = new[] { 0f, 0f, 0f, 1.5f, -2.25f, 3.125f },
                            TipIndex = 1,
                            InsertionMm = 12.5
                        },
                        new InstrumentState
                        {
                            InstrumentId = "cath_1",
                            InstrumentType = "catheter",
                            NodesMm = new[] { -0.75f, 4.5f, 0f },
                            TipIndex = 0,
                            InsertionMm = 5.0
                        }
                    }
                }),
            Make("state_contacts", BusTopics.StateContacts, 3, 1_700_000_000_000_000_001L,
                new WallContactBatch
                {
                    Contacts =
                    {
                        new WallContactEvent
                        {
                            TSim = 0.5,
                            InstrumentId = "gw_1",
                            NodeIndex = 12,
                            PositionMm = new[] { 1.5f, 2.25f, -3.125f },
                            Normal = new[] { 0f, 0f, 1f },
                            ForceN = 0.375
                        }
                    }
                }),
            Make("state_contacts_empty", BusTopics.StateContacts, 4, 1_700_000_000_000_000_002L,
                new WallContactBatch()),
            Make("state_deployment", BusTopics.StateDeployment, 1, 1_700_000_000_000_000_003L,
                new DeploymentEvent
                {
                    InstrumentId = "coil_1",
                    DeploymentKind = "release",
                    TriggerTime = 3.5,
                    Parameters = new Dictionary<string, object?>
                    {
                        { "length_mm", 20.0 },
                        { "label", "distal" }
                    }
                }),
            Make("diag_simulation", BusTopics.DiagSimulation, 99, 1_700_000_000_000_000_004L,
                new SimulationDiagnostics
                {
                    TSim = 1.0,
                    PhysicsHz = 60.0,
                    TickMsMedian = 15.0,
                    TickMsMax = 22.5,
                    ActiveContacts = 4,
                    SkippedTicks = 1,
                    DegradeLevel = 2
                }),
            Make("diag_alert", BusTopics.DiagAlert, 2, 1_700_000_000_000_000_005L,
                new DiagnosticAlert
                {
                    Code = "solver_overload",
                    Severity = "warning",
                    Message = "接触约束过多，已降低求解精度",
                    Context = new Dictionary<string, object?>
                    {
                        { "active_contacts", 40.0 },
                        { "topic", "state.contacts" }
                    }
                }),
            Make("session_state", BusTopics.SessionState, 11, 1_700_000_000_000_000_006L,
                new SessionStateMessage
                {
                    SessionId = "s-2024-0001",
                    TaskId = "MCA_M1_cannulation",
                    State = "running",
                    ElapsedS = 42.5,
                    Metrics = Metrics(1.25)
                }),
            Make("session_summary", BusTopics.SessionSummary, 1, 1_700_000_000_000_000_007L,
                new SessionSummaryMessage
                {
                    SessionId = "s-2024-0001",
                    TaskId = "MCA_M1_cannulation",
                    TraineeAlias = "trainee-07",
                    StartedAt = "2024-01-01T09:00:00+08:00",
                    EndedAt = "2024-01-01T09:05:00+08:00",
                    TerminationReason = "success",
                    RuntimeMode = "desktop",
                    InputSource = "keyboard_mouse",
                    Success = true,
                    SchemaVersion = MessageSchema.Version,
                    Metrics = Metrics(null),
                    MetricsExtensionsJson = null
                }),
            Make("command_insertion", BusTopics.CommandInsertion, 5, 1_700_000_000_000_000_008L,
                new InsertionEvent
                {
                    DeviceId = "gw_1",
                    SourceId = "keyboard_mouse",
                    Dz = 1.5,
                    Dtheta = -2.5,
                    Timestamp = 9.75
                }),
            Make("command_deployment", BusTopics.CommandDeployment, 0, 1_700_000_000_000_000_009L,
                new DeploymentEvent
                {
                    InstrumentId = "cath_1",
                    DeploymentKind = "expand",
                    TriggerTime = 2.0,
                    Parameters = new Dictionary<string, object?>()
                }),
            Make("command_fluoroscopy", BusTopics.CommandFluoroscopy, 6, 1_700_000_000_000_000_010L,
                new FluoroscopyCommand { State = "on" }),
            Make("command_contrast", BusTopics.CommandContrast, 7, 1_700_000_000_000_000_011L,
                new ContrastCommand { VolumeMl = 5.0 }),
            Make("command_session", BusTopics.CommandSession, 8, 1_700_000_000_000_000_012L,
                new SessionCommand
                {
                    Action = "start",
                    TaskId = "MCA_M1_cannulation",
                    TraineeAlias = "trainee-07"
                }),
            Make("command_recovery", BusTopics.CommandRecovery, 9, 1_700_000_000_000_000_013L,
                new RecoveryCommand { Action = "restore_snapshot" })
        };

        /// <summary>覆盖 topic/type 表全部 13 种消息（另含空接触集与空 path_length_ratio 变体）。</summary>
        public static IReadOnlyList<GoldenSample> Samples => SampleList;

        /// <summary>从测试运行目录向上找到 <c>tests/golden/bus</c>。</summary>
        public static string GoldenRoot(string startDirectory)
        {
            var dir = new DirectoryInfo(startDirectory);
            while (dir != null)
            {
                var candidate = Path.Combine(dir.FullName, "tests", "golden", "bus");
                if (Directory.Exists(candidate))
                {
                    return candidate;
                }

                dir = dir.Parent;
            }

            throw new DirectoryNotFoundException(
                $"未能从 {startDirectory} 向上定位 tests/golden/bus，请先运行 python -m sim.bus.golden");
        }

        public static string PythonDir(string startDirectory) =>
            Path.Combine(GoldenRoot(startDirectory), "python");

        public static string CsharpDir(string startDirectory) =>
            Path.Combine(GoldenRoot(startDirectory), "csharp");

        /// <summary>把本端样例与清单写入目录（供显式的重新生成使用）。</summary>
        public static void Write(string outDir)
        {
            Directory.CreateDirectory(outDir);
            var entries = new StringBuilder();
            for (var i = 0; i < SampleList.Length; i++)
            {
                var sample = SampleList[i];
                var raw = sample.Encode();
                File.WriteAllBytes(Path.Combine(outDir, sample.FileName), raw);

                if (i > 0)
                {
                    entries.Append(",\n");
                }

                entries.Append("    {\n")
                    .Append($"      \"name\": \"{sample.Name}\",\n")
                    .Append($"      \"file\": \"{sample.FileName}\",\n")
                    .Append($"      \"type\": \"{sample.Type}\",\n")
                    .Append($"      \"seq\": {sample.Seq.ToString(CultureInfo.InvariantCulture)},\n")
                    .Append($"      \"t_wall_ns\": {sample.TWallNs.ToString(CultureInfo.InvariantCulture)},\n")
                    .Append($"      \"bytes\": {raw.Length.ToString(CultureInfo.InvariantCulture)},\n")
                    .Append($"      \"sha256\": \"{Sha256(raw)}\"\n")
                    .Append("    }");
            }

            var manifest = new StringBuilder()
                .Append("{\n")
                .Append($"  \"schema_version\": {MessageSchema.Version},\n")
                .Append("  \"producer\": \"csharp\",\n")
                .Append("  \"regenerate\": \"dotnet test dotnet/CerebroVR.sln --filter FullyQualifiedName~RegenerateCsharpGoldenSamples\",\n")
                .Append("  \"samples\": [\n")
                .Append(entries)
                .Append("\n  ]\n}\n")
                .ToString();

            File.WriteAllText(Path.Combine(outDir, ManifestName), manifest, new UTF8Encoding(false));
        }

        public static string Sha256(byte[] raw)
        {
            using (var sha = SHA256.Create())
            {
                var hash = sha.ComputeHash(raw);
                var sb = new StringBuilder(hash.Length * 2);
                foreach (var b in hash)
                {
                    sb.Append(b.ToString("x2", CultureInfo.InvariantCulture));
                }

                return sb.ToString();
            }
        }
    }
}
