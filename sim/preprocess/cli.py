"""预处理命令行入口的实现（Req 1.1、1.4、1.5、2.4；design.md 第 1 层）。

```
python -m sim.cli.preprocess --input a.stl --dataset CADA --out data/models/<model_id>
```

`sim/cli/preprocess.py` 只是这里的薄壳（保持 design.md 的 `sim/cli/` 入口目录与
`pyproject.toml` 的 `cerebro-preprocess` 控制台脚本一致），全部逻辑在本模块，便于
单元测试直接调用 `run(argv)` 而不必起子进程。

管线本身已由 `sim.preprocess.assets.build_model_assets` 串好
（读 STL → 来源合规闸门 → 网格校验 → Centerline 提取 → 命名段 → 落盘），
因此这里只负责三件外围的事：

1. **参数解析**：`--dataset` 的白名单**不在**这里复述，而是交给 `ProvenanceGate`
   判定，避免两处维护同一份白名单；非白名单取值因此以 `provenance_rejected`
   （而不是 argparse 的用法错误）收场，与 Req 19.1 的口径一致。
2. **返回码**：成功 0；每类拒绝一个固定的非零码（见 `EXIT_CODES_BY_ERROR`），
   使批处理脚本可按码分流。
3. **结构化日志**：`logs/sim-YYYYMMDD.jsonl` 里除了各层自己写的明细记录，再写一条
   带 `exit_code` 的终局记录（`code` 即错误目录中的错误码），便于按码检索一次运行的
   最终结论。

**用法错误也走同一套收场方式**：argparse 默认会自己 `print` 一段英文用法错误并直接
`sys.exit(2)`，既绕过中文提示、也绕过结构化日志，还会把内容写到真正的 `sys.stderr`
（而不是调用方传入的 `stderr`）。因此这里覆写 `ArgumentParser.error`，让它抛出
`_UsageError` 由 `run` 统一处理：中文「参数错误：…」+ `preprocess_argument_invalid`
日志 + 返回码 2。这样「缺必填参数」「取值不在枚举内」「`--label` 取值以 `-` 开头被
argparse 当成选项」这些情况与模块自己的校验口径完全一致。

取值以 `-` 开头时（例如 `--label -1=ICA_left`，负下标本身就是非法输入）argparse 会把它
当作选项名，报 `expected one argument`；想让模块自己的校验给出更具体的中文原因，用等号
形式 `--label=-1=ICA_left` 即可。两条路径的返回码与日志码相同，只是提示文案精细度不同。

**Centerline 提取失败不是失败**（Req 2.3）：网格与来源照常落盘、`segments.json` 写
`centerline_available: false`、stderr 打印中文提示，返回码仍为 **0**——模型可用，只是
`path_length_ratio` 指标不可用。若批处理需要「没有中心线就算失败」，用
`--require-centerline` 显式要求（返回 `EXIT_CENTERLINE_REQUIRED`）。

任何可预期的输入错误（文件不存在、STL 非法、目录不可写、标注非法）都以中文提示 +
非零返回码收场，**绝不把 traceback 抛给用户**（Error Handling 原则 2、4）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, Mapping, Optional, Sequence, TextIO, Tuple

from sim.core.banner import build_banner
from sim.core.logging_setup import DEFAULT_LOG_DIR, get_logger
from sim.preprocess.assets import ERR_ASSET_IO_FAILED, build_model_assets
from sim.preprocess.centerline import (
    DEFAULT_VMTK_TIMEOUT_S,
    ERR_CENTERLINE_EXTRACTION_FAILED,
    ERR_SEGMENT_ANNOTATION_INVALID,
    SEGMENT_LABELS,
    CenterlineExtractor,
)
from sim.preprocess.mesh_validate import ERR_MESH_VALIDATION_FAILED, MeshValidator
from sim.preprocess.provenance import (
    ALLOWED_SOURCES,
    ERR_PROVENANCE_REJECTED,
    ProvenanceGate,
)

__all__ = [
    "EXIT_OK",
    "EXIT_FAILED",
    "EXIT_USAGE",
    "EXIT_PROVENANCE_REJECTED",
    "EXIT_MESH_VALIDATION_FAILED",
    "EXIT_ASSET_IO_FAILED",
    "EXIT_SEGMENT_ANNOTATION_INVALID",
    "EXIT_CENTERLINE_REQUIRED",
    "EXIT_CODES_BY_ERROR",
    "ERR_ARGUMENT_INVALID",
    "INFO_COMPLETED",
    "build_parser",
    "parse_label_map",
    "load_meta_document",
    "run",
    "main",
]

#: 成功（含中心线缺失的降级成功，Req 2.3）。
EXIT_OK = 0
#: 兜底失败码：出现未登记的错误码时使用。
EXIT_FAILED = 1
#: 命令行用法错误（argparse 约定）与非法 `--label` / `--meta`。
EXIT_USAGE = 2
EXIT_PROVENANCE_REJECTED = 3
EXIT_MESH_VALIDATION_FAILED = 4
EXIT_ASSET_IO_FAILED = 5
EXIT_SEGMENT_ANNOTATION_INVALID = 6
#: 仅在显式 `--require-centerline` 时出现。
EXIT_CENTERLINE_REQUIRED = 7

#: 错误码 → 返回码。`mesh_validation_failed` 同时覆盖「STL 无法解析」与「网格不合法」，
#: 与 `mesh_io` 复用同一错误码的口径一致。
EXIT_CODES_BY_ERROR = {
    ERR_PROVENANCE_REJECTED: EXIT_PROVENANCE_REJECTED,
    ERR_MESH_VALIDATION_FAILED: EXIT_MESH_VALIDATION_FAILED,
    ERR_ASSET_IO_FAILED: EXIT_ASSET_IO_FAILED,
    ERR_SEGMENT_ANNOTATION_INVALID: EXIT_SEGMENT_ANNOTATION_INVALID,
}  # type: Dict[str, int]

#: CLI 自身的参数错误码（不进入运行时错误目录，仅出现在离线预处理日志中）。
ERR_ARGUMENT_INVALID = "preprocess_argument_invalid"

#: 成功收尾的信息性日志码（`info.` 前缀，见 `logging_setup` 约定）。
INFO_COMPLETED = "info.preprocess_completed"

#: argparse 英文用法错误 → 追加的中文提示，避免用户对着英文报错猜原因。
_USAGE_HINTS = (
    (
        "expected one argument",
        "取值缺失，或取值以 - 开头被当成了选项名；后者请改用 --选项=取值 的等号形式，"
        "例如 --label=-1=ICA_left",
    ),
    ("expected at least one argument", "取值缺失"),
    ("the following arguments are required", "缺少必填参数"),
    ("unrecognized arguments", "存在无法识别的参数"),
    ("invalid choice", "取值不在允许的枚举内"),
    ("invalid float value", "取值必须是数字"),
)


# --- 参数解析 ---------------------------------------------------------------

class _UsageError(Exception):
    """argparse 用法错误的载体：由 `_Parser.error` 抛出，`run` 统一转成返回码 2。"""

    def __init__(self, message: str, usage: str = "") -> None:
        Exception.__init__(self, message)
        self.message = message
        self.usage = usage


class _Parser(argparse.ArgumentParser):
    """把 argparse 的「自己打印 + sys.exit(2)」换成抛异常，交由 `run` 收场。"""

    def error(self, message: str) -> None:  # type: ignore[override] - 故意不返回
        raise _UsageError(str(message), self.format_usage())


def build_parser() -> argparse.ArgumentParser:
    """构造参数解析器（与 design.md 的 CLI 用例逐字对应）。"""
    parser = _Parser(
        prog="python -m sim.cli.preprocess",
        description="血管资产预处理：合规闸门 → 网格校验 → Centerline 提取 → 落盘",
        epilog="返回码：0 成功（含中心线缺失降级）／2 用法错误／3 来源不合规／"
        "4 网格校验失败／5 资产读写失败／6 命名段非法／7 缺少中心线且指定了 --require-centerline",
    )
    parser.add_argument("--input", required=True, metavar="PATH", help="输入 STL 文件路径")
    parser.add_argument(
        "--dataset",
        required=True,
        metavar="NAME",
        help="来源数据集，允许 {0}（大小写不敏感）".format("/".join(ALLOWED_SOURCES)),
    )
    parser.add_argument(
        "--out", required=True, metavar="DIR", help="输出目录，形如 data/models/<model_id>"
    )
    parser.add_argument(
        "--model-id",
        default=None,
        metavar="ID",
        help="模型标识，默认取 --out 的目录名",
    )
    parser.add_argument(
        "--declared-public",
        action="store_true",
        help="声明该几何为合成或公开数据（--dataset user_declared_public 时必需）",
    )
    parser.add_argument("--license", default=None, metavar="TEXT", help="许可证声明，写入 provenance.json")
    parser.add_argument("--notes", default=None, metavar="TEXT", help="备注，写入 provenance.json")
    parser.add_argument(
        "--meta",
        default=None,
        metavar="PATH",
        help="附加来源元数据（JSON 对象）；其字段一并参与合规扫描",
    )
    parser.add_argument(
        "--label",
        action="append",
        default=[],
        metavar="INDEX=LABEL",
        help="命名段标注，按起始采样下标给出，可重复；标签取值 {0}"
        "（取值以 - 开头时请写成 --label=-1=ICA_left）".format("/".join(SEGMENT_LABELS)),
    )
    parser.add_argument(
        "--stl-format",
        choices=("ascii", "binary"),
        default="ascii",
        help="落盘 mesh.stl 的格式，默认 ascii（可读、便于版本管理）",
    )
    parser.add_argument(
        "--seed-selector",
        default="openprofiles",
        metavar="NAME",
        help="vmtkcenterlines 的种子选择方式，默认 openprofiles（无 GUI）",
    )
    parser.add_argument(
        "--vmtk-timeout-s",
        type=float,
        default=DEFAULT_VMTK_TIMEOUT_S,
        metavar="SECONDS",
        help="单次 VMTK 调用超时，默认 {0:.0f}".format(DEFAULT_VMTK_TIMEOUT_S),
    )
    parser.add_argument(
        "--skip-centerline",
        action="store_true",
        help="跳过 Centerline 提取，直接按 centerline_available: false 落盘",
    )
    parser.add_argument(
        "--require-centerline",
        action="store_true",
        help="要求中心线必须提取成功，否则以返回码 {0} 收场".format(EXIT_CENTERLINE_REQUIRED),
    )
    parser.add_argument(
        "--no-self-intersection-check",
        action="store_true",
        help="跳过自相交检测（大网格调试用；其余三类判据仍生效）",
    )
    parser.add_argument("--log-dir", default=DEFAULT_LOG_DIR, metavar="DIR", help="结构化日志目录")
    parser.add_argument("--no-banner", action="store_true", help="不打印启动横幅")
    parser.add_argument("--json", action="store_true", help="以 JSON 形式向 stdout 输出运行结果")
    return parser


def parse_label_map(values: Sequence[str]) -> Tuple[Optional[Dict[int, str]], str]:
    """解析 `--label INDEX=LABEL`；失败返回 `(None, 中文原因)`。

    这里只做**形式**校验（可解析为 `下标=标签`、下标非负、不重复）；标签取值域与父子
    关系的无环性由 `centerline.validate_segments` 判定，不在 CLI 里重复实现。
    """
    mapping = {}  # type: Dict[int, str]
    for raw in values:
        text = str(raw)
        if "=" not in text:
            return None, "--label 需要 INDEX=LABEL 形式，实际为 {0!r}".format(text)
        index_text, label = text.split("=", 1)
        try:
            index = int(index_text.strip())
        except ValueError:
            return None, "--label 的起始下标必须是整数，实际为 {0!r}".format(index_text.strip())
        if index < 0:
            return None, "--label 的起始下标必须非负，实际为 {0}".format(index)
        if index in mapping:
            return None, "--label 的起始下标 {0} 被重复指定".format(index)
        if not label.strip():
            return None, "--label 的标签不能为空（下标 {0}）".format(index)
        mapping[index] = label.strip()
    return mapping, ""


def load_meta_document(path: Optional[str]) -> Tuple[Optional[Dict[str, Any]], str]:
    """读取 `--meta` 指向的 JSON 对象；失败返回 `(None, 中文原因)`。"""
    if not path:
        return {}, ""
    if not os.path.isfile(path):
        return None, "找不到 --meta 文件 {0}".format(path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            document = json.load(fh)
    except OSError as exc:
        return None, "无法读取 --meta 文件 {0}：{1}".format(path, exc)
    except ValueError as exc:
        return None, "--meta 文件 {0} 不是合法 JSON：{1}".format(path, exc)
    if not isinstance(document, Mapping):
        return None, "--meta 文件 {0} 的顶层必须是 JSON 对象".format(path)
    return dict(document), ""


# --- 主流程 -----------------------------------------------------------------

def run(
    argv: Optional[Sequence[str]] = None,
    logger: Optional[Any] = None,
    extractor: Optional[Any] = None,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    """执行一次预处理，返回进程返回码。

    `logger` / `extractor` 可注入：单元测试借此在没有 VMTK 的环境里覆盖成功路径，并把
    日志写到临时目录。
    """
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr

    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:  # --help / --version：argparse 正常退出
        return int(exc.code or EXIT_OK)
    except _UsageError as exc:
        # 用法错误也要中文提示 + 结构化日志（此时还没解析出 --log-dir，只能从 argv 里捞）。
        usage_log = logger if logger is not None else get_logger("sim", _log_dir_from_argv(argv))
        return _fail_arguments(_usage_reason(exc.message), usage_log, err, usage=exc.usage)

    if not args.no_banner:
        # Req 19.4：启动即明示「仅供教学与研究」。
        print(build_banner(runtime_mode="preprocess", input_source="cli"), file=out)

    log = logger if logger is not None else get_logger("sim", args.log_dir)
    model_id = args.model_id or os.path.basename(os.path.normpath(args.out)) or "model"

    label_map, reason = parse_label_map(args.label)
    if label_map is None:
        return _fail_arguments(reason, log, err)
    meta_document, reason = load_meta_document(args.meta)
    if meta_document is None:
        return _fail_arguments(reason, log, err)

    provenance = _provenance_document(args, meta_document)
    log.info(
        "info.preprocess_started",
        input=args.input,
        out=args.out,
        model_id=model_id,
        dataset=args.dataset,
    )

    result = build_model_assets(
        args.input,
        args.out,
        model_id,
        provenance=provenance,
        extractor=_extractor(args, extractor),
        label_map=label_map or None,
        validator=MeshValidator(check_self_intersection=not args.no_self_intersection_check),
        gate=ProvenanceGate(),
        binary_stl=(args.stl_format == "binary"),
        logger=log,
    )

    if result.is_err:
        error = result.error
        code = str(getattr(error, "code", "") or ERR_ASSET_IO_FAILED)
        exit_code = EXIT_CODES_BY_ERROR.get(code, EXIT_FAILED)
        message = str(getattr(error, "message", "") or code)
        context = _context_of(error)
        log.error(
            code,
            message=message,
            exit_code=exit_code,
            input=args.input,
            out=args.out,
            model_id=model_id,
            **context
        )
        print("预处理失败：{0}".format(message), file=err)
        if args.json:
            print(
                _dump_json(
                    {
                        "ok": False,
                        "model_id": model_id,
                        "error_code": code,
                        "message": message,
                        "exit_code": exit_code,
                        "context": context,
                    }
                ),
                file=out,
            )
        return exit_code

    written = result.value
    summary = written.as_dict()
    if written.centerline_available:
        log.info(
            INFO_COMPLETED,
            model_id=written.model_id,
            model_dir=written.paths.model_dir,
            centerline_available=True,
            exit_code=EXIT_OK,
        )
        print(
            "预处理完成：{0} → {1}".format(written.model_id, written.paths.model_dir),
            file=out,
        )
        exit_code = EXIT_OK
    else:
        exit_code = EXIT_CENTERLINE_REQUIRED if args.require_centerline else EXIT_OK
        record = log.error if args.require_centerline else log.warning
        record(
            ERR_CENTERLINE_EXTRACTION_FAILED,
            message=written.message,
            model_id=written.model_id,
            model_dir=written.paths.model_dir,
            centerline_available=False,
            exit_code=exit_code,
        )
        print(
            "预处理完成（降级）：{0} → {1}".format(written.model_id, written.paths.model_dir),
            file=out,
        )
        print(written.message, file=err)
    summary["ok"] = True
    summary["exit_code"] = exit_code
    if args.json:
        print(_dump_json(summary), file=out)
    return exit_code


def main(argv: Optional[Sequence[str]] = None) -> int:
    """控制台入口：`cerebro-preprocess` 与 `python -m sim.cli.preprocess` 都走这里。"""
    return run(argv)


# --- 内部 -------------------------------------------------------------------

def _extractor(args: argparse.Namespace, injected: Optional[Any]) -> Any:
    """选择中心线提取器：注入优先，`--skip-centerline` 次之，否则真调 VMTK。"""
    if args.skip_centerline:
        return _SkippedExtractor()
    if injected is not None:
        return injected
    return CenterlineExtractor(
        seed_selector=args.seed_selector or None, timeout_s=args.vmtk_timeout_s
    )


class _SkippedExtractor(object):
    """`--skip-centerline` 的显式旁路：直接沿降级路径落盘（Req 2.3）。"""

    def extract(self, mesh_path: str, logger: Optional[Any] = None) -> Any:
        from sim.core.result import Err
        from sim.preprocess.centerline import ExtractionError

        error = ExtractionError(
            reason="skipped_by_request", detail="用户以 --skip-centerline 跳过中心线提取"
        )
        if logger is not None:
            logger.warning(error.code, message=error.message, **error.as_context())
        return Err(error)


def _provenance_document(
    args: argparse.Namespace, meta_document: Mapping[str, Any]
) -> Dict[str, Any]:
    """把 `--dataset` / `--license` / `--notes` / `--declared-public` 叠加到 `--meta` 之上。

    命令行显式给出的字段优先；`--meta` 里的其余字段原样保留，正是它们要参与
    `ProvenanceGate` 的临床痕迹扫描（Req 19.2）。
    """
    document = dict(meta_document)
    document["source"] = args.dataset
    if args.license is not None:
        document["license"] = args.license
    if args.notes is not None:
        document["notes"] = args.notes
    if args.declared_public:
        document["declared_public"] = True
    return document


def _fail_arguments(reason: str, log: Any, err: TextIO, usage: str = "") -> int:
    log.error(ERR_ARGUMENT_INVALID, message=reason, exit_code=EXIT_USAGE)
    print("参数错误：{0}".format(reason), file=err)
    if usage:
        print(usage.rstrip(), file=err)  # argparse 不再自己打印，用法摘要由我们补上
    return EXIT_USAGE


def _usage_reason(message: str) -> str:
    """把 argparse 的英文用法错误补上中文提示（原文保留，便于检索 argparse 行为）。"""
    text = " ".join(str(message).split()) or "命令行参数不合法"
    for needle, hint in _USAGE_HINTS:
        if needle in text:
            return "{0}（{1}）".format(text, hint)
    return text


def _log_dir_from_argv(argv: Optional[Sequence[str]]) -> str:
    """用法错误发生在解析成功之前，只能自己从 argv 里取 `--log-dir`。"""
    tokens = list(argv) if argv is not None else list(sys.argv[1:])
    for index, token in enumerate(tokens):
        if token == "--log-dir" and index + 1 < len(tokens):
            return tokens[index + 1]
        if token.startswith("--log-dir="):
            return token.split("=", 1)[1]
    return DEFAULT_LOG_DIR


def _context_of(error: Any) -> Dict[str, Any]:
    getter = getattr(error, "as_context", None)
    if callable(getter):
        try:
            return dict(getter())
        except Exception:  # noqa: BLE001 - 日志上下文不应影响返回码
            return {}
    return {}


def _dump_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


if __name__ == "__main__":  # pragma: no cover - 手工执行入口
    sys.exit(main())
