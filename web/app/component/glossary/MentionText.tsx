import React from "react";

/**
 * Glossary "@mention" tokens — shared by the chat composer (highlight layer
 * behind the textarea) and the sent user bubble.
 *
 * A selected glossary term is inserted into the message as plain text
 * ("@NPL "), because the backend reads the text (the @schema-exploration
 * mode switch is literally a token check) and a <textarea> cannot hold
 * markup. So "show it as a token" is done visually: the text is split into
 * plain runs and mention runs, and each mention run is wrapped in a
 * `.mention-token` span that draws the coloured background.
 */

/** Built-in mode switch — mirrors SCHEMA_EXPLORATION_TOKEN_RE in insight/page.tsx. */
const SCHEMA_EXPLORATION_SOURCE = "@schema[-_]?exploration";

/**
 * Any "@word" — used for messages loaded from history, where which glossary
 * terms were attached is not stored. Not preceded by a word char, "@" or "."
 * so an e-mail address ("a@b.com") is never mistaken for a mention.
 */
export const ANY_MENTION_RE = /(?<![\w@.])@[A-Za-z0-9][\w-]*/gi;

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * A regex matching exactly the given keywords as "@keyword" (case-insensitive,
 * whole token), plus the built-in @schema-exploration switch. Longest keyword
 * first so "@CASA rate" wins over "@CASA" when both are terms. Keywords may
 * contain spaces — they are inserted verbatim by the mention picker.
 */
export function mentionRegex(keywords: string[]): RegExp {
  const alternatives = [...new Set(keywords.filter(Boolean))]
    .sort((a, b) => b.length - a.length)
    .map((k) => "@" + escapeRegExp(k));
  alternatives.push(SCHEMA_EXPLORATION_SOURCE);
  return new RegExp(`(?<![\\w@.])(?:${alternatives.join("|")})(?![\\w-])`, "gi");
}

/**
 * `text` as React nodes, with every `re` match wrapped in a token span.
 * `re` must carry the global flag. Plain runs are returned as strings so the
 * caller's own whitespace handling (pre-wrap) applies to them unchanged.
 */
export function renderMentions(
  text: string,
  re: RegExp,
  tokenClassName = "mention-token",
): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  let last = 0;
  re.lastIndex = 0;
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m[0].length === 0) { re.lastIndex++; continue; } // never loop on an empty match
    if (m.index > last) out.push(text.slice(last, m.index));
    out.push(
      <span key={m.index} className={tokenClassName}>
        {m[0]}
      </span>,
    );
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
