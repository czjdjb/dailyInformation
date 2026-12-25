"""稀土掘金公开只读搜索适配器：0 登录、0 Cookie、0 浏览器，按最新发布排序抓取国内面经与 AI Infra 实践。"""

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

JUEJIN_RELEVANT_RE = re.compile(
    r"\b(AI\s*Infra|AI\s*Runtime|Agent\s*Runtime|Inference\s*Runtime|AI\s*Systems|"
    r"CUDA|Triton|CUTLASS|(?-i:CuTe)|GPU|Kernel|vLLM|SGLang|FlashAttention|FlashInfer|"
    r"TensorRT|llama\.cpp|LMCache|Mooncake|Dynamo|E2B|Firecracker|MicroVM|Sandbox|Orchestrat|"
    r"Agent|MCP|LLM|MoE|NCCL|DeepSeek|Blackwell|B200|H100|FP8|FP4|Nsight|KV\s*Cache|Benchmark)\b|"
    r"算子|大模型推理|推理优化|推理引擎|显存优化|量化推理|投机解码|国产算力|国产芯片|昇腾|沙箱|"
    r"运行时|资源调度|多智能体|并发执行|性能归因|"
    r"(AI|大模型|推理|算子|CUDA|Agent|后端|C\+\+|系统).{0,10}(实习|面经|秋招|春招|校招)",
    re.I,
)
JUEJIN_OVERSEAS_RE = re.compile(r"\b(USA|Bay Area|Silicon Valley|H1B|OPT|New Grad)\b|北美实习|硅谷面试|海外岗", re.I)

DEFAULT_JUEJIN_QUERIES: list[str] = [
    "CUDA",
    "vLLM",
    "Agent Runtime",
    "AI Infra 实习",
    "大模型 推理 面经",
]


def parse_juejin_search_json(
    raw_json: str,
    *,
    query: str,
    captured_at: str,
    win_start: dt.datetime,
    effective_profile: dict[str, Any],
) -> tuple[list[CollectedItem], int, str]:
    """解析掘金 search_api/v1/search（sort_type=1 最新）JSON 响应。"""
    payload = json.loads(raw_json)
    err_no = int(payload.get("err_no", -1))
    err_msg = str(payload.get("err_msg") or "")
    if err_no != 0:
        return [], err_no, err_msg

    rows = payload.get("data") or []
    allow_overseas = career_allows_overseas(effective_profile)
    items: list[CollectedItem] = []

    for row in rows:
        if not isinstance(row, dict):
            continue
        rm = row.get("result_model") if isinstance(row.get("result_model"), dict) else {}
        ai = rm.get("article_info") if isinstance(rm.get("article_info"), dict) else {}
        au = rm.get("author_user_info") if isinstance(rm.get("author_user_info"), dict) else {}

        aid = str(ai.get("article_id") or "").strip()
        title = str(ai.get("title") or "").strip()
        brief = str(ai.get("brief_content") or "").strip()
        if not aid or not title:
            continue

        ctime_raw = ai.get("ctime")
        pub_iso: str | None = None
        if ctime_raw is not None and str(ctime_raw).isdigit():
            ts = int(ctime_raw)
            if ts > 0:
                pub_dt = dt.datetime.fromtimestamp(ts, tz=SHANGHAI_TZ)
                pub_iso = pub_dt.isoformat(timespec="seconds")
                if pub_dt < win_start:
                    continue

        blob = f"{title}\n{brief[:1000]}"
        if not JUEJIN_RELEVANT_RE.search(blob):
            continue
        if not allow_overseas and JUEJIN_OVERSEAS_RE.search(blob):
            continue

        author = str(au.get("user_name") or "").strip()
        uid = str(au.get("user_id") or "").strip()
        digg = int(ai.get("digg_count") or 0)
        comments = int(ai.get("comment_count") or 0)
        views = int(ai.get("view_count") or 0)

        url = normalize_url(f"https://juejin.cn/post/{aid}")
        source_key, post_id = make_source_key("juejin", aid, url)

        items.append(
            CollectedItem(
                source_key=source_key,
                platform="juejin",
                post_id=post_id,
                lane="unclassified",
                region="cn_mainland",
                title=title,
                author=author,
                author_id=uid or author,
                author_url=f"https://juejin.cn/user/{uid}" if uid else "",
                canonical_url=url,
                direct_status="ok",
                published_display=pub_iso[:10] if pub_iso else None,
                published_at=pub_iso,
                captured_at=captured_at,
                text=(brief or title)[:3000],
                summary=(f"掘金 赞 {digg} / 评 {comments} | {brief[:220] or title}")[:300],
                comment_status={
                    "reported": comments,
                    "points": digg,
                    "views": views,
                    "loaded": 0,
                    "stop_reason": "list_only",
                },
                discovery_mode="search",
                source_id=f"juejin:{query[:20]}",
            )
        )
    return items, 0, err_msg


class JuejinPublicAdapter(SourceAdapter):
    """稀土掘金公开只读搜索适配器（纯 HTTP JSON、按最新发布排序）。"""

    source_kind = "public"

    def __init__(
        self,
        *,
        queries: list[str] | None = None,
        fetcher: Callable[[str, dict[str, Any], int], str] | None = None,
        timeout_seconds: int = 12,
        lookback_hours_override: int | None = 72,
        limit_per_query: int = 15,
    ) -> None:
        self._queries = queries or list(DEFAULT_JUEJIN_QUERIES)
        self._fetcher = fetcher or self._default_post
        self._timeout = timeout_seconds
        self._lookback_hours_override = lookback_hours_override
        self._limit = max(5, min(20, limit_per_query))

    @staticmethod
    def _default_post(url: str, body: dict[str, Any], timeout: int) -> str:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Referer": "https://juejin.cn/",
            },
            method="POST",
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
        endpoint = "https://api.juejin.cn/search_api/v1/search"

        for query in self._queries:
            t0 = time.perf_counter()
            source_id = f"juejin:{query[:20]}"
            body = {
                "key_word": query,
                "id_type": 2,
                "cursor": "0",
                "limit": self._limit,
                "search_type": 0,
                "sort_type": 1,  # 按最新发布排序，防止陈年旧文混入
            }
            try:
                raw = self._fetcher(endpoint, body, self._timeout)
                parsed, err_no, err_msg = parse_juejin_search_json(
                    raw,
                    query=query,
                    captured_at=ctx.captured_at,
                    win_start=win_start,
                    effective_profile=ctx.effective_profile,
                )
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                if err_no != 0:
                    results.append(
                        SourceRunResult(
                            source_id=source_id,
                            platform="juejin",
                            status="blocked",
                            error_code=f"juejin_err_{err_no}",
                            error_detail=err_msg[:240],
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
                        platform="juejin",
                        status="ok" if unique else "empty",
                        items=unique,
                        fetched_count=len(unique),
                        duration_ms=elapsed_ms,
                    )
                )
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError) as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="juejin",
                        status="error",
                        error_code=type(exc).__name__,
                        error_detail=str(exc)[:240],
                        duration_ms=elapsed_ms,
                    )
                )
        return results
