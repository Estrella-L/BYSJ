using System.Collections.Generic;
using System.Globalization;
using System.Text;
using CerebroVR.Core.Bus;

namespace CerebroVR.Core.Ui
{
    /// <summary>
    /// Session 总结面板文本生成器（Req 15.4）：渲染 <see cref="MetricsSnapshot"/> 的
    /// <b>全部七项指标数值</b>与本次 Session 的达成 / 未达成状态。
    /// 无 Centerline 时 <c>path_length_ratio</c> 为 null，渲染为明确的不可用说明而非空白（Req 12.3、17.2）。
    /// </summary>
    public static class SessionSummaryTextBuilder
    {
        public const string PanelTitle = "Session 总结";
        public const string AchievedText = "达成";
        public const string NotAchievedText = "未达成";
        public const string StatusLabel = "结果";
        public const string MetricsSectionTitle = "【指标】";

        /// <summary>无 Centerline 时 <c>path_length_ratio</c> 的文本（Req 12.3）。</summary>
        public const string PathLengthRatioUnavailableText = "不可用（缺少中心线）";

        // ---- 七项指标的中文名，与 Req 12.1 的字段一一对应 ----
        public const string ProcedureTimeLabel = "手术时间";
        public const string FluoroscopyTimeLabel = "透视时间";
        public const string ContrastVolumeLabel = "造影剂用量";
        public const string WallContactEventsLabel = "血管壁接触次数";
        public const string CumulativeForceLabel = "累积接触力";
        public const string PathLengthRatioLabel = "路径长度比";
        public const string CannulationAttemptsLabel = "cannulation 尝试次数";

        /// <summary>总结面板的全部行：头部信息 + 达成状态 + 七项指标（Req 15.4）。</summary>
        public static IReadOnlyList<string> Lines(SessionSummaryMessage? summary)
        {
            var lines = new List<string>();
            if (summary == null)
            {
                lines.Add(StatusLine(null));
                lines.Add(MetricsSectionTitle);
                lines.AddRange(MetricLines(null));
                return lines;
            }

            lines.Add($"Session：{Or(summary.SessionId)}");
            lines.Add($"任务：{Or(summary.TaskId)}");
            lines.Add($"训练者标识：{Or(summary.TraineeAlias, "未填写")}");
            lines.Add($"起止时刻：{Or(summary.StartedAt)} → {Or(summary.EndedAt)}");
            lines.Add($"运行模式 / 输入源：{BindingHelpTextBuilder.ModeLabel(summary.RuntimeMode)}"
                + $"（{Or(summary.RuntimeMode)}）/ {InputSourceLabel(summary.InputSource)}"
                + $"（{Or(summary.InputSource)}）");
            lines.Add(StatusLine(summary));
            lines.Add(MetricsSectionTitle);
            lines.AddRange(MetricLines(summary.Metrics));
            return lines;
        }

        /// <summary>总结面板正文。</summary>
        public static string Text(SessionSummaryMessage? summary)
        {
            var sb = new StringBuilder(PanelTitle);
            foreach (var line in Lines(summary))
            {
                sb.Append('\n').Append(line);
            }

            return sb.ToString();
        }

        /// <summary>达成 / 未达成状态行，附终止原因的中文说明（Req 15.4、13.2）。</summary>
        public static string StatusLine(SessionSummaryMessage? summary)
        {
            if (summary == null)
            {
                return $"{StatusLabel}：{NotAchievedText}";
            }

            return $"{StatusLabel}：{StatusText(summary.Success)}"
                + $"（终止原因：{TerminationReasonLabel(summary.TerminationReason)}）";
        }

        /// <summary>达成状态文本。</summary>
        public static string StatusText(bool success) => success ? AchievedText : NotAchievedText;

        /// <summary>七项指标行；<paramref name="metrics"/> 为 null 时按空快照渲染（数值仍完整出现）。</summary>
        public static IReadOnlyList<string> MetricLines(MetricsSnapshot? metrics)
        {
            var m = metrics ?? new MetricsSnapshot();
            return new List<string>
            {
                Item(ProcedureTimeLabel, $"{Num(m.ProcedureTimeS)} 秒"),
                Item(FluoroscopyTimeLabel, $"{Num(m.FluoroscopyTimeS)} 秒"),
                Item(ContrastVolumeLabel, $"{Num(m.ContrastVolumeMl)} mL"),
                Item(WallContactEventsLabel, $"{Int(m.WallContactEvents)} 次"),
                Item(CumulativeForceLabel, $"{Num(m.CumulativeForceNs)} N·s"),
                Item(PathLengthRatioLabel, FormatPathLengthRatio(m.PathLengthRatio)),
                Item(CannulationAttemptsLabel, $"{Int(m.CannulationAttempts)} 次")
            };
        }

        /// <summary><c>path_length_ratio</c> 文本；null（无 Centerline）时给出不可用说明。</summary>
        public static string FormatPathLengthRatio(double? ratio) =>
            ratio.HasValue ? Num(ratio.Value) : PathLengthRatioUnavailableText;

        /// <summary>终止原因的中文说明（<see cref="MessageEnums.TerminationReasons"/>）。</summary>
        public static string TerminationReasonLabel(string? reason) => reason switch
        {
            "success" => "达成目标",
            "timeout" => "超过时间限制",
            "user_end" => "用户结束",
            "diverged_abort" => "仿真发散后中止",
            _ => "未知原因"
        };

        /// <summary><c>input_source</c> 的中文名。</summary>
        public static string InputSourceLabel(string? inputSource) => inputSource switch
        {
            "keyboard_mouse" => "鼠标键盘",
            "vr_controller" => "VR 手柄",
            "touch_haptic" => "力反馈手柄",
            "replay" => "回放",
            _ => "未知输入源"
        };

        private static string Item(string label, string value) => $"{label}：{value}";

        private static string Num(double value)
        {
            if (double.IsNaN(value))
            {
                return "非数值";
            }

            if (double.IsPositiveInfinity(value))
            {
                return "无穷大";
            }

            if (double.IsNegativeInfinity(value))
            {
                return "负无穷大";
            }

            return value.ToString("0.###", CultureInfo.InvariantCulture);
        }

        private static string Int(int value) => value.ToString(CultureInfo.InvariantCulture);

        private static string Or(string? value, string fallback = "未指定") =>
            string.IsNullOrWhiteSpace(value) ? fallback : value!;
    }
}
