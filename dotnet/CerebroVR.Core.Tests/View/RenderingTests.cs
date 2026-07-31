using System.Collections.Generic;
using System.Linq;
using CerebroVR.Core.Bus;
using CerebroVR.Core.View;
using NUnit.Framework;

namespace CerebroVR.Core.Tests.View
{
    [TestFixture]
    public sealed class StateInterpolatorTests
    {
        private static InstrumentState State(string id, double t, params float[] nodes) =>
            new InstrumentState
            {
                InstrumentId = id,
                InstrumentType = "guidewire",
                NodesMm = nodes,
                TipIndex = (nodes.Length / 3) - 1,
                InsertionMm = (float)t
            };

        [Test]
        public void RenderTime_LagsLatestSimTimeByGivenSteps()
        {
            Assert.That(StateInterpolator.RenderTime(1.0, 2, 0.005), Is.EqualTo(0.99).Within(1e-9));
            Assert.That(StateInterpolator.RenderTime(1.0, -3, 0.005), Is.EqualTo(1.0));
            Assert.That(StateInterpolator.RenderTime(1.0, 2, 0.0), Is.EqualTo(1.0));
        }

        [Test]
        public void Alpha_MapsRenderTimeIntoUnitIntervalAndClamps()
        {
            Assert.That(StateInterpolator.Alpha(1.0, 2.0, 1.25f), Is.EqualTo(0.25f).Within(1e-6f));
            Assert.That(StateInterpolator.Alpha(1.0, 2.0, 0.0), Is.EqualTo(0f));
            Assert.That(StateInterpolator.Alpha(1.0, 2.0, 9.0), Is.EqualTo(1f));
            Assert.That(StateInterpolator.Alpha(2.0, 2.0, 2.0), Is.EqualTo(1f));
        }

        [Test]
        public void Sample_AtEndpoints_ReproducesFramesExactly()
        {
            var a = new[] { new Vec3(0f, 0f, 0f), new Vec3(1f, 2f, 3f) };
            var b = new[] { new Vec3(10f, 0f, 0f), new Vec3(4f, 5f, 6f) };

            Assert.That(StateInterpolator.Sample(a, b, 0f), Is.EqualTo(a));
            Assert.That(StateInterpolator.Sample(a, b, 1f), Is.EqualTo(b));
        }

        [Test]
        public void Sample_MidAlpha_LiesOnSegmentBetweenEndpoints()
        {
            var a = new[] { new Vec3(0f, 0f, 0f) };
            var b = new[] { new Vec3(10f, -4f, 2f) };

            var mid = StateInterpolator.Sample(a, b, 0.5f)[0];

            Assert.That(mid.X, Is.EqualTo(5f).Within(1e-5f));
            Assert.That(mid.Y, Is.EqualTo(-2f).Within(1e-5f));
            Assert.That(mid.Z, Is.EqualTo(1f).Within(1e-5f));
        }

        [Test]
        public void Sample_DifferentNodeCounts_TakesNewerFrameVerbatim()
        {
            var older = State("gw_1", 1.0, 0f, 0f, 0f, 1f, 1f, 1f);
            var newer = State("gw_1", 2.0, 5f, 5f, 5f);

            var sampled = StateInterpolator.Sample(older, newer, 0.5f);

            Assert.That(sampled.NodeCount, Is.EqualTo(1));
            Assert.That(sampled.NodesMm, Is.EqualTo(new[] { 5f, 5f, 5f }));
            Assert.That(sampled.NodesMm, Is.Not.SameAs(newer.NodesMm));
        }

        [Test]
        public void Sample_Frame_PairsByInstrumentIdAndDropsRemovedOnes()
        {
            var older = new InstrumentStateFrame
            {
                TSim = 1.0,
                Instruments = new List<InstrumentState>
                {
                    State("gw_1", 1.0, 0f, 0f, 0f),
                    State("cath_1", 1.0, 0f, 0f, 0f)
                }
            };
            var newer = new InstrumentStateFrame
            {
                TSim = 2.0,
                Instruments = new List<InstrumentState>
                {
                    State("gw_1", 2.0, 2f, 0f, 0f),
                    State("stent_1", 2.0, 9f, 9f, 9f)
                }
            };

            var frame = StateInterpolator.Sample(older, newer, 0.5f);

            Assert.That(frame.TSim, Is.EqualTo(1.5).Within(1e-9));
            Assert.That(frame.Instruments.Select(i => i.InstrumentId), Is.EqualTo(new[] { "gw_1", "stent_1" }));
            Assert.That(frame.Instruments[0].NodesMm[0], Is.EqualTo(1f).Within(1e-5f));
            Assert.That(frame.Instruments[1].NodesMm[0], Is.EqualTo(9f));   // 新增器械直接采用新帧
        }

        [Test]
        public void SampleAtRenderTime_DerivesAlphaFromSimTimes()
        {
            var older = new InstrumentStateFrame
            {
                TSim = 1.0,
                Instruments = new List<InstrumentState> { State("gw_1", 1.0, 0f, 0f, 0f) }
            };
            var newer = new InstrumentStateFrame
            {
                TSim = 1.01,
                Instruments = new List<InstrumentState> { State("gw_1", 1.01, 10f, 0f, 0f) }
            };

            var frame = StateInterpolator.SampleAtRenderTime(older, newer, 1.0025);

            Assert.That(frame.Instruments[0].NodesMm[0], Is.EqualTo(2.5f).Within(1e-3f));
        }

        [Test]
        public void SampleFlat_NonFiniteEndpoint_FallsBackToOtherEndpoint()
        {
            var older = new[] { float.NaN, 1f, 2f };
            var newer = new[] { 4f, float.PositiveInfinity, 6f };

            var sampled = StateInterpolator.SampleFlat(older, newer, 0.5f);

            Assert.That(sampled[0], Is.EqualTo(4f));
            Assert.That(sampled[1], Is.EqualTo(1f));
            Assert.That(sampled[2], Is.EqualTo(4f).Within(1e-5f));
        }
    }

    [TestFixture]
    public sealed class TubeMeshBuilderTests
    {
        private static Vec3[] Polyline(int count)
        {
            var nodes = new Vec3[count];
            for (var i = 0; i < count; i++)
            {
                nodes[i] = new Vec3(i * 0.5f, (float)System.Math.Sin(i * 0.3), i * 2f);
            }

            return nodes;
        }

        [Test]
        public void Build_RingCountEqualsNodeCountAndCentersMatchNodes()
        {
            var nodes = Polyline(12);

            var mesh = TubeMeshBuilder.Build(nodes, 0.35f, 8);

            Assert.That(mesh.RingCount, Is.EqualTo(nodes.Length));
            Assert.That(mesh.RingCenters, Is.EqualTo(nodes));
            Assert.That(mesh.Vertices.Length, Is.EqualTo(nodes.Length * 8));
            Assert.That(mesh.Triangles.Length, Is.EqualTo((nodes.Length - 1) * 8 * 6));
            Assert.That(mesh.IsFinite, Is.True);
        }

        [Test]
        public void Build_VerticesLieOnCrossSectionCircleAroundEachNode()
        {
            var nodes = Polyline(6);
            var mesh = TubeMeshBuilder.Build(nodes, 1.25f, 10);

            for (var i = 0; i < mesh.RingCount; i++)
            {
                for (var j = 0; j < mesh.SegmentsPerRing; j++)
                {
                    var v = mesh.Vertices[(i * mesh.SegmentsPerRing) + j];
                    Assert.That(Vec3.Distance(v, mesh.RingCenters[i]), Is.EqualTo(1.25f).Within(1e-3f));
                }
            }
        }

        [Test]
        public void Build_TriangleIndicesStayInsideVertexBuffer()
        {
            var mesh = TubeMeshBuilder.Build(Polyline(5), 0.35f, 6);

            foreach (var index in mesh.Triangles)
            {
                Assert.That(index, Is.InRange(0, mesh.Vertices.Length - 1));
            }
        }

        [Test]
        public void Build_DegenerateInput_StillProducesFiniteMesh()
        {
            var duplicated = new[] { new Vec3(1f, 1f, 1f), new Vec3(1f, 1f, 1f), new Vec3(1f, 1f, 1f) };

            var mesh = TubeMeshBuilder.Build(duplicated, float.NaN, 0);

            Assert.That(mesh.RingCount, Is.EqualTo(3));
            Assert.That(mesh.SegmentsPerRing, Is.EqualTo(TubeMeshBuilder.MinSegments));
            Assert.That(mesh.RadiusMm, Is.EqualTo(TubeMeshBuilder.DefaultRadiusMm));
            Assert.That(mesh.IsFinite, Is.True);
        }

        [Test]
        public void Build_EmptyAndSingleNode_AreHandledWithoutTriangles()
        {
            var empty = TubeMeshBuilder.Build(System.Array.Empty<Vec3>());
            var single = TubeMeshBuilder.Build(new[] { new Vec3(3f, 4f, 5f) });

            Assert.That(empty.RingCount, Is.EqualTo(0));
            Assert.That(empty.Triangles, Is.Empty);
            Assert.That(single.RingCount, Is.EqualTo(1));
            Assert.That(single.Triangles, Is.Empty);
            Assert.That(single.IsFinite, Is.True);
        }

        [Test]
        public void BuildFromFlat_SanitizesNonFiniteCoordinates()
        {
            var flat = new[] { 0f, 0f, 0f, float.NaN, 1f, 2f, 0f, 0f, 4f };

            var mesh = TubeMeshBuilder.BuildFromFlat(flat, 0.5f, 8);

            Assert.That(mesh.RingCount, Is.EqualTo(3));
            Assert.That(mesh.RingCenters[1].X, Is.EqualTo(0f));
            Assert.That(mesh.IsFinite, Is.True);
        }

        [Test]
        public void HasSameLayoutAs_DetectsNodeCountChange()
        {
            var a = TubeMeshBuilder.Build(Polyline(8));
            var b = TubeMeshBuilder.Build(Polyline(8));
            var c = TubeMeshBuilder.Build(Polyline(6));

            Assert.That(a.HasSameLayoutAs(b), Is.True);
            Assert.That(a.HasSameLayoutAs(c), Is.False);
            Assert.That(a.HasSameLayoutAs(null), Is.False);
        }
    }

    [TestFixture]
    public sealed class CameraFitTests
    {
        [Test]
        public void Fit_PlacesAllEightCornersInsideFrustum()
        {
            var bounds = Bounds3.FromCenterSize(new Vec3(12f, -30f, 5f), new Vec3(160f, 90f, 70f));
            var camera = CameraParameters.Default;

            var fit = CameraFit.Fit(bounds, new Vec3(1f, -0.4f, 0.8f), Vec3.UnitY, camera);

            Assert.That(CameraFit.ContainsAllCorners(bounds, fit), Is.True);
            Assert.That(fit.TargetMm, Is.EqualTo(bounds.Center));
            Assert.That(fit.DistanceMm, Is.GreaterThan(0f));
        }

        [Test]
        public void Fit_NarrowFov_RequiresLargerDistance()
        {
            var bounds = Bounds3.FromCenterSize(Vec3.Zero, new Vec3(100f, 100f, 100f));

            var wide = CameraFit.Fit(bounds, new CameraParameters(90f, 1f, 0.1f, 5000f));
            var narrow = CameraFit.Fit(bounds, new CameraParameters(20f, 1f, 0.1f, 5000f));

            Assert.That(narrow.DistanceMm, Is.GreaterThan(wide.DistanceMm));
            Assert.That(CameraFit.ContainsAllCorners(bounds, wide), Is.True);
            Assert.That(CameraFit.ContainsAllCorners(bounds, narrow), Is.True);
        }

        [Test]
        public void Fit_DegenerateBounds_KeepsMinimumDistance()
        {
            var point = Bounds3.FromMinMax(new Vec3(1f, 1f, 1f), new Vec3(1f, 1f, 1f));

            var fit = CameraFit.Fit(point, CameraParameters.Default);

            Assert.That(fit.DistanceMm, Is.GreaterThanOrEqualTo(CameraFit.MinDistanceMm));
            Assert.That(CameraFit.ContainsAllCorners(point, fit), Is.True);
            Assert.That(CameraFit.Fit(Bounds3.Empty, CameraParameters.Default).DistanceMm,
                Is.GreaterThanOrEqualTo(CameraFit.MinDistanceMm));
        }

        [Test]
        public void IsInsideFrustum_RejectsPointsBehindCameraAndOutsideSides()
        {
            var camera = new CameraParameters(60f, 1f, 0.1f, 1000f);
            var pose = CameraPose.LookAt(Vec3.Zero, Vec3.UnitZ, Vec3.UnitY);

            Assert.That(CameraFit.IsInsideFrustum(new Vec3(0f, 0f, 100f), pose, camera), Is.True);
            Assert.That(CameraFit.IsInsideFrustum(new Vec3(0f, 0f, -100f), pose, camera), Is.False);
            Assert.That(CameraFit.IsInsideFrustum(new Vec3(500f, 0f, 100f), pose, camera), Is.False);
            Assert.That(CameraFit.IsInsideFrustum(new Vec3(0f, 0f, 5000f), pose, camera), Is.False);
            Assert.That(CameraFit.IsInsideFrustum(new Vec3(float.NaN, 0f, 100f), pose, camera), Is.False);
        }

        [Test]
        public void CameraPose_ProducesOrthonormalBasisEvenWhenUpIsCollinear()
        {
            var pose = new CameraPose(Vec3.Zero, Vec3.UnitY, Vec3.UnitY);

            Assert.That(Vec3.Dot(pose.Forward, pose.Up), Is.EqualTo(0f).Within(1e-5f));
            Assert.That(Vec3.Dot(pose.Forward, pose.Right), Is.EqualTo(0f).Within(1e-5f));
            Assert.That(pose.Forward.Magnitude, Is.EqualTo(1f).Within(1e-5f));
            Assert.That(pose.Up.Magnitude, Is.EqualTo(1f).Within(1e-5f));
        }
    }

    [TestFixture]
    public sealed class TipFollowCameraTests
    {
        [Test]
        public void Toggle_StateEqualsParityOfToggleCount()
        {
            var follow = new TipFollowCamera();

            Assert.That(follow.IsFollowing, Is.False);
            Assert.That(follow.Toggle(), Is.True);
            Assert.That(follow.Toggle(), Is.False);
            Assert.That(follow.ToggleCount, Is.EqualTo(2));
        }

        [Test]
        public void Follow_KeepsRelativeOffsetConstantAlongTipTrajectory()
        {
            var offset = new Vec3(0f, 15f, -40f);
            var follow = new TipFollowCamera(offset, Vec3.UnitY);
            var trajectory = new[]
            {
                new Vec3(0f, 0f, 0f),
                new Vec3(3f, -1f, 8f),
                new Vec3(-12f, 40f, 25f),
                new Vec3(120f, 5f, -7f)
            };

            foreach (var tip in trajectory)
            {
                var pose = follow.Follow(tip);
                var relative = pose.Position - tip;

                Assert.That(relative.X, Is.EqualTo(offset.X).Within(1e-4f));
                Assert.That(relative.Y, Is.EqualTo(offset.Y).Within(1e-4f));
                Assert.That(relative.Z, Is.EqualTo(offset.Z).Within(1e-4f));
                Assert.That(Vec3.Dot(pose.Forward, (tip - pose.Position).Normalized()),
                    Is.EqualTo(1f).Within(1e-4f));
            }
        }

        [Test]
        public void CaptureOffset_LocksCurrentRelativeOffset()
        {
            var follow = new TipFollowCamera();
            follow.CaptureOffset(new Vec3(10f, 20f, 30f), new Vec3(1f, 2f, 3f));

            var pose = follow.Follow(new Vec3(100f, 0f, 0f));

            Assert.That(follow.OffsetMm, Is.EqualTo(new Vec3(9f, 18f, 27f)));
            Assert.That(pose.Position, Is.EqualTo(new Vec3(109f, 18f, 27f)));
        }
    }
}
