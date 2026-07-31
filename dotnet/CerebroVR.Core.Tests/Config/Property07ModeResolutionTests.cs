// Feature: cerebro-vr-simulator, Property 7: 模式与输入源解析是全函数 ——
// 对于任意（配置内容 × VR 运行时在位与否 × 力反馈手柄在位与否）组合，解析恒成功且产出一个可运行组合：
// effective_mode 为 vr 当且仅当请求 vr 且检测到 VR 运行时与头显，否则为 desktop（请求为 vr 时额外产生
// vr_device_missing 警告）；缺失或非法的 runtime_mode 解析为 desktop、缺失或非法的 input_source 解析为
// keyboard_mouse；最终选中的适配器其可用性检测恒为真，因不可用而回退时产生对应警告（力反馈缺失产生
// haptic_device_missing）且回退目标为当前 effective_mode 的默认输入源；配置对象的解析-序列化往返等价
// 且包含 runtime_mode、总线端口、数据库路径、input_source、力反馈开关全部条目。
using System;
using System.Collections.Generic;
using System.IO;
using CerebroVR.Core.Bus;
using CerebroVR.Core.Config;
using CsCheck;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Config
{
    /// <summary>
    /// Property 7 的属性测试（design.md「Correctness Properties」）。被测目标为
    /// <see cref="SimulatorConfig"/> 与 <see cref="ModeResolver"/>，硬件在位组合由
    /// <see cref="FakeXrRuntime"/> / <see cref="FakeHapticDevice"/> 驱动，故无 VR / 无力反馈手柄的
    /// CI 环境也能跑满 100 次随机迭代（Req 17.5）。
    /// </summary>
    [TestFixture]
    public sealed class Property07ModeResolutionTests
    {
        /// <summary>随机化迭代次数（design.md 属性测试规约：每条属性至少 100 次）。</summary>
        private const int Iterations = 100;

        /// <summary><c>runtime_mode</c> 的候选原始值：合法值、缺失、空、空白、大小写不符、取值域外。</summary>
        private static readonly string?[] RawModes =
        {
            "desktop", "vr", null, "", "   ", "VR", "Vr", "Desktop", "holodeck", "vr ", " desktop",
            "null", "~", "true", "0", "cave", new string('x', 300)
        };

        /// <summary><c>input_source</c> 的候选原始值：三种合法值、缺失、空、仅回放用的 replay、取值域外。</summary>
        private static readonly string?[] RawInputSources =
        {
            "keyboard_mouse", "vr_controller", "touch_haptic", null, "", "  ",
            "replay", "Keyboard_Mouse", "VR_CONTROLLER", "touch-haptic", "foot_pedal",
            "null", "42", new string('y', 300)
        };

        /// <summary>探测器形态：缺位、在位、探测抛异常（按缺位处理）、未注入探测器（null）。</summary>
        private enum ProbeKind
        {
            Missing = 0,
            Present = 1,
            Throwing = 2,
            NotInjected = 3
        }

        /// <summary>字符串字段的候选值：含空格、井号、冒号、引号、中文、转义字符、看起来像其他类型的标量。</summary>
        private static readonly string[] TextPool =
        {
            "data/sessions.db", "out/db.sqlite", @"C:\tmp\db.sqlite", "数据/会话.db",
            "with space.db", "a#b.db", "key: value", "\"quoted\"", "'single'",
            "127.0.0.1", "0.0.0.0", "localhost", "null", "true", "123", "-dash", "1.5",
            "line\nbreak", "tab\tsep", "  padded  ", new string('p', 200)
        };

        private string _tempDir = string.Empty;

        [OneTimeSetUp]
        public void CreateTempDir() =>
            _tempDir = Directory.CreateDirectory(
                Path.Combine(Path.GetTempPath(), "cerebro-prop07-" + Guid.NewGuid().ToString("N"))).FullName;

        [OneTimeTearDown]
        public void RemoveTempDir()
        {
            if (Directory.Exists(_tempDir))
            {
                Directory.Delete(_tempDir, recursive: true);
            }
        }

        [Test]
        public void Property07_ModeResolution()
        {
            // ---- 配置内容 × VR 在位 × 力反馈在位：解析恒成功且产出可运行组合 ----
            ResolutionCaseGen().Sample(c => AssertResolution(c), iter: Iterations, threads: 1);

            // ---- 解析-序列化往返等价，且包含全部必需条目 ----
            ConfigCaseGen().Sample(c => AssertRoundTrip(c), iter: Iterations, threads: 1);

            // ---- 任意 YAML 文本（含结构性非法）经文件读取仍解析出可运行组合 ----
            YamlCaseGen().Sample(c => AssertResolvesFromAnyText(c), iter: Iterations, threads: 1);
        }

        // ------------------------------------------------------------------
        // 主体：解析的全函数性质
        // ------------------------------------------------------------------
        private static void AssertResolution(ResolutionCase c)
        {
            var xr = Xr(c.Xr);
            var haptic = Haptic(c.Haptic);
            var xrAvailable = c.Xr == ProbeKind.Present;
            var hapticAvailable = c.Haptic == ProbeKind.Present;

            // (0) 解析恒成功、不抛异常。
            var r = ModeResolver.Resolve(c.Config, xr, haptic);
            Assert.That(r, Is.Not.Null, $"解析返回 null：{c}");
            Assert.That(r.XrAvailable, Is.EqualTo(xrAvailable), $"VR 在位探测结果错误：{c}");
            Assert.That(r.HapticAvailable, Is.EqualTo(hapticAvailable), $"力反馈在位探测结果错误：{c}");

            // (1) 缺失或非法的 runtime_mode 解析为 desktop（Req 7.3、18.6）。
            var expectedRequestedMode = MessageEnums.Contains(MessageEnums.RuntimeModes, c.RawMode ?? "\0")
                ? c.RawMode!
                : ModeResolver.DesktopMode;
            Assert.That(r.RequestedMode, Is.EqualTo(expectedRequestedMode), $"请求模式规范化错误：{c}");
            Assert.That(MessageEnums.Contains(MessageEnums.RuntimeModes, r.RequestedMode), Is.True, $"{c}");
            Assert.That(ModeResolver.NormalizeMode(c.RawMode), Is.EqualTo(expectedRequestedMode), $"{c}");

            // (2) effective_mode 为 vr 当且仅当请求 vr 且 VR 运行时与头显在位（Req 7.2、7.4、7.7）。
            var vrRequested = expectedRequestedMode == ModeResolver.VrMode;
            var expectedMode = vrRequested && xrAvailable ? ModeResolver.VrMode : ModeResolver.DesktopMode;
            Assert.That(r.EffectiveMode, Is.EqualTo(expectedMode), $"生效模式错误：{c}");
            Assert.That(r.EffectiveMode == ModeResolver.VrMode, Is.EqualTo(vrRequested && xrAvailable), $"{c}");

            // 请求 vr 而设备缺位：回退 desktop 并产生 vr_device_missing（Req 7.7）。
            Assert.That(r.ModeFellBack, Is.EqualTo(vrRequested && !xrAvailable), $"模式回退判定错误：{c}");
            if (vrRequested && !xrAvailable)
            {
                Assert.That(r.HasWarning(ModeWarningCodes.VrDeviceMissing), Is.True, $"缺少 vr_device_missing：{c}");
            }

            // (3) 缺失或非法的 input_source 解析为 keyboard_mouse（Req 16.3）。
            var expectedRequestedSource = MessageEnums.Contains(ModeResolver.InputSources, c.RawInputSource ?? "\0")
                ? c.RawInputSource!
                : ModeResolver.KeyboardMouse;
            Assert.That(r.RequestedInputSource, Is.EqualTo(expectedRequestedSource), $"请求输入源规范化错误：{c}");
            Assert.That(MessageEnums.Contains(ModeResolver.InputSources, r.RequestedInputSource), Is.True, $"{c}");
            Assert.That(ModeResolver.NormalizeInputSource(c.RawInputSource),
                Is.EqualTo(expectedRequestedSource), $"{c}");

            // (4) 最终选中的适配器其可用性检测恒为真（Req 16.4、21.1）。
            Assert.That(MessageEnums.Contains(ModeResolver.InputSources, r.EffectiveInputSource), Is.True, $"{c}");
            Assert.That(ModeResolver.IsInputSourceAvailable(r.EffectiveInputSource, r.EffectiveMode,
                    Xr(c.Xr), Haptic(c.Haptic)), Is.True,
                $"选中的输入源不可用：{c} -> {r}");

            // (5) 因不可用而回退时，回退目标为当前 effective_mode 的默认输入源，并产生对应警告。
            var requestedAvailable = Available(expectedRequestedSource, expectedMode, xrAvailable, hapticAvailable);
            Assert.That(r.InputSourceFellBack, Is.EqualTo(!requestedAvailable), $"输入源回退判定错误：{c}");
            if (!requestedAvailable)
            {
                Assert.That(r.EffectiveInputSource, Is.EqualTo(ModeResolver.DefaultInputSourceFor(expectedMode)),
                    $"回退目标不是 effective_mode 的默认输入源：{c}");
                Assert.That(r.HasWarning(expectedRequestedSource == ModeResolver.TouchHaptic
                        ? ModeWarningCodes.HapticDeviceMissing
                        : ModeWarningCodes.VrDeviceMissing), Is.True,
                    $"回退未产生对应警告：{c} -> {r}");
            }
            else
            {
                Assert.That(r.EffectiveInputSource, Is.EqualTo(expectedRequestedSource), $"{c}");
            }

            // (6) 力反馈开关：配置开启且设备在位才生效；开启而设备缺位恒产生 haptic_device_missing（Req 9.3、9.4）。
            Assert.That(r.HapticsEnabled, Is.EqualTo(c.HapticsEnabled && hapticAvailable), $"力反馈开关错误：{c}");
            if (c.HapticsEnabled && !hapticAvailable)
            {
                Assert.That(r.HasWarning(ModeWarningCodes.HapticDeviceMissing), Is.True,
                    $"启用力反馈但设备缺位时缺少 haptic_device_missing：{c}");
            }

            // (7) 警告集合：仅有目录内的错误码、文案非空，且「无警告」恰好等价于三项回退条件都不成立。
            foreach (var warning in r.Warnings)
            {
                Assert.That(KnownWarningCodes, Does.Contain(warning.Code), $"未知错误码：{warning} @ {c}");
                Assert.That(warning.Message, Is.Not.Empty, $"警告文案为空：{warning} @ {c}");
            }

            var expectAnyWarning = (vrRequested && !xrAvailable) || !requestedAvailable ||
                                   (c.HapticsEnabled && !hapticAvailable);
            Assert.That(r.Warnings.Count > 0, Is.EqualTo(expectAnyWarning), $"警告有无与回退条件不符：{c} -> {r}");

            // (8) 确定性：同一配置 × 同一硬件组合重复解析结果一致。
            var again = ModeResolver.Resolve(c.Config, Xr(c.Xr), Haptic(c.Haptic));
            Assert.That(again.EffectiveMode, Is.EqualTo(r.EffectiveMode), $"{c}");
            Assert.That(again.EffectiveInputSource, Is.EqualTo(r.EffectiveInputSource), $"{c}");
            Assert.That(again.Warnings.Count, Is.EqualTo(r.Warnings.Count), $"{c}");
        }

        // ------------------------------------------------------------------
        // 往返等价与必需条目
        // ------------------------------------------------------------------
        private static void AssertRoundTrip(SimulatorConfig config)
        {
            var yaml = config.ToYaml();

            // 必需条目：runtime_mode（非缺失时）、总线端口、数据库路径、input_source（非缺失时）、力反馈开关。
            Assert.That(yaml, Does.Contain("pub_port:"), yaml);
            Assert.That(yaml, Does.Contain("pull_port:"), yaml);
            Assert.That(yaml, Does.Contain("database_path:"), yaml);
            Assert.That(yaml, Does.Contain("haptics:"), yaml);
            Assert.That(yaml, Does.Contain("enabled:"), yaml);
            Assert.That(yaml.Contains("runtime_mode:"), Is.EqualTo(config.RuntimeMode != null), yaml);
            Assert.That(yaml.Contains("input_source:"), Is.EqualTo(config.InputSource != null), yaml);

            var reparsed = SimulatorConfig.Parse(yaml);
            Assert.That(reparsed.IsOk, Is.True, $"自身序列化结果解析失败：{reparsed}\n{yaml}");

            var back = reparsed.Value;
            Assert.That(config.StructurallyEquals(back), Is.True, $"往返不等价：\n{yaml}\n---\n{back.ToYaml()}");
            Assert.That(back.RuntimeMode, Is.EqualTo(config.RuntimeMode), yaml);
            Assert.That(back.InputSource, Is.EqualTo(config.InputSource), yaml);
            Assert.That(back.Bus.PubPort, Is.EqualTo(config.Bus.PubPort), yaml);
            Assert.That(back.Bus.PullPort, Is.EqualTo(config.Bus.PullPort), yaml);
            Assert.That(back.Bus.Host, Is.EqualTo(config.Bus.Host), yaml);
            Assert.That(back.Assessment.DatabasePath, Is.EqualTo(config.Assessment.DatabasePath), yaml);
            Assert.That(back.Haptics.Enabled, Is.EqualTo(config.Haptics.Enabled), yaml);

            // 往返后的配置解析出的模式组合与原配置一致（往返不改变可运行组合）。
            var before = ModeResolver.Resolve(config, FakeXrRuntime.Present, FakeHapticDevice.Missing);
            var after = ModeResolver.Resolve(back, FakeXrRuntime.Present, FakeHapticDevice.Missing);
            Assert.That(after.EffectiveMode, Is.EqualTo(before.EffectiveMode), yaml);
            Assert.That(after.EffectiveInputSource, Is.EqualTo(before.EffectiveInputSource), yaml);
            Assert.That(after.Warnings.Count, Is.EqualTo(before.Warnings.Count), yaml);

            // 二次往返稳定（序列化是幂等的规范形式）。
            Assert.That(SimulatorConfig.Parse(back.ToYaml()).Value.ToYaml(), Is.EqualTo(yaml), yaml);
        }

        // ------------------------------------------------------------------
        // 任意 YAML 文本：解析失败也不阻断启动（Req 18.5、18.6）
        // ------------------------------------------------------------------
        private void AssertResolvesFromAnyText(YamlCase c)
        {
            var path = Path.Combine(_tempDir, "simulator.yaml");
            File.WriteAllText(path, c.Yaml);

            var r = ModeResolver.ResolveFromFile(path, Xr(c.Xr), Haptic(c.Haptic));

            Assert.That(r, Is.Not.Null, $"任意文本解析返回 null：{c}");
            Assert.That(MessageEnums.Contains(MessageEnums.RuntimeModes, r.EffectiveMode), Is.True, $"{c}");
            Assert.That(ModeResolver.IsInputSourceAvailable(r.EffectiveInputSource, r.EffectiveMode,
                    Xr(c.Xr), Haptic(c.Haptic)), Is.True, $"选中的输入源不可用：{c} -> {r}");
            Assert.That(r.EffectiveMode == ModeResolver.VrMode,
                Is.EqualTo(r.RequestedMode == ModeResolver.VrMode && c.Xr == ProbeKind.Present), $"{c}");

            // 结构性非法的文档回落到出厂默认（desktop + keyboard_mouse），启动不失败。
            var parsed = SimulatorConfig.Parse(c.Yaml, path);
            if (parsed.IsErr)
            {
                Assert.That(parsed.Error.Reason, Is.Not.Empty, $"{c}");
                Assert.That(r.RequestedMode, Is.EqualTo(ModeResolver.DesktopMode), $"{c}");
                Assert.That(r.EffectiveInputSource, Is.EqualTo(ModeResolver.KeyboardMouse), $"{c}");
            }
            else
            {
                Assert.That(r.RequestedMode, Is.EqualTo(ModeResolver.NormalizeMode(parsed.Value.RuntimeMode)), $"{c}");
                Assert.That(r.RequestedInputSource,
                    Is.EqualTo(ModeResolver.NormalizeInputSource(parsed.Value.InputSource)), $"{c}");
            }
        }

        // ------------------------------------------------------------------
        // 可用性判据的独立复算（不复用生产实现，作为断言的对照）
        // ------------------------------------------------------------------
        private static bool Available(string sourceId, string effectiveMode, bool xr, bool haptic) => sourceId switch
        {
            ModeResolver.KeyboardMouse => true,
            ModeResolver.VrController => effectiveMode == ModeResolver.VrMode && xr,
            ModeResolver.TouchHaptic => haptic,
            _ => false
        };

        private static IXrRuntime? Xr(ProbeKind kind) => kind switch
        {
            ProbeKind.Present => new FakeXrRuntime(true),
            ProbeKind.Missing => new FakeXrRuntime(false),
            ProbeKind.Throwing => new ThrowingXrRuntime(),
            _ => null
        };

        private static IHapticDevice? Haptic(ProbeKind kind) => kind switch
        {
            ProbeKind.Present => new FakeHapticDevice(true),
            ProbeKind.Missing => new FakeHapticDevice(false),
            ProbeKind.Throwing => new ThrowingHapticDevice(),
            _ => null
        };

        // ------------------------------------------------------------------
        // 生成器
        // ------------------------------------------------------------------
        private static Gen<ResolutionCase> ResolutionCaseGen() =>
            Gen.Select(
                Gen.Int[0, RawModes.Length - 1],
                Gen.Int[0, RawInputSources.Length - 1],
                Gen.Bool,
                Gen.Int[0, 3],
                Gen.Int[0, 3],
                Gen.Int[0, TextPool.Length - 1],
                Gen.Int[1, 65535],
                (mode, source, haptics, xr, haptic, text, port) =>
                {
                    var config = new SimulatorConfig
                    {
                        RuntimeMode = RawModes[mode],
                        InputSource = RawInputSources[source]
                    };
                    config.Haptics.Enabled = haptics;
                    config.Bus.PubPort = port;
                    config.Assessment.DatabasePath = TextPool[text];
                    return new ResolutionCase(config, (ProbeKind)xr, (ProbeKind)haptic);
                });

        /// <summary>覆盖全部段的随机配置对象；数值一律取在解析侧接受的域内，使往返可判定。</summary>
        private static Gen<SimulatorConfig> ConfigCaseGen() =>
            Gen.Select(
                Gen.Select(Gen.Int[0, RawModes.Length - 1], Gen.Int[0, RawInputSources.Length - 1], Gen.Bool,
                    (m, s, h) => (Mode: m, Source: s, Haptics: h)),
                Gen.Select(Gen.Int[1, 65535], Gen.Int[1, 65535], Gen.Int[0, TextPool.Length - 1],
                    (pub, pull, host) => (Pub: pub, Pull: pull, Host: host)),
                Gen.Select(Gen.Int[0, TextPool.Length - 1], Gen.Int[0, TextPool.Length - 1],
                    Gen.Int[1, 1_000_000],
                    (db, backup, contrast) => (Db: db, Backup: backup, Contrast: contrast)),
                Gen.Select(Gen.Int[1, 1000], Gen.Int[0, 20], Gen.Int[1, 1_000_000], Gen.Int[1, 1_000_000],
                    (hz, skip, snapshot, divergence) =>
                        (Hz: hz, Skip: skip, Snapshot: snapshot, Divergence: divergence)),
                Gen.Select(Gen.Int[0, 1_000_000], Gen.Int[0, 1_000_000], Gen.Int[0, 1_000_000],
                    Gen.Int[0, 1_000_000],
                    (wheel, advance, rotate, dz) =>
                        (Wheel: wheel, Advance: advance, Rotate: rotate, Dz: dz)),
                Gen.Select(Gen.Int[0, 1_000_000], Gen.Int[0, 1_000_000], Gen.Int[0, 1_000_000],
                    Gen.Int[1, 1_000_000],
                    (dtheta, muLumen, muMetal, decay) =>
                        (Dtheta: dtheta, MuLumen: muLumen, MuMetal: muMetal, Decay: decay)),
                Gen.Select(Gen.Int[0, TextPool.Length - 1], Gen.Int[0, TextPool.Length - 1],
                    Gen.Int[0, 4], Gen.Int[1, 5000],
                    (chord, logDir, selectCount, force) =>
                        (Chord: chord, LogDir: logDir, SelectCount: selectCount, Force: force)),
                (mode, bus, assessment, physics, mouse, dsa, misc) =>
                    BuildConfig(mode, bus, assessment, physics, mouse, dsa, misc));

        private static SimulatorConfig BuildConfig(
            (int Mode, int Source, bool Haptics) mode,
            (int Pub, int Pull, int Host) bus,
            (int Db, int Backup, int Contrast) assessment,
            (int Hz, int Skip, int Snapshot, int Divergence) physics,
            (int Wheel, int Advance, int Rotate, int Dz) mouse,
            (int Dtheta, int MuLumen, int MuMetal, int Decay) dsa,
            (int Chord, int LogDir, int SelectCount, int Force) misc)
        {
            var config = new SimulatorConfig
            {
                RuntimeMode = RawModes[mode.Mode],
                InputSource = RawInputSources[mode.Source]
            };

            config.Bus.Host = NonBlank(TextPool[bus.Host], BusSection.DefaultHost);
            config.Bus.PubPort = bus.Pub;
            config.Bus.PullPort = bus.Pull;

            config.Assessment.DatabasePath = NonBlank(TextPool[assessment.Db], AssessmentSection.DefaultDatabasePath);
            config.Assessment.BackupDir = NonBlank(TextPool[assessment.Backup], AssessmentSection.DefaultBackupDir);
            config.Assessment.ContrastMlPerInjection = assessment.Contrast / 1000.0;

            config.Physics.TargetHz = physics.Hz;
            config.Physics.MaxSkipTicks = physics.Skip;
            config.Physics.SnapshotIntervalS = physics.Snapshot / 1000.0;
            config.Physics.DivergenceSpeedMs = physics.Divergence / 1000.0;

            config.Haptics.Enabled = mode.Haptics;
            config.Haptics.MaxForceN = misc.Force / 100.0;
            config.Haptics.UpdateHz = 1000;

            config.Mouse.WheelStepMm = mouse.Wheel / 1000.0;
            config.Mouse.DragAdvanceMmPerPx = mouse.Advance / 1000.0;
            config.Mouse.DragRotateDegPerPx = mouse.Rotate / 1000.0;

            config.Deadzone.DzMm = mouse.Dz / 1000.0;
            config.Deadzone.DthetaDeg = dsa.Dtheta / 1000.0;

            config.Dsa.MuLumen = dsa.MuLumen / 1000.0;
            config.Dsa.MuMetal = dsa.MuMetal / 1000.0;
            config.Dsa.BackgroundBrightness = dsa.MuMetal / 1_000_000.0;
            config.Dsa.ContrastDecayS = dsa.Decay / 1000.0;

            // 绑定段：数字键 → 器械标识，键与目标均非空，使往返可判定（Req 21.2）。
            for (var i = 0; i < misc.SelectCount; i++)
            {
                config.Bindings.SelectInstrument[(i + 1).ToString()] = "dev_" + i;
            }

            var chord = NonBlank(TextPool[misc.Chord], "F2");
            config.Bindings.ToggleFluoroscopy = chord;
            config.Bindings.HelpOverlay = chord;

            var logDir = NonBlank(TextPool[misc.LogDir], "logs");
            config.Logging.Dir = logDir;
            config.Logging.SimPrefix = "sim";
            config.Logging.ClientPrefix = "client";
            return config;
        }

        /// <summary>全空白字符串在解析侧会回落到默认值，故写入配置对象前先归一，保持往返可判定。</summary>
        private static string NonBlank(string candidate, string fallback) =>
            string.IsNullOrWhiteSpace(candidate) ? fallback : candidate;

        /// <summary>任意 YAML 文本：合法块/流映射、非法缩进、序列、重复键、乱码、空文档。</summary>
        private static Gen<YamlCase> YamlCaseGen() =>
            Gen.Select(
                Gen.Int[0, RawModes.Length - 1],
                Gen.Int[0, RawInputSources.Length - 1],
                Gen.Bool,
                Gen.Int[0, 3],
                Gen.Int[0, 3],
                Gen.Int[0, 6],
                (mode, source, haptics, xr, haptic, shape) =>
                    new YamlCase(BuildYaml(RawModes[mode], RawInputSources[source], haptics, shape),
                        (ProbeKind)xr, (ProbeKind)haptic, shape));

        private static string BuildYaml(string? mode, string? source, bool haptics, int shape)
        {
            var modeLine = mode == null ? string.Empty : "runtime_mode: " + YamlLite.Quote(mode) + "\n";
            var sourceLine = source == null ? string.Empty : "input_source: " + YamlLite.Quote(source) + "\n";
            var hapticsBlock = "haptics:\n  enabled: " + (haptics ? "true" : "false") + "\n";

            switch (shape)
            {
                case 0: // 块映射
                    return modeLine + sourceLine + "bus:\n  pub_port: 5555\n  pull_port: 5556\n" + hapticsBlock;
                case 1: // 流映射
                    return modeLine + sourceLine + "bus: { host: 0.0.0.0, pub_port: 6001, pull_port: 6002 }\n" +
                           "haptics: { enabled: " + (haptics ? "true" : "false") + " }\n";
                case 2: // 字段级非法值（端口越界、数值乱码）
                    return modeLine + sourceLine + "bus:\n  pub_port: 70000\n  pull_port: nope\n" +
                           "physics:\n  target_hz: -5\n" + hapticsBlock;
                case 3: // 结构性非法：制表符缩进
                    return modeLine + "bus:\n\tpub_port: 5555\n";
                case 4: // 结构性非法：序列
                    return modeLine + sourceLine + "bindings:\n  - F1\n";
                case 5: // 结构性非法：重复键
                    return "runtime_mode: desktop\nruntime_mode: vr\n" + sourceLine;
                default: // 空文档 / 纯注释
                    return "# 全部字段缺失\n\n";
            }
        }

        // ------------------------------------------------------------------
        // 生成的用例（ToString 供反例打印）
        // ------------------------------------------------------------------
        private sealed class ResolutionCase
        {
            public ResolutionCase(SimulatorConfig config, ProbeKind xr, ProbeKind haptic)
            {
                Config = config;
                Xr = xr;
                Haptic = haptic;
            }

            public SimulatorConfig Config { get; }

            public ProbeKind Xr { get; }

            public ProbeKind Haptic { get; }

            public string? RawMode => Config.RuntimeMode;

            public string? RawInputSource => Config.InputSource;

            public bool HapticsEnabled => Config.Haptics.Enabled;

            public override string ToString() =>
                $"mode={Show(RawMode)} input_source={Show(RawInputSource)} haptics={HapticsEnabled} " +
                $"xr={Xr} haptic={Haptic}";
        }

        private sealed class YamlCase
        {
            public YamlCase(string yaml, ProbeKind xr, ProbeKind haptic, int shape)
            {
                Yaml = yaml;
                Xr = xr;
                Haptic = haptic;
                Shape = shape;
            }

            public string Yaml { get; }

            public ProbeKind Xr { get; }

            public ProbeKind Haptic { get; }

            public int Shape { get; }

            public override string ToString() =>
                $"shape={Shape} xr={Xr} haptic={Haptic} yaml=<<{Yaml.Replace("\n", "\\n")}>>";
        }

        private static string Show(string? raw) =>
            raw == null ? "<missing>" : "'" + raw.Replace("\n", "\\n") + "'";

        /// <summary>错误目录中与模式解析相关的全部错误码：警告集合不得出现目录外的码。</summary>
        private static readonly IReadOnlyList<string> KnownWarningCodes =
            new[] { ModeWarningCodes.VrDeviceMissing, ModeWarningCodes.HapticDeviceMissing };
    }
}
