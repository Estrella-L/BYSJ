using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;
using CerebroVR.Core.Config;

namespace CerebroVR.Core.Input
{
    /// <summary>
    /// 可绑定动作的枚举（Req 21.2、21.4、21.14–21.19、21.22、20.10）。
    /// 动作标识不含任何 instrument_type 与 Runtime_Mode 信息：同一份表在 desktop 与 vr、
    /// 在 guidewire / catheter / 后续 stent 等类型下解析结果完全一致（Req 20.10）。
    /// </summary>
    public enum ActionId
    {
        /// <summary>选中某个 Instrument 为活动器械；目标 <c>instrument_id</c> 由绑定携带（Req 21.2、21.4）。</summary>
        SelectInstrument,

        /// <summary>发出 Deployment_Event（Req 20.10、21.16）。</summary>
        DeploymentTrigger,

        /// <summary>切换 Fluoroscopy_State（Req 10.2、21.17）。</summary>
        ToggleFluoroscopy,

        /// <summary>触发注射造影剂命令（Req 10.6、21.17）。</summary>
        InjectContrast,

        /// <summary>开始 / 结束一个 Session（Req 21.18）。</summary>
        SessionStartStop,

        /// <summary>切换帮助叠加层（Req 21.19）。</summary>
        HelpOverlay,

        /// <summary>相机适配到整个 Vessel_Model（Req 21.14）。</summary>
        FitView,

        /// <summary>切换跟随活动器械尖端的相机模式（Req 21.15）。</summary>
        FollowTip
    }

    /// <summary>绑定表相关错误码（design.md「错误目录」）。</summary>
    public static class BindingErrorCodes
    {
        /// <summary>同一输入组合映射到多个动作：拒绝加载该表，使用出厂默认（Req 21.22）。</summary>
        public const string BindingConflict = "binding_conflict";
    }

    /// <summary>绑定表加载失败：错误码 + 中文可读提示（design.md「错误目录」）。</summary>
    public sealed class BindingError
    {
        public BindingError(string code, string message, string chord, IReadOnlyList<string> actions)
        {
            Code = code;
            Message = message;
            Chord = chord;
            Actions = actions;
        }

        /// <summary>错误码，取值见 <see cref="BindingErrorCodes"/>。</summary>
        public string Code { get; }

        /// <summary>用户可见的中文提示，与「回落出厂默认」这一动作成对出现。</summary>
        public string Message { get; }

        /// <summary>冲突的输入组合文本（如 <c>F</c>、<c>Ctrl+F5</c>）。</summary>
        public string Chord { get; }

        /// <summary>该组合被映射到的全部动作名（<see cref="InputActions"/> 取值）。</summary>
        public IReadOnlyList<string> Actions { get; }

        public override string ToString() => $"{Code}: {Message}";
    }

    /// <summary>
    /// 一次键鼠输入组合：主键名 + 修饰键状态。<b>纯数据</b>，不引用 UnityEngine，
    /// 因而绑定解析可在 <c>dotnet test</c> 下完整驱动（Req 17.5）。
    /// 主键名做大写规范化，故 <c>space</c> / <c>Space</c> / <c>SPACE</c> 视为同一键。
    /// </summary>
    public readonly struct InputChord : IEquatable<InputChord>
    {
        private readonly string? _key;

        public InputChord(string? key, bool ctrl = false, bool shift = false, bool alt = false)
        {
            _key = Normalize(key);
            Ctrl = ctrl;
            Shift = shift;
            Alt = alt;
        }

        /// <summary>规范化后的主键名（大写）；空串表示「无按键」（<c>default</c> 亦然）。</summary>
        public string Key => _key ?? string.Empty;

        public bool Ctrl { get; }

        public bool Shift { get; }

        public bool Alt { get; }

        /// <summary>是否为空组合（不参与绑定）。</summary>
        public bool IsEmpty => Key.Length == 0;

        /// <summary>
        /// 解析配置里的键位文本：<c>"F5"</c>、<c>"Ctrl+Shift+S"</c>、<c>"1"</c>、<c>"space"</c>。
        /// 无法识别的文本得到空组合（<see cref="IsEmpty"/>），由调用方回落到出厂默认，不抛异常。
        /// </summary>
        public static InputChord Parse(string? text)
        {
            if (string.IsNullOrWhiteSpace(text))
            {
                return default;
            }

            var ctrl = false;
            var shift = false;
            var alt = false;
            var key = string.Empty;

            foreach (var raw in text!.Split('+'))
            {
                var token = raw.Trim();
                if (token.Length == 0)
                {
                    continue;
                }

                switch (token.ToUpperInvariant())
                {
                    case "CTRL":
                    case "CONTROL":
                        ctrl = true;
                        break;
                    case "SHIFT":
                        shift = true;
                        break;
                    case "ALT":
                        alt = true;
                        break;
                    default:
                        key = token; // 末次出现的非修饰键即主键
                        break;
                }
            }

            return new InputChord(key, ctrl, shift, alt);
        }

        public bool Equals(InputChord other) =>
            string.Equals(Key, other.Key, StringComparison.Ordinal) &&
            Ctrl == other.Ctrl && Shift == other.Shift && Alt == other.Alt;

        public override bool Equals(object? obj) => obj is InputChord other && Equals(other);

        public override int GetHashCode()
        {
            var hash = StringComparer.Ordinal.GetHashCode(Key);
            hash = (hash * 397) ^ (Ctrl ? 1 : 0);
            hash = (hash * 397) ^ (Shift ? 2 : 0);
            hash = (hash * 397) ^ (Alt ? 4 : 0);
            return hash;
        }

        /// <summary>用于帮助叠加层与错误提示的可读文本，如 <c>Ctrl+Shift+F5</c>。</summary>
        public override string ToString()
        {
            if (IsEmpty)
            {
                return string.Empty;
            }

            var sb = new StringBuilder();
            if (Ctrl)
            {
                sb.Append("Ctrl+");
            }

            if (Shift)
            {
                sb.Append("Shift+");
            }

            if (Alt)
            {
                sb.Append("Alt+");
            }

            return sb.Append(Key).ToString();
        }

        private static string Normalize(string? key)
        {
            if (string.IsNullOrWhiteSpace(key))
            {
                return string.Empty;
            }

            var upper = key!.Trim().ToUpperInvariant();
            switch (upper)
            {
                case " ":
                case "SPACEBAR":
                    return "SPACE";
                case "ESC":
                    return "ESCAPE";
                case "RETURN":
                    return "ENTER";
                default:
                    return upper;
            }
        }
    }

    /// <summary>绑定表中的一条绑定：输入组合 → 动作（+ 选择动作的目标器械）。</summary>
    public sealed class KeyBinding
    {
        public KeyBinding(InputChord chord, ActionId action, string? instrumentId = null)
        {
            Chord = chord;
            Action = action;
            InstrumentId = string.IsNullOrEmpty(instrumentId) ? null : instrumentId;
        }

        public InputChord Chord { get; }

        public ActionId Action { get; }

        /// <summary>仅 <see cref="ActionId.SelectInstrument"/> 有值：目标 <c>instrument_id</c>。</summary>
        public string? InstrumentId { get; }

        /// <summary>动作名（<see cref="InputActions"/> 取值），用于 <see cref="CommandEvent.Action"/>。</summary>
        public string ActionName => KeyBindingTable.ActionName(Action);

        /// <summary>帮助叠加层用的一行中文说明（Req 21.19、15.2）。</summary>
        public string HelpLine => InstrumentId == null
            ? $"{Chord} —— {KeyBindingTable.ActionLabel(Action)}"
            : $"{Chord} —— {KeyBindingTable.ActionLabel(Action)}：{InstrumentId}";

        public override string ToString() => InstrumentId == null
            ? $"{Chord}=>{ActionName}"
            : $"{Chord}=>{ActionName}({InstrumentId})";
    }

    /// <summary>
    /// 键鼠绑定表：全部键盘与鼠标按键绑定均来自配置、均可重映射（Req 21.22、16.5）。
    ///
    /// <para>加载期做冲突校验：同一 <see cref="InputChord"/> 出现在多个动作上时返回
    /// <c>binding_conflict</c>，调用方回落到写在代码里的出厂默认 <see cref="Factory"/>，
    /// 因此一份写坏的配置仍能得到一张可用的表（Req 21.22）。</para>
    ///
    /// <para>解析结果与 <c>instrument_type</c>、Runtime_Mode 无关：本类型不接收模式参数，
    /// 也不区分器械类型，新增 instrument_type 只需在配置里增加一个数字键条目（Req 20.10、21.4）。</para>
    /// </summary>
    public sealed class KeyBindingTable
    {
        // ---- 出厂默认，与 config/simulator.yaml 的 bindings 段逐项对应（Req 21.22）----
        public const string DefaultToggleFluoroscopy = "F2";
        public const string DefaultInjectContrast = "C";
        public const string DefaultDeploymentTrigger = "Space";
        public const string DefaultSessionStartStop = "F5";
        public const string DefaultHelpOverlay = "H";
        public const string DefaultFitView = "F";
        public const string DefaultFollowTip = "T";

        /// <summary>出厂默认的器械选择绑定：数字键 1 → Guidewire、2 → Catheter（Req 21.2）。</summary>
        public static readonly string[] DefaultSelectKeys = { "1", "2" };

        private static readonly KeyBindingTable FactoryTable = BuildFactory();

        private readonly Dictionary<InputChord, KeyBinding> _byChord;
        private readonly List<KeyBinding> _bindings;

        private KeyBindingTable(List<KeyBinding> bindings, Dictionary<InputChord, KeyBinding> byChord)
        {
            _bindings = bindings;
            _byChord = byChord;
        }

        /// <summary>出厂默认表；配置缺失或冲突时的回落对象（Req 21.22）。</summary>
        public static KeyBindingTable Factory => FactoryTable;

        /// <summary>本表的全部绑定，按「器械选择（键名序）→ 其余动作（枚举序）」排列。</summary>
        public IReadOnlyList<KeyBinding> Bindings => _bindings;

        /// <summary>
        /// 从配置加载全部键鼠绑定。单个字段缺失/空白回落到该动作的出厂默认；
        /// 出现重复映射则整表拒绝加载并返回 <c>binding_conflict</c>（Req 21.22、16.5）。
        /// </summary>
        public static Result<KeyBindingTable, BindingError> FromConfig(BindingsSection? cfg)
        {
            var bindings = new List<KeyBinding>();
            var byChord = new Dictionary<InputChord, KeyBinding>();

            foreach (var pair in SelectEntries(cfg))
            {
                var chord = InputChord.Parse(pair.Key);
                if (chord.IsEmpty || string.IsNullOrWhiteSpace(pair.Value))
                {
                    continue; // 空键 / 空目标视为未声明（Req 21.4 的可扩展条目允许留空）
                }

                var conflict = Add(bindings, byChord, new KeyBinding(chord, ActionId.SelectInstrument, pair.Value));
                if (conflict != null)
                {
                    return Result<KeyBindingTable, BindingError>.Err(conflict);
                }
            }

            foreach (var entry in SimpleEntries(cfg))
            {
                var chord = InputChord.Parse(entry.Value);
                if (chord.IsEmpty)
                {
                    chord = InputChord.Parse(DefaultKeyFor(entry.Key)); // 字段缺失 → 该动作的出厂默认
                }

                var conflict = Add(bindings, byChord, new KeyBinding(chord, entry.Key));
                if (conflict != null)
                {
                    return Result<KeyBindingTable, BindingError>.Err(conflict);
                }
            }

            return Result<KeyBindingTable, BindingError>.Ok(new KeyBindingTable(bindings, byChord));
        }

        /// <summary>
        /// 加载绑定表，失败时回落到出厂默认并通过 <paramref name="error"/> 交出原因；
        /// 本方法恒返回一张可用的表（启动不因键位配置而失败）。
        /// </summary>
        public static KeyBindingTable FromConfigOrFactory(BindingsSection? cfg, out BindingError? error)
        {
            var result = FromConfig(cfg);
            if (result.IsOk)
            {
                error = null;
                return result.Value;
            }

            error = result.Error;
            return Factory;
        }

        /// <summary>解析一次输入组合的动作；未绑定返回 null（design.md 第 3 层）。</summary>
        public ActionId? Resolve(InputChord chord) =>
            _byChord.TryGetValue(chord, out var binding) ? binding.Action : (ActionId?)null;

        /// <summary>解析一次输入组合，得到完整绑定（含选择动作的目标器械）；未绑定返回 null。</summary>
        public KeyBinding? ResolveBinding(InputChord chord) =>
            _byChord.TryGetValue(chord, out var binding) ? binding : null;

        /// <summary>解析键位文本（如 <c>"Ctrl+F5"</c>）。</summary>
        public KeyBinding? ResolveBinding(string? chordText) => ResolveBinding(InputChord.Parse(chordText));

        /// <summary>命中器械选择绑定时给出目标 <c>instrument_id</c>，否则 null（Req 21.2、21.4）。</summary>
        public string? ResolveInstrument(InputChord chord)
        {
            var binding = ResolveBinding(chord);
            return binding != null && binding.Action == ActionId.SelectInstrument ? binding.InstrumentId : null;
        }

        /// <summary>某动作的绑定组合；同一动作可有多条（器械选择），未绑定则为空。</summary>
        public IReadOnlyList<KeyBinding> BindingsFor(ActionId action)
        {
            var list = new List<KeyBinding>();
            for (var i = 0; i < _bindings.Count; i++)
            {
                if (_bindings[i].Action == action)
                {
                    list.Add(_bindings[i]);
                }
            }

            return list;
        }

        /// <summary>全部器械选择绑定，按配置键名序（Req 21.4 的后续键位在此顺序追加）。</summary>
        public IReadOnlyList<KeyBinding> SelectBindings() => BindingsFor(ActionId.SelectInstrument);

        /// <summary>帮助叠加层与首次启动引导用的绑定清单（Req 21.19、15.2）。</summary>
        public IReadOnlyList<string> HelpLines()
        {
            var lines = new List<string>(_bindings.Count);
            for (var i = 0; i < _bindings.Count; i++)
            {
                lines.Add(_bindings[i].HelpLine);
            }

            return lines;
        }

        /// <summary>动作 → <see cref="InputActions"/> 动作名（与 instrument_type、模式无关）。</summary>
        public static string ActionName(ActionId action) => action switch
        {
            ActionId.SelectInstrument => InputActions.SelectInstrument,
            ActionId.DeploymentTrigger => InputActions.DeploymentTrigger,
            ActionId.ToggleFluoroscopy => InputActions.ToggleFluoroscopy,
            ActionId.InjectContrast => InputActions.InjectContrast,
            ActionId.SessionStartStop => InputActions.SessionStartStop,
            ActionId.HelpOverlay => InputActions.HelpOverlay,
            ActionId.FitView => InputActions.FitView,
            ActionId.FollowTip => InputActions.FollowTip,
            _ => string.Empty
        };

        /// <summary>动作的中文说明，用于帮助叠加层（Req 21.19）。</summary>
        public static string ActionLabel(ActionId action) => action switch
        {
            ActionId.SelectInstrument => "选中活动器械",
            ActionId.DeploymentTrigger => "触发器械释放/展开/回收/分离",
            ActionId.ToggleFluoroscopy => "切换透视",
            ActionId.InjectContrast => "注射造影剂",
            ActionId.SessionStartStop => "开始 / 结束 Session",
            ActionId.HelpOverlay => "切换帮助叠加层",
            ActionId.FitView => "血管模型适配视野",
            ActionId.FollowTip => "切换跟随器械尖端",
            _ => string.Empty
        };

        private static BindingError? Add(List<KeyBinding> bindings,
            Dictionary<InputChord, KeyBinding> byChord, KeyBinding binding)
        {
            if (byChord.TryGetValue(binding.Chord, out var existing))
            {
                return new BindingError(BindingErrorCodes.BindingConflict,
                    $"键位配置冲突：{binding.Chord} 绑定到多个动作",
                    binding.Chord.ToString(),
                    new[] { existing.ActionName, binding.ActionName });
            }

            byChord[binding.Chord] = binding;
            bindings.Add(binding);
            return null;
        }

        private static IEnumerable<KeyValuePair<string, string>> SelectEntries(BindingsSection? cfg)
        {
            var entries = new List<KeyValuePair<string, string>>();
            if (cfg == null || cfg.SelectInstrument.Count == 0)
            {
                entries.Add(new KeyValuePair<string, string>(DefaultSelectKeys[0], InputConfig.DefaultGuidewireId));
                entries.Add(new KeyValuePair<string, string>(DefaultSelectKeys[1], InputConfig.DefaultCatheterId));
                return entries;
            }

            foreach (var pair in cfg.SelectInstrument)
            {
                entries.Add(pair);
            }

            // 键名序保证解析与冲突报错在任意字典枚举顺序下都一致（属性测试可复现）。
            entries.Sort((a, b) => CompareKeys(a.Key, b.Key));
            return entries;
        }

        private static IEnumerable<KeyValuePair<ActionId, string?>> SimpleEntries(BindingsSection? cfg) =>
            new[]
            {
                new KeyValuePair<ActionId, string?>(ActionId.DeploymentTrigger, cfg?.DeploymentTrigger),
                new KeyValuePair<ActionId, string?>(ActionId.ToggleFluoroscopy, cfg?.ToggleFluoroscopy),
                new KeyValuePair<ActionId, string?>(ActionId.InjectContrast, cfg?.InjectContrast),
                new KeyValuePair<ActionId, string?>(ActionId.SessionStartStop, cfg?.SessionStartStop),
                new KeyValuePair<ActionId, string?>(ActionId.HelpOverlay, cfg?.HelpOverlay),
                new KeyValuePair<ActionId, string?>(ActionId.FitView, cfg?.FitView),
                new KeyValuePair<ActionId, string?>(ActionId.FollowTip, cfg?.FollowTip)
            };

        private static string DefaultKeyFor(ActionId action) => action switch
        {
            ActionId.DeploymentTrigger => DefaultDeploymentTrigger,
            ActionId.ToggleFluoroscopy => DefaultToggleFluoroscopy,
            ActionId.InjectContrast => DefaultInjectContrast,
            ActionId.SessionStartStop => DefaultSessionStartStop,
            ActionId.HelpOverlay => DefaultHelpOverlay,
            ActionId.FitView => DefaultFitView,
            ActionId.FollowTip => DefaultFollowTip,
            _ => string.Empty
        };

        /// <summary>数字键按数值序、其余按序数序，使「1、2、3…10」不被排成「1、10、2」。</summary>
        private static int CompareKeys(string a, string b)
        {
            var aNumeric = int.TryParse(a, NumberStyles.Integer, CultureInfo.InvariantCulture, out var an);
            var bNumeric = int.TryParse(b, NumberStyles.Integer, CultureInfo.InvariantCulture, out var bn);
            if (aNumeric && bNumeric)
            {
                return an.CompareTo(bn);
            }

            if (aNumeric != bNumeric)
            {
                return aNumeric ? -1 : 1;
            }

            return string.CompareOrdinal(a, b);
        }

        private static KeyBindingTable BuildFactory()
        {
            var bindings = new List<KeyBinding>();
            var byChord = new Dictionary<InputChord, KeyBinding>();
            Add(bindings, byChord, new KeyBinding(InputChord.Parse(DefaultSelectKeys[0]),
                ActionId.SelectInstrument, InputConfig.DefaultGuidewireId));
            Add(bindings, byChord, new KeyBinding(InputChord.Parse(DefaultSelectKeys[1]),
                ActionId.SelectInstrument, InputConfig.DefaultCatheterId));
            Add(bindings, byChord, new KeyBinding(InputChord.Parse(DefaultDeploymentTrigger),
                ActionId.DeploymentTrigger));
            Add(bindings, byChord, new KeyBinding(InputChord.Parse(DefaultToggleFluoroscopy),
                ActionId.ToggleFluoroscopy));
            Add(bindings, byChord, new KeyBinding(InputChord.Parse(DefaultInjectContrast),
                ActionId.InjectContrast));
            Add(bindings, byChord, new KeyBinding(InputChord.Parse(DefaultSessionStartStop),
                ActionId.SessionStartStop));
            Add(bindings, byChord, new KeyBinding(InputChord.Parse(DefaultHelpOverlay),
                ActionId.HelpOverlay));
            Add(bindings, byChord, new KeyBinding(InputChord.Parse(DefaultFitView), ActionId.FitView));
            Add(bindings, byChord, new KeyBinding(InputChord.Parse(DefaultFollowTip), ActionId.FollowTip));
            return new KeyBindingTable(bindings, byChord);
        }
    }
}
