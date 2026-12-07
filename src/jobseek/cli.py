"""Command-line interface for JobSeek."""

from __future__ import annotations

import asyncio
from pathlib import Path

import click
import uvicorn

from jobseek.config import AppSettings, load_profile
from jobseek.db import Database
from jobseek.demo import seed_demo_snapshots
from jobseek.notify import format_digest_text
from jobseek.pipeline import JobPipeline
from jobseek.scheduler import install_launchd_job, uninstall_launchd_job


def _make_pipeline() -> tuple[AppSettings, Database, JobPipeline]:
    settings = AppSettings()
    db = Database(settings.resolved_db_path)
    profile = load_profile(settings.resolved_profile_path)
    return settings, db, JobPipeline(db=db, profile=profile, settings=settings)


@click.group()
def main() -> None:
    """JobSeek: Daily HK Job Diff & Triage Platform."""


@main.command()
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", default=8000, type=int, show_default=True)
@click.option("--reload", is_flag=True, help="Enable auto-reload for development.")
def serve(host: str, port: int, reload: bool) -> None:
    """Start the JobSeek web dashboard and API server."""
    uvicorn.run("jobseek.api:app", host=host, port=port, reload=reload)


@main.command()
@click.option("--sources", default="", help="Comma-separated sources (jobsdb,linkedin,ctgoodjobs,google_jobs).")
@click.option("--notify", is_flag=True, help="Send macOS/Telegram daily diff notification.")
def fetch(sources: str, notify: bool) -> None:
    """Fetch latest listings, compute snapshot diff, and score against your CV."""
    _, _, pipeline = _make_pipeline()
    src_list = [s.strip() for s in sources.split(",") if s.strip()] or None
    result = asyncio.run(
        pipeline.run_live_fetch(sources=src_list, trigger_type="cli", notify=notify)
    )
    summary = result["summary"]
    click.echo(
        f"Run #{result['run_id']} ({result['status']}): "
        f"+{summary['new']} new, {summary['updated']} updated, "
        f"{summary['repost']} reposts, {summary['seen']} unchanged, "
        f"{summary['filtered_noise']} noise, {summary['filtered_stale']} stale"
    )
    for src, rep in summary.get("sources", {}).items():
        click.echo(f"  - {src}: {rep['status']} ({rep['fetched_count']} fetched) {rep['message']}")


@main.command("import-email")
@click.argument("eml_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def import_email(eml_path: Path) -> None:
    """Parse a saved .eml job alert email and ingest into the diff engine."""
    _, _, pipeline = _make_pipeline()
    res = pipeline.ingest_eml_bytes(eml_path.read_bytes())
    s = res["summary"]
    click.echo(
        f"Imported {eml_path.name} (Run #{res['run_id']}): "
        f"{s['fetched']} parsed (+{s['new']} new, {s['repost']} reposts, {s['seen']} seen)"
    )


@main.command()
def digest() -> None:
    """Print today's prioritized daily diff digest to the terminal."""
    _, db, _ = _make_pipeline()
    new_jobs = db.query_jobs(tab="new", sort="fit_score", limit=20)
    updated_jobs = db.query_jobs(tab="updated", sort="fit_score", limit=20)
    click.echo(format_digest_text(new_jobs, updated_count=len(updated_jobs)))


@main.command("seed-demo")
def seed_demo() -> None:
    """Populate a realistic 2-day HK demo snapshot to test diffing & filters."""
    _, _, pipeline = _make_pipeline()
    res = seed_demo_snapshots(pipeline)
    d2 = res["day2"]["summary"]
    click.echo(
        f"Seeded 2-day HK demo diff: +{d2['new']} new, {d2['updated']} updated, "
        f"{d2['repost']} reposts, {d2['seen']} seen, "
        f"{d2['filtered_noise']} noise, {d2['filtered_stale']} stale"
    )


@main.command("clear-demo")
def clear_demo() -> None:
    """Remove all demo records while keeping real fetched jobs intact."""
    _, db, _ = _make_pipeline()
    res = db.clear_demo_data()
    click.echo(f"Cleared {res['deleted_jobs']} demo jobs and {res['deleted_runs']} demo runs.")


@main.command("schedule-install")
@click.option("--hour", default=8, type=int, show_default=True)
@click.option("--minute", default=30, type=int, show_default=True)
def schedule_install(hour: int, minute: int) -> None:
    """Install a macOS LaunchAgent to run daily job diffing automatically."""
    settings, _, _ = _make_pipeline()
    plist_path = install_launchd_job(settings.project_root, hour=hour, minute=minute)
    click.echo(f"Installed daily macOS LaunchAgent ({hour:02d}:{minute:02d}): {plist_path}")


@main.command("schedule-uninstall")
def schedule_uninstall() -> None:
    """Remove the installed macOS LaunchAgent."""
    removed = uninstall_launchd_job()
    click.echo("Uninstalled daily LaunchAgent." if removed else "No LaunchAgent was installed.")


if __name__ == "__main__":
    main()
