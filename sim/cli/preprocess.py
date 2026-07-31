"""`python -m sim.cli.preprocess` 入口（design.md 第 1 层的 CLI 用例）。

实现在 `sim.preprocess.cli`——预处理逻辑与它的命令行外壳同属第 1 层，放在一起便于与
`mesh_validate` / `provenance` / `centerline` / `assets` 一并阅读与测试。本模块只做转发，
使 design.md 目录结构中的 `sim/cli/preprocess.py`、`pyproject.toml` 的
`cerebro-preprocess` 控制台脚本与 `python -m sim.cli.preprocess` 三种入口指向同一份实现。
"""

from __future__ import annotations

import sys

from sim.preprocess.cli import build_parser, main, run

__all__ = ["build_parser", "main", "run"]


if __name__ == "__main__":  # pragma: no cover - 手工执行入口
    sys.exit(main())
