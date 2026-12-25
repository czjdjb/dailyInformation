个人情报采集核心

本项目是个人情报系统的本地采集、多源去重聚簇、反馈学习排序、话题记忆、溯源与作者观察期管理核心。采集端负责低成本抓取公开科技源、Hacker News、Google News、GitHub Trending、中文科技热点 RSS、国内大厂官方校招实习接口（小红书/快手/腾讯/美团）、稀土掘金、V2EX、B 站公开只读、小红书与知乎，并将标准化原始汇总落盘；报告端负责生成清爽高密度的每日情报报告，两端通过本地文件夹契约彻底解耦。

统一目录架构

整个系统在 D 盘统一归口在 D:\dailyInformation 下，分为两大独立目录：

代码与组件目录为 D:\dailyInformation\code，本 Git 仓库即初始化在此目录，存放源码、脱敏配置模板、34 个实测连通公开科技（含 AI Runtime、KV 调度、Agent Runtime 沙箱与中文行业热点）OPML、25 类 AI Systems 可配置话题词典、18 组自动化验收测试、阶段 3 定时预置脚本包与文档。运行态数据（本地配置、SQLite 数据库、日志、临时目录、离线测试输出）统一放在 runtime 目录内，已由 .gitignore 强制屏蔽，不会进入 Git 仓库。

每日报告目录为 D:\dailyInformation\每日报告，完全位于 Git 仓库之外，根目录仅保留 汇总信息 与 生成报告 两个按日期分目录的文件夹。离线测试默认隔离写入 code\runtime\test_output 与独立测试库，绝不污染正式日报目录。

本机共享底座（双站 1.7.3 扩展、profile.json 与 personal-intel Skill）保留在 D:\chatgpt\local-tools 原位，由 runtime\settings.local.json 只读引用，不破坏 Chrome 扩展加载路径及跨端 skillshare 同步。

核心能力与安全护栏

零黑窗运行：提供基于 pythonw.exe 的静默启动入口 run_silent.pyw，Windows 下全部子进程与第三方 MCP 桥接均强制启用 CREATE_NO_WINDOW 与隐藏窗口参数，日志统一写入 runtime\logs。

零 C 盘写入：启动即接管本进程 TMP、TEMP、SQLITE_TMPDIR 至 runtime\tmp 并禁用字节码缓存，所有写盘操作均经过 C 盘路径拦截校验。

三级内存安全阀：通过 Windows 原生 API 检测实时物理内存占用与可用量，高压时自动跳过重内存的 Chrome 双站读取仅运行轻量公开源，极危时主动退让退出。进程默认低优先级运行，落盘采用临时文件加原子替换。全套系统零 Docker、零常驻后台守护进程。

多源采集与协议扩展：除双站 1.7.3（小红书与知乎发现流漏斗、搜索补盲及评论预览）外，纯 Python 并发支持 34 个公开 RSS/Atom 源（含 10 个核心推理/算子框架 Releases、6 个 AI Runtime/KV 调度 Releases、6 个 Agent Runtime/沙箱与协议 Releases、6 个一线工程博客、2 个 arXiv 与 4 个中文科技热点源）、国内大厂官方校招与实习公开接口（小红书、快手、腾讯、美团，0 登录直取一手国内 JD，覆盖 CUDA/推理/算子/Agent/调度）、稀土掘金最新面经与实战、Hacker News Algolia、Google News 中英检索、GitHub Trending、V2EX（jobs/programmer/career 三节点）与 B 站免登录公开榜单/分区最新接口；OPML 原生支持 rsshub:// 前缀按需展开，Reddit 适配器已内置且因当前代理出口 403/429 默认关闭。

跨源聚簇排序与反馈学习：内置纯 Python 综合排序器，整合时效指数衰减、跨源多平台交叉印证聚簇、TrendRadar 式跨天已见降权、话题记忆新旧对比（首次发现与沉寂超 30 天久违重提）以及 NewsBlur 式本地 SQLite 反馈权重学习。用户对日报条目点踩或点赞仅更新本地 SQLite 权重表，绝不修改永久 profile.json，且国内独立面经样本严格避免误合并。

常用命令

运行全部 18 组离线验收测试：
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m unittest discover -s tests -v

仅运行全部公开只读源（0 浏览器、极低内存）：
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m personal_intel.cli collect --mode live --only public

全源采集（全部公开源与双站 1.7.3）：
D:\chatgpt\local-tools\runtime\pythonw.exe -B run_silent.pyw collect --mode live --only all

NewsBlur 式个人反馈调权（仅写本地 SQLite，不改 profile.json）：
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m personal_intel.cli feedback --sentiment like --date 2026-12-25 --item-id 3 --reason 干货多看
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m personal_intel.cli feedback-list
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m personal_intel.cli feedback-reset

作者回溯、90 天观察池与信源健康体检（全部仅操作本地 SQLite）：
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m personal_intel.cli author-review --author-key zhihu:xinan_01
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m personal_intel.cli watch-add --platform zhihu --author-id xinan_01 --topic frontier --tier temp_watch
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m personal_intel.cli watch-list
D:\chatgpt\local-tools\runtime\python-env\Scripts\python.exe -B -m personal_intel.cli health

阶段 3 定时任务预置脚本（默认未启用，确认时间后手动运行）：
预览定时任务配置：powershell -ExecutionPolicy Bypass -File scripts\install_scheduler.ps1 -Time 08:00 -Only all -WhatIf
正式注册定时任务：powershell -ExecutionPolicy Bypass -File scripts\install_scheduler.ps1 -Time 08:00 -Only all
卸载定时任务：powershell -ExecutionPolicy Bypass -File scripts\uninstall_scheduler.ps1
创建桌面报告快捷方式：powershell -ExecutionPolicy Bypass -File scripts\create_desktop_shortcut.ps1
