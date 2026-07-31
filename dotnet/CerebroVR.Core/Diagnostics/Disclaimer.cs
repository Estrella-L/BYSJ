using System;
using System.Collections.Generic;
using System.Text;

namespace CerebroVR.Core.Diagnostics
{
    /// <summary>
    /// 教学声明与启动横幅（Req 19.4）。与 Python 侧 <c>sim/core/banner.py</c> 保持同一份文案，
    /// Presentation_Client 的首次启动界面必须显示 <see cref="Text"/>。
    /// </summary>
    public static class Disclaimer
    {
        public const string ProductName = "Cerebrovascular Intervention VR Simulator";

        /// <summary>Req 19.4 要求在文档与启动界面明示的声明。</summary>
        public const string Text = "本系统仅供教学与研究，不能替代真实临床训练与临床决策。";

        public const int MinWidth = 40;

        /// <summary>构造启动横幅，包含产品名、生效模式与输入源，以及教学声明。</summary>
        public static string BuildBanner(string runtimeMode = "desktop",
                                        string inputSource = "keyboard_mouse",
                                        int width = 72)
        {
            var inner = Math.Max(width, MinWidth) - 4;
            var lines = new List<string>
            {
                ProductName,
                $"runtime_mode = {runtimeMode}    input_source = {inputSource}",
                Text
            };

            var border = "+" + new string('-', inner + 2) + "+";
            var sb = new StringBuilder();
            sb.Append(border).Append('\n');
            foreach (var line in lines)
            {
                sb.Append("| ").Append(Fit(line, inner)).Append(" |").Append('\n');
            }
            sb.Append(border);
            return sb.ToString();
        }

        /// <summary>按显示宽度截断并右侧补齐；中日韩字符按 2 列计。</summary>
        private static string Fit(string text, int inner)
        {
            var sb = new StringBuilder();
            var used = 0;
            foreach (var ch in text)
            {
                var w = IsWide(ch) ? 2 : 1;
                if (used + w > inner)
                {
                    break;
                }

                sb.Append(ch);
                used += w;
            }

            return sb.Append(new string(' ', inner - used)).ToString();
        }

        private static bool IsWide(char ch)
        {
            var code = (int)ch;
            return (code >= 0x1100 && code <= 0x115F)
                   || (code >= 0x2E80 && code <= 0xA4CF)
                   || (code >= 0xAC00 && code <= 0xD7A3)
                   || (code >= 0xF900 && code <= 0xFAFF)
                   || (code >= 0xFE30 && code <= 0xFE6F)
                   || (code >= 0xFF00 && code <= 0xFF60)
                   || (code >= 0xFFE0 && code <= 0xFFE6);
        }
    }
}
