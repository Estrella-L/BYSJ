using System.Collections.Generic;
using CerebroVR.Core.Bus;

namespace CerebroVR.Core.View
{
    /// <summary>
    /// Render_Frame 插值（design.md 第 4 层 <c>StateInterpolator</c>、Req 7.9、7.10）。
    ///
    /// 约定：<c>older</c> 为较早一帧、<c>newer</c> 为较晚一帧；渲染时间 =
    /// <c>最新 t_sim − renderLagSteps × dt</c>，落在两帧之间取 α∈[0,1] 做逐节点线性插值。
    ///
    /// 规则：
    /// 1. α≤0 精确复现 <c>older</c>、α≥1 精确复现 <c>newer</c>；中间值逐分量落在两端点区间内；
    /// 2. 两帧节点数不同（性能降级改变节点数、器械切换）→ 不插值，直接采用 <c>newer</c>，避免拓扑错配；
    /// 3. 仅存在于 <c>newer</c> 的器械直接采用新帧；仅存在于 <c>older</c> 的器械视为已移除，不输出；
    /// 4. 非有限坐标取另一端点，两端均非有限时取 0，保证下游网格构建无非有限数值。
    ///
    /// 纯逻辑、无 UnityEngine 依赖：Unity 侧 <c>SimulationStateStore</c> 只负责缓冲最近两帧并调用本类。
    /// </summary>
    public static class StateInterpolator
    {
        /// <summary>由最新 t_sim、渲染滞后步数与步长求渲染时间（Req 7.10）。</summary>
        public static double RenderTime(double latestTSim, int renderLagSteps, double dt)
        {
            if (!ViewMath.IsFinite(latestTSim))
            {
                latestTSim = 0.0;
            }

            if (!ViewMath.IsFinite(dt) || dt <= 0.0)
            {
                return latestTSim;
            }

            var steps = renderLagSteps < 0 ? 0 : renderLagSteps;
            return latestTSim - (steps * dt);
        }

        /// <summary>
        /// 由两帧仿真时刻与渲染时间求插值系数，结果恒落在 [0,1]。
        /// 两帧时刻相同或非有限时返回 1（采用较新帧）。
        /// </summary>
        public static float Alpha(double tOlder, double tNewer, double tRender)
        {
            if (!ViewMath.IsFinite(tOlder) || !ViewMath.IsFinite(tNewer) || !ViewMath.IsFinite(tRender))
            {
                return 1f;
            }

            var span = tNewer - tOlder;
            if (span <= 0.0)
            {
                return 1f;
            }

            return ViewMath.Clamp01((float)((tRender - tOlder) / span));
        }

        /// <summary>逐点插值两条节点序列；点数不同时直接返回 <paramref name="newer"/> 的副本（规则 2）。</summary>
        public static Vec3[] Sample(IReadOnlyList<Vec3>? older, IReadOnlyList<Vec3>? newer, float alpha)
        {
            var a = older ?? System.Array.Empty<Vec3>();
            var b = newer ?? System.Array.Empty<Vec3>();

            if (a.Count != b.Count)
            {
                return Copy(b);
            }

            var t = ViewMath.Clamp01(alpha);
            if (t <= 0f)
            {
                return Copy(a);
            }

            if (t >= 1f)
            {
                return Copy(b);
            }

            var result = new Vec3[b.Count];
            for (var i = 0; i < result.Length; i++)
            {
                result[i] = Vec3.Lerp(a[i], b[i], t);
            }

            return result;
        }

        /// <summary>
        /// 插值两条 <c>nodes_mm</c> 扁平数组（x,y,z 依次）。长度不同时直接返回 <paramref name="newerFlat"/> 的副本。
        /// </summary>
        public static float[] SampleFlat(float[]? olderFlat, float[]? newerFlat, float alpha)
        {
            var a = olderFlat ?? System.Array.Empty<float>();
            var b = newerFlat ?? System.Array.Empty<float>();

            if (a.Length != b.Length)
            {
                return CopyFlat(b);
            }

            var t = ViewMath.Clamp01(alpha);
            if (t <= 0f)
            {
                return CopyFlat(a);
            }

            if (t >= 1f)
            {
                return CopyFlat(b);
            }

            var result = new float[b.Length];
            for (var i = 0; i < result.Length; i++)
            {
                result[i] = ViewMath.Lerp(a[i], b[i], t);
            }

            return result;
        }

        /// <summary>插值单个 Instrument 状态；节点数不同时采用新帧（tip_index、insertion_mm 亦随之）。</summary>
        public static InstrumentState Sample(InstrumentState? older, InstrumentState? newer, float alpha)
        {
            if (newer == null)
            {
                return older == null ? new InstrumentState() : CloneVerbatim(older);
            }

            if (older == null || older.NodeCount != newer.NodeCount)
            {
                return CloneVerbatim(newer);
            }

            var t = ViewMath.Clamp01(alpha);
            if (t <= 0f)
            {
                return CloneVerbatim(older);
            }

            if (t >= 1f)
            {
                return CloneVerbatim(newer);
            }

            return new InstrumentState
            {
                InstrumentId = newer.InstrumentId,
                InstrumentType = newer.InstrumentType,
                NodesMm = SampleFlat(older.NodesMm, newer.NodesMm, t),
                TipIndex = newer.TipIndex,
                InsertionMm = ViewMath.Lerp((float)older.InsertionMm, (float)newer.InsertionMm, t)
            };
        }

        /// <summary>
        /// 插值整帧：按 <c>instrument_id</c> 配对，输出顺序与 <paramref name="newer"/> 一致。
        /// 新帧独有的器械直接采用新帧、旧帧独有的器械不再输出（规则 3）。
        /// </summary>
        public static InstrumentStateFrame Sample(
            InstrumentStateFrame? older, InstrumentStateFrame? newer, float alpha)
        {
            if (newer == null)
            {
                return older == null ? new InstrumentStateFrame() : CloneVerbatim(older);
            }

            var t = ViewMath.Clamp01(alpha);
            var frame = new InstrumentStateFrame
            {
                TSim = older == null ? newer.TSim : Lerp(older.TSim, newer.TSim, t),
                Instruments = new List<InstrumentState>(newer.Instruments.Count)
            };

            foreach (var newState in newer.Instruments)
            {
                if (newState == null)
                {
                    continue;
                }

                var oldState = older == null ? null : Find(older.Instruments, newState.InstrumentId);
                frame.Instruments.Add(Sample(oldState, newState, t));
            }

            return frame;
        }

        /// <summary>按渲染时间插值整帧（先由 t_sim 求 α，再插值）。</summary>
        public static InstrumentStateFrame SampleAtRenderTime(
            InstrumentStateFrame? older, InstrumentStateFrame? newer, double renderTime)
        {
            if (newer == null)
            {
                return older == null ? new InstrumentStateFrame() : CloneVerbatim(older);
            }

            var alpha = older == null ? 1f : Alpha(older.TSim, newer.TSim, renderTime);
            return Sample(older, newer, alpha);
        }

        private static double Lerp(double a, double b, float t)
        {
            if (!ViewMath.IsFinite(a))
            {
                return ViewMath.IsFinite(b) ? b : 0.0;
            }

            if (!ViewMath.IsFinite(b))
            {
                return a;
            }

            if (t <= 0f)
            {
                return a;
            }

            if (t >= 1f)
            {
                return b;
            }

            return a + ((b - a) * t);
        }

        private static InstrumentState? Find(List<InstrumentState> states, string instrumentId)
        {
            foreach (var state in states)
            {
                if (state != null
                    && string.Equals(state.InstrumentId, instrumentId, System.StringComparison.Ordinal))
                {
                    return state;
                }
            }

            return null;
        }

        private static InstrumentState CloneVerbatim(InstrumentState source) => new InstrumentState
        {
            InstrumentId = source.InstrumentId,
            InstrumentType = source.InstrumentType,
            NodesMm = CopyFlat(source.NodesMm),
            TipIndex = source.TipIndex,
            InsertionMm = source.InsertionMm
        };

        private static InstrumentStateFrame CloneVerbatim(InstrumentStateFrame source)
        {
            var frame = new InstrumentStateFrame
            {
                TSim = source.TSim,
                Instruments = new List<InstrumentState>(source.Instruments.Count)
            };

            foreach (var state in source.Instruments)
            {
                if (state != null)
                {
                    frame.Instruments.Add(CloneVerbatim(state));
                }
            }

            return frame;
        }

        private static Vec3[] Copy(IReadOnlyList<Vec3> source)
        {
            var result = new Vec3[source.Count];
            for (var i = 0; i < result.Length; i++)
            {
                result[i] = source[i];
            }

            return result;
        }

        private static float[] CopyFlat(float[] source)
        {
            if (source.Length == 0)
            {
                return System.Array.Empty<float>();
            }

            var result = new float[source.Length];
            System.Array.Copy(source, result, source.Length);
            return result;
        }
    }
}
