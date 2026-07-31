using System.Collections.Generic;
using System.Linq;
using CerebroVR.Core.Config;
using CerebroVR.Core.Input;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Input
{
    /// <summary>绑定表加载与解析（Req 16.5、20.10、21.2、21.4、21.16–21.18、21.22）。</summary>
    [TestFixture]
    public sealed class KeyBindingTableTests
    {
        /// <summary>与 config/simulator.yaml 的 bindings 段一致的配置段。</summary>
        private static BindingsSection ShippedConfig()
        {
            var cfg = new BindingsSection
            {
                ToggleFluoroscopy = "F2",
                InjectContrast = "C",
                DeploymentTrigger = "Space",
                SessionStartStop = "F5",
                HelpOverlay = "H",
                FitView = "F",
                FollowTip = "T"
            };
            cfg.SelectInstrument["1"] = "gw_1";
            cfg.SelectInstrument["2"] = "cath_1";
            return cfg;
        }

        [Test]
        public void FromConfig_ShippedBindings_ResolveEveryAction()
        {
            var table = KeyBindingTable.FromConfig(ShippedConfig()).Value;

            Assert.That(table.Resolve(InputChord.Parse("1")), Is.EqualTo(ActionId.SelectInstrument));
            Assert.That(table.ResolveInstrument(InputChord.Parse("1")), Is.EqualTo("gw_1"));
            Assert.That(table.ResolveInstrument(InputChord.Parse("2")), Is.EqualTo("cath_1"));
            Assert.That(table.Resolve(InputChord.Parse("Space")), Is.EqualTo(ActionId.DeploymentTrigger));
            Assert.That(table.Resolve(InputChord.Parse("F2")), Is.EqualTo(ActionId.ToggleFluoroscopy));
            Assert.That(table.Resolve(InputChord.Parse("C")), Is.EqualTo(ActionId.InjectContrast));
            Assert.That(table.Resolve(InputChord.Parse("F5")), Is.EqualTo(ActionId.SessionStartStop));
            Assert.That(table.Resolve(InputChord.Parse("H")), Is.EqualTo(ActionId.HelpOverlay));
            Assert.That(table.Resolve(InputChord.Parse("F")), Is.EqualTo(ActionId.FitView));
            Assert.That(table.Resolve(InputChord.Parse("T")), Is.EqualTo(ActionId.FollowTip));
            Assert.That(table.Resolve(InputChord.Parse("Q")), Is.Null);

            // 每个动作都有绑定，动作名取自 InputActions（与 instrument_type / 模式无关，Req 20.10）。
            foreach (ActionId action in System.Enum.GetValues(typeof(ActionId)))
            {
                Assert.That(table.BindingsFor(action), Is.Not.Empty, $"{action} 未绑定");
            }

            Assert.That(table.Bindings.Select(b => b.ActionName),
                Is.All.Matches<string>(name => !string.IsNullOrEmpty(name)));
        }

        [Test]
        public void Resolve_KeyNameIsCaseInsensitiveAndModifiersAreSignificant()
        {
            var table = KeyBindingTable.FromConfig(ShippedConfig()).Value;

            Assert.That(table.Resolve(InputChord.Parse("space")), Is.EqualTo(ActionId.DeploymentTrigger));
            Assert.That(table.Resolve(new InputChord("spacebar")), Is.EqualTo(ActionId.DeploymentTrigger));
            Assert.That(table.Resolve(new InputChord("F", ctrl: true)), Is.Null);
            Assert.That(table.Resolve(new InputChord("F", shift: true)), Is.Null);
        }

        [Test]
        public void FromConfig_RemappedBindings_TakeEffectAndOldKeysGoAway()
        {
            var cfg = ShippedConfig();
            cfg.SessionStartStop = "Ctrl+Shift+S";
            cfg.ToggleFluoroscopy = "F9";

            var table = KeyBindingTable.FromConfig(cfg).Value;

            Assert.That(table.Resolve(new InputChord("s", ctrl: true, shift: true)),
                Is.EqualTo(ActionId.SessionStartStop));
            Assert.That(table.Resolve(InputChord.Parse("F5")), Is.Null);
            Assert.That(table.Resolve(InputChord.Parse("F9")), Is.EqualTo(ActionId.ToggleFluoroscopy));
            Assert.That(table.Resolve(InputChord.Parse("F2")), Is.Null);
        }

        [Test]
        public void FromConfig_DuplicateMapping_ReturnsBindingConflict()
        {
            var cfg = ShippedConfig();
            cfg.FollowTip = "H"; // 与 help_overlay 撞键

            var result = KeyBindingTable.FromConfig(cfg);

            Assert.That(result.IsErr, Is.True);
            Assert.That(result.Error.Code, Is.EqualTo("binding_conflict"));
            Assert.That(result.Error.Chord, Is.EqualTo("H"));
            Assert.That(result.Error.Message, Does.Contain("H"));
            Assert.That(result.Error.Actions, Is.EquivalentTo(new[] { "help_overlay", "follow_tip" }));
        }

        [Test]
        public void FromConfig_SelectKeyCollidingWithCommandKey_IsAlsoAConflict()
        {
            var cfg = ShippedConfig();
            cfg.SelectInstrument["F"] = "cath_2"; // 与 fit_view 撞键

            var result = KeyBindingTable.FromConfig(cfg);

            Assert.That(result.IsErr, Is.True);
            Assert.That(result.Error.Code, Is.EqualTo("binding_conflict"));
            Assert.That(result.Error.Actions, Does.Contain("select_instrument"));
        }

        [Test]
        public void FromConfigOrFactory_OnConflict_FallsBackToFactoryDefaults()
        {
            var cfg = ShippedConfig();
            cfg.FitView = "H"; // 冲突：整表拒绝加载

            var table = KeyBindingTable.FromConfigOrFactory(cfg, out var error);

            Assert.That(error, Is.Not.Null);
            Assert.That(error!.Code, Is.EqualTo("binding_conflict"));
            Assert.That(table, Is.SameAs(KeyBindingTable.Factory));
            Assert.That(table.Resolve(InputChord.Parse("F")), Is.EqualTo(ActionId.FitView));
            Assert.That(table.Resolve(InputChord.Parse("H")), Is.EqualTo(ActionId.HelpOverlay));
            Assert.That(table.ResolveInstrument(InputChord.Parse("1")), Is.EqualTo("gw_1"));
            Assert.That(table.ResolveInstrument(InputChord.Parse("2")), Is.EqualTo("cath_1"));
        }

        [Test]
        public void FromConfig_NullOrEmptySection_YieldsFactoryEquivalentTable()
        {
            var fromNull = KeyBindingTable.FromConfig(null).Value;
            var fromEmpty = KeyBindingTable.FromConfig(new BindingsSection()).Value;

            foreach (var table in new[] { fromNull, fromEmpty })
            {
                Assert.That(table.Bindings.Count, Is.EqualTo(KeyBindingTable.Factory.Bindings.Count));
                foreach (var expected in KeyBindingTable.Factory.Bindings)
                {
                    var actual = table.ResolveBinding(expected.Chord);
                    Assert.That(actual, Is.Not.Null, $"{expected.Chord} 未解析");
                    Assert.That(actual!.Action, Is.EqualTo(expected.Action));
                    Assert.That(actual.InstrumentId, Is.EqualTo(expected.InstrumentId));
                }
            }
        }

        [Test]
        public void FromConfig_BlankFieldFallsBackToItsFactoryDefaultOnly()
        {
            var cfg = ShippedConfig();
            cfg.InjectContrast = "   ";
            cfg.SessionStartStop = "F6";

            var table = KeyBindingTable.FromConfig(cfg).Value;

            Assert.That(table.Resolve(InputChord.Parse("C")), Is.EqualTo(ActionId.InjectContrast));
            Assert.That(table.Resolve(InputChord.Parse("F6")), Is.EqualTo(ActionId.SessionStartStop));
        }

        [Test]
        public void FromConfig_ExtraNumberKeys_BindFutureInstrumentTypes()
        {
            var cfg = ShippedConfig();
            cfg.SelectInstrument["3"] = "stent_1";
            cfg.SelectInstrument["10"] = "coil_1";

            var table = KeyBindingTable.FromConfig(cfg).Value;

            Assert.That(table.ResolveInstrument(InputChord.Parse("3")), Is.EqualTo("stent_1"));
            Assert.That(table.ResolveInstrument(InputChord.Parse("10")), Is.EqualTo("coil_1"));
            Assert.That(table.SelectBindings().Select(b => b.InstrumentId),
                Is.EqualTo(new[] { "gw_1", "cath_1", "stent_1", "coil_1" }));
        }

        [Test]
        public void HelpLines_ListEveryBinding()
        {
            var table = KeyBindingTable.FromConfig(ShippedConfig()).Value;

            var lines = table.HelpLines();

            Assert.That(lines.Count, Is.EqualTo(table.Bindings.Count));
            Assert.That(lines.Any(l => l.Contains("F5") && l.Contains("Session")), Is.True);
            Assert.That(lines.Any(l => l.Contains("1") && l.Contains("gw_1")), Is.True);
        }

        [Test]
        public void ParsedTable_IsIndependentOfInstrumentTypeAndRuntimeMode()
        {
            // 同一份 bindings 段在 desktop 与 vr 配置下解析出完全相同的表（Req 20.10）。
            var desktopYaml = SimulatorConfig.Defaults();
            desktopYaml.RuntimeMode = "desktop";
            var vrYaml = SimulatorConfig.Defaults();
            vrYaml.RuntimeMode = "vr";
            vrYaml.InputSource = "vr_controller";

            var desktop = KeyBindingTable.FromConfig(desktopYaml.Bindings).Value;
            var vr = KeyBindingTable.FromConfig(vrYaml.Bindings).Value;

            Assert.That(Describe(desktop), Is.EqualTo(Describe(vr)));
        }

        private static List<string> Describe(KeyBindingTable table) =>
            table.Bindings.Select(b => b.ToString()).ToList();
    }

    /// <summary>活动器械选择与 HUD 文本（Req 21.2、21.3、21.4）。</summary>
    [TestFixture]
    public sealed class ActiveInstrumentSelectorTests
    {
        [Test]
        public void DefaultActiveInstrument_IsFirstSelectBindingTarget()
        {
            var selector = new ActiveInstrumentSelector();

            Assert.That(selector.ActiveInstrumentId, Is.EqualTo("gw_1"));
            Assert.That(selector.ActiveInstrumentType, Is.EqualTo("guidewire"));
            Assert.That(selector.SelectableInstrumentIds(), Is.EqualTo(new[] { "gw_1", "cath_1" }));
        }

        [Test]
        public void Handle_LastMatchedSelectBindingWins()
        {
            var selector = new ActiveInstrumentSelector();

            Assert.That(selector.Handle("2"), Is.True);
            Assert.That(selector.ActiveInstrumentId, Is.EqualTo("cath_1"));

            Assert.That(selector.Handle("1"), Is.True);
            Assert.That(selector.ActiveInstrumentId, Is.EqualTo("gw_1"));

            Assert.That(selector.Handle("2"), Is.True);
            Assert.That(selector.Handle("2"), Is.True);         // 幂等：连续命中同一目标
            Assert.That(selector.ActiveInstrumentId, Is.EqualTo("cath_1"));
        }

        [Test]
        public void Handle_NonSelectOrUnboundInput_LeavesActiveInstrumentUnchanged()
        {
            var selector = new ActiveInstrumentSelector();
            selector.Handle("2");

            Assert.That(selector.Handle("F2"), Is.False);       // 透视切换
            Assert.That(selector.Handle("Space"), Is.False);    // Deployment
            Assert.That(selector.Handle("Q"), Is.False);        // 未绑定
            Assert.That(selector.Handle(string.Empty), Is.False);
            Assert.That(selector.ActiveInstrumentId, Is.EqualTo("cath_1"));
        }

        [Test]
        public void HudText_ContainsIdentifierAndType()
        {
            var selector = new ActiveInstrumentSelector();

            Assert.That(selector.HudText, Does.Contain("gw_1"));
            Assert.That(selector.HudText, Does.Contain("guidewire"));
            Assert.That(selector.HudText, Does.Contain("导丝"));

            selector.Handle("2");

            Assert.That(selector.HudText, Does.Contain("cath_1"));
            Assert.That(selector.HudText, Does.Contain("catheter"));
            Assert.That(selector.HudText, Does.Contain("导管"));
        }

        [Test]
        public void FutureInstrumentType_IsSelectableAndShownOnHud()
        {
            var cfg = new BindingsSection();
            cfg.SelectInstrument["1"] = "gw_1";
            cfg.SelectInstrument["2"] = "cath_1";
            cfg.SelectInstrument["3"] = "stent_1";
            var table = KeyBindingTable.FromConfig(cfg).Value;

            var selector = new ActiveInstrumentSelector(table)
                .RegisterInstrumentType("stent_1", "stent");

            Assert.That(selector.Handle("3"), Is.True);
            Assert.That(selector.ActiveInstrumentId, Is.EqualTo("stent_1"));
            Assert.That(selector.ActiveInstrumentType, Is.EqualTo("stent"));
            Assert.That(selector.HudText, Does.Contain("stent_1"));
            Assert.That(selector.HudText, Does.Contain("支架"));
        }

        [Test]
        public void UnregisteredInstrument_StillSelectableWithUnknownType()
        {
            var cfg = new BindingsSection();
            cfg.SelectInstrument["4"] = "mystery_1";
            var selector = new ActiveInstrumentSelector(KeyBindingTable.FromConfig(cfg).Value);

            Assert.That(selector.Handle("4"), Is.True);
            Assert.That(selector.ActiveInstrumentType, Is.EqualTo("unknown"));
            Assert.That(selector.HudText, Does.Contain("mystery_1"));
        }

        [Test]
        public void RegisterInstrumentType_RejectsTypesOutsideTheEnum()
        {
            var selector = new ActiveInstrumentSelector()
                .RegisterInstrumentType("gw_1", "laser_wire");

            Assert.That(selector.ActiveInstrumentType, Is.EqualTo("guidewire"));
        }
    }
}
