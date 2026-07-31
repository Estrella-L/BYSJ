// Feature: cerebro-vr-simulator, Property 5: 输入归一化与原点截断不变量 —— 对于任意输入序列（鼠标滚轮档数、
// 中键/右键拖拽像素、VR 左右手柄扳机与自转、相机修饰操作的任意穿插），归一化结果满足：生成的每个 InsertionEvent
// 字段齐全且 timestamp 单调不减；累计插入长度恒等于 clamp(Σdz, 0, 器械长度) 因而恒非负，达到原点后不再产生回撤
// 事件；Σdz 与 Σdtheta 等于各输入量乘以其配置系数之和，因而前滚 n 档后再后滚 n 档回到原插入长度；增量同时低于
// dz 与 dtheta 死区时不产生事件；左右手柄输入分别路由到 Catheter 与 Guidewire 的 instrument_id；相机修饰操作
// （左键拖拽、Shift+左键、Ctrl+滚轮）产生的 InsertionEvent 数为零。
//
// Validates: Requirements 8.1, 8.2, 8.3, 8.4, 8.5, 16.1, 21.5, 21.6, 21.7, 21.8, 21.9, 21.10, 21.11, 21.12, 21.13

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using CerebroVR.Core.Bus;
using CerebroVR.Core.Input;
using CsCheck;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Input
{
    [TestFixture]
    public sealed class Property05InputNormalizationTests
    {
        private const int Iterations = 100;
        private const float Tolerance = 1e-3f;

        /// <summary>一步随机输入的手势种类：鼠标推进/回撤/旋转、双死区以下的微动、三种相机修饰、四种手柄动作。</summary>
        private enum Gesture
        {
            WheelForward,
            WheelBack,
            MiddleDrag,
            RightDrag,
            TinyBelowDeadzones,
            LeftDragOrbit,
            ShiftLeftDragPan,
            CtrlWheelZoom,
            VrRightTrigger,
            VrLeftTrigger,
            VrRightRoll,
            VrSticks
        }

        private static readonly float[] WheelSteps = { 0.5f, 1.0f, 2.0f };
        private static readonly float[] DragAdvances = { 0.2f, 0.5f };
        private static readonly float[] DragRotates = { 0.5f, 1.0f };
        private static readonly float[] DzDeadzones = { 0.05f, 0.1f, 0.25f };
        private static readonly float[] DthetaDeadzones = { 0.5f, 1.0f, 2.0f };

        // ================= 生成器 =================

        /// <summary>一组配置系数与器械长度；死区、步长、每像素系数、逐器械长度都随机取值（Req 8.5、21.5–21.8、21.9）。</summary>
        private readonly struct Knobs
        {
            public Knobs(int wheelIdx, int advIdx, int rotIdx, int deadIdx, int lengthGw, int lengthCath, int travel)
            {
                WheelStepMm = WheelSteps[wheelIdx];
                DragAdvanceMmPerPx = DragAdvances[advIdx];
                DragRotateDegPerPx = DragRotates[rotIdx];
                DzDeadzoneMm = DzDeadzones[deadIdx];
                DthetaDeadzoneDeg = DthetaDeadzones[deadIdx];
                LengthGwMm = lengthGw;
                LengthCathMm = lengthCath;
                TriggerTravelMm = travel;
            }

            public float WheelStepMm { get; }

            public float DragAdvanceMmPerPx { get; }

            public float DragRotateDegPerPx { get; }

            public float DzDeadzoneMm { get; }

            public float DthetaDeadzoneDeg { get; }

            public float LengthGwMm { get; }

            public float LengthCathMm { get; }

            public float TriggerTravelMm { get; }

            /// <summary>构造被测适配器所用的配置；适配器内部会再走一次 Sanitized()。</summary>
            public InputConfig ToConfig() =>
                new InputConfig
                {
                    WheelStepMm = WheelStepMm,
                    DragAdvanceMmPerPx = DragAdvanceMmPerPx,
                    DragRotateDegPerPx = DragRotateDegPerPx,
                    DzDeadzoneMm = DzDeadzoneMm,
                    DthetaDeadzoneDeg = DthetaDeadzoneDeg,
                    TriggerTravelMm = TriggerTravelMm,
                    ControllerRotationScale = 1.0f,
                    DefaultInstrumentLengthMm = 1500f
                }
                    .WithInstrumentLength(InputConfig.DefaultGuidewireId, LengthGwMm)
                    .WithInstrumentLength(InputConfig.DefaultCatheterId, LengthCathMm);

            public override string ToString() => string.Format(CultureInfo.InvariantCulture,
                "wheel={0} adv={1} rot={2} dzDead={3} dthDead={4} lenGw={5} lenCath={6} travel={7}",
                WheelStepMm, DragAdvanceMmPerPx, DragRotateDegPerPx, DzDeadzoneMm, DthetaDeadzoneDeg,
                LengthGwMm, LengthCathMm, TriggerTravelMm);
        }

        /// <summary>一步随机输入。</summary>
        private readonly struct Step
        {
            public Step(Gesture kind, int notches, int pixels, bool negative, float trigger, float rollDeg,
                double timestamp)
            {
                Kind = kind;
                Notches = notches;
                Pixels = pixels;
                Negative = negative;
                Trigger = trigger;
                RollDeg = rollDeg;
                Timestamp = timestamp;
            }

            public Gesture Kind { get; }

            /// <summary>滚轮档数，1..5。</summary>
            public int Notches { get; }

            /// <summary>拖拽像素数量级，1..60。</summary>
            public int Pixels { get; }

            public bool Negative { get; }

            /// <summary>扳机绝对轴值 [0,1]。</summary>
            public float Trigger { get; }

            /// <summary>手柄自转绝对角，含跨 ±180° 的取值。</summary>
            public float RollDeg { get; }

            /// <summary>客户端时钟秒，故意不排序以检验时间戳单调化。</summary>
            public double Timestamp { get; }

            /// <summary>双死区以下微动所用的比例因子（恒 &lt; 1，因而缩放后必定低于死区）。</summary>
            public float TinyFraction => Notches / 6.0f;

            public float Sign => Negative ? -1f : 1f;

            public override string ToString() => string.Format(CultureInfo.InvariantCulture,
                "{0}(n={1},px={2},neg={3},trig={4},roll={5},t={6:F2})",
                Kind, Notches, Pixels, Negative, Trigger, RollDeg, Timestamp);
        }

        private static readonly Gen<Knobs> KnobsGen = Gen.Select(
            Gen.Int[0, WheelSteps.Length - 1],
            Gen.Int[0, DragAdvances.Length - 1],
            Gen.Int[0, DragRotates.Length - 1],
            Gen.Int[0, DzDeadzones.Length - 1],
            Gen.Int[2, 200],
            Gen.Int[2, 200],
            Gen.Int[1, 100],
            (wheel, adv, rot, dead, lenGw, lenCath, travel) =>
                new Knobs(wheel, adv, rot, dead, lenGw, lenCath, travel));

        private static readonly Gen<Step> StepGen = Gen.Select(
            Gen.Int[0, 11],
            Gen.Int[1, 5],
            Gen.Int[1, 60],
            Gen.Bool,
            Gen.Int[0, 20],
            Gen.Int[-400, 400],
            Gen.Int[0, 5000],
            (kind, notches, pixels, negative, trigger, roll, ts) => new Step(
                (Gesture)kind, notches, pixels, negative, trigger / 20.0f, roll, ts / 100.0));

        private static readonly Gen<(Knobs Knobs, Step[] Steps)> ScenarioGen =
            Gen.Select(KnobsGen, StepGen.Array[1, 40], (knobs, steps) => (knobs, steps));

        // ================= 属性测试 =================

        [Test]
        public void Property05_InputNormalization()
        {
            ScenarioGen.Sample(scenario => CheckScenario(scenario.Knobs, scenario.Steps),
                iter: Iterations, threads: 1);
        }

        private static void CheckScenario(Knobs knobs, Step[] steps)
        {
            var cfg = knobs.ToConfig().Sanitized();
            var gwId = cfg.GuidewireInstrumentId;
            var cathId = cfg.CatheterInstrumentId;
            var gwLength = cfg.LengthOf(gwId);
            var cathLength = cfg.LengthOf(cathId);

            var mouse = new MouseInputAdapter(knobs.ToConfig());
            var vr = new VrControllerAdapter(knobs.ToConfig());
            vr.SetControllersConnected(left: true, right: true);

            // 参考模型状态：完全由属性陈述推导（clamp(Σdz, 0, 长度) + 双死区门 + 时间戳单调）。
            var mouseInsertion = 0f;
            var gwInsertion = 0f;
            var cathInsertion = 0f;
            var mouseLastTs = 0.0;
            var gwLastTs = 0.0;
            var cathLastTs = 0.0;
            var expectedMouseDtheta = 0f;
            var expectedGwDtheta = 0f;

            var mouseEvents = new List<InsertionEvent>();
            var gwEvents = new List<InsertionEvent>();
            var cathEvents = new List<InsertionEvent>();
            var cameraGestureInsertionEvents = 0;

            // 手柄基准值（首帧只建立基准，不产生增量）。
            var prevRight = 0f;
            var prevLeft = 0f;
            var prevRoll = 0f;
            var vrBaselined = false;
            var vrFrames = new List<VrControllerFrame>();

            foreach (var step in steps)
            {
                var ctx = $"knobs=[{knobs}] step={step}";

                if (IsVr(step.Kind))
                {
                    var nextRight = step.Kind == Gesture.VrRightTrigger ? Clamp01(step.Trigger) : prevRight;
                    var nextLeft = step.Kind == Gesture.VrLeftTrigger ? Clamp01(step.Trigger) : prevLeft;
                    var nextRoll = step.Kind == Gesture.VrRightRoll ? step.RollDeg : prevRoll;
                    var stick = step.Kind == Gesture.VrSticks ? step.Sign : 0f;

                    var frame = new VrControllerFrame
                    {
                        RightTrigger = nextRight,
                        LeftTrigger = nextLeft,
                        RightRollDeg = nextRoll,
                        LeftStickX = stick,
                        RightStickX = stick,
                        DeltaTime = 0.016f,
                        Timestamp = step.Timestamp
                    };
                    vrFrames.Add(frame);
                    vr.PushFrame(frame);
                    var events = vr.Poll(0.016f).ToList();

                    var rightDz = vrBaselined ? (nextRight - prevRight) * cfg.TriggerTravelMm : 0f;
                    var rightDtheta = vrBaselined
                        ? WrapDeg(nextRoll - prevRoll) * cfg.ControllerRotationScale
                        : 0f;
                    var leftDz = vrBaselined ? (nextLeft - prevLeft) * cfg.TriggerTravelMm : 0f;

                    var gwExpected = Normalize(gwInsertion, gwLength, rightDz, rightDtheta, cfg);
                    var cathExpected = Normalize(cathInsertion, cathLength, leftDz, 0f, cfg);

                    var expected = new List<(string Device, float Dz, float Dtheta)>();
                    if (vrBaselined && gwExpected.Emits)
                    {
                        expected.Add((gwId, gwExpected.EffectiveDz, rightDtheta));
                    }

                    if (vrBaselined && cathExpected.Emits)
                    {
                        expected.Add((cathId, cathExpected.EffectiveDz, 0f));
                    }

                    Require(events.Count == expected.Count,
                        $"手柄事件数应为 {expected.Count}，实际 {events.Count}；{ctx}");

                    for (var i = 0; i < events.Count; i++)
                    {
                        var evt = events[i];
                        // 字段齐全（Req 16.1、21.10）。
                        Require(evt.Validate() == null, $"事件字段不完整：{evt.Validate()}；{ctx}");
                        Require(evt.SourceId == MessageEnums.SourceIds[1], $"source_id 应为 vr_controller；{ctx}");
                        // 左右手柄分别路由到 Catheter 与 Guidewire（Req 8.1、8.3）。
                        Require(evt.DeviceId == expected[i].Device,
                            $"路由错误：期望 {expected[i].Device}，实际 {evt.DeviceId}；{ctx}");
                        Require(Close(evt.Dz, expected[i].Dz), $"dz 应为 {expected[i].Dz}，实际 {evt.Dz}；{ctx}");
                        Require(Close(evt.Dtheta, expected[i].Dtheta),
                            $"dtheta 应为 {expected[i].Dtheta}，实际 {evt.Dtheta}；{ctx}");

                        if (evt.DeviceId == gwId)
                        {
                            Require(evt.Timestamp >= gwLastTs, $"Guidewire 时间戳回退；{ctx}");
                            gwLastTs = evt.Timestamp;
                            gwInsertion = gwExpected.Target;
                            expectedGwDtheta += rightDtheta;
                            gwEvents.Add(evt);
                        }
                        else
                        {
                            Require(evt.Timestamp >= cathLastTs, $"Catheter 时间戳回退；{ctx}");
                            cathLastTs = evt.Timestamp;
                            cathInsertion = cathExpected.Target;
                            cathEvents.Add(evt);
                        }
                    }

                    if (step.Kind == Gesture.VrSticks)
                    {
                        // 摇杆只产生视点命令（Req 8.7）。
                        Require(events.Count == 0, $"摇杆不应产生 InsertionEvent；{ctx}");
                        Require(vr.PollCommands().Any(), $"摇杆应产生视点命令；{ctx}");
                    }

                    Require(Close(vr.GuidewireInsertionMm, gwInsertion),
                        $"Guidewire 插入长度应为 {gwInsertion}，实际 {vr.GuidewireInsertionMm}；{ctx}");
                    Require(Close(vr.CatheterInsertionMm, cathInsertion),
                        $"Catheter 插入长度应为 {cathInsertion}，实际 {vr.CatheterInsertionMm}；{ctx}");
                    Require(vr.GuidewireInsertionMm >= 0f && vr.GuidewireInsertionMm <= gwLength,
                        $"Guidewire 插入长度越界：{vr.GuidewireInsertionMm}；{ctx}");
                    Require(vr.CatheterInsertionMm >= 0f && vr.CatheterInsertionMm <= cathLength,
                        $"Catheter 插入长度越界：{vr.CatheterInsertionMm}；{ctx}");

                    prevRight = nextRight;
                    prevLeft = nextLeft;
                    prevRoll = nextRoll;
                    vrBaselined = true;
                    continue;
                }

                // ---- 鼠标手势 ----
                var mouseFrame = new MouseInputFrame { Timestamp = step.Timestamp };
                var rawDz = 0f;
                var rawDtheta = 0f;
                var cameraGesture = false;
                string? expectedCommand = null;

                switch (step.Kind)
                {
                    case Gesture.WheelForward:
                        mouseFrame.WheelDelta = step.Notches;
                        rawDz = step.Notches * cfg.WheelStepMm;                      // Req 21.5
                        break;
                    case Gesture.WheelBack:
                        mouseFrame.WheelDelta = -step.Notches;
                        rawDz = -step.Notches * cfg.WheelStepMm;                     // Req 21.6
                        break;
                    case Gesture.MiddleDrag:
                        mouseFrame.MiddleButtonDown = true;
                        mouseFrame.DeltaYPx = step.Sign * step.Pixels;
                        rawDz = mouseFrame.DeltaYPx * cfg.DragAdvanceMmPerPx;        // Req 21.7
                        break;
                    case Gesture.RightDrag:
                        mouseFrame.RightButtonDown = true;
                        mouseFrame.DeltaXPx = step.Sign * step.Pixels;
                        rawDtheta = mouseFrame.DeltaXPx * cfg.DragRotateDegPerPx;    // Req 21.8
                        break;
                    case Gesture.TinyBelowDeadzones:
                        // 同时低于 dz 与 dtheta 死区的微动（Req 8.5）。
                        mouseFrame.MiddleButtonDown = true;
                        mouseFrame.RightButtonDown = true;
                        mouseFrame.DeltaYPx = step.Sign * step.TinyFraction * cfg.DzDeadzoneMm
                                              / cfg.DragAdvanceMmPerPx;
                        mouseFrame.DeltaXPx = step.Sign * step.TinyFraction * cfg.DthetaDeadzoneDeg
                                              / cfg.DragRotateDegPerPx;
                        rawDz = mouseFrame.DeltaYPx * cfg.DragAdvanceMmPerPx;
                        rawDtheta = mouseFrame.DeltaXPx * cfg.DragRotateDegPerPx;
                        break;
                    case Gesture.LeftDragOrbit:
                        mouseFrame.LeftButtonDown = true;
                        mouseFrame.DeltaXPx = step.Sign * step.Pixels;
                        mouseFrame.DeltaYPx = -step.Sign * step.Pixels;
                        cameraGesture = true;                                        // Req 21.11
                        expectedCommand = InputActions.CameraOrbit;
                        break;
                    case Gesture.ShiftLeftDragPan:
                        mouseFrame.LeftButtonDown = true;
                        mouseFrame.ShiftDown = true;
                        mouseFrame.DeltaXPx = step.Sign * step.Pixels;
                        cameraGesture = true;                                        // Req 21.12
                        expectedCommand = InputActions.CameraPan;
                        break;
                    case Gesture.CtrlWheelZoom:
                        mouseFrame.CtrlDown = true;
                        mouseFrame.WheelDelta = step.Sign * step.Notches;
                        cameraGesture = true;                                        // Req 21.13
                        expectedCommand = InputActions.CameraZoom;
                        break;
                }

                mouse.PushFrame(mouseFrame);
                var mouseBatch = mouse.Poll(0.016f).ToList();
                var mouseCommands = mouse.PollCommands().ToList();

                if (cameraGesture)
                {
                    // 相机修饰操作产生的 InsertionEvent 数为零（Req 21.11–21.13）。
                    Require(mouseBatch.Count == 0, $"相机手势不应产生 InsertionEvent；{ctx}");
                    Require(mouseCommands.Count == 1 && mouseCommands[0].Action == expectedCommand,
                        $"相机手势应产生 {expectedCommand} 命令；{ctx}");
                    cameraGestureInsertionEvents += mouseBatch.Count;
                }
                else
                {
                    Require(mouseCommands.Count == 0, $"操控手势不应产生相机命令；{ctx}");
                }

                var atOrigin = mouseInsertion == 0f;
                var expectedMouse = Normalize(mouseInsertion, gwLength, rawDz, rawDtheta, cfg);

                if (step.Kind == Gesture.TinyBelowDeadzones)
                {
                    // 双死区以下不产生事件（Req 8.5）。
                    Require(mouseBatch.Count == 0, $"双死区以下的微动不应产生事件；{ctx}");
                }

                if (atOrigin && rawDz <= 0f && Math.Abs(rawDtheta) < cfg.DthetaDeadzoneDeg)
                {
                    // 达到原点后不再产生回撤事件（Req 21.9）。
                    Require(mouseBatch.Count == 0, $"已在原点仍产生回撤事件；{ctx}");
                }

                Require(mouseBatch.Count == (expectedMouse.Emits ? 1 : 0),
                    $"鼠标事件数应为 {(expectedMouse.Emits ? 1 : 0)}，实际 {mouseBatch.Count}；{ctx}");

                if (mouseBatch.Count == 1)
                {
                    var evt = mouseBatch[0];
                    Require(evt.Validate() == null, $"事件字段不完整：{evt.Validate()}；{ctx}");
                    Require(evt.DeviceId == gwId, $"device_id 应为 {gwId}，实际 {evt.DeviceId}；{ctx}");
                    Require(evt.SourceId == MessageEnums.SourceIds[0], $"source_id 应为 keyboard_mouse；{ctx}");
                    Require(Close(evt.Dz, expectedMouse.EffectiveDz),
                        $"dz 应为 {expectedMouse.EffectiveDz}，实际 {evt.Dz}；{ctx}");
                    Require(Close(evt.Dtheta, rawDtheta), $"dtheta 应为 {rawDtheta}，实际 {evt.Dtheta}；{ctx}");
                    Require(evt.Timestamp >= mouseLastTs, $"时间戳回退：{evt.Timestamp} < {mouseLastTs}；{ctx}");

                    mouseLastTs = evt.Timestamp;
                    mouseInsertion = expectedMouse.Target;
                    expectedMouseDtheta += rawDtheta;
                    mouseEvents.Add(evt);
                }

                // 累计插入长度恒等于 clamp(Σdz, 0, 器械长度)，因而恒非负（Req 21.9）。
                Require(Close(mouse.InsertionMmOf(gwId), mouseInsertion),
                    $"插入长度应为 {mouseInsertion}，实际 {mouse.InsertionMmOf(gwId)}；{ctx}");
                Require(mouse.InsertionMmOf(gwId) >= 0f, $"插入长度为负：{mouse.InsertionMmOf(gwId)}；{ctx}");
                Require(mouse.InsertionMmOf(gwId) <= gwLength,
                    $"插入长度超过器械长度：{mouse.InsertionMmOf(gwId)} > {gwLength}；{ctx}");
            }

            var scenarioCtx = $"knobs=[{knobs}] steps={steps.Length}";


            // Σdz 等于各生效增量之和（从原点起累加即为当前插入长度）。
            Require(Close(mouseEvents.Sum(e => e.Dz), mouseInsertion),
                $"鼠标 Σdz 与插入长度不一致；{scenarioCtx}");
            Require(Close(mouseEvents.Sum(e => e.Dtheta), expectedMouseDtheta),
                $"鼠标 Σdtheta 与各输入量乘配置系数之和不一致；{scenarioCtx}");
            Require(Close(gwEvents.Sum(e => e.Dz), gwInsertion), $"Guidewire Σdz 不一致；{scenarioCtx}");
            Require(Close(gwEvents.Sum(e => e.Dtheta), expectedGwDtheta),
                $"Guidewire Σdtheta 不一致；{scenarioCtx}");
            Require(Close(cathEvents.Sum(e => e.Dz), cathInsertion), $"Catheter Σdz 不一致；{scenarioCtx}");
            Require(cameraGestureInsertionEvents == 0, $"相机手势的 InsertionEvent 数不为零；{scenarioCtx}");
            Require(IsNonDecreasing(mouseEvents), $"鼠标事件时间戳非单调；{scenarioCtx}");
            Require(IsNonDecreasing(gwEvents), $"Guidewire 事件时间戳非单调；{scenarioCtx}");
            Require(IsNonDecreasing(cathEvents), $"Catheter 事件时间戳非单调；{scenarioCtx}");

            CheckSymmetricRoundTrip(knobs, steps[0].Notches);
            CheckOriginClampThenSilence(knobs, steps[0].Notches);
            CheckSingleControllerRouting(knobs, vrFrames);
        }

        /// <summary>
        /// 原点截断的定向检验：超量回撤只发出把插入长度带到 0 的那一份 dz，此后纯回撤一律静默，
        /// 而推进仍可正常产生事件（Req 21.9、21.10）；随机序列未必每次都命中该分支，故显式驱动一次。
        /// </summary>
        private static void CheckOriginClampThenSilence(Knobs knobs, int notches)
        {
            var config = knobs.ToConfig();
            config.WithInstrumentLength(InputConfig.DefaultGuidewireId, notches * knobs.WheelStepMm * 4f + 10f);
            var adapter = new MouseInputAdapter(config);
            var gwId = config.GuidewireInstrumentId;
            var ctx = $"knobs=[{knobs}] notches={notches}";

            adapter.PushFrame(new MouseInputFrame { WheelDelta = notches, Timestamp = 1.0 });
            adapter.Poll(0.016f).ToList();
            var advanced = adapter.InsertionMmOf(gwId);

            // 超量回撤：生效 dz 恰为 -advanced，插入长度落到 0 而不为负。
            adapter.PushFrame(new MouseInputFrame { WheelDelta = -(notches + 10), Timestamp = 2.0 });
            var clamped = adapter.Poll(0.016f).ToList();
            Require(clamped.Count == 1, $"超量回撤应恰产生 1 个截断事件，实际 {clamped.Count}；{ctx}");
            Require(Close(clamped[0].Dz, -advanced), $"截断后 dz 应为 {-advanced}，实际 {clamped[0].Dz}；{ctx}");
            Require(adapter.InsertionMmOf(gwId) == 0f, $"截断后插入长度应为 0，实际 {adapter.InsertionMmOf(gwId)}；{ctx}");

            // 已在原点：再回撤静默（含中键向下拖拽这一路输入）。
            adapter.PushFrame(new MouseInputFrame { WheelDelta = -notches, Timestamp = 3.0 });
            adapter.PushFrame(new MouseInputFrame
            {
                MiddleButtonDown = true,
                DeltaYPx = -60f,
                Timestamp = 4.0
            });
            Require(!adapter.Poll(0.016f).Any(), $"已在原点仍产生回撤事件；{ctx}");
            Require(adapter.InsertionMmOf(gwId) == 0f, $"原点静默后插入长度被改动；{ctx}");

            // 原点静默不影响后续推进。
            adapter.PushFrame(new MouseInputFrame { WheelDelta = notches, Timestamp = 5.0 });
            Require(adapter.Poll(0.016f).Count() == 1, $"原点后推进未产生事件；{ctx}");
            Require(Close(adapter.InsertionMmOf(gwId), advanced), $"原点后推进量不等于 {advanced}；{ctx}");
        }

        /// <summary>前滚 n 档后再后滚 n 档回到原插入长度（Req 21.5、21.6、21.9）。</summary>
        private static void CheckSymmetricRoundTrip(Knobs knobs, int notches)
        {
            var config = knobs.ToConfig();
            // 长度足够容纳整个往返，使往返过程不触发长度截断。
            config.WithInstrumentLength(InputConfig.DefaultGuidewireId, notches * knobs.WheelStepMm * 4f + 10f);
            var adapter = new MouseInputAdapter(config);
            var gwId = config.GuidewireInstrumentId;
            var before = adapter.InsertionMmOf(gwId);

            for (var i = 0; i < notches; i++)
            {
                adapter.PushFrame(new MouseInputFrame { WheelDelta = 1f, Timestamp = i });
            }

            adapter.Poll(0.016f).ToList();
            var advanced = adapter.InsertionMmOf(gwId);
            Require(Close(advanced, before + notches * knobs.WheelStepMm),
                $"前滚 {notches} 档后插入长度应为 {before + notches * knobs.WheelStepMm}，实际 {advanced}；knobs=[{knobs}]");

            for (var i = 0; i < notches; i++)
            {
                adapter.PushFrame(new MouseInputFrame { WheelDelta = -1f, Timestamp = 100 + i });
            }

            adapter.Poll(0.016f).ToList();
            Require(Close(adapter.InsertionMmOf(gwId), before),
                $"前滚再后滚 {notches} 档未回到原插入长度：{adapter.InsertionMmOf(gwId)} != {before}；knobs=[{knobs}]");
        }

        /// <summary>单侧手柄在位时，全部事件只落到该侧对应的 instrument_id（Req 8.1、8.3、16.4）。</summary>
        private static void CheckSingleControllerRouting(Knobs knobs, List<VrControllerFrame> frames)
        {
            if (frames.Count == 0)
            {
                return;
            }

            var rightOnly = new VrControllerAdapter(knobs.ToConfig());
            rightOnly.SetControllersConnected(left: false, right: true);
            var leftOnly = new VrControllerAdapter(knobs.ToConfig());
            leftOnly.SetControllersConnected(left: true, right: false);

            foreach (var frame in frames)
            {
                rightOnly.PushFrame(frame);
                leftOnly.PushFrame(frame);
            }

            var rightEvents = rightOnly.Poll(0.016f).ToList();
            var leftEvents = leftOnly.Poll(0.016f).ToList();

            Require(rightEvents.All(e => e.DeviceId == rightOnly.GuidewireDeviceId),
                $"右手柄输入未全部路由到 Guidewire；knobs=[{knobs}]");
            Require(rightOnly.CatheterInsertionMm == 0f,
                $"右手柄输入影响了 Catheter：{rightOnly.CatheterInsertionMm}；knobs=[{knobs}]");
            Require(leftEvents.All(e => e.DeviceId == leftOnly.CatheterDeviceId),
                $"左手柄输入未全部路由到 Catheter；knobs=[{knobs}]");
            Require(leftOnly.GuidewireInsertionMm == 0f,
                $"左手柄输入影响了 Guidewire：{leftOnly.GuidewireInsertionMm}；knobs=[{knobs}]");
            Require(IsNonDecreasing(rightEvents), $"右手柄事件时间戳非单调；knobs=[{knobs}]");
            Require(IsNonDecreasing(leftEvents), $"左手柄事件时间戳非单调；knobs=[{knobs}]");
        }

        // ================= 参考模型与断言辅助 =================

        /// <summary>属性陈述的归一化规则：双死区门 → clamp(插入长度 + dz, 0, 器械长度) → 截断后无位移且无有效旋转则不发事件。</summary>
        private static (bool Emits, float Target, float EffectiveDz) Normalize(
            float insertion, float length, float dz, float dtheta, InputConfig cfg)
        {
            if (Math.Abs(dz) < cfg.DzDeadzoneMm && Math.Abs(dtheta) < cfg.DthetaDeadzoneDeg)
            {
                return (false, insertion, 0f);
            }

            var target = insertion + dz;
            if (target < 0f)
            {
                target = 0f;
            }
            else if (target > length)
            {
                target = length;
            }

            var effective = target - insertion;
            if (effective == 0f && Math.Abs(dtheta) < cfg.DthetaDeadzoneDeg)
            {
                return (false, insertion, 0f);
            }

            return (true, target, effective);
        }

        private static bool IsVr(Gesture kind) =>
            kind == Gesture.VrRightTrigger || kind == Gesture.VrLeftTrigger
            || kind == Gesture.VrRightRoll || kind == Gesture.VrSticks;

        private static bool IsNonDecreasing(List<InsertionEvent> events)
        {
            for (var i = 1; i < events.Count; i++)
            {
                if (events[i].Timestamp < events[i - 1].Timestamp)
                {
                    return false;
                }
            }

            return true;
        }

        private static float Clamp01(float value) => value < 0f ? 0f : value > 1f ? 1f : value;

        /// <summary>与 VrControllerAdapter 相同的角差环绕规则：折算到 (-180, 180]。</summary>
        private static float WrapDeg(float delta)
        {
            var d = delta % 360f;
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

        private static bool Close(double actual, double expected) =>
            Math.Abs(actual - expected) <= Tolerance * (1.0 + Math.Abs(expected));

        private static void Require(bool condition, string message)
        {
            if (!condition)
            {
                throw new AssertionException(message);
            }
        }
    }
}
