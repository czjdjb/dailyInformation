"""daily_social_reader 1.7.4 只读 MCP 客户端封装：严格单窗口复用、首页刷流（social_feed）+ 搜索补盲与跨站全局熔断。"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Protocol

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))

from ..models import CollectedItem, SourceRunResult
from ..rules import build_search_url, is_feed_card_promising, make_source_key, normalize_url
from ..safety import patch_windows_no_window_popen, silent_subprocess_kwargs
from .base import RunContext, SourceAdapter

# 严格只读白名单（1.7.2+ 支持 social_feed 刷首页推荐流）
ALLOWED_MCP_TOOLS = frozenset({"social_status", "social_search", "social_read", "social_feed"})
# 仅阻断当前站点的错误（例如小红书未登录，但知乎仍可在同一专用窗口继续）
SITE_STOP_ERROR_CODES = frozenset(
    {
        "login_required",
        "login_or_verification_required",
        "verification_required",
    }
)
# 触发跨站点全局熔断的窗口/连接/版本硬错误（任一站点命中即刻停止后续所有站点，严禁继续建窗）
GLOBAL_STOP_ERROR_CODES = frozenset(
    {
        "minimize_failed",
        "user_takeover",
        "window_restored",
        "version_mismatch",
        "extension_disconnected",
        "chrome_disconnected",
        "mcp_unavailable",
    }
)
STOP_ERROR_CODES = SITE_STOP_ERROR_CODES | GLOBAL_STOP_ERROR_CODES
GLOBAL_STOP_NEEDLES = (
    "minimized window unavailable",
    "taken over",
    "reload the minimized-window extension",
    "chrome disconnected",
    "another read is in progress",
    "no response. check that the extension",
    "disconnected",
)


def _is_global_stop_error(err: str | None) -> bool:
    if not err:
        return False
    if err in GLOBAL_STOP_ERROR_CODES:
        return True
    low = err.lower()
    return any(needle in low for needle in GLOBAL_STOP_NEEDLES)


def _is_stop_error(err: str | None) -> bool:
    if not err:
        return False
    return err in STOP_ERROR_CODES or _is_global_stop_error(err)


def _parse_semver(raw: str) -> tuple[int, ...] | None:
    m = re.fullmatch(r"\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?\s*", str(raw or ""))
    if not m:
        return None
    return tuple(int(g or 0) for g in m.groups())


class SocialReaderClient(Protocol):
    """抽象双站只读客户端，便于真机 MCP 与离线 mock 测试共享完全一致的校验逻辑。"""

    def social_status(self) -> dict[str, Any]: ...

    def social_feed(self, *, site: str, limit: int = 30, scrolls: int = 3) -> dict[str, Any]: ...

    def social_search(self, *, site: str, keyword: str, limit: int = 10, scrolls: int = 0) -> dict[str, Any]: ...

    def social_read(self, *, url: str) -> dict[str, Any]: ...


def _extract_error_code(payload: dict[str, Any]) -> str | None:
    err = payload.get("error") or payload.get("error_code") or payload.get("code")
    if isinstance(err, str) and err.strip():
        return err.strip()
    if isinstance(err, dict):
        return str(err.get("code") or err.get("message") or "unknown_error")
    return None


def _extract_post_id(site: str, item: dict[str, Any], url: str) -> str:
    for key in ("post_id", "note_id", "id", "answer_id", "article_id"):
        val = item.get(key)
        if val:
            return str(val).strip()
    if site == "xiaohongshu":
        m = re.search(r"/explore/([0-9a-zA-Z]+)", url)
        if m:
            return m.group(1)
    if site == "zhihu":
        m = re.search(r"/(?:answer|p|question)/(\d+)", url)
        if m:
            return m.group(1)
    return ""


def _extract_author_id(site: str, item: dict[str, Any], author_url: str) -> str:
    if item.get("author_id"):
        return str(item["author_id"]).strip()
    if site == "xiaohongshu" and author_url:
        m = re.search(r"/user/profile/([0-9a-fA-F]{24})", author_url)
        if m:
            return m.group(1)
    if site == "zhihu" and author_url:
        m = re.search(r"/people/([^/?#]+)", author_url)
        if m:
            return m.group(1)
    return ""


def parse_cn_published_at(raw: str | None, ref_dt: dt.datetime) -> str | None:
    """解析小红书/知乎常见的中文相对或绝对发布时间，返回带上海时区的 ISO 时间字符串。"""
    if not raw or not str(raw).strip():
        return None
    text = re.sub(r"\s+", " ", str(raw)).strip()
    if ref_dt.tzinfo is None:
        ref_dt = ref_dt.replace(tzinfo=SHANGHAI_TZ)
    else:
        ref_dt = ref_dt.astimezone(SHANGHAI_TZ)

    # 1. 完整年月日：如 "编辑于 2026-08-31 04:16・北京" / "2025-12-12"
    m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})(?:日)?(?:\s+(\d{1,2}):(\d{2}))?", text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4)) if m.group(4) is not None else 12
        mm = int(m.group(5)) if m.group(5) is not None else 0
        try:
            return dt.datetime(y, mo, d, hh, mm, tzinfo=SHANGHAI_TZ).isoformat(timespec="seconds")
        except ValueError:
            return None

    # 2. 相对时间：刚刚 / X分钟前 / X小时前 / 昨天 / 前天 / X天前
    if "刚刚" in text:
        return ref_dt.isoformat(timespec="seconds")
    m = re.search(r"(\d+)\s*分钟前", text)
    if m:
        return (ref_dt - dt.timedelta(minutes=int(m.group(1)))).isoformat(timespec="seconds")
    m = re.search(r"(\d+)\s*小时前", text)
    if m:
        return (ref_dt - dt.timedelta(hours=int(m.group(1)))).isoformat(timespec="seconds")
    m = re.search(r"(昨天|前天)(?:\s+(\d{1,2}):(\d{2}))?", text)
    if m:
        delta_days = 1 if m.group(1) == "昨天" else 2
        base_d = (ref_dt - dt.timedelta(days=delta_days)).date()
        hh = int(m.group(2)) if m.group(2) is not None else 12
        mm = int(m.group(3)) if m.group(3) is not None else 0
        try:
            return dt.datetime(base_d.year, base_d.month, base_d.day, hh, mm, tzinfo=SHANGHAI_TZ).isoformat(
                timespec="seconds"
            )
        except ValueError:
            return None
    m = re.search(r"(\d+)\s*天前", text)
    if m:
        return (ref_dt - dt.timedelta(days=int(m.group(1)))).isoformat(timespec="seconds")

    # 3. 省略年份的月-日：如 "12-14 北京" / "08-10"
    m = re.search(r"(?<!\d)(\d{1,2})-(\d{1,2})(?!\d)", text)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        y = ref_dt.year
        try:
            cand = dt.datetime(y, mo, d, 12, 0, tzinfo=SHANGHAI_TZ)
        except ValueError:
            return None
        if cand > ref_dt + dt.timedelta(days=2):
            try:
                cand = dt.datetime(y - 1, mo, d, 12, 0, tzinfo=SHANGHAI_TZ)
            except ValueError:
                return None
        return cand.isoformat(timespec="seconds")
    return None


def _clean_social_title(raw_title: str, author: str = "") -> str:
    """清理多行卡片标题；若仅由作者名+相对时间+点赞数拼成，返回空串以便剔除无标题噪点。"""
    if not raw_title:
        return ""
    lines = [ln.strip() for ln in str(raw_title).splitlines() if ln.strip()]
    if not lines:
        return ""
    if len(lines) >= 2:
        # 过滤类似 ["寒拾", "5天前", "83"] 的无标题小红书卡片
        non_meta = [
            ln
            for ln in lines
            if ln != author.strip()
            and not re.fullmatch(r"(?:\d+[\d.万千]*|刚刚|\d+\s*(?:分钟|小时|天)前|昨天.*|\d{1,2}-\d{1,2})", ln)
        ]
        if not non_meta:
            return ""
        return " ".join(non_meta)
    return lines[0]


def _candidate_freshness_key(mode_tag: str, site: str, raw: dict[str, Any], ref_dt: dt.datetime) -> tuple[int, float, int]:
    """决定 social_read 优先顺序：首页 feed 优先，其次按发布时间越新越优先，无时间时按知乎单调文章 ID 越新越优先。"""
    mode_rank = 1 if mode_tag == "feed" else 0
    pub_iso = raw.get("published_at") or parse_cn_published_at(raw.get("date") or raw.get("published_display"), ref_dt)
    ts = 0.0
    if pub_iso:
        try:
            ts = dt.datetime.fromisoformat(str(pub_iso)).timestamp()
        except ValueError:
            ts = 0.0
    # 超过 120 天的搜索旧帖放最后，避免抢占 read_top_n 名额
    if mode_tag == "search" and ts > 0 and (ref_dt.timestamp() - ts) > 120 * 86400:
        mode_rank = -1
    numeric_id = 0
    if site == "zhihu":
        url = str(raw.get("url") or raw.get("canonical_url") or "")
        m = re.search(r"/(?:p|answer|question)/(\d+)", url)
        if m:
            numeric_id = int(m.group(1))
    return (mode_rank, ts, numeric_id)


def validate_social_status(
    status: dict[str, Any],
    *,
    expected_version: str = "1.7.4",
    require_feed: bool = False,
) -> tuple[bool, str | None, str]:
    """严格核验最小化独立窗口前提，任一项不符立即阻止访问网站。"""
    err = _extract_error_code(status)
    if err:
        return False, err, f"social_status 返回错误: {err}"
    if not status.get("connected"):
        return False, "extension_disconnected", "双站扩展未连接，跳过站内访问"
    version = str(status.get("version") or "")
    cur_ver = _parse_semver(version)
    exp_ver = _parse_semver(expected_version)
    min_feed_ver = (1, 7, 2)
    version_ok = (
        cur_ver is not None
        and exp_ver is not None
        and cur_ver >= exp_ver
        and (not require_feed or cur_ver >= min_feed_ver)
    )
    if not version_ok:
        return (
            False,
            "version_mismatch",
            f"扩展版本为 {version or 'unknown'}，要求 >= {expected_version}（请在 chrome://extensions 手动刷新扩展）",
        )
    if status.get("window_mode") != "dedicated_window":
        return False, "invalid_window_mode", f"window_mode={status.get('window_mode')}，拒绝回退到非独立窗口模式"
    if status.get("minimize_required") is not True:
        return False, "minimize_not_required", "未启用 minimize_required=true，停止访问以防弹窗"
    if status.get("busy") is True:
        return False, "extension_busy", "扩展当前忙碌（busy=true），跳过本批防止窗口冲突"
    if int(status.get("managed_windows", 0)) != 0:
        return False, "managed_windows_nonzero", "开始前 managed_windows 不为 0，存在未回收任务窗口，停止访问"
    return True, None, "ok"


class StdioSocialMcpClient:
    """真机连接本机 daily_social_reader server.py 的无黑窗只读 MCP 客户端（单会话复用同一个最小化窗口）。"""

    def __init__(self, python_exe: str | Path, server_script: str | Path) -> None:
        self.python_exe = str(python_exe)
        self.server_script = str(server_script)
        self._thread: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready_evt: Any = None
        self._stop_evt: Any = None
        self._session: Any = None
        self._init_error: str | None = None

    def open(self) -> None:
        if self._session is not None:
            return
        import threading

        self._ready_evt = threading.Event()
        self._init_error = None

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            try:
                loop.run_until_complete(self._session_main())
            except Exception as exc:
                self._init_error = str(exc)
                self._ready_evt.set()
            finally:
                loop.close()

        self._thread = threading.Thread(target=_runner, daemon=True)
        self._thread.start()
        self._ready_evt.wait(timeout=20)
        if self._init_error:
            raise RuntimeError(self._init_error)

    async def _session_main(self) -> None:
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError as exc:
            self._init_error = f"mcp_package_missing: {exc}"
            self._ready_evt.set()
            return

        self._stop_evt = asyncio.Event()
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        params = StdioServerParameters(
            command=self.python_exe,
            args=["-B", "-X", "utf8", self.server_script],
            env=env,
        )
        _ = silent_subprocess_kwargs()
        with patch_windows_no_window_popen():
            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    self._session = session
                    self._ready_evt.set()
                    await self._stop_evt.wait()
                    self._session = None

    def close(self) -> None:
        if self._loop and self._stop_evt:
            try:
                self._loop.call_soon_threadsafe(self._stop_evt.set)
            except Exception:
                pass
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None
        self._loop = None
        self._stop_evt = None
        self._session = None

    def __enter__(self) -> "StdioSocialMcpClient":
        self.open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in ALLOWED_MCP_TOOLS:
            raise PermissionError(f"只读策略禁止调用未在白名单的工具: {name}")
        auto_open = self._session is None
        if auto_open:
            self.open()
        try:
            assert self._loop is not None and self._session is not None
            fut = asyncio.run_coroutine_threadsafe(
                self._invoke_on_session(name, arguments),
                self._loop,
            )
            return fut.result(timeout=95)
        finally:
            if auto_open:
                self.close()

    async def _invoke_on_session(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self._session.call_tool(name, arguments)
        texts = [
            getattr(block, "text", "")
            for block in getattr(result, "content", [])
            if getattr(block, "text", "")
        ]
        joined = "\n".join(texts).strip()
        if not joined:
            return {"error": "empty_mcp_response"}
        try:
            return json.loads(joined)
        except json.JSONDecodeError:
            return {"error": "non_json_response", "detail": joined[:300]}

    def social_status(self) -> dict[str, Any]:
        return self._call_tool("social_status", {})

    def social_feed(self, *, site: str, limit: int = 30, scrolls: int = 3) -> dict[str, Any]:
        return self._call_tool("social_feed", {"site": site, "limit": limit, "scrolls": scrolls})

    def social_search(self, *, site: str, keyword: str, limit: int = 10, scrolls: int = 0) -> dict[str, Any]:
        return self._call_tool(
            "social_search",
            {"site": site, "keyword": keyword, "limit": limit, "scrolls": scrolls},
        )

    def social_read(self, *, url: str) -> dict[str, Any]:
        return self._call_tool("social_read", {"url": url})


class SocialMcpAdapter(SourceAdapter):
    """复用 daily_social_reader 1.7.4：严格单窗口复用、首页推荐流漏斗初筛为主 + 轻量搜索补盲，只对精选读取正文与评论。"""

    source_kind = "social"

    def __init__(
        self,
        client: SocialReaderClient,
        *,
        sites: list[str] | None = None,
        feed_enabled: bool = True,
        feed_limit: int = 30,
        feed_scrolls: int = 3,
        search_enabled: bool = True,
        queries_by_site: dict[str, list[str]] | None = None,
        expected_version: str = "1.7.4",
        search_limit: int = 10,
        read_top_n: int = 5,
        max_queries_per_site: int = 2,
    ) -> None:
        self._client = client
        self._sites = sites or ["xiaohongshu", "zhihu"]
        self._feed_enabled = feed_enabled
        self._feed_limit = feed_limit
        self._feed_scrolls = feed_scrolls
        self._search_enabled = search_enabled
        self._queries_by_site = queries_by_site
        self._expected_version = expected_version
        self._search_limit = search_limit
        self._read_top_n = read_top_n
        self._max_queries_per_site = max(1, int(max_queries_per_site))

    def _build_queries(self, ctx: RunContext) -> list[str]:
        career = ctx.effective_profile.get("lanes", {}).get("career", {})
        if not career.get("enabled", True):
            return []
        terms = career.get("terms", [])[: self._max_queries_per_site]
        angles = career.get("angles", [])[:1]
        if not terms:
            return []
        angle = angles[0] if angles else "实习 面经"
        return [f"{t} {angle}".strip() for t in terms]

    def fetch(self, ctx: RunContext) -> list[SourceRunResult]:
        opened_here = False
        if hasattr(self._client, "open") and hasattr(self._client, "close"):
            try:
                self._client.open()  # type: ignore[attr-defined]
                opened_here = True
            except Exception as exc:
                return [
                    SourceRunResult(
                        source_id=f"social:{site}",
                        platform=site,
                        status="blocked",
                        error_code="mcp_unavailable",
                        error_detail=str(exc),
                    )
                    for site in self._sites
                ]
        try:
            return self._fetch_connected(ctx)
        finally:
            if opened_here:
                self._client.close()  # type: ignore[attr-defined]

    def _fetch_connected(self, ctx: RunContext) -> list[SourceRunResult]:
        try:
            status_resp = self._client.social_status()
        except Exception as exc:
            return [
                SourceRunResult(
                    source_id=f"social:{site}",
                    platform=site,
                    status="blocked",
                    error_code="mcp_unavailable",
                    error_detail=str(exc),
                )
                for site in self._sites
            ]

        ok, err_code, reason = validate_social_status(
            status_resp,
            expected_version=self._expected_version,
            require_feed=self._feed_enabled,
        )
        if not ok:
            return [
                SourceRunResult(
                    source_id=f"social:{site}",
                    platform=site,
                    status="blocked",
                    error_code=err_code,
                    error_detail=reason,
                )
                for site in self._sites
            ]

        results: list[SourceRunResult] = []
        default_queries = self._build_queries(ctx)
        global_stop_code: str | None = None
        global_stop_detail: str | None = None

        for site in self._sites:
            source_id = f"social:{site}"
            if global_stop_code:
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform=site,
                        status="blocked",
                        error_code=global_stop_code,
                        error_detail=f"前序站点触发全局窗口/连接熔断，已跳过本站点: {global_stop_detail or global_stop_code}",
                    )
                )
                continue

            t0 = time.perf_counter()
            candidates: list[tuple[str, dict[str, Any]]] = []
            seen_keys: set[str] = set()
            blocked_code: str | None = None
            blocked_detail: str | None = None
            feed_warning: str | None = None
            ref_dt = dt.datetime.fromisoformat(ctx.captured_at)

            # 第 1 步：刷首页推荐流（主力发现高相关自然推送）
            if self._feed_enabled:
                try:
                    fr = self._client.social_feed(
                        site=site,
                        limit=self._feed_limit,
                        scrolls=self._feed_scrolls,
                    )
                except Exception as exc:
                    blocked_code = "feed_exception"
                    blocked_detail = str(exc)
                    global_stop_code = blocked_code
                    global_stop_detail = blocked_detail
                    fr = {}

                if not blocked_code:
                    ferr = _extract_error_code(fr)
                    if ferr:
                        detail_msg = str(fr.get("detail") or fr.get("message") or ferr)
                        if _is_global_stop_error(ferr):
                            blocked_code = ferr
                            blocked_detail = detail_msg
                            global_stop_code = ferr
                            global_stop_detail = detail_msg
                        elif _is_stop_error(ferr) or not self._search_enabled:
                            blocked_code = ferr
                            blocked_detail = detail_msg
                        else:
                            feed_warning = detail_msg
                    else:
                        for raw in fr.get("items") or []:
                            # 漏斗初筛：无关生活帖/强广告在进详情页前直接过滤，绝不点击
                            promising, _why = is_feed_card_promising(raw, ctx.effective_profile)
                            if not promising:
                                continue
                            cleaned_t = _clean_social_title(str(raw.get("title") or ""), str(raw.get("author") or ""))
                            if not cleaned_t:
                                continue
                            raw_copy = dict(raw)
                            raw_copy["title"] = cleaned_t
                            url = normalize_url(str(raw_copy.get("url") or raw_copy.get("canonical_url") or ""))
                            pid = _extract_post_id(site, raw_copy, url)
                            skey, _ = make_source_key(site, pid or None, url)
                            if skey in seen_keys:
                                continue
                            seen_keys.add(skey)
                            candidates.append(("feed", raw_copy))

            # 第 2 步：轻量搜索补盲（若首页未被风控/登录/窗口熔断阻断）
            if not blocked_code and self._search_enabled:
                queries = (
                    self._queries_by_site.get(site, default_queries)
                    if self._queries_by_site is not None
                    else default_queries
                )
                for kw in queries:
                    try:
                        sr = self._client.social_search(
                            site=site,
                            keyword=kw,
                            limit=self._search_limit,
                            scrolls=0,
                        )
                    except Exception as exc:
                        blocked_code = "search_exception"
                        blocked_detail = str(exc)
                        global_stop_code = blocked_code
                        global_stop_detail = blocked_detail
                        break
                    serr = _extract_error_code(sr)
                    if serr:
                        blocked_code = serr
                        blocked_detail = str(sr.get("detail") or sr.get("message") or serr)
                        if _is_global_stop_error(serr):
                            global_stop_code = serr
                            global_stop_detail = blocked_detail
                        break
                    for raw in sr.get("items") or []:
                        cleaned_t = _clean_social_title(str(raw.get("title") or ""), str(raw.get("author") or ""))
                        if not cleaned_t:
                            continue
                        raw_copy = dict(raw)
                        raw_copy["title"] = cleaned_t
                        url = normalize_url(str(raw_copy.get("url") or raw_copy.get("canonical_url") or ""))
                        pid = _extract_post_id(site, raw_copy, url)
                        skey, _ = make_source_key(site, pid or None, url)
                        if skey in seen_keys:
                            continue
                        seen_keys.add(skey)
                        candidates.append(("search", raw_copy))

            # 优先将有限的详情页读取配额分配给：首页 feed > 最新鲜的近期帖子 > 较新文章 ID（避免陈年旧帖占光配额）
            candidates.sort(
                key=lambda pair: _candidate_freshness_key(pair[0], site, pair[1], ref_dt),
                reverse=True,
            )

            # 第 3 步：仅对筛出的前 read_top_n 条高相关候选进入详情页读取完整正文与评论预览
            site_items: list[CollectedItem] = []
            read_count = 0
            for mode_tag, raw in candidates:
                url = normalize_url(str(raw.get("url") or raw.get("canonical_url") or ""))
                pid = _extract_post_id(site, raw, url)
                source_key, post_id = make_source_key(site, pid or None, url)
                title = _clean_social_title(str(raw.get("title") or ""), str(raw.get("author") or ""))
                author = str(raw.get("author") or raw.get("author_name") or "").strip()
                author_url = normalize_url(str(raw.get("author_url") or ""))
                author_id = _extract_author_id(site, raw, author_url)
                text = str(raw.get("text") or raw.get("excerpt") or "").strip()
                pub_display = raw.get("date") or raw.get("published_display")
                truncated = False
                comment_status: dict[str, Any] = {}
                comments_preview: list[dict[str, Any]] = []

                if not blocked_code and read_count < self._read_top_n and url:
                    read_count += 1
                    read_exc = False
                    try:
                        detail = self._client.social_read(url=url)
                    except Exception as exc:
                        detail = {"error": str(exc)}
                        read_exc = True
                    d_err = _extract_error_code(detail)
                    if read_exc or _is_global_stop_error(d_err):
                        blocked_code = d_err or "read_exception"
                        blocked_detail = str(detail.get("detail") or blocked_code)
                        global_stop_code = blocked_code
                        global_stop_detail = blocked_detail
                    elif _is_stop_error(d_err):
                        blocked_code = d_err
                        blocked_detail = str(detail.get("detail") or d_err)
                    elif not d_err:
                        title = _clean_social_title(str(detail.get("title") or title), author) or title
                        text = str(detail.get("text") or text).strip()
                        truncated = bool(detail.get("truncated", False))
                        author = str(detail.get("author") or author).strip()
                        author_url = normalize_url(str(detail.get("author_url") or author_url))
                        author_id = _extract_author_id(site, detail, author_url) or author_id
                        pub_display = detail.get("date") or pub_display
                        if isinstance(detail.get("comment_status"), dict):
                            comment_status = detail["comment_status"]
                        if isinstance(detail.get("comments"), list):
                            comments_preview = [
                                {
                                    "author": str(c.get("author") or ""),
                                    "text": str(c.get("text") or "")[:400],
                                    "reply": bool(c.get("reply", False)),
                                    "likes": str(c.get("likes") or ""),
                                }
                                for c in detail["comments"][:10]
                                if isinstance(c, dict) and str(c.get("text") or "").strip()
                            ]

                pub_iso = raw.get("published_at") or parse_cn_published_at(
                    str(pub_display) if pub_display else None,
                    ref_dt,
                )
                site_items.append(
                    CollectedItem(
                        source_key=source_key,
                        platform=site,
                        post_id=post_id,
                        lane="unclassified",
                        region="cn_mainland",
                        title=title or "(无标题)",
                        author=author,
                        author_id=author_id,
                        author_url=author_url,
                        canonical_url=url,
                        direct_status="unchecked",
                        search_url=build_search_url(site, title),
                        published_display=str(pub_display) if pub_display else None,
                        published_at=pub_iso,
                        captured_at=ctx.captured_at,
                        text=text,
                        summary=text[:300],
                        truncated=truncated,
                        comment_status=comment_status,
                        comments_preview=comments_preview,
                        discovery_mode=mode_tag,
                        source_id=source_id,
                    )
                )

            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            if blocked_code:
                status = "partial" if site_items else "blocked"
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform=site,
                        status=status,
                        items=site_items,
                        fetched_count=len(site_items),
                        error_code=blocked_code,
                        error_detail=blocked_detail,
                        duration_ms=elapsed_ms,
                    )
                )
            elif feed_warning:
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform=site,
                        status="partial" if site_items else "blocked",
                        items=site_items,
                        fetched_count=len(site_items),
                        error_code="feed_fallback_search",
                        error_detail=f"首页推荐流失败已降级搜索: {feed_warning}",
                        duration_ms=elapsed_ms,
                    )
                )
            else:
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform=site,
                        status="ok" if site_items else "empty",
                        items=site_items,
                        fetched_count=len(site_items),
                        duration_ms=elapsed_ms,
                    )
                )
        return results
