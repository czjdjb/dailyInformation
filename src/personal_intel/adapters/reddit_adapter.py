"""Reddit 公开只读适配器（Horizon 扩展）：仅取技术前沿，严禁海外求职渗入，遇 403/429 立即优雅阻断。"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from typing import Callable

from ..models import CollectedItem, SourceRunResult
from ..rules import make_source_key, normalize_url
from .base import RunContext, SourceAdapter
from .rss_adapter import FRONTIER_KEYWORD_RE, FeedSpec, parse_feed_xml

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))

REDDIT_CAREER_EXCLUDE_RE = re.compile(
    r"\b(hiring|job\s+offer|interview|intern(ship)?|resume|career|salary|compensation|new\s*grad|phd\s+application|layoff)\b",
    re.I,
)


def parse_reddit_listing_json(
    raw_json: str,
    *,
    subreddit: str,
    captured_at: str,
    win_start: dt.datetime,
    min_score: int = 10,
) -> list[CollectedItem]:
    """解析 Reddit /r/<sub>/hot.json，仅保留高信噪比技术前沿帖，自动过滤所有海外求职内容。"""
    payload = json.loads(raw_json)
    children = (payload.get("data") or {}).get("children", []) if isinstance(payload, dict) else []
    items: list[CollectedItem] = []

    for child in children:
        data = child.get("data") if isinstance(child, dict) else None
        if not isinstance(data, dict) or data.get("stickied"):
            continue
        post_id_raw = str(data.get("name") or data.get("id") or "").strip()
        title = str(data.get("title") or "").strip()
        selftext = str(data.get("selftext") or "").strip()
        if not post_id_raw or not title:
            continue

        created_utc = data.get("created_utc")
        pub_iso: str | None = None
        if isinstance(created_utc, (int, float)) and created_utc > 0:
            pub_dt = dt.datetime.fromtimestamp(created_utc, tz=SHANGHAI_TZ)
            pub_iso = pub_dt.isoformat(timespec="seconds")
            if pub_dt < win_start:
                continue

        score = int(data.get("score") or 0)
        num_comments = int(data.get("num_comments") or 0)
        if score < min_score and num_comments < max(5, min_score // 2):
            continue

        blob = f"{title}\n{selftext[:1200]}"
        if REDDIT_CAREER_EXCLUDE_RE.search(blob):
            continue
        if not FRONTIER_KEYWORD_RE.search(blob):
            continue

        permalink = str(data.get("permalink") or "").strip()
        discussion_url = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else ""
        canonical_url = normalize_url(discussion_url or str(data.get("url") or ""))
        author = str(data.get("author") or "").strip()
        source_key, post_id = make_source_key("reddit", post_id_raw, canonical_url)

        items.append(
            CollectedItem(
                source_key=source_key,
                platform="reddit",
                post_id=post_id,
                lane="frontier",
                region="global",
                title=title,
                author=author,
                author_id=author,
                author_url=f"https://www.reddit.com/user/{author}" if author and author != "[deleted]" else "",
                canonical_url=canonical_url,
                direct_status="ok",
                published_display=pub_iso[:10] if pub_iso else None,
                published_at=pub_iso,
                captured_at=captured_at,
                text=(selftext or title)[:4000],
                summary=(f"r/{subreddit} {score} 赞 / {num_comments} 评 | " + (selftext[:220] or title))[:300],
                comment_status={"reported": num_comments, "points": score, "loaded": 0, "stop_reason": "list_only"},
                discovery_mode="rss",
                source_id=f"reddit:r/{subreddit}",
            )
        )
    return items


class RedditPublicAdapter(SourceAdapter):
    """Reddit 公开只读适配器：支持原生 JSON 或配置好的 RSSHub 路由，遇风控立刻停止绝不绕过。"""

    source_kind = "public"

    def __init__(
        self,
        *,
        subreddits: list[str] | None = None,
        fetcher: Callable[[str, int], str] | None = None,
        timeout_seconds: int = 10,
        lookback_hours_override: int | None = 72,
        min_score: int = 10,
        rsshub_base_url: str = "",
    ) -> None:
        self._subreddits = subreddits or ["LocalLLaMA", "CUDA", "MachineLearning"]
        self._fetcher = fetcher or self._default_fetch
        self._timeout = timeout_seconds
        self._lookback_hours_override = lookback_hours_override
        self._min_score = max(0, min_score)
        self._rsshub_base_url = (rsshub_base_url or "").strip().rstrip("/")

    @staticmethod
    def _default_fetch(url: str, timeout: int) -> str:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "windows:personal-intel-collector:v0.3 (readonly local reader)",
                "Accept": "application/json, application/xml, text/xml",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(1024 * 1024).decode("utf-8", errors="replace")

    def fetch(self, ctx: RunContext) -> list[SourceRunResult]:
        if self._lookback_hours_override is not None:
            win_end = dt.datetime.fromisoformat(ctx.window_end)
            win_start = win_end - dt.timedelta(hours=self._lookback_hours_override)
        else:
            win_start = dt.datetime.fromisoformat(ctx.window_start)

        results: list[SourceRunResult] = []
        for sub in self._subreddits:
            t0 = time.perf_counter()
            source_id = f"reddit:r/{sub}"
            use_rsshub = bool(self._rsshub_base_url)
            url = (
                f"{self._rsshub_base_url}/reddit/subreddit/{sub}"
                if use_rsshub
                else f"https://www.reddit.com/r/{sub}/hot.json?limit=25&raw_json=1"
            )
            try:
                raw = self._fetcher(url, self._timeout)
                stripped = raw.lstrip()
                if stripped.startswith("<!DOCTYPE html") or stripped.startswith("<html"):
                    elapsed_ms = int((time.perf_counter() - t0) * 1000)
                    results.append(
                        SourceRunResult(
                            source_id=source_id,
                            platform="reddit",
                            status="blocked",
                            error_code="reddit_html_interstitial",
                            error_detail="出口 IP 返回网页拦截页，已立即停止不重试",
                            duration_ms=elapsed_ms,
                        )
                    )
                    break

                if use_rsshub or stripped.startswith("<"):
                    feed = FeedSpec(
                        title=f"r/{sub}",
                        xml_url=f"https://www.reddit.com/r/{sub}/.rss",
                        html_url=f"https://www.reddit.com/r/{sub}/",
                        category="frontier",
                        filter_mode="keyword",
                    )
                    parsed_all = parse_feed_xml(raw, feed=feed, captured_at=ctx.captured_at, max_items=25)
                    items = []
                    for it in parsed_all:
                        if it.published_at and dt.datetime.fromisoformat(it.published_at) < win_start:
                            continue
                        blob = f"{it.title}\n{it.summary}\n{it.text[:800]}"
                        if REDDIT_CAREER_EXCLUDE_RE.search(blob) or not FRONTIER_KEYWORD_RE.search(blob):
                            continue
                        it.platform = "reddit"
                        it.lane = "frontier"
                        it.region = "global"
                        it.source_id = source_id
                        items.append(it)
                else:
                    items = parse_reddit_listing_json(
                        raw,
                        subreddit=sub,
                        captured_at=ctx.captured_at,
                        win_start=win_start,
                        min_score=self._min_score,
                    )

                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="reddit",
                        status="ok" if items else "empty",
                        items=items,
                        fetched_count=len(items),
                        duration_ms=elapsed_ms,
                    )
                )
            except urllib.error.HTTPError as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                blocked = exc.code in (403, 429)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="reddit",
                        status="blocked" if blocked else "error",
                        error_code=f"HTTP_{exc.code}",
                        error_detail=(
                            f"Reddit 返回 HTTP {exc.code}（当前出口 IP 受限），已停止后续子版请求"
                            if blocked
                            else str(exc)[:240]
                        ),
                        duration_ms=elapsed_ms,
                    )
                )
                if blocked:
                    break
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ET.ParseError, OSError, ValueError) as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="reddit",
                        status="error",
                        error_code=type(exc).__name__,
                        error_detail=str(exc)[:240],
                        duration_ms=elapsed_ms,
                    )
                )
        return results
