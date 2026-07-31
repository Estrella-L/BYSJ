using System.Collections.Generic;
using CerebroVR.Core.Input;

namespace CerebroVR.Core.Ui
{
    /// <summary>
    /// 帮助叠加层的可见性状态（Req 21.19）。可见性恒等于<b>切换次数的奇偶</b>：
    /// 偶数次（含 0 次）隐藏，奇数次显示，与输入来自 H 键还是 UI 按钮无关。
    ///
    /// <para>叠加层内容复用 <see cref="BindingHelpTextBuilder"/>，因此帮助文本与首次启动引导
    /// 始终是同一份绑定清单（Req 15.2）。</para>
    /// </summary>
    public sealed class HelpOverlayState
    {
        private readonly KeyBindingTable _table;
        private readonly string? _runtimeMode;
        private readonly InputConfig? _inputConfig;

        public HelpOverlayState(KeyBindingTable? table = null,
            string? runtimeMode = null, InputConfig? inputConfig = null)
        {
            _table = table ?? KeyBindingTable.Factory;
            _runtimeMode = runtimeMode;
            _inputConfig = inputConfig;
        }

        /// <summary>累计切换次数；只增不减。</summary>
        public long ToggleCount { get; private set; }

        /// <summary>可见性 = 切换次数的奇偶（Req 21.19）。</summary>
        public bool IsVisible => (ToggleCount & 1L) == 1L;

        /// <summary>当前生效的帮助叠加层键名（如 <c>H</c>），随配置重映射而变化。</summary>
        public string ToggleKeyText => BindingHelpTextBuilder.HelpKeyText(_table);

        /// <summary>切换一次可见性，返回切换后的可见性。</summary>
        public bool Toggle()
        {
            ToggleCount = ToggleCount == long.MaxValue ? 1L : ToggleCount + 1L;
            return IsVisible;
        }

        /// <summary>
        /// 处理一次输入组合：命中 <see cref="ActionId.HelpOverlay"/> 绑定则切换并返回 true
        /// （本次输入已被消费）；其余动作与未绑定输入一律返回 false 且不改变状态。
        /// </summary>
        public bool Handle(InputChord chord)
        {
            if (_table.Resolve(chord) != ActionId.HelpOverlay)
            {
                return false;
            }

            Toggle();
            return true;
        }

        /// <summary>按键位文本处理一次输入（如 <c>"H"</c>）。</summary>
        public bool Handle(string? chordText) => Handle(InputChord.Parse(chordText));

        /// <summary>回到初始状态（切换次数归零、隐藏）。</summary>
        public void Reset() => ToggleCount = 0L;

        /// <summary>叠加层内容行（与是否可见无关）。</summary>
        public IReadOnlyList<string> ContentLines() =>
            BindingHelpTextBuilder.Lines(_table, _runtimeMode, _inputConfig);

        /// <summary>叠加层正文（与是否可见无关）。</summary>
        public string ContentText() =>
            BindingHelpTextBuilder.HelpOverlayText(_table, _runtimeMode, _inputConfig);

        /// <summary>UI 应当渲染的文本：隐藏时为空串，显示时为完整帮助正文。</summary>
        public string VisibleText() => IsVisible ? ContentText() : string.Empty;

        /// <summary>UI 应当渲染的行：隐藏时为空列表，显示时为完整帮助清单。</summary>
        public IReadOnlyList<string> VisibleLines() =>
            IsVisible ? ContentLines() : new List<string>();

        public override string ToString() =>
            $"HelpOverlayState(visible={IsVisible}, toggles={ToggleCount})";
    }
}
