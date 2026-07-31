using System.Collections.Generic;
using CerebroVR.Core.Bus;

namespace CerebroVR.Core.Input
{
    /// <summary>
    /// 一帧鼠标原始输入。Unity 层（DesktopShell）负责填写，本层不引用 UnityEngine，
    /// 因而适配器逻辑可在 <c>dotnet test</c> 下直接驱动（Req 17.5）。
    /// </summary>
    public struct MouseInputFrame
    {
        /// <summary>滚轮档数，正为前滚（推进），负为后滚（回撤）（Req 21.5、21.6）。</summary>
        public float WheelDelta;

        /// <summary>本帧鼠标水平位移，像素，右为正（Req 21.8）。</summary>
        public float DeltaXPx;

        /// <summary>本帧鼠标垂直位移，像素，上为正即推进方向（Req 21.7）。</summary>
        public float DeltaYPx;

        /// <summary>左键按住：相机轨道旋转 / 平移（Req 21.11、21.12），不产生 InsertionEvent。</summary>
        public bool LeftButtonDown;

        /// <summary>中键按住：垂直拖拽连续推进/回撤（Req 21.7）。</summary>
        public bool MiddleButtonDown;

        /// <summary>右键按住：水平拖拽绕长轴旋转（Req 21.8）。</summary>
        public bool RightButtonDown;

        /// <summary>Shift 修饰：与左键拖拽合成视图平面平移（Req 21.12）。</summary>
        public bool ShiftDown;

        /// <summary>Ctrl 修饰：与滚轮合成相机缩放，且不触发推进/回撤（Req 21.13）。</summary>
        public bool CtrlDown;

        /// <summary>客户端单调时钟秒，写入事件 <c>timestamp</c>。</summary>
        public double Timestamp;
    }

    /// <summary>
    /// Desktop 默认输入源（Req 21.1）。把滚轮档、中键垂直拖拽、右键水平拖拽规范化为
    /// <see cref="InsertionEvent"/>；左键拖拽、Shift+左键、Ctrl+滚轮一律走相机命令，
    /// 不产生任何 InsertionEvent（Req 21.11–21.13）。键位到动作的解析不在本类，
    /// 由 KeyBindingTable 解析后通过 <see cref="PushCommand"/> 注入命令流（Req 21.22）。
    /// </summary>
    public sealed class MouseInputAdapter : IInputSource
    {
        private readonly Queue<MouseInputFrame> _frames = new Queue<MouseInputFrame>();
        private readonly Queue<CommandEvent> _commands = new Queue<CommandEvent>();
        private readonly Dictionary<string, InsertionAccumulator> _accumulators =
            new Dictionary<string, InsertionAccumulator>();

        private InputConfig _config = new InputConfig().Sanitized();

        public MouseInputAdapter(InputConfig? config = null)
        {
            Initialize(config ?? new InputConfig());
        }

        /// <summary><c>keyboard_mouse</c>（Req 16.2、16.3）。</summary>
        public string SourceId => MessageEnums.SourceIds[0];

        /// <summary>当前活动 Instrument 的 <c>instrument_id</c>（默认 Guidewire，Req 21.2）。</summary>
        public string ActiveDeviceId { get; private set; } = InputConfig.DefaultGuidewireId;

        /// <summary>鼠标键盘恒可用，无需任何额外硬件（Req 21.1）。</summary>
        public bool IsAvailable() => true;

        public void Initialize(InputConfig config)
        {
            _config = (config ?? new InputConfig()).Sanitized();
            _accumulators.Clear();
            _frames.Clear();
            _commands.Clear();
            ActiveDeviceId = _config.GuidewireInstrumentId;
        }

        /// <summary>切换活动 Instrument（数字键 1/2 的解析结果由 KeyBindingTable 提供，Req 21.2、21.4）。</summary>
        public void SetActiveInstrument(string deviceId)
        {
            if (!string.IsNullOrEmpty(deviceId))
            {
                ActiveDeviceId = deviceId;
            }
        }

        /// <summary>压入一帧原始鼠标输入，待下次 <see cref="Poll"/> 归一化。</summary>
        public void PushFrame(MouseInputFrame frame) => _frames.Enqueue(frame);

        /// <summary>注入一条已解析的命令（Deployment / 透视 / 造影 / Session / 视野，Req 21.16–21.18）。</summary>
        public void PushCommand(CommandEvent command)
        {
            if (command != null)
            {
                _commands.Enqueue(command);
            }
        }

        /// <summary>取某器械的累计插入长度，mm（恒非负）。</summary>
        public float InsertionMmOf(string deviceId) => AccumulatorFor(deviceId).InsertionMm;

        public IEnumerable<InsertionEvent> Poll(float deltaTime)
        {
            var events = new List<InsertionEvent>();
            while (_frames.Count > 0)
            {
                var frame = _frames.Dequeue();
                var evt = Normalize(frame);
                if (evt != null)
                {
                    events.Add(evt);
                }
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

        private InsertionEvent? Normalize(MouseInputFrame frame)
        {
            var dz = 0f;
            var dtheta = 0f;

            // Ctrl+滚轮 → 相机缩放；该操作不触发推进或回撤（Req 21.13）。
            if (frame.CtrlDown)
            {
                if (frame.WheelDelta != 0f)
                {
                    Emit(InputActions.CameraZoom, frame.Timestamp,
                        new Dictionary<string, object?> { ["delta"] = frame.WheelDelta });
                }
            }
            else if (frame.WheelDelta != 0f)
            {
                dz += frame.WheelDelta * _config.WheelStepMm;              // Req 21.5、21.6
            }

            if (frame.LeftButtonDown)
            {
                // 左键拖拽 → 轨道旋转；Shift+左键拖拽 → 视图平面平移（Req 21.11、21.12）。
                // 该手势下的拖拽像素全部归相机，不参与 dz / dtheta。
                if (frame.DeltaXPx != 0f || frame.DeltaYPx != 0f)
                {
                    Emit(frame.ShiftDown ? InputActions.CameraPan : InputActions.CameraOrbit, frame.Timestamp,
                        new Dictionary<string, object?> { ["dx"] = frame.DeltaXPx, ["dy"] = frame.DeltaYPx });
                }
            }
            else
            {
                if (frame.MiddleButtonDown)
                {
                    dz += frame.DeltaYPx * _config.DragAdvanceMmPerPx;      // Req 21.7
                }

                if (frame.RightButtonDown)
                {
                    dtheta += frame.DeltaXPx * _config.DragRotateDegPerPx;  // Req 21.8
                }
            }

            return AccumulatorFor(ActiveDeviceId).Accumulate(dz, dtheta, frame.Timestamp);
        }

        private void Emit(string action, double timestamp, Dictionary<string, object?> parameters) =>
            _commands.Enqueue(new CommandEvent(action, SourceId, timestamp, parameters));

        private InsertionAccumulator AccumulatorFor(string deviceId)
        {
            var id = string.IsNullOrEmpty(deviceId) ? _config.GuidewireInstrumentId : deviceId;
            if (!_accumulators.TryGetValue(id, out var accumulator))
            {
                accumulator = new InsertionAccumulator(id, SourceId, _config.LengthOf(id), _config);
                _accumulators[id] = accumulator;
            }

            return accumulator;
        }
    }
}
