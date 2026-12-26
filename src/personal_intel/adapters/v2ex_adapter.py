"""V2EX 公开只读适配器：0 浏览器、0 登录、纯标准库调用公开 JSON 接口抓取国内技术与招聘动态。"""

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
V2EX_RELEVANT_RE = re.compile(
    r"\b(AI\s*Infra|AI\s*Runtime|Agent\s*Runtime|AI\s*Systems|CUDA|Triton|GPU|Kernel|vLLM|SGLang|"
    r"FlashAttention|CUTLASS|TensorRT|llama\.cpp|Agent|MCP|Sandbox|MicroVM|LLM|PyTorch|MoE|NCCL|HPC|Ray)\b|"
    r"大模型|推理优化|大模型推理|算子|显卡|运行时|资源调度|沙箱|多智能体|实习|面经|校招|秋招|春招|算法岗|AI\s*基础设施|高性能计算|国产芯片|昇腾",
    re.I,
)
V2EX_IRRELEVANT_JOB_RE = re.compile(
    r"(高级前端|前端开发|资深运维|5\s*年\s*\+|8\s*年\s*\+|Java\s*架构师|PHP|测试工程师)",
    re.I,
)
V2EX_OVERSEAS_RE = re.compile(r"\b(remote\s*US|USA|Singapore|Japan|Europe|H1B|OPT|海外岗)\b|肉身出海|赴日|新加坡岗", re.I)


def parse_v2ex_topics(
    raw_json: str,
    *,
    node: str,
    captured_at: str,
    win_start: dt.datetime,
    effective_profile: dict[str, Any],
) -> list[CollectedItem]:
    """解析 V2EX topics/show.json 响应并执行本地相关度与仅国内求职初筛。"""
    payload = json.loads(raw_json)
    if not isinstance(payload, list):
        return []

    allow_overseas = career_allows_overseas(effective_profile)
    items: list[CollectedItem] = []

    for topic in payload:
        if not isinstance(topic, dict):
            continue
        tid = str(topic.get("id") or "").strip()
        title = str(topic.get("title") or "").strip()
        content = str(topic.get("content") or "").strip()
        url = normalize_url(str(topic.get("url") or (f"https://www.v2ex.com/t/{tid}" if tid else "")))
        if not tid or not title:
            continue

        created_ts = topic.get("created")
        pub_iso: str | None = None
        if isinstance(created_ts, (int, float)) and created_ts > 0:
            pub_dt = dt.datetime.fromtimestamp(created_ts, tz=SHANGHAI_TZ)
            pub_iso = pub_dt.isoformat(timespec="seconds")
            if pub_dt < win_start:
                continue

        blob = f"{title}\n{content[:1200]}"
        if not V2EX_RELEVANT_RE.search(blob):
            continue
        if node in ("jobs", "career") and V2EX_IRRELEVANT_JOB_RE.search(title) and not re.search(
            r"CUDA|vLLM|SGLang|GPU|Agent|大模型|推理|实习|校招", title, re.I
        ):
            continue
        if node == "jobs" and not allow_overseas and V2EX_OVERSEAS_RE.search(blob):
            continue

        member = topic.get("member") if isinstance(topic.get("member"), dict) else {}
        author = str(member.get("username") or "").strip()
        author_url = f"https://www.v2ex.com/member/{author}" if author else ""
        replies = int(topic.get("replies") or 0)
        source_key, post_id = make_source_key("v2ex", tid, url)

        items.append(
            CollectedItem(
                source_key=source_key,
                platform="v2ex",
                post_id=post_id,
                lane="career" if node in ("jobs", "career") else "unclassified",
                region="cn_mainland",
                title=title,
                author=author,
                author_id=author,
                author_url=author_url,
                canonical_url=url,
                direct_status="ok",
                published_display=pub_iso[:10] if pub_iso else None,
                published_at=pub_iso,
                captured_at=captured_at,
                text=content[:4000],
                summary=content[:300] or title,
                comment_status={"reported": replies, "loaded": 0, "stop_reason": "list_only"},
                discovery_mode="rss",
                source_id=f"v2ex:{node}",
            )
        )
    return items


class V2exPublicAdapter(SourceAdapter):
    """V2EX 公开只读适配器（纯 HTTP、0 浏览器、0 登录）。"""

    source_kind = "public"

    def __init__(
        self,
        *,
        nodes: list[str] | None = None,
        fetcher: Callable[[str, int], str] | None = None,
        timeout_seconds: int = 10,
        lookback_hours_override: int | None = 72,
    ) -> None:
        self._nodes = nodes or ["jobs", "programmer", "career"]
        self._fetcher = fetcher or self._default_fetch
        self._timeout = timeout_seconds
        self._lookback_hours_override = lookback_hours_override

    @staticmethod
    def _default_fetch(url: str, timeout: int) -> str:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 personal-intel-collector/0.2 (readonly-v2ex)",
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

        results: list[SourceRunResult] = []
        for node in self._nodes:
            t0 = time.perf_counter()
            source_id = f"v2ex:{node}"
            url = f"https://www.v2ex.com/api/topics/show.json?node_name={node}"
            try:
                raw = self._fetcher(url, self._timeout)
                items = parse_v2ex_topics(
                    raw,
                    node=node,
                    captured_at=ctx.captured_at,
                    win_start=win_start,
                    effective_profile=ctx.effective_profile,
                )
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="v2ex",
                        status="ok" if items else "empty",
                        items=items,
                        fetched_count=len(items),
                        duration_ms=elapsed_ms,
                    )
                )
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError) as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform="v2ex",
                        status="error",
                        error_code=type(exc).__name__,
                        error_detail=str(exc)[:240],
                        duration_ms=elapsed_ms,
                    )
                )
        return results
