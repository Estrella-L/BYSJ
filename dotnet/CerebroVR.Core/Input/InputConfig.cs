using System.Collections.Generic;

namespace CerebroVR.Core.Input
{
    /// <summary>
    /// 输入归一化参数（design.md 第 3 层 Mouse_Input_Adapter 行为规约的「配置项」列）。
    /// 出厂默认值与 <c>config/simulator.yaml</c> 的 <c>mouse.*</c> / <c>deadzone.*</c> 逐项对应，
    /// 任何步长与死区均不得写死在适配器里（Req 8.5、21.5–21.8、21.22）。
    /// </summary>
    public sealed class InputConfig
    {
        // ---- 出厂默认（Req 8.5、21.5、21.7、21.8）----
        public const float DefaultDzDeadzoneMm = 0.1f;
        public const float DefaultDthetaDeadzoneDeg = 1.0f;
        public const float DefaultWheelStepMm = 1.0f;
        public const float DefaultDragAdvanceMmPerPx = 0.2f;
        public const float DefaultDragRotateDegPerPx = 0.5f;
        public const float DefaultTriggerTravelMm = 50.0f;
        public const float DefaultRotationScale = 1.0f;
        public const float DefaultStickPanMmPerSecond = 60.0f;
        public const float DefaultStickRotateDegPerSecond = 90.0f;
        public const float DefaultInstrumentLength = 1500.0f;

        /// <summary>Guidewire 的 <c>instrument_id</c>（滚轮/中键默认作用对象，右手柄路由目标，Req 8.1）。</summary>
        public const string DefaultGuidewireId = "gw_1";

        /// <summary>Catheter 的 <c>instrument_id</c>（左手柄扳机路由目标，Req 8.3）。</summary>
        public const string DefaultCatheterId = "cath_1";

        /// <summary>dz 死区，mm；|dz| 与 |dtheta| 同时低于死区则不产生事件（Req 8.5）。</summary>
        public float DzDeadzoneMm { get; set; } = DefaultDzDeadzoneMm;

        /// <summary>dtheta 死区，度（Req 8.5）。</summary>
        public float DthetaDeadzoneDeg { get; set; } = DefaultDthetaDeadzoneDeg;

        /// <summary><c>mouse.wheel_step_mm</c>：滚轮每一档的推进/回撤量（Req 21.5、21.6）。</summary>
        public float WheelStepMm { get; set; } = DefaultWheelStepMm;

        /// <summary><c>mouse.drag_advance_mm_per_px</c>：中键垂直拖拽每像素推进量（Req 21.7）。</summary>
        public float DragAdvanceMmPerPx { get; set; } = DefaultDragAdvanceMmPerPx;

        /// <summary><c>mouse.drag_rotate_deg_per_px</c>：右键水平拖拽每像素旋转角（Req 21.8）。</summary>
        public float DragRotateDegPerPx { get; set; } = DefaultDragRotateDegPerPx;

        /// <summary>手柄扳机全行程（0→1）对应的插入位移，mm（Req 8.1、8.3）。</summary>
        public float TriggerTravelMm { get; set; } = DefaultTriggerTravelMm;

        /// <summary>手柄自转角到 dtheta 的比例系数（Req 8.2）。</summary>
        public float ControllerRotationScale { get; set; } = DefaultRotationScale;

        /// <summary>摇杆满偏时的视点平移速度，mm/s（Req 8.7）。</summary>
        public float StickPanMmPerSecond { get; set; } = DefaultStickPanMmPerSecond;

        /// <summary>摇杆满偏时的视点旋转速度，度/s（Req 8.7）。</summary>
        public float StickRotateDegPerSecond { get; set; } = DefaultStickRotateDegPerSecond;

        /// <summary>Guidewire 的 <c>instrument_id</c>。</summary>
        public string GuidewireInstrumentId { get; set; } = DefaultGuidewireId;

        /// <summary>Catheter 的 <c>instrument_id</c>。</summary>
        public string CatheterInstrumentId { get; set; } = DefaultCatheterId;

        /// <summary>未在 <see cref="InstrumentLengthMm"/> 中登记的器械所用长度上限，mm。</summary>
        public float DefaultInstrumentLengthMm { get; set; } = DefaultInstrumentLength;

        /// <summary>
        /// 各器械可插入长度上限（Device_Library 的 <c>geometry_spec.length_mm</c>，Req 20.4）；
        /// <c>InsertionMm</c> 恒 ≤ 该值（Req 21.9 的对称上界）。
        /// </summary>
        public Dictionary<string, float> InstrumentLengthMm { get; } = new Dictionary<string, float>();

        /// <summary>取某器械的插入长度上限；未登记或非法则回落到默认值。</summary>
        public float LengthOf(string? deviceId)
        {
            var fallback = Positive(DefaultInstrumentLengthMm, DefaultInstrumentLength);
            if (string.IsNullOrEmpty(deviceId))
            {
                return fallback;
            }

            return InstrumentLengthMm.TryGetValue(deviceId!, out var length) && length > 0f && IsFinite(length)
                ? length
                : fallback;
        }

        /// <summary>登记一种器械的插入长度上限（链式返回自身，便于构造）。</summary>
        public InputConfig WithInstrumentLength(string deviceId, float lengthMm)
        {
            if (!string.IsNullOrEmpty(deviceId))
            {
                InstrumentLengthMm[deviceId] = lengthMm;
            }

            return this;
        }

        /// <summary>
        /// 返回一份把非有限值、负步长、负死区替换为出厂默认的副本；解析恒成功，绝不抛异常，
        /// 使 <see cref="IInputSource.Initialize"/> 对任意配置输入都是全函数。
        /// </summary>
        public InputConfig Sanitized()
        {
            var copy = new InputConfig
            {
                DzDeadzoneMm = NonNegative(DzDeadzoneMm, DefaultDzDeadzoneMm),
                DthetaDeadzoneDeg = NonNegative(DthetaDeadzoneDeg, DefaultDthetaDeadzoneDeg),
                WheelStepMm = NonNegative(WheelStepMm, DefaultWheelStepMm),
                DragAdvanceMmPerPx = NonNegative(DragAdvanceMmPerPx, DefaultDragAdvanceMmPerPx),
                DragRotateDegPerPx = NonNegative(DragRotateDegPerPx, DefaultDragRotateDegPerPx),
                TriggerTravelMm = NonNegative(TriggerTravelMm, DefaultTriggerTravelMm),
                ControllerRotationScale = NonNegative(ControllerRotationScale, DefaultRotationScale),
                StickPanMmPerSecond = NonNegative(StickPanMmPerSecond, DefaultStickPanMmPerSecond),
                StickRotateDegPerSecond = NonNegative(StickRotateDegPerSecond, DefaultStickRotateDegPerSecond),
                DefaultInstrumentLengthMm = Positive(DefaultInstrumentLengthMm, DefaultInstrumentLength),
                GuidewireInstrumentId = string.IsNullOrEmpty(GuidewireInstrumentId)
                    ? DefaultGuidewireId
                    : GuidewireInstrumentId,
                CatheterInstrumentId = string.IsNullOrEmpty(CatheterInstrumentId)
                    ? DefaultCatheterId
                    : CatheterInstrumentId
            };

            foreach (var pair in InstrumentLengthMm)
            {
                copy.InstrumentLengthMm[pair.Key] = pair.Value > 0f && IsFinite(pair.Value)
                    ? pair.Value
                    : copy.DefaultInstrumentLengthMm;
            }

            return copy;
        }

        private static bool IsFinite(float value) => !float.IsNaN(value) && !float.IsInfinity(value);

        private static float NonNegative(float value, float fallback) =>
            IsFinite(value) && value >= 0f ? value : fallback;

        private static float Positive(float value, float fallback) =>
            IsFinite(value) && value > 0f ? value : fallback;
    }
}
