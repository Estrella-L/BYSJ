"""第 5 层 Assessment_Module：任务调度、指标、Session 持久化与导出。

约束：指标核心为纯函数，不 import SOFA / ZMQ / `sim.haptics`（Req 17.2、9.7），
且与 Runtime_Mode 无关（Req 12.7）。
"""
