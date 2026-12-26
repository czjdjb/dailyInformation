"""纯 Python 确定性排序、跨源交叉印证聚簇、时间衰减、跨天去重与 NewsBlur 式反馈加权（0 模型消耗）。"""

from __future__ import annotations

import datetime as dt
import hashlib
import math
import re
from typing import Any

from .models import CollectedItem

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))

_ARXIV_ID_RE = re.compile(r"\b(\d{4}\.\d{4,5})(?:v\d+)?\b")
_GH_REPO_RE = re.compile(r"github\.com/([a-z0-9_.-]+/[a-z0-9_.-]+)(?:/releases/tag/([^/?#]+))?", re.I)
_AUTO_BUILD_RE = re.compile(r"\bnightly\b|\.dev\d{6,}\b|^\[llama\.cpp\]\s*b\d{4,}\b", re.I)
_EN_TOKEN_RE = re.compile(r"[a-z][a-z0-9_.+-]{1,28}", re.I)
_ZH_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

_EN_STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "into",
    "over",
    "under",
    "about",
    "using",
    "based",
    "via",
    "how",
    "why",
    "what",
    "when",
    "new",
    "open",
    "source",
    "release",
    "releases",
    "update",
    "github",
    "trending",
    "stars",
    "today",
    "week",
    "month",
    "paper",
    "blog",
    "post",
    "news",
    "report",
    "video",
    "show",
    "ask",
    "hn",
    "pre",
}
_ZH_STOPWORDS = {
    "发布",
    "最新",
    "今天",
    "分享",
    "总结",
    "开源",
    "全面",
    "正式",
    "推出",
    "支持",
    "实现",
    "基于",
    "如何",
    "为什么",
    "我们",
    "一个",
    "可以",
    "使用",
    "技术",
    "方案",
}


def _extract_exact_anchors(item: CollectedItem) -> set[str]:
    anchors: set[str] = set()
    if item.canonical_url:
        anchors.add(f"url:{item.canonical_url.lower()}")
    blob = f"{item.title} {item.canonical_url} {item.summary}"
    for m in _ARXIV_ID_RE.findall(blob):
        anchors.add(f"arxiv:{m}")
    for repo, tag in _GH_REPO_RE.findall(blob):
        repo_low = repo.lower().rstrip(".")
        if tag:
            anchors.add(f"gh:{repo_low}@{tag.lower()}")
        else:
            anchors.add(f"gh:{repo_low}")
    return anchors


def _extract_event_tokens(item: CollectedItem) -> set[str]:
    tokens: set[str] = set()
    clean_title = re.sub(r"^\[GitHub Trending\]\s*", "", item.title or "", flags=re.I)
    clean_title = re.sub(r"\(\+[\d,]+\s+stars[^)]*\)", "", clean_title, flags=re.I)
    for tok in _EN_TOKEN_RE.findall(clean_title.lower()):
        t = tok.strip("._+-")
        if len(t) >= 2 and t not in _EN_STOPWORDS:
            tokens.add(t)
    for run in _ZH_RUN_RE.findall(clean_title):
        if len(run) <= 4:
            if run not in _ZH_STOPWORDS:
                tokens.add(run)
        else:
            for i in range(len(run) - 1):
                bg = run[i : i + 2]
                if bg not in _ZH_STOPWORDS:
                    tokens.add(bg)
    return tokens


def _should_cluster(a: CollectedItem, b: CollectedItem, anchors: dict[str, set[str]], tokens: dict[str, set[str]]) -> bool:
    # 严守红线 1：官方招聘官网的不同职位 JD 绝不误合并（仅同链接合并）
    if a.discovery_mode == "job_board" or b.discovery_mode == "job_board":
        return bool(a.canonical_url) and a.canonical_url == b.canonical_url

    # 严守红线 2：国内就业/面经线的不同链接文章绝不按标题相似度误合并（防止不同公司面经被并成次要回声）
    if a.lane == "career" and b.lane == "career":
        return bool(a.canonical_url) and a.canonical_url == b.canonical_url

    anc_a = anchors[a.source_key]
    anc_b = anchors[b.source_key]
    if anc_a & anc_b:
        return True

    tok_a = tokens[a.source_key]
    tok_b = tokens[b.source_key]
    if not tok_a or not tok_b:
        return False
    shared = tok_a & tok_b
    if len(shared) < 2:
        return False
    union_len = len(tok_a | tok_b)
    jaccard = len(shared) / union_len if union_len else 0.0
    if jaccard >= 0.42:
        return True
    # 若一方标题较短但高度被另一方包含（如英文 Release 标题与中文媒体快讯含相同项目+版本号）
    min_len = min(len(tok_a), len(tok_b))
    if min_len >= 2 and (len(shared) / min_len) >= 0.70 and len(shared) >= 2:
        return True
    return False


def _parse_iso_dt(raw: str | None) -> dt.datetime | None:
    if not raw:
        return None
    try:
        d = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=SHANGHAI_TZ)
        return d.astimezone(SHANGHAI_TZ)
    except ValueError:
        return None


def _base_score(
    item: CollectedItem,
    *,
    run_date: str,
    ref_dt: dt.datetime,
    feedback_weights: dict[tuple[str, str], float],
    watched_authors: dict[str, str],
    half_life_hours: float = 36.0,
) -> tuple[float, list[str]]:
    if not item.is_relevant or item.review_status == "ad_flagged":
        return -100.0, ["已过滤(广告/不相关)"]

    score = 1.0
    reasons: list[str] = []

    if item.evidence_type in ("firsthand", "official"):
        score += 1.2
        reasons.append(f"一手/官方({item.evidence_type})+1.2")
    if item.review_status == "clear_pass":
        score += 0.6
    if item.comments_preview:
        score += 1.2
        reasons.append(f"含评论预览({len(item.comments_preview)}条)+1.2")
    if item.discovery_mode == "feed":
        score += 0.5
        reasons.append("推荐流/趋势发现+0.5")
    if item.ad_signals and item.review_status != "clear_pass":
        score -= 1.5
        reasons.append(f"含引流/软广信号({','.join(item.ad_signals[:2])})-1.5")
    if item.platform == "github" and _AUTO_BUILD_RE.search(item.title or ""):
        score -= 1.8
        reasons.append("自动构建快照-1.8")

    if item.novelty_status == "NEW":
        if item.topic_tags:
            score += 1.8
            reasons.append("首次发现新话题+1.8")
        else:
            score += 0.4
            reasons.append("首次出现(未归类标签)+0.4")
    elif item.novelty_status == "RESURFACED":
        score += 1.5
        reasons.append("久违重提+1.5")
    elif item.novelty_status == "ONGOING":
        score += 0.2

    # 时间衰减（指数半衰期，默认 36 小时）
    item_dt = _parse_iso_dt(item.published_at) or _parse_iso_dt(item.captured_at) or ref_dt
    age_hours = max(0.0, (ref_dt - item_dt).total_seconds() / 3600.0)
    recency = 2.0 * (0.5 ** (age_hours / max(1.0, half_life_hours)))
    score += recency
    reasons.append(f"时效+{recency:.2f}")

    # 社区互动热度（HN points / GitHub stars / B站赞 / V2EX回复）
    cs = item.comment_status or {}
    points = max(0, int(cs.get("points") or 0))
    reported = max(0, int(cs.get("reported") or 0))
    engage_raw = points + 2 * reported
    if engage_raw > 0:
        eng_boost = min(1.5, math.log1p(engage_raw) * 0.25)
        score += eng_boost
        reasons.append(f"热度+{eng_boost:.2f}")

    # TrendRadar 跨天去重降权：若首次入库日期早于当日，降权防霸屏
    if item.first_seen_at and len(item.first_seen_at) >= 10 and item.first_seen_at[:10] < run_date:
        score -= 3.0
        reasons.append(f"跨天已见({item.first_seen_at[:10]})-3.0")

    # 本地作者观察池权重
    if item.author_key and item.author_key in watched_authors:
        tier = watched_authors[item.author_key]
        if tier == "long_term":
            score += 2.0
            reasons.append("长期池作者+2.0")
        elif tier == "temp_watch":
            score += 1.0
            reasons.append("90天观察作者+1.0")
        elif tier == "muted":
            score -= 20.0
            reasons.append("本地屏蔽作者-20.0")

    # NewsBlur 式个人反馈权重（仅来自本地 SQLite feedback_weights，不修改 profile.json）
    if feedback_weights:
        fb_delta = 0.0
        if item.author_key and ("author", item.author_key) in feedback_weights:
            aw = feedback_weights[("author", item.author_key)]
            fb_delta += aw
        if ("platform", item.platform) in feedback_weights:
            fb_delta += feedback_weights[("platform", item.platform)]
        topic_sum = sum(feedback_weights.get(("topic", t), 0.0) for t in item.topic_tags)
        topic_clamped = max(-2.5, min(2.5, topic_sum))
        fb_delta += topic_clamped

        corpus_low = f"{item.title} {item.summary}".lower()
        kw_sum = 0.0
        for (ttype, tval), w in feedback_weights.items():
            if ttype == "keyword" and tval and tval.lower() in corpus_low:
                kw_sum += w
        fb_delta += max(-2.5, min(2.5, kw_sum))

        if abs(fb_delta) >= 0.01:
            score += fb_delta
            sign = "+" if fb_delta > 0 else ""
            reasons.append(f"反馈加权{sign}{fb_delta:.2f}")

    return score, reasons


def cluster_and_rank_items(
    items: list[CollectedItem],
    *,
    run_date: str,
    reference_time: str | None = None,
    feedback_weights: dict[tuple[str, str], float] | None = None,
    watched_authors: dict[str, str] | None = None,
    half_life_hours: float = 36.0,
) -> list[CollectedItem]:
    """执行跨源事件聚簇、多平台交叉印证加分、时间衰减、跨天降权与个人反馈排序。"""
    if not items:
        return []

    ref_dt = _parse_iso_dt(reference_time) or dt.datetime.fromisoformat(f"{run_date}T23:59:59+08:00")
    fb = feedback_weights or {}
    watches = watched_authors or {}

    base_scores: dict[str, float] = {}
    base_reasons: dict[str, list[str]] = {}
    anchors: dict[str, set[str]] = {}
    tokens: dict[str, set[str]] = {}

    valid_items: list[CollectedItem] = []
    for it in items:
        sc, rs = _base_score(
            it,
            run_date=run_date,
            ref_dt=ref_dt,
            feedback_weights=fb,
            watched_authors=watches,
            half_life_hours=half_life_hours,
        )
        base_scores[it.source_key] = sc
        base_reasons[it.source_key] = rs
        if it.is_relevant and it.review_status != "ad_flagged":
            valid_items.append(it)
            anchors[it.source_key] = _extract_exact_anchors(it)
            tokens[it.source_key] = _extract_event_tokens(it)
        else:
            it.rank_score = round(sc, 2)
            it.cluster_id = ""
            it.corroboration_count = 1
            it.cluster_role = "primary"
            it.score_reasons = rs

    # Union-Find 聚簇
    parent: dict[str, str] = {it.source_key: it.source_key for it in valid_items}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: str, y: str) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    n = len(valid_items)
    for i in range(n):
        for j in range(i + 1, n):
            if _should_cluster(valid_items[i], valid_items[j], anchors, tokens):
                union(valid_items[i].source_key, valid_items[j].source_key)

    clusters: dict[str, list[CollectedItem]] = {}
    for it in valid_items:
        clusters.setdefault(find(it.source_key), []).append(it)

    for members in clusters.values():
        # 按基础分 + 内容丰富度选出主代表条目
        members.sort(
            key=lambda x: (
                base_scores[x.source_key],
                len(x.comments_preview),
                len(x.text),
                x.source_key,
            ),
            reverse=True,
        )
        primary = members[0]
        clu_id = "clu_" + hashlib.sha256(primary.source_key.encode("utf-8")).hexdigest()[:10]
        distinct_platforms = len({m.platform for m in members})
        corrob = max(1, distinct_platforms)

        for idx, member in enumerate(members):
            sc = base_scores[member.source_key]
            rs = list(base_reasons[member.source_key])
            member.cluster_id = clu_id
            member.corroboration_count = corrob
            if idx == 0:
                member.cluster_role = "primary"
                if corrob >= 2:
                    bonus = 1.5 * min(corrob - 1, 3)
                    sc += bonus
                    plats = "/".join(sorted({m.platform for m in members}))
                    rs.append(f"多源交叉印证({corrob}平台:{plats})+{bonus:.1f}")
            else:
                member.cluster_role = "secondary"
                sc -= 2.0
                rs.append(f"同事件次要回声(主条目:{primary.source_key})-2.0")
            member.rank_score = round(sc, 2)
            member.score_reasons = rs

    items.sort(
        key=lambda x: (
            1 if (x.is_relevant and x.review_status != "ad_flagged") else 0,
            x.rank_score,
            x.first_seen_at or "",
            x.source_key,
        ),
        reverse=True,
    )
    return items
