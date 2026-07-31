using System;
using System.Collections.Generic;

namespace CerebroVR.Core.View
{
    /// <summary>
    /// 最小三维向量。表现层纯逻辑（插值、管状网格、取景）不引用 UnityEngine，因此自带向量类型；
    /// Unity 侧在装配层（tasks 14.x）把 <see cref="Vec3"/> 与 <c>UnityEngine.Vector3</c> 互转。
    /// 单位随上下文：节点坐标为 mm（与 <c>nodes_mm</c> 一致）。
    /// </summary>
    public readonly struct Vec3 : IEquatable<Vec3>
    {
        public Vec3(float x, float y, float z)
        {
            X = x;
            Y = y;
            Z = z;
        }

        public float X { get; }

        public float Y { get; }

        public float Z { get; }

        public static Vec3 Zero => new Vec3(0f, 0f, 0f);

        public static Vec3 UnitX => new Vec3(1f, 0f, 0f);

        public static Vec3 UnitY => new Vec3(0f, 1f, 0f);

        public static Vec3 UnitZ => new Vec3(0f, 0f, 1f);

        /// <summary>三个分量是否均为有限值（无 NaN / ±∞）。</summary>
        public bool IsFinite => ViewMath.IsFinite(X) && ViewMath.IsFinite(Y) && ViewMath.IsFinite(Z);

        public float SqrMagnitude => (X * X) + (Y * Y) + (Z * Z);

        public float Magnitude => (float)Math.Sqrt(SqrMagnitude);

        public static Vec3 operator +(Vec3 a, Vec3 b) => new Vec3(a.X + b.X, a.Y + b.Y, a.Z + b.Z);

        public static Vec3 operator -(Vec3 a, Vec3 b) => new Vec3(a.X - b.X, a.Y - b.Y, a.Z - b.Z);

        public static Vec3 operator -(Vec3 a) => new Vec3(-a.X, -a.Y, -a.Z);

        public static Vec3 operator *(Vec3 a, float s) => new Vec3(a.X * s, a.Y * s, a.Z * s);

        public static Vec3 operator *(float s, Vec3 a) => a * s;

        public static Vec3 operator /(Vec3 a, float s) => new Vec3(a.X / s, a.Y / s, a.Z / s);

        public static float Dot(Vec3 a, Vec3 b) => (a.X * b.X) + (a.Y * b.Y) + (a.Z * b.Z);

        public static Vec3 Cross(Vec3 a, Vec3 b) => new Vec3(
            (a.Y * b.Z) - (a.Z * b.Y),
            (a.Z * b.X) - (a.X * b.Z),
            (a.X * b.Y) - (a.Y * b.X));

        public static float Distance(Vec3 a, Vec3 b) => (a - b).Magnitude;

        /// <summary>
        /// 逐分量线性插值。<paramref name="t"/> 为 0 或 1 时精确复现端点（不做浮点组合），
        /// 中间值再按分量夹紧到两端点区间内，保证结果落在两端点连线的分量区间上（Req 7.10）。
        /// </summary>
        public static Vec3 Lerp(Vec3 a, Vec3 b, float t) => new Vec3(
            ViewMath.Lerp(a.X, b.X, t),
            ViewMath.Lerp(a.Y, b.Y, t),
            ViewMath.Lerp(a.Z, b.Z, t));

        /// <summary>单位化；长度为 0 或非有限时回落到 <paramref name="fallback"/>。</summary>
        public Vec3 Normalized(Vec3 fallback)
        {
            if (!IsFinite)
            {
                return fallback;
            }

            var len = Magnitude;
            if (!ViewMath.IsFinite(len) || len <= ViewMath.Epsilon)
            {
                return fallback;
            }

            return this / len;
        }

        /// <summary>单位化；退化时回落到 +Z。</summary>
        public Vec3 Normalized() => Normalized(UnitZ);

        /// <summary>非有限分量替换为 0，供渲染前的兜底清洗（Req 7.9）。</summary>
        public Vec3 Sanitized() => new Vec3(ViewMath.Finite(X), ViewMath.Finite(Y), ViewMath.Finite(Z));

        public bool Equals(Vec3 other) =>
            X.Equals(other.X) && Y.Equals(other.Y) && Z.Equals(other.Z);

        public override bool Equals(object? obj) => obj is Vec3 other && Equals(other);

        public override int GetHashCode()
        {
            unchecked
            {
                var hash = X.GetHashCode();
                hash = (hash * 397) ^ Y.GetHashCode();
                hash = (hash * 397) ^ Z.GetHashCode();
                return hash;
            }
        }

        public override string ToString() =>
            $"({X.ToString(System.Globalization.CultureInfo.InvariantCulture)}, " +
            $"{Y.ToString(System.Globalization.CultureInfo.InvariantCulture)}, " +
            $"{Z.ToString(System.Globalization.CultureInfo.InvariantCulture)})";
    }

    /// <summary>轴对齐包围盒（AABB）。<see cref="IsEmpty"/> 表示未包含任何点。</summary>
    public readonly struct Bounds3
    {
        private Bounds3(Vec3 min, Vec3 max, bool empty)
        {
            Min = min;
            Max = max;
            IsEmpty = empty;
        }

        public Vec3 Min { get; }

        public Vec3 Max { get; }

        public bool IsEmpty { get; }

        public static Bounds3 Empty => new Bounds3(Vec3.Zero, Vec3.Zero, true);

        public Vec3 Center => IsEmpty ? Vec3.Zero : (Min + Max) * 0.5f;

        public Vec3 Size => IsEmpty ? Vec3.Zero : Max - Min;

        /// <summary>半尺寸（各轴半长）。</summary>
        public Vec3 Extents => Size * 0.5f;

        public static Bounds3 FromMinMax(Vec3 min, Vec3 max) => new Bounds3(
            new Vec3(Math.Min(min.X, max.X), Math.Min(min.Y, max.Y), Math.Min(min.Z, max.Z)),
            new Vec3(Math.Max(min.X, max.X), Math.Max(min.Y, max.Y), Math.Max(min.Z, max.Z)),
            false);

        public static Bounds3 FromCenterSize(Vec3 center, Vec3 size)
        {
            var half = new Vec3(Math.Abs(size.X), Math.Abs(size.Y), Math.Abs(size.Z)) * 0.5f;
            return FromMinMax(center - half, center + half);
        }

        /// <summary>由点集构造；忽略非有限点，全部非有限或空集时返回 <see cref="Empty"/>。</summary>
        public static Bounds3 FromPoints(IEnumerable<Vec3> points)
        {
            if (points == null)
            {
                return Empty;
            }

            var has = false;
            float minX = 0f, minY = 0f, minZ = 0f, maxX = 0f, maxY = 0f, maxZ = 0f;
            foreach (var p in points)
            {
                if (!p.IsFinite)
                {
                    continue;
                }

                if (!has)
                {
                    minX = maxX = p.X;
                    minY = maxY = p.Y;
                    minZ = maxZ = p.Z;
                    has = true;
                    continue;
                }

                if (p.X < minX) minX = p.X;
                if (p.Y < minY) minY = p.Y;
                if (p.Z < minZ) minZ = p.Z;
                if (p.X > maxX) maxX = p.X;
                if (p.Y > maxY) maxY = p.Y;
                if (p.Z > maxZ) maxZ = p.Z;
            }

            return has
                ? new Bounds3(new Vec3(minX, minY, minZ), new Vec3(maxX, maxY, maxZ), false)
                : Empty;
        }

        /// <summary>由 <c>nodes_mm</c> 形式的扁平数组（x,y,z 依次）构造。</summary>
        public static Bounds3 FromFlat(float[]? flat) => FromPoints(ViewMath.ToPoints(flat));

        public Bounds3 Encapsulate(Vec3 point)
        {
            if (!point.IsFinite)
            {
                return this;
            }

            return IsEmpty
                ? FromMinMax(point, point)
                : FromMinMax(
                    new Vec3(Math.Min(Min.X, point.X), Math.Min(Min.Y, point.Y), Math.Min(Min.Z, point.Z)),
                    new Vec3(Math.Max(Max.X, point.X), Math.Max(Max.Y, point.Y), Math.Max(Max.Z, point.Z)));
        }

        /// <summary>包围盒 8 个顶点（顺序固定：z 慢、y 次、x 快）。空盒返回中心点重复 8 次。</summary>
        public Vec3[] Corners()
        {
            var min = IsEmpty ? Vec3.Zero : Min;
            var max = IsEmpty ? Vec3.Zero : Max;
            return new[]
            {
                new Vec3(min.X, min.Y, min.Z),
                new Vec3(max.X, min.Y, min.Z),
                new Vec3(min.X, max.Y, min.Z),
                new Vec3(max.X, max.Y, min.Z),
                new Vec3(min.X, min.Y, max.Z),
                new Vec3(max.X, min.Y, max.Z),
                new Vec3(min.X, max.Y, max.Z),
                new Vec3(max.X, max.Y, max.Z)
            };
        }

        public override string ToString() => IsEmpty ? "Bounds3(empty)" : $"Bounds3({Min} .. {Max})";
    }

    /// <summary>表现层共用的浮点与数组小工具（无 UnityEngine 依赖）。</summary>
    public static class ViewMath
    {
        /// <summary>退化判定阈值（长度、行列式等）。</summary>
        public const float Epsilon = 1e-6f;

        public static bool IsFinite(float value) => !float.IsNaN(value) && !float.IsInfinity(value);

        public static bool IsFinite(double value) => !double.IsNaN(value) && !double.IsInfinity(value);

        /// <summary>非有限值替换为 0。</summary>
        public static float Finite(float value) => IsFinite(value) ? value : 0f;

        public static float Clamp01(float value)
        {
            if (!IsFinite(value))
            {
                return 0f;
            }

            return value < 0f ? 0f : value > 1f ? 1f : value;
        }

        public static float Clamp(float value, float min, float max)
        {
            if (!IsFinite(value))
            {
                return min;
            }

            return value < min ? min : value > max ? max : value;
        }

        /// <summary>
        /// 标量线性插值：t≤0 → a、t≥1 → b（端点精确）；中间值取 <c>a+(b-a)t</c> 后夹紧到 [min(a,b), max(a,b)]。
        /// 端点非有限时取另一端，两端均非有限时取 0。
        /// </summary>
        public static float Lerp(float a, float b, float t)
        {
            var fa = IsFinite(a);
            var fb = IsFinite(b);
            if (!fa && !fb)
            {
                return 0f;
            }

            if (!fa)
            {
                return b;
            }

            if (!fb)
            {
                return a;
            }

            var alpha = Clamp01(t);
            if (alpha <= 0f)
            {
                return a;
            }

            if (alpha >= 1f)
            {
                return b;
            }

            var value = a + ((b - a) * alpha);
            var lo = Math.Min(a, b);
            var hi = Math.Max(a, b);
            return value < lo ? lo : value > hi ? hi : value;
        }

        /// <summary>扁平数组（x,y,z 依次）→ 点序列；null 或长度非 3 倍数时忽略尾部残余分量。</summary>
        public static IEnumerable<Vec3> ToPoints(float[]? flat)
        {
            if (flat == null)
            {
                yield break;
            }

            var count = flat.Length / 3;
            for (var i = 0; i < count; i++)
            {
                yield return new Vec3(flat[i * 3], flat[(i * 3) + 1], flat[(i * 3) + 2]);
            }
        }

        /// <summary>扁平数组 → 点数组。</summary>
        public static Vec3[] ToPointArray(float[]? flat)
        {
            var count = flat == null ? 0 : flat.Length / 3;
            var result = new Vec3[count];
            for (var i = 0; i < count; i++)
            {
                result[i] = new Vec3(flat![i * 3], flat[(i * 3) + 1], flat[(i * 3) + 2]);
            }

            return result;
        }

        /// <summary>点序列 → 扁平数组（x,y,z 依次），与 <c>nodes_mm</c> 布局一致。</summary>
        public static float[] ToFlat(IReadOnlyList<Vec3>? points)
        {
            if (points == null || points.Count == 0)
            {
                return Array.Empty<float>();
            }

            var flat = new float[points.Count * 3];
            for (var i = 0; i < points.Count; i++)
            {
                flat[i * 3] = points[i].X;
                flat[(i * 3) + 1] = points[i].Y;
                flat[(i * 3) + 2] = points[i].Z;
            }

            return flat;
        }

        /// <summary>返回与 <paramref name="axis"/> 不平行的一个参考轴，用于构造正交基。</summary>
        public static Vec3 PerpendicularTo(Vec3 axis)
        {
            var a = axis.Normalized(Vec3.UnitZ);
            var reference = Math.Abs(a.X) < 0.9f ? Vec3.UnitX : Vec3.UnitY;
            var perp = Vec3.Cross(a, reference);
            if (perp.SqrMagnitude <= Epsilon * Epsilon || !perp.IsFinite)
            {
                perp = Vec3.Cross(a, Vec3.UnitZ);
            }

            return perp.Normalized(Vec3.UnitX);
        }
    }
}
