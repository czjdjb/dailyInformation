# 信源连通性体检与多平台扩展实测记录

实测日期：2026-12-25（本机 Windows 环境，纯标准库只读探测，0 模型消耗，0 付费 API，0 常驻后台）。

## 一、黄金公开 RSS / Atom 信源（34 个全部实测 200 OK）

| 分组 | 信源 | 协议与模式 | 实测耗时 | 备注 |
|---|---|---|---|---|
| 框架 Releases（10） | vLLM / SGLang / FlashAttention / FlashInfer / Triton / CUTLASS / TensorRT-LLM / llama.cpp / DeepEP / DeepGEMM | GitHub Atom（直通） | 0.79s–4.91s | 4MB 读取上限，完整覆盖最新 Release |
| AI Runtime 与调度（6） | NVIDIA Dynamo / LMCache / Mooncake / vLLM AIBrix / Ray / SkyPilot | GitHub Atom（直通） | 0.82s–1.92s | 覆盖分布式推理运行时、KV Offload/Reuse 与 GPU 集群调度 |
| Agent Runtime 与沙箱（6） | E2B Sandbox / Firecracker MicroVM / OpenHands / MCP Python SDK / Claude Agent SDK / OpenAI Agents SDK | GitHub Atom（直通） | 0.60s–1.22s | 覆盖 MicroVM 执行隔离、会话/工具生命周期与多 Agent 编排 |
| 一线工程博客（6） | NVIDIA Developer / PyTorch / Hugging Face / Simon Willison / Interconnects / OpenAI News | RSS / Atom（关键词过滤） | 0.57s–3.54s | 本地强关键词过滤防灌水 |
| 学术前沿（2） | arXiv `cs.DC`、`cs.PF` | RSS（强关键词过滤） | 0.35s–0.48s | 只留 GPU/推理/算子/运行时/调度论文 |
| TrendRadar 中文科技热点（4） | 量子位 QbitAI、InfoQ 中文、OSCHINA、IT之家 | RSS（强关键词过滤） | 0.15s–0.42s | 均验证 2026-12-25 当日鲜活更新 |

已剔除的失效或非 RSS 候选：`blog.vllm.ai/feed.xml`（404）、`lmsys.org/rss.xml`（404）、`anthropic.com/engineering/rss.xml`（404）、`modal.com/blog/rss.xml`（404）、`36kr.com/feed`（返回 HTML）、`jiqizhixin.com/rss`（返回 HTML）。

## 二、多平台公开只读扩展实测结果

| 平台 | 对应拓展方案 | 实测接口 | 实测状态 | 默认启用 | 工程说明 |
|---|---|---|---|---|---|
| **Hacker News** | Horizon | `hn.algolia.com/api/v1/search_by_date` | `200 OK` (~1.5s) | 是 | 纯 JSON，0 API Key；自动剔除 `Who is hiring` 海外招聘帖 |
| **Google News** | Horizon | `news.google.com/rss/search`（`zh-CN` / `en-US`） | `200 OK` (~0.8–1.3s) | 是 | 标准 RSS 2.0，自动剥离末尾媒体名与海外招聘噪音 |
| **GitHub Trending** | TrendRadar | `github.com/trending`（daily / python / c++ / weekly cuda） | `200 OK` (~1.6–1.9s) | 是 | 纯 HTML 解析，CUDA 榜直通，综合榜关键词强筛 |
| **V2EX** | 国内社区 | `v2ex.com/api/topics/show.json`（`jobs`/`programmer`） | `200 OK` (~0.4–0.5s) | 是 | 0 浏览器、0 登录，自动排除海外岗 |
| **B 站公开只读** | OpenCLI 轻量平替 | `api.bilibili.com/x/web-interface/popular` 与 `newlist?rid=188/36` | `200 OK, code=0` (~0.11–0.13s) | 是 | 0 浏览器、0 Cookie、0 写入；`ranking/v2` 与旧搜索易触发 `-352/412` 风控，已放弃调用并在遇风控时立即阻断不重试 |
| **Reddit** | Horizon | `reddit.com/r/.../hot.json` / `.rss` | 当前代理出口 `HTTP 403/429` | **否** | 适配器已完整实现（含严格排除海外求职与 `rsshub://` 回退），因当前出口 IP 受限默认关闭，换干净出口或接 RSSHub 后改 `enabled: true` 即可启用 |
| **RSSHub 协议** | RSSHub | OPML 内 `rsshub://<route>` | 按需展开 | 按需 | 未配置 `rss.rsshub_base_url` 时 0 内存自动跳过，零报错；不启动 Docker 常驻服务 |
| **牛客网 Nowcoder** | OpenCLI 评估 | `nowcoder.com/search/all` / `sparta` API | SPA 空壳 / `HTTP 400` | 否 | 依赖动态签名与登录态；不引入高权限带写入能力的 `OpenCLI` 扩展进日常 Chrome |

## 三、国内求职、校招与官方实习公开接口实测结果

| 平台 | 类型 | 实测公开接口 | 实测状态 | 默认启用 | 工程说明 |
|---|---|---|---|---|---|
| **小红书校招官网** | 官方一手 JD | `job.xiaohongshu.com/websiterecruit/position/pageQueryPosition` | `200 OK` (~258ms) | 是 | 免登录纯 JSON，当日实采命中「大模型推理引擎研发工程师（练习生）」与「2027 校招推理加速」 |
| **快手校招官网** | 官方一手 JD | `campus.kuaishou.cn/recruit/campus/e/api/v1/open/positions/simple` | `200 OK, code=0` (~500ms) | 是 | 免登录纯 JSON，实采命中「【留用实习】AIGC推理系统开发工程师」「大模型推理/训练优化工程师」 |
| **腾讯校招与招聘官网** | 官方一手 JD | `join.qq.com/api/v1/position/searchPosition` & `careers.tencent.com/.../Query` | `200 OK` (~310ms) | 是 | 强制 `workCountryType=1` / `countryId=1` 仅中国大陆，实采命中混元大模型 Infra 与 Kernel Agent |
| **美团校招/北斗实习** | 官方一手 JD | `zhaopin.meituan.com/api/official/job/getJobList`（`jobShareType=1`） | `200 OK` (~154ms) | 是 | 免登录纯 JSON，默认过滤掉社招专家岗，仅保留「北斗实习」等校招/实习 AI Infra 岗位 |
| **稀土掘金公开搜索** | 国内面经与实战 | `api.juejin.cn/search_api/v1/search`（`sort_type=1` 最新） | `200 OK, err_no=0` (~1.4s) | 是 | 强制按最新发布排序 + 72h 窗口，彻底过滤陈年旧面经 |
| **V2EX 职场节点** | 国内社区 | `v2ex.com/api/topics/show.json?node_name=career` | `200 OK` (~505ms) | 是 | 与 `jobs`/`programmer` 合并在 `V2exPublicAdapter`，补充国内大厂职场/裁员/面试讨论 |
| **字节 / 阿里 / 百度 / 实习僧 / 电鸭 / 海投** | 淘汰或受限 | 对应官网公开接口 | 字节 `405` / 阿里 `403` / 百度空壳 / 海投 TLS 断开 / 电鸭多外包零活 | **否** | 不强行绕过反爬或引入低信噪比兼职外包源 |
