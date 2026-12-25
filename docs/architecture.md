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
2. **采集适配层**：统一 `SourceAdapter` 接口，阶段 1 内置纯 Python OPML/RSS/GitHub/arXiv 适配器与 `daily_social_reader` 1.7.1 只读 MCP 封装；阶段 2 可按需插拔 Horizon（仅 `hz_fetch_items`）、OpenCLI（严格只读白名单）、RSSHub、TrendRadar。
3. **清洗与规则初筛层**：纯本地 0 模型消耗，按 `platform:post_id` 去重、分 `career`/`frontier` 与国内/海外、初标推广证据与灰区候选。
4. **存储与 90 天状态机层**：单文件 SQLite（WAL + 内存临时表），按「作者 ID × 主题」独立计时 90 天，仅有效相关新原创续期，断档标 `needs_review` 绝不误删。
5. **溯源与回查层**：凭 `report_id + item_id` 还原全部 `source_key`，直链 404 时按「直链 → 精确标题搜索同 ID → 作者主页同 ID → 本地历史证据」四级降级。
6. **运行安全层**：零 C 盘写入拦截、无黑窗 `pythonw.exe` + `CREATE_NO_WINDOW`、低进程优先级、原子写文件与 Windows 三级内存安全阀；离线模式默认输出至 `runtime/test_output`，绝不污染正式 `每日报告`。
