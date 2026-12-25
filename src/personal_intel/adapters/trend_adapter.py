"""技术趋势适配器（TrendRadar 扩展）：纯标准库抓取 GitHub Trending（综合/Python/C++/CUDA）并关键词初筛。"""

from __future__ import annotations

import html
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from ..models import CollectedItem, SourceRunResult
from ..rules import make_source_key, normalize_url
from .base import RunContext, SourceAdapter
from .rss_adapter import FRONTIER_KEYWORD_RE

ARTICLE_RE = re.compile(r'<article[^>]*class="[^"]*Box-row[^"]*"[^>]*>(.*?)</article>', re.S | re.I)
REPO_HREF_RE = re.compile(r'<h2[^>]*>.*?href="(/[^/"]+/[^/"]+)"', re.S | re.I)
DESC_RE = re.compile(r'<p[^>]*class="[^"]*col-9[^"]*"[^>]*>(.*?)</p>', re.S | re.I)
LANG_RE = re.compile(r'itemprop="programmingLanguage"[^>]*>(.*?)</span>', re.S | re.I)
PERIOD_STARS_RE = re.compile(r"([\d,]+)\s+stars\s+(today|this week|this month)", re.I)

DEFAULT_TRENDING_TARGETS: list[dict[str, str]] = [
    {"name": "daily_all", "language": "", "since": "daily"},
    {"name": "daily_python", "language": "python", "since": "daily"},
    {"name": "daily_cpp", "language": "c++", "since": "daily"},
    {"name": "weekly_cuda", "language": "cuda", "since": "weekly"},
]


def _clean_html(raw: str | None) -> str:
    if not raw:
        return ""
    txt = html.unescape(raw)
    txt = re.sub(r"<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def parse_github_trending_html(
    html_text: str,
    *,
    target_name: str,
    language_filter: str,
    since: str,
    captured_at: str,
    require_keyword: bool = True,
) -> list[CollectedItem]:
    """解析 GitHub Trending 页面，提取高增速 AI Infra / GPU / CUDA / Agent 开源项目。"""
    items: list[CollectedItem] = []
    for block in ARTICLE_RE.findall(html_text):
        m_href = REPO_HREF_RE.search(block)
        if not m_href:
            continue
        repo_path = m_href.group(1).strip().strip("/")
        if repo_path.count("/") != 1:
            continue
        owner, repo_name = repo_path.split("/", 1)
        desc = _clean_html(DESC_RE.search(block).group(1) if DESC_RE.search(block) else "")
        lang = _clean_html(LANG_RE.search(block).group(1) if LANG_RE.search(block) else "")
        m_stars = PERIOD_STARS_RE.search(block)
        stars_delta = int(m_stars.group(1).replace(",", "")) if m_stars else 0
        stars_period = m_stars.group(2) if m_stars else since

        # CUDA 专属榜直接放行；综合/Python/C++ 榜必须命中 AI Infra/GPU/Agent 强关键词防灌水
        blob = f"{repo_path}\n{desc}\n{lang}"
        if require_keyword and language_filter.lower() != "cuda" and not FRONTIER_KEYWORD_RE.search(blob):
            continue

        canonical_url = normalize_url(f"https://github.com/{repo_path}")
        source_key, post_id = make_source_key("github", f"trending_{owner}_{repo_name}", canonical_url)
        star_label = f"+{stars_delta} stars ({stars_period})" if stars_delta else f"trending ({since})"
        lang_label = f"[{lang}] " if lang else ""
        title = f"[GitHub Trending] {repo_path} ({star_label})"
        summary = f"{lang_label}{desc or '热门开源仓库'}"

        items.append(
            CollectedItem(
                source_key=source_key,
                platform="github",
                post_id=post_id,
                lane="frontier",
                region="global",
                title=title,
                author=owner,
                author_id=owner.lower(),
                author_url=f"https://github.com/{owner}",
                canonical_url=canonical_url,
                direct_status="ok",
                published_display=captured_at[:10],
                published_at=captured_at,
                captured_at=captured_at,
                text=f"{repo_path}\n语言：{lang or '未标注'}\n热度：{star_label}\n简介：{desc}",
                summary=summary[:300],
                comment_status={"points": stars_delta, "period": stars_period, "stop_reason": "trending_card"},
                evidence_type="unknown",
                discovery_mode="rss",
                source_id=f"trend:github_{target_name}",
            )
        )
    return items


class GitHubTrendingAdapter(SourceAdapter):
    """GitHub Trending 公开只读适配器（0 API Key、0 浏览器、纯标准库）。"""

    source_kind = "public"

    def __init__(
        self,
        *,
        targets: list[dict[str, Any]] | None = None,
        fetcher: Callable[[str, int], str] | None = None,
        timeout_seconds: int = 12,
    ) -> None:
        self._targets = targets or [dict(t) for t in DEFAULT_TRENDING_TARGETS]
        self._fetcher = fetcher or self._default_fetch
        self._timeout = timeout_seconds

    @staticmethod
    def _default_fetch(url: str, timeout: int) -> str:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) personal-intel-collector/0.3",
                "Accept": "text/html,application/xhtml+xml",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")

    def fetch(self, ctx: RunContext) -> list[SourceRunResult]:
        results: list[SourceRunResult] = []
        seen_keys: set[str] = set()

        for target in self._targets:
            t0 = time.perf_counter()
            name = str(target.get("name") or "daily").strip()
            lang = str(target.get("language") or "").strip().lower()
            since = str(target.get("since") or "daily").strip().lower()
            source_id = f"trend:github_{name}"

            path = f"/{lang}" if lang else ""
            url = f"https://github.com/trending{path}?since={since}"
            try:
                raw_html = self._fetcher(url, self._timeout)
                parsed = parse_github_trending_html(
                    raw_html,
                    target_name=name,
                    language_filter=lang,
                    since=since,
                    captured_at=ctx.captured_at,
                )
                unique = []
                for it in parsed:
                    if it.source_key not in seen_keys:
                        seen_keys.add(it.source_key)
                        unique.append(it)
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="github",
                        status="ok" if unique else "empty",
                        items=unique,
                        fetched_count=len(unique),
                        duration_ms=elapsed_ms,
                    )
                )
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="github",
                        status="error",
                        error_code=type(exc).__name__,
                        error_detail=str(exc)[:240],
                        duration_ms=elapsed_ms,
                    )
                )
        return results
