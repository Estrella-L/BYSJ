"""跨语言黄金样例：Python 解码 C# 侧生成的样例字节（任务 2.3，Req 6.1、6.3）。

反向（C# 解码 Python 样例）由 `dotnet/CerebroVR.Core.Tests/Bus/GoldenSampleTests.cs` 承担。
两侧的样例字节是签入仓库的固定资产（`tests/golden/bus/{python,csharp}/`），测试期不调用
另一门语言的运行时；刷新方式：

    python -m sim.bus.golden                                       # Python 侧样例
    dotnet test dotnet/CerebroVR.sln \
        --filter FullyQualifiedName~RegenerateCsharpGoldenSamples   # C# 侧样例

任何一侧改了字段名、字段类型、枚举取值或坐标线上表示（float32 bin ↔ 数组），这里的解码
就会失败，schema 漂移因此立刻暴露。
"""

from __future__ import annotations

import hashlib
import os

import pytest

from sim.bus import envelope, golden, schema

pytestmark = pytest.mark.skipif(
    not os.path.isfile(os.path.join(golden.CSHARP_DIR, golden.MANIFEST_NAME)),
    reason="C# 侧黄金样例尚未生成：dotnet test --filter ~RegenerateCsharpGoldenSamples",
)

_SAMPLE_NAMES = [sample.name for sample in golden.SAMPLES]


def _read(sample: golden.GoldenSample) -> bytes:
    with open(os.path.join(golden.CSHARP_DIR, sample.filename), "rb") as fh:
        return fh.read()


class TestPythonSamplesAreSelfConsistent:
    """签入的 Python 侧样例必须与当前 schema 一致，否则 C# 侧比对的是过期字节。"""

    def test_python_samples_on_disk_match_current_schema(self):
        assert golden.check_samples(golden.PYTHON_DIR) == []

    def test_python_manifest_records_hashes(self):
        manifest = golden.read_manifest(golden.PYTHON_DIR)
        assert manifest["schema_version"] == schema.SCHEMA_VERSION
        assert manifest["producer"] == "python"
        for entry in manifest["samples"]:
            with open(os.path.join(golden.PYTHON_DIR, entry["file"]), "rb") as fh:
                raw = fh.read()
            assert len(raw) == entry["bytes"]
            assert hashlib.sha256(raw).hexdigest() == entry["sha256"]

    def test_samples_cover_every_message_type(self):
        covered = {sample.msg_type for sample in golden.SAMPLES}
        assert covered == set(schema.PUB_TYPES + schema.COMMAND_TYPES)


class TestDecodeCsharpSamples:
    @pytest.mark.parametrize("name", _SAMPLE_NAMES)
    def test_csharp_sample_decodes_to_the_same_payload(self, name):
        sample = golden.sample_by_name(name)
        res = envelope.decode(_read(sample))
        assert res.is_ok, "解码 C# 样例 {0} 失败：{1}".format(sample.filename, res.error)
        env = res.value
        assert (env.v, env.type, env.seq, env.t_wall_ns) == (
            schema.SCHEMA_VERSION,
            sample.msg_type,
            sample.seq,
            sample.t_wall_ns,
        )
        assert env.payload == sample.payload

    def test_csharp_manifest_matches_files(self):
        manifest = golden.read_manifest(golden.CSHARP_DIR)
        assert manifest["schema_version"] == schema.SCHEMA_VERSION
        assert manifest["producer"] == "csharp"
        assert len(manifest["samples"]) == len(golden.SAMPLES)
        for entry in manifest["samples"]:
            with open(os.path.join(golden.CSHARP_DIR, entry["file"]), "rb") as fh:
                raw = fh.read()
            assert len(raw) == entry["bytes"]
            assert hashlib.sha256(raw).hexdigest() == entry["sha256"]

    def test_coordinates_arrive_as_float32_bin(self):
        """C# 侧必须用 bin 承载 float32 扁平数组，否则 Python 侧解出的坐标会漂移。"""
        import msgpack

        sample = golden.sample_by_name("state_instruments")
        body = msgpack.unpackb(_read(sample), raw=False)
        nodes = body["payload"]["instruments"][0]["nodes_mm"]
        assert isinstance(nodes, bytes)
        assert len(nodes) == 6 * 4
