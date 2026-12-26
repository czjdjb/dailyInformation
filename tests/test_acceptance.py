"""阶段 1 离线全量验收测试套件（无外网、无浏览器、严格隔离在 D 盘临时目录）。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from personal_intel.adapters.bilibili_adapter import BilibiliPublicAdapter
from personal_intel.adapters.cn_jobs_adapter import CnOfficialJobsAdapter
from personal_intel.adapters.fixture_adapter import FixtureAdapter
from personal_intel.adapters.google_news_adapter import GoogleNewsRssAdapter
from personal_intel.adapters.hn_adapter import HackerNewsAdapter
from personal_intel.adapters.juejin_adapter import JuejinPublicAdapter
from personal_intel.adapters.reddit_adapter import RedditPublicAdapter
from personal_intel.adapters.rss_adapter import FeedSpec, RssOpmlAdapter, parse_feed_xml, parse_opml, resolve_rsshub_url
from personal_intel.adapters.social_mcp_adapter import SocialMcpAdapter
from personal_intel.adapters.trend_adapter import GitHubTrendingAdapter
from personal_intel.adapters.v2ex_adapter import V2exPublicAdapter
from personal_intel.cli import main as cli_main
from personal_intel.config_loader import load_effective_profile, load_settings
from personal_intel.exporter import render_clean_daily_report, sync_report_directory
from personal_intel.lifecycle import (
    apply_watch_evaluation,
    enroll_watch,
    reactivate_watch,
    record_post_for_watch,
)
from personal_intel.models import CollectedItem, SourceRunResult
from personal_intel.pipeline import run_collection
from personal_intel.ranking import cluster_and_rank_items
from personal_intel.rules import extract_topic_tags
from personal_intel.safety import (
    MemoryStatus,
    UnsafeWritePathError,
    assert_safe_write_path,
    atomic_write_text,
    configure_d_drive_runtime,
    evaluate_memory_guard,
    silent_subprocess_kwargs,
)
from personal_intel.store import IntelStore
from personal_intel.tracer import trace_report_item, trace_source_key

FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures"
EXAMPLE_PROFILE = PROJECT_ROOT / "config" / "profile.example.json"
EXAMPLE_OPML = PROJECT_ROOT / "config" / "feeds.example.opml"


class _FakeVerifier:
    def __init__(
        self,
        *,
        direct_ok: bool = False,
        direct_label: str = "user_observed_404",
        title_candidates: list[dict[str, Any]] | None = None,
        profile_candidates: list[dict[str, Any]] | None = None,
    ) -> None:
        self.direct_ok = direct_ok
        self.direct_label = direct_label
        self.title_candidates = title_candidates or []
        self.profile_candidates = profile_candidates or []

    def check_direct_url(self, platform: str, canonical_url: str, expected_post_id: str) -> tuple[bool, str]:
        return self.direct_ok, self.direct_label

    def search_by_title(self, platform: str, title: str) -> list[dict[str, Any]]:
        return list(self.title_candidates)

    def list_author_posts(self, platform: str, author_url: str, author_id: str) -> list[dict[str, Any]]:
        return list(self.profile_candidates)


class _MockSocialClient:
    def __init__(
        self,
        *,
        status_payload: dict[str, Any],
        feed_by_site: dict[str, dict[str, Any]] | None = None,
        search_by_site: dict[str, dict[str, Any]] | None = None,
        read_by_url: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.status_payload = status_payload
        self.feed_by_site = feed_by_site or {}
        self.search_by_site = search_by_site or {}
        self.read_by_url = read_by_url or {}
        self.feed_calls: list[str] = []
        self.search_calls: list[tuple[str, str]] = []
        self.read_calls: list[str] = []

    def social_status(self) -> dict[str, Any]:
        return dict(self.status_payload)

    def social_feed(self, *, site: str, limit: int = 30, scrolls: int = 3) -> dict[str, Any]:
        self.feed_calls.append(site)
        return dict(self.feed_by_site.get(site, {"items": []}))

    def social_search(self, *, site: str, keyword: str, limit: int = 10, scrolls: int = 0) -> dict[str, Any]:
        self.search_calls.append((site, keyword))
        return dict(self.search_by_site.get(site, {"items": []}))

    def social_read(self, *, url: str) -> dict[str, Any]:
        self.read_calls.append(url)
        return dict(self.read_by_url.get(url, {"text": ""}))


class Stage1AcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sandbox_root = PROJECT_ROOT / "runtime" / "test_sandbox" / self._testMethodName
        if self.sandbox_root.exists():
            shutil.rmtree(self.sandbox_root)
        self.sandbox_root.mkdir(parents=True, exist_ok=True)
        self.runtime_dir = self.sandbox_root / "runtime"
        self.output_root = self.sandbox_root / "output"
        self.db_path = self.runtime_dir / "data" / "intel.db"
        self.settings = load_settings()
        self.settings["runtime_dir"] = str(self.runtime_dir)
        self.settings["output_root"] = str(self.output_root)
        self.settings["db_path"] = str(self.db_path)

    def tearDown(self) -> None:
        if self.sandbox_root.exists():
            shutil.rmtree(self.sandbox_root, ignore_errors=True)

    # 验收 1：重复运行幂等（不重复入库、不覆盖首次时间与完整历史证据）
    def test_01_idempotent_rerun_preserves_history(self) -> None:
        pub = FixtureAdapter(FIXTURES_DIR / "offline_batch.json", source_kind="public")
        soc = FixtureAdapter(FIXTURES_DIR / "offline_batch.json", source_kind="social")
        normal_mem = MemoryStatus(memory_load_pct=70.0, total_phys_mb=16384.0, avail_phys_mb=4800.0)

        res1 = run_collection(
            settings=self.settings,
            adapters=[pub, soc],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
            run_id="run-20261225-080000",
            captured_at="2026-12-25T08:00:00+08:00",
        )
        self.assertEqual(res1["overall_status"], "ok")
        self.assertEqual(res1["total_items_in_day"], 6)

        with IntelStore(self.db_path) as store:
            first_count = store.count_posts()
            p1 = store.get_post("zhihu:9001001")
            ad_post = store.get_post("xiaohongshu:xhs_ad_001")
            self.assertIsNotNone(p1)
            self.assertIsNotNone(ad_post)
            assert p1 is not None and ad_post is not None
            self.assertEqual(p1.first_seen_at, "2026-12-25T08:00:00+08:00")
            self.assertEqual(ad_post.review_status, "ad_flagged")
            self.assertTrue(len(ad_post.ad_signals) >= 1)

        # 同一天二次重跑：帖子总数不增加、first_seen_at 不被改写、items.jsonl 无重复行
        res2 = run_collection(
            settings=self.settings,
            adapters=[pub, soc],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
            run_id="run-20261225-120000",
            captured_at="2026-12-25T12:00:00+08:00",
        )
        self.assertEqual(res2["total_items_in_day"], first_count)
        self.assertEqual(sum(s["new_count"] for s in res2["sources"]), 0)
        self.assertEqual(sum(s["deduped_count"] for s in res2["sources"]), 6)

        with IntelStore(self.db_path) as store:
            self.assertEqual(store.count_posts(), first_count)
            p1_after = store.get_post("zhihu:9001001")
            assert p1_after is not None
            self.assertEqual(p1_after.first_seen_at, "2026-12-25T08:00:00+08:00")
            self.assertEqual(p1_after.last_seen_at, "2026-12-25T12:00:00+08:00")

        # 校验只写 汇总信息，未触碰 生成报告
        self.assertTrue((self.output_root / "汇总信息" / "2026-12-25" / "batch.json").exists())
        self.assertTrue((self.output_root / "汇总信息" / "2026-12-25" / "items.jsonl").exists())
        self.assertTrue((self.output_root / "汇总信息" / "2026-12-25" / "汇总.md").exists())
        self.assertFalse((self.output_root / "生成报告").exists())

        jsonl_lines = [
            line
            for line in (self.output_root / "汇总信息" / "2026-12-25" / "items.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        self.assertEqual(len(jsonl_lines), first_count)

    # 验收 2：报告重排、多来源合并为一条以及 JSON / Markdown 锚点双解析回查
    def test_02_report_reorder_merge_and_dual_sync(self) -> None:
        pub = FixtureAdapter(FIXTURES_DIR / "offline_batch.json", source_kind="public")
        soc = FixtureAdapter(FIXTURES_DIR / "offline_batch.json", source_kind="social")
        normal_mem = MemoryStatus(memory_load_pct=60.0, total_phys_mb=16384.0, avail_phys_mb=6000.0)
        run_collection(
            settings=self.settings,
            adapters=[pub, soc],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
            run_id="run-20261225-080000",
            captured_at="2026-12-25T08:00:00+08:00",
        )

        # 2A：报告端生成 report-index.json，重排顺序，并把同公司两位独立样本分开、合并两条技术源到第 7 条
        report_dir = self.output_root / "生成报告" / "2026-12-25"
        report_dir.mkdir(parents=True, exist_ok=True)
        index_payload = {
            "report_id": "PI-20261225-01",
            "date": "2026-12-25",
            "run_id": "run-20261225-080000",
            "items": [
                {"item_id": "3", "title": "候选人甲一面挂", "source_keys": ["zhihu:9001001"]},
                {"item_id": "4", "title": "同公司候选人乙二面", "source_keys": ["zhihu:9001002"]},
                {
                    "item_id": "7",
                    "title": "合并条目：vLLM 更新与北美推理面经对照",
                    "source_keys": ["github:vllm-v0.8.5", "reddit:t3_inf9981"],
                },
            ],
        }
        (report_dir / "report-index.json").write_text(
            json.dumps(index_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        with IntelStore(self.db_path) as store:
            sync_res = sync_report_directory(report_dir, store)
            self.assertEqual(sync_res["mode"], "report_index_json")
            self.assertEqual(sync_res["synced_items"], 3)

            tr7 = trace_report_item(store, report_id="PI-20261225-01", item_id="7")
            self.assertEqual(tr7["status"], "ok")
            self.assertEqual(
                [r["source_key"] for r in tr7["results"]],
                ["github:vllm-v0.8.5", "reddit:t3_inf9981"],
            )

            # 同公司两位独立候选人保持独立条目
            tr3 = trace_report_item(store, report_id="PI-20261225-01", item_id="3")
            tr4 = trace_report_item(store, report_id="PI-20261225-01", item_id="4")
            self.assertEqual(tr3["results"][0]["source_key"], "zhihu:9001001")
            self.assertEqual(tr4["results"][0]["source_key"], "zhihu:9001002")

            # 无存档条目明确返回 not_found，绝不猜测
            missing = trace_report_item(store, report_id="PI-20261225-01", item_id="99")
            self.assertEqual(missing["status"], "not_found")

        # 2B：兜底通路——只有日报 Markdown 锚点（无 report-index.json）也能准确同步并检测同日多报告歧义
        md_only_dir = self.output_root / "生成报告" / "2026-12-26"
        md_only_dir.mkdir(parents=True, exist_ok=True)
        (md_only_dir / "日报.md").write_text(
            "# 每日情报 PI-20261226-01\n\n"
            "### 7. 别墅 404 溯源复盘与知乎对照 [src:xiaohongshu:6a240dfa0000000035029c74]\n"
            "- 关联对照：[src:zhihu:9001001]\n",
            encoding="utf-8",
        )
        with IntelStore(self.db_path) as store:
            sync_md = sync_report_directory(md_only_dir, store)
            self.assertEqual(sync_md["mode"], "markdown_anchors_fallback")
            tr_md = trace_report_item(store, report_date="2026-12-26", item_id="7")
            self.assertEqual(tr_md["status"], "ok")
            self.assertEqual(
                tr_md["source_keys"],
                ["xiaohongshu:6a240dfa0000000035029c74", "zhihu:9001001"],
            )

    # 验收 3：小红书直链 404 同 ID 三级降级找回（复用真实别墅案例 ID）
    def test_03_404_fallback_same_id_and_snapshot(self) -> None:
        villa = json.loads((FIXTURES_DIR / "villa_case.json").read_text(encoding="utf-8"))
        item = CollectedItem.from_dict(villa)
        with IntelStore(self.db_path) as store:
            store.record_batch(
                run_id="run-villa",
                run_date="2026-12-25",
                timezone="Asia/Shanghai",
                window_start="2026-12-24T08:00:00+08:00",
                window_end="2026-12-25T08:00:00+08:00",
                profile_revision=1,
                overall_status="ok",
                memory_level="normal",
                created_at="2026-12-25T08:00:00+08:00",
            )
            store.upsert_post(item, run_id="run-villa", run_date="2026-12-25")

            # 3A：直链 404 -> 标题搜索存在相似标题干扰项，仅命中同 post_id
            v_title = _FakeVerifier(
                direct_ok=False,
                direct_label="user_observed_404",
                title_candidates=[
                    {"post_id": "wrong_similar_id_999", "title": item.title},
                    {"post_id": "6a240dfa0000000035029c74", "title": item.title},
                ],
            )
            r1 = trace_source_key(store, item.source_key, verifier=v_title)
            assert r1 is not None
            self.assertTrue(r1.verified)
            self.assertEqual(r1.resolved_via, "title_search_same_id")
            self.assertEqual(r1.direct_status, "user_observed_404")
            self.assertIn("title_search_same_id", r1.verified_paths)

            # 3B：直链 404 + 标题搜索未命中同 ID -> 降级到作者主页命中同 post_id
            v_profile = _FakeVerifier(
                direct_ok=False,
                direct_label="user_observed_404",
                title_candidates=[{"post_id": "other_note_111", "title": item.title}],
                profile_candidates=[
                    {"post_id": "other_note_222", "title": "另一条"},
                    {"post_id": "6a240dfa0000000035029c74", "title": item.title},
                ],
            )
            r2 = trace_source_key(store, item.source_key, verifier=v_profile)
            assert r2 is not None
            self.assertTrue(r2.verified)
            self.assertEqual(r2.resolved_via, "author_profile_same_id")
            self.assertIn("author_profile_same_id", r2.verified_paths)

            # 3C：全部未命中同 ID -> 严禁用相似标题顶替，降级返回本地证据快照
            v_none = _FakeVerifier(
                direct_ok=False,
                direct_label="user_observed_404",
                title_candidates=[{"post_id": "lookalike_id", "title": item.title}],
                profile_candidates=[{"post_id": "another_id", "title": item.title}],
            )
            r3 = trace_source_key(store, item.source_key, verifier=v_none)
            assert r3 is not None
            self.assertFalse(r3.verified)
            self.assertEqual(r3.resolved_via, "unverified_local_snapshot")
            self.assertIn("七号院轰趴馆", r3.author)
            self.assertIn("引导私信", r3.local_summary)
            self.assertIsNotNone(r3.gap_note)

    # 验收 4：作者 × 主题 90 天状态机全边界
    def test_04_watch_90_day_state_machine_boundaries(self) -> None:
        with IntelStore(self.db_path) as store:
            # 同一作者在 career 与 frontier 两个主题独立计时
            enroll_watch(
                store,
                platform="xiaohongshu",
                author_id="u100",
                author_name="普通开发者",
                author_url="https://www.xiaohongshu.com/user/profile/u100",
                topic_id="career",
                tier="temp_watch",
                enrolled_date="2026-01-01",
            )
            enroll_watch(
                store,
                platform="xiaohongshu",
                author_id="u100",
                author_name="普通开发者",
                author_url="https://www.xiaohongshu.com/user/profile/u100",
                topic_id="frontier",
                tier="temp_watch",
                enrolled_date="2026-01-01",
            )
            # 长期池作者
            enroll_watch(
                store,
                platform="github",
                author_id="gpumode",
                author_name="GPU MODE",
                author_url="https://www.gpumode.com/",
                topic_id="frontier",
                tier="long_term",
                enrolled_date="2026-01-01",
            )

            # 生活帖、广告、转载、重复抓取、旧帖全部不续期
            for kwargs in [
                {"post_date": "2026-02-10", "is_relevant": True, "is_original": True, "is_lifestyle": True},
                {"post_date": "2026-02-11", "is_relevant": True, "is_original": True, "is_ad": True},
                {"post_date": "2026-02-12", "is_relevant": True, "is_original": False, "is_repost": True},
                {"post_date": "2026-02-13", "is_relevant": True, "is_original": True, "is_duplicate_fetch": True},
                {"post_date": "2025-12-20", "is_relevant": True, "is_original": True},  # 今天抓到的旧帖
            ]:
                renewed, _ = record_post_for_watch(
                    store,
                    author_key="xiaohongshu:u100",
                    topic_id="career",
                    **kwargs,
                )
                self.assertFalse(renewed)

            # 仅给 frontier 主题发一条有效相关新原创（2026-02-15）-> 只续期 frontier，不连带续期 career
            renewed_f, _ = record_post_for_watch(
                store,
                author_key="xiaohongshu:u100",
                topic_id="frontier",
                post_date="2026-02-15",
                is_relevant=True,
                is_original=True,
            )
            self.assertTrue(renewed_f)

            # 2026-01-01 + 89 天 = 2026-03-31 -> career 仍保留
            ev89 = apply_watch_evaluation(
                store,
                author_key="xiaohongshu:u100",
                topic_id="career",
                eval_date="2026-03-31",
                watch_days=90,
                coverage_ok=True,
            )
            self.assertEqual(ev89.elapsed_days, 89)
            self.assertEqual(ev89.new_status, "active")

            # 第 90 天（2026-04-01）如果发生覆盖断档 -> 标 needs_review，绝不自动移出！
            ev90_gap = apply_watch_evaluation(
                store,
                author_key="xiaohongshu:u100",
                topic_id="career",
                eval_date="2026-04-01",
                watch_days=90,
                coverage_ok=False,
                coverage_gap_reason="login_required",
            )
            self.assertEqual(ev90_gap.new_status, "needs_review")
            self.assertEqual(ev90_gap.action, "needs_review")

            # 主题暂停时冻结判定
            ev_paused = apply_watch_evaluation(
                store,
                author_key="xiaohongshu:u100",
                topic_id="career",
                eval_date="2026-04-05",
                watch_days=90,
                topic_paused=True,
                coverage_ok=True,
            )
            self.assertEqual(ev_paused.new_status, "paused")

            # 恢复且覆盖可信满 90 天 -> career 移出活跃池并保留历史，frontier 依然 active（起点 2026-02-15）
            ev90_ok = apply_watch_evaluation(
                store,
                author_key="xiaohongshu:u100",
                topic_id="career",
                eval_date="2026-04-01",
                watch_days=90,
                coverage_ok=True,
            )
            self.assertEqual(ev90_ok.new_status, "expired")
            self.assertEqual(ev90_ok.action, "expire_to_history")

            ev_f = apply_watch_evaluation(
                store,
                author_key="xiaohongshu:u100",
                topic_id="frontier",
                eval_date="2026-04-01",
                watch_days=90,
                coverage_ok=True,
            )
            self.assertEqual(ev_f.new_status, "active")
            self.assertEqual(ev_f.anchor_date, "2026-02-15")

            # 历史行未删除且可再激活
            stored_expired = store.get_watch("xiaohongshu:u100", "career")
            self.assertIsNotNone(stored_expired)
            assert stored_expired is not None
            self.assertEqual(stored_expired.expired_at, "2026-04-01")
            reactivated = reactivate_watch(
                store,
                author_key="xiaohongshu:u100",
                topic_id="career",
                reactivated_date="2026-05-01",
            )
            self.assertEqual(reactivated.status, "active")
            self.assertEqual(reactivated.enrolled_date, "2026-05-01")

            # 长期池不套用 90 天自动退出
            ev_lt = apply_watch_evaluation(
                store,
                author_key="github:gpumode",
                topic_id="frontier",
                eval_date="2026-12-25",
                watch_days=90,
                coverage_ok=True,
            )
            self.assertEqual(ev_lt.action, "long_term_periodic_review")
            self.assertEqual(ev_lt.new_status, "active")

    # 验收 5：单源故障隔离、双站 1.7.1 校验、OPML/RSS 离线解析
    def test_05_fault_isolation_social_guard_and_rss_parser(self) -> None:
        # 5A：小红书返回 login_required，知乎与公开 RSS 正常 -> 批次 partial，绝不抹掉正常结果
        mock_client = _MockSocialClient(
            status_payload={
                "connected": True,
                "version": "1.7.1",
                "window_mode": "dedicated_window",
                "minimize_required": True,
                "busy": False,
                "managed_windows": 0,
            },
            search_by_site={
                "xiaohongshu": {"error": "login_required", "detail": "检测到登录墙"},
                "zhihu": {
                    "items": [
                        {
                            "post_id": "880011",
                            "title": "CUDA 实习一面面经",
                            "author": "知乎答主",
                            "author_id": "zh_88",
                            "url": "https://zhuanlan.zhihu.com/p/880011",
                        }
                    ]
                },
            },
            read_by_url={
                "https://zhuanlan.zhihu.com/p/880011": {
                    "text": "北京暑期实习一面考察 warp divergence 和 shared memory bank conflict。",
                    "truncated": False,
                }
            },
        )
        social_adapter = SocialMcpAdapter(
            mock_client,
            sites=["xiaohongshu", "zhihu"],
            feed_enabled=False,
            search_enabled=True,
            expected_version="1.7.1",
            queries_by_site={"xiaohongshu": ["CUDA 实习", "Triton 实习"], "zhihu": ["CUDA 实习"]},
        )

        # 离线 RSS XML（不联网）
        sample_atom = """<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <title>SGLang Releases</title>
          <entry>
            <id>tag:github.com,2008:Repository/sglang/v0.5.9</id>
            <title>SGLang v0.5.9 RadixAttention Benchmark</title>
            <link rel="alternate" href="https://github.com/sgl-project/sglang/releases/tag/v0.5.9" />
            <updated>2026-12-25T05:00:00Z</updated>
            <summary>Improved prefill throughput on Blackwell GPUs.</summary>
          </entry>
        </feed>
        """
        rss_adapter = RssOpmlAdapter(
            feeds=[FeedSpec(title="SGLang Releases", xml_url="https://github.com/sgl-project/sglang/releases.atom")],
            fetcher=lambda _url, _timeout: sample_atom,
        )
        normal_mem = MemoryStatus(memory_load_pct=65.0, total_phys_mb=16384.0, avail_phys_mb=5500.0)
        res = run_collection(
            settings=self.settings,
            adapters=[rss_adapter, social_adapter],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
            captured_at="2026-12-25T14:00:00+08:00",
        )
        self.assertEqual(res["overall_status"], "partial")
        self.assertEqual(res["total_items_in_day"], 2)
        # 小红书遇 login_required 立刻停止，绝不执行第 2 个查询词
        xhs_calls = [c for c in mock_client.search_calls if c[0] == "xiaohongshu"]
        self.assertEqual(len(xhs_calls), 1)
        by_source = {s["source_id"]: s for s in res["sources"]}
        self.assertEqual(by_source["social:xiaohongshu"]["status"], "blocked")
        self.assertEqual(by_source["social:zhihu"]["status"], "ok")
        self.assertEqual(by_source["rss:SGLang Releases"]["status"], "ok")

        # 5B：旧版本 1.7.0 扩展必须被立即阻止，0 次站内搜索
        old_client = _MockSocialClient(
            status_payload={
                "connected": True,
                "version": "1.7.0",
                "window_mode": "dedicated_window",
                "minimize_required": True,
                "busy": False,
                "managed_windows": 0,
            }
        )
        old_adapter = SocialMcpAdapter(old_client, sites=["xiaohongshu"], feed_enabled=False, expected_version="1.7.1")
        res_old = run_collection(
            settings=self.settings,
            adapters=[old_adapter],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
        )
        self.assertEqual(res_old["overall_status"], "blocked")
        self.assertEqual(len(old_client.search_calls), 0)

        # 5C：校验示例 OPML 离线解析与信源健康度统计
        feeds = parse_opml(EXAMPLE_OPML)
        self.assertGreaterEqual(len(feeds), 4)
        with IntelStore(self.db_path) as store:
            health = store.get_source_health_stats()
            self.assertTrue(any(h["source_id"] == "rss:SGLang Releases" for h in health))

    # 验收 6：零 C 盘写入护栏 + 零黑窗参数 + 三级内存安全阀
    def test_06_c_drive_guard_silent_flags_and_memory_breaker(self) -> None:
        # 6A：任何向 C 盘写盘的操作必须被拦截
        for bad_path in ("C:\\temp\\forbidden.txt", "c:/Users/chn/Desktop/test.json", "C:\\intel.db"):
            with self.assertRaises(UnsafeWritePathError):
                assert_safe_write_path(bad_path)
        with self.assertRaises(UnsafeWritePathError):
            atomic_write_text("C:\\temp\\blocked.txt", "no")
        with self.assertRaises(UnsafeWritePathError):
            IntelStore("C:\\temp\\blocked.db")

        # 6B：接管运行态后临时目录全在 D 盘且禁用 pycache
        dirs = configure_d_drive_runtime(self.runtime_dir)
        self.assertTrue(os.environ["TMP"].upper().startswith("D:"))
        self.assertTrue(os.environ["TEMP"].upper().startswith("D:"))
        self.assertTrue(os.environ["SQLITE_TMPDIR"].upper().startswith("D:"))
        self.assertEqual(Path(os.environ["TMP"]).resolve(), dirs["tmp"].resolve())
        self.assertTrue(sys.dont_write_bytecode)

        # 6C：Windows 下子进程强制带 CREATE_NO_WINDOW
        if os.name == "nt":
            kw = silent_subprocess_kwargs()
            self.assertEqual(kw["creationflags"], 0x08000000)
            self.assertEqual(kw["startupinfo"].wShowWindow, 0)

        # 6D：三级内存熔断（高压跳过 Chrome 双站，仅跑公开源；极危整批退让）
        pub = FixtureAdapter(FIXTURES_DIR / "offline_batch.json", source_kind="public")
        soc = FixtureAdapter(FIXTURES_DIR / "offline_batch.json", source_kind="social")

        high_mem = MemoryStatus(memory_load_pct=92.0, total_phys_mb=16384.0, avail_phys_mb=900.0)
        res_high = run_collection(
            settings=self.settings,
            adapters=[pub, soc],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=high_mem,
        )
        self.assertEqual(res_high["memory_level"], "high_pressure")
        self.assertEqual(res_high["overall_status"], "partial")
        # 公开源 2 条成功入库，双站源被高压熔断跳过（0 条入库）
        self.assertEqual(res_high["total_items_in_day"], 2)
        self.assertTrue(any(s["status"] == "deferred_high_memory" for s in res_high["sources"]))

        crit_mem = MemoryStatus(memory_load_pct=97.0, total_phys_mb=16384.0, avail_phys_mb=380.0)
        dec = evaluate_memory_guard(crit_mem)
        self.assertEqual(dec.level, "critical")
        self.assertFalse(dec.allow_public)
        self.assertFalse(dec.allow_social)

        res_crit = run_collection(
            settings=self.settings,
            adapters=[pub, soc],
            run_date="2026-12-26",
            profile_file=EXAMPLE_PROFILE,
            memory_status=crit_mem,
        )
        self.assertEqual(res_crit["overall_status"], "deferred_high_memory")
        self.assertEqual(res_crit["total_items_in_day"], 0)

    # 验收 7：生效偏好配置临时 overrides 边界正确读取（隔离测试，不改用户真实配置）
    def test_07_profile_overrides_readonly(self) -> None:
        temp_profile = self.sandbox_root / "isolated_profile.json"
        raw = json.loads(EXAMPLE_PROFILE.read_text(encoding="utf-8"))
        raw["overrides"] = [
            {
                "start": "2026-12-25",
                "end": "2027-01-07",
                "lane": "frontier",
                "set": {"enabled": False},
            }
        ]
        temp_profile.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

        eff_in, _ = load_effective_profile(self.settings, run_date="2026-12-25", profile_file=temp_profile)
        eff_out, _ = load_effective_profile(self.settings, run_date="2027-01-08", profile_file=temp_profile)
        self.assertFalse(eff_in["lanes"]["frontier"]["enabled"])
        self.assertTrue(eff_out["lanes"]["frontier"]["enabled"])

    # 验收 8：1.7.2 刷首页推荐流漏斗初筛 + 只对高相关帖子读正文与评论预览
    def test_08_social_feed_funnel_and_comments_preview(self) -> None:
        mock_client = _MockSocialClient(
            status_payload={
                "connected": True,
                "version": "1.7.2",
                "window_mode": "dedicated_window",
                "minimize_required": True,
                "busy": False,
                "managed_windows": 0,
            },
            feed_by_site={
                "xiaohongshu": {
                    "items": [
                        {
                            "post_id": "aaaa00000000000000000001",
                            "title": "北京周末探店穿搭分享，甜品太好吃了",
                            "author": "生活博主",
                            "url": "https://www.xiaohongshu.com/explore/aaaa00000000000000000001",
                        },
                        {
                            "post_id": "aaaa00000000000000000002",
                            "title": "CUDA 保offer训练营原价9980限时优惠价扫码报名",
                            "author": "卖课号",
                            "url": "https://www.xiaohongshu.com/explore/aaaa00000000000000000002",
                        },
                        {
                            "post_id": "aaaa00000000000000000003",
                            "title": "字节推理组暑期实习一面复盘：手写 Triton softmax 与 PagedAttention",
                            "author": "普通求职者",
                            "author_url": "https://www.xiaohongshu.com/user/profile/bbbb00000000000000000003",
                            "url": "https://www.xiaohongshu.com/explore/aaaa00000000000000000003",
                        },
                    ]
                }
            },
            read_by_url={
                "https://www.xiaohongshu.com/explore/aaaa00000000000000000003": {
                    "title": "字节推理组暑期实习一面复盘：手写 Triton softmax 与 PagedAttention",
                    "text": "北京字节暑期实习一面问了 Triton softmax mask 边界和 PagedAttention 显存池管理。",
                    "author": "普通求职者",
                    "truncated": False,
                    "comments": [
                        {"author": "路人A", "text": "同部门二面还追问了 Blackwell TMA 与 warp specialization", "reply": False},
                        {"author": "普通求职者", "text": "感谢补充，确实看到有人被问到 TMA", "reply": True},
                    ],
                    "comment_status": {"reported": 12, "loaded": 2, "returned": 2, "stop_reason": "preview"},
                }
            },
        )
        adapter = SocialMcpAdapter(
            mock_client,
            sites=["xiaohongshu"],
            feed_enabled=True,
            search_enabled=False,
            expected_version="1.7.2",
            read_top_n=5,
        )
        normal_mem = MemoryStatus(memory_load_pct=70.0, total_phys_mb=16384.0, avail_phys_mb=4500.0)
        res = run_collection(
            settings=self.settings,
            adapters=[adapter],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
        )
        self.assertEqual(res["overall_status"], "ok")
        self.assertEqual(res["total_items_in_day"], 1)
        # 生活帖和强广告在漏斗层直接过滤，绝不触发 social_read
        self.assertEqual(
            mock_client.read_calls,
            ["https://www.xiaohongshu.com/explore/aaaa00000000000000000003"],
        )
        with IntelStore(self.db_path) as store:
            stored = store.get_post("xiaohongshu:aaaa00000000000000000003")
            assert stored is not None
            self.assertEqual(stored.discovery_mode, "feed")
            self.assertEqual(len(stored.comments_preview), 2)
            self.assertIn("TMA", stored.comments_preview[0]["text"])

        # 未升级到 1.7.2 时启用 feed 必须立刻阻断
        old_171 = _MockSocialClient(
            status_payload={
                "connected": True,
                "version": "1.7.1",
                "window_mode": "dedicated_window",
                "minimize_required": True,
                "busy": False,
                "managed_windows": 0,
            }
        )
        blocked_adapter = SocialMcpAdapter(old_171, sites=["xiaohongshu"], feed_enabled=True, expected_version="1.7.2")
        res_blocked = run_collection(
            settings=self.settings,
            adapters=[blocked_adapter],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
        )
        self.assertEqual(res_blocked["overall_status"], "blocked")
        self.assertEqual(len(old_171.feed_calls), 0)

    # 验收 9：话题记忆库新旧对比（首次发现 NEW / 沉寂 >= 30 天久违重提 RESURFACED / 近期高频 ONGOING）
    def test_09_topic_memory_new_and_resurfaced(self) -> None:
        with IntelStore(self.db_path) as store:
            # 预设两条历史记录：一个 45 天前出现过，一个 3 天前出现过
            store.seed_topic_memory(
                topic_tag="投机解码",
                first_seen_date="2026-10-01",
                last_seen_date="2026-11-10",
                mention_count=2,
                last_source_key="zhihu:old_01",
                sample_title="早期投机解码实测",
            )
            store.seed_topic_memory(
                topic_tag="vLLM 与 PagedAttention",
                first_seen_date="2026-12-01",
                last_seen_date="2026-12-22",
                mention_count=5,
                last_source_key="zhihu:recent_01",
                sample_title="vLLM 日常更新",
            )

            item_resurfaced = CollectedItem(
                source_key="zhihu:new_spec_01",
                platform="zhihu",
                post_id="new_spec_01",
                lane="frontier",
                region="cn_mainland",
                title="EAGLE 投机解码最新实测回归",
                canonical_url="https://zhuanlan.zhihu.com/p/new_spec_01",
                captured_at="2026-12-25T10:00:00+08:00",
                topic_tags=["投机解码"],
                review_status="clear_pass",
            )
            st1, det1 = store.evaluate_and_update_novelty(item_resurfaced, run_date="2026-12-25", resurface_gap_days=30)
            self.assertEqual(st1, "RESURFACED")
            self.assertIn("45 天", det1)

            item_new = CollectedItem(
                source_key="zhihu:new_tma_01",
                platform="zhihu",
                post_id="new_tma_01",
                lane="frontier",
                region="cn_mainland",
                title="Blackwell TMA 异步搬运实测",
                canonical_url="https://zhuanlan.zhihu.com/p/new_tma_01",
                captured_at="2026-12-25T10:05:00+08:00",
                topic_tags=["CUTLASS/CuTe/TMA"],
                review_status="clear_pass",
            )
            st2, det2 = store.evaluate_and_update_novelty(item_new, run_date="2026-12-25", resurface_gap_days=30)
            self.assertEqual(st2, "NEW")
            self.assertIn("CUTLASS/CuTe/TMA", det2)

            item_ongoing = CollectedItem(
                source_key="zhihu:ongoing_vllm_01",
                platform="zhihu",
                post_id="ongoing_vllm_01",
                lane="frontier",
                region="cn_mainland",
                title="vLLM PagedAttention 常规排查",
                canonical_url="https://zhuanlan.zhihu.com/p/ongoing_vllm_01",
                captured_at="2026-12-25T10:10:00+08:00",
                topic_tags=["vLLM 与 PagedAttention"],
                review_status="clear_pass",
            )
            st3, _ = store.evaluate_and_update_novelty(item_ongoing, run_date="2026-12-25", resurface_gap_days=30)
            self.assertEqual(st3, "ONGOING")

    # 验收 10：仅国内就业过滤 + 清爽版日报格式（开头只留日期，不含海外实习及第 4/5 节）
    def test_10_domestic_only_and_clean_daily_report(self) -> None:
        pub = FixtureAdapter(FIXTURES_DIR / "offline_batch.json", source_kind="public")
        soc = FixtureAdapter(FIXTURES_DIR / "offline_batch.json", source_kind="social")
        normal_mem = MemoryStatus(memory_load_pct=65.0, total_phys_mb=16384.0, avail_phys_mb=5000.0)
        run_collection(
            settings=self.settings,
            adapters=[pub, soc],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
            captured_at="2026-12-25T10:00:00+08:00",
        )
        with IntelStore(self.db_path) as store:
            overseas_post = store.get_post("reddit:t3_inf9981")
            assert overseas_post is not None
            # 生效配置为仅中国大陆，海外求职自动标为不相关
            self.assertFalse(overseas_post.is_relevant)

            day_items = store.list_posts_for_date("2026-12-25")
            report_md = render_clean_daily_report(run_date="2026-12-25", items=day_items)
            self.assertTrue(report_md.startswith("# 每日情报｜2026-12-25\n"))
            self.assertNotIn("批次编号", report_md)
            self.assertNotIn("内存水位", report_md)
            self.assertNotIn("海外单列", report_md)
            self.assertNotIn("Bay Area Inference Engineer", report_md)
            self.assertNotIn("广告过滤与异常样本", report_md)
            self.assertNotIn("覆盖状态与缺口", report_md)
            self.assertIn("今日新增量与久违重提", report_md)
            self.assertIn("某大厂 AI Infra 暑期实习一面挂复盘", report_md)
            self.assertIn("vLLM v0.8.5 Release", report_md)

    # 验收 11：V2EX 公开只读适配器与 OPML keyword 精准过滤
    def test_11_v2ex_adapter_and_keyword_rss_filter(self) -> None:
        now_ts = 1798192800  # 2026-12-25T18:00:00+08:00
        mock_v2ex_json = json.dumps(
            [
                {
                    "id": 1100001,
                    "title": "[北京] 某大模型公司招 AI Infra / CUDA 推理实习生",
                    "content": "方向是 vLLM 和 Triton 算子优化，北京海淀。",
                    "url": "https://www.v2ex.com/t/1100001",
                    "created": now_ts - 3600,
                    "replies": 14,
                    "member": {"username": "infra_hr"},
                },
                {
                    "id": 1100002,
                    "title": "[新加坡海外岗] Senior CUDA Engineer",
                    "content": "Singapore onsite AI Infra position.",
                    "url": "https://www.v2ex.com/t/1100002",
                    "created": now_ts - 3600,
                    "replies": 3,
                    "member": {"username": "sg_recruiter"},
                },
                {
                    "id": 1100003,
                    "title": "求推荐一款好用的机械键盘",
                    "content": "平时打字办公用。",
                    "url": "https://www.v2ex.com/t/1100003",
                    "created": now_ts - 3600,
                    "replies": 22,
                    "member": {"username": "typing_fan"},
                },
            ],
            ensure_ascii=False,
        )
        v2ex_adapter = V2exPublicAdapter(nodes=["jobs"], fetcher=lambda _u, _t: mock_v2ex_json)

        sample_arxiv = """<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0"><channel><title>arXiv cs.DC</title>
          <item>
            <title>Fast FP8 FlashAttention Kernel for Blackwell GPUs</title>
            <link>https://arxiv.org/abs/2612.99999</link>
            <guid>oai:arXiv.org:2612.99999</guid>
            <pubDate>Fri, 25 Dec 2026 05:00:00 GMT</pubDate>
            <description>CUDA and Triton inference serving optimization.</description>
          </item>
          <item>
            <title>A Survey of Classic Database Lock Protocols in 1990s</title>
            <link>https://arxiv.org/abs/2612.88888</link>
            <guid>oai:arXiv.org:2612.88888</guid>
            <pubDate>Fri, 25 Dec 2026 05:00:00 GMT</pubDate>
            <description>Unrelated legacy transaction locking study.</description>
          </item>
        </channel></rss>"""
        rss_adapter = RssOpmlAdapter(
            feeds=[FeedSpec(title="arXiv cs.DC", xml_url="https://rss.arxiv.org/rss/cs.DC", filter_mode="keyword")],
            fetcher=lambda _u, _t: sample_arxiv,
        )
        normal_mem = MemoryStatus(memory_load_pct=65.0, total_phys_mb=16384.0, avail_phys_mb=5000.0)
        res = run_collection(
            settings=self.settings,
            adapters=[v2ex_adapter, rss_adapter],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
            captured_at="2026-12-25T18:30:00+08:00",
        )
        self.assertEqual(res["overall_status"], "ok")
        # V2EX 只留国内 AI Infra 岗（排除海外岗与键盘帖），arXiv 只留 GPU/推理（排除无关数据库论文）
        self.assertEqual(res["total_items_in_day"], 2)
        with IntelStore(self.db_path) as store:
            self.assertIsNotNone(store.get_post("v2ex:1100001"))
            self.assertIsNone(store.get_post("v2ex:1100002"))
            self.assertIsNone(store.get_post("v2ex:1100003"))
            self.assertIsNotNone(store.get_post("arxiv:oai:arXiv.org:2612.99999"))
            self.assertIsNone(store.get_post("arxiv:oai:arXiv.org:2612.88888"))

    # 验收 12：可配置话题词典热加载（识别国产卡、MegaKernel、One Model One Engine 等）
    def test_12_configurable_topic_dictionary(self) -> None:
        topics_file = PROJECT_ROOT / "config" / "topics.example.json"
        item = CollectedItem(
            source_key="xiaohongshu:topic_test_01",
            platform="xiaohongshu",
            post_id="topic_test_01",
            title="国产算力卡燧原/沐曦推理适配与 Mirage MegaKernel 对比",
            canonical_url="https://www.xiaohongshu.com/explore/topic_test_01",
            captured_at="2026-12-25T19:00:00+08:00",
            text="讨论了 One Model One Engine 与 SparseMLA 在 B200 TMA 上的实践。",
        )
        tags = extract_topic_tags(item, topics_path=topics_file)
        self.assertIn("国产算力卡适配", tags)
        self.assertIn("MegaKernel 与算子融合", tags)
        self.assertIn("One Model One Engine", tags)
        self.assertIn("MLA 与稀疏注意力", tags)
        self.assertIn("CUTLASS/CuTe/TMA", tags)

        runtime_item = CollectedItem(
            source_key="github:runtime_topic_test_02",
            platform="github",
            post_id="runtime_topic_test_02",
            title="Agent Runtime Firecracker MicroVM 沙箱与 Multi-Agent 模型路由调度",
            canonical_url="https://github.com/e2b-dev/e2b/releases/tag/v1.0",
            captured_at="2026-12-25T19:30:00+08:00",
            text="结合 LMCache KV Offload、GPU Scheduling 与 P99 尾延迟性能归因 Benchmark。",
        )
        rtags = extract_topic_tags(runtime_item, topics_path=topics_file)
        self.assertIn("Agent Runtime 与执行沙箱", rtags)
        self.assertIn("Multi-Agent 编排与路由调度", rtags)
        self.assertIn("Inference Runtime 与 KV 调度", rtags)
        self.assertIn("GPU 调度与算力资源管理", rtags)
        self.assertIn("性能归因与系统 Benchmark", rtags)

    # 验收 13：作者追踪池 CLI 与伯乐式本地作者画像
    def test_13_author_watch_cli_and_review(self) -> None:
        local_cfg = self.sandbox_root / "settings_cli.json"
        local_cfg.write_text(json.dumps(self.settings, ensure_ascii=False, indent=2), encoding="utf-8")

        with IntelStore(self.db_path) as store:
            store.record_batch(
                run_id="run-cli-test",
                run_date="2026-12-25",
                timezone="Asia/Shanghai",
                window_start="2026-12-24T19:00:00+08:00",
                window_end="2026-12-25T19:00:00+08:00",
                profile_revision=2,
                overall_status="ok",
                memory_level="normal",
                created_at="2026-12-25T19:00:00+08:00",
            )
            store.upsert_post(
                CollectedItem(
                    source_key="zhihu:cli_post_1",
                    platform="zhihu",
                    post_id="cli_post_1",
                    lane="frontier",
                    region="cn_mainland",
                    title="低时延推理复盘",
                    author="溪枬",
                    author_id="xinan_01",
                    author_url="https://www.zhihu.com/people/xinan_01",
                    canonical_url="https://zhuanlan.zhihu.com/p/cli_post_1",
                    captured_at="2026-12-25T19:00:00+08:00",
                    topic_tags=["MegaKernel 与算子融合"],
                    review_status="clear_pass",
                ),
                run_id="run-cli-test",
                run_date="2026-12-25",
            )

        self.assertEqual(
            cli_main(
                [
                    "--settings",
                    str(local_cfg),
                    "watch-add",
                    "--platform",
                    "zhihu",
                    "--author-id",
                    "xinan_01",
                    "--author-name",
                    "溪枬",
                    "--topic",
                    "frontier",
                    "--tier",
                    "temp_watch",
                    "--date",
                    "2026-12-25",
                ]
            ),
            0,
        )
        self.assertEqual(
            cli_main(
                [
                    "--settings",
                    str(local_cfg),
                    "watch-promote",
                    "--author-key",
                    "zhihu:xinan_01",
                    "--topic",
                    "frontier",
                    "--tier",
                    "long_term",
                    "--date",
                    "2026-12-25",
                ]
            ),
            0,
        )
        with IntelStore(self.db_path) as store:
            rec = store.get_watch("zhihu:xinan_01", "frontier")
            assert rec is not None
            self.assertEqual(rec.tier, "long_term")
            summary = store.get_author_summary("zhihu:xinan_01")
            self.assertEqual(summary["local_post_count"], 1)
            self.assertEqual(summary["relevant_non_ad_count"], 1)
            self.assertEqual(len(summary["watch_records"]), 1)

    # 验收 14：Horizon 扩展（Hacker News Algolia + Google News RSS + Reddit 技术前沿与风控阻断）
    def test_14_horizon_hn_gnews_and_reddit_guard(self) -> None:
        now_ts = 1798192800  # 2026-12-25T18:00:00+08:00
        hn_payload = json.dumps(
            {
                "hits": [
                    {
                        "objectID": "45001122",
                        "title": "FlashAttention-4 FP4 Kernel Benchmarks on Blackwell B200",
                        "url": "https://example.org/fa4-b200",
                        "author": "cuda_dev",
                        "points": 188,
                        "num_comments": 64,
                        "created_at_i": now_ts - 3600,
                    },
                    {
                        "objectID": "45001123",
                        "title": "Ask HN: Who is hiring? (CUDA / GPU Roles)",
                        "url": "",
                        "author": "whoishiring",
                        "points": 320,
                        "num_comments": 400,
                        "created_at_i": now_ts - 3600,
                    },
                ]
            }
        )
        hn_adapter = HackerNewsAdapter(queries=["CUDA FlashAttention"], fetcher=lambda _u, _t: hn_payload)

        gnews_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Google News</title>
          <item>
            <title>腾讯云联合 MiniMax 完成 20 余项沙箱优化，加速大模型强化学习推理 - 量子位</title>
            <link>https://news.google.com/rss/articles/demo_minimax_01</link>
            <guid>gnews_minimax_01</guid>
            <pubDate>Fri, 25 Dec 2026 07:30:00 GMT</pubDate>
            <description>聚焦 Agent 沙箱与大模型推理集群优化。</description>
            <source url="https://www.qbitai.com">量子位</source>
          </item>
          <item>
            <title>某品牌新款咖啡机上市 - 生活周刊</title>
            <link>https://news.google.com/rss/articles/demo_coffee_02</link>
            <guid>gnews_coffee_02</guid>
            <pubDate>Fri, 25 Dec 2026 07:30:00 GMT</pubDate>
            <description>家电消费新品评测。</description>
            <source url="https://example.com">生活周刊</source>
          </item>
        </channel></rss>"""
        gnews_adapter = GoogleNewsRssAdapter(
            queries=[{"name": "cn_test", "query": "AI Infra", "hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans", "region": "cn_mainland"}],
            fetcher=lambda _u, _t: gnews_xml,
        )

        reddit_json = json.dumps(
            {
                "data": {
                    "children": [
                        {
                            "data": {
                                "name": "t3_cuda991",
                                "title": "Warp specialization with TMA in CUTLASS 4.9",
                                "selftext": "Measured 1.3x speedup on RTX 5060 / Blackwell.",
                                "permalink": "/r/CUDA/comments/cuda991/warp_tma/",
                                "author": "kernel_hacker",
                                "score": 95,
                                "num_comments": 21,
                                "created_utc": now_ts - 7200,
                            }
                        },
                        {
                            "data": {
                                "name": "t3_job992",
                                "title": "CUDA GPU Internship Interview Advice for US New Grad",
                                "selftext": "Looking for Bay Area salary and resume feedback.",
                                "permalink": "/r/CUDA/comments/job992/intern/",
                                "author": "us_student",
                                "score": 120,
                                "num_comments": 40,
                                "created_utc": now_ts - 7200,
                            }
                        },
                    ]
                }
            }
        )
        reddit_ok = RedditPublicAdapter(subreddits=["CUDA"], fetcher=lambda _u, _t: reddit_json)

        normal_mem = MemoryStatus(memory_load_pct=65.0, total_phys_mb=16384.0, avail_phys_mb=5000.0)
        res = run_collection(
            settings=self.settings,
            adapters=[hn_adapter, gnews_adapter, reddit_ok],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
            captured_at="2026-12-25T18:30:00+08:00",
        )
        self.assertEqual(res["overall_status"], "ok")
        self.assertEqual(res["total_items_in_day"], 3)
        with IntelStore(self.db_path) as store:
            self.assertIsNotNone(store.get_post("hackernews:45001122"))
            self.assertIsNone(store.get_post("hackernews:45001123"))
            gn = store.get_post("google_news:gnews_minimax_01")
            assert gn is not None
            self.assertNotIn(" - 量子位", gn.title)
            self.assertEqual(gn.author, "量子位")
            self.assertIsNotNone(store.get_post("reddit:t3_cuda991"))
            self.assertIsNone(store.get_post("reddit:t3_job992"))

        # Reddit 遇 HTML 拦截页时立刻阻断并不继续请求后续子版
        reddit_calls: list[str] = []

        def _html_block(url: str, _t: int) -> str:
            reddit_calls.append(url)
            return "<!DOCTYPE html><html><body>Blocked</body></html>"

        reddit_blocked = RedditPublicAdapter(subreddits=["LocalLLaMA", "CUDA"], fetcher=_html_block)
        res_blk = run_collection(
            settings=self.settings,
            adapters=[reddit_blocked],
            run_date="2026-12-26",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
        )
        self.assertEqual(res_blk["overall_status"], "blocked")
        self.assertEqual(len(reddit_calls), 1)

    # 验收 15：TrendRadar GitHub Trending + B 站公开只读（含风控阻断）+ rsshub:// 协议零常驻解析
    def test_15_trend_github_bilibili_and_rsshub_protocol(self) -> None:
        now_ts = 1798192800
        gh_html = """
        <article class="Box-row">
          <h2><a href="/deepseek-ai/FlashMLA-Demo">deepseek-ai / FlashMLA-Demo</a></h2>
          <p class="col-9 color-fg-muted my-1 pr-4">High-throughput CUDA MLA decoding kernels for Hopper and Blackwell GPUs.</p>
          <span itemprop="programmingLanguage">CUDA</span>
          <span>1,280 stars today</span>
        </article>
        <article class="Box-row">
          <h2><a href="/someone/cute-wallpaper-pack">someone / cute-wallpaper-pack</a></h2>
          <p class="col-9 color-fg-muted my-1 pr-4">Minimal desktop wallpapers for macOS.</p>
          <span itemprop="programmingLanguage">CSS</span>
          <span>450 stars today</span>
        </article>
        """
        gh_adapter = GitHubTrendingAdapter(
            targets=[{"name": "daily_all", "language": "", "since": "daily"}],
            fetcher=lambda _u, _t: gh_html,
        )

        bili_ok_json = json.dumps(
            {
                "code": 0,
                "message": "0",
                "data": {
                    "list": [
                        {
                            "bvid": "BV1cudaTest99",
                            "title": "从零手写 Triton FlashAttention 算子与 Nsight 瓶颈定位",
                            "desc": "实测 RTX 5060 显存带宽与 shared memory 优化。",
                            "tname": "计算机技术",
                            "pubdate": now_ts - 3600,
                            "owner": {"mid": 123456, "name": "算子研究社"},
                            "stat": {"view": 38000, "like": 2400, "reply": 180},
                        },
                        {
                            "bvid": "BV1lifeNoise88",
                            "title": "周末露营美食制作 vlog",
                            "desc": "烤肉教程。",
                            "tname": "日常",
                            "pubdate": now_ts - 3600,
                            "owner": {"mid": 654321, "name": "美食博主"},
                            "stat": {"view": 90000, "like": 5000, "reply": 300},
                        },
                    ]
                },
            },
            ensure_ascii=False,
        )
        bili_block_json = json.dumps({"code": -352, "message": "风控校验失败"})

        def _bili_fetcher(url: str, _t: int) -> str:
            return bili_block_json if "risk_ep" in url else bili_ok_json

        bili_adapter = BilibiliPublicAdapter(
            endpoints=[
                {"name": "tech_newlist", "url": "https://api.bilibili.com/x/web-interface/newlist?rid=188"},
                {"name": "risk_ep", "url": "https://api.bilibili.com/x/web-interface/risk_ep"},
            ],
            fetcher=_bili_fetcher,
        )

        # rsshub:// 未配置底座时安全跳过（0 报错），配置后准确展开 URL
        self.assertEqual(resolve_rsshub_url("rsshub://github/trending/daily/cuda", ""), (None, "rsshub_unconfigured"))
        self.assertEqual(
            resolve_rsshub_url("rsshub://github/trending/daily/cuda", "http://127.0.0.1:1200/"),
            ("http://127.0.0.1:1200/github/trending/daily/cuda", None),
        )

        fetched_rsshub_urls: list[str] = []
        sample_rsshub_xml = """<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0"><channel><title>RSSHub Demo</title>
          <item>
            <title>vLLM PagedAttention KV Cache Benchmark</title>
            <link>https://example.org/vllm-kv</link>
            <guid>rsshub_vllm_01</guid>
            <pubDate>Fri, 25 Dec 2026 08:00:00 GMT</pubDate>
            <description>CUDA inference latency test.</description>
          </item>
        </channel></rss>"""

        def _rsshub_fetch(url: str, _t: int) -> str:
            fetched_rsshub_urls.append(url)
            return sample_rsshub_xml

        rsshub_unconfigured = RssOpmlAdapter(
            feeds=[FeedSpec(title="RSSHub Skip", xml_url="rsshub://github/trending/daily/cuda")],
            rsshub_base_url="",
            fetcher=_rsshub_fetch,
        )
        rsshub_configured = RssOpmlAdapter(
            feeds=[FeedSpec(title="RSSHub Active", xml_url="rsshub://github/trending/daily/cuda")],
            rsshub_base_url="http://127.0.0.1:1200",
            fetcher=_rsshub_fetch,
        )

        normal_mem = MemoryStatus(memory_load_pct=65.0, total_phys_mb=16384.0, avail_phys_mb=5000.0)
        res = run_collection(
            settings=self.settings,
            adapters=[gh_adapter, bili_adapter, rsshub_unconfigured, rsshub_configured],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
            captured_at="2026-12-25T18:30:00+08:00",
        )
        self.assertEqual(res["overall_status"], "partial")  # risk_ep 优雅 blocked，其余正常
        self.assertEqual(res["total_items_in_day"], 3)
        self.assertEqual(fetched_rsshub_urls, ["http://127.0.0.1:1200/github/trending/daily/cuda"])
        by_src = {s["source_id"]: s for s in res["sources"]}
        self.assertEqual(by_src["bilibili:risk_ep"]["status"], "blocked")
        self.assertEqual(by_src["rss:RSSHub Skip"]["status"], "empty")
        self.assertEqual(by_src["rss:RSSHub Skip"]["error_code"], "rsshub_unconfigured")
        with IntelStore(self.db_path) as store:
            self.assertIsNotNone(store.get_post("github:trending_deepseek-ai_FlashMLA-Demo"))
            self.assertIsNone(store.get_post("github:trending_someone_cute-wallpaper-pack"))
            self.assertIsNotNone(store.get_post("bilibili:BV1cudaTest99"))
            self.assertIsNone(store.get_post("bilibili:BV1lifeNoise88"))

    # 验收 16：跨源交叉印证聚簇、国内独立面经绝不误合并、时间衰减与跨天已见降权
    def test_16_cross_source_clustering_recency_and_cross_day_dedup(self) -> None:
        items = [
            # 同事件跨 3 平台（GitHub + HN + Google News）-> 应聚簇且主条目获得多源交叉印证加分
            CollectedItem(
                source_key="github:vllm_v036",
                platform="github",
                post_id="vllm_v036",
                lane="frontier",
                region="global",
                title="vLLM v0.36.0 Blackwell FP4 FlashAttention Release",
                canonical_url="https://github.com/vllm-project/vllm/releases/tag/v0.36.0",
                published_at="2026-12-25T16:00:00+08:00",
                captured_at="2026-12-25T18:00:00+08:00",
                first_seen_at="2026-12-25T18:00:00+08:00",
                evidence_type="official",
                review_status="clear_pass",
                novelty_status="NEW",
            ),
            CollectedItem(
                source_key="hackernews:998877",
                platform="hackernews",
                post_id="998877",
                lane="frontier",
                region="global",
                title="vLLM v0.36.0 Blackwell FP4 FlashAttention Release Discussion",
                canonical_url="https://news.ycombinator.com/item?id=998877",
                published_at="2026-12-25T16:30:00+08:00",
                captured_at="2026-12-25T18:00:00+08:00",
                first_seen_at="2026-12-25T18:00:00+08:00",
                review_status="clear_pass",
                novelty_status="NEW",
            ),
            CollectedItem(
                source_key="google_news:g_vllm_36",
                platform="google_news",
                post_id="g_vllm_36",
                lane="frontier",
                region="global",
                title="vLLM v0.36.0 Blackwell FP4 FlashAttention",
                canonical_url="https://news.google.com/rss/articles/vllm_36",
                published_at="2026-12-25T17:00:00+08:00",
                captured_at="2026-12-25T18:00:00+08:00",
                first_seen_at="2026-12-25T18:00:00+08:00",
                review_status="clear_pass",
                novelty_status="NEW",
            ),
            # 跨天已见条目（昨天入库）-> 应被降权
            CollectedItem(
                source_key="github:old_yesterday",
                platform="github",
                post_id="old_yesterday",
                lane="frontier",
                region="global",
                title="Triton 3.9.0 Minor Patch",
                canonical_url="https://github.com/triton-lang/triton/releases/tag/v3.9.0",
                published_at="2026-12-24T08:00:00+08:00",
                captured_at="2026-12-25T18:00:00+08:00",
                first_seen_at="2026-12-24T09:00:00+08:00",
                evidence_type="official",
                review_status="clear_pass",
                novelty_status="ONGOING",
            ),
            # 两位不同作者的同公司国内面经 -> 严禁合并，保持各自 primary
            CollectedItem(
                source_key="zhihu:cand_a",
                platform="zhihu",
                post_id="cand_a",
                lane="career",
                region="cn_mainland",
                title="字节 AI Infra 暑期实习一面面经 CUDA Triton",
                author="候选人甲",
                author_id="u_alpha",
                canonical_url="https://zhuanlan.zhihu.com/p/cand_a",
                published_at="2026-12-25T15:00:00+08:00",
                captured_at="2026-12-25T18:00:00+08:00",
                first_seen_at="2026-12-25T18:00:00+08:00",
                review_status="needs_llm_review",
            ),
            CollectedItem(
                source_key="zhihu:cand_b",
                platform="zhihu",
                post_id="cand_b",
                lane="career",
                region="cn_mainland",
                title="字节 AI Infra 暑期实习一面面经 CUDA Triton",
                author="候选人乙",
                author_id="u_beta",
                canonical_url="https://zhuanlan.zhihu.com/p/cand_b",
                published_at="2026-12-25T15:05:00+08:00",
                captured_at="2026-12-25T18:00:00+08:00",
                first_seen_at="2026-12-25T18:00:00+08:00",
                review_status="needs_llm_review",
            ),
        ]

        ranked = cluster_and_rank_items(
            items,
            run_date="2026-12-25",
            reference_time="2026-12-25T18:30:00+08:00",
        )
        by_key = {it.source_key: it for it in ranked}
        self.assertEqual(by_key["github:vllm_v036"].corroboration_count, 3)
        self.assertEqual(by_key["github:vllm_v036"].cluster_id, by_key["hackernews:998877"].cluster_id)
        self.assertEqual(by_key["github:vllm_v036"].cluster_id, by_key["google_news:g_vllm_36"].cluster_id)
        roles = {
            by_key["github:vllm_v036"].cluster_role,
            by_key["hackernews:998877"].cluster_role,
            by_key["google_news:g_vllm_36"].cluster_role,
        }
        self.assertEqual(roles, {"primary", "secondary"})
        # 多源印证主条目必须显著高于昨天已见旧条目
        self.assertGreater(by_key["github:vllm_v036"].rank_score, by_key["github:old_yesterday"].rank_score + 4.0)
        self.assertTrue(any("跨天已见" in r for r in by_key["github:old_yesterday"].score_reasons))
        # 两位不同作者的国内面经绝对不能被聚成一个簇
        self.assertNotEqual(by_key["zhihu:cand_a"].cluster_id, by_key["zhihu:cand_b"].cluster_id)
        self.assertEqual(by_key["zhihu:cand_a"].cluster_role, "primary")
        self.assertEqual(by_key["zhihu:cand_b"].cluster_role, "primary")
        # 清爽日报自动隐藏 secondary 回声但保留主条目和两位独立候选人
        clean_md = render_clean_daily_report(run_date="2026-12-25", items=ranked)
        self.assertIn("zhihu:cand_a", clean_md)
        self.assertIn("zhihu:cand_b", clean_md)
        self.assertEqual(clean_md.count("vLLM v0.36.0"), 2)  # 仅在顶栏新发现+正文主条目各出现一次，无次要回声重复

    # 验收 17：NewsBlur 式本地反馈权重学习 CLI（影响排序且绝不改写永久 profile.json）
    def test_17_newsblur_feedback_weights_cli_and_ranking(self) -> None:
        isolated_profile = self.sandbox_root / "profile_readonly.json"
        profile_text_before = EXAMPLE_PROFILE.read_text(encoding="utf-8")
        isolated_profile.write_text(profile_text_before, encoding="utf-8")
        self.settings["profile"]["file_path"] = str(isolated_profile)
        local_cfg = self.sandbox_root / "settings_fb.json"
        local_cfg.write_text(json.dumps(self.settings, ensure_ascii=False, indent=2), encoding="utf-8")

        item_a = CollectedItem(
            source_key="zhihu:fb_a",
            platform="zhihu",
            post_id="fb_a",
            lane="frontier",
            region="cn_mainland",
            title="Triton 编程实践笔记",
            author="硬核作者A",
            author_id="author_a",
            canonical_url="https://zhuanlan.zhihu.com/p/fb_a",
            published_at="2026-12-25T15:00:00+08:00",
            captured_at="2026-12-25T18:00:00+08:00",
            first_seen_at="2026-12-25T18:00:00+08:00",
            topic_tags=["Triton 编程"],
            review_status="clear_pass",
        )
        item_b = CollectedItem(
            source_key="zhihu:fb_b",
            platform="zhihu",
            post_id="fb_b",
            lane="frontier",
            region="cn_mainland",
            title="泛泛而谈的行业观察",
            author="灌水作者B",
            author_id="author_b",
            canonical_url="https://zhuanlan.zhihu.com/p/fb_b",
            published_at="2026-12-25T15:00:00+08:00",
            captured_at="2026-12-25T18:00:00+08:00",
            first_seen_at="2026-12-25T18:00:00+08:00",
            topic_tags=["量化与低精度推理"],
            review_status="clear_pass",
        )
        with IntelStore(self.db_path) as store:
            store.record_batch(
                run_id="run-fb",
                run_date="2026-12-25",
                timezone="Asia/Shanghai",
                window_start="2026-12-24T18:00:00+08:00",
                window_end="2026-12-25T18:00:00+08:00",
                profile_revision=2,
                overall_status="ok",
                memory_level="normal",
                created_at="2026-12-25T18:00:00+08:00",
            )
            store.upsert_post(item_a, run_id="run-fb", run_date="2026-12-25")
            store.upsert_post(item_b, run_id="run-fb", run_date="2026-12-25")
            store.save_report_index(
                report_id="PI-20261225-99",
                report_date="2026-12-25",
                run_id="run-fb",
                items=[
                    {"item_id": "1", "title": item_a.title, "source_keys": ["zhihu:fb_a"]},
                    {"item_id": "2", "title": item_b.title, "source_keys": ["zhihu:fb_b"]},
                ],
                synced_at="2026-12-25T18:05:00+08:00",
            )

        # 通过日报编号点赞第 1 条、点踩第 2 条
        self.assertEqual(
            cli_main(
                [
                    "--settings",
                    str(local_cfg),
                    "feedback",
                    "--sentiment",
                    "like",
                    "--report-id",
                    "PI-20261225-99",
                    "--item-id",
                    "1",
                    "--reason",
                    "硬核干货多看",
                ]
            ),
            0,
        )
        self.assertEqual(
            cli_main(
                [
                    "--settings",
                    str(local_cfg),
                    "feedback",
                    "--sentiment",
                    "dislike",
                    "--report-id",
                    "PI-20261225-99",
                    "--item-id",
                    "2",
                    "--reason",
                    "太水少看",
                ]
            ),
            0,
        )
        self.assertEqual(cli_main(["--settings", str(local_cfg), "feedback-list"]), 0)

        # 验证永久 profile.json 纹丝不动
        self.assertEqual(isolated_profile.read_text(encoding="utf-8"), profile_text_before)

        # 验证反馈权重显著拉开了排序分
        with IntelStore(self.db_path) as store:
            fb_weights = store.get_feedback_weights()
            self.assertGreater(fb_weights[("author", "zhihu:author_a")], 0.0)
            self.assertLess(fb_weights[("author", "zhihu:author_b")], 0.0)
            ranked = cluster_and_rank_items(
                [item_b, item_a],
                run_date="2026-12-25",
                reference_time="2026-12-25T18:30:00+08:00",
                feedback_weights=fb_weights,
            )
            self.assertEqual(ranked[0].source_key, "zhihu:fb_a")
            self.assertGreater(ranked[0].rank_score, ranked[1].rank_score + 2.5)

        # 清空本地反馈权重
        self.assertEqual(cli_main(["--settings", str(local_cfg), "feedback-reset"]), 0)
        with IntelStore(self.db_path) as store:
            self.assertEqual(len(store.list_feedback_weights()), 0)

    # 验收 18：国内大厂官方校招实习公开适配器（红/快/腾/美）+ 稀土掘金最新面经适配器
    def test_18_cn_official_jobs_and_juejin_adapter(self) -> None:
        now_ts = 1798192800  # 2026-12-25T18:00:00+08:00
        xhs_jobs_json = json.dumps(
            {
                "data": {
                    "list": [
                        {
                            "positionId": "20173",
                            "positionName": "大模型推理引擎研发工程师（练习生）",
                            "workplace": "北京市，上海市",
                            "publishTime": "2026-12-25",
                            "duty": "研发面向 LLM/MLLM 的推理服务框架，并行计算与算子优化。",
                        },
                        {
                            "positionId": "22056",
                            "positionName": "【2027校招】大模型推理加速研发工程师",
                            "workplace": "北京市，杭州市",
                            "publishTime": "2026-12-22",
                            "duty": "参与 rLLM 推理框架、KV Router 与 PD 分离建设。",
                        },
                        {
                            "positionId": "99999",
                            "positionName": "海外新加坡推理研发工程师",
                            "workplace": "新加坡",
                            "publishTime": "2026-12-25",
                            "duty": "CUDA inference optimization in Singapore.",
                        },
                    ]
                }
            },
            ensure_ascii=False,
        )
        ks_jobs_json = json.dumps(
            {
                "code": 0,
                "result": {
                    "list": [
                        {
                            "id": "12142",
                            "name": "【留用实习】AIGC推理系统开发工程师",
                            "positionNatureCode": "intern",
                            "workLocationName": "北京",
                            "description": "CUDA 编程、算子优化与内存管理。",
                            "updateTime": (now_ts - 86400 * 5) * 1000,
                        }
                    ]
                },
            },
            ensure_ascii=False,
        )
        mt_jobs_json = json.dumps(
            {
                "data": {
                    "list": [
                        {
                            "jobUnionId": "4348833221",
                            "name": "【基座大模型北斗实习】大模型训练研究",
                            "cityList": [{"name": "北京市"}],
                            "jobDuty": "写过 CUDA kernel，熟悉 Megatron/DeepSpeed。",
                            "refreshTime": (now_ts - 86400 * 10) * 1000,
                        },
                        {
                            "jobUnionId": "4674803176",
                            "name": "训练系统专家",
                            "cityList": [{"name": "北京市"}],
                            "jobDuty": "需要 5 年以上团队管理与大规模分布式训练系统经验。",
                            "refreshTime": (now_ts - 86400 * 10) * 1000,
                        },
                    ]
                }
            },
            ensure_ascii=False,
        )
        tc_campus_json = json.dumps(
            {
                "status": 0,
                "data": {
                    "positionList": [
                        {
                            "postId": "1274481034578500660",
                            "positionTitle": "混元-新一代大模型分布式训练基础框架研究",
                            "bgs": "TEG",
                            "workCities": "北京",
                            "projectName": "青云计划-应届生",
                        }
                    ]
                },
            },
            ensure_ascii=False,
        )

        def _jobs_fetcher(url: str, _method: str, _body: Any, _hdr: Any, _timeout: int) -> str:
            if "xiaohongshu.com" in url:
                return xhs_jobs_json
            if "kuaishou.cn" in url:
                return ks_jobs_json
            if "meituan.com" in url:
                return mt_jobs_json
            if "join.qq.com" in url:
                return tc_campus_json
            return "{}"

        jobs_adapter = CnOfficialJobsAdapter(
            portals=["xiaohongshu_campus", "kuaishou_campus", "tencent_campus", "meituan_campus"],
            keywords=["推理"],
            fetcher=_jobs_fetcher,
            intern_campus_only=True,
        )

        juejin_json = json.dumps(
            {
                "err_no": 0,
                "err_msg": "success",
                "data": [
                    {
                        "result_model": {
                            "article_info": {
                                "article_id": "7682634449857544219",
                                "title": "字节 AI Infra 推理实习一面面经（CUDA + vLLM）",
                                "brief_content": "考察 warp divergence、PagedAttention 与 KV cache 显存估算。",
                                "ctime": str(now_ts - 3600),
                                "digg_count": 32,
                                "comment_count": 8,
                                "view_count": 900,
                            },
                            "author_user_info": {"user_id": "u_jj_01", "user_name": "推理求职同学"},
                        }
                    },
                    {
                        "result_model": {
                            "article_info": {
                                "article_id": "6850418120595603463",
                                "title": "2021秋招陈年面经合集",
                                "brief_content": "CUDA 面试题整理。",
                                "ctime": "1594916895",
                                "digg_count": 100,
                                "comment_count": 20,
                                "view_count": 5000,
                            },
                            "author_user_info": {"user_id": "u_jj_old", "user_name": "老文章作者"},
                        }
                    },
                    {
                        "result_model": {
                            "article_info": {
                                "article_id": "7682634449857544999",
                                "title": "北美硅谷 CUDA Intern 面经与 H1B 抽签",
                                "brief_content": "Bay Area USA GPU internship interview.",
                                "ctime": str(now_ts - 3600),
                                "digg_count": 50,
                                "comment_count": 5,
                                "view_count": 1200,
                            },
                            "author_user_info": {"user_id": "u_jj_us", "user_name": "海外同学"},
                        }
                    },
                ],
            },
            ensure_ascii=False,
        )
        juejin_adapter = JuejinPublicAdapter(
            queries=["AI Infra 实习"],
            fetcher=lambda _u, _b, _t: juejin_json,
        )

        normal_mem = MemoryStatus(memory_load_pct=65.0, total_phys_mb=16384.0, avail_phys_mb=5000.0)
        res = run_collection(
            settings=self.settings,
            adapters=[jobs_adapter, juejin_adapter],
            run_date="2026-12-25",
            profile_file=EXAMPLE_PROFILE,
            memory_status=normal_mem,
            captured_at="2026-12-25T18:30:00+08:00",
        )
        self.assertEqual(res["overall_status"], "ok")
        # 保留：小红书2个国内校招实习 + 快手1个 + 腾讯校招1个 + 美团北斗实习1个 + 掘金1篇最新国内面经 = 6条
        # 排除：小红书新加坡海外岗、美团社招专家岗、掘金2021旧文、掘金北美硅谷海外面经
        self.assertEqual(res["total_items_in_day"], 6)
        with IntelStore(self.db_path) as store:
            p_xhs1 = store.get_post("xiaohongshu_campus:20173")
            p_xhs2 = store.get_post("xiaohongshu_campus:22056")
            self.assertIsNotNone(p_xhs1)
            self.assertIsNotNone(p_xhs2)
            assert p_xhs1 is not None and p_xhs2 is not None
            # 同公司两个不同官方岗位绝不聚簇误合并
            self.assertNotEqual(p_xhs1.cluster_id, p_xhs2.cluster_id)
            self.assertEqual(p_xhs1.cluster_role, "primary")
            self.assertEqual(p_xhs2.cluster_role, "primary")
            self.assertIsNone(store.get_post("xiaohongshu_campus:99999"))
            self.assertIsNone(store.get_post("meituan_campus:4674803176"))
            self.assertIsNotNone(store.get_post("kuaishou_campus:12142"))
            self.assertIsNotNone(store.get_post("tencent_campus:1274481034578500660"))
            self.assertIsNotNone(store.get_post("juejin:7682634449857544219"))
            self.assertIsNone(store.get_post("juejin:6850418120595603463"))
            self.assertIsNone(store.get_post("juejin:7682634449857544999"))

    # 验收 19：17:00 真实浏览器全流程实测查出的 9 项 Bug 回归锁死
    def test_19_real_browser_audit_fixes(self) -> None:
        import datetime as dt
        import urllib.error
        from personal_intel.adapters.base import RunContext
        from personal_intel.adapters.bilibili_adapter import parse_bilibili_public_json
        from personal_intel.adapters.google_news_adapter import GoogleNewsRssAdapter
        from personal_intel.adapters.social_mcp_adapter import SocialMcpAdapter, parse_cn_published_at
        from personal_intel.adapters.v2ex_adapter import parse_v2ex_topics
        from personal_intel.rules import normalize_url, screen_item

        # 1. SPA Hash 路由保留（快手校招 #/campus/job-info/...），普通锚点仍移除
        ks_url = normalize_url("https://campus.kuaishou.cn/recruit/campus/e/#/campus/job-info/14004")
        self.assertEqual(ks_url, "https://campus.kuaishou.cn/recruit/campus/e/#/campus/job-info/14004")
        self.assertEqual(normalize_url("https://example.com/doc#section-2"), "https://example.com/doc")

        # 2. 中文时间解析（含跨年与编辑于前缀）
        ref = dt.datetime(2026, 12, 26, 17, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
        self.assertEqual(parse_cn_published_at("编辑于 2025-05-19 02:10・北京", ref), "2025-05-19T02:10:00+08:00")
        self.assertEqual(parse_cn_published_at("6小时前 山东", ref), "2026-12-26T11:00:00+08:00")
        self.assertEqual(parse_cn_published_at("昨天 22:45", ref), "2026-12-25T22:45:00+08:00")
        self.assertEqual(parse_cn_published_at("12-14 北京", ref), "2026-12-14T12:00:00+08:00")
        jan_ref = dt.datetime(2027, 1, 2, 10, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
        self.assertEqual(parse_cn_published_at("12-28", jan_ref), "2026-12-28T12:00:00+08:00")

        # 3. career 线无作者名的不同公司面经绝不误合并 + 强广告/评论带货拦截 + Nightly 降权
        prof = json.loads(EXAMPLE_PROFILE.read_text(encoding="utf-8"))
        m1 = screen_item(
            CollectedItem(
                source_key="zhihu:2115595221555855658",
                platform="zhihu",
                post_id="2115595221555855658",
                lane="career",
                region="cn_mainland",
                title="小马智行 AI INFRA 二面复盘",
                canonical_url="https://zhuanlan.zhihu.com/p/2115595221555855658",
                published_at="2026-12-26T10:00:00+08:00",
                captured_at="2026-12-26T17:00:00+08:00",
            ),
            prof,
        )
        m2 = screen_item(
            CollectedItem(
                source_key="zhihu:2115594333344752717",
                platform="zhihu",
                post_id="2115594333344752717",
                lane="career",
                region="cn_mainland",
                title="商汤 AI INFRA 一面复盘",
                canonical_url="https://zhuanlan.zhihu.com/p/2115594333344752717",
                published_at="2026-12-26T10:00:00+08:00",
                captured_at="2026-12-26T17:00:00+08:00",
            ),
            prof,
        )
        ad_coach = screen_item(
            CollectedItem(
                source_key="xiaohongshu:ad_coach",
                platform="xiaohongshu",
                post_id="ad_coach",
                lane="career",
                region="cn_mainland",
                title="字节跳动 AI Infra 一面",
                author="程序员峰哥（代理面试，面试辅导）",
                canonical_url="https://www.xiaohongshu.com/explore/ad_coach",
                captured_at="2026-12-26T17:00:00+08:00",
            ),
            prof,
        )
        ad_book = screen_item(
            CollectedItem(
                source_key="xiaohongshu:ad_book",
                platform="xiaohongshu",
                post_id="ad_book",
                lane="career",
                region="cn_mainland",
                title="临面 AI Infra 题库",
                author="六菁菁学习",
                canonical_url="https://www.xiaohongshu.com/explore/ad_book",
                captured_at="2026-12-26T17:00:00+08:00",
                comments_preview=[{"author": "六菁菁学习", "text": "笔记同款商品购买AI Infra工程师面试题集"}],
            ),
            prof,
        )
        nightly = CollectedItem(
            source_key="github:lmcache_nightly",
            platform="github",
            post_id="lmcache_nightly",
            lane="frontier",
            region="global",
            title="[LMCache] Nightly 2026-12-26 · Intel XPU",
            canonical_url="https://github.com/LMCache/LMCache/releases/tag/nightly-xpu",
            published_at="2026-12-26T16:00:00+08:00",
            captured_at="2026-12-26T17:00:00+08:00",
            review_status="clear_pass",
            evidence_type="official",
            novelty_status="NEW",
            topic_tags=["Inference Runtime 与 KV 调度"],
        )
        stable_rel = CollectedItem(
            source_key="github:openai_agents_030",
            platform="github",
            post_id="openai_agents_030",
            lane="frontier",
            region="global",
            title="[OpenAI Agents SDK] v0.30.0",
            canonical_url="https://github.com/openai/openai-agents-python/releases/tag/v0.30.0",
            published_at="2026-12-26T16:00:00+08:00",
            captured_at="2026-12-26T17:00:00+08:00",
            review_status="clear_pass",
            evidence_type="official",
            novelty_status="NEW",
            topic_tags=["Agent Runtime 与执行沙箱"],
        )
        self.assertEqual(ad_coach.review_status, "ad_flagged")
        self.assertEqual(ad_book.review_status, "ad_flagged")
        ranked = cluster_and_rank_items(
            [m1, m2, nightly, stable_rel],
            run_date="2026-12-26",
            reference_time="2026-12-26T17:00:00+08:00",
        )
        by_key = {it.source_key: it for it in ranked}
        self.assertNotEqual(by_key[m1.source_key].cluster_id, by_key[m2.source_key].cluster_id)
        self.assertEqual(by_key[m1.source_key].cluster_role, "primary")
        self.assertEqual(by_key[m2.source_key].cluster_role, "primary")
        self.assertGreater(by_key[stable_rel.source_key].rank_score, by_key[nightly.source_key].rank_score + 1.5)

        # 4. SocialMcpAdapter: feed 失败降级不吞错 + 优先读高 ID 新文章 + 清洗多行假标题
        class _FakeClient:
            def __init__(self) -> None:
                self.read_urls: list[str] = []

            def social_status(self) -> dict[str, Any]:
                return {
                    "connected": True,
                    "version": "1.7.3",
                    "window_mode": "dedicated_window",
                    "minimize_required": True,
                    "busy": False,
                    "managed_windows": 0,
                }

            def social_feed(self, *, site: str, limit: int = 30, scrolls: int = 3) -> dict[str, Any]:
                return {"error": "No visible content in time"}

            def social_search(self, *, site: str, keyword: str, limit: int = 10, scrolls: int = 0) -> dict[str, Any]:
                return {
                    "items": [
                        {
                            "title": "旧面经",
                            "url": "https://zhuanlan.zhihu.com/p/1900000001",
                            "date": "2025-05-19",
                        },
                        {
                            "title": "寒拾\n5天前\n83",
                            "author": "寒拾",
                            "url": "https://zhuanlan.zhihu.com/p/2100000001",
                        },
                        {
                            "title": "最新商汤 AI Infra 面经",
                            "url": "https://zhuanlan.zhihu.com/p/2115594333344752717",
                        },
                    ]
                }

            def social_read(self, *, url: str) -> dict[str, Any]:
                self.read_urls.append(url)
                return {
                    "title": "最新商汤 AI Infra 面经",
                    "text": "B300 部署 MoE 与 PD 分离",
                    "date": "编辑于 2026-12-26 11:00・北京",
                    "comments": [],
                }

        fake_cli = _FakeClient()
        s_adapter = SocialMcpAdapter(
            fake_cli,
            sites=["zhihu"],
            expected_version="1.7.3",
            read_top_n=1,
            queries_by_site={"zhihu": ["AI Infra 面经"]},
        )
        ctx = RunContext(
            run_id="r19",
            run_date="2026-12-26",
            timezone="Asia/Shanghai",
            window_start="2026-12-25T17:00:00+08:00",
            window_end="2026-12-26T17:00:00+08:00",
            captured_at="2026-12-26T17:00:00+08:00",
            effective_profile=prof,
            settings=self.settings,
        )
        sres = s_adapter.fetch(ctx)[0]
        self.assertEqual(sres.status, "partial")
        self.assertEqual(sres.error_code, "feed_fallback_search")
        self.assertEqual(fake_cli.read_urls, ["https://zhuanlan.zhihu.com/p/2115594333344752717"])
        self.assertEqual(len(sres.items), 2)  # 假标题 "寒拾\n5天前\n83" 已被滤除
        self.assertEqual(sres.items[0].published_at, "2026-12-26T11:00:00+08:00")

        # 5. Google News HTTP 429 标为 blocked 而非 error
        def _raise_429(url: str, _timeout: int) -> str:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)

        g_adapter = GoogleNewsRssAdapter(
            queries=[{"name": "en_test", "query": "CUDA", "hl": "en-US", "gl": "US", "ceid": "US:en"}],
            fetcher=_raise_429,
        )
        gres = g_adapter.fetch(ctx)[0]
        self.assertEqual(gres.status, "blocked")
        self.assertEqual(gres.error_code, "rate_limited_429")

        # 6. B站过滤物理科普“算子”误命中 & V2EX 过滤资深运维/高级前端社招
        bili_payload = json.dumps(
            {
                "code": 0,
                "data": {
                    "list": [
                        {
                            "bvid": "BV1phys001",
                            "title": "规范对称性与标准模型：场算子科普",
                            "desc": "量子力学算子与希格斯机制",
                            "tname": "科学科普",
                            "pubdate": int(ref.timestamp()) - 3600,
                            "owner": {"name": "物理UP", "mid": 1},
                            "stat": {"view": 100, "like": 10, "reply": 1},
                        }
                    ]
                },
            },
            ensure_ascii=False,
        )
        b_items, _, _ = parse_bilibili_public_json(
            bili_payload,
            endpoint_name="knowledge_newlist",
            captured_at=ctx.captured_at,
            win_start=ref - dt.timedelta(hours=72),
            effective_profile=prof,
        )
        self.assertEqual(b_items, [])

        v2ex_payload = json.dumps(
            [
                {
                    "id": 1267467,
                    "title": "诚聘资深运维 | 5 年 + 经验 | K8s",
                    "content": "需要 5 年以上 K8s 运维经验",
                    "created": int(ref.timestamp()) - 3600,
                    "member": {"username": "hr"},
                    "replies": 2,
                }
            ],
            ensure_ascii=False,
        )
        v_items = parse_v2ex_topics(
            v2ex_payload,
            node="jobs",
            captured_at=ctx.captured_at,
            win_start=ref - dt.timedelta(hours=72),
            effective_profile=prof,
        )
        self.assertEqual(v_items, [])

    # 验收 20：1.7.4 严格单窗口版本拦截 + 跨站点窗口硬错误全局熔断（区分单站登录墙与全局窗口失效）
    def test_20_single_window_guard_and_cross_site_circuit_breaker(self) -> None:
        from personal_intel.adapters.base import RunContext
        from personal_intel.adapters.social_mcp_adapter import SocialMcpAdapter, validate_social_status

        prof = json.loads(EXAMPLE_PROFILE.read_text(encoding="utf-8"))
        ctx = RunContext(
            run_id="r20",
            run_date="2026-12-26",
            timezone="Asia/Shanghai",
            window_start="2026-12-25T22:00:00+08:00",
            window_end="2026-12-26T22:00:00+08:00",
            captured_at="2026-12-26T22:00:00+08:00",
            effective_profile=prof,
            settings=self.settings,
        )

        # 1. 版本号门禁：要求 1.7.4 时必须拦截旧版 1.7.3（无论是否启用 feed），放行 1.7.4 / 1.7.5
        base_status = {
            "connected": True,
            "window_mode": "dedicated_window",
            "minimize_required": True,
            "busy": False,
            "managed_windows": 0,
        }
        for req_feed in (False, True):
            ok_old, code_old, _ = validate_social_status(
                {**base_status, "version": "1.7.3"},
                expected_version="1.7.4",
                require_feed=req_feed,
            )
            self.assertFalse(ok_old)
            self.assertEqual(code_old, "version_mismatch")
        for ver_ok in ("1.7.4", "1.7.5"):
            ok_new, code_new, _ = validate_social_status(
                {**base_status, "version": ver_ok},
                expected_version="1.7.4",
                require_feed=True,
            )
            self.assertTrue(ok_new)
            self.assertIsNone(code_new)

        # 2. 全局窗口熔断：小红书 feed 遇窗口不可用 -> 立即中止小红书且知乎 0 次调用
        cli_win_fail = _MockSocialClient(
            status_payload={**base_status, "version": "1.7.4"},
            feed_by_site={
                "xiaohongshu": {"error": "Minimized window unavailable or taken over. Read stopped."},
                "zhihu": {"items": [{"title": "不应被访问", "url": "https://zhuanlan.zhihu.com/p/12345"}]},
            },
            search_by_site={"xiaohongshu": {"items": []}, "zhihu": {"items": []}},
        )
        res_win = SocialMcpAdapter(
            cli_win_fail,
            sites=["xiaohongshu", "zhihu"],
            expected_version="1.7.4",
            queries_by_site={"xiaohongshu": ["CUDA 实习"], "zhihu": ["AI Infra 面经"]},
        ).fetch(ctx)
        self.assertEqual([r.status for r in res_win], ["blocked", "blocked"])
        self.assertEqual(cli_win_fail.feed_calls, ["xiaohongshu"])
        self.assertEqual(cli_win_fail.search_calls, [])
        self.assertEqual(cli_win_fail.read_calls, [])

        # 3. 详情页读取中途触发窗口接管 -> 停止本站点剩余 read，且后续知乎 0 次调用
        cli_mid_takeover = _MockSocialClient(
            status_payload={**base_status, "version": "1.7.4"},
            feed_by_site={
                "xiaohongshu": {
                    "items": [
                        {
                            "post_id": "aaaa00000000000000000011",
                            "title": "字节 CUDA 推理实习一面面经",
                            "url": "https://www.xiaohongshu.com/explore/aaaa00000000000000000011",
                            "date": "1小时前",
                        },
                        {
                            "post_id": "aaaa00000000000000000012",
                            "title": "腾讯 Triton 算子优化面经",
                            "url": "https://www.xiaohongshu.com/explore/aaaa00000000000000000012",
                            "date": "2小时前",
                        },
                    ]
                },
                "zhihu": {"items": [{"title": "不应触发的知乎首页", "url": "https://zhuanlan.zhihu.com/p/99999"}]},
            },
            read_by_url={
                "https://www.xiaohongshu.com/explore/aaaa00000000000000000011": {
                    "error": "Minimized window unavailable or taken over. Read stopped."
                },
                "https://www.xiaohongshu.com/explore/aaaa00000000000000000012": {
                    "title": "不应被读到",
                    "text": "不应触发第二次 read",
                },
            },
        )
        res_mid = SocialMcpAdapter(
            cli_mid_takeover,
            sites=["xiaohongshu", "zhihu"],
            search_enabled=False,
            expected_version="1.7.4",
            read_top_n=2,
        ).fetch(ctx)
        self.assertEqual(res_mid[0].status, "partial")
        self.assertEqual(res_mid[1].status, "blocked")
        self.assertEqual(cli_mid_takeover.feed_calls, ["xiaohongshu"])
        self.assertEqual(len(cli_mid_takeover.read_calls), 1)

        # 4. 单站登录墙仅停当前站，知乎仍可在同一会话继续正常采集
        cli_site_only = _MockSocialClient(
            status_payload={**base_status, "version": "1.7.4"},
            feed_by_site={
                "xiaohongshu": {"error": "login_required"},
                "zhihu": {
                    "items": [
                        {
                            "post_id": "880099",
                            "title": "vLLM PagedAttention 与 CUDA Graph 推理优化复盘",
                            "url": "https://zhuanlan.zhihu.com/p/880099",
                        }
                    ]
                },
            },
            read_by_url={
                "https://zhuanlan.zhihu.com/p/880099": {
                    "title": "vLLM PagedAttention 与 CUDA Graph 推理优化复盘",
                    "text": "实测 KV cache 分页调度与 CUDA Graph 延迟对比。",
                    "date": "编辑于 2026-12-26 20:00・北京",
                    "comments": [],
                }
            },
        )
        res_site = SocialMcpAdapter(
            cli_site_only,
            sites=["xiaohongshu", "zhihu"],
            search_enabled=False,
            expected_version="1.7.4",
            read_top_n=2,
        ).fetch(ctx)
        self.assertEqual(res_site[0].status, "blocked")
        self.assertEqual(res_site[1].status, "ok")
        self.assertEqual(cli_site_only.feed_calls, ["xiaohongshu", "zhihu"])
        self.assertEqual(cli_site_only.read_calls, ["https://zhuanlan.zhihu.com/p/880099"])


if __name__ == "__main__":
    unittest.main()
