using System;

namespace CerebroVR.Core.View
{
    /// <summary>透视相机参数（无 UnityEngine 依赖；Unity 侧映射到 <c>Camera.fieldOfView</c> 等）。</summary>
    public readonly struct CameraParameters
    {
        public CameraParameters(float verticalFovDeg, float aspect, float nearMm, float farMm)
        {
            VerticalFovDeg = ViewMath.Clamp(verticalFovDeg, MinFovDeg, MaxFovDeg);
            Aspect = ViewMath.IsFinite(aspect) && aspect > 0f ? aspect : 1f;
            var near = ViewMath.IsFinite(nearMm) && nearMm > 0f ? nearMm : DefaultNearMm;
            var far = ViewMath.IsFinite(farMm) && farMm > near ? farMm : near * 1000f;
            NearMm = near;
            FarMm = far;
        }

        public const float MinFovDeg = 1f;

        public const float MaxFovDeg = 179f;

        public const float DefaultNearMm = 0.1f;

        /// <summary>竖直视场角，度。</summary>
        public float VerticalFovDeg { get; }

        /// <summary>宽高比（width / height）。</summary>
        public float Aspect { get; }

        public float NearMm { get; }

        public float FarMm { get; }

        /// <summary>默认桌面相机：60° 竖直视场、16:9。</summary>
        public static CameraParameters Default => new CameraParameters(60f, 16f / 9f, 0.1f, 10000f);

        /// <summary>竖直半视场角的正切。</summary>
        public float TanHalfVertical => (float)Math.Tan(VerticalFovDeg * Math.PI / 360.0);

        /// <summary>水平半视场角的正切（= 竖直值 × 宽高比）。</summary>
        public float TanHalfHorizontal => TanHalfVertical * Aspect;

        /// <summary>仅替换近/远裁剪面。</summary>
        public CameraParameters WithClipPlanes(float nearMm, float farMm) =>
            new CameraParameters(VerticalFovDeg, Aspect, nearMm, farMm);

        public override string ToString() =>
            $"CameraParameters(fov={VerticalFovDeg}°, aspect={Aspect}, near={NearMm}, far={FarMm})";
    }

    /// <summary>相机位姿：位置 + 正交化后的前向/上向。</summary>
    public readonly struct CameraPose
    {
        public CameraPose(Vec3 position, Vec3 forward, Vec3 up)
        {
            Position = position.Sanitized();
            var f = forward.Normalized(Vec3.UnitZ);
            var u = up.Normalized(Vec3.UnitY);

            // 上向与前向共线时另取参考轴，保证坐标架正交且有限。
            var right = Vec3.Cross(u, f);
            if (right.SqrMagnitude <= ViewMath.Epsilon * ViewMath.Epsilon || !right.IsFinite)
            {
                u = ViewMath.PerpendicularTo(f);
                right = Vec3.Cross(u, f);
            }

            Right = right.Normalized(Vec3.UnitX);
            Forward = f;
            Up = Vec3.Cross(f, Right).Normalized(u);
        }

        public Vec3 Position { get; }

        /// <summary>视线方向（单位向量）。</summary>
        public Vec3 Forward { get; }

        /// <summary>上向（单位向量，已与前向正交化）。</summary>
        public Vec3 Up { get; }

        /// <summary>右向（单位向量，左手系：Right = Up × Forward，与 Unity 一致）。</summary>
        public Vec3 Right { get; }

        /// <summary>由「位置 + 注视点」构造。</summary>
        public static CameraPose LookAt(Vec3 position, Vec3 target, Vec3 up) =>
            new CameraPose(position, target - position, up);

        /// <summary>把世界点变换到相机坐标（x 右、y 上、z 前）。</summary>
        public Vec3 ToCameraSpace(Vec3 worldPoint)
        {
            var d = worldPoint - Position;
            return new Vec3(Vec3.Dot(d, Right), Vec3.Dot(d, Up), Vec3.Dot(d, Forward));
        }

        public override string ToString() => $"CameraPose(pos={Position}, fwd={Forward}, up={Up})";
    }

    /// <summary>视野适配结果：位姿 + 可能被放宽的裁剪面 + 相机到包围盒中心的距离。</summary>
    public readonly struct CameraFitResult
    {
        public CameraFitResult(CameraPose pose, CameraParameters camera, float distanceMm, Vec3 targetMm)
        {
            Pose = pose;
            Camera = camera;
            DistanceMm = distanceMm;
            TargetMm = targetMm;
        }

        public CameraPose Pose { get; }

        /// <summary>适配后的相机参数（近/远裁剪面已放宽到能容纳整个包围盒）。</summary>
        public CameraParameters Camera { get; }

        /// <summary>相机位置到包围盒中心的距离，mm。</summary>
        public float DistanceMm { get; }

        /// <summary>注视点（包围盒中心），mm。</summary>
        public Vec3 TargetMm { get; }
    }

    /// <summary>
    /// 视野适配与跟随尖端（Req 21.14、21.15）。
    ///
    /// 适配算法：把包围盒 8 顶点相对中心的偏移投影到相机三轴，取各轴最大绝对值 e_x / e_y / e_z，
    /// 则沿视线退到 <c>d = e_z + margin × max(e_x / tanH, e_y / tanV)</c> 时，最坏顶点（横向最大、
    /// 同时深度最小）仍满足 |x| ≤ tanH·z 与 |y| ≤ tanV·z，故 8 顶点全部落在视锥四个侧面之内；
    /// 近/远裁剪面再按 [d−e_z, d+e_z] 放宽，从而 8 顶点全部落在视锥内。
    /// </summary>
    public static class CameraFit
    {
        /// <summary>默认留白系数（>1 表示包围盒四周留一点余量）。</summary>
        public const float DefaultMargin = 1.05f;

        /// <summary>包围盒退化为一点时的最小取景距离，mm。</summary>
        public const float MinDistanceMm = 1f;

        /// <summary>视锥内外判定的相对容差（吸收 float 舍入）。</summary>
        public const float FrustumTolerance = 1e-3f;

        /// <summary>求使整个包围盒落入视锥所需的相机-中心距离，mm。</summary>
        public static float FitDistance(Bounds3 bounds, CameraPose pose, CameraParameters camera,
            float margin = DefaultMargin)
        {
            var m = ViewMath.IsFinite(margin) && margin >= 1f ? margin : DefaultMargin;
            var extents = ProjectedExtents(bounds, pose);

            var tanV = camera.TanHalfVertical;
            var tanH = camera.TanHalfHorizontal;
            var needV = tanV > ViewMath.Epsilon ? extents.Y / tanV : extents.Y / ViewMath.Epsilon;
            var needH = tanH > ViewMath.Epsilon ? extents.X / tanH : extents.X / ViewMath.Epsilon;

            var distance = extents.Z + (m * Math.Max(needV, needH));
            if (!ViewMath.IsFinite(distance) || distance < extents.Z + MinDistanceMm)
            {
                distance = extents.Z + MinDistanceMm;
            }

            return distance;
        }

        /// <summary>
        /// 视野适配（F 键，Req 21.14）：沿 <paramref name="viewDirection"/> 保持朝向，
        /// 后退到整个 Vessel_Model 包围盒落入视锥的距离，并放宽近/远裁剪面。
        /// </summary>
        public static CameraFitResult Fit(Bounds3 bounds, Vec3 viewDirection, Vec3 up,
            CameraParameters camera, float margin = DefaultMargin)
        {
            var forward = viewDirection.Normalized(Vec3.UnitZ);
            var orientation = new CameraPose(Vec3.Zero, forward, up);
            var center = bounds.IsEmpty ? Vec3.Zero : bounds.Center;

            var distance = FitDistance(bounds, orientation, camera, margin);
            var position = center - (orientation.Forward * distance);
            var pose = new CameraPose(position, orientation.Forward, orientation.Up);

            var extents = ProjectedExtents(bounds, pose);
            var nearNeeded = distance - extents.Z;
            var near = Math.Min(camera.NearMm, Math.Max(nearNeeded * 0.5f, CameraParameters.DefaultNearMm * 0.5f));
            var far = Math.Max(camera.FarMm, (distance + extents.Z) * 2f);

            return new CameraFitResult(pose, camera.WithClipPlanes(near, far), distance, center);
        }

        /// <summary>沿默认视线（+Z、上向 +Y）适配。</summary>
        public static CameraFitResult Fit(Bounds3 bounds, CameraParameters camera,
            float margin = DefaultMargin) =>
            Fit(bounds, Vec3.UnitZ, Vec3.UnitY, camera, margin);

        /// <summary>点是否落在视锥内（含近/远裁剪面，带相对容差）。</summary>
        public static bool IsInsideFrustum(Vec3 point, CameraPose pose, CameraParameters camera)
        {
            if (!point.IsFinite)
            {
                return false;
            }

            var local = pose.ToCameraSpace(point);
            if (!local.IsFinite)
            {
                return false;
            }

            var z = local.Z;
            var tol = FrustumTolerance * (1f + Math.Abs(z));
            if (z < camera.NearMm - tol || z > camera.FarMm + tol)
            {
                return false;
            }

            var limitY = (camera.TanHalfVertical * z) + tol;
            var limitX = (camera.TanHalfHorizontal * z) + tol;
            return Math.Abs(local.Y) <= limitY && Math.Abs(local.X) <= limitX;
        }

        /// <summary>包围盒 8 顶点是否全部落在视锥内（Req 21.14 的可验证判据）。</summary>
        public static bool ContainsAllCorners(Bounds3 bounds, CameraPose pose, CameraParameters camera)
        {
            foreach (var corner in bounds.Corners())
            {
                if (!IsInsideFrustum(corner, pose, camera))
                {
                    return false;
                }
            }

            return true;
        }

        /// <summary>包围盒 8 顶点是否全部落在适配结果的视锥内。</summary>
        public static bool ContainsAllCorners(Bounds3 bounds, CameraFitResult fit) =>
            ContainsAllCorners(bounds, fit.Pose, fit.Camera);

        /// <summary>包围盒 8 顶点相对中心的偏移在相机三轴上的最大绝对投影。</summary>
        private static Vec3 ProjectedExtents(Bounds3 bounds, CameraPose pose)
        {
            if (bounds.IsEmpty)
            {
                return Vec3.Zero;
            }

            var center = bounds.Center;
            float ex = 0f, ey = 0f, ez = 0f;
            foreach (var corner in bounds.Corners())
            {
                var d = corner - center;
                if (!d.IsFinite)
                {
                    continue;
                }

                ex = Math.Max(ex, Math.Abs(Vec3.Dot(d, pose.Right)));
                ey = Math.Max(ey, Math.Abs(Vec3.Dot(d, pose.Up)));
                ez = Math.Max(ez, Math.Abs(Vec3.Dot(d, pose.Forward)));
            }

            return new Vec3(ViewMath.Finite(ex), ViewMath.Finite(ey), ViewMath.Finite(ez));
        }
    }

    /// <summary>
    /// 跟随当前活动 Instrument 尖端的相机模式（T 键切换，Req 21.15）。
    /// 启用后相机位置恒为 <c>尖端 + 固定偏移</c>，即相机与尖端的相对偏移在整条轨迹上保持恒定；
    /// 可见性/启用态等于切换次数的奇偶。
    /// </summary>
    public sealed class TipFollowCamera
    {
        private readonly Vec3 _up;

        public TipFollowCamera(Vec3 offsetMm, Vec3 up)
        {
            OffsetMm = offsetMm.IsFinite && offsetMm.SqrMagnitude > ViewMath.Epsilon
                ? offsetMm
                : DefaultOffsetMm;
            _up = up.Normalized(Vec3.UnitY);
        }

        public TipFollowCamera()
            : this(DefaultOffsetMm, Vec3.UnitY)
        {
        }

        /// <summary>默认跟随偏移：尖端后上方 30 mm / 12 mm。</summary>
        public static Vec3 DefaultOffsetMm => new Vec3(0f, 12f, -30f);

        /// <summary>相机相对尖端的固定偏移，mm（跟随过程中不变）。</summary>
        public Vec3 OffsetMm { get; private set; }

        /// <summary>是否处于跟随模式（= <see cref="ToggleCount"/> 的奇偶）。</summary>
        public bool IsFollowing => (ToggleCount & 1) == 1;

        /// <summary>T 键被按下的次数。</summary>
        public int ToggleCount { get; private set; }

        /// <summary>切换跟随模式，返回切换后的状态（Req 21.15）。</summary>
        public bool Toggle()
        {
            ToggleCount++;
            return IsFollowing;
        }

        /// <summary>重设固定偏移（例如从当前相机位置与尖端位置反推）。</summary>
        public void SetOffset(Vec3 offsetMm)
        {
            if (offsetMm.IsFinite && offsetMm.SqrMagnitude > ViewMath.Epsilon)
            {
                OffsetMm = offsetMm;
            }
        }

        /// <summary>由当前相机位置与尖端位置反推并锁定偏移。</summary>
        public void CaptureOffset(Vec3 cameraPositionMm, Vec3 tipMm) =>
            SetOffset(cameraPositionMm - tipMm);

        /// <summary>求跟随位姿：位置 = 尖端 + 固定偏移，视线注视尖端。</summary>
        public CameraPose Follow(Vec3 tipMm)
        {
            var tip = tipMm.Sanitized();
            return CameraPose.LookAt(tip + OffsetMm, tip, _up);
        }
    }
}
