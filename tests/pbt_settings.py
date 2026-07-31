"""属性测试（PBT）迭代次数的集中开关。

默认 100 次以满足 design.md 的属性测试规约（每条属性至少 100 次随机迭代）；
本地想跑快时用环境变量 `HYPOTHESIS_MAX_EXAMPLES=10` 覆盖，例如：

    HYPOTHESIS_MAX_EXAMPLES=10 python -m pytest tests -q

环境变量取值非整数或小于 1 时静默回退到 100，避免误配置把规约降级掉。
"""

from __future__ import annotations

import os

#: 规约要求的默认迭代次数，不要下调。
DEFAULT_MAX_EXAMPLES = 100

#: 环境变量名；仅用于本地快速回归，CI 应保持默认值。
ENV_VAR = "HYPOTHESIS_MAX_EXAMPLES"


def _resolve_max_examples() -> int:
    raw = os.environ.get(ENV_VAR)
    if raw is None:
        return DEFAULT_MAX_EXAMPLES
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_MAX_EXAMPLES
    if value < 1:
        return DEFAULT_MAX_EXAMPLES
    return value


MAX_EXAMPLES = _resolve_max_examples()

__all__ = ["DEFAULT_MAX_EXAMPLES", "ENV_VAR", "MAX_EXAMPLES"]
