"""Guidewire：Instrument 抽象的具体子类之一（Req 3.4、20.2、20.5）。

本模块的全部内容就是「注册一次 + 实现 `build`」：

- `register_instrument("guidewire")` 只在这里调用一次；
- 边界条件驱动接口（`drive`）与状态发布格式（`publish_state`）**完全继承** `base.Instrument`，
  本文件不写任何推进 / 旋转累加或消息组装代码——这正是 Req 20.2 所要求的「Guidewire 与
  Catheter 共享同一份驱动接口与状态消息格式」；
- 同轴包含关系由 `InstrumentSpec.attached_parent` 声明，装配顺序由
  `sim/core/scene_builder.py` 负责（Req 20.3），本文件不感知兄弟器械。

因此新增 instrument_type 时本文件无需改动（Req 20.5）。
"""

from __future__ import annotations

from typing import Any, Optional

from sim.core.instruments.base import Instrument, SceneHandle
from sim.core.instruments.registry import register_instrument

__all__ = ["Guidewire"]


@register_instrument("guidewire")
class Guidewire(Instrument):
    """导丝：实心细长梁（`geometry_spec.inner_diameter_mm == 0`）。"""

    def build(self, scene: SceneHandle) -> None:
        """向场景申请一个节点并记下后端句柄；实际组件由物理后端创建。"""
        self._scene_node = scene.add_instrument(self.spec)
        self.mark_built()

    @property
    def scene_node(self) -> Optional[Any]:
        """`build` 得到的后端节点句柄（未构建时为 `None`）。"""
        return getattr(self, "_scene_node", None)
