# unity/CerebroVR

Unity 2022.3 LTS + URP 工程（任务 14.x 装配）。工程本体（`Assets/`、`ProjectSettings/`、
`Packages/`）由 Unity Hub 以 2022.3 LTS 创建后落在本目录，脚本引用 `dotnet/CerebroVR.Core`
的纯逻辑库，禁止在 Unity 侧重复实现输入归一化、插值、绑定解析等逻辑。

目录约定：

```
Assets/
  Scripts/Bus/        BusSubscriber, SimulationStateStore
  Scripts/Shell/      IPresentationShell, DesktopShell, VrShell
  Scripts/Render/     VesselRenderer, InstrumentTubeRenderer, DsaRenderFeature
  Scripts/Ui/         SessionPanelPresenter, DiagnosticsOverlay, HelpOverlay
  Scripts/Input/      Unity 侧 IInputSource 适配壳（逻辑在 CerebroVR.Core）
```

启动界面必须显示：**本系统仅供教学与研究，不能替代真实临床训练与临床决策。**（Req 19.4）
