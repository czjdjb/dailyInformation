"""项目配置加载器与 personal-intel profile.py 只读对接。"""

from __future__ import annotations

import copy
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from .safety import MemoryThresholds, silent_subprocess_kwargs

PROJECT_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_SETTINGS_PATH = PROJECT_ROOT / "config" / "settings.example.json"
LOCAL_SETTINGS_PATH = PROJECT_ROOT / "runtime" / "settings.local.json"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def load_settings(settings_path: str | Path | None = None) -> dict[str, Any]:
    """加载本地配置：显式路径 > runtime/settings.local.json > config/settings.example.json。"""
    base: dict[str, Any] = {}
    if EXAMPLE_SETTINGS_PATH.exists():
        base = json.loads(EXAMPLE_SETTINGS_PATH.read_text(encoding="utf-8-sig"))

    chosen: Path | None = None
    if settings_path is not None:
        chosen = Path(settings_path)
    elif LOCAL_SETTINGS_PATH.exists():
        chosen = LOCAL_SETTINGS_PATH

    if chosen is not None and chosen.exists():
        user_cfg = json.loads(chosen.read_text(encoding="utf-8-sig"))
        return _deep_merge(base, user_cfg)
    return base


def get_memory_thresholds(settings: dict[str, Any]) -> MemoryThresholds:
    mg = settings.get("memory_guard", {})
    return MemoryThresholds(
        high_pressure_pct=float(mg.get("high_pressure_pct", 90.0)),
        high_pressure_min_avail_mb=float(mg.get("high_pressure_min_avail_mb", 1200.0)),
        critical_pct=float(mg.get("critical_pct", 96.0)),
        critical_min_avail_mb=float(mg.get("critical_min_avail_mb", 500.0)),
    )


def _compute_effective_builtin(profile_file: Path, run_date: str) -> dict[str, Any]:
    """当本机未找到外部 profile.py 时的纯 Python 等价只读解析（绝不修改原文件）。"""
    raw = json.loads(profile_file.read_text(encoding="utf-8-sig"))
    day = dt.date.fromisoformat(run_date)
    result = copy.deepcopy(raw)
    overrides = result.pop("overrides", [])
    lanes = result.get("lanes", {})
    for o in overrides:
        start = dt.date.fromisoformat(o["start"])
        end = dt.date.fromisoformat(o["end"])
        if start <= day <= end and o["lane"] in lanes:
            lanes[o["lane"]].update(o["set"])
    return result


def load_effective_profile(
    settings: dict[str, Any],
    *,
    run_date: str,
    profile_file: str | Path | None = None,
    prefer_subprocess: bool = True,
) -> tuple[dict[str, Any], str]:
    """只读读取生效偏好配置，优先无黑窗调用共享 profile.py effective。"""
    prof_cfg = settings.get("profile", {})
    target_file = Path(profile_file) if profile_file else Path(prof_cfg.get("file_path", ""))
    if not target_file.exists():
        fallback = PROJECT_ROOT / "config" / "profile.example.json"
        if not fallback.exists():
            raise FileNotFoundError(f"未找到偏好配置文件: {target_file}")
        return _compute_effective_builtin(fallback, run_date), "builtin_example_fallback"

    script_path = Path(prof_cfg.get("script_path", ""))
    python_exe = prof_cfg.get("python_exe") or sys.executable

    if prefer_subprocess and script_path.exists():
        cmd = [
            str(python_exe),
            "-B",
            "-X",
            "utf8",
            str(script_path),
            "effective",
            "--file",
            str(target_file),
            "--date",
            run_date,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
                **silent_subprocess_kwargs(),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return json.loads(proc.stdout), "profile_py_subprocess"
            err = (proc.stderr or proc.stdout or "").strip()
            if "PROFILE_ERROR:" in err:
                raise ValueError(err)
        except (OSError, subprocess.SubprocessError):
            # 外部解释器不可达时自动降级到等价只读解析
            pass

    return _compute_effective_builtin(target_file, run_date), "builtin_readonly_parser"
