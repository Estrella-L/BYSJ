using System;
using System.Buffers;
using MessagePack;
using MessagePack.Formatters;

namespace CerebroVR.Core.Bus
{
    /// <summary>
    /// <c>float[]</c> 的线上表示：MessagePack <c>bin</c>，内容为 little-endian float32 的扁平序列
    /// （design.md「坐标以 float32 扁平数组承载以压低序列化开销」，Req 6.3）。
    ///
    /// 这与 Python 侧 <c>sim.bus.schema.pack_f32_array</c> / <c>unpack_f32_array</c> 逐字节一致：
    /// 默认的 MessagePack 数组表示（每个分量一个 float32 头）会与 Python 侧漂移，故此处显式接管。
    /// 读取时只接受 bin（或 nil），遇到数组等其它类型即抛序列化异常，由 <see cref="MessageCodec"/>
    /// 转成 <c>message_decode_failed</c>，让 schema 漂移立即暴露。
    /// </summary>
    public sealed class Float32ArrayFormatter : IMessagePackFormatter<float[]>
    {
        public static readonly Float32ArrayFormatter Instance = new Float32ArrayFormatter();

        private Float32ArrayFormatter()
        {
        }

        public void Serialize(ref MessagePackWriter writer, float[] value, MessagePackSerializerOptions options)
        {
            if (value == null)
            {
                writer.WriteNil();
                return;
            }

            var bytes = new byte[value.Length * 4];
            for (var i = 0; i < value.Length; i++)
            {
                var component = BitConverter.GetBytes(value[i]);
                if (!BitConverter.IsLittleEndian)
                {
                    Array.Reverse(component);
                }

                Buffer.BlockCopy(component, 0, bytes, i * 4, 4);
            }

            writer.Write(bytes);
        }

        public float[] Deserialize(ref MessagePackReader reader, MessagePackSerializerOptions options)
        {
            if (reader.TryReadNil())
            {
                return Array.Empty<float>();
            }

            var raw = reader.ReadBytes();
            if (raw == null)
            {
                return Array.Empty<float>();
            }

            var bytes = raw.Value.ToArray();
            if (bytes.Length % 4 != 0)
            {
                throw new MessagePackSerializationException(
                    $"float32 数组字节数必须是 4 的倍数，实际为 {bytes.Length}");
            }

            var values = new float[bytes.Length / 4];
            var component = new byte[4];
            for (var i = 0; i < values.Length; i++)
            {
                Buffer.BlockCopy(bytes, i * 4, component, 0, 4);
                if (!BitConverter.IsLittleEndian)
                {
                    Array.Reverse(component);
                }

                values[i] = BitConverter.ToSingle(component, 0);
            }

            return values;
        }
    }
}
