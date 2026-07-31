"""Envelope 的 MessagePack 编解码（design.md「跨层：Message_Bus」，Req 6.1–6.3）。

线上格式是一个 MessagePack map，字段固定为：

| 字段 | 类型 | 含义 |
|---|---|---|
| `v` | int | schema 版本，两侧不一致直接拒绝 |
| `type` | str | topic / type 表中的取值 |
| `seq` | int | 每通道单调递增，订阅端据此检测丢帧（`bus_stream_gap`） |
| `t_wall_ns` | int | 发布端本机时钟，用于端到端延迟中位数（Req 6.5、14.9） |
| `payload` | map | 见 `sim/bus/schema.py` |

坐标在载荷层已量化为 float32 并以 bin 承载，因此「编码 → 解码」与原值逐字段等价
（Property 4）。所有失败以 `Result[T, SchemaError]` 返回：`message_decode_failed`
（字节串不是合法 MessagePack）、`message_version_unsupported`、`message_type_unknown`、
`message_schema_invalid`（结构或枚举越界）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, Mapping

import msgpack

from sim.bus import schema
from sim.bus.schema import SchemaError
from sim.core.result import Err, Ok, Result

__all__ = [
    "ENVELOPE_KEYS",
    "Envelope",
    "now_wall_ns",
    "encode",
    "decode",
    "encode_dict",
]

#: Envelope 的字段集合，解码时按此集合严格校验（多余或缺失字段一律拒绝）。
ENVELOPE_KEYS = ("v", "type", "seq", "t_wall_ns", "payload")


@dataclass(frozen=True)
class Envelope(object):
    """解码后的信封：`payload` 是 `sim/bus/schema.py` 中的载荷对象。"""

    v: int
    type: str
    seq: int
    t_wall_ns: int
    payload: Any

    def to_dict(self) -> Dict[str, Any]:
        return {
            "v": int(self.v),
            "type": self.type,
            "seq": int(self.seq),
            "t_wall_ns": int(self.t_wall_ns),
            "payload": self.payload.to_payload(),
        }


def now_wall_ns() -> int:
    """发布端本机墙钟（ns），供延迟统计使用。"""
    return time.time_ns()


def encode(
    msg_type: str,
    seq: int,
    payload: Any,
    t_wall_ns: int = None,
    v: int = schema.SCHEMA_VERSION,
) -> Result[bytes, SchemaError]:
    """校验并编码为 MessagePack 字节串。

    `payload` 必须是与 `msg_type` 匹配的载荷对象；枚举越界、字段缺失、seq/t_wall_ns
    非法都在此被拒绝，不会有半成品消息进入总线。
    """
    cls_res = schema.payload_class_for(msg_type)
    if cls_res.is_err:
        return Err(cls_res.error)
    expected = cls_res.value
    if not isinstance(payload, expected):
        return Err(
            SchemaError(
                code=schema.ERR_SCHEMA_INVALID,
                field="payload",
                message="type {0} 期望载荷 {1}，实际为 {2}".format(
                    msg_type, expected.__name__, type(payload).__name__
                ),
            )
        )

    header = _check_header(v, seq, now_wall_ns() if t_wall_ns is None else t_wall_ns)
    if header.is_err:
        return Err(header.error)

    valid = payload.validate()
    if valid.is_err:
        return Err(valid.error)

    body = {
        "v": header.value["v"],
        "type": msg_type,
        "seq": header.value["seq"],
        "t_wall_ns": header.value["t_wall_ns"],
        "payload": payload.to_payload(),
    }
    return Ok(msgpack.packb(body, use_bin_type=True))


def encode_dict(body: Mapping[str, Any]) -> Result[bytes, SchemaError]:
    """直接编码已成型的信封字典，供跨语言黄金样例与测试替身使用。"""
    try:
        return Ok(msgpack.packb(dict(body), use_bin_type=True))
    except (TypeError, ValueError) as exc:
        return Err(
            SchemaError(
                code=schema.ERR_SCHEMA_INVALID,
                field="payload",
                message="无法序列化：{0}".format(exc),
            )
        )


def decode(raw: bytes) -> Result[Envelope, SchemaError]:
    """解码并校验一条消息；任何不合法之处都以 `Err(SchemaError)` 返回。"""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        return Err(
            SchemaError(
                code=schema.ERR_DECODE_FAILED,
                field="raw",
                message="待解码数据必须是字节串，实际为 {0}".format(type(raw).__name__),
            )
        )
    try:
        body = msgpack.unpackb(bytes(raw), raw=False, strict_map_key=False)
    except Exception as exc:  # msgpack 的异常层次较杂，统一归为解码失败
        return Err(
            SchemaError(
                code=schema.ERR_DECODE_FAILED,
                field="raw",
                message="MessagePack 解码失败：{0}".format(exc),
            )
        )

    if not isinstance(body, dict):
        return Err(
            SchemaError(
                code=schema.ERR_DECODE_FAILED,
                field="raw",
                message="信封必须是 map，实际为 {0}".format(type(body).__name__),
            )
        )

    missing = [k for k in ENVELOPE_KEYS if k not in body]
    if missing:
        return Err(
            SchemaError(
                code=schema.ERR_SCHEMA_INVALID,
                field=missing[0],
                message="信封缺少必填字段 {0}".format(missing[0]),
            )
        )
    extra = sorted(k for k in body.keys() if k not in ENVELOPE_KEYS)
    if extra:
        return Err(
            SchemaError(
                code=schema.ERR_SCHEMA_INVALID,
                field=extra[0],
                message="信封包含未知字段 {0}".format(extra[0]),
            )
        )

    header = _check_header(body["v"], body["seq"], body["t_wall_ns"])
    if header.is_err:
        return Err(header.error)

    payload_res = schema.decode_payload(body["type"], body["payload"])
    if payload_res.is_err:
        return Err(payload_res.error)

    return Ok(
        Envelope(
            v=header.value["v"],
            type=body["type"],
            seq=header.value["seq"],
            t_wall_ns=header.value["t_wall_ns"],
            payload=payload_res.value,
        )
    )


def _check_header(v: Any, seq: Any, t_wall_ns: Any) -> Result[Dict[str, int], SchemaError]:
    if not _is_int(v):
        return Err(_hdr_err("v", "v 必须是整数，实际为 {0!r}".format(v)))
    if v != schema.SCHEMA_VERSION:
        return Err(
            SchemaError(
                code=schema.ERR_VERSION_UNSUPPORTED,
                field="v",
                message="不支持的 schema 版本 {0}，本端为 {1}".format(v, schema.SCHEMA_VERSION),
            )
        )
    for name, value in (("seq", seq), ("t_wall_ns", t_wall_ns)):
        if not _is_int(value):
            return Err(_hdr_err(name, "{0} 必须是整数，实际为 {1!r}".format(name, value)))
        if value < 0:
            return Err(_hdr_err(name, "{0} 必须非负，实际为 {1}".format(name, value)))
    return Ok({"v": int(v), "seq": int(seq), "t_wall_ns": int(t_wall_ns)})


def _hdr_err(field: str, message: str) -> SchemaError:
    return SchemaError(code=schema.ERR_SCHEMA_INVALID, field=field, message=message)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
