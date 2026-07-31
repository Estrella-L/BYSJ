using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using CerebroVR.Core.Bus;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Bus
{
    /// <summary>
    /// 跨语言黄金样例：解码 Python 侧生成的样例字节并逐字段比对（任务 2.3，Req 6.1、6.3）。
    ///
    /// 反向（Python 解码 C# 样例）由 <c>tests/unit/test_bus_golden_samples.py</c> 承担。
    /// 两个测试运行器互不调用对方的运行时，样例字节以固定资产的形式签入
    /// <c>tests/golden/bus/{python,csharp}/</c>，需要刷新时显式执行各自的生成入口。
    /// </summary>
    [TestFixture]
    public sealed class GoldenSampleTests
    {
        private static IReadOnlyList<GoldenSamples.GoldenSample> Samples => GoldenSamples.Samples;

        private static string PythonDir => GoldenSamples.PythonDir(TestContext.CurrentContext.TestDirectory);

        [TestCaseSource(nameof(Samples))]
        public void DecodesPythonGoldenSample(GoldenSamples.GoldenSample sample)
        {
            var path = Path.Combine(PythonDir, sample.FileName);
            Assert.That(File.Exists(path), Is.True,
                $"缺少 Python 侧样例 {sample.FileName}，请运行 python -m sim.bus.golden");

            var bytes = File.ReadAllBytes(path);
            var decoded = MessageCodec.DecodeAny(bytes);

            Assert.That(decoded.IsOk, Is.True, $"{sample.FileName}: {decoded}");
            Assert.That(decoded.Value.Type, Is.EqualTo(sample.Type));
            Assert.That(decoded.Value.Seq, Is.EqualTo(sample.Seq));
            Assert.That(decoded.Value.TWallNs, Is.EqualTo(sample.TWallNs));
            AssertPayloadEquals(sample.Payload, decoded.Value.Payload, sample.Name);
        }

        [Test]
        public void PythonManifestMatchesFilesAndCoversEveryTopic()
        {
            var manifestPath = Path.Combine(PythonDir, GoldenSamples.ManifestName);
            Assert.That(File.Exists(manifestPath), Is.True,
                "缺少 Python 侧样例清单，请运行 python -m sim.bus.golden");

            using var doc = JsonDocument.Parse(File.ReadAllText(manifestPath));
            var root = doc.RootElement;
            Assert.That(root.GetProperty("schema_version").GetInt32(), Is.EqualTo(MessageSchema.Version));
            Assert.That(root.GetProperty("producer").GetString(), Is.EqualTo("python"));

            var seenTypes = new HashSet<string>();
            var entries = root.GetProperty("samples");
            Assert.That(entries.GetArrayLength(), Is.EqualTo(Samples.Count));

            foreach (var entry in entries.EnumerateArray())
            {
                var file = entry.GetProperty("file").GetString()!;
                var raw = File.ReadAllBytes(Path.Combine(PythonDir, file));
                Assert.That(raw.Length, Is.EqualTo(entry.GetProperty("bytes").GetInt32()), file);
                Assert.That(GoldenSamples.Sha256(raw),
                    Is.EqualTo(entry.GetProperty("sha256").GetString()), file);
                seenTypes.Add(entry.GetProperty("type").GetString()!);
            }

            foreach (var topic in BusTopics.PublishTopics)
            {
                Assert.That(seenTypes, Does.Contain(topic), topic);
            }

            foreach (var topic in BusTopics.CommandTopics)
            {
                Assert.That(seenTypes, Does.Contain(topic), topic);
            }
        }

        /// <summary>
        /// 显式刷新 C# 侧样例（不参与常规测试运行）：
        /// <c>dotnet test dotnet/CerebroVR.sln --filter FullyQualifiedName~RegenerateCsharpGoldenSamples</c>
        /// </summary>
        [Test]
        [Explicit("按需刷新签入的黄金样例，不在常规测试运行中执行")]
        public void RegenerateCsharpGoldenSamples()
        {
            var outDir = GoldenSamples.CsharpDir(TestContext.CurrentContext.TestDirectory);
            GoldenSamples.Write(outDir);

            foreach (var sample in Samples)
            {
                Assert.That(File.Exists(Path.Combine(outDir, sample.FileName)), Is.True, sample.FileName);
            }

            TestContext.Out.WriteLine($"已写入 {Samples.Count} 个样例到 {outDir}");
        }

        private static void AssertPayloadEquals(object expected, object actual, string label)
        {
            Assert.That(actual, Is.TypeOf(expected.GetType()), label);

            switch (expected)
            {
                case InstrumentStateFrame frame:
                    var gotFrame = (InstrumentStateFrame)actual;
                    Assert.That(gotFrame.TSim, Is.EqualTo(frame.TSim), label);
                    Assert.That(gotFrame.Instruments, Has.Count.EqualTo(frame.Instruments.Count), label);
                    for (var i = 0; i < frame.Instruments.Count; i++)
                    {
                        var want = frame.Instruments[i];
                        var got = gotFrame.Instruments[i];
                        Assert.That(got.InstrumentId, Is.EqualTo(want.InstrumentId), label);
                        Assert.That(got.InstrumentType, Is.EqualTo(want.InstrumentType), label);
                        Assert.That(got.NodesMm, Is.EqualTo(want.NodesMm), label);
                        Assert.That(got.TipIndex, Is.EqualTo(want.TipIndex), label);
                        Assert.That(got.InsertionMm, Is.EqualTo(want.InsertionMm), label);
                    }

                    break;

                case WallContactBatch batch:
                    var gotBatch = (WallContactBatch)actual;
                    Assert.That(gotBatch.Contacts, Has.Count.EqualTo(batch.Contacts.Count), label);
                    for (var i = 0; i < batch.Contacts.Count; i++)
                    {
                        var want = batch.Contacts[i];
                        var got = gotBatch.Contacts[i];
                        Assert.That(got.TSim, Is.EqualTo(want.TSim), label);
                        Assert.That(got.InstrumentId, Is.EqualTo(want.InstrumentId), label);
                        Assert.That(got.NodeIndex, Is.EqualTo(want.NodeIndex), label);
                        Assert.That(got.PositionMm, Is.EqualTo(want.PositionMm), label);
                        Assert.That(got.Normal, Is.EqualTo(want.Normal), label);
                        Assert.That(got.ForceN, Is.EqualTo(want.ForceN), label);
                    }

                    break;

                case DeploymentEvent deployment:
                    var gotDeployment = (DeploymentEvent)actual;
                    Assert.That(gotDeployment.InstrumentId, Is.EqualTo(deployment.InstrumentId), label);
                    Assert.That(gotDeployment.DeploymentKind, Is.EqualTo(deployment.DeploymentKind), label);
                    Assert.That(gotDeployment.TriggerTime, Is.EqualTo(deployment.TriggerTime), label);
                    Assert.That(gotDeployment.Parameters, Has.Count.EqualTo(deployment.Parameters.Count), label);
                    foreach (var pair in deployment.Parameters)
                    {
                        Assert.That(gotDeployment.Parameters.ContainsKey(pair.Key), Is.True, label);
                        Assert.That(gotDeployment.Parameters[pair.Key], Is.EqualTo(pair.Value), label);
                    }

                    break;

                case SimulationDiagnostics diag:
                    var gotDiag = (SimulationDiagnostics)actual;
                    Assert.That(gotDiag.TSim, Is.EqualTo(diag.TSim), label);
                    Assert.That(gotDiag.PhysicsHz, Is.EqualTo(diag.PhysicsHz), label);
                    Assert.That(gotDiag.TickMsMedian, Is.EqualTo(diag.TickMsMedian), label);
                    Assert.That(gotDiag.TickMsMax, Is.EqualTo(diag.TickMsMax), label);
                    Assert.That(gotDiag.ActiveContacts, Is.EqualTo(diag.ActiveContacts), label);
                    Assert.That(gotDiag.SkippedTicks, Is.EqualTo(diag.SkippedTicks), label);
                    Assert.That(gotDiag.DegradeLevel, Is.EqualTo(diag.DegradeLevel), label);
                    break;

                case DiagnosticAlert alert:
                    var gotAlert = (DiagnosticAlert)actual;
                    Assert.That(gotAlert.Code, Is.EqualTo(alert.Code), label);
                    Assert.That(gotAlert.Severity, Is.EqualTo(alert.Severity), label);
                    Assert.That(gotAlert.Message, Is.EqualTo(alert.Message), label);
                    Assert.That(gotAlert.Context, Has.Count.EqualTo(alert.Context.Count), label);
                    foreach (var pair in alert.Context)
                    {
                        Assert.That(gotAlert.Context.ContainsKey(pair.Key), Is.True, label);
                        Assert.That(gotAlert.Context[pair.Key], Is.EqualTo(pair.Value), label);
                    }

                    break;

                case SessionStateMessage state:
                    var gotState = (SessionStateMessage)actual;
                    Assert.That(gotState.SessionId, Is.EqualTo(state.SessionId), label);
                    Assert.That(gotState.TaskId, Is.EqualTo(state.TaskId), label);
                    Assert.That(gotState.State, Is.EqualTo(state.State), label);
                    Assert.That(gotState.ElapsedS, Is.EqualTo(state.ElapsedS), label);
                    AssertMetricsEqual(state.Metrics, gotState.Metrics, label);
                    break;

                case SessionSummaryMessage summary:
                    var gotSummary = (SessionSummaryMessage)actual;
                    Assert.That(gotSummary.SessionId, Is.EqualTo(summary.SessionId), label);
                    Assert.That(gotSummary.TaskId, Is.EqualTo(summary.TaskId), label);
                    Assert.That(gotSummary.TraineeAlias, Is.EqualTo(summary.TraineeAlias), label);
                    Assert.That(gotSummary.StartedAt, Is.EqualTo(summary.StartedAt), label);
                    Assert.That(gotSummary.EndedAt, Is.EqualTo(summary.EndedAt), label);
                    Assert.That(gotSummary.TerminationReason, Is.EqualTo(summary.TerminationReason), label);
                    Assert.That(gotSummary.RuntimeMode, Is.EqualTo(summary.RuntimeMode), label);
                    Assert.That(gotSummary.InputSource, Is.EqualTo(summary.InputSource), label);
                    Assert.That(gotSummary.Success, Is.EqualTo(summary.Success), label);
                    Assert.That(gotSummary.SchemaVersion, Is.EqualTo(summary.SchemaVersion), label);
                    Assert.That(gotSummary.MetricsExtensionsJson, Is.EqualTo(summary.MetricsExtensionsJson), label);
                    AssertMetricsEqual(summary.Metrics, gotSummary.Metrics, label);
                    break;

                case InsertionEvent insertion:
                    var gotInsertion = (InsertionEvent)actual;
                    Assert.That(gotInsertion.DeviceId, Is.EqualTo(insertion.DeviceId), label);
                    Assert.That(gotInsertion.SourceId, Is.EqualTo(insertion.SourceId), label);
                    Assert.That(gotInsertion.Dz, Is.EqualTo(insertion.Dz), label);
                    Assert.That(gotInsertion.Dtheta, Is.EqualTo(insertion.Dtheta), label);
                    Assert.That(gotInsertion.Timestamp, Is.EqualTo(insertion.Timestamp), label);
                    break;

                case FluoroscopyCommand fluoroscopy:
                    Assert.That(((FluoroscopyCommand)actual).State, Is.EqualTo(fluoroscopy.State), label);
                    break;

                case ContrastCommand contrast:
                    Assert.That(((ContrastCommand)actual).VolumeMl, Is.EqualTo(contrast.VolumeMl), label);
                    break;

                case SessionCommand session:
                    var gotSession = (SessionCommand)actual;
                    Assert.That(gotSession.Action, Is.EqualTo(session.Action), label);
                    Assert.That(gotSession.TaskId, Is.EqualTo(session.TaskId), label);
                    Assert.That(gotSession.TraineeAlias, Is.EqualTo(session.TraineeAlias), label);
                    break;

                case RecoveryCommand recovery:
                    Assert.That(((RecoveryCommand)actual).Action, Is.EqualTo(recovery.Action), label);
                    break;

                default:
                    Assert.Fail($"{label}: 未覆盖的载荷类型 {expected.GetType().Name}");
                    break;
            }
        }

        private static void AssertMetricsEqual(MetricsSnapshot want, MetricsSnapshot got, string label)
        {
            Assert.That(got.ProcedureTimeS, Is.EqualTo(want.ProcedureTimeS), label);
            Assert.That(got.FluoroscopyTimeS, Is.EqualTo(want.FluoroscopyTimeS), label);
            Assert.That(got.ContrastVolumeMl, Is.EqualTo(want.ContrastVolumeMl), label);
            Assert.That(got.WallContactEvents, Is.EqualTo(want.WallContactEvents), label);
            Assert.That(got.CumulativeForceNs, Is.EqualTo(want.CumulativeForceNs), label);
            Assert.That(got.PathLengthRatio, Is.EqualTo(want.PathLengthRatio), label);
            Assert.That(got.CannulationAttempts, Is.EqualTo(want.CannulationAttempts), label);
        }
    }
}
