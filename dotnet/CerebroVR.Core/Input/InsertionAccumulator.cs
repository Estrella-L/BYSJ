using CerebroVR.Core.Bus;

namespace CerebroVR.Core.Input
{
    /// <summary>
    /// 输入归一化的唯一收口点（design.md 第 3 层 <c>InsertionAccumulator</c>）：死区过滤、原点与长度截断、
    /// 事件字段补齐、时间戳单调。纯逻辑、无硬件与 UnityEngine 依赖，可在 <c>dotnet test</c> 下直接驱动。
    ///
    /// 规则（Req 8.5、21.9、21.10）：
    /// 1. 非有限输入（NaN / ±∞）视为 0；
    /// 2. |dz| 与 |dtheta| 同时低于死区 → 不发事件；
    /// 3. <c>InsertionMm + dz</c> 截断到 [0, 器械长度]，实际生效的 dz 为截断后差值；
    /// 4. 截断后生效 dz 为 0 且旋转量低于死区 → 不发事件（达到原点后不再产生回撤事件）；
    /// 5. 事件 <c>timestamp</c> 取 <c>max(入参, 上次发出值)</c>，因而单调不减。
    /// </summary>
    public sealed class InsertionAccumulator
    {
        private readonly InputConfig _config;

        public InsertionAccumulator(string deviceId, string sourceId, float instrumentLengthMm,
            InputConfig? config = null)
        {
            DeviceId = string.IsNullOrEmpty(deviceId) ? InputConfig.DefaultGuidewireId : deviceId;
            SourceId = string.IsNullOrEmpty(sourceId) ? MessageEnums.SourceIds[0] : sourceId;
            _config = (config ?? new InputConfig()).Sanitized();
            InstrumentLengthMm = IsFinite(instrumentLengthMm) && instrumentLengthMm > 0f
                ? instrumentLengthMm
                : _config.DefaultInstrumentLengthMm;
        }

        /// <summary>目标 Instrument 的 <c>instrument_id</c>，写入事件的 <c>device_id</c>。</summary>
        public string DeviceId { get; }

        /// <summary>输入源标识，写入事件的 <c>source_id</c>。</summary>
        public string SourceId { get; }

        /// <summary>本器械的可插入长度上限，mm。</summary>
        public float InstrumentLengthMm { get; }

        /// <summary>相对初始原点的累计插入长度，恒落在 [0, <see cref="InstrumentLengthMm"/>]（Req 21.9）。</summary>
        public float InsertionMm { get; private set; }

        /// <summary>累计绕长轴旋转量，度（不截断，仅用于核对 Σdtheta）。</summary>
        public float RotationDeg { get; private set; }

        /// <summary>最近一次发出事件的时间戳，初值 0。</summary>
        public double LastTimestamp { get; private set; }

        /// <summary>已发出的事件数。</summary>
        public int EmittedCount { get; private set; }

        /// <summary>沿用上次时间戳的归一化（时间源缺失时使用）。</summary>
        public InsertionEvent? Accumulate(float rawDzMm, float rawDthetaDeg) =>
            Accumulate(rawDzMm, rawDthetaDeg, LastTimestamp);

        /// <summary>归一化一次原始增量；返回 null 表示本次输入被死区或原点截断吞掉。</summary>
        public InsertionEvent? Accumulate(float rawDzMm, float rawDthetaDeg, double timestamp)
        {
            var dz = Finite(rawDzMm);
            var dtheta = Finite(rawDthetaDeg);

            // 规则 2：双通道同时低于死区。
            if (Abs(dz) < _config.DzDeadzoneMm && Abs(dtheta) < _config.DthetaDeadzoneDeg)
            {
                return null;
            }

            // 规则 3：原点与长度截断。
            var target = InsertionMm + dz;
            if (target < 0f)
            {
                target = 0f;
            }
            else if (target > InstrumentLengthMm)
            {
                target = InstrumentLengthMm;
            }

            var effectiveDz = target - InsertionMm;

            // 规则 4：截断后无位移且无有效旋转 → 不发事件。
            if (effectiveDz == 0f && Abs(dtheta) < _config.DthetaDeadzoneDeg)
            {
                return null;
            }

            InsertionMm = target;
            RotationDeg += dtheta;
            LastTimestamp = timestamp > LastTimestamp ? timestamp : LastTimestamp;  // 规则 5
            EmittedCount++;

            return new InsertionEvent
            {
                DeviceId = DeviceId,
                SourceId = SourceId,
                Dz = effectiveDz,
                Dtheta = dtheta,
                Timestamp = LastTimestamp
            };
        }

        /// <summary>回到初始原点（Session 重新装载时调用）。</summary>
        public void Reset()
        {
            InsertionMm = 0f;
            RotationDeg = 0f;
            LastTimestamp = 0.0;
            EmittedCount = 0;
        }

        private static bool IsFinite(float value) => !float.IsNaN(value) && !float.IsInfinity(value);

        private static float Finite(float value) => IsFinite(value) ? value : 0f;

        private static float Abs(float value) => value < 0f ? -value : value;
    }
}
