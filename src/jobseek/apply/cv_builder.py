"""Generate and recommend track-tailored LaTeX CV variants from a master .tex file."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from jobseek.config import CVVariantConfig, ProfileConfig

DEFAULT_CV_VARIANTS: list[CVVariantConfig] = [
    CVVariantConfig(
        track="AI / ML",
        slug="ai_ml",
        label="AI / LLM Engineering CV",
        pdf_subject="AI Engineering, LLM Workflows, RAG, and MLOps",
        profile_summary=(
            "HKU Decision Analytics graduate and Data Science Intern at DBS Bank, specialising in "
            "production LLM workflows, agentic systems, and MLOps. Built an enterprise Dify KYC "
            "onboarding workflow with deterministic Python validation and governance testing at "
            "DBS Bank, alongside multimodal ReAct agents and end-to-end ML pipelines."
        ),
        skill_order=[
            "AI and LLM Engineering",
            "Machine Learning and MLOps",
            "Data and Statistics",
            "Data Engineering and BI",
            "Tools",
            "Languages",
        ],
        project_order=[
            "GAIA Solver",
            "Motor Review",
            "IEEE-CIS Fraud Detection",
            "30-Day Hospital Readmission",
        ],
    ),
    CVVariantConfig(
        track="Data",
        slug="data",
        label="Data Science & MLOps CV",
        pdf_subject="Data Science, Statistical Modelling, and MLOps",
        profile_summary=(
            "HKU Decision Analytics graduate and Data Science Intern at DBS Bank, focused on "
            "statistical modelling, LightGBM/MLOps pipelines, and SQL/Python data engineering. "
            "Delivered \\$200K claims leakage discovery at QBE, production LLM validation at DBS Bank, "
            "and bias-corrected survival inference in longitudinal clinical research."
        ),
        skill_order=[
            "Machine Learning and MLOps",
            "Data and Statistics",
            "AI and LLM Engineering",
            "Data Engineering and BI",
            "Tools",
            "Languages",
        ],
        project_order=[
            "IEEE-CIS Fraud Detection",
            "30-Day Hospital Readmission",
            "Motor Review",
            "GAIA Solver",
        ],
    ),
    CVVariantConfig(
        track="Analyst",
        slug="analyst",
        label="Data & BI Analytics CV",
        pdf_subject="Data Analytics, Business Intelligence, and Decision Analytics",
        profile_summary=(
            "HKU Decision Analytics graduate with hands-on analytics delivery across DBS Bank, "
            "QBE (Asia Pacific), and HK Express. Experienced in SQL and Python ETL pipelines, "
            "Tableau/Power BI executive dashboards (\\$200K leakage identified at QBE), APAC KPI "
            "standardisation, and applied LLM automation."
        ),
        skill_order=[
            "Data Engineering and BI",
            "Data and Statistics",
            "Machine Learning and MLOps",
            "AI and LLM Engineering",
            "Tools",
            "Languages",
        ],
        project_order=[
            "IEEE-CIS Fraud Detection",
            "Motor Review",
            "30-Day Hospital Readmission",
            "GAIA Solver",
        ],
    ),
    CVVariantConfig(
        track="Consultant",
        slug="consultant",
        label="Analytics & Digital Transformation CV",
        pdf_subject="Analytics Consulting, Digital Transformation, and Applied AI Delivery",
        profile_summary=(
            "HKU Decision Analytics graduate delivering data, automation, and AI transformation "
            "across banking (DBS Bank), insurance (QBE), and aviation (HK Express). Experienced "
            "in stakeholder requirements workshops, bank governance testing, ROI-scored UiPath "
            "RPA (300+ hours saved), and end-to-end BI/LLM delivery."
        ),
        skill_order=[
            "Data Engineering and BI",
            "AI and LLM Engineering",
            "Tools",
            "Data and Statistics",
            "Machine Learning and MLOps",
            "Languages",
        ],
        project_order=[
            "IEEE-CIS Fraud Detection",
            "GAIA Solver",
            "Motor Review",
            "30-Day Hospital Readmission",
        ],
    ),
]

_PROFILE_SECTION_RE = re.compile(
    r"(\\section\*\{Profile\}\s*\n)(.*?)(\n(?:\s*%[^\n]*\n)*\s*\\section\*\{)",
    re.DOTALL,
)
_SKILLS_SECTION_RE = re.compile(
    r"(\\section\*\{Technical Skills\}\s*\n)(.*?)(\n(?:\s*%[^\n]*\n)*\s*\\section\*\{Selected Projects\})",
    re.DOTALL,
)
_PROJECTS_SECTION_RE = re.compile(
    r"(\\section\*\{Selected Projects\}\s*\n)(.*?)(\n(?:\s*%[^\n]*\n)*\s*\\section\*\{Certifications\})",
    re.DOTALL,
)
_SKILL_LINE_RE = re.compile(r"^\s*\\skill\{([^}]*)\}(.*)$")
_PROJECT_BLOCK_RE = re.compile(r"(\\project\{([^}]*)\}.*?\\end\{itemize\})", re.DOTALL)


def get_configured_variants(profile: ProfileConfig) -> list[CVVariantConfig]:
    """Return profile CV variants, falling back to built-in track definitions."""
    return list(profile.cv_variants) if profile.cv_variants else list(DEFAULT_CV_VARIANTS)


def find_pdflatex() -> str | None:
    """Locate pdflatex binary on PATH or standard macOS TeX distribution path."""
    found = shutil.which("pdflatex")
    if found:
        return found
    mac_tex = Path("/Library/TeX/texbin/pdflatex")
    if mac_tex.is_file():
        return str(mac_tex)
    return None


def count_pdf_pages(pdf_path: Path) -> int | None:
    """Return PDF page count using Ghostscript when available."""
    gs_bin = shutil.which("gs") or ("/usr/local/bin/gs" if Path("/usr/local/bin/gs").is_file() else None)
    if not gs_bin or not pdf_path.is_file():
        return None
    proc = subprocess.run(
        [
            gs_bin,
            "-q",
            "-dNODISPLAY",
            "-dNOSAFER",
            "-c",
            f"({pdf_path}) (r) file runpdfbegin pdfpagecount = quit",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        return None
    try:
        return int(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


def resolve_master_tex_path(project_root: Path) -> Path | None:
    """Locate the master CV .tex file inside config/cv/."""
    cv_dir = Path(project_root) / "config" / "cv"
    if not cv_dir.is_dir():
        return None
    preferred = cv_dir / "Alex_Wong_CV.tex"
    if preferred.is_file():
        return preferred
    candidates = sorted(cv_dir.glob("*.tex"))
    return candidates[0] if candidates else None


def _variant_filenames(master_stem: str, slug: str) -> tuple[str, str]:
    safe_slug = re.sub(r"[^a-zA-Z0-9_]+", "_", slug.strip()).strip("_").upper() or "VARIANT"
    return f"{master_stem}_{safe_slug}.tex", f"{master_stem}_{safe_slug}.pdf"


def render_variant_tex(master_tex: str, variant: CVVariantConfig) -> str:
    """Produce a track-tailored .tex string from the master CV without altering facts."""
    rendered = master_tex

    if variant.pdf_subject:
        rendered = re.sub(
            r"(pdfsubject=\{)([^}]*)(\})",
            lambda m: f"{m.group(1)}{variant.pdf_subject}{m.group(3)}",
            rendered,
            count=1,
        )

    if variant.profile_summary.strip():
        rendered = _PROFILE_SECTION_RE.sub(
            lambda m: f"{m.group(1)}{variant.profile_summary.strip()}\n{m.group(3)}",
            rendered,
            count=1,
        )

    if variant.skill_order:
        rendered = _SKILLS_SECTION_RE.sub(
            lambda m: f"{m.group(1)}{_reorder_skill_lines(m.group(2), variant.skill_order)}{m.group(3)}",
            rendered,
            count=1,
        )

    if variant.project_order:
        rendered = _PROJECTS_SECTION_RE.sub(
            lambda m: f"{m.group(1)}{_reorder_project_blocks(m.group(2), variant.project_order)}{m.group(3)}",
            rendered,
            count=1,
        )

    return rendered


def _reorder_skill_lines(skills_body: str, skill_order: list[str]) -> str:
    parsed: list[tuple[str, str]] = []
    for raw_line in skills_body.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        match = _SKILL_LINE_RE.match(stripped)
        if not match:
            continue
        heading = match.group(1).strip()
        clean_line = re.sub(r"\s*\\\\\s*$", "", stripped)
        parsed.append((heading, clean_line))

    if not parsed:
        return skills_body

    ordered: list[str] = []
    used: set[int] = set()
    for target in skill_order:
        target_low = target.strip().lower()
        for idx, (heading, line) in enumerate(parsed):
            if idx in used:
                continue
            h_low = heading.lower()
            if h_low == target_low or h_low.startswith(target_low) or target_low in h_low:
                ordered.append(line)
                used.add(idx)
                break
    for idx, (_heading, line) in enumerate(parsed):
        if idx not in used:
            ordered.append(line)

    formatted = [
        f"{line} \\\\" if idx < len(ordered) - 1 else line
        for idx, line in enumerate(ordered)
    ]
    return "\n".join(formatted) + "\n"


def _reorder_project_blocks(projects_body: str, project_order: list[str]) -> str:
    blocks = [(m.group(2).strip(), m.group(1).strip()) for m in _PROJECT_BLOCK_RE.finditer(projects_body)]
    if not blocks:
        return projects_body

    ordered: list[str] = []
    used: set[int] = set()
    for target in project_order:
        target_low = target.strip().lower()
        for idx, (title, block) in enumerate(blocks):
            if idx in used:
                continue
            t_low = title.lower()
            if t_low == target_low or t_low.startswith(target_low) or target_low in t_low:
                ordered.append(block)
                used.add(idx)
                break
    for idx, (_title, block) in enumerate(blocks):
        if idx not in used:
            ordered.append(block)

    return "\n" + "\n\n\\cvgap\n".join(ordered) + "\n"


def build_cv_variants(
    master_tex_path: Path,
    profile: ProfileConfig,
    *,
    output_dir: Path | None = None,
    compile_pdf: bool = True,
) -> list[dict[str, Any]]:
    """Render and optionally compile track-tailored CV PDFs from master_tex_path."""
    resolved_master = Path(master_tex_path)
    if not resolved_master.is_file():
        raise FileNotFoundError(f"Master CV LaTeX file not found: {resolved_master}")

    master_tex = resolved_master.read_text(encoding="utf-8")
    out_dir = Path(output_dir) if output_dir else (resolved_master.parent / "variants")
    out_dir.mkdir(parents=True, exist_ok=True)
    pdflatex_bin = find_pdflatex() if compile_pdf else None

    results: list[dict[str, Any]] = []
    for variant in get_configured_variants(profile):
        tex_name, pdf_name = _variant_filenames(resolved_master.stem, variant.slug)
        tex_path = out_dir / tex_name
        pdf_path = out_dir / pdf_name
        tex_content = render_variant_tex(master_tex, variant)
        tex_path.write_text(tex_content, encoding="utf-8")

        compiled = False
        error = ""
        page_count: int | None = None

        if compile_pdf:
            if not pdflatex_bin:
                error = "pdflatex not found on system."
            else:
                ok = True
                for _ in range(2):
                    proc = subprocess.run(
                        [
                            pdflatex_bin,
                            "-interaction=nonstopmode",
                            "-halt-on-error",
                            "-output-directory",
                            str(out_dir),
                            str(tex_path),
                        ],
                        cwd=str(out_dir),
                        check=False,
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    if proc.returncode != 0:
                        ok = False
                        tail = (proc.stdout or proc.stderr or "").strip().splitlines()[-8:]
                        error = "\n".join(tail)
                        break
                for ext in (".aux", ".log", ".out"):
                    artifact = out_dir / f"{tex_path.stem}{ext}"
                    if artifact.exists():
                        artifact.unlink()
                if ok and pdf_path.is_file():
                    compiled = True
                    page_count = count_pdf_pages(pdf_path)

        results.append(
            {
                "slug": variant.slug,
                "track": variant.track,
                "label": variant.label,
                "tex_path": str(tex_path),
                "pdf_path": str(pdf_path),
                "compiled": compiled,
                "page_count": page_count,
                "error": error,
            }
        )
    return results


def _to_workspace_rel(path: Path, project_root: Path) -> str:
    try:
        return str(path.relative_to(project_root))
    except ValueError:
        return str(path)


def list_cv_variants(
    project_root: Path,
    profile: ProfileConfig,
    master_tex_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Return configured track CV variants and whether each PDF exists on disk."""
    root = Path(project_root)
    master = master_tex_path or resolve_master_tex_path(root)
    master_stem = master.stem if master else "Alex_Wong_CV"
    variants_dir = (master.parent / "variants") if master else (root / "config" / "cv" / "variants")

    items: list[dict[str, Any]] = []
    for variant in get_configured_variants(profile):
        tex_name, pdf_name = _variant_filenames(master_stem, variant.slug)
        pdf_path = variants_dir / pdf_name
        tex_path = variants_dir / tex_name
        items.append(
            {
                "slug": variant.slug,
                "track": variant.track,
                "label": variant.label,
                "pdf_path": _to_workspace_rel(pdf_path, root),
                "tex_path": _to_workspace_rel(tex_path, root),
                "exists": pdf_path.is_file(),
            }
        )
    return items


def recommend_cv_variant(
    primary_track: str,
    project_root: Path,
    profile: ProfileConfig,
    *,
    tracks: list[str] | None = None,
    fallback_pdf: str = "",
) -> dict[str, Any]:
    """Select the best matching track CV variant for a job's primary_track and secondary tracks."""
    variants = list_cv_variants(project_root, profile)
    track_low = (primary_track or "").strip().lower()

    def _find_variant_for_track(t_name: str) -> dict[str, Any] | None:
        t_low = (t_name or "").strip().lower()
        if not t_low:
            return None
        exact = next((v for v in variants if v["track"].lower() == t_low), None)
        if exact is not None:
            return exact
        return next(
            (v for v in variants if t_low in v["track"].lower() or v["track"].lower() in t_low),
            None,
        )

    chosen = _find_variant_for_track(primary_track)
    if chosen is None and tracks:
        for t in tracks:
            chosen = _find_variant_for_track(t)
            if chosen is not None:
                break
    if chosen is None and variants:
        if track_low == "graduate / mt":
            chosen = next((v for v in variants if v["slug"] == "consultant"), None)
        if chosen is None:
            chosen = next((v for v in variants if v["slug"] == "data"), variants[0])

    resolved_fallback = fallback_pdf.strip() or "config/cv/Alex_Wong_CV.pdf"
    if chosen is None:
        return {
            "slug": "master",
            "track": primary_track or "Data",
            "label": "Master CV",
            "recommended_pdf_path": resolved_fallback,
            "active_pdf_path": resolved_fallback,
            "exists": (Path(project_root) / resolved_fallback).is_file(),
            "fallback_pdf": resolved_fallback,
        }

    active_pdf = chosen["pdf_path"] if chosen["exists"] else resolved_fallback
    return {
        "slug": chosen["slug"],
        "track": chosen["track"],
        "label": chosen["label"],
        "recommended_pdf_path": chosen["pdf_path"],
        "active_pdf_path": active_pdf,
        "exists": chosen["exists"],
        "fallback_pdf": resolved_fallback,
    }
