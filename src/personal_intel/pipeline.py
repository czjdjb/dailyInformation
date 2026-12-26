"""端到端采集编排器：整合 D 盘护栏、低优先级、三级内存熔断、多源隔离与幂等落盘。"""

from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path
from typing import Any

from .adapters.base import RunContext, SourceAdapter
from .config_loader import get_memory_thresholds, load_effective_profile
from .exporter import export_daily_summary
from .models import SourceRunResult
from .ranking import cluster_and_rank_items
from .rules import screen_item
from .safety import (
    MemoryStatus,
    configure_d_drive_runtime,
    evaluate_memory_guard,
    get_memory_status,
    lower_process_priority,
)
from .store import IntelStore

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))


def _derive_overall_status(source_results: list[SourceRunResult], *, critical_deferred: bool = False) -> str:
    if critical_deferred:
        return "deferred_high_memory"
    if not source_results:
        return "empty"
    statuses = {r.status for r in source_results}
    has_success = bool(statuses & {"ok", "empty"})
    has_problem = bool(statuses & {"partial", "blocked", "error", "deferred_high_memory"})
    if has_success and has_problem:
        return "partial"
    if not has_success:
        if statuses == {"deferred_high_memory"}:
            return "deferred_high_memory"
        if statuses <= {"blocked", "deferred_high_memory"}:
            return "blocked"
        return "error"
    if "ok" in statuses:
        return "ok"
    return "empty"


def run_collection(
    *,
    settings: dict[str, Any],
    adapters: list[SourceAdapter],
    run_date: str | None = None,
    profile_file: str | Path | None = None,
    output_root: str | Path | None = None,
    db_path: str | Path | None = None,
    memory_status: MemoryStatus | None = None,
    only_kind: str = "all",  # all | public | social
    force_social: bool = False,
    run_id: str | None = None,
    captured_at: str | None = None,
) -> dict[str, Any]:
    """执行一次确定性、幂等且受内存与 C 盘护栏保护的采集。"""
    # 1. 强制锁死 D 盘运行态目录并降低进程优先级
    configure_d_drive_runtime(settings["runtime_dir"])
    lower_process_priority()

    now_dt = dt.datetime.now(SHANGHAI_TZ)
    eff_date = run_date or now_dt.date().isoformat()
    eff_captured = captured_at or now_dt.isoformat(timespec="seconds")
    eff_run_id = run_id or f"run-{eff_date.replace('-', '')}-{now_dt.strftime('%H%M%S')}-{uuid.uuid4().hex[:6]}"

    # 2. 只读获取当日生效偏好配置（含 revision）
    effective_profile, profile_loader = load_effective_profile(
        settings,
        run_date=eff_date,
        profile_file=profile_file,
    )
    revision = int(effective_profile.get("revision", 1))
    lookback_hours = int(effective_profile.get("lookback_hours", 24))
    window_end_dt = dt.datetime.fromisoformat(eff_captured)
    window_start_dt = window_end_dt - dt.timedelta(hours=lookback_hours)

    # 3. 三级内存安全阀检查
    mem_stat = memory_status or get_memory_status()
    mem_decision = evaluate_memory_guard(mem_stat, get_memory_thresholds(settings))

    eff_db_path = db_path or settings["db_path"]
    eff_output_root = output_root or settings["output_root"]

    ctx = RunContext(
        run_id=eff_run_id,
        run_date=eff_date,
        timezone=str(settings.get("timezone", "Asia/Shanghai")),
        window_start=window_start_dt.isoformat(timespec="seconds"),
        window_end=window_end_dt.isoformat(timespec="seconds"),
        captured_at=eff_captured,
        effective_profile=effective_profile,
        settings=settings,
    )

    source_results: list[SourceRunResult] = []
    with IntelStore(eff_db_path) as store:
        # 先预记批次，外键约束就绪
        store.record_batch(
            run_id=eff_run_id,
            run_date=eff_date,
            timezone=ctx.timezone,
            window_start=ctx.window_start,
            window_end=ctx.window_end,
            profile_revision=revision,
            overall_status="running",
            memory_level=mem_decision.level,
            created_at=eff_captured,
            notes=f"profile_loader={profile_loader}; {mem_decision.reason}",
        )

        if not mem_decision.allow_public and not mem_decision.allow_social:
            # 极危内存水位：不跑任何适配器，直接安全退让
            deferred = SourceRunResult(
                source_id="system:memory_guard",
                platform="system",
                status="deferred_high_memory",
                error_code="critical_memory_pressure",
                error_detail=mem_decision.reason,
            )
            source_results.append(deferred)
            store.record_source_run(eff_run_id, deferred, eff_captured)
            overall = _derive_overall_status(source_results, critical_deferred=True)
        else:
            for adapter in adapters:
                kind = getattr(adapter, "source_kind", "public")
                if only_kind != "all" and kind != only_kind:
                    continue
                if kind == "social" and not mem_decision.allow_social and not force_social:
                    skipped = SourceRunResult(
                        source_id=f"social:{adapter.__class__.__name__}",
                        platform="social",
                        status="deferred_high_memory",
                        error_code="high_memory_skip_social",
                        error_detail=mem_decision.reason,
                    )
                    source_results.append(skipped)
                    store.record_source_run(eff_run_id, skipped, eff_captured)
                    continue

                try:
                    batch_res = adapter.fetch(ctx)
                except Exception as exc:
                    batch_res = [
                        SourceRunResult(
                            source_id=f"{kind}:{adapter.__class__.__name__}",
                            platform=kind,
                            status="error",
                            error_code=type(exc).__name__,
                            error_detail=str(exc),
                        )
                    ]

                for sres in batch_res:
                    new_cnt = 0
                    dedup_cnt = 0
                    novelty_cfg = settings.get("novelty", {})
                    resurface_gap = int(novelty_cfg.get("resurface_gap_days", 30))
                    topics_path = novelty_cfg.get("topics_path")
                    for raw_item in sres.items:
                        screened = screen_item(raw_item, effective_profile, topics_path=topics_path)
                        store.evaluate_and_update_novelty(
                            screened,
                            run_date=eff_date,
                            resurface_gap_days=resurface_gap,
                        )
                        is_new, _ = store.upsert_post(
                            screened,
                            run_id=eff_run_id,
                            run_date=eff_date,
                        )
                        if is_new:
                            new_cnt += 1
                        else:
                            dedup_cnt += 1
                    sres.new_count = new_cnt
                    sres.deduped_count = dedup_cnt
                    if sres.fetched_count == 0 and sres.items:
                        sres.fetched_count = len(sres.items)
                    source_results.append(sres)
                    store.record_source_run(eff_run_id, sres, eff_captured)

            overall = _derive_overall_status(source_results)

        store.record_batch(
            run_id=eff_run_id,
            run_date=eff_date,
            timezone=ctx.timezone,
            window_start=ctx.window_start,
            window_end=ctx.window_end,
            profile_revision=revision,
            overall_status=overall,
            memory_level=mem_decision.level,
            created_at=eff_captured,
            notes=f"profile_loader={profile_loader}; {mem_decision.reason}",
        )
        day_items = store.list_posts_for_date(eff_date)
        ranking_cfg = settings.get("ranking", {})
        half_life = float(ranking_cfg.get("recency_half_life_hours", 36.0))
        day_items = cluster_and_rank_items(
            day_items,
            run_date=eff_date,
            reference_time=eff_captured,
            feedback_weights=store.get_feedback_weights(),
            watched_authors=store.get_watched_author_tiers(),
            half_life_hours=half_life,
        )
        store.update_post_rankings(day_items)

    run_summary = {
        "run_id": eff_run_id,
        "date": eff_date,
        "timezone": ctx.timezone,
        "window_start": ctx.window_start,
        "window_end": ctx.window_end,
        "profile_revision": revision,
        "profile_loader": profile_loader,
        "overall_status": overall,
        "memory_level": mem_decision.level,
        "memory_reason": mem_decision.reason,
        "sources": [r.to_summary_dict() for r in source_results],
    }

    written = export_daily_summary(
        output_root=eff_output_root,
        run_date=eff_date,
        run_summary=run_summary,
        items=day_items,
    )

    return {
        "run_id": eff_run_id,
        "date": eff_date,
        "overall_status": overall,
        "memory_level": mem_decision.level,
        "memory_reason": mem_decision.reason,
        "profile_revision": revision,
        "total_items_in_day": len(day_items),
        "sources": run_summary["sources"],
        "outputs": {k: str(v) for k, v in written.items()},
    }
