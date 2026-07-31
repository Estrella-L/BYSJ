using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using CerebroVR.Core.Bus;

namespace CerebroVR.Core.Config
{
    /// <summary>配置读取失败原因（Req 18.5；错误以结果类型返回，不抛异常）。</summary>
    public sealed class ConfigError
    {
        public ConfigError(string reason, string? path = null)
        {
            Reason = reason ?? string.Empty;
            Path = path;
        }

        /// <summary>中文可读原因，含行号。</summary>
        public string Reason { get; }

        /// <summary>配置文件路径（从字符串解析时为 null）。</summary>
        public string? Path { get; }

        public override string ToString() =>
            string.IsNullOrEmpty(Path) ? Reason : $"{Path}: {Reason}";
    }

    /// <summary>Message_Bus 段（Req 6.4、18.5）。</summary>
    public sealed class BusSection
    {
        public const string DefaultHost = "127.0.0.1";
        public const int DefaultPubPort = 5555;
        public const int DefaultPullPort = 5556;

        public string Host { get; set; } = DefaultHost;

        public int PubPort { get; set; } = DefaultPubPort;

        public int PullPort { get; set; } = DefaultPullPort;
    }

    /// <summary>物理循环段（design.md 第 2 层）。</summary>
    public sealed class PhysicsSection
    {
        public int TargetHz { get; set; } = 60;

        public int MaxSkipTicks { get; set; } = 1;

        public double SnapshotIntervalS { get; set; } = 1.0;

        public double DivergenceSpeedMs { get; set; } = 5.0;
    }

    /// <summary>评估与持久化段（Req 13.1、13.5、10.6）。</summary>
    public sealed class AssessmentSection
    {
        public const string DefaultDatabasePath = "data/sessions.db";
        public const string DefaultBackupDir = "data/backup";

        public string DatabasePath { get; set; } = DefaultDatabasePath;

        public string BackupDir { get; set; } = DefaultBackupDir;

        public double ContrastMlPerInjection { get; set; } = 5.0;
    }

    /// <summary>力反馈段（Req 9.1、9.5）。<see cref="Enabled"/> 即「力反馈开关」。</summary>
    public sealed class HapticsSection
    {
        public bool Enabled { get; set; }

        public double MaxForceN { get; set; } = 3.0;

        public int UpdateHz { get; set; } = 1000;
    }

    /// <summary>鼠标步长段（Req 21.5–21.8）。</summary>
    public sealed class MouseSection
    {
        public double WheelStepMm { get; set; } = 1.0;

        public double DragAdvanceMmPerPx { get; set; } = 0.2;

        public double DragRotateDegPerPx { get; set; } = 0.5;
    }

    /// <summary>死区段（Req 8.5）。</summary>
    public sealed class DeadzoneSection
    {
        public double DzMm { get; set; } = 0.1;

        public double DthetaDeg { get; set; } = 1.0;
    }

    /// <summary>DSA 渲染段（Req 10.7）。</summary>
    public sealed class DsaSection
    {
        public double MuLumen { get; set; } = 0.02;

        public double MuMetal { get; set; } = 0.35;

        public double BackgroundBrightness { get; set; } = 0.92;

        public double ContrastDecayS { get; set; } = 3.0;
    }

    /// <summary>键位绑定段（Req 21.16–21.18、21.22、20.10）。冲突校验由 KeyBindingTable 负责。</summary>
    public sealed class BindingsSection
    {
        /// <summary>按键 → 目标 <c>instrument_id</c>（Req 21.2、21.4）。</summary>
        public Dictionary<string, string> SelectInstrument { get; } = new Dictionary<string, string>(StringComparer.Ordinal);

        public string ToggleFluoroscopy { get; set; } = "F2";

        public string InjectContrast { get; set; } = "C";

        public string DeploymentTrigger { get; set; } = "Space";

        public string SessionStartStop { get; set; } = "F5";

        public string HelpOverlay { get; set; } = "H";

        public string FitView { get; set; } = "F";

        public string FollowTip { get; set; } = "T";
    }

    /// <summary>结构化日志段（design.md「处理原则 3」）。</summary>
    public sealed class LoggingSection
    {
        public string Dir { get; set; } = "logs";

        public string SimPrefix { get; set; } = "sim";

        public string ClientPrefix { get; set; } = "client";
    }

    /// <summary>
    /// <c>config/simulator.yaml</c> 的运行时模型：全部运行时配置集中一处，覆盖
    /// <c>runtime_mode</c>、Message_Bus 端口、数据库路径、<c>input_source</c>、力反馈开关
    /// （Req 18.5、18.6）。
    ///
    /// <para><c>runtime_mode</c> 与 <c>input_source</c> 以 <b>原样字符串</b> 保存（缺失即 null），
    /// 合法性判定与回退一律交给 <see cref="ModeResolver"/>，使解析层不做策略、往返不丢信息
    /// （Req 7.3、16.3）。</para>
    /// </summary>
    public sealed class SimulatorConfig
    {
        /// <summary>仓库内唯一配置文件的相对路径（Req 18.5）。</summary>
        public const string DefaultRelativePath = "config/simulator.yaml";

        /// <summary><c>runtime_mode</c> 原样值；缺失为 null，非法值原样保留。</summary>
        public string? RuntimeMode { get; set; }

        /// <summary><c>input_source</c> 原样值；缺失为 null，非法值原样保留。</summary>
        public string? InputSource { get; set; }

        public BusSection Bus { get; } = new BusSection();

        public PhysicsSection Physics { get; } = new PhysicsSection();

        public AssessmentSection Assessment { get; } = new AssessmentSection();

        public HapticsSection Haptics { get; } = new HapticsSection();

        public MouseSection Mouse { get; } = new MouseSection();

        public DeadzoneSection Deadzone { get; } = new DeadzoneSection();

        public DsaSection Dsa { get; } = new DsaSection();

        public BindingsSection Bindings { get; } = new BindingsSection();

        public LoggingSection Logging { get; } = new LoggingSection();

        /// <summary>出厂默认配置：<c>desktop</c> + <c>keyboard_mouse</c>，力反馈关闭（Req 18.6、16.3、9.1）。</summary>
        public static SimulatorConfig Defaults()
        {
            var config = new SimulatorConfig
            {
                RuntimeMode = MessageEnums.RuntimeModes[0],
                InputSource = MessageEnums.SourceIds[0]
            };
            config.Bindings.SelectInstrument["1"] = "gw_1";
            config.Bindings.SelectInstrument["2"] = "cath_1";
            return config;
        }

        /// <summary>从 YAML 文本解析；仅在文档结构不可读时失败，字段级异常一律回落到默认值。</summary>
        public static Result<SimulatorConfig, ConfigError> Parse(string? yaml, string? path = null)
        {
            var document = YamlLite.Parse(yaml);
            if (document.IsErr)
            {
                return Result<SimulatorConfig, ConfigError>.Err(new ConfigError(document.Error, path));
            }

            var root = (IReadOnlyDictionary<string, object?>)document.Value;
            var config = new SimulatorConfig
            {
                RuntimeMode = YamlLite.Text(root, "runtime_mode"),
                InputSource = YamlLite.Text(root, "input_source")
            };

            var bus = YamlLite.Section(root, "bus");
            config.Bus.Host = NonEmpty(YamlLite.Text(bus, "host"), BusSection.DefaultHost);
            config.Bus.PubPort = Port(YamlLite.Integer(bus, "pub_port"), BusSection.DefaultPubPort);
            config.Bus.PullPort = Port(YamlLite.Integer(bus, "pull_port"), BusSection.DefaultPullPort);

            var physics = YamlLite.Section(root, "physics");
            config.Physics.TargetHz = PositiveInt(YamlLite.Integer(physics, "target_hz"), 60);
            config.Physics.MaxSkipTicks = NonNegativeInt(YamlLite.Integer(physics, "max_skip_ticks"), 1);
            config.Physics.SnapshotIntervalS = Positive(YamlLite.Number(physics, "snapshot_interval_s"), 1.0);
            config.Physics.DivergenceSpeedMs = Positive(YamlLite.Number(physics, "divergence_speed_m_s"), 5.0);

            var assessment = YamlLite.Section(root, "assessment");
            config.Assessment.DatabasePath =
                NonEmpty(YamlLite.Text(assessment, "database_path"), AssessmentSection.DefaultDatabasePath);
            config.Assessment.BackupDir =
                NonEmpty(YamlLite.Text(assessment, "backup_dir"), AssessmentSection.DefaultBackupDir);
            config.Assessment.ContrastMlPerInjection =
                Positive(YamlLite.Number(assessment, "contrast_ml_per_injection"), 5.0);

            var haptics = YamlLite.Section(root, "haptics");
            config.Haptics.Enabled = YamlLite.Bool(haptics, "enabled") ?? false;
            config.Haptics.MaxForceN = Positive(YamlLite.Number(haptics, "max_force_n"), 3.0);
            config.Haptics.UpdateHz = PositiveInt(YamlLite.Integer(haptics, "update_hz"), 1000);

            var mouse = YamlLite.Section(root, "mouse");
            config.Mouse.WheelStepMm = NonNegative(YamlLite.Number(mouse, "wheel_step_mm"), 1.0);
            config.Mouse.DragAdvanceMmPerPx = NonNegative(YamlLite.Number(mouse, "drag_advance_mm_per_px"), 0.2);
            config.Mouse.DragRotateDegPerPx = NonNegative(YamlLite.Number(mouse, "drag_rotate_deg_per_px"), 0.5);

            var deadzone = YamlLite.Section(root, "deadzone");
            config.Deadzone.DzMm = NonNegative(YamlLite.Number(deadzone, "dz_mm"), 0.1);
            config.Deadzone.DthetaDeg = NonNegative(YamlLite.Number(deadzone, "dtheta_deg"), 1.0);

            var dsa = YamlLite.Section(root, "dsa");
            config.Dsa.MuLumen = NonNegative(YamlLite.Number(dsa, "mu_lumen"), 0.02);
            config.Dsa.MuMetal = NonNegative(YamlLite.Number(dsa, "mu_metal"), 0.35);
            config.Dsa.BackgroundBrightness = NonNegative(YamlLite.Number(dsa, "background_brightness"), 0.92);
            config.Dsa.ContrastDecayS = Positive(YamlLite.Number(dsa, "contrast_decay_s"), 3.0);

            var bindings = YamlLite.Section(root, "bindings");
            var selectInstrument = YamlLite.Section(bindings, "select_instrument");
            if (selectInstrument != null)
            {
                foreach (var pair in selectInstrument)
                {
                    var target = YamlLite.Text(selectInstrument, pair.Key);
                    if (!string.IsNullOrEmpty(target))
                    {
                        config.Bindings.SelectInstrument[pair.Key] = target!;
                    }
                }
            }
            else
            {
                config.Bindings.SelectInstrument["1"] = "gw_1";
                config.Bindings.SelectInstrument["2"] = "cath_1";
            }

            config.Bindings.ToggleFluoroscopy = NonEmpty(YamlLite.Text(bindings, "toggle_fluoroscopy"), "F2");
            config.Bindings.InjectContrast = NonEmpty(YamlLite.Text(bindings, "inject_contrast"), "C");
            config.Bindings.DeploymentTrigger = NonEmpty(YamlLite.Text(bindings, "deployment_trigger"), "Space");
            config.Bindings.SessionStartStop = NonEmpty(YamlLite.Text(bindings, "session_start_stop"), "F5");
            config.Bindings.HelpOverlay = NonEmpty(YamlLite.Text(bindings, "help_overlay"), "H");
            config.Bindings.FitView = NonEmpty(YamlLite.Text(bindings, "fit_view"), "F");
            config.Bindings.FollowTip = NonEmpty(YamlLite.Text(bindings, "follow_tip"), "T");

            var logging = YamlLite.Section(root, "logging");
            config.Logging.Dir = NonEmpty(YamlLite.Text(logging, "dir"), "logs");
            config.Logging.SimPrefix = NonEmpty(YamlLite.Text(logging, "sim_prefix"), "sim");
            config.Logging.ClientPrefix = NonEmpty(YamlLite.Text(logging, "client_prefix"), "client");

            return Result<SimulatorConfig, ConfigError>.Ok(config);
        }

        /// <summary>从磁盘读取；文件缺失或不可读同样以结果类型返回（不抛异常）。</summary>
        public static Result<SimulatorConfig, ConfigError> Load(string path)
        {
            if (string.IsNullOrWhiteSpace(path))
            {
                return Result<SimulatorConfig, ConfigError>.Err(new ConfigError("配置文件路径为空"));
            }

            try
            {
                if (!File.Exists(path))
                {
                    return Result<SimulatorConfig, ConfigError>.Err(new ConfigError("配置文件不存在", path));
                }

                return Parse(File.ReadAllText(path), path);
            }
            catch (IOException ex)
            {
                return Result<SimulatorConfig, ConfigError>.Err(new ConfigError($"配置文件读取失败：{ex.Message}", path));
            }
            catch (UnauthorizedAccessException ex)
            {
                return Result<SimulatorConfig, ConfigError>.Err(new ConfigError($"配置文件无读取权限：{ex.Message}", path));
            }
        }

        /// <summary>
        /// 读取失败时回落到出厂默认的全函数入口：模式解析绝不因配置不可读而启动失败
        /// （Req 7.3、16.3、18.6）。
        /// </summary>
        public static SimulatorConfig LoadOrDefaults(string? path) =>
            string.IsNullOrWhiteSpace(path)
                ? Defaults()
                : Load(path!).ValueOr(Defaults());

        /// <summary>序列化为块风格 YAML；缺失（null）的模式字段不写出，保证解析-序列化往返等价。</summary>
        public string ToYaml()
        {
            var sb = new StringBuilder();
            if (RuntimeMode != null)
            {
                sb.Append("runtime_mode: ").Append(YamlLite.Quote(RuntimeMode)).Append('\n');
            }

            if (InputSource != null)
            {
                sb.Append("input_source: ").Append(YamlLite.Quote(InputSource)).Append('\n');
            }

            sb.Append("bus:\n")
                .Append("  host: ").Append(YamlLite.Quote(Bus.Host)).Append('\n')
                .Append("  pub_port: ").Append(Bus.PubPort).Append('\n')
                .Append("  pull_port: ").Append(Bus.PullPort).Append('\n');

            sb.Append("physics:\n")
                .Append("  target_hz: ").Append(Physics.TargetHz).Append('\n')
                .Append("  max_skip_ticks: ").Append(Physics.MaxSkipTicks).Append('\n')
                .Append("  snapshot_interval_s: ").Append(YamlLite.FormatNumber(Physics.SnapshotIntervalS)).Append('\n')
                .Append("  divergence_speed_m_s: ").Append(YamlLite.FormatNumber(Physics.DivergenceSpeedMs)).Append('\n');

            sb.Append("assessment:\n")
                .Append("  database_path: ").Append(YamlLite.Quote(Assessment.DatabasePath)).Append('\n')
                .Append("  backup_dir: ").Append(YamlLite.Quote(Assessment.BackupDir)).Append('\n')
                .Append("  contrast_ml_per_injection: ")
                .Append(YamlLite.FormatNumber(Assessment.ContrastMlPerInjection)).Append('\n');

            sb.Append("haptics:\n")
                .Append("  enabled: ").Append(Haptics.Enabled ? "true" : "false").Append('\n')
                .Append("  max_force_n: ").Append(YamlLite.FormatNumber(Haptics.MaxForceN)).Append('\n')
                .Append("  update_hz: ").Append(Haptics.UpdateHz).Append('\n');

            sb.Append("mouse:\n")
                .Append("  wheel_step_mm: ").Append(YamlLite.FormatNumber(Mouse.WheelStepMm)).Append('\n')
                .Append("  drag_advance_mm_per_px: ").Append(YamlLite.FormatNumber(Mouse.DragAdvanceMmPerPx)).Append('\n')
                .Append("  drag_rotate_deg_per_px: ").Append(YamlLite.FormatNumber(Mouse.DragRotateDegPerPx)).Append('\n');

            sb.Append("deadzone:\n")
                .Append("  dz_mm: ").Append(YamlLite.FormatNumber(Deadzone.DzMm)).Append('\n')
                .Append("  dtheta_deg: ").Append(YamlLite.FormatNumber(Deadzone.DthetaDeg)).Append('\n');

            sb.Append("dsa:\n")
                .Append("  mu_lumen: ").Append(YamlLite.FormatNumber(Dsa.MuLumen)).Append('\n')
                .Append("  mu_metal: ").Append(YamlLite.FormatNumber(Dsa.MuMetal)).Append('\n')
                .Append("  background_brightness: ").Append(YamlLite.FormatNumber(Dsa.BackgroundBrightness)).Append('\n')
                .Append("  contrast_decay_s: ").Append(YamlLite.FormatNumber(Dsa.ContrastDecayS)).Append('\n');

            sb.Append("bindings:\n");
            var keys = new List<string>();
            foreach (var pair in Bindings.SelectInstrument)
            {
                // 空键 / 空目标无法表达为合法 YAML 键值，写出前丢弃（解析侧也不会产生它们）。
                if (!string.IsNullOrEmpty(pair.Key) && !string.IsNullOrEmpty(pair.Value))
                {
                    keys.Add(pair.Key);
                }
            }

            keys.Sort(StringComparer.Ordinal);
            if (keys.Count == 0)
            {
                sb.Append("  select_instrument: {}\n");
            }
            else
            {
                sb.Append("  select_instrument:\n");
                foreach (var key in keys)
                {
                    sb.Append("    ").Append(YamlLite.Quote(key)).Append(": ")
                        .Append(YamlLite.Quote(Bindings.SelectInstrument[key])).Append('\n');
                }
            }

            sb.Append("  toggle_fluoroscopy: ").Append(YamlLite.Quote(Bindings.ToggleFluoroscopy)).Append('\n')
                .Append("  inject_contrast: ").Append(YamlLite.Quote(Bindings.InjectContrast)).Append('\n')
                .Append("  deployment_trigger: ").Append(YamlLite.Quote(Bindings.DeploymentTrigger)).Append('\n')
                .Append("  session_start_stop: ").Append(YamlLite.Quote(Bindings.SessionStartStop)).Append('\n')
                .Append("  help_overlay: ").Append(YamlLite.Quote(Bindings.HelpOverlay)).Append('\n')
                .Append("  fit_view: ").Append(YamlLite.Quote(Bindings.FitView)).Append('\n')
                .Append("  follow_tip: ").Append(YamlLite.Quote(Bindings.FollowTip)).Append('\n');

            sb.Append("logging:\n")
                .Append("  dir: ").Append(YamlLite.Quote(Logging.Dir)).Append('\n')
                .Append("  sim_prefix: ").Append(YamlLite.Quote(Logging.SimPrefix)).Append('\n')
                .Append("  client_prefix: ").Append(YamlLite.Quote(Logging.ClientPrefix)).Append('\n');

            return sb.ToString();
        }

        /// <summary>
        /// 结构相等：以规范化 YAML 文本为唯一判据。<see cref="ToYaml"/> 的输出是确定性的
        /// （固定字段顺序、绑定键有序、不变文化的往返安全数字格式），因此文本相等即逐字段等价，
        /// 供「解析-序列化往返等价」的属性测试直接使用（Property 7）。
        /// </summary>
        public bool StructurallyEquals(SimulatorConfig? other) =>
            other != null && string.Equals(ToYaml(), other.ToYaml(), StringComparison.Ordinal);

        public override bool Equals(object? obj) => StructurallyEquals(obj as SimulatorConfig);

        public override int GetHashCode() => ToYaml().GetHashCode();

        public override string ToString() =>
            $"SimulatorConfig(runtime_mode={RuntimeMode ?? "<missing>"}, input_source={InputSource ?? "<missing>"}, " +
            $"bus={Bus.Host}:{Bus.PubPort}/{Bus.PullPort}, db={Assessment.DatabasePath}, haptics={Haptics.Enabled})";

        private static string NonEmpty(string? value, string fallback) =>
            string.IsNullOrWhiteSpace(value) ? fallback : value!;

        private static int Port(long? value, int fallback) =>
            value.HasValue && value.Value >= 1 && value.Value <= 65535 ? (int)value.Value : fallback;

        private static int PositiveInt(long? value, int fallback) =>
            value.HasValue && value.Value > 0 && value.Value <= int.MaxValue ? (int)value.Value : fallback;

        private static int NonNegativeInt(long? value, int fallback) =>
            value.HasValue && value.Value >= 0 && value.Value <= int.MaxValue ? (int)value.Value : fallback;

        private static double Positive(double? value, double fallback) =>
            value.HasValue && value.Value > 0.0 ? value.Value : fallback;

        private static double NonNegative(double? value, double fallback) =>
            value.HasValue && value.Value >= 0.0 ? value.Value : fallback;
    }
}
