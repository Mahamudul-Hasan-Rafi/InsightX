/**
 * web/lib/utils/markdown.utils.tsx
 * Simple markdown-to-JSX converter for chat narratives
 * 
 * Handles basic formatting used in our schema exploration responses:
 * - **bold text**
 * - Line breaks
 * - Bullet points (• or *)
 * - Emoji preservation
 */

import React from 'react';

/**
 * Convert markdown-formatted text to JSX with proper styling
 */
export function renderMarkdown(text: string): React.ReactNode {
  if (!text) return null;

  // Split by double newlines to create paragraphs
  const paragraphs = text.split(/\n\n+/);

  return paragraphs.map((paragraph, pIdx) => {
    // Split by single newlines within paragraph
    const lines = paragraph.split('\n');

    return (
      <div key={pIdx} style={{ marginBottom: pIdx < paragraphs.length - 1 ? '14px' : 0 }}>
        {lines.map((line, lIdx) => {
          // Check if this is a bullet point line
          const bulletMatch = line.match(/^([•\*]\s+|[-]\s+)(.*)/);
          
          if (bulletMatch) {
            const content = bulletMatch[2];
            return (
              <div 
                key={lIdx} 
                style={{ 
                  display: 'flex', 
                  gap: '8px', 
                  marginBottom: lIdx < lines.length - 1 ? '6px' : 0,
                  paddingLeft: '4px'
                }}
              >
                <span style={{ color: 'var(--accent-text)', flexShrink: 0 }}>•</span>
                <span>{parseInlineFormatting(content)}</span>
              </div>
            );
          }

          // Regular line
          return (
            <div key={lIdx} style={{ marginBottom: lIdx < lines.length - 1 ? '6px' : 0 }}>
              {parseInlineFormatting(line)}
            </div>
          );
        })}
      </div>
    );
  });
}

// Inline syntax this app supports, and nothing else:
//   **bold**          -> <strong>
//   `identifier`      -> a small monospace label (.md-code) — how table and
//                        column names appear in model-written text, matching
//                        the monospace names used everywhere else in the UI
// The PDF side (api/app/core/richtext.py) understands the same two, so one
// string renders consistently on screen and in a report.
const INLINE_RE = /\*\*([^*]+)\*\*|`([^`\n]+)`/g;

// Model text should never contain HTML, and the backend normalises it
// (schema_exploration/validator.py::clean_model_text). React would show a
// stray tag as literal text — "<code>applicant</code>" — so as a last line of
// defence, real HTML tags are dropped here. Nothing is ever interpreted as HTML.
//
// This runs on EVERY chat narrative, so it must not touch anything else. Only
// known tag names count, and an attribute must be written name=value: the old
// "any letter after '<'" rule turned "grade <B and salary >5000" into
// "grade 5000", and "<Unassigned>" or "<rahim@era.com>" into nothing, with no
// sign that text was gone. Same list as validator.py's _HTML_TAG_NAMES.
const TAG_NAMES =
  'a|abbr|article|b|blockquote|br|caption|center|cite|code|col|colgroup|dd|del|details|div|dl|dt|em|' +
  'figcaption|figure|font|footer|h[1-6]|header|hr|i|iframe|img|ins|kbd|li|link|main|mark|meta|nav|ol|p|pre|q|' +
  's|samp|script|section|small|span|strong|style|sub|summary|sup|table|tbody|td|tfoot|th|thead|tr|tt|u|ul|var';
const TAG_ATTRS = `(?:\\s+[\\w:-]+\\s*=\\s*(?:"[^"<>]*"|'[^'<>]*'|[^\\s"'<>]+))*`;
const TAG_RE = new RegExp(`</?(?:${TAG_NAMES})${TAG_ATTRS}\\s*/?>`, 'gi');
// Answers saved BEFORE the backend normalised model text still carry
// <code>…</code> / <b>…</b> in the database. Map those to the supported
// syntax first, so an old answer looks exactly like a new one.
const CODE_TAG_RE = new RegExp(`<(code|tt|kbd|samp|var)${TAG_ATTRS}\\s*>([\\s\\S]*?)</\\1\\s*>`, 'gi');
const BOLD_TAG_RE = new RegExp(`<(b|strong)${TAG_ATTRS}\\s*>([\\s\\S]*?)</\\1\\s*>`, 'gi');
// A `backticked` span is literal, so `List<b>` keeps its text.
const BACKTICK_SPLIT_RE = /(`[^`\n]*`)/;

function normaliseTags(text: string): string {
  return text
    .split(BACKTICK_SPLIT_RE)
    .map((part, i) =>
      i % 2 === 1
        ? part
        : part
            .replace(CODE_TAG_RE, (_m, _tag, inner: string) => {
              const name = inner.replace(TAG_RE, '').replace(/`/g, '').trim();
              return name ? '`' + name + '`' : '';
            })
            .replace(BOLD_TAG_RE, (_m, _tag, inner: string) => (inner.trim() ? `**${inner.trim()}**` : ''))
            .replace(TAG_RE, ''),
    )
    .join('');
}

/**
 * Parse inline formatting: **bold** and `identifier`. Exported for short
 * one-line fields (a purpose, a caveat) that are not worth paragraph layout.
 */
export function renderInline(text: string): React.ReactNode {
  return parseInlineFormatting(text);
}

function parseInlineFormatting(raw: string): React.ReactNode {
  const text = normaliseTags(raw);
  const parts: React.ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  INLINE_RE.lastIndex = 0;

  while ((match = INLINE_RE.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(text.substring(lastIndex, match.index));
    }
    if (match[1] !== undefined) {
      parts.push(
        <strong key={match.index} style={{ fontWeight: 700, color: 'var(--text)' }}>
          {match[1]}
        </strong>
      );
    } else {
      parts.push(
        <code key={match.index} className="md-code">
          {match[2]}
        </code>
      );
    }
    lastIndex = match.index + match[0].length;
  }

  if (lastIndex < text.length) {
    parts.push(text.substring(lastIndex));
  }
  return parts.length > 0 ? parts : text;
}

/**
 * Simple text-only version (strips formatting, for summaries)
 */
export function stripMarkdown(text: string): string {
  return normaliseTags(text)            // Old <code>/<b> to markers, other tags removed
    .replace(/\*\*([^*]+)\*\*/g, '$1')  // Remove bold markers
    .replace(/`([^`\n]+)`/g, '$1')       // Remove identifier markers
    .replace(/^[•\*\-]\s+/gm, '')        // Remove bullet markers
    .trim();
}
