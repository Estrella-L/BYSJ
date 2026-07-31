# 项目交接说明

本文档面向接手本项目的下一位 AI 助手或人类协作者。目标是让接手方在读完本文档 + 三份 spec 之后即可继续工作，无需在对话里重新推断背景。

## 权威文档（读这三份即掌握全貌）

按顺序阅读：

1. `.kiro/specs/cerebro-vr-simulator/requirements.md` — 21 条需求 + 术语表
2. `.kiro/specs/cerebro-vr-simulator/design.md` — 五层架构、组件契约、21 条 Correctness Property
3. `.kiro/specs/cerebro-vr-simulator/tasks.md` — 实施计划与依赖波次；勾选状态即当前进度

`.kiro/specs/desktop-guidewire-mvp/` 是更早期的 MVP 版 spec（仅 requirements.md，未推进），主线已切换到 cerebro-vr-simulator，可忽略。

## 当前进度

按 tasks.md 叶子任务数：**38 / 81 完成（约 47%）**。按工作量估算 **45%-50%**。

**已完成**
- Task 1-2：仓库骨架、共享消息契约、Envelope 编解码、Message_Bus 传输与替身、跨语言黄金样例
- Task 4：数据层预处理管线（网格校验、来源合规、Centerline 提取、内置样例资产）
- Task 5：Task_Script 与 Device_Library 声明式加载
- Task 6：器械抽象与注册表（Guidewire、Catheter、SceneBuilder）
- Task 8.1、8.6-8.9：`KinematicStubBackend`、TickScheduler、DivergenceMonitor、SnapshotRing、PerformanceGovernor、Property 10、Property 11
- Task 10：评估层全部（指标、SegmentLocator、SessionRunner、SQLite/JSON/CSV、Property 13-16）
- Task 12.1-12.7、12.9：C# 输入归一化、绑定表、模式解析、视图数学、UI 文本、Property 5-7

**未完成的关键缺口**
- **Task 8.2-8.5**：SOFA 场景装配、接触采集与状态发布、其对应属性测试（Property 8、9）——需要 SOFA + BeamAdapter 环境
- **Task 12.8、12.10**：两条 C# 属性测试（Property 12 渲染几何、Property 19 UI 文本）——工作量小、无环境依赖
- **Task 14**：Unity Presentation_Client 完全未起步（BusSubscriber、DesktopShell、VesselRenderer、InstrumentTubeRenderer、DSA_Renderer、UI/HUD、VrShell、接触反馈）
- **Task 15**：Haptic_Module（默认关闭，可暂缓）
- **Task 16-18**：回放批处理、启动器、端到端集成、性能基准

## 三个不可动摇的架构决策

违反以下任一条即破坏 spec 的核心承诺：

1. **模式无关核**：`sim/core/` 与 `sim/assessment/` 不感知 Runtime_Mode，也不 import `sim/haptics`（Req 7.8、9.7、12.7）。这条保证 Desktop 与 VR 模式下的 Session 记录可直接比较。
2. **可替换后端**：`ISimulationBackend` 是 `typing.Protocol`（结构化契约，无需继承），`SofaBackend` 与 `KinematicStubBackend` 只要签名对得上就能互换。测试与 CI 默认跑 Stub 后端，SOFA 只做冒烟（Req 17.4、17.5）。
3. **扩展契约固定**：新增一个 `instrument_type`（比如 stent、coil、balloon）**只允许**「加一份 `data/devices/*.yaml` + 加一个 `sim/core/instruments/<new>.py` + 调用一次 `register_instrument` 装饰器」。`guidewire.py`、`catheter.py`、`base.py`、`registry.py` 的内容不能被改（Req 20.5）。Property 17 会验证这一点。

## 编码约定

- **单位制**：全系统采用 mm-N-s 一致单位制，唯一权威声明在 `sim/core/units.py`。杨氏模量 MPa（= N/mm²）、质量 tonne、密度 t/mm³、速度 mm/s。任何外部数值（配置、Device_Library、SOFA 参数、消息载荷）进入 Simulation_Core 前必须换算，并用 `units.assert_*` 系列断言校验。角度在内部用弧度，在消息与配置里用度（`InsertionEvent.dtheta` 例外，Req 8.4）。

- **错误处理**：可预期失败（消息校验、文件解析、写库、配置错误）一律用 `Result[T, E]`（`sim/core/result.py` 的 `Ok`/`Err`），错误对象带 `code` 字段，`code` 取自 design.md 「错误目录」（如 `mesh_validation_failed`、`bus_stream_gap`、`tick_overrun`）。异常只留给编程错误级别的契约违反（如 `UnitSystemError`）。测试用 `code` 做断言。

- **结构化日志**：所有事件通过 `sim/core/logging_setup.py::get_logger()`，以 JSONL 写入 `logs/<component>-YYYYMMDD.jsonl`。字段固定为 `ts`、`code`、`severity`、`context`。属性测试与集成测试以 `code` 断言，因此 `code` 必须来自错误目录。

- **消息 schema**：Python 侧 `sim/bus/schema.py` 与 C# 侧 `dotnet/CerebroVR.Core/Bus/MessageSchema.cs` 必须逐字段镜像。两侧共享 `tests/golden/bus/` 的黄金样例做交叉验证（Python 编码 → C# 解码 → 与原值等价，反之亦然）。坐标以 float32 扁平数组承载。

- **配置**：`config/simulator.yaml` 是唯一运行时配置文件（Req 18.5），路径与端口都从这里读。解析层 `sim/core/config.py` 只做「读 YAML、按点分路径取值」，具体语义解析放在各模块的强类型配置对象里（如 `BusConfig`、`PhysicsConfig`）。

- **中文提示**：所有面向用户的告警、错误提示、UI 文本用中文（Req 15.6、6.6）。日志上下文字段名保持英文（便于程序化解析）。

- **免责声明**：README 与启动横幅须包含「本系统仅供教学与研究，不能替代真实临床训练与临床决策」（Req 19.4）。

## 属性测试规约

- Python 侧用 Hypothesis，C# 侧用 CsCheck。每条属性至少 100 次随机迭代，`deadline=None`（不受慢机器限制）。
- 迭代次数集中在 `tests/pbt_settings.MAX_EXAMPLES`（默认 100，可用环境变量 `HYPOTHESIS_MAX_EXAMPLES=10` 本地快跑）。CI 保持默认。
- Python 测试文件命名 `tests/properties/test_property_NN_<slug>.py`，C# 侧 `PropertyNN<Slug>Tests.cs`。编号与 design.md 「Correctness Properties」章节的属性编号一一对应。
- 涉及物理的属性（8、9、10）默认跑在 `KinematicStubBackend` 上。SOFA 后端只做 10 次小迭代的夜间任务（尚未搭建 CI）。
- 属性测试的判据（oracle）必须与被测代码独立——用参考实现、生成时已知的标记、或数学不变量。不允许「同一实现自证」。

## 目录结构速查

```
sim/                        # Python 进程（Simulation_Core + Assessment_Module）
├─ bus/                     # ZeroMQ 传输 + MessagePack schema
├─ core/                    # 物理后端抽象、器械抽象、调度、治理、快照
│  └─ instruments/          # base.py + registry.py + guidewire.py + catheter.py
├─ assessment/              # SessionRunner、指标、SQLite、CSV 导出
├─ preprocess/              # 网格校验、Centerline 提取、来源合规
├─ haptics/                 # 可选力反馈（默认关闭，尚未实现）
└─ cli/                     # 命令行入口（目前只有 preprocess）

dotnet/CerebroVR.Core/       # netstandard2.1 纯逻辑类库，被 Unity 引用
├─ Input/                   # InsertionAccumulator、KeyBindingTable、MouseInputAdapter 等
├─ Bus/                     # MessageSchema、LatencyMonitor
├─ Config/                  # SimulatorConfig、ModeResolver
├─ View/                    # StateInterpolator、TubeMeshBuilder、CameraFit
└─ Ui/                      # 各种 TextBuilder

unity/CerebroVR/             # Unity 2022.3 LTS 工程，目前是空壳
config/simulator.yaml        # 唯一运行时配置
data/                        # 血管资产、任务脚本、器械型号、样例数据
tests/                       # pytest + Hypothesis（Python）、dotnet test + CsCheck（C#）
```

## 运行与验证

```powershell
# Python 测试（约 600 项，本机 108 秒）
.venv\Scripts\python.exe -m pytest tests -q

# C# 测试
dotnet test dotnet/CerebroVR.sln

# 预处理 CLI（示例）
.venv\Scripts\python.exe -m sim.cli.preprocess --input <stl> --dataset CADA --out data/models/<id>
```

Unity 工程目前只是空壳，用 Unity Hub 打开 `unity/CerebroVR/` 后需要先建 assembly definition 引用 `dotnet/CerebroVR.Core/`。

## 交接后建议的第一步

按 tasks.md 底部的依赖波次 JSON，wave 5-6 里还没做的项都可以开工。三条最合理的路径，按「见效速度」排序：

1. **Task 12.8 与 12.10**（C# 属性测试 P12、P19）——最容易开工。C# 层业务代码已就位，只差属性测试；工作量小、无环境依赖，跑 `dotnet test` 就能验证。
2. **Task 14.1**（Unity DesktopShell + BusSubscriber）——最有阶段感。让画面第一次能显示，把整个项目从「纯逻辑仓库」变成「能演示的原型」。需要 Unity 环境。
3. **Task 8.6 之后的 8.2-8.5**（SOFA 场景装配 + 接触采集）——最有技术挑战。需要装 SOFA + BeamAdapter + SofaPython3；`KinematicStubBackend` 已经保证测试可跑，因此这一步不阻塞其他任务，可以并行推进。

## 已知的两处坑

1. Unity 工程 `unity/CerebroVR/Assets/Scripts/` 目前是空的（只有一个 `.gitkeep`）。打开 Unity 后需要先建 asmdef 引用 `dotnet/CerebroVR.Core`，否则 C# 层不会被识别。
2. `data/samples/*/mesh.stl` 是小体积演示几何，不是真正的 CADA/IntrA/IXI 公开数据集导出——上生产或答辩前需要按 Req 1.4 换成真实网格。样例文件只是保证测试与冒烟可跑。

## 沟通建议（如果你在把项目交给下一位 AI）

- **给它的开场白就一句**：「请先阅读 `HANDOFF.md`、`.kiro/specs/cerebro-vr-simulator/requirements.md`、`design.md`、`tasks.md`。读完后告诉我你打算从哪个未勾选的任务开始，以及哪里需要澄清。」
- 不要在对话里重复 spec 内容——让它自己读，避免「传话游戏」引入偏差。
- 每完成一个子任务，让它更新 `tasks.md` 里的勾选状态并跑一次 `pytest tests -q` + `dotnet test`，把结果贴回来。
- 遇到设计歧义时，让它引用具体的 Req 编号（如「Req 5.3 第二句」）或 Property 编号，而不是自由发挥。
