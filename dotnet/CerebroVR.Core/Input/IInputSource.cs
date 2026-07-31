using System.Collections.Generic;
using CerebroVR.Core.Bus;

namespace CerebroVR.Core.Input
{
    /// <summary>
    /// 非插入类命令事件：Deployment / 透视开关 / 造影注射 / Session 控制 / 视点操作
    /// （design.md 第 3 层 <c>PollCommands</c>）。载荷保持弱类型，由 Presentation_Client
    /// 转成 <see cref="DeploymentEvent"/>、<see cref="FluoroscopyCommand"/> 等具体消息，
    /// 因此新增一种命令无需改动本类型（Req 16.6、20.10）。
    /// </summary>
    public sealed class CommandEvent
    {
        private static readonly Dictionary<string, object?> Empty = new Dictionary<string, object?>();

        public CommandEvent(string action, string sourceId, double timestamp,
            IReadOnlyDictionary<string, object?>? parameters = null)
        {
            Action = action ?? string.Empty;
            SourceId = sourceId ?? string.Empty;
            Timestamp = timestamp;
            Parameters = parameters ?? Empty;
        }

        /// <summary>动作标识，取值见 <see cref="InputActions"/>；与 instrument_type、Runtime_Mode 无关。</summary>
        public string Action { get; }

        /// <summary>产生该命令的输入源（<see cref="MessageEnums.SourceIds"/>）。</summary>
        public string SourceId { get; }

        /// <summary>客户端单调时钟秒。</summary>
        public double Timestamp { get; }

        /// <summary>动作参数，如视点平移的 <c>dx</c>/<c>dy</c>、缩放的 <c>delta</c>。</summary>
        public IReadOnlyDictionary<string, object?> Parameters { get; }

        public override string ToString() => $"{Action}@{Timestamp:F3}({SourceId})";
    }

    /// <summary>命令动作标识常量；键位到动作的映射由 KeyBindingTable 负责（Req 21.22）。</summary>
    public static class InputActions
    {
        public const string SelectInstrument = "select_instrument";
        public const string DeploymentTrigger = "deployment_trigger";
        public const string ToggleFluoroscopy = "toggle_fluoroscopy";
        public const string InjectContrast = "inject_contrast";
        public const string SessionStartStop = "session_start_stop";
        public const string HelpOverlay = "help_overlay";
        public const string FitView = "fit_view";
        public const string FollowTip = "follow_tip";

        // ---- 视点操作：不产生 InsertionEvent（Req 8.7、21.11–21.13）----
        public const string CameraOrbit = "camera_orbit";
        public const string CameraPan = "camera_pan";
        public const string CameraZoom = "camera_zoom";
    }

    /// <summary>
    /// 所有输入设备的统一契约（Req 16.1）。实现类必须是纯逻辑（无 UnityEngine 依赖），
    /// 由 Unity 层每帧把原始输入填入各自的输入帧结构后调用 <see cref="Poll"/>；
    /// 新增第四种适配器只需实现本接口并在 <c>input_source</c> 枚举中登记（Req 16.6）。
    /// </summary>
    public interface IInputSource
    {
        /// <summary>输入源标识，取值域为 <see cref="MessageEnums.SourceIds"/>。</summary>
        string SourceId { get; }

        /// <summary>硬件在位检测，用于 vr / 力反馈缺失时的回退决策（Req 9.3、9.4、16.4）。</summary>
        bool IsAvailable();

        /// <summary>装载配置；对任意配置输入均成功（内部走 <see cref="InputConfig.Sanitized"/>）。</summary>
        void Initialize(InputConfig config);

        /// <summary>取本次采样已完成死区过滤与步长换算的插入事件（Req 8.4、21.10）。</summary>
        IEnumerable<InsertionEvent> Poll(float deltaTime);

        /// <summary>取本次采样的非插入类命令（Deployment / 透视 / 造影 / Session / 视点）。</summary>
        IEnumerable<CommandEvent> PollCommands();
    }
}
