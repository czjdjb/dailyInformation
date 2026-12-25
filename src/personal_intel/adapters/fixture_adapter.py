"""离线样本回放适配器：专供阶段 1 全链路无网、无浏览器验收测试。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..models import CollectedItem, SourceRunResult
from .base import RunContext, SourceAdapter


class FixtureAdapter(SourceAdapter):
    """从本地脱敏 JSON 样本回放多来源采集结果（支持模拟正常、空、受阻与失败）。"""

    def __init__(self, fixture_path: str | Path, *, source_kind: str = "public") -> None:
        self.fixture_path = Path(fixture_path)
        self.source_kind = source_kind

    def fetch(self, ctx: RunContext) -> list[SourceRunResult]:
        payload: dict[str, Any] = json.loads(self.fixture_path.read_text(encoding="utf-8-sig"))
        results: list[SourceRunResult] = []
        for src in payload.get("sources", []):
            kind = src.get("source_kind", "public")
            if kind != self.source_kind:
                continue
            items: list[CollectedItem] = []
            for raw in src.get("items", []):
                row = dict(raw)
                row.setdefault("captured_at", ctx.captured_at)
                row.setdefault("source_id", src["source_id"])
                items.append(CollectedItem.from_dict(row))
            results.append(
                SourceRunResult(
                    source_id=src["source_id"],
                    platform=src["platform"],
                    status=src.get("status", "ok" if items else "empty"),
                    items=items,
                    fetched_count=len(items),
                    error_code=src.get("error_code"),
                    error_detail=src.get("error_detail"),
                    duration_ms=int(src.get("duration_ms", 5)),
                )
            )
        return results
