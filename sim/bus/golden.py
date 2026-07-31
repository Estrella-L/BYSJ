"""跨语言黄金样例：Python 侧的规范样例集与生成 CLI（任务 2.3，Req 6.1、6.3）。

两侧各自把**同一组逻辑取值**编码成 MessagePack 字节串落盘，再由对侧解码并逐字段比对：

    tests/golden/bus/python/   ← 本模块生成，由 C# 的 GoldenSampleTests 解码
    tests/golden/bus/csharp/   ← C# 的 GoldenSampleTests.Regenerate… 生成，由
                                 tests/unit/test_bus_golden_samples.py 解码

任何一侧改了字段名、字段类型、枚举取值或坐标的线上表示（float32 bin ↔ 数组），跨向解码
就会失败，schema 漂移因此在 CI 里立刻暴露，而不是等到两个进程真的连起来。

样例字节是**签入仓库的固定资产**：测试只读取它们，不在测试期调用另一门语言的运行时。
需要刷新时显式执行：

    python -m sim.bus.golden                      # 写 tests/golden/bus/python
    python -m sim.bus.golden --out <dir>          # 写到别处（供比对）
    python -m sim.bus.golden --check              # 只校验磁盘上的样例是否与当前 schema 一致

取值选择上，坐标只用 float32 可精确表示的数（如 1.5、-2.25、3.125），标量只用简单十进制，
使「量化 → 编码 → 解码」在两侧都是逐位相同的结果。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from sim.bus import envelope, schema

__all__ = [
    "MANIFEST_NAME",
    "GOLDEN_ROOT",
    "PYTHON_DIR",
    "CSHARP_DIR",
    "GoldenSample",
    "SAMPLES",
    "sample_by_name",
    "encode_sample",
    "write_samples",
    "read_manifest",
    "check_samples",
    "main",
]

#: 每个方向的样例目录下都有一份清单，记录 type / seq / t_wall_ns / sha256。
MANIFEST_NAME = "manifest.json"

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GOLDEN_ROOT = os.path.join(_REPO_ROOT, "tests", "golden", "bus")
PYTHON_DIR = os.path.join(GOLDEN_ROOT, "python")
CSHARP_DIR = os.path.join(GOLDEN_ROOT, "csharp")


@dataclass(frozen=True)
class GoldenSample(object):
    """一条黄金样例：文件名 + 信封头 + 载荷对象。"""

    name: str
    msg_type: str
    seq: int
    t_wall_ns: int
    payload: Any

    @property
    def filename(self) -> str:
        return "{0}.msgpack".format(self.name)


def _metrics(path_length_ratio: Optional[float]) -> schema.MetricsSnapshot:
    return schema.MetricsSnapshot(
        procedure_time_s=42.5,
        fluoroscopy_time_s=12.25,
        contrast_volume_ml=15.0,
        wall_contact_events=4,
        cumulative_force_ns=1.75,
        path_length_ratio=path_length_ratio,
        cannulation_attempts=2,
    )


#: 覆盖 topic/type 表的全部 13 种消息（`state.contacts` 另有空集变体，`session.summary`
#: 覆盖 `path_length_ratio` 为空的降级分支）。
SAMPLES = (
    GoldenSample(
        name="state_instruments",
        msg_type=schema.MessageType.STATE_INSTRUMENTS,
        seq=7,
        t_wall_ns=1_700_000_000_000_000_000,
        payload=schema.InstrumentStateFrame(
            t_sim=0.25,
            instruments=(
                schema.InstrumentState(
                    instrument_id="gw_1",
                    instrument_type="guidewire",
                    nodes_mm=(0.0, 0.0, 0.0, 1.5, -2.25, 3.125),
                    tip_index=1,
                    insertion_mm=12.5,
                ),
                schema.InstrumentState(
                    instrument_id="cath_1",
                    instrument_type="catheter",
                    nodes_mm=(-0.75, 4.5, 0.0),
                    tip_index=0,
                    insertion_mm=5.0,
                ),
            ),
        ),
    ),
    GoldenSample(
        name="state_contacts",
        msg_type=schema.MessageType.STATE_CONTACTS,
        seq=3,
        t_wall_ns=1_700_000_000_000_000_001,
        payload=schema.WallContactBatch(
            contacts=(
                schema.WallContactEvent(
                    t_sim=0.5,
                    instrument_id="gw_1",
                    node_index=12,
                    position_mm=(1.5, 2.25, -3.125),
                    normal=(0.0, 0.0, 1.0),
                    force_n=0.375,
                ),
            )
        ),
    ),
    GoldenSample(
        name="state_contacts_empty",
        msg_type=schema.MessageType.STATE_CONTACTS,
        seq=4,
        t_wall_ns=1_700_000_000_000_000_002,
        payload=schema.WallContactBatch(contacts=()),
    ),
    GoldenSample(
        name="state_deployment",
        msg_type=schema.MessageType.STATE_DEPLOYMENT,
        seq=1,
        t_wall_ns=1_700_000_000_000_000_003,
        payload=schema.DeploymentEvent(
            instrument_id="coil_1",
            deployment_kind="release",
            trigger_time=3.5,
            parameters={"length_mm": 20.0, "label": "distal"},
        ),
    ),
    GoldenSample(
        name="diag_simulation",
        msg_type=schema.MessageType.DIAG_SIMULATION,
        seq=99,
        t_wall_ns=1_700_000_000_000_000_004,
        payload=schema.SimulationDiagnostics(
            t_sim=1.0,
            physics_hz=60.0,
            tick_ms_median=15.0,
            tick_ms_max=22.5,
            active_contacts=4,
            skipped_ticks=1,
            degrade_level=2,
        ),
    ),
    GoldenSample(
        name="diag_alert",
        msg_type=schema.MessageType.DIAG_ALERT,
        seq=2,
        t_wall_ns=1_700_000_000_000_000_005,
        payload=schema.DiagnosticAlert(
            code="solver_overload",
            severity="warning",
            message="接触约束过多，已降低求解精度",
            context={"active_contacts": 40.0, "topic": "state.contacts"},
        ),
    ),
    GoldenSample(
        name="session_state",
        msg_type=schema.MessageType.SESSION_STATE,
        seq=11,
        t_wall_ns=1_700_000_000_000_000_006,
        payload=schema.SessionStateSnapshot(
            session_id="s-2024-0001",
            task_id="MCA_M1_cannulation",
            state="running",
            elapsed_s=42.5,
            metrics=_metrics(1.25),
        ),
    ),
    GoldenSample(
        name="session_summary",
        msg_type=schema.MessageType.SESSION_SUMMARY,
        seq=1,
        t_wall_ns=1_700_000_000_000_000_007,
        payload=schema.SessionSummary(
            session_id="s-2024-0001",
            task_id="MCA_M1_cannulation",
            started_at="2024-01-01T09:00:00+08:00",
            ended_at="2024-01-01T09:05:00+08:00",
            termination_reason="success",
            runtime_mode="desktop",
            input_source="keyboard_mouse",
            success=True,
            trainee_alias="trainee-07",
            metrics=_metrics(None),
            metrics_extensions_json=None,
        ),
    ),
    GoldenSample(
        name="command_insertion",
        msg_type=schema.MessageType.INSERTION,
        seq=5,
        t_wall_ns=1_700_000_000_000_000_008,
        payload=schema.InsertionEvent(
            device_id="gw_1",
            source_id="keyboard_mouse",
            dz=1.5,
            dtheta=-2.5,
            timestamp=9.75,
        ),
    ),
    GoldenSample(
        name="command_deployment",
        msg_type=schema.MessageType.DEPLOYMENT,
        seq=0,
        t_wall_ns=1_700_000_000_000_000_009,
        payload=schema.DeploymentEvent(
            instrument_id="cath_1",
            deployment_kind="expand",
            trigger_time=2.0,
            parameters={},
        ),
    ),
    GoldenSample(
        name="command_fluoroscopy",
        msg_type=schema.MessageType.FLUOROSCOPY,
        seq=6,
        t_wall_ns=1_700_000_000_000_000_010,
        payload=schema.FluoroscopyCommand(state="on"),
    ),
    GoldenSample(
        name="command_contrast",
        msg_type=schema.MessageType.CONTRAST,
        seq=7,
        t_wall_ns=1_700_000_000_000_000_011,
        payload=schema.ContrastCommand(volume_ml=5.0),
    ),
    GoldenSample(
        name="command_session",
        msg_type=schema.MessageType.SESSION,
        seq=8,
        t_wall_ns=1_700_000_000_000_000_012,
        payload=schema.SessionCommand(
            action="start", task_id="MCA_M1_cannulation", trainee_alias="trainee-07"
        ),
    ),
    GoldenSample(
        name="command_recovery",
        msg_type=schema.MessageType.RECOVERY,
        seq=9,
        t_wall_ns=1_700_000_000_000_000_013,
        payload=schema.RecoveryCommand(action="restore_snapshot"),
    ),
)


def sample_by_name(name: str) -> GoldenSample:
    """按文件名（不含扩展名）取样例定义；未知名字抛 `KeyError`。"""
    for sample in SAMPLES:
        if sample.name == name:
            return sample
    raise KeyError("未知黄金样例：{0}".format(name))


def encode_sample(sample: GoldenSample) -> bytes:
    """按样例定义编码；载荷非法时直接抛错（样例集本身必须始终合法）。"""
    res = envelope.encode(
        sample.msg_type, sample.seq, sample.payload, t_wall_ns=sample.t_wall_ns
    )
    if res.is_err:
        raise ValueError("黄金样例 {0} 编码失败：{1}".format(sample.name, res.error))
    return res.value


def _manifest_entry(sample: GoldenSample, raw: bytes) -> Dict[str, Any]:
    return {
        "name": sample.name,
        "file": sample.filename,
        "type": sample.msg_type,
        "seq": sample.seq,
        "t_wall_ns": sample.t_wall_ns,
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def build_manifest(producer: str = "python") -> Tuple[Dict[str, Any], Dict[str, bytes]]:
    """生成清单与各样例字节；不触碰磁盘，便于 `--check` 与测试复用。"""
    payloads = {}  # type: Dict[str, bytes]
    entries = []  # type: List[Dict[str, Any]]
    for sample in SAMPLES:
        raw = encode_sample(sample)
        payloads[sample.filename] = raw
        entries.append(_manifest_entry(sample, raw))
    manifest = {
        "schema_version": schema.SCHEMA_VERSION,
        "producer": producer,
        "regenerate": "python -m sim.bus.golden",
        "samples": entries,
    }
    return manifest, payloads


def write_samples(out_dir: str = PYTHON_DIR) -> Dict[str, Any]:
    """把样例与清单写入 `out_dir`（目录不存在则创建），返回清单。"""
    manifest, payloads = build_manifest()
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir, exist_ok=True)
    for filename, raw in payloads.items():
        with open(os.path.join(out_dir, filename), "wb") as fh:
            fh.write(raw)
    with open(os.path.join(out_dir, MANIFEST_NAME), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2, sort_keys=False)
        fh.write("\n")
    return manifest


def read_manifest(sample_dir: str) -> Dict[str, Any]:
    """读取某个方向的样例清单。"""
    with open(os.path.join(sample_dir, MANIFEST_NAME), "r", encoding="utf-8") as fh:
        return json.load(fh)


def check_samples(sample_dir: str = PYTHON_DIR) -> List[str]:
    """比对磁盘样例与当前 schema 生成的字节，返回不一致项的说明（空列表即一致）。"""
    manifest, payloads = build_manifest()
    problems = []  # type: List[str]
    for entry in manifest["samples"]:
        path = os.path.join(sample_dir, entry["file"])
        if not os.path.isfile(path):
            problems.append("缺少样例文件 {0}".format(entry["file"]))
            continue
        with open(path, "rb") as fh:
            on_disk = fh.read()
        if on_disk != payloads[entry["file"]]:
            problems.append(
                "{0} 与当前 schema 不一致（磁盘 {1} 字节，当前 {2} 字节）".format(
                    entry["file"], len(on_disk), len(payloads[entry["file"]])
                )
            )
    return problems


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="生成/校验 Python 侧跨语言黄金样例")
    parser.add_argument("--out", default=PYTHON_DIR, help="输出目录（默认 tests/golden/bus/python）")
    parser.add_argument(
        "--check", action="store_true", help="只校验磁盘样例是否与当前 schema 一致，不写文件"
    )
    args = parser.parse_args(argv)

    if args.check:
        problems = check_samples(args.out)
        for line in problems:
            print("不一致：{0}".format(line))
        if problems:
            print("共 {0} 项不一致，请执行 python -m sim.bus.golden 刷新".format(len(problems)))
            return 1
        print("{0} 个样例与当前 schema 一致".format(len(SAMPLES)))
        return 0

    manifest = write_samples(args.out)
    print("已写入 {0} 个样例到 {1}".format(len(manifest["samples"]), args.out))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI 入口
    raise SystemExit(main())
