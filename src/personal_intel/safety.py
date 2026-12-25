"""系统安全护栏：零 C 盘写入、零黑窗子进程、低优先级、原子落盘与三级内存安全阀。"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator


class UnsafeWritePathError(PermissionError):
    """当程序尝试写入 C 盘路径时抛出的拦截异常。"""


@dataclass(frozen=True)
class MemoryStatus:
    memory_load_pct: float
    total_phys_mb: float
    avail_phys_mb: float
    source: str = "windows_api"


@dataclass(frozen=True)
class MemoryDecision:
    level: str  # normal | high_pressure | critical
    allow_public: bool
    allow_social: bool
    reason: str
    status: MemoryStatus


@dataclass(frozen=True)
class MemoryThresholds:
    high_pressure_pct: float = 90.0
    high_pressure_min_avail_mb: float = 1200.0
    critical_pct: float = 96.0
    critical_min_avail_mb: float = 500.0


def assert_safe_write_path(target: str | Path) -> Path:
    """严格禁止本程序向 C 盘写入任何文件或目录。"""
    raw = str(target).strip()
    if not raw:
        raise UnsafeWritePathError("写入路径不能为空")
    resolved = Path(raw).expanduser().resolve(strict=False)
    drive = resolved.drive.upper()
    if drive == "C:":
        raise UnsafeWritePathError(f"已拦截对 C 盘的写入操作: {resolved}")
    # 兼容非标准反斜杠或相对解析前的显式 C: 前缀
    if len(raw) >= 2 and raw[1] == ":" and raw[0].upper() == "C":
        raise UnsafeWritePathError(f"已拦截对 C 盘的写入操作: {raw}")
    return resolved


def configure_d_drive_runtime(runtime_dir: str | Path) -> dict[str, Path]:
    """初始化运行态目录并接管所有隐式临时目录，杜绝写入 C 盘。"""
    base = assert_safe_write_path(runtime_dir)
    subdirs = {
        "runtime": base,
        "tmp": base / "tmp",
        "logs": base / "logs",
        "data": base / "data",
        "cache": base / "cache",
        "test_output": base / "test_output",
    }
    for path in subdirs.values():
        assert_safe_write_path(path)
        path.mkdir(parents=True, exist_ok=True)

    tmp_str = str(subdirs["tmp"])
    os.environ["TMP"] = tmp_str
    os.environ["TEMP"] = tmp_str
    os.environ["TMPDIR"] = tmp_str
    os.environ["SQLITE_TMPDIR"] = tmp_str
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    sys.dont_write_bytecode = True
    return subdirs


def silent_subprocess_kwargs() -> dict[str, Any]:
    """返回 Windows 下彻底隐藏子进程命令行窗口的 subprocess 参数。"""
    if os.name != "nt":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 0  # SW_HIDE
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return {
        "creationflags": creationflags,
        "startupinfo": startupinfo,
    }


@contextmanager
def patch_windows_no_window_popen() -> Iterator[None]:
    """在调用第三方库拉起子进程（如 mcp stdio_client）期间，强制注入 CREATE_NO_WINDOW 防止闪黑窗。"""
    if os.name != "nt":
        yield
        return
    original_popen = subprocess.Popen
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    class _SilentPopen(original_popen):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["creationflags"] = int(kwargs.get("creationflags", 0)) | no_window
            if kwargs.get("startupinfo") is None:
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0
                kwargs["startupinfo"] = si
            super().__init__(*args, **kwargs)

    subprocess.Popen = _SilentPopen  # type: ignore[misc]
    try:
        yield
    finally:
        subprocess.Popen = original_popen  # type: ignore[misc]


def lower_process_priority() -> bool:
    """在 Windows 下将当前进程设为 BELOW_NORMAL 优先级，避免与前台软件抢 CPU。"""
    if os.name != "nt":
        return False
    try:
        BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetCurrentProcess()
        return bool(kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS))
    except Exception:
        return False


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def get_memory_status() -> MemoryStatus:
    """读取本机实时物理内存状态（零外部依赖，直接调用 Win32 API）。"""
    if os.name == "nt":
        try:
            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                mb = 1024.0 * 1024.0
                return MemoryStatus(
                    memory_load_pct=float(stat.dwMemoryLoad),
                    total_phys_mb=round(stat.ullTotalPhys / mb, 1),
                    avail_phys_mb=round(stat.ullAvailPhys / mb, 1),
                    source="windows_api",
                )
        except Exception:
            pass
    # 非 Windows 或极端环境兜底：返回中性值并标记来源
    return MemoryStatus(
        memory_load_pct=0.0,
        total_phys_mb=0.0,
        avail_phys_mb=4096.0,
        source="fallback_unknown",
    )


def evaluate_memory_guard(
    status: MemoryStatus,
    thresholds: MemoryThresholds | None = None,
) -> MemoryDecision:
    """三级内存安全阀决策：正常全放行 / 高压跳过 Chrome 双站 / 极危安全退让。"""
    th = thresholds or MemoryThresholds()
    if (
        status.memory_load_pct >= th.critical_pct
        or status.avail_phys_mb <= th.critical_min_avail_mb
    ):
        return MemoryDecision(
            level="critical",
            allow_public=False,
            allow_social=False,
            reason=(
                f"本机内存极危（占用 {status.memory_load_pct:.0f}%，可用 {status.avail_phys_mb:.0f} MB），"
                "已安全退让退出以保护前台软件"
            ),
            status=status,
        )
    if (
        status.memory_load_pct >= th.high_pressure_pct
        or status.avail_phys_mb <= th.high_pressure_min_avail_mb
    ):
        return MemoryDecision(
            level="high_pressure",
            allow_public=True,
            allow_social=False,
            reason=(
                f"本机内存高压（占用 {status.memory_load_pct:.0f}%，可用 {status.avail_phys_mb:.0f} MB），"
                "跳过重内存 Chrome 双站读取，仅运行轻量纯 Python 公开源"
            ),
            status=status,
        )
    return MemoryDecision(
        level="normal",
        allow_public=True,
        allow_social=True,
        reason=(
            f"本机内存正常（占用 {status.memory_load_pct:.0f}%，可用 {status.avail_phys_mb:.0f} MB），"
            "公开源与双站只读均允许运行"
        ),
        status=status,
    )


def atomic_write_text(target: str | Path, content: str, encoding: str = "utf-8") -> Path:
    """校验非 C 盘后，采用临时文件 + os.replace 原子落盘，防中断写坏文件。"""
    dest = assert_safe_write_path(target)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{dest.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    tmp_path = assert_safe_write_path(dest.parent / tmp_name)
    try:
        with open(tmp_path, "w", encoding=encoding, newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return dest


def atomic_write_json(target: str | Path, payload: Any) -> Path:
    """将对象以 UTF-8 JSON 原子写入磁盘。"""
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    return atomic_write_text(target, text)
