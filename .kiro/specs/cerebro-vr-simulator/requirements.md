# Requirements Document

## Introduction

The Cerebrovascular Intervention Virtual Reality Simulator (以下简称 Simulator) 是一个面向本科毕业设计的单机训练系统，用于医学生、神经介入初级医师、医学影像与器械研发人员在虚拟环境中练习脑血管（Willis 环、颈内动脉 ICA、大脑中动脉 M1/M2 段）导丝与导管导航操作。

本系统采用**桌面优先（desktop-first）的实现策略**：Desktop_Mode 为默认且必须可独立运行的形态，仅需一台普通笔记本电脑与鼠标键盘即可完整使用全部训练、透视、评估功能，不依赖 VR 头显、力反馈手柄或独立显卡；VR_Mode 与力反馈手柄支持为可选增强，在用户具备相应硬件后通过配置项启用，且不改动物理仿真核与评估模块。

本系统采用五层分层架构：数据层（3D Slicer + VMTK 将公开血管数据集处理成三角网格与中心线）、物理仿真核（SOFA Framework + BeamAdapter，基于 Cosserat/Kirchhoff rod 理论仿真细长柔性器械，计算运行于 CPU）、交互层（默认鼠标键盘输入，可选 VR 手柄与 3D Systems Touch 力反馈手柄，通过 Adapter Pattern 抽象输入）、表现层（Unity 2022 LTS + URP，含 DSA 透视风格后处理，可在桌面窗口或 VR 头显中渲染）、评估层（SQLite 存储、YAML 任务脚本、Aggarwal 等人提出的介入 proficiency metrics）。物理仿真进程与表现层进程通过 ZeroMQ（PUB/SUB + PUSH/PULL）与 MessagePack 序列化在本机通信。

典型训练任务是从主动脉弓入口沿 ICA 导航至 MCA M1 段的 cannulation 操作。系统仅使用公开数据集（CADA、IntrA、IXI），不涉及未脱敏临床数据。

## Glossary

- **Simulator**: 整体单机训练系统，由本文档所有需求覆盖
- **Data_Pipeline**: 第 1 层数据处理管线，由 3D Slicer 分割步骤与 VMTK 后处理脚本组成
- **Preprocessing_Module**: Data_Pipeline 的软件入口，负责调用 VMTK 命令行、生成中心线与命名标签
- **Vessel_Model**: 由三角网格（STL/OBJ）表示的脑血管几何，包含表面网格与命名段（例如 ICA_left、MCA_M1_left）
- **Centerline**: Vessel_Model 内血管腔的中心轴曲线，由 VMTK 提取，格式为有序采样点及每点半径
- **Simulation_Core**: 第 2 层物理仿真进程，运行 SOFA + BeamAdapter，负责计算 Instrument 形变、碰撞、约束，其计算主体运行于 CPU
- **Physics_Solver**: Simulation_Core 内的时间积分求解器，包含 Cosserat/Kirchhoff rod 模型与约束求解
- **Guidewire**: 由 BeamAdapter 建模的细长柔性器械，以一维梁单元序列表示，是 Instrument 的一个具体子类型
- **Catheter**: 与 Guidewire 同轴的可推进导管，以独立梁单元序列表示，是 Instrument 的一个具体子类型
- **Wall_Contact_Event**: Instrument 单元与 Vessel_Model 表面发生碰撞约束激活的离散事件
- **Interaction_Adapter**: 第 3 层输入抽象组件，将硬件事件规范化为 InsertionEvent { dz, dtheta, timestamp }
- **Presentation_Client**: 第 4 层 Unity 表现层进程，运行 URP 渲染；可在 Desktop_Mode 或 VR_Mode 两种 Runtime_Mode 下运行（原名 VR_Client）
- **Runtime_Mode**: Presentation_Client 的运行模式，取值为 desktop 或 vr，通过配置文件指定，默认为 desktop
- **Desktop_Mode**: Runtime_Mode 取值为 desktop 时的形态，Presentation_Client 以普通桌面窗口渲染，输入来自鼠标与键盘，不需要任何 VR 或力反馈硬件
- **VR_Mode**: Runtime_Mode 取值为 vr 时的形态，Presentation_Client 通过 XR Interaction Toolkit 与 VR 头显建立会话，输入来自手柄
- **Mouse_Input_Adapter**: Interaction_Adapter 在 Desktop_Mode 下的默认实现，将鼠标与键盘事件规范化为 InsertionEvent 与 Deployment_Event
- **Baseline_Hardware**: 最低性能基线硬件，指 Intel Core Ultra 5 125H 级处理器、Intel Arc 集成显卡（无独立显卡）、32 GB 内存的轻薄本
- **Target_Hardware**: 目标性能基线硬件，指配备 NVIDIA RTX 4060 Laptop 级独立显卡的游戏本
- **Haptic_Module**: 可选力反馈子系统，桥接 3D Systems Touch（OpenHaptics）与 Simulation_Core
- **DSA_Renderer**: Presentation_Client 内基于后处理 shader 的数字减影血管造影透视视图
- **Fluoroscopy_State**: DSA_Renderer 的开启/关闭状态，用户通过手柄按钮或键盘按键切换
- **Assessment_Module**: 第 5 层评估组件，采集 Metrics 并写入 SQLite
- **Metrics_Recorder**: Assessment_Module 中负责按时间戳采样并累计指标的子组件
- **Task_Scheduler**: Assessment_Module 中根据 YAML 任务脚本装载 Vessel_Model 与目标段的组件
- **Task_Script**: YAML 格式的任务定义文件，声明起点、目标血管段、时间限制、指标权重
- **Message_Bus**: 基于 ZeroMQ（PUB/SUB + PUSH/PULL）与 MessagePack 的跨进程通信通道
- **Session**: 一次完整训练过程，从加载 Task_Script 起、到用户结束或超时止，是 SQLite 的持久化单位
- **Trainee**: 使用 Simulator 的医学生、神经介入医师或研究人员
- **DSA**: Digital Subtraction Angiography，介入手术中医生观察的 X 光风格影像
- **Physics_Tick**: Simulation_Core 的仿真步
- **Render_Frame**: Presentation_Client 的渲染帧
- **Instrument**: 介入器械的抽象父概念，Guidewire 与 Catheter 是其当前版本的两个具体实现，将来可扩展出支架、弹簧圈、球囊、抽栓装置等更多子类型
- **Instrument_Type**: Instrument 的 instrument_type 字段的取值枚举，当前版本包含 guidewire、catheter，将来可扩展为 stent、coil、balloon、thrombectomy_device 等取值
- **Device_Library**: 由 YAML 或 JSON 文件组成的可扩展器械型号目录，每份文件声明一种可用器械型号的几何、材料与默认行为参数
- **Deployment_Event**: 超越推进-旋转之外的器械动作消息，覆盖释放、展开、回收、分离等高阶器械操作，作为 Message_Bus 上的独立消息类型

## Requirements

### Requirement 1: 血管几何数据准备

**User Story:** 作为 Trainee，我希望系统能加载从公开数据集处理得到的脑血管几何模型，以便在真实解剖结构上进行训练。

#### Acceptance Criteria

1. THE Preprocessing_Module SHALL 接受 STL 格式的三角网格作为 Vessel_Model 输入
2. WHEN 一个 STL 文件被加载, THE Preprocessing_Module SHALL 校验网格是流形（manifold）且无自相交面片
3. IF 网格校验失败, THEN THE Preprocessing_Module SHALL 输出包含失败原因与错误面片索引的错误日志并拒绝加载该模型
4. THE Preprocessing_Module SHALL 支持来自 CADA、IntrA、IXI 三个公开数据集导出的 STL 文件
5. THE Preprocessing_Module SHALL 将处理后的 Vessel_Model 持久化到本地磁盘，供后续 Session 复用

### Requirement 2: 血管中心线与命名段提取

**User Story:** 作为 Trainee，我希望系统提供命名的血管段（ICA、MCA M1、MCA M2）与中心线，以便任务脚本能引用目标血管位置并支持路径评估。

#### Acceptance Criteria

1. WHEN 一个 Vessel_Model 被成功加载, THE Preprocessing_Module SHALL 调用 VMTK 提取 Centerline 并输出有序采样点及每点半径
2. THE Preprocessing_Module SHALL 将 Centerline 分段并允许人工赋予以下命名标签中的任意子集：aortic_arch_entry、ICA_left、ICA_right、MCA_M1_left、MCA_M1_right、MCA_M2_left、MCA_M2_right
3. IF Centerline 提取失败, THEN THE Preprocessing_Module SHALL 保留原始 Vessel_Model 并向用户提示"该模型缺少 Centerline，任务评估中的 path length ratio 指标将不可用"
4. THE Preprocessing_Module SHALL 将 Centerline 与命名标签持久化到与 Vessel_Model 同目录的独立文件中

### Requirement 3: 导丝与导管物理仿真

**User Story:** 作为 Trainee，我希望导丝与导管在虚拟血管中的形变符合物理规律，以便获得接近真实介入操作的反馈。

#### Acceptance Criteria

1. THE Simulation_Core SHALL 使用 SOFA Framework 的 BeamAdapter 插件以 Cosserat/Kirchhoff rod 模型仿真 Guidewire 与 Catheter
2. THE Simulation_Core SHALL 允许在 Task_Script 中配置 Guidewire 与 Catheter 的长度、直径、杨氏模量、泊松比、扭转刚度参数
3. WHEN Trainee 通过 Interaction_Adapter 发送 InsertionEvent(dz, dtheta), THE Simulation_Core SHALL 在下一个 Physics_Tick 内将 Guidewire 或 Catheter 的近端位移量与旋转量作为边界条件应用
4. THE Simulation_Core SHALL 同时维护 Guidewire 与 Catheter 两根器械，Catheter 允许作为 Guidewire 的同轴外套
5. THE Simulation_Core SHALL 在每个 Physics_Tick 向 Message_Bus 发布最新的 Guidewire 与 Catheter 节点坐标序列

### Requirement 4: 血管壁碰撞与约束处理

**User Story:** 作为 Trainee，我希望导丝在碰到血管壁时被约束不能穿透，以便获得真实的空间感和阻力提示。

#### Acceptance Criteria

1. THE Simulation_Core SHALL 将 Vessel_Model 表面视为刚性三角网格并对 Guidewire 与 Catheter 施加 Lagrangian 无穿透约束
2. WHEN Guidewire 或 Catheter 的任意梁节点与 Vessel_Model 表面发生穿透, THE Simulation_Core SHALL 在同一 Physics_Tick 内解算约束并生成一个 Wall_Contact_Event
3. THE Simulation_Core SHALL 在每个 Wall_Contact_Event 中记录发生时刻、接触节点索引、接触位置、接触法向、接触力大小
4. THE Simulation_Core SHALL 将 Wall_Contact_Event 通过 Message_Bus 发布，供 Assessment_Module 订阅
5. IF 一个 Physics_Tick 内检测到超过 32 个同时激活的接触约束, THEN THE Simulation_Core SHALL 记录一条 solver_overload 警告日志并继续运行不崩溃

### Requirement 5: 仿真时间步长与稳定性

**User Story:** 作为 Trainee，我希望物理仿真保持稳定不发散，以便训练过程连续可控。

#### Acceptance Criteria

1. THE Simulation_Core SHALL 以配置文件指定的目标频率推进 Physics_Tick，其默认固定时间步长为 16.67 ms（对应 60 Hz）
2. WHEN 单个 Physics_Tick 的实际计算耗时超过其目标步长的两倍, THE Simulation_Core SHALL 记录一条 tick_overrun 事件并跳过至多 1 个后续 Physics_Tick 以追赶实时
3. IF 连续 10 个 Physics_Tick 均出现 tick_overrun, THEN THE Simulation_Core SHALL 向 Presentation_Client 发送 simulation_degraded 消息并在 Presentation_Client 中显示可读提示
4. THE Simulation_Core SHALL 在 Guidewire 节点最大速度超过 5 m/s 时判定为数值发散，暂停仿真并向 Presentation_Client 发送 simulation_diverged 消息
5. WHEN simulation_diverged 消息被发送, THE Simulation_Core SHALL 允许用户从最近一个稳定状态（不早于 1 秒前的自动快照）恢复

### Requirement 6: 进程间通信

**User Story:** 作为系统集成者，我希望物理仿真进程与表现层进程通过统一的消息通道通信，以便两侧独立开发和替换。

#### Acceptance Criteria

1. THE Message_Bus SHALL 使用 ZeroMQ PUB/SUB 模式广播 Simulation_Core 的状态消息（Instrument 坐标、Wall_Contact_Event、仿真诊断消息）
2. THE Message_Bus SHALL 使用 ZeroMQ PUSH/PULL 模式传输 Presentation_Client 发出的 InsertionEvent 与用户命令
3. THE Message_Bus SHALL 使用 MessagePack 作为消息序列化格式
4. THE Message_Bus SHALL 在同一主机通过 tcp://127.0.0.1 端口对上运行，具体端口通过配置文件指定
5. WHEN 一条状态消息从 Simulation_Core 发出到被 Presentation_Client 反序列化完成, THE Message_Bus SHALL 保证端到端延迟中位数不超过 5 ms
6. THE Message_Bus SHALL 使用与 Runtime_Mode 无关的同一套消息格式与端口约定，使 Desktop_Mode 与 VR_Mode 共用同一 Simulation_Core 实现

### Requirement 7: 表现层渲染与运行模式

**User Story:** 作为一名暂时没有任何 VR 硬件的 Trainee，我希望在普通电脑上以桌面窗口方式直接启动并使用模拟器，并在将来购置 VR 头显后仅通过配置切换即可进入 VR 模式，以便零硬件门槛地立即开始训练。

#### Acceptance Criteria

1. THE Presentation_Client SHALL 使用 Unity 2022 LTS 与 URP 渲染管线部署为运行在 Windows 10/11 x64 或 Ubuntu 22.04 x64 主机上的独立可执行程序
2. THE Presentation_Client SHALL 从配置文件读取 Runtime_Mode 字段，其取值范围为 desktop 与 vr
3. IF 配置文件中未指定 Runtime_Mode, THEN THE Presentation_Client SHALL 采用 desktop 作为默认值
4. WHERE Runtime_Mode 为 desktop, THE Presentation_Client SHALL 在一个可调整大小的普通桌面窗口中渲染场景，且 SHALL NOT 要求安装 VR 运行时、连接 VR 头显或连接力反馈手柄
5. WHERE Runtime_Mode 为 desktop, THE Presentation_Client SHALL 能在 Baseline_Hardware 上成功启动并完成一次完整 Session
6. WHERE Runtime_Mode 为 vr, THE Presentation_Client SHALL 通过 XR Interaction Toolkit 与已连接的 VR 头显建立 XR 会话
7. IF Runtime_Mode 为 vr 但系统未检测到可用的 VR 头显或 VR 运行时, THEN THE Presentation_Client SHALL 记录一条 vr_device_missing 警告、自动回退到 Desktop_Mode、并显示可读提示，且 SHALL NOT 启动失败
8. THE Presentation_Client SHALL 使 Desktop_Mode 与 VR_Mode 共用同一份场景内容、同一份 Message_Bus 订阅逻辑、同一条 Vessel_Model 与 Instrument 渲染代码路径，使模式切换仅需修改配置项
9. THE Presentation_Client SHALL 每 Render_Frame 将来自 Message_Bus 的最新 Instrument 节点坐标渲染为可视管状几何
10. WHEN Render_Frame 频率高于 Physics_Tick 频率, THE Presentation_Client SHALL 在相邻两次 Physics_Tick 的坐标之间进行线性插值以避免视觉抖动

### Requirement 8: VR 手柄输入映射（可选）

**User Story:** 作为将来购置了 VR 头显的 Trainee，我希望通过手柄推、拉、旋转来操控导丝和导管，以便获得比鼠标更接近真实操作的手部动作。

#### Acceptance Criteria

1. WHERE Runtime_Mode 为 vr, THE Interaction_Adapter SHALL 将右手柄扳机键的连续位移量映射为 Guidewire 的插入位移 dz
2. WHERE Runtime_Mode 为 vr, THE Interaction_Adapter SHALL 将右手柄的绕自身轴旋转角映射为 Guidewire 的近端旋转量 dtheta
3. WHERE Runtime_Mode 为 vr, THE Interaction_Adapter SHALL 将左手柄扳机键的连续位移量映射为 Catheter 的插入位移 dz
4. WHERE Runtime_Mode 为 vr, THE Interaction_Adapter SHALL 将每个采样帧的输入组装为 InsertionEvent { device_id, dz, dtheta, timestamp } 并通过 Message_Bus 发送
5. WHERE Runtime_Mode 为 vr, THE Interaction_Adapter SHALL 在软件配置中提供死区阈值参数，默认 dz 死区 0.1 mm、dtheta 死区 1°，小于阈值的输入不生成 InsertionEvent
6. WHERE Runtime_Mode 为 vr AND 一个 Wall_Contact_Event 由 Message_Bus 到达 Presentation_Client, THE Presentation_Client SHALL 根据接触力大小驱动对应手柄的震动马达输出与力大小正相关的震动强度
7. WHERE Runtime_Mode 为 vr, THE Presentation_Client SHALL 允许 Trainee 使用左手柄的摇杆平移场景视点、右手柄的摇杆旋转场景视点

### Requirement 9: 可选力反馈手柄支持

**User Story:** 作为 Trainee，我希望在有 3D Systems Touch 力反馈手柄时能用它替代鼠标或 VR 手柄操控导丝，以便获得真实阻力感。

#### Acceptance Criteria

1. WHERE 3D Systems Touch 力反馈手柄可用并在启动配置中启用, THE Interaction_Adapter SHALL 从 OpenHaptics SDK 采集手柄末端 6 自由度位姿并映射为 InsertionEvent
2. WHERE Haptic_Module 已启用, THE Haptic_Module SHALL 订阅 Simulation_Core 发布的 Wall_Contact_Event 与器械受力，并按 OpenHaptics 建议的至少 1000 Hz 更新率驱动手柄力输出
3. THE Interaction_Adapter SHALL 通过 Adapter Pattern 提供统一接口，使鼠标键盘适配器、VR 手柄适配器与 3D Systems Touch 适配器可在运行时通过配置切换
4. IF 已启用的力反馈手柄在启动时未被系统识别, THEN THE Simulator SHALL 记录一条 haptic_device_missing 警告并自动回退到当前 Runtime_Mode 的默认输入源
5. WHERE Haptic_Module 已启用, THE Haptic_Module SHALL 允许在配置中设置力输出的上限（单位 N），超过上限时输出被截断
6. WHERE 系统未连接任何力反馈手柄, THE Simulator SHALL 仍然通过 Requirement 21 定义的全部桌面鼠标键盘操控功能保持完整可用
7. WHEN 用户在后续版本接入力反馈手柄, THE Simulator SHALL NOT 要求修改 Simulation_Core 或 Assessment_Module 的源码

### Requirement 10: DSA 透视视图

**User Story:** 作为 Trainee，我希望在训练时能切换到 DSA 透视风格视图，以便体验真实介入手术医生依赖的影像。

#### Acceptance Criteria

1. THE DSA_Renderer SHALL 提供一个开启/关闭 Fluoroscopy_State 的用户命令
2. WHERE Runtime_Mode 为 desktop, THE DSA_Renderer SHALL 将 Fluoroscopy_State 切换命令绑定到一个可配置的键盘按键，并将 DRR 风格视图渲染到桌面窗口的视口或独立面板中
3. WHERE Runtime_Mode 为 vr, THE DSA_Renderer SHALL 将 Fluoroscopy_State 切换命令绑定到一个手柄按钮，并将 DRR 风格视图渲染到 VR 视图中
4. WHILE Fluoroscopy_State 为开启, THE DSA_Renderer SHALL 渲染 Vessel_Model 与 Instrument 的近似 DRR 图像，使血管腔与器械呈灰阶负片风格
5. WHILE Fluoroscopy_State 为开启, THE Metrics_Recorder SHALL 累计透视开启时长作为 fluoroscopy_time 指标
6. WHEN Trainee 触发注射造影剂命令, THE DSA_Renderer SHALL 在开启状态下短暂增强血管腔的对比度，且 Metrics_Recorder SHALL 将本次触发累加至 contrast_volume 指标
7. THE DSA_Renderer SHALL 允许用户在配置中调节 DRR 近似的吸收系数与背景亮度参数

### Requirement 11: 任务脚本加载

**User Story:** 作为教学负责人，我希望通过 YAML 文件定义训练任务，以便无需修改代码即可扩展新任务。

#### Acceptance Criteria

1. THE Task_Scheduler SHALL 接受符合本节字段约定的 YAML 格式 Task_Script 文件作为输入
2. THE Task_Script SHALL 包含以下必填字段：task_id、vessel_model、start_position、target、time_limit_s、metrics
3. THE Task_Scheduler SHALL 在加载 Task_Script 时校验其字段完整性与类型正确性
4. IF 一个 Task_Script 字段校验失败, THEN THE Task_Scheduler SHALL 拒绝加载并返回一条包含缺失字段名的错误
5. WHEN Task_Script 加载成功, THE Task_Scheduler SHALL 装载对应的 Vessel_Model、将 Guidewire 与 Catheter 的近端初始化到 start_position、并将本次 Session 与 task_id 关联

### Requirement 12: 评估指标采集

**User Story:** 作为 Trainee，我希望系统在训练过程中记录我的操作指标，以便训练结束后获得客观评估。

#### Acceptance Criteria

1. THE Metrics_Recorder SHALL 在每个 Session 中采集以下指标：procedure_time、fluoroscopy_time、contrast_volume、wall_contact_events、cumulative_force、path_length_ratio、cannulation_attempts
2. THE Metrics_Recorder SHALL 通过订阅 Message_Bus 的 Wall_Contact_Event 计数得到 wall_contact_events
3. THE Metrics_Recorder SHALL 通过对 Wall_Contact_Event 中接触力做时间积分得到 cumulative_force，单位 N·s
4. THE Metrics_Recorder SHALL 在 Session 结束时将 Guidewire 尖端实际轨迹长度除以从 start_position 到 target 的 Centerline 长度计算 path_length_ratio
5. WHEN Guidewire 尖端首次进入并停留在 target 命名段内至少 500 ms, THE Task_Scheduler SHALL 认定当前 cannulation 尝试成功并停止计时
6. WHEN Guidewire 尖端在未达成 target 前离开与 target 段相接的父段边界, THE Metrics_Recorder SHALL 将 cannulation_attempts 计数加一
7. THE Metrics_Recorder SHALL 以与 Runtime_Mode 无关的同一套逻辑采集全部指标，使 Desktop_Mode 与 VR_Mode 的 Session 记录可直接互相比较

### Requirement 13: Session 数据持久化

**User Story:** 作为教学负责人，我希望每次训练的数据被本地保存下来，以便后续导出分析与比较。

#### Acceptance Criteria

1. THE Assessment_Module SHALL 使用 SQLite 单文件数据库作为本地存储，数据库文件路径通过配置项指定
2. WHEN 一个 Session 结束, THE Assessment_Module SHALL 将 task_id、trainee 标识、开始时间、结束时间、终止原因、全部指标数值作为一条记录写入 SQLite
3. THE Assessment_Module SHALL 在每条 Session 记录中额外持久化本次 Session 的 Runtime_Mode 与 input_source 取值
4. THE Assessment_Module SHALL 提供导出功能，将指定时间范围内的 Session 记录导出为 CSV 文件
5. IF SQLite 写入失败, THEN THE Assessment_Module SHALL 将本次 Session 缓存到本地磁盘的备份 JSON 文件并记录错误日志
6. THE Assessment_Module SHALL 不将 Trainee 的姓名或其他真实身份信息作为强制字段，仅接受用户在会话前输入的可选匿名标识符

### Requirement 14: 帧率与延迟性能

**User Story:** 作为使用轻薄本的 Trainee，我希望系统在没有独立显卡的电脑上也能流畅运行，以便无需额外购置硬件即可训练。

#### Acceptance Criteria

1. THE Simulation_Core SHALL 将物理计算主体运行于 CPU，且 SHALL NOT 将独立显卡作为 Desktop_Mode 的运行前置条件
2. WHERE Runtime_Mode 为 desktop AND 运行于 Baseline_Hardware, THE Presentation_Client SHALL 保持 Render_Frame 平均帧率不低于 30 fps, 且 THE Simulation_Core SHALL 保持 Physics_Tick 平均频率不低于 30 Hz
3. WHERE Runtime_Mode 为 desktop AND 运行于 Baseline_Hardware, THE Simulation_Core SHALL 采用一组满足上述帧率要求的默认 Instrument 节点数作为出厂配置
4. WHERE Runtime_Mode 为 desktop AND 运行于 Target_Hardware, THE Presentation_Client SHALL 保持 Render_Frame 平均帧率不低于 60 fps, 且 THE Simulation_Core SHALL 保持 Physics_Tick 平均频率不低于 60 Hz
5. WHERE Runtime_Mode 为 vr AND 运行于 Target_Hardware 或更高配置, THE Presentation_Client SHALL 保持 Render_Frame 平均帧率不低于 72 fps（具体上限取决于所连接头显）, 且 THE Simulation_Core SHALL 保持 Physics_Tick 平均频率不低于 55 Hz
6. WHERE Runtime_Mode 为 desktop, THE Simulator SHALL 在不超过 100 ms 的运动到显示延迟内反映出一次输入对应的 Instrument 位移
7. WHERE Runtime_Mode 为 vr, THE Simulator SHALL 在不超过 50 ms 的运动到显示（motion-to-photon）延迟内反映出一次输入对应的 Instrument 位移
8. IF 实测性能低于当前硬件档位与 Runtime_Mode 对应的下限, THEN THE Simulation_Core SHALL 自适应降低 Instrument 节点数或碰撞求解精度并记录一条性能降级日志
9. THE Presentation_Client SHALL 在两种 Runtime_Mode 下均提供一个诊断叠加层，用于实时显示当前 Render_Frame 帧率、Physics_Tick 频率、Message_Bus 端到端延迟中位数、以及所检测到的硬件档位

### Requirement 15: 可用性与教学可读性

**User Story:** 作为 Trainee，我希望系统的界面清晰易懂，以便无需专门培训即可上手基本功能。

#### Acceptance Criteria

1. THE Presentation_Client SHALL 在首次启动时显示一个引导教程，介绍当前 Runtime_Mode 下的输入映射与任务加载操作
2. WHERE Runtime_Mode 为 desktop, THE 首次启动引导教程 SHALL 呈现 Requirement 21 定义的全部鼠标与键盘绑定
3. THE Presentation_Client SHALL 在每个 Session 开始前显示当前 Task_Script 的说明文本、起点标签、目标段标签、时间限制
4. WHEN Session 结束, THE Presentation_Client SHALL 显示本次 Session 的全部 Metrics 数值与达成/未达成状态
5. THE Presentation_Client SHALL 提供暂停 Session 的用户命令，暂停期间 procedure_time 与 fluoroscopy_time 计时停止
6. THE Presentation_Client SHALL 在检测到 simulation_diverged 或 simulation_degraded 消息时显示中文可读的错误说明与恢复选项
7. WHERE Runtime_Mode 为 desktop, THE Presentation_Client SHALL 将引导教程、任务说明面板、Session 总结面板、暂停控件与错误提示实现为标准桌面 UI 元素，而非仅限 VR 内浮动面板

### Requirement 16: 输入设备可扩展性

**User Story:** 作为器械研发人员，我希望系统能替换或新增输入设备而无需重写物理层，以便集成自研介入手柄进行评估。

#### Acceptance Criteria

1. THE Interaction_Adapter SHALL 定义一个 InsertionEvent 数据结构与一个 IInputSource 接口作为所有输入设备的统一契约
2. THE Interaction_Adapter SHALL 在启动配置中通过一个 input_source 字段选择激活的适配器实现，取值范围包括 keyboard_mouse、vr_controller、touch_haptic
3. IF 配置文件中未指定 input_source, THEN THE Interaction_Adapter SHALL 采用 keyboard_mouse 作为默认值
4. THE Interaction_Adapter SHALL 将 vr_controller 与 touch_haptic 视为仅在对应硬件存在时才被选用的可选适配器
5. WHERE input_source 被设置为 keyboard_mouse, THE Interaction_Adapter SHALL 激活 Mouse_Input_Adapter，其键位映射通过配置文件指定
6. THE Interaction_Adapter SHALL 允许在不修改 Simulation_Core 或 Presentation_Client 源码的前提下新增一个第四种适配器实现

### Requirement 17: 可测试性

**User Story:** 作为开发者，我希望核心模块具备自动化测试基础设施，以便对物理与评估逻辑做回归。

#### Acceptance Criteria

1. THE Simulation_Core SHALL 提供一个无 GUI 的批处理模式，可从命令行以给定 Task_Script 与预录制 InsertionEvent 序列驱动仿真并输出终态指标
2. THE Assessment_Module SHALL 提供一组可导入的公共函数用于从给定的 Wall_Contact_Event 序列与轨迹点序列计算 wall_contact_events、cumulative_force、path_length_ratio 指标
3. THE Preprocessing_Module SHALL 对每个受支持的公开数据集提供至少一份内置的样例 Vessel_Model 与 Centerline，用于单元测试与演示
4. THE Interaction_Adapter SHALL 允许通过一个内存回放接口注入 InsertionEvent 序列，绕过硬件在 CI 环境下执行端到端脚本
5. THE Simulator SHALL 允许在无 VR 头显与无力反馈手柄的 CI 环境中执行 Desktop_Mode 的端到端自动化测试

### Requirement 18: 部署与运行环境

**User Story:** 作为教师，我希望在一台普通笔记本电脑上就能完整运行系统，以便课堂演示与答辩。

#### Acceptance Criteria

1. THE Simulator SHALL 部署为运行在同一台主机上的两个进程（Simulation_Core 与 Presentation_Client），通过本地 Message_Bus 通信
2. THE Simulator SHALL 支持 Windows 10/11 x64 与 Ubuntu 22.04 x64 两种目标操作系统
3. THE Simulator SHALL 在 Baseline_Hardware 上以 Desktop_Mode 完整启动并可用，且 SHALL NOT 要求 VR 头显、力反馈手柄或独立显卡
4. THE Simulator SHALL 通过一个启动脚本或启动器分别拉起 Simulation_Core 与 Presentation_Client，并在其中任一进程退出时终止另一进程
5. THE Simulator SHALL 将所有运行时配置集中在一份 YAML 或 JSON 配置文件中，包括 runtime_mode、Message_Bus 端口、数据库路径、input_source 选择、力反馈开关
6. THE 配置文件中的 runtime_mode 字段 SHALL 以 desktop 为默认值

### Requirement 19: 数据来源合规性

**User Story:** 作为毕业设计负责人，我希望系统只使用合规的数据来源，以避免伦理审批与数据保护问题。

#### Acceptance Criteria

1. THE Simulator SHALL 仅接受来自公开数据集 CADA、IntrA、IXI 或用户明确声明为合成/公开的 STL 文件作为 Vessel_Model 输入
2. IF 用户尝试加载的 STL 文件伴随的元数据表明其来源为医院或未脱敏临床数据, THEN THE Preprocessing_Module SHALL 拒绝加载并显示合规性提示
3. THE Assessment_Module SHALL 不采集 Trainee 的姓名、身份证号、医院编号或任何可直接识别自然人的字段
4. THE Simulator SHALL 在文档与启动界面明示"本系统仅供教学与研究，不能替代真实临床训练与临床决策"

### Requirement 20: 器械抽象与高阶器械扩展位

**User Story:** 作为系统架构师，我希望在当前版本就为将来加入的高阶介入器械（支架、弹簧圈、球囊、抽栓装置）预留抽象接口与消息通道，以便后续版本能在不重写物理核、交互层与评估模块的前提下增量扩展器械种类。

#### Acceptance Criteria

1. THE Simulation_Core SHALL 定义一个 Instrument 抽象类型，其字段包括 instrument_id（唯一标识）、instrument_type（枚举，取值范围由 Instrument_Type 定义）、geometry_spec（几何参数）、material_spec（材料参数）、initial_pose（初始位姿）、attached_parent（父 Instrument 引用，允许为空）
2. THE Simulation_Core SHALL 将 Guidewire 与 Catheter 表达为 Instrument 抽象的两个具体子类型，两者共享同一份边界条件驱动接口与状态发布消息格式
3. THE Simulation_Core SHALL 允许在同一个 Session 中共存多个 Instrument 实例，并 SHALL 使用 attached_parent 字段表示同轴包含关系（例如 Guidewire 位于 Catheter 内、Catheter 位于外鞘 Sheath 内）
4. THE Simulator SHALL 提供一个 Device_Library 目录，其内容由 YAML 或 JSON 文件组成，每份文件声明一种可用器械型号并至少包含 instrument_type、geometry_spec、material_spec、default_behavior 四个字段
5. WHERE 后续版本新增一个 instrument_type 取值（例如 stent、coil、balloon、thrombectomy_device）, THE Simulator SHALL 支持通过仅新增一份 Device_Library 型号文件与在 Simulation_Core 中注册一个新的 Instrument 子类型完成该扩展，同时保持 Guidewire 与 Catheter 既有实现文件的内容原样不动
6. THE Message_Bus SHALL 定义一种 Deployment_Event 消息类型，其字段包括 instrument_id、deployment_kind（取值范围为 release、expand、retract、detach）、trigger_time、parameters
7. THE Presentation_Client SHALL 订阅 Message_Bus 上发布的 Deployment_Event 消息并将其分发至对应 Instrument 的可视化组件
8. THE Task_Script SHALL 支持一个可选的 required_deployment 字段，用于声明本任务在 cannulation 判定之外附加的器械释放、展开、回收或分离达成准则
9. WHERE Task_Script 中出现 required_deployment 字段, THE Task_Scheduler SHALL 将其满足状态作为本次 Session 任务成功判定的必要条件之一
10. THE Interaction_Adapter SHALL 允许在启动配置中将手柄按钮或键盘按键绑定到 Deployment_Event 触发命令，且该绑定 SHALL 独立于具体的 instrument_type 与 Runtime_Mode
11. THE Task_Script SHALL 支持一个可选的 metrics_extensions 字段，用于承载与具体 instrument_type 关联的扩展指标（例如 stent_deployment_accuracy_mm）
12. WHERE Task_Script 中出现 metrics_extensions 字段, THE Assessment_Module SHALL 在本版本中将该字段作为扩展预留位保留其结构定义，具体扩展指标的计算由后续版本实现

### Requirement 21: 桌面模式鼠标与键盘操控

**User Story:** 作为没有 VR 头显与力反馈手柄的 Trainee，我希望仅用鼠标和键盘就能在普通电脑上完整操控导丝与导管，以便立即开始训练，并在将来购置 VR 硬件后无缝升级。

#### Acceptance Criteria

1. WHERE Runtime_Mode 为 desktop, THE Mouse_Input_Adapter SHALL 作为默认激活的输入源，且 SHALL NOT 要求任何除鼠标与键盘之外的额外硬件
2. WHERE Runtime_Mode 为 desktop, THE Mouse_Input_Adapter SHALL 将数字键 1 绑定为选中 Guidewire 为当前活动 Instrument、数字键 2 绑定为选中 Catheter 为当前活动 Instrument
3. THE Presentation_Client SHALL 在 HUD 中持续显示当前活动 Instrument 的名称与类型
4. WHERE 后续版本新增 Instrument_Type, THE Mouse_Input_Adapter SHALL 支持将其绑定到后续的数字键位，且该绑定通过配置文件声明
5. WHEN 用户向前滚动鼠标滚轮, THE Mouse_Input_Adapter SHALL 将当前活动 Instrument 的近端推进一个可配置步长，其默认值为每一档 1 mm
6. WHEN 用户向后滚动鼠标滚轮, THE Mouse_Input_Adapter SHALL 将当前活动 Instrument 的近端回撤一个与推进相同的可配置步长
7. WHILE 用户按住鼠标中键并沿垂直方向拖拽, THE Mouse_Input_Adapter SHALL 按与拖拽距离成正比的速率连续推进或回撤当前活动 Instrument，其比例系数通过配置项指定
8. WHILE 用户按住鼠标右键并沿水平方向拖拽, THE Mouse_Input_Adapter SHALL 按与拖拽距离成正比的角度绕长轴旋转当前活动 Instrument 的近端，其每像素对应角度通过配置项指定
9. IF 用户的回撤操作将使当前活动 Instrument 的近端越过其初始原点, THEN THE Mouse_Input_Adapter SHALL 在原点处截断该操作并不再产生进一步回撤
10. THE Mouse_Input_Adapter SHALL 将每一次鼠标与键盘输入规范化为 Requirement 16 定义的同一 InsertionEvent { device_id, dz, dtheta, timestamp } 结构，使 Simulation_Core 无法区分输入来源
11. WHILE 用户按住鼠标左键拖拽, THE Presentation_Client SHALL 使相机围绕 Vessel_Model 做轨道旋转
12. WHILE 用户按住 Shift 并按住鼠标左键拖拽, THE Presentation_Client SHALL 在视图平面内平移相机
13. WHILE 用户按住 Ctrl 并滚动鼠标滚轮, THE Presentation_Client SHALL 缩放相机视距，且该操作 SHALL NOT 触发 Instrument 的推进或回撤
14. WHEN 用户按下 F 键, THE Presentation_Client SHALL 调整相机使整个 Vessel_Model 完整位于视野内
15. WHEN 用户按下 T 键, THE Presentation_Client SHALL 切换跟随当前活动 Instrument 尖端的相机模式
16. WHERE Runtime_Mode 为 desktop, THE Mouse_Input_Adapter SHALL 提供可配置的键盘绑定用于发出 Requirement 20 定义的 Deployment_Event，且该绑定独立于 instrument_type
17. WHERE Runtime_Mode 为 desktop, THE Mouse_Input_Adapter SHALL 提供一个可配置的键盘绑定用于切换 Requirement 10 定义的 Fluoroscopy_State，以及另一个键盘绑定用于触发注射造影剂命令
18. WHERE Runtime_Mode 为 desktop, THE Mouse_Input_Adapter SHALL 提供一个可配置的键盘绑定用于开始与结束一个 Session
19. WHEN 用户按下 H 键, THE Presentation_Client SHALL 切换一个列出全部鼠标与键盘绑定的帮助叠加层
20. WHERE Runtime_Mode 为 desktop AND 一个 Wall_Contact_Event 由 Message_Bus 到达 Presentation_Client, THE Presentation_Client SHALL 将接触区域高亮显示至少 200 ms 以替代震动反馈
21. WHERE Runtime_Mode 为 desktop, THE Presentation_Client SHALL 在 HUD 中实时显示当前接触力大小数值
22. THE Mouse_Input_Adapter SHALL 允许通过配置文件重新映射其全部键盘按键与鼠标按键绑定

## Out of Scope

以下功能明确不属于本毕业设计范围，将在后续工作或后续版本中考虑：

- **多人协同训练**：不支持多台设备联机的教师-学员同场景操作
- **云端部署与远程会话**：不支持将 Simulation_Core 放到远程服务器由多个 Presentation_Client 接入
- **未脱敏真实临床数据**：不接受任何未脱敏或未获伦理批准的患者影像与几何
- **高阶介入器械操作（本版本不实现）**：不实现支架释放、弹簧圈栓塞、球囊扩张、抽栓装置等操作的物理与视觉，仅覆盖导丝与导管的推进、回撤、旋转。Simulation_Core 与 Device_Library 已通过 Requirement 20 预留 Instrument 抽象、Instrument_Type 枚举与 Deployment_Event 消息类型，作为后续版本增量扩展的支撑
- **患者影像自动分割**：不实现端到端自动化血管分割，血管几何由 3D Slicer 半自动流程离线生成
- **真实血流仿真**：不实现血流动力学 CFD 计算，血液对器械的作用不建模
- **VR_Mode 的实机验证**：本版本开发期间不具备 VR 头显硬件，VR_Mode 仅按 Requirement 7 与 Requirement 8 实现代码路径与配置开关，其实机帧率与舒适度验证在用户购置头显后进行。Desktop_Mode 是本版本正式验收与答辩演示的交付形态
- **VR 舒适性专项功能**：不实现传送式移动、视野渐晕、坐姿/站姿标定等 VR 专属防晕动功能，这些属于后续 VR_Mode 工作
- **移动端与独立式 VR 部署**：不将 Presentation_Client 打包运行在头显的独立 Android 侧，将来接入的头显仅作为 PCVR 头显使用
- **临床级验证**：本系统不进行临床有效性验证，不作为医疗器械申报
