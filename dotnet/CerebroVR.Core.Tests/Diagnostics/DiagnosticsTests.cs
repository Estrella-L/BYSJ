using System;
using System.Collections.Generic;
using System.IO;
using CerebroVR.Core.Diagnostics;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Diagnostics
{
    [TestFixture]
    public sealed class DisclaimerTests
    {
        [Test]
        public void Banner_ContainsTeachingOnlyDisclaimer()
        {
            var banner = Disclaimer.BuildBanner();

            Assert.That(banner, Does.Contain("仅供教学与研究"));
            Assert.That(banner, Does.Contain("不能替代真实临床训练与临床决策"));
            Assert.That(banner, Does.Contain(Disclaimer.ProductName));
        }

        [Test]
        public void Banner_ReportsEffectiveModeAndInputSource()
        {
            var banner = Disclaimer.BuildBanner("vr", "vr_controller");

            Assert.That(banner, Does.Contain("runtime_mode = vr"));
            Assert.That(banner, Does.Contain("input_source = vr_controller"));
        }

        [TestCase(0)]
        [TestCase(40)]
        [TestCase(72)]
        [TestCase(120)]
        public void Banner_LinesNeverExceedRequestedWidth(int width)
        {
            var effective = Math.Max(width, Disclaimer.MinWidth);

            foreach (var line in Disclaimer.BuildBanner("desktop", "keyboard_mouse", width)
                         .Split('\n'))
            {
                Assert.That(DisplayWidth(line), Is.EqualTo(effective));
            }
        }

        private static int DisplayWidth(string line)
        {
            var width = 0;
            foreach (var ch in line)
            {
                var code = (int)ch;
                var wide = (code >= 0x1100 && code <= 0x115F)
                           || (code >= 0x2E80 && code <= 0xA4CF)
                           || (code >= 0xAC00 && code <= 0xD7A3)
                           || (code >= 0xF900 && code <= 0xFAFF)
                           || (code >= 0xFE30 && code <= 0xFE6F)
                           || (code >= 0xFF00 && code <= 0xFF60)
                           || (code >= 0xFFE0 && code <= 0xFFE6);
                width += wide ? 2 : 1;
            }

            return width;
        }
    }

    [TestFixture]
    public sealed class JsonlLoggerTests
    {
        private string _dir = string.Empty;

        [SetUp]
        public void SetUp()
        {
            _dir = Path.Combine(Path.GetTempPath(), "cerebro-logs-" + Guid.NewGuid().ToString("N"));
        }

        [TearDown]
        public void TearDown()
        {
            if (Directory.Exists(_dir))
            {
                Directory.Delete(_dir, recursive: true);
            }
        }

        [Test]
        public void Log_WritesOneJsonLinePerEventWithRequiredFields()
        {
            var logger = new JsonlLogger("client", _dir);

            logger.Log("bus_peer_silent", Severity.Warning,
                new Dictionary<string, object?> { ["silent_s"] = 2.5, ["topic"] = "state.instruments" });
            var second = logger.Log("bus_stream_gap", Severity.Error,
                new Dictionary<string, object?> { ["expected_seq"] = 41, ["received_seq"] = 43 });

            var file = logger.PathFor(DateTime.Now);
            var lines = File.ReadAllLines(file);

            Assert.That(lines.Length, Is.EqualTo(2));
            Assert.That(lines[1], Is.EqualTo(second));
            foreach (var line in lines)
            {
                Assert.That(line, Does.Contain("\"ts\":"));
                Assert.That(line, Does.Contain("\"code\":"));
                Assert.That(line, Does.Contain("\"severity\":"));
                Assert.That(line, Does.Contain("\"context\":"));
            }

            Assert.That(lines[0], Does.Contain("\"code\":\"bus_peer_silent\""));
            Assert.That(lines[0], Does.Contain("\"severity\":\"warning\""));
            Assert.That(lines[1], Does.Contain("\"expected_seq\":41"));
        }

        [Test]
        public void Log_RejectsEmptyErrorCode()
        {
            var logger = new JsonlLogger("client", _dir);

            Assert.Throws<ArgumentException>(() => logger.Log("  "));
        }
    }
}
