"""Tests for track-tailored LaTeX CV builder and variant recommender."""

from __future__ import annotations

from pathlib import Path

from jobseek.apply.cv_builder import (
    DEFAULT_CV_VARIANTS,
    build_cv_variants,
    find_pdflatex,
    recommend_cv_variant,
    render_variant_tex,
)
from jobseek.config import ProfileConfig, default_project_root, load_profile

_SAMPLE_MASTER_TEX = r"""\documentclass[a4paper,11pt]{article}
\usepackage[colorlinks=true]{hyperref}
\hypersetup{
    pdftitle={Test Candidate},
    pdfsubject={General Subject}
}
\newcommand{\cvgap}{\addvspace{8pt}}
\newcommand{\project}[3]{\noindent\textbf{#1} --- #3\par}
\newcommand{\skill}[1]{\textbf{#1:} }
\begin{document}
\section*{Profile}
Original general summary.

% =========================== EXPERIENCE ====================================
\section*{Work Experience}
\textbf{DBS Bank}, Data Science Intern\par

% =========================== EDUCATION =====================================
\section*{Education}
\textbf{HKU}, BSc Decision Analytics\par

% =========================== SKILLS ========================================
\section*{Technical Skills}
\skill{Data and Statistics}Python, SQL \\
\skill{Machine Learning and MLOps}LightGBM, Docker \\
\skill{AI and LLM Engineering}LLM, RAG, Dify \\
\skill{Data Engineering and BI}Tableau, ETL \\
\skill{Tools}Git, UiPath \\
\skill{Languages}English, Cantonese

% =========================== PROJECTS ======================================
\section*{Selected Projects}

\project{IEEE-CIS Fraud Detection}{https://example.com/1}{2026}
\begin{itemize}
    \item Fraud detection pipeline.
\end{itemize}

\cvgap
\project{Motor Review}{https://example.com/2}{2026}
\begin{itemize}
    \item Sentiment analysis.
\end{itemize}

\cvgap
\project{GAIA Solver}{https://example.com/3}{2026}
\begin{itemize}
    \item Multimodal ReAct agent.
\end{itemize}

\cvgap
\project{30-Day Hospital Readmission}{https://example.com/4}{2025}
\begin{itemize}
    \item Clinical prediction.
\end{itemize}

% =========================== CERTIFICATIONS ================================
\section*{Certifications}
\textbf{Azure}: AZ-900.
\end{document}
"""


def test_render_variant_tex_reorders_skills_and_projects_preserving_facts() -> None:
    ai_variant = next(v for v in DEFAULT_CV_VARIANTS if v.slug == "ai_ml")
    rendered = render_variant_tex(_SAMPLE_MASTER_TEX, ai_variant)

    assert "pdfsubject={AI Engineering, LLM Workflows, RAG, and MLOps}" in rendered
    assert "specialising in production LLM workflows" in rendered
    assert "Original general summary." not in rendered

    # Untouched factual sections remain verbatim
    assert "\\textbf{DBS Bank}, Data Science Intern" in rendered
    assert "\\textbf{HKU}, BSc Decision Analytics" in rendered
    assert "\\textbf{Azure}: AZ-900." in rendered

    # Skill order puts AI and LLM Engineering first and ends cleanly without trailing \\
    skills_block = rendered.split("\\section*{Technical Skills}")[1].split("\\section*{Selected Projects}")[0]
    skill_lines = [ln.strip() for ln in skills_block.splitlines() if ln.strip().startswith("\\skill{")]
    assert skill_lines[0].startswith("\\skill{AI and LLM Engineering}")
    assert skill_lines[0].endswith("\\\\")
    assert skill_lines[-1].startswith("\\skill{Languages}")
    assert not skill_lines[-1].endswith("\\\\")

    # Project order puts GAIA Solver first
    proj_block = rendered.split("\\section*{Selected Projects}")[1].split("\\section*{Certifications}")[0]
    assert proj_block.index("GAIA Solver") < proj_block.index("Motor Review")
    assert proj_block.index("Motor Review") < proj_block.index("IEEE-CIS Fraud Detection")


def test_build_and_recommend_cv_variants(tmp_path: Path) -> None:
    profile = load_profile(default_project_root() / "config" / "profile.yaml")
    cv_dir = tmp_path / "config" / "cv"
    cv_dir.mkdir(parents=True)
    master = cv_dir / "Test_CV.tex"
    master.write_text(_SAMPLE_MASTER_TEX, encoding="utf-8")

    should_compile = find_pdflatex() is not None
    built = build_cv_variants(master, profile, compile_pdf=should_compile)
    assert len(built) == 4
    for item in built:
        assert Path(item["tex_path"]).is_file()
        if should_compile:
            assert item["compiled"] is True
            assert Path(item["pdf_path"]).is_file()
            assert item["page_count"] in (1, 2)

    rec_ai = recommend_cv_variant(
        "AI / ML",
        default_project_root(),
        ProfileConfig(cv_variants=profile.cv_variants),
        fallback_pdf="config/cv/Alex_Wong_CV.pdf",
    )
    assert rec_ai["slug"] == "ai_ml"
    assert "AI_ML.pdf" in rec_ai["recommended_pdf_path"]

    rec_gt_ai = recommend_cv_variant(
        "Graduate / MT",
        default_project_root(),
        ProfileConfig(cv_variants=profile.cv_variants),
        tracks=["Graduate / MT", "AI / ML"],
        fallback_pdf="config/cv/Alex_Wong_CV.pdf",
    )
    assert rec_gt_ai["slug"] == "ai_ml"

    rec_gt_pure = recommend_cv_variant(
        "Graduate / MT",
        default_project_root(),
        ProfileConfig(cv_variants=profile.cv_variants),
        tracks=["Graduate / MT"],
        fallback_pdf="config/cv/Alex_Wong_CV.pdf",
    )
    assert rec_gt_pure["slug"] == "consultant"
