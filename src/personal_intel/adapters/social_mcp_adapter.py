"""daily_social_reader 1.7.1 只读 MCP 客户端封装与安全边界强制校验。"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Protocol

from ..models import CollectedItem, SourceRunResult
from ..rules import build_search_url, make_source_key, normalize_url
from ..safety import patch_windows_no_window_popen, silent_subprocess_kwargs
from .base import RunContext, SourceAdapter

# 只读白名单：绝不引入写操作或敏感通知读取
ALLOWED_MCP_TOOLS = frozenset({"social_status", "social_search", "social_read"})
STOP_ERROR_CODES = frozenset(
    {
        "login_required",
        "login_or_verification_required",
        "verification_required",
        "minimize_failed",
        "user_takeover",
        "window_restored",
        "version_mismatch",
    }
)


class SocialReaderClient(Protocol):
    """抽象双站只读客户端，便于真机 MCP 与离线 mock 测试共享完全一致的校验逻辑。"""

    def social_status(self) -> dict[str, Any]: ...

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


def validate_social_status(status: dict[str, Any], expected_version: str = "1.7.1") -> tuple[bool, str | None, str]:
    """严格核验 1.7.1 最小化独立窗口前提，任一项不符立即阻止访问网站。"""
    err = _extract_error_code(status)
    if err:
        return False, err, f"social_status 返回错误: {err}"
    if not status.get("connected"):
        return False, "extension_disconnected", "双站扩展未连接，跳过站内访问"
    version = str(status.get("version") or "")
    if version != expected_version:
        return False, "version_mismatch", f"扩展版本为 {version}，要求 {expected_version}（请在 chrome://extensions 手动重载）"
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
    """真机连接本机 daily_social_reader server.py 的无黑窗只读 MCP 客户端（按需启用）。"""

    def __init__(self, python_exe: str | Path, server_script: str | Path) -> None:
        self.python_exe = str(python_exe)
        self.server_script = str(server_script)

    def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in ALLOWED_MCP_TOOLS:
            raise PermissionError(f"只读策略禁止调用未在白名单的工具: {name}")
        return asyncio.run(self._call_tool_async(name, arguments))

    async def _call_tool_async(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError as exc:
            return {"error": "mcp_package_missing", "detail": str(exc)}

        # Windows 无黑窗子进程防护：临时包装 Popen / anyio 环境确保隐藏控制台
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        params = StdioServerParameters(
            command=self.python_exe,
            args=["-B", "-X", "utf8", self.server_script],
            env=env,
        )
        # 确保任何底层子进程在 Windows 下均附加 CREATE_NO_WINDOW，彻底杜绝闪黑窗
        _ = silent_subprocess_kwargs()
        with patch_windows_no_window_popen():
            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    result = await session.call_tool(name, arguments)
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

    def social_search(self, *, site: str, keyword: str, limit: int = 10, scrolls: int = 0) -> dict[str, Any]:
        return self._call_tool(
            "social_search",
            {"site": site, "keyword": keyword, "limit": limit, "scrolls": scrolls},
        )

    def social_read(self, *, url: str) -> dict[str, Any]:
        return self._call_tool("social_read", {"url": url})


class SocialMcpAdapter(SourceAdapter):
    """复用 daily_social_reader 1.7.1 的受控只读适配器，严格串行与单站故障隔离。"""

    source_kind = "social"

    def __init__(
        self,
        client: SocialReaderClient,
        *,
        sites: list[str] | None = None,
        queries_by_site: dict[str, list[str]] | None = None,
        expected_version: str = "1.7.1",
        search_limit: int = 10,
        read_top_n: int = 2,
    ) -> None:
        self._client = client
        self._sites = sites or ["xiaohongshu", "zhihu"]
        self._queries_by_site = queries_by_site
        self._expected_version = expected_version
        self._search_limit = search_limit
        self._read_top_n = read_top_n

    def _build_queries(self, ctx: RunContext) -> list[str]:
        career = ctx.effective_profile.get("lanes", {}).get("career", {})
        if not career.get("enabled", True):
            return []
        terms = career.get("terms", [])[:2]
        angles = career.get("angles", [])[:1]
        if not terms:
            return []
        angle = angles[0] if angles else "实习 面经"
        return [f"{t} {angle}".strip() for t in terms]

    def fetch(self, ctx: RunContext) -> list[SourceRunResult]:
        # 1. 开始前严格核对 social_status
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

        ok, err_code, reason = validate_social_status(status_resp, self._expected_version)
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

        # 2. 按站点串行执行，任一站遇登录/验证/最小化失败立即停该站，继续下一站
        results: list[SourceRunResult] = []
        default_queries = self._build_queries(ctx)
        for site in self._sites:
            t0 = time.perf_counter()
            source_id = f"social:{site}"
            queries = (
                self._queries_by_site.get(site, default_queries)
                if self._queries_by_site is not None
                else default_queries
            )
            if not queries:
                results.append(
                    SourceRunResult(
                        source_id=source_id,
                        platform=site,
                        status="empty",
                        error_detail="当日生效配置无启用搜索词",
                    )
                )
                continue

            site_items: list[CollectedItem] = []
            seen_keys: set[str] = set()
            blocked_code: str | None = None
            blocked_detail: str | None = None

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
                    break

                err = _extract_error_code(sr)
                if err:
                    blocked_code = err
                    blocked_detail = str(sr.get("detail") or sr.get("message") or err)
                    # 登录、验证、最小化失败或接管，立刻停止该站绝不重试
                    break

                raw_items = sr.get("items") or []
                for idx, raw in enumerate(raw_items):
                    url = normalize_url(str(raw.get("url") or raw.get("canonical_url") or ""))
                    pid = _extract_post_id(site, raw, url)
                    source_key, post_id = make_source_key(site, pid or None, url)
                    if source_key in seen_keys:
                        continue
                    seen_keys.add(source_key)

                    title = str(raw.get("title") or "").strip()
                    author = str(raw.get("author") or raw.get("author_name") or "").strip()
                    author_id = str(raw.get("author_id") or "").strip()
                    author_url = normalize_url(str(raw.get("author_url") or ""))
                    text = str(raw.get("text") or raw.get("excerpt") or "").strip()
                    truncated = False
                    comment_status: dict[str, Any] = {}

                    # 仅对前 N 条按需抽读正文（不批量拉图与海量评论）
                    if idx < self._read_top_n and url:
                        detail = self._client.social_read(url=url)
                        d_err = _extract_error_code(detail)
                        if d_err in STOP_ERROR_CODES:
                            blocked_code = d_err
                            blocked_detail = str(detail.get("detail") or d_err)
                            break
                        if not d_err:
                            text = str(detail.get("text") or text)
                            truncated = bool(detail.get("truncated", False))
                            author = str(detail.get("author") or author)
                            author_id = str(detail.get("author_id") or author_id)
                            author_url = normalize_url(str(detail.get("author_url") or author_url))
                            if isinstance(detail.get("comment_status"), dict):
                                comment_status = detail["comment_status"]

                    site_items.append(
                        CollectedItem(
                            source_key=source_key,
                            platform=site,
                            post_id=post_id,
                            lane="career",
                            region="cn_mainland",
                            title=title or "(无标题)",
                            author=author,
                            author_id=author_id,
                            author_url=author_url,
                            canonical_url=url,
                            direct_status="unchecked",
                            search_url=build_search_url(site, title),
                            published_display=raw.get("published_display"),
                            published_at=raw.get("published_at"),
                            captured_at=ctx.captured_at,
                            text=text,
                            summary=text[:240],
                            truncated=truncated,
                            comment_status=comment_status,
                            source_id=source_id,
                        )
                    )
                if blocked_code:
                    break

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
