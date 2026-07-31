using System;
using System.Collections.Generic;
using CerebroVR.Core.Bus;

namespace CerebroVR.Core.Input
{
    /// <summary>
    /// 活动器械选择器（Req 21.2、21.3、21.4）。活动器械恒等于<b>最后一次命中器械选择绑定</b>的目标；
    /// 未命中任何选择绑定的输入不改变活动器械，命中未登记器械也照常切换（配置声明即生效，Req 21.4）。
    ///
    /// <para>与 <c>instrument_type</c>、Runtime_Mode 均无关：类型仅用于生成 HUD 文本，
    /// 不参与选择判定，因此后续新增 stent / coil 等类型无需改动本类（Req 20.10、21.4）。</para>
    /// </summary>
    public sealed class ActiveInstrumentSelector
    {
        /// <summary>未登记类型时 HUD 显示的占位类型值。</summary>
        public const string UnknownType = "unknown";

        private readonly Dictionary<string, string> _types = new Dictionary<string, string>(StringComparer.Ordinal);
        private readonly KeyBindingTable _table;

        public ActiveInstrumentSelector(KeyBindingTable? table = null, string? initialInstrumentId = null)
        {
            _table = table ?? KeyBindingTable.Factory;
            _types[InputConfig.DefaultGuidewireId] = MessageEnums.InstrumentTypes[0]; // guidewire
            _types[InputConfig.DefaultCatheterId] = MessageEnums.InstrumentTypes[1];  // catheter

            ActiveInstrumentId = !string.IsNullOrWhiteSpace(initialInstrumentId)
                ? initialInstrumentId!
                : FirstSelectTarget(_table);
        }

        /// <summary>当前活动 Instrument 的 <c>instrument_id</c>；恒非空。</summary>
        public string ActiveInstrumentId { get; private set; }

        /// <summary>当前活动 Instrument 的 <c>instrument_type</c>；未登记时为 <see cref="UnknownType"/>。</summary>
        public string ActiveInstrumentType => TypeOf(ActiveInstrumentId);

        /// <summary>HUD 持续显示的文本，含活动器械标识与类型（Req 21.3、21.21 的同一 HUD）。</summary>
        public string HudText =>
            $"活动器械：{ActiveInstrumentId}（{TypeLabel(ActiveInstrumentType)}，{ActiveInstrumentType}）";

        /// <summary>可选中的器械列表，按绑定键位序（首次启动引导与帮助叠加层用，Req 15.2）。</summary>
        public IReadOnlyList<string> SelectableInstrumentIds()
        {
            var ids = new List<string>();
            foreach (var binding in _table.SelectBindings())
            {
                if (binding.InstrumentId != null && !ids.Contains(binding.InstrumentId))
                {
                    ids.Add(binding.InstrumentId);
                }
            }

            return ids;
        }

        /// <summary>
        /// 处理一次输入组合：命中器械选择绑定则把活动器械设为该绑定目标并返回 true（表示本次输入已被消费）；
        /// 其余动作（Deployment / 透视 / 造影 / Session / 视野…）与未绑定输入一律返回 false 且不改变活动器械。
        /// 连续命中同一目标是幂等的。
        /// </summary>
        public bool Handle(InputChord chord)
        {
            var target = _table.ResolveInstrument(chord);
            if (target == null)
            {
                return false;
            }

            Select(target);
            return true;
        }

        /// <summary>按键位文本处理一次输入（如 <c>"2"</c>、<c>"Ctrl+3"</c>）。</summary>
        public bool Handle(string? chordText) => Handle(InputChord.Parse(chordText));

        /// <summary>直接指定活动器械；空标识被忽略。返回值表示活动器械是否发生变化。</summary>
        public bool Select(string? instrumentId)
        {
            if (string.IsNullOrWhiteSpace(instrumentId))
            {
                return false;
            }

            var changed = !string.Equals(ActiveInstrumentId, instrumentId, StringComparison.Ordinal);
            ActiveInstrumentId = instrumentId!;
            return changed;
        }

        /// <summary>登记器械类型（来自 Device_Library 的 <c>instrument_type</c>，Req 20.4）；非法类型被忽略。</summary>
        public ActiveInstrumentSelector RegisterInstrumentType(string? instrumentId, string? instrumentType)
        {
            if (!string.IsNullOrWhiteSpace(instrumentId) && instrumentType != null &&
                MessageEnums.Contains(MessageEnums.InstrumentTypes, instrumentType))
            {
                _types[instrumentId!] = instrumentType;
            }

            return this;
        }

        /// <summary>取某器械的类型；未登记返回 <see cref="UnknownType"/>。</summary>
        public string TypeOf(string? instrumentId)
        {
            if (!string.IsNullOrEmpty(instrumentId) && _types.TryGetValue(instrumentId!, out var type))
            {
                return type;
            }

            return UnknownType;
        }

        /// <summary><c>instrument_type</c> 的中文名（HUD 与帮助叠加层用）。</summary>
        public static string TypeLabel(string? instrumentType) => instrumentType switch
        {
            "guidewire" => "导丝",
            "catheter" => "导管",
            "stent" => "支架",
            "coil" => "弹簧圈",
            "balloon" => "球囊",
            "thrombectomy_device" => "抽栓装置",
            _ => "未知类型"
        };

        public override string ToString() => HudText;

        private static string FirstSelectTarget(KeyBindingTable table)
        {
            foreach (var binding in table.SelectBindings())
            {
                if (binding.InstrumentId != null)
                {
                    return binding.InstrumentId;
                }
            }

            return InputConfig.DefaultGuidewireId; // 无选择绑定时仍有一个可操控器械（Req 21.1）
        }
    }
}
