"""Google News 公开只读 RSS 适配器（Horizon 扩展）：中英双语行业与技术前沿追踪，0 API Key。"""

from __future__ import annotations

import datetime as dt
import email.utils
import html
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Callable

from ..models import CollectedItem, SourceRunResult
from ..rules import make_source_key, normalize_url
from .base import RunContext, SourceAdapter
from .rss_adapter import FRONTIER_KEYWORD_RE

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))

DEFAULT_GNEWS_SPECS: list[dict[str, str]] = [
    {
        "name": "cn_ai_infra",
        "query": '("AI Infra" OR "Agent Runtime" OR CUDA OR vLLM OR SGLang OR 大模型推理 OR 沙箱 OR 算力调度) when:7d',
        "hl": "zh-CN",
        "gl": "CN",
        "ceid": "CN:zh-Hans",
        "region": "cn_mainland",
    },
    {
        "name": "en_gpu_frontier",
        "query": '("Agent Runtime" OR "GPU scheduling" OR "KV cache" OR "GPU kernel" OR FlashAttention OR vLLM OR SGLang) when:7d',
        "hl": "en-US",
        "gl": "US",
        "ceid": "US:en",
        "region": "global",
    },
]

_OVERSEAS_CAREER_NOISE = re.compile(
    r"\b(hiring|job opening|salary|internships? in (us|usa|uk|europe|singapore))\b",
    re.I,
)


def _clean_text(raw: str | None) -> str:
    if not raw:
        return ""
    txt = html.unescape(raw)
    txt = re.sub(r"<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _parse_pubdate(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(raw.strip())
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(SHANGHAI_TZ).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return None


def parse_google_news_rss(
    xml_text: str,
    *,
    spec_name: str,
    region: str,
    captured_at: str,
    win_start: dt.datetime,
    max_items: int = 15,
) -> list[CollectedItem]:
    """解析 Google News RSS XML，剥离末尾媒体后缀并执行强相关与非海外求职过滤。"""
    root = ET.fromstring(xml_text)
    entries = root.findall(".//item")
    items: list[CollectedItem] = []

    for el in entries[: max_items * 2]:
        raw_title = _clean_text(el.findtext("title"))
        link = normalize_url((el.findtext("link") or "").strip())
        guid = (el.findtext("guid") or "").strip()
        pub_raw = (el.findtext("pubDate") or "").strip()
        desc = _clean_text(el.findtext("description"))
        source_el = el.find("source")
        publisher = _clean_text(source_el.text if source_el is not None else "")
        publisher_url = (source_el.attrib.get("url") if source_el is not None else "") or ""

        if not raw_title or not link:
            continue

        pub_iso = _parse_pubdate(pub_raw)
        if pub_iso:
            pub_dt = dt.datetime.fromisoformat(pub_iso)
            if pub_dt < win_start:
                continue

        # 去掉 Google News 标题末尾自动附带的 " - 媒体名"
        title = raw_title
        if publisher and title.endswith(f" - {publisher}"):
            title = title[: -(len(publisher) + 3)].strip()

        blob = f"{title}\n{desc[:600]}"
        if not FRONTIER_KEYWORD_RE.search(blob):
            continue
        if region == "global" and _OVERSEAS_CAREER_NOISE.search(blob):
            continue

        source_key, post_id = make_source_key("google_news", guid[:48] if guid else None, link)
        items.append(
            CollectedItem(
                source_key=source_key,
                platform="google_news",
                post_id=post_id,
                lane="frontier",
                region=region,
                title=title,
                author=publisher or "Google News",
                author_id=re.sub(r"\W+", "_", (publisher or "gnews").lower()).strip("_")[:40],
                author_url=normalize_url(publisher_url),
                canonical_url=link,
                direct_status="ok",
                published_display=pub_iso[:10] if pub_iso else pub_raw[:16] or None,
                published_at=pub_iso,
                captured_at=captured_at,
                text=(desc or title)[:3000],
                summary=(desc or title)[:280],
                discovery_mode="search",
                source_id=f"gnews:{spec_name}",
            )
        )
        if len(items) >= max_items:
            break
    return items


class GoogleNewsRssAdapter(SourceAdapter):
    """Google News 公开 RSS 检索适配器（0 API Key、纯标准库）。"""

    source_kind = "public"

    def __init__(
        self,
        *,
        queries: list[dict[str, Any]] | None = None,
        fetcher: Callable[[str, int], str] | None = None,
        timeout_seconds: int = 12,
        lookback_hours_override: int | None = 72,
        max_items_per_query: int = 12,
    ) -> None:
        self._queries = queries or [dict(q) for q in DEFAULT_GNEWS_SPECS]
        self._fetcher = fetcher or self._default_fetch
        self._timeout = timeout_seconds
        self._lookback_hours_override = lookback_hours_override
        self._max_items = max(3, min(30, max_items_per_query))

    @staticmethod
    def _default_fetch(url: str, timeout: int) -> str:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 personal-intel-collector/0.3 (readonly-gnews)",
                "Accept": "application/rss+xml, application/xml, text/xml",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")

    def fetch(self, ctx: RunContext) -> list[SourceRunResult]:
        if self._lookback_hours_override is not None:
            win_end = dt.datetime.fromisoformat(ctx.window_end)
            win_start = win_end - dt.timedelta(hours=self._lookback_hours_override)
        else:
            win_start = dt.datetime.fromisoformat(ctx.window_start)

        results: list[SourceRunResult] = []
        using_default_fetcher = self._fetcher == self._default_fetch
        for idx, spec in enumerate(self._queries):
            if using_default_fetcher and idx > 0:
                time.sleep(1.5)
            t0 = time.perf_counter()
            name = str(spec.get("name") or "default").strip()
            query = str(spec.get("query") or "").strip()
            hl = str(spec.get("hl") or "zh-CN")
            gl = str(spec.get("gl") or "CN")
            ceid = str(spec.get("ceid") or "CN:zh-Hans")
            region = str(spec.get("region") or ("cn_mainland" if gl.upper() == "CN" else "global"))
            source_id = f"gnews:{name}"
            if not query:
                continue

            params = urllib.parse.urlencode({"q": query, "hl": hl, "gl": gl, "ceid": ceid})
            url = f"https://news.google.com/rss/search?{params}"
            try:
                xml_text = self._fetcher(url, self._timeout)
                items = parse_google_news_rss(
                    xml_text,
                    spec_name=name,
                    region=region,
                    captured_at=ctx.captured_at,
                    win_start=win_start,
                    max_items=self._max_items,
                )
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="google_news",
                        status="ok" if items else "empty",
                        items=items,
                        fetched_count=len(items),
                        duration_ms=elapsed_ms,
                    )
                )
            except urllib.error.HTTPError as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                is_rate_limit = exc.code in (403, 429)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="google_news",
                        status="blocked" if is_rate_limit else "error",
                        error_code=f"rate_limited_{exc.code}" if is_rate_limit else f"http_{exc.code}",
                        error_detail=str(exc)[:240],
                        duration_ms=elapsed_ms,
                    )
                )
            except (urllib.error.URLError, TimeoutError, ET.ParseError, OSError, ValueError) as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="google_news",
                        status="error",
                        error_code=type(exc).__name__,
                        error_detail=str(exc)[:240],
                        duration_ms=elapsed_ms,
                    )
                )
        return results
