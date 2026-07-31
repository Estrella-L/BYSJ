"""pytest 全局夹具与 Hypothesis 配置。

属性测试规约（design.md「属性测试规约」）：每条属性至少 100 次随机迭代、不设 deadline。
迭代次数集中在 `tests.pbt_settings.MAX_EXAMPLES`（默认 100，可用环境变量
`HYPOTHESIS_MAX_EXAMPLES` 覆盖以便本地快跑）。此处注册的 `property_suite` profile 与各测试
文件里的 `@settings(max_examples=MAX_EXAMPLES, deadline=None)` 读取同一个值，保证 profile 与
装饰器口径一致，单独运行某个文件时也满足规约。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from hypothesis import HealthCheck, settings

    from tests.pbt_settings import MAX_EXAMPLES

    settings.register_profile(
        "property_suite",
        max_examples=MAX_EXAMPLES,
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow],
    )
    settings.load_profile("property_suite")
except ImportError:  # pragma: no cover - hypothesis 未安装时只跑单元测试
    pass


@pytest.fixture()
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture()
def tmp_log_dir() -> Path:
    """隔离的结构化日志目录，避免测试污染仓库根的 logs/。"""
    from sim.core import logging_setup

    logging_setup.reset_loggers()
    out = Path(tempfile.mkdtemp(prefix="cerebro-logs-"))
    try:
        yield out
    finally:
        logging_setup.reset_loggers()
        shutil.rmtree(out, ignore_errors=True)
