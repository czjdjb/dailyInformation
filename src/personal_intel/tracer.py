"""404 同 ID 降级回查器与日报序号跨会话定位。"""

from __future__ import annotations

from typing import Any, Protocol

from .models import TraceResult
from .store import IntelStore


class TraceVerifier(Protocol):
    """可注入的链接与同 ID 验证后端（真机接双站只读接口，离线测试接模拟后端）。"""

    def check_direct_url(self, platform: str, canonical_url: str, expected_post_id: str) -> tuple[bool, str]: ...

    def search_by_title(self, platform: str, title: str) -> list[dict[str, Any]]: ...

    def list_author_posts(self, platform: str, author_url: str, author_id: str) -> list[dict[str, Any]]: ...


def trace_source_key(
    store: IntelStore,
    source_key: str,
    *,
    verifier: TraceVerifier | None = None,
) -> TraceResult | None:
    """对单条原帖执行 4 级降级回查：直链 -> 标题搜索同 ID -> 作者主页同 ID -> 本地快照。"""
    item = store.get_post(source_key)
    if item is None:
        return None

    verified_paths = list(item.verified_paths)
    direct_status = item.direct_status

    if verifier is None:
        return TraceResult(
            source_key=item.source_key,
            post_id=item.post_id,
            platform=item.platform,
            title=item.title,
            author=item.author,
            author_url=item.author_url,
            canonical_url=item.canonical_url,
            search_url=item.search_url,
            direct_status=direct_status,
            resolved_via="unverified_local_snapshot",
            verified=False,
            verified_url=None,
            verified_paths=verified_paths,
            local_summary=item.summary or item.text[:240],
            ad_signals=item.ad_signals,
            review_status=item.review_status,
            gap_note="仅读取本地历史档案，未执行在线直链复核",
        )

    # 第 1 级：核查干净直链
    direct_ok, status_label = verifier.check_direct_url(item.platform, item.canonical_url, item.post_id)
    direct_status = status_label
    if direct_ok:
        if "direct_url" not in verified_paths:
            verified_paths.append("direct_url")
        store.update_post_verification(
            item.source_key,
            direct_status=direct_status,
            verified_paths=verified_paths,
        )
        return TraceResult(
            source_key=item.source_key,
            post_id=item.post_id,
            platform=item.platform,
            title=item.title,
            author=item.author,
            author_url=item.author_url,
            canonical_url=item.canonical_url,
            search_url=item.search_url,
            direct_status=direct_status,
            resolved_via="canonical_url",
            verified=True,
            verified_url=item.canonical_url,
            verified_paths=verified_paths,
            local_summary=item.summary or item.text[:240],
            ad_signals=item.ad_signals,
            review_status=item.review_status,
        )

    # 第 2 级：直链失效 -> 精确标题搜索，严格比对 post_id 相同才算命中
    title_candidates = verifier.search_by_title(item.platform, item.title)
    for cand in title_candidates:
        if str(cand.get("post_id") or "").strip() == item.post_id:
            if "title_search_same_id" not in verified_paths:
                verified_paths.append("title_search_same_id")
            store.update_post_verification(
                item.source_key,
                direct_status=direct_status,
                verified_paths=verified_paths,
            )
            return TraceResult(
                source_key=item.source_key,
                post_id=item.post_id,
                platform=item.platform,
                title=item.title,
                author=item.author,
                author_url=item.author_url,
                canonical_url=item.canonical_url,
                search_url=item.search_url,
                direct_status=direct_status,
                resolved_via="title_search_same_id",
                verified=True,
                verified_url=item.search_url,
                verified_paths=verified_paths,
                local_summary=item.summary or item.text[:240],
                ad_signals=item.ad_signals,
                review_status=item.review_status,
                gap_note=f"直链状态 {direct_status}，已通过精确标题搜索命中同一 post_id={item.post_id}（不持久化临时令牌）",
            )

    # 第 3 级：标题搜索未命中 -> 作者主页列表，严格比对 post_id 相同才算命中
    if item.author_url or item.author_id:
        profile_candidates = verifier.list_author_posts(item.platform, item.author_url, item.author_id)
        for cand in profile_candidates:
            if str(cand.get("post_id") or "").strip() == item.post_id:
                if "author_profile_same_id" not in verified_paths:
                    verified_paths.append("author_profile_same_id")
                store.update_post_verification(
                    item.source_key,
                    direct_status=direct_status,
                    verified_paths=verified_paths,
                )
                return TraceResult(
                    source_key=item.source_key,
                    post_id=item.post_id,
                    platform=item.platform,
                    title=item.title,
                    author=item.author,
                    author_url=item.author_url,
                    canonical_url=item.canonical_url,
                    search_url=item.search_url,
                    direct_status=direct_status,
                    resolved_via="author_profile_same_id",
                    verified=True,
                    verified_url=item.author_url,
                    verified_paths=verified_paths,
                    local_summary=item.summary or item.text[:240],
                    ad_signals=item.ad_signals,
                    review_status=item.review_status,
                    gap_note=f"直链状态 {direct_status} 且标题搜索未命中，已通过作者主页命中同一 post_id={item.post_id}",
                )

    # 第 4 级：全部回查均未命中相同 post_id -> 返回本地历史证据并明确未复核，绝不用相似标题冒充
    store.update_post_verification(
        item.source_key,
        direct_status=direct_status,
        verified_paths=verified_paths,
    )
    return TraceResult(
        source_key=item.source_key,
        post_id=item.post_id,
        platform=item.platform,
        title=item.title,
        author=item.author,
        author_url=item.author_url,
        canonical_url=item.canonical_url,
        search_url=item.search_url,
        direct_status=direct_status,
        resolved_via="unverified_local_snapshot",
        verified=False,
        verified_url=None,
        verified_paths=verified_paths,
        local_summary=item.summary or item.text[:240],
        ad_signals=item.ad_signals,
        review_status=item.review_status,
        gap_note=(
            f"直链状态 {direct_status}，精确标题搜索与作者主页均未命中相同 post_id={item.post_id}；"
            "仅展示本地历史证据，未以相似标题替换"
        ),
    )


def trace_report_item(
    store: IntelStore,
    *,
    item_id: str,
    report_id: str | None = None,
    report_date: str | None = None,
    verifier: TraceVerifier | None = None,
) -> dict[str, Any]:
    """按报告编号 + 条目编号（或日期 + 条目编号）还原全部原帖及验证状态。"""
    matches = store.lookup_report_item(item_id=item_id, report_id=report_id, report_date=report_date)
    if not matches:
        return {
            "status": "not_found",
            "detail": "本地报告索引中未找到对应条目，请确认报告已同步或补充 report_id/日期/原文链接（不猜测条目）",
            "results": [],
        }
    if len(matches) > 1:
        return {
            "status": "ambiguous",
            "detail": "该日期存在多份报告包含相同条目编号，请指定 report_id",
            "candidates": [m["report_id"] for m in matches],
            "results": [],
        }

    record = matches[0]
    traced: list[dict[str, Any]] = []
    missing_keys: list[str] = []
    for sk in record["source_keys"]:
        res = trace_source_key(store, sk, verifier=verifier)
        if res is None:
            missing_keys.append(sk)
        else:
            traced.append(res.to_dict())

    return {
        "status": "ok" if not missing_keys else "partial",
        "report_id": record["report_id"],
        "report_date": record["report_date"],
        "item_id": record["item_id"],
        "report_title": record["title"],
        "run_id": record["run_id"],
        "source_keys": record["source_keys"],
        "missing_source_keys": missing_keys,
        "results": traced,
    }
