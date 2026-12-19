"""Command-line interface for JobSeek."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import click
import uvicorn

from jobseek.apply.candidate import (
    is_placeholder_value,
    load_candidate,
    scaffold_candidate_file,
    validate_candidate,
)
from jobseek.apply.cv_builder import (
    build_cv_variants,
    recommend_cv_variant,
    resolve_master_tex_path,
)
from jobseek.config import AppSettings, load_profile
from jobseek.db import Database
from jobseek.demo import seed_demo_snapshots
from jobseek.notify import format_digest_text
from jobseek.outreach import build_warm_paths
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
@click.option(
    "--sources",
    default="",
    help="Comma-separated sources (jobsdb,linkedin,ctgoodjobs,ats_watchlist,big4).",
)
@click.option("--notify", is_flag=True, help="Send macOS daily diff notification.")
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


@main.command("init-candidate")
@click.option("--force", is_flag=True, help="Overwrite existing config/candidate.md.")
def init_candidate(force: bool) -> None:
    """Create config/candidate.md from config/profile.yaml for shortlist applications."""
    settings = AppSettings()
    profile = load_profile(settings.resolved_profile_path)
    target = scaffold_candidate_file(settings.resolved_candidate_path, profile, force=force)
    doc = load_candidate(target)
    report = validate_candidate(doc, target)
    click.echo(f"Candidate profile ready at: {target}")
    if report.warnings:
        click.echo("Checklist before applying:")
        for w in report.warnings:
            click.echo(f"  - {w}")
    else:
        click.echo("All required contact fields and resume PDF look ready.")


@main.command("shortlist")
@click.option("--limit", default=50, type=int, show_default=True, help="Maximum shortlisted jobs to return.")
@click.option("--json", "as_json", is_flag=True, help="Output structured JSON for agent workflows.")
def shortlist(limit: int, as_json: bool) -> None:
    """List saved/shortlisted jobs ready for application."""
    settings, db, pipeline = _make_pipeline()
    jobs = db.query_jobs(tab="saved", sort="fit_score", limit=limit)
    fallback_pdf = ""
    if settings.resolved_candidate_path.exists():
        try:
            cand = load_candidate(settings.resolved_candidate_path)
            if not is_placeholder_value(cand.frontmatter.resume_pdf_path):
                fallback_pdf = cand.frontmatter.resume_pdf_path
        except (ValueError, TypeError):
            pass

    if as_json:
        payload = [
            {
                "id": j.id,
                "title": j.title,
                "company": j.company,
                "location": j.location,
                "primary_track": j.primary_track,
                "fit_score": j.fit_score,
                "salary_text": j.salary_text,
                "sources": [{"source": s.source, "url": s.url} for s in j.sources],
                "description_text": j.description_text,
                "notes": j.notes,
                "recommended_cv": recommend_cv_variant(
                    j.primary_track,
                    settings.project_root,
                    pipeline.profile,
                    tracks=j.tracks,
                    fallback_pdf=fallback_pdf,
                ),
            }
            for j in jobs
        ]
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    if not jobs:
        click.echo("No shortlisted jobs found. Press [s] on jobs in JobSeek to shortlist them.")
        return
    for j in jobs:
        primary_url = j.sources[0].url if j.sources else "(no URL)"
        click.echo(f"#{j.id} [{j.fit_score}%] {j.title} @ {j.company} — {primary_url}")


@main.command("job-info")
@click.argument("job_id", type=int)
@click.option("--json", "as_json", is_flag=True, help="Output full canonical job JSON.")
def job_info(job_id: int, as_json: bool) -> None:
    """Show full details and source URLs for a single JobSeek job."""
    settings, db, pipeline = _make_pipeline()
    job = db.get_job(job_id)
    if job is None:
        raise click.ClickException(f"Job #{job_id} not found.")

    fallback_pdf = ""
    if settings.resolved_candidate_path.exists():
        try:
            cand = load_candidate(settings.resolved_candidate_path)
            if not is_placeholder_value(cand.frontmatter.resume_pdf_path):
                fallback_pdf = cand.frontmatter.resume_pdf_path
        except (ValueError, TypeError):
            pass

    rec_cv = recommend_cv_variant(
        job.primary_track,
        settings.project_root,
        pipeline.profile,
        tracks=job.tracks,
        fallback_pdf=fallback_pdf,
    )
    warm_paths = build_warm_paths(job, pipeline.profile)

    if as_json:
        data = job.model_dump()
        data["recommended_cv"] = rec_cv
        data["warm_paths"] = warm_paths
        click.echo(json.dumps(data, ensure_ascii=False, indent=2))
        return

    click.echo(f"#{job.id} {job.title} @ {job.company} ({job.location}) — {job.fit_score}% fit")
    click.echo(f"Recommended CV: {rec_cv['label']} -> {rec_cv['active_pdf_path']}")
    if job.salary_text:
        click.echo(f"Salary: {job.salary_text}")
    for s in job.sources:
        click.echo(f"Source [{s.source}]: {s.url}")
    if job.notes:
        click.echo(f"Notes:\n{job.notes}")
    click.echo("\nDescription:\n" + (job.description_text or "(empty)"))


@main.command("mark-applied")
@click.argument("job_id", type=int)
@click.option("--notes", default="", help="Optional Q&A / cover note summary to append.")
@click.option("--stage", default="applied", show_default=True, help="Application stage value.")
@click.option("--cv-variant", default="", help="Track CV variant slug used (e.g. ai_ml, data).")
def mark_applied(job_id: int, notes: str, stage: str, cv_variant: str) -> None:
    """Mark a job applied after manual submission and append optional notes."""
    _, db, _ = _make_pipeline()
    job = db.get_job(job_id)
    if job is None:
        raise click.ClickException(f"Job #{job_id} not found.")

    merged_notes: str | None = None
    cleaned = notes.strip()
    if cleaned:
        existing = job.notes.strip()
        merged_notes = f"{existing}\n\n{cleaned}" if existing else cleaned

    updated = db.update_job_triage(
        job_id,
        triage_status="applied",
        application_stage=stage,
        notes=merged_notes,
        cv_variant_used=cv_variant.strip() or None,
    )
    assert updated is not None
    click.echo(
        f"Marked Job #{updated.id} ({updated.title} @ {updated.company}) "
        f"as applied (stage={updated.application_stage})."
    )


@main.command("build-cvs")
def build_cvs() -> None:
    """Compile track-tailored CV PDFs from the master LaTeX CV under config/cv/."""
    settings, _, pipeline = _make_pipeline()
    master = resolve_master_tex_path(settings.project_root)
    if master is None:
        raise click.ClickException("No master .tex CV found under config/cv/.")
    results = build_cv_variants(master, pipeline.profile, compile_pdf=True)
    for item in results:
        if item["compiled"]:
            pages = f"{item['page_count']}p" if item["page_count"] else "ok"
            click.echo(f"[OK {pages}] {item['track']} ({item['slug']}) -> {item['pdf_path']}")
        else:
            click.echo(f"[FAIL] {item['track']} ({item['slug']}): {item['error']}")


@main.command("reevaluate")
def reevaluate() -> None:
    """Re-run title cleanup, YOE extraction, HK seniority/agency rules, and scoring on stored jobs."""
    _, db, pipeline = _make_pipeline()
    updated = pipeline.re_evaluate_existing_jobs()
    stats = db.get_dashboard_stats()
    click.echo(
        f"Re-evaluated {updated} jobs: "
        f"{stats.new_today} new today, {stats.all_active} active, "
        f"{stats.filtered} filtered, {stats.saved} saved, {stats.applied} applied."
    )


@main.command("enrich")
@click.option("--limit", default=20, type=int, show_default=True, help="Maximum snippet-only jobs to enrich.")
def enrich(limit: int) -> None:
    """Fetch full JD descriptions for top-ranked active snippet-only jobs."""
    _, _, pipeline = _make_pipeline()
    res = asyncio.run(pipeline.enrich_missing_jobs(limit=limit))
    click.echo(
        f"Enriched {res['enriched']}/{res['attempted']} jobs "
        f"({res['unchanged']} unchanged, {res['blocked']} blocked, {res['errors']} errors)."
    )


if __name__ == "__main__":
    main()
