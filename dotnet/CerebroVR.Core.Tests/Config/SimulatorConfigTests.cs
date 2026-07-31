using System.IO;
using CerebroVR.Core.Config;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Config
{
    /// <summary>
    /// 配置模型的示例测试：仓库内真实 <c>config/simulator.yaml</c> 的解析、往返、
    /// 字段级容错与读取失败回退（Req 18.5、18.6）。
    /// </summary>
    [TestFixture]
    public sealed class SimulatorConfigTests
    {
        /// <summary>从测试输出目录向上找到仓库根（含 config/simulator.yaml 的目录）。</summary>
        private static string RepoConfigPath()
        {
            var dir = new DirectoryInfo(TestContext.CurrentContext.TestDirectory);
            while (dir != null)
            {
                var candidate = Path.Combine(dir.FullName, SimulatorConfig.DefaultRelativePath
                    .Replace('/', Path.DirectorySeparatorChar));
                if (File.Exists(candidate))
                {
                    return candidate;
                }

                dir = dir.Parent;
            }

            Assert.Fail("未能定位仓库内的 config/simulator.yaml");
            return string.Empty;
        }

        [Test]
        public void Load_RepositoryConfig_ReadsAllRequiredEntries()
        {
            var loaded = SimulatorConfig.Load(RepoConfigPath());

            Assert.That(loaded.IsOk, Is.True, loaded.ToString());
            var config = loaded.Value;

            Assert.That(config.RuntimeMode, Is.EqualTo("desktop"));
            Assert.That(config.InputSource, Is.EqualTo("keyboard_mouse"));
            Assert.That(config.Bus.Host, Is.EqualTo("127.0.0.1"));
            Assert.That(config.Bus.PubPort, Is.EqualTo(5555));
            Assert.That(config.Bus.PullPort, Is.EqualTo(5556));
            Assert.That(config.Assessment.DatabasePath, Is.EqualTo("data/sessions.db"));
            Assert.That(config.Assessment.BackupDir, Is.EqualTo("data/backup"));
            Assert.That(config.Haptics.Enabled, Is.False);
            Assert.That(config.Haptics.MaxForceN, Is.EqualTo(3.0));
            Assert.That(config.Physics.TargetHz, Is.EqualTo(60));
            Assert.That(config.Mouse.WheelStepMm, Is.EqualTo(1.0));
            Assert.That(config.Deadzone.DzMm, Is.EqualTo(0.1));
            Assert.That(config.Dsa.MuMetal, Is.EqualTo(0.35));
            Assert.That(config.Bindings.SelectInstrument["1"], Is.EqualTo("gw_1"));
            Assert.That(config.Bindings.SelectInstrument["2"], Is.EqualTo("cath_1"));
            Assert.That(config.Bindings.ToggleFluoroscopy, Is.EqualTo("F2"));
            Assert.That(config.Logging.Dir, Is.EqualTo("logs"));
            Assert.That(config.Logging.ClientPrefix, Is.EqualTo("client"));
        }

        [Test]
        public void RepositoryConfig_ParseSerializeRoundTripsEquivalent()
        {
            var original = SimulatorConfig.Load(RepoConfigPath()).Value;

            var reparsed = SimulatorConfig.Parse(original.ToYaml());

            Assert.That(reparsed.IsOk, Is.True, reparsed.ToString());
            Assert.That(original.StructurallyEquals(reparsed.Value), Is.True,
                $"往返不等价：\n{original.ToYaml()}\n---\n{reparsed.Value.ToYaml()}");
        }

        [Test]
        public void Yaml_SupportsFlowMappingFormOfDesignDocument()
        {
            const string yaml = @"runtime_mode: vr
input_source: touch_haptic
bus: { host: 0.0.0.0, pub_port: 6001, pull_port: 6002 }
haptics: { enabled: true, max_force_n: 2.5, update_hz: 1200 }
assessment: { database_path: out/db.sqlite, backup_dir: out/bk, contrast_ml_per_injection: 7.5 }
";

            var config = SimulatorConfig.Parse(yaml).Value;

            Assert.That(config.RuntimeMode, Is.EqualTo("vr"));
            Assert.That(config.InputSource, Is.EqualTo("touch_haptic"));
            Assert.That(config.Bus.Host, Is.EqualTo("0.0.0.0"));
            Assert.That(config.Bus.PubPort, Is.EqualTo(6001));
            Assert.That(config.Bus.PullPort, Is.EqualTo(6002));
            Assert.That(config.Haptics.Enabled, Is.True);
            Assert.That(config.Haptics.MaxForceN, Is.EqualTo(2.5));
            Assert.That(config.Haptics.UpdateHz, Is.EqualTo(1200));
            Assert.That(config.Assessment.DatabasePath, Is.EqualTo("out/db.sqlite"));
            Assert.That(config.Assessment.ContrastMlPerInjection, Is.EqualTo(7.5));
            Assert.That(config.StructurallyEquals(SimulatorConfig.Parse(config.ToYaml()).Value), Is.True);
        }

        [Test]
        public void Parse_MissingModeFields_KeepsThemNullSoResolverAppliesDefaults()
        {
            var config = SimulatorConfig.Parse("bus:\n  pub_port: 5555\n").Value;

            Assert.That(config.RuntimeMode, Is.Null);
            Assert.That(config.InputSource, Is.Null);
            Assert.That(config.Bus.PullPort, Is.EqualTo(BusSection.DefaultPullPort));
            Assert.That(config.Assessment.DatabasePath, Is.EqualTo(AssessmentSection.DefaultDatabasePath));
            Assert.That(config.Haptics.Enabled, Is.False);
            // 缺失字段不写出，往返仍然等价
            Assert.That(config.StructurallyEquals(SimulatorConfig.Parse(config.ToYaml()).Value), Is.True);
        }

        [Test]
        public void Parse_IllegalModeValues_ArePreservedVerbatim()
        {
            var config = SimulatorConfig.Parse("runtime_mode: holodeck\ninput_source: foot_pedal\n").Value;

            // 解析层不做策略；合法性判定与回退交给 ModeResolver（Req 7.3、16.3）
            Assert.That(config.RuntimeMode, Is.EqualTo("holodeck"));
            Assert.That(config.InputSource, Is.EqualTo("foot_pedal"));
            Assert.That(config.StructurallyEquals(SimulatorConfig.Parse(config.ToYaml()).Value), Is.True);
        }

        [TestCase("bus:\n  pub_port: 0\n")]
        [TestCase("bus:\n  pub_port: 70000\n")]
        [TestCase("bus:\n  pub_port: not_a_port\n")]
        [TestCase("bus:\n  pub_port:\n")]
        public void Parse_IllegalPort_FallsBackToDefault(string yaml)
        {
            var config = SimulatorConfig.Parse(yaml).Value;

            Assert.That(config.Bus.PubPort, Is.EqualTo(BusSection.DefaultPubPort));
        }

        [Test]
        public void Parse_IllegalNumericFields_FallBackToDefaults()
        {
            var config = SimulatorConfig.Parse(
                "physics:\n  target_hz: -5\n  snapshot_interval_s: nope\ndeadzone:\n  dz_mm: -1.0\n").Value;

            Assert.That(config.Physics.TargetHz, Is.EqualTo(60));
            Assert.That(config.Physics.SnapshotIntervalS, Is.EqualTo(1.0));
            Assert.That(config.Deadzone.DzMm, Is.EqualTo(0.1));
        }

        [TestCase("bus:\n\t host: x\n", TestName = "Tab indentation is rejected")]
        [TestCase("bindings:\n  - F1\n", TestName = "Sequences are rejected")]
        [TestCase("runtime_mode desktop\n", TestName = "Missing colon is rejected")]
        [TestCase("runtime_mode: desktop\nruntime_mode: vr\n", TestName = "Duplicate key is rejected")]
        public void Parse_StructurallyBrokenDocument_ReturnsErrorWithLineNumber(string yaml)
        {
            var parsed = SimulatorConfig.Parse(yaml, "cfg.yaml");

            Assert.That(parsed.IsErr, Is.True);
            Assert.That(parsed.Error.Reason, Is.Not.Empty);
            Assert.That(parsed.Error.Path, Is.EqualTo("cfg.yaml"));
            Assert.That(parsed.Error.ToString(), Does.Contain("cfg.yaml"));
        }

        [Test]
        public void Load_MissingFile_ReturnsErrorAndLoadOrDefaultsFallsBack()
        {
            var missing = Path.Combine(Path.GetTempPath(), "cerebro-no-such-config.yaml");

            var loaded = SimulatorConfig.Load(missing);

            Assert.That(loaded.IsErr, Is.True);
            Assert.That(loaded.Error.Reason, Does.Contain("不存在"));

            var fallback = SimulatorConfig.LoadOrDefaults(missing);

            Assert.That(fallback.RuntimeMode, Is.EqualTo("desktop"));
            Assert.That(fallback.InputSource, Is.EqualTo("keyboard_mouse"));
            Assert.That(SimulatorConfig.LoadOrDefaults(null).StructurallyEquals(SimulatorConfig.Defaults()),
                Is.True);
        }

        [Test]
        public void Defaults_RoundTripAndCarryDesktopKeyboardMouseHapticsOff()
        {
            var defaults = SimulatorConfig.Defaults();

            Assert.That(defaults.RuntimeMode, Is.EqualTo("desktop"));
            Assert.That(defaults.InputSource, Is.EqualTo("keyboard_mouse"));
            Assert.That(defaults.Haptics.Enabled, Is.False);
            Assert.That(defaults.ToYaml(), Does.Contain("database_path"));
            Assert.That(defaults.StructurallyEquals(SimulatorConfig.Parse(defaults.ToYaml()).Value), Is.True);
        }

        [Test]
        public void ToYaml_QuotesBindingKeysSoDigitsSurviveRoundTrip()
        {
            var config = SimulatorConfig.Defaults();
            config.Bindings.SelectInstrument["3"] = "stent_1";

            var reparsed = SimulatorConfig.Parse(config.ToYaml()).Value;

            Assert.That(reparsed.Bindings.SelectInstrument["3"], Is.EqualTo("stent_1"));
            Assert.That(reparsed.Bindings.SelectInstrument.Count, Is.EqualTo(3));
        }
    }
}
