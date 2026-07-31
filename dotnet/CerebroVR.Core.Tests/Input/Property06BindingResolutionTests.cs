// Feature: cerebro-vr-simulator, Property 6: 绑定解析与活动器械选择 ——
// 对于任意合法的绑定配置与任意输入序列，每个输入组合被解析到的动作恒等于配置中声明的动作，
// 且该解析结果不随 instrument_type 与 Runtime_Mode 变化；活动 Instrument 恒等于序列中
// 最后一个命中选择绑定的目标，HUD 文本包含该器械的标识与类型；存在重复映射的绑定配置在加载期被拒绝。
using System;
using System.Collections.Generic;
using System.Linq;
using CerebroVR.Core.Bus;
using CerebroVR.Core.Config;
using CerebroVR.Core.Input;
using CsCheck;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Input
{
    /// <summary>
    /// Property 6 的属性测试（design.md「Correctness Properties」）。被测目标为
    /// <see cref="KeyBindingTable"/> 与 <see cref="ActiveInstrumentSelector"/>，均为纯逻辑，
    /// 不引用 UnityEngine，故可在 <c>dotnet test</c> 下跑满 100 次随机迭代（Req 17.5）。
    /// </summary>
    [TestFixture]
    public sealed class Property06BindingResolutionTests
    {
        /// <summary>随机化迭代次数（design.md 属性测试规约：每条属性至少 100 次）。</summary>
        private const int Iterations = 100;

        private const int MaxSequence = 10;

        /// <summary>7 个非选择动作 + 最多 5 条器械选择绑定，故候选键位池至少需要 12 项，另留尾部作未绑定输入。</summary>
        private const int MaxSelectEntries = 5;

        /// <summary>与 <see cref="BindingsSection"/> 的字段一一对应，顺序同 KeyBindingTable 的枚举顺序。</summary>
        private static readonly ActionId[] SimpleActions =
        {
            ActionId.DeploymentTrigger,
            ActionId.ToggleFluoroscopy,
            ActionId.InjectContrast,
            ActionId.SessionStartStop,
            ActionId.HelpOverlay,
            ActionId.FitView,
            ActionId.FollowTip
        };

        /// <summary>互不相同（规范化后亦不相同）的候选键位文本，含数字键、功能键、修饰组合与大小写混写。</summary>
        private static readonly string[] ChordPool =
        {
            "1", "2", "3", "4", "5", "6", "7", "8", "9", "0",
            "F1", "F2", "F3", "F5", "F9",
            "A", "B", "C", "D", "H", "T", "Q", "Z",
            "space",
            "Ctrl+F5", "Shift+S", "Alt+D", "Ctrl+Shift+K", "ctrl+alt+m"
        };

        /// <summary>恒不出现在绑定表中的输入：空组合、空白、未绑定的按键（Req 21.22 的「未绑定输入无动作」）。</summary>
        private static readonly string[] JunkChords = { "", "   ", "PageUp", "Ctrl+Alt+Z", "F12" };

        /// <summary>目标器械标识池，含未来才会出现的 stent / coil / balloon 等类型的器械（Req 21.4、20.10）。</summary>
        private static readonly string[] InstrumentIds =
        {
            InputConfig.DefaultGuidewireId, InputConfig.DefaultCatheterId,
            "gw_2", "stent_1", "coil_1", "balloon_1", "future_dev_9"
        };

        /// <summary>Runtime_Mode 的两种取值：解析结果必须与之无关（Req 20.10、16.2）。</summary>
        private static readonly string[] RuntimeModes = MessageEnums.RuntimeModes;

        [Test]
        public void Property06_BindingResolution()
        {
            // ---- 合法配置 × 任意输入序列 ----
            LegalCaseGen().Sample(c => AssertLegalCase(c), iter: Iterations);

            // ---- 重复映射的配置在加载期被拒绝 ----
            ConflictCaseGen().Sample(c => AssertConflictRejected(c), iter: Iterations);
        }

        // ------------------------------------------------------------------
        // 合法配置
        // ------------------------------------------------------------------
        private static void AssertLegalCase(LegalCase c)
        {
            var loaded = KeyBindingTable.FromConfig(c.Config);
            Assert.That(loaded.IsOk, Is.True, $"合法配置应加载成功：{c}");
            var table = loaded.Value;

            // (1) 每条声明恒解析到配置中声明的动作与目标器械。
            foreach (var pair in c.Expected)
            {
                var chord = pair.Key;
                var expected = pair.Value;

                Assert.That(table.Resolve(chord), Is.EqualTo(expected.Action), $"{chord} 的动作解析错误：{c}");

                var binding = table.ResolveBinding(chord);
                Assert.That(binding, Is.Not.Null);
                Assert.That(binding!.Action, Is.EqualTo(expected.Action));
                Assert.That(binding.ActionName, Is.EqualTo(KeyBindingTable.ActionName(expected.Action)));
                Assert.That(table.ResolveInstrument(chord), Is.EqualTo(expected.InstrumentId),
                    $"{chord} 的目标器械解析错误：{c}");
            }

            Assert.That(table.SelectBindings().Count, Is.EqualTo(c.SelectEntries.Count));
            Assert.That(table.HelpLines().Count, Is.EqualTo(table.Bindings.Count));

            // (2) 解析结果与 Runtime_Mode 无关：把同一份绑定段装进 desktop / vr 两份 SimulatorConfig，
            //     由各自的 bindings 段加载出的表对同一输入序列给出逐项一致的解析结果（Req 20.10、16.2）。
            var perMode = new Dictionary<string, List<ActionId?>>();
            var perModeInstrument = new Dictionary<string, List<string?>>();
            foreach (var mode in RuntimeModes)
            {
                var modeConfig = new SimulatorConfig { RuntimeMode = mode };
                CopyBindings(c.Config, modeConfig.Bindings);
                Assert.That(modeConfig.RuntimeMode, Is.EqualTo(mode));

                var modeTable = KeyBindingTable.FromConfig(modeConfig.Bindings);
                Assert.That(modeTable.IsOk, Is.True, $"{mode} 模式下合法配置应加载成功：{c}");
                perMode[mode] = c.Sequence.Select(ch => modeTable.Value.Resolve(ch)).ToList();
                perModeInstrument[mode] = c.Sequence.Select(ch => modeTable.Value.ResolveInstrument(ch)).ToList();
                Assert.That(modeTable.Value.HelpLines(), Is.EqualTo(table.HelpLines()));
            }

            Assert.That(perMode[RuntimeModes[1]], Is.EqualTo(perMode[RuntimeModes[0]]),
                $"解析结果随 Runtime_Mode 变化：{c}");
            Assert.That(perModeInstrument[RuntimeModes[1]], Is.EqualTo(perModeInstrument[RuntimeModes[0]]));

            // 序列中每个输入的解析恒等于「配置声明」或「未绑定」。
            foreach (var chord in c.Sequence)
            {
                var expected = c.Expected.TryGetValue(chord, out var decl) ? decl.Action : (ActionId?)null;
                Assert.That(table.Resolve(chord), Is.EqualTo(expected), $"{chord} 的解析与配置声明不符：{c}");
            }

            // (3) 活动 Instrument 恒等于序列中最后一个命中选择绑定的目标。
            var selector = new ActiveInstrumentSelector(table, c.InitialInstrumentId);
            foreach (var reg in c.Registrations)
            {
                selector.RegisterInstrumentType(reg.Key, reg.Value);
            }

            // 同一张表、不同的 instrument_type 登记：选择判定不得因类型而变化（Req 20.10、21.4）。
            var typeAgnostic = new ActiveInstrumentSelector(table, c.InitialInstrumentId);
            foreach (var id in InstrumentIds)
            {
                typeAgnostic.RegisterInstrumentType(id, MessageEnums.InstrumentTypes[2]); // 全部登记为 stent
            }

            var expectedActive = c.InitialInstrumentId;
            for (var i = 0; i < c.Sequence.Count; i++)
            {
                var chord = c.Sequence[i];
                var isSelect = c.Expected.TryGetValue(chord, out var decl) &&
                               decl.Action == ActionId.SelectInstrument;

                var handled = selector.Handle(chord);
                var handledAgnostic = typeAgnostic.Handle(chord);

                Assert.That(handled, Is.EqualTo(isSelect), $"第 {i} 个输入 {chord} 的消费判定错误：{c}");
                Assert.That(handledAgnostic, Is.EqualTo(handled), $"选择判定随 instrument_type 变化：{c}");

                if (isSelect)
                {
                    expectedActive = decl.InstrumentId!;
                }

                Assert.That(selector.ActiveInstrumentId, Is.EqualTo(expectedActive),
                    $"第 {i} 个输入后的活动器械错误：{c}");
                Assert.That(typeAgnostic.ActiveInstrumentId, Is.EqualTo(selector.ActiveInstrumentId),
                    $"活动器械随 instrument_type 变化：{c}");

                // (4) HUD 文本恒包含活动器械的标识与类型。
                Assert.That(selector.HudText, Does.Contain(selector.ActiveInstrumentId));
                Assert.That(selector.HudText, Does.Contain(selector.ActiveInstrumentType));
            }

            var lastSelect = LastSelectTarget(c);
            Assert.That(selector.ActiveInstrumentId,
                Is.EqualTo(lastSelect ?? c.InitialInstrumentId),
                $"活动器械不等于最后一次命中选择绑定的目标：{c}");
        }

        private static string? LastSelectTarget(LegalCase c)
        {
            string? target = null;
            foreach (var chord in c.Sequence)
            {
                if (c.Expected.TryGetValue(chord, out var decl) && decl.Action == ActionId.SelectInstrument)
                {
                    target = decl.InstrumentId;
                }
            }

            return target;
        }

        // ------------------------------------------------------------------
        // 冲突配置
        // ------------------------------------------------------------------
        private static void AssertConflictRejected(ConflictCase c)
        {
            var result = KeyBindingTable.FromConfig(c.Config);

            Assert.That(result.IsOk, Is.False, $"重复映射的配置应被拒绝：{c}");
            Assert.That(result.Error.Code, Is.EqualTo(BindingErrorCodes.BindingConflict), $"错误码错误：{c}");
            Assert.That(result.Error.Chord, Is.EqualTo(c.DuplicatedChord.ToString()), $"冲突组合文本错误：{c}");
            Assert.That(result.Error.Actions.Count, Is.EqualTo(2));
            Assert.That(result.Error.Actions.OrderBy(a => a, StringComparer.Ordinal),
                Is.EqualTo(c.ExpectedActionNames.OrderBy(a => a, StringComparer.Ordinal)), $"冲突动作对错误：{c}");
            Assert.That(result.Error.Message, Is.Not.Empty);

            // 拒绝加载后回落到出厂默认：启动不因键位配置而失败（Req 21.22）。
            var table = KeyBindingTable.FromConfigOrFactory(c.Config, out var error);
            Assert.That(error, Is.Not.Null);
            Assert.That(error!.Code, Is.EqualTo(BindingErrorCodes.BindingConflict));
            Assert.That(table, Is.SameAs(KeyBindingTable.Factory));
            Assert.That(table.Resolve(InputChord.Parse(KeyBindingTable.DefaultToggleFluoroscopy)),
                Is.EqualTo(ActionId.ToggleFluoroscopy));
            Assert.That(table.Resolve(InputChord.Parse(KeyBindingTable.DefaultSessionStartStop)),
                Is.EqualTo(ActionId.SessionStartStop));
            Assert.That(table.Resolve(InputChord.Parse(KeyBindingTable.DefaultDeploymentTrigger)),
                Is.EqualTo(ActionId.DeploymentTrigger));
            Assert.That(table.ResolveInstrument(InputChord.Parse(KeyBindingTable.DefaultSelectKeys[0])),
                Is.EqualTo(InputConfig.DefaultGuidewireId));
            Assert.That(table.ResolveInstrument(InputChord.Parse(KeyBindingTable.DefaultSelectKeys[1])),
                Is.EqualTo(InputConfig.DefaultCatheterId));
        }

        // ------------------------------------------------------------------
        // 生成器
        // ------------------------------------------------------------------

        /// <summary>合法绑定配置 + 混合了已绑定/未绑定组合的输入序列。</summary>
        private static Gen<LegalCase> LegalCaseGen() =>
            Gen.Select(
                Gen.Int[0, 9999].Array[ChordPool.Length],                       // 键位池的随机排列（互不相同）
                Gen.Int[1, MaxSelectEntries],                                    // 器械选择条目数（含后续类型的数字键）
                Gen.Int[0, InstrumentIds.Length - 1].Array[MaxSelectEntries],    // 每条选择绑定的目标器械
                Gen.Int[0, (ChordPool.Length + JunkChords.Length) * 4 - 1].Array[0, MaxSequence], // 输入序列
                Gen.Int[0, MessageEnums.InstrumentTypes.Length].Array[InstrumentIds.Length],      // 类型登记（越界=不登记）
                Gen.Int[0, InstrumentIds.Length],                                // 初始活动器械（越界=专用种子标识）
                (sortKeys, selectCount, targets, sequence, types, initial) =>
                    BuildLegalCase(sortKeys, selectCount, targets, sequence, types, initial));

        private static LegalCase BuildLegalCase(int[] sortKeys, int selectCount, int[] targets,
            int[] sequence, int[] types, int initial)
        {
            var order = Order(sortKeys);
            var cfg = new BindingsSection();
            var expected = new Dictionary<InputChord, Declaration>();
            var selectEntries = new List<KeyValuePair<string, string>>();

            // 器械选择：随机键位 → 随机目标器械（Req 21.2、21.4）。
            for (var i = 0; i < selectCount; i++)
            {
                var key = ChordPool[order[i]];
                var instrumentId = InstrumentIds[targets[i] % InstrumentIds.Length];
                cfg.SelectInstrument[key] = instrumentId;
                selectEntries.Add(new KeyValuePair<string, string>(key, instrumentId));
                expected[InputChord.Parse(key)] = new Declaration(ActionId.SelectInstrument, instrumentId);
            }

            // 其余 7 个动作：每个动作一个互不相同的随机键位（Req 10.2、21.16–21.18、16.5）。
            for (var i = 0; i < SimpleActions.Length; i++)
            {
                var text = ChordPool[order[selectCount + i]];
                Assign(cfg, SimpleActions[i], text);
                expected[InputChord.Parse(text)] = new Declaration(SimpleActions[i], null);
            }

            // 输入序列：已绑定组合、池中未绑定组合、空/空白/未绑定按键的任意穿插，并混入大小写与空格变体。
            var candidates = new List<string>();
            for (var i = 0; i < ChordPool.Length; i++)
            {
                candidates.Add(ChordPool[order[i]]);
            }

            candidates.AddRange(JunkChords);

            var chords = new List<InputChord>();
            foreach (var raw in sequence)
            {
                var index = (raw / 4) % candidates.Count;
                chords.Add(InputChord.Parse(Vary(candidates[index], raw % 4)));
            }

            var registrations = new List<KeyValuePair<string, string>>();
            for (var i = 0; i < InstrumentIds.Length; i++)
            {
                var typeIndex = types[i];
                if (typeIndex < MessageEnums.InstrumentTypes.Length)
                {
                    registrations.Add(new KeyValuePair<string, string>(
                        InstrumentIds[i], MessageEnums.InstrumentTypes[typeIndex]));
                }
            }

            var initialId = initial < InstrumentIds.Length ? InstrumentIds[initial] : "seed_dev_0";
            return new LegalCase(cfg, expected, chords, selectEntries, registrations, initialId);
        }

        /// <summary>把一条合法配置强制制造出重复映射：同一组合落到两个动作上。</summary>
        private static Gen<ConflictCase> ConflictCaseGen() =>
            Gen.Select(
                Gen.Int[0, 9999].Array[ChordPool.Length],
                Gen.Int[1, MaxSelectEntries],
                Gen.Int[0, InstrumentIds.Length - 1].Array[MaxSelectEntries],
                Gen.Int[0, 2],                                   // 冲突形态：动作↔动作 / 动作↔选择 / 选择↔选择
                Gen.Int[0, 999].Array[3],                        // 参与冲突的字段下标
                Gen.Int[0, 3],                                   // 重复文本的大小写/空格变体
                (sortKeys, selectCount, targets, variant, knobs, textVariant) =>
                    BuildConflictCase(sortKeys, selectCount, targets, variant, knobs, textVariant));

        private static ConflictCase BuildConflictCase(int[] sortKeys, int selectCount, int[] targets,
            int variant, int[] knobs, int textVariant)
        {
            var order = Order(sortKeys);
            var cfg = new BindingsSection();
            var selectKeys = new List<string>();

            for (var i = 0; i < selectCount; i++)
            {
                var key = ChordPool[order[i]];
                cfg.SelectInstrument[key] = InstrumentIds[targets[i] % InstrumentIds.Length];
                selectKeys.Add(key);
            }

            var simpleTexts = new string[SimpleActions.Length];
            for (var i = 0; i < SimpleActions.Length; i++)
            {
                simpleTexts[i] = ChordPool[order[selectCount + i]];
                Assign(cfg, SimpleActions[i], simpleTexts[i]);
            }

            var fieldA = knobs[0] % SimpleActions.Length;
            var fieldB = (fieldA + 1 + knobs[1] % (SimpleActions.Length - 1)) % SimpleActions.Length;
            var selectPick = knobs[2] % selectKeys.Count;

            string duplicatedText;
            string[] expectedActions;
            switch (variant)
            {
                case 0: // 两个非选择动作共用一个组合
                    duplicatedText = simpleTexts[fieldB];
                    Assign(cfg, SimpleActions[fieldA], Vary(duplicatedText, textVariant));
                    expectedActions = new[]
                    {
                        KeyBindingTable.ActionName(SimpleActions[Math.Min(fieldA, fieldB)]),
                        KeyBindingTable.ActionName(SimpleActions[Math.Max(fieldA, fieldB)])
                    };
                    break;
                case 1: // 非选择动作与器械选择共用一个组合
                    duplicatedText = selectKeys[selectPick];
                    Assign(cfg, SimpleActions[fieldA], Vary(duplicatedText, textVariant));
                    expectedActions = new[]
                    {
                        KeyBindingTable.ActionName(ActionId.SelectInstrument),
                        KeyBindingTable.ActionName(SimpleActions[fieldA])
                    };
                    break;
                default: // 两条器械选择绑定共用一个组合（键名文本不同、规范化后相同）
                    duplicatedText = selectKeys[selectPick];
                    // 带空格的写法与原键名恒为不同的字典键，但 Parse 后是同一个组合。
                    cfg.SelectInstrument[Vary(duplicatedText, 3)] =
                        InstrumentIds[targets[0] % InstrumentIds.Length];
                    expectedActions = new[]
                    {
                        KeyBindingTable.ActionName(ActionId.SelectInstrument),
                        KeyBindingTable.ActionName(ActionId.SelectInstrument)
                    };
                    break;
            }

            return new ConflictCase(cfg, InputChord.Parse(duplicatedText), expectedActions, variant);
        }

        /// <summary>由随机排序键得到键位池的一个排列，保证分配到各动作的组合互不相同。</summary>
        private static int[] Order(int[] sortKeys) =>
            Enumerable.Range(0, ChordPool.Length)
                .OrderBy(i => sortKeys[i])
                .ThenBy(i => i)
                .ToArray();

        /// <summary>同一组合的等价书写：原样 / 全小写 / 全大写 / 带首尾空格（Parse 后必须相同）。</summary>
        private static string Vary(string text, int mode) => mode switch
        {
            1 => text.ToLowerInvariant(),
            2 => text.ToUpperInvariant(),
            3 => "  " + text + " ",
            _ => text
        };

        /// <summary>把一份绑定段逐字段复制到某个 <see cref="SimulatorConfig"/> 的 bindings 段。</summary>
        private static void CopyBindings(BindingsSection source, BindingsSection target)
        {
            target.SelectInstrument.Clear();
            foreach (var pair in source.SelectInstrument)
            {
                target.SelectInstrument[pair.Key] = pair.Value;
            }

            target.DeploymentTrigger = source.DeploymentTrigger;
            target.ToggleFluoroscopy = source.ToggleFluoroscopy;
            target.InjectContrast = source.InjectContrast;
            target.SessionStartStop = source.SessionStartStop;
            target.HelpOverlay = source.HelpOverlay;
            target.FitView = source.FitView;
            target.FollowTip = source.FollowTip;
        }

        private static void Assign(BindingsSection cfg, ActionId action, string text)
        {
            switch (action)
            {
                case ActionId.DeploymentTrigger:
                    cfg.DeploymentTrigger = text;
                    break;
                case ActionId.ToggleFluoroscopy:
                    cfg.ToggleFluoroscopy = text;
                    break;
                case ActionId.InjectContrast:
                    cfg.InjectContrast = text;
                    break;
                case ActionId.SessionStartStop:
                    cfg.SessionStartStop = text;
                    break;
                case ActionId.HelpOverlay:
                    cfg.HelpOverlay = text;
                    break;
                case ActionId.FitView:
                    cfg.FitView = text;
                    break;
                case ActionId.FollowTip:
                    cfg.FollowTip = text;
                    break;
                default:
                    throw new ArgumentOutOfRangeException(nameof(action), action, "非选择动作之外的动作不由字段声明");
            }
        }

        // ------------------------------------------------------------------
        // 生成的用例（ToString 供反例打印）
        // ------------------------------------------------------------------
        private readonly struct Declaration
        {
            public Declaration(ActionId action, string? instrumentId)
            {
                Action = action;
                InstrumentId = instrumentId;
            }

            public ActionId Action { get; }

            public string? InstrumentId { get; }
        }

        private sealed class LegalCase
        {
            public LegalCase(BindingsSection config, Dictionary<InputChord, Declaration> expected,
                List<InputChord> sequence, List<KeyValuePair<string, string>> selectEntries,
                List<KeyValuePair<string, string>> registrations, string initialInstrumentId)
            {
                Config = config;
                Expected = expected;
                Sequence = sequence;
                SelectEntries = selectEntries;
                Registrations = registrations;
                InitialInstrumentId = initialInstrumentId;
            }

            public BindingsSection Config { get; }

            public Dictionary<InputChord, Declaration> Expected { get; }

            public List<InputChord> Sequence { get; }

            public List<KeyValuePair<string, string>> SelectEntries { get; }

            public List<KeyValuePair<string, string>> Registrations { get; }

            public string InitialInstrumentId { get; }

            public override string ToString()
            {
                var select = string.Join(",", SelectEntries.Select(p => $"{p.Key}=>{p.Value}"));
                var simple = string.Join(",", Expected
                    .Where(p => p.Value.Action != ActionId.SelectInstrument)
                    .Select(p => $"{p.Key}=>{p.Value.Action}"));
                var seq = string.Join("|", Sequence.Select(ch => ch.IsEmpty ? "<empty>" : ch.ToString()));
                return $"select[{select}] simple[{simple}] initial={InitialInstrumentId} seq[{seq}]";
            }
        }

        private sealed class ConflictCase
        {
            public ConflictCase(BindingsSection config, InputChord duplicatedChord,
                string[] expectedActionNames, int variant)
            {
                Config = config;
                DuplicatedChord = duplicatedChord;
                ExpectedActionNames = expectedActionNames;
                Variant = variant;
            }

            public BindingsSection Config { get; }

            public InputChord DuplicatedChord { get; }

            public string[] ExpectedActionNames { get; }

            public int Variant { get; }

            public override string ToString()
            {
                var select = string.Join(",", Config.SelectInstrument.Select(p => $"'{p.Key}'=>{p.Value}"));
                return $"variant={Variant} duplicated={DuplicatedChord} select[{select}] " +
                       $"deploy={Config.DeploymentTrigger} fluoro={Config.ToggleFluoroscopy} " +
                       $"contrast={Config.InjectContrast} session={Config.SessionStartStop} " +
                       $"help={Config.HelpOverlay} fit={Config.FitView} follow={Config.FollowTip}";
            }
        }
    }
}
