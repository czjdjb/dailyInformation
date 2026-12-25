"""纯本地清洗、主键生成、分 lane 与商业推广初筛规则（0 模型消耗）。"""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from .models import CollectedItem

# 强商业/推广特征（命中记录为广告证据，不静默捏造造假结论）
STRONG_AD_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("售课/训练营", re.compile(r"(训练营|保过班|保offer|付费课|领课|扫码报名|点击购课|限时优惠价|原价\d+)", re.I)),
    ("付费辅导/内推", re.compile(r"(付费内推|有偿内推|付费改简历|简历精修\s*\d+|一对一付费辅导)", re.I)),
    ("返佣/带货", re.compile(r"(返佣|佣金|优惠码|团购价|人均\d+.*别墅|轰趴馆)", re.I)),
]

# 弱/灰区引流信号（单独出现不足以定性造假，标记为灰区待审或结合历史判断）
SOFT_PROMO_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("引导私信", re.compile(r"(私信|dd|踢我|后台回复|评论区扣|vx|微信|加我领|主页联系方式)", re.I)),
    ("资料引流", re.compile(r"(免费领资料|打包发送|面试题库|八股文pdf)", re.I)),
]

OVERSEAS_HINTS = re.compile(
    r"\b(US|USA|Bay Area|Silicon Valley|Seattle|New York|London|Europe|Canada|Singapore|NG|New Grad|OPT|H1B|Blind|LeetCode Discuss|intern interview rejection|inference engineer)\b|北美|美国|硅谷|海外|新加坡|英国|欧洲",
    re.I,
)
CN_MAINLAND_HINTS = re.compile(
    r"中国大陆|北京|上海|深圳|杭州|广州|成都|大厂|秋招|春招|暑期实习|日常实习|牛客|脉脉|小红书|知乎|一面|二面|三面|HR面|泡池子|开奖|总包",
    re.I,
)
CAREER_HINTS = re.compile(
    r"面经|实习|秋招|春招|校招|社招|一面|二面|拒信|被拒|挂了|零面试|简历|HC|offer|薪资|内推|interview|rejection|intern|new grad|recruiting",
    re.I,
)
FRONTIER_HINTS = re.compile(
    r"vLLM|SGLang|FlashAttention|Triton|CUDA|PTX|CUTLASS|GPU MODE|benchmark|release|v\d+\.\d+|arxiv|paper|kernel|quantization|FP8|WGMMA|TMA|Agent Infra|postmortem|论文|开源|实测|源码",
    re.I,
)
REPOST_HINTS = re.compile(r"(转载|搬运|转自|来源[:：]|汇总整理自)", re.I)


def normalize_url(url: str) -> str:
    """移除 fragment 和常见追踪参数，保留干净 URL。"""
    if not url:
        return ""
    parts = urlsplit(url.strip())
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"
    # 对小红书/知乎直链去掉查询串；其他 URL 仅保留无追踪参数的查询串
    if any(host in netloc for host in ("xiaohongshu.com", "zhihu.com")):
        query = ""
    else:
        kept = [
            seg
            for seg in parts.query.split("&")
            if seg and not seg.lower().startswith(("utm_", "spm=", "fbclid=", "gclid=", "xsec_"))
        ]
        query = "&".join(kept)
    return urlunsplit((scheme, netloc, path, query, ""))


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


def screen_item(item: CollectedItem, effective_profile: dict[str, Any]) -> CollectedItem:
    """按生效偏好与审核指南执行纯本地分 lane、区域标记与商业信号初标。"""
    corpus = "\n".join(filter(None, [item.title, item.summary, item.text, item.author]))
    lanes_cfg: dict[str, Any] = effective_profile.get("lanes", {})
    exclude_terms: list[str] = effective_profile.get("exclude", []) or []
    muted_sources: list[str] = effective_profile.get("muted_sources", []) or []

    # 1. 补全稳定主键、干净链接与备用搜索链接
    clean_url = normalize_url(item.canonical_url)
    if clean_url:
        item.canonical_url = clean_url
    source_key, post_id = make_source_key(item.platform, item.post_id, item.canonical_url)
    item.source_key = source_key
    item.post_id = post_id
    if not item.search_url:
        item.search_url = build_search_url(item.platform, item.title)

    # 2. 检查屏蔽来源或排除词
    if item.source_id in muted_sources or item.author_key in muted_sources or item.platform in muted_sources:
        item.is_relevant = False
    elif _match_terms(corpus, exclude_terms):
        item.is_relevant = False

    # 3. 判定 lane（若适配器未强制指定，则结合生效配置 terms 与领域特征判定）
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
            if item.platform in ("github", "arxiv", "rss", "gpumode"):
                frontier_score += 2
        if career_score == 0 and frontier_score == 0:
            item.lane = "unclassified"
            item.is_relevant = False
        elif career_score >= frontier_score:
            item.lane = "career"
        else:
            item.lane = "frontier"

    # 4. 区域标记（国内优先、海外单列）
    if item.region in ("", "unknown"):
        if OVERSEAS_HINTS.search(corpus) and not CN_MAINLAND_HINTS.search(corpus):
            item.region = "overseas"
        elif CN_MAINLAND_HINTS.search(corpus) or item.platform in ("xiaohongshu", "zhihu", "nowcoder", "maimai"):
            item.region = "cn_mainland"
        else:
            item.region = "global"

    # 5. 商业风险与转载线索初标（合并已有证据，绝不覆盖外部已给的明确信号）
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

    # 6. 初审分流（保留已显式标记的 ad_flagged）
    if strong_hit or item.review_status == "ad_flagged":
        item.review_status = "ad_flagged"
        if item.evidence_type == "unknown":
            item.evidence_type = "promo"
    elif soft_hit or item.truncated:
        item.review_status = "needs_llm_review"
    elif item.platform in ("github", "arxiv") or (item.lane == "frontier" and not existing_signals):
        item.review_status = "clear_pass"
        if item.evidence_type == "unknown" and item.platform == "github":
            item.evidence_type = "official"
    else:
        # 社区面经类默认交给少量灰区核查或保留人工复核提示
        item.review_status = "needs_llm_review"

    return item
