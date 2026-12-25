"""Windows 零黑窗静默启动入口：供 pythonw.exe 直接调用，日志全落入 D 盘 runtime/logs。"""

from __future__ import annotations

import datetime as dt
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from personal_intel.cli import main as cli_main
from personal_intel.config_loader import load_settings
from personal_intel.safety import configure_d_drive_runtime, lower_process_priority


def run_silent(argv: list[str] | None = None) -> int:
    settings = load_settings()
    dirs = configure_d_drive_runtime(settings["runtime_dir"])
    lower_process_priority()

    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()
    log_path = dirs["logs"] / f"silent-{today}.log"
    args = list(argv) if argv is not None else sys.argv[1:]
    if not args:
        args = ["check-env"]

    with open(log_path, "a", encoding="utf-8") as log_file:
        stamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds")
        log_file.write(f"\n=== [{stamp}] args={args} ===\n")
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = log_file
        sys.stderr = log_file
        try:
            code = cli_main(args)
            log_file.write(f"=== exit_code={code} ===\n")
            return code
        except Exception:
            traceback.print_exc(file=log_file)
            return 1
        finally:
            sys.stdout = old_out
            sys.stderr = old_err


if __name__ == "__main__":
    raise SystemExit(run_silent())
