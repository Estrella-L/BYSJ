using System.Collections.Generic;
using System.Globalization;
using System.Text;
using CerebroVR.Core.Config;
using CerebroVR.Core.Input;

namespace CerebroVR.Core.Ui
{
    /// <summary>
    /// 绑定清单文本生成器（Req 15.1、15.2、21.19）。首次启动引导教程与 H 键帮助叠加层
    /// <b>共用同一份文本</b>：键盘绑定行直接取自 <see cref="KeyBindingTable.HelpLines"/>，
    /// 因此重映射配置立即体现在两处，不存在第二份写死的绑定列表（Req 21.22）。
    ///
    /// <para>不引用 UnityEngine：返回纯字符串与字符串列表，由 Unity 侧的 UI Toolkit 面板
    /// （desktop）或世界空间画布（vr）渲染（Req 15.7、17.5）。</para>
    /// </summary>
    public static class BindingHelpTextBuilder
    {
        /// <summary>键名与动作描述之间的分隔符，与 <see cref="KeyBinding.HelpLine"/> 一致。</summary>
        public const string Separator = " —— ";

        public const string TutorialTitle = "操作指引：当前模式的输入映射";
        public const string HelpOverlayTitle = "帮助：全部鼠标与键盘绑定";
        public const string KeyboardSectionTitle = "【键盘绑定】";
        public const string MouseSectionTitle = "【鼠标操作】";
        public const string ControllerSectionTitle = "【VR 手柄操作】";
        public const string TaskLoadingHint = "任务加载：按 F5 开始 / 结束 Session，任务说明面板会在开始前显示当前任务的说明、起点、目标段与时间限制。";

        /// <summary>键盘绑定行：每条绑定一行「键名 —— 动作描述」（Req 21.19）。</summary>
        public static IReadOnlyList<string> KeyboardLines(KeyBindingTable? table) =>
            (table ?? KeyBindingTable.Factory).HelpLines();

        /// <summary>
        /// 鼠标操作行（Req 21.5–21.13）。步长与比例系数取自配置，故引导教程展示的是<b>实际生效值</b>。
        /// </summary>
        public static IReadOnlyList<string> MouseLines(InputConfig? config = null)
        {
            var cfg = (config ?? new InputConfig()).Sanitized();
            return new List<string>
            {
                Line("滚轮前滚", $"推进活动器械近端，每档 {Num(cfg.WheelStepMm)} mm"),
                Line("滚轮后滚", $"回撤活动器械近端，每档 {Num(cfg.WheelStepMm)} mm（回撤到初始原点即截断）"),
                Line("按住中键上下拖拽", $"连续推进 / 回撤活动器械，每像素 {Num(cfg.DragAdvanceMmPerPx)} mm"),
                Line("按住右键左右拖拽", $"绕长轴旋转活动器械近端，每像素 {Num(cfg.DragRotateDegPerPx)} 度"),
                Line("按住左键拖拽", "相机围绕血管模型轨道旋转"),
                Line("Shift+按住左键拖拽", "在视图平面内平移相机"),
                Line("Ctrl+滚轮", "缩放相机视距（不推进也不回撤器械）")
            };
        }

        /// <summary>VR 手柄操作行（Req 8.1–8.3、8.7），仅在 vr 模式下并入清单。</summary>
        public static IReadOnlyList<string> ControllerLines(InputConfig? config = null)
        {
            var cfg = (config ?? new InputConfig()).Sanitized();
            return new List<string>
            {
                Line("右手柄扳机", $"推进 / 回撤导丝，全行程对应 {Num(cfg.TriggerTravelMm)} mm"),
                Line("右手柄绕长轴自转", "旋转导丝近端"),
                Line("左手柄扳机", $"推进 / 回撤导管，全行程对应 {Num(cfg.TriggerTravelMm)} mm"),
                Line("左手柄摇杆", $"平移场景视点，满偏 {Num(cfg.StickPanMmPerSecond)} mm/s"),
                Line("右手柄摇杆", $"旋转场景视点，满偏 {Num(cfg.StickRotateDegPerSecond)} 度/s")
            };
        }

        /// <summary>
        /// 完整绑定清单（含分节标题）。<paramref name="runtimeMode"/> 为 vr 时并入手柄操作，
        /// 其余取值（含 null、非法值）按 desktop 处理并完整列出 Req 21 的全部鼠标与键盘绑定（Req 15.2）。
        /// </summary>
        public static IReadOnlyList<string> Lines(KeyBindingTable? table,
            string? runtimeMode = null, InputConfig? config = null)
        {
            var lines = new List<string> { KeyboardSectionTitle };
            lines.AddRange(KeyboardLines(table));

            if (IsVr(runtimeMode))
            {
                lines.Add(ControllerSectionTitle);
                lines.AddRange(ControllerLines(config));
            }

            lines.Add(MouseSectionTitle);
            lines.AddRange(MouseLines(config));
            return lines;
        }

        /// <summary>首次启动引导教程正文：标题 + 任务加载提示 + 完整绑定清单（Req 15.1、15.2）。</summary>
        public static string TutorialText(KeyBindingTable? table,
            string? runtimeMode = null, InputConfig? config = null)
        {
            var sb = new StringBuilder();
            sb.Append(TutorialTitle).Append('（').Append(ModeLabel(runtimeMode)).Append('）').Append('\n');
            sb.Append(TaskLoadingHint).Append('\n');
            Append(sb, Lines(table, runtimeMode, config));
            return sb.ToString();
        }

        /// <summary>H 键帮助叠加层正文，与引导教程复用同一份绑定清单（Req 21.19）。</summary>
        public static string HelpOverlayText(KeyBindingTable? table,
            string? runtimeMode = null, InputConfig? config = null)
        {
            var sb = new StringBuilder();
            sb.Append(HelpOverlayTitle)
              .Append('（').Append(ModeLabel(runtimeMode)).Append("，按 ")
              .Append(HelpKeyText(table)).Append(" 关闭）").Append('\n');
            Append(sb, Lines(table, runtimeMode, config));
            return sb.ToString();
        }

        /// <summary>当前生效的帮助叠加层键名（重映射后随之变化）；未绑定时给出出厂默认键名。</summary>
        public static string HelpKeyText(KeyBindingTable? table)
        {
            var bindings = (table ?? KeyBindingTable.Factory).BindingsFor(ActionId.HelpOverlay);
            return bindings.Count > 0 ? bindings[0].Chord.ToString() : KeyBindingTable.DefaultHelpOverlay;
        }

        /// <summary>Runtime_Mode 的中文名。</summary>
        public static string ModeLabel(string? runtimeMode) => IsVr(runtimeMode) ? "VR 模式" : "桌面模式";

        private static bool IsVr(string? runtimeMode) =>
            string.Equals(ModeResolver.NormalizeMode(runtimeMode), ModeResolver.VrMode,
                System.StringComparison.Ordinal);

        private static string Line(string input, string description) => input + Separator + description;

        private static string Num(float value) =>
            value.ToString("0.###", CultureInfo.InvariantCulture);

        private static void Append(StringBuilder sb, IReadOnlyList<string> lines)
        {
            for (var i = 0; i < lines.Count; i++)
            {
                sb.Append(lines[i]);
                if (i + 1 < lines.Count)
                {
                    sb.Append('\n');
                }
            }
        }
    }
}
