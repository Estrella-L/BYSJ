using System;
using System.IO;
using CerebroVR.Core.Config;
using CerebroVR.Core.Diagnostics;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Config
{
    /// <summary>
    /// 模式与输入源解析的示例测试：流程图各分支各一例，硬件在位与缺位由
    /// <see cref="FakeXrRuntime"/> / <see cref="FakeHapticDevice"/> 驱动
    /// （Req 7.3、7.7、9.3、9.4、16.3、16.4、21.1）。
    /// </summary>
    [TestFixture]
    public sealed class ModeResolverTests
    {
        private static SimulatorConfig Config(string? mode, string? inputSource, bool haptics = false)
        {
            var config = new SimulatorConfig { RuntimeMode = mode, InputSource = inputSource };
            config.Haptics.Enabled = haptics;
            return config;
        }

        [Test]
        public void Desktop_KeyboardMouse_NoDevices_ResolvesWithoutWarnings()
        {
            var resolution = ModeResolver.Resolve(Config("desktop", "keyboard_mouse"),
                FakeXrRuntime.Missing, FakeHapticDevice.Missing);

            Assert.That(resolution.EffectiveMode, Is.EqualTo("desktop"));
            Assert.That(resolution.EffectiveInputSource, Is.EqualTo("keyboard_mouse"));
            Assert.That(resolution.Warnings, Is.Empty);
            Assert.That(resolution.HapticsEnabled, Is.False);
        }

        [TestCase((string?)null)]
        [TestCase("")]
        [TestCase("holodeck")]
        [TestCase("VR")]
        [TestCase("Desktop")]
        public void MissingOrIllegalRuntimeMode_ResolvesToDesktop(string? raw)
        {
            var resolution = ModeResolver.Resolve(Config(raw, "keyboard_mouse"),
                FakeXrRuntime.Present, FakeHapticDevice.Present);

            Assert.That(ModeResolver.NormalizeMode(raw), Is.EqualTo("desktop"));
            Assert.That(resolution.RequestedMode, Is.EqualTo("desktop"));
            Assert.That(resolution.EffectiveMode, Is.EqualTo("desktop"));
            // 未请求 vr 时不产生 vr_device_missing（Req 7.7 只在请求 vr 时触发）
            Assert.That(resolution.HasWarning(ModeWarningCodes.VrDeviceMissing), Is.False);
        }

        [TestCase((string?)null)]
        [TestCase("")]
        [TestCase("foot_pedal")]
        [TestCase("Keyboard_Mouse")]
        [TestCase("replay")]
        public void MissingOrIllegalInputSource_ResolvesToKeyboardMouse(string? raw)
        {
            var resolution = ModeResolver.Resolve(Config("desktop", raw),
                FakeXrRuntime.Missing, FakeHapticDevice.Present);

            Assert.That(ModeResolver.NormalizeInputSource(raw), Is.EqualTo("keyboard_mouse"));
            Assert.That(resolution.RequestedInputSource, Is.EqualTo("keyboard_mouse"));
            Assert.That(resolution.EffectiveInputSource, Is.EqualTo("keyboard_mouse"));
            Assert.That(resolution.Warnings, Is.Empty);
        }

        [Test]
        public void VrRequestedWithHeadset_KeepsVrModeAndVrController()
        {
            var xr = FakeXrRuntime.Present;

            var resolution = ModeResolver.Resolve(Config("vr", "vr_controller"), xr, FakeHapticDevice.Missing);

            Assert.That(resolution.EffectiveMode, Is.EqualTo("vr"));
            Assert.That(resolution.EffectiveInputSource, Is.EqualTo("vr_controller"));
            Assert.That(resolution.Warnings, Is.Empty);
            Assert.That(xr.ProbeCount, Is.GreaterThan(0), "解析必须真正探测硬件在位");
        }

        [Test]
        public void VrRequestedWithoutHeadset_WarnsVrDeviceMissingAndFallsBackToDesktop()
        {
            var resolution = ModeResolver.Resolve(Config("vr", "keyboard_mouse"),
                FakeXrRuntime.Missing, FakeHapticDevice.Missing);

            Assert.That(resolution.EffectiveMode, Is.EqualTo("desktop"));
            Assert.That(resolution.ModeFellBack, Is.True);
            Assert.That(resolution.HasWarning(ModeWarningCodes.VrDeviceMissing), Is.True);
            Assert.That(resolution.Warnings[0].Message, Does.Contain("桌面模式"));
            Assert.That(resolution.EffectiveInputSource, Is.EqualTo("keyboard_mouse"));
        }

        [Test]
        public void VrControllerInDesktopMode_FallsBackToKeyboardMouse()
        {
            var resolution = ModeResolver.Resolve(Config("desktop", "vr_controller"),
                FakeXrRuntime.Present, FakeHapticDevice.Present);

            Assert.That(resolution.EffectiveMode, Is.EqualTo("desktop"));
            Assert.That(resolution.EffectiveInputSource, Is.EqualTo("keyboard_mouse"));
            Assert.That(resolution.InputSourceFellBack, Is.True);
            Assert.That(resolution.HasWarning(ModeWarningCodes.VrDeviceMissing), Is.True);
        }

        [Test]
        public void TouchHapticWithoutDevice_WarnsHapticDeviceMissingAndFallsBackToModeDefault()
        {
            var desktop = ModeResolver.Resolve(Config("desktop", "touch_haptic", haptics: true),
                FakeXrRuntime.Missing, FakeHapticDevice.Missing);

            Assert.That(desktop.EffectiveInputSource, Is.EqualTo("keyboard_mouse"));
            Assert.That(desktop.HasWarning(ModeWarningCodes.HapticDeviceMissing), Is.True);
            Assert.That(desktop.HapticsEnabled, Is.False);

            var vr = ModeResolver.Resolve(Config("vr", "touch_haptic", haptics: true),
                FakeXrRuntime.Present, FakeHapticDevice.Missing);

            // vr 模式的默认输入源是 vr_controller（Req 9.4「当前 Runtime_Mode 的默认输入源」）
            Assert.That(vr.EffectiveMode, Is.EqualTo("vr"));
            Assert.That(vr.EffectiveInputSource, Is.EqualTo("vr_controller"));
            Assert.That(vr.HasWarning(ModeWarningCodes.HapticDeviceMissing), Is.True);
        }

        [Test]
        public void TouchHapticWithDevice_StaysSelected()
        {
            var resolution = ModeResolver.Resolve(Config("desktop", "touch_haptic", haptics: true),
                FakeXrRuntime.Missing, FakeHapticDevice.Present);

            Assert.That(resolution.EffectiveInputSource, Is.EqualTo("touch_haptic"));
            Assert.That(resolution.HapticsEnabled, Is.True);
            Assert.That(resolution.Warnings, Is.Empty);
        }

        [Test]
        public void HapticsEnabledWithoutDevice_WarnsAndDisablesForceOutput()
        {
            var resolution = ModeResolver.Resolve(Config("desktop", "keyboard_mouse", haptics: true),
                FakeXrRuntime.Missing, FakeHapticDevice.Missing);

            Assert.That(resolution.HasWarning(ModeWarningCodes.HapticDeviceMissing), Is.True);
            Assert.That(resolution.HapticsEnabled, Is.False);
            // 力反馈缺位不影响桌面鼠标键盘操控完整可用（Req 9.6、21.1）
            Assert.That(resolution.EffectiveInputSource, Is.EqualTo("keyboard_mouse"));
        }

        [Test]
        public void SelectedInputSource_IsAlwaysAvailable()
        {
            foreach (var mode in new string?[] { null, "desktop", "vr", "garbage" })
            {
                foreach (var source in new string?[] { null, "keyboard_mouse", "vr_controller", "touch_haptic", "??" })
                {
                    foreach (var xrPresent in new[] { false, true })
                    {
                        foreach (var hapticPresent in new[] { false, true })
                        {
                            var resolution = ModeResolver.Resolve(Config(mode, source),
                                new FakeXrRuntime(xrPresent), new FakeHapticDevice(hapticPresent));

                            Assert.That(ModeResolver.IsInputSourceAvailable(resolution.EffectiveInputSource,
                                    resolution.EffectiveMode, new FakeXrRuntime(xrPresent),
                                    new FakeHapticDevice(hapticPresent)), Is.True,
                                $"mode={mode}, source={source}, xr={xrPresent}, haptic={hapticPresent}");
                        }
                    }
                }
            }
        }

        [Test]
        public void ProbeThrowing_IsTreatedAsDeviceMissing()
        {
            var resolution = ModeResolver.Resolve(Config("vr", "vr_controller"),
                new ThrowingXrRuntime(), FakeHapticDevice.Missing);

            Assert.That(resolution.EffectiveMode, Is.EqualTo("desktop"));
            Assert.That(resolution.EffectiveInputSource, Is.EqualTo("keyboard_mouse"));
            Assert.That(resolution.HasWarning(ModeWarningCodes.VrDeviceMissing), Is.True);
        }

        [Test]
        public void NullConfigAndNullProbes_StillResolve()
        {
            var resolution = ModeResolver.Resolve(null);

            Assert.That(resolution.EffectiveMode, Is.EqualTo("desktop"));
            Assert.That(resolution.EffectiveInputSource, Is.EqualTo("keyboard_mouse"));
            Assert.That(resolution.Warnings, Is.Empty);
        }

        [Test]
        public void ResolveFromFile_MissingFile_UsesFactoryDefaults()
        {
            var resolution = ModeResolver.ResolveFromFile(
                Path.Combine(Path.GetTempPath(), "cerebro-missing-" + Guid.NewGuid().ToString("N") + ".yaml"),
                FakeXrRuntime.Missing, FakeHapticDevice.Missing);

            Assert.That(resolution.EffectiveMode, Is.EqualTo("desktop"));
            Assert.That(resolution.EffectiveInputSource, Is.EqualTo("keyboard_mouse"));
        }

        [Test]
        public void LogTo_WritesOneWarningLinePerFallback()
        {
            var dir = Path.Combine(Path.GetTempPath(), "cerebro-mode-" + Guid.NewGuid().ToString("N"));
            try
            {
                var logger = new JsonlLogger("client", dir);
                var resolution = ModeResolver.Resolve(Config("vr", "touch_haptic", haptics: true),
                    FakeXrRuntime.Missing, FakeHapticDevice.Missing);

                var lines = resolution.LogTo(logger);

                Assert.That(lines.Count, Is.EqualTo(resolution.Warnings.Count));
                var written = File.ReadAllLines(logger.PathFor(DateTime.Now));
                Assert.That(written.Length, Is.EqualTo(resolution.Warnings.Count));
                Assert.That(string.Join("\n", written), Does.Contain("\"code\":\"vr_device_missing\""));
                Assert.That(string.Join("\n", written), Does.Contain("\"code\":\"haptic_device_missing\""));
                Assert.That(written[0], Does.Contain("\"severity\":\"warning\""));
                Assert.That(written[0], Does.Contain("\"effective_mode\":\"desktop\""));
            }
            finally
            {
                if (Directory.Exists(dir))
                {
                    Directory.Delete(dir, recursive: true);
                }
            }
        }
    }
}
