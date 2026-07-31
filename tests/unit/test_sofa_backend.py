"""`SofaBackend` 装配骨架的核心单元测试（任务 8.2，Req 3.1、3.2、4.1、17.4、17.5）。

本文件只保留 4 个核心用例，用来盯住装配骨架的**结构化契约**：

1. `test_module_imports_without_sofa`：模块顶层不 `import Sofa`，因此本仓库的 CI 与
   答辩笔记本（都不装 SofaPython3）也能 `from sim.core.sofa_backend import SofaBackend`。
2. `test_load_scene_fails_gracefully_when_sofa_missing`：无 SOFA 环境下 `load_scene` 走
   `Err(reason="sofa_unavailable")`，而不是抛异常（Error Handling 原则 2 的可预期失败）。
3. `test_backend_structurally_implements_protocol`：`SofaBackend` 与
   `ISimulationBackend`（`runtime_checkable` 的 Protocol）结构化匹配，供 TickScheduler /
   ContactCollector / Session 层作为**替身**注入而不用继承。
4. `test_set_resolution_accepts_all_levels`：L0–L3 四个降级等级都能被 `set_resolution`
   接收并存到 `degradation_level`（Req 14.8）。

其它行为（`apply_boundary` / `snapshot` / `restore` / 真实 SOFA 调用蓝本）由任务 8.3
接上真实 SOFA 后再补覆盖，这里不追求覆盖率。
"""

from __future__ import annotations

import pytest

from sim.core.backend import (
    ISimulationBackend,
    LEVEL_BASELINE,
    LEVEL_FEWER_NODES,
    LEVEL_FLOOR,
    LEVEL_LOOSER_COLLISION,
    PhysicsConfig,
)
from sim.core.instruments.base import GeometrySpec, InstrumentSpec, MaterialSpec, Pose


def test_module_imports_without_sofa():
    """模块可被无 SOFA 环境导入（顶层不 `import Sofa`）。

    本函数体本身就是验证——`from sim.core.sofa_backend import SofaBackend` 若触发
    `ImportError`，pytest 收集期即失败。这里再断言构造函数无副作用地成功，覆盖
    「导入 + 实例化」两步都不需要 SOFA。
    """
    from sim.core.sofa_backend import SofaBackend  # noqa: WPS433 - 用意就是运行时导入

    backend = SofaBackend(PhysicsConfig())
    assert backend.is_loaded is False
    assert backend.degradation_level == LEVEL_BASELINE


def test_load_scene_fails_gracefully_when_sofa_missing():
    """无 SOFA 时 `load_scene` 返回 `Err(reason="sofa_unavailable")`，不抛异常。"""
    from sim.core.sofa_backend import SofaBackend

    backend = SofaBackend(PhysicsConfig())
    spec = InstrumentSpec(
        instrument_id="gw_1",
        instrument_type="guidewire",
        geometry_spec=GeometrySpec(
            length_mm=1500.0,
            outer_diameter_mm=0.9,
            inner_diameter_mm=0.0,
            num_edges=8,
        ),
        material_spec=MaterialSpec(
            young_modulus_mpa=1.7e5,
            poisson_ratio=0.3,
            torsion_stiffness=1.0e3,
        ),
        initial_pose=Pose.identity(),
        attached_parent=None,
    )
    result = backend.load_scene(model=None, instruments=[spec], cfg=PhysicsConfig())
    assert result.is_err
    assert result.error.reason == "sofa_unavailable"
    assert result.error.field_name == "runtime"


def test_backend_structurally_implements_protocol():
    """`SofaBackend` 结构化满足 `ISimulationBackend`（`runtime_checkable` Protocol）。

    实现方无需继承 Protocol：Session 层与调度层只依赖方法签名，因此 `SofaBackend`
    与 `KinematicStubBackend` 可以互换（Req 17.4、17.5）。
    """
    from sim.core.sofa_backend import SofaBackend

    backend = SofaBackend(PhysicsConfig())
    assert isinstance(backend, ISimulationBackend)


@pytest.mark.parametrize(
    "level", [LEVEL_BASELINE, LEVEL_FEWER_NODES, LEVEL_LOOSER_COLLISION, LEVEL_FLOOR]
)
def test_set_resolution_accepts_all_levels(level):
    """`set_resolution` 接受全部四个降级等级并存到 `degradation_level`（Req 14.8）。"""
    from sim.core.sofa_backend import SofaBackend

    backend = SofaBackend(PhysicsConfig())
    backend.set_resolution(level)
    assert backend.degradation_level == level
