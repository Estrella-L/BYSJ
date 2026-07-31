# Implementation Plan: Cerebrovascular Intervention VR Simulator

## Overview

实现路径遵循设计文档的「桌面优先、模式无关核、可替换边缘」三原则，自下而上分五步推进：先落地共享契约（配置、单位制、消息 schema）与总线，再补齐离线资产管线与声明式文件加载，接着构建器械抽象与物理后端（`KinematicStubBackend` 先行以便 CI 可跑），随后完成评估层与 C# 纯逻辑核心（`CerebroVR.Core`），最后在 Unity 侧装配两种 Shell 与渲染，并用启动器把两进程串成一次完整 Session。

语言与工具分工：`sim/` 与 `launcher/` 为 Python 3.10（pytest + Hypothesis），`dotnet/CerebroVR.Core/` 为 C# netstandard2.1（dotnet test + CsCheck），`unity/CerebroVR/` 为 Unity 2022.3 LTS（Unity Test Framework）。物理相关属性默认跑在 Stub 后端上，SOFA 仅做冒烟与夜间小迭代。

## Tasks

- [ ] 1. 工程骨架与共享消息契约
  - [x] 1.1 建立仓库骨架、配置文件与一致单位制
    - 按设计的目录结构创建 `sim/`、`dotnet/CerebroVR.Core/`、`unity/CerebroVR/`、`launcher/`、`tests/`、`config/`、`data/{models,tasks,devices,samples}`
    - 编写 `config/simulator.yaml`（含 `runtime_mode: desktop`、`input_source: keyboard_mouse`、bus/physics/assessment/haptics/mouse/deadzone/dsa/bindings 全部条目）
    - 编写 `sim/core/units.py` 声明 mm–N–s 一致单位制换算常量与断言辅助
    - 配置 `pyproject.toml`（pytest + hypothesis）、`CerebroVR.Core.csproj` 与测试工程（CsCheck）、结构化日志写入 `logs/*.jsonl`
    - 在启动横幅与 README 中写入「仅供教学与研究，不能替代真实临床训练与临床决策」声明
    - _Requirements: 18.5, 18.6, 19.4_

  - [x] 1.2 实现 Python 侧消息 schema 与 Envelope 编解码
    - 定义 `sim/bus/schema.py`：`InsertionEvent`、`InstrumentStateFrame`、`InstrumentState`、`WallContactEvent`、`DeploymentEvent`、诊断与 Session 消息、命令消息
    - 定义 `sim/bus/envelope.py`：`v`/`type`/`seq`/`t_wall_ns`/`payload` 的 MessagePack 编解码，坐标以 float32 扁平数组承载
    - 实现枚举字段（`deployment_kind`、`instrument_type`、`source_id`）越界时的校验拒绝
    - _Requirements: 6.1, 6.2, 6.3, 20.6_

  - [x] 1.3 实现 C# 侧消息 schema 与解码
    - 在 `CerebroVR.Core/Bus/MessageSchema.cs` 中镜像同一份 Envelope 与载荷结构（MessagePack-CSharp）
    - 实现 topic 前缀常量表与反序列化失败的 `Result<T,E>` 返回
    - _Requirements: 6.3, 6.6, 16.1_

- [ ] 2. Message_Bus 传输与替身
  - [x] 2.1 实现 PUB/PULL 传输与进程内替身
    - `sim/bus/publisher.py`：按 topic 发布 `state.*` / `diag.*` / `session.*`，每通道 `seq` 单调递增
    - `sim/bus/puller.py`：非阻塞收取本 tick 全部命令并按 `device_id` 聚合
    - `tests/fakes/in_memory_bus.py`：实现同一消息契约的进程内总线，供属性测试使用
    - 端口与 host 从配置读取，绑定 `tcp://127.0.0.1`，端口占用时返回 `bus_port_unavailable`
    - _Requirements: 6.1, 6.2, 6.4, 6.6_

  - [x] 2.2 Write property test for 消息往返与通道路由
    - **Property 4: 消息往返与通道路由**
    - **Validates: Requirements 4.4, 6.1, 6.2, 6.3, 20.6, 20.7**

  - [x] 2.3 Write unit tests for 跨语言黄金样例
    - Python 编码样例文件由 C# 解码、C# 编码样例由 Python 解码，防止两侧 schema 漂移
    - 覆盖 `bus_stream_gap`（`seq` 跳变）与 `bus_peer_silent`（2 s 无消息）的错误码断言
    - _Requirements: 6.1, 6.3_

- [ ] 3. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 4. 第 1 层：数据层预处理管线
  - [x] 4.1 实现网格校验与来源合规闸门
    - `sim/preprocess/mesh_validate.py`：非流形边、自相交、开边界、退化面检测，输出 `MeshValidationIssue`（含 `face_indices`）
    - `sim/preprocess/provenance.py`：白名单 `CADA/IntrA/IXI/synthetic/user_declared_public`，命中 hospital/patient_id/phi 标记即拒绝
    - 失败路径返回 `mesh_validation_failed` / `provenance_rejected` 错误码与中文提示
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 19.1, 19.2_

  - [x] 4.2 Write property test for 加载闸门同时把关几何与来源
    - **Property 1: 加载闸门同时把关几何与来源**
    - **Validates: Requirements 1.1, 1.2, 1.3, 19.1, 19.2**

  - [x] 4.3 实现 Centerline 提取、命名段与资产落盘
    - `sim/preprocess/centerline.py`：调用 `vmtkcenterlines --pipe vmtkbranchextractor`，解析 vtp 为有序采样点 + 每点半径 + 弧长
    - 命名段标注限定在 7 个标签枚举的任意子集，父子关系构成无环树，写入 `segments.json`
    - 落盘 `mesh.stl` / `centerline.json` / `segments.json` / `provenance.json` 到 `data/models/<model_id>/`
    - 提取失败时保留网格、写 `centerline_available: false`、返回 `centerline_extraction_failed` 与中文提示
    - 生成 `data/samples/{cada,intra,ixi}` 各一份小体量样例资产
    - _Requirements: 1.5, 2.1, 2.2, 2.3, 2.4, 17.3_

  - [x] 4.4 Write property test for 资产往返与 Centerline 缺失降级
    - **Property 2: 资产往返与 Centerline 缺失降级**
    - **Validates: Requirements 1.5, 2.1, 2.2, 2.3, 2.4**

  - [x] 4.5 实现预处理 CLI 入口
    - `sim/preprocess/cli.py`：`python -m sim.cli.preprocess --input a.stl --dataset CADA --out data/models/<model_id>`
    - 串联合规闸门 → 网格校验 → Centerline 提取 → 落盘，错误以非零返回码与结构化日志收场
    - _Requirements: 1.1, 1.4, 1.5, 2.4_

- [ ] 5. 声明式资产加载（Task_Script 与 Device_Library）
  - [x] 5.1 实现 Task_Script 与 Device_Library 加载校验
    - `sim/assessment/task_script.py`：校验必填字段 `task_id`/`vessel_model`/`start_position`/`target`/`time_limit_s`/`metrics`，保留可选 `instruments`/`required_deployment`/`metrics_extensions` 原样结构
    - `sim/core/instruments/device_library.py`：加载 `data/devices/*.yaml`，校验 `instrument_type`/`geometry_spec`/`material_spec`/`default_behavior`
    - 失败返回 `task_script_invalid` / `device_spec_invalid`，错误消息包含缺失或非法字段名；无效型号跳过并继续加载其余型号
    - 编写内置任务脚本 `data/tasks/MCA_M1_cannulation.yaml` 与型号文件（导丝、5F 导管）
    - _Requirements: 11.1, 11.2, 11.3, 11.4, 20.4, 20.8, 20.11, 20.12_

  - [x] 5.2 Write property test for 声明式文件校验与任务装载
    - **Property 3: 声明式文件校验与任务装载**
    - **Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.5, 20.4, 20.8, 20.11**

- [ ] 6. 第 2 层：器械抽象与注册表
  - [x] 6.1 实现 Instrument 抽象、Spec 与注册表
    - `sim/core/instruments/base.py`：`InstrumentSpec`（`instrument_id`/`instrument_type`/`geometry_spec`/`material_spec`/`initial_pose`/`attached_parent`）与 `Instrument` 抽象类（`build`/`drive`/`publish_state`/`on_deployment`）
    - `sim/core/instruments/registry.py`：`INSTRUMENT_REGISTRY` 与 `register_instrument` 装饰器、按类型构造实例的工厂
    - _Requirements: 20.1, 20.2, 20.5_

  - [x] 6.2 实现 Guidewire、Catheter 与同轴场景构建
    - `guidewire.py` / `catheter.py`：各注册一次，共享同一份驱动接口与状态消息格式
    - `sim/core/scene_builder.py`：校验 `attached_parent` 构成无环森林（父存在、无环）并按拓扑序构建；非法拓扑返回 `instrument_topology_invalid`
    - 支持同一 Session 内多器械共存与同轴包含关系
    - _Requirements: 3.4, 20.2, 20.3_

  - [x] 6.3 Write property test for 器械注册表与同轴森林
    - **Property 17: 器械注册表与同轴森林**
    - **Validates: Requirements 3.4, 20.1, 20.2, 20.3, 20.5**

- [ ] 7. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 8. 第 2 层：物理后端、调度与治理
  - [x] 8.1 实现 ISimulationBackend 抽象与 KinematicStubBackend
    - `sim/core/backend.py`：`load_scene`/`apply_boundary`/`step`/`snapshot`/`restore`/`set_resolution` 协议与 `TickResult`
    - `sim/core/stub_backend.py`：沿 Centerline 按插入长度解析推进，以「尖端到壁距离 < 阈值」合成接触，不依赖 SOFA
    - _Requirements: 3.3, 3.5, 17.4, 17.5_

  - [ ] 8.2 实现 SofaBackend 场景装配
    - `sim/core/sofa_backend.py`：`FreeMotionAnimationLoop` + `GenericConstraintSolver` + `EulerImplicitSolver` + `BTDLinearSolver`
    - `WireRestShape` / `WireBeamInterpolation` / `AdaptiveBeamForceFieldAndMass` / `InterventionalRadiologyController` 按 InstrumentSpec 参数装配（经一致单位制换算）
    - 碰撞管线：`BruteForceBroadPhase` + `BVHNarrowPhase` + `LocalMinDistance` + 摩擦接触约束，血管侧 `TriangleCollisionModel(moving=false, simulated=false)`
    - _Requirements: 3.1, 3.2, 4.1_

  - [ ] 8.3 实现接触采集与状态发布
    - `sim/core/contacts.py`：约束求解后读取激活约束，接触力由约束乘子除以 dt 得到，产出 `WallContactEvent`（时刻、节点索引、位置、法向、力）
    - 激活约束数 > 32 时记录 `solver_overload` 警告并继续运行
    - 每个 tick 恰好发布一帧 `state.instruments` 与对应 `state.contacts`
    - _Requirements: 3.5, 4.2, 4.3, 4.4, 4.5_

  - [ ] 8.4 Write property test for 边界条件应用与状态发布完整性
    - **Property 8: 边界条件应用与状态发布完整性**
    - **Validates: Requirements 3.2, 3.3, 3.5**

  - [ ] 8.5 Write property test for 无穿透约束与接触事件完备性
    - **Property 9: 无穿透约束与接触事件完备性**
    - **Validates: Requirements 4.1, 4.2, 4.3**

  - [x] 8.6 实现 TickScheduler、DivergenceMonitor 与 SnapshotRing
    - `tick_scheduler.py`：目标步长默认 16.67 ms；耗时 > 2× 目标记 `tick_overrun` 并最多跳 1 个后续 tick；连续 10 次 overrun 区间恰发一次 `simulation_degraded`
    - `DivergenceMonitor`：最大节点速度 > 5 m/s 判定发散，暂停仿真并发 `simulation_diverged`
    - `snapshot_ring.py`：1 Hz 自动快照保留最近 2 份，支持 `restore_snapshot` 与 `abort` 恢复命令
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5_

  - [x] 8.7 Write property test for 仿真稳定性守护
    - **Property 10: 仿真稳定性守护**
    - **Validates: Requirements 5.2, 5.3, 5.4, 5.5**

  - [x] 8.8 实现 PerformanceGovernor 降级阶梯
    - `governor.py`：L0→L1（节点数 0.75×）→L2（放宽碰撞精度）→L3（节点数 0.5× 且目标频率 30 Hz），单调不可逆，触底后仅记日志
    - 每次等级提升写一条 `performance_degraded` 日志，并通过 `diag.*` 发布当前等级
    - 物理主体运行于 CPU，出厂默认节点数按 Baseline_Hardware 调校
    - _Requirements: 14.1, 14.3, 14.8_

  - [x] 8.9 Write property test for 性能降级单调收敛与延迟统计
    - **Property 11: 性能降级单调收敛与延迟统计**
    - **Validates: Requirements 14.8, 14.9**

- [ ] 9. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 10. 第 5 层：评估层
  - [x] 10.1 实现纯函数指标核心
    - `sim/assessment/metrics.py`：`count_wall_contacts`、`cumulative_force`（时间梯形积分，N·s）、`polyline_length`、`path_length_ratio`、`fluoroscopy_time`
    - 模块不 import SOFA 与 ZMQ，可独立导入；无 Centerline 时 `path_length_ratio` 返回空值
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 17.2_

  - [x] 10.2 Write property test for 指标计算不变量
    - **Property 14: 指标计算不变量**
    - **Validates: Requirements 12.1, 12.2, 12.3, 12.4**

  - [x] 10.3 实现 SegmentLocator 段归属查询
    - `segment_locator.py`：最近中心线采样点 + 距离 ≤ k×radius 归属判定、`parent_of` 父段查询
    - _Requirements: 2.2, 12.5, 12.6_

  - [x] 10.4 实现 SessionRunner 计时、透视与造影口径
    - `session_runner.py`：Idle→Loading→Running→Paused/Diverged→Finished 状态机；`procedure_time` 与 `fluoroscopy_time` 仅在 Running 推进
    - 处理 `fluoroscopy` 开关命令、`contrast` 注射命令（次数 × 单次用量）、`session` 与 `recovery` 命令
    - Task_Script 加载成功后装载 Vessel_Model、器械近端归位 `start_position` 段起点、Session 与 `task_id` 关联；校验失败退回 Idle
    - 发布 `session.state` 进行中指标快照与 `session.summary` 结束汇总，与 Runtime_Mode 无关
    - _Requirements: 10.5, 10.6, 11.5, 12.7, 15.5_

  - [x] 10.5 Write property test for 计时与用量口径
    - **Property 13: 计时与用量口径**
    - **Validates: Requirements 10.1, 10.5, 10.6, 15.5**

  - [x] 10.6 实现 cannulation 判定与 required_deployment 门槛
    - 尖端首次进入 target 段并连续驻留 ≥500 ms 判定成功并停表
    - 未达成前离开与 target 相接的父段边界时 `cannulation_attempts += 1`
    - `required_deployment` 声明时以其满足状态作为成功判定的必要条件；终止原因取值 success/timeout/user_end/diverged_abort
    - _Requirements: 12.5, 12.6, 20.9_

  - [x] 10.7 Write property test for cannulation 判定状态机
    - **Property 15: cannulation 判定状态机**
    - **Validates: Requirements 12.5, 12.6, 20.9**

  - [x] 10.8 实现 SQLite 持久化、JSON 回退与 CSV 导出
    - `store_sqlite.py`：按设计的 `sessions` 表结构建表与写入，持久化 `runtime_mode`、`input_source`、`metrics_extensions_json`
    - `store_json_fallback.py`：写库失败落 `backup/session-<id>.json` 并记 `sqlite_write_failed`
    - `export_csv.py`：按 `started_at` 落在 `[start, end]` 内筛选导出，列集合与表结构一致
    - `trainee_alias` 为可选匿名标识，不落任何可直接识别自然人的字段
    - _Requirements: 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 19.3, 20.12_

  - [x] 10.9 Write property test for Session 持久化往返、导出过滤与隐私约束
    - **Property 16: Session 持久化往返、导出过滤与隐私约束**
    - **Validates: Requirements 13.2, 13.3, 13.4, 13.5, 13.6, 19.3, 20.12**

- [ ] 11. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 12. 第 3/4 层纯逻辑：CerebroVR.Core
  - [x] 12.1 实现输入归一化与输入源实现
    - `Input/InsertionAccumulator.cs`：死区过滤（dz 0.1 mm、dtheta 1°）、原点截断（`InsertionMm` 恒非负且 ≤ 器械长度）、事件字段齐全与时间戳单调
    - `Input/MouseInputAdapter.cs`：滚轮档步长、中键垂直拖拽连续推进/回撤、右键水平拖拽旋转；相机修饰操作（左键拖拽、Shift+左键、Ctrl+滚轮）不产生 InsertionEvent
    - `Input/VrControllerAdapter.cs`：右手柄扳机/自转 → Guidewire 的 dz/dtheta，左手柄扳机 → Catheter 的 dz，摇杆用于视点平移与旋转
    - `Input/ReplayInputSource.cs`：内存回放注入 InsertionEvent 序列
    - 全部实现 `IInputSource`（`SourceId`/`IsAvailable`/`Initialize`/`Poll`/`PollCommands`）
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 8.7, 9.3, 16.1, 16.6, 17.4, 21.5, 21.6, 21.7, 21.8, 21.9, 21.10_

  - [x] 12.2 Write property test for 输入归一化与原点截断不变量
    - **Property 5: 输入归一化与原点截断不变量**
    - **Validates: Requirements 8.1, 8.2, 8.3, 8.4, 8.5, 16.1, 21.5, 21.6, 21.7, 21.8, 21.9, 21.10, 21.11, 21.12, 21.13**

  - [x] 12.3 实现绑定表解析与活动器械选择
    - `Input/KeyBindingTable.cs`：从配置加载全部键鼠绑定，重复映射在加载期返回 `binding_conflict` 并回落出厂默认
    - 绑定动作覆盖器械选择（数字键 1/2 及后续键位）、Deployment 触发、透视切换、造影注射、Session 开始/结束、帮助叠加层、视野适配、跟随尖端
    - `ActiveInstrumentSelector`：活动器械等于最后一次命中选择绑定的目标；生成含标识与类型的 HUD 文本
    - 解析结果与 `instrument_type`、Runtime_Mode 无关
    - _Requirements: 10.2, 16.2, 16.5, 20.10, 21.2, 21.3, 21.4, 21.16, 21.17, 21.18, 21.22_

  - [x] 12.4 Write property test for 绑定解析与活动器械选择
    - **Property 6: 绑定解析与活动器械选择**
    - **Validates: Requirements 10.2, 16.2, 16.5, 20.10, 21.2, 21.3, 21.4, 21.16, 21.17, 21.18, 21.22**

  - [x] 12.5 实现配置模型与模式/输入源解析全函数
    - `Config/SimulatorConfig.cs`：解析-序列化往返，覆盖 `runtime_mode`、总线端口、数据库路径、`input_source`、力反馈开关
    - `Config/ModeResolver.cs`：缺失/非法 `runtime_mode` → desktop、缺失/非法 `input_source` → keyboard_mouse；vr 请求无设备时记 `vr_device_missing` 并回退；力反馈缺失记 `haptic_device_missing` 并回退到当前模式默认输入源；解析恒成功
    - 测试替身 `FakeXrRuntime` / `FakeHapticDevice` 控制设备在位与缺位
    - _Requirements: 7.2, 7.3, 7.7, 9.3, 9.4, 16.3, 16.4, 18.5, 18.6, 21.1_

  - [x] 12.6 Write property test for 模式与输入源解析是全函数
    - **Property 7: 模式与输入源解析是全函数**
    - **Validates: Requirements 7.2, 7.3, 7.7, 9.3, 9.4, 16.3, 16.4, 18.5, 18.6, 21.1**

  - [x] 12.7 实现插值、管状网格构建、相机取景与延迟统计
    - `View/StateInterpolator.cs`：按渲染时间在最近两帧间逐节点线性插值，节点数变化时直接采用新帧
    - `View/TubeMeshBuilder.cs`：沿节点序列生成环形截面条带，环数等于节点数、无非有限数值
    - `View/CameraFit.cs`：视野适配使包围盒 8 顶点落在视锥内；跟随尖端模式保持相对偏移恒定
    - `Bus/LatencyMonitor.cs`：以 `t_wall_ns` 与本机接收时刻之差计算滑动窗口中位数
    - _Requirements: 7.9, 7.10, 14.9, 21.14, 21.15_

  - [ ] 12.8 Write property test for 渲染几何与相机取景不变量
    - **Property 12: 渲染几何与相机取景不变量**
    - **Validates: Requirements 7.9, 7.10, 21.14, 21.15**

  - [x] 12.9 实现 UI 文本生成器
    - `Ui/BindingHelpTextBuilder.cs`：为每条绑定生成键名 + 动作描述行，供引导教程与帮助叠加层复用
    - `Ui/TaskBriefTextBuilder.cs`：说明文本、起点标签、目标段标签、时间限制四项
    - `Ui/SessionSummaryTextBuilder.cs`：全部指标数值与达成/未达成状态
    - `Ui/AlertTextBuilder.cs`：`simulation_degraded` / `simulation_diverged` 的中文说明，发散告警附恢复选项
    - `Ui/HelpOverlayState.cs`：可见性等于切换次数的奇偶
    - _Requirements: 15.2, 15.3, 15.4, 15.6, 21.19_

  - [ ] 12.10 Write property test for UI 文本内容完备性
    - **Property 19: UI 文本内容完备性**
    - **Validates: Requirements 15.2, 15.3, 15.4, 15.6, 21.19**

- [ ] 13. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 14. 第 4 层：Unity Presentation_Client 装配
  - [ ] 14.1 实现总线订阅、状态存储与 Desktop Shell
    - `BusSubscriber`（NetMQ SUB + PUSH）、`SimulationStateStore` 接入 `StateInterpolator`，按 topic 前缀过滤
    - `IPresentationShell` 接口与 `DesktopShell`：可调整大小的桌面窗口 + UI Toolkit HUD，不要求 VR 运行时或力反馈硬件
    - 引用 `CerebroVR.Core` 完成配置读取与模式解析，将输入源 `Poll` 结果推送到 PUSH 通道
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 7.8, 18.1_

  - [ ] 14.2 实现血管与器械渲染及 Deployment 分发
    - `VesselRenderer` 加载 `data/models/<model_id>` 网格；`InstrumentTubeRenderer` 每 Render_Frame 用插值坐标重建管状网格，节点数变化时重建缓冲
    - 订阅 `state.deployment` 并仅派发给 `instrument_id` 匹配的可视化组件
    - 相机控制：左键轨道旋转、Shift+左键平移、Ctrl+滚轮缩放、F 视野适配、T 跟随尖端
    - _Requirements: 7.9, 7.10, 20.7, 21.11, 21.12, 21.13, 21.14, 21.15_

  - [ ] 14.3 实现 DSA_Renderer URP Renderer Feature
    - Pass A：加法混合累积血管腔与器械沿视线厚度到 R16F（正面 +z / 背面 −z，器械独立通道）
    - Pass B：Beer-Lambert 近似 `I = I0·exp(−(μ_lumen·t_lumen·c + μ_metal·t_metal))` 输出灰阶负片
    - 吸收系数与背景亮度取自配置；造影注射令 `c` 短时抬升后按 `contrast_decay_s` 指数衰减
    - Fluoroscopy_State 切换命令在 desktop 下渲染到视口/独立面板、在 vr 下渲染到视图内面板
    - _Requirements: 10.1, 10.2, 10.3, 10.4, 10.6, 10.7_

  - [ ] 14.4 Write snapshot and unit tests for DSA 渲染
    - 固定视角渲染快照比对（含容差）+「厚度越大输出越暗」的单调性断言
    - _Requirements: 10.4, 10.7_

  - [ ] 14.5 实现 UI 面板、HUD 与诊断叠加层
    - 首次启动引导（按 effective_mode 列出输入映射，desktop 下列出全部键鼠绑定）、任务说明面板、Session 总结面板、暂停控件、告警面板与恢复选项、H 帮助叠加层
    - HUD：活动 Instrument 名称与类型、当前接触力数值
    - `DiagnosticsOverlay`：Render_Frame 帧率、Physics_Tick 频率、Message_Bus 端到端延迟中位数、硬件档位、降级等级、丢帧计数
    - desktop 下全部实现为标准桌面 UI 元素
    - _Requirements: 15.1, 15.2, 15.3, 15.4, 15.5, 15.6, 15.7, 14.9, 21.3, 21.19, 21.21_

  - [ ] 14.6 实现 VrShell 与 XR 输入接入
    - 通过 XR Interaction Toolkit 建立 XR 会话，世界空间画布承载 UI，DSA 面板置于视图内
    - 复用同一份场景内容、订阅逻辑与渲染代码路径，模式切换仅改配置项；无设备时由 ModeResolver 回退 desktop 且不启动失败
    - 手柄摇杆平移/旋转视点、手柄按钮绑定透视切换与 Deployment 触发
    - _Requirements: 7.6, 7.7, 7.8, 8.7, 10.3_

  - [ ] 14.7 实现接触反馈策略与力输出整形
    - `CerebroVR.Core/Feedback/ContactFeedbackPolicy.cs`：desktop 高亮结束时间 ≥ 触发时间 + 200 ms、HUD 力值取最近事件、vr 震动强度对力单调不减且落在 [0,1]
    - `CerebroVR.Core/Feedback/ForceOutputShaper.cs`：按上限截断力输出且不改变方向（供 Python Haptic_Module 以黄金样例对齐）
    - Unity 侧接入高亮材质与手柄震动马达调用
    - _Requirements: 8.6, 9.5, 9.6, 21.20, 21.21_

  - [ ] 14.8 Write property test for 接触反馈与力输出截断
    - **Property 18: 接触反馈与力输出截断**
    - **Validates: Requirements 8.6, 9.5, 9.6, 21.20, 21.21**

- [ ] 15. 可选力反馈模块（默认关闭）
  - [ ] 15.1 实现 Haptic_Module 与设备缺失回退
    - `sim/haptics/haptic_module.py`：OpenHaptics HDAPI servo 线程 ≥1000 Hz，从物理线程以单写单读原子交换获取接触代理（proxy 点 + 法向 + 刚度）并做局部力插值
    - 力输出按 `haptics.max_force_n` 截断，逻辑与 `ForceOutputShaper` 保持一致
    - 设备未识别时记 `haptic_device_missing` 并回退默认输入源；`sim/core` 与 `sim/assessment` 不 import `sim/haptics`
    - _Requirements: 9.1, 9.2, 9.4, 9.5, 9.7_

  - [ ] 15.2 Write unit tests for 力输出截断跨语言一致性
    - 以黄金样例断言 Python 截断结果与 C# `ForceOutputShaper` 逐项一致
    - 用 `FakeHapticDevice` 断言设备缺失路径的错误码与回退目标
    - _Requirements: 9.4, 9.5_

- [ ] 16. 回放、批处理与导出 CLI
  - [ ] 16.1 实现无 GUI 批处理与导出命令
    - `sim/cli/batch.py`：`--task T.yaml --events rec.msgpack --out metrics.json`，不启动 ZMQ 发布、不需要 client，直接把录制事件灌入后端并输出终态指标
    - `sim/cli/run_sim.py`：正常运行时入口，串联 TickScheduler、后端、接触采集、SessionRunner 与总线发布
    - `sim/cli/export.py`：调用 CSV 导出
    - Python 侧回放接口镜像 `ReplayInputSource` 的事件结构
    - _Requirements: 17.1, 17.2, 17.4, 13.4_

  - [ ] 16.2 Write property test for 回放与批处理等价
    - **Property 20: 回放与批处理等价**
    - **Validates: Requirements 17.1, 17.2, 17.4**

- [ ] 17. 启动器与进程监管
  - [ ] 17.1 实现双进程启动器
    - `launcher/run.py`：读取同一份配置，分别拉起 `sim` 与 `client`，任一进程退出时在超时窗口内终止另一进程
    - 记录哪一侧先退出与 `peer_process_exited` 错误码，自身返回非零退出码，不残留子进程
    - 兼容 Windows 10/11 x64 与 Ubuntu 22.04 x64 的进程终止路径
    - _Requirements: 18.1, 18.2, 18.3, 18.4_

  - [ ] 17.2 Write property test for 启动器进程监管
    - **Property 21: 启动器进程监管**
    - **Validates: Requirements 18.4**

- [ ] 18. 端到端集成与验收支撑
  - [ ] 18.1 打通桌面模式完整 Session 链路
    - 用启动器拉起 `sim`（StubBackend）与 headless 客户端桩，经 `ReplayInputSource` 完成一次 Task→Session→SQLite→CSV 全链路
    - 接入真实 ZMQ 端口绑定收发，校验 `seq` 连续性、延迟统计与告警派发
    - _Requirements: 6.4, 7.5, 11.5, 13.2, 17.5, 18.1_

  - [ ] 18.2 Write integration tests for 全链路与场景装配冒烟
    - Task→Session→SQLite→CSV 集成测试、Deployment 分发、启动器监管
    - SOFA 场景装配冒烟（含 BeamAdapter 组件在位）、样例资产齐全、无独显环境可跑 tick
    - _Requirements: 3.1, 4.1, 17.3, 17.5, 18.3_

  - [ ] 18.3 Write tests for 依赖方向与跨模式指标一致性
    - 静态检查 `sim/core`、`sim/assessment` 不 import `sim/haptics`；新增适配器与器械子类型不触碰既有实现文件
    - 同一录制在 desktop 与 vr 两种模式下的指标逐项相等
    - _Requirements: 7.8, 9.7, 12.7, 16.6, 20.5_

  - [ ] 18.4 实现性能基准脚本
    - 采样 Render_Frame 帧率、Physics_Tick 频率、Message_Bus 端到端延迟中位数与运动到显示延迟，输出 `reports/perf-*.json`
    - 按硬件档位与 Runtime_Mode 分别断言下限并触发 PerformanceGovernor 记录
    - _Requirements: 6.5, 14.2, 14.4, 14.5, 14.6, 14.7_

- [ ] 19. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- 带 `*` 的子任务为可选测试任务，可为快速交付 MVP 跳过；顶层任务不带 `*`
- 每条属性测试对应设计文档的一条 Correctness Property，测试名与属性编号一致（`test_property_07_mode_resolution` / `Property07_ModeResolution`），至少 100 次随机迭代
- Python 侧属性测试用 Hypothesis，C# 侧用 CsCheck，均不自行实现属性测试框架
- 涉及物理的属性（8、9、10）默认跑在 `KinematicStubBackend` 上，`SofaBackend` 只做 10 次小迭代的夜间任务
- 性能、XR 会话、力反馈 servo 频率、DSA 外观与一次性界面文案不属性化，分别由基准脚本（18.4）、渲染快照（14.4）与冒烟测试（18.2）覆盖
- 检查点用于阶段性验证，避免缺陷积累到集成阶段

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "1.3"] },
    { "id": 2, "tasks": ["2.1", "4.1", "5.1", "6.1", "10.1", "12.1", "12.3", "12.5", "12.7"] },
    { "id": 3, "tasks": ["2.2", "2.3", "4.2", "4.3", "6.2", "10.2", "10.3", "12.2", "12.4", "12.6", "12.8", "12.9"] },
    { "id": 4, "tasks": ["4.4", "4.5", "5.2", "6.3", "8.1", "10.4", "12.10"] },
    { "id": 5, "tasks": ["8.2", "8.3", "8.6", "8.8", "10.5", "10.6", "10.8", "14.1"] },
    { "id": 6, "tasks": ["8.4", "8.5", "8.7", "8.9", "10.7", "10.9", "14.2", "14.3", "14.5", "14.6", "14.7", "15.1"] },
    { "id": 7, "tasks": ["14.4", "14.8", "15.2", "16.1", "17.1"] },
    { "id": 8, "tasks": ["16.2", "17.2", "18.1"] },
    { "id": 9, "tasks": ["18.2", "18.3", "18.4"] }
  ]
}
```
