"""个人情报系统命令行入口：采集、报告同步、溯源回查、作者 90 天观察池管理与健康体检。"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

from .adapters.base import SourceAdapter
from .adapters.fixture_adapter import FixtureAdapter
from .adapters.rss_adapter import RssOpmlAdapter
from .adapters.social_mcp_adapter import SocialMcpAdapter, StdioSocialMcpClient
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
                )
            )
        v2ex_cfg = settings.get("v2ex", {})
        if v2ex_cfg.get("enabled", False):
            adapters.append(
                V2exPublicAdapter(
                    nodes=list(v2ex_cfg.get("nodes", ["jobs", "programmer"])),
                    timeout_seconds=int(v2ex_cfg.get("timeout_seconds", 10)),
                    lookback_hours_override=(
                        int(v2ex_cfg["lookback_hours"])
                        if v2ex_cfg.get("lookback_hours") is not None
                        else 72
                    ),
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
        "health": _cmd_health,
        "check-env": _cmd_check_env,
    }
    return handlers[args.command](args, settings)


if __name__ == "__main__":
    raise SystemExit(main())
