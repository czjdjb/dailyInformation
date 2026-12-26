"""个人情报系统命令行入口：采集、报告同步、溯源回查、作者 90 天观察池管理与健康体检。"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

from .adapters.base import SourceAdapter
from .adapters.bilibili_adapter import BilibiliPublicAdapter
from .adapters.cn_jobs_adapter import CnOfficialJobsAdapter
from .adapters.fixture_adapter import FixtureAdapter
from .adapters.google_news_adapter import GoogleNewsRssAdapter
from .adapters.hn_adapter import HackerNewsAdapter
from .adapters.juejin_adapter import JuejinPublicAdapter
from .adapters.reddit_adapter import RedditPublicAdapter
from .adapters.rss_adapter import RssOpmlAdapter
from .adapters.social_mcp_adapter import SocialMcpAdapter, StdioSocialMcpClient
from .adapters.trend_adapter import GitHubTrendingAdapter
from .adapters.v2ex_adapter import V2exPublicAdapter
from .config_loader import PROJECT_ROOT, get_memory_thresholds, load_settings
from .exporter import sync_report_directory
from .lifecycle import apply_watch_evaluation, enroll_watch, reactivate_watch
from .pipeline import SHANGHAI_TZ, run_collection
from .safety import configure_d_drive_runtime, evaluate_memory_guard, get_memory_status
from .store import IntelStore
from .tracer import trace_report_item, trace_source_key


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _cmd_collect(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    adapters: list[SourceAdapter] = []
    if args.mode == "offline":
        fixture_path = Path(args.fixture) if args.fixture else PROJECT_ROOT / "tests" / "fixtures" / "offline_batch.json"
        adapters.append(FixtureAdapter(fixture_path, source_kind="public"))
        adapters.append(FixtureAdapter(fixture_path, source_kind="social"))
    else:
        rss_cfg = settings.get("rss", {})
        rsshub_base_url = str(rss_cfg.get("rsshub_base_url") or "").strip()
        if rss_cfg.get("enabled", True):
            adapters.append(
                RssOpmlAdapter(
                    opml_path=rss_cfg.get("opml_path"),
                    timeout_seconds=int(rss_cfg.get("timeout_seconds", 12)),
                    max_items_per_feed=int(rss_cfg.get("max_items_per_feed", 20)),
                    max_workers=int(rss_cfg.get("max_workers", 4)),
                    lookback_hours_override=(
                        int(rss_cfg["lookback_hours"])
                        if rss_cfg.get("lookback_hours") is not None
                        else None
                    ),
                    rsshub_base_url=rsshub_base_url,
                )
            )
        v2ex_cfg = settings.get("v2ex", {})
        if v2ex_cfg.get("enabled", False):
            adapters.append(
                V2exPublicAdapter(
                    nodes=list(v2ex_cfg.get("nodes", ["jobs", "programmer", "career"])),
                    timeout_seconds=int(v2ex_cfg.get("timeout_seconds", 10)),
                    lookback_hours_override=(
                        int(v2ex_cfg["lookback_hours"])
                        if v2ex_cfg.get("lookback_hours") is not None
                        else 72
                    ),
                )
            )
        cn_jobs_cfg = settings.get("cn_official_jobs", {})
        if cn_jobs_cfg.get("enabled", False):
            adapters.append(
                CnOfficialJobsAdapter(
                    portals=cn_jobs_cfg.get("portals"),
                    keywords=cn_jobs_cfg.get("keywords"),
                    timeout_seconds=int(cn_jobs_cfg.get("timeout_seconds", 12)),
                    max_age_days=int(cn_jobs_cfg.get("max_age_days", 90)),
                    intern_campus_only=bool(cn_jobs_cfg.get("intern_campus_only", True)),
                    page_size=int(cn_jobs_cfg.get("page_size", 10)),
                )
            )
        juejin_cfg = settings.get("juejin", {})
        if juejin_cfg.get("enabled", False):
            adapters.append(
                JuejinPublicAdapter(
                    queries=juejin_cfg.get("queries"),
                    timeout_seconds=int(juejin_cfg.get("timeout_seconds", 12)),
                    lookback_hours_override=(
                        int(juejin_cfg["lookback_hours"])
                        if juejin_cfg.get("lookback_hours") is not None
                        else 72
                    ),
                    limit_per_query=int(juejin_cfg.get("limit_per_query", 15)),
                )
            )
        hn_cfg = settings.get("hackernews", {})
        if hn_cfg.get("enabled", False):
            adapters.append(
                HackerNewsAdapter(
                    queries=hn_cfg.get("queries"),
                    timeout_seconds=int(hn_cfg.get("timeout_seconds", 12)),
                    lookback_hours_override=(
                        int(hn_cfg["lookback_hours"])
                        if hn_cfg.get("lookback_hours") is not None
                        else 72
                    ),
                    hits_per_query=int(hn_cfg.get("hits_per_query", 15)),
                    min_points=int(hn_cfg.get("min_points", 3)),
                )
            )
        gnews_cfg = settings.get("google_news", {})
        if gnews_cfg.get("enabled", False):
            adapters.append(
                GoogleNewsRssAdapter(
                    queries=gnews_cfg.get("queries"),
                    timeout_seconds=int(gnews_cfg.get("timeout_seconds", 12)),
                    lookback_hours_override=(
                        int(gnews_cfg["lookback_hours"])
                        if gnews_cfg.get("lookback_hours") is not None
                        else 72
                    ),
                    max_items_per_query=int(gnews_cfg.get("max_items_per_query", 12)),
                )
            )
        trend_cfg = settings.get("github_trending", {})
        if trend_cfg.get("enabled", False):
            adapters.append(
                GitHubTrendingAdapter(
                    targets=trend_cfg.get("targets"),
                    timeout_seconds=int(trend_cfg.get("timeout_seconds", 12)),
                )
            )
        bili_cfg = settings.get("bilibili", {})
        if bili_cfg.get("enabled", False):
            adapters.append(
                BilibiliPublicAdapter(
                    endpoints=bili_cfg.get("endpoints"),
                    timeout_seconds=int(bili_cfg.get("timeout_seconds", 10)),
                    lookback_hours_override=(
                        int(bili_cfg["lookback_hours"])
                        if bili_cfg.get("lookback_hours") is not None
                        else 72
                    ),
                )
            )
        reddit_cfg = settings.get("reddit", {})
        if reddit_cfg.get("enabled", False):
            adapters.append(
                RedditPublicAdapter(
                    subreddits=reddit_cfg.get("subreddits"),
                    timeout_seconds=int(reddit_cfg.get("timeout_seconds", 10)),
                    lookback_hours_override=(
                        int(reddit_cfg["lookback_hours"])
                        if reddit_cfg.get("lookback_hours") is not None
                        else 72
                    ),
                    min_score=int(reddit_cfg.get("min_score", 10)),
                    rsshub_base_url=str(reddit_cfg.get("rsshub_base_url") or rsshub_base_url),
                )
            )
        social_cfg = settings.get("social_mcp", {})
        if social_cfg.get("enabled", False):
            client = StdioSocialMcpClient(
                python_exe=social_cfg["python_exe"],
                server_script=social_cfg["server_script"],
            )
            adapters.append(
                SocialMcpAdapter(
                    client,
                    sites=list(social_cfg.get("sites", ["xiaohongshu", "zhihu"])),
                    feed_enabled=bool(social_cfg.get("feed_enabled", True)),
                    feed_limit=int(social_cfg.get("feed_limit", 30)),
                    feed_scrolls=int(social_cfg.get("feed_scrolls", 3)),
                    search_enabled=bool(social_cfg.get("search_enabled", True)),
                    expected_version=str(social_cfg.get("expected_version", "1.7.3")),
                    search_limit=int(social_cfg.get("search_limit", 10)),
                    read_top_n=int(social_cfg.get("read_top_n", 5)),
                    max_queries_per_site=int(social_cfg.get("max_queries_per_site", 2)),
                )
            )

    effective_output_root = args.output_root
    effective_db_path = args.db_path
    if args.mode == "offline":
        if effective_output_root is None:
            effective_output_root = settings.get("offline_output_root") or str(
                Path(settings["runtime_dir"]) / "test_output"
            )
        if effective_db_path is None:
            effective_db_path = str(Path(effective_output_root) / "offline.db")

    summary = run_collection(
        settings=settings,
        adapters=adapters,
        run_date=args.date,
        profile_file=args.profile_file,
        output_root=effective_output_root,
        db_path=effective_db_path,
        only_kind=args.only,
        force_social=bool(getattr(args, "force_social", False)),
    )
    _print_json(summary)
    return 0


def _cmd_sync_report(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    with IntelStore(db_path) as store:
        result = sync_report_directory(args.report_dir, store)
    _print_json(result)
    return 0


def _cmd_trace(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    with IntelStore(db_path) as store:
        if args.source_key:
            res = trace_source_key(store, args.source_key)
            _print_json(res.to_dict() if res else {"status": "not_found", "source_key": args.source_key})
        else:
            res = trace_report_item(
                store,
                item_id=args.item_id,
                report_id=args.report_id,
                report_date=args.date,
            )
            _print_json(res)
    return 0


def _cmd_watch_add(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    today = args.date or dt.datetime.now(SHANGHAI_TZ).date().isoformat()
    with IntelStore(db_path) as store:
        rec = enroll_watch(
            store,
            platform=args.platform,
            author_id=args.author_id,
            author_name=args.author_name or "",
            author_url=args.author_url or "",
            topic_id=args.topic,
            tier=args.tier,
            enrolled_date=today,
            notes=args.notes or "",
        )
    _print_json({"action": "enrolled_local_only", "record": rec.__dict__})
    return 0


def _cmd_watch_list(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    with IntelStore(db_path) as store:
        recs = store.list_watches(status=args.status, topic_id=args.topic)
    _print_json({"count": len(recs), "watches": [r.__dict__ for r in recs]})
    return 0


def _cmd_watch_promote(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    today = args.date or dt.datetime.now(SHANGHAI_TZ).date().isoformat()
    with IntelStore(db_path) as store:
        rec = reactivate_watch(
            store,
            author_key=args.author_key,
            topic_id=args.topic,
            reactivated_date=today,
            new_tier=args.tier,
        )
    _print_json({"action": "updated_local_only", "record": rec.__dict__})
    return 0


def _cmd_watch_mute(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    today = args.date or dt.datetime.now(SHANGHAI_TZ).date().isoformat()
    plat, _, aid = args.author_key.partition(":")
    if not plat or not aid:
        raise ValueError("author-key 格式需为 platform:author_id")
    with IntelStore(db_path) as store:
        rec = enroll_watch(
            store,
            platform=plat,
            author_id=aid,
            author_name=args.author_name or "",
            author_url="",
            topic_id=args.topic,
            tier="muted",
            enrolled_date=today,
            notes=args.notes or "本地屏蔽",
        )
    _print_json({"action": "muted_local_only", "record": rec.__dict__})
    return 0


def _cmd_author_review(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    with IntelStore(db_path) as store:
        summary = store.get_author_summary(args.author_key)
    _print_json(summary)
    return 0


def _cmd_watch_eval(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    eval_date = args.date or dt.datetime.now(SHANGHAI_TZ).date().isoformat()
    watch_days = int(settings.get("watch", {}).get("default_watch_days", 90))
    results = []
    with IntelStore(db_path) as store:
        for rec in store.list_watches():
            ev = apply_watch_evaluation(
                store,
                author_key=rec.author_key,
                topic_id=rec.topic_id,
                eval_date=eval_date,
                watch_days=watch_days,
                coverage_ok=not args.incomplete_coverage,
                apply_changes=args.apply,
            )
            results.append(ev.__dict__)
    _print_json({"eval_date": eval_date, "applied": args.apply, "evaluations": results})
    return 0


def _cmd_feedback(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    with IntelStore(db_path) as store:
        if args.target_type and args.target_value:
            delta = args.delta if args.delta is not None else (1.0 if args.sentiment == "like" else -1.0)
            change = store.adjust_feedback_weight(
                target_type=args.target_type,
                target_value=args.target_value,
                delta=delta,
                reason=args.reason or f"manual:{args.sentiment}",
            )
            store.record_feedback_event(
                sentiment=args.sentiment,
                delta=delta,
                reason=args.reason or f"manual:{args.target_type}:{args.target_value}",
            )
            _print_json(
                {
                    "status": "ok",
                    "mode": "direct_dimension",
                    "profile_json_untouched": True,
                    "changes": [change],
                }
            )
            return 0

        source_keys: list[str] = []
        report_id = args.report_id or ""
        report_date = args.date or ""
        item_id = args.item_id or ""
        if args.source_key:
            source_keys = [args.source_key]
        elif args.item_id:
            tr = trace_report_item(
                store,
                item_id=args.item_id,
                report_id=args.report_id,
                report_date=args.date,
            )
            if tr["status"] != "ok":
                _print_json({"status": tr["status"], "detail": tr})
                return 1
            source_keys = list(tr["source_keys"])
            report_id = str(tr.get("report_id") or report_id)
            report_date = str(tr.get("report_date") or report_date)
        else:
            raise ValueError("请提供 --source-key、--item-id（配合 --date 或 --report-id），或 --target-type + --target-value")

        all_changes: list[dict[str, Any]] = []
        missing_keys: list[str] = []
        for sk in source_keys:
            post = store.get_post(sk)
            if post is None:
                missing_keys.append(sk)
                continue
            changes = store.apply_item_feedback(
                item=post,
                sentiment=args.sentiment,
                report_id=report_id,
                report_date=report_date,
                item_id=item_id,
                reason=args.reason or "",
            )
            all_changes.extend(changes)

    _print_json(
        {
            "status": "ok" if all_changes else "not_found",
            "sentiment": args.sentiment,
            "source_keys": source_keys,
            "missing_keys": missing_keys,
            "profile_json_untouched": True,
            "changes": all_changes,
        }
    )
    return 0


def _cmd_feedback_list(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    with IntelStore(db_path) as store:
        weights = store.list_feedback_weights()
    _print_json({"count": len(weights), "weights": weights})
    return 0


def _cmd_feedback_reset(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    with IntelStore(db_path) as store:
        removed = store.reset_feedback_weights(target_type=args.target_type)
    _print_json({"status": "ok", "removed": removed, "profile_json_untouched": True})
    return 0


def _cmd_health(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    configure_d_drive_runtime(settings["runtime_dir"])
    db_path = args.db_path or settings["db_path"]
    with IntelStore(db_path) as store:
        stats = store.get_source_health_stats()
    _print_json({"source_health": stats})
    return 0


def _cmd_check_env(args: argparse.Namespace, settings: dict[str, Any]) -> int:
    dirs = configure_d_drive_runtime(settings["runtime_dir"])
    mem = get_memory_status()
    decision = evaluate_memory_guard(mem, get_memory_thresholds(settings))
    _print_json(
        {
            "runtime_dirs": {k: str(v) for k, v in dirs.items()},
            "memory": {
                "load_pct": mem.memory_load_pct,
                "avail_phys_mb": mem.avail_phys_mb,
                "total_phys_mb": mem.total_phys_mb,
                "level": decision.level,
                "allow_public": decision.allow_public,
                "allow_social": decision.allow_social,
                "reason": decision.reason,
            },
            "output_root": settings["output_root"],
            "db_path": settings["db_path"],
        }
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="personal-intel", description="个人情报本地采集与溯源核心 CLI")
    parser.add_argument("--settings", help="自定义配置 JSON 路径")
    parser.add_argument("--db-path", help="覆盖 SQLite 路径")
    sub = parser.add_subparsers(dest="command", required=True)

    p_col = sub.add_parser("collect", help="执行一次本地采集并导出 汇总信息")
    p_col.add_argument("--mode", choices=["offline", "live"], default="offline", help="默认 offline，绝不擅自联网")
    p_col.add_argument("--fixture", help="离线模式下的 JSON 样本路径")
    p_col.add_argument("--date", help="运行日期 YYYY-MM-DD（默认今日上海日期）")
    p_col.add_argument("--profile-file", help="隔离偏好配置路径")
    p_col.add_argument("--output-root", help="覆盖输出根目录")
    p_col.add_argument("--only", choices=["all", "public", "social"], default="all")
    p_col.add_argument(
        "--force-social",
        action="store_true",
        help="高压内存（非极危）下仍强制执行双站只读采集（极危仍会安全退让）",
    )

    p_sync = sub.add_parser("sync-report", help="只读同步 生成报告 目录映射至 SQLite")
    p_sync.add_argument("--report-dir", required=True, help="例如 D:\\dailyInformation\\每日报告\\生成报告\\2026-12-25")

    p_trace = sub.add_parser("trace", help="按日报编号或 source_key 溯源原帖")
    p_trace.add_argument("--source-key", help="直接按 platform:post_id 查询")
    p_trace.add_argument("--report-id", help="报告编号，如 PI-20261225-01")
    p_trace.add_argument("--date", help="报告日期 YYYY-MM-DD")
    p_trace.add_argument("--item-id", help="日报条目编号，如 6")

    p_wadd = sub.add_parser("watch-add", help="将作者加入本地长期池或 90 天观察池（仅本地，不外站关注）")
    p_wadd.add_argument("--platform", required=True)
    p_wadd.add_argument("--author-id", required=True)
    p_wadd.add_argument("--author-name", default="")
    p_wadd.add_argument("--author-url", default="")
    p_wadd.add_argument("--topic", required=True, help="如 career 或 frontier")
    p_wadd.add_argument("--tier", choices=["long_term", "temp_watch"], default="temp_watch")
    p_wadd.add_argument("--date", help="纳入日期 YYYY-MM-DD")
    p_wadd.add_argument("--notes", default="")

    p_wlist = sub.add_parser("watch-list", help="列出本地作者追踪池")
    p_wlist.add_argument("--status", choices=["active", "needs_review", "paused", "expired", "muted"])
    p_wlist.add_argument("--topic")

    p_wpro = sub.add_parser("watch-promote", help="升级或再激活本地作者追踪")
    p_wpro.add_argument("--author-key", required=True, help="platform:author_id")
    p_wpro.add_argument("--topic", required=True)
    p_wpro.add_argument("--tier", choices=["long_term", "temp_watch"], default="long_term")
    p_wpro.add_argument("--date")

    p_wmute = sub.add_parser("watch-mute", help="本地屏蔽推广号或低质作者")
    p_wmute.add_argument("--author-key", required=True, help="platform:author_id")
    p_wmute.add_argument("--topic", default="career")
    p_wmute.add_argument("--author-name", default="")
    p_wmute.add_argument("--date")
    p_wmute.add_argument("--notes", default="")

    p_arev = sub.add_parser("author-review", help="伯乐式作者本地画像与追踪建议")
    p_arev.add_argument("--author-key", required=True, help="platform:author_id")

    p_watch = sub.add_parser("watch-eval", help="评估作者 90 天临时观察池")
    p_watch.add_argument("--date", help="评估日期 YYYY-MM-DD")
    p_watch.add_argument("--incomplete-coverage", action="store_true", help="标记当前历史覆盖不完整")
    p_watch.add_argument("--apply", action="store_true", help="写入本地 SQLite（默认仅预览）")

    p_fb = sub.add_parser("feedback", help="记录 NewsBlur 式正/负反馈权重（仅写本地 SQLite，绝不改 profile.json）")
    p_fb.add_argument("--sentiment", choices=["like", "dislike"], required=True)
    p_fb.add_argument("--source-key", help="直接对指定 platform:post_id 反馈")
    p_fb.add_argument("--report-id", help="报告编号，如 PI-20261225-02")
    p_fb.add_argument("--date", help="报告日期 YYYY-MM-DD")
    p_fb.add_argument("--item-id", help="日报条目编号，如 3")
    p_fb.add_argument("--target-type", choices=["author", "topic", "platform", "keyword"], help="直接调权维度")
    p_fb.add_argument("--target-value", help="直接调权目标值")
    p_fb.add_argument("--delta", type=float, help="直接调权步长（可选）")
    p_fb.add_argument("--reason", default="", help="反馈原因备注")

    sub.add_parser("feedback-list", help="查看当前 SQLite 中的个人反馈权重")

    p_fbr = sub.add_parser("feedback-reset", help="清空本地反馈权重（不影响 profile.json）")
    p_fbr.add_argument("--target-type", choices=["author", "topic", "platform", "keyword"])

    sub.add_parser("health", help="输出信源健康度统计（伯乐指标）")
    sub.add_parser("check-env", help="检查 D 盘运行态目录与本机实时内存安全阀")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = load_settings(args.settings)

    handlers = {
        "collect": _cmd_collect,
        "sync-report": _cmd_sync_report,
        "trace": _cmd_trace,
        "watch-add": _cmd_watch_add,
        "watch-list": _cmd_watch_list,
        "watch-promote": _cmd_watch_promote,
        "watch-mute": _cmd_watch_mute,
        "author-review": _cmd_author_review,
        "watch-eval": _cmd_watch_eval,
        "feedback": _cmd_feedback,
        "feedback-list": _cmd_feedback_list,
        "feedback-reset": _cmd_feedback_reset,
        "health": _cmd_health,
        "check-env": _cmd_check_env,
    }
    return handlers[args.command](args, settings)


if __name__ == "__main__":
    raise SystemExit(main())
