"""Property 15: cannulation 判定状态机（任务 10.7）。

design.md「Correctness Properties」原文：

    *对于任意*带时间戳的尖端轨迹与任意 required_deployment 达成情况，cannulation
    判定成功当且仅当存在一段连续驻留目标命名段且时长 ≥500 ms 的区间，并且（任务未
    声明 required_deployment 或其已达成）；成功后 `procedure_time` 不再增长；
    `cannulation_attempts` 等于「进入与目标段相接的父段后、在达成成功前离开该父段
    边界」的次数。

**Validates: Requirements 12.5, 12.6, 20.9**

被测对象是 `sim/assessment/session_runner.py` 的 `SessionRunner`（任务 10.6 实现的
cannulation 判定），段归属一律经 `sim/assessment/segment_locator.py` 查询。

**轨迹生成**：不生成任意空间坐标（那样绝大多数样本落在「不属于任何段」，观察面太
窄），而是在三类**有语义**的采样位置间随机游走——「父段内」/「target 段内」/「不属于
任何已标注段」，每类位置带一点不改变段归属的横向抖动（半径 2 mm、判定倍数 k=1.5 →
阈值 3 mm，抖动 ≤1 mm）。时间增量随机，且一律取 5 ms 的整数倍，使参考模型可以在整数
毫秒域内推演、与实现的浮点求和相差远小于其 1e-9 容差；`time_limit_s` 在需要观察
timeout 的用例里取 2.503 s（非 5 ms 的整数倍），从而不存在「恰好等于时限」的临界样本。
序列里还混入 `pause` / `resume`（验证驻留以 `procedure_time` 为钟）与匹配/不匹配的
`DeploymentEvent`（验证 Req 20.9 的门槛）。

**参考模型**：`_Model` 只吃「生成的段标签序列 + 时间增量 + 事件是否匹配」，自己维护
一份状态机（状态 / 时间游标 / 净运行时长 / 驻留起点 / 尝试次数 / 门槛），不读被测对象
的任何字段；断言只比对被测的公开属性（`cannulation_*` / `procedure_time_s` /
`state` / `required_deployment_satisfied`）。此外「存在一段连续驻留 ≥ 门槛」还用另一种
独立写法复核一遍：对模型记录下来的 `(标签, 净运行时长)` 采样序列切分连续 target 段，
取最长一段的时长。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Tuple

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sim.assessment import session_runner as sr
from sim.assessment.metrics import Centerline
from sim.assessment.session_runner import SessionRunner
from sim.assessment.task_script import parse_task_script
from sim.bus import schema
from sim.bus.schema import DeploymentEvent
from tests.pbt_settings import MAX_EXAMPLES

pytestmark = pytest.mark.property

ABS_TOL = 1e-6

PARENT_LABEL = "aortic_arch_entry"
TARGET_LABEL = "MCA_M1_left"

#: 生成器用的三类采样位置。
AT_PARENT = "at_parent"
AT_TARGET = "at_target"
AT_OUTSIDE = "at_outside"

#: 驻留门槛（Req 12.5：500 ms），与 `sr.CANNULATION_DWELL_S` 同一口径。
DWELL_MS = int(round(sr.CANNULATION_DWELL_S * 1000))

#: 「不会撞上 timeout」的时限（s）；观察 timeout 的用例改用 `TIMEOUT_LIMIT_MS`。
BIG_LIMIT_S = 1.0e6

#: 观察 timeout 用的时限（ms）。取 2503 而非 2500：所有时间增量都是 5 ms 的整数倍，
#: 因此 `procedure_time` 永远不会恰好等于时限，杜绝「≥ 比较的临界样本」。
TIMEOUT_LIMIT_MS = 2503

CONFIG = {
    "runtime_mode": "desktop",
    "input_source": "keyboard_mouse",
    "assessment": {"contrast_ml_per_injection": 5.0},
}

TASK_MAPPING = {
    "task_id": "MCA_M1_cannulation",
    "vessel_model": "cada_001",
    "start_position": PARENT_LABEL,
    "target": TARGET_LABEL,
    "time_limit_s": BIG_LIMIT_S,
    "metrics": [{"procedure_time": {"weight": 1.0}}],
}

#: Req 20.9 的门槛声明：cath_1 的 release 动作。
RELEASE_CATH = {"instrument_id": "cath_1", "deployment_kind": "release"}


# --- 场景（中心线可用性的四种档位，含 Req 2.3 的降级） ----------------------

def _straight_centerline(count: int = 11, spacing_mm: float = 10.0) -> Centerline:
    """沿 x 轴等距采样：父段 `[0,4]`、target 段 `[5,10]`，半径 2 mm。"""
    return Centerline(
        points_mm=tuple((i * spacing_mm, 0.0, 0.0) for i in range(count)),
        radii_mm=tuple([2.0] * count),
        segments=(
            {"label": PARENT_LABEL, "sample_range": [0, 4], "parent": None},
            {"label": TARGET_LABEL, "sample_range": [5, count - 1], "parent": PARENT_LABEL},
        ),
    )


def _unavailable_centerline() -> Centerline:
    """`available=False`：段声明还在，但 `locate` 恒为 None（Req 2.3）。"""
    count = 11
    return Centerline(
        points_mm=tuple((i * 10.0, 0.0, 0.0) for i in range(count)),
        radii_mm=tuple([2.0] * count),
        segments=(
            {"label": PARENT_LABEL, "sample_range": [0, 4], "parent": None},
            {"label": TARGET_LABEL, "sample_range": [5, count - 1], "parent": PARENT_LABEL},
        ),
        available=False,
    )


def _target_unlabeled_centerline() -> Centerline:
    """只标注了父段：target 段未被 `segments.json` 覆盖（Req 2.2 允许只标注子集）。"""
    count = 11
    return Centerline(
        points_mm=tuple((i * 10.0, 0.0, 0.0) for i in range(count)),
        radii_mm=tuple([2.0] * count),
        segments=({"label": PARENT_LABEL, "sample_range": [0, count - 1], "parent": None},),
    )


SCENE_FULL = "full"
SCENE_NO_CENTERLINE = "no_centerline"
SCENE_UNAVAILABLE = "unavailable"
SCENE_TARGET_UNLABELED = "target_unlabeled"

DEGRADED_SCENES = (SCENE_NO_CENTERLINE, SCENE_UNAVAILABLE, SCENE_TARGET_UNLABELED)


@dataclass(frozen=True)
class Scene(object):
    """一个场景：注入的 Centerline + 「采样位置 → 段标签」的预期映射 + target 的父段。"""

    centerline: Optional[Centerline]
    label_of: Dict[str, Optional[str]]
    parent_label: Optional[str]


def _scene(kind: str) -> Scene:
    if kind == SCENE_FULL:
        return Scene(
            centerline=_straight_centerline(),
            label_of={AT_PARENT: PARENT_LABEL, AT_TARGET: TARGET_LABEL, AT_OUTSIDE: None},
            parent_label=PARENT_LABEL,
        )
    if kind == SCENE_NO_CENTERLINE:
        return Scene(
            centerline=None,
            label_of={AT_PARENT: None, AT_TARGET: None, AT_OUTSIDE: None},
            parent_label=None,
        )
    if kind == SCENE_UNAVAILABLE:
        return Scene(
            centerline=_unavailable_centerline(),
            label_of={AT_PARENT: None, AT_TARGET: None, AT_OUTSIDE: None},
            parent_label=PARENT_LABEL,
        )
    if kind == SCENE_TARGET_UNLABELED:
        return Scene(
            centerline=_target_unlabeled_centerline(),
            # 整条中心线都归父段，因此 target 位置也只会被判成父段。
            label_of={AT_PARENT: PARENT_LABEL, AT_TARGET: PARENT_LABEL, AT_OUTSIDE: None},
            parent_label=None,
        )
    raise AssertionError("未知场景 {0!r}".format(kind))


def _tip(where: str, jitter_mm: float) -> Tuple[float, float, float]:
    """采样位置 → 尖端坐标（mm）。横向抖动 ≤1 mm 不改变段归属（阈值 3 mm）。"""
    if where == AT_PARENT:
        return (0.0, jitter_mm, 0.0)
    if where == AT_TARGET:
        return (50.0, jitter_mm, 0.0)
    # x=45 距最近采样点 5 mm > 1.5 × 2 mm，落在任何已标注段之外。
    return (45.0, jitter_mm, 0.0)


# --- 被测对象构造 -----------------------------------------------------------

def _task(required_deployment=None, limit_ms: Optional[int] = None):
    data = dict(TASK_MAPPING)
    if limit_ms is not None:
        data["time_limit_s"] = limit_ms / 1000.0
    if required_deployment is not None:
        data["required_deployment"] = dict(required_deployment)
    return parse_task_script(data).unwrap()


def _runner(centerline: Optional[Centerline], store=None) -> SessionRunner:
    return SessionRunner(
        config=CONFIG,
        centerline=centerline,
        wall_clock=lambda: datetime(2024, 5, 1, 9, 0, 0),
        session_id_factory=lambda: "sess-prop15",
        publish_state_on_tick=False,
        store=store,
    )


# --- 生成器 -----------------------------------------------------------------

#: 权重靠重复条目表达：tick 占多数，target 位置占多数（否则难以生成成功样本）。
KIND_POOL = (
    "tick",
    "tick",
    "tick",
    "tick",
    "tick",
    "deploy_match",
    "deploy_other",
    "pause",
    "resume",
)

WHERE_POOL = (AT_TARGET, AT_TARGET, AT_TARGET, AT_PARENT, AT_PARENT, AT_OUTSIDE)

#: 时间增量：5 ms 的整数倍，5..800 ms。
dt_ms = st.integers(min_value=1, max_value=160).map(lambda n: n * 5)
jitters = st.integers(min_value=-10, max_value=10).map(lambda n: n / 10.0)


@dataclass(frozen=True)
class Step(object):
    """一步操作：`dt_ms` 是相对当前时间游标的增量（严格为正，故游标单调前进）。"""

    kind: str
    dt_ms: int
    where: str
    jitter_mm: float


steps = st.builds(
    Step,
    kind=st.sampled_from(KIND_POOL),
    dt_ms=dt_ms,
    where=st.sampled_from(WHERE_POOL),
    jitter_mm=jitters,
)
step_lists = st.lists(steps, min_size=0, max_size=28)


def _tick(dt: int, where: str = AT_TARGET) -> Step:
    return Step(kind="tick", dt_ms=dt, where=where, jitter_mm=0.0)


def _dwell_tail() -> List[Step]:
    """一条「必然把驻留条件顶到达标」的尾巴：先解除可能的 Paused，再连驻 target。"""
    return [
        Step(kind="resume", dt_ms=5, where=AT_TARGET, jitter_mm=0.0),
        _tick(5, AT_OUTSIDE),  # 清零驻留，使随后两拍构成一段完整的连续驻留
        _tick(5, AT_TARGET),
        _tick(DWELL_MS + 100, AT_TARGET),
    ]


# --- 参考模型 ---------------------------------------------------------------

class _Model(object):
    """Property 15 的参考状态机：只吃生成数据，不读被测对象。

    时间一律用整数毫秒，故「驻留 ≥ 门槛」「净运行时长 ≥ 时限」两处比较都是精确的。
    """

    def __init__(
        self,
        target_label: str,
        parent_label: Optional[str],
        dwell_ms: int,
        limit_ms: int,
        has_required_deployment: bool,
    ) -> None:
        self.target_label = target_label
        self.parent_label = parent_label
        self.dwell_ms = dwell_ms
        self.limit_ms = limit_ms
        self.has_required = has_required_deployment

        self.state = sr.RUNNING
        self.cursor_ms = 0
        self.procedure_ms = 0
        self.prev_label = None  # type: Optional[str]
        self.dwell_start_ms = None  # type: Optional[int]
        self.achieved = False
        self.attempts = 0
        self.deployment_seen = False
        self.succeeded = False
        self.reason = None  # type: Optional[str]
        #: 每个「被判定的」tick 留下的 (段标签, 当时净运行时长 ms)。
        self.samples = []  # type: List[Tuple[Optional[str], int]]

    # --- 只读派生量 -----------------------------------------------------

    @property
    def gate_satisfied(self) -> bool:
        """`required_deployment` 门槛：未声明时恒满足（Req 20.9）。"""
        return (not self.has_required) or self.deployment_seen

    @property
    def procedure_time_s(self) -> float:
        return self.procedure_ms / 1000.0

    @property
    def dwell_elapsed_ms(self) -> int:
        if self.dwell_start_ms is None:
            return 0
        return self.procedure_ms - self.dwell_start_ms

    # --- 状态机 ---------------------------------------------------------

    def _advance(self, t_ms: int) -> None:
        if self.state == sr.RUNNING:
            self.procedure_ms += t_ms - self.cursor_ms
        self.cursor_ms = t_ms

    def _finish(self, reason: str) -> None:
        self.state = sr.FINISHED
        self.reason = reason

    def tick(self, t_ms: int, label: Optional[str]) -> None:
        if self.state == sr.FINISHED:
            return  # 停表：Finished 状态下 on_tick 既不推进游标也不采样
        self._advance(t_ms)
        if self.state != sr.RUNNING:
            return  # Paused 不采样，驻留与尝试都不动（Req 15.5）
        self.samples.append((label, self.procedure_ms))
        self._count_attempt(label)
        self._track_dwell(label)
        if self.achieved and self.gate_satisfied:
            self.succeeded = True
            self._finish(sr.REASON_SUCCESS)
            return
        if self.procedure_ms >= self.limit_ms:
            self._finish(sr.REASON_TIMEOUT)

    def pause(self, t_ms: int) -> None:
        if self.state != sr.RUNNING:
            return  # 命令被拒：游标不动
        self._advance(t_ms)
        self.state = sr.PAUSED

    def resume(self, t_ms: int) -> None:
        if self.state != sr.PAUSED:
            return
        self._advance(t_ms)
        self.state = sr.RUNNING

    def deployment(self, t_ms: int, matches: bool) -> None:
        if self.state not in (sr.RUNNING, sr.PAUSED):
            return
        self._advance(t_ms)
        if not matches:
            return
        self.deployment_seen = True
        if self.state == sr.RUNNING and self.achieved and not self.succeeded:
            self.succeeded = True
            self._finish(sr.REASON_SUCCESS)

    def end(self, t_ms: int) -> None:
        if self.state != sr.RUNNING:
            return
        self._advance(t_ms)
        self._finish(sr.REASON_USER_END)

    # --- 判定细则 -------------------------------------------------------

    def _count_attempt(self, label: Optional[str]) -> None:
        """Req 12.6：成功前每一次「在父段内 → 不在父段内」的转移记一次尝试。"""
        previous = self.prev_label
        self.prev_label = label
        if self.parent_label is None:
            return  # 父段未标注 → 无从判定「离开父段边界」
        if previous == self.parent_label and label != self.parent_label:
            self.attempts += 1

    def _track_dwell(self, label: Optional[str]) -> None:
        """Req 12.5：连续驻留 target ≥ 门槛即锁存；离开 target 立即清零。"""
        if label != self.target_label:
            self.dwell_start_ms = None
            return
        if self.dwell_start_ms is None:
            self.dwell_start_ms = self.procedure_ms
            return
        if self.procedure_ms - self.dwell_start_ms >= self.dwell_ms:
            self.achieved = True


def _longest_target_dwell_ms(
    samples: Sequence[Tuple[Optional[str], int]], target_label: str
) -> int:
    """「存在一段连续驻留 ≥ 门槛」的另一种独立写法：切分连续 target 段取最长。"""
    best = 0
    start = None  # type: Optional[int]
    for label, procedure_ms in samples:
        if label != target_label:
            start = None
            continue
        if start is None:
            start = procedure_ms
            continue
        best = max(best, procedure_ms - start)
    return best


# --- 回放：被测对象与参考模型并行推进 ---------------------------------------

@dataclass(frozen=True)
class Snap(object):
    """一步操作前后的可观测量（全部取自被测的公开属性）。"""

    state: str
    attempts: int
    procedure_time_s: float
    dwell_elapsed_s: float
    dwell_achieved: bool
    succeeded: bool
    gate_satisfied: bool


def _snap(runner: SessionRunner) -> Snap:
    return Snap(
        state=runner.state,
        attempts=runner.cannulation_attempts,
        procedure_time_s=runner.procedure_time_s,
        dwell_elapsed_s=runner.cannulation_dwell_elapsed_s,
        dwell_achieved=runner.cannulation_dwell_achieved,
        succeeded=runner.cannulation_succeeded,
        gate_satisfied=runner.required_deployment_satisfied,
    )


@dataclass(frozen=True)
class Trace(object):
    runner: SessionRunner
    model: _Model
    scene: Scene
    snaps: List[Tuple[Step, Snap, Snap]]
    summaries: List[object]

    @property
    def longest_dwell_ms(self) -> int:
        return _longest_target_dwell_ms(self.model.samples, TARGET_LABEL)


_MATCHING = dict(RELEASE_CATH)
_NON_MATCHING = {"instrument_id": "gw_1", "deployment_kind": "expand"}


def _replay(
    plan: Sequence[Step],
    scene_kind: str = SCENE_FULL,
    required_deployment=None,
    limit_ms: Optional[int] = None,
) -> Trace:
    """在一个新 Session 上回放操作序列，同时推进参考模型。"""
    scene = _scene(scene_kind)
    summaries = []  # type: List[object]
    runner = _runner(scene.centerline, store=summaries.append)
    assert runner.start(_task(required_deployment, limit_ms), t=0.0).is_ok
    assert runner.target_parent_segment == scene.parent_label

    model = _Model(
        target_label=TARGET_LABEL,
        parent_label=scene.parent_label,
        dwell_ms=DWELL_MS,
        limit_ms=int(BIG_LIMIT_S * 1000) if limit_ms is None else limit_ms,
        has_required_deployment=required_deployment is not None,
    )

    snaps = []  # type: List[Tuple[Step, Snap, Snap]]
    for step in plan:
        before = _snap(runner)
        t_ms = model.cursor_ms + step.dt_ms
        t_s = t_ms / 1000.0
        if step.kind == "tick":
            tip = _tip(step.where, step.jitter_mm)
            # 生成器自洽性检查：模型假定的段标签与 SegmentLocator 的判定一致。
            locator = runner.segment_locator
            if locator is not None:
                assert locator.locate(tip) == scene.label_of[step.where]
            runner.on_tick(t_s, tip=tip)
            model.tick(t_ms, scene.label_of[step.where])
        elif step.kind == "deploy_match":
            runner.on_deployment(_event(_MATCHING, t_s), t=t_s)
            model.deployment(t_ms, required_deployment is not None)
        elif step.kind == "deploy_other":
            runner.on_deployment(_event(_NON_MATCHING, t_s), t=t_s)
            model.deployment(t_ms, False)
        elif step.kind == "pause":
            runner.pause(t_s)
            model.pause(t_ms)
        elif step.kind == "resume":
            runner.resume(t_s)
            model.resume(t_ms)
        elif step.kind == "end":
            runner.end(t_s)
            model.end(t_ms)
        else:  # pragma: no cover - 生成器不产生其它 kind
            raise AssertionError("未知操作 {0!r}".format(step.kind))
        snaps.append((step, before, _snap(runner)))

    return Trace(runner=runner, model=model, scene=scene, snaps=snaps, summaries=summaries)


def _event(spec: Dict[str, str], t_s: float) -> DeploymentEvent:
    return DeploymentEvent(
        instrument_id=spec["instrument_id"],
        deployment_kind=spec["deployment_kind"],
        trigger_time=t_s,
    )


def _assert_matches_model(trace: Trace) -> None:
    """被测公开属性 ↔ 参考模型逐项比对。"""
    runner, model = trace.runner, trace.model
    assert runner.state == model.state
    assert runner.cannulation_succeeded is model.succeeded
    assert runner.cannulation_dwell_achieved is model.achieved
    assert runner.required_deployment_satisfied is model.gate_satisfied
    assert runner.cannulation_attempts == model.attempts
    assert runner.procedure_time_s == pytest.approx(model.procedure_time_s, abs=ABS_TOL)
    assert runner.cannulation_dwell_elapsed_s == pytest.approx(
        model.dwell_elapsed_ms / 1000.0, abs=ABS_TOL
    )
    assert runner.metrics_snapshot().cannulation_attempts == model.attempts


# --- 条款 1：成功 ⟺ 连续驻留达标 ∧ 门槛满足（Req 12.5、20.9） ----------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(plan=step_lists, declare_required=st.booleans())
def test_property_15_success_iff_continuous_dwell_and_deployment_gate(plan, declare_required):
    required = dict(RELEASE_CATH) if declare_required else None
    trace = _replay(plan, required_deployment=required)
    runner = trace.runner

    _assert_matches_model(trace)

    if runner.cannulation_succeeded:
        # 必要条件：存在一段连续驻留 ≥ 门槛，且门槛已满足
        assert trace.longest_dwell_ms >= DWELL_MS
        assert runner.required_deployment_satisfied is True
        assert runner.state == sr.FINISHED
        return

    both_since = None  # 首次观测到「驻留达标 ∧ 门槛满足」的那一步
    for index, (_step, _before, after) in enumerate(trace.snaps):
        if after.dwell_achieved and after.gate_satisfied:
            both_since = index
            break

    if both_since is None:
        # 未成功且二者从未齐备 ⇒ 驻留不足，或门槛始终未满足
        assert trace.longest_dwell_ms < DWELL_MS or not runner.required_deployment_satisfied
    else:
        # 二者齐备之后只要再出现一次运行态 tick 就必定判成功，故此处一次也不能有
        for step, before, _after in trace.snaps[both_since + 1:]:
            assert not (step.kind == "tick" and before.state == sr.RUNNING)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(plan=step_lists)
def test_property_15_dwell_achieved_iff_some_run_reaches_threshold(plan):
    """驻留锁存 ⟺ 采样序列里存在一段连续 target 驻留 ≥ 门槛。"""
    trace = _replay(plan)
    assert trace.runner.cannulation_dwell_achieved is (trace.longest_dwell_ms >= DWELL_MS)


# --- 条款 2：驻留连续性——离开即清零，碎片不累加 -----------------------------

fragment_dts = st.lists(
    st.integers(min_value=1, max_value=(DWELL_MS - 5) // 5).map(lambda n: n * 5),
    min_size=1,
    max_size=8,
)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(inner=fragment_dts, gaps=fragment_dts)
def test_property_15_fragmented_dwell_never_accumulates_into_success(inner, gaps):
    """每段驻留都 < 门槛时，即使总时长远超门槛也绝不成功（Req 12.5）。"""
    plan = []  # type: List[Step]
    for index, dt in enumerate(inner):
        plan.append(_tick(gaps[index % len(gaps)], AT_OUTSIDE))  # 离开 target → 清零
        plan.append(_tick(5, AT_TARGET))                          # 重新进入，重新起表
        plan.append(_tick(dt, AT_TARGET))                         # 本段驻留 dt < 门槛
    trace = _replay(plan)
    runner = trace.runner

    assert trace.longest_dwell_ms < DWELL_MS
    assert runner.cannulation_dwell_achieved is False
    assert runner.cannulation_succeeded is False
    assert runner.state == sr.RUNNING
    assert runner.cannulation_dwell_elapsed_s == pytest.approx(
        inner[-1] / 1000.0, abs=ABS_TOL
    )
    _assert_matches_model(trace)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(plan=step_lists)
def test_property_15_leaving_target_resets_the_dwell_clock(plan):
    """任意序列中，一旦某 tick 的观测不在 target 内，驻留计时即归零。"""
    trace = _replay(plan)
    for step, _before, after in trace.snaps:
        if step.kind != "tick" or after.state != sr.RUNNING:
            continue
        if trace.scene.label_of[step.where] != TARGET_LABEL:
            assert after.dwell_elapsed_s == pytest.approx(0.0, abs=ABS_TOL)


# --- 条款 3：成功后停表，后续 tick 不改变任何指标 ---------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(plan=step_lists, tail=step_lists)
def test_property_15_clock_stops_after_success(plan, tail):
    trace = _replay(list(plan) + _dwell_tail())
    runner = trace.runner

    assert runner.cannulation_succeeded is True
    assert runner.state == sr.FINISHED
    _assert_matches_model(trace)

    frozen = _snap(runner)
    snapshot = runner.metrics_snapshot()
    cursor = runner.t_sim
    for step in tail:
        t_s = (trace.model.cursor_ms + step.dt_ms) / 1000.0
        assert runner.on_tick(t_s, tip=_tip(step.where, step.jitter_mm)) is None
        assert runner.on_deployment(_event(_MATCHING, t_s), t=t_s).is_err
        assert runner.pause(t_s).is_err
        assert _snap(runner) == frozen
        assert runner.t_sim == cursor
        assert runner.metrics_snapshot() == snapshot

    assert len(trace.summaries) == 1
    assert trace.summaries[0].termination_reason == sr.REASON_SUCCESS
    assert trace.summaries[0].success is True
    assert trace.summaries[0].metrics.procedure_time_s == pytest.approx(
        frozen.procedure_time_s, abs=ABS_TOL
    )


# --- 条款 4：cannulation_attempts 的口径（Req 12.6） -------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(plan=step_lists, declare_required=st.booleans())
def test_property_15_attempts_count_exits_from_the_target_parent(plan, declare_required):
    required = dict(RELEASE_CATH) if declare_required else None
    trace = _replay(plan, required_deployment=required)
    runner = trace.runner

    # 等于「成功前从父段内部转移到父段之外」的转移次数
    assert runner.cannulation_attempts == trace.model.attempts
    assert runner.cannulation_attempts >= 0

    # 单调不减，且成功之后不再增长
    previous = 0
    for _step, before, after in trace.snaps:
        assert after.attempts >= before.attempts
        assert after.attempts >= previous
        if before.succeeded:
            assert after.attempts == before.attempts
        previous = after.attempts


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(plan=step_lists, scene_kind=st.sampled_from((SCENE_NO_CENTERLINE, SCENE_TARGET_UNLABELED)))
def test_property_15_attempts_are_zero_without_a_labelled_parent(plan, scene_kind):
    """父段未标注（无中心线 / target 未标注）时尝试次数恒为 0（Req 2.3、12.6）。"""
    trace = _replay(plan, scene_kind=scene_kind)
    assert trace.runner.target_parent_segment is None
    assert trace.runner.cannulation_attempts == 0
    assert all(after.attempts == 0 for _s, _b, after in trace.snaps)


# --- 条款 5：required_deployment 是成功的必要条件（Req 20.9） ----------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(plan=step_lists)
def test_property_15_required_deployment_is_necessary_for_success(plan):
    """声明了门槛但从未收到匹配事件时，驻留再久也不成功。"""
    sanitized = [
        replace(step, kind="deploy_other") if step.kind == "deploy_match" else step
        for step in plan
    ]
    trace = _replay(
        sanitized + _dwell_tail(), required_deployment=dict(RELEASE_CATH)
    )
    runner = trace.runner

    assert runner.required_deployment == RELEASE_CATH
    assert runner.required_deployment_satisfied is False
    assert runner.cannulation_dwell_achieved is True  # 驻留条件已达标
    assert trace.longest_dwell_ms >= DWELL_MS
    assert runner.cannulation_succeeded is False
    assert runner.state == sr.RUNNING
    assert trace.summaries == []
    _assert_matches_model(trace)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(lead=dt_ms, dwell_extra=st.integers(min_value=0, max_value=40).map(lambda n: n * 5))
def test_property_15_both_orders_of_dwell_and_deployment_succeed(lead, dwell_extra):
    """「先驻留够、后释放到位」与「先释放到位、后驻留够」都判成功（Req 20.9）。"""
    required = dict(RELEASE_CATH)
    dwell = DWELL_MS + dwell_extra

    dwell_first = _replay(
        [
            _tick(lead, AT_TARGET),
            _tick(dwell, AT_TARGET),
            Step(kind="deploy_match", dt_ms=5, where=AT_TARGET, jitter_mm=0.0),
        ],
        required_deployment=required,
    )
    assert dwell_first.runner.cannulation_dwell_achieved is True
    assert dwell_first.runner.cannulation_succeeded is True
    assert dwell_first.runner.state == sr.FINISHED
    assert dwell_first.summaries[0].termination_reason == sr.REASON_SUCCESS
    _assert_matches_model(dwell_first)

    deploy_first = _replay(
        [
            Step(kind="deploy_match", dt_ms=lead, where=AT_TARGET, jitter_mm=0.0),
            _tick(5, AT_TARGET),
            _tick(dwell, AT_TARGET),
        ],
        required_deployment=required,
    )
    assert deploy_first.runner.required_deployment_satisfied is True
    assert deploy_first.runner.cannulation_succeeded is True
    assert deploy_first.runner.state == sr.FINISHED
    assert deploy_first.summaries[0].termination_reason == sr.REASON_SUCCESS
    _assert_matches_model(deploy_first)


# --- 条款 6：终止原因恒落在取值域内 -----------------------------------------

TERMINAL_KIND_POOL = KIND_POOL + ("end", "tick", "tick")

terminal_steps = st.builds(
    Step,
    kind=st.sampled_from(TERMINAL_KIND_POOL),
    dt_ms=dt_ms,
    where=st.sampled_from(WHERE_POOL),
    jitter_mm=jitters,
)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    plan=st.lists(terminal_steps, min_size=1, max_size=28),
    declare_required=st.booleans(),
)
def test_property_15_termination_reason_stays_in_domain(plan, declare_required):
    required = dict(RELEASE_CATH) if declare_required else None
    trace = _replay(plan, required_deployment=required, limit_ms=TIMEOUT_LIMIT_MS)
    runner = trace.runner

    _assert_matches_model(trace)
    assert len(trace.summaries) <= 1
    if runner.state == sr.FINISHED:
        assert len(trace.summaries) == 1
        summary = trace.summaries[0]
        assert summary.termination_reason in schema.TERMINATION_REASONS
        assert summary.termination_reason == trace.model.reason
        assert summary.success is (summary.termination_reason == sr.REASON_SUCCESS)
        assert runner.cannulation_succeeded is (
            summary.termination_reason == sr.REASON_SUCCESS
        )
        assert summary.metrics.procedure_time_s == pytest.approx(
            runner.procedure_time_s, abs=ABS_TOL
        )
    else:
        assert trace.summaries == []
        assert runner.cannulation_succeeded is False


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(plan=step_lists)
def test_property_15_diverged_abort_reason_is_in_domain(plan):
    """Diverged 分支：发散期间不采样，放弃后终止原因为 `diverged_abort`。"""
    trace = _replay(plan)
    runner = trace.runner
    if runner.state == sr.PAUSED:
        assert runner.resume(runner.t_sim).is_ok
    if runner.state != sr.RUNNING:
        return  # 已经收尾（成功或超时），本用例无 Diverged 可走

    before = _snap(runner)
    assert runner.mark_diverged(runner.t_sim).is_ok
    runner.on_tick(runner.t_sim + 5.0, tip=_tip(AT_TARGET, 0.0))
    assert runner.state == sr.DIVERGED
    after = _snap(runner)
    assert after.attempts == before.attempts
    assert after.dwell_achieved is before.dwell_achieved
    assert after.procedure_time_s == pytest.approx(before.procedure_time_s, abs=ABS_TOL)

    summary = runner.abort(runner.t_sim).unwrap()
    assert summary.termination_reason == sr.REASON_DIVERGED_ABORT
    assert summary.termination_reason in schema.TERMINATION_REASONS
    assert summary.success is False
    assert runner.cannulation_succeeded is False


# --- 条款 7：降级——段归属不可用时永不成功且不抛异常（Req 2.3） --------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    plan=st.lists(steps, min_size=1, max_size=28),
    scene_kind=st.sampled_from(DEGRADED_SCENES),
    declare_required=st.booleans(),
)
def test_property_15_degrades_without_segment_data(plan, scene_kind, declare_required):
    required = dict(RELEASE_CATH) if declare_required else None
    trace = _replay(
        list(plan) + _dwell_tail(),
        scene_kind=scene_kind,
        required_deployment=required,
        limit_ms=TIMEOUT_LIMIT_MS,
    )
    runner = trace.runner

    assert runner.cannulation_succeeded is False
    assert runner.cannulation_dwell_achieved is False
    assert runner.cannulation_dwell_elapsed_s == pytest.approx(0.0, abs=ABS_TOL)
    assert runner.cannulation_attempts == 0
    assert runner.metrics_snapshot().cannulation_attempts == 0
    assert runner.state in (sr.RUNNING, sr.PAUSED, sr.FINISHED)
    if runner.state == sr.FINISHED:
        assert trace.summaries[0].termination_reason == sr.REASON_TIMEOUT
        assert trace.summaries[0].success is False
    _assert_matches_model(trace)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    where=st.sampled_from((AT_PARENT, AT_TARGET, AT_OUTSIDE)),
    jitter_mm=jitters,
    scene_kind=st.sampled_from((SCENE_NO_CENTERLINE, SCENE_UNAVAILABLE)),
)
def test_property_15_locator_returns_none_when_unavailable(where, jitter_mm, scene_kind):
    """Centerline 缺失或 `available=False` 时段归属恒为空（Req 2.3）。"""
    scene = _scene(scene_kind)
    runner = _runner(scene.centerline)
    assert runner.start(_task(), t=0.0).is_ok
    locator = runner.segment_locator
    assert locator is not None
    assert locator.available is False
    assert locator.locate(_tip(where, jitter_mm)) is None
