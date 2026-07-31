using System.Collections.Generic;
using System.Linq;
using CerebroVR.Core.Bus;
using CerebroVR.Core.Input;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.Input
{
    [TestFixture]
    public sealed class InsertionAccumulatorTests
    {
        private static InputConfig Config() =>
            new InputConfig { DefaultInstrumentLengthMm = 100f };

        [Test]
        public void Accumulate_BelowBothDeadzones_EmitsNothing()
        {
            var acc = new InsertionAccumulator("gw_1", "keyboard_mouse", 100f, Config());

            Assert.That(acc.Accumulate(0.09f, 0.9f, 1.0), Is.Null);
            Assert.That(acc.InsertionMm, Is.EqualTo(0f));
            Assert.That(acc.EmittedCount, Is.EqualTo(0));
        }

        [Test]
        public void Accumulate_AboveEitherDeadzone_EmitsFullyPopulatedEvent()
        {
            var acc = new InsertionAccumulator("gw_1", "keyboard_mouse", 100f, Config());

            var evt = acc.Accumulate(0.0f, 1.5f, 2.5);

            Assert.That(evt, Is.Not.Null);
            Assert.That(evt!.DeviceId, Is.EqualTo("gw_1"));
            Assert.That(evt.SourceId, Is.EqualTo("keyboard_mouse"));
            Assert.That(evt.Dz, Is.EqualTo(0f));
            Assert.That(evt.Dtheta, Is.EqualTo(1.5f));
            Assert.That(evt.Timestamp, Is.EqualTo(2.5));
            Assert.That(evt.Validate(), Is.Null);
        }

        [Test]
        public void Accumulate_RetractionPastOrigin_IsClampedAndThenSilent()
        {
            var acc = new InsertionAccumulator("gw_1", "keyboard_mouse", 100f, Config());
            acc.Accumulate(5f, 0f, 1.0);

            var clamped = acc.Accumulate(-20f, 0f, 2.0);
            Assert.That(clamped, Is.Not.Null);
            Assert.That(clamped!.Dz, Is.EqualTo(-5f));
            Assert.That(acc.InsertionMm, Is.EqualTo(0f));

            // 已在原点，纯回撤不再产生事件（Req 21.9）。
            Assert.That(acc.Accumulate(-20f, 0f, 3.0), Is.Null);
            Assert.That(acc.InsertionMm, Is.EqualTo(0f));
        }

        [Test]
        public void Accumulate_AdvanceBeyondInstrumentLength_IsClampedToLength()
        {
            var acc = new InsertionAccumulator("gw_1", "keyboard_mouse", 100f, Config());

            var evt = acc.Accumulate(250f, 0f, 1.0);

            Assert.That(evt!.Dz, Is.EqualTo(100f));
            Assert.That(acc.InsertionMm, Is.EqualTo(100f));
            Assert.That(acc.Accumulate(10f, 0f, 2.0), Is.Null);
        }

        [Test]
        public void Accumulate_SymmetricSteps_ReturnToOriginalInsertion()
        {
            var acc = new InsertionAccumulator("gw_1", "keyboard_mouse", 100f, Config());
            for (var i = 0; i < 5; i++)
            {
                acc.Accumulate(1f, 0f, i);
            }

            var before = acc.InsertionMm;
            for (var i = 0; i < 5; i++)
            {
                acc.Accumulate(-1f, 0f, 10 + i);
            }

            Assert.That(before, Is.EqualTo(5f));
            Assert.That(acc.InsertionMm, Is.EqualTo(0f));
        }

        [Test]
        public void Accumulate_OutOfOrderTimestamps_AreClampedMonotonic()
        {
            var acc = new InsertionAccumulator("gw_1", "keyboard_mouse", 100f, Config());

            var first = acc.Accumulate(1f, 0f, 5.0);
            var second = acc.Accumulate(1f, 0f, 3.0);

            Assert.That(first!.Timestamp, Is.EqualTo(5.0));
            Assert.That(second!.Timestamp, Is.EqualTo(5.0));
        }

        [Test]
        public void Accumulate_NonFiniteInput_IsTreatedAsZero()
        {
            var acc = new InsertionAccumulator("gw_1", "keyboard_mouse", 100f, Config());

            Assert.That(acc.Accumulate(float.NaN, float.PositiveInfinity, 1.0), Is.Null);
            Assert.That(acc.InsertionMm, Is.EqualTo(0f));
        }
    }

    [TestFixture]
    public sealed class MouseInputAdapterTests
    {
        private static MouseInputAdapter NewAdapter() =>
            new MouseInputAdapter(new InputConfig { DefaultInstrumentLengthMm = 1000f });

        private static MouseInputFrame Frame(double timestamp = 1.0) =>
            new MouseInputFrame { Timestamp = timestamp };

        [Test]
        public void SourceId_IsKeyboardMouseAndAlwaysAvailable()
        {
            var adapter = NewAdapter();

            Assert.That(adapter.SourceId, Is.EqualTo("keyboard_mouse"));
            Assert.That(MessageEnums.Contains(MessageEnums.SourceIds, adapter.SourceId), Is.True);
            Assert.That(adapter.IsAvailable(), Is.True);
            Assert.That(adapter.ActiveDeviceId, Is.EqualTo("gw_1"));
        }

        [Test]
        public void Wheel_AdvancesAndRetractsByConfiguredStep()
        {
            var adapter = NewAdapter();
            var frame = Frame();
            frame.WheelDelta = 3f;
            adapter.PushFrame(frame);

            var events = adapter.Poll(0.016f).ToList();

            Assert.That(events.Count, Is.EqualTo(1));
            Assert.That(events[0].Dz, Is.EqualTo(3f));            // 3 档 × 1 mm/档
            Assert.That(events[0].DeviceId, Is.EqualTo("gw_1"));
            Assert.That(adapter.InsertionMmOf("gw_1"), Is.EqualTo(3f));

            var back = Frame(2.0);
            back.WheelDelta = -2f;
            adapter.PushFrame(back);
            var retract = adapter.Poll(0.016f).Single();

            Assert.That(retract.Dz, Is.EqualTo(-2f));
            Assert.That(adapter.InsertionMmOf("gw_1"), Is.EqualTo(1f));
        }

        [Test]
        public void MiddleDrag_AdvancesProportionallyToVerticalPixels()
        {
            var adapter = NewAdapter();
            var frame = Frame();
            frame.MiddleButtonDown = true;
            frame.DeltaYPx = 25f;
            adapter.PushFrame(frame);

            var evt = adapter.Poll(0.016f).Single();

            Assert.That(evt.Dz, Is.EqualTo(5f));                  // 25 px × 0.2 mm/px
            Assert.That(evt.Dtheta, Is.EqualTo(0f));
        }

        [Test]
        public void RightDrag_RotatesProportionallyToHorizontalPixels()
        {
            var adapter = NewAdapter();
            var frame = Frame();
            frame.RightButtonDown = true;
            frame.DeltaXPx = 8f;
            adapter.PushFrame(frame);

            var evt = adapter.Poll(0.016f).Single();

            Assert.That(evt.Dtheta, Is.EqualTo(4f));               // 8 px × 0.5 度/px
            Assert.That(evt.Dz, Is.EqualTo(0f));
        }

        [Test]
        public void CameraGestures_ProduceNoInsertionEvents()
        {
            var adapter = NewAdapter();

            var orbit = Frame(1.0);
            orbit.LeftButtonDown = true;
            orbit.DeltaXPx = 40f;
            orbit.DeltaYPx = -30f;

            var pan = Frame(2.0);
            pan.LeftButtonDown = true;
            pan.ShiftDown = true;
            pan.DeltaXPx = 12f;

            var zoom = Frame(3.0);
            zoom.CtrlDown = true;
            zoom.WheelDelta = -4f;

            adapter.PushFrame(orbit);
            adapter.PushFrame(pan);
            adapter.PushFrame(zoom);

            var events = adapter.Poll(0.016f).ToList();
            var commands = adapter.PollCommands().ToList();

            Assert.That(events, Is.Empty);
            Assert.That(adapter.InsertionMmOf("gw_1"), Is.EqualTo(0f));
            Assert.That(commands.Select(c => c.Action),
                Is.EqualTo(new[] { InputActions.CameraOrbit, InputActions.CameraPan, InputActions.CameraZoom }));
        }

        [Test]
        public void SetActiveInstrument_RoutesEventsToSelectedInstrument()
        {
            var adapter = NewAdapter();
            adapter.SetActiveInstrument("cath_1");
            var frame = Frame();
            frame.WheelDelta = 2f;
            adapter.PushFrame(frame);

            var evt = adapter.Poll(0.016f).Single();

            Assert.That(evt.DeviceId, Is.EqualTo("cath_1"));
            Assert.That(adapter.InsertionMmOf("gw_1"), Is.EqualTo(0f));
            Assert.That(adapter.InsertionMmOf("cath_1"), Is.EqualTo(2f));
        }

        [Test]
        public void PushCommand_IsDrainedOnceByPollCommands()
        {
            var adapter = NewAdapter();
            adapter.PushCommand(new CommandEvent(InputActions.ToggleFluoroscopy, adapter.SourceId, 1.0));

            Assert.That(adapter.PollCommands().Count(), Is.EqualTo(1));
            Assert.That(adapter.PollCommands(), Is.Empty);
        }
    }

    [TestFixture]
    public sealed class VrControllerAdapterTests
    {
        private static VrControllerAdapter NewAdapter()
        {
            var adapter = new VrControllerAdapter(new InputConfig
            {
                DefaultInstrumentLengthMm = 1000f,
                TriggerTravelMm = 100f
            });
            adapter.SetControllersConnected(left: true, right: true);
            return adapter;
        }

        [Test]
        public void IsAvailable_RequiresAtLeastOneConnectedController()
        {
            var adapter = new VrControllerAdapter();

            Assert.That(adapter.SourceId, Is.EqualTo("vr_controller"));
            Assert.That(adapter.IsAvailable(), Is.False);

            adapter.SetControllersConnected(left: false, right: true);
            Assert.That(adapter.IsAvailable(), Is.True);
        }

        [Test]
        public void RightTriggerAndRoll_RouteToGuidewire()
        {
            var adapter = NewAdapter();
            adapter.PushFrame(new VrControllerFrame { Timestamp = 1.0, DeltaTime = 0.016f });
            adapter.PushFrame(new VrControllerFrame
            {
                RightTrigger = 0.4f,
                RightRollDeg = 30f,
                Timestamp = 2.0,
                DeltaTime = 0.016f
            });

            var events = adapter.Poll(0.016f).ToList();

            Assert.That(events.Count, Is.EqualTo(1));
            Assert.That(events[0].DeviceId, Is.EqualTo("gw_1"));
            Assert.That(events[0].SourceId, Is.EqualTo("vr_controller"));
            Assert.That(events[0].Dz, Is.EqualTo(40f).Within(1e-4f));   // 0.4 × 100 mm
            Assert.That(events[0].Dtheta, Is.EqualTo(30f).Within(1e-4f));
            Assert.That(adapter.GuidewireInsertionMm, Is.EqualTo(40f).Within(1e-4f));
            Assert.That(adapter.CatheterInsertionMm, Is.EqualTo(0f));
        }

        [Test]
        public void LeftTrigger_RoutesToCatheterWithoutRotation()
        {
            var adapter = NewAdapter();
            adapter.PushFrame(new VrControllerFrame { Timestamp = 1.0 });
            adapter.PushFrame(new VrControllerFrame { LeftTrigger = 0.25f, Timestamp = 2.0 });

            var events = adapter.Poll(0.016f).ToList();

            Assert.That(events.Count, Is.EqualTo(1));
            Assert.That(events[0].DeviceId, Is.EqualTo("cath_1"));
            Assert.That(events[0].Dz, Is.EqualTo(25f).Within(1e-4f));
            Assert.That(events[0].Dtheta, Is.EqualTo(0f));
        }

        [Test]
        public void Sticks_ProduceViewCommandsOnly()
        {
            var adapter = NewAdapter();
            adapter.PushFrame(new VrControllerFrame { Timestamp = 1.0, DeltaTime = 0.5f });
            adapter.PushFrame(new VrControllerFrame
            {
                LeftStickX = 1f,
                RightStickY = -1f,
                Timestamp = 2.0,
                DeltaTime = 0.5f
            });

            var events = adapter.Poll(0.5f).ToList();
            var commands = adapter.PollCommands().ToList();

            Assert.That(events, Is.Empty);
            Assert.That(commands.Select(c => c.Action),
                Is.EqualTo(new[] { InputActions.CameraPan, InputActions.CameraOrbit }));
        }

        [Test]
        public void RollAcrossWrapBoundary_DoesNotProduceFullTurnJump()
        {
            var adapter = NewAdapter();
            adapter.PushFrame(new VrControllerFrame { RightRollDeg = 179f, Timestamp = 1.0 });
            adapter.PushFrame(new VrControllerFrame { RightRollDeg = -179f, Timestamp = 2.0 });

            var evt = adapter.Poll(0.016f).Single();

            Assert.That(evt.Dtheta, Is.EqualTo(2f).Within(1e-3f));
        }

        [Test]
        public void DisconnectedController_ProducesNoEvents()
        {
            var adapter = NewAdapter();
            adapter.SetControllersConnected(left: false, right: false);
            adapter.PushFrame(new VrControllerFrame { RightTrigger = 0.5f, Timestamp = 1.0 });
            adapter.PushFrame(new VrControllerFrame { RightTrigger = 1.0f, Timestamp = 2.0 });

            Assert.That(adapter.Poll(0.016f), Is.Empty);
        }
    }

    [TestFixture]
    public sealed class ReplayInputSourceTests
    {
        private static List<InsertionEvent> Recorded() => new List<InsertionEvent>
        {
            new InsertionEvent { DeviceId = "gw_1", SourceId = "keyboard_mouse", Dz = 1f, Timestamp = 0.5 },
            new InsertionEvent { DeviceId = "gw_1", SourceId = "keyboard_mouse", Dz = -0.5f, Timestamp = 1.5 },
            new InsertionEvent { DeviceId = "cath_1", SourceId = "vr_controller", Dtheta = 5f, Timestamp = 2.5 }
        };

        [Test]
        public void Poll_DrainsWholeSequenceInOrderPreservingSourceId()
        {
            var source = new ReplayInputSource(Recorded());
            source.Initialize(new InputConfig());

            var events = source.Poll(0.016f).ToList();

            Assert.That(source.SourceId, Is.EqualTo("replay"));
            Assert.That(source.IsAvailable(), Is.True);
            Assert.That(events.Count, Is.EqualTo(3));
            Assert.That(events.Select(e => e.DeviceId), Is.EqualTo(new[] { "gw_1", "gw_1", "cath_1" }));
            Assert.That(events[0].SourceId, Is.EqualTo("keyboard_mouse"));
            Assert.That(events.Select(e => e.Timestamp), Is.Ordered);
            Assert.That(source.IsFinished, Is.True);
            Assert.That(source.Poll(0.016f), Is.Empty);
        }

        [Test]
        public void Poll_PacedByTimestamp_ReleasesEventsGradually()
        {
            var source = new ReplayInputSource(Recorded()) { PaceByTimestamp = true };

            Assert.That(source.Poll(1.0f).Count(), Is.EqualTo(1));
            Assert.That(source.Poll(1.0f).Count(), Is.EqualTo(1));
            Assert.That(source.Poll(1.0f).Count(), Is.EqualTo(1));
            Assert.That(source.IsFinished, Is.True);
        }

        [Test]
        public void Poll_FillsInvalidSourceIdAndKeepsTimestampsMonotonic()
        {
            var source = new ReplayInputSource(new[]
            {
                new InsertionEvent { DeviceId = "gw_1", SourceId = "brain_interface", Dz = 1f, Timestamp = 3.0 },
                new InsertionEvent { DeviceId = string.Empty, SourceId = string.Empty, Dz = 1f, Timestamp = 1.0 }
            });

            var events = source.Poll(0.016f).ToList();

            Assert.That(events[0].SourceId, Is.EqualTo("replay"));
            Assert.That(events[1].SourceId, Is.EqualTo("replay"));
            Assert.That(events[1].DeviceId, Is.EqualTo("gw_1"));
            Assert.That(events[1].Timestamp, Is.EqualTo(3.0));
            foreach (var evt in events)
            {
                Assert.That(evt.Validate(), Is.Null);
            }
        }

        [Test]
        public void Rewind_ReplaysSameSequenceAgain()
        {
            var source = new ReplayInputSource(Recorded());
            source.Poll(0.016f).ToList();
            source.Rewind();

            Assert.That(source.Poll(0.016f).Count(), Is.EqualTo(3));
        }
    }
}
