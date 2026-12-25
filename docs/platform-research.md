# 信源连通性体检与多平台扩展实测记录

实测日期：2026-12-25（本机 Windows 环境，纯标准库只读探测，0 模型消耗，0 付费 API，0 常驻后台）。

## 一、黄金公开 RSS / Atom 信源（22 个全部实测 200 OK）

| 分组 | 信源 | 协议与模式 | 实测耗时 | 备注 |
|---|---|---|---|---|
| 框架 Releases（10） | vLLM / SGLang / FlashAttention / FlashInfer / Triton / CUTLASS / TensorRT-LLM / llama.cpp / DeepEP / DeepGEMM | GitHub Atom（直通） | 0.79s–4.91s | 4MB 读取上限，完整覆盖最新 Release |
| 一线工程博客（6） | NVIDIA Developer / PyTorch / Hugging Face / Simon Willison / Interconnects / OpenAI News | RSS / Atom（关键词过滤） | 0.57s–3.54s | 本地强关键词过滤防灌水 |
| 学术前沿（2） | arXiv `cs.DC`、`cs.PF` | RSS（强关键词过滤） | 0.35s–0.48s | 只留 GPU/推理/算子/系统论文 |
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
