"""mm–N–s 一致单位制（consistent unit system）的唯一声明处。

设计决策（design.md「关键设计决策」）：全系统采用有限元常用的 mm–N–s 一致单位制，
派生单位随之固定，任何外部数值（配置文件、Device_Library、SOFA/BeamAdapter 参数、
消息载荷）在进入 Simulation_Core 之前都必须换算到本模块声明的基本单位：

| 物理量     | 本系统单位          | 说明                                  |
|-----------|--------------------|---------------------------------------|
| 长度       | mm                 | 节点坐标、插入长度、直径、半径          |
| 力         | N                  | 接触力、力反馈输出                     |
| 时间       | s                  | 步长、计时指标                         |
| 角度       | rad（内部）/ deg（消息与配置） | `InsertionEvent.dtheta` 用度      |
| 质量       | t（tonne）         | 由 N = t·mm/s² 推出                    |
| 密度       | t/mm³              | 1000 kg/m³ = 1e-9 t/mm³                |
| 应力/模量  | MPa = N/mm²        | 杨氏模量在 Device_Library 中以 MPa 声明 |
| 速度       | mm/s               | 发散判定阈值 5 m/s = 5000 mm/s          |
| 力矩       | N·mm               |                                        |
| 冲量       | N·s                | `cumulative_force` 指标                |

本模块只依赖标准库，可被 `sim/assessment`（Req 17.2）与预处理 CLI 直接导入。
"""

from __future__ import annotations

import math
from typing import Iterable

__all__ = [
    "UnitSystemError",
    "MM_PER_M",
    "M_PER_MM",
    "TONNE_PER_KG",
    "KG_PER_TONNE",
    "MPA_PER_PA",
    "PA_PER_MPA",
    "MPA_PER_GPA",
    "TONNE_PER_MM3_PER_KG_PER_M3",
    "DEG_PER_RAD",
    "RAD_PER_DEG",
    "DIVERGENCE_SPEED_MM_S",
    "DEFAULT_TARGET_DT_S",
    "GEOMETRIC_TOLERANCE_MM",
    "m_to_mm",
    "mm_to_m",
    "kg_to_tonne",
    "tonne_to_kg",
    "pa_to_mpa",
    "mpa_to_pa",
    "gpa_to_mpa",
    "kg_per_m3_to_tonne_per_mm3",
    "deg_to_rad",
    "rad_to_deg",
    "m_s_to_mm_s",
    "mm_s_to_m_s",
    "wrap_deg",
    "assert_finite",
    "assert_length_mm",
    "assert_positive_length_mm",
    "assert_force_n",
    "assert_time_s",
    "assert_speed_mm_s",
    "assert_young_modulus_mpa",
    "assert_poisson_ratio",
    "assert_unit_vector",
]


class UnitSystemError(ValueError):
    """数值违反 mm–N–s 一致单位制的取值约束时抛出。

    只用于「编程错误」级别的契约违反（Error Handling 原则 2）：可预期的用户输入错误
    走 Result 风格返回，而不是本异常。
    """


# --- 换算常量（一致单位制内的比例因子） -------------------------------------

MM_PER_M: float = 1.0e3
M_PER_MM: float = 1.0e-3

TONNE_PER_KG: float = 1.0e-3
KG_PER_TONNE: float = 1.0e3

MPA_PER_PA: float = 1.0e-6
PA_PER_MPA: float = 1.0e6
MPA_PER_GPA: float = 1.0e3

# 1 kg/m³ = 1e-3 t / 1e9 mm³ = 1e-12 t/mm³
TONNE_PER_MM3_PER_KG_PER_M3: float = 1.0e-12

DEG_PER_RAD: float = 180.0 / math.pi
RAD_PER_DEG: float = math.pi / 180.0


# --- 一致单位制下的参考量（阈值的权威换算，避免各模块各写一遍） ---------------

#: 发散判定阈值：5 m/s（Req 5.4）在本单位制下的取值。
DIVERGENCE_SPEED_MM_S: float = 5.0 * MM_PER_M

#: 默认物理步长：60 Hz（Req 5.1），16.67 ms。
DEFAULT_TARGET_DT_S: float = 1.0 / 60.0

#: 无穿透判定与接触合成使用的几何容差（Property 9 的 ε）。
GEOMETRIC_TOLERANCE_MM: float = 1.0e-3


# --- 换算函数 ---------------------------------------------------------------

def m_to_mm(value_m: float) -> float:
    return value_m * MM_PER_M


def mm_to_m(value_mm: float) -> float:
    return value_mm * M_PER_MM


def kg_to_tonne(value_kg: float) -> float:
    return value_kg * TONNE_PER_KG


def tonne_to_kg(value_t: float) -> float:
    return value_t * KG_PER_TONNE


def pa_to_mpa(value_pa: float) -> float:
    return value_pa * MPA_PER_PA


def mpa_to_pa(value_mpa: float) -> float:
    return value_mpa * PA_PER_MPA


def gpa_to_mpa(value_gpa: float) -> float:
    return value_gpa * MPA_PER_GPA


def kg_per_m3_to_tonne_per_mm3(value_kg_per_m3: float) -> float:
    return value_kg_per_m3 * TONNE_PER_MM3_PER_KG_PER_M3


def deg_to_rad(value_deg: float) -> float:
    return value_deg * RAD_PER_DEG


def rad_to_deg(value_rad: float) -> float:
    return value_rad * DEG_PER_RAD


def m_s_to_mm_s(value_m_s: float) -> float:
    return value_m_s * MM_PER_M


def mm_s_to_m_s(value_mm_s: float) -> float:
    return value_mm_s * M_PER_MM


def wrap_deg(value_deg: float) -> float:
    """把角度规范到 (-180, 180]，供跨 ±180° 环绕的旋转量比较使用。"""
    assert_finite(value_deg, "angle_deg")
    wrapped = math.fmod(value_deg + 180.0, 360.0)
    if wrapped <= 0.0:
        wrapped += 360.0
    return wrapped - 180.0


# --- 断言辅助 ---------------------------------------------------------------

def assert_finite(value: float, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise UnitSystemError("{0} 必须是实数，实际为 {1!r}".format(name, value))
    numeric = float(value)
    if not math.isfinite(numeric):
        raise UnitSystemError("{0} 必须是有限数值，实际为 {1!r}".format(name, value))
    return numeric


def assert_length_mm(value: float, name: str = "length_mm") -> float:
    """长度（mm）：有限且非负。"""
    numeric = assert_finite(value, name)
    if numeric < 0.0:
        raise UnitSystemError("{0} 必须非负（mm），实际为 {1}".format(name, numeric))
    return numeric


def assert_positive_length_mm(value: float, name: str = "length_mm") -> float:
    """长度（mm）：有限且严格为正（直径、器械长度等）。"""
    numeric = assert_finite(value, name)
    if numeric <= 0.0:
        raise UnitSystemError("{0} 必须为正（mm），实际为 {1}".format(name, numeric))
    return numeric


def assert_force_n(value: float, name: str = "force_n") -> float:
    """力（N）：有限且非负（接触力大小，Req 4.3）。"""
    numeric = assert_finite(value, name)
    if numeric < 0.0:
        raise UnitSystemError("{0} 必须非负（N），实际为 {1}".format(name, numeric))
    return numeric


def assert_time_s(value: float, name: str = "time_s") -> float:
    """时间（s）：有限且非负。"""
    numeric = assert_finite(value, name)
    if numeric < 0.0:
        raise UnitSystemError("{0} 必须非负（s），实际为 {1}".format(name, numeric))
    return numeric


def assert_speed_mm_s(value: float, name: str = "speed_mm_s") -> float:
    """速度（mm/s）：有限且非负。"""
    numeric = assert_finite(value, name)
    if numeric < 0.0:
        raise UnitSystemError("{0} 必须非负（mm/s），实际为 {1}".format(name, numeric))
    return numeric


def assert_young_modulus_mpa(value: float, name: str = "young_modulus_mpa") -> float:
    """杨氏模量（MPa = N/mm²）：有限且为正。"""
    return _assert_positive(value, name, "MPa")


def assert_poisson_ratio(value: float, name: str = "poisson_ratio") -> float:
    """泊松比：各向同性弹性体的热力学许可区间 (-1, 0.5)。"""
    numeric = assert_finite(value, name)
    if not (-1.0 < numeric < 0.5):
        raise UnitSystemError(
            "{0} 必须落在 (-1, 0.5) 区间，实际为 {1}".format(name, numeric)
        )
    return numeric


def assert_unit_vector(components: Iterable[float], name: str = "normal", tol: float = 1e-4):
    """单位向量（无量纲）：分量有限且模长为 1（容差 tol），用于接触法向（Req 4.3）。"""
    values = [assert_finite(c, "{0}[{1}]".format(name, i)) for i, c in enumerate(components)]
    if not values:
        raise UnitSystemError("{0} 不能为空向量".format(name))
    norm = math.sqrt(sum(c * c for c in values))
    if abs(norm - 1.0) > tol:
        raise UnitSystemError(
            "{0} 必须是单位向量（容差 {1}），实际模长为 {2}".format(name, tol, norm)
        )
    return tuple(values)


def _assert_positive(value: float, name: str, unit: str) -> float:
    numeric = assert_finite(value, name)
    if numeric <= 0.0:
        raise UnitSystemError("{0} 必须为正（{1}），实际为 {2}".format(name, unit, numeric))
    return numeric
