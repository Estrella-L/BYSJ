"""Catheter：Instrument 抽象的具体子类之一（Req 3.4、20.2、20.5）。

与 `guidewire.py` 严格对称：只调用一次 `register_instrument("catheter")` 并实现 `build`。
`drive` / `publish_state` / `on_deployment` 一律继承 `base.Instrument`，导管与导丝因此共享
同一份边界条件驱动接口与状态消息格式（Req 20.2），本文件不含任何重复的驱动或消息组装逻辑。

导管作为导丝的同轴外套时，导丝的 `attached_parent` 指向本器械的 `instrument_id`；
「谁在谁内」的拓扑校验与构建次序由 `sim/core/scene_builder.py` 统一处理（Req 3.4、20.3）。
"""

from __future__ import annotations

from typing import Any, Optional

from sim.core.instruments.base import Instrument, SceneHandle
from sim.core.instruments.registry import register_instrument

__all__ = ["Catheter"]


@register_instrument("catheter")
class Catheter(Instrument):
    """导管：中空细长梁（`geometry_spec.inner_diameter_mm > 0`，可容纳同轴子器械）。"""

    def build(self, scene: SceneHandle) -> None:
        """向场景申请一个节点并记下后端句柄；实际组件由物理后端创建。"""
        self._scene_node = scene.add_instrument(self.spec)
        self.mark_built()

    @property
    def scene_node(self) -> Optional[Any]:
        """`build` 得到的后端节点句柄（未构建时为 `None`）。"""
        return getattr(self, "_scene_node", None)

    @property
    def lumen_diameter_mm(self) -> float:
        """管腔内径（mm）：同轴子器械能否穿入的几何依据。"""
        return float(self.spec.geometry_spec.inner_diameter_mm)
