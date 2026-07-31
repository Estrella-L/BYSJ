# Cerebrovascular Intervention VR Simulator

> **本系统仅供教学与研究，不能替代真实临床训练与临床决策。**（Req 19.4）
>
> 同一声明在 `sim`、`launcher` 与 Presentation_Client 的启动横幅/启动界面中同步显示。

脑血管介入手术训练模拟器：桌面模式（鼠标键盘）即可完成一次完整训练 Session，VR 头显与
力反馈手柄为可选增强，仅通过配置项与适配器接入，不改动物理仿真核与评估模块。

## 目录结构

```
config/simulator.yaml     唯一运行时配置（Req 18.5，runtime_mode 默认 desktop）
data/                     models/ tasks/ devices/ samples/{cada,intra,ixi}
sim/                      Python 进程：bus/ core/ assessment/ preprocess/ haptics/ cli/
dotnet/CerebroVR.Core/    netstandard2.1 纯逻辑库（被 Unity 引用）
dotnet/CerebroVR.Core.Tests/  dotnet test + CsCheck 属性测试
unity/CerebroVR/          Unity 2022.3 LTS + URP 工程（Shell、渲染、UI、XR）
launcher/                 双进程启动器（Req 18.4）
tests/                    pytest + Hypothesis（unit / properties / integration / fakes）
logs/                     结构化日志 sim-YYYYMMDD.jsonl、client-YYYYMMDD.jsonl
```

## 单位制

全系统采用 mm–N–s 一致单位制：长度 mm、力 N、时间 s、质量 t、密度 t/mm³、应力与杨氏
模量 MPa（= N/mm²）、速度 mm/s、冲量 N·s。换算常量与断言辅助集中在
[`sim/core/units.py`](sim/core/units.py)，任何外部数值进入 Simulation_Core 前先经此换算。

## 环境

- Python 3.10（`sim/`、`launcher/`、`tests/`）
- .NET SDK 8（构建 netstandard2.1 库与测试工程）
- Unity 2022.3 LTS + URP（表现层，桌面模式不要求独立显卡）
- 可选：SofaPython3 + BeamAdapter（物理后端）、VMTK（离线中心线提取）、OpenHaptics（力反馈）

```bash
python -m pip install -e ".[dev]"     # Python 依赖与测试工具（pytest + hypothesis）
python -m pytest                      # 单元与属性测试
dotnet test dotnet/CerebroVR.sln      # C# 纯逻辑库测试（含 CsCheck）
```

未安装 SOFA / Unity / 任何硬件时，`KinematicStubBackend` 与 `ReplayInputSource` 仍能跑通
端到端流程（Req 17.4、17.5）。

## 日志与错误码

结构化日志每行一条 JSON，字段为 `ts` / `code` / `severity` / `context`，`code` 取自设计
文档的错误目录（如 `tick_overrun`、`simulation_degraded`、`sqlite_write_failed`），测试以
`code` 断言。

## 数据合规

仅接受 CADA / IntrA / IXI / 合成 / 用户明确声明公开的模型来源；伴随元数据出现医院、
患者标识或未脱敏临床标记时拒绝加载。训练记录不采集姓名、身份证号、医院编号等可直接
识别自然人的字段，`trainee_alias` 为可选匿名标识。
