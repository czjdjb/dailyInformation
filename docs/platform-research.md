# 阶段 2 信源连通性体检与国内平台调研记录

实测日期：2026-12-25（本机 Windows 环境，纯标准库只读探测，0 模型消耗，0 付费 API）。

## 一、黄金公开科技源体检结果（18 个全部实测 200 OK）

| 分组 | 信源 | 协议与模式 | 实测耗时 | 最新实测样本 |
|---|---|---|---|---|
| 框架 Releases | vLLM Releases | GitHub Atom（直通） | 1.45s | `v0.36.0`（2026-12-25） |
| 框架 Releases | SGLang Releases | GitHub Atom（直通） | 4.91s | `v1.0.1`（2026-12-22） |
| 框架 Releases | FlashAttention Releases | GitHub Atom（直通） | 1.55s | `fa4-v4.0.0.beta45`（2026-12-23） |
| 框架 Releases | FlashInfer Releases | GitHub Atom（直通） | 1.16s | `Release v0.7.8`（2026-12-17） |
| 框架 Releases | Triton Releases | GitHub Atom（直通） | 1.81s | `Triton 3.9.0 Release Notes` |
| 框架 Releases | CUTLASS Releases | GitHub Atom（直通） | 1.46s | `CUTLASS 4.9.0` |
| 框架 Releases | TensorRT-LLM Releases | GitHub Atom（直通） | 1.99s | `v1.4.0rc8`（2026-12-21） |
| 框架 Releases | llama.cpp Releases | GitHub Atom（直通） | 1.79s | `b13710`（2026-12-25） |
| 框架 Releases | DeepEP Releases | GitHub Atom（直通） | 1.05s | `Stable release v1.2.1` |
| 框架 Releases | DeepGEMM Releases | GitHub Atom（直通） | 0.79s | `nv_dev_f8e8fb5` |
| 一线工程博客 | NVIDIA Developer Blog | RSS（关键词过滤） | 2.22s | Inference Engine Container |
| 一线工程博客 | PyTorch Blog | RSS（关键词过滤） | 1.03s | PyTorch Linux Wheels |
| 一线工程博客 | Hugging Face Blog | Atom（关键词过滤） | 3.54s | LFM3 + DFlash 加速 |
| 一线工程博客 | Simon Willison Weblog | Atom（关键词过滤） | 0.57s | 当日更新 |
| 一线工程博客 | Interconnects | RSS（关键词过滤） | 1.26s | 行业深度评论 |
| 一线工程博客 | OpenAI News | RSS（关键词过滤） | 1.19s | 官方公告 |
| 学术前沿 | arXiv cs.DC | RSS（强关键词过滤） | 0.48s | 2026-12-25 当日新论文 |
| 学术前沿 | arXiv cs.PF | RSS（强关键词过滤） | 0.35s | 2026-12-25 当日新论文 |

已剔除的 404 候选：`blog.vllm.ai/feed.xml`、`lmsys.org/rss.xml`、`anthropic.com/engineering/rss.xml`、`modal.com/blog/rss.xml`（后续若有官方新 Feed 随时加回 OPML）。

## 二、国内就业与技术社区拓展实测

### 1. V2EX（已正式接入）
- **实测接口**：`https://www.v2ex.com/api/topics/show.json?node_name=jobs`（384ms，200 OK）与 `node_name=programmer`（521ms，200 OK）。
- **结论**：零浏览器、零登录、零 Cookie、极低内存开销，已封装为 `V2exPublicAdapter` 并内建 AI Infra / CUDA / 大模型 / 实习关键词与仅国内过滤。

### 2. 牛客网 Nowcoder（暂不强行接入，保留安全评估结论）
- **实测结果**：
  - 搜索页面 `https://www.nowcoder.com/search/all?query=...` 返回约 5.3KB 的前端 SPA 空壳 HTML，正文由前端 JS 动态渲染，纯 HTTP 无法直接提取面经；
  - 公开尝试 `gw-c.nowcoder.com/api/sparta/pc/search` 返回 `HTTP 400 Bad Request`（依赖动态签名与客户端会话参数）。
- **工程取舍**：不建议为牛客草率安装包含写入能力和宽权限的第三方浏览器扩展（如 `OpenCLI`）进日常 Chrome，避免与已稳定运行的双站最小化只读助手 `1.7.3` 发生冲突或破坏焦点/内存约束。后续若确有强需求，优先考虑：在用户明确授权并单独审核权限后，将**只读最小化扩展白名单**按需评估扩展至牛客公开搜索页，绝不引入写入工具。
