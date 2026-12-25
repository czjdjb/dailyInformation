"""统一数据模型，严格对齐采集端与报告端的文件契约（含评论预览与话题新旧对比）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class CollectedItem:
    source_key: str
    platform: str
    post_id: str
    title: str
    canonical_url: str
    captured_at: str
    lane: str = "unclassified"
    region: str = "unknown"  # cn_mainland | overseas | global | unknown
    author: str = ""
    author_id: str = ""
    author_url: str = ""
    direct_status: str = "unchecked"  # unchecked | ok | user_observed_404 | failed
    search_url: str = ""
    verified_paths: list[str] = field(default_factory=list)
    published_display: str | None = None
    published_at: str | None = None
    text: str = ""
    summary: str = ""
    truncated: bool = False
    comment_status: dict[str, Any] = field(default_factory=dict)
    comments_preview: list[dict[str, Any]] = field(default_factory=list)
    ad_signals: list[str] = field(default_factory=list)
    review_status: str = "needs_llm_review"  # clear_pass | needs_llm_review | ad_flagged
    evidence_type: str = "unknown"  # firsthand | official | repost | promo | unknown
    discovery_mode: str = "search"  # feed | search | rss | fixture
    topic_tags: list[str] = field(default_factory=list)
    novelty_status: str = "unknown"  # NEW | RESURFACED | ONGOING | unknown
    novelty_detail: str = ""
    rank_score: float = 0.0
    cluster_id: str = ""
    corroboration_count: int = 1
    cluster_role: str = "primary"  # primary | secondary
    score_reasons: list[str] = field(default_factory=list)
    is_original: bool = True
    is_relevant: bool = True
    is_repost: bool = False
    is_lifestyle: bool = False
    source_id: str = ""
    notes: str = ""
    first_seen_at: str | None = None
    last_seen_at: str | None = None

    @property
    def author_key(self) -> str:
        if self.author_id:
            return f"{self.platform}:{self.author_id}"
        return ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CollectedItem":
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)


@dataclass
class SourceRunResult:
    source_id: str
    platform: str
    status: str  # ok | empty | partial | blocked | error | deferred_high_memory
    items: list[CollectedItem] = field(default_factory=list)
    fetched_count: int = 0
    new_count: int = 0
    deduped_count: int = 0
    error_code: str | None = None
    error_detail: str | None = None
    duration_ms: int = 0

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "platform": self.platform,
            "status": self.status,
            "fetched_count": self.fetched_count,
            "new_count": self.new_count,
            "deduped_count": self.deduped_count,
            "error_code": self.error_code,
            "error_detail": self.error_detail,
            "duration_ms": self.duration_ms,
        }


@dataclass
class WatchRecord:
    author_key: str
    platform: str
    author_id: str
    author_name: str
    author_url: str
    topic_id: str
    tier: str  # long_term | temp_watch | muted
    status: str  # active | needs_review | paused | expired | muted
    enrolled_date: str  # YYYY-MM-DD (Asia/Shanghai)
    last_valid_original_date: str | None = None
    last_checked_date: str | None = None
    expired_at: str | None = None
    coverage_gap_reason: str | None = None
    notes: str = ""


@dataclass
class WatchEvaluation:
    author_key: str
    topic_id: str
    eval_date: str
    anchor_date: str
    elapsed_days: int
    watch_days: int
    previous_status: str
    new_status: str
    action: str  # keep | expire_to_history | needs_review | freeze | long_term_periodic_review | muted
    reason: str


@dataclass
class TraceResult:
    source_key: str
    post_id: str
    platform: str
    title: str
    author: str
    author_url: str
    canonical_url: str
    search_url: str
    direct_status: str
    resolved_via: str  # canonical_url | title_search_same_id | author_profile_same_id | unverified_local_snapshot
    verified: bool
    verified_url: str | None
    verified_paths: list[str]
    local_summary: str
    ad_signals: list[str]
    review_status: str
    gap_note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
