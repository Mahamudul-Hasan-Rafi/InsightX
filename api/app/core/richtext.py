# api/app/core/richtext.py
#
# Markdown -> ReportLab conversion. The ONE place in the backend that turns
# LLM-authored Markdown into something a PDF can actually render.
#
# WHY THIS EXISTS
# ---------------
# Narratives reach the PDF generators as Markdown. That is deliberate and not
# worth fighting upstream:
#
#   - result_analyzer.py's prompt explicitly permits **bold** for emphasis,
#     and the chat UI renders it properly (web/lib/utils/markdown.utils.tsx).
#   - Those same ChatMessage.content values are later re-read verbatim into
#     every PDF path (report_generator, agent/tools/pdf_tool,
#     insights/pdf_generator).
#   - insight_versions.synthesis rows ALREADY hold Markdown from before this
#     module existed, and versioning_service re-renders them on every restore.
#
# So the fix belongs at render time, not in the prompts: converting here fixes
# already-persisted rows for free, and lets chat keep its formatting.
# Previously every call site did `Paragraph(_esc(text), style)`, which
# XML-escaped the string and handed it straight to reportlab — so `**bold**`
# and a literal `•` were printed as-is.
#
# ESCAPE ORDER IS THE WHOLE TRICK
# -------------------------------
# reportlab's Paragraph parses a small HTML-ish dialect (<b>, <i>, <br/>,
# <font>). We must XML-escape the author's text FIRST (so a stray '<' from a
# column name can't break the parse), and only THEN inject our own tags. Doing
# it the other way round means the escape eats the tags we just added and the
# reader sees "&lt;b&gt;".
#
# Semantics mirror web/lib/utils/markdown.utils.tsx so chat and PDF agree on
# what a given piece of markup means:
#   **bold**          -> <b>
#   *italic* / _it_   -> <i>
#   `code`            -> <font face="Courier">
#   "• " / "- " / "* " line prefix -> a real bullet flowable
#   "# " / "## " line -> a heading paragraph
#   blank line        -> new paragraph
#   single newline    -> <br/>

import re
from typing import Optional
from xml.sax.saxutils import escape as _xml_escape

from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph

__all__ = ["markdown_to_inline", "markdown_to_flowables", "strip_markdown"]


# Matched AFTER escaping, so the patterns only ever see the author's own
# asterisks/backticks — never our injected tags.
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
# Single-asterisk / underscore italics. The bold pass runs first, so any '**'
# is already consumed by the time this sees the string.
_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_ITALIC_UNDERSCORE_RE = re.compile(r"(?<![A-Za-z0-9_])_([^_\n]+)_(?![A-Za-z0-9_])")
_CODE_RE = re.compile(r"`([^`\n]+)`")

# Same shapes web/lib/utils/markdown.utils.tsx recognises.
_BULLET_RE = re.compile(r"^\s*([•*-]|\d+[.)])\s+(.*)$")
_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.*)$")


def markdown_to_inline(text: Optional[str]) -> str:
    """
    One line/paragraph of Markdown -> a reportlab-safe inline markup string.

    Escapes first, then injects <b>/<i>/<font>. Any leftover unmatched '*' is
    dropped at the end so a malformed run (e.g. an unclosed '**') degrades to
    clean prose rather than leaking punctuation into the report.
    """
    if not text:
        return ""

    out = _xml_escape(text)

    out = _BOLD_RE.sub(r"<b>\1</b>", out)
    out = _CODE_RE.sub(r'<font face="Courier">\1</font>', out)
    out = _ITALIC_STAR_RE.sub(r"<i>\1</i>", out)
    out = _ITALIC_UNDERSCORE_RE.sub(r"<i>\1</i>", out)

    # Unmatched emphasis markers: strip rather than print. An LLM that opens
    # '**' and never closes it should not put asterisks in a bank report.
    out = out.replace("**", "")

    return out


def strip_markdown(text: Optional[str]) -> str:
    """
    Plain-text projection — no tags at all. For places that need the words
    without any markup (filenames, previews, plain-text fallbacks).
    Mirrors stripMarkdown() in web/lib/utils/markdown.utils.tsx.
    """
    if not text:
        return ""
    out = _BOLD_RE.sub(r"\1", text)
    out = _CODE_RE.sub(r"\1", out)
    out = re.sub(r"^\s*[•*-]\s+", "", out, flags=re.MULTILINE)
    out = re.sub(r"^\s*#{1,6}\s+", "", out, flags=re.MULTILINE)
    return out.replace("**", "").strip()


def markdown_to_flowables(
    text: Optional[str],
    body_style: ParagraphStyle,
    *,
    heading_style: Optional[ParagraphStyle] = None,
    bullet_style: Optional[ParagraphStyle] = None,
) -> list:
    """
    A Markdown block -> a list of reportlab flowables.

    Splits on blank lines into paragraphs; within a paragraph, consecutive
    bullet lines each become their own bulleted Paragraph and the remaining
    lines are joined with <br/> so a soft line break survives.

    Returns [] for empty input, so callers can `story.extend(...)`
    unconditionally without an emptiness check.

    heading_style / bullet_style are optional: callers that have a dedicated
    style pass it, everyone else gets a sensible derivation of body_style.
    """
    if not text or not text.strip():
        return []

    bullets = bullet_style or _derive_bullet_style(body_style)
    flowables: list = []

    for block in re.split(r"\n\s*\n", text):
        block = block.strip()
        if not block:
            continue

        # Buffer of consecutive non-bullet, non-heading lines. Flushed as one
        # Paragraph so a soft newline renders as <br/> instead of silently
        # collapsing into the previous sentence.
        pending: list[str] = []

        def _flush() -> None:
            if pending:
                flowables.append(Paragraph("<br/>".join(pending), body_style))
                pending.clear()

        for line in block.split("\n"):
            if not line.strip():
                continue

            heading = _HEADING_RE.match(line)
            if heading and heading_style is not None:
                _flush()
                flowables.append(
                    Paragraph(markdown_to_inline(heading.group(2)), heading_style)
                )
                continue

            bullet = _BULLET_RE.match(line)
            if bullet:
                _flush()
                marker, content = bullet.group(1), bullet.group(2)
                # Keep an ordered list's own numbering; normalise every
                # unordered marker shape (•, -, *) to one glyph.
                bullet_text = marker if marker[0].isdigit() else "•"
                flowables.append(
                    Paragraph(
                        markdown_to_inline(content),
                        bullets,
                        bulletText=bullet_text,
                    )
                )
                continue

            pending.append(markdown_to_inline(line))

        _flush()

    return flowables


def _derive_bullet_style(body_style: ParagraphStyle) -> ParagraphStyle:
    """
    A bulleted variant of whatever body style the caller passed, so bullets
    inherit the surrounding font/size/leading instead of hardcoding their own.
    """
    return ParagraphStyle(
        name=f"{body_style.name}Bullet",
        parent=body_style,
        leftIndent=14,
        bulletIndent=2,
        spaceAfter=max(getattr(body_style, "spaceAfter", 0) - 2, 0),
    )
