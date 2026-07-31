using System.Collections.Generic;
using System.Text;
using CerebroVR.Core.Bus;

namespace CerebroVR.Core.Ui
{
    /// <summary>
    /// 告警面板上的一个可选项。<see cref="RecoveryAction"/> 非空时，UI 点击后应向
    /// <c>recovery</c> topic 发出对应的 <see cref="RecoveryCommand"/>；为空表示「仅确认」，不下发命令。
    /// </summary>
    public sealed class AlertOption
    {
        public AlertOption(string label, string description, string? recoveryAction = null)
        {
            Label = label;
            Description = description;
            RecoveryAction = recoveryAction;
        }

        /// <summary>按钮上的中文文本。</summary>
        public string Label { get; }

        /// <summary>该选项的中文说明。</summary>
        public string Description { get; }

        /// <summary><see cref="MessageEnums.RecoveryActions"/> 取值，或 null（仅确认）。</summary>
        public string? RecoveryAction { get; }

        /// <summary>面板上的一行文本。</summary>
        public string Line => $"[{Label}] {Description}";

        public override string ToString() => Line;
    }

    /// <summary>一条告警的可渲染形式：标题 + 中文说明 + 选项列表（Req 15.6）。</summary>
    public sealed class AlertPresentation
    {
        public AlertPresentation(string code, string severity, string title, string explanation,
            string? detail, IReadOnlyList<AlertOption> options, bool requiresUserChoice)
        {
            Code = code;
            Severity = severity;
            Title = title;
            Explanation = explanation;
            Detail = detail;
            Options = options;
            RequiresUserChoice = requiresUserChoice;
        }

        /// <summary>告警码（<see cref="MessageEnums.AlertCodes"/>）。</summary>
        public string Code { get; }

        public string Severity { get; }

        /// <summary>面板标题（中文）。</summary>
        public string Title { get; }

        /// <summary>中文可读说明；恒非空（Req 15.6）。</summary>
        public string Explanation { get; }

        /// <summary>仿真侧随告警携带的中文提示（<see cref="DiagnosticAlert.Message"/>），可为 null。</summary>
        public string? Detail { get; }

        /// <summary>恢复选项；发散告警恒非空（Req 5.5、15.6）。</summary>
        public IReadOnlyList<AlertOption> Options { get; }

        /// <summary>是否必须由用户做出选择后才能继续（发散告警为 true）。</summary>
        public bool RequiresUserChoice { get; }

        /// <summary>本告警可下发的 <c>recovery</c> 动作集合。</summary>
        public IReadOnlyList<string> RecoveryActions
        {
            get
            {
                var actions = new List<string>();
                foreach (var option in Options)
                {
                    if (option.RecoveryAction != null)
                    {
                        actions.Add(option.RecoveryAction);
                    }
                }

                return actions;
            }
        }

        /// <summary>面板全部行：标题、说明、（可选）仿真侧提示、各选项。</summary>
        public IReadOnlyList<string> Lines()
        {
            var lines = new List<string> { Title, Explanation };
            if (!string.IsNullOrWhiteSpace(Detail))
            {
                lines.Add($"仿真侧提示：{Detail}");
            }

            foreach (var option in Options)
            {
                lines.Add(option.Line);
            }

            return lines;
        }

        /// <summary>面板正文。</summary>
        public string Text
        {
            get
            {
                var sb = new StringBuilder();
                var lines = Lines();
                for (var i = 0; i < lines.Count; i++)
                {
                    sb.Append(lines[i]);
                    if (i + 1 < lines.Count)
                    {
                        sb.Append('\n');
                    }
                }

                return sb.ToString();
            }
        }

        public override string ToString() => Text;
    }

    /// <summary>
    /// 告警文本生成器（Req 15.6）：把 <c>diag.alert</c> 上的告警转成中文说明 + 恢复选项。
    /// <c>simulation_diverged</c> 的选项与 <see cref="MessageEnums.RecoveryActions"/>
    /// （<c>restore_snapshot</c> / <c>abort</c>）逐项对应（Req 5.5）。
    /// </summary>
    public static class AlertTextBuilder
    {
        public const string SimulationDegraded = "simulation_degraded";
        public const string SimulationDiverged = "simulation_diverged";
        public const string SolverOverload = "solver_overload";
        public const string PerformanceDegraded = "performance_degraded";

        public const string DegradedTitle = "仿真精度降级";
        public const string DivergedTitle = "仿真发散，已暂停";

        public const string DegradedExplanation =
            "物理求解耗时超过预算，系统已自动降低仿真精度以维持实时性。器械手感与形变精度会略有下降，训练可继续进行。";

        public const string DivergedExplanation =
            "物理求解出现发散，当前器械状态已不可信，仿真已暂停。可从最近一个稳定快照（不早于 1 秒前）恢复，或中止本次 Session。";

        public const string SolverOverloadExplanation =
            "同时激活的接触约束过多，求解器负载偏高。系统继续运行，但接触反馈可能不够精确。";

        public const string PerformanceDegradedExplanation =
            "渲染或仿真帧率低于目标值，系统已降低画面与仿真细节以保持流畅。";

        /// <summary>本生成器是否能渲染该告警码。</summary>
        public static bool Handles(string? code) => MessageEnums.Contains(MessageEnums.AlertCodes, code);

        /// <summary>
        /// 构造可渲染形式；<paramref name="alert"/> 为 null 或告警码不在
        /// <see cref="MessageEnums.AlertCodes"/> 内时返回 null（UI 不弹面板）。
        /// </summary>
        public static AlertPresentation? Build(DiagnosticAlert? alert)
        {
            if (alert == null || !Handles(alert.Code))
            {
                return null;
            }

            var detail = string.IsNullOrWhiteSpace(alert.Message) ? null : alert.Message.Trim();
            var severity = MessageEnums.Contains(MessageEnums.Severities, alert.Severity)
                ? alert.Severity
                : "warning";

            return alert.Code switch
            {
                SimulationDiverged => new AlertPresentation(SimulationDiverged, severity,
                    DivergedTitle, DivergedExplanation, detail, DivergenceOptions(), true),
                SimulationDegraded => new AlertPresentation(SimulationDegraded, severity,
                    DegradedTitle, DegradedExplanation, detail, ContinueOnlyOptions(), false),
                SolverOverload => new AlertPresentation(SolverOverload, severity,
                    "接触求解负载偏高", SolverOverloadExplanation, detail, ContinueOnlyOptions(), false),
                _ => new AlertPresentation(PerformanceDegraded, severity,
                    "性能降级", PerformanceDegradedExplanation, detail, ContinueOnlyOptions(), false)
            };
        }

        /// <summary>发散告警的恢复选项，与 <c>recovery</c> 命令的两个动作一一对应（Req 5.5）。</summary>
        public static IReadOnlyList<AlertOption> DivergenceOptions() => new List<AlertOption>
        {
            new AlertOption("从最近稳定状态恢复",
                "回到不早于 1 秒前的自动快照并继续本次 Session。",
                MessageEnums.RecoveryActions[0]), // restore_snapshot
            new AlertOption("中止本次 Session",
                "结束本次 Session，终止原因记为「仿真发散后中止」。",
                MessageEnums.RecoveryActions[1])  // abort
        };

        private static IReadOnlyList<AlertOption> ContinueOnlyOptions() => new List<AlertOption>
        {
            new AlertOption("继续训练", "确认提示并继续本次 Session，无需下发恢复命令。")
        };
    }
}
