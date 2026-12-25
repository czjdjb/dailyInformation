"""采集适配器统一抽象契约。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from ..models import SourceRunResult


@dataclass(frozen=True)
class RunContext:
    run_id: str
    run_date: str  # YYYY-MM-DD (Asia/Shanghai)
    timezone: str
    window_start: str
    window_end: str
    captured_at: str
    effective_profile: dict[str, Any]
    settings: dict[str, Any]


class SourceAdapter(ABC):
    """所有采集来源（公开科技源、双站只读、离线样本及未来扩展插件）的统一接口。"""

    source_kind: str = "public"  # public | social

    @abstractmethod
    def fetch(self, ctx: RunContext) -> list[SourceRunResult]:
        """执行采集并返回按子来源拆分的 SourceRunResult 列表，禁止抛未捕获异常污染其他来源。"""
