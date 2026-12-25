# 个人情报系统架构与数据契约（多源扩展完整版）

## 1. 统一目录与 Git 边界

整个系统收口在 D 盘单一根目录 `D:\dailyInformation\` 下，清晰拆分为“代码与组件”和“每日报告”两块：

- **代码与组件仓**：`D:\dailyInformation\code\`（Git 仓库根，绑定 `git@github.com:czjdjb/dailyInformation.git`；仅 `src/`、`tests/`、`config/*.example.*`、`scripts/`、`docs/`、`run_silent.pyw` 进 Git）。
- **运行态隔离区**：`D:\dailyInformation\code\runtime\`（`settings.local.json`、`data/intel.db`、`logs/`、`tmp/`、`cache/`、`test_output/`），全部由 `.gitignore` 屏蔽，严禁提交到云端。
- **每日报告独立区**（完全位于 Git 仓库之外）：
  - `D:\dailyInformation\每日报告\汇总信息\YYYY-MM-DD\`：采集端专属写入（`batch.json`、`items.jsonl`、`汇总.md`）。
  - `D:\dailyInformation\每日报告\生成报告\YYYY-MM-DD\`：另一报告端专属写入（正式日报 + `report-index.json` 或内嵌 `[src:platform:post_id]` 锚点）。采集端严禁改写该目录。
- **本机共享底座（原位复用不动）**：`D:\chatgpt\local-tools\`（`personal-intel` Skill、`profile.json`、双站 `1.7.3` 扩展、Python 运行时），通过 `runtime/settings.local.json` 只读对接。

## 2. 六层设计与开源调研方案整合落位

系统将原调研的 7 套开源方案核心能力全部轻量化、纯 Python 无常驻化整合进本地架构（0 Docker、0 常驻后台进程、0 付费 API）：

1. **配置与规则层（AI News Radar 伯乐思路 + personal-intel）**：
   - 只读对接 `D:\chatgpt\local-tools\personal-intel\profile.json`（`profile.py effective`）。
   - 记录每个信源的成功率、新增率、重复率（`health` CLI），以及伯乐式本地作者画像（`author-review` CLI）。
2. **多平台公开只读 + 双站采集层（Horizon + TrendRadar + RSSHub 协议 + B 站只读 + 双站 1.7.3）**：
   - **并发 OPML/RSS/Atom（`RssOpmlAdapter`）**：34 个实测连通公开源（10 个推理/算子框架 Releases 直通、6 个 AI Runtime/KV 调度与分布式集群 Releases：NVIDIA Dynamo/LMCache/Mooncake/AIBrix/Ray/SkyPilot、6 个 Agent Runtime/沙箱与协议 Releases：E2B/Firecracker/OpenHands/MCP SDK/Claude Agent SDK/OpenAI Agents SDK、6 个一线工程博客、2 个 arXiv、4 个中文科技热点 RSS：量子位/InfoQ/OSCHINA/IT之家），原生支持 `rsshub://` 协议前缀（未配置 `rsshub_base_url` 时 0 内存自动跳过）。
   - **Horizon 多平台扩展**：`HackerNewsAdapter`（Algolia 公开 JSON）、`GoogleNewsRssAdapter`（中英双语 RSS 检索）、`RedditPublicAdapter`（仅技术前沿、默认禁用防代理出口 403/429，支持原生 JSON 或 `rsshub://`）。
   - **TrendRadar 趋势扩展**：`GitHubTrendingAdapter`（每日综合/Python/C++ + 每周 CUDA 榜，关键词过滤防灌水）。
   - **国内官方校招/实习直采（`CnOfficialJobsAdapter`）**：纯标准库 HTTP JSON 直连 4 家实测免登录官方招聘官网（小红书练习生/2027 校招、快手留用实习、腾讯 `join.qq.com` 校招 + `careers.tencent.com`、美团北斗实习），0 登录、0 Cookie、0 中介广告，默认仅保留国内实习/校招 AI Infra 与算子岗，且不同官方 JD 绝不被聚簇误合并。
   - **国内社区免登录只读**：`JuejinPublicAdapter`（稀土掘金按最新发布排序抓取国内面经与 CUDA/vLLM 实战）、`V2exPublicAdapter`（`jobs`/`programmer`/`career` 三节点）与 `BilibiliPublicAdapter`（免登录公开热门与科技/知识区 `newlist`，遇风控 `code=-352` 立即优雅阻断，0 浏览器、0 Cookie、0 写入）。
   - **双站最小化只读助手 1.7.3（`SocialMcpAdapter`）**：保留小红书与知乎已验证安全的只读最小化浏览器方案（发现页推荐流漏斗 + 搜索补盲 + 评论预览），不引入带写入能力的 `OpenCLI`。
3. **清洗与规则初筛层**：
   - 纯本地 0 模型消耗，按 `platform:post_id` 去重、分 `career`（严格仅中国大陆）/`frontier`（全球中英文）、初标推广证据并从 `config/topics.example.json` 热加载 25 类 AI Systems（Inference Runtime + Agent Runtime + Scheduling + Performance Attribution）细分话题词典。
4. **跨源聚簇排序与反馈学习层（Tech News Digest + NewsBlur + TrendRadar 跨天去重）**：
   - **`ranking.py`**：纯 Python 确定性综合评分（时效指数衰减、社区热度、首次/久违新颖度、跨源多平台交叉印证聚簇加分、跨天已见降权、作者观察池权重）。
   - **红线保护**：国内就业线两位不同作者的独立面经绝不误合并。
   - **NewsBlur 式反馈学习**：SQLite `feedback_weights` 与 `feedback_events` 表，通过 `feedback` / `feedback-list` / `feedback-reset` CLI 按日报条目编号或维度记录正/负反馈权重，自动影响后续排序，且**绝不修改永久 `profile.json`**。
5. **存储、话题记忆、90 天状态机与溯源层**：
   - 单文件 SQLite（WAL + 内存临时表 + 自动列迁移），维护 `topic_memory`（`NEW` / `RESURFACED >= 30d` / `ONGOING`）与作者 × 主题 90 天观察池。
   - 凭 `report_id + item_id` 还原全部 `source_key`，小红书直链 404 时执行四级同 ID 降级溯源。
6. **运行安全与阶段 3 定时预置层**：
   - 零 C 盘写入拦截、无黑窗 `pythonw.exe` + `CREATE_NO_WINDOW`、低进程优先级、原子写文件与 Windows 三级内存安全阀；`scripts/` 预置零黑窗 Windows 任务计划程序脚本（默认不启用）。
