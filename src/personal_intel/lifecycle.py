"""作者 × 主题 90 天观察状态机（仅本地维护，绝不操作外站关注/取关）。"""

from __future__ import annotations

from datetime import date

from .models import WatchEvaluation, WatchRecord
from .store import IntelStore


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    raw = value.strip()[:10]
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def compute_anchor_date(enrolled_date: str, last_valid_original_date: str | None) -> date:
    """起点取纳入日与最后有效相关原创发布日中的较晚者（上海自然日）。"""
    enrolled = _parse_iso_date(enrolled_date)
    if enrolled is None:
        raise ValueError(f"非法纳入日期: {enrolled_date}")
    last_valid = _parse_iso_date(last_valid_original_date)
    if last_valid is not None and last_valid > enrolled:
        return last_valid
    return enrolled


def enroll_watch(
    store: IntelStore,
    *,
    platform: str,
    author_id: str,
    author_name: str,
    author_url: str,
    topic_id: str,
    tier: str,
    enrolled_date: str,
    last_valid_original_date: str | None = None,
    notes: str = "",
) -> WatchRecord:
    """将作者按主题加入本地长期池或 90 天临时观察池。"""
    if tier not in ("long_term", "temp_watch", "muted"):
        raise ValueError(f"不支持的层级 tier: {tier}")
    if _parse_iso_date(enrolled_date) is None:
        raise ValueError(f"非法日期格式（需 YYYY-MM-DD）: {enrolled_date}")
    author_key = f"{platform.strip().lower()}:{author_id.strip()}"
    status = "muted" if tier == "muted" else "active"
    rec = WatchRecord(
        author_key=author_key,
        platform=platform.strip().lower(),
        author_id=author_id.strip(),
        author_name=author_name.strip(),
        author_url=author_url.strip(),
        topic_id=topic_id.strip(),
        tier=tier,
        status=status,
        enrolled_date=enrolled_date.strip()[:10],
        last_valid_original_date=_parse_iso_date(last_valid_original_date).isoformat()
        if _parse_iso_date(last_valid_original_date)
        else None,
        notes=notes,
    )
    store.upsert_watch(rec)
    return rec


def record_post_for_watch(
    store: IntelStore,
    *,
    author_key: str,
    topic_id: str,
    post_date: str | None,
    is_relevant: bool,
    is_original: bool,
    is_ad: bool = False,
    is_repost: bool = False,
    is_lifestyle: bool = False,
    is_duplicate_fetch: bool = False,
) -> tuple[bool, str]:
    """根据新采帖子判断是否触发续期。生活帖、广告、转载、重复抓取和旧帖均不续期。"""
    rec = store.get_watch(author_key, topic_id)
    if rec is None:
        return False, "未在本地追踪池中"
    if rec.status == "muted" or rec.tier == "muted":
        return False, "作者已本地屏蔽，不续期"
    if is_duplicate_fetch:
        return False, "重复抓取不续期"
    if not is_relevant:
        return False, "与该主题无关，不续期"
    if is_lifestyle:
        return False, "生活帖不续期"
    if is_ad:
        return False, "广告/推广帖不续期"
    if is_repost or not is_original:
        return False, "转载或非原创不续期"

    parsed_post = _parse_iso_date(post_date)
    if parsed_post is None:
        return False, "缺少有效发布日期，不续期"

    current_anchor = compute_anchor_date(rec.enrolled_date, rec.last_valid_original_date)
    if parsed_post <= current_anchor:
        return False, f"帖子发布日 {parsed_post.isoformat()} 不晚于当前起点 {current_anchor.isoformat()}（旧帖不续期）"

    rec.last_valid_original_date = parsed_post.isoformat()
    if rec.status == "needs_review":
        rec.status = "active"
        rec.coverage_gap_reason = None
    store.upsert_watch(rec)
    return True, f"已按有效相关原创发布日 {parsed_post.isoformat()} 续期"


def evaluate_watch_record(
    record: WatchRecord,
    *,
    eval_date: str,
    watch_days: int = 90,
    topic_paused: bool = False,
    coverage_ok: bool = True,
    coverage_gap_reason: str | None = None,
) -> WatchEvaluation:
    """按上海自然日评估单条「作者 × 主题」观察记录。"""
    eval_d = _parse_iso_date(eval_date)
    if eval_d is None:
        raise ValueError(f"非法评估日期: {eval_date}")

    anchor = compute_anchor_date(record.enrolled_date, record.last_valid_original_date)
    elapsed = (eval_d - anchor).days

    if record.tier == "muted" or record.status == "muted":
        return WatchEvaluation(
            author_key=record.author_key,
            topic_id=record.topic_id,
            eval_date=eval_d.isoformat(),
            anchor_date=anchor.isoformat(),
            elapsed_days=elapsed,
            watch_days=watch_days,
            previous_status=record.status,
            new_status="muted",
            action="muted",
            reason="本地屏蔽作者，不参与活跃池",
        )

    if record.tier == "long_term":
        return WatchEvaluation(
            author_key=record.author_key,
            topic_id=record.topic_id,
            eval_date=eval_d.isoformat(),
            anchor_date=anchor.isoformat(),
            elapsed_days=elapsed,
            watch_days=watch_days,
            previous_status=record.status,
            new_status="paused" if topic_paused else record.status,
            action="freeze" if topic_paused else "long_term_periodic_review",
            reason="主题暂停冻结判定" if topic_paused else "长期作者不套用 90 天临时退出规则，仅定期复核",
        )

    if record.status == "expired":
        return WatchEvaluation(
            author_key=record.author_key,
            topic_id=record.topic_id,
            eval_date=eval_d.isoformat(),
            anchor_date=anchor.isoformat(),
            elapsed_days=elapsed,
            watch_days=watch_days,
            previous_status="expired",
            new_status="expired",
            action="expire_to_history",
            reason="已移出活跃池并保留历史，可按需再激活",
        )

    if topic_paused:
        return WatchEvaluation(
            author_key=record.author_key,
            topic_id=record.topic_id,
            eval_date=eval_d.isoformat(),
            anchor_date=anchor.isoformat(),
            elapsed_days=elapsed,
            watch_days=watch_days,
            previous_status=record.status,
            new_status="paused",
            action="freeze",
            reason="对应主题当前暂停，冻结 90 天退出计时",
        )

    if not coverage_ok:
        return WatchEvaluation(
            author_key=record.author_key,
            topic_id=record.topic_id,
            eval_date=eval_d.isoformat(),
            anchor_date=anchor.isoformat(),
            elapsed_days=elapsed,
            watch_days=watch_days,
            previous_status=record.status,
            new_status="needs_review",
            action="needs_review",
            reason=f"历史覆盖不完整（{coverage_gap_reason or '断档/限流/登录失效/缺日期'}），标为待复核，绝不自动移出",
        )

    if elapsed < watch_days:
        return WatchEvaluation(
            author_key=record.author_key,
            topic_id=record.topic_id,
            eval_date=eval_d.isoformat(),
            anchor_date=anchor.isoformat(),
            elapsed_days=elapsed,
            watch_days=watch_days,
            previous_status=record.status,
            new_status="active",
            action="keep",
            reason=f"距起点 {anchor.isoformat()} 已过 {elapsed} 天（< {watch_days} 天），继续保留在活跃观察池",
        )

    return WatchEvaluation(
        author_key=record.author_key,
        topic_id=record.topic_id,
        eval_date=eval_d.isoformat(),
        anchor_date=anchor.isoformat(),
        elapsed_days=elapsed,
        watch_days=watch_days,
        previous_status=record.status,
        new_status="expired",
        action="expire_to_history",
        reason=f"距起点 {anchor.isoformat()} 已满 {elapsed} 天（>= {watch_days} 天）且覆盖可信，移出本地活跃池并保留历史",
    )


def apply_watch_evaluation(
    store: IntelStore,
    *,
    author_key: str,
    topic_id: str,
    eval_date: str,
    watch_days: int = 90,
    topic_paused: bool = False,
    coverage_ok: bool = True,
    coverage_gap_reason: str | None = None,
    apply_changes: bool = True,
) -> WatchEvaluation:
    """评估并将结果按需写回本地 SQLite（保留历史记录，不删除行）。"""
    rec = store.get_watch(author_key, topic_id)
    if rec is None:
        raise KeyError(f"未找到观察记录: {author_key} / {topic_id}")
    ev = evaluate_watch_record(
        rec,
        eval_date=eval_date,
        watch_days=watch_days,
        topic_paused=topic_paused,
        coverage_ok=coverage_ok,
        coverage_gap_reason=coverage_gap_reason,
    )
    if apply_changes:
        rec.status = ev.new_status
        rec.last_checked_date = ev.eval_date
        if ev.new_status == "expired" and not rec.expired_at:
            rec.expired_at = ev.eval_date
        if ev.new_status == "needs_review":
            rec.coverage_gap_reason = coverage_gap_reason or "coverage_incomplete"
        elif ev.new_status == "active":
            rec.coverage_gap_reason = None
        store.upsert_watch(rec)
    return ev


def reactivate_watch(
    store: IntelStore,
    *,
    author_key: str,
    topic_id: str,
    reactivated_date: str,
    new_tier: str | None = None,
) -> WatchRecord:
    """从已移出历史中重新激活作者追踪。"""
    rec = store.get_watch(author_key, topic_id)
    if rec is None:
        raise KeyError(f"未找到历史观察记录: {author_key} / {topic_id}")
    d = _parse_iso_date(reactivated_date)
    if d is None:
        raise ValueError(f"非法日期: {reactivated_date}")
    if new_tier in ("long_term", "temp_watch"):
        rec.tier = new_tier
    rec.status = "active"
    rec.enrolled_date = d.isoformat()
    rec.expired_at = None
    rec.coverage_gap_reason = None
    store.upsert_watch(rec)
    return rec
