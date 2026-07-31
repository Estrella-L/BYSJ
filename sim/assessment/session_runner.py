"""Session 生命周期、计时与透视/造影口径（design.md「Session 生命周期」与「第 5 层：
Assessment_Module」，Req 10.5、10.6、11.5、12.7、15.5）。

本模块是 design.md 状态图的可执行副本：

    Idle → Loading → Running → Paused / Diverged → Finished → Idle

* `Idle → Loading`：`SessionCommand(start, task_id)`。
* `Loading → Idle`：Task_Script 校验失败（返回缺失字段名，Req 11.4）。
* `Loading → Running`：装载 Vessel_Model、器械近端归位 `start_position` 段起点、
  本次 Session 与 `task_id` 关联（Req 11.5）。
* `Running ↔ Paused`：`SessionCommand(pause/resume)`。
* `Running → Diverged → Running/Finished`：发散后只接受 `RecoveryCommand`
  （`restore_snapshot` / `abort`，Req 5.5、15.6）。
* `Running → Finished`：`SessionCommand(end)`（`user_end`）、超过 `time_limit_s`
  （`timeout`）、或 cannulation 成功（`success`）。

**计时口径（Req 15.5）**：`procedure_time` 与 `fluoroscopy_time` 只在 `Running`
推进，`Loading`/`Paused`/`Diverged` 一律冻结。实现方式是把状态机的时间轴切成
「运行区间」与「冻结区间」两组 `metrics.Interval`，再交给 `sim.assessment.metrics`
的既有函数求值——「怎么算」仍只在 `metrics.py` 声明一次，本模块只负责「什么时候
采样」。由此 `fluoroscopy_time = 透视开启区间 ∩ 运行区间`，结构性地不超过
`procedure_time`。

**造影口径（Req 10.6）**：`contrast_volume = 注射次数 × assessment.contrast_ml_per_injection`。
`ContrastCommand.volume_ml` 只是客户端的提示值，不参与口径计算，使 Desktop 与 VR
两种模式下同一序列命令必然得到同一数值（Req 12.7）。

**与 Runtime_Mode 无关（Req 12.7）**：本模块不 import zmq、不 import 任何具体物理
后端，只接受两个可注入的接缝：

* `publisher`：任何提供 `publish_session_state` / `publish_session_summary`
  （或通用 `publish(type, payload)`）的对象——真实 `sim.bus.publisher.Publisher`
  与 `tests/fakes/in_memory_bus.InMemoryBus.publisher()` 都满足；
* `scene_loader`：`TaskScript → LoadedScene`（或 `Result[LoadedScene, E]`），把
  「真正去装载血管资产与器械」的动作留给调用方（`sim/core/backend.py` 的
  `ISimulationBackend.load_scene`）。缺省实现只做 Session 侧的账目登记，不触碰 SOFA。

`on_tick` 既接受 `(t_sim, tip, contacts)` 三元参数，也接受一个 TickResult 形状的
对象（带 `t_sim` / `instruments` / `contacts`），因此可直接串在调度循环后面，而无需
依赖某个具体后端类型。

**cannulation 判定（Req 12.5、12.6、20.9）**：段归属一律经 `SegmentLocator`
（`locate` / `parent_of`）查询，本模块只管「什么时候采样、怎么记账」：

* **驻留成功**：尖端连续处于 `target` 段且驻留时长 ≥ `CANNULATION_DWELL_S`
  （500 ms，可用 `assessment.cannulation_dwell_s` 覆盖）即达成驻留条件。驻留时长以
  `procedure_time` 为钟——`Paused`/`Diverged` 的冻结区间天然不计入；离开 target 段
  即清零，重新进入重新起表。
* **`required_deployment` 门槛（Req 20.9）**：声明该字段时，成功还要求收到过
  `instrument_id` 与 `deployment_kind` 双双匹配的 `DeploymentEvent`（经
  `on_deployment` 登记）。未声明则门槛恒满足。驻留条件一旦达成即被锁存，因此
  「先驻留够、后释放到位」与「先释放到位、后驻留够」两种次序都判成功。
* **`cannulation_attempts`（Req 12.6）**：在成功之前，尖端每一次「从与 target 相接的
  父段（`parent_of(target)`）内部转移到该父段之外」记一次尝试。「之外」包括别的段与
  「不属于任何已标注段」，也包括 target 段本身——即成功那一路径同样计入 1 次尝试。
  停留在父段外不重复计数；成功后不再计数。
* **降级（Req 2.3）**：Centerline 缺失 / `available=False` / `target` 未被标注时
  `locate` 恒为 None，于是永不成功、尝试次数恒为 0，Session 只能以 `timeout` 或
  `user_end` 收尾。

终止原因取值域固定为 `success` / `timeout` / `user_end` / `diverged_abort`
（`schema.TERMINATION_REASONS`）；同一 tick 内先判 cannulation 成功再判超时，故
「恰好在时限那一 tick 达成驻留」记为 `success`。
"""

from __future__ import annotations

import json
import math
import os
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from sim.assessment import metrics
from sim.assessment.metrics import Centerline, Interval, Vec3
from sim.assessment.segment_locator import SegmentLocator
from sim.assessment.task_script import (
    DEFAULT_TASK_DIR,
    TaskScript,
    load_task_script,
    parse_task_script,
)
from sim.bus import schema
from sim.bus.schema import (
    ContrastCommand,
    DeploymentEvent,
    FluoroscopyCommand,
    MetricsSnapshot,
    RecoveryCommand,
    SessionCommand,
    SessionStateSnapshot,
    SessionSummary,
)
from sim.core import units
from sim.core.config import ERR_CONFIG_INVALID, get_value
from sim.core.result import Err, Ok, Result

__all__ = [
    "IDLE",
    "LOADING",
    "RUNNING",
    "PAUSED",
    "DIVERGED",
    "FINISHED",
    "ACTIVE_STATES",
    "REASON_SUCCESS",
    "REASON_TIMEOUT",
    "REASON_USER_END",
    "REASON_DIVERGED_ABORT",
    "DEFAULT_CONTRAST_ML_PER_INJECTION",
    "CANNULATION_DWELL_S",
    "ERR_SESSION_COMMAND_REJECTED",
    "ERR_SESSION_LOAD_FAILED",
    "SessionError",
    "LoadedScene",
    "SessionRunner",
]

# --- 状态与终止原因（取值域由 sim/bus/schema.py 声明） -----------------------

IDLE = "idle"
LOADING = "loading"
RUNNING = "running"
PAUSED = "paused"
DIVERGED = "diverged"
FINISHED = "finished"

#: 「有 Session 在身」的状态集合：透视区间只在这些状态下记账。
ACTIVE_STATES = (LOADING, RUNNING, PAUSED, DIVERGED)

#: 非 Running 的活动状态即计时冻结区间（Req 15.5）。
_FROZEN_STATES = (LOADING, PAUSED, DIVERGED)

REASON_SUCCESS = "success"
REASON_TIMEOUT = "timeout"
REASON_USER_END = "user_end"
REASON_DIVERGED_ABORT = "diverged_abort"

#: `assessment.contrast_ml_per_injection` 的出厂值（design.md 的配置样例）。
DEFAULT_CONTRAST_ML_PER_INJECTION = 5.0

#: cannulation 成功判定的连续驻留门槛（s，Req 12.5）。可由构造参数
#: `cannulation_dwell_s` 或配置键 `assessment.cannulation_dwell_s` 覆盖。
CANNULATION_DWELL_S = 0.5

#: 驻留时长与门槛比较时的容差（s），吸收 `procedure_time` 分段求和的浮点误差。
_DWELL_EPSILON_S = 1e-9

#: 非法状态转移 / 非法命令。属内部状态错误，不面向客户端广播，故不进入
#: design.md 的运行时错误目录（与 `backend.ERR_BACKEND_STATE_INVALID` 同类）。
ERR_SESSION_COMMAND_REJECTED = "session_command_rejected"

#: `scene_loader` 装载失败且未给出自己的错误码时使用的兜底码。
ERR_SESSION_LOAD_FAILED = "session_load_failed"


@dataclass(frozen=True)
class SessionError(object):
    """Session 层可预期失败的错误对象（Error Handling 原则 2）。"""

    code: str
    field: str
    message: str

    def as_context(self) -> Dict[str, Any]:
        return {"field": self.field, "detail": self.message}

    def __str__(self) -> str:  # pragma: no cover - 仅便于调试输出
        return "[{0}] {1}: {2}".format(self.code, self.field, self.message)


@dataclass(frozen=True)
class LoadedScene(object):
    """`scene_loader` 的产出：一次装载后 Session 需要记账的那几项（Req 11.5）。

    字段缺省时由 `SessionRunner` 用 Task_Script 的声明回填，因此最简实现可以只返回
    `LoadedScene()`。`centerline` 用于 `path_length_ratio` 的参考弧长；缺失时该指标
    为空（Req 2.3、12.4）。
    """

    vessel_model: Optional[str] = None
    start_position: Optional[str] = None
    instrument_ids: Tuple[str, ...] = ()
    tip_instrument_id: Optional[str] = None
    centerline: Optional[Centerline] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "instrument_ids", tuple(self.instrument_ids))


class SessionRunner(object):
    """Session 状态机 + 计时/透视/造影口径（含 Task_Scheduler 职责）。

    参数：
      * `config`：`config/simulator.yaml` 读出的嵌套字典，只取 `runtime_mode`、
        `input_source`、`assessment.contrast_ml_per_injection` 与
        `assessment.cannulation_dwell_s` 四项；
      * `cannulation_dwell_s`：驻留门槛（s）的显式覆盖，优先于配置键；
      * `publisher`：`session.state` / `session.summary` 的发布口（None 即不发布）；
      * `task_loader`：`task_id → Result[TaskScript, E]`，缺省按
        `<task_dir>/<task_id>.yaml` 读文件；
      * `scene_loader`：`TaskScript → LoadedScene | Result[LoadedScene, E]`；
      * `store`：`SessionSummary → Result[…]` 的持久化钩子（任务 10.8 接入 SQLite）；
      * `wall_clock`：返回 `datetime` 的墙钟，用于 `started_at` / `ended_at`；
      * `session_id_factory`：Session 标识生成器，缺省 `uuid4().hex`。

    时间参数一律是**仿真时间**（s，单调不减）：`on_tick` 推进时间游标，各命令的 `t`
    参数缺省沿用当前游标。
    """

    def __init__(
        self,
        config: Optional[Mapping[str, Any]] = None,
        publisher: Any = None,
        task_loader: Optional[Callable[[str], Any]] = None,
        scene_loader: Optional[Callable[[TaskScript], Any]] = None,
        store: Optional[Callable[[SessionSummary], Any]] = None,
        logger: Any = None,
        wall_clock: Optional[Callable[[], datetime]] = None,
        session_id_factory: Optional[Callable[[], str]] = None,
        task_dir: str = DEFAULT_TASK_DIR,
        centerline: Optional[Centerline] = None,
        publish_state_on_tick: bool = True,
        cannulation_dwell_s: Optional[float] = None,
    ) -> None:
        cfg = dict(config or {})
        self._publisher = publisher
        self._task_loader = task_loader
        self._scene_loader = scene_loader
        self._store = store
        self._logger = logger
        self._wall_clock = wall_clock if wall_clock is not None else datetime.now
        self._session_id_factory = (
            session_id_factory if session_id_factory is not None else _default_session_id
        )
        self._task_dir = str(task_dir)
        self._default_centerline = centerline
        self._publish_state_on_tick = bool(publish_state_on_tick)

        self._default_runtime_mode = self._enum_from_config(
            cfg, "runtime_mode", schema.RUNTIME_MODES, "desktop"
        )
        self._default_input_source = self._enum_from_config(
            cfg, "input_source", schema.INPUT_SOURCES, "keyboard_mouse"
        )
        self._contrast_ml_per_injection = self._contrast_from_config(cfg)
        self._cannulation_dwell_s = self._dwell_from_config(cfg, cannulation_dwell_s)

        #: 透视开关是 DSA_Renderer 的状态，跨 Session 保留最后一条命令的语义。
        self._fluoroscopy_on = False
        self._reset_session_state(0.0)

    # --- 只读状态 -----------------------------------------------------------

    @property
    def state(self) -> str:
        return self._state

    @property
    def session_id(self) -> Optional[str]:
        return self._session_id

    @property
    def task(self) -> Optional[TaskScript]:
        return self._task

    @property
    def task_id(self) -> Optional[str]:
        return None if self._task is None else self._task.task_id

    @property
    def vessel_model(self) -> Optional[str]:
        return self._vessel_model

    @property
    def start_position(self) -> Optional[str]:
        """器械近端归位的段标签（Req 11.5）。"""
        return self._start_position

    @property
    def instrument_ids(self) -> Tuple[str, ...]:
        return self._instrument_ids

    @property
    def tip_instrument_id(self) -> Optional[str]:
        """取尖端轨迹的器械（缺省是最内层器械，通常即 Guidewire）。"""
        return self._tip_instrument_id

    @property
    def runtime_mode(self) -> str:
        return self._runtime_mode

    @property
    def input_source(self) -> str:
        return self._input_source

    @property
    def contrast_ml_per_injection(self) -> float:
        return self._contrast_ml_per_injection

    @property
    def contrast_injections(self) -> int:
        return self._contrast_injections

    @property
    def fluoroscopy_on(self) -> bool:
        """Fluoroscopy_State：最后一条开关命令的语义（Req 10.5）。"""
        return self._fluoroscopy_on

    @property
    def t_sim(self) -> float:
        """当前时间游标（s）。"""
        return self._t

    @property
    def elapsed_s(self) -> float:
        """Session 开始以来的仿真时长（s），含暂停与发散（对照 `procedure_time_s`）。"""
        if self._started_t is None:
            return 0.0
        return max(0.0, self._t - self._started_t)

    @property
    def procedure_time_s(self) -> float:
        """`procedure_time`：只累计 Running 区间（Req 15.5）。"""
        return metrics.total_duration(self._running_windows())

    @property
    def fluoroscopy_time_s(self) -> float:
        """`fluoroscopy_time`：透视开启区间扣除冻结区间（Req 10.5、15.5）。"""
        return metrics.fluoroscopy_time(self._fluoro_windows(), self._frozen_windows())

    @property
    def contrast_volume_ml(self) -> float:
        """`contrast_volume` = 注射次数 × 单次用量（Req 10.6）。"""
        return self._contrast_injections * self._contrast_ml_per_injection

    @property
    def wall_contact_events(self) -> int:
        return metrics.count_wall_contacts(self._contacts)

    @property
    def cumulative_force_ns(self) -> float:
        if self._force_cache_len != len(self._contacts):
            self._force_cache = metrics.cumulative_force(self._contacts)
            self._force_cache_len = len(self._contacts)
        return self._force_cache

    @property
    def tip_path_length_mm(self) -> float:
        """Running 期间累计的尖端轨迹长度（mm）。"""
        return self._tip_path_mm

    @property
    def cannulation_attempts(self) -> int:
        """`cannulation_attempts`：成功前离开「与 target 相接的父段」的次数（Req 12.6）。"""
        return self._cannulation_attempts

    @property
    def cannulation_dwell_s(self) -> float:
        """判定成功所需的连续驻留时长门槛（s，Req 12.5）。"""
        return self._cannulation_dwell_s

    @property
    def cannulation_dwell_elapsed_s(self) -> float:
        """当前这一段连续驻留 target 的已积累时长（s）；不在 target 内时为 0。"""
        if self._dwell_start_pt is None:
            return 0.0
        return max(0.0, self.procedure_time_s - self._dwell_start_pt)

    @property
    def cannulation_dwell_achieved(self) -> bool:
        """是否已出现过一段 ≥ 门槛的连续驻留（锁存，Req 12.5）。"""
        return self._dwell_achieved

    @property
    def cannulation_succeeded(self) -> bool:
        """本次 Session 是否已判定 cannulation 成功（终止原因 `success`）。"""
        return self._cannulation_succeeded

    @property
    def required_deployment(self) -> Optional[Mapping[str, Any]]:
        """Task_Script 声明的 `required_deployment`（未声明为 None，Req 20.8）。"""
        if self._task is None:
            return None
        return self._task.required_deployment

    @property
    def required_deployment_satisfied(self) -> bool:
        """`required_deployment` 门槛状态；未声明时恒为 True（Req 20.9）。"""
        if self.required_deployment is None:
            return True
        return self._deployment_gate_met

    @property
    def segment_locator(self) -> Optional[SegmentLocator]:
        """本次 Session 的段归属查询器；无 Session 在身时为 None。"""
        return self._locator

    @property
    def target_parent_segment(self) -> Optional[str]:
        """与 target 相接的父段标签（Req 12.6）；未标注时为 None。"""
        return self._target_parent

    @property
    def centerline(self) -> Optional[Centerline]:
        return self._centerline

    # --- 生命周期：Idle → Loading → Running ---------------------------------

    def start(
        self,
        task: Any,
        trainee_alias: Optional[str] = None,
        runtime_mode: Optional[str] = None,
        input_source: Optional[str] = None,
        t: Optional[float] = None,
        centerline: Optional[Centerline] = None,
    ) -> Result[str, SessionError]:
        """`SessionCommand(start, task_id)`：加载并装载任务，成功返回 `session_id`。

        `task` 可以是 `TaskScript`、已解析的 YAML 映射、任务脚本路径，或 `task_id`
        （按 `<task_dir>/<task_id>.yaml` 解析）。校验或装载失败时状态退回 Idle 并返回
        `Err`（Req 11.4：错误消息含缺失/非法字段名）。
        """
        if self._state == FINISHED:
            self.reset()
        if self._state != IDLE:
            return Err(
                self._reject("start", "只能在 Idle 状态开始新 Session，当前为 {0}".format(self._state))
            )

        base_t = 0.0 if t is None else units.assert_time_s(t, "t")
        self._reset_session_state(base_t)
        self._state = LOADING
        self._segment_start = self._t
        self._sync_fluoroscopy()

        task_res = self._resolve_task(task)
        if task_res.is_err:
            return Err(self._fail_loading(task_res.error))
        script = task_res.value

        mode_res = self._resolve_modes(runtime_mode, input_source)
        if mode_res.is_err:
            return Err(self._fail_loading(mode_res.error))
        mode, source = mode_res.value

        scene_res = self._load_scene(script)
        if scene_res.is_err:
            return Err(self._fail_loading(scene_res.error))
        scene = scene_res.value

        self._task = script
        self._session_id = str(self._session_id_factory())
        self._trainee_alias = trainee_alias
        self._runtime_mode = mode
        self._input_source = source
        self._started_at = self._timestamp()
        self._started_t = self._t
        self._vessel_model = _first_text(getattr(scene, "vessel_model", None), script.vessel_model)
        self._start_position = _first_text(
            getattr(scene, "start_position", None), script.start_position
        )
        refs = script.resolved_instruments
        ids = tuple(getattr(scene, "instrument_ids", ()) or tuple(r.instrument_id for r in refs))
        self._instrument_ids = ids
        self._tip_instrument_id = _first_text(
            getattr(scene, "tip_instrument_id", None), _infer_tip_instrument(refs)
        )
        loaded_cl = getattr(scene, "centerline", None)
        for candidate in (loaded_cl, centerline, self._default_centerline):
            if isinstance(candidate, Centerline):
                self._centerline = candidate
                break
        #: 段归属查询器与「与 target 相接的父段」在装载时定下，之后 tick 只查表
        #: （Centerline 缺失时 locate 恒为 None → 永不成功、尝试恒 0，Req 2.3）。
        self._locator = SegmentLocator(self._centerline)
        self._target_parent = self._locator.parent_of(script.target)

        self._transition(RUNNING)
        self._log_info(
            "session_started",
            session_id=self._session_id,
            task_id=script.task_id,
            vessel_model=self._vessel_model,
            start_position=self._start_position,
            instrument_ids=list(self._instrument_ids),
            runtime_mode=mode,
            input_source=source,
        )
        self._publish_state(self.state_snapshot())
        return Ok(self._session_id)

    # --- 生命周期：暂停 / 恢复 / 结束 ---------------------------------------

    def pause(self, t: Optional[float] = None) -> Result[str, SessionError]:
        """`SessionCommand(pause)`：Running → Paused，计时冻结（Req 15.5）。"""
        if self._state != RUNNING:
            return Err(self._reject("pause", "只能在 Running 状态暂停，当前为 {0}".format(self._state)))
        self._advance(t)
        self._transition(PAUSED)
        self._publish_state(self.state_snapshot())
        return Ok(self._state)

    def resume(self, t: Optional[float] = None) -> Result[str, SessionError]:
        """`SessionCommand(resume)`：Paused → Running，计时继续。"""
        if self._state != PAUSED:
            return Err(self._reject("resume", "只能在 Paused 状态恢复，当前为 {0}".format(self._state)))
        self._advance(t)
        self._transition(RUNNING)
        self._publish_state(self.state_snapshot())
        return Ok(self._state)

    def end(self, t: Optional[float] = None) -> Result[SessionSummary, SessionError]:
        """`SessionCommand(end)`：Running → Finished，终止原因 `user_end`。

        状态图里 `Paused` 只通往 `Running`，因此暂停中需先 `resume` 再 `end`。
        """
        if self._state != RUNNING:
            return Err(
                self._reject("end", "只能在 Running 状态结束 Session，当前为 {0}".format(self._state))
            )
        return self.finish(REASON_USER_END, t=t)

    def mark_diverged(self, t: Optional[float] = None) -> Result[str, SessionError]:
        """Running → Diverged（`simulation_diverged`，Req 5.4）：冻结计时等待恢复命令。"""
        if self._state != RUNNING:
            return Err(
                self._reject(
                    "diverged", "只能从 Running 进入 Diverged，当前为 {0}".format(self._state)
                )
            )
        self._advance(t)
        self._transition(DIVERGED)
        self._publish_state(self.state_snapshot())
        return Ok(self._state)

    def restore_snapshot(self, t: Optional[float] = None) -> Result[str, SessionError]:
        """`RecoveryCommand(restore_snapshot)`：Diverged → Running（Req 5.5）。"""
        if self._state != DIVERGED:
            return Err(
                self._reject(
                    "restore_snapshot",
                    "只能在 Diverged 状态恢复，当前为 {0}".format(self._state),
                )
            )
        self._advance(t)
        self._transition(RUNNING)
        self._publish_state(self.state_snapshot())
        return Ok(self._state)

    def abort(self, t: Optional[float] = None) -> Result[SessionSummary, SessionError]:
        """`RecoveryCommand(abort)`：Diverged → Finished，终止原因 `diverged_abort`。"""
        if self._state != DIVERGED:
            return Err(
                self._reject("abort", "只能在 Diverged 状态放弃，当前为 {0}".format(self._state))
            )
        return self.finish(REASON_DIVERGED_ABORT, t=t)

    def finish(
        self, reason: str = REASON_USER_END, t: Optional[float] = None
    ) -> Result[SessionSummary, SessionError]:
        """收尾：停表、发布 `session.summary`、调用持久化钩子（Req 13.2）。"""
        if self._state not in ACTIVE_STATES:
            return Err(
                self._reject("finish", "没有进行中的 Session（当前 {0}）".format(self._state))
            )
        if reason not in schema.TERMINATION_REASONS:
            return Err(
                self._reject(
                    "termination_reason",
                    "终止原因越界：{0!r} 不在 {1} 中".format(
                        reason, list(schema.TERMINATION_REASONS)
                    ),
                )
            )
        self._advance(t)
        self._transition(FINISHED)
        summary = self._build_summary(reason)
        self._log_info(
            "session_finished",
            session_id=summary.session_id,
            task_id=summary.task_id,
            termination_reason=reason,
            procedure_time_s=summary.metrics.procedure_time_s,
            fluoroscopy_time_s=summary.metrics.fluoroscopy_time_s,
            contrast_volume_ml=summary.metrics.contrast_volume_ml,
        )
        self._persist(summary)
        self._publish_summary(summary)
        return Ok(summary)

    def reset(self) -> None:
        """Finished → Idle：清空本次 Session 的账目，等待下一条 start 命令。"""
        self._reset_session_state(self._t)

    # --- 透视与造影 ---------------------------------------------------------

    def set_fluoroscopy(
        self, on: bool, t: Optional[float] = None
    ) -> Result[bool, SessionError]:
        """`FluoroscopyCommand`：Fluoroscopy_State 取最后一条命令的语义（Req 10.5）。

        计时只在 Running 推进，因此暂停中开着的透视不产生 `fluoroscopy_time`。
        """
        self._advance(t)
        self._fluoroscopy_on = bool(on)
        self._sync_fluoroscopy()
        return Ok(self._fluoroscopy_on)

    def inject_contrast(
        self, t: Optional[float] = None, count: int = 1
    ) -> Result[int, SessionError]:
        """`ContrastCommand`：累加注射次数（Req 10.6），返回累计次数。

        `contrast_volume` 由「次数 × 配置的单次用量」得出，与命令里的 `volume_ml`
        无关，以保证两种 Runtime_Mode 口径一致（Req 12.7）。
        """
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            return Err(self._reject("count", "注射次数必须是 >= 1 的整数，实际为 {0!r}".format(count)))
        if self._state not in ACTIVE_STATES:
            return Err(
                self._reject(
                    "contrast", "没有进行中的 Session，注射命令被忽略（当前 {0}）".format(self._state)
                )
            )
        self._advance(t)
        self._contrast_injections += count
        return Ok(self._contrast_injections)

    # --- 器械高阶动作与 required_deployment 门槛（Req 20.6、20.9） -----------

    def on_deployment(
        self, event: Any, t: Optional[float] = None
    ) -> Result[bool, SessionError]:
        """登记一次器械释放/展开/回收/分离，返回门槛的当前满足状态（Req 20.9）。

        `event` 可以是 `DeploymentEvent`，也可以是任何带 `instrument_id` 与
        `deployment_kind` 的对象或映射。门槛按「`instrument_id` 与 `deployment_kind`
        双双匹配 `required_deployment`」判定（`tolerance` 属于器械侧公差，不参与本判定）。

        `trigger_time` 只是事件自带的标注，不用来推进时间游标——游标只由 `on_tick`
        与显式的 `t` 参数推进，以保证两种 Runtime_Mode 下时间轴口径一致（Req 12.7）。
        若此时驻留条件已达成，本次登记会直接把 Session 收尾为 `success`。
        """
        key = _deployment_key(event)
        if key is None:
            return Err(
                self._reject(
                    "deployment",
                    "释放事件必须带 instrument_id 与 deployment_kind，实际为 {0!r}".format(event),
                )
            )
        if self._state not in ACTIVE_STATES:
            return Err(
                self._reject(
                    "deployment",
                    "没有进行中的 Session，释放事件被忽略（当前 {0}）".format(self._state),
                )
            )
        self._advance(t)
        self._deployments.append(key)
        if self._matches_required_deployment(key):
            self._deployment_gate_met = True
            if (
                self._state == RUNNING
                and self._dwell_achieved
                and not self._cannulation_succeeded
            ):
                self._cannulation_succeeded = True
                self.finish(REASON_SUCCESS)
        return Ok(self.required_deployment_satisfied)

    # --- 命令分派 -----------------------------------------------------------

    def handle_command(self, command: Any, t: Optional[float] = None) -> Result[Any, SessionError]:
        """把 PULL 侧收到的载荷对象派发到对应的状态机入口。"""
        if isinstance(command, SessionCommand):
            if command.action == "start":
                return self.start(command.task_id, trainee_alias=command.trainee_alias, t=t)
            if command.action == "pause":
                return self.pause(t)
            if command.action == "resume":
                return self.resume(t)
            return self.end(t)
        if isinstance(command, RecoveryCommand):
            if command.action == "restore_snapshot":
                return self.restore_snapshot(t)
            return self.abort(t)
        if isinstance(command, FluoroscopyCommand):
            return self.set_fluoroscopy(command.state == "on", t)
        if isinstance(command, ContrastCommand):
            return self.inject_contrast(t=t)
        if isinstance(command, DeploymentEvent):
            return self.on_deployment(command, t)
        return Err(
            self._reject("command", "无法识别的命令载荷：{0}".format(type(command).__name__))
        )

    # --- 每 tick 采样 -------------------------------------------------------

    def on_tick(
        self,
        t: Any,
        tip: Any = None,
        contacts: Sequence[Any] = (),
        publish: Optional[bool] = None,
    ) -> Optional[SessionStateSnapshot]:
        """推进时间游标并采样本 tick 的指标，返回 `session.state` 快照。

        `t` 可以是仿真时刻（s），也可以是一个 TickResult 形状的对象（带 `t_sim`、
        `instruments`、`contacts`）——后者会自动取出尖端坐标与接触事件。Idle/Finished
        状态下不采样，返回 None。
        """
        t_sim, tip_point, events = self._read_tick(t, tip, contacts)
        if self._state not in ACTIVE_STATES:
            return None
        self._advance(t_sim)

        if self._state == RUNNING:
            self._accumulate_contacts(events)
            self._track_tip(tip_point)
            reason = self._evaluate_cannulation(tip_point)
            if reason is None and self._task is not None:
                if self.procedure_time_s >= self._task.time_limit_s:
                    reason = REASON_TIMEOUT
            if reason is not None:
                self.finish(reason)

        snapshot = self.state_snapshot()
        should_publish = self._publish_state_on_tick if publish is None else bool(publish)
        if should_publish:
            self._publish_state(snapshot)
        return snapshot

    # --- 快照与汇总 ---------------------------------------------------------

    def metrics_snapshot(self) -> MetricsSnapshot:
        """七项指标的当前值（字段集与 SQLite `sessions` 表对齐）。"""
        return MetricsSnapshot(
            procedure_time_s=self.procedure_time_s,
            fluoroscopy_time_s=self.fluoroscopy_time_s,
            contrast_volume_ml=self.contrast_volume_ml,
            wall_contact_events=self.wall_contact_events,
            cumulative_force_ns=self.cumulative_force_ns,
            path_length_ratio=self._path_length_ratio(),
            cannulation_attempts=self._cannulation_attempts,
        )

    def state_snapshot(self) -> Optional[SessionStateSnapshot]:
        """`session.state` 载荷；无 Session 在身时返回 None。"""
        if self._session_id is None or self._task is None:
            return None
        return SessionStateSnapshot(
            session_id=self._session_id,
            task_id=self._task.task_id,
            state=self._state,
            elapsed_s=self.elapsed_s,
            metrics=self.metrics_snapshot(),
        )

    # --- 内部：时间轴 -------------------------------------------------------

    def _advance(self, t: Optional[float]) -> float:
        """把时间游标推进到 `t`（单调不减；更早的时间戳被忽略）。"""
        if t is None:
            return self._t
        value = units.assert_time_s(t, "t")
        if value > self._t:
            self._t = value
        return self._t

    def _transition(self, new_state: str) -> None:
        self._close_segment()
        self._state = new_state
        self._segment_start = self._t
        self._sync_fluoroscopy()

    def _close_segment(self) -> None:
        start = self._segment_start
        if start is None:
            return
        if self._t > start:
            interval = Interval(start, self._t)
            if self._state == RUNNING:
                self._running_intervals.append(interval)
            elif self._state in _FROZEN_STATES:
                self._frozen_intervals.append(interval)
        self._segment_start = self._t

    def _sync_fluoroscopy(self) -> None:
        """按「透视开关 × 是否有 Session 在身」开合当前的透视区间。"""
        should_open = self._fluoroscopy_on and self._state in ACTIVE_STATES
        if should_open and self._fluoro_since is None:
            self._fluoro_since = self._t
        elif not should_open and self._fluoro_since is not None:
            if self._t > self._fluoro_since:
                self._fluoro_intervals.append(Interval(self._fluoro_since, self._t))
            self._fluoro_since = None

    def _running_windows(self) -> List[Interval]:
        windows = list(self._running_intervals)
        if self._state == RUNNING:
            windows.extend(self._open_window())
        return windows

    def _frozen_windows(self) -> List[Interval]:
        windows = list(self._frozen_intervals)
        if self._state in _FROZEN_STATES:
            windows.extend(self._open_window())
        return windows

    def _fluoro_windows(self) -> List[Interval]:
        windows = list(self._fluoro_intervals)
        if self._fluoro_since is not None and self._t > self._fluoro_since:
            windows.append(Interval(self._fluoro_since, self._t))
        return windows

    def _open_window(self) -> Tuple[Interval, ...]:
        start = self._segment_start
        if start is None or self._t <= start:
            return ()
        return (Interval(start, self._t),)

    # --- 内部：指标采样 -----------------------------------------------------

    def _accumulate_contacts(self, events: Sequence[Any]) -> None:
        """只在 Running 采集接触事件（Req 12.2、12.3、15.5）。"""
        for event in events:
            if not hasattr(event, "t_sim") or not hasattr(event, "force_n"):
                raise metrics.MetricsError(
                    "接触事件必须带 t_sim 与 force_n，实际为 {0!r}".format(event)
                )
            self._contacts.append(event)

    def _track_tip(self, tip: Optional[Vec3]) -> None:
        """累计尖端轨迹长度（mm）。`polyline_length` 对折线拼接可加，故可增量累计。"""
        if tip is None:
            return
        point = _as_point(tip)
        if self._last_tip is not None:
            self._tip_path_mm += metrics.polyline_length((self._last_tip, point))
        self._last_tip = point

    def _path_length_ratio(self) -> Optional[float]:
        """`path_length_ratio`：尖端轨迹长度 ÷ start→target 的中心线弧长（Req 12.4）。

        参考弧长仍取 `metrics.centerline_arc_length_mm`（与 `metrics.path_length_ratio`
        同一口径）；无 Centerline 或段未标注时返回 None（Req 2.3）。
        """
        if self._task is None:
            return None
        reference_mm = metrics.centerline_arc_length_mm(
            self._centerline, self._task.start_position, self._task.target
        )
        if reference_mm is None or reference_mm <= 0.0:
            return None
        return self._tip_path_mm / reference_mm

    def _evaluate_cannulation(self, tip: Optional[Vec3]) -> Optional[str]:
        """cannulation 判定（Req 12.5、12.6、20.9）：成功时返回 `REASON_SUCCESS`。

        只在 `Running` 被调用，因此驻留与尝试计数天然不在 `Paused`/`Diverged` 推进。
        `tip` 为 None（本 tick 没有尖端观测）时不更新任何状态——既不清零驻留，也不
        记尝试；这样「缺一帧数据」不会被误判成离开某个段。
        """
        task = self._task
        if task is None or self._cannulation_succeeded:
            return None
        locator = self._locator
        if locator is not None and tip is not None:
            label = locator.locate(_as_point(tip))
            self._update_attempts(label)
            self._update_dwell(label, task.target)
        if self._dwell_achieved and self.required_deployment_satisfied:
            self._cannulation_succeeded = True
            return REASON_SUCCESS
        return None

    def _update_attempts(self, label: Optional[str]) -> None:
        """成功前每次「离开与 target 相接的父段边界」记一次尝试（Req 12.6）。

        「离开」= 上一次观测在该父段内、本次观测不在该父段内（别的段或不属于任何
        已标注段皆算）。父段未标注（`parent_of` 为 None）时不计数。
        """
        parent = self._target_parent
        previous = self._last_segment
        self._last_segment = label
        if parent is None or previous != parent or label == parent:
            return
        self._cannulation_attempts += 1

    def _update_dwell(self, label: Optional[str], target: str) -> None:
        """维护「连续驻留 target」的计时（Req 12.5）。

        用 `procedure_time` 作钟：它只在 Running 推进，因此暂停/发散期间驻留不增长；
        离开 target 即清零，重新进入重新起表。一旦达到门槛就锁存 `_dwell_achieved`，
        使 `required_deployment` 迟到时仍能判成功（Req 20.9）。
        """
        if label != target:
            self._dwell_start_pt = None
            return
        elapsed_pt = self.procedure_time_s
        if self._dwell_start_pt is None:
            self._dwell_start_pt = elapsed_pt
            return
        dwell = elapsed_pt - self._dwell_start_pt
        if dwell + _DWELL_EPSILON_S >= self._cannulation_dwell_s:
            self._dwell_achieved = True

    def _matches_required_deployment(self, key: Tuple[str, str]) -> bool:
        required = self.required_deployment
        if required is None:
            return False
        return (
            key[0] == required.get("instrument_id")
            and key[1] == required.get("deployment_kind")
        )

    # --- 内部：任务与场景装载 -----------------------------------------------

    def _resolve_task(self, task: Any) -> Result[TaskScript, SessionError]:
        if isinstance(task, TaskScript):
            return Ok(task)
        if isinstance(task, Mapping):
            return _wrap_result(parse_task_script(task), "task", ERR_SESSION_LOAD_FAILED)
        if isinstance(task, str) and task.strip():
            if self._task_loader is not None:
                return _wrap_result(self._task_loader(task), "task_id", ERR_SESSION_LOAD_FAILED)
            return _wrap_result(
                load_task_script(self._task_path(task)), "task_id", ERR_SESSION_LOAD_FAILED
            )
        return Err(
            SessionError(
                code=ERR_SESSION_COMMAND_REJECTED,
                field="task_id",
                message="start 命令必须给出 task_id 或 TaskScript，实际为 {0!r}".format(task),
            )
        )

    def _task_path(self, task_id: str) -> str:
        if os.path.isfile(task_id):
            return task_id
        if task_id.endswith(".yaml") or task_id.endswith(".yml"):
            return os.path.join(self._task_dir, task_id)
        return os.path.join(self._task_dir, "{0}.yaml".format(task_id))

    def _resolve_modes(
        self, runtime_mode: Optional[str], input_source: Optional[str]
    ) -> Result[Tuple[str, str], SessionError]:
        mode = self._default_runtime_mode if runtime_mode is None else runtime_mode
        source = self._default_input_source if input_source is None else input_source
        if mode not in schema.RUNTIME_MODES:
            return Err(
                self._reject(
                    "runtime_mode",
                    "runtime_mode 越界：{0!r} 不在 {1} 中".format(mode, list(schema.RUNTIME_MODES)),
                )
            )
        if source not in schema.INPUT_SOURCES:
            return Err(
                self._reject(
                    "input_source",
                    "input_source 越界：{0!r} 不在 {1} 中".format(
                        source, list(schema.INPUT_SOURCES)
                    ),
                )
            )
        return Ok((mode, source))

    def _load_scene(self, script: TaskScript) -> Result[Any, SessionError]:
        """装载 Vessel_Model 与器械（Req 11.5）；缺省实现只做 Session 侧账目登记。"""
        if self._scene_loader is None:
            return Ok(LoadedScene())
        outcome = self._scene_loader(script)
        if hasattr(outcome, "is_err"):
            return _wrap_result(outcome, "vessel_model", ERR_SESSION_LOAD_FAILED)
        return Ok(outcome)

    def _fail_loading(self, error: SessionError) -> SessionError:
        """Loading 失败 → 退回 Idle（design.md 状态图），并记一条结构化日志。"""
        self._reset_session_state(self._t)
        if self._logger is not None:
            self._logger.error(error.code, **error.as_context())
        return error

    # --- 内部：汇总与发布 ---------------------------------------------------

    def _build_summary(self, reason: str) -> SessionSummary:
        task = self._task
        extensions = None
        if task is not None and task.metrics_extensions is not None:
            extensions = json.dumps(
                task.metrics_extensions, ensure_ascii=False, sort_keys=True
            )
        return SessionSummary(
            session_id=self._session_id or "",
            task_id="" if task is None else task.task_id,
            started_at=self._started_at or self._timestamp(),
            ended_at=self._timestamp(),
            termination_reason=reason,
            runtime_mode=self._runtime_mode,
            input_source=self._input_source,
            success=(reason == REASON_SUCCESS),
            trainee_alias=self._trainee_alias,
            metrics=self.metrics_snapshot(),
            metrics_extensions_json=extensions,
        )

    def _persist(self, summary: SessionSummary) -> None:
        if self._store is None:
            return
        outcome = self._store(summary)
        if outcome is not None and getattr(outcome, "is_err", False):
            self._log_error(outcome.error)

    def _publish_state(self, snapshot: Optional[SessionStateSnapshot]) -> None:
        if snapshot is None:
            return
        self._publish("publish_session_state", schema.MessageType.SESSION_STATE, snapshot)

    def _publish_summary(self, summary: SessionSummary) -> None:
        self._publish("publish_session_summary", schema.MessageType.SESSION_SUMMARY, summary)

    def _publish(self, method: str, msg_type: str, payload: Any) -> None:
        pub = self._publisher
        if pub is None:
            return
        sender = getattr(pub, method, None)
        outcome = sender(payload) if sender is not None else pub.publish(msg_type, payload)
        if outcome is not None and getattr(outcome, "is_err", False):
            self._log_error(outcome.error)

    # --- 内部：配置与日志 ---------------------------------------------------

    def _enum_from_config(
        self, cfg: Mapping[str, Any], key: str, allowed: Sequence[str], default: str
    ) -> str:
        value = get_value(cfg, key, default)
        if value in allowed:
            return str(value)
        self._log_config_fallback(key, value, default)
        return default

    def _contrast_from_config(self, cfg: Mapping[str, Any]) -> float:
        raw = get_value(
            cfg, "assessment.contrast_ml_per_injection", DEFAULT_CONTRAST_ML_PER_INJECTION
        )
        if not isinstance(raw, bool) and isinstance(raw, (int, float)):
            value = float(raw)
            if math.isfinite(value) and value > 0.0:
                return value
        self._log_config_fallback(
            "assessment.contrast_ml_per_injection", raw, DEFAULT_CONTRAST_ML_PER_INJECTION
        )
        return DEFAULT_CONTRAST_ML_PER_INJECTION

    def _dwell_from_config(
        self, cfg: Mapping[str, Any], override: Optional[float]
    ) -> float:
        """驻留门槛：构造参数优先，其次 `assessment.cannulation_dwell_s`，再兜默认值。"""
        if override is not None:
            return units.assert_time_s(override, "cannulation_dwell_s")
        raw = get_value(cfg, "assessment.cannulation_dwell_s", CANNULATION_DWELL_S)
        if not isinstance(raw, bool) and isinstance(raw, (int, float)):
            value = float(raw)
            if math.isfinite(value) and value >= 0.0:
                return value
        self._log_config_fallback(
            "assessment.cannulation_dwell_s", raw, CANNULATION_DWELL_S
        )
        return CANNULATION_DWELL_S

    def _log_config_fallback(self, field: str, value: Any, default: Any) -> None:
        if self._logger is None:
            return
        self._logger.warning(
            ERR_CONFIG_INVALID,
            field=field,
            detail="取值非法：{0!r}，已回退默认值 {1!r}".format(value, default),
        )

    def _log_info(self, code: str, **context: Any) -> None:
        if self._logger is not None:
            self._logger.info(code, **context)

    def _log_error(self, error: Any) -> None:
        if self._logger is None:
            return
        code = getattr(error, "code", ERR_SESSION_LOAD_FAILED)
        context = error.as_context() if hasattr(error, "as_context") else {"detail": repr(error)}
        self._logger.error(code, **context)

    def _reject(self, field: str, message: str) -> SessionError:
        error = SessionError(
            code=ERR_SESSION_COMMAND_REJECTED, field=field, message=message
        )
        if self._logger is not None:
            self._logger.warning(error.code, **error.as_context())
        return error

    def _timestamp(self) -> str:
        return _iso(self._wall_clock())

    # --- 内部：tick 输入归一化 ----------------------------------------------

    def _read_tick(
        self, t: Any, tip: Any, contacts: Sequence[Any]
    ) -> Tuple[Optional[float], Any, Tuple[Any, ...]]:
        events = tuple(contacts or ())
        if hasattr(t, "t_sim"):  # TickResult 形状的对象
            result = t
            t_sim = getattr(result, "t_sim")
            if not events:
                events = tuple(getattr(result, "contacts", ()) or ())
            if tip is None:
                tip = self._tip_from(result)
        else:
            t_sim = t
        return t_sim, tip, events

    def _tip_from(self, result: Any) -> Optional[Vec3]:
        """从 TickResult 形状的对象里取出取样器械的尖端坐标（mm）。"""
        states = tuple(getattr(result, "instruments", ()) or ())
        if not states:
            return None
        chosen = None
        for state in states:
            if getattr(state, "instrument_id", None) == self._tip_instrument_id:
                chosen = state
                break
        if chosen is None:
            for state in states:
                if getattr(state, "instrument_type", None) == "guidewire":
                    chosen = state
                    break
        if chosen is None:
            chosen = states[0]
        coords = tuple(getattr(chosen, "nodes_mm", ()) or ())
        index = int(getattr(chosen, "tip_index", 0))
        offset = 3 * index
        if len(coords) < offset + 3:
            return None
        return (float(coords[offset]), float(coords[offset + 1]), float(coords[offset + 2]))

    # --- 内部：状态复位 -----------------------------------------------------

    def _reset_session_state(self, t: float) -> None:
        self._state = IDLE
        self._t = units.assert_time_s(t, "t")
        self._segment_start = None  # type: Optional[float]
        self._running_intervals = []  # type: List[Interval]
        self._frozen_intervals = []  # type: List[Interval]
        self._fluoro_intervals = []  # type: List[Interval]
        self._fluoro_since = None  # type: Optional[float]
        self._contacts = []  # type: List[Any]
        self._force_cache = 0.0
        self._force_cache_len = 0
        self._contrast_injections = 0
        self._tip_path_mm = 0.0
        self._last_tip = None  # type: Optional[Vec3]
        self._cannulation_attempts = 0
        self._locator = None  # type: Optional[SegmentLocator]
        self._target_parent = None  # type: Optional[str]
        #: 上一次观测到的段归属，用于识别「离开父段边界」这一次转移（Req 12.6）。
        self._last_segment = None  # type: Optional[str]
        #: 当前连续驻留 target 的起点（以 procedure_time 计），不在 target 内为 None。
        self._dwell_start_pt = None  # type: Optional[float]
        self._dwell_achieved = False
        self._cannulation_succeeded = False
        self._deployments = []  # type: List[Tuple[str, str]]
        self._deployment_gate_met = False
        self._session_id = None  # type: Optional[str]
        self._task = None  # type: Optional[TaskScript]
        self._trainee_alias = None  # type: Optional[str]
        self._started_at = None  # type: Optional[str]
        self._started_t = None  # type: Optional[float]
        self._vessel_model = None  # type: Optional[str]
        self._start_position = None  # type: Optional[str]
        self._instrument_ids = ()  # type: Tuple[str, ...]
        self._tip_instrument_id = None  # type: Optional[str]
        self._centerline = self._default_centerline
        self._runtime_mode = self._default_runtime_mode
        self._input_source = self._default_input_source


# --- 模块级辅助 -------------------------------------------------------------

def _default_session_id() -> str:
    return uuid.uuid4().hex


def _iso(when: Any) -> str:
    """墙钟 → ISO-8601 字符串（与结构化日志的 `ts` 同格式）。"""
    if isinstance(when, str):
        return when
    if isinstance(when, datetime):
        try:
            return when.astimezone().isoformat()
        except (ValueError, OSError):  # pragma: no cover - 极早时间戳无本地时区
            return when.isoformat()
    return str(when)


def _first_text(*candidates: Any) -> Optional[str]:
    for value in candidates:
        if isinstance(value, str) and value.strip():
            return value
    return None


def _infer_tip_instrument(refs: Sequence[Any]) -> Optional[str]:
    """取最内层器械（未被任何器械声明为 `attached_parent` 的那个）作为尖端来源。"""
    ids = [getattr(r, "instrument_id", None) for r in refs]
    parents = set(
        getattr(r, "attached_parent", None)
        for r in refs
        if getattr(r, "attached_parent", None) is not None
    )
    for instrument_id in ids:
        if instrument_id is not None and instrument_id not in parents:
            return instrument_id
    return ids[0] if ids else None


def _deployment_key(event: Any) -> Optional[Tuple[str, str]]:
    """释放事件 → `(instrument_id, deployment_kind)`；字段缺失或非法时返回 None。

    同时接受 `DeploymentEvent`、任何带同名属性的对象，以及解码后的原始映射。
    """
    if isinstance(event, Mapping):
        instrument_id = event.get("instrument_id")
        kind = event.get("deployment_kind")
    else:
        instrument_id = getattr(event, "instrument_id", None)
        kind = getattr(event, "deployment_kind", None)
    if not isinstance(instrument_id, str) or not instrument_id.strip():
        return None
    if not isinstance(kind, str) or kind not in schema.DEPLOYMENT_KINDS:
        return None
    return (instrument_id, kind)


def _as_point(value: Any) -> Vec3:
    """尖端坐标归一为 3 元组（mm），分量必须有限。"""
    if isinstance(value, (str, bytes)) or isinstance(value, Mapping):
        raise metrics.MetricsError("尖端坐标必须是 3 个数值分量，实际为 {0!r}".format(value))
    try:
        comps = tuple(value)
    except TypeError:
        raise metrics.MetricsError("尖端坐标必须是 3 个数值分量，实际为 {0!r}".format(value))
    if len(comps) != 3:
        raise metrics.MetricsError(
            "尖端坐标必须是 3 个分量，实际为 {0} 个".format(len(comps))
        )
    return (
        units.assert_finite(comps[0], "tip.x"),
        units.assert_finite(comps[1], "tip.y"),
        units.assert_finite(comps[2], "tip.z"),
    )


def _wrap_result(outcome: Any, field: str, fallback_code: str) -> Result[Any, SessionError]:
    """把其他层的 `Result` 归一为 `Result[T, SessionError]`，保留原错误码与字段名。"""
    if not hasattr(outcome, "is_err"):
        return Ok(outcome)
    if outcome.is_ok:
        return Ok(outcome.value)
    error = outcome.error
    if isinstance(error, SessionError):
        return Err(error)
    return Err(
        SessionError(
            code=str(getattr(error, "code", fallback_code)),
            field=str(getattr(error, "field", getattr(error, "field_name", field)) or field),
            message=str(getattr(error, "message", error)),
        )
    )
