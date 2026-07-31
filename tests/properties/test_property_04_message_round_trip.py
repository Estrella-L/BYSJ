# Feature: cerebro-vr-simulator, Property 4: 对于任意消息序列（InstrumentStateFrame、WallContactEvent、
# DeploymentEvent、诊断与命令消息的任意混合），MessagePack 编码后解码与原值逐字段等价，枚举字段越界的消息
# 在校验期被拒绝；PUB 侧发出的消息在各 SUB 订阅者处收到的集合恰为按 topic 前缀过滤的期望集合，PUSH 侧命令
# 在 PULL 侧按发送顺序全量收到；客户端收到的每个 Deployment_Event 仅被派发给 `instrument_id` 匹配的
# 可视化组件。
"""Property 4：消息往返与通道路由（design.md「Correctness Properties」）。

**Validates: Requirements 4.4, 6.1, 6.2, 6.3, 20.6, 20.7**

属性的五个子句各由一个 `test_property_04_*` 实现，共享同一组生成器：

1. `round_trip_field_wise_equality` —— 任意消息混合的编码→解码逐字段等价。
2. `out_of_range_enum_rejected` —— 枚举越界在校验期被拒绝（`message_schema_invalid`）。
3. `pub_sub_topic_prefix_routing` —— 各 SUB 订阅者收到的恰为按 topic 前缀过滤的集合。
4. `push_commands_arrive_in_send_order` —— PUSH 命令在 PULL 侧全量、保序到达。
5. `deployment_dispatched_to_matching_instrument` —— Deployment_Event 只派发给匹配的组件。

传输走 `tests/fakes/in_memory_bus.py` 的进程内替身：编解码、每通道 `seq`、topic 前缀过滤、
PULL 非阻塞排空都是 `sim/bus/` 的真实实现，只有「字节怎么送到对端」被替换，因此这里断言的
性质对真实 ZeroMQ 传输同样成立（端口绑定与跨进程收发由 `tests/integration/` 覆盖）。
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence, Tuple

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sim.bus import envelope, schema
from sim.bus.schema import (
    ContrastCommand,
    DeploymentEvent,
    DiagnosticAlert,
    FluoroscopyCommand,
    InsertionEvent,
    InstrumentState,
    InstrumentStateFrame,
    MessageType,
    MetricsSnapshot,
    RecoveryCommand,
    SessionCommand,
    SessionStateSnapshot,
    SessionSummary,
    SimulationDiagnostics,
    WallContactBatch,
    WallContactEvent,
)
from tests.fakes.in_memory_bus import InMemoryBus, SteppingClock
from tests.pbt_settings import MAX_EXAMPLES

pytestmark = pytest.mark.property


# --- 基础生成器 -------------------------------------------------------------

#: 排除代理对（msgpack 无法 utf-8 编码）与控制字符，其余含 CJK 的码位都允许。
TEXT_ALPHABET = st.characters(blacklist_categories=("Cs", "Cc"), max_codepoint=0x9FFF)

#: 非空标识符（`_check_id` 要求 strip() 后非空），并掺入超长字符串等边界样本。
IDS = st.one_of(
    st.text(TEXT_ALPHABET, min_size=1, max_size=10).filter(lambda s: s.strip() != ""),
    st.sampled_from(("gw-1", "cath-1", "器械-01", "x" * 200)),
)

#: 坐标分量：直接按 float32 生成，与载荷层的量化口径一致。
F32 = st.floats(min_value=-1.0e4, max_value=1.0e4, width=32)
NON_NEGATIVE = st.floats(min_value=0.0, max_value=1.0e6, allow_nan=False, allow_infinity=False)
COUNTS = st.integers(min_value=0, max_value=10_000)
TIMESTAMPS = st.one_of(NON_NEGATIVE, st.sampled_from((0.0, 1.0 / 60.0, 16.67e-3)))

_PARAM_SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2 ** 53), max_value=2 ** 53),
    st.floats(min_value=-1.0e9, max_value=1.0e9, allow_nan=False, allow_infinity=False),
    st.text(TEXT_ALPHABET, max_size=8),
    st.binary(max_size=8),
)
#: `parameters` / `context` 这类开放字典：只放可 MessagePack 往返的类型。
PARAM_MAPS = st.dictionaries(
    st.text(TEXT_ALPHABET, min_size=1, max_size=6),
    st.one_of(_PARAM_SCALARS, st.lists(_PARAM_SCALARS, max_size=3)),
    max_size=3,
)


@st.composite
def normals(draw: Any) -> Tuple[float, float, float]:
    """模长为正的法向（消息层只要求分量有限、模长非零，单位性由 Property 9 断言）。"""
    comps = list(draw(st.lists(F32, min_size=3, max_size=3)))
    idx = draw(st.integers(min_value=0, max_value=2))
    sign = draw(st.sampled_from((-1.0, 1.0)))
    # 下界取 2^-6，float32 可精确表示（Hypothesis 要求 width=32 的边界可精确表示）。
    comps[idx] = sign * draw(st.floats(min_value=0.015625, max_value=1.0, width=32))
    return (comps[0], comps[1], comps[2])


@st.composite
def instrument_states(draw: Any, instrument_id: str = None) -> InstrumentState:
    node_count = draw(st.integers(min_value=1, max_value=5))
    coords = draw(st.lists(F32, min_size=3 * node_count, max_size=3 * node_count))
    return InstrumentState(
        instrument_id=draw(IDS) if instrument_id is None else instrument_id,
        instrument_type=draw(st.sampled_from(schema.INSTRUMENT_TYPES)),
        nodes_mm=tuple(coords),
        tip_index=draw(st.integers(min_value=0, max_value=node_count - 1)),
        insertion_mm=draw(NON_NEGATIVE),
    )


@st.composite
def instrument_frames(draw: Any) -> InstrumentStateFrame:
    ids = draw(st.lists(IDS, min_size=1, max_size=3, unique=True))
    states = [draw(instrument_states(instrument_id=iid)) for iid in ids]
    return InstrumentStateFrame(t_sim=draw(TIMESTAMPS), instruments=tuple(states))


@st.composite
def wall_contact_events(draw: Any) -> WallContactEvent:
    return WallContactEvent(
        t_sim=draw(TIMESTAMPS),
        instrument_id=draw(IDS),
        node_index=draw(st.integers(min_value=0, max_value=64)),
        position_mm=draw(st.lists(F32, min_size=3, max_size=3).map(tuple)),
        normal=draw(normals()),
        force_n=draw(NON_NEGATIVE),
    )


def wall_contact_batches() -> st.SearchStrategy:
    """接触事件集合可为空集（一个 tick 内无接触）。"""
    return st.lists(wall_contact_events(), max_size=4).map(
        lambda events: WallContactBatch(contacts=tuple(events))
    )


@st.composite
def deployment_events(draw: Any, instrument_id: str = None) -> DeploymentEvent:
    return DeploymentEvent(
        instrument_id=draw(IDS) if instrument_id is None else instrument_id,
        deployment_kind=draw(st.sampled_from(schema.DEPLOYMENT_KINDS)),
        trigger_time=draw(TIMESTAMPS),
        parameters=draw(PARAM_MAPS),
    )


@st.composite
def metrics_snapshots(draw: Any) -> MetricsSnapshot:
    return MetricsSnapshot(
        procedure_time_s=draw(NON_NEGATIVE),
        fluoroscopy_time_s=draw(NON_NEGATIVE),
        contrast_volume_ml=draw(NON_NEGATIVE),
        wall_contact_events=draw(COUNTS),
        cumulative_force_ns=draw(NON_NEGATIVE),
        path_length_ratio=draw(st.one_of(st.none(), NON_NEGATIVE)),
        cannulation_attempts=draw(COUNTS),
    )


@st.composite
def simulation_diagnostics(draw: Any) -> SimulationDiagnostics:
    return SimulationDiagnostics(
        t_sim=draw(TIMESTAMPS),
        physics_hz=draw(NON_NEGATIVE),
        tick_ms_median=draw(NON_NEGATIVE),
        tick_ms_max=draw(NON_NEGATIVE),
        active_contacts=draw(COUNTS),
        skipped_ticks=draw(COUNTS),
        degrade_level=draw(st.integers(min_value=0, max_value=schema.MAX_DEGRADE_LEVEL)),
    )


@st.composite
def diagnostic_alerts(draw: Any) -> DiagnosticAlert:
    return DiagnosticAlert(
        code=draw(st.sampled_from(schema.ALERT_CODES)),
        severity=draw(st.sampled_from(schema.SEVERITIES)),
        message=draw(
            st.one_of(
                st.text(TEXT_ALPHABET, min_size=1, max_size=20).filter(lambda s: s.strip() != ""),
                st.sampled_from(("仿真已降级", "求解器过载")),
            )
        ),
        context=draw(PARAM_MAPS),
    )


@st.composite
def session_state_snapshots(draw: Any) -> SessionStateSnapshot:
    return SessionStateSnapshot(
        session_id=draw(IDS),
        task_id=draw(IDS),
        state=draw(st.sampled_from(schema.SESSION_STATES)),
        elapsed_s=draw(NON_NEGATIVE),
        metrics=draw(metrics_snapshots()),
    )


@st.composite
def session_summaries(draw: Any) -> SessionSummary:
    return SessionSummary(
        session_id=draw(IDS),
        task_id=draw(IDS),
        started_at=draw(IDS),
        ended_at=draw(IDS),
        termination_reason=draw(st.sampled_from(schema.TERMINATION_REASONS)),
        runtime_mode=draw(st.sampled_from(schema.RUNTIME_MODES)),
        input_source=draw(st.sampled_from(schema.INPUT_SOURCES)),
        success=draw(st.booleans()),
        trainee_alias=draw(st.one_of(st.none(), st.text(TEXT_ALPHABET, max_size=10))),
        schema_version=schema.SCHEMA_VERSION,
        metrics=draw(metrics_snapshots()),
        metrics_extensions_json=draw(st.one_of(st.none(), st.just('{"k":1}'))),
    )


@st.composite
def insertion_events(draw: Any) -> InsertionEvent:
    return InsertionEvent(
        device_id=draw(IDS),
        source_id=draw(st.sampled_from(schema.SOURCE_IDS)),
        dz=draw(st.floats(min_value=-50.0, max_value=50.0, allow_nan=False, allow_infinity=False)),
        dtheta=draw(
            st.one_of(
                st.floats(min_value=-360.0, max_value=360.0, allow_nan=False, allow_infinity=False),
                st.sampled_from((-180.0, 180.0, 0.0)),
            )
        ),
        timestamp=draw(TIMESTAMPS),
    )


@st.composite
def session_commands(draw: Any) -> SessionCommand:
    action = draw(st.sampled_from(schema.SESSION_ACTIONS))
    task_id = draw(IDS) if action == "start" else draw(st.one_of(st.none(), IDS))
    return SessionCommand(
        action=action,
        task_id=task_id,
        trainee_alias=draw(st.one_of(st.none(), st.text(TEXT_ALPHABET, max_size=10))),
    )


#: `PAYLOAD_BY_TYPE` 的每个 type 都有对应生成器（`deployment` 与 `state.deployment` 共用结构）。
PAYLOAD_STRATEGIES = {
    MessageType.STATE_INSTRUMENTS: instrument_frames(),
    MessageType.STATE_CONTACTS: wall_contact_batches(),
    MessageType.STATE_DEPLOYMENT: deployment_events(),
    MessageType.DIAG_SIMULATION: simulation_diagnostics(),
    MessageType.DIAG_ALERT: diagnostic_alerts(),
    MessageType.SESSION_STATE: session_state_snapshots(),
    MessageType.SESSION_SUMMARY: session_summaries(),
    MessageType.INSERTION: insertion_events(),
    MessageType.DEPLOYMENT: deployment_events(),
    MessageType.FLUOROSCOPY: st.builds(
        FluoroscopyCommand, state=st.sampled_from(schema.FLUOROSCOPY_STATES)
    ),
    MessageType.CONTRAST: st.builds(ContrastCommand, volume_ml=NON_NEGATIVE),
    MessageType.SESSION: session_commands(),
    MessageType.RECOVERY: st.builds(
        RecoveryCommand, action=st.sampled_from(schema.RECOVERY_ACTIONS)
    ),
}

assert set(PAYLOAD_STRATEGIES) == set(schema.PAYLOAD_BY_TYPE), "生成器必须覆盖 PAYLOAD_BY_TYPE 的全部 type"


@st.composite
def typed_messages(draw: Any, types: Sequence[str] = tuple(schema.PAYLOAD_BY_TYPE)) -> Tuple[str, Any]:
    """`(type, payload)` 二元组，type 从给定通道集合中抽样。"""
    msg_type = draw(st.sampled_from(list(types)))
    return (msg_type, draw(PAYLOAD_STRATEGIES[msg_type]))


# --- 子句 1：编码→解码逐字段等价 ---------------------------------------------


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    messages=st.lists(typed_messages(), min_size=1, max_size=8),
    seq0=st.integers(min_value=0, max_value=10 ** 6),
    t_wall0=st.integers(min_value=0, max_value=10 ** 12),
)
def test_property_04_round_trip_field_wise_equality(messages, seq0, t_wall0):
    """任意消息混合：MessagePack 编码后解码与原值逐字段等价（Req 6.3、4.4、20.6）。"""
    for i, (msg_type, payload) in enumerate(messages):
        encoded = envelope.encode(msg_type, seq0 + i, payload, t_wall_ns=t_wall0 + i)
        assert encoded.is_ok, "合法载荷不应被拒绝：{0}".format(
            None if encoded.is_ok else encoded.error
        )

        decoded = envelope.decode(encoded.value)
        assert decoded.is_ok, "解码失败：{0}".format(None if decoded.is_ok else decoded.error)
        env = decoded.value

        assert env.v == schema.SCHEMA_VERSION
        assert env.type == msg_type
        assert env.seq == seq0 + i
        assert env.t_wall_ns == t_wall0 + i
        assert type(env.payload) is type(payload)

        for f in dataclasses.fields(payload):
            assert getattr(env.payload, f.name) == getattr(payload, f.name), (
                "字段 {0}.{1} 往返不等价".format(type(payload).__name__, f.name)
            )
        assert env.payload == payload
        assert env.payload.to_payload() == payload.to_payload()


# --- 子句 2：枚举越界在校验期被拒绝 -------------------------------------------

#: 每个 type 下枚举字段的（路径, 取值域）；`state.contacts` / `diag.simulation` 无枚举字段。
ENUM_PATHS = {
    MessageType.STATE_INSTRUMENTS: ((("instruments", 0, "instrument_type"), schema.INSTRUMENT_TYPES),),
    MessageType.STATE_DEPLOYMENT: ((("deployment_kind",), schema.DEPLOYMENT_KINDS),),
    MessageType.DEPLOYMENT: ((("deployment_kind",), schema.DEPLOYMENT_KINDS),),
    MessageType.DIAG_ALERT: (
        (("code",), schema.ALERT_CODES),
        (("severity",), schema.SEVERITIES),
    ),
    MessageType.SESSION_STATE: ((("state",), schema.SESSION_STATES),),
    MessageType.SESSION_SUMMARY: (
        (("termination_reason",), schema.TERMINATION_REASONS),
        (("runtime_mode",), schema.RUNTIME_MODES),
        (("input_source",), schema.INPUT_SOURCES),
    ),
    MessageType.INSERTION: ((("source_id",), schema.SOURCE_IDS),),
    MessageType.FLUOROSCOPY: ((("state",), schema.FLUOROSCOPY_STATES),),
    MessageType.SESSION: ((("action",), schema.SESSION_ACTIONS),),
    MessageType.RECOVERY: ((("action",), schema.RECOVERY_ACTIONS),),
}


def _set_in(payload: Any, path: Sequence[Any], value: Any) -> Any:
    """在解码用的字典结构里按路径覆盖一个字段（返回浅拷贝后的新结构）。"""
    key = path[0]
    if isinstance(key, int):
        items = list(payload)
        items[key] = value if len(path) == 1 else _set_in(items[key], path[1:], value)
        return items
    out = dict(payload)
    out[key] = value if len(path) == 1 else _set_in(out[key], path[1:], value)
    return out


@st.composite
def enum_violations(draw: Any) -> Tuple[str, Any, Tuple[Any, ...], Any]:
    msg_type = draw(st.sampled_from(list(ENUM_PATHS)))
    payload = draw(PAYLOAD_STRATEGIES[msg_type])
    path, allowed = draw(st.sampled_from(list(ENUM_PATHS[msg_type])))
    bad = draw(
        st.one_of(
            st.sampled_from(("", "   ", "unknown", "UNKNOWN", "启动", "release ")),
            st.text(TEXT_ALPHABET, max_size=8),
            st.sampled_from((0, 1, True, None, 1.5)),
        ).filter(lambda v, allowed=allowed: not (isinstance(v, str) and v in allowed))
    )
    return (msg_type, payload, tuple(path), bad)


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(case=enum_violations(), seq=st.integers(min_value=0, max_value=10 ** 6))
def test_property_04_out_of_range_enum_rejected(case, seq):
    """枚举字段越界的消息在校验期被拒绝，不会有半成品消息进入总线（Req 6.3、20.6）。"""
    msg_type, payload, path, bad = case

    # 合法基线：同一条消息在未被污染时是可编码的。
    assert envelope.encode(msg_type, seq, payload, t_wall_ns=0).is_ok

    leaf = path[-1]
    corrupted = _set_in(payload.to_payload(), path, bad)

    payload_res = schema.decode_payload(msg_type, corrupted)
    assert payload_res.is_err, "越界枚举 {0}={1!r} 应被拒绝".format(leaf, bad)
    assert payload_res.error.code == schema.ERR_SCHEMA_INVALID
    assert leaf in payload_res.error.field

    body = {
        "v": schema.SCHEMA_VERSION,
        "type": msg_type,
        "seq": seq,
        "t_wall_ns": 0,
        "payload": corrupted,
    }
    raw = envelope.encode_dict(body)
    assert raw.is_ok
    decoded = envelope.decode(raw.value)
    assert decoded.is_err
    assert decoded.error.code == schema.ERR_SCHEMA_INVALID
    assert leaf in decoded.error.field

    if len(path) == 1:
        # 顶层枚举字段：载荷对象自身的 validate() 与 encode() 都必须拒绝。
        broken = dataclasses.replace(payload, **{leaf: bad})
        assert broken.validate().is_err
        encoded = envelope.encode(msg_type, seq, broken, t_wall_ns=0)
        assert encoded.is_err
        assert encoded.error.code == schema.ERR_SCHEMA_INVALID
        assert leaf in encoded.error.field


# --- 子句 3：PUB → SUB 的 topic 前缀过滤 --------------------------------------

#: 订阅前缀池：通道级前缀、完整 topic、以及一个不匹配任何 topic 的前缀。
PREFIX_POOL = schema.TOPIC_PREFIXES + schema.PUB_TYPES + ("insertion", "state.d")


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    messages=st.lists(typed_messages(schema.PUB_TYPES), min_size=1, max_size=8),
    prefix_sets=st.lists(
        st.lists(st.sampled_from(PREFIX_POOL), min_size=1, max_size=3, unique=True),
        min_size=1,
        max_size=4,
    ),
    stray=typed_messages(schema.COMMAND_TYPES),
)
def test_property_04_pub_sub_topic_prefix_routing(messages, prefix_sets, stray):
    """各 SUB 订阅者收到的集合恰为按 topic 前缀过滤的期望集合（Req 6.1）。"""
    bus = InMemoryBus(clock=SteppingClock())
    subscribers = [bus.subscribe(*prefixes) for prefixes in prefix_sets]
    pub = bus.publisher()

    sent = []  # type: List[Tuple[str, Any]]
    for msg_type, payload in messages:
        res = pub.publish(msg_type, payload)
        assert res.is_ok, "PUB 通道消息不应被拒绝：{0}".format(
            None if res.is_ok else res.error
        )
        assert res.value.topic == msg_type
        sent.append((msg_type, payload))

    # 命令类型走错通道：被拒绝且不投递给任何订阅者，也不占用该通道的 seq。
    stray_type, stray_payload = stray
    stray_res = pub.publish(stray_type, stray_payload)
    assert stray_res.is_err
    assert stray_res.error.code == schema.ERR_TYPE_UNKNOWN

    for prefixes, sub in zip(prefix_sets, subscribers):
        expected = [(t, p) for t, p in sent if t.startswith(tuple(prefixes))]
        assert sub.topics() == [t for t, _ in expected]
        envelopes = sub.poll()
        assert [e.type for e in envelopes] == [t for t, _ in expected]
        assert [e.payload for e in envelopes] == [p for _, p in expected]
        # 每通道 seq 单调递增且连续（订阅端据此检测丢帧）。
        per_channel = {}  # type: Dict[str, List[int]]
        for env in envelopes:
            per_channel.setdefault(env.type, []).append(env.seq)
        for msg_type, seqs in per_channel.items():
            assert seqs == sorted(seqs)
            if len(seqs) == sum(1 for t, _ in sent if t == msg_type):
                assert seqs == list(range(len(seqs)))

    for msg_type in schema.PUB_TYPES:
        assert pub.next_seq(msg_type) == sum(1 for t, _ in sent if t == msg_type)


# --- 子句 4：PUSH → PULL 全量、保序 -----------------------------------------

BUCKET_BY_TYPE = {
    MessageType.INSERTION: "insertions",
    MessageType.DEPLOYMENT: "deployments",
    MessageType.FLUOROSCOPY: "fluoroscopy",
    MessageType.CONTRAST: "contrast",
    MessageType.SESSION: "session",
    MessageType.RECOVERY: "recovery",
}


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(
    messages=st.lists(typed_messages(schema.COMMAND_TYPES), min_size=1, max_size=10),
    client_picks=st.lists(st.integers(min_value=0, max_value=1), min_size=10, max_size=10),
    stray=typed_messages(schema.PUB_TYPES),
)
def test_property_04_push_commands_arrive_in_send_order(messages, client_picks, stray):
    """PUSH 侧命令在 PULL 侧按发送顺序全量收到（Req 6.2）。"""
    bus = InMemoryBus(clock=SteppingClock())
    clients = (bus.client(), bus.client())
    puller = bus.puller()

    sent = []  # type: List[Tuple[str, Any]]
    for i, (msg_type, payload) in enumerate(messages):
        client = clients[client_picks[i % len(client_picks)]]
        res = client.send(msg_type, payload)
        assert res.is_ok, "命令通道消息不应被拒绝：{0}".format(
            None if res.is_ok else res.error
        )
        sent.append((msg_type, payload))

    # 状态类型走错通道：PUSH 侧直接拒绝，不进入队列。
    stray_type, stray_payload = stray
    stray_res = clients[0].send(stray_type, stray_payload)
    assert stray_res.is_err
    assert stray_res.error.code == schema.ERR_TYPE_UNKNOWN
    assert bus.pending_commands == len(sent)

    batch = puller.drain()
    assert batch.rejected == ()
    assert batch.accepted_count == len(sent)
    for msg_type, bucket in BUCKET_BY_TYPE.items():
        expected = [p for t, p in sent if t == msg_type]
        assert list(getattr(batch, bucket)) == expected
    assert bus.pending_commands == 0


# --- 子句 5：Deployment_Event 只派发给匹配的可视化组件 -------------------------


@dataclass
class DeploymentVisual(object):
    """客户端可视化组件的纯逻辑模型（Unity 组件本体见任务 14.2）。"""

    instrument_id: str
    received: List[DeploymentEvent] = field(default_factory=list)


def dispatch_deployment(
    event: DeploymentEvent, components: Sequence[DeploymentVisual]
) -> Tuple[DeploymentVisual, ...]:
    """把一条 Deployment_Event 派发给 `instrument_id` 匹配的组件；无匹配则丢弃（Req 20.7）。"""
    delivered = []
    for component in components:
        if component.instrument_id == event.instrument_id:
            component.received.append(event)
            delivered.append(component)
    return tuple(delivered)


@st.composite
def dispatch_cases(draw: Any) -> Tuple[Tuple[str, ...], Tuple[DeploymentEvent, ...]]:
    component_ids = draw(st.lists(IDS, min_size=1, max_size=3, unique=True))
    unknown_ids = draw(
        st.lists(IDS.filter(lambda s: s not in component_ids), max_size=2, unique=True)
    )
    id_pool = component_ids + unknown_ids
    events = draw(
        st.lists(
            st.sampled_from(id_pool).flatmap(
                lambda iid: deployment_events(instrument_id=iid)
            ),
            min_size=1,
            max_size=6,
        )
    )
    return (tuple(component_ids), tuple(events))


@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(case=dispatch_cases())
def test_property_04_deployment_dispatched_to_matching_instrument(case):
    """经总线到达客户端的每个 Deployment_Event 仅派发给 `instrument_id` 匹配的组件（Req 20.7）。"""
    component_ids, events = case
    bus = InMemoryBus(clock=SteppingClock())
    client = bus.client()
    puller = bus.puller()

    for event in events:
        assert client.send_deployment(event).is_ok

    batch = puller.drain()
    assert list(batch.deployments) == list(events)

    components = [DeploymentVisual(instrument_id=iid) for iid in component_ids]
    deliveries = 0
    for event in batch.deployments:
        targets = dispatch_deployment(event, components)
        assert all(c.instrument_id == event.instrument_id for c in targets)
        assert len(targets) == sum(1 for iid in component_ids if iid == event.instrument_id)
        deliveries += len(targets)

    for component in components:
        expected = [e for e in events if e.instrument_id == component.instrument_id]
        assert component.received == expected
    assert deliveries == sum(len(c.received) for c in components)
    # 无匹配组件的事件被丢弃，不会串台到别的组件。
    unmatched = [e for e in events if e.instrument_id not in component_ids]
    assert all(e not in c.received for e in unmatched for c in components)
