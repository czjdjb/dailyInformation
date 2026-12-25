"""国内大厂官方招聘/校招/实习公开只读适配器：0 登录、0 Cookie、0 浏览器、纯标准库直取一手官方 JD。"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from ..models import CollectedItem, SourceRunResult
from ..rules import make_source_key, normalize_url
from .base import RunContext, SourceAdapter

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))

# 强相关领域过滤（GPU Kernel / CUDA / Triton / 推理引擎 / AI Infra / Agent Infra）
CAREER_INFRA_RE = re.compile(
    r"\b(AI\s*Infra|AI\s*Runtime|Agent\s*Runtime|Inference\s*Runtime|AI\s*Systems|"
    r"CUDA|Triton|CUTLASS|(?-i:CuTe)|PTX|GPU|Kernel|vLLM|SGLang|FlashAttention|FlashInfer|"
    r"TensorRT|llama\.cpp|Megatron|DeepSpeed|FSDP|NCCL|RDMA|MLIR|LLVM|Compiler|"
    r"Agent|MCP|Sandbox|MicroVM|Orchestrat|Scheduler|Scheduling|Ray|SkyPilot|"
    r"LLM|MLLM|MoE|KV\s*Cache|KV\s*Router|PD\s*分离|rLLM|FP8|FP4|INT4|Diffusion|AIGC|RSI|Benchmark)\b|"
    r"推理引擎|推理框架|推理加速|推理优化|推理系统|算子|显存|量化|投机解码|大模型训练|训练系统|训练框架|"
    r"分布式训练|高性能计算|异构计算|异构硬件|国产卡|国产算力|昇腾|智能体|多智能体|沙箱|运行时|"
    r"资源调度|调度系统|并发调度|上下文管理|模型压缩|性能优化|性能分析|基础设施",
    re.I,
)

# 实习 / 校招 / 应届 / 专项人才培养计划标识
INTERN_CAMPUS_RE = re.compile(
    r"实习|练习生|校招|应届|青云|北斗|星火|天才少年|Topseed|Seed|\bintern\b|\bcampus\b|schoolr|毕业生",
    re.I,
)

# 明确需要多年社招经验的岗位标识（启用 intern_campus_only 时过滤）
SENIOR_ONLY_RE = re.compile(
    r"(专家|总监|架构师|首席|Tech\s*Lead|5\s*年以上|3\s*年以上|社招)",
    re.I,
)

OVERSEAS_LOC_RE = re.compile(
    r"新加坡|美国|硅谷|圣何塞|西雅图|纽约|伦敦|英国|欧洲|东京|日本|海外|\b(US|USA|Singapore|London|Tokyo|San Jose|Seattle|Mountain View)\b",
    re.I,
)

CN_CITY_RE = re.compile(
    r"北京|上海|深圳|杭州|广州|成都|南京|武汉|西安|苏州|重庆|厦门|长沙|天津|合肥|中国",
    re.I,
)

_CN_DATE_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")


def _parse_job_time(raw: Any) -> str | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.isdigit()):
        val = int(raw)
        if val <= 0:
            return None
        if val > 10_000_000_000:  # 毫秒时间戳
            val = val // 1000
        return dt.datetime.fromtimestamp(val, tz=SHANGHAI_TZ).isoformat(timespec="seconds")
    s = str(raw).strip()
    m_cn = _CN_DATE_RE.search(s)
    if m_cn:
        y, mo, d = int(m_cn.group(1)), int(m_cn.group(2)), int(m_cn.group(3))
        return dt.datetime(y, mo, d, 12, 0, 0, tzinfo=SHANGHAI_TZ).isoformat(timespec="seconds")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return f"{s}T12:00:00+08:00"
    try:
        parsed = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=SHANGHAI_TZ)
        return parsed.astimezone(SHANGHAI_TZ).isoformat(timespec="seconds")
    except ValueError:
        return None


def _is_within_age(pub_iso: str | None, ref_dt: dt.datetime, max_age_days: int) -> bool:
    if not pub_iso or max_age_days <= 0:
        return True
    try:
        pub_dt = dt.datetime.fromisoformat(pub_iso)
        return (ref_dt - pub_dt).total_seconds() <= max_age_days * 86400
    except ValueError:
        return True


def _is_cn_location(location: str) -> bool:
    loc = (location or "").strip()
    if not loc:
        return True
    if OVERSEAS_LOC_RE.search(loc) and not CN_CITY_RE.search(loc):
        return False
    return True


def _passes_role_filters(
    *,
    title: str,
    duty: str,
    requirement: str,
    location: str,
    role_hint: str,
    intern_campus_only: bool,
) -> bool:
    if not _is_cn_location(location):
        return False
    blob = f"{title}\n{duty}\n{requirement}"
    if not CAREER_INFRA_RE.search(blob):
        return False
    if intern_campus_only:
        role_blob = f"{title} {role_hint}"
        has_campus = bool(INTERN_CAMPUS_RE.search(role_blob))
        if SENIOR_ONLY_RE.search(title) and not has_campus:
            return False
        if not has_campus:
            return False
    return True


def parse_xiaohongshu_jobs_json(
    raw_json: str,
    *,
    captured_at: str,
    ref_dt: dt.datetime,
    max_age_days: int = 90,
    intern_campus_only: bool = True,
) -> list[CollectedItem]:
    payload = json.loads(raw_json)
    rows = (payload.get("data") or {}).get("list") or []
    items: list[CollectedItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("positionId") or "").strip()
        title = str(row.get("positionName") or "").strip()
        workplace = str(row.get("workplace") or "").strip()
        duty = str(row.get("duty") or "").strip()
        qual = str(row.get("qualification") or "").strip()
        pub_iso = _parse_job_time(row.get("publishTime"))
        if not pid or not title or not _is_within_age(pub_iso, ref_dt, max_age_days):
            continue
        if not _passes_role_filters(
            title=title,
            duty=duty,
            requirement=qual,
            location=workplace,
            role_hint=f"campus {row.get('recruitType') or ''}",
            intern_campus_only=intern_campus_only,
        ):
            continue
        url = normalize_url(f"https://job.xiaohongshu.com/campus/position/{pid}")
        source_key, post_id = make_source_key("xiaohongshu_campus", pid, url)
        full_text = "\n".join(filter(None, [f"地点：{workplace}" if workplace else "", duty, qual]))
        items.append(
            CollectedItem(
                source_key=source_key,
                platform="xiaohongshu_campus",
                post_id=post_id,
                lane="career",
                region="cn_mainland",
                title=f"[小红书校招/实习] {title}（{workplace or '国内'}）",
                author="小红书招聘官网",
                author_id=f"xhs_campus_{pid}",
                author_url="https://job.xiaohongshu.com/campus/position",
                canonical_url=url,
                direct_status="ok",
                published_display=pub_iso[:10] if pub_iso else None,
                published_at=pub_iso,
                captured_at=captured_at,
                text=full_text[:4000] or title,
                summary=f"小红书官方校招/实习 | {workplace or '国内'} | {(duty or title)[:220]}"[:300],
                review_status="clear_pass",
                evidence_type="official",
                discovery_mode="job_board",
                source_id="cn_jobs:xiaohongshu_campus",
            )
        )
    return items


def parse_kuaishou_campus_json(
    raw_json: str,
    *,
    captured_at: str,
    ref_dt: dt.datetime,
    max_age_days: int = 90,
    intern_campus_only: bool = True,
) -> list[CollectedItem]:
    payload = json.loads(raw_json)
    if payload.get("code") not in (0, "0", None):
        return []
    rows = (payload.get("result") or {}).get("list") or []
    items: list[CollectedItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("id") or row.get("code") or "").strip()
        title = str(row.get("name") or "").strip()
        loc = str(row.get("workLocationName") or "").strip()
        duty = str(row.get("description") or "").strip()
        req = str(row.get("positionDemand") or "").strip()
        nature = str(row.get("positionNatureCode") or row.get("recruitProjectCode") or "")
        pub_iso = _parse_job_time(row.get("updateTime") or row.get("createTime"))
        if not pid or not title or not _is_within_age(pub_iso, ref_dt, max_age_days):
            continue
        if not _passes_role_filters(
            title=title,
            duty=duty,
            requirement=req,
            location=loc,
            role_hint=f"campus {nature}",
            intern_campus_only=intern_campus_only,
        ):
            continue
        url = normalize_url(f"https://campus.kuaishou.cn/recruit/campus/e/#/campus/job-info/{pid}")
        source_key, post_id = make_source_key("kuaishou_campus", pid, url)
        full_text = "\n".join(filter(None, [f"地点：{loc}" if loc else "", duty, req]))
        items.append(
            CollectedItem(
                source_key=source_key,
                platform="kuaishou_campus",
                post_id=post_id,
                lane="career",
                region="cn_mainland",
                title=f"[快手校招/实习] {title}" + (f"（{loc}）" if loc else ""),
                author="快手校招官网",
                author_id=f"kuaishou_campus_{pid}",
                author_url="https://campus.kuaishou.cn/",
                canonical_url=url,
                direct_status="ok",
                published_display=pub_iso[:10] if pub_iso else None,
                published_at=pub_iso,
                captured_at=captured_at,
                text=full_text[:4000] or title,
                summary=f"快手官方校招/实习 | {loc or '国内'} | {(duty or title)[:220]}"[:300],
                review_status="clear_pass",
                evidence_type="official",
                discovery_mode="job_board",
                source_id="cn_jobs:kuaishou_campus",
            )
        )
    return items


def parse_tencent_campus_json(
    raw_json: str,
    *,
    captured_at: str,
    intern_campus_only: bool = True,
) -> list[CollectedItem]:
    payload = json.loads(raw_json)
    if payload.get("status") not in (0, "0", None):
        return []
    rows = (payload.get("data") or {}).get("positionList") or []
    items: list[CollectedItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("postId") or row.get("id") or "").strip()
        title = str(row.get("positionTitle") or "").strip()
        cities = str(row.get("workCities") or "").strip()
        bgs = str(row.get("bgs") or "").strip()
        proj = str(row.get("projectName") or row.get("recruitLabelName") or "").strip()
        if not pid or not title:
            continue
        if not _passes_role_filters(
            title=title,
            duty=f"{bgs} {proj}",
            requirement="",
            location=cities,
            role_hint=f"campus {proj}",
            intern_campus_only=intern_campus_only,
        ):
            continue
        url = normalize_url(f"https://join.qq.com/post_detail.html?postid={pid}")
        source_key, post_id = make_source_key("tencent_campus", pid, url)
        items.append(
            CollectedItem(
                source_key=source_key,
                platform="tencent_campus",
                post_id=post_id,
                lane="career",
                region="cn_mainland",
                title=f"[腾讯校招/{proj or '校园'}] {title}（{cities or '国内'}）",
                author=f"腾讯招聘({bgs})" if bgs else "腾讯校招官网",
                author_id=f"tencent_campus_{pid}",
                author_url="https://join.qq.com/post.html",
                canonical_url=url,
                direct_status="ok",
                published_display=captured_at[:10],
                published_at=None,
                captured_at=captured_at,
                text=f"事业群：{bgs}\n项目：{proj}\n工作地：{cities}\n岗位：{title}",
                summary=f"腾讯校招({bgs or '官方'}) | {proj} | {cities or '国内'} | {title}"[:300],
                review_status="clear_pass",
                evidence_type="official",
                discovery_mode="job_board",
                source_id="cn_jobs:tencent_campus",
            )
        )
    return items


def parse_tencent_careers_json(
    raw_json: str,
    *,
    captured_at: str,
    ref_dt: dt.datetime,
    max_age_days: int = 90,
    intern_campus_only: bool = True,
) -> list[CollectedItem]:
    payload = json.loads(raw_json)
    rows = (payload.get("Data") or {}).get("Posts") or []
    items: list[CollectedItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("PostId") or row.get("RecruitPostId") or "").strip()
        title = str(row.get("RecruitPostName") or "").strip()
        loc = str(row.get("LocationName") or "").strip()
        bg = str(row.get("BGName") or "").strip()
        duty = str(row.get("Responsibility") or "").strip()
        pub_iso = _parse_job_time(row.get("LastUpdateTime"))
        if not pid or not title or not _is_within_age(pub_iso, ref_dt, max_age_days):
            continue
        if not _passes_role_filters(
            title=title,
            duty=duty,
            requirement="",
            location=loc,
            role_hint=title,
            intern_campus_only=intern_campus_only,
        ):
            continue
        raw_url = str(row.get("PostURL") or f"https://careers.tencent.com/jobdesc.html?postId={pid}").strip()
        if raw_url.startswith("http://"):
            raw_url = "https://" + raw_url[len("http://") :]
        url = normalize_url(raw_url)
        source_key, post_id = make_source_key("tencent_careers", pid, url)
        items.append(
            CollectedItem(
                source_key=source_key,
                platform="tencent_careers",
                post_id=post_id,
                lane="career",
                region="cn_mainland",
                title=f"[腾讯招聘/{bg or '官方'}] {title}（{loc or '国内'}）",
                author=f"腾讯招聘({bg})" if bg else "腾讯招聘官网",
                author_id=f"tencent_careers_{pid}",
                author_url="https://careers.tencent.com/",
                canonical_url=url,
                direct_status="ok",
                published_display=pub_iso[:10] if pub_iso else str(row.get("LastUpdateTime") or "") or None,
                published_at=pub_iso,
                captured_at=captured_at,
                text=f"事业群：{bg}\n地点：{loc}\n职责：{duty}"[:4000],
                summary=f"腾讯官方({bg or '技术'}) | {loc or '国内'} | {(duty or title)[:220]}"[:300],
                review_status="clear_pass",
                evidence_type="official",
                discovery_mode="job_board",
                source_id="cn_jobs:tencent_careers",
            )
        )
    return items


def parse_meituan_campus_json(
    raw_json: str,
    *,
    captured_at: str,
    ref_dt: dt.datetime,
    max_age_days: int = 120,
    intern_campus_only: bool = True,
) -> list[CollectedItem]:
    payload = json.loads(raw_json)
    rows = (payload.get("data") or {}).get("list") or []
    items: list[CollectedItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("jobUnionId") or "").strip()
        title = str(row.get("name") or "").strip()
        city_objs = row.get("cityList") or []
        cities = "、".join(str(c.get("name") or "").strip() for c in city_objs if isinstance(c, dict) and c.get("name"))
        duty = str(row.get("jobDuty") or "").strip()
        req = str(row.get("jobRequirement") or "").strip()
        pub_iso = _parse_job_time(row.get("refreshTime") or row.get("firstPostTime"))
        if not pid or not title or not _is_within_age(pub_iso, ref_dt, max_age_days):
            continue
        if not _passes_role_filters(
            title=title,
            duty=duty,
            requirement=req,
            location=cities,
            role_hint=title,
            intern_campus_only=intern_campus_only,
        ):
            continue
        url = normalize_url(f"https://zhaopin.meituan.com/web/position/detail?jobUnionId={pid}")
        source_key, post_id = make_source_key("meituan_campus", pid, url)
        full_text = "\n".join(filter(None, [f"地点：{cities}" if cities else "", duty, req]))
        items.append(
            CollectedItem(
                source_key=source_key,
                platform="meituan_campus",
                post_id=post_id,
                lane="career",
                region="cn_mainland",
                title=f"[美团校招/北斗实习] {title}" + (f"（{cities}）" if cities else ""),
                author="美团招聘官网",
                author_id=f"meituan_campus_{pid}",
                author_url="https://zhaopin.meituan.com/web/campus",
                canonical_url=url,
                direct_status="ok",
                published_display=pub_iso[:10] if pub_iso else None,
                published_at=pub_iso,
                captured_at=captured_at,
                text=full_text[:4000] or title,
                summary=f"美团官方校招/实习 | {cities or '国内'} | {(duty or title)[:220]}"[:300],
                review_status="clear_pass",
                evidence_type="official",
                discovery_mode="job_board",
                source_id="cn_jobs:meituan_campus",
            )
        )
    return items


DEFAULT_PORTALS: list[str] = [
    "xiaohongshu_campus",
    "kuaishou_campus",
    "tencent_campus",
    "tencent_careers",
    "meituan_campus",
]
DEFAULT_JOB_KEYWORDS: list[str] = ["CUDA", "推理", "算子", "Agent", "调度"]


class CnOfficialJobsAdapter(SourceAdapter):
    """国内大厂官方招聘/校招/实习公开只读适配器（纯标准库 HTTP JSON，单厂故障隔离）。"""

    source_kind = "public"

    def __init__(
        self,
        *,
        portals: list[str] | None = None,
        keywords: list[str] | None = None,
        fetcher: Callable[[str, str, dict[str, Any] | None, dict[str, str] | None, int], str] | None = None,
        timeout_seconds: int = 12,
        max_age_days: int = 90,
        intern_campus_only: bool = True,
        page_size: int = 10,
    ) -> None:
        self._portals = portals or list(DEFAULT_PORTALS)
        self._keywords = keywords or list(DEFAULT_JOB_KEYWORDS)
        self._fetcher = fetcher or self._default_request
        self._timeout = timeout_seconds
        self._max_age_days = max_age_days
        self._intern_campus_only = intern_campus_only
        self._page_size = max(5, min(20, page_size))

    @staticmethod
    def _default_request(
        url: str,
        method: str,
        body: dict[str, Any] | None,
        extra_headers: dict[str, str] | None,
        timeout: int,
    ) -> str:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")

    def _fetch_portal(self, portal: str, ctx: RunContext, ref_dt: dt.datetime) -> SourceRunResult:
        t0 = time.perf_counter()
        source_id = f"cn_jobs:{portal}"
        seen: set[str] = set()
        collected: list[CollectedItem] = []

        try:
            for kw in self._keywords:
                if portal == "xiaohongshu_campus":
                    raw = self._fetcher(
                        "https://job.xiaohongshu.com/websiterecruit/position/pageQueryPosition",
                        "POST",
                        {"recruitType": "campus", "positionName": kw, "pageNum": 1, "pageSize": self._page_size},
                        {"Referer": "https://job.xiaohongshu.com/campus/position"},
                        self._timeout,
                    )
                    batch = parse_xiaohongshu_jobs_json(
                        raw,
                        captured_at=ctx.captured_at,
                        ref_dt=ref_dt,
                        max_age_days=self._max_age_days,
                        intern_campus_only=self._intern_campus_only,
                    )
                elif portal == "kuaishou_campus":
                    raw = self._fetcher(
                        "https://campus.kuaishou.cn/recruit/campus/e/api/v1/open/positions/simple",
                        "POST",
                        {"pageNum": 1, "pageSize": self._page_size, "name": kw, "recruitProject": ""},
                        {"Referer": "https://campus.kuaishou.cn/"},
                        self._timeout,
                    )
                    batch = parse_kuaishou_campus_json(
                        raw,
                        captured_at=ctx.captured_at,
                        ref_dt=ref_dt,
                        max_age_days=self._max_age_days,
                        intern_campus_only=self._intern_campus_only,
                    )
                elif portal == "tencent_campus":
                    raw = self._fetcher(
                        "https://join.qq.com/api/v1/position/searchPosition",
                        "POST",
                        {
                            "projectIdList": [],
                            "projectMappingIdList": [1, 2, 14],
                            "keyword": kw,
                            "bgList": [],
                            "workCountryType": 1,
                            "workCityList": [],
                            "recruitCityList": [],
                            "positionFidList": [],
                            "pageIndex": 1,
                            "pageSize": self._page_size,
                        },
                        {"Referer": "https://join.qq.com/post.html"},
                        self._timeout,
                    )
                    batch = parse_tencent_campus_json(
                        raw,
                        captured_at=ctx.captured_at,
                        intern_campus_only=self._intern_campus_only,
                    )
                elif portal == "tencent_careers":
                    q = f"{kw} 实习" if self._intern_campus_only and "实习" not in kw else kw
                    ts_ms = int(ref_dt.timestamp() * 1000)
                    params = urllib.parse.urlencode(
                        {
                            "timestamp": str(ts_ms),
                            "countryId": "1",
                            "keyword": q,
                            "pageIndex": "1",
                            "pageSize": str(self._page_size),
                            "language": "zh-cn",
                            "area": "cn",
                        }
                    )
                    raw = self._fetcher(
                        f"https://careers.tencent.com/tencentcareer/api/post/Query?{params}",
                        "GET",
                        None,
                        {"Referer": "https://careers.tencent.com/search.html"},
                        self._timeout,
                    )
                    batch = parse_tencent_careers_json(
                        raw,
                        captured_at=ctx.captured_at,
                        ref_dt=ref_dt,
                        max_age_days=self._max_age_days,
                        intern_campus_only=self._intern_campus_only,
                    )
                elif portal == "meituan_campus":
                    raw = self._fetcher(
                        "https://zhaopin.meituan.com/api/official/job/getJobList",
                        "POST",
                        {
                            "page": {"pageNo": 1, "pageSize": self._page_size},
                            "keywords": kw,
                            "jobShareType": "1",
                            "u_query_id": "",
                        },
                        {"Referer": "https://zhaopin.meituan.com/web/campus"},
                        self._timeout,
                    )
                    batch = parse_meituan_campus_json(
                        raw,
                        captured_at=ctx.captured_at,
                        ref_dt=ref_dt,
                        max_age_days=max(self._max_age_days, 120),
                        intern_campus_only=self._intern_campus_only,
                    )
                else:
                    continue

                for it in batch:
                    if it.source_key not in seen:
                        seen.add(it.source_key)
                        collected.append(it)

            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return SourceRunResult(
                source_id=source_id,
                platform=portal,
                status="ok" if collected else "empty",
                items=collected,
                fetched_count=len(collected),
                duration_ms=elapsed_ms,
            )
        except urllib.error.HTTPError as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            blocked = exc.code in (403, 405, 429)
            return SourceRunResult(
                source_id=source_id,
                platform=portal,
                status="blocked" if blocked else "error",
                error_code=f"HTTP_{exc.code}",
                error_detail=str(exc)[:240],
                duration_ms=elapsed_ms,
            )
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError) as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return SourceRunResult(
                source_id=source_id,
                platform=portal,
                status="error",
                error_code=type(exc).__name__,
                error_detail=str(exc)[:240],
                duration_ms=elapsed_ms,
            )

    def fetch(self, ctx: RunContext) -> list[SourceRunResult]:
        ref_dt = dt.datetime.fromisoformat(ctx.captured_at)
        return [self._fetch_portal(p, ctx, ref_dt) for p in self._portals]
