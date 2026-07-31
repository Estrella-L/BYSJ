using System.Collections.Generic;
using CerebroVR.Core.Bus;

namespace CerebroVR.Core.Input
{
    /// <summary>
    /// 内存回放输入源（Req 17.4）：把一段预录制的 <see cref="InsertionEvent"/> 序列直接注入，绕过硬件，
    /// 使 CI 环境可在无 VR 头显与无力反馈手柄的条件下跑通端到端脚本（Req 17.5）。
    /// 事件按注入顺序原样透传（已在录制时归一化），仅补齐空的 <c>source_id</c> 与非法时间戳顺序。
    /// </summary>
    public sealed class ReplayInputSource : IInputSource
    {
        private readonly List<InsertionEvent> _events = new List<InsertionEvent>();
        private readonly Queue<CommandEvent> _commands = new Queue<CommandEvent>();

        private int _cursor;
        private double _clock;
        private double _lastTimestamp;

        public ReplayInputSource(IEnumerable<InsertionEvent>? events = null,
            IEnumerable<CommandEvent>? commands = null)
        {
            Enqueue(events);
            if (commands != null)
            {
                foreach (var command in commands)
                {
                    if (command != null)
                    {
                        _commands.Enqueue(command);
                    }
                }
            }
        }

        /// <summary><c>replay</c>（Req 16.2 的取值域之一）。</summary>
        public string SourceId => MessageEnums.SourceIds[3];

        /// <summary>
        /// false（默认）：每次 <see cref="Poll"/> 排空全部剩余事件；
        /// true：按事件 <c>timestamp</c> 与累计 <paramref name="deltaTime"/> 节流，模拟原始节奏。
        /// </summary>
        public bool PaceByTimestamp { get; set; }

        /// <summary>尚未回放的事件数。</summary>
        public int Remaining => _events.Count - _cursor;

        /// <summary>是否已回放完毕。</summary>
        public bool IsFinished => Remaining == 0;

        /// <summary>不依赖任何硬件，恒可用。</summary>
        public bool IsAvailable() => true;

        /// <summary>回放不消费步长与死区配置（事件已归一化），仅重置回放游标。</summary>
        public void Initialize(InputConfig config)
        {
            _cursor = 0;
            _clock = 0.0;
            _lastTimestamp = 0.0;
        }

        /// <summary>追加一段待回放事件。</summary>
        public void Enqueue(IEnumerable<InsertionEvent>? events)
        {
            if (events == null)
            {
                return;
            }

            foreach (var evt in events)
            {
                if (evt != null)
                {
                    _events.Add(evt);
                }
            }
        }

        /// <summary>追加一条待回放命令。</summary>
        public void EnqueueCommand(CommandEvent command)
        {
            if (command != null)
            {
                _commands.Enqueue(command);
            }
        }

        public IEnumerable<InsertionEvent> Poll(float deltaTime)
        {
            if (!float.IsNaN(deltaTime) && !float.IsInfinity(deltaTime) && deltaTime > 0f)
            {
                _clock += deltaTime;
            }

            var batch = new List<InsertionEvent>();
            while (_cursor < _events.Count)
            {
                var evt = _events[_cursor];
                if (PaceByTimestamp && evt.Timestamp > _clock)
                {
                    break;
                }

                _cursor++;
                batch.Add(Normalize(evt));
            }

            return batch;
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

        /// <summary>回到序列起点，可重复回放同一段录制。</summary>
        public void Rewind()
        {
            _cursor = 0;
            _clock = 0.0;
            _lastTimestamp = 0.0;
        }

        /// <summary>补齐空/非法 <c>source_id</c> 与非单调时间戳，保证下游校验通过。</summary>
        private InsertionEvent Normalize(InsertionEvent evt)
        {
            var timestamp = evt.Timestamp > _lastTimestamp ? evt.Timestamp : _lastTimestamp;
            _lastTimestamp = timestamp;

            return new InsertionEvent
            {
                DeviceId = string.IsNullOrEmpty(evt.DeviceId) ? InputConfig.DefaultGuidewireId : evt.DeviceId,
                SourceId = MessageEnums.Contains(MessageEnums.SourceIds, evt.SourceId) ? evt.SourceId : SourceId,
                Dz = double.IsNaN(evt.Dz) || double.IsInfinity(evt.Dz) ? 0.0 : evt.Dz,
                Dtheta = double.IsNaN(evt.Dtheta) || double.IsInfinity(evt.Dtheta) ? 0.0 : evt.Dtheta,
                Timestamp = timestamp
            };
        }
    }
}
