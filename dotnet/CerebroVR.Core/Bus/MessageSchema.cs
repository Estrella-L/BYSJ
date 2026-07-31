using System.Collections.Generic;
using MessagePack;

namespace CerebroVR.Core.Bus
{
    /// <summary>
    /// Message_Bus 消息契约（design.md「跨层：Message_Bus」与「消息载荷」）。
    /// 本文件与 Python 侧 <c>sim/bus/schema.py</c> + <c>sim/bus/envelope.py</c> 为同一份结构的两种语言镜像：
    /// MessagePack map、字符串键、字段名逐字一致；坐标以 float32 扁平数组承载（Req 6.3、6.6）。
    /// </summary>
    public static class MessageSchema
    {
        /// <summary>当前 schema 版本，对应 Envelope 的 <c>v</c> 字段。</summary>
        public const int Version = 1;
    }

    /// <summary>
    /// topic / type 常量表（design.md 方向-套接字-topic 表）。SUB 端按前缀过滤（Req 6.1、6.6）。
    /// </summary>
    public static class BusTopics
    {
        // ---- 前缀（SUB 订阅过滤用）----
        public const string StatePrefix = "state.";
        public const string DiagPrefix = "diag.";
        public const string SessionPrefix = "session.";

        // ---- sim → client（PUB）----
        public const string StateInstruments = "state.instruments";
        public const string StateContacts = "state.contacts";
        public const string StateDeployment = "state.deployment";
        public const string DiagSimulation = "diag.simulation";
        public const string DiagAlert = "diag.alert";
        public const string SessionState = "session.state";
        public const string SessionSummary = "session.summary";

        // ---- client → sim（PUSH）----
        public const string CommandInsertion = "insertion";
        public const string CommandDeployment = "deployment";
        public const string CommandFluoroscopy = "fluoroscopy";
        public const string CommandContrast = "contrast";
        public const string CommandSession = "session";
        public const string CommandRecovery = "recovery";

        private static readonly string[] PublishTopicList =
        {
            StateInstruments, StateContacts, StateDeployment,
            DiagSimulation, DiagAlert,
            SessionState, SessionSummary
        };

        private static readonly string[] CommandTopicList =
        {
            CommandInsertion, CommandDeployment, CommandFluoroscopy,
            CommandContrast, CommandSession, CommandRecovery
        };

        private static readonly string[] PrefixList = { StatePrefix, DiagPrefix, SessionPrefix };

        /// <summary>sim → client 的全部 topic（同时也是 Envelope 的 <c>type</c> 取值）。</summary>
        public static IReadOnlyList<string> PublishTopics => PublishTopicList;

        /// <summary>client → sim 的全部 topic。</summary>
        public static IReadOnlyList<string> CommandTopics => CommandTopicList;

        /// <summary>三个订阅前缀。</summary>
        public static IReadOnlyList<string> SubscribePrefixes => PrefixList;

        public static bool IsPublishTopic(string? topic) => IndexOf(PublishTopicList, topic) >= 0;

        public static bool IsCommandTopic(string? topic) => IndexOf(CommandTopicList, topic) >= 0;

        public static bool IsKnownTopic(string? topic) => IsPublishTopic(topic) || IsCommandTopic(topic);

        /// <summary>取 topic 的订阅前缀（如 <c>state.instruments</c> → <c>state.</c>）；命令 topic 无前缀返回 null。</summary>
        public static string? PrefixOf(string? topic)
        {
            if (string.IsNullOrEmpty(topic))
            {
                return null;
            }

            foreach (var prefix in PrefixList)
            {
                if (topic!.StartsWith(prefix, System.StringComparison.Ordinal))
                {
                    return prefix;
                }
            }

            return null;
        }

        /// <summary>该 topic 是否落在给定订阅前缀下。</summary>
        public static bool MatchesPrefix(string? topic, string prefix) =>
            !string.IsNullOrEmpty(topic) && !string.IsNullOrEmpty(prefix)
            && topic!.StartsWith(prefix, System.StringComparison.Ordinal);

        private static int IndexOf(string[] source, string? value)
        {
            if (value == null)
            {
                return -1;
            }

            for (var i = 0; i < source.Length; i++)
            {
                if (string.Equals(source[i], value, System.StringComparison.Ordinal))
                {
                    return i;
                }
            }

            return -1;
        }
    }

    /// <summary>枚举字段的合法取值域，越界即拒绝反序列化结果（Req 6.3、20.6）。</summary>
    public static class MessageEnums
    {
        /// <summary>InsertionEvent.source_id（Req 16.2、17.4）。</summary>
        public static readonly string[] SourceIds =
        {
            "keyboard_mouse", "vr_controller", "touch_haptic", "replay"
        };

        /// <summary>InstrumentState.instrument_type（design.md Device_Library 枚举，Req 20.1）。</summary>
        public static readonly string[] InstrumentTypes =
        {
            "guidewire", "catheter", "stent", "coil", "balloon", "thrombectomy_device"
        };

        /// <summary>DeploymentEvent.deployment_kind（Req 20.6）。</summary>
        public static readonly string[] DeploymentKinds =
        {
            "release", "expand", "retract", "detach"
        };

        /// <summary>Session 终止原因（Req 12.6、13.2）。</summary>
        public static readonly string[] TerminationReasons =
        {
            "success", "timeout", "user_end", "diverged_abort"
        };

        /// <summary>SessionRunner 状态机（design.md 第 5 层）。</summary>
        public static readonly string[] SessionStates =
        {
            "idle", "loading", "running", "paused", "diverged", "finished"
        };

        /// <summary>Runtime_Mode（Req 7.3、13.3）。</summary>
        public static readonly string[] RuntimeModes = { "desktop", "vr" };

        /// <summary>
        /// 配置可选的输入源（Req 16.2）。注意不含 <c>replay</c>：回放只是 InsertionEvent 的来源，
        /// 不是可落库的 <c>input_source</c>（Req 13.3）。
        /// </summary>
        public static readonly string[] InputSources =
        {
            "keyboard_mouse", "vr_controller", "touch_haptic"
        };

        /// <summary>透视开关取值（design.md <c>{state: on|off}</c>）。</summary>
        public static readonly string[] FluoroscopyStates = { "on", "off" };

        /// <summary>Session 控制命令的动作（design.md「Session 生命周期」，Req 15.5）。</summary>
        public static readonly string[] SessionActions = { "start", "pause", "resume", "end" };

        /// <summary>发散恢复命令的动作（design.md「Session 生命周期」，Req 5.5）。</summary>
        public static readonly string[] RecoveryActions = { "restore_snapshot", "abort" };

        /// <summary><c>diag.alert</c> 允许的告警码（design.md「错误目录」中面向客户端广播的几条）。</summary>
        public static readonly string[] AlertCodes =
        {
            "simulation_degraded", "simulation_diverged", "solver_overload", "performance_degraded"
        };

        /// <summary>日志/告警级别，与 Python 侧 <c>Severity</c> 一致。</summary>
        public static readonly string[] Severities = { "debug", "info", "warning", "error" };

        public static bool Contains(string[] domain, string? value)
        {
            if (value == null)
            {
                return false;
            }

            foreach (var candidate in domain)
            {
                if (string.Equals(candidate, value, System.StringComparison.Ordinal))
                {
                    return true;
                }
            }

            return false;
        }
    }

    /// <summary>
    /// 可校验载荷：返回 null 表示通过，否则返回首个非法字段的描述（供 <see cref="MessageCodec"/> 转成
    /// <see cref="DecodeError"/>）。
    /// </summary>
    public interface IValidatablePayload
    {
        /// <summary>返回 null 表示合法；否则返回 <c>(字段名, 中文原因)</c>。</summary>
        (string Field, string Reason)? Validate();
    }

    /// <summary>
    /// 消息信封（MessagePack map，键顺序 <c>v</c>/<c>type</c>/<c>seq</c>/<c>t_wall_ns</c>/<c>payload</c>）。
    /// </summary>
    [MessagePackObject]
    public sealed class Envelope<TPayload>
    {
        [Key("v")]
        public int V { get; set; } = MessageSchema.Version;

        /// <summary>消息类型，取值即 topic（见 <see cref="BusTopics"/>）。</summary>
        [Key("type")]
        public string Type { get; set; } = string.Empty;

        /// <summary>每通道单调递增，订阅端据此检测丢帧（<c>bus_stream_gap</c>）。</summary>
        [Key("seq")]
        public long Seq { get; set; }

        /// <summary>发布端本机时钟纳秒，用于端到端延迟中位数统计（Req 6.5、14.9）。</summary>
        [Key("t_wall_ns")]
        public long TWallNs { get; set; }

        [Key("payload")]
        public TPayload Payload { get; set; } = default!;
    }

    /// <summary>
    /// 只含信封头的视图：先解出 <c>type</c> 再按类型解载荷（<c>payload</c> 键在反序列化时被跳过）。
    /// </summary>
    [MessagePackObject]
    public sealed class EnvelopeHeader
    {
        [Key("v")]
        public int V { get; set; } = MessageSchema.Version;

        [Key("type")]
        public string Type { get; set; } = string.Empty;

        [Key("seq")]
        public long Seq { get; set; }

        [Key("t_wall_ns")]
        public long TWallNs { get; set; }
    }

    // ================= client → sim =================

    /// <summary>插入事件（Req 8.4、16.1、21.10）。</summary>
    [MessagePackObject]
    public sealed class InsertionEvent : IValidatablePayload
    {
        /// <summary>目标 Instrument 的 <c>instrument_id</c>。</summary>
        [Key("device_id")]
        public string DeviceId { get; set; } = string.Empty;

        [Key("source_id")]
        public string SourceId { get; set; } = string.Empty;

        /// <summary>mm，正为推进。标量走 float64（与 Python 侧一致，只有坐标数组用 float32）。</summary>
        [Key("dz")]
        public double Dz { get; set; }

        /// <summary>度，绕长轴。</summary>
        [Key("dtheta")]
        public double Dtheta { get; set; }

        /// <summary>客户端单调时钟秒。</summary>
        [Key("timestamp")]
        public double Timestamp { get; set; }

        public (string Field, string Reason)? Validate()
        {
            if (string.IsNullOrEmpty(DeviceId))
            {
                return ("device_id", "器械标识不能为空");
            }

            if (!MessageEnums.Contains(MessageEnums.SourceIds, SourceId))
            {
                return ("source_id", $"输入源取值非法：{SourceId}");
            }

            return null;
        }
    }

    /// <summary>Deployment 事件：既作命令（Req 20.6、20.10）也作已生效状态（Req 20.7）。</summary>
    [MessagePackObject]
    public sealed class DeploymentEvent : IValidatablePayload
    {
        [Key("instrument_id")]
        public string InstrumentId { get; set; } = string.Empty;

        [Key("deployment_kind")]
        public string DeploymentKind { get; set; } = string.Empty;

        [Key("trigger_time")]
        public double TriggerTime { get; set; }

        [Key("parameters")]
        public Dictionary<string, object?> Parameters { get; set; } = new Dictionary<string, object?>();

        public (string Field, string Reason)? Validate()
        {
            if (string.IsNullOrEmpty(InstrumentId))
            {
                return ("instrument_id", "器械标识不能为空");
            }

            if (!MessageEnums.Contains(MessageEnums.DeploymentKinds, DeploymentKind))
            {
                return ("deployment_kind", $"Deployment 类型取值非法：{DeploymentKind}");
            }

            return null;
        }
    }

    /// <summary>透视开关命令：<c>{state: on|off}</c>（Req 10.2）。</summary>
    [MessagePackObject]
    public sealed class FluoroscopyCommand : IValidatablePayload
    {
        [Key("state")]
        public string State { get; set; } = "off";

        public (string Field, string Reason)? Validate() =>
            MessageEnums.Contains(MessageEnums.FluoroscopyStates, State)
                ? null
                : ("state", $"透视开关取值非法：{State}");
    }

    /// <summary>造影注射命令：<c>{volume_ml}</c>（Req 10.6）。</summary>
    [MessagePackObject]
    public sealed class ContrastCommand : IValidatablePayload
    {
        [Key("volume_ml")]
        public double VolumeMl { get; set; }

        public (string Field, string Reason)? Validate() =>
            VolumeMl >= 0.0 ? null : ("volume_ml", "造影用量不能为负");
    }

    /// <summary>Session 控制命令：<c>{action, task_id, trainee_alias}</c>（Req 11.5、15.5）。</summary>
    [MessagePackObject]
    public sealed class SessionCommand : IValidatablePayload
    {
        [Key("action")]
        public string Action { get; set; } = string.Empty;

        [Key("task_id")]
        public string? TaskId { get; set; }

        /// <summary>可选匿名标识，不得承载可直接识别自然人的字段（Req 13.6、19.3）。</summary>
        [Key("trainee_alias")]
        public string? TraineeAlias { get; set; }

        public (string Field, string Reason)? Validate()
        {
            if (!MessageEnums.Contains(MessageEnums.SessionActions, Action))
            {
                return ("action", $"Session 动作取值非法：{Action}");
            }

            // start 必须带 task_id（design.md：Idle --> Loading: SessionCommand(start, task_id)）。
            if (string.Equals(Action, "start", System.StringComparison.Ordinal)
                && string.IsNullOrEmpty(TaskId))
            {
                return ("task_id", "start 命令必须携带 task_id");
            }

            return null;
        }
    }

    /// <summary>发散恢复命令：<c>{action}</c>，取值 restore_snapshot / abort（Req 5.5）。</summary>
    [MessagePackObject]
    public sealed class RecoveryCommand : IValidatablePayload
    {
        [Key("action")]
        public string Action { get; set; } = string.Empty;

        public (string Field, string Reason)? Validate() =>
            MessageEnums.Contains(MessageEnums.RecoveryActions, Action)
                ? null
                : ("action", $"恢复动作取值非法：{Action}");
    }
}

namespace CerebroVR.Core.Bus
{
    // ================= sim → client =================

    /// <summary>单个 Instrument 的状态；<c>nodes_mm</c> 为 float32 扁平数组（x,y,z 依次排列）。</summary>
    [MessagePackObject]
    public sealed class InstrumentState : IValidatablePayload
    {
        [Key("instrument_id")]
        public string InstrumentId { get; set; } = string.Empty;

        [Key("instrument_type")]
        public string InstrumentType { get; set; } = string.Empty;

        /// <summary>节点坐标，mm，长度为 3×节点数。</summary>
        [Key("nodes_mm")]
        public float[] NodesMm { get; set; } = System.Array.Empty<float>();

        [Key("tip_index")]
        public int TipIndex { get; set; }

        [Key("insertion_mm")]
        public double InsertionMm { get; set; }

        /// <summary>节点数 = 扁平数组长度 / 3。</summary>
        [IgnoreMember]
        public int NodeCount => NodesMm.Length / 3;

        public (string Field, string Reason)? Validate()
        {
            if (string.IsNullOrEmpty(InstrumentId))
            {
                return ("instrument_id", "器械标识不能为空");
            }

            if (!MessageEnums.Contains(MessageEnums.InstrumentTypes, InstrumentType))
            {
                return ("instrument_type", $"器械类型取值非法：{InstrumentType}");
            }

            if (NodesMm.Length % 3 != 0)
            {
                return ("nodes_mm", $"坐标扁平数组长度必须为 3 的倍数，实际 {NodesMm.Length}");
            }

            if (NodesMm.Length > 0 && (TipIndex < 0 || TipIndex >= NodeCount))
            {
                return ("tip_index", $"尖端索引越界：{TipIndex} / 节点数 {NodeCount}");
            }

            return null;
        }
    }

    /// <summary><c>state.instruments</c> 载荷：一个 tick 恰好一帧（Req 4.4）。</summary>
    [MessagePackObject]
    public sealed class InstrumentStateFrame : IValidatablePayload
    {
        [Key("t_sim")]
        public double TSim { get; set; }

        [Key("instruments")]
        public List<InstrumentState> Instruments { get; set; } = new List<InstrumentState>();

        public (string Field, string Reason)? Validate()
        {
            for (var i = 0; i < Instruments.Count; i++)
            {
                var inner = Instruments[i]?.Validate();
                if (inner != null)
                {
                    return ($"instruments[{i}].{inner.Value.Field}", inner.Value.Reason);
                }

                if (Instruments[i] == null)
                {
                    return ($"instruments[{i}]", "器械状态不能为空");
                }
            }

            return null;
        }
    }

    /// <summary>血管壁接触事件（Req 4.3）。位置与法向为 float32 扁平数组，长度恒为 3。</summary>
    [MessagePackObject]
    public sealed class WallContactEvent : IValidatablePayload
    {
        [Key("t_sim")]
        public double TSim { get; set; }

        [Key("instrument_id")]
        public string InstrumentId { get; set; } = string.Empty;

        [Key("node_index")]
        public int NodeIndex { get; set; }

        [Key("position_mm")]
        public float[] PositionMm { get; set; } = new float[3];

        [Key("normal")]
        public float[] Normal { get; set; } = new float[3];

        [Key("force_n")]
        public double ForceN { get; set; }

        public (string Field, string Reason)? Validate()
        {
            if (string.IsNullOrEmpty(InstrumentId))
            {
                return ("instrument_id", "器械标识不能为空");
            }

            if (NodeIndex < 0)
            {
                return ("node_index", $"节点索引不能为负：{NodeIndex}");
            }

            if (PositionMm.Length != 3)
            {
                return ("position_mm", $"位置必须为 3 元 float32 数组，实际长度 {PositionMm.Length}");
            }

            if (Normal.Length != 3)
            {
                return ("normal", $"法向必须为 3 元 float32 数组，实际长度 {Normal.Length}");
            }

            return null;
        }
    }

    /// <summary>
    /// <c>state.contacts</c> 载荷：本 tick 的接触事件集合，可为空集（Envelope 的 payload 恒为 map，
    /// 故以 <c>contacts</c> 键承载事件数组；每个事件自带 <c>t_sim</c>，批本身不再重复该字段）。
    /// </summary>
    [MessagePackObject]
    public sealed class WallContactBatch : IValidatablePayload
    {
        [Key("contacts")]
        public List<WallContactEvent> Contacts { get; set; } = new List<WallContactEvent>();

        public (string Field, string Reason)? Validate()
        {
            for (var i = 0; i < Contacts.Count; i++)
            {
                if (Contacts[i] == null)
                {
                    return ($"contacts[{i}]", "接触事件不能为空");
                }

                var inner = Contacts[i].Validate();
                if (inner != null)
                {
                    return ($"contacts[{i}].{inner.Value.Field}", inner.Value.Reason);
                }
            }

            return null;
        }
    }

    /// <summary><c>diag.simulation</c> 载荷：频率与耗时统计（Req 5.2、14.9）。</summary>
    [MessagePackObject]
    public sealed class SimulationDiagnostics : IValidatablePayload
    {
        [Key("t_sim")]
        public double TSim { get; set; }

        [Key("physics_hz")]
        public double PhysicsHz { get; set; }

        /// <summary>本统计窗口内单个 tick 耗时的中位数，ms。</summary>
        [Key("tick_ms_median")]
        public double TickMsMedian { get; set; }

        /// <summary>本统计窗口内单个 tick 耗时的最大值，ms。</summary>
        [Key("tick_ms_max")]
        public double TickMsMax { get; set; }

        /// <summary>当前激活的接触约束数（Req 4.5 的过载判据）。</summary>
        [Key("active_contacts")]
        public int ActiveContacts { get; set; }

        /// <summary>被跳过的 tick 累计数（`tick_overrun` 后最多跳 1 个）。</summary>
        [Key("skipped_ticks")]
        public int SkippedTicks { get; set; }

        /// <summary>PerformanceGovernor 当前降级等级 0–3（Req 14.8）。</summary>
        [Key("degrade_level")]
        public int DegradeLevel { get; set; }

        public (string Field, string Reason)? Validate()
        {
            if (TSim < 0.0)
            {
                return ("t_sim", $"仿真时刻不能为负：{TSim}");
            }

            if (PhysicsHz < 0.0)
            {
                return ("physics_hz", $"物理频率不能为负：{PhysicsHz}");
            }

            if (TickMsMedian < 0.0 || TickMsMax < 0.0)
            {
                return ("tick_ms_median", "tick 耗时不能为负");
            }

            if (ActiveContacts < 0)
            {
                return ("active_contacts", $"接触约束数不能为负：{ActiveContacts}");
            }

            if (SkippedTicks < 0)
            {
                return ("skipped_ticks", $"跳过的 tick 数不能为负：{SkippedTicks}");
            }

            if (DegradeLevel < 0 || DegradeLevel > 3)
            {
                return ("degrade_level", $"降级等级须落在 0–3，实际 {DegradeLevel}");
            }

            return null;
        }
    }

    /// <summary><c>diag.alert</c> 载荷：错误目录中的告警码 + 中文提示（design.md 错误目录）。</summary>
    [MessagePackObject]
    public sealed class DiagnosticAlert : IValidatablePayload
    {
        [Key("code")]
        public string Code { get; set; } = string.Empty;

        [Key("severity")]
        public string Severity { get; set; } = "warning";

        /// <summary>用户可见中文提示。</summary>
        [Key("message")]
        public string Message { get; set; } = string.Empty;

        [Key("context")]
        public Dictionary<string, object?> Context { get; set; } = new Dictionary<string, object?>();

        public (string Field, string Reason)? Validate()
        {
            if (!MessageEnums.Contains(MessageEnums.AlertCodes, Code))
            {
                return ("code", $"告警码取值非法：{Code}");
            }

            if (!MessageEnums.Contains(MessageEnums.Severities, Severity))
            {
                return ("severity", $"告警级别取值非法：{Severity}");
            }

            if (string.IsNullOrWhiteSpace(Message))
            {
                return ("message", "告警必须携带中文可读提示");
            }

            return null;
        }
    }

    /// <summary>指标快照，<c>session.state</c> 与 <c>session.summary</c> 共用（Req 12、13.2）。</summary>
    [MessagePackObject]
    public sealed class MetricsSnapshot
    {
        [Key("procedure_time_s")]
        public double ProcedureTimeS { get; set; }

        [Key("fluoroscopy_time_s")]
        public double FluoroscopyTimeS { get; set; }

        [Key("contrast_volume_ml")]
        public double ContrastVolumeMl { get; set; }

        [Key("wall_contact_events")]
        public int WallContactEvents { get; set; }

        [Key("cumulative_force_ns")]
        public double CumulativeForceNs { get; set; }

        /// <summary>无 Centerline 时为 null（Req 12.3、17.2）。</summary>
        [Key("path_length_ratio")]
        public double? PathLengthRatio { get; set; }

        [Key("cannulation_attempts")]
        public int CannulationAttempts { get; set; }
    }

    /// <summary><c>session.state</c> 载荷：进行中指标快照（Req 12.1、15.5）。</summary>
    [MessagePackObject]
    public sealed class SessionStateMessage : IValidatablePayload
    {
        [Key("session_id")]
        public string SessionId { get; set; } = string.Empty;

        [Key("task_id")]
        public string TaskId { get; set; } = string.Empty;

        [Key("state")]
        public string State { get; set; } = "idle";

        /// <summary>本 Session 已进行的秒数；只在 <c>running</c> 推进（Req 15.5）。</summary>
        [Key("elapsed_s")]
        public double ElapsedS { get; set; }

        [Key("metrics")]
        public MetricsSnapshot Metrics { get; set; } = new MetricsSnapshot();

        public (string Field, string Reason)? Validate()
        {
            if (!MessageEnums.Contains(MessageEnums.SessionStates, State))
            {
                return ("state", $"Session 状态取值非法：{State}");
            }

            if (ElapsedS < 0.0)
            {
                return ("elapsed_s", $"已进行秒数不能为负：{ElapsedS}");
            }

            return null;
        }
    }

    /// <summary><c>session.summary</c> 载荷：结束汇总，字段与 SQLite <c>sessions</c> 表对齐（Req 13.2、13.3）。</summary>
    [MessagePackObject]
    public sealed class SessionSummaryMessage : IValidatablePayload
    {
        [Key("session_id")]
        public string SessionId { get; set; } = string.Empty;

        [Key("task_id")]
        public string TaskId { get; set; } = string.Empty;

        [Key("trainee_alias")]
        public string? TraineeAlias { get; set; }

        [Key("started_at")]
        public string StartedAt { get; set; } = string.Empty;

        [Key("ended_at")]
        public string EndedAt { get; set; } = string.Empty;

        [Key("termination_reason")]
        public string TerminationReason { get; set; } = string.Empty;

        [Key("runtime_mode")]
        public string RuntimeMode { get; set; } = "desktop";

        [Key("input_source")]
        public string InputSource { get; set; } = "keyboard_mouse";

        [Key("success")]
        public bool Success { get; set; }

        [Key("schema_version")]
        public int SchemaVersion { get; set; } = MessageSchema.Version;

        [Key("metrics")]
        public MetricsSnapshot Metrics { get; set; } = new MetricsSnapshot();

        /// <summary>预留扩展指标（Req 20.12）。</summary>
        [Key("metrics_extensions_json")]
        public string? MetricsExtensionsJson { get; set; }

        public (string Field, string Reason)? Validate()
        {
            if (!MessageEnums.Contains(MessageEnums.TerminationReasons, TerminationReason))
            {
                return ("termination_reason", $"终止原因取值非法：{TerminationReason}");
            }

            if (!MessageEnums.Contains(MessageEnums.RuntimeModes, RuntimeMode))
            {
                return ("runtime_mode", $"运行模式取值非法：{RuntimeMode}");
            }

            if (!MessageEnums.Contains(MessageEnums.InputSources, InputSource))
            {
                return ("input_source", $"输入源取值非法：{InputSource}");
            }

            if (SchemaVersion != MessageSchema.Version)
            {
                return ("schema_version", $"schema 版本必须为 {MessageSchema.Version}，实际 {SchemaVersion}");
            }

            if (string.IsNullOrEmpty(StartedAt) || string.IsNullOrEmpty(EndedAt))
            {
                return (string.IsNullOrEmpty(StartedAt) ? "started_at" : "ended_at", "起止时刻不能为空");
            }

            return null;
        }
    }
}
