using System;
using System.Collections.Generic;
using MessagePack;
using MessagePack.Formatters;
using MessagePack.Resolvers;

namespace CerebroVR.Core.Bus
{
    /// <summary>反序列化失败的错误码（与 design.md 错误目录同风格，测试以 <c>Code</c> 断言）。</summary>
    public static class DecodeErrorCodes
    {
        /// <summary>字节流不是合法 MessagePack 或结构与 schema 不匹配。</summary>
        public const string MessageDecodeFailed = "message_decode_failed";

        /// <summary>Envelope 的 <c>v</c> 与本端 schema 版本不一致。</summary>
        public const string MessageVersionUnsupported = "message_version_unsupported";

        /// <summary><c>type</c> 不在 topic 常量表内。</summary>
        public const string MessageTypeUnknown = "message_type_unknown";

        /// <summary><c>type</c> 已知但与请求的载荷类型不对应。</summary>
        public const string MessageTypeMismatch = "message_type_mismatch";

        /// <summary>载荷字段缺失、越界或枚举取值非法。</summary>
        public const string MessageFieldInvalid = "message_field_invalid";
    }

    /// <summary>解码失败描述：错误码 + 出错字段 + 中文提示。</summary>
    public sealed class DecodeError
    {
        public DecodeError(string code, string message, string? field = null)
        {
            Code = code;
            Message = message;
            Field = field;
        }

        public string Code { get; }

        /// <summary>用户/日志可见中文说明。</summary>
        public string Message { get; }

        /// <summary>出错字段名（如 <c>payload.source_id</c>），无则为 null。</summary>
        public string? Field { get; }

        public override string ToString() =>
            Field == null ? $"{Code}: {Message}" : $"{Code}[{Field}]: {Message}";
    }

    /// <summary>按 <c>type</c> 动态解码的结果：信封头 + 已解出的具体载荷。</summary>
    public sealed class DecodedMessage
    {
        public DecodedMessage(EnvelopeHeader header, object payload)
        {
            Header = header;
            Payload = payload;
        }

        public EnvelopeHeader Header { get; }

        public object Payload { get; }

        public string Type => Header.Type;

        public long Seq => Header.Seq;

        public long TWallNs => Header.TWallNs;

        /// <summary>按期望类型取载荷；类型不符返回 false。</summary>
        public bool TryGetPayload<TPayload>(out TPayload payload) where TPayload : class
        {
            payload = (Payload as TPayload)!;
            return payload != null;
        }
    }

    /// <summary>
    /// Envelope 编解码（Req 6.3、6.6、16.1）。反序列化失败一律以 <see cref="Result{T,E}"/> 返回
    /// <see cref="DecodeError"/>，不向调用方抛异常。
    /// </summary>
    public static class MessageCodec
    {
        /// <summary>
        /// 序列化选项：map + 字符串键（由 <c>[Key("...")]</c> 决定），<c>object</c> 值走
        /// <see cref="PrimitiveObjectFormatter"/> 以便与 Python 侧的任意 dict 互通，
        /// <c>float[]</c> 走 <see cref="Float32ArrayFormatter"/> 以对齐 Python 侧的 bin 扁平数组；
        /// 来自总线的字节流一律按不可信数据处理。
        /// </summary>
        public static readonly MessagePackSerializerOptions Options =
            MessagePackSerializerOptions.Standard
                .WithResolver(CompositeResolver.Create(
                    new IMessagePackFormatter[]
                    {
                        PrimitiveObjectFormatter.Instance,
                        Float32ArrayFormatter.Instance
                    },
                    new IFormatterResolver[] { StandardResolver.Instance }))
                .WithSecurity(MessagePackSecurity.UntrustedData);

        private static readonly Dictionary<string, Type> PayloadTypes = new Dictionary<string, Type>(StringComparer.Ordinal)
        {
            // sim → client
            { BusTopics.StateInstruments, typeof(InstrumentStateFrame) },
            { BusTopics.StateContacts, typeof(WallContactBatch) },
            { BusTopics.StateDeployment, typeof(DeploymentEvent) },
            { BusTopics.DiagSimulation, typeof(SimulationDiagnostics) },
            { BusTopics.DiagAlert, typeof(DiagnosticAlert) },
            { BusTopics.SessionState, typeof(SessionStateMessage) },
            { BusTopics.SessionSummary, typeof(SessionSummaryMessage) },
            // client → sim
            { BusTopics.CommandInsertion, typeof(InsertionEvent) },
            { BusTopics.CommandDeployment, typeof(DeploymentEvent) },
            { BusTopics.CommandFluoroscopy, typeof(FluoroscopyCommand) },
            { BusTopics.CommandContrast, typeof(ContrastCommand) },
            { BusTopics.CommandSession, typeof(SessionCommand) },
            { BusTopics.CommandRecovery, typeof(RecoveryCommand) },
        };

        /// <summary>topic / type 对应的载荷 CLR 类型；未知 type 返回 null。</summary>
        public static Type? PayloadTypeFor(string? type)
        {
            if (type == null)
            {
                return null;
            }

            return PayloadTypes.TryGetValue(type, out var clr) ? clr : null;
        }

        /// <summary>按 type / seq / t_wall_ns 组装并序列化一条消息。</summary>
        public static byte[] Encode<TPayload>(string type, long seq, long tWallNs, TPayload payload) =>
            EncodeEnvelope(new Envelope<TPayload>
            {
                V = MessageSchema.Version,
                Type = type,
                Seq = seq,
                TWallNs = tWallNs,
                Payload = payload
            });

        /// <summary>序列化已组装好的信封。</summary>
        public static byte[] EncodeEnvelope<TPayload>(Envelope<TPayload> envelope)
        {
            if (envelope == null)
            {
                throw new ArgumentNullException(nameof(envelope));
            }

            return MessagePackSerializer.Serialize(envelope, Options);
        }

        /// <summary>只解信封头（跳过 <c>payload</c>），用于按 type 分派与延迟统计。</summary>
        public static Result<EnvelopeHeader, DecodeError> DecodeHeader(ReadOnlyMemory<byte> bytes)
        {
            EnvelopeHeader? header;
            try
            {
                header = MessagePackSerializer.Deserialize<EnvelopeHeader>(bytes, Options);
            }
            catch (Exception ex) when (ex is MessagePackSerializationException || ex is InvalidOperationException)
            {
                return Result<EnvelopeHeader, DecodeError>.Err(new DecodeError(
                    DecodeErrorCodes.MessageDecodeFailed, $"消息头反序列化失败：{ex.Message}"));
            }

            if (header == null)
            {
                return Result<EnvelopeHeader, DecodeError>.Err(new DecodeError(
                    DecodeErrorCodes.MessageDecodeFailed, "消息为空"));
            }

            var envelopeError = ValidateHeader(header);
            return envelopeError == null
                ? Result<EnvelopeHeader, DecodeError>.Ok(header)
                : Result<EnvelopeHeader, DecodeError>.Err(envelopeError);
        }

        /// <summary>
        /// 按已知载荷类型解码。版本不符、type 未知或与 <typeparamref name="TPayload"/> 不匹配、
        /// 载荷字段非法时均返回 <see cref="DecodeError"/>。
        /// </summary>
        public static Result<Envelope<TPayload>, DecodeError> Decode<TPayload>(ReadOnlyMemory<byte> bytes)
            where TPayload : class
        {
            Envelope<TPayload>? envelope;
            try
            {
                envelope = MessagePackSerializer.Deserialize<Envelope<TPayload>>(bytes, Options);
            }
            catch (Exception ex) when (ex is MessagePackSerializationException || ex is InvalidOperationException)
            {
                return Result<Envelope<TPayload>, DecodeError>.Err(new DecodeError(
                    DecodeErrorCodes.MessageDecodeFailed, $"消息反序列化失败：{ex.Message}"));
            }

            if (envelope == null)
            {
                return Result<Envelope<TPayload>, DecodeError>.Err(new DecodeError(
                    DecodeErrorCodes.MessageDecodeFailed, "消息为空"));
            }

            var headerError = ValidateHeader(new EnvelopeHeader
            {
                V = envelope.V,
                Type = envelope.Type,
                Seq = envelope.Seq,
                TWallNs = envelope.TWallNs
            });

            if (headerError != null)
            {
                return Result<Envelope<TPayload>, DecodeError>.Err(headerError);
            }

            var expected = PayloadTypeFor(envelope.Type);
            if (expected != typeof(TPayload))
            {
                return Result<Envelope<TPayload>, DecodeError>.Err(new DecodeError(
                    DecodeErrorCodes.MessageTypeMismatch,
                    $"消息类型 {envelope.Type} 对应载荷 {expected?.Name}，与请求的 {typeof(TPayload).Name} 不符",
                    "type"));
            }

            if (envelope.Payload == null)
            {
                return Result<Envelope<TPayload>, DecodeError>.Err(new DecodeError(
                    DecodeErrorCodes.MessageFieldInvalid, "载荷缺失", "payload"));
            }

            var payloadError = ValidatePayload(envelope.Payload);
            return payloadError == null
                ? Result<Envelope<TPayload>, DecodeError>.Ok(envelope)
                : Result<Envelope<TPayload>, DecodeError>.Err(payloadError);
        }

        /// <summary>先读 <c>type</c> 再按 topic 常量表分派解码，供 SUB / PULL 侧统一入口使用。</summary>
        public static Result<DecodedMessage, DecodeError> DecodeAny(ReadOnlyMemory<byte> bytes)
        {
            var headerResult = DecodeHeader(bytes);
            if (!headerResult.TryGetValue(out var header, out var headerError))
            {
                return Result<DecodedMessage, DecodeError>.Err(headerError);
            }

            switch (header.Type)
            {
                case BusTopics.StateInstruments:
                    return Lift<InstrumentStateFrame>(bytes);
                case BusTopics.StateContacts:
                    return Lift<WallContactBatch>(bytes);
                case BusTopics.StateDeployment:
                case BusTopics.CommandDeployment:
                    return Lift<DeploymentEvent>(bytes);
                case BusTopics.DiagSimulation:
                    return Lift<SimulationDiagnostics>(bytes);
                case BusTopics.DiagAlert:
                    return Lift<DiagnosticAlert>(bytes);
                case BusTopics.SessionState:
                    return Lift<SessionStateMessage>(bytes);
                case BusTopics.SessionSummary:
                    return Lift<SessionSummaryMessage>(bytes);
                case BusTopics.CommandInsertion:
                    return Lift<InsertionEvent>(bytes);
                case BusTopics.CommandFluoroscopy:
                    return Lift<FluoroscopyCommand>(bytes);
                case BusTopics.CommandContrast:
                    return Lift<ContrastCommand>(bytes);
                case BusTopics.CommandSession:
                    return Lift<SessionCommand>(bytes);
                case BusTopics.CommandRecovery:
                    return Lift<RecoveryCommand>(bytes);
                default:
                    return Result<DecodedMessage, DecodeError>.Err(new DecodeError(
                        DecodeErrorCodes.MessageTypeUnknown, $"未知消息类型：{header.Type}", "type"));
            }
        }

        private static Result<DecodedMessage, DecodeError> Lift<TPayload>(ReadOnlyMemory<byte> bytes)
            where TPayload : class
        {
            var result = Decode<TPayload>(bytes);
            if (!result.TryGetValue(out var envelope, out var error))
            {
                return Result<DecodedMessage, DecodeError>.Err(error);
            }

            var header = new EnvelopeHeader
            {
                V = envelope.V,
                Type = envelope.Type,
                Seq = envelope.Seq,
                TWallNs = envelope.TWallNs
            };

            return Result<DecodedMessage, DecodeError>.Ok(new DecodedMessage(header, envelope.Payload));
        }

        private static DecodeError? ValidateHeader(EnvelopeHeader header)
        {
            if (header.V != MessageSchema.Version)
            {
                return new DecodeError(
                    DecodeErrorCodes.MessageVersionUnsupported,
                    $"消息 schema 版本不受支持：{header.V}（本端 {MessageSchema.Version}）",
                    "v");
            }

            if (!BusTopics.IsKnownTopic(header.Type))
            {
                return new DecodeError(
                    DecodeErrorCodes.MessageTypeUnknown, $"未知消息类型：{header.Type}", "type");
            }

            if (header.Seq < 0)
            {
                return new DecodeError(
                    DecodeErrorCodes.MessageFieldInvalid, $"序号不能为负：{header.Seq}", "seq");
            }

            if (header.TWallNs < 0)
            {
                return new DecodeError(
                    DecodeErrorCodes.MessageFieldInvalid, $"发布时刻不能为负：{header.TWallNs}", "t_wall_ns");
            }

            return null;
        }

        private static DecodeError? ValidatePayload(object payload)
        {
            if (payload is IValidatablePayload validatable)
            {
                var issue = validatable.Validate();
                if (issue != null)
                {
                    return new DecodeError(
                        DecodeErrorCodes.MessageFieldInvalid,
                        issue.Value.Reason,
                        $"payload.{issue.Value.Field}");
                }
            }

            return null;
        }
    }
}
