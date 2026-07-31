using System.Collections.Generic;
using CerebroVR.Core.Bus;

namespace CerebroVR.Core.Input
{
    /// <summary>
    /// 一帧 VR 手柄原始输入。扳机为 [0,1] 绝对轴值（适配器内部取帧间差得到「连续位移量」），
    /// 自转角为绕手柄长轴的绝对角（度）；摇杆为 [-1,1]。Unity 层（VrShell / XR Interaction Toolkit）填写。
    /// </summary>
    public struct VrControllerFrame
    {
        /// <summary>右手柄扳机轴值 [0,1] → Guidewire 的 dz（Req 8.1）。</summary>
        public float RightTrigger;

        /// <summary>左手柄扳机轴值 [0,1] → Catheter 的 dz（Req 8.3）。</summary>
        public float LeftTrigger;

        /// <summary>右手柄绕自身轴的绝对旋转角，度 → Guidewire 的 dtheta（Req 8.2）。</summary>
        public float RightRollDeg;

        /// <summary>左摇杆 → 视点平移（Req 8.7）。</summary>
        public float LeftStickX;

        public float LeftStickY;

        /// <summary>右摇杆 → 视点旋转（Req 8.7）。</summary>
        public float RightStickX;

        public float RightStickY;

        /// <summary>距上一采样帧的时长，秒（摇杆速率积分用）。</summary>
        public float DeltaTime;

        /// <summary>客户端单调时钟秒。</summary>
        public double Timestamp;
    }

    /// <summary>
    /// VR 手柄输入源（仅 <c>effective_mode == vr</c> 时可选用，Req 8）。右手柄扳机/自转 → Guidewire 的
    /// dz/dtheta，左手柄扳机 → Catheter 的 dz，摇杆 → 视点平移与旋转；两路器械各自持有独立的
    /// <see cref="InsertionAccumulator"/>，因而原点截断与死区规则与 Desktop 完全一致（Req 8.4、8.5）。
    /// </summary>
    public sealed class VrControllerAdapter : IInputSource
    {
        private readonly Queue<VrControllerFrame> _frames = new Queue<VrControllerFrame>();
        private readonly Queue<CommandEvent> _commands = new Queue<CommandEvent>();

        private InputConfig _config = new InputConfig().Sanitized();
        private InsertionAccumulator _guidewire = null!;
        private InsertionAccumulator _catheter = null!;

        private bool _hasRightBaseline;
        private bool _hasLeftBaseline;
        private float _prevRightTrigger;
        private float _prevRightRollDeg;
        private float _prevLeftTrigger;

        public VrControllerAdapter(InputConfig? config = null)
        {
            Initialize(config ?? new InputConfig());
        }

        /// <summary><c>vr_controller</c>（Req 16.2）。</summary>
        public string SourceId => MessageEnums.SourceIds[1];

        /// <summary>右手柄在位（Req 16.4 的可选适配器判定依据）。</summary>
        public bool RightControllerConnected { get; private set; }

        /// <summary>左手柄在位。</summary>
        public bool LeftControllerConnected { get; private set; }

        /// <summary>Guidewire 的 <c>instrument_id</c>（右手柄路由目标）。</summary>
        public string GuidewireDeviceId => _guidewire.DeviceId;

        /// <summary>Catheter 的 <c>instrument_id</c>（左手柄路由目标）。</summary>
        public string CatheterDeviceId => _catheter.DeviceId;

        /// <summary>任一手柄在位即视为可用；均不在位时由 ModeResolver 回退到 keyboard_mouse（Req 9.3、16.4）。</summary>
        public bool IsAvailable() => RightControllerConnected || LeftControllerConnected;

        public void Initialize(InputConfig config)
        {
            _config = (config ?? new InputConfig()).Sanitized();
            var gwId = _config.GuidewireInstrumentId;
            var cathId = _config.CatheterInstrumentId;
            _guidewire = new InsertionAccumulator(gwId, SourceId, _config.LengthOf(gwId), _config);
            _catheter = new InsertionAccumulator(cathId, SourceId, _config.LengthOf(cathId), _config);
            _frames.Clear();
            _commands.Clear();
            _hasRightBaseline = false;
            _hasLeftBaseline = false;
        }

        /// <summary>更新手柄在位状态；掉线的一侧丢弃其扳机基准，重新在位后不产生跳变增量。</summary>
        public void SetControllersConnected(bool left, bool right)
        {
            LeftControllerConnected = left;
            RightControllerConnected = right;
            if (!left)
            {
                _hasLeftBaseline = false;
            }

            if (!right)
            {
                _hasRightBaseline = false;
            }
        }

        /// <summary>压入一帧手柄输入，待下次 <see cref="Poll"/> 归一化。</summary>
        public void PushFrame(VrControllerFrame frame) => _frames.Enqueue(frame);

        /// <summary>Guidewire 的累计插入长度，mm。</summary>
        public float GuidewireInsertionMm => _guidewire.InsertionMm;

        /// <summary>Catheter 的累计插入长度，mm。</summary>
        public float CatheterInsertionMm => _catheter.InsertionMm;

        public IEnumerable<InsertionEvent> Poll(float deltaTime)
        {
            var events = new List<InsertionEvent>();
            while (_frames.Count > 0)
            {
                var frame = _frames.Dequeue();

                if (RightControllerConnected)
                {
                    var trigger = Clamp(frame.RightTrigger, 0f, 1f);
                    var roll = Finite(frame.RightRollDeg);
                    if (_hasRightBaseline)
                    {
                        var dz = (trigger - _prevRightTrigger) * _config.TriggerTravelMm;      // Req 8.1
                        var dtheta = WrapDeg(roll - _prevRightRollDeg)
                                     * _config.ControllerRotationScale;                        // Req 8.2
                        var evt = _guidewire.Accumulate(dz, dtheta, frame.Timestamp);
                        if (evt != null)
                        {
                            events.Add(evt);
                        }
                    }

                    _prevRightTrigger = trigger;
                    _prevRightRollDeg = roll;
                    _hasRightBaseline = true;
                }

                if (LeftControllerConnected)
                {
                    var trigger = Clamp(frame.LeftTrigger, 0f, 1f);
                    if (_hasLeftBaseline)
                    {
                        var dz = (trigger - _prevLeftTrigger) * _config.TriggerTravelMm;        // Req 8.3
                        var evt = _catheter.Accumulate(dz, 0f, frame.Timestamp);
                        if (evt != null)
                        {
                            events.Add(evt);
                        }
                    }

                    _prevLeftTrigger = trigger;
                    _hasLeftBaseline = true;
                }

                QueueViewCommands(frame);
            }

            return events;
        }

        public IEnumerable<CommandEvent> PollCommands()
        {
            var commands = new List<CommandEvent>(_commands.Count);
            while (_commands.Count > 0)
            {
                commands.Add(_commands.Dequeue());
            }

            return commands;
        }

        /// <summary>摇杆 → 视点平移/旋转命令，绝不产生 InsertionEvent（Req 8.7）。</summary>
        private void QueueViewCommands(VrControllerFrame frame)
        {
            var dt = Finite(frame.DeltaTime);
            if (dt <= 0f)
            {
                return;
            }

            var panX = Clamp(frame.LeftStickX, -1f, 1f);
            var panY = Clamp(frame.LeftStickY, -1f, 1f);
            if (panX != 0f || panY != 0f)
            {
                _commands.Enqueue(new CommandEvent(InputActions.CameraPan, SourceId, frame.Timestamp,
                    new Dictionary<string, object?>
                    {
                        ["dx"] = panX * _config.StickPanMmPerSecond * dt,
                        ["dy"] = panY * _config.StickPanMmPerSecond * dt
                    }));
            }

            var yaw = Clamp(frame.RightStickX, -1f, 1f);
            var pitch = Clamp(frame.RightStickY, -1f, 1f);
            if (yaw != 0f || pitch != 0f)
            {
                _commands.Enqueue(new CommandEvent(InputActions.CameraOrbit, SourceId, frame.Timestamp,
                    new Dictionary<string, object?>
                    {
                        ["dx"] = yaw * _config.StickRotateDegPerSecond * dt,
                        ["dy"] = pitch * _config.StickRotateDegPerSecond * dt
                    }));
            }
        }

        private static float Finite(float value) =>
            float.IsNaN(value) || float.IsInfinity(value) ? 0f : value;

        private static float Clamp(float value, float min, float max)
        {
            var v = Finite(value);
            return v < min ? min : v > max ? max : v;
        }

        /// <summary>把角差折算到 (-180, 180]，避免自转跨越 ±180° 时出现整圈跳变。</summary>
        private static float WrapDeg(float delta)
        {
            var d = Finite(delta) % 360f;
            if (d > 180f)
            {
                d -= 360f;
            }
            else if (d <= -180f)
            {
                d += 360f;
            }

            return d;
        }
    }
}
