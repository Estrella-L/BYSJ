"""启动横幅与教学声明（Req 19.4）。

`sim` 与 `launcher` 进程启动时必须输出本模块的横幅；Presentation_Client 侧的镜像实现
位于 `dotnet/CerebroVR.Core/Diagnostics/Disclaimer.cs`，两处文案保持一致。
"""

from __future__ import annotations

__all__ = ["DISCLAIMER", "PRODUCT_NAME", "build_banner", "print_banner"]

PRODUCT_NAME = "Cerebrovascular Intervention VR Simulator"

#: Req 19.4 要求在文档与启动界面明示的声明，文档（README）与横幅共用同一份文案。
DISCLAIMER = "本系统仅供教学与研究，不能替代真实临床训练与临床决策。"

_MIN_WIDTH = 40


def build_banner(runtime_mode: str = "desktop", input_source: str = "keyboard_mouse",
                 width: int = 72) -> str:
    """构造启动横幅文本，包含产品名、生效模式与输入源，以及教学声明。"""
    inner = max(int(width), _MIN_WIDTH) - 4
    lines = [
        PRODUCT_NAME,
        "runtime_mode = {0}    input_source = {1}".format(runtime_mode, input_source),
        DISCLAIMER,
    ]
    border = "+" + "-" * (inner + 2) + "+"
    body = ["| " + _fit(line, inner) + " |" for line in lines]
    return "\n".join([border] + body + [border])


def print_banner(runtime_mode: str = "desktop", input_source: str = "keyboard_mouse") -> None:
    print(build_banner(runtime_mode, input_source))


def _fit(text: str, inner: int) -> str:
    """按显示宽度截断/补齐；中日韩字符按 2 列计。"""
    out = []
    used = 0
    for ch in text:
        w = 2 if _is_wide(ch) else 1
        if used + w > inner:
            break
        out.append(ch)
        used += w
    return "".join(out) + " " * (inner - used)


def _is_wide(ch: str) -> bool:
    code = ord(ch)
    return (
        0x1100 <= code <= 0x115F
        or 0x2E80 <= code <= 0xA4CF
        or 0xAC00 <= code <= 0xD7A3
        or 0xF900 <= code <= 0xFAFF
        or 0xFE30 <= code <= 0xFE6F
        or 0xFF00 <= code <= 0xFF60
        or 0xFFE0 <= code <= 0xFFE6
    )
