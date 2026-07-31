# Design Document

## Overview

本文档给出 Cerebrovascular Intervention Virtual Reality Simulator（以下简称 Simulator）的技术设计。设计目标是在**一台无独立显卡的轻薄本上以桌面模式完整交付**全部训练、透视与评估能力，同时把 VR 头显、力反馈手柄、高阶介入器械三类未来增强预先收敛到配置项与抽象接口上，使其接入不需要改动物理仿真核与评估模块。

### 设计目标（按优先级）

1. **桌面优先可交付**：`runtime_mode: desktop` 是默认路径，鼠标键盘即可完成一次完整 Session（Req 7、14、18、21）。
2. **模式无关核**：Simulation_Core 与 Assessment_Module 不感知 Runtime_Mode，Desktop 与 VR 共用同一份消息格式、同一份指标逻辑，使两种模式的 Session 记录可直接比较（Req 6.6、7.8、12.7）。
3. **可替换边缘**：输入设备（鼠标/VR 手柄/力反馈手柄）、器械型号、任务脚本三处均为数据驱动或适配器驱动的扩展点（Req 9、11、16、20）。
4. **可测试性优先**：物理后端可被桩件替换，评估指标为纯函数，端到端流程可在无 GUI、无 SOFA、无硬件的 CI 中跑通（Req 17）。
5. **降级而非崩溃**：性能不足、设备缺失、数值发散、写库失败一律降级并给出中文可读提示，不以启动失败或崩溃收场（Req 5、7.7、9.4、13.5、14.8）。

### 关键设计决策

| 决策 | 选择 | 理由 |
|---|---|---|
| 进程划分 | 两进程：`sim`（Python）+ `client`（Unity） | Req 18.1 限定同主机两进程；SOFA 的 Python 脚本化能力（SofaPython3）与 Unity 的渲染能力各取所长 |
| Assessment_Module 归属 | 放在 `sim` 进程内 | 指标依赖接触力、尖端轨迹与 Centerline 几何，放在物理侧可结构性保证「指标与 Runtime_Mode 无关」（Req 12.7），且天然满足无 GUI 批处理（Req 17.1） |
| 透视/造影/Session 控制 | 由 client 发命令、由 sim 侧计时与累计 | 使 `fluoroscopy_time`、`contrast_volume` 的口径在两种模式下完全一致（Req 10.5、10.6） |
| 物理后端 | `ISimulationBackend` 抽象，`SofaBackend` + `KinematicStubBackend` | 让 Message_Bus、任务调度、评估、UI 的端到端测试不依赖 SOFA 安装（Req 17.4、17.5） |
| 表现层纯逻辑 | 抽到 netstandard2.1 类库 `CerebroVR.Core` | 输入归一化、插值、键位解析等可在 Unity 之外用 `dotnet test` + 属性测试验证 |
| 器械抽象 | Python 侧注册表 + 文件式 Device_Library | 新增 instrument_type 只需「加一份 YAML + 注册一个子类」，导丝/导管既有文件不动（Req 20.5） |
| 单位制 | mm–N–s 一致单位制（杨氏模量 MPa = N/mm²，质量 tonne，密度 t/mm³） | 有限元常用一致单位制，避免 BeamAdapter 参数量级踩坑；集中在 `units.py` 声明 |
| 序列化 | MessagePack（Python `msgpack` / C# `MessagePack-CSharp`），坐标用 float32 扁平数组 | 每秒 60 帧、每帧数百浮点，二进制格式满足 5 ms 端到端延迟中位数（Req 6.5） |

### 技术栈落位

| 层 | 组件 | 实现技术 |
|---|---|---|
| 1 数据层 | Preprocessing_Module | Python 3.10 CLI + VMTK（`vmtkcenterlines` / `vmtkbranchextractor` 命令管线）+ VTK/trimesh 做网格校验；3D Slicer 为离线人工分割步骤（不在可执行范围内） |
| 2 物理仿真核 | Simulation_Core | Python 3.10 + SofaPython3 + BeamAdapter（Kirchhoff/Cosserat rod），CPU 求解，无 GUI |
| 3 交互层 | Interaction_Adapter | Unity C#（鼠标键盘、XR Interaction Toolkit 手柄）+ Python/OpenHaptics 侧的 Haptic_Module |
| 4 表现层 | Presentation_Client | Unity 2022.3 LTS + URP + NetMQ + MessagePack-CSharp；DSA_Renderer 为 URP Renderer Feature |
| 5 评估层 | Assessment_Module | Python + SQLite（`sqlite3`）+ PyYAML；指标口径依据 Aggarwal 等人提出的介入 proficiency metrics |
| 跨层 | Message_Bus | ZeroMQ：PUB/SUB 广播状态，PUSH/PULL 上行输入（`pyzmq` / NetMQ） |

参考资料：[SOFA Framework](https://www.sofa-framework.org/)、[BeamAdapter 插件（基于 Kirchhoff rod 理论的一维柔性结构仿真）](https://github.com/sofa-framework/BeamAdapter)、[SofaPython3](https://github.com/sofa-framework/SofaPython3)、[VMTK 中心线教程](http://www.vmtk.org/tutorials/Centerlines.html)、[ZeroMQ](https://zeromq.org/)、[MessagePack](https://msgpack.org/)。（以上内容均经改写以符合授权要求）

### 代码与资产目录结构

```
BYSJ/
├─ config/simulator.yaml            # 唯一运行时配置（Req 18.5）
├─ data/
│  ├─ models/<model_id>/            # mesh.stl, centerline.json, segments.json, provenance.json
│  ├─ tasks/*.yaml                  # Task_Script
│  ├─ devices/*.yaml                # Device_Library（Req 20.4）
│  └─ samples/{cada,intra,ixi}/     # 内置样例模型（Req 17.3）
├─ sim/                             # Python 进程
│  ├─ bus/        schema.py envelope.py publisher.py puller.py
│  ├─ core/       backend.py sofa_backend.py stub_backend.py scene_builder.py
│  │              instruments/ registry.py base.py guidewire.py catheter.py
│  │              tick_scheduler.py snapshot_ring.py governor.py contacts.py
│  ├─ assessment/ session_runner.py metrics.py task_script.py segment_locator.py
│  │              store_sqlite.py store_json_fallback.py export_csv.py
│  ├─ preprocess/ mesh_validate.py centerline.py provenance.py cli.py
│  ├─ haptics/    haptic_module.py            # 可选，默认关闭
│  └─ cli/        run_sim.py batch.py preprocess.py export.py
├─ dotnet/CerebroVR.Core/            # netstandard2.1 纯逻辑库（被 Unity 引用）
│  ├─ Input/ InsertionAccumulator.cs KeyBindingTable.cs MouseInputAdapter.cs
│  ├─ Bus/   MessageSchema.cs LatencyMonitor.cs
│  └─ View/  StateInterpolator.cs CameraFit.cs
├─ unity/CerebroVR/                  # Unity 工程（Shell、渲染、UI、XR）
├─ launcher/run.py                   # 双进程启动器（Req 18.4）
└─ tests/                            # pytest+hypothesis / dotnet test+CsCheck / Unity Test Framework
```

## Architecture

### 五层结构与进程边界

```mermaid
graph TB
    subgraph Offline["离线（人工 + CLI，非运行时）"]
        SL[3D Slicer 半自动分割]
        PRE[Preprocessing_Module<br/>网格校验 + VMTK Centerline + 命名段]
        SL -->|STL| PRE
        PRE -->|mesh/centerline/segments/provenance| ASSET[(data/models)]
    end

    subgraph SimProc["进程 A: sim (Python, CPU)"]
        TS[TickScheduler]
        BE[ISimulationBackend<br/>SofaBackend / StubBackend]
        INS[Instrument Registry<br/>Guidewire / Catheter]
        CC[ContactCollector]
        GOV[PerformanceGovernor]
        SNAP[SnapshotRing]
        SR[SessionRunner<br/>Task_Scheduler]
        MR[Metrics_Recorder]
        DB[(SQLite)]
        HAP[Haptic_Module<br/>可选 1 kHz 线程]
        TS --> BE --> CC
        INS --> BE
        BE --> GOV
        BE --> SNAP
        CC --> MR
        SR --> MR --> DB
        CC --> HAP
    end

    subgraph Bus["Message_Bus (ZeroMQ + MessagePack, tcp://127.0.0.1)"]
        PUB[["PUB :5555<br/>state.* diag.* session.*"]]
        PULL[["PULL :5556<br/>commands"]]
    end

    subgraph ClientProc["进程 B: client (Unity 2022 LTS + URP)"]
        SUB[BusSubscriber + LatencyMonitor]
        STORE[SimulationStateStore<br/>+ StateInterpolator]
        TUBE[InstrumentTubeRenderer]
        VES[VesselRenderer]
        DSAR[DSA_Renderer<br/>URP Renderer Feature]
        SHELL{IPresentationShell}
        DESK[DesktopShell<br/>窗口 + UI Toolkit HUD]
        VRS[VrShell<br/>XR Interaction Toolkit]
        IA[Interaction_Adapter<br/>IInputSource]
        MOUSE[Mouse_Input_Adapter]
        VRC[VrControllerAdapter]
        REPLAY[ReplayInputSource]
        SUB --> STORE --> TUBE
        STORE --> DSAR
        VES --> DSAR
        SHELL --> DESK
        SHELL --> VRS
        IA --> MOUSE
        IA --> VRC
        IA --> REPLAY
    end

    ASSET --> BE
    ASSET --> VES
    SimProc --> PUB --> SUB
    IA --> PULL --> SimProc
    HAP -.->|OpenHaptics, 可选| TOUCH[3D Systems Touch]
```

**边界约定**：Simulation_Core 与 Assessment_Module 位于同一进程但相互只通过内部事件接口耦合（`ContactCollector` → `MetricsRecorder`），保证 Req 17.2 要求的评估函数可脱离 SOFA 单独导入。Presentation_Client 内部把「与模式相关」的部分收在 `IPresentationShell` 与 `IInputSource` 两个接口后面，其余渲染与订阅代码只有一份（Req 7.8）。

### 单帧数据流

```mermaid
sequenceDiagram
    participant U as Trainee
    participant IA as Interaction_Adapter (client)
    participant PULL as ZMQ PUSH/PULL
    participant SC as Simulation_Core
    participant MR as Metrics_Recorder
    participant PUB as ZMQ PUB/SUB
    participant PC as Presentation_Client

    U->>IA: 滚轮 / 中键拖拽 / 右键拖拽 / 手柄扳机
    IA->>IA: 死区过滤 + 步长换算 + 原点截断
    IA->>PULL: InsertionEvent{device_id, dz, dtheta, timestamp}
    PULL->>SC: 非阻塞收取本 tick 全部命令并按 device_id 聚合
    SC->>SC: 应用近端边界条件 → Physics_Tick(dt=16.67 ms) → 约束求解
    SC->>MR: WallContactEvent[] + 尖端位置 + tick 诊断
    SC->>PUB: state.instruments / state.contacts / diag.*
    PUB->>PC: 反序列化 → StateInterpolator 缓冲
    PC->>PC: 每 Render_Frame 在最近两帧间线性插值 → 管状网格 / DSA 后处理 / HUD
```

### Runtime_Mode 与输入源解析

模式解析是一个**全函数**：任何配置与任何硬件在位情况都必须解析出一个可运行组合，绝不抛出启动失败（Req 7.3、7.7、9.4、16.3）。

```mermaid
flowchart TD
    A[读取 config] --> B{runtime_mode 字段存在?}
    B -- 否/非法 --> C[requested = desktop]
    B -- 是 --> D[requested = 配置值]
    C --> E{requested == vr?}
    D --> E
    E -- 否 --> F[effective_mode = desktop]
    E -- 是 --> G{检测到 VR 运行时与头显?}
    G -- 是 --> H[effective_mode = vr]
    G -- 否 --> I[记录 vr_device_missing<br/>提示后回退] --> F
    F --> J{input_source 可用?}
    H --> J
    J -- touch_haptic 不可用 --> K[记录 haptic_device_missing] --> L[回退到该模式默认输入源<br/>desktop→keyboard_mouse, vr→vr_controller]
    J -- vr_controller 且 effective_mode==desktop --> L
    J -- 可用 --> M[input_source 生效]
    L --> M
```

### Session 生命周期

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Loading: SessionCommand(start, task_id)
    Loading --> Idle: Task_Script 校验失败（返回缺失字段名）
    Loading --> Running: 装载 Vessel_Model + 器械归位 start_position
    Running --> Paused: SessionCommand(pause)
    Paused --> Running: SessionCommand(resume)
    Running --> Diverged: max|v| > 5 m/s
    Diverged --> Running: RecoveryCommand(restore_snapshot)
    Diverged --> Finished: RecoveryCommand(abort)
    Running --> Finished: 尖端驻留 target ≥500 ms 且 required_deployment 满足
    Running --> Finished: 超过 time_limit_s
    Running --> Finished: SessionCommand(end)
    Finished --> Idle: 写入 SQLite 并发布 session.summary
```

计时口径：`procedure_time` 与 `fluoroscopy_time` 只在 `Running` 状态推进，`Paused` 与 `Diverged` 状态冻结（Req 15.5）。

## Components and Interfaces

### 第 1 层：Preprocessing_Module

CLI 入口：`python -m sim.cli.preprocess --input a.stl --dataset CADA --out data/models/<model_id>`。

```python
class MeshValidationIssue(TypedDict):
    kind: Literal["non_manifold_edge", "self_intersection", "open_boundary", "degenerate_face"]
    face_indices: list[int]
    detail: str

class MeshValidator:
    def validate(self, mesh: TriangleMesh) -> list[MeshValidationIssue]: ...
    # 非流形：存在被 !=2 个面共享的边；自相交：VTK 相交检测命中的面片对

class ProvenanceGate:
    ALLOWED = {"CADA", "IntrA", "IXI", "synthetic", "user_declared_public"}
    def check(self, meta: ProvenanceMeta) -> Result[None, ComplianceError]: ...
    # meta.source 不在白名单，或 meta 含 hospital/patient_id/phi 标记 → 拒绝（Req 19.1、19.2）

class CenterlineExtractor:
    def extract(self, mesh_path: Path) -> Result[Centerline, ExtractionError]: ...
    # 调用 vmtkcenterlines --pipe vmtkbranchextractor，解析 vtp → 有序采样点 + MaximumInscribedSphereRadius
    def label(self, cl: Centerline, mapping: dict[int, SegmentLabel]) -> Centerline: ...
```

- 校验失败 → 输出含失败原因与错误面片索引的错误日志并拒绝加载（Req 1.2、1.3）。
- Centerline 提取失败 → 保留 `mesh.stl`，写入 `segments.json` 的 `centerline_available: false`，并向用户提示 path length ratio 不可用（Req 2.3）。
- 产物落盘到同一 `model_id` 目录下的独立文件，供后续 Session 复用（Req 1.5、2.4）。
- 每个受支持数据集内置一份小体量样例（`data/samples/`），既作单元测试夹具也作演示模型（Req 17.3）。

### 第 2 层：Simulation_Core

```python
class ISimulationBackend(Protocol):
    def load_scene(self, model: VesselAsset, instruments: list[InstrumentSpec], cfg: PhysicsConfig) -> None: ...
    def apply_boundary(self, instrument_id: str, dz_mm: float, dtheta_rad: float) -> None: ...
    def step(self, dt_s: float) -> TickResult: ...      # 节点坐标 + 接触 + 求解统计
    def snapshot(self) -> bytes: ...
    def restore(self, blob: bytes) -> None: ...
    def set_resolution(self, level: DegradationLevel) -> None: ...
```

`SofaBackend` 用 SofaPython3 构建场景图，典型组件组合（以 BeamAdapter 官方示例场景为基准，具体组件名随插件版本核对）：

| 角色 | 组件 |
|---|---|
| 动画循环与约束 | `FreeMotionAnimationLoop` + `GenericConstraintSolver` |
| 时间积分与线性求解 | `EulerImplicitSolver` + `BTDLinearSolver`（梁的块三对角结构） |
| 器械几何/材料 | `WireRestShape`（长度、直径、杨氏模量、泊松比）+ `WireBeamInterpolation` |
| 器械力学 | `AdaptiveBeamForceFieldAndMass` |
| 近端驱动 | `InterventionalRadiologyController`（按 tick 写入插入长度与旋转量，实现同轴多器械） |
| 碰撞 | `CollisionPipeline` + `BruteForceBroadPhase` + `BVHNarrowPhase` + `LocalMinDistance` + 摩擦接触约束；器械侧 `PointCollisionModel`/`LineCollisionModel` 经 `AdaptiveBeamMapping` 生成，血管侧 `TriangleCollisionModel(moving=false, simulated=false)` |

`KinematicStubBackend` 不依赖 SOFA：把器械沿 Centerline 按插入长度解析推进，用「尖端到血管壁距离 < 阈值」合成 WallContactEvent。它使 Message_Bus、任务、指标、UI 的端到端脚本可在 CI 中运行（Req 17.4、17.5）。

**Instrument 抽象与注册表（Req 20.1–20.5）**

```python
@dataclass(frozen=True)
class InstrumentSpec:
    instrument_id: str
    instrument_type: str                 # guidewire | catheter | (未来) stent/coil/balloon/...
    geometry_spec: GeometrySpec          # length_mm, outer_diameter_mm, inner_diameter_mm, num_edges
    material_spec: MaterialSpec          # young_modulus_mpa, poisson_ratio, torsion_stiffness
    initial_pose: Pose                   # position_mm + orientation_quat
    attached_parent: str | None          # 同轴包含关系；None 表示最外层

class Instrument(ABC):
    spec: InstrumentSpec
    @abstractmethod
    def build(self, scene: SceneHandle) -> None: ...
    def drive(self, dz_mm: float, dtheta_rad: float) -> None: ...        # 共享的边界条件驱动接口
    def publish_state(self) -> InstrumentState: ...                       # 共享的状态消息格式
    def on_deployment(self, ev: DeploymentEvent) -> None: return None     # 默认忽略（本版本导丝/导管）

INSTRUMENT_REGISTRY: dict[str, type[Instrument]] = {}
def register_instrument(type_name: str): ...   # 装饰器；guidewire.py / catheter.py 各注册一次
```

扩展路径固定为两步：新增一份 `data/devices/*.yaml` 型号文件 + 新增一个 `sim/core/instruments/<new>.py` 并调用 `register_instrument`。`guidewire.py`、`catheter.py`、`base.py`、`registry.py` 内容不变（Req 20.5）。`attached_parent` 必须构成森林（无环、父存在），`SceneBuilder` 按拓扑序构建（Req 20.3）。

**调度、稳定性与性能治理**

```python
class TickScheduler:                 # 纯逻辑，可独立测试
    target_dt_s: float = 0.01667     # Req 5.1 默认 60 Hz，可配置
    def on_tick_measured(self, elapsed_s: float) -> TickDecision: ...
    # elapsed > 2*target_dt → 记 tick_overrun，最多跳过 1 个后续 tick 追赶（Req 5.2）
    # 连续 10 次 overrun → 发布 simulation_degraded（同一段连续区间内只发一次，Req 5.3）

class DivergenceMonitor:
    max_node_speed_mm_s: float = 5000.0     # 5 m/s（Req 5.4）
    def check(self, velocities) -> bool: ...

class SnapshotRing:                  # 1 Hz 自动快照，保留最近 2 份（Req 5.5）
    def maybe_capture(self, t_sim: float, blob: bytes) -> None: ...
    def latest_within(self, max_age_s: float) -> Snapshot | None: ...

class PerformanceGovernor:           # Req 14.8
    # Level 0 出厂默认 → L1 降低 Instrument 节点数 → L2 放宽碰撞求解精度
    # → L3 进一步降节点数并降目标频率；单调不可逆升级，触底后仅记录日志
    def evaluate(self, fps: float, hz: float, tier: HardwareTier, mode: RuntimeMode) -> DegradationLevel: ...
```

`ContactCollector` 在约束求解后读取激活约束，产出 `WallContactEvent`（接触力由约束乘子除以 dt 得到）；同一 tick 激活约束数 > 32 时记录一条 `solver_overload` 警告并继续运行（Req 4.5）。

**批处理模式（Req 17.1）**：`python -m sim.cli.batch --task T.yaml --events rec.msgpack --out metrics.json`，不启动 ZMQ 发布、不需要 client，直接把预录制 InsertionEvent 序列灌入 backend 并输出终态指标。

### 第 3 层：Interaction_Adapter

统一契约（`CerebroVR.Core/Input`，C# 侧；Python 侧仅在回放与批处理中镜像同一结构）：

```csharp
public interface IInputSource {
    string SourceId { get; }                 // keyboard_mouse | vr_controller | touch_haptic | replay
    bool IsAvailable();                      // 硬件在位检测，用于回退决策
    void Initialize(InputConfig cfg);
    IEnumerable<InsertionEvent> Poll(float deltaTime);   // 已完成死区过滤与步长换算
    IEnumerable<CommandEvent> PollCommands();            // Deployment / Fluoroscopy / Contrast / Session
}
```

`Mouse_Input_Adapter`（Desktop 默认，Req 21）行为规约：

| 输入 | 动作 | 配置项 |
|---|---|---|
| 数字键 1 / 2 | 选中 Guidewire / Catheter 为活动 Instrument | `bindings.select_instrument`（可扩展到更多键位，Req 21.4） |
| 滚轮前 / 后 | 活动 Instrument 推进 / 回撤一步长，默认 1 mm/档 | `mouse.wheel_step_mm` |
| 按住中键垂直拖拽 | 按拖拽距离成正比连续推进/回撤 | `mouse.drag_advance_mm_per_px` |
| 按住右键水平拖拽 | 按拖拽距离成正比绕长轴旋转 | `mouse.drag_rotate_deg_per_px` |
| 左键拖拽 / Shift+左键 / Ctrl+滚轮 | 相机轨道旋转 / 平移 / 缩放（**不产生 InsertionEvent**） | — |
| F / T / H | 视野内适配 / 跟随尖端 / 帮助叠加层 | — |
| 可配置键 | Deployment_Event、透视开关、造影注射、Session 开始/结束 | `bindings.*`（Req 21.16–21.18） |

```csharp
public sealed class InsertionAccumulator {   // 纯逻辑：原点截断与死区
    public float InsertionMm { get; private set; }        // 相对初始原点，恒 >= 0（Req 21.9）
    public InsertionEvent? Accumulate(float rawDzMm, float rawDthetaDeg);
    // clamp: InsertionMm + dz < 0 → dz = -InsertionMm；截断后为 0 且无旋转量则不发事件
    // 死区: |dz| < dz_deadzone_mm(0.1) 且 |dtheta| < dtheta_deadzone_deg(1.0) → 不发事件（Req 8.5）
}

public sealed class KeyBindingTable {        // 全部绑定可重映射（Req 21.22、16.2）
    public static Result<KeyBindingTable, BindingError> FromConfig(BindingConfig cfg);
    public ActionId? Resolve(InputChord chord);           // 冲突绑定在加载期报错
}
```

- `VrControllerAdapter`：右手柄扳机连续位移 → Guidewire 的 dz、右手柄自转角 → dtheta、左手柄扳机 → Catheter 的 dz；摇杆用于视点平移/旋转；`WallContactEvent` 到达时按接触力驱动对应手柄震动强度（Req 8.1–8.7）。仅在 `effective_mode == vr` 时可选用。
- `ReplayInputSource`：内存回放接口，把 InsertionEvent 序列直接注入，绕过硬件（Req 17.4）。
- `Haptic_Module`（Python 侧，默认关闭）：OpenHaptics HDAPI 的 servo 线程以 ≥1000 Hz 运行，从物理线程以单写单读的原子交换获取最近一次接触代理（proxy 点 + 法向 + 刚度），在 servo 线程内做局部力插值并按 `haptics.max_force_n` 截断输出（Req 9.2、9.5）。手柄不在位 → `haptic_device_missing` 警告并回退（Req 9.4）。新增设备只触碰 `sim/haptics/` 与适配器，不改 Simulation_Core 与 Assessment_Module 源码（Req 9.7）。

新增第四种适配器只需实现 `IInputSource` 并在 `input_source` 枚举中登记，无需改动 Simulation_Core 与 Presentation_Client 的既有代码（Req 16.6）。

### 第 4 层：Presentation_Client

```csharp
public interface IPresentationShell {        // 唯一与模式相关的边界
    RuntimeMode Mode { get; }
    Camera PrimaryCamera { get; }
    IUiSurface Ui { get; }                   // Desktop: UI Toolkit 面板；VR: 世界空间画布
    void PresentDsa(RenderTexture dsa);      // Desktop: 视口/独立面板；VR: 视图内面板
    void Feedback(WallContactEvent ev);      // Desktop: 接触区高亮 ≥200 ms；VR: 手柄震动
}
```

模式无关的共用组件（一份代码、两种 Shell）：`BusSubscriber`、`SimulationStateStore`、`StateInterpolator`、`VesselRenderer`、`InstrumentTubeRenderer`、`DsaRenderFeature`、`SessionPanelPresenter`、`DiagnosticsOverlay`（Req 7.8、7.9）。

```csharp
public static class StateInterpolator {      // Req 7.10
    // 渲染时间 = 最新 t_sim - renderLagSteps * dt，落在最近两帧之间做逐节点线性插值
    public static Vector3[] Sample(InstrumentFrame a, InstrumentFrame b, float alpha);
    // 节点数变化（性能降级/器械切换）时不插值，直接采用新帧，避免拓扑错配
}
```

- `InstrumentTubeRenderer`：程序化管状网格（沿节点序列生成环形截面条带），节点数变化时重建缓冲。
- `DSA_Renderer`（Req 10）：两遍后处理。Pass A 用加法混合把血管腔与器械沿视线的穿行厚度累积到 R16F 纹理（正面 +z、背面 −z 得到腔内路径长度，器械单独通道）；Pass B 按 Beer-Lambert 近似 `I = I0·exp(−(μ_lumen·t_lumen·c + μ_metal·t_metal))` 输出灰阶负片，`μ`、背景亮度均来自配置（Req 10.7）。造影注射令 `c` 短时抬升后指数衰减（Req 10.6）。
- `DiagnosticsOverlay`（Req 14.9）：实时显示 Render_Frame 帧率、Physics_Tick 频率、Message_Bus 端到端延迟中位数（发布端 `t_wall_ns` 与本机接收时刻之差的滑动窗口中位数）、检测到的硬件档位。
- UI（Req 15）：首次启动引导（按 effective_mode 列出当前输入映射，Desktop 下完整列出 Req 21 全部绑定）、任务说明面板、Session 总结面板、暂停控件、`simulation_degraded` / `simulation_diverged` 的中文说明与恢复选项、H 键帮助叠加层、HUD（活动 Instrument 名称与类型、当前接触力数值）。Desktop 下这些均为标准桌面 UI 元素（Req 15.7、21.3、21.21）。

### 第 5 层：Assessment_Module

```python
# 纯函数式指标核心，可脱离 SOFA 与 ZMQ 单独导入（Req 17.2）
def count_wall_contacts(events: Sequence[WallContactEvent]) -> int: ...
def cumulative_force(events: Sequence[WallContactEvent]) -> float: ...     # N·s，按时间做梯形积分
def polyline_length(points: Sequence[Vec3]) -> float: ...
def path_length_ratio(traj: Sequence[Vec3], cl: Centerline,
                      start: SegmentLabel, target: SegmentLabel) -> float | None: ...
def fluoroscopy_time(intervals: Sequence[Interval], pauses: Sequence[Interval]) -> float: ...

class SegmentLocator:
    def locate(self, p: Vec3) -> SegmentLabel | None: ...   # 最近中心线采样点，距离 <= k*radius 则归属该段
    def parent_of(self, label: SegmentLabel) -> SegmentLabel | None: ...

class SessionRunner:                # 含 Task_Scheduler 职责
    def start(self, task: TaskScript, trainee_alias: str | None,
              runtime_mode: str, input_source: str) -> SessionId: ...
    def on_tick(self, t: float, tip: Vec3, contacts: Sequence[WallContactEvent]) -> SessionState: ...
    # 尖端首次进入 target 段并驻留 >= 500 ms → cannulation 成功并停表（Req 12.5）
    # 未达成前离开与 target 相接的父段边界 → cannulation_attempts += 1（Req 12.6）
    # required_deployment 未满足时不判定成功（Req 20.9）
    def finish(self, reason: TerminationReason) -> SessionSummary: ...

class SqliteStore:
    def write_session(self, rec: SessionRecord) -> Result[None, StorageError]: ...
    def export_csv(self, start: datetime, end: datetime, out: Path) -> int: ...   # Req 13.4
# 写库失败 → JsonFallbackStore 落盘 backup/session-<id>.json + 错误日志（Req 13.5）
```

### 跨层：Message_Bus

```python
class Envelope(TypedDict):     # MessagePack map
    v: int                     # schema 版本
    type: str                  # 见下表
    seq: int                   # 每通道单调递增，客户端据此检测丢帧
    t_wall_ns: int             # 发布端本机时钟，用于延迟中位数统计（Req 6.5、14.9）
    payload: dict
```

| 方向 | 套接字 | topic / type | 载荷 |
|---|---|---|---|
| sim → client | PUB `:5555` | `state.instruments` | `InstrumentStateFrame` |
| sim → client | PUB | `state.contacts` | `WallContactEvent[]` |
| sim → client | PUB | `state.deployment` | `DeploymentEvent`（已生效，Req 20.7） |
| sim → client | PUB | `diag.simulation` / `diag.alert` | 频率与耗时统计 / `simulation_degraded`、`simulation_diverged`、`solver_overload`、`performance_degraded` |
| sim → client | PUB | `session.state` / `session.summary` | 进行中指标快照 / 结束汇总 |
| client → sim | PUSH `:5556` | `insertion` | `InsertionEvent` |
| client → sim | PUSH | `deployment` | `DeploymentEvent`（命令，Req 20.6、20.10） |
| client → sim | PUSH | `fluoroscopy` / `contrast` | `{state: on\|off}` / `{volume_ml}` |
| client → sim | PUSH | `session` / `recovery` | `{action, task_id, trainee_alias}` / `{action}` |

端口在配置中指定，两端均绑定 `tcp://127.0.0.1`（Req 6.4）。消息格式与端口约定与 Runtime_Mode 无关（Req 6.6）。SUB 端按 topic 前缀过滤；坐标以 float32 扁平数组承载以压低序列化开销。

## Data Models

### 血管资产（`data/models/<model_id>/`）

```jsonc
// segments.json
{
  "model_id": "cada_001",
  "centerline_available": true,
  "segments": [
    { "label": "aortic_arch_entry", "sample_range": [0, 42],  "parent": null },
    { "label": "ICA_left",          "sample_range": [43, 210], "parent": "aortic_arch_entry" },
    { "label": "MCA_M1_left",       "sample_range": [211, 288], "parent": "ICA_left" },
    { "label": "MCA_M2_left",       "sample_range": [289, 355], "parent": "MCA_M1_left" }
  ]
}
// centerline.json：有序采样点 + 每点半径（Req 2.1）
{ "points_mm": [[x,y,z], ...], "radii_mm": [r, ...], "arc_length_mm": [s, ...] }
// provenance.json（Req 19.1、19.2）
{ "source": "CADA", "license": "public-dataset", "declared_public": true, "notes": "" }
```

命名标签取值域固定为 `aortic_arch_entry`、`ICA_left`、`ICA_right`、`MCA_M1_left`、`MCA_M1_right`、`MCA_M2_left`、`MCA_M2_right`，允许只标注其中任意子集（Req 2.2）。

### Device_Library 型号文件（`data/devices/*.yaml`，Req 20.4）

```yaml
device_id: terumo_radifocus_035
instrument_type: guidewire          # 枚举：guidewire | catheter |（预留）stent | coil | balloon | thrombectomy_device
geometry_spec:
  length_mm: 1500
  outer_diameter_mm: 0.89
  num_edges: 40                     # 出厂默认值满足 Baseline_Hardware 帧率下限（Req 14.3）
material_spec:
  young_modulus_mpa: 1.7e5
  poisson_ratio: 0.3
  torsion_stiffness: 1.0e3
default_behavior:
  supports_deployment: []           # 导丝/导管为空；未来器械声明 release/expand/retract/detach
```

### Task_Script（`data/tasks/*.yaml`，Req 11、20.8、20.11）

```yaml
task_id: MCA_M1_cannulation
vessel_model: cada_001
start_position: aortic_arch_entry
target: MCA_M1_left
time_limit_s: 300
metrics:
  - procedure_time: { weight: 0.3 }
  - wall_contact_events: { weight: 0.4 }
  - path_length_ratio: { weight: 0.3 }
instruments:                        # 可选；缺省取 Device_Library 默认导丝 + 导管
  - device_id: terumo_radifocus_035
    instrument_id: gw_1
    attached_parent: cath_1
  - device_id: generic_5f_catheter
    instrument_id: cath_1
required_deployment: null           # 可选：{ instrument_id, deployment_kind, tolerance }
metrics_extensions: null            # 可选：本版本仅保留结构定义（Req 20.12）
```

必填字段为 `task_id`、`vessel_model`、`start_position`、`target`、`time_limit_s`、`metrics`；缺失或类型不符时拒绝加载并返回含缺失字段名的错误（Req 11.2–11.4）。

### 消息载荷

```python
class InsertionEvent(TypedDict):
    device_id: str        # 目标 Instrument 的 instrument_id（Req 8.4、21.10 的同一结构）
    source_id: str        # keyboard_mouse | vr_controller | touch_haptic | replay
    dz: float             # mm，正为推进
    dtheta: float         # 度，绕长轴
    timestamp: float      # 客户端单调时钟秒

class InstrumentStateFrame(TypedDict):
    t_sim: float
    instruments: list[InstrumentState]        # {instrument_id, instrument_type, nodes_mm(float32[]), tip_index, insertion_mm}

class WallContactEvent(TypedDict):            # Req 4.3
    t_sim: float; instrument_id: str; node_index: int
    position_mm: tuple[float, float, float]
    normal: tuple[float, float, float]
    force_n: float

class DeploymentEvent(TypedDict):             # Req 20.6
    instrument_id: str
    deployment_kind: Literal["release", "expand", "retract", "detach"]
    trigger_time: float
    parameters: dict
```

### 配置文件（`config/simulator.yaml`，Req 18.5、18.6）

```yaml
runtime_mode: desktop            # desktop | vr；缺省即 desktop（Req 7.3、18.6）
input_source: keyboard_mouse     # keyboard_mouse | vr_controller | touch_haptic；缺省即 keyboard_mouse（Req 16.3）
bus: { host: 127.0.0.1, pub_port: 5555, pull_port: 5556 }
physics: { target_hz: 60, max_skip_ticks: 1, snapshot_interval_s: 1.0, divergence_speed_m_s: 5.0 }
assessment: { database_path: data/sessions.db, backup_dir: data/backup, contrast_ml_per_injection: 5.0 }
haptics: { enabled: false, max_force_n: 3.0, update_hz: 1000 }
mouse: { wheel_step_mm: 1.0, drag_advance_mm_per_px: 0.2, drag_rotate_deg_per_px: 0.5 }
deadzone: { dz_mm: 0.1, dtheta_deg: 1.0 }
dsa: { mu_lumen: 0.02, mu_metal: 0.35, background_brightness: 0.92, contrast_decay_s: 3.0 }
bindings:
  select_instrument: { "1": gw_1, "2": cath_1 }
  toggle_fluoroscopy: F2
  inject_contrast: C
  deployment_trigger: Space
  session_start_stop: F5
  help_overlay: H
  fit_view: F
  follow_tip: T
```

### SQLite 模式（Req 13）

```sql
CREATE TABLE sessions (
  session_id TEXT PRIMARY KEY, task_id TEXT NOT NULL,
  trainee_alias TEXT,                       -- 可选匿名标识符，无姓名等可识别字段（Req 13.6、19.3）
  started_at TEXT NOT NULL, ended_at TEXT NOT NULL,
  termination_reason TEXT NOT NULL,         -- success | timeout | user_end | diverged_abort
  runtime_mode TEXT NOT NULL, input_source TEXT NOT NULL,   -- Req 13.3
  success INTEGER NOT NULL, schema_version INTEGER NOT NULL,
  procedure_time_s REAL, fluoroscopy_time_s REAL, contrast_volume_ml REAL,
  wall_contact_events INTEGER, cumulative_force_ns REAL,
  path_length_ratio REAL,                   -- 无 Centerline 时为 NULL
  cannulation_attempts INTEGER,
  metrics_extensions_json TEXT              -- 预留（Req 20.12）
);
CREATE INDEX idx_sessions_started_at ON sessions(started_at);
```

CSV 导出列与上表一致，按 `started_at` 落在 `[start, end]` 内筛选（Req 13.4）。

## Correctness Properties

*属性（property）是在系统所有合法执行中都应成立的特征或行为——本质上是一条关于「系统应当做什么」的形式化陈述。属性是人类可读规格与机器可验证的正确性保证之间的桥梁。*

本节属性由 21 条需求的全部验收标准经可测试性分析与去冗余合并得到。性能类标准（端到端延迟中位数、各硬件档位帧率）、外部服务与硬件在位类标准（XR 会话、OpenHaptics servo 频率、平台打包）不适合属性化，改由基准脚本、集成测试与冒烟测试覆盖，见「Testing Strategy」。

### Property 1: 加载闸门同时把关几何与来源

*对于任意*三角网格与任意伴随的来源元数据，加载被接受当且仅当（该网格是流形且无自相交面片）且（来源声明属于 CADA / IntrA / IXI / 合成 / 用户明确声明公开）；被拒绝时错误对象必须给出失败原因，且几何类失败必须列出至少一个确实被注入缺陷的面片索引。

**Validates: Requirements 1.1, 1.2, 1.3, 19.1, 19.2**

### Property 2: 资产往返与 Centerline 缺失降级

*对于任意*通过闸门的 Vessel_Model 及其 Centerline 与命名段配置，落盘后重新加载得到的几何、有序采样点、每点半径、标签与父子关系与原值等价；命名段集合恒为标签枚举的子集且父子关系构成无环树；当 Centerline 提取失败时，模型仍可加载、`centerline_available` 为假、`path_length_ratio` 返回空值且提示消息非空。

**Validates: Requirements 1.5, 2.1, 2.2, 2.3, 2.4**

### Property 3: 声明式文件校验与任务装载

*对于任意*合法的 Task_Script 或 Device_Library 型号文件，解析-序列化往返等价且加载成功，加载后器械近端位于 `start_position` 段起点、Session 与 `task_id` 关联、可选字段（`required_deployment`、`metrics_extensions`）缺省时不报错、出现时原样保留；*对于任意*从合法文件中删除任一必填字段或破坏其类型所得的变体，加载被拒绝且错误消息包含该字段名。

**Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.5, 20.4, 20.8, 20.11**

### Property 4: 消息往返与通道路由

*对于任意*消息序列（InstrumentStateFrame、WallContactEvent、DeploymentEvent、诊断与命令消息的任意混合），MessagePack 编码后解码与原值逐字段等价，枚举字段越界的消息在校验期被拒绝；PUB 侧发出的消息在各 SUB 订阅者处收到的集合恰为按 topic 前缀过滤的期望集合，PUSH 侧命令在 PULL 侧按发送顺序全量收到；客户端收到的每个 Deployment_Event 仅被派发给 `instrument_id` 匹配的可视化组件。

**Validates: Requirements 4.4, 6.1, 6.2, 6.3, 20.6, 20.7**

### Property 5: 输入归一化与原点截断不变量

*对于任意*输入序列（鼠标滚轮档数、中键/右键拖拽像素、VR 左右手柄扳机与自转、相机修饰操作的任意穿插），归一化结果满足：生成的每个 InsertionEvent 字段齐全且 `timestamp` 单调不减；累计插入长度恒等于 `clamp(Σdz, 0, 器械长度)` 因而恒非负，达到原点后不再产生回撤事件；`Σdz` 与 `Σdtheta` 等于各输入量乘以其配置系数之和，因而前滚 n 档后再后滚 n 档回到原插入长度；增量同时低于 dz 与 dtheta 死区时不产生事件；左右手柄输入分别路由到 Catheter 与 Guidewire 的 `instrument_id`；相机修饰操作（左键拖拽、Shift+左键、Ctrl+滚轮）产生的 InsertionEvent 数为零。

**Validates: Requirements 8.1, 8.2, 8.3, 8.4, 8.5, 16.1, 21.5, 21.6, 21.7, 21.8, 21.9, 21.10, 21.11, 21.12, 21.13**

### Property 6: 绑定解析与活动器械选择

*对于任意*合法的绑定配置与任意输入序列，每个输入组合被解析到的动作恒等于配置中声明的动作，且该解析结果不随 `instrument_type` 与 Runtime_Mode 变化；活动 Instrument 恒等于序列中最后一个命中选择绑定的目标，HUD 文本包含该器械的标识与类型；存在重复映射的绑定配置在加载期被拒绝。

**Validates: Requirements 10.2, 16.2, 16.5, 20.10, 21.2, 21.3, 21.4, 21.16, 21.17, 21.18, 21.22**

### Property 7: 模式与输入源解析是全函数

*对于任意*（配置内容 × VR 运行时在位与否 × 力反馈手柄在位与否）组合，解析恒成功且产出一个可运行组合：`effective_mode` 为 vr 当且仅当请求 vr 且检测到 VR 运行时与头显，否则为 desktop（请求为 vr 时额外产生 `vr_device_missing` 警告）；缺失或非法的 `runtime_mode` 解析为 desktop、缺失或非法的 `input_source` 解析为 keyboard_mouse；最终选中的适配器其可用性检测恒为真，因不可用而回退时产生对应警告（力反馈缺失产生 `haptic_device_missing`）且回退目标为当前 `effective_mode` 的默认输入源；配置对象的解析-序列化往返等价且包含 `runtime_mode`、总线端口、数据库路径、`input_source`、力反馈开关全部条目。

**Validates: Requirements 7.2, 7.3, 7.7, 9.3, 9.4, 16.3, 16.4, 18.5, 18.6, 21.1**

### Property 8: 边界条件应用与状态发布完整性

*对于任意*器械参数集合与任意 InsertionEvent 序列，加载后场景中各器械的长度、直径、杨氏模量、泊松比、扭转刚度等于声明值（经一致单位制换算）；每个事件在其到达后的下一个 Physics_Tick 被应用，该 tick 结束时器械的插入长度与旋转量等于截至该 tick 的事件聚合量；每个 tick 恰好发布一帧状态消息，帧内包含全部器械且每个器械的节点数大于零。

**Validates: Requirements 3.2, 3.3, 3.5**

### Property 9: 无穿透约束与接触事件完备性

*对于任意*血管网格与任意推进/旋转序列，每个 Physics_Tick 求解结束后所有梁节点都不位于血管壁外（几何容差 ε 内）；当且仅当该 tick 存在激活的接触约束时，同一 tick 产出非空的 Wall_Contact_Event 集合；每个事件的发生时刻、接触节点索引、接触位置、接触法向、接触力大小均齐全有效（索引落在器械节点范围内、法向为单位向量、力非负）。

**Validates: Requirements 4.1, 4.2, 4.3**

### Property 10: 仿真稳定性守护

*对于任意*单 tick 耗时序列与任意节点速度场序列：每次耗时超过目标步长两倍恰记录一条 `tick_overrun` 且最多跳过 1 个后续 tick；每一段长度 ≥10 的连续 overrun 区间恰触发一次 `simulation_degraded`；当且仅当最大节点速度超过 5 m/s 时进入发散态并发出 `simulation_diverged`；自动快照的年龄恒不超过 1 秒，且从快照恢复后的机械状态与该快照捕获时的状态等价（往返）。

**Validates: Requirements 5.2, 5.3, 5.4, 5.5**

### Property 11: 性能降级单调收敛与延迟统计

*对于任意*实测（帧率、物理频率、硬件档位、Runtime_Mode）序列，降级等级单调不减、Instrument 节点数单调不增且不低于最小节点数，每次等级提升恰产生一条性能降级日志，等级触底后仅记录日志而不再改变配置；*对于任意*延迟样本序列，滑动窗口中位数等于参考实现在同一窗口上的中位数。

**Validates: Requirements 14.8, 14.9**

### Property 12: 渲染几何与相机取景不变量

*对于任意*相邻两帧状态与任意插值系数 α∈[0,1]，插值后每个节点位于对应两端点的连线上且 α=0/1 时精确复现端点，两帧节点数不同时直接采用新帧而不插值；*对于任意*节点序列，生成的管状网格环数等于节点数、不含非有限数值且各环中心与对应节点一致；*对于任意*模型包围盒与相机参数，执行视野适配后包围盒 8 个顶点全部落在视锥内；*对于任意*尖端轨迹，跟随模式下相机与尖端的相对偏移保持恒定。

**Validates: Requirements 7.9, 7.10, 21.14, 21.15**

### Property 13: 计时与用量口径

*对于任意*透视开关命令、暂停/恢复命令与造影注射命令的混合序列，Fluoroscopy_State 等于最后一条开关命令的语义；`fluoroscopy_time` 等于运行态下透视开启区间时长之和且恒不超过 `procedure_time`；暂停区间内 `procedure_time` 与 `fluoroscopy_time` 的增量均为零；`contrast_volume` 等于注射次数乘以单次用量。

**Validates: Requirements 10.1, 10.5, 10.6, 15.5**

### Property 14: 指标计算不变量

*对于任意* Wall_Contact_Event 序列，`wall_contact_events` 等于序列长度、`cumulative_force` 为按时间的梯形积分且非负、对时间前缀单调不减、对序列拼接可加，空序列结果为零；*对于任意*尖端轨迹，其长度在插入共线中间点后不变（重采样不变性），`path_length_ratio` 等于轨迹长度除以起点段到目标段的中心线弧长，轨迹恰为该中心线时比值为 1（数值容差内），无 Centerline 时返回空值；Session 汇总恒包含全部 7 项指标键且类型正确。

**Validates: Requirements 12.1, 12.2, 12.3, 12.4**

### Property 15: cannulation 判定状态机

*对于任意*带时间戳的尖端轨迹与任意 required_deployment 达成情况，cannulation 判定成功当且仅当存在一段连续驻留目标命名段且时长 ≥500 ms 的区间，并且（任务未声明 required_deployment 或其已达成）；成功后 `procedure_time` 不再增长；`cannulation_attempts` 等于「进入与目标段相接的父段后、在达成成功前离开该父段边界」的次数。

**Validates: Requirements 12.5, 12.6, 20.9**

### Property 16: Session 持久化往返、导出过滤与隐私约束

*对于任意* Session 记录（含任意 `runtime_mode`、`input_source`、可选匿名标识为空或缺省、任意 `metrics_extensions` 结构），写入 SQLite 后读回逐字段等价；注入写库失败时备份 JSON 反序列化后与原记录等价且日志包含错误码；*对于任意*记录集合与任意时间窗，CSV 导出的行集合恰为起始时间落在该窗内的记录且列集合与表结构一致；落库列名与备份 JSON 键名恒不包含姓名、身份证号、医院编号等可直接识别自然人的字段。

**Validates: Requirements 13.2, 13.3, 13.4, 13.5, 13.6, 19.3, 20.12**

### Property 17: 器械注册表与同轴森林

*对于任意*已注册的 instrument_type 集合（含测试期新注册的类型）与任意 `attached_parent` 拓扑：合法 InstrumentSpec 通过 schema 校验、缺必填字段或 instrument_type 越界者被拒绝；工厂能为每个已注册类型构造实例，其驱动接口调用与发布的状态消息通过同一份共享 schema 校验；`attached_parent` 构成无环森林时全部实例共存且按拓扑序构建，含环或父不存在时被拒绝并给出可读错误；新注册类型不改变 Guidewire 与 Catheter 的既有行为（与基线快照逐字段一致）。

**Validates: Requirements 3.4, 20.1, 20.2, 20.3, 20.5**

### Property 18: 接触反馈与力输出截断

*对于任意* Wall_Contact_Event 序列：desktop 模式下每个事件对应的接触区高亮结束时间不早于触发时间加 200 ms，且 HUD 显示的接触力数值等于最近一个事件的力值；vr 模式下震动强度对接触力单调不减且落在 [0,1]；力反馈启用时输出力的绝对值不超过配置上限且方向不变；力反馈不可用时上述桌面反馈与 Property 5、6 的桌面操控行为仍全部成立。

**Validates: Requirements 8.6, 9.5, 9.6, 21.20, 21.21**

### Property 19: UI 文本内容完备性

*对于任意*绑定配置、任意 Task_Script 与任意 Session 汇总：引导/帮助叠加层文本包含每一条绑定的键名与动作描述；任务说明面板包含说明文本、起点标签、目标段标签与时间限制四项取值；Session 总结面板包含全部指标数值与达成/未达成状态；任意 `simulation_degraded` 或 `simulation_diverged` 告警都渲染出非空中文说明，且发散告警附带恢复选项；帮助叠加层的可见性等于其切换次数的奇偶。

**Validates: Requirements 15.2, 15.3, 15.4, 15.6, 21.19**

### Property 20: 回放与批处理等价

*对于任意*预录制的 InsertionEvent 序列，通过内存回放接口注入后核心侧收到的事件序列与注入序列等价；同一录制经内存回放与经无 GUI 批处理 CLI 得到的终态指标逐项相等，且批处理输出包含全部指标键并以成功返回码结束。

**Validates: Requirements 17.1, 17.2, 17.4**

### Property 21: 启动器进程监管

*对于任意*一侧进程先退出的情形与任意退出码，启动器在配置的超时窗口内终止另一侧进程，最终不残留任何子进程，且自身返回非零退出码并记录哪一侧先退出。

**Validates: Requirements 18.4**

## Error Handling

### 处理原则

1. **分层归位**：几何与合规问题在离线预处理阶段拦截，运行期只加载已通过闸门的资产；运行期问题一律走「降级 + 结构化日志 + 中文可读提示」，不以崩溃或启动失败收场。
2. **结果类型而非异常穿透**：Python 侧对可预期失败（校验、解析、写库）使用 `Result[T, E]` 风格返回，异常只用于真正的编程错误；C# 侧同理使用 `Result<T,E>`/`TryParse` 形态。
3. **结构化日志**：`logs/sim-YYYYMMDD.jsonl` 与 `logs/client-YYYYMMDD.jsonl`，每条含 `ts`、`code`、`severity`、`context`。`code` 即下表错误码，属性测试与集成测试都以 `code` 断言。
4. **用户可见文案统一中文**，并与恢复动作成对出现。

### 错误目录

| 错误码 | 触发条件 | 系统响应 | 用户可见提示 / 恢复 | 需求 |
|---|---|---|---|---|
| `mesh_validation_failed` | 非流形边、自相交、退化面 | 拒绝加载，日志附 `face_indices` | 「网格校验失败：<原因>，问题面片 <索引>」 | 1.2, 1.3 |
| `provenance_rejected` | 来源不在白名单或含临床/未脱敏标记 | 拒绝加载 | 「该模型来源不符合本系统的数据合规要求」 | 19.1, 19.2 |
| `centerline_extraction_failed` | VMTK 返回非零或输出不可解析 | 保留网格，标记 `centerline_available: false` | 「该模型缺少 Centerline，任务评估中的 path length ratio 指标将不可用」 | 2.3 |
| `task_script_invalid` | 必填字段缺失或类型错误 | 拒绝加载任务，Session 停留 Idle | 「任务脚本校验失败：缺少/非法字段 <字段名>」 | 11.4 |
| `device_spec_invalid` | Device_Library 文件缺字段或类型越界 | 跳过该型号并继续加载其余型号 | 「器械型号 <文件> 无效：<字段名>」 | 20.4 |
| `instrument_topology_invalid` | `attached_parent` 成环或父缺失 | 拒绝构建场景 | 「器械同轴关系非法：<环路/悬空父>」 | 20.3 |
| `solver_overload` | 单 tick 激活约束 > 32 | 警告并继续求解，不中断循环 | 诊断叠加层计数 +1 | 4.5 |
| `tick_overrun` | 单 tick 耗时 > 2×目标步长 | 记录并最多跳 1 个 tick 追赶 | 诊断叠加层显示 | 5.2 |
| `simulation_degraded` | 连续 10 次 `tick_overrun` | 发布告警消息 | 「仿真性能不足，已进入降级运行」 | 5.3, 15.6 |
| `performance_degraded` | 实测低于当前档位下限 | 提升降级等级（降节点数/放宽碰撞精度） | 叠加层显示当前降级等级 | 14.8 |
| `simulation_diverged` | 最大节点速度 > 5 m/s | 暂停仿真、冻结计时、发布告警 | 「物理仿真数值发散，可从最近稳定状态恢复」+ 恢复/放弃按钮 | 5.4, 5.5, 15.6 |
| `vr_device_missing` | 请求 vr 但无运行时/头显 | 回退 Desktop_Mode，继续启动 | 「未检测到 VR 设备，已切换为桌面模式」 | 7.7 |
| `haptic_device_missing` | 启用力反馈但设备未识别 | 回退当前模式默认输入源 | 「未检测到力反馈手柄，已切换为 <默认输入源>」 | 9.4 |
| `binding_conflict` | 同一输入组合映射到多个动作 | 拒绝加载绑定表，使用出厂默认并提示 | 「键位配置冲突：<键> 绑定到多个动作」 | 21.22 |
| `bus_port_unavailable` | 端口被占用 | 启动器退出并给出改端口指引 | 「端口 <port> 已被占用，请在配置中更换」 | 6.4 |
| `bus_stream_gap` | 订阅端检测到 `seq` 跳变 | 丢弃过期帧、重置插值缓冲、计入诊断 | 叠加层显示丢帧计数 | 6.1 |
| `bus_peer_silent` | 超过 2 s 未收到状态消息 | 客户端进入等待态并持续重连 | 「与仿真进程的连接中断，正在重连」 | 18.1 |
| `sqlite_write_failed` | 写库异常（锁、磁盘、权限） | 写 `backup/session-<id>.json` | 「本次训练数据已暂存为备份文件」 | 13.5 |
| `peer_process_exited` | 任一子进程退出 | 启动器终止另一进程并返回非零码 | 「<进程名> 已退出，已停止另一进程」 | 18.4 |

### 降级阶梯（性能）

| 等级 | 动作 | 可逆性 |
|---|---|---|
| L0 | 出厂默认（节点数按 Baseline 调校） | — |
| L1 | Instrument 节点数降至 0.75× | 单调不可逆（本 Session 内） |
| L2 | 放宽碰撞检测精度（增大 alarm/contact distance、抽稀碰撞点） | 同上 |
| L3 | 节点数降至 0.5× 并下调目标频率至 30 Hz | 触底，后续仅记录日志 |

单调不可逆的取舍原因：允许自动回升会在临界负载附近产生等级震荡，导致器械节点数反复重建、视觉与手感抖动；Session 结束后自动复位到 L0。

## Testing Strategy

### 测试分层

| 层次 | 工具 | 覆盖对象 |
|---|---|---|
| 属性测试（Python） | pytest + Hypothesis | 预处理校验、资产往返、任务/型号校验、消息 schema、器械注册表、调度与稳定性守护、性能治理、指标与判定、持久化与导出 |
| 属性测试（C#） | `dotnet test` + CsCheck，被测目标为 `CerebroVR.Core` | 输入归一化与原点截断、绑定解析、模式/输入源解析、插值与管状几何、相机取景、延迟统计、UI 文本生成器 |
| 单元与示例测试 | pytest / NUnit | 具体默认值（默认步长 16.67 ms、死区默认值）、单个错误码的文案、阈值附近的边界用例 |
| 集成测试 | pytest（启动真实 ZMQ 与两进程）、Unity Test Framework | 端口绑定收发、启动器进程监管、Task→Session→SQLite 全链路、DSA 渲染快照、Deployment 分发 |
| 冒烟测试 | pytest / CI 脚本 | SOFA 场景装配含 BeamAdapter 组件、样例资产齐全、无独显环境可跑 tick、两平台构建产物存在 |
| 性能基准 | 自研基准脚本，输出 `reports/perf-*.json` | 各硬件档位帧率与物理频率、Message_Bus 端到端延迟中位数、运动到显示延迟 |

**为什么把纯逻辑抽到 `CerebroVR.Core`**：Unity 内运行属性测试受编辑器批模式与许可证限制，而输入归一化、绑定解析、插值、取景这些正是最需要 100+ 次随机化的部分。把它们放进 netstandard2.1 类库后可在 CI 中用 `dotnet test` 直接跑，Unity 侧只保留场景装配与渲染相关的示例/快照测试。

### 属性测试规约

- 每条属性由**一个**属性测试实现，测试名与属性编号对应（`test_property_07_mode_resolution` / `Property07_ModeResolution`）。
- 每个属性测试至少运行 **100 次**随机迭代：Hypothesis 用 `@settings(max_examples=100, deadline=None)`；CsCheck 用 `Check.Sample(..., iter: 100)`。
- 每个属性测试首行注释标注：`Feature: cerebro-vr-simulator, Property {number}: {property_text}`。
- 不自行实现属性测试框架，Python 侧用 Hypothesis，C# 侧用 CsCheck。
- 生成器需覆盖以下边界，使 EDGE_CASE 类验收标准（4.5 的 32 约束阈值、5.1 的默认步长、退化几何、空序列、全空白/超长字符串、跨 ±180° 旋转环绕、时间戳同值）自然被抽样到，而不另写零散用例。
- 涉及物理的属性（Property 8、9、10）默认在 `KinematicStubBackend` 上运行以保证 100 次迭代的成本可接受，并另配一组 `SofaBackend` 上的小规模迭代（10 次）作为夜间任务，避免把 SOFA 求解时间放进快速反馈回路。

### 测试替身与夹具

| 替身 | 用途 |
|---|---|
| `KinematicStubBackend` | 无 SOFA 依赖的物理后端，使总线/任务/评估/UI 的属性与端到端测试可在 CI 运行（Req 17.5） |
| `ReplayInputSource` | 注入录制的 InsertionEvent 序列，绕过鼠标/VR/力反馈硬件（Req 17.4） |
| `FakeXrRuntime` / `FakeHapticDevice` | 控制「设备在位/缺位」以驱动 Property 7 的组合空间 |
| `InMemoryBus` | 进程内实现同一消息契约，用于不需要真实 socket 的属性测试；真实 ZMQ 只在集成层测试 |
| 样例资产 | `data/samples/{cada,intra,ixi}` 各一份小体量网格与中心线，兼作演示模型（Req 17.3） |
| 黄金样例 | Python 编码、C# 解码的跨语言消息样例文件，防止两侧 schema 漂移 |

### CI 流水线

1. `pytest`（含 Hypothesis 属性套件）+ `dotnet test`（含 CsCheck 属性套件）——不依赖 SOFA、Unity、任何硬件。
2. 无 GUI 端到端：启动器拉起 `sim`（StubBackend）与一个 headless 客户端桩，用 `ReplayInputSource` 跑完一个 Session 并校验 SQLite 记录与 CSV 导出。
3. 批处理回归：对固定录制运行 `sim.cli.batch`，与黄金指标比对（浮点容差 1e-6）。
4. 可选阶段（需本地环境）：SOFA 冒烟与夜间小迭代物理属性、Unity 两平台构建与渲染快照、性能基准。

### 不适用属性测试的部分及其替代

- **性能与延迟**（Req 6.5、14.2–14.7）：结果取决于机器负载，100 次随机化不比 2–3 次更能发现逻辑缺陷。改由基准脚本在 Baseline_Hardware 与 Target_Hardware 上采样并产出报告，作为验收证据。
- **XR 会话与力反馈 servo 频率**（Req 7.6、9.1、9.2、10.3、14.5、14.7）：属外部运行时与专有硬件行为，本版本无设备，改为设备到位后的手工验证 + 桩件调用断言。
- **DSA 视觉效果**（Req 10.4、10.7）：属渲染外观，改用固定视角渲染快照比对（含容差）加一条「厚度越大输出越暗」的单调性断言。
- **代码组织类约束**（Req 7.8、9.7、12.7、16.6）：改为依赖方向静态检查（如 `sim/core`、`sim/assessment` 不 import `sim/haptics`）与「同一录制在两模式下指标逐项相等」的对比测试。
- **文案与一次性界面**（Req 15.1、15.7、19.4、7.1、18.2）：改为示例测试与构建产物冒烟。
