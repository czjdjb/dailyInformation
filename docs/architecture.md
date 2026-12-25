# 个人情报系统架构与数据契约（阶段 1）

## 1. 统一目录与 Git 边界

整个系统收口在 D 盘单一根目录 `D:\dailyInformation\` 下，清晰拆分为“代码与组件”和“每日报告”两块：

- **代码与组件仓**：`D:\dailyInformation\code\`（Git 仓库根，绑定 `git@github.com:czjdjb/dailyInformation.git`；仅 `src/`、`tests/`、`config/*.example.*`、`docs/`、`run_silent.pyw` 进 Git）。
- **运行态隔离区**：`D:\dailyInformation\code\runtime\`（`settings.local.json`、`data/intel.db`、`logs/`、`tmp/`、`cache/`、`test_output/`），全部由 `.gitignore` 屏蔽，严禁提交到云端。
- **每日报告独立区**（完全位于 Git 仓库之外）：
  - `D:\dailyInformation\每日报告\汇总信息\YYYY-MM-DD\`：采集端专属写入（`batch.json`、`items.jsonl`、`汇总.md`）。
  - `D:\dailyInformation\每日报告\生成报告\YYYY-MM-DD\`：另一报告端专属写入（正式日报 + `report-index.json` 或内嵌 `[src:platform:post_id]` 锚点）。采集端严禁改写该目录。
- **本机共享底座（原位复用不动）**：`D:\chatgpt\local-tools\`（`personal-intel` Skill、`profile.json`、双站 1.7.1 扩展、Python 运行时），通过 `runtime/settings.local.json` 只读对接。

## 2. 六层设计与拓展落位

1. **配置与规则层**：只读对接 `D:\chatgpt\local-tools\personal-intel\profile.json`（`profile.py effective`），并记录信源健康度（成功率、重复率）。
2. **采集适配层**：统一 `SourceAdapter` 接口，已内置：
   - 纯 Python 并发 OPML/RSS/Atom 适配器（18 个实测连通黄金科技源，支持框架 Release 直通与博客/arXiv 关键词过滤，0 API Key）；
   - 纯 Python V2EX 公开只读适配器（`jobs`/`programmer` 节点，0 浏览器、0 登录）；
   - `daily_social_reader` 1.7.3 只读 MCP 封装（支持小红书发现页与知乎首页推荐流刷流 + 搜索补盲漏斗，且知乎同步提取去噪后的首屏评论预览）；
   - 牛客等需动态签名的平台评估记录见 `docs/platform-research.md`。
3. **清洗与规则初筛层**：纯本地 0 模型消耗，按 `platform:post_id` 去重、分 `career`（仅中国大陆）/`frontier`（全球中英文）、初标推广证据并从 `config/topics.example.json` 热加载细分话题词典。
4. **存储、话题记忆与 90 天状态机层**：单文件 SQLite（WAL + 内存临时表），维护 `topic_memory` 历史话题台账（自动判定 `NEW` 首次发现 / `RESURFACED` 久违重提 / `ONGOING` 近期高频），以及支持 `watch-add / watch-list / watch-promote / watch-mute / author-review` 的 90 天观察池。
5. **溯源与清爽日报层**：凭 `report_id + item_id` 还原全部 `source_key`，直链 404 时四级降级；面向阅读的《每日报告》开头仅留日期，去掉海外实习与第 4/5 节运维信息，聚焦「今日核心发现 + 5–8 条正文与评论区深度总结」（控制 1500–2500 字）。
6. **运行安全与阶段 3 定时预置层**：零 C 盘写入拦截、无黑窗 `pythonw.exe` + `CREATE_NO_WINDOW`、低进程优先级、原子写文件与 Windows 三级内存安全阀；`scripts/` 预置零黑窗 Windows 任务计划程序注册/卸载脚本与桌面快捷方式脚本（默认不启用）。
