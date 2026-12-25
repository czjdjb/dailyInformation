个人情报采集核心（阶段 1 最小闭环）

本项目是个人情报系统的本地采集与状态管理核心，负责低成本抓取、标准化去重、规则初筛、SQLite 状态存储、作者 90 天观察期管理、日报序号映射以及小红书直链失效时的同 ID 降级回查。采集端只输出汇总数据，与另一端的正式日报生成完全解耦。

目录分工

代码与组件全部存放在 D:\Antigravity\projects\personal-intel，可安全初始化 Git 并推送到云端。所有运行态数据（本地路径配置、SQLite 数据库、日志、缓存、离线测试输出）统一放在 runtime 目录内，已由 .gitignore 强制忽略，不会进入 Git 仓库。

正式每日报告目录独立存放在 D:\每日报告，根目录只保留 汇总信息 与 生成报告 两个按日期分目录的文件夹。阶段 1 离线验收默认输出到 runtime\test_output，不会提前修改或写入 D:\每日报告。

核心防护机制

零黑窗运行：提供基于 pythonw.exe 的静默启动入口 run_silent.pyw，且 Windows 下全部子进程强制启用 CREATE_NO_WINDOW 与隐藏窗口参数，运行日志统一写入 runtime\logs。

零 C 盘写入：启动时接管本进程 TMP、TEMP、SQLITE_TMPDIR 至 runtime\tmp 并禁用字节码缓存，所有写盘路径统一经过 C 盘写入拦截校验。

三级内存安全阀：采集启动前与调用 Chrome 双站前自动通过 Windows 原生 API 检测物理内存占用与剩余可用内存，内存高压时自动跳过重内存的双站源仅保留轻量公开源，极危时主动退让退出。进程默认以低优先级运行，落盘全部采用临时文件加原子替换。

常用命令

运行全部离线验收测试：
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m unittest discover -s tests -v

运行离线采集演示（仅写入 runtime\test_output）：
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m personal_intel.cli collect --mode offline --date 2026-12-25

使用无黑窗入口运行：
D:\chatgpt\local-tools\runtime\python-env\Scripts\pythonw.exe -B run_silent.pyw collect --mode offline --date 2026-12-25

同步报告映射并按日报序号溯源：
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m personal_intel.cli sync-report --report-dir runtime\test_output\生成报告\2026-12-25
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m personal_intel.cli trace --report-id PI-20261225-01 --item-id 7

换机恢复说明

拉取本仓库后，将 config\settings.example.json 复制为 runtime\settings.local.json，按新机器实际路径填写输出目录、profile.json 与双站只读助手路径即可恢复运行。不要把真实偏好配置、数据库或配对凭证提交到 Git。
