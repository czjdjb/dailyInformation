"""B 站公开只读适配器：仅调用免登录公开 JSON（综合热门与科技/知识区最新），0 浏览器、0 Cookie、0 写入。"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from ..models import CollectedItem, SourceRunResult
from ..rules import career_allows_overseas, make_source_key, normalize_url
from .base import RunContext, SourceAdapter

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))

BILI_RELEVANT_RE = re.compile(
    r"\b(AI\s*Infra|AI\s*Runtime|Agent\s*Runtime|AI\s*Systems|CUDA|Triton|GPU|Kernel|vLLM|SGLang|"
    r"FlashAttention|FlashInfer|CUTLASS|TensorRT|llama\.cpp|LMCache|Mooncake|Dynamo|Sandbox|MicroVM|"
    r"Agent|MCP|LLM|PyTorch|MoE|NCCL|DeepSeek|Blackwell|B200|H100|RTX\s*50|FP8|FP4|Nsight|KV\s*Cache)\b|"
    r"(GPU|CUDA|Triton|推理|融合|手写|深度学习|大模型).{0,4}算子|算子优化|算子开发|"
    r"大模型推理|推理优化|显存优化|量化推理|投机解码|国产算力|国产芯片|昇腾|手写算子|运行时|资源调度|沙箱|多智能体|"
    r"(AI|大模型|算法|后端|系统).{0,8}(实习|面经|秋招|春招|校招)",
    re.I,
)
BILI_OVERSEAS_RE = re.compile(r"\b(USA|Bay Area|Silicon Valley|H1B|OPT|New Grad)\b|北美实习|硅谷面试|美国秋招", re.I)

DEFAULT_BILI_ENDPOINTS: list[dict[str, Any]] = [
    {"name": "popular", "url": "https://api.bilibili.com/x/web-interface/popular?ps=50&pn=1"},
    {"name": "tech_newlist", "url": "https://api.bilibili.com/x/web-interface/newlist?rid=188&ps=50&pn=1"},
    {"name": "knowledge_newlist", "url": "https://api.bilibili.com/x/web-interface/newlist?rid=36&ps=50&pn=1"},
]


def parse_bilibili_public_json(
    raw_json: str,
    *,
    endpoint_name: str,
    captured_at: str,
    win_start: dt.datetime,
    effective_profile: dict[str, Any],
) -> tuple[list[CollectedItem], int, str]:
    """解析 B 站公开列表 JSON；返回 (items, code, message)。若 code != 0 交由上层阻断。"""
    payload = json.loads(raw_json)
    code = int(payload.get("code", -1))
    message = str(payload.get("message") or "")
    if code != 0:
        return [], code, message

    data = payload.get("data") or {}
    raw_list = data.get("list") or data.get("archives") or []
    if not isinstance(raw_list, list):
        return [], 0, message

    allow_overseas = career_allows_overseas(effective_profile)
    items: list[CollectedItem] = []

    for row in raw_list:
        if not isinstance(row, dict):
            continue
        bvid = str(row.get("bvid") or "").strip()
        title = str(row.get("title") or "").strip()
        desc = str(row.get("desc") or "").strip()
        tname = str(row.get("tname") or "").strip()
        if not bvid or not title:
            continue

        pubdate = row.get("pubdate")
        pub_iso: str | None = None
        if isinstance(pubdate, (int, float)) and pubdate > 0:
            pub_dt = dt.datetime.fromtimestamp(pubdate, tz=SHANGHAI_TZ)
            pub_iso = pub_dt.isoformat(timespec="seconds")
            if pub_dt < win_start:
                continue

        blob = f"{title}\n{desc[:1000]}\n{tname}"
        if not BILI_RELEVANT_RE.search(blob):
            continue
        if not allow_overseas and BILI_OVERSEAS_RE.search(blob):
            continue

        owner = row.get("owner") if isinstance(row.get("owner"), dict) else {}
        author = str(owner.get("name") or "").strip()
        mid = str(owner.get("mid") or "").strip()
        stat = row.get("stat") if isinstance(row.get("stat"), dict) else {}
        views = int(stat.get("view") or 0)
        likes = int(stat.get("like") or 0)
        replies = int(stat.get("reply") or 0)

        url = normalize_url(f"https://www.bilibili.com/video/{bvid}")
        source_key, post_id = make_source_key("bilibili", bvid, url)

        items.append(
            CollectedItem(
                source_key=source_key,
                platform="bilibili",
                post_id=post_id,
                lane="unclassified",
                region="cn_mainland",
                title=title,
                author=author,
                author_id=mid or author,
                author_url=f"https://space.bilibili.com/{mid}" if mid else "",
                canonical_url=url,
                direct_status="ok",
                published_display=pub_iso[:10] if pub_iso else None,
                published_at=pub_iso,
                captured_at=captured_at,
                text=(f"[{tname}] {desc}" if tname else desc)[:3000] or title,
                summary=(f"B站[{tname or '视频'}] 播放 {views} / 赞 {likes} / 评 {replies} | {desc[:180] or title}")[:300],
                comment_status={
                    "reported": replies,
                    "points": likes,
                    "views": views,
                    "loaded": 0,
                    "stop_reason": "list_only",
                },
                discovery_mode="feed",
                source_id=f"bilibili:{endpoint_name}",
            )
        )
    return items, 0, message


class BilibiliPublicAdapter(SourceAdapter):
    """B 站公开免登录只读适配器（遇风控 code=-352 或 HTTP 412 立即停止，绝不绕过）。"""

    source_kind = "public"

    def __init__(
        self,
        *,
        endpoints: list[dict[str, Any]] | None = None,
        fetcher: Callable[[str, int], str] | None = None,
        timeout_seconds: int = 10,
        lookback_hours_override: int | None = 72,
    ) -> None:
        self._endpoints = endpoints or [dict(e) for e in DEFAULT_BILI_ENDPOINTS]
        self._fetcher = fetcher or self._default_fetch
        self._timeout = timeout_seconds
        self._lookback_hours_override = lookback_hours_override

    @staticmethod
    def _default_fetch(url: str, timeout: int) -> str:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Referer": "https://www.bilibili.com/",
                "Accept": "application/json",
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
        seen_keys: set[str] = set()

        for ep in self._endpoints:
            t0 = time.perf_counter()
            name = str(ep.get("name") or "public").strip()
            url = str(ep.get("url") or "").strip()
            source_id = f"bilibili:{name}"
            if not url:
                continue
            try:
                raw = self._fetcher(url, self._timeout)
                parsed, code, msg = parse_bilibili_public_json(
                    raw,
                    endpoint_name=name,
                    captured_at=ctx.captured_at,
                    win_start=win_start,
                    effective_profile=ctx.effective_profile,
                )
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                if code != 0:
                    results.append(
                        SourceRunResult(
                            source_id=source_id,
                            platform="bilibili",
                            status="blocked",
                            error_code=f"bili_code_{code}",
                            error_detail=f"B站公开接口返回风控/错误 code={code} ({msg})，已停止不重试",
                            duration_ms=elapsed_ms,
                        )
                    )
                    continue
                unique = []
                for it in parsed:
                    if it.source_key not in seen_keys:
                        seen_keys.add(it.source_key)
                        unique.append(it)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="bilibili",
                        status="ok" if unique else "empty",
                        items=unique,
                        fetched_count=len(unique),
                        duration_ms=elapsed_ms,
                    )
                )
            except urllib.error.HTTPError as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                blocked = exc.code in (403, 412, 429)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="bilibili",
                        status="blocked" if blocked else "error",
                        error_code=f"HTTP_{exc.code}",
                        error_detail=str(exc)[:240],
                        duration_ms=elapsed_ms,
                    )
                )
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError) as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="bilibili",
                        status="error",
                        error_code=type(exc).__name__,
                        error_detail=str(exc)[:240],
                        duration_ms=elapsed_ms,
                    )
                )
        return results
