# launcher

双进程启动器（任务 17.1 实现 `run.py`）：读取 `config/simulator.yaml`，分别拉起 `sim`
与 `client`，任一进程退出时在超时窗口内终止另一进程并返回非零退出码（Req 18.4）。

启动时输出的横幅由 `sim.core.banner.build_banner()` 提供，其中包含声明：
**本系统仅供教学与研究，不能替代真实临床训练与临床决策。**
