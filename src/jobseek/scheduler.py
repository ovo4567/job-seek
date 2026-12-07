"""macOS launchd scheduling helper for automatic daily job diff runs."""

from __future__ import annotations

import plistlib
import subprocess
import sys
from pathlib import Path

PLIST_LABEL = "com.jobseek.dailyfetch"


def get_plist_path() -> Path:
    """Return user LaunchAgents plist destination path."""
    return Path.home() / "Library" / "LaunchAgents" / f"{PLIST_LABEL}.plist"


def build_launchd_plist(
    *,
    project_root: Path,
    hour: int = 8,
    minute: int = 30,
) -> bytes:
    """Build macOS launchd plist XML payload running `jobseek fetch --notify` daily."""
    executable = Path(sys.executable).parent / "jobseek"
    if not executable.exists():
        program_args = [sys.executable, "-m", "jobseek.cli", "fetch", "--notify"]
    else:
        program_args = [str(executable), "fetch", "--notify"]

    log_dir = project_root / "data" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "Label": PLIST_LABEL,
        "ProgramArguments": program_args,
        "WorkingDirectory": str(project_root),
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "StandardOutPath": str(log_dir / "daily-fetch.out.log"),
        "StandardErrorPath": str(log_dir / "daily-fetch.err.log"),
        "RunAtLoad": False,
    }
    return plistlib.dumps(payload)


def install_launchd_job(project_root: Path, *, hour: int = 8, minute: int = 30) -> Path:
    """Write and register the launchd daily fetch agent on macOS."""
    plist_path = get_plist_path()
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist_bytes = build_launchd_plist(project_root=project_root, hour=hour, minute=minute)
    plist_path.write_bytes(plist_bytes)
    subprocess.run(["launchctl", "unload", str(plist_path)], check=False, capture_output=True)
    subprocess.run(["launchctl", "load", str(plist_path)], check=True, capture_output=True)
    return plist_path


def uninstall_launchd_job() -> bool:
    """Unload and remove the launchd daily fetch agent if installed."""
    plist_path = get_plist_path()
    if not plist_path.exists():
        return False
    subprocess.run(["launchctl", "unload", str(plist_path)], check=False, capture_output=True)
    plist_path.unlink()
    return True
