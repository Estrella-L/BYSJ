using System;
using System.Collections.Generic;

namespace CerebroVR.Core.View
{
    /// <summary>
    /// 程序化管状网格数据（design.md 第 4 层 <c>InstrumentTubeRenderer</c>、Req 7.9）。
    /// 只承载数组，不含任何 GPU 资源；Unity 侧按此填充 <c>Mesh</c> 顶点/法线/三角形缓冲。
    /// </summary>
    public sealed class TubeMesh
    {
        internal TubeMesh(Vec3[] ringCenters, Vec3[] vertices, Vec3[] normals, int[] triangles,
            int segmentsPerRing, float radiusMm)
        {
            RingCenters = ringCenters;
            Vertices = vertices;
            Normals = normals;
            Triangles = triangles;
            SegmentsPerRing = segmentsPerRing;
            RadiusMm = radiusMm;
        }

        /// <summary>各环中心，恒与（清洗后的）输入节点一一对应且逐一相等。</summary>
        public Vec3[] RingCenters { get; }

        /// <summary>顶点，按「环优先」布局：第 i 环第 j 个顶点位于 <c>i × SegmentsPerRing + j</c>。</summary>
        public Vec3[] Vertices { get; }

        /// <summary>逐顶点外法线（单位向量）。</summary>
        public Vec3[] Normals { get; }

        /// <summary>三角形索引（每 3 个一组）。</summary>
        public int[] Triangles { get; }

        /// <summary>环数，恒等于输入节点数（Req 7.9）。</summary>
        public int RingCount => RingCenters.Length;

        /// <summary>每环的截面顶点数。</summary>
        public int SegmentsPerRing { get; }

        /// <summary>截面半径，mm。</summary>
        public float RadiusMm { get; }

        /// <summary>顶点与法线是否全部为有限值。</summary>
        public bool IsFinite
        {
            get
            {
                foreach (var v in Vertices)
                {
                    if (!v.IsFinite)
                    {
                        return false;
                    }
                }

                foreach (var n in Normals)
                {
                    if (!n.IsFinite)
                    {
                        return false;
                    }
                }

                return true;
            }
        }

        /// <summary>顶点缓冲布局是否与另一网格一致（节点数或分段数变化时 Unity 侧需重建缓冲）。</summary>
        public bool HasSameLayoutAs(TubeMesh? other) =>
            other != null && other.RingCount == RingCount && other.SegmentsPerRing == SegmentsPerRing;
    }

    /// <summary>
    /// 沿节点序列生成环形截面条带（Req 7.9）。截面朝向用「旋转最小化坐标架」逐环推进：
    /// 首环取任一与切向垂直的参考向量，后续环把上一环的参考向量投影到当前法平面再单位化，
    /// 避免相邻环扭转导致条带自交。
    ///
    /// 不变量：
    /// 1. 环数 == 节点数（含 0/1 个节点的退化情形）；
    /// 2. 各环中心 == 对应节点坐标（非有限分量先清洗为 0）；
    /// 3. 顶点与法线无非有限数值；
    /// 4. 三角形索引数 == (环数−1) × 分段数 × 6，且全部落在顶点数组范围内。
    /// </summary>
    public static class TubeMeshBuilder
    {
        /// <summary>默认截面分段数（Guidewire / Catheter 视觉够用且顶点开销低）。</summary>
        public const int DefaultSegments = 8;

        /// <summary>默认截面半径，mm（0.7 mm ≈ 0.035" 导丝直径量级）。</summary>
        public const float DefaultRadiusMm = 0.35f;

        /// <summary>最小分段数（三角形条带成立所需）。</summary>
        public const int MinSegments = 3;

        /// <summary>最大分段数（防止配置误填导致顶点爆炸）。</summary>
        public const int MaxSegments = 64;

        /// <summary>沿节点序列构建管状网格。</summary>
        public static TubeMesh Build(IReadOnlyList<Vec3>? nodes, float radiusMm = DefaultRadiusMm,
            int segments = DefaultSegments)
        {
            var centers = Sanitize(nodes);
            var seg = ClampSegments(segments);
            var radius = SanitizeRadius(radiusMm);
            var ringCount = centers.Length;

            var vertices = new Vec3[ringCount * seg];
            var normals = new Vec3[ringCount * seg];

            // 预计算截面三角函数（每环复用）。
            var cos = new float[seg];
            var sin = new float[seg];
            for (var j = 0; j < seg; j++)
            {
                var angle = 2.0 * Math.PI * j / seg;
                cos[j] = (float)Math.Cos(angle);
                sin[j] = (float)Math.Sin(angle);
            }

            var tangent = Vec3.UnitZ;
            var reference = ViewMath.PerpendicularTo(tangent);

            for (var i = 0; i < ringCount; i++)
            {
                tangent = Tangent(centers, i, tangent);
                reference = TransportReference(reference, tangent);
                var binormal = Vec3.Cross(tangent, reference).Normalized(ViewMath.PerpendicularTo(tangent));

                for (var j = 0; j < seg; j++)
                {
                    var normal = ((reference * cos[j]) + (binormal * sin[j])).Normalized(reference);
                    var index = (i * seg) + j;
                    normals[index] = normal;
                    vertices[index] = (centers[i] + (normal * radius)).Sanitized();
                }
            }

            var quads = ringCount > 1 ? (ringCount - 1) * seg : 0;
            var triangles = new int[quads * 6];
            var t = 0;
            for (var i = 0; i + 1 < ringCount; i++)
            {
                for (var j = 0; j < seg; j++)
                {
                    var next = (j + 1) % seg;
                    var a = (i * seg) + j;
                    var b = (i * seg) + next;
                    var c = ((i + 1) * seg) + j;
                    var d = ((i + 1) * seg) + next;

                    triangles[t++] = a;
                    triangles[t++] = c;
                    triangles[t++] = b;

                    triangles[t++] = b;
                    triangles[t++] = c;
                    triangles[t++] = d;
                }
            }

            return new TubeMesh(centers, vertices, normals, triangles, seg, radius);
        }

        /// <summary>由 <c>nodes_mm</c> 扁平数组构建（x,y,z 依次）。</summary>
        public static TubeMesh BuildFromFlat(float[]? nodesMm, float radiusMm = DefaultRadiusMm,
            int segments = DefaultSegments) =>
            Build(ViewMath.ToPointArray(nodesMm), radiusMm, segments);

        private static Vec3[] Sanitize(IReadOnlyList<Vec3>? nodes)
        {
            if (nodes == null || nodes.Count == 0)
            {
                return Array.Empty<Vec3>();
            }

            var result = new Vec3[nodes.Count];
            for (var i = 0; i < result.Length; i++)
            {
                result[i] = nodes[i].Sanitized();
            }

            return result;
        }

        private static int ClampSegments(int segments) =>
            segments < MinSegments ? MinSegments : segments > MaxSegments ? MaxSegments : segments;

        private static float SanitizeRadius(float radiusMm) =>
            ViewMath.IsFinite(radiusMm) && radiusMm > 0f ? radiusMm : DefaultRadiusMm;

        /// <summary>节点 i 处的切向：端点用单侧差分、内部用中心差分；退化（重合节点）时沿用上一切向。</summary>
        private static Vec3 Tangent(Vec3[] centers, int i, Vec3 previous)
        {
            if (centers.Length < 2)
            {
                return previous;
            }

            Vec3 delta;
            if (i == 0)
            {
                delta = centers[1] - centers[0];
            }
            else if (i == centers.Length - 1)
            {
                delta = centers[i] - centers[i - 1];
            }
            else
            {
                delta = centers[i + 1] - centers[i - 1];
            }

            return delta.Normalized(previous);
        }

        /// <summary>把参考向量投影到当前切向的法平面并单位化，退化时另取一条垂直向量。</summary>
        private static Vec3 TransportReference(Vec3 reference, Vec3 tangent)
        {
            var projected = reference - (tangent * Vec3.Dot(reference, tangent));
            if (!projected.IsFinite || projected.SqrMagnitude <= ViewMath.Epsilon * ViewMath.Epsilon)
            {
                return ViewMath.PerpendicularTo(tangent);
            }

            return projected.Normalized(ViewMath.PerpendicularTo(tangent));
        }
    }
}
