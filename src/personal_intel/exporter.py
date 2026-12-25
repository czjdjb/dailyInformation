"""采集汇总文件导出、清爽日报规范渲染与报告端索引双解析回写。"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

from .models import CollectedItem
from .safety import assert_safe_write_path, atomic_write_json, atomic_write_text
from .store import IntelStore

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))
ANCHOR_RE = re.compile(r"\[src:([a-z0-9_+-]+:[^\]\s]+)\]", re.I)
ITEM_HEADING_RE = re.compile(r"^(?:#{1,6}\s*|\-\s*|\*\s*)?(?:\[?(\d{1,3})\]?[\.、\)]\s*|第\s*(\d{1,3})\s*条[：:\s]+)(.+)$")
REPORT_ID_RE = re.compile(r"\b(PI-\d{8}-\d{2,})\b")


def export_daily_summary(
    *,
    output_root: str | Path,
    run_date: str,
    run_summary: dict[str, Any],
    items: list[CollectedItem],
) -> dict[str, Path]:
    """向 <output_root>/汇总信息/YYYY-MM-DD/ 原子写出 batch.json、items.jsonl 与 汇总.md。"""
    summary_dir = assert_safe_write_path(Path(output_root) / "汇总信息" / run_date)
    summary_dir.mkdir(parents=True, exist_ok=True)

    batch_path = summary_dir / "batch.json"
    items_path = summary_dir / "items.jsonl"
    markdown_path = summary_dir / "汇总.md"

    previous_runs: list[dict[str, Any]] = []
    if batch_path.exists():
        try:
            old_batch = json.loads(batch_path.read_text(encoding="utf-8"))
            previous_runs = [
                r for r in old_batch.get("runs", [])
                if r.get("run_id") != run_summary.get("run_id")
            ]
        except (OSError, json.JSONDecodeError):
            previous_runs = []

    all_runs = previous_runs + [run_summary]
    latest_by_source: dict[str, dict[str, Any]] = {}
    for r in all_runs:
        for src in r.get("sources", []):
            latest_by_source[src["source_id"]] = src

    batch_payload = {
        "schema_version": "0.2",
        "date": run_date,
        "timezone": run_summary["timezone"],
        "latest_run_id": run_summary["run_id"],
        "profile_revision": run_summary["profile_revision"],
        "overall_status": run_summary["overall_status"],
        "memory_level": run_summary["memory_level"],
        "memory_reason": run_summary["memory_reason"],
        "window_start": run_summary["window_start"],
        "window_end": run_summary["window_end"],
        "total_items_in_day": len(items),
        "latest_sources": list(latest_by_source.values()),
        "runs": all_runs,
    }
    atomic_write_json(batch_path, batch_payload)

    jsonl_lines = [json.dumps(it.to_dict(), ensure_ascii=False) for it in items]
    jsonl_content = ("\n".join(jsonl_lines) + "\n") if jsonl_lines else ""
    atomic_write_text(items_path, jsonl_content)

    md_content = render_summary_markdown(run_date=run_date, batch_payload=batch_payload, items=items)
    atomic_write_text(markdown_path, md_content)

    return {
        "dir": summary_dir,
        "batch_json": batch_path,
        "items_jsonl": items_path,
        "summary_md": markdown_path,
    }


def render_summary_markdown(
    *,
    run_date: str,
    batch_payload: dict[str, Any],
    items: list[CollectedItem],
) -> str:
    """生成存放在 汇总信息 目录的后台完整汇总（保留来源状态、广告初标、评论预览与新旧对比）。"""
    lines: list[str] = [
        f"# 每日情报原始汇总（{run_date}）",
        "",
        f"- 批次编号：`{batch_payload['latest_run_id']}`",
        f"- 时区与窗口：`{batch_payload['timezone']}` | `{batch_payload['window_start']}` → `{batch_payload['window_end']}`",
        f"- 生效偏好版本：`revision={batch_payload['profile_revision']}`",
        f"- 整体状态：`{batch_payload['overall_status']}` | 内存水位：`{batch_payload['memory_level']}`",
        f"- 当日去重后总条目数：{len(items)}",
        "",
        "## 来源覆盖与缺口",
        "",
        "| 来源 | 平台 | 状态 | 抓到 | 新增 | 去重 | 说明 |",
        "|---|---|---|---|---|---|---|",
    ]
    for src in batch_payload.get("latest_sources", []):
        detail = src.get("error_detail") or src.get("error_code") or "正常"
        lines.append(
            f"| {src['source_id']} | {src['platform']} | {src['status']} | "
            f"{src.get('fetched_count', 0)} | {src.get('new_count', 0)} | "
            f"{src.get('deduped_count', 0)} | {detail} |"
        )

    def _emit_group(title: str, subset: list[CollectedItem]) -> None:
        lines.extend(["", f"## {title}（{len(subset)} 条）", ""])
        if not subset:
            lines.append("本分组当日无入库候选。")
            return
        for idx, it in enumerate(subset, start=1):
            ads = "、".join(it.ad_signals) if it.ad_signals else "可见范围未发现"
            pub = it.published_at or it.published_display or "发布日期未知"
            nov = f"`{it.novelty_status}`（{it.novelty_detail}）" if it.novelty_detail else f"`{it.novelty_status}`"
            corrob_tag = f" | 多源交叉印证 {it.corroboration_count} 平台" if it.corroboration_count >= 2 else ""
            role_tag = " [同事件次要回声]" if it.cluster_role == "secondary" else ""
            lines.append(f"### {idx}. {it.title}{role_tag} [src:{it.source_key}]")
            lines.append(
                f"- 来源与作者：{it.platform}（{it.discovery_mode}） / {it.author or '未知作者'}（author_id: `{it.author_id or '无'}`）"
            )
            lines.append(
                f"- 排序与初标：综合分 `{it.rank_score:.2f}`{corrob_tag} | 发布 `{pub}` | 审核初标 `{it.review_status}` | 商业信号：{ads}"
            )
            if it.score_reasons:
                lines.append(f"- 排序依据：{'；'.join(it.score_reasons[:6])}")
            lines.append(f"- 新旧对比：{nov}")
            lines.append(f"- 原文链接：{it.canonical_url}（直链状态：`{it.direct_status}`）")
            if it.search_url:
                lines.append(f"- 备用搜索：{it.search_url}")
            if it.author_url:
                lines.append(f"- 作者主页：{it.author_url}")
            snippet = (it.summary or it.text[:260] or "无正文摘要").replace("\n", " ")
            lines.append(f"- 正文摘录：{snippet}")
            if it.comments_preview:
                lines.append(f"- 评论预览（已取 {len(it.comments_preview)} 条）：")
                for c in it.comments_preview[:5]:
                    c_who = c.get("author") or "匿名"
                    c_txt = str(c.get("text") or "").replace("\n", " ")[:180]
                    lines.append(f"  - {c_who}：{c_txt}")
            lines.append("")

    career_cn = sorted(
        [i for i in items if i.lane == "career" and i.is_relevant and i.review_status != "ad_flagged"],
        key=lambda x: (x.cluster_role == "primary", x.rank_score),
        reverse=True,
    )
    frontier = sorted(
        [i for i in items if i.lane == "frontier" and i.is_relevant and i.review_status != "ad_flagged"],
        key=lambda x: (x.cluster_role == "primary", x.rank_score),
        reverse=True,
    )
    filtered = [i for i in items if not i.is_relevant or i.review_status == "ad_flagged"]

    _emit_group("就业与实习（国内有效候选）", career_cn)
    _emit_group("技术前沿（有效候选）", frontier)
    if filtered:
        _emit_group("已过滤项（推广 / 海外求职 / 弱相关，仅留汇总备查）", filtered)

    return "\n".join(lines).rstrip() + "\n"


def render_clean_daily_report(*, run_date: str, items: list[CollectedItem]) -> str:
    """按用户最终偏好生成极简干货版《每日报告》模板：开头只留日期，不含技术元信息、海外实习及第 4/5 节。"""
    valid = sorted(
        [
            i
            for i in items
            if i.is_relevant and i.review_status != "ad_flagged" and i.cluster_role != "secondary"
        ],
        key=lambda x: x.rank_score,
        reverse=True,
    )
    career = [i for i in valid if i.lane == "career" and i.region != "overseas"]
    frontier = [i for i in valid if i.lane == "frontier"]

    new_items = [i for i in valid if i.novelty_status == "NEW"]
    resurfaced_items = [i for i in valid if i.novelty_status == "RESURFACED"]

    lines: list[str] = [f"# 每日情报｜{run_date}", ""]

    if new_items or resurfaced_items:
        lines.append("## 今日新增量与久违重提")
        lines.append("")
        for it in new_items[:4]:
            lines.append(f"- **新发现**：{it.title} —— {it.novelty_detail}")
        for it in resurfaced_items[:4]:
            lines.append(f"- **久违重提**：{it.title} —— {it.novelty_detail}")
        lines.append("")

    seq = 0

    def _emit_section(heading: str, subset: list[CollectedItem]) -> None:
        nonlocal seq
        if not subset:
            return
        lines.extend([f"## {heading}", ""])
        for it in subset:
            seq += 1
            lines.append(f"### {seq}. {it.title} [src:{it.source_key}]")
            body = (it.text[:480] or it.summary or "暂无正文内容").replace("\n", " ")
            lines.append(f"- **核心内容**：{body}")
            if it.comments_preview:
                highlights = "；".join(
                    f"{c.get('author') or '网友'}提到「{str(c.get('text') or '').replace(chr(10), ' ')[:90]}」"
                    for c in it.comments_preview[:3]
                )
                lines.append(f"- **评论区看点**：{highlights}")
            if it.novelty_detail:
                lines.append(f"- **新旧对比**：{it.novelty_detail}")
            lines.append(f"- **原文链接**：{it.canonical_url}")
            lines.append("")

    _emit_section("一、就业与实习", career)
    _emit_section("二、技术前沿", frontier)

    return "\n".join(lines).rstrip() + "\n"


def parse_markdown_report_anchors(md_path: str | Path, fallback_date: str) -> dict[str, Any]:
    """兜底解析器：当报告端未输出 report-index.json 时，从日报 Markdown 提取条目编号与 [src:...] 锚点。"""
    text = Path(md_path).read_text(encoding="utf-8-sig")
    rid_match = REPORT_ID_RE.search(text)
    report_id = rid_match.group(1) if rid_match else f"PI-{fallback_date.replace('-', '')}-01"

    items: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = ITEM_HEADING_RE.match(line)
        if m:
            if current and current["source_keys"]:
                items.append(current)
            item_no = m.group(1) or m.group(2)
            raw_title = m.group(3).strip()
            anchors = ANCHOR_RE.findall(raw_title)
            clean_title = ANCHOR_RE.sub("", raw_title).strip()
            current = {
                "item_id": str(item_no),
                "title": clean_title,
                "source_keys": list(dict.fromkeys(anchors)),
            }
            continue
        if current is not None:
            more = ANCHOR_RE.findall(line)
            for sk in more:
                if sk not in current["source_keys"]:
                    current["source_keys"].append(sk)

    if current and current["source_keys"]:
        items.append(current)

    return {
        "report_id": report_id,
        "date": fallback_date,
        "run_id": None,
        "items": items,
    }


def sync_report_directory(
    report_dir: str | Path,
    store: IntelStore,
    *,
    synced_at: str | None = None,
) -> dict[str, Any]:
    """只读读取 生成报告/YYYY-MM-DD/ 并同步 report-index 到 SQLite（优先 JSON，缺失则解析 Markdown 锚点）。"""
    rdir = Path(report_dir)
    if not rdir.exists() or not rdir.is_dir():
        raise FileNotFoundError(f"报告目录不存在: {rdir}")

    now_iso = synced_at or dt.datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds")
    fallback_date = (
        rdir.name
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", rdir.name)
        else dt.datetime.now(SHANGHAI_TZ).date().isoformat()
    )

    index_path = rdir / "report-index.json"
    if index_path.exists():
        payload = json.loads(index_path.read_text(encoding="utf-8-sig"))
        report_id = str(payload["report_id"]).strip()
        report_date = str(payload.get("date") or fallback_date).strip()
        run_id = payload.get("run_id")
        count = store.save_report_index(
            report_id=report_id,
            report_date=report_date,
            run_id=run_id,
            items=payload.get("items", []),
            synced_at=now_iso,
        )
        return {
            "mode": "report_index_json",
            "report_id": report_id,
            "date": report_date,
            "synced_items": count,
        }

    md_files = sorted(rdir.glob("*.md"))
    if not md_files:
        raise FileNotFoundError(f"目录中未找到 report-index.json 或任何 .md 日报文件: {rdir}")

    total_synced = 0
    report_ids: list[str] = []
    for md_file in md_files:
        parsed = parse_markdown_report_anchors(md_file, fallback_date=fallback_date)
        if not parsed["items"]:
            continue
        cnt = store.save_report_index(
            report_id=parsed["report_id"],
            report_date=parsed["date"],
            run_id=parsed["run_id"],
            items=parsed["items"],
            synced_at=now_iso,
        )
        total_synced += cnt
        report_ids.append(parsed["report_id"])

    return {
        "mode": "markdown_anchors_fallback",
        "report_ids": report_ids,
        "date": fallback_date,
        "synced_items": total_synced,
    }
