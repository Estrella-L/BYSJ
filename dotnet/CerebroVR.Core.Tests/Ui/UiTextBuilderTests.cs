using System.Linq;
using CerebroVR.Core.Bus;
using CerebroVR.Core.Config;
using CerebroVR.Core.Input;
using CerebroVR.Core.Ui;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Ui
{
    /// <summary>引导教程与帮助叠加层的绑定清单文本（Req 15.1、15.2、21.19）。</summary>
    [TestFixture]
    public sealed class BindingHelpTextBuilderTests
    {
        private static BindingsSection RemappedConfig()
        {
            var cfg = new BindingsSection
            {
                ToggleFluoroscopy = "F9",
                InjectContrast = "V",
                DeploymentTrigger = "Space",
                SessionStartStop = "Ctrl+Shift+S",
                HelpOverlay = "F1",
                FitView = "F",
                FollowTip = "T"
            };
            cfg.SelectInstrument["1"] = "gw_1";
            cfg.SelectInstrument["2"] = "cath_1";
            cfg.SelectInstrument["3"] = "stent_1";
            return cfg;
        }

        [Test]
        public void KeyboardLines_CoverEveryBindingWithKeyNameAndActionLabel()
        {
            var table = KeyBindingTable.FromConfig(RemappedConfig()).Value;

            var lines = BindingHelpTextBuilder.KeyboardLines(table);

            Assert.That(lines.Count, Is.EqualTo(table.Bindings.Count));
            foreach (var binding in table.Bindings)
            {
                var chord = binding.Chord.ToString();
                var label = KeyBindingTable.ActionLabel(binding.Action);
                Assert.That(lines.Any(l => l.Contains(chord) && l.Contains(label)), Is.True,
                    $"{chord} / {label} 未出现在帮助清单中");
            }
        }

        [Test]
        public void TutorialAndHelpOverlay_ShareTheSameBindingList()
        {
            var table = KeyBindingTable.FromConfig(RemappedConfig()).Value;

            var tutorial = BindingHelpTextBuilder.TutorialText(table);
            var overlay = BindingHelpTextBuilder.HelpOverlayText(table);

            foreach (var line in BindingHelpTextBuilder.KeyboardLines(table))
            {
                Assert.That(tutorial, Does.Contain(line));
                Assert.That(overlay, Does.Contain(line));
            }

            // 重映射后的键名出现、出厂默认键名消失（同一份表，不存在第二份写死的清单）。
            Assert.That(overlay, Does.Contain("Ctrl+Shift+S"));
            Assert.That(overlay, Does.Contain("F1"));
            Assert.That(overlay, Does.Not.Contain("F5"));
            Assert.That(BindingHelpTextBuilder.HelpKeyText(table), Is.EqualTo("F1"));
        }

        [Test]
        public void DesktopTutorial_ListsEveryMouseGestureOfRequirement21()
        {
            var text = BindingHelpTextBuilder.TutorialText(KeyBindingTable.Factory, "desktop");

            Assert.That(text, Does.Contain("桌面模式"));
            Assert.That(text, Does.Contain("滚轮前滚"));
            Assert.That(text, Does.Contain("滚轮后滚"));
            Assert.That(text, Does.Contain("中键"));
            Assert.That(text, Does.Contain("右键"));
            Assert.That(text, Does.Contain("左键"));
            Assert.That(text, Does.Contain("Shift+按住左键拖拽"));
            Assert.That(text, Does.Contain("Ctrl+滚轮"));
            Assert.That(text, Does.Not.Contain(BindingHelpTextBuilder.ControllerSectionTitle));
        }

        [Test]
        public void MouseLines_ShowEffectiveConfiguredSteps()
        {
            var cfg = new InputConfig { WheelStepMm = 2.5f, DragAdvanceMmPerPx = 0.4f, DragRotateDegPerPx = 1.5f };

            var lines = BindingHelpTextBuilder.MouseLines(cfg);

            Assert.That(lines.Any(l => l.Contains("2.5 mm")), Is.True);
            Assert.That(lines.Any(l => l.Contains("0.4 mm")), Is.True);
            Assert.That(lines.Any(l => l.Contains("1.5 度")), Is.True);
        }

        [Test]
        public void VrTutorial_AddsControllerLinesAndKeepsKeyboardBindings()
        {
            var text = BindingHelpTextBuilder.TutorialText(KeyBindingTable.Factory, "vr");

            Assert.That(text, Does.Contain("VR 模式"));
            Assert.That(text, Does.Contain(BindingHelpTextBuilder.ControllerSectionTitle));
            Assert.That(text, Does.Contain("右手柄扳机"));
            Assert.That(text, Does.Contain("左手柄摇杆"));
            Assert.That(text, Does.Contain(BindingHelpTextBuilder.KeyboardSectionTitle));
        }

        [Test]
        public void NullTableOrUnknownMode_FallsBackToFactoryAndDesktop()
        {
            var text = BindingHelpTextBuilder.HelpOverlayText(null, "hologram");

            Assert.That(text, Does.Contain("桌面模式"));
            Assert.That(text, Does.Contain("H"));
            foreach (var line in KeyBindingTable.Factory.HelpLines())
            {
                Assert.That(text, Does.Contain(line));
            }
        }
    }

    /// <summary>任务说明面板的四项内容（Req 15.3）。</summary>
    [TestFixture]
    public sealed class TaskBriefTextBuilderTests
    {
        [Test]
        public void Lines_ContainExactlyTheFourItems()
        {
            var brief = new TaskBrief("MCA_M1_cannulation", "自主动脉弓入口导航至左侧 MCA M1 段",
                "aortic_arch_entry", "MCA_M1_left", 300.0);

            var lines = TaskBriefTextBuilder.Lines(brief);

            Assert.That(lines.Count, Is.EqualTo(4));
            Assert.That(lines[0], Does.StartWith(TaskBriefTextBuilder.DescriptionLabel));
            Assert.That(lines[0], Does.Contain("自主动脉弓入口导航至左侧 MCA M1 段"));
            Assert.That(lines[1], Is.EqualTo("起点：aortic_arch_entry"));
            Assert.That(lines[2], Is.EqualTo("目标段：MCA_M1_left"));
            Assert.That(lines[3], Does.Contain("300"));
            Assert.That(lines[3], Does.Contain("5:00"));

            var text = TaskBriefTextBuilder.Text(brief);
            Assert.That(text, Does.Contain("MCA_M1_cannulation"));
            foreach (var line in lines)
            {
                Assert.That(text, Does.Contain(line));
            }
        }

        [Test]
        public void MissingDescription_IsSynthesizedFromStartAndTarget()
        {
            var brief = new TaskBrief("t1", null, "aortic_arch_entry", "MCA_M1_left", 120.0);

            var description = TaskBriefTextBuilder.DescriptionOf(brief);

            Assert.That(description, Does.Contain("aortic_arch_entry"));
            Assert.That(description, Does.Contain("MCA_M1_left"));
            Assert.That(TaskBriefTextBuilder.Lines(brief)[0], Does.Contain(description));
        }

        [Test]
        public void BlankLabelsAndNonPositiveTimeLimit_GetPlaceholders()
        {
            var brief = new TaskBrief("  ", "   ", null, "", 0.0);

            var lines = TaskBriefTextBuilder.Lines(brief);

            Assert.That(brief.TaskId, Is.EqualTo(TaskBriefTextBuilder.UnspecifiedText));
            Assert.That(lines[1], Does.Contain(TaskBriefTextBuilder.UnspecifiedText));
            Assert.That(lines[2], Does.Contain(TaskBriefTextBuilder.UnspecifiedText));
            Assert.That(lines[3], Does.Contain(TaskBriefTextBuilder.NoTimeLimitText));
            Assert.That(TaskBriefTextBuilder.Lines(null).Count, Is.EqualTo(4));
        }

        [Test]
        public void FormatTimeLimit_RendersSecondsAndMinuteSecondForm()
        {
            Assert.That(TaskBriefTextBuilder.FormatTimeLimit(90.0), Does.Contain("90"));
            Assert.That(TaskBriefTextBuilder.FormatTimeLimit(90.0), Does.Contain("1:30"));
            Assert.That(TaskBriefTextBuilder.FormatTimeLimit(305.5), Does.Contain("305.5"));
            Assert.That(TaskBriefTextBuilder.FormatTimeLimit(double.NaN),
                Is.EqualTo(TaskBriefTextBuilder.NoTimeLimitText));
            Assert.That(TaskBriefTextBuilder.FormatTimeLimit(-1.0),
                Is.EqualTo(TaskBriefTextBuilder.NoTimeLimitText));
        }
    }

    /// <summary>Session 总结面板：全部指标数值 + 达成状态（Req 15.4）。</summary>
    [TestFixture]
    public sealed class SessionSummaryTextBuilderTests
    {
        private static SessionSummaryMessage Summary(bool success, double? ratio, string reason)
        {
            return new SessionSummaryMessage
            {
                SessionId = "s-1",
                TaskId = "MCA_M1_cannulation",
                TraineeAlias = "trainee-a",
                StartedAt = "2025-01-01T10:00:00Z",
                EndedAt = "2025-01-01T10:04:12Z",
                TerminationReason = reason,
                RuntimeMode = "desktop",
                InputSource = "keyboard_mouse",
                Success = success,
                Metrics = new MetricsSnapshot
                {
                    ProcedureTimeS = 252.0,
                    FluoroscopyTimeS = 64.5,
                    ContrastVolumeMl = 12.25,
                    WallContactEvents = 7,
                    CumulativeForceNs = 3.125,
                    PathLengthRatio = ratio,
                    CannulationAttempts = 2
                }
            };
        }

        [Test]
        public void Text_ContainsEveryMetricValueAndAchievedStatus()
        {
            var text = SessionSummaryTextBuilder.Text(Summary(true, 1.234, "success"));

            Assert.That(text, Does.Contain("252"));
            Assert.That(text, Does.Contain("64.5"));
            Assert.That(text, Does.Contain("12.25"));
            Assert.That(text, Does.Contain("7 次"));
            Assert.That(text, Does.Contain("3.125"));
            Assert.That(text, Does.Contain("1.234"));
            Assert.That(text, Does.Contain("2 次"));
            Assert.That(text, Does.Contain(SessionSummaryTextBuilder.AchievedText));
            Assert.That(text, Does.Contain("达成目标"));
            Assert.That(text, Does.Contain("s-1"));
            Assert.That(text, Does.Contain("MCA_M1_cannulation"));
        }

        [Test]
        public void MetricLines_CoverAllSevenMetrics()
        {
            var lines = SessionSummaryTextBuilder.MetricLines(Summary(false, 2.0, "timeout").Metrics);

            Assert.That(lines.Count, Is.EqualTo(7));
            Assert.That(lines.Any(l => l.StartsWith(SessionSummaryTextBuilder.ProcedureTimeLabel)), Is.True);
            Assert.That(lines.Any(l => l.StartsWith(SessionSummaryTextBuilder.FluoroscopyTimeLabel)), Is.True);
            Assert.That(lines.Any(l => l.StartsWith(SessionSummaryTextBuilder.ContrastVolumeLabel)), Is.True);
            Assert.That(lines.Any(l => l.StartsWith(SessionSummaryTextBuilder.WallContactEventsLabel)), Is.True);
            Assert.That(lines.Any(l => l.StartsWith(SessionSummaryTextBuilder.CumulativeForceLabel)), Is.True);
            Assert.That(lines.Any(l => l.StartsWith(SessionSummaryTextBuilder.PathLengthRatioLabel)), Is.True);
            Assert.That(lines.Any(l => l.StartsWith(SessionSummaryTextBuilder.CannulationAttemptsLabel)), Is.True);
        }

        [Test]
        public void NotAchievedSession_ShowsNotAchievedAndTerminationReason()
        {
            var text = SessionSummaryTextBuilder.Text(Summary(false, 1.0, "timeout"));

            Assert.That(text, Does.Contain(SessionSummaryTextBuilder.NotAchievedText));
            Assert.That(text, Does.Contain("超过时间限制"));
            Assert.That(text, Does.Not.Contain($"结果：{SessionSummaryTextBuilder.AchievedText}"));
        }

        [Test]
        public void NullPathLengthRatio_RendersUnavailableExplanation()
        {
            var text = SessionSummaryTextBuilder.Text(Summary(false, null, "diverged_abort"));

            Assert.That(text, Does.Contain(SessionSummaryTextBuilder.PathLengthRatioUnavailableText));
            Assert.That(text, Does.Contain("仿真发散后中止"));
            Assert.That(SessionSummaryTextBuilder.FormatPathLengthRatio(null),
                Is.EqualTo(SessionSummaryTextBuilder.PathLengthRatioUnavailableText));
        }

        [Test]
        public void NullSummary_StillRendersAllMetricsAndNotAchieved()
        {
            var lines = SessionSummaryTextBuilder.Lines(null);

            Assert.That(lines.Any(l => l.Contains(SessionSummaryTextBuilder.NotAchievedText)), Is.True);
            Assert.That(lines.Count(l => l.Contains("：")), Is.GreaterThanOrEqualTo(8));
        }
    }

    /// <summary>降级 / 发散告警的中文说明与恢复选项（Req 15.6、5.5）。</summary>
    [TestFixture]
    public sealed class AlertTextBuilderTests
    {
        private static DiagnosticAlert Alert(string code, string message = "求解残差超过阈值") =>
            new DiagnosticAlert { Code = code, Severity = "error", Message = message };

        [Test]
        public void DivergedAlert_HasChineseExplanationAndBothRecoveryOptions()
        {
            var presentation = AlertTextBuilder.Build(Alert(AlertTextBuilder.SimulationDiverged));

            Assert.That(presentation, Is.Not.Null);
            Assert.That(presentation!.Explanation, Is.Not.Empty);
            Assert.That(presentation.Text, Does.Contain("仿真发散"));
            Assert.That(presentation.Text, Does.Contain("求解残差超过阈值"));
            Assert.That(presentation.RequiresUserChoice, Is.True);
            Assert.That(presentation.RecoveryActions,
                Is.EqualTo(new[] { "restore_snapshot", "abort" }));
            Assert.That(presentation.Options.Count, Is.EqualTo(2));
            Assert.That(presentation.Text, Does.Contain("恢复"));
            Assert.That(presentation.Text, Does.Contain("中止本次 Session"));
        }

        [Test]
        public void DegradedAlert_HasChineseExplanationAndAContinueOption()
        {
            var presentation = AlertTextBuilder.Build(Alert(AlertTextBuilder.SimulationDegraded, " "));

            Assert.That(presentation, Is.Not.Null);
            Assert.That(presentation!.Explanation, Is.EqualTo(AlertTextBuilder.DegradedExplanation));
            Assert.That(presentation.Detail, Is.Null);          // 空白提示不渲染成空行
            Assert.That(presentation.RequiresUserChoice, Is.False);
            Assert.That(presentation.Options, Is.Not.Empty);
            Assert.That(presentation.RecoveryActions, Is.Empty); // 降级无需下发 recovery 命令
            Assert.That(presentation.Text, Does.Contain("降低仿真精度"));
        }

        [Test]
        public void UnknownCodeOrNullAlert_YieldsNoPanel()
        {
            Assert.That(AlertTextBuilder.Build(null), Is.Null);
            Assert.That(AlertTextBuilder.Build(Alert("meteor_strike")), Is.Null);
            Assert.That(AlertTextBuilder.Handles("simulation_diverged"), Is.True);
            Assert.That(AlertTextBuilder.Handles(null), Is.False);
        }

        [Test]
        public void OtherKnownAlertCodes_AlsoRenderChineseText()
        {
            foreach (var code in MessageEnums.AlertCodes)
            {
                var presentation = AlertTextBuilder.Build(Alert(code));

                Assert.That(presentation, Is.Not.Null, code);
                Assert.That(presentation!.Code, Is.EqualTo(code));
                Assert.That(presentation.Title, Is.Not.Empty);
                Assert.That(presentation.Explanation, Is.Not.Empty);
                Assert.That(presentation.Lines(), Is.Not.Empty);
            }
        }
    }

    /// <summary>帮助叠加层可见性 = 切换次数奇偶（Req 21.19）。</summary>
    [TestFixture]
    public sealed class HelpOverlayStateTests
    {
        [Test]
        public void VisibilityEqualsParityOfToggleCount()
        {
            var state = new HelpOverlayState();

            Assert.That(state.IsVisible, Is.False);
            Assert.That(state.ToggleCount, Is.EqualTo(0));

            for (var i = 1; i <= 9; i++)
            {
                state.Toggle();
                Assert.That(state.ToggleCount, Is.EqualTo(i));
                Assert.That(state.IsVisible, Is.EqualTo(i % 2 == 1), $"第 {i} 次切换");
            }

            state.Reset();
            Assert.That(state.IsVisible, Is.False);
            Assert.That(state.ToggleCount, Is.EqualTo(0));
        }

        [Test]
        public void Handle_OnlyHelpBindingToggles()
        {
            var state = new HelpOverlayState();

            Assert.That(state.Handle("H"), Is.True);
            Assert.That(state.IsVisible, Is.True);

            Assert.That(state.Handle("F2"), Is.False);   // 透视切换
            Assert.That(state.Handle("Q"), Is.False);    // 未绑定
            Assert.That(state.Handle(string.Empty), Is.False);
            Assert.That(state.ToggleCount, Is.EqualTo(1));

            Assert.That(state.Handle("h"), Is.True);     // 键名大小写不敏感
            Assert.That(state.IsVisible, Is.False);
        }

        [Test]
        public void RemappedHelpKey_TogglesInsteadOfFactoryKey()
        {
            var cfg = new BindingsSection { HelpOverlay = "F1" };
            var table = KeyBindingTable.FromConfig(cfg).Value;
            var state = new HelpOverlayState(table, "desktop");

            Assert.That(state.ToggleKeyText, Is.EqualTo("F1"));
            Assert.That(state.Handle("H"), Is.False);
            Assert.That(state.Handle("F1"), Is.True);
            Assert.That(state.IsVisible, Is.True);
        }

        [Test]
        public void VisibleText_IsEmptyWhileHiddenAndFullHelpWhileShown()
        {
            var state = new HelpOverlayState(KeyBindingTable.Factory, "desktop");

            Assert.That(state.VisibleText(), Is.Empty);
            Assert.That(state.VisibleLines(), Is.Empty);

            state.Toggle();

            Assert.That(state.VisibleText(), Is.EqualTo(state.ContentText()));
            Assert.That(state.VisibleLines(), Is.EqualTo(state.ContentLines()));
            foreach (var line in KeyBindingTable.Factory.HelpLines())
            {
                Assert.That(state.VisibleText(), Does.Contain(line));
            }
        }
    }
}
