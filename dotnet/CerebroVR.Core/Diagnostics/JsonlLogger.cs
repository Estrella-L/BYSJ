using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;

namespace CerebroVR.Core.Diagnostics
{
    /// <summary>日志级别，与 Python 侧 <c>sim.core.logging_setup.Severity</c> 一致。</summary>
    public enum Severity
    {
        Debug,
        Info,
        Warning,
        Error
    }

    /// <summary>
    /// 结构化日志：每行一条 JSON，字段固定为 <c>ts</c> / <c>code</c> / <c>severity</c> /
    /// <c>context</c>，写入 <c>logs/client-YYYYMMDD.jsonl</c>。<c>code</c> 取自设计文档的错误目录，
    /// 测试以 <c>code</c> 断言。
    /// </summary>
    public sealed class JsonlLogger
    {
        private readonly object _gate = new object();

        public JsonlLogger(string component = "client", string logDir = "logs")
        {
            Component = component;
            LogDir = logDir;
        }

        public string Component { get; }

        public string LogDir { get; }

        public string PathFor(DateTime when)
        {
            var stamp = when.ToString("yyyyMMdd", CultureInfo.InvariantCulture);
            return Path.Combine(LogDir, $"{Component}-{stamp}.jsonl");
        }

        /// <summary>写入一条日志并返回该行 JSON 文本（便于测试断言）。</summary>
        public string Log(string code, Severity severity = Severity.Info,
                          IReadOnlyDictionary<string, object?>? context = null)
        {
            if (string.IsNullOrWhiteSpace(code))
            {
                throw new ArgumentException("code 不能为空", nameof(code));
            }

            var now = DateTimeOffset.Now;
            var line = new StringBuilder()
                .Append("{\"code\":").Append(Quote(code))
                .Append(",\"context\":").Append(RenderContext(context))
                .Append(",\"severity\":").Append(Quote(severity.ToString().ToLowerInvariant()))
                .Append(",\"ts\":").Append(Quote(now.ToString("o", CultureInfo.InvariantCulture)))
                .Append('}')
                .ToString();

            lock (_gate)
            {
                if (!string.IsNullOrEmpty(LogDir))
                {
                    Directory.CreateDirectory(LogDir);
                }

                File.AppendAllText(PathFor(now.LocalDateTime), line + "\n", new UTF8Encoding(false));
            }

            return line;
        }

        private static string RenderContext(IReadOnlyDictionary<string, object?>? context)
        {
            if (context == null || context.Count == 0)
            {
                return "{}";
            }

            var keys = new List<string>(context.Keys);
            keys.Sort(StringComparer.Ordinal);

            var sb = new StringBuilder("{");
            for (var i = 0; i < keys.Count; i++)
            {
                if (i > 0)
                {
                    sb.Append(',');
                }

                sb.Append(Quote(keys[i])).Append(':').Append(RenderValue(context[keys[i]]));
            }

            return sb.Append('}').ToString();
        }

        private static string RenderValue(object? value)
        {
            switch (value)
            {
                case null:
                    return "null";
                case bool b:
                    return b ? "true" : "false";
                case float f:
                    return f.ToString("R", CultureInfo.InvariantCulture);
                case double d:
                    return d.ToString("R", CultureInfo.InvariantCulture);
                case sbyte or byte or short or ushort or int or uint or long or ulong or decimal:
                    return Convert.ToString(value, CultureInfo.InvariantCulture) ?? "null";
                default:
                    return Quote(Convert.ToString(value, CultureInfo.InvariantCulture) ?? string.Empty);
            }
        }

        private static string Quote(string raw)
        {
            var sb = new StringBuilder("\"");
            foreach (var ch in raw)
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
                    case '\r':
                        sb.Append("\\r");
                        break;
                    case '\t':
                        sb.Append("\\t");
                        break;
                    default:
                        if (ch < 0x20)
                        {
                            sb.Append("\\u").Append(((int)ch).ToString("x4", CultureInfo.InvariantCulture));
                        }
                        else
                        {
                            sb.Append(ch);
                        }

                        break;
                }
            }

            return sb.Append('"').ToString();
        }
    }
}
