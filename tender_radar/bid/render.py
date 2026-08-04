"""Render a BidPack to .docx (what portals want) and .md (what you edit).

The docx deliberately opens with the compliance matrix and the gap register,
not the prose. You need to see what is missing before you start polishing
sentences you may end up deleting.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor

from .draft import BidPack

TITLE = {
    "understanding_of_requirement": "1. Understanding of the Requirement",
    "technical_approach": "2. Technical Approach",
    "relevant_experience": "3. Relevant Experience",
    "team_and_capability": "4. Team and Capability",
    "delivery_plan_and_risk": "5. Delivery Plan and Risk Management",
    "data_protection_and_security": "6. Data Protection and Information Security",
    "ai_assurance": "7. AI Assurance and Human Oversight",
    "social_value": "8. Social Value",
    "assumptions_and_clarifications": "9. Assumptions and Clarifications",
}

COVERAGE_COLOUR = {
    "strong": RGBColor(0x1B, 0x5E, 0x20),
    "partial": RGBColor(0xB2, 0x6A, 0x00),
    "none": RGBColor(0xB0, 0x1B, 0x1B),
}


def _slug(text: str, limit: int = 60) -> str:
    keep = "".join(c if c.isalnum() or c in " -_" else "" for c in text)
    return "-".join(keep.split())[:limit].strip("-").lower() or "tender"


def render_docx(pack: BidPack, out_dir: str | Path) -> Path:
    t = pack.tender
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{date.today():%Y%m%d}-{t.source.lower()}-{_slug(t.title)}.docx"

    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    # -- cover -------------------------------------------------------------
    doc.add_heading("Tender Response — Working Draft", level=0)
    p = doc.add_paragraph()
    run = p.add_run("NOT FOR SUBMISSION. Machine-generated draft. "
                    "Every [GAP] marker must be resolved and every claim verified "
                    "by a human before this goes to a buyer.")
    run.bold = True
    run.font.color.rgb = RGBColor(0xB0, 0x1B, 0x1B)
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT

    doc.add_heading(t.title, level=1)
    meta = doc.add_table(rows=0, cols=2)
    meta.style = "Light List Accent 1"
    meta.alignment = WD_TABLE_ALIGNMENT.LEFT
    for label, value in [
        ("Buyer", t.buyer_name or "—"),
        ("Source", f"{t.source} — {t.source_id}"),
        ("Notice", t.url or "—"),
        ("Submission portal", t.submission_url or "see notice"),
        ("Value", f"{t.value_amount:,.0f} {t.value_currency}" if t.value_amount else "not stated"),
        ("Deadline", f"{t.deadline:%d %B %Y %H:%M}" if t.deadline else "not stated"),
        ("Days remaining", str(t.days_to_deadline) if t.days_to_deadline is not None else "—"),
        ("Relevance score", f"{t.score}/100 — {t.score_reason}" if t.score is not None else "—"),
        ("Recommendation", pack.go_no_go),
    ]:
        row = meta.add_row().cells
        row[0].paragraphs[0].add_run(label).bold = True
        row[1].text = str(value)

    # -- compliance matrix -------------------------------------------------
    doc.add_page_break()
    doc.add_heading("Compliance Matrix", level=1)
    doc.add_paragraph(
        "Every requirement extracted from the notice and its documents, with an "
        "honest assessment of whether we can evidence a response."
    )
    table = doc.add_table(rows=1, cols=5)
    table.style = "Light Grid Accent 1"
    for i, head in enumerate(["Ref", "Requirement", "M/D", "Coverage", "Evidence"]):
        cell = table.rows[0].cells[i]
        cell.text = ""
        cell.paragraphs[0].add_run(head).bold = True

    for r in pack.requirements:
        cells = table.add_row().cells
        cells[0].text = r.id
        cells[1].text = r.text
        cells[2].text = "M" if r.mandatory else "D"
        cov = cells[3].paragraphs[0].add_run(r.coverage.upper())
        cov.bold = True
        cov.font.color.rgb = COVERAGE_COLOUR.get(r.coverage, RGBColor(0, 0, 0))
        cells[4].text = ", ".join(r.evidence_ids) or (r.gap_note or "—")

    # -- gap register ------------------------------------------------------
    doc.add_heading("Gap Register", level=1)
    if pack.gaps:
        doc.add_paragraph(
            "These requirements have no supporting evidence. Close them, "
            "partner for them, or withdraw."
        )
        for g in pack.gaps:
            doc.add_paragraph(g, style="List Bullet")
    else:
        doc.add_paragraph("No unsupported mandatory requirements identified.")

    if pack.clarifications:
        doc.add_heading("Clarification Questions for the Buyer", level=1)
        doc.add_paragraph(
            "Submit these before the clarification deadline. Unanswered questions "
            "become priced risk."
        )
        for c in pack.clarifications:
            doc.add_paragraph(c, style="List Number")

    # -- response ----------------------------------------------------------
    doc.add_page_break()
    doc.add_heading("Draft Response", level=1)
    for key, body in pack.sections.items():
        doc.add_heading(TITLE.get(key, key.replace("_", " ").title()), level=2)
        for para in [b for b in body.split("\n") if b.strip()]:
            text = para.strip()
            if text.startswith("#"):
                doc.add_heading(text.lstrip("# ").strip(), level=3)
            elif text.startswith(("- ", "* ")):
                doc.add_paragraph(text[2:], style="List Bullet")
            else:
                _paragraph_with_gaps(doc, text)

    doc.save(path)
    return path


def _paragraph_with_gaps(doc: Document, text: str) -> None:
    """Render [GAP: ...] markers in red so they cannot be missed on a skim."""
    para = doc.add_paragraph()
    parts = []
    cursor = 0
    while True:
        start = text.find("[GAP", cursor)
        if start == -1:
            parts.append((text[cursor:], False))
            break
        end = text.find("]", start)
        if end == -1:
            parts.append((text[cursor:], False))
            break
        parts.append((text[cursor:start], False))
        parts.append((text[start:end + 1], True))
        cursor = end + 1

    for chunk, is_gap in parts:
        if not chunk:
            continue
        run = para.add_run(chunk)
        if is_gap:
            run.bold = True
            run.font.color.rgb = RGBColor(0xB0, 0x1B, 0x1B)


def render_markdown(pack: BidPack, out_dir: str | Path) -> Path:
    t = pack.tender
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{date.today():%Y%m%d}-{t.source.lower()}-{_slug(t.title)}.md"

    lines = [
        f"# {t.title}", "",
        "> **NOT FOR SUBMISSION** — machine-generated draft. Resolve every `[GAP]` first.", "",
        f"- **Buyer:** {t.buyer_name}",
        f"- **Notice:** {t.url}",
        f"- **Deadline:** {t.deadline} ({t.days_to_deadline} days)",
        f"- **Score:** {t.score}/100 — {t.score_reason}",
        f"- **Recommendation:** {pack.go_no_go}", "",
        "## Compliance matrix", "",
        "| Ref | Requirement | M/D | Coverage | Evidence |",
        "|---|---|---|---|---|",
    ]
    for r in pack.requirements:
        req = r.text.replace("|", "\\|")
        lines.append(
            f"| {r.id} | {req} | {'M' if r.mandatory else 'D'} | "
            f"{r.coverage} | {', '.join(r.evidence_ids) or (r.gap_note or '—')} |"
        )

    lines += ["", "## Gap register", ""]
    lines += [f"- {g}" for g in pack.gaps] or ["- none"]

    if pack.clarifications:
        lines += ["", "## Clarification questions", ""]
        lines += [f"{i}. {c}" for i, c in enumerate(pack.clarifications, 1)]

    lines += ["", "## Draft response", ""]
    for key, body in pack.sections.items():
        lines += [f"### {TITLE.get(key, key)}", "", body, ""]

    path.write_text("\n".join(lines), encoding="utf-8")
    return path
