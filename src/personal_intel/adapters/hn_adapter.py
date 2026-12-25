"""Hacker News 公开只读适配器（Horizon 多平台扩展）：基于 Algolia 公开 JSON API，0 API Key、0 浏览器。"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from ..models import CollectedItem, SourceRunResult
from ..rules import make_source_key, normalize_url
from .base import RunContext, SourceAdapter

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))

HN_FRONTIER_RE = re.compile(
    r"\b(GPU|CUDA|Triton|CUTLASS|(?-i:CuTe)|PTX|vLLM|SGLang|FlashAttention|FlashInfer|TensorRT|llama\.cpp|"
    r"LMCache|Mooncake|Dynamo|AIBrix|SkyPilot|Firecracker|MicroVM|E2B|OpenHands|"
    r"Agent\s*Runtime|AI\s*Runtime|Inference\s*Runtime|AI\s*Systems|Orchestrat|Multi-?Agent|"
    r"kernel|inference|serving|KV\s*cache|PagedAttention|RadixAttention|Continuous\s*Batching|"
    r"GPU\s*Schedul|speculative|quantization|FP8|FP4|MoE|(?-i:MLA)|NCCL|NVLink|RDMA|"
    r"Blackwell|Hopper|B200|H100|TMA|WGMMA|Nsight|Agent|MCP|sandbox|LLM|"
    r"DeepSeek|PyTorch|compiler|MLIR|torch\.compile|SIMD|WebGPU|ROCm|MLX|profiling|benchmark)\b",
    re.I,
)
HN_JOB_NOISE_RE = re.compile(
    r"\b(who is hiring|who wants to be hired|freelancer\?|is hiring|hiring:|yc\s+[ws]\d{2}.*hiring)\b",
    re.I,
)

DEFAULT_HN_QUERIES: list[str] = [
    "CUDA",
    "vLLM",
    "Agent runtime",
    "Agent sandbox",
    "KV cache",
    "GPU scheduling",
]


def _strip_html(raw: str | None) -> str:
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    clean = re.sub(r"<[^>]+>", " ", unescaped)
    return re.sub(r"\s+", " ", clean).strip()


def parse_hn_algolia_hits(
    raw_json: str,
    *,
    query: str,
    captured_at: str,
    min_points: int = 3,
    win_start_ts: int | None = None,
) -> list[CollectedItem]:
    """解析 HN Algolia JSON 响应，仅保留技术前沿信号并自动过滤海外招聘贴。"""
    payload = json.loads(raw_json)
    hits = payload.get("hits", []) if isinstance(payload, dict) else []
    items: list[CollectedItem] = []

    for hit in hits:
        if not isinstance(hit, dict):
            continue
        object_id = str(hit.get("objectID") or "").strip()
        title = _strip_html(str(hit.get("title") or hit.get("story_title") or ""))
        if not object_id or not title:
            continue
        if HN_JOB_NOISE_RE.search(title):
            continue

        created_i = hit.get("created_at_i")
        pub_iso: str | None = None
        if isinstance(created_i, (int, float)) and created_i > 0:
            if win_start_ts is not None and int(created_i) < win_start_ts:
                continue
            pub_dt = dt.datetime.fromtimestamp(created_i, tz=SHANGHAI_TZ)
            pub_iso = pub_dt.isoformat(timespec="seconds")

        points = int(hit.get("points") or 0)
        num_comments = int(hit.get("num_comments") or 0)
        story_text = _strip_html(hit.get("story_text") or "")
        blob = f"{title}\n{story_text[:1000]}"
        if not HN_FRONTIER_RE.search(blob):
            continue
        if points < min_points and num_comments < max(2, min_points):
            continue

        hn_discussion = f"https://news.ycombinator.com/item?id={object_id}"
        ext_url = normalize_url(str(hit.get("url") or ""))
        canonical_url = ext_url or hn_discussion
        author = str(hit.get("author") or "").strip()
        author_url = f"https://news.ycombinator.com/user?id={author}" if author else ""
        source_key, post_id = make_source_key("hackernews", object_id, canonical_url)

        summary_parts = [f"HN 热度 {points} 赞 / {num_comments} 评"]
        if story_text:
            summary_parts.append(story_text[:240])
        elif ext_url:
            summary_parts.append(f"讨论帖：{hn_discussion}")

        items.append(
            CollectedItem(
                source_key=source_key,
                platform="hackernews",
                post_id=post_id,
                lane="frontier",
                region="global",
                title=title,
                author=author,
                author_id=author,
                author_url=author_url,
                canonical_url=canonical_url,
                direct_status="ok",
                search_url=hn_discussion,
                published_display=pub_iso[:10] if pub_iso else None,
                published_at=pub_iso,
                captured_at=captured_at,
                text=(story_text or f"{title}\nHN 讨论：{hn_discussion}")[:4000],
                summary=" | ".join(summary_parts)[:300],
                comment_status={
                    "reported": num_comments,
                    "points": points,
                    "loaded": 0,
                    "discussion_url": hn_discussion,
                    "stop_reason": "list_only",
                },
                discovery_mode="search",
                source_id=f"hn:{query[:24]}",
            )
        )
    return items


class HackerNewsAdapter(SourceAdapter):
    """Hacker News 公开只读适配器（纯标准库调用 Algolia search_by_date）。"""

    source_kind = "public"

    def __init__(
        self,
        *,
        queries: list[str] | None = None,
        fetcher: Callable[[str, int], str] | None = None,
        timeout_seconds: int = 12,
        lookback_hours_override: int | None = 72,
        hits_per_query: int = 15,
        min_points: int = 3,
    ) -> None:
        self._queries = queries or list(DEFAULT_HN_QUERIES)
        self._fetcher = fetcher or self._default_fetch
        self._timeout = timeout_seconds
        self._lookback_hours_override = lookback_hours_override
        self._hits_per_query = max(5, min(30, hits_per_query))
        self._min_points = max(0, min_points)

    @staticmethod
    def _default_fetch(url: str, timeout: int) -> str:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 personal-intel-collector/0.3 (readonly-hn)",
                "Accept": "application/json",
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
        win_start_ts = int(win_start.timestamp())

        results: list[SourceRunResult] = []
        seen_keys: set[str] = set()

        for query in self._queries:
            t0 = time.perf_counter()
            source_id = f"hn:{query[:24]}"
            params = urllib.parse.urlencode(
                {
                    "query": query.strip(),
                    "tags": "story",
                    "numericFilters": f"created_at_i>{win_start_ts}",
                    "hitsPerPage": str(self._hits_per_query),
                }
            )
            url = f"https://hn.algolia.com/api/v1/search_by_date?{params}"
            try:
                raw = self._fetcher(url, self._timeout)
                parsed = parse_hn_algolia_hits(
                    raw,
                    query=query,
                    captured_at=ctx.captured_at,
                    min_points=self._min_points,
                    win_start_ts=win_start_ts,
                )
                deduped = []
                for it in parsed:
                    if it.source_key not in seen_keys:
                        seen_keys.add(it.source_key)
                        deduped.append(it)
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="hackernews",
                        status="ok" if deduped else "empty",
                        items=deduped,
                        fetched_count=len(deduped),
                        duration_ms=elapsed_ms,
                    )
                )
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError) as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="hackernews",
                        status="error",
                        error_code=type(exc).__name__,
                        error_detail=str(exc)[:240],
                        duration_ms=elapsed_ms,
                    )
                )
        return results
