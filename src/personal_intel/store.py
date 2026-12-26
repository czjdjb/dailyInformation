"""单文件 SQLite 状态库：批次、来源健康、幂等帖子证据、话题记忆库、作者 90 天池与报告映射。"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any

from .models import CollectedItem, SourceRunResult, WatchRecord
from .safety import assert_safe_write_path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS batches (
    run_id TEXT PRIMARY KEY,
    run_date TEXT NOT NULL,
    timezone TEXT NOT NULL,
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    profile_revision INTEGER NOT NULL,
    overall_status TEXT NOT NULL,
    memory_level TEXT NOT NULL,
    created_at TEXT NOT NULL,
    notes TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS source_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    status TEXT NOT NULL,
    fetched_count INTEGER NOT NULL DEFAULT 0,
    new_count INTEGER NOT NULL DEFAULT 0,
    deduped_count INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    error_detail TEXT,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(run_id) REFERENCES batches(run_id)
);

CREATE TABLE IF NOT EXISTS posts (
    source_key TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    post_id TEXT NOT NULL,
    lane TEXT NOT NULL,
    region TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    author_id TEXT NOT NULL,
    author_url TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    direct_status TEXT NOT NULL,
    search_url TEXT NOT NULL,
    verified_paths_json TEXT NOT NULL,
    published_display TEXT,
    published_at TEXT,
    captured_at TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    text TEXT NOT NULL,
    summary TEXT NOT NULL,
    truncated INTEGER NOT NULL DEFAULT 0,
    comment_status_json TEXT NOT NULL,
    comments_preview_json TEXT NOT NULL DEFAULT '[]',
    ad_signals_json TEXT NOT NULL,
    review_status TEXT NOT NULL,
    evidence_type TEXT NOT NULL,
    discovery_mode TEXT NOT NULL DEFAULT 'search',
    topic_tags_json TEXT NOT NULL DEFAULT '[]',
    novelty_status TEXT NOT NULL DEFAULT 'unknown',
    novelty_detail TEXT NOT NULL DEFAULT '',
    rank_score REAL NOT NULL DEFAULT 0.0,
    cluster_id TEXT NOT NULL DEFAULT '',
    corroboration_count INTEGER NOT NULL DEFAULT 1,
    cluster_role TEXT NOT NULL DEFAULT 'primary',
    score_reasons_json TEXT NOT NULL DEFAULT '[]',
    is_original INTEGER NOT NULL DEFAULT 1,
    is_relevant INTEGER NOT NULL DEFAULT 1,
    is_repost INTEGER NOT NULL DEFAULT 0,
    is_lifestyle INTEGER NOT NULL DEFAULT 0,
    source_id TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS batch_items (
    run_id TEXT NOT NULL,
    run_date TEXT NOT NULL,
    source_key TEXT NOT NULL,
    is_new INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(run_id, source_key),
    FOREIGN KEY(run_id) REFERENCES batches(run_id),
    FOREIGN KEY(source_key) REFERENCES posts(source_key)
);

CREATE TABLE IF NOT EXISTS authors (
    author_key TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    author_id TEXT NOT NULL,
    latest_name TEXT NOT NULL,
    author_url TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS author_topic_watch (
    author_key TEXT NOT NULL,
    platform TEXT NOT NULL,
    author_id TEXT NOT NULL,
    author_name TEXT NOT NULL,
    author_url TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    tier TEXT NOT NULL,
    status TEXT NOT NULL,
    enrolled_date TEXT NOT NULL,
    last_valid_original_date TEXT,
    last_checked_date TEXT,
    expired_at TEXT,
    coverage_gap_reason TEXT,
    notes TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(author_key, topic_id)
);

CREATE TABLE IF NOT EXISTS topic_memory (
    topic_tag TEXT PRIMARY KEY,
    first_seen_date TEXT NOT NULL,
    last_seen_date TEXT NOT NULL,
    mention_count INTEGER NOT NULL DEFAULT 1,
    last_source_key TEXT NOT NULL DEFAULT '',
    sample_title TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS report_index (
    report_id TEXT NOT NULL,
    report_date TEXT NOT NULL,
    item_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    run_id TEXT,
    source_keys_json TEXT NOT NULL,
    synced_at TEXT NOT NULL,
    PRIMARY KEY(report_id, item_id)
);

CREATE TABLE IF NOT EXISTS feedback_weights (
    target_type TEXT NOT NULL,
    target_value TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 0.0,
    positive_count INTEGER NOT NULL DEFAULT 0,
    negative_count INTEGER NOT NULL DEFAULT 0,
    last_reason TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY(target_type, target_value)
);

CREATE TABLE IF NOT EXISTS feedback_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id TEXT NOT NULL DEFAULT '',
    report_date TEXT NOT NULL DEFAULT '',
    item_id TEXT NOT NULL DEFAULT '',
    source_key TEXT NOT NULL DEFAULT '',
    sentiment TEXT NOT NULL,
    delta REAL NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_batch_items_date ON batch_items(run_date);
CREATE INDEX IF NOT EXISTS idx_source_runs_source ON source_runs(source_id, created_at);
CREATE INDEX IF NOT EXISTS idx_report_index_date ON report_index(report_date, item_id);
"""

_POST_MIGRATION_COLUMNS: list[tuple[str, str]] = [
    ("comments_preview_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("discovery_mode", "TEXT NOT NULL DEFAULT 'search'"),
    ("topic_tags_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("novelty_status", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("novelty_detail", "TEXT NOT NULL DEFAULT ''"),
    ("rank_score", "REAL NOT NULL DEFAULT 0.0"),
    ("cluster_id", "TEXT NOT NULL DEFAULT ''"),
    ("corroboration_count", "INTEGER NOT NULL DEFAULT 1"),
    ("cluster_role", "TEXT NOT NULL DEFAULT 'primary'"),
    ("score_reasons_json", "TEXT NOT NULL DEFAULT '[]'"),
]


class IntelStore:
    """封装本地 SQLite 读写，强制非 C 盘路径、WAL 模式、自动平滑迁移与幂等入库。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = assert_safe_write_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.execute("PRAGMA temp_store=MEMORY;")
        self._conn.executescript(SCHEMA_SQL)
        self._migrate_posts_columns()
        self._conn.commit()

    def _migrate_posts_columns(self) -> None:
        existing = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(posts)").fetchall()
        }
        for col, ddl in _POST_MIGRATION_COLUMNS:
            if col not in existing:
                self._conn.execute(f"ALTER TABLE posts ADD COLUMN {col} {ddl}")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "IntelStore":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def record_batch(
        self,
        *,
        run_id: str,
        run_date: str,
        timezone: str,
        window_start: str,
        window_end: str,
        profile_revision: int,
        overall_status: str,
        memory_level: str,
        created_at: str,
        notes: str = "",
    ) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO batches (
                run_id, run_date, timezone, window_start, window_end,
                profile_revision, overall_status, memory_level, created_at, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                run_date,
                timezone,
                window_start,
                window_end,
                profile_revision,
                overall_status,
                memory_level,
                created_at,
                notes,
            ),
        )
        self._conn.commit()

    def record_source_run(self, run_id: str, result: SourceRunResult, created_at: str) -> None:
        self._conn.execute(
            """
            INSERT INTO source_runs (
                run_id, source_id, platform, status, fetched_count, new_count,
                deduped_count, error_code, error_detail, duration_ms, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                result.source_id,
                result.platform,
                result.status,
                result.fetched_count,
                result.new_count,
                result.deduped_count,
                result.error_code,
                result.error_detail,
                result.duration_ms,
                created_at,
            ),
        )
        self._conn.commit()

    def seed_topic_memory(
        self,
        *,
        topic_tag: str,
        first_seen_date: str,
        last_seen_date: str,
        mention_count: int = 1,
        last_source_key: str = "",
        sample_title: str = "",
    ) -> None:
        """写入或初始化话题历史记录（用于历史迁移或离线边界测试）。"""
        self._conn.execute(
            """
            INSERT OR REPLACE INTO topic_memory (
                topic_tag, first_seen_date, last_seen_date, mention_count, last_source_key, sample_title
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (topic_tag, first_seen_date, last_seen_date, mention_count, last_source_key, sample_title),
        )
        self._conn.commit()

    def evaluate_and_update_novelty(
        self,
        item: CollectedItem,
        *,
        run_date: str,
        resurface_gap_days: int = 30,
    ) -> tuple[str, str]:
        """对照历史 topic_memory 判定首次发现（NEW）/ 久违重提（RESURFACED）/ 近期常规（ONGOING）。"""
        if not item.is_relevant or item.review_status == "ad_flagged":
            return item.novelty_status, item.novelty_detail

        # 若该帖已在库中且之前已评定过，同日重跑保持原判（幂等）
        existing_post = self.get_post(item.source_key)
        if existing_post is not None and existing_post.novelty_status in ("NEW", "RESURFACED", "ONGOING"):
            item.novelty_status = existing_post.novelty_status
            item.novelty_detail = existing_post.novelty_detail
            return item.novelty_status, item.novelty_detail

        tags = item.topic_tags
        if not tags:
            item.novelty_status = "NEW"
            item.novelty_detail = "新出现条目（未归入既有高频标签）"
            return item.novelty_status, item.novelty_detail

        today_d = dt.date.fromisoformat(run_date[:10])
        new_tags: list[str] = []
        resurfaced_hits: list[tuple[str, int, str]] = []
        ongoing_tags: list[str] = []

        for tag in tags:
            row = self._conn.execute(
                "SELECT * FROM topic_memory WHERE topic_tag = ?",
                (tag,),
            ).fetchone()
            if row is None:
                new_tags.append(tag)
                self._conn.execute(
                    """
                    INSERT INTO topic_memory (
                        topic_tag, first_seen_date, last_seen_date, mention_count, last_source_key, sample_title
                    ) VALUES (?, ?, ?, 1, ?, ?)
                    """,
                    (tag, today_d.isoformat(), today_d.isoformat(), item.source_key, item.title[:160]),
                )
            else:
                prev_last = dt.date.fromisoformat(row["last_seen_date"][:10])
                gap = (today_d - prev_last).days
                if gap >= resurface_gap_days:
                    resurfaced_hits.append((tag, gap, prev_last.isoformat()))
                else:
                    ongoing_tags.append(tag)
                # 若同一来源重复触达不重复计数；仅新来源或新日期递增
                if row["last_source_key"] != item.source_key:
                    new_last = max(prev_last, today_d).isoformat()
                    self._conn.execute(
                        """
                        UPDATE topic_memory
                        SET last_seen_date = ?, mention_count = mention_count + 1,
                            last_source_key = ?, sample_title = ?
                        WHERE topic_tag = ?
                        """,
                        (new_last, item.source_key, item.title[:160], tag),
                    )
        self._conn.commit()

        if new_tags:
            item.novelty_status = "NEW"
            item.novelty_detail = f"首次发现以前未记录的新关注点：{'、'.join(new_tags[:3])}"
        elif resurfaced_hits:
            resurfaced_hits.sort(key=lambda x: x[1], reverse=True)
            top_tag, top_gap, top_prev = resurfaced_hits[0]
            item.novelty_status = "RESURFACED"
            item.novelty_detail = f"久违重提：「{top_tag}」距上次出现（{top_prev}）已间隔 {top_gap} 天"
        else:
            item.novelty_status = "ONGOING"
            item.novelty_detail = f"近期持续出现的话题：{'、'.join(ongoing_tags[:3])}"

        return item.novelty_status, item.novelty_detail

    def upsert_post(self, item: CollectedItem, *, run_id: str, run_date: str) -> tuple[bool, CollectedItem]:
        """幂等入库：重复运行绝不新增重复行，且不覆盖已有首次时间和完整证据。"""
        row = self._conn.execute(
            "SELECT * FROM posts WHERE source_key = ?",
            (item.source_key,),
        ).fetchone()

        if row is None:
            first_seen = item.first_seen_at or item.captured_at
            last_seen = item.captured_at
            item.first_seen_at = first_seen
            item.last_seen_at = last_seen
            self._conn.execute(
                """
                INSERT INTO posts (
                    source_key, platform, post_id, lane, region, title,
                    author, author_id, author_url, canonical_url, direct_status,
                    search_url, verified_paths_json, published_display, published_at,
                    captured_at, first_seen_at, last_seen_at, text, summary, truncated,
                    comment_status_json, comments_preview_json, ad_signals_json, review_status,
                    evidence_type, discovery_mode, topic_tags_json, novelty_status, novelty_detail,
                    rank_score, cluster_id, corroboration_count, cluster_role, score_reasons_json,
                    is_original, is_relevant, is_repost, is_lifestyle, source_id, notes
                ) VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    item.source_key,
                    item.platform,
                    item.post_id,
                    item.lane,
                    item.region,
                    item.title,
                    item.author,
                    item.author_id,
                    item.author_url,
                    item.canonical_url,
                    item.direct_status,
                    item.search_url,
                    json.dumps(item.verified_paths, ensure_ascii=False),
                    item.published_display,
                    item.published_at,
                    item.captured_at,
                    first_seen,
                    last_seen,
                    item.text,
                    item.summary,
                    int(item.truncated),
                    json.dumps(item.comment_status, ensure_ascii=False),
                    json.dumps(item.comments_preview, ensure_ascii=False),
                    json.dumps(item.ad_signals, ensure_ascii=False),
                    item.review_status,
                    item.evidence_type,
                    item.discovery_mode,
                    json.dumps(item.topic_tags, ensure_ascii=False),
                    item.novelty_status,
                    item.novelty_detail,
                    float(item.rank_score),
                    item.cluster_id,
                    int(item.corroboration_count),
                    item.cluster_role,
                    json.dumps(item.score_reasons, ensure_ascii=False),
                    int(item.is_original),
                    int(item.is_relevant),
                    int(item.is_repost),
                    int(item.is_lifestyle),
                    item.source_id,
                    item.notes,
                ),
            )
            is_new = True
        else:
            existing = self._row_to_item(row)
            merged_verified = list(dict.fromkeys(existing.verified_paths + item.verified_paths))
            merged_ads = list(dict.fromkeys(existing.ad_signals + item.ad_signals))
            merged_tags = list(dict.fromkeys(existing.topic_tags + item.topic_tags))
            merged_text = existing.text if len(existing.text) >= len(item.text) else item.text
            merged_summary = existing.summary if len(existing.summary) >= len(item.summary) else item.summary
            merged_direct = existing.direct_status if existing.direct_status != "unchecked" else item.direct_status
            merged_comment = existing.comment_status or item.comment_status
            merged_comments_preview = (
                existing.comments_preview
                if len(existing.comments_preview) >= len(item.comments_preview)
                else item.comments_preview
            )
            merged_review = (
                "ad_flagged"
                if "ad_flagged" in (existing.review_status, item.review_status)
                else existing.review_status
            )
            merged_novelty_status = (
                existing.novelty_status
                if existing.novelty_status != "unknown"
                else item.novelty_status
            )
            merged_novelty_detail = existing.novelty_detail or item.novelty_detail
            merged_url = existing.canonical_url
            if (
                item.canonical_url
                and "#/" in item.canonical_url
                and "#/" not in existing.canonical_url
                and item.canonical_url.startswith(existing.canonical_url.rstrip("/"))
            ):
                merged_url = item.canonical_url

            self._conn.execute(
                """
                UPDATE posts SET
                    canonical_url = ?,
                    author = COALESCE(NULLIF(author, ''), ?),
                    author_id = COALESCE(NULLIF(author_id, ''), ?),
                    author_url = COALESCE(NULLIF(author_url, ''), ?),
                    search_url = COALESCE(NULLIF(search_url, ''), ?),
                    direct_status = ?,
                    verified_paths_json = ?,
                    published_display = COALESCE(published_display, ?),
                    published_at = COALESCE(published_at, ?),
                    last_seen_at = ?,
                    text = ?,
                    summary = ?,
                    comment_status_json = ?,
                    comments_preview_json = ?,
                    ad_signals_json = ?,
                    review_status = ?,
                    topic_tags_json = ?,
                    novelty_status = ?,
                    novelty_detail = ?
                WHERE source_key = ?
                """,
                (
                    merged_url,
                    item.author,
                    item.author_id,
                    item.author_url,
                    item.search_url,
                    merged_direct,
                    json.dumps(merged_verified, ensure_ascii=False),
                    item.published_display,
                    item.published_at,
                    item.captured_at,
                    merged_text,
                    merged_summary,
                    json.dumps(merged_comment, ensure_ascii=False),
                    json.dumps(merged_comments_preview, ensure_ascii=False),
                    json.dumps(merged_ads, ensure_ascii=False),
                    merged_review,
                    json.dumps(merged_tags, ensure_ascii=False),
                    merged_novelty_status,
                    merged_novelty_detail,
                    item.source_key,
                ),
            )
            is_new = False

        if item.author_key:
            self._conn.execute(
                """
                INSERT INTO authors (author_key, platform, author_id, latest_name, author_url, first_seen_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(author_key) DO UPDATE SET
                    latest_name = CASE WHEN excluded.latest_name != '' THEN excluded.latest_name ELSE authors.latest_name END,
                    author_url = CASE WHEN excluded.author_url != '' THEN excluded.author_url ELSE authors.author_url END,
                    last_seen_at = excluded.last_seen_at
                """,
                (
                    item.author_key,
                    item.platform,
                    item.author_id,
                    item.author,
                    item.author_url,
                    item.captured_at,
                    item.captured_at,
                ),
            )

        self._conn.execute(
            """
            INSERT OR IGNORE INTO batch_items (run_id, run_date, source_key, is_new)
            VALUES (?, ?, ?, ?)
            """,
            (run_id, run_date, item.source_key, int(is_new)),
        )
        self._conn.commit()
        stored = self.get_post(item.source_key)
        assert stored is not None
        return is_new, stored

    def get_post(self, source_key: str) -> CollectedItem | None:
        row = self._conn.execute(
            "SELECT * FROM posts WHERE source_key = ?",
            (source_key,),
        ).fetchone()
        return self._row_to_item(row) if row else None

    def update_post_verification(
        self,
        source_key: str,
        *,
        direct_status: str,
        verified_paths: list[str],
    ) -> None:
        row = self._conn.execute(
            "SELECT verified_paths_json FROM posts WHERE source_key = ?",
            (source_key,),
        ).fetchone()
        if row is None:
            return
        old_paths = json.loads(row["verified_paths_json"])
        merged = list(dict.fromkeys(old_paths + verified_paths))
        self._conn.execute(
            """
            UPDATE posts SET direct_status = ?, verified_paths_json = ?
            WHERE source_key = ?
            """,
            (direct_status, json.dumps(merged, ensure_ascii=False), source_key),
        )
        self._conn.commit()

    def list_posts_for_date(self, run_date: str) -> list[CollectedItem]:
        rows = self._conn.execute(
            """
            SELECT DISTINCT p.*
            FROM posts p
            INNER JOIN batch_items bi ON bi.source_key = p.source_key
            WHERE bi.run_date = ?
            ORDER BY p.lane ASC, p.rank_score DESC, p.first_seen_at ASC, p.source_key ASC
            """,
            (run_date,),
        ).fetchall()
        return [self._row_to_item(r) for r in rows]

    def update_post_rankings(self, items: list[CollectedItem]) -> None:
        """批量回写排序分、聚簇 ID、跨源印证次数与加分明细。"""
        for it in items:
            self._conn.execute(
                """
                UPDATE posts
                SET rank_score = ?, cluster_id = ?, corroboration_count = ?,
                    cluster_role = ?, score_reasons_json = ?
                WHERE source_key = ?
                """,
                (
                    float(it.rank_score),
                    it.cluster_id,
                    int(it.corroboration_count),
                    it.cluster_role,
                    json.dumps(it.score_reasons, ensure_ascii=False),
                    it.source_key,
                ),
            )
        self._conn.commit()

    def get_watched_author_tiers(self) -> dict[str, str]:
        """返回本地作者池中的活跃/屏蔽层级，供排序模块加权或降权。"""
        rows = self._conn.execute(
            """
            SELECT author_key, tier, status
            FROM author_topic_watch
            WHERE status IN ('active', 'muted')
            """
        ).fetchall()
        priority = {"muted": 3, "long_term": 2, "temp_watch": 1}
        tiers: dict[str, str] = {}
        for r in rows:
            ak = r["author_key"]
            tier = "muted" if r["status"] == "muted" else r["tier"]
            if ak not in tiers or priority.get(tier, 0) > priority.get(tiers[ak], 0):
                tiers[ak] = tier
        return tiers

    def adjust_feedback_weight(
        self,
        *,
        target_type: str,
        target_value: str,
        delta: float,
        reason: str = "",
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        """调整单个维度的本地反馈权重（严格钳位在 [-5.0, +5.0]，绝不修改 profile.json）。"""
        ttype = target_type.strip().lower()
        tval = target_value.strip()
        if ttype not in ("author", "topic", "platform", "keyword") or not tval:
            raise ValueError(f"无效反馈维度: {target_type}={target_value}")
        now_iso = updated_at or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds")
        row = self._conn.execute(
            "SELECT * FROM feedback_weights WHERE target_type = ? AND target_value = ?",
            (ttype, tval),
        ).fetchone()
        old_w = float(row["weight"]) if row else 0.0
        pos = int(row["positive_count"]) if row else 0
        neg = int(row["negative_count"]) if row else 0
        new_w = round(max(-5.0, min(5.0, old_w + float(delta))), 3)
        if delta > 0:
            pos += 1
        elif delta < 0:
            neg += 1
        self._conn.execute(
            """
            INSERT OR REPLACE INTO feedback_weights (
                target_type, target_value, weight, positive_count, negative_count, last_reason, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (ttype, tval, new_w, pos, neg, reason, now_iso),
        )
        self._conn.commit()
        return {
            "target_type": ttype,
            "target_value": tval,
            "previous_weight": old_w,
            "new_weight": new_w,
            "positive_count": pos,
            "negative_count": neg,
        }

    def record_feedback_event(
        self,
        *,
        sentiment: str,
        delta: float,
        report_id: str = "",
        report_date: str = "",
        item_id: str = "",
        source_key: str = "",
        reason: str = "",
        created_at: str | None = None,
    ) -> None:
        now_iso = created_at or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds")
        self._conn.execute(
            """
            INSERT INTO feedback_events (
                report_id, report_date, item_id, source_key, sentiment, delta, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (report_id, report_date, item_id, source_key, sentiment, float(delta), reason, now_iso),
        )
        self._conn.commit()

    def apply_item_feedback(
        self,
        *,
        item: CollectedItem,
        sentiment: str,
        report_id: str = "",
        report_date: str = "",
        item_id: str = "",
        reason: str = "",
        updated_at: str | None = None,
    ) -> list[dict[str, Any]]:
        """对单条信息应用 NewsBlur 式多维反馈（作者/话题/平台），仅写本地 SQLite。"""
        if sentiment not in ("like", "dislike"):
            raise ValueError("sentiment 仅支持 like 或 dislike")
        is_like = sentiment == "like"
        author_delta = 1.0 if is_like else -1.2
        topic_delta = 0.6 if is_like else -0.5
        platform_delta = 0.25 if is_like else -0.2
        changes: list[dict[str, Any]] = []
        if item.author_key:
            changes.append(
                self.adjust_feedback_weight(
                    target_type="author",
                    target_value=item.author_key,
                    delta=author_delta,
                    reason=reason or f"{sentiment}:{item.source_key}",
                    updated_at=updated_at,
                )
            )
        for tag in item.topic_tags:
            changes.append(
                self.adjust_feedback_weight(
                    target_type="topic",
                    target_value=tag,
                    delta=topic_delta,
                    reason=reason or f"{sentiment}:{item.source_key}",
                    updated_at=updated_at,
                )
            )
        if item.platform:
            changes.append(
                self.adjust_feedback_weight(
                    target_type="platform",
                    target_value=item.platform,
                    delta=platform_delta,
                    reason=reason or f"{sentiment}:{item.source_key}",
                    updated_at=updated_at,
                )
            )
        self.record_feedback_event(
            sentiment=sentiment,
            delta=1.0 if is_like else -1.0,
            report_id=report_id,
            report_date=report_date,
            item_id=item_id,
            source_key=item.source_key,
            reason=reason,
            created_at=updated_at,
        )
        return changes

    def get_feedback_weights(self) -> dict[tuple[str, str], float]:
        rows = self._conn.execute("SELECT target_type, target_value, weight FROM feedback_weights").fetchall()
        return {(r["target_type"], r["target_value"]): float(r["weight"]) for r in rows}

    def list_feedback_weights(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT target_type, target_value, weight, positive_count, negative_count, last_reason, updated_at
            FROM feedback_weights
            ORDER BY ABS(weight) DESC, target_type ASC, target_value ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def reset_feedback_weights(self, target_type: str | None = None) -> int:
        if target_type:
            cur = self._conn.execute("DELETE FROM feedback_weights WHERE target_type = ?", (target_type,))
        else:
            cur = self._conn.execute("DELETE FROM feedback_weights")
        self._conn.commit()
        return int(cur.rowcount)

    def count_posts(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM posts").fetchone()
        return int(row["cnt"]) if row else 0

    def save_report_index(
        self,
        *,
        report_id: str,
        report_date: str,
        run_id: str | None,
        items: list[dict[str, Any]],
        synced_at: str,
    ) -> int:
        count = 0
        for entry in items:
            item_id = str(entry["item_id"]).strip()
            source_keys = [str(sk).strip() for sk in entry.get("source_keys", []) if str(sk).strip()]
            if not item_id or not source_keys:
                continue
            title = str(entry.get("title", "")).strip()
            self._conn.execute(
                """
                INSERT OR REPLACE INTO report_index (
                    report_id, report_date, item_id, title, run_id, source_keys_json, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report_id,
                    report_date,
                    item_id,
                    title,
                    run_id,
                    json.dumps(source_keys, ensure_ascii=False),
                    synced_at,
                ),
            )
            count += 1
        self._conn.commit()
        return count

    def lookup_report_item(
        self,
        *,
        item_id: str,
        report_id: str | None = None,
        report_date: str | None = None,
    ) -> list[dict[str, Any]]:
        if report_id:
            rows = self._conn.execute(
                "SELECT * FROM report_index WHERE report_id = ? AND item_id = ?",
                (report_id, str(item_id)),
            ).fetchall()
        elif report_date:
            rows = self._conn.execute(
                "SELECT * FROM report_index WHERE report_date = ? AND item_id = ? ORDER BY report_id ASC",
                (report_date, str(item_id)),
            ).fetchall()
        else:
            return []
        return [
            {
                "report_id": r["report_id"],
                "report_date": r["report_date"],
                "item_id": r["item_id"],
                "title": r["title"],
                "run_id": r["run_id"],
                "source_keys": json.loads(r["source_keys_json"]),
                "synced_at": r["synced_at"],
            }
            for r in rows
        ]

    def upsert_watch(self, record: WatchRecord) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO author_topic_watch (
                author_key, platform, author_id, author_name, author_url,
                topic_id, tier, status, enrolled_date, last_valid_original_date,
                last_checked_date, expired_at, coverage_gap_reason, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.author_key,
                record.platform,
                record.author_id,
                record.author_name,
                record.author_url,
                record.topic_id,
                record.tier,
                record.status,
                record.enrolled_date,
                record.last_valid_original_date,
                record.last_checked_date,
                record.expired_at,
                record.coverage_gap_reason,
                record.notes,
            ),
        )
        self._conn.commit()

    def get_watch(self, author_key: str, topic_id: str) -> WatchRecord | None:
        row = self._conn.execute(
            "SELECT * FROM author_topic_watch WHERE author_key = ? AND topic_id = ?",
            (author_key, topic_id),
        ).fetchone()
        return self._row_to_watch(row) if row else None

    def list_watches(self, *, status: str | None = None, topic_id: str | None = None) -> list[WatchRecord]:
        sql = "SELECT * FROM author_topic_watch WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if topic_id:
            sql += " AND topic_id = ?"
            params.append(topic_id)
        sql += " ORDER BY topic_id ASC, author_key ASC"
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_watch(r) for r in rows]

    def get_author_summary(self, author_key: str) -> dict[str, Any]:
        """伯乐式本地作者回溯画像：统计发帖数、有效占比、商业信号、覆盖话题与当前追踪态。"""
        plat, _, aid = author_key.partition(":")
        arow = self._conn.execute(
            "SELECT * FROM authors WHERE author_key = ?",
            (author_key,),
        ).fetchone()
        prows = self._conn.execute(
            """
            SELECT source_key, title, lane, published_display, captured_at,
                   is_relevant, review_status, ad_signals_json, topic_tags_json, canonical_url
            FROM posts
            WHERE platform = ? AND author_id = ?
            ORDER BY captured_at DESC
            """,
            (plat, aid),
        ).fetchall()
        watches = [
            w.__dict__
            for w in self.list_watches()
            if w.author_key == author_key
        ]
        total = len(prows)
        relevant = sum(1 for r in prows if r["is_relevant"] and r["review_status"] != "ad_flagged")
        ad_count = sum(1 for r in prows if r["review_status"] == "ad_flagged")
        tags: dict[str, int] = {}
        samples: list[dict[str, Any]] = []
        for r in prows:
            for t in json.loads(r["topic_tags_json"]):
                tags[t] = tags.get(t, 0) + 1
            if len(samples) < 8:
                samples.append(
                    {
                        "source_key": r["source_key"],
                        "title": r["title"],
                        "lane": r["lane"],
                        "published": r["published_display"],
                        "review_status": r["review_status"],
                        "url": r["canonical_url"],
                    }
                )
        if ad_count > 0 and ad_count >= relevant:
            suggestion = "疑似商业推广号，建议本地屏蔽（watch-mute）或不纳入追踪"
        elif relevant >= 3 and ad_count == 0:
            suggestion = "持续产出高质量相关内容，建议评估纳入长期池（long_term）"
        elif relevant >= 1:
            suggestion = "样本量尚少或混发，建议先纳入 90 天临时观察池（temp_watch）"
        else:
            suggestion = "本地样本不足，请先查看公开主页再决定"
        return {
            "author_key": author_key,
            "author_name": arow["latest_name"] if arow else "",
            "author_url": arow["author_url"] if arow else "",
            "local_post_count": total,
            "relevant_non_ad_count": relevant,
            "ad_flagged_count": ad_count,
            "relevant_ratio": round(relevant / total, 3) if total else 0.0,
            "top_topics": sorted(tags.items(), key=lambda x: x[1], reverse=True)[:6],
            "watch_records": watches,
            "suggestion": suggestion,
            "recent_posts": samples,
        }

    def get_source_health_stats(self) -> list[dict[str, Any]]:
        """借鉴伯乐 Skill 的信源健康统计：成功率、有效新增率与重复率。"""
        rows = self._conn.execute(
            """
            SELECT
                source_id,
                platform,
                COUNT(*) AS total_runs,
                SUM(CASE WHEN status IN ('ok', 'empty') THEN 1 ELSE 0 END) AS success_runs,
                SUM(CASE WHEN status IN ('blocked', 'error') THEN 1 ELSE 0 END) AS failed_runs,
                SUM(CASE WHEN status = 'deferred_high_memory' THEN 1 ELSE 0 END) AS deferred_runs,
                SUM(fetched_count) AS total_fetched,
                SUM(new_count) AS total_new,
                SUM(deduped_count) AS total_deduped,
                MAX(created_at) AS last_run_at
            FROM source_runs
            GROUP BY source_id, platform
            ORDER BY source_id ASC
            """
        ).fetchall()
        stats = []
        for r in rows:
            fetched = int(r["total_fetched"] or 0)
            total_runs = int(r["total_runs"] or 0)
            deferred_runs = int(r["deferred_runs"] or 0)
            effective_runs = max(0, total_runs - deferred_runs)
            stats.append(
                {
                    "source_id": r["source_id"],
                    "platform": r["platform"],
                    "total_runs": total_runs,
                    "success_rate": round((r["success_runs"] or 0) / effective_runs, 3) if effective_runs else 1.0,
                    "failed_runs": int(r["failed_runs"] or 0),
                    "deferred_runs": deferred_runs,
                    "total_fetched": fetched,
                    "total_new": int(r["total_new"] or 0),
                    "dedup_rate": round((r["total_deduped"] or 0) / fetched, 3) if fetched else 0.0,
                    "last_run_at": r["last_run_at"],
                }
            )
        return stats

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> CollectedItem:
        return CollectedItem(
            source_key=row["source_key"],
            platform=row["platform"],
            post_id=row["post_id"],
            lane=row["lane"],
            region=row["region"],
            title=row["title"],
            author=row["author"],
            author_id=row["author_id"],
            author_url=row["author_url"],
            canonical_url=row["canonical_url"],
            direct_status=row["direct_status"],
            search_url=row["search_url"],
            verified_paths=json.loads(row["verified_paths_json"]),
            published_display=row["published_display"],
            published_at=row["published_at"],
            captured_at=row["captured_at"],
            first_seen_at=row["first_seen_at"],
            last_seen_at=row["last_seen_at"],
            text=row["text"],
            summary=row["summary"],
            truncated=bool(row["truncated"]),
            comment_status=json.loads(row["comment_status_json"]),
            comments_preview=json.loads(row["comments_preview_json"]),
            ad_signals=json.loads(row["ad_signals_json"]),
            review_status=row["review_status"],
            evidence_type=row["evidence_type"],
            discovery_mode=row["discovery_mode"],
            topic_tags=json.loads(row["topic_tags_json"]),
            novelty_status=row["novelty_status"],
            novelty_detail=row["novelty_detail"],
            rank_score=float(row["rank_score"]) if "rank_score" in row.keys() else 0.0,
            cluster_id=row["cluster_id"] if "cluster_id" in row.keys() else "",
            corroboration_count=int(row["corroboration_count"]) if "corroboration_count" in row.keys() else 1,
            cluster_role=row["cluster_role"] if "cluster_role" in row.keys() else "primary",
            score_reasons=json.loads(row["score_reasons_json"]) if "score_reasons_json" in row.keys() else [],
            is_original=bool(row["is_original"]),
            is_relevant=bool(row["is_relevant"]),
            is_repost=bool(row["is_repost"]),
            is_lifestyle=bool(row["is_lifestyle"]),
            source_id=row["source_id"],
            notes=row["notes"],
        )

    @staticmethod
    def _row_to_watch(row: sqlite3.Row) -> WatchRecord:
        return WatchRecord(
            author_key=row["author_key"],
            platform=row["platform"],
            author_id=row["author_id"],
            author_name=row["author_name"],
            author_url=row["author_url"],
            topic_id=row["topic_id"],
            tier=row["tier"],
            status=row["status"],
            enrolled_date=row["enrolled_date"],
            last_valid_original_date=row["last_valid_original_date"],
            last_checked_date=row["last_checked_date"],
            expired_at=row["expired_at"],
            coverage_gap_reason=row["coverage_gap_reason"],
            notes=row["notes"],
        )
