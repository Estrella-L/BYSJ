namespace CerebroVR.Core.Config
{
    /// <summary>
    /// VR 运行时与头显在位探测（Req 7.6、7.7）。真实实现由 Unity 侧包装
    /// <c>XRGeneralSettings</c> / <c>XRDisplaySubsystem</c>；测试以 FakeXrRuntime 替身注入，
    /// 使无头显的 CI 环境也能覆盖 vr 分支（Req 17.5）。
    /// </summary>
    public interface IXrRuntime
    {
        /// <summary>是否检测到可用的 VR 运行时与已连接头显。探测本身不得抛异常。</summary>
        bool IsAvailable();
    }

    /// <summary>
    /// 力反馈手柄在位探测（Req 9.3、9.4）。真实实现查询 OpenHaptics 设备句柄；
    /// 测试以 FakeHapticDevice 替身控制在位与缺位。
    /// </summary>
    public interface IHapticDevice
    {
        /// <summary>是否检测到已识别的力反馈手柄。探测本身不得抛异常。</summary>
        bool IsAvailable();
    }

    /// <summary>「设备一律缺位」的空实现：Baseline_Hardware 与 CI 环境的默认探测器（Req 18.3、17.5）。</summary>
    public sealed class NoDevices : IXrRuntime, IHapticDevice
    {
        public static readonly NoDevices Instance = new NoDevices();

        public bool IsAvailable() => false;
    }
}
