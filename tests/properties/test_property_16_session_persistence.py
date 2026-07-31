"""Property 16: Session 持久化往返、导出过滤与隐私约束（任务 10.9）。

design.md「Correctness Properties」原文：

    *对于任意* Session 记录（含任意 `runtime_mode`、`input_source`、可选匿名标识为空或缺省、
    任意 `metrics_extensions` 结构），写入 SQLite 后读回逐字段等价；注入写库失败时备份
    JSON 反序列化后与原记录等价且日志包含错误码；*对于任意*记录集合与任意时间窗，CSV
    导出的行集合恰为起始时间落在该窗内的记录且列集合与表结构一致；落库列名与备份 JSON
    键名恒不包含姓名、身份证号、医院编号等可直接识别自然人的字段。

**Validates: Requirements 13.2, 13.3, 13.4, 13.5, 13.6, 19.3, 20.12**

被测对象（任务 10.8 落地的三个模块）：

* `sim/assessment/store_sqlite.py`：`SqliteStore` / `SESSION_COLUMNS` / `CREATE_TABLE_SQL` /
  `summary_to_row` / 错误码 `sqlite_write_failed` / `storage_config_invalid`。
* `sim/assessment/store_json_fallback.py`：`JsonFallbackStore` / `session-<id>.json`
  备份结构（`reason` + `session = summary.to_payload()`）。
* `sim/assessment/export_csv.py`：`export_sessions_csv` / `CSV_COLUMNS`。

**生成器**：一次 `@given` 一批 `SessionSummary`（`min_size=0, max_size=8`），批内
`session_id` 互不相同（从整数生成 `sess-<n:05d>`）。覆盖：

* 终止原因取全 `TERMINATION_REASONS`（success / timeout / user_end / diverged_abort）；
* `runtime_mode` 覆盖 `desktop` / `vr`；`input_source` 覆盖全 `INPUT_SOURCES`；
* `trainee_alias` 覆盖 `None` 与非空字符串；
* `path_length_ratio` 覆盖 `None` 与有限正数；
* `metrics_extensions_json` 覆盖 `None` 与 `json.dumps` 得到的合法字符串；
* `started_at` / `ended_at` 由 `datetime` 生成再 `.isoformat()`，且 `ended_at >= started_at`。

文本类字段（`task_id` / `trainee_alias` / `metrics_extensions_json` 的键）的字母表刻意
不包含 {m, n, o, p, r, s, t}，以保证生成器永远不会构造出禁用词 `patient` /
`hospital` / `phi` / `mrn` 的子串——因此隐私检查一旦命中，就是 store 自己塞了字段。

**隔离**：`tmp_path_factory` 是 session 作用域夹具（Hypothesis 允许在 `@given` 里注入），
每个样例在其下用 `tempfile.mkdtemp` 建一个独立子目录（DB、备份、CSV 三样都落里面），
样例间彼此不共享文件。

**时间比较口径**：始终在 ISO 字符串上做比较，与 `export_csv._as_iso` / `_select_rows`
的 SQL 参数化 `?` 绑定口径一致；不把 SQLite 读回的 `started_at` 反解成 `datetime`
再比。ISO-8601 的字符串序等价于时间序（同格式、同时区）。

**备份 JSON 语义**：`content["session"]` 就是 `summary.to_payload()` 返回的字典，所以
断言两端都用字典等值，不做 `json.dumps` 再 `json.loads`。

**metrics_extensions_json 透传**：DB → CSV → 备份 JSON 三处均按**字面字符串**逐字符
相等断言，不做 `json.loads` 结构比对（那会掩盖 store 二次序列化产生的一层多余转义）。
"""

from __future__ import annotations

import csv
import json
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, List, Tuple

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sim.assessment.export_csv import CSV_COLUMNS, export_sessions_csv
from sim.assessment.store_json_fallback import (
    JsonFallbackStore,
    REASON_SQLITE_WRITE_FAILED,
)
from sim.assessment.store_sqlite import (
    CREATE_TABLE_SQL,
    ERR_SQLITE_WRITE_FAILED,
    ERR_STORAGE_CONFIG_INVALID,
    SESSION_COLUMNS,
    SqliteStore,
    summary_to_row,
)
from sim.bus.schema import (
    INPUT_SOURCES,
    RUNTIME_MODES,
    SCHEMA_VERSION,
    TERMINATION_REASONS,
    MetricsSnapshot,
    SessionSummary,
)
from tests.pbt_settings import MAX_EXAMPLES

pytestmark = pytest.mark.property


# --- 常量 -------------------------------------------------------------------

#: Req 13.6、19.3：禁用词。列名、CSV 表头、备份 JSON 键名与所有字符串值均不允许出现。
#: 小写子串检查（`text.lower()` 后 `in` 判定），故大小写变体一并覆盖。
FORBIDDEN_TOKENS: Tuple[str, ...] = ("patient", "hospital", "phi", "mrn")

#: 生成 `task_id` 时用的固定池；四个词都不含禁用词子串。
_TASK_IDS: Tuple[str, ...] = ("aa", "bb", "cc", "dd")

#: 生成 `trainee_alias` 与 `metrics_extensions` 键时使用的字母表；刻意剔除
#: {m, n, o, p, r, s, t} 与 {l}，使 {patient, hospital, phi, mrn} 一个都拼不出来。
_SAFE_ALPHABET = "abcdefghijk"

_DATETIME_STRATEGY = st.datetimes(
    min_value=datetime(2024, 1, 1, 0, 0, 0),
    max_value=datetime(2026, 12, 31, 23, 59, 59),
)


# --- 生成器 -----------------------------------------------------------------

@st.composite
def _session_summary_strategy(draw, session_id: str) -> SessionSummary:
    """构造一条 `SessionSummary`；`ended_at >= started_at`，各字段全面覆盖枚举面。"""
    a = draw(_DATETIME_STRATEGY)
    b = draw(_DATETIME_STRATEGY)
    if b < a:
        a, b = b, a
    metrics = MetricsSnapshot(
        procedure_time_s=draw(
            st.floats(min_value=0.0, max_value=3600.0, allow_nan=False, allow_infinity=False)
        ),
        fluoroscopy_time_s=draw(
            st.floats(min_value=0.0, max_value=3600.0, allow_nan=False, allow_infinity=False)
        ),
        contrast_volume_ml=draw(
            st.floats(min_value=0.0, max_value=200.0, allow_nan=False, allow_infinity=False)
        ),
        wall_contact_events=draw(st.integers(min_value=0, max_value=1000)),
        cumulative_force_ns=draw(
            st.floats(min_value=0.0, max_value=1.0e6, allow_nan=False, allow_infinity=False)
        ),
        path_length_ratio=draw(
            st.one_of(
                st.none(),
                st.floats(
                    min_value=0.1, max_value=100.0, allow_nan=False, allow_infinity=False
                ),
            )
        ),
        cannulation_attempts=draw(st.integers(min_value=0, max_value=100)),
    )
    ext_dict = draw(
        st.one_of(
            st.none(),
            st.dictionaries(
                st.text(alphabet=_SAFE_ALPHABET, min_size=1, max_size=8),
                st.floats(
                    min_value=-1000.0,
                    max_value=1000.0,
                    allow_nan=False,
                    allow_infinity=False,
                ),
                min_size=0,
                max_size=3,
            ),
        )
    )
    ext_json = None if ext_dict is None else json.dumps(ext_dict)
    return SessionSummary(
        session_id=session_id,
        task_id=draw(st.sampled_from(_TASK_IDS)),
        trainee_alias=draw(
            st.one_of(
                st.none(),
                st.text(alphabet=_SAFE_ALPHABET, min_size=1, max_size=8),
            )
        ),
        started_at=a.isoformat(),
        ended_at=b.isoformat(),
        termination_reason=draw(st.sampled_from(TERMINATION_REASONS)),
        runtime_mode=draw(st.sampled_from(RUNTIME_MODES)),
        input_source=draw(st.sampled_from(INPUT_SOURCES)),
        success=draw(st.booleans()),
        schema_version=SCHEMA_VERSION,
        metrics=metrics,
        metrics_extensions_json=ext_json,
    )


@st.composite
def _summary_batches(draw) -> List[SessionSummary]:
    """一批 0..8 条的 `SessionSummary`，`session_id` 互不相同。"""
    numeric_ids = draw(
        st.lists(
            st.integers(min_value=0, max_value=99_999),
            min_size=0,
            max_size=8,
            unique=True,
        )
    )
    return [
        draw(_session_summary_strategy("sess-{0:05d}".format(n)))
        for n in numeric_ids
    ]


# --- 夹具与辅助 -------------------------------------------------------------

@pytest.fixture(scope="session")
def prop16_root(tmp_path_factory) -> Path:
    """session 作用域根目录：Hypothesis 允许在 `@given` 里注入 session 夹具，
    每个样例自己 `mktemp` 一个独立子目录，样例间不复用。"""
    return Path(tmp_path_factory.mktemp("prop16"))


def _fresh_workdir(root: Path, prefix: str) -> Path:
    return Path(tempfile.mkdtemp(prefix="{0}-".format(prefix), dir=str(root)))


def _init_schema(db_path: Path) -> None:
    """预建 `sessions` 表（DDL 直接来自被测模块），避免空批时导出撞上 no-such-table。"""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(CREATE_TABLE_SQL)
        conn.commit()
    finally:
        conn.close()


def _select_all(db_path: Path) -> List[Tuple[Any, ...]]:
    """按 `SESSION_COLUMNS` 顺序读出全表，`ORDER BY session_id`。"""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT {0} FROM sessions ORDER BY session_id".format(
                ", ".join(SESSION_COLUMNS)
            )
        ).fetchall()
    finally:
        conn.close()
    return [tuple(row) for row in rows]


def _read_csv_rows(csv_path: Path) -> List[List[str]]:
    with open(csv_path, "r", encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh))


def _expected_csv_cells(row: Tuple[Any, ...]) -> List[str]:
    """把 `summary_to_row(s)` 折成 CSV 出栈后应有的字符串序列：
    None → 空串，其余走 `str()`（`csv.writer` 内部行为的等价复刻）。"""
    return ["" if value is None else str(value) for value in row]


def _assert_text_free_of_forbidden(text: str, where: str) -> None:
    lowered = text.lower()
    for token in FORBIDDEN_TOKENS:
        assert token not in lowered, "禁用词 {0!r} 出现在 {1}：{2!r}".format(
            token, where, text
        )


def _assert_json_free_of_forbidden(obj: Any, where: str) -> None:
    """递归遍历 JSON 结构；键名与字符串值都做禁用词检查。"""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(key, str):
                _assert_text_free_of_forbidden(key, "{0}::key".format(where))
            _assert_json_free_of_forbidden(value, "{0}.{1!r}".format(where, key))
    elif isinstance(obj, list):
        for index, item in enumerate(obj):
            _assert_json_free_of_forbidden(item, "{0}[{1}]".format(where, index))
    elif isinstance(obj, str):
        _assert_text_free_of_forbidden(obj, where)


# --- 条款 a：SQLite 持久化往返（Req 13.2、13.3、20.12） ---------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(batch=_summary_batches())
def test_property_16_sqlite_roundtrip_preserves_every_column(batch, prop16_root):
    """把一批 summary 写库、再 `SELECT * ORDER BY session_id`，逐列等于 `summary_to_row(s)`。

    `Ok(None)` 返回；写过至少一条时 DB 文件必然存在。空批时啥都不做，条款空真。"""
    workdir = _fresh_workdir(prop16_root, "a")
    db_path = workdir / "sessions.db"
    store = SqliteStore(db_path)
    try:
        for s in batch:
            result = store.write_session(s)
            assert result.is_ok, "写入 {0} 失败：{1}".format(s.session_id, result)
            assert result.value is None  # Ok(None)
    finally:
        store.close()

    if not batch:
        return  # 空批：无写入即无落盘，条款空真

    assert db_path.exists(), "写库成功后 DB 文件必须存在"

    rows = _select_all(db_path)
    expected = sorted(
        (summary_to_row(s) for s in batch),
        key=lambda row: row[SESSION_COLUMNS.index("session_id")],
    )
    assert len(rows) == len(expected)
    for actual, expected_row in zip(rows, expected):
        assert actual == expected_row, (
            "第 {0!r} 条记录读回后与 summary_to_row 不一致".format(actual[0])
        )


# --- 条款 b：CSV 表头与行顺序（Req 13.4） -----------------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(batch=_summary_batches())
def test_property_16_csv_header_and_row_ordering(batch, prop16_root):
    """CSV 表头 == `CSV_COLUMNS`；数据行按 `(started_at ASC, session_id ASC)` 排序；
    每格取值与 `summary_to_row` 的 CSV 折算结果字面相等（`None` → 空串、数值 `str()`）。"""
    workdir = _fresh_workdir(prop16_root, "b")
    db_path = workdir / "sessions.db"
    csv_path = workdir / "sessions.csv"
    _init_schema(db_path)

    store = SqliteStore(db_path)
    try:
        for s in batch:
            assert store.write_session(s).is_ok
    finally:
        store.close()

    res = export_sessions_csv(db_path, csv_path)
    assert res.is_ok, "无过滤条件下导出应成功，实际：{0}".format(res)
    assert res.value == len(batch)

    csv_rows = _read_csv_rows(csv_path)
    assert csv_rows, "至少应有表头"
    # 表头直接与 `CSV_COLUMNS` 断言，不重复自己写一份字面量。
    assert tuple(csv_rows[0]) == CSV_COLUMNS
    # `CSV_COLUMNS` 与 `SESSION_COLUMNS` 保持同序（design.md「SQLite 模式」尾注、Req 13.4）。
    assert CSV_COLUMNS == SESSION_COLUMNS

    data_rows = csv_rows[1:]
    assert len(data_rows) == len(batch)

    # 排序口径：先按 `started_at` 字符串升序，同起始按 `session_id` 升序。
    expected_order = sorted(batch, key=lambda s: (s.started_at, s.session_id))
    for actual_row, s in zip(data_rows, expected_order):
        expected_row = _expected_csv_cells(summary_to_row(s))
        assert actual_row == expected_row, (
            "session_id={0!r} 的 CSV 行与预期不一致".format(s.session_id)
        )


# --- 条款 c：时间窗过滤是闭区间（Req 13.4） --------------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(batch=_summary_batches(), data=st.data())
def test_property_16_time_window_is_closed_and_rejects_swapped_bounds(
    batch, data, prop16_root
):
    """`[start, end]` 闭区间；`start > end` 时返回 `Err(storage_config_invalid)`。"""
    workdir = _fresh_workdir(prop16_root, "c")
    db_path = workdir / "sessions.db"
    _init_schema(db_path)

    store = SqliteStore(db_path)
    try:
        for s in batch:
            assert store.write_session(s).is_ok
    finally:
        store.close()

    if not batch:
        # 空批：导出仍应产出 0 行；条款 c 本身涉及从 batch 里挑边界，空批下不适用。
        res_empty = export_sessions_csv(db_path, workdir / "empty.csv")
        assert res_empty.is_ok
        assert res_empty.value == 0
        return

    starts = [s.started_at for s in batch]
    a = data.draw(st.sampled_from(starts))
    b = data.draw(st.sampled_from(starts))
    # 字符串序等价于 ISO-8601 时间序（同格式）：`min` / `max` 生成合法闭区间。
    start_iso, end_iso = (a, b) if a <= b else (b, a)

    csv_in = workdir / "in-window.csv"
    res = export_sessions_csv(db_path, csv_in, start=start_iso, end=end_iso)
    assert res.is_ok, "闭区间导出应成功，实际：{0}".format(res)

    csv_rows = _read_csv_rows(csv_in)
    assert tuple(csv_rows[0]) == CSV_COLUMNS
    session_id_col = CSV_COLUMNS.index("session_id")
    got_ids = {row[session_id_col] for row in csv_rows[1:]}
    expected_ids = {
        s.session_id for s in batch if start_iso <= s.started_at <= end_iso
    }
    assert got_ids == expected_ids
    assert res.value == len(expected_ids)

    # 反向边界：仅在 a != b 时能产生 start > end 的顺序，否则跳过否定分支。
    if start_iso < end_iso:
        csv_bad = workdir / "swap.csv"
        res_bad = export_sessions_csv(
            db_path, csv_bad, start=end_iso, end=start_iso
        )
        assert res_bad.is_err
        assert res_bad.error.code == ERR_STORAGE_CONFIG_INVALID
        # 顺序错误应在查询之前拒绝：CSV 文件不应被创建。
        assert not csv_bad.exists()


# --- 条款 d：SQLite 冲突 → 未注入 fallback 报错、注入后落备份（Req 13.5） ---

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(batch=_summary_batches())
def test_property_16_json_fallback_engages_on_duplicate_session_id(batch, prop16_root):
    """同 batch 写两次触发 `PRIMARY KEY` 冲突：

    * 未注入 fallback → 第二次每条都返回 `Err(sqlite_write_failed)`，且首次写入的
      记录仍留在库里逐字段等价；
    * 注入 `JsonFallbackStore` → 第二次每条 `Ok(Path)`；备份文件 `session-<id>.json`
      存在，`reason == sqlite_write_failed`，`session == summary.to_payload()`。"""
    if not batch:
        return  # 空批无 session_id 可撞，条款空真

    workdir = _fresh_workdir(prop16_root, "d")
    db_path = workdir / "sessions.db"
    backup_dir = workdir / "backup"

    # 第 1 次：写入（无 fallback），逐条 Ok(None)
    store_1 = SqliteStore(db_path)
    try:
        for s in batch:
            assert store_1.write_session(s).is_ok
    finally:
        store_1.close()

    baseline_rows = _select_all(db_path)

    # 第 2 次：不注入 fallback，同 session_id → 每条 Err(sqlite_write_failed)
    store_2 = SqliteStore(db_path)
    try:
        for s in batch:
            res = store_2.write_session(s)
            assert res.is_err
            assert res.error.code == ERR_SQLITE_WRITE_FAILED
    finally:
        store_2.close()

    # 库里应还是第一次的记录，逐字段不变
    assert _select_all(db_path) == baseline_rows

    # 第 3 次：注入 fallback，同 session_id → 每条 Ok(备份路径)
    fallback = JsonFallbackStore(backup_dir)
    store_3 = SqliteStore(db_path, fallback=fallback)
    try:
        for s in batch:
            res = store_3.write_session(s)
            assert res.is_ok, "fallback 应把结果转成 Ok，实际：{0}".format(res)
            backup_path = res.value
            assert isinstance(backup_path, Path)
            expected_name = "session-{0}.json".format(s.session_id)
            assert backup_path.name == expected_name
            assert backup_path.exists()

            with open(backup_path, "r", encoding="utf-8") as fh:
                content = json.load(fh)
            assert content["reason"] == REASON_SQLITE_WRITE_FAILED
            # `session` 就是 `summary.to_payload()` 返回的字典，字典等值比较。
            assert content["session"] == s.to_payload()
    finally:
        store_3.close()

    # 库里记录始终是第一次的那一批，fallback 分支不会把冲突写入 sqlite
    assert _select_all(db_path) == baseline_rows


# --- 条款 e：隐私 / 列封闭（Req 13.6、19.3） ---------------------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(batch=_summary_batches())
def test_property_16_privacy_columns_and_no_forbidden_tokens(batch, prop16_root):
    """`PRAGMA table_info(sessions)` 的列集合 == `SESSION_COLUMNS`；CSV 表头集合 ==
    `CSV_COLUMNS`；DB / CSV / 备份 JSON 三处均不出现禁用词；`trainee_alias == None`
    时 DB 存 NULL、CSV 空串、备份 JSON 值为 `None`。"""
    workdir = _fresh_workdir(prop16_root, "e")
    db_path = workdir / "sessions.db"
    backup_dir = workdir / "backup"
    csv_path = workdir / "sessions.csv"
    _init_schema(db_path)

    # 写一遍进库，再走一遍 fallback 生成备份 JSON —— 一次样例覆盖三处载体。
    fallback = JsonFallbackStore(backup_dir)
    store_a = SqliteStore(db_path)
    store_b = SqliteStore(db_path, fallback=fallback)
    try:
        for s in batch:
            assert store_a.write_session(s).is_ok
            # 第二次写触发 IntegrityError → fallback → 备份 JSON。
            assert store_b.write_session(s).is_ok
    finally:
        store_a.close()
        store_b.close()

    # ---- DB 列封闭 -------------------------------------------------------
    conn = sqlite3.connect(str(db_path))
    try:
        pragma = conn.execute("PRAGMA table_info(sessions)").fetchall()
    finally:
        conn.close()
    db_columns = tuple(row[1] for row in pragma)
    assert set(db_columns) == set(SESSION_COLUMNS)
    # 顺序也逐字对齐 DDL —— design.md「SQLite 模式」的列序不可更改。
    assert db_columns == SESSION_COLUMNS
    for col in db_columns:
        _assert_text_free_of_forbidden(col, "db_column")

    # DB 行里所有字符串单元也做禁用词检查
    db_rows = _select_all(db_path)
    for row in db_rows:
        for cell in row:
            if isinstance(cell, str):
                _assert_text_free_of_forbidden(cell, "db_cell")

    # ---- CSV 列封闭 ------------------------------------------------------
    res = export_sessions_csv(db_path, csv_path)
    assert res.is_ok
    csv_rows = _read_csv_rows(csv_path)
    assert tuple(csv_rows[0]) == CSV_COLUMNS
    assert set(csv_rows[0]) == set(CSV_COLUMNS)
    for header_cell in csv_rows[0]:
        _assert_text_free_of_forbidden(header_cell, "csv_header")
    for row_index, row in enumerate(csv_rows[1:]):
        for cell in row:
            _assert_text_free_of_forbidden(cell, "csv_row[{0}]".format(row_index))

    # ---- 备份 JSON 列封闭 -----------------------------------------------
    for s in batch:
        backup_path = backup_dir / "session-{0}.json".format(s.session_id)
        assert backup_path.exists()
        with open(backup_path, "r", encoding="utf-8") as fh:
            content = json.load(fh)
        _assert_json_free_of_forbidden(content, "backup[{0}]".format(s.session_id))
        # `content["session"]` 就是 `summary.to_payload()`（字典）。
        assert content["session"]["trainee_alias"] == s.trainee_alias

    # ---- trainee_alias == None 的三口径归位 -----------------------------
    if not batch:
        return
    alias_map = {s.session_id: s.trainee_alias for s in batch}
    sid_idx = SESSION_COLUMNS.index("session_id")
    alias_idx = SESSION_COLUMNS.index("trainee_alias")
    for row in db_rows:
        sid = row[sid_idx]
        alias_cell = row[alias_idx]
        if alias_map[sid] is None:
            assert alias_cell is None  # DB 存 NULL → Python 读回 None
        else:
            assert alias_cell == alias_map[sid]

    csv_sid_col = CSV_COLUMNS.index("session_id")
    csv_alias_col = CSV_COLUMNS.index("trainee_alias")
    for row in csv_rows[1:]:
        sid = row[csv_sid_col]
        alias_cell = row[csv_alias_col]
        if alias_map[sid] is None:
            assert alias_cell == ""  # CSV 空串（`_row_cells` 折算）
        else:
            assert alias_cell == alias_map[sid]

    for s in batch:
        if s.trainee_alias is not None:
            continue
        backup_path = backup_dir / "session-{0}.json".format(s.session_id)
        with open(backup_path, "r", encoding="utf-8") as fh:
            content = json.load(fh)
        # 备份 JSON 保留 Python 的 `None`（json 序列化 → `null`、读回 → `None`）。
        assert content["session"]["trainee_alias"] is None


# --- 条款 f：`metrics_extensions_json` 透传（Req 20.12） ---------------------

@settings(max_examples=MAX_EXAMPLES, deadline=None)
@given(batch=_summary_batches())
def test_property_16_metrics_extensions_json_passthrough(batch, prop16_root):
    """`metrics_extensions_json` 在 DB / CSV / 备份 JSON 三处的字符串**字面相等**，
    不会因为 store 二次序列化被包一层字符串（Req 20.12）。"""
    if not batch:
        return

    workdir = _fresh_workdir(prop16_root, "f")
    db_path = workdir / "sessions.db"
    csv_path = workdir / "sessions.csv"
    backup_dir = workdir / "backup"

    fallback = JsonFallbackStore(backup_dir)
    store_main = SqliteStore(db_path)
    store_dup = SqliteStore(db_path, fallback=fallback)
    try:
        for s in batch:
            assert store_main.write_session(s).is_ok
            assert store_dup.write_session(s).is_ok  # 触发 fallback → 生成备份 JSON
    finally:
        store_main.close()
        store_dup.close()

    # ---- DB 读回 --------------------------------------------------------
    rows = _select_all(db_path)
    sid_idx = SESSION_COLUMNS.index("session_id")
    ext_idx = SESSION_COLUMNS.index("metrics_extensions_json")
    db_map = {row[sid_idx]: row[ext_idx] for row in rows}
    for s in batch:
        # None 保留 None、字符串**字面**等价；不用 json.loads 结构比较。
        assert db_map[s.session_id] == s.metrics_extensions_json

    # ---- CSV 读回 -------------------------------------------------------
    res = export_sessions_csv(db_path, csv_path)
    assert res.is_ok
    csv_rows = _read_csv_rows(csv_path)
    header = csv_rows[0]
    assert tuple(header) == CSV_COLUMNS
    csv_sid_col = header.index("session_id")
    csv_ext_col = header.index("metrics_extensions_json")
    csv_map = {row[csv_sid_col]: row[csv_ext_col] for row in csv_rows[1:]}
    for s in batch:
        expected = "" if s.metrics_extensions_json is None else s.metrics_extensions_json
        assert csv_map[s.session_id] == expected

    # ---- 备份 JSON 读回 -------------------------------------------------
    for s in batch:
        backup_path = backup_dir / "session-{0}.json".format(s.session_id)
        with open(backup_path, "r", encoding="utf-8") as fh:
            content = json.load(fh)
        # `session` 是 `summary.to_payload()` 的字典；其 `metrics_extensions_json`
        # 键保留原字符串（或 None），不会被再序列化一次。
        assert content["session"]["metrics_extensions_json"] == s.metrics_extensions_json
