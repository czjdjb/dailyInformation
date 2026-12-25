"""纯 Python 公开科技源适配器：支持 OPML 并发抓取、RSS/Atom 解析与综合博客/arXiv 精准关键词过滤。"""

from __future__ import annotations

import datetime as dt
import email.utils
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..models import CollectedItem, SourceRunResult
from ..rules import make_source_key, normalize_url
from .base import RunContext, SourceAdapter

ATOM_NS = "{http://www.w3.org/2005/Atom}"
DC_NS = "{http://purl.org/dc/elements/1.1/}"

# 综合博客/arXiv/中文科技源强相关过滤（防止无关论文、航天/消费数码或通用新闻灌水）
FRONTIER_KEYWORD_RE = re.compile(
    r"\b(GPU|CUDA|Triton|CUTLASS|(?-i:CuTe)|PTX|vLLM|SGLang|FlashAttention|FlashInfer|TensorRT|llama\.cpp|"
    r"LMCache|Mooncake|Dynamo|AIBrix|SkyPilot|Firecracker|MicroVM|E2B|OpenHands|Daytona|"
    r"Agent\s*Runtime|AI\s*Runtime|Inference\s*Runtime|AI\s*Systems|Multi-?Agent|Orchestrat|Model\s*Routing|"
    r"GPU\s*Schedul|KV\s*cache|KV\s*offload|PagedAttention|RadixAttention|Continuous\s*Batching|"
    r"kernel|inference|serving|speculative|quantization|FP8|FP4|MoE|(?-i:MLA)|NCCL|NVLink|RDMA|"
    r"Blackwell|Hopper|B200|H100|TMA|WGMMA|Nsight|Agent|MCP|sandbox|LLM|RL\s*infra|Ray\s*Serve|"
    r"prefill|decode|throughput|latency|parallelism|compiler|MLIR|torch\.compile|DeepSeek|DFlash|AI\s*Infra|"
    r"MiniMax|Qwen|Kimi|GLM|benchmark|profiling|Roofline)\b|"
    r"算子|大模型推理|推理框架|推理优化|推理引擎|显存|量化|投机解码|内核|算力集群|国产算力|国产芯片|昇腾|英伟达|"
    r"强化学习|沙箱|智能体|多智能体|运行时|资源调度|并发调度|内存回收|性能归因|AI基础设施|架构优化",
    re.I,
)


@dataclass(frozen=True)
class FeedSpec:
    title: str
    xml_url: str
    html_url: str = ""
    category: str = "frontier"
    filter_mode: str = "all"  # all | keyword


def parse_opml(opml_path: str | Path) -> list[FeedSpec]:
    """解析标准 OPML 文件提取 RSS/Atom 订阅清单。"""
    text = Path(opml_path).read_text(encoding="utf-8-sig")
    root = ET.fromstring(text)
    feeds: list[FeedSpec] = []
    for outline in root.iter("outline"):
        xml_url = (outline.attrib.get("xmlUrl") or outline.attrib.get("xmlurl") or "").strip()
        if not xml_url:
            continue
        title = (outline.attrib.get("text") or outline.attrib.get("title") or xml_url).strip()
        html_url = (outline.attrib.get("htmlUrl") or outline.attrib.get("htmlurl") or "").strip()
        category = (outline.attrib.get("category") or "frontier").strip()
        filter_mode = (outline.attrib.get("filterMode") or "all").strip().lower()
        feeds.append(
            FeedSpec(
                title=title,
                xml_url=xml_url,
                html_url=html_url,
                category=category,
                filter_mode=filter_mode,
            )
        )
    return feeds


def resolve_rsshub_url(xml_url: str, rsshub_base_url: str = "") -> tuple[str | None, str | None]:
    """将 rsshub://<route> 解析为实际 HTTP URL；未配置底座时返回 (None, 'rsshub_unconfigured')。"""
    raw = (xml_url or "").strip()
    if raw.lower().startswith("rsshub://"):
        route = raw[len("rsshub://") :].lstrip("/")
        base = (rsshub_base_url or "").strip().rstrip("/")
        if not base:
            return None, "rsshub_unconfigured"
        return f"{base}/{route}", None
    return raw, None


def _infer_platform(xml_url: str, item_url: str) -> str:
    raw_xml = (xml_url or "").strip().lower()
    if raw_xml.startswith("rsshub://"):
        route_head = raw_xml[len("rsshub://") :].lstrip("/").split("/", 1)[0]
        if route_head in ("github", "bilibili", "zhihu", "xiaohongshu", "reddit", "telegram", "v2ex"):
            return route_head
    combined = f"{xml_url} {item_url}".lower()
    if "github.com" in combined:
        return "github"
    if "arxiv.org" in combined:
        return "arxiv"
    if "gpumode" in combined:
        return "gpumode"
    if "news.google.com" in combined:
        return "google_news"
    if "reddit.com" in combined:
        return "reddit"
    if "qbitai.com" in combined:
        return "qbitai"
    if "infoq.cn" in combined:
        return "infoq"
    if "oschina.net" in combined:
        return "oschina"
    if "ithome.com" in combined:
        return "ithome"
    if "bilibili.com" in combined:
        return "bilibili"
    return "rss"


def _parse_datetime(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    s = raw.strip()
    try:
        iso_candidate = s.replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(iso_candidate)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone(dt.timedelta(hours=8))).isoformat()
    except ValueError:
        pass
    try:
        parsed_rfc = email.utils.parsedate_to_datetime(s)
        if parsed_rfc.tzinfo is None:
            parsed_rfc = parsed_rfc.replace(tzinfo=dt.timezone.utc)
        return parsed_rfc.astimezone(dt.timezone(dt.timedelta(hours=8))).isoformat()
    except (TypeError, ValueError):
        return None


def _strip_tags(raw: str | None) -> str:
    if not raw:
        return ""
    clean = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", clean).strip()


def parse_feed_xml(
    xml_text: str,
    *,
    feed: FeedSpec,
    captured_at: str,
    max_items: int = 30,
) -> list[CollectedItem]:
    """纯标准库解析 RSS 2.0 / Atom 1.0 XML 为标准 CollectedItem 列表。"""
    root = ET.fromstring(xml_text)
    items: list[CollectedItem] = []

    if root.tag == f"{ATOM_NS}feed" or root.tag.endswith("}feed") or root.tag == "feed":
        ns = ATOM_NS if root.tag.startswith("{") else ""
        for entry in root.findall(f"{ns}entry")[:max_items]:
            title = (entry.findtext(f"{ns}title") or "").strip()
            link = ""
            for link_el in entry.findall(f"{ns}link"):
                rel = link_el.attrib.get("rel", "alternate")
                href = (link_el.attrib.get("href") or "").strip()
                if href and (rel == "alternate" or not link):
                    link = href
            entry_id = (entry.findtext(f"{ns}id") or "").strip()
            updated_raw = (
                entry.findtext(f"{ns}published")
                or entry.findtext(f"{ns}updated")
                or ""
            ).strip()
            author_el = entry.find(f"{ns}author")
            author = (author_el.findtext(f"{ns}name") if author_el is not None else "") or feed.title
            summary = _strip_tags(entry.findtext(f"{ns}summary") or entry.findtext(f"{ns}content"))
            platform = _infer_platform(feed.xml_url, link)
            display_title = title or "(无标题)"
            if platform == "github" and feed.title.lower().endswith("releases"):
                project_name = re.sub(r"\s+releases$", "", feed.title, flags=re.I).strip()
                if project_name and project_name.lower() not in display_title.lower():
                    display_title = f"[{project_name}] {display_title}"
            clean_url = normalize_url(link or feed.html_url or feed.xml_url)
            source_key, post_id = make_source_key(platform, entry_id or None, clean_url)
            items.append(
                CollectedItem(
                    source_key=source_key,
                    platform=platform,
                    post_id=post_id,
                    lane=feed.category or "frontier",
                    region="global",
                    title=display_title,
                    author=author.strip(),
                    author_id=feed.title.lower().replace(" ", "_"),
                    author_url=feed.html_url,
                    canonical_url=clean_url,
                    direct_status="ok" if clean_url else "unchecked",
                    published_display=updated_raw or None,
                    published_at=_parse_datetime(updated_raw),
                    captured_at=captured_at,
                    text=summary[:4000],
                    summary=summary[:300],
                    discovery_mode="rss",
                    source_id=f"rss:{feed.title}",
                )
            )
        return items

    channel = root.find("channel")
    entries = channel.findall("item") if channel is not None else root.findall(".//item")
    for el in entries[:max_items]:
        title = (el.findtext("title") or "").strip()
        link = (el.findtext("link") or "").strip()
        guid = (el.findtext("guid") or "").strip()
        pub_raw = (el.findtext("pubDate") or el.findtext(f"{DC_NS}date") or "").strip()
        author = (el.findtext(f"{DC_NS}creator") or el.findtext("author") or feed.title).strip()
        desc = _strip_tags(el.findtext("description"))
        platform = _infer_platform(feed.xml_url, link)
        clean_url = normalize_url(link or feed.html_url or feed.xml_url)
        source_key, post_id = make_source_key(platform, guid or None, clean_url)
        items.append(
            CollectedItem(
                source_key=source_key,
                platform=platform,
                post_id=post_id,
                lane=feed.category or "frontier",
                region="global",
                title=title or "(无标题)",
                author=author,
                author_id=feed.title.lower().replace(" ", "_"),
                author_url=feed.html_url,
                canonical_url=clean_url,
                direct_status="ok" if clean_url else "unchecked",
                published_display=pub_raw or None,
                published_at=_parse_datetime(pub_raw),
                captured_at=captured_at,
                text=desc[:4000],
                summary=desc[:300],
                discovery_mode="rss",
                source_id=f"rss:{feed.title}",
            )
        )
    return items


class RssOpmlAdapter(SourceAdapter):
    """公开 RSS/OPML 适配器：限并发纯标准库抓取、0 API Key、单源故障隔离与综合源关键词过滤。"""

    source_kind = "public"

    def __init__(
        self,
        *,
        feeds: list[FeedSpec] | None = None,
        opml_path: str | Path | None = None,
        fetcher: Callable[[str, int], str] | None = None,
        timeout_seconds: int = 12,
        max_items_per_feed: int = 20,
        max_workers: int = 4,
        lookback_hours_override: int | None = None,
        rsshub_base_url: str = "",
    ) -> None:
        self._feeds = feeds
        self._opml_path = Path(opml_path) if opml_path else None
        self._fetcher = fetcher or self._default_http_fetch
        self._timeout = timeout_seconds
        self._max_items = max_items_per_feed
        self._max_workers = max(1, min(6, max_workers))
        self._lookback_hours_override = lookback_hours_override
        self._rsshub_base_url = (rsshub_base_url or "").strip().rstrip("/")

    @staticmethod
    def _default_http_fetch(url: str, timeout: int) -> str:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 personal-intel-collector/0.2 (readonly-rss)"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            # 上限 4MB，既完整解析大型 Release Atom 又避免异常响应爆内存
            raw = resp.read(4 * 1024 * 1024)
        return raw.decode("utf-8", errors="replace")

    def _resolve_feeds(self) -> list[FeedSpec]:
        if self._feeds is not None:
            return self._feeds
        if self._opml_path and self._opml_path.exists():
            return parse_opml(self._opml_path)
        return []

    def _fetch_one(self, feed: FeedSpec, ctx: RunContext, win_start: dt.datetime) -> SourceRunResult:
        t0 = time.perf_counter()
        source_id = f"rss:{feed.title}"
        platform = _infer_platform(feed.xml_url, feed.html_url)
        resolved_url, skip_reason = resolve_rsshub_url(feed.xml_url, self._rsshub_base_url)
        if resolved_url is None:
            return SourceRunResult(
                source_id=source_id,
                platform=platform,
                status="empty",
                error_code=skip_reason,
                error_detail="未配置 rss.rsshub_base_url，已按 0 常驻策略跳过 rsshub:// 路由",
                duration_ms=0,
            )
        try:
            xml_text = self._fetcher(resolved_url, self._timeout)
            parsed = parse_feed_xml(
                xml_text,
                feed=feed,
                captured_at=ctx.captured_at,
                max_items=self._max_items,
            )
            selected: list[CollectedItem] = []
            for item in parsed:
                if item.published_at:
                    pub_dt = dt.datetime.fromisoformat(item.published_at)
                    if pub_dt < win_start:
                        continue
                if feed.filter_mode == "keyword":
                    blob = f"{item.title}\n{item.summary}\n{item.text[:800]}"
                    if not FRONTIER_KEYWORD_RE.search(blob):
                        continue
                selected.append(item)
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return SourceRunResult(
                source_id=source_id,
                platform=platform,
                status="ok" if selected else "empty",
                items=selected,
                fetched_count=len(selected),
                duration_ms=elapsed_ms,
            )
        except (urllib.error.URLError, TimeoutError, ET.ParseError, OSError, ValueError) as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return SourceRunResult(
                source_id=source_id,
                platform=platform,
                status="error",
                error_code=type(exc).__name__,
                error_detail=str(exc)[:240],
                duration_ms=elapsed_ms,
            )

    def fetch(self, ctx: RunContext) -> list[SourceRunResult]:
        feeds = self._resolve_feeds()
        if not feeds:
            return [
                SourceRunResult(
                    source_id="rss:opml",
                    platform="rss",
                    status="empty",
                    error_detail="未配置任何公开 RSS 订阅源",
                )
            ]

        if self._lookback_hours_override is not None:
            win_end = dt.datetime.fromisoformat(ctx.window_end)
            win_start = win_end - dt.timedelta(hours=self._lookback_hours_override)
        else:
            win_start = dt.datetime.fromisoformat(ctx.window_start)

        if len(feeds) == 1 or self._max_workers == 1:
            return [self._fetch_one(f, ctx, win_start) for f in feeds]

        with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
            return list(pool.map(lambda f: self._fetch_one(f, ctx, win_start), feeds))
