"""纯本地清洗、主键生成、首页推荐流漏斗初筛、话题标签提取与商业信号初标（0 模型消耗）。"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from .models import CollectedItem

STRONG_AD_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("售课/训练营", re.compile(r"(训练营|保过班|保offer|付费课|领课|扫码报名|点击购课|限时优惠价|原价\d+)", re.I)),
    (
        "付费辅导/内推",
        re.compile(r"(付费内推|有偿内推|付费改简历|简历精修\s*\d+|一对一付费辅导|代理面试|代面|面试辅导|求职辅导|一对一辅导)", re.I),
    ),
    ("返佣/带货", re.compile(r"(返佣|佣金|优惠码|团购价|人均\d+.*别墅|轰趴馆|笔记同款商品购买|同款商品购买|商品橱窗|点击购买|买课)", re.I)),
]

SOFT_PROMO_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("引导私信", re.compile(r"(私信|(?<![a-zA-Z])dd(?![a-zA-Z])|踢我|后台回复|评论区扣|(?<![a-zA-Z])vx(?![a-zA-Z])|微信|加我领|主页联系方式)", re.I)),
    ("资料引流", re.compile(r"(免费领资料|打包发送|面试题库|八股文pdf)", re.I)),
]

OVERSEAS_HINTS = re.compile(
    r"\b(US|USA|Bay Area|Silicon Valley|Seattle|New York|London|Europe|Canada|Singapore|NG|New Grad|OPT|H1B|Blind|LeetCode Discuss|intern interview rejection|inference engineer)\b|北美|美国|硅谷|海外|新加坡|英国|欧洲|润美|一亩三分地",
    re.I,
)
CN_MAINLAND_HINTS = re.compile(
    r"中国大陆|北京|上海|深圳|杭州|广州|成都|南京|武汉|西安|大厂|字节|腾讯|阿里|美团|百度|华为|京东|小红书|快手|拼多多|商汤|智谱|月之暗面|DeepSeek|MiniMax|阶跃|面壁|秋招|春招|暑期实习|日常实习|牛客|脉脉|知乎|一面|二面|三面|HR面|泡池子|开奖|总包",
    re.I,
)
CAREER_HINTS = re.compile(
    r"面经|实习|秋招|春招|校招|社招|一面|二面|三面|拒信|被拒|挂了|零面试|简历|HC|offer|薪资|内推|笔试|面试|求职|转正|泡池子|开奖|暑期|日常实习",
    re.I,
)
FRONTIER_HINTS = re.compile(
    r"vLLM|SGLang|FlashAttention|Triton|CUDA|PTX|CUTLASS|(?-i:\bCuTe\b)|GPU MODE|benchmark|release|v\d+\.\d+|arxiv|paper|kernel|quantization|FP8|FP4|WGMMA|TMA|"
    r"Agent\s*Infra|Agent\s*Runtime|AI\s*Runtime|Inference\s*Runtime|AI\s*Systems|GPU\s*Schedul|KV\s*Cache|KV\s*Offload|"
    r"LMCache|Mooncake|Dynamo|AIBrix|SkyPilot|E2B|Firecracker|MicroVM|OpenHands|Sandbox|Orchestrat|Model\s*Routing|"
    r"MCP|Nsight|PagedAttention|RadixAttention|Continuous\s*Batching|Speculative|DeepEP|MoE|(?-i:\bMLA\b)|postmortem|profiling|Roofline|"
    r"推理优化|大模型推理|算子|显存优化|投机解码|量化|论文|开源|实测|源码|运行时|资源调度|并发执行|多智能体|沙箱|性能归因|内存回收",
    re.I,
)
LIFESTYLE_NOISE_HINTS = re.compile(
    r"穿搭|美妆|护肤|探店|美食|烘焙|旅游攻略|民宿|别墅|轰趴|减肥食谱|情感|恋爱|相亲|萌宠|猫咪|狗狗|娱乐圈|追星|搞笑段子|日常vlog|打卡景点|好物分享|平价替代",
    re.I,
)
REPOST_HINTS = re.compile(r"(转载|搬运|转自|来源[:：]|汇总整理自)", re.I)

# 用于话题记忆库（topic_memory）的细分技术点、考点与招聘动态词典
TOPIC_TAG_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("CUDA 算子与底层", re.compile(r"\bCUDA\b|warp\s*reduction|shared\s*memory|bank\s*conflict|PTX|GPU\s*Kernel", re.I)),
    ("Triton 编程", re.compile(r"\bTriton\b|triton\s*softmax|tl\.dot|cuTile|tilelang", re.I)),
    ("CUTLASS/CuTe/TMA", re.compile(r"\bCUTLASS\b|(?-i:\bCuTe\b)|\bWGMMA\b|\bTMA\b|Blackwell|Hopper", re.I)),
    ("FlashAttention", re.compile(r"FlashAttention|FlashDecoding|FlashMLA|在线\s*softmax", re.I)),
    ("vLLM 与 PagedAttention", re.compile(r"\bvLLM\b|PagedAttention|连续批处理|Continuous\s*Batching", re.I)),
    ("SGLang 与 RadixAttention", re.compile(r"\bSGLang\b|RadixAttention|Prefix\s*Caching", re.I)),
    ("量化与低精度推理", re.compile(r"\bFP8\b|\bFP4\b|\bINT4\b|\bAWQ\b|\bGPTQ\b|量化推理|KV\s*cache\s*量化", re.I)),
    ("投机解码", re.compile(r"投机解码|Speculative\s*Decoding|EAGLE|Medusa|MTP", re.I)),
    ("Nsight 与性能分析", re.compile(r"\bNsight\b|\bNCU\b|\bNSYS\b|Roofline|瓶颈定位|profiling", re.I)),
    ("通信与并行(NCCL/EP/PD)", re.compile(r"\bNCCL\b|NVSHMEM|DeepEP|PD分离|Prefill.?Decode|张量并行|专家并行|MoE", re.I)),
    ("Agent Infra 与工程", re.compile(r"Agent\s*Infra|Agent\s*Runtime|AI\s*Runtime|\bMCP\b|沙箱|Sandbox|MicroVM|Firecracker|E2B|OpenHands|Context\s*Engineering|Tool\s*Use|Coding\s*Agent|Harness|Orchestrat", re.I)),
    ("AI Infra 实习面经", re.compile(r"(AI\s*Infra|推理|算子|CUDA|Kernel).{0,16}(面经|一面|二面|实习|挂|拒)|面经.{0,16}(CUDA|Triton|vLLM|推理)", re.I)),
    ("招聘 HC 与开奖动态", re.compile(r"(招聘\s*HC|\bHC\b|缩招|扩招|开奖|总包|Offer\s*对比|泡池子|零面试|简历挂)", re.I)),
    ("手写算子考点", re.compile(r"(手写|现场写).{0,12}(CUDA|Triton|softmax|GEMM|reduce|算子|FlashAttention)", re.I)),
]


def normalize_url(url: str) -> str:
    """移除普通锚点与常见追踪参数，保留 SPA Hash 路由（如 #/...）和干净 URL。"""
    if not url:
        return ""
    parts = urlsplit(url.strip())
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    keep_spa_fragment = parts.fragment.startswith("/")
    path = (parts.path or "/") if keep_spa_fragment else (parts.path.rstrip("/") or "/")
    fragment = parts.fragment if keep_spa_fragment else ""
    if any(host in netloc for host in ("xiaohongshu.com", "zhihu.com")):
        query = ""
    else:
        kept = [
            seg
            for seg in parts.query.split("&")
            if seg and not seg.lower().startswith(("utm_", "spm=", "fbclid=", "gclid=", "xsec_"))
        ]
        query = "&".join(kept)
    return urlunsplit((scheme, netloc, path, query, fragment))


def make_source_key(platform: str, post_id: str | None, canonical_url: str = "") -> tuple[str, str]:
    """生成稳定主键 platform:post_id；缺失 post_id 时基于规范化 URL 哈希兜底。"""
    plat = (platform or "unknown").strip().lower()
    pid = (post_id or "").strip()
    if not pid:
        norm = normalize_url(canonical_url)
        digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
        pid = f"url_{digest}"
    return f"{plat}:{pid}", pid


def build_search_url(platform: str, title: str) -> str:
    """生成平台备用标题搜索链接，用于直链 404 时人工或程序降级找回。"""
    clean_title = re.sub(r"[\U00010000-\U0010ffff]", "", (title or "").strip()).strip()
    if not clean_title:
        return ""
    q = quote(clean_title)
    plat = (platform or "").lower()
    if plat == "xiaohongshu":
        return f"https://www.xiaohongshu.com/search_result?keyword={q}&source=web_explore_feed&type=0"
    if plat == "zhihu":
        return f"https://www.zhihu.com/search?type=content&q={q}"
    return ""


def _match_terms(text: str, terms: list[str]) -> list[str]:
    low = text.lower()
    return [t for t in terms if t and t.lower() in low]


def career_allows_overseas(effective_profile: dict[str, Any]) -> bool:
    """检查生效偏好中的就业线是否包含海外；若仅中国大陆，返回 False。"""
    regions = effective_profile.get("lanes", {}).get("career", {}).get("regions", []) or []
    if not regions:
        return True
    joined = " ".join(str(r) for r in regions)
    if "仅中国大陆" in joined or "不看海外" in joined:
        return False
    return "海外" in joined


_TOPIC_CACHE: dict[str, list[tuple[str, re.Pattern[str]]]] = {}


def load_topic_patterns(topics_path: str | Path | None = None) -> list[tuple[str, re.Pattern[str]]]:
    """优先从可配置 JSON 词典热加载细分话题正则，不存在时回退内置词典。"""
    if topics_path:
        key = str(Path(topics_path).resolve(strict=False))
        if key in _TOPIC_CACHE:
            return _TOPIC_CACHE[key]
        p = Path(topics_path)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            compiled: list[tuple[str, re.Pattern[str]]] = []
            for row in data.get("topics", []):
                tag = str(row.get("tag") or "").strip()
                pat = str(row.get("pattern") or "").strip()
                if tag and pat:
                    compiled.append((tag, re.compile(pat, re.I)))
            if compiled:
                _TOPIC_CACHE[key] = compiled
                return compiled
    return TOPIC_TAG_PATTERNS


def extract_topic_tags(
    item: CollectedItem,
    *,
    topics_path: str | Path | None = None,
) -> list[str]:
    """从标题、正文与评论预览中提取细分话题/考点标签，用于历史新旧对比。"""
    comment_texts = " ".join(str(c.get("text") or "") for c in item.comments_preview[:10])
    corpus = "\n".join(filter(None, [item.title, item.summary, item.text[:2500], comment_texts]))
    tags: list[str] = list(item.topic_tags)
    for label, pattern in load_topic_patterns(topics_path):
        if pattern.search(corpus) and label not in tags:
            tags.append(label)
    return tags


def is_feed_card_promising(card: dict[str, Any], effective_profile: dict[str, Any]) -> tuple[bool, str]:
    """首页推荐流漏斗初筛：在点进正文前用纯本地规则滤掉无关生活帖、强广告和海外求职。"""
    title = str(card.get("title") or "").strip()
    excerpt = str(card.get("excerpt") or "").strip()
    author = str(card.get("author") or "").strip()
    corpus = f"{title}\n{excerpt}\n{author}"

    exclude_terms: list[str] = effective_profile.get("exclude", []) or []
    if _match_terms(corpus, exclude_terms):
        return False, "命中排除词"

    for label, pattern in STRONG_AD_PATTERNS:
        if pattern.search(corpus):
            return False, f"强推广信号({label})"

    lanes_cfg: dict[str, Any] = effective_profile.get("lanes", {})
    all_terms: list[str] = []
    for lane_name in ("career", "frontier"):
        lc = lanes_cfg.get(lane_name, {})
        if lc.get("enabled", True):
            all_terms.extend(lc.get("terms", []))

    term_hits = _match_terms(corpus, all_terms)
    career_hit = bool(CAREER_HINTS.search(corpus))
    frontier_hit = bool(FRONTIER_HINTS.search(corpus))

    # 纯生活娱乐噪声且未命中任何技术/求职词 -> 直接淘汰，绝不点进详情页
    if LIFESTYLE_NOISE_HINTS.search(corpus) and not (term_hits or career_hit or frontier_hit):
        return False, "生活娱乐噪音"

    # 若不看海外实习，提前筛掉纯海外求职帖
    if not career_allows_overseas(effective_profile):
        if career_hit and OVERSEAS_HINTS.search(corpus) and not CN_MAINLAND_HINTS.search(corpus):
            return False, "海外求职已排除"

    if term_hits or frontier_hit:
        return True, f"命中核心主题({','.join(term_hits[:3]) or '技术前沿'})"
    if career_hit and (CN_MAINLAND_HINTS.search(corpus) or re.search(r"算法|后端|系统|开发|大模型|AI|芯片|研发|实习|面经", corpus, re.I)):
        return True, "命中求职面经线索"

    return False, "与当前关注方向弱相关"


def screen_item(
    item: CollectedItem,
    effective_profile: dict[str, Any],
    *,
    topics_path: str | Path | None = None,
) -> CollectedItem:
    """按生效偏好与审核指南执行纯本地分 lane、仅国内过滤、话题提取与商业信号初标。"""
    comment_texts = " ".join(str(c.get("text") or "") for c in item.comments_preview[:10])
    corpus = "\n".join(filter(None, [item.title, item.summary, item.text, item.author, comment_texts]))
    lanes_cfg: dict[str, Any] = effective_profile.get("lanes", {})
    exclude_terms: list[str] = effective_profile.get("exclude", []) or []
    muted_sources: list[str] = effective_profile.get("muted_sources", []) or []

    clean_url = normalize_url(item.canonical_url)
    if clean_url:
        item.canonical_url = clean_url
    source_key, post_id = make_source_key(item.platform, item.post_id, item.canonical_url)
    item.source_key = source_key
    item.post_id = post_id
    if not item.search_url:
        item.search_url = build_search_url(item.platform, item.title)

    if item.source_id in muted_sources or item.author_key in muted_sources or item.platform in muted_sources:
        item.is_relevant = False
    elif _match_terms(corpus, exclude_terms):
        item.is_relevant = False

    if item.lane in ("", "unclassified"):
        career_cfg = lanes_cfg.get("career", {})
        frontier_cfg = lanes_cfg.get("frontier", {})
        career_score = 0
        frontier_score = 0
        if career_cfg.get("enabled", True):
            career_score += len(_match_terms(corpus, career_cfg.get("terms", [])))
            if CAREER_HINTS.search(corpus):
                career_score += 3
        if frontier_cfg.get("enabled", True):
            frontier_score += len(_match_terms(corpus, frontier_cfg.get("terms", [])))
            if FRONTIER_HINTS.search(corpus):
                frontier_score += 2
            if item.platform in (
                "github",
                "arxiv",
                "rss",
                "gpumode",
                "hackernews",
                "google_news",
                "reddit",
                "qbitai",
                "infoq",
                "oschina",
                "ithome",
            ):
                frontier_score += 2
        if career_score == 0 and frontier_score == 0:
            item.lane = "unclassified"
            item.is_relevant = False
        elif career_score >= frontier_score:
            item.lane = "career"
        else:
            item.lane = "frontier"

    if item.region in ("", "unknown"):
        if OVERSEAS_HINTS.search(corpus) and not CN_MAINLAND_HINTS.search(corpus):
            item.region = "overseas"
        elif CN_MAINLAND_HINTS.search(corpus) or item.platform in (
            "xiaohongshu",
            "zhihu",
            "nowcoder",
            "maimai",
            "v2ex",
            "bilibili",
            "juejin",
            "xiaohongshu_campus",
            "kuaishou_campus",
            "tencent_campus",
            "tencent_careers",
            "meituan_campus",
            "qbitai",
            "infoq",
            "oschina",
            "ithome",
        ):
            item.region = "cn_mainland"
        else:
            item.region = "global"

    # 若就业线明确设为仅中国大陆，则自动排除海外求职样本（技术前沿线仍保留全球开源/论文）
    if item.lane == "career" and item.region == "overseas" and not career_allows_overseas(effective_profile):
        item.is_relevant = False
        if "海外求职已按偏好排除" not in item.notes:
            item.notes = (item.notes + "；海外求职已按偏好排除").strip("；")

    existing_signals = list(item.ad_signals)
    strong_hit = False
    soft_hit = False
    for label, pattern in STRONG_AD_PATTERNS:
        if pattern.search(corpus):
            strong_hit = True
            if label not in existing_signals:
                existing_signals.append(label)
    for label, pattern in SOFT_PROMO_PATTERNS:
        if pattern.search(corpus):
            soft_hit = True
            if label not in existing_signals:
                existing_signals.append(label)
    item.ad_signals = existing_signals

    if REPOST_HINTS.search(corpus):
        item.is_repost = True
        item.is_original = False

    if strong_hit or item.review_status == "ad_flagged":
        item.review_status = "ad_flagged"
        if item.evidence_type == "unknown":
            item.evidence_type = "promo"
    elif soft_hit or item.truncated:
        item.review_status = "needs_llm_review"
    elif item.platform in (
        "github",
        "arxiv",
        "xiaohongshu_campus",
        "kuaishou_campus",
        "tencent_campus",
        "tencent_careers",
        "meituan_campus",
    ) or (item.lane == "frontier" and not existing_signals):
        item.review_status = "clear_pass"
        if item.evidence_type == "unknown" and (
            (item.platform == "github" and not item.source_id.startswith("trend:"))
            or item.platform in (
                "xiaohongshu_campus",
                "kuaishou_campus",
                "tencent_campus",
                "tencent_careers",
                "meituan_campus",
            )
        ):
            item.evidence_type = "official"
    else:
        item.review_status = "needs_llm_review"

    item.topic_tags = extract_topic_tags(item, topics_path=topics_path)
    return item
