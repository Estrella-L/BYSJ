using System;

namespace CerebroVR.Core.Bus
{
    /// <summary>
    /// Message_Bus 端到端延迟统计（Req 6.5、14.9；design.md <c>DiagnosticsOverlay</c>）。
    ///
    /// 每条消息记录一次「本机接收时刻 − 发布端 <c>t_wall_ns</c>」，在固定容量的滑动窗口内取中位数
    /// 供诊断叠加层显示。两端同为本机墙钟（Python 侧 <c>time.time_ns()</c>，即 Unix epoch 纳秒），
    /// 因此差值即端到端延迟；出现负值时视为时钟抖动，截断为 0。
    ///
    /// 时钟通过构造函数注入，测试可用确定性时钟驱动；纯逻辑、无 UnityEngine 与 NetMQ 依赖。
    /// </summary>
    public sealed class LatencyMonitor
    {
        /// <summary>默认窗口大小（60 Hz 下约 2 s 的消息量）。</summary>
        public const int DefaultWindowSize = 120;

        /// <summary>Req 6.5 规定的延迟中位数上限，ms。</summary>
        public const double BudgetMs = 5.0;

        private static readonly DateTime UnixEpochUtc = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc);

        private readonly long[] _window;
        private readonly long[] _scratch;
        private readonly Func<long> _clockNs;
        private int _next;

        /// <param name="windowSize">滑动窗口容量，&lt;1 时回落到 <see cref="DefaultWindowSize"/>。</param>
        /// <param name="clockNs">本机接收时刻（Unix epoch 纳秒）；null 时使用系统墙钟。</param>
        public LatencyMonitor(int windowSize = DefaultWindowSize, Func<long>? clockNs = null)
        {
            WindowSize = windowSize < 1 ? DefaultWindowSize : windowSize;
            _window = new long[WindowSize];
            _scratch = new long[WindowSize];
            _clockNs = clockNs ?? SystemNowNs;
        }

        /// <summary>滑动窗口容量。</summary>
        public int WindowSize { get; }

        /// <summary>当前窗口内的样本数（上限为 <see cref="WindowSize"/>）。</summary>
        public int SampleCount { get; private set; }

        /// <summary>累计记录过的样本总数（含被挤出窗口的）。</summary>
        public long TotalSamples { get; private set; }

        /// <summary>最近一次样本的延迟，ns；无样本时为 0。</summary>
        public long LastLatencyNs { get; private set; }

        /// <summary>本机墙钟（Unix epoch 纳秒），与 Python 侧 <c>time.time_ns()</c> 同基准。</summary>
        public static long SystemNowNs() => (DateTime.UtcNow - UnixEpochUtc).Ticks * 100L;

        /// <summary>记录一条消息：延迟 = 注入时钟当前值 − <paramref name="tWallNs"/>，返回该延迟（ns）。</summary>
        public long Record(long tWallNs) => Record(tWallNs, _clockNs());

        /// <summary>记录一条消息，显式给出本机接收时刻（ns）。返回本次延迟（ns，已截断为非负）。</summary>
        public long Record(long tWallNs, long localReceiveNs)
        {
            var latency = localReceiveNs - tWallNs;
            if (latency < 0L)
            {
                latency = 0L;      // 时钟抖动/乱序：不产生负延迟
            }

            _window[_next] = latency;
            _next = (_next + 1) % WindowSize;
            if (SampleCount < WindowSize)
            {
                SampleCount++;
            }

            TotalSamples++;
            LastLatencyNs = latency;
            return latency;
        }

        /// <summary>记录一条已解出信封头的消息。</summary>
        public long Record(EnvelopeHeader header) =>
            header == null ? 0L : Record(header.TWallNs);

        /// <summary>记录一条已解出信封头的消息，显式给出本机接收时刻。</summary>
        public long Record(EnvelopeHeader header, long localReceiveNs) =>
            header == null ? 0L : Record(header.TWallNs, localReceiveNs);

        /// <summary>记录一条完整信封。</summary>
        public long Record<TPayload>(Envelope<TPayload> envelope) =>
            envelope == null ? 0L : Record(envelope.TWallNs);

        /// <summary>滑动窗口中位数，ns；无样本时为 0。偶数样本取中间两值的均值（向下取整）。</summary>
        public long MedianNs
        {
            get
            {
                if (SampleCount == 0)
                {
                    return 0L;
                }

                Array.Copy(_window, _scratch, SampleCount);
                Array.Sort(_scratch, 0, SampleCount);

                var mid = SampleCount / 2;
                if ((SampleCount & 1) == 1)
                {
                    return _scratch[mid];
                }

                // 先取半再相加，避免两个大值相加溢出。
                var lo = _scratch[mid - 1];
                var hi = _scratch[mid];
                return lo + ((hi - lo) / 2L);
            }
        }

        /// <summary>滑动窗口中位数，ms。</summary>
        public double MedianMs => MedianNs / 1_000_000.0;

        /// <summary>最近一次样本延迟，ms。</summary>
        public double LastLatencyMs => LastLatencyNs / 1_000_000.0;

        /// <summary>窗口内最大延迟，ns；无样本时为 0。</summary>
        public long MaxNs
        {
            get
            {
                var max = 0L;
                for (var i = 0; i < SampleCount; i++)
                {
                    if (_window[i] > max)
                    {
                        max = _window[i];
                    }
                }

                return max;
            }
        }

        /// <summary>中位数是否满足给定预算（默认 Req 6.5 的 5 ms）。无样本时视为满足。</summary>
        public bool MeetsBudget(double budgetMs = BudgetMs) =>
            SampleCount == 0 || MedianMs <= budgetMs;

        /// <summary>清空窗口（重新装载 Session 或重连总线时调用）。</summary>
        public void Reset()
        {
            Array.Clear(_window, 0, _window.Length);
            SampleCount = 0;
            TotalSamples = 0;
            LastLatencyNs = 0L;
            _next = 0;
        }
    }
}
