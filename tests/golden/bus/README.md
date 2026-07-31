# 跨语言黄金样例（Message_Bus）

两侧各自把**同一组逻辑取值**编码成 MessagePack 字节串落盘，再由对侧解码并逐字段比对
（任务 2.3，Req 6.1、6.3）：

| 目录 | 生成方 | 解码方（测试） |
|---|---|---|
| `python/` | `sim/bus/golden.py` | `dotnet/CerebroVR.Core.Tests/Bus/GoldenSampleTests.cs` |
| `csharp/` | `dotnet/CerebroVR.Core.Tests/Bus/GoldenSamples.cs` | `tests/unit/test_bus_golden_samples.py` |

两个测试运行器互不调用对方的运行时，因此样例字节以**固定资产**签入仓库；`manifest.json`
记录每个样例的 `type` / `seq` / `t_wall_ns` / 字节数 / sha256，测试会校验清单与文件一致。

样例覆盖 topic/type 表的全部 13 种消息，另含两个变体：`state_contacts_empty`（空接触集）与
`session_summary`（`path_length_ratio` 为空的无 Centerline 降级分支）。

## 刷新

改动消息 schema 后需要显式刷新（改动是有意的才刷新——跨向解码失败正是漂移告警）：

```bash
python -m sim.bus.golden                 # 重新生成 python/
python -m sim.bus.golden --check         # 只校验 python/ 是否与当前 schema 一致

dotnet test dotnet/CerebroVR.sln \
  --filter FullyQualifiedName~RegenerateCsharpGoldenSamples   # 重新生成 csharp/
```

## 线上格式要点（两侧必须一致）

- 信封固定 5 键：`v` / `type` / `seq` / `t_wall_ns` / `payload`，Python 侧拒绝多余键。
- 坐标（`nodes_mm` / `position_mm` / `normal`）以 MessagePack **bin** 承载 little-endian
  float32 扁平数组；C# 侧由 `Float32ArrayFormatter` 接管，默认的 msgpack 数组表示会漂移。
- 其余标量一律 float64 / 整数，计数类字段（`wall_contact_events`、`cannulation_attempts`、
  `active_contacts`、`skipped_ticks`）必须是整数。
- `state.contacts` 的载荷是 `{contacts: [...]}`；`session.summary` 的字段与 SQLite
  `sessions` 表逐列对齐。
