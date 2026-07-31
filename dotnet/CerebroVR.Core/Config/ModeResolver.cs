using System;
using System.Collections.Generic;
using CerebroVR.Core.Bus;
using CerebroVR.Core.Diagnostics;

namespace CerebroVR.Core.Config
{
    /// <summary>模式解析过程中产生的一条警告：错误码 + 中文可读提示（design.md「错误目录」）。</summary>
    public sealed class ModeWarning
    {
        public ModeWarning(string code, string message)
        {
            Code = code;
            Message = message;
        }

        /// <summary>错误码，取值为 <see cref="ModeWarningCodes"/> 之一；属性测试以此断言。</summary>
        public string Code { get; }

        /// <summary>用户可见的中文提示，与回退动作成对出现（Req 7.7、9.4）。</summary>
        public string Message { get; }

        public override string ToString() => $"{Code}: {Message}";
    }

    /// <summary>模式解析相关的错误码（design.md「错误目录」）。</summary>
    public static class ModeWarningCodes
    {
        /// <summary>请求 vr 但无运行时/头显，或请求 vr 手柄但设备缺位（Req 7.7）。</summary>
        public const string VrDeviceMissing = "vr_device_missing";

        /// <summary>启用力反馈或选用 touch_haptic 但设备未识别（Req 9.4）。</summary>
        public const string HapticDeviceMissing = "haptic_device_missing";
    }

    /// <summary>
    /// 模式解析结果：任何配置 × 任何硬件在位组合都能得到一个可运行组合（Property 7）。
    /// </summary>
    public sealed class ModeResolution
    {
        internal ModeResolution(string requestedMode, string effectiveMode,
            string requestedInputSource, string effectiveInputSource,
            bool xrAvailable, bool hapticAvailable, bool hapticsEnabled,
            IReadOnlyList<ModeWarning> warnings)
        {
            RequestedMode = requestedMode;
            EffectiveMode = effectiveMode;
            RequestedInputSource = requestedInputSource;
            EffectiveInputSource = effectiveInputSource;
            XrAvailable = xrAvailable;
            HapticAvailable = hapticAvailable;
            HapticsEnabled = hapticsEnabled;
            Warnings = warnings;
        }

        /// <summary>规范化后的请求模式：缺失/非法一律为 desktop（Req 7.3、18.6）。</summary>
        public string RequestedMode { get; }

        /// <summary>生效模式；为 vr 当且仅当请求 vr 且检测到 VR 运行时与头显（Req 7.4、7.7）。</summary>
        public string EffectiveMode { get; }

        /// <summary>规范化后的请求输入源：缺失/非法一律为 keyboard_mouse（Req 16.3）。</summary>
        public string RequestedInputSource { get; }

        /// <summary>生效输入源，其可用性检测恒为真（Req 16.4、21.1）。</summary>
        public string EffectiveInputSource { get; }

        /// <summary>探测到的 VR 运行时与头显在位情况。</summary>
        public bool XrAvailable { get; }

        /// <summary>探测到的力反馈手柄在位情况。</summary>
        public bool HapticAvailable { get; }

        /// <summary>生效的力反馈开关：配置开启且设备在位（Req 9.1、9.4）。</summary>
        public bool HapticsEnabled { get; }

        /// <summary>本次解析产生的警告，可能为空；解析本身恒成功。</summary>
        public IReadOnlyList<ModeWarning> Warnings { get; }

        /// <summary>模式是否因设备缺位而回退。</summary>
        public bool ModeFellBack => !string.Equals(RequestedMode, EffectiveMode, StringComparison.Ordinal);

        /// <summary>输入源是否因不可用而回退。</summary>
        public bool InputSourceFellBack =>
            !string.Equals(RequestedInputSource, EffectiveInputSource, StringComparison.Ordinal);

        /// <summary>是否含指定错误码的警告。</summary>
        public bool HasWarning(string code)
        {
            for (var i = 0; i < Warnings.Count; i++)
            {
                if (string.Equals(Warnings[i].Code, code, StringComparison.Ordinal))
                {
                    return true;
                }
            }

            return false;
        }

        /// <summary>把警告写入结构化日志（<c>logs/client-*.jsonl</c>，severity=warning）。</summary>
        public IReadOnlyList<string> LogTo(JsonlLogger logger)
        {
            if (logger == null)
            {
                throw new ArgumentNullException(nameof(logger));
            }

            var lines = new List<string>(Warnings.Count);
            foreach (var warning in Warnings)
            {
                lines.Add(logger.Log(warning.Code, Severity.Warning, new Dictionary<string, object?>
                {
                    ["message"] = warning.Message,
                    ["requested_mode"] = RequestedMode,
                    ["effective_mode"] = EffectiveMode,
                    ["requested_input_source"] = RequestedInputSource,
                    ["effective_input_source"] = EffectiveInputSource
                }));
            }

            return lines;
        }

        public override string ToString() =>
            $"ModeResolution(mode={EffectiveMode}, input_source={EffectiveInputSource}, warnings={Warnings.Count})";
    }

    /// <summary>
    /// Runtime_Mode 与 <c>input_source</c> 的解析器。<b>全函数</b>：任何配置内容 ×
    /// VR 运行时在位与否 × 力反馈手柄在位与否都解析出一个可运行组合，绝不返回失败、绝不抛异常
    /// （design.md「Runtime_Mode 与输入源解析」流程图、Property 7）。
    ///
    /// <para>探测器实现若抛异常，一律按「设备缺位」处理，以保住全函数性质。</para>
    /// </summary>
    public static class ModeResolver
    {
        /// <summary>desktop（Req 7.3、18.6 的默认值）。</summary>
        public const string DesktopMode = "desktop";

        /// <summary>vr。</summary>
        public const string VrMode = "vr";

        public const string KeyboardMouse = "keyboard_mouse";
        public const string VrController = "vr_controller";
        public const string TouchHaptic = "touch_haptic";

        /// <summary>配置可选的输入源取值域（Req 16.2；不含仅供回放的 <c>replay</c>）。</summary>
        public static readonly string[] InputSources = { KeyboardMouse, VrController, TouchHaptic };

        /// <summary>解析模式与输入源；<paramref name="config"/> 为 null 时按出厂默认处理。</summary>
        public static ModeResolution Resolve(SimulatorConfig? config,
            IXrRuntime? xrRuntime = null, IHapticDevice? hapticDevice = null)
        {
            var warnings = new List<ModeWarning>();
            var xrAvailable = Probe(xrRuntime);
            var hapticAvailable = Probe(hapticDevice);
            var hapticsRequested = config?.Haptics.Enabled ?? false;

            // 1) runtime_mode：缺失或非法 → desktop（Req 7.3、18.6）。
            var requestedMode = NormalizeMode(config?.RuntimeMode);

            // 2) vr 请求需 VR 运行时与头显在位，否则记 vr_device_missing 并回退 desktop（Req 7.7）。
            var effectiveMode = requestedMode;
            if (string.Equals(requestedMode, VrMode, StringComparison.Ordinal) && !xrAvailable)
            {
                effectiveMode = DesktopMode;
                warnings.Add(new ModeWarning(ModeWarningCodes.VrDeviceMissing,
                    "未检测到 VR 设备，已切换为桌面模式"));
            }

            // 3) input_source：缺失或非法 → keyboard_mouse（Req 16.3）。
            var requestedInputSource = NormalizeInputSource(config?.InputSource);
            var fallbackInputSource = DefaultInputSourceFor(effectiveMode);

            // 4) 启用力反馈但设备未识别：记 haptic_device_missing 并关闭力反馈（Req 9.4）。
            if (hapticsRequested && !hapticAvailable &&
                !string.Equals(requestedInputSource, TouchHaptic, StringComparison.Ordinal))
            {
                warnings.Add(new ModeWarning(ModeWarningCodes.HapticDeviceMissing,
                    "未检测到力反馈手柄，力反馈输出已关闭"));
            }

            // 5) 选中的适配器必须可用，否则回退到当前 effective_mode 的默认输入源（Req 16.4、9.4）。
            var effectiveInputSource = requestedInputSource;
            if (!IsInputSourceAvailable(requestedInputSource, effectiveMode, xrAvailable, hapticAvailable))
            {
                effectiveInputSource = IsInputSourceAvailable(fallbackInputSource, effectiveMode,
                    xrAvailable, hapticAvailable)
                    ? fallbackInputSource
                    : KeyboardMouse; // 兜底：鼠标键盘无需任何额外硬件（Req 21.1）

                warnings.Add(string.Equals(requestedInputSource, TouchHaptic, StringComparison.Ordinal)
                    ? new ModeWarning(ModeWarningCodes.HapticDeviceMissing,
                        $"未检测到力反馈手柄，已切换为 {effectiveInputSource}")
                    : new ModeWarning(ModeWarningCodes.VrDeviceMissing,
                        $"未检测到 VR 手柄，已切换为 {effectiveInputSource}"));
            }

            return new ModeResolution(requestedMode, effectiveMode, requestedInputSource, effectiveInputSource,
                xrAvailable, hapticAvailable, hapticsRequested && hapticAvailable, warnings);
        }

        /// <summary>读取配置文件并解析；文件缺失/不可读时按出厂默认解析（启动不失败，Req 18.6）。</summary>
        public static ModeResolution ResolveFromFile(string? path,
            IXrRuntime? xrRuntime = null, IHapticDevice? hapticDevice = null) =>
            Resolve(SimulatorConfig.LoadOrDefaults(path), xrRuntime, hapticDevice);

        /// <summary><c>runtime_mode</c> 规范化：取值域外（含 null、空、大小写不符）一律 desktop。</summary>
        public static string NormalizeMode(string? raw) =>
            raw != null && MessageEnums.Contains(MessageEnums.RuntimeModes, raw) ? raw : DesktopMode;

        /// <summary><c>input_source</c> 规范化：取值域外（含 <c>replay</c>）一律 keyboard_mouse。</summary>
        public static string NormalizeInputSource(string? raw) =>
            raw != null && MessageEnums.Contains(InputSources, raw) ? raw : KeyboardMouse;

        /// <summary>某模式的默认输入源：desktop → keyboard_mouse、vr → vr_controller（Req 21.1、9.4）。</summary>
        public static string DefaultInputSourceFor(string? effectiveMode) =>
            string.Equals(effectiveMode, VrMode, StringComparison.Ordinal) ? VrController : KeyboardMouse;

        /// <summary>
        /// 适配器可用性判据（与解析器内部使用的是同一份逻辑）：
        /// keyboard_mouse 恒可用（Req 21.1）；vr_controller 需 effective_mode 为 vr 且 VR 设备在位；
        /// touch_haptic 需力反馈手柄在位（Req 16.4）。
        /// </summary>
        public static bool IsInputSourceAvailable(string? sourceId, string? effectiveMode,
            IXrRuntime? xrRuntime, IHapticDevice? hapticDevice) =>
            IsInputSourceAvailable(sourceId, effectiveMode, Probe(xrRuntime), Probe(hapticDevice));

        private static bool IsInputSourceAvailable(string? sourceId, string? effectiveMode,
            bool xrAvailable, bool hapticAvailable)
        {
            switch (sourceId)
            {
                case KeyboardMouse:
                    return true;
                case VrController:
                    return string.Equals(effectiveMode, VrMode, StringComparison.Ordinal) && xrAvailable;
                case TouchHaptic:
                    return hapticAvailable;
                default:
                    return false;
            }
        }

        private static bool Probe(IXrRuntime? runtime)
        {
            try
            {
                return runtime?.IsAvailable() ?? false;
            }
            catch (Exception)
            {
                return false; // 探测实现异常按缺位处理，保住全函数（design.md 处理原则 1）
            }
        }

        private static bool Probe(IHapticDevice? device)
        {
            try
            {
                return device?.IsAvailable() ?? false;
            }
            catch (Exception)
            {
                return false;
            }
        }
    }
}
