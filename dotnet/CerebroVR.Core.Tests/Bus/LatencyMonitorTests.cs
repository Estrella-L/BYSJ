using CerebroVR.Core.Bus;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Bus
{
    [TestFixture]
    public sealed class LatencyMonitorTests
    {
        private const long Ms = 1_000_000L;

        [Test]
        public void Record_WithInjectedClock_UsesLocalReceiveMinusTWall()
        {
            var now = 1_000_000_000L;
            var monitor = new LatencyMonitor(8, () => now);

            now = 1_000_000_000L + (3 * Ms);
            var latency = monitor.Record(1_000_000_000L);

            Assert.That(latency, Is.EqualTo(3 * Ms));
            Assert.That(monitor.LastLatencyMs, Is.EqualTo(3.0).Within(1e-9));
            Assert.That(monitor.MedianMs, Is.EqualTo(3.0).Within(1e-9));
            Assert.That(monitor.SampleCount, Is.EqualTo(1));
        }

        [Test]
        public void MedianNs_OddAndEvenSampleCounts()
        {
            var monitor = new LatencyMonitor(16);

            monitor.Record(0L, 1 * Ms);
            monitor.Record(0L, 5 * Ms);
            monitor.Record(0L, 3 * Ms);
            Assert.That(monitor.MedianNs, Is.EqualTo(3 * Ms));

            monitor.Record(0L, 9 * Ms);
            Assert.That(monitor.MedianNs, Is.EqualTo(4 * Ms));   // (3+5)/2
            Assert.That(monitor.MaxNs, Is.EqualTo(9 * Ms));
        }

        [Test]
        public void Window_SlidesAndForgetsOldSamples()
        {
            var monitor = new LatencyMonitor(3);

            monitor.Record(0L, 100 * Ms);
            monitor.Record(0L, 100 * Ms);
            monitor.Record(0L, 100 * Ms);
            Assert.That(monitor.MedianNs, Is.EqualTo(100 * Ms));

            monitor.Record(0L, 1 * Ms);
            monitor.Record(0L, 1 * Ms);
            monitor.Record(0L, 2 * Ms);

            Assert.That(monitor.SampleCount, Is.EqualTo(3));
            Assert.That(monitor.TotalSamples, Is.EqualTo(6));
            Assert.That(monitor.MedianNs, Is.EqualTo(1 * Ms));
        }

        [Test]
        public void Record_ClockSkewProducingNegativeLatency_IsClampedToZero()
        {
            var monitor = new LatencyMonitor(4);

            var latency = monitor.Record(5_000_000_000L, 4_000_000_000L);

            Assert.That(latency, Is.EqualTo(0L));
            Assert.That(monitor.MedianNs, Is.EqualTo(0L));
        }

        [Test]
        public void Record_EnvelopeOverloads_ReadTWallNsFromHeader()
        {
            var monitor = new LatencyMonitor(4);
            var header = new EnvelopeHeader { Type = BusTopics.StateInstruments, TWallNs = 10 * Ms };
            var envelope = new Envelope<InstrumentStateFrame> { TWallNs = 10 * Ms };

            Assert.That(monitor.Record(header, 12 * Ms), Is.EqualTo(2 * Ms));
            Assert.That(monitor.Record(envelope), Is.GreaterThanOrEqualTo(0L));
            Assert.That(monitor.SampleCount, Is.EqualTo(2));
        }

        [Test]
        public void MeetsBudget_ComparesMedianAgainstFiveMilliseconds()
        {
            var monitor = new LatencyMonitor(8);
            Assert.That(monitor.MeetsBudget(), Is.True);           // 无样本视为满足

            for (var i = 0; i < 5; i++)
            {
                monitor.Record(0L, 2 * Ms);
            }

            Assert.That(monitor.MeetsBudget(), Is.True);

            for (var i = 0; i < 5; i++)
            {
                monitor.Record(0L, 40 * Ms);
            }

            Assert.That(monitor.MeetsBudget(), Is.False);
            Assert.That(monitor.MeetsBudget(50.0), Is.True);
        }

        [Test]
        public void Reset_ClearsWindow()
        {
            var monitor = new LatencyMonitor(4);
            monitor.Record(0L, 7 * Ms);
            monitor.Reset();

            Assert.That(monitor.SampleCount, Is.EqualTo(0));
            Assert.That(monitor.TotalSamples, Is.EqualTo(0));
            Assert.That(monitor.MedianNs, Is.EqualTo(0L));
            Assert.That(monitor.LastLatencyNs, Is.EqualTo(0L));
        }

        [Test]
        public void DefaultClock_IsUnixEpochNanosecondsLikePythonTimeNs()
        {
            var before = LatencyMonitor.SystemNowNs();
            var monitor = new LatencyMonitor();

            var latency = monitor.Record(before);

            Assert.That(before, Is.GreaterThan(1_600_000_000_000_000_000L));  // 2020 年之后
            Assert.That(latency, Is.GreaterThanOrEqualTo(0L));
            Assert.That(latency, Is.LessThan(5_000_000_000L));
        }
    }
}
