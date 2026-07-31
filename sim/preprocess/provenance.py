"""来源合规闸门（Req 19.1、19.2；design.md `ProvenanceGate`）。

只有两种模型允许进入系统：来自公开数据集（CADA / IntrA / IXI）的几何，或用户明确声明为
合成 / 公开的几何。任何伴随元数据只要出现医院、患者标识、PHI（protected health
information）或「未脱敏」痕迹，就按合规要求拒绝加载，即使 `source` 字段写着白名单里的
名字——字段是自述的，标记是证据，证据优先。

判定顺序与理由：

1. `clinical_marker`：先扫描整份元数据（键名与字符串值，递归进入嵌套 dict/list）。哪怕
   声明为 CADA，只要带 `hospital` / `patient_id` / `phi` 这类痕迹就拒绝（Req 19.2）。
2. `source_not_allowed`：`source` 不在白名单（大小写不敏感匹配到规范名）→ 拒绝（Req 19.1）。
3. `declaration_missing`：`source` 为 `user_declared_public` 时必须同时 `declared_public:
   true`，否则「用户明确声明公开」这一前提不成立。

失败以 `Result` 返回（Error Handling 原则 2），错误对象携带错误目录中的
`provenance_rejected` 与中文提示「该模型来源不符合本系统的数据合规要求」。本模块只依赖
标准库，可在没有 trimesh / VTK / VMTK 的环境中导入与测试。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from sim.core.result import Err, Ok, Result

__all__ = [
    "ERR_PROVENANCE_REJECTED",
    "ALLOWED_SOURCES",
    "PUBLIC_DATASETS",
    "CLINICAL_MARKER_PATTERNS",
    "DEIDENTIFICATION_FLAGS",
    "REASON_LABELS",
    "ProvenanceMeta",
    "ComplianceError",
    "ProvenanceGate",
    "check_provenance",
]

#: 错误目录中的错误码（design.md「错误目录」）。
ERR_PROVENANCE_REJECTED = "provenance_rejected"

#: 白名单规范名（design.md `ProvenanceGate.ALLOWED`）。
ALLOWED_SOURCES = ("CADA", "IntrA", "IXI", "synthetic", "user_declared_public")

#: 受支持的公开数据集（Req 1.4）。
PUBLIC_DATASETS = ("CADA", "IntrA", "IXI")

#: 临床 / 可识别痕迹的正则族：marker 名 -> 匹配模式（对键名与字符串值都生效）。
#: `phi` 用词边界匹配，避免把 "philips"、"morphing" 之类的无关词判成 PHI。
CLINICAL_MARKER_PATTERNS = {
    "hospital": (r"hospital", r"医院", r"clinic\b", r"临床数据"),
    "patient_id": (
        r"patient[\s_\-]*id",
        r"patient[\s_\-]*name",
        r"\bmrn\b",
        r"\baccession\b",
        r"患者",
        r"病人",
    ),
    "phi": (r"\bphi\b", r"protected\s+health\s+information", r"未脱敏", r"not\s+de[\s_\-]*identified"),
}

#: 声明「已脱敏 / 已匿名」的键名；取值为假即视为未脱敏临床数据（Req 19.2）。
DEIDENTIFICATION_FLAGS = ("deidentified", "de_identified", "anonymized", "anonymised")

#: 拒绝理由的中文标签，拼进用户可见提示。
REASON_LABELS = {
    "clinical_marker": "元数据含医院或未脱敏临床数据标记",
    "source_not_allowed": "来源不在允许的公开数据集白名单内",
    "declaration_missing": "缺少用户对公开来源的明确声明",
}

_EMPTY_MAPPING = MappingProxyType({})  # type: Mapping[str, Any]

_COMPILED_MARKERS = dict(
    (marker, tuple(re.compile(pattern, re.IGNORECASE) for pattern in patterns))
    for marker, patterns in CLINICAL_MARKER_PATTERNS.items()
)


@dataclass(frozen=True)
class ProvenanceMeta(object):
    """`provenance.json` 的内存表示（design.md「资产文件格式」）。

    `extra` 保留元数据中的其余字段**原样**，因为合规扫描恰恰要看这些「多出来的」字段
    （如 `institution: "XX 医院"`、`patient_id: "P-001"`）。
    """

    source: str = ""
    license: str = ""
    declared_public: bool = False
    notes: str = ""
    extra: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "source", str(self.source or "").strip())
        object.__setattr__(self, "license", str(self.license or ""))
        object.__setattr__(self, "declared_public", bool(self.declared_public))
        object.__setattr__(self, "notes", str(self.notes or ""))
        object.__setattr__(self, "extra", MappingProxyType(dict(self.extra or {})))

    @classmethod
    def from_mapping(cls, mapping: Optional[Mapping[str, Any]]) -> "ProvenanceMeta":
        """从 `provenance.json` 解析出的字典构造；已知字段取出，其余落入 `extra`。"""
        data = dict(mapping or {})
        known = {}  # type: Dict[str, Any]
        for name in ("source", "license", "declared_public", "notes"):
            if name in data:
                known[name] = data.pop(name)
        return cls(extra=data, **known)

    def as_dict(self) -> Dict[str, Any]:
        """回到可 JSON 序列化的字典（往返落盘用）。"""
        out = {
            "source": self.source,
            "license": self.license,
            "declared_public": self.declared_public,
            "notes": self.notes,
        }  # type: Dict[str, Any]
        out.update(dict(self.extra))
        return out

    def scannable_fields(self) -> Dict[str, Any]:
        """参与合规扫描的字段全集（含 `extra` 的嵌套结构）。"""
        fields = {"source": self.source, "license": self.license, "notes": self.notes}
        fields.update(dict(self.extra))
        return fields


@dataclass(frozen=True)
class ComplianceError(object):
    """来源合规拒绝的错误对象；`code` 固定为 `provenance_rejected`。"""

    reason: str
    detail: str = ""
    markers: Tuple[str, ...] = ()
    source: str = ""
    code: str = ERR_PROVENANCE_REJECTED

    def __post_init__(self) -> None:
        object.__setattr__(self, "markers", tuple(self.markers))

    @property
    def message(self) -> str:
        """中文用户可见提示（design.md「错误目录」）。"""
        label = REASON_LABELS.get(self.reason, self.reason)
        suffix = "：{0}".format(self.detail) if self.detail else ""
        return "该模型来源不符合本系统的数据合规要求（{0}{1}）".format(label, suffix)

    def as_context(self) -> Dict[str, Any]:
        return {
            "reason": self.reason,
            "detail": self.detail,
            "markers": list(self.markers),
            "source": self.source,
        }

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}".format(self.code, self.message)


class ProvenanceGate(object):
    """来源白名单 + 临床痕迹闸门（design.md `ProvenanceGate`）。

    参数：

    - `allowed`：白名单规范名集合，默认 `ALLOWED_SOURCES`。
    - `require_declaration`：`user_declared_public` 是否必须伴随 `declared_public: true`。
    """

    ALLOWED = frozenset(ALLOWED_SOURCES)

    def __init__(
        self,
        allowed: Optional[Iterable[str]] = None,
        require_declaration: bool = True,
    ) -> None:
        names = tuple(allowed) if allowed is not None else ALLOWED_SOURCES
        if not names:
            raise ValueError("白名单不能为空")
        self.allowed = frozenset(names)
        #: 大小写不敏感的「自述名 -> 规范名」映射（CADA / cada / Cada 同义）。
        self._canonical = dict((name.lower(), name) for name in names)
        self.require_declaration = bool(require_declaration)

    # --- 公共接口 -----------------------------------------------------------

    def canonical_source(self, source: str) -> Optional[str]:
        """把自述来源规范化为白名单里的名字；不在白名单时返回 `None`。"""
        return self._canonical.get(str(source or "").strip().lower())

    def check(
        self, meta: ProvenanceMeta, logger: Optional[Any] = None
    ) -> Result[None, ComplianceError]:
        """通过返回 `Ok(None)`，否则 `Err(ComplianceError)`。

        传入 `logger`（`sim.core.logging_setup.JsonlLogger`）时，拒绝路径写一条
        `provenance_rejected` 的结构化错误日志。
        """
        error = self._first_violation(meta)
        if error is None:
            return Ok(None)
        if logger is not None:
            logger.error(error.code, message=error.message, **error.as_context())
        return Err(error)

    def check_mapping(
        self, mapping: Optional[Mapping[str, Any]], logger: Optional[Any] = None
    ) -> Result[None, ComplianceError]:
        """便捷入口：直接对 `provenance.json` 解析出的字典做闸门判定。"""
        return self.check(ProvenanceMeta.from_mapping(mapping), logger=logger)

    def markers_in(self, meta: ProvenanceMeta) -> List[str]:
        """列出命中的临床痕迹，形如 `hospital@institution`（marker@字段路径）。"""
        hits = []  # type: List[str]
        for path, value in _walk(meta.scannable_fields()):
            hits.extend(_markers_in_text(path))
            if isinstance(value, str):
                hits.extend("{0}@{1}".format(marker, path) for marker in _matched_markers(value))
            elif _is_negative_deidentification(path, value):
                hits.append("phi@{0}".format(path))
        return sorted(set(hits))

    # --- 内部实现 -----------------------------------------------------------

    def _first_violation(self, meta: ProvenanceMeta) -> Optional[ComplianceError]:
        markers = self.markers_in(meta)
        if markers:
            return ComplianceError(
                reason="clinical_marker",
                detail="命中标记 {0}".format("、".join(markers)),
                markers=tuple(markers),
                source=meta.source,
            )
        canonical = self.canonical_source(meta.source)
        if canonical is None:
            return ComplianceError(
                reason="source_not_allowed",
                detail="source={0!r}，允许取值 {1}".format(
                    meta.source, "/".join(sorted(self.allowed))
                ),
                source=meta.source,
            )
        if (
            self.require_declaration
            and canonical == "user_declared_public"
            and not meta.declared_public
        ):
            return ComplianceError(
                reason="declaration_missing",
                detail="source=user_declared_public 时必须同时声明 declared_public=true",
                source=meta.source,
            )
        return None


def check_provenance(
    meta: ProvenanceMeta,
    gate: Optional[ProvenanceGate] = None,
    logger: Optional[Any] = None,
) -> Result[None, ComplianceError]:
    """用默认白名单做一次闸门判定的模块级便捷函数。"""
    return (gate or ProvenanceGate()).check(meta, logger=logger)


# --- 元数据扫描 -------------------------------------------------------------

def _walk(value: Any, prefix: str = ""):
    """深度优先遍历元数据，产出（字段路径, 叶子值）。"""
    if isinstance(value, Mapping):
        for key in value:
            path = "{0}.{1}".format(prefix, key) if prefix else str(key)
            for item in _walk(value[key], path):
                yield item
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        for index, item in enumerate(value):
            path = "{0}[{1}]".format(prefix, index)
            for sub in _walk(item, path):
                yield sub
        return
    yield prefix, value


def _matched_markers(text: str) -> List[str]:
    return [
        marker
        for marker, patterns in _COMPILED_MARKERS.items()
        if any(pattern.search(text) for pattern in patterns)
    ]


def _markers_in_text(path: str) -> List[str]:
    """键名本身就是证据：`patient_id: ""` 也算命中。"""
    return ["{0}@{1}".format(marker, path) for marker in _matched_markers(path)]


def _is_negative_deidentification(path: str, value: Any) -> bool:
    """`deidentified: false` / `anonymized: 0` 等于自述「未脱敏」。"""
    leaf = path.split(".")[-1].split("[")[0].lower()
    if leaf not in DEIDENTIFICATION_FLAGS:
        return False
    return value is False or value == 0
