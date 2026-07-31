using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace CerebroVR.Core.Config
{
    /// <summary>
    /// 极简 YAML 子集读取器 / 标量格式化工具。
    ///
    /// 选型说明（为何不引 YamlDotNet）：本库以 netstandard2.1 被 Unity 2022.3 LTS 直接引用，
    /// 每多一个 NuGet 依赖就要在 Unity 侧手工放置 DLL 并额外处理 IL2CPP 裁剪与版本冲突；
    /// 而 <c>config/simulator.yaml</c> 只用到「块映射 + 流映射 + 标量 + 注释」这一极小子集
    /// （无序列、无锚点、无多文档、无块标量），自带一份可读的小读取器比拖入完整 YAML 引擎更可控，
    /// 也让 CerebroVR.Core 的运行期依赖保持为 MessagePack 一项。
    ///
    /// 支持：块映射（2 空格缩进任意层）、流映射 <c>{ a: 1, b: x }</c>、单/双引号标量、
    /// 行内与整行注释、<c>true|false</c>、整数、浮点（含 <c>1.7e5</c>）、<c>null|~</c>|空值。
    /// 不支持（遇到即以错误返回，不抛异常）：序列 <c>- item</c>、流序列 <c>[a, b]</c>、
    /// 锚点/别名、块标量 <c>| ></c>、制表符缩进、多文档。
    /// </summary>
    public static class YamlLite
    {
        private const int MaxDepth = 16;

        /// <summary>解析为嵌套字典；可预期失败以 <see cref="Result{T,E}"/> 返回中文原因（不抛异常）。</summary>
        public static Result<Dictionary<string, object?>, string> Parse(string? text)
        {
            var lines = new List<Line>();
            var normalized = (text ?? string.Empty).Replace("\r\n", "\n").Replace('\r', '\n');
            var split = normalized.Split('\n');
            for (var n = 0; n < split.Length; n++)
            {
                var stripped = StripComment(split[n]);
                if (stripped.Trim().Length == 0)
                {
                    continue; // 空行与纯注释行
                }

                var indent = 0;
                while (indent < stripped.Length && stripped[indent] == ' ')
                {
                    indent++;
                }

                if (indent < stripped.Length && stripped[indent] == '\t')
                {
                    return Fail($"第 {n + 1} 行使用制表符缩进，YAML 不允许");
                }

                lines.Add(new Line(indent, stripped.Trim(), n + 1));
            }

            var index = 0;
            var parsed = ParseBlock(lines, ref index, 0, 0);
            if (parsed.IsErr)
            {
                return parsed;
            }

            return index >= lines.Count
                ? parsed
                : Fail($"第 {lines[index].Number} 行缩进非法");
        }

        // ---- 取值辅助：任意缺失/类型不符一律返回 null，由调用方决定默认值 ----

        /// <summary>取子映射；缺失或不是映射则返回 null。</summary>
        public static IReadOnlyDictionary<string, object?>? Section(
            IReadOnlyDictionary<string, object?>? map, string key)
        {
            if (map == null || !map.TryGetValue(key, out var value))
            {
                return null;
            }

            return value as IReadOnlyDictionary<string, object?>;
        }

        /// <summary>取字符串；数字/布尔按不变文化转字符串；缺失或 null 返回 null。</summary>
        public static string? Text(IReadOnlyDictionary<string, object?>? map, string key)
        {
            if (map == null || !map.TryGetValue(key, out var value) || value == null)
            {
                return null;
            }

            switch (value)
            {
                case string s:
                    return s;
                case bool b:
                    return b ? "true" : "false";
                case double d:
                    return FormatNumber(d);
                case long l:
                    return l.ToString(CultureInfo.InvariantCulture);
                default:
                    return null; // 子映射不当作标量
            }
        }

        /// <summary>取布尔；缺失或不是布尔返回 null。</summary>
        public static bool? Bool(IReadOnlyDictionary<string, object?>? map, string key)
        {
            if (map == null || !map.TryGetValue(key, out var value))
            {
                return null;
            }

            return value switch
            {
                bool b => b,
                string s when bool.TryParse(s, out var parsed) => parsed,
                _ => (bool?)null
            };
        }

        /// <summary>取实数；整数标量一并接受；缺失、非数字或非有限值返回 null。</summary>
        public static double? Number(IReadOnlyDictionary<string, object?>? map, string key)
        {
            if (map == null || !map.TryGetValue(key, out var value))
            {
                return null;
            }

            double? number = value switch
            {
                double d => d,
                long l => l,
                string s when double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out var parsed)
                    => parsed,
                _ => null
            };

            return number.HasValue && !double.IsNaN(number.Value) && !double.IsInfinity(number.Value)
                ? number
                : null;
        }

        /// <summary>取整数；小数标量仅在恰为整值时接受；否则返回 null。</summary>
        public static long? Integer(IReadOnlyDictionary<string, object?>? map, string key)
        {
            var number = Number(map, key);
            if (!number.HasValue)
            {
                return null;
            }

            var value = number.Value;
            return Math.Abs(value - Math.Round(value)) < 1e-9 &&
                   value >= long.MinValue && value <= long.MaxValue
                ? (long)Math.Round(value)
                : (long?)null;
        }

        // ---- 输出辅助 ----

        /// <summary>不变文化的往返安全实数文本（<c>R</c> 格式），整值补 <c>.0</c> 以免被读回成整数。</summary>
        public static string FormatNumber(double value)
        {
            if (double.IsNaN(value) || double.IsInfinity(value))
            {
                return "0.0";
            }

            var text = value.ToString("R", CultureInfo.InvariantCulture);
            return text.IndexOf('.') < 0 && text.IndexOf('e') < 0 && text.IndexOf('E') < 0
                ? text + ".0"
                : text;
        }

        /// <summary>标量/键的最小必要加引号：空串、可被读成其他类型、含特殊字符时加双引号。</summary>
        public static string Quote(string? raw)
        {
            var text = raw ?? string.Empty;
            if (text.Length == 0)
            {
                return "\"\"";
            }

            var needsQuote = false;
            foreach (var ch in text)
            {
                if (ch == ':' || ch == '#' || ch == '{' || ch == '}' || ch == '[' || ch == ']' ||
                    ch == ',' || ch == '"' || ch == '\'' || ch == '\n' || ch == '\t' || ch == '\\')
                {
                    needsQuote = true;
                    break;
                }
            }

            if (!needsQuote)
            {
                needsQuote = text != text.Trim() ||
                             bool.TryParse(text, out _) ||
                             double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out _) ||
                             text == "null" || text == "~" ||
                             text[0] == '-' || text[0] == '&' || text[0] == '*' || text[0] == '|' || text[0] == '>';
            }

            if (!needsQuote)
            {
                return text;
            }

            var sb = new StringBuilder("\"");
            foreach (var ch in text)
            {
                switch (ch)
                {
                    case '"':
                        sb.Append("\\\"");
                        break;
                    case '\\':
                        sb.Append("\\\\");
                        break;
                    case '\n':
                        sb.Append("\\n");
                        break;
                    case '\t':
                        sb.Append("\\t");
                        break;
                    default:
                        sb.Append(ch);
                        break;
                }
            }

            return sb.Append('"').ToString();
        }

        // ---- 内部实现 ----

        private static Result<Dictionary<string, object?>, string> Fail(string reason) =>
            Result<Dictionary<string, object?>, string>.Err(reason);

        private static Result<Dictionary<string, object?>, string> ParseBlock(
            List<Line> lines, ref int index, int indent, int depth)
        {
            var map = new Dictionary<string, object?>(StringComparer.Ordinal);
            if (depth > MaxDepth)
            {
                return Fail($"映射嵌套深度超过 {MaxDepth} 层");
            }

            while (index < lines.Count)
            {
                var line = lines[index];
                if (line.Indent < indent)
                {
                    break;
                }

                if (line.Indent > indent)
                {
                    return Fail($"第 {line.Number} 行缩进非法");
                }

                if (line.Text.StartsWith("- ", StringComparison.Ordinal) || line.Text == "-")
                {
                    return Fail($"第 {line.Number} 行使用了序列，本读取器仅支持映射");
                }

                var colon = IndexOfUnquoted(line.Text, ':');
                if (colon < 0)
                {
                    return Fail($"第 {line.Number} 行缺少 ':' 分隔符");
                }

                var keyText = line.Text.Substring(0, colon).Trim();
                var key = ScalarText(keyText);
                if (key.Length == 0)
                {
                    return Fail($"第 {line.Number} 行的键为空");
                }

                if (map.ContainsKey(key))
                {
                    return Fail($"第 {line.Number} 行重复定义键 {key}");
                }

                var valueText = line.Text.Substring(colon + 1).Trim();
                index++;

                if (valueText.Length == 0)
                {
                    if (index < lines.Count && lines[index].Indent > indent)
                    {
                        var nested = ParseBlock(lines, ref index, lines[index].Indent, depth + 1);
                        if (nested.IsErr)
                        {
                            return nested;
                        }

                        map[key] = nested.Value;
                    }
                    else
                    {
                        map[key] = null; // 空值等价于 null（Req 7.3、16.3 的「字段缺失」）
                    }

                    continue;
                }

                var scalar = ParseValue(valueText, line.Number, depth + 1);
                if (scalar.IsErr)
                {
                    return Fail(scalar.Error);
                }

                map[key] = scalar.Value;
            }

            return Result<Dictionary<string, object?>, string>.Ok(map);
        }

        private static Result<object?, string> ParseValue(string text, int lineNumber, int depth)
        {
            if (depth > MaxDepth)
            {
                return Result<object?, string>.Err($"第 {lineNumber} 行嵌套深度超过 {MaxDepth} 层");
            }

            if (text.StartsWith("[", StringComparison.Ordinal))
            {
                return Result<object?, string>.Err($"第 {lineNumber} 行使用了流序列，本读取器仅支持映射");
            }

            if (!text.StartsWith("{", StringComparison.Ordinal))
            {
                return Result<object?, string>.Ok(ParseScalar(text));
            }

            if (!text.EndsWith("}", StringComparison.Ordinal))
            {
                return Result<object?, string>.Err($"第 {lineNumber} 行的流映射缺少 '}}'");
            }

            var inner = text.Substring(1, text.Length - 2);
            var map = new Dictionary<string, object?>(StringComparer.Ordinal);
            foreach (var item in SplitFlowItems(inner))
            {
                var entry = item.Trim();
                if (entry.Length == 0)
                {
                    continue;
                }

                var colon = IndexOfUnquoted(entry, ':');
                if (colon < 0)
                {
                    return Result<object?, string>.Err($"第 {lineNumber} 行的流映射项 '{entry}' 缺少 ':'");
                }

                var key = ScalarText(entry.Substring(0, colon).Trim());
                if (key.Length == 0)
                {
                    return Result<object?, string>.Err($"第 {lineNumber} 行的流映射存在空键");
                }

                if (map.ContainsKey(key))
                {
                    return Result<object?, string>.Err($"第 {lineNumber} 行的流映射重复定义键 {key}");
                }

                var nested = ParseValue(entry.Substring(colon + 1).Trim(), lineNumber, depth + 1);
                if (nested.IsErr)
                {
                    return nested;
                }

                map[key] = nested.Value;
            }

            return Result<object?, string>.Ok(map);
        }

        private static object? ParseScalar(string text)
        {
            if (text.Length >= 2 &&
                ((text[0] == '"' && text[text.Length - 1] == '"') ||
                 (text[0] == '\'' && text[text.Length - 1] == '\'')))
            {
                return Unquote(text); // 引号内一律视为字符串
            }

            if (text.Length == 0 || text == "null" || text == "~" || text == "Null" || text == "NULL")
            {
                return null;
            }

            if (string.Equals(text, "true", StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }

            if (string.Equals(text, "false", StringComparison.OrdinalIgnoreCase))
            {
                return false;
            }

            if (long.TryParse(text, NumberStyles.Integer, CultureInfo.InvariantCulture, out var integer))
            {
                return integer;
            }

            if (double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out var number))
            {
                return number;
            }

            return text;
        }

        private static string ScalarText(string text) => ParseScalar(text) switch
        {
            null => string.Empty,
            string s => s,
            bool b => b ? "true" : "false",
            double d => FormatNumber(d),
            long l => l.ToString(CultureInfo.InvariantCulture),
            var other => other.ToString() ?? string.Empty
        };

        private static string Unquote(string text)
        {
            var quote = text[0];
            var body = text.Substring(1, text.Length - 2);
            if (quote == '\'')
            {
                return body.Replace("''", "'");
            }

            var sb = new StringBuilder(body.Length);
            for (var i = 0; i < body.Length; i++)
            {
                if (body[i] != '\\' || i + 1 >= body.Length)
                {
                    sb.Append(body[i]);
                    continue;
                }

                i++;
                switch (body[i])
                {
                    case 'n':
                        sb.Append('\n');
                        break;
                    case 't':
                        sb.Append('\t');
                        break;
                    case 'r':
                        sb.Append('\r');
                        break;
                    default:
                        sb.Append(body[i]);
                        break;
                }
            }

            return sb.ToString();
        }

        private static string StripComment(string line)
        {
            var inSingle = false;
            var inDouble = false;
            for (var i = 0; i < line.Length; i++)
            {
                var ch = line[i];
                if (ch == '\\' && inDouble)
                {
                    i++;
                    continue;
                }

                if (ch == '\'' && !inDouble)
                {
                    inSingle = !inSingle;
                }
                else if (ch == '"' && !inSingle)
                {
                    inDouble = !inDouble;
                }
                else if (ch == '#' && !inSingle && !inDouble && (i == 0 || char.IsWhiteSpace(line[i - 1])))
                {
                    return line.Substring(0, i);
                }
            }

            return line;
        }

        private static int IndexOfUnquoted(string text, char target)
        {
            var inSingle = false;
            var inDouble = false;
            for (var i = 0; i < text.Length; i++)
            {
                var ch = text[i];
                if (ch == '\\' && inDouble)
                {
                    i++;
                    continue;
                }

                if (ch == '\'' && !inDouble)
                {
                    inSingle = !inSingle;
                }
                else if (ch == '"' && !inSingle)
                {
                    inDouble = !inDouble;
                }
                else if (ch == target && !inSingle && !inDouble)
                {
                    return i;
                }
            }

            return -1;
        }

        private static IEnumerable<string> SplitFlowItems(string text)
        {
            var items = new List<string>();
            var depth = 0;
            var inSingle = false;
            var inDouble = false;
            var start = 0;
            for (var i = 0; i < text.Length; i++)
            {
                var ch = text[i];
                if (ch == '\\' && inDouble)
                {
                    i++;
                    continue;
                }

                if (ch == '\'' && !inDouble)
                {
                    inSingle = !inSingle;
                }
                else if (ch == '"' && !inSingle)
                {
                    inDouble = !inDouble;
                }
                else if (!inSingle && !inDouble)
                {
                    if (ch == '{' || ch == '[')
                    {
                        depth++;
                    }
                    else if (ch == '}' || ch == ']')
                    {
                        depth--;
                    }
                    else if (ch == ',' && depth == 0)
                    {
                        items.Add(text.Substring(start, i - start));
                        start = i + 1;
                    }
                }
            }

            items.Add(text.Substring(start));
            return items;
        }

        private sealed class Line
        {
            public Line(int indent, string text, int number)
            {
                Indent = indent;
                Text = text;
                Number = number;
            }

            public int Indent { get; }

            public string Text { get; }

            public int Number { get; }
        }
    }
}
