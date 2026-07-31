using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace CerebroVR.Core.Ui
{
    /// <summary>
    /// 任务说明面板的输入数据（Req 15.3）。Task_Script 模型本身位于 Python 侧
    /// （<c>sim/assessment/task_script.py</c>），客户端只需要面板要展示的四项 + task_id，
    /// 故此处只定义一个最小只读记录，避免在 C# 侧镜像整个 Task_Script。
    /// </summary>
    public sealed class TaskBrief
    {
        public TaskBrief(string? taskId, string? description,
            string? startLabel, string? targetLabel, double timeLimitSeconds)
        {
            TaskId = Or(taskId, TaskBriefTextBuilder.UnspecifiedText);
            Description = string.IsNullOrWhiteSpace(description) ? null : description!.Trim();
            StartLabel = Or(startLabel, TaskBriefTextBuilder.UnspecifiedText);
            TargetLabel = Or(targetLabel, TaskBriefTextBuilder.UnspecifiedText);
            TimeLimitSeconds = timeLimitSeconds;
        }

        /// <summary>Task_Script 的 <c>task_id</c>。</summary>
        public string TaskId { get; }

        /// <summary>可选说明文本；缺省时由 <see cref="TaskBriefTextBuilder"/> 依起点与目标段合成。</summary>
        public string? Description { get; }

        /// <summary>起点标签，对应 <c>start_position</c>。</summary>
        public string StartLabel { get; }

        /// <summary>目标段标签，对应 <c>target</c>。</summary>
        public string TargetLabel { get; }

        /// <summary>时间限制，秒，对应 <c>time_limit_s</c>；非正或非有限值渲染为「不限时」。</summary>
        public double TimeLimitSeconds { get; }

        public override string ToString() => TaskBriefTextBuilder.Text(this);

        private static string Or(string? value, string fallback) =>
            string.IsNullOrWhiteSpace(value) ? fallback : value!.Trim();
    }

    /// <summary>
    /// 任务说明面板文本生成器（Req 15.3）：恒输出<b>说明文本、起点标签、目标段标签、时间限制</b>
    /// 四项，缺项以占位文本补齐，使面板不会出现空行或缺项。
    /// </summary>
    public static class TaskBriefTextBuilder
    {
        public const string PanelTitle = "任务说明";
        public const string DescriptionLabel = "说明";
        public const string StartLabel = "起点";
        public const string TargetLabel = "目标段";
        public const string TimeLimitLabel = "时间限制";

        /// <summary>缺项占位文本。</summary>
        public const string UnspecifiedText = "未指定";

        /// <summary>时间限制非正或非有限时的文本。</summary>
        public const string NoTimeLimitText = "不限时";

        /// <summary>四项内容，顺序固定为 说明 / 起点 / 目标段 / 时间限制（Req 15.3）。</summary>
        public static IReadOnlyList<string> Lines(TaskBrief? brief)
        {
            if (brief == null)
            {
                return new List<string>
                {
                    Item(DescriptionLabel, UnspecifiedText),
                    Item(StartLabel, UnspecifiedText),
                    Item(TargetLabel, UnspecifiedText),
                    Item(TimeLimitLabel, NoTimeLimitText)
                };
            }

            return new List<string>
            {
                Item(DescriptionLabel, DescriptionOf(brief)),
                Item(StartLabel, brief.StartLabel),
                Item(TargetLabel, brief.TargetLabel),
                Item(TimeLimitLabel, FormatTimeLimit(brief.TimeLimitSeconds))
            };
        }

        /// <summary>面板正文：标题（含 task_id）+ 四项。</summary>
        public static string Text(TaskBrief? brief)
        {
            var sb = new StringBuilder();
            sb.Append(PanelTitle);
            if (brief != null)
            {
                sb.Append('（').Append(brief.TaskId).Append('）');
            }

            var lines = Lines(brief);
            for (var i = 0; i < lines.Count; i++)
            {
                sb.Append('\n').Append(lines[i]);
            }

            return sb.ToString();
        }

        /// <summary>说明文本；Task_Script 未提供说明时依起点与目标段合成一句中文说明。</summary>
        public static string DescriptionOf(TaskBrief brief)
        {
            if (brief == null)
            {
                return UnspecifiedText;
            }

            return brief.Description
                ?? $"将器械自 {brief.StartLabel} 导航至 {brief.TargetLabel} 并完成 cannulation。";
        }

        /// <summary>时间限制文本，如 <c>300 秒（05:00）</c>；非正或非有限值为「不限时」。</summary>
        public static string FormatTimeLimit(double seconds)
        {
            if (double.IsNaN(seconds) || double.IsInfinity(seconds) || seconds <= 0.0)
            {
                return NoTimeLimitText;
            }

            var total = seconds.ToString("0.###", CultureInfo.InvariantCulture);
            var whole = (long)seconds;
            var minutes = whole / 60;
            var rest = whole % 60;
            return $"{total} 秒（{minutes.ToString(CultureInfo.InvariantCulture)}:{rest.ToString("00", CultureInfo.InvariantCulture)}）";
        }

        private static string Item(string label, string value) => $"{label}：{value}";
    }
}
