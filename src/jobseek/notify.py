"""Daily diff notifications via macOS native notification."""

from __future__ import annotations

import platform
import subprocess

from jobseek.models import CanonicalJobOut


def format_digest_text(new_jobs: list[CanonicalJobOut], updated_count: int = 0) -> str:
    """Format a concise daily digest summary of top new jobs."""
    if not new_jobs and updated_count == 0:
        return "JobSeek Daily Diff: 0 brand-new matching roles today."

    lines = [
        f"JobSeek Daily Diff: {len(new_jobs)} new role(s), {updated_count} updated.",
        "",
    ]
    for job in new_jobs[:8]:
        sources = "/".join(sorted({s.source for s in job.sources}))
        lines.append(
            f"[{job.fit_score}% | {job.primary_track}] {job.title} @ {job.company} ({sources})"
        )
        if job.sources:
            lines.append(f"  {job.sources[0].url}")
    if len(new_jobs) > 8:
        lines.append(f"...and {len(new_jobs) - 8} more in the dashboard.")
    return "\n".join(lines)


def send_macos_notification(title: str, message: str) -> bool:
    """Display a local macOS notification banner using osascript when available."""
    if platform.system() != "Darwin":
        return False
    safe_title = title.replace('"', '\\"')
    safe_msg = message.replace('"', '\\"')[:220]
    script = f'display notification "{safe_msg}" with title "{safe_title}"'
    try:
        subprocess.run(
            ["osascript", "-e", script],
            check=False,
            capture_output=True,
            timeout=5,
        )
        return True
    except (subprocess.SubprocessError, OSError):
        return False
