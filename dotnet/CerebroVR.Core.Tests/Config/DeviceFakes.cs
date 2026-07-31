using CerebroVR.Core.Config;

namespace CerebroVR.Core.Tests.Config
{
    /// <summary>
    /// VR 运行时替身：以构造参数控制头显在位与缺位，使无 VR 硬件的 CI 环境也能覆盖 vr 分支
    /// （Req 17.5）。
    /// </summary>
    public sealed class FakeXrRuntime : IXrRuntime
    {
        public FakeXrRuntime(bool available) => Available = available;

        public static FakeXrRuntime Present => new FakeXrRuntime(true);

        public static FakeXrRuntime Missing => new FakeXrRuntime(false);

        public bool Available { get; set; }

        /// <summary>探测次数，用于确认解析器确实做了硬件探测。</summary>
        public int ProbeCount { get; private set; }

        public bool IsAvailable()
        {
            ProbeCount++;
            return Available;
        }
    }

    /// <summary>力反馈手柄替身：控制设备在位与缺位（Req 9.3、9.4）。</summary>
    public sealed class FakeHapticDevice : IHapticDevice
    {
        public FakeHapticDevice(bool available) => Available = available;

        public static FakeHapticDevice Present => new FakeHapticDevice(true);

        public static FakeHapticDevice Missing => new FakeHapticDevice(false);

        public bool Available { get; set; }

        public int ProbeCount { get; private set; }

        public bool IsAvailable()
        {
            ProbeCount++;
            return Available;
        }
    }

    /// <summary>探测实现抛异常的替身：解析必须仍然成功（全函数）。</summary>
    public sealed class ThrowingXrRuntime : IXrRuntime
    {
        public bool IsAvailable() => throw new System.InvalidOperationException("XR 子系统初始化失败");
    }

    /// <summary>力反馈探测抛异常的替身：按「设备缺位」处理，解析仍须成功（Property 7 的全函数性质）。</summary>
    public sealed class ThrowingHapticDevice : IHapticDevice
    {
        public bool IsAvailable() => throw new System.InvalidOperationException("OpenHaptics 设备查询失败");
    }
}
